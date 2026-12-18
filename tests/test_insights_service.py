"""InsightsService 后端服务单元测试（全部网络调用通过 monkeypatch 模拟）。"""

from __future__ import annotations

import io
import json
import threading
import time
import zipfile
from pathlib import Path
from typing import Any

import pytest

from wxlive.insights import blocks, extract, store
from wxlive.insights.service import InsightsService


class FakeRunner:
    """轻量模拟 NasJobRunner，提供 service.py 所需属性与钩子。"""

    def __init__(self, base_dir: Path, *, cfg: dict[str, Any] | None = None) -> None:
        self.output_dir = base_dir
        self.transcripts_dir = base_dir / "transcripts"
        self.transcripts_dir.mkdir(parents=True, exist_ok=True)
        self._cfg = dict(
            cfg
            or {
                "endpoint": "http://fake-llm/v1/chat/completions",
                "api_key": "sk-secret-do-not-leak",
                "model": "primary-model",
                "fallback_models": ["fallback-model"],
                "effort": "low",
                "auto_switch": True,
                "auto_run": False,
            }
        )
        self.on_job_completed_cb = None

    def get_insights_llm_config(self) -> dict[str, Any]:
        return dict(self._cfg)

    def set_on_job_completed(self, callback: Any) -> None:
        self.on_job_completed_cb = callback


def _write_transcript(
    transcripts_dir: Path,
    session: str,
    digest: str,
    body: str = "",
) -> Path:
    sess_dir = transcripts_dir / session
    sess_dir.mkdir(parents=True, exist_ok=True)
    md_path = sess_dir / f"{session}.md"
    content = f"# AI 整理要点\n\n{digest}\n"
    if body:
        content += f"\n# 微信直播逐字稿\n\n{body}\n"
    md_path.write_text(content, encoding="utf-8")
    return md_path


def _wait_until_idle(svc: InsightsService, timeout: float = 15.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        st = svc.get_run_state()
        if st["status"] != "running":
            return st
        time.sleep(0.02)
    raise AssertionError(f"等待后台任务结束超时，当前状态：{svc.get_run_state()}")


def test_auto_model_switching_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(extract, "CHUNK_CHARS", 65)
    monkeypatch.setattr(extract.time, "sleep", lambda *_: None)

    digest = (
        "## 华实信息\n"
        "- 天河华实今年重点班均分721分，天河区名列前茅，管理比较严格。\n\n"
        "## 密考政策\n"
        "- 密考窗口集中在12月到次年3月，家长需要提前关注时间节点。"
    )
    sess = "20261208_200113_粤知升初_stream"
    runner = FakeRunner(tmp_path)
    _write_transcript(runner.transcripts_dir, sess, digest)
    scanned = store.scan_transcripts(runner.transcripts_dir)
    assert len(scanned) == 1
    chunks = blocks.chunk_digest_for_full(scanned[0].digest, limit=65)
    assert len(chunks) == 2
    svc = InsightsService(runner)

    called_models: list[str] = []

    def fake_complete(messages, **kw):
        # 聚合后自动生成的复盘简报走独立调用（已有专门用例覆盖），不算进抽取切换序列
        if "复盘简报" in str(messages[0].get("content") or ""):
            return (
                "# AI 复盘简报\n\n## 一句话总览\n测试简报 [HS-001]",
                {"truncated": False, "usage": {}},
                0,
            )
        model = kw["model"]
        called_models.append(model)
        if model == "primary-model":
            raise RuntimeError("HTTP Error 502: Bad Gateway")
        if len(called_models) == 2:
            # 第 1 块切到 fallback 后成功
            return (
                json.dumps(
                    [
                        {
                            "kind": "school",
                            "entity": "华实",
                            "entity_raw": "天河华实",
                            "attr": "成绩",
                            "sub_topic": "重点班均分",
                            "section": "## 华实信息",
                            "claim": "天河华实今年重点班均分721分",
                            "numbers": ["721"],
                            "period": "今年",
                            "evidence_level": "主播自述",
                            "confidence": "high",
                            "quote": "天河华实今年重点班均分721分",
                        }
                    ],
                    ensure_ascii=False,
                ),
                {"truncated": False, "usage": {"total_tokens": 50}},
                0,
            )
        # 第 2 块直接从 fallback 开始
        return (
            json.dumps(
                [
                    {
                        "kind": "topic",
                        "entity": "密考与点招",
                        "entity_raw": "密考",
                        "attr": "时间节点",
                        "sub_topic": "密考窗口",
                        "section": "## 密考政策",
                        "claim": "密考窗口集中在12月到次年3月",
                        "numbers": ["12", "3"],
                        "period": None,
                        "evidence_level": "主播自述",
                        "confidence": "high",
                        "quote": "密考窗口集中在12月到次年3月",
                    }
                ],
                ensure_ascii=False,
            ),
            {"truncated": False, "usage": {"total_tokens": 40}},
            0,
        )

    monkeypatch.setattr(extract.postprocess, "_complete_multi_with_retry", fake_complete)

    resp = svc.start_build(mode="incremental", gap_seconds=0.0)
    assert resp["ok"] is True and resp["started"] is True
    final_state = _wait_until_idle(svc)

    assert final_state["status"] == "completed"
    assert final_state["active_model"] == "fallback-model"
    assert final_state["chunks_total"] == 2
    assert final_state["chunks_done"] == 2
    assert final_state["chunks_fetched"] == 2
    assert final_state["chunks_failed"] == 0
    assert len(final_state["switched_events"]) == 1
    assert final_state["switched_events"][0]["to"] == "fallback-model"

    # 第1块尝试 primary -> 切 fallback；第2块直接以 fallback 启动（不再先试 primary）
    assert called_models == ["primary-model", "fallback-model", "fallback-model"]

    # 两块均已以 fallback-model 落盘缓存
    for ch in chunks:
        cached = store.read_chunk_cache(
            tmp_path,
            sess,
            ch["chunk_sha"],
            model="fallback-model",
            prompt_version=extract.FULL_PROMPT_VERSION,
        )
        assert cached is not None
        assert cached["model"] == "fallback-model"

    overview = svc.get_overview()
    assert "api_key" not in overview["config"]
    assert "sk-secret-do-not-leak" not in json.dumps(overview, ensure_ascii=False)
    assert overview["summary"]["assertions_count"] == 2
    assert overview["summary"]["schools_count"] == 1
    assert overview["summary"]["topics_count"] == 1


def test_incremental_build_preserves_previous_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(extract.time, "sleep", lambda *_: None)

    s1 = "20261201_200000_粤知升初_stream"
    s2 = "20261208_200000_小林小道_stream"
    d1 = "## 华实\n- 天河华实重点班均分721分，学习氛围浓厚。"
    d2 = "## 执信\n- 执信今年摇号比例稳定，整体生源质量高。"

    runner = FakeRunner(tmp_path)
    _write_transcript(runner.transcripts_dir, s1, d1)
    svc = InsightsService(runner)

    def fake_complete(messages, **kw):
        label = kw["label"]
        if s1 in label:
            rows = [
                {
                    "kind": "school",
                    "entity": "华实",
                    "entity_raw": "天河华实",
                    "attr": "成绩",
                    "sub_topic": "重点班均分",
                    "section": "## 华实",
                    "claim": "天河华实重点班均分721分",
                    "numbers": ["721"],
                    "period": None,
                    "evidence_level": "主播自述",
                    "confidence": "high",
                    "quote": "天河华实重点班均分721分",
                }
            ]
        else:
            rows = [
                {
                    "kind": "school",
                    "entity": "执信",
                    "entity_raw": "执信",
                    "attr": "定位",
                    "sub_topic": "生源与摇号",
                    "section": "## 执信",
                    "claim": "执信今年摇号比例稳定",
                    "numbers": [],
                    "period": "今年",
                    "evidence_level": "主播自述",
                    "confidence": "high",
                    "quote": "执信今年摇号比例稳定",
                }
            ]
        return json.dumps(rows, ensure_ascii=False), {"truncated": False, "usage": {}}, 0

    monkeypatch.setattr(extract.postprocess, "_complete_multi_with_retry", fake_complete)

    svc.start_build(mode="incremental", gap_seconds=0.0)
    st1 = _wait_until_idle(svc)
    assert st1["status"] == "completed"

    # 新增第 2 场，并仅针对 s2 跑增量构建
    _write_transcript(runner.transcripts_dir, s2, d2)
    svc.start_build(mode="incremental", sessions=[s2], gap_seconds=0.0)
    st2 = _wait_until_idle(svc)
    assert st2["status"] == "completed"
    assert st2["sessions_total"] == 1

    docs = svc.list_documents()
    school_names = {d["name"] for d in docs["schools"]}
    assert school_names == {"华实", "执信"}

    hs_doc = svc.read_document("schools", "华实")
    zx_doc = svc.read_document("schools", "执信")
    assert "721" in hs_doc["content"]
    assert "摇号比例稳定" in zx_doc["content"]


def test_read_document_rejects_path_traversal(tmp_path: Path) -> None:
    runner = FakeRunner(tmp_path)
    (tmp_path / "settings.json").write_text('{"llm_api_key":"secret"}', encoding="utf-8")
    store.write_named_markdown(tmp_path, "INDEX.md", "# 导航\n")
    store.write_named_markdown(tmp_path, "schools/华实.md", "# 华实\n")

    svc = InsightsService(runner)

    assert svc.read_document("quick", "INDEX")["name"] == "INDEX"
    assert svc.read_document("schools", "华实.md")["name"] == "华实"

    for bad_cat, bad_name in [
        ("quick", "../settings.json"),
        ("schools", "../settings.json"),
        ("schools", "../../etc/passwd"),
        ("schools", "foo/bar"),
        ("topics", "foo\\bar"),
        ("quick", "secrets"),
        ("invalid_cat", "INDEX"),
        ("schools", "bad\x00name"),
    ]:
        with pytest.raises(ValueError):
            svc.read_document(bad_cat, bad_name)


def test_overrides_persist_and_refresh_markdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(extract.time, "sleep", lambda *_: None)

    sess = "20261208_200113_粤知升初_stream"
    digest = "## 华实\n- 天河华实今年重点班均分721分。"
    runner = FakeRunner(tmp_path)
    _write_transcript(runner.transcripts_dir, sess, digest)
    svc = InsightsService(runner)

    def fake_complete(messages, **kw):
        return (
            json.dumps(
                [
                    {
                        "kind": "school",
                        "entity": "华实",
                        "entity_raw": "天河华实",
                        "attr": "成绩",
                        "sub_topic": "重点班均分",
                        "section": "## 华实",
                        "claim": "天河华实今年重点班均分721分",
                        "numbers": ["721"],
                        "period": "今年",
                        "evidence_level": "主播自述",
                        "confidence": "high",
                        "quote": "天河华实今年重点班均分721分",
                    }
                ],
                ensure_ascii=False,
            ),
            {"truncated": False, "usage": {}},
            0,
        )

    monkeypatch.setattr(extract.postprocess, "_complete_multi_with_retry", fake_complete)
    svc.start_build(mode="incremental", gap_seconds=0.0)
    _wait_until_idle(svc)

    with pytest.raises(ValueError):
        svc.set_override("", "confirmed")
    with pytest.raises(ValueError):
        svc.set_override("HS-001", "invalid_status")

    res_set = svc.set_override("HS-001", "confirmed", "已向学校核实")
    assert res_set["ok"] is True
    assert res_set["refreshed"] is True

    ov = svc.list_overrides()
    assert ov["count"] == 1
    assert ov["overrides"]["HS-001"]["status"] == "confirmed"
    # Web UI 读 items（列表），并展示稳定身份与当前断言编号
    assert isinstance(ov["items"], list) and len(ov["items"]) == 1
    assert ov["items"][0]["id"] == "HS-001"
    assert ov["items"][0]["identity"].startswith("ov:")

    hs_text = svc.read_document("schools", "华实")["content"]
    assert "✅ 已证实" in hs_text
    assert "人工核实裁决" in hs_text

    res_del = svc.delete_override("HS-001")
    assert res_del["deleted"] is True
    assert res_del["refreshed"] is True
    hs_after = svc.read_document("schools", "华实")["content"]
    assert "✅ 已证实" not in hs_after


def test_verify_all_and_export_zip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(extract.time, "sleep", lambda *_: None)

    sess = "20261208_200113_粤知升初_stream"
    digest = "## 华实\n- 天河华实今年重点班均分721分，计划招收6个重点班。"
    runner = FakeRunner(tmp_path)
    _write_transcript(runner.transcripts_dir, sess, digest)
    svc = InsightsService(runner)

    def fake_complete(messages, **kw):
        return (
            json.dumps(
                [
                    {
                        "kind": "school",
                        "entity": "华实",
                        "entity_raw": "天河华实",
                        "attr": "招生动作",
                        "sub_topic": "重点班计划",
                        "section": "## 华实",
                        "claim": "天河华实今年计划招收6个重点班",
                        "numbers": ["6"],
                        "period": "今年",
                        "evidence_level": "主播自述",
                        "confidence": "high",
                        "quote": "天河华实今年重点班均分721分，计划招收6个重点班",
                    }
                ],
                ensure_ascii=False,
            ),
            {"truncated": False, "usage": {}},
            0,
        )

    monkeypatch.setattr(extract.postprocess, "_complete_multi_with_retry", fake_complete)
    svc.start_build(mode="incremental", gap_seconds=0.0)
    _wait_until_idle(svc)

    vr = svc.verify_all()
    assert vr == {"ok": True, "total": 1, "bad": 0, "problems": {}, "samples": []}

    zip_bytes, zip_name = svc.export_zip()
    assert zip_name.startswith("wxlive_insights_") and zip_name.endswith(".zip")
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        names = set(zf.namelist())
    assert "INDEX.md" in names
    assert "calendar.md" in names
    assert "weekly_diff.md" in names
    assert "full_report.json" in names
    assert "all_assertions.jsonl" in names
    assert "schools/华实.md" in names


def test_concurrent_build_raises_and_stop_build_cancels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(extract, "CHUNK_CHARS", 50)
    monkeypatch.setattr(extract.time, "sleep", lambda *_: None)

    sess = "20261208_200113_粤知升初_stream"
    digest = (
        "## 第一节\n- 天河华实今年重点班均分721分，整体表现优异。\n\n"
        "## 第二节\n- 执信今年摇号比例稳定，整体生源质量非常高。"
    )
    runner = FakeRunner(tmp_path)
    _write_transcript(runner.transcripts_dir, sess, digest)
    svc = InsightsService(runner)

    entered_first = threading.Event()
    release_first = threading.Event()

    def slow_complete(messages, **kw):
        entered_first.set()
        release_first.wait(timeout=3.0)
        return (
            json.dumps(
                [
                    {
                        "kind": "school",
                        "entity": "华实",
                        "entity_raw": "天河华实",
                        "attr": "成绩",
                        "sub_topic": "均分",
                        "section": "## 第一节",
                        "claim": "天河华实今年重点班均分721分",
                        "numbers": ["721"],
                        "period": "今年",
                        "evidence_level": "主播自述",
                        "confidence": "high",
                        "quote": "天河华实今年重点班均分721分",
                    }
                ],
                ensure_ascii=False,
            ),
            {"truncated": False, "usage": {}},
            0,
        )

    monkeypatch.setattr(extract.postprocess, "_complete_multi_with_retry", slow_complete)

    svc.start_build(mode="incremental", gap_seconds=0.0)
    assert entered_first.wait(timeout=2.0)

    with pytest.raises(RuntimeError, match="正在运行"):
        svc.start_build(mode="incremental")

    stop_res = svc.stop_build()
    assert stop_res["ok"] is True
    assert stop_res["stopping"] is True
    release_first.set()

    final_state = _wait_until_idle(svc)
    assert final_state["status"] == "cancelled"
    # 第 1 块已完成并汇总落盘，第 2 块未执行
    assert final_state["chunks_done"] == 1
    assert (store.root(tmp_path) / "INDEX.md").is_file()


def _school_row(claim: str, attr: str, numbers: list[str], quote: str) -> dict:
    return {
        "kind": "school",
        "entity": "华实",
        "entity_raw": "天河华实",
        "attr": attr,
        "sub_topic": "测试",
        "section": "## 测试",
        "claim": claim,
        "numbers": numbers,
        "period": None,
        "evidence_level": "主播自述",
        "confidence": "high",
        "quote": quote,
    }


def _two_chunk_digest() -> str:
    return (
        "## A\n- 天河华实重点班均分721分，管理严格。\n\n"
        "## B\n- 天河华实学费每学期4.2万元，住宿可选。"
    )


def _two_chunk_fake(messages, **kw):
    text = messages[0]["content"]
    # 用分块正文里的独有措辞判别；prompt 示例本身含 721，不能用它判别
    if "管理严格" in text:
        row = _school_row(
            "天河华实重点班均分721分", "成绩", ["721"], "天河华实重点班均分721分"
        )
    else:
        row = _school_row(
            "天河华实学费每学期4.2万元", "费用", ["4.2"], "天河华实学费每学期4.2万元"
        )
    return json.dumps([row], ensure_ascii=False), {"truncated": False, "usage": {}}, 0


def test_no_fetch_missing_chunk_preserves_previous_complete_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(extract, "CHUNK_CHARS", 40)
    monkeypatch.setattr(extract.time, "sleep", lambda *_: None)
    sess = "20261208_200113_粤知升初_stream"
    runner = FakeRunner(tmp_path)
    _write_transcript(runner.transcripts_dir, sess, _two_chunk_digest())
    monkeypatch.setattr(extract.postprocess, "_complete_multi_with_retry", _two_chunk_fake)
    svc = InsightsService(runner)

    svc.start_build(mode="incremental", gap_seconds=0.0)
    assert _wait_until_idle(svc)["status"] == "completed"
    original_meta = store.read_full_session_meta(tmp_path, sess)
    assert original_meta["kept"] == 2 and original_meta["missing_chunks"] == 0

    # 删掉含「4.2」的块缓存，模拟重算时缺块
    chunks = blocks.chunk_digest_for_full(
        store.scan_transcripts(runner.transcripts_dir)[0].digest, 40
    )
    victim = next(ch for ch in chunks if "4.2" in ch["text"])
    store.chunk_cache_path(tmp_path, sess, victim["chunk_sha"]).unlink()

    svc.start_build(mode="no_fetch")
    final = svc.get_run_state()
    assert final["status"] == "partial"

    meta = store.read_full_session_meta(tmp_path, sess)
    assert meta["kept"] == 2
    assert meta["missing_chunks"] == 0
    claims = {r["claim"] for r in store.read_full_session_rows(tmp_path, sess)}
    assert "天河华实重点班均分721分" in claims
    assert "天河华实学费每学期4.2万元" in claims

    report = json.loads((store.root(tmp_path) / "full_report.json").read_text(encoding="utf-8"))
    health = report["health"]
    assert health["recompute_incomplete_count"] == 1
    assert sess in health["recompute_incomplete"]
    assert any("recompute_incomplete" in p for p in health["problems"])

    doc = svc.read_document("schools", "华实")["content"]
    assert "721" in doc and "4.2" in doc


def test_cancelled_partial_preserves_previous_complete_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(extract, "CHUNK_CHARS", 40)
    monkeypatch.setattr(extract.time, "sleep", lambda *_: None)
    sess = "20261208_200113_粤知升初_stream"
    runner = FakeRunner(tmp_path)
    _write_transcript(runner.transcripts_dir, sess, _two_chunk_digest())
    monkeypatch.setattr(extract.postprocess, "_complete_multi_with_retry", _two_chunk_fake)
    svc = InsightsService(runner)

    svc.start_build(mode="incremental", gap_seconds=0.0)
    assert _wait_until_idle(svc)["status"] == "completed"
    original_rows = store.read_full_session_rows(tmp_path, sess)

    def cancelled_extract(*args, **kwargs):
        svc._cancel_event.set()
        return extract.FullSessionResult(
            rows=[], chunks=2, cached_chunks=0, fetched_chunks=1,
            cancelled=True, parse_errors=0,
        )

    monkeypatch.setattr(extract, "extract_session_full", cancelled_extract)
    svc.start_build(mode="incremental", gap_seconds=0.0)
    final = _wait_until_idle(svc)
    assert final["status"] == "cancelled"

    assert store.read_full_session_rows(tmp_path, sess) == original_rows
    meta = store.read_full_session_meta(tmp_path, sess)
    assert meta["kept"] == 2 and meta.get("cancelled") is not True

    health = json.loads(
        (store.root(tmp_path) / "full_report.json").read_text(encoding="utf-8")
    )["health"]
    assert health["recompute_incomplete_count"] == 1


def test_first_partial_result_is_written_and_flagged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(extract.time, "sleep", lambda *_: None)
    sess = "20261208_200113_粤知升初_stream"
    runner = FakeRunner(tmp_path)
    _write_transcript(runner.transcripts_dir, sess, _two_chunk_digest())
    svc = InsightsService(runner)

    row = _school_row(
        "天河华实重点班均分721分", "成绩", ["721"], "天河华实重点班均分721分"
    )

    def partial_extract(*args, **kwargs):
        return extract.FullSessionResult(
            rows=[row], chunks=2, cached_chunks=0, fetched_chunks=1, missing_chunks=1,
        )

    monkeypatch.setattr(extract, "extract_session_full", partial_extract)
    svc.start_build(mode="incremental", gap_seconds=0.0)
    final = _wait_until_idle(svc)
    assert final["status"] == "partial"

    meta = store.read_full_session_meta(tmp_path, sess)
    assert meta["missing_chunks"] == 1 and meta["kept"] == 1
    assert len(store.read_full_session_rows(tmp_path, sess)) == 1
    health = json.loads(
        (store.root(tmp_path) / "full_report.json").read_text(encoding="utf-8")
    )["health"]
    assert health["recompute_incomplete_count"] == 1


def test_override_binds_to_content_when_assertion_ids_shift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(extract.time, "sleep", lambda *_: None)
    s1 = "20261208_200000_粤知升初_stream"
    s0 = "20261201_200000_小林小道_stream"
    runner = FakeRunner(tmp_path)
    _write_transcript(
        runner.transcripts_dir,
        s1,
        "## A\n- 天河华实重点班均分721分，管理严格。\n\n"
        "## B\n- 天河华实学费每学期4.2万元，住宿可选。",
    )
    svc = InsightsService(runner)

    def fake_complete(messages, **kw):
        text = messages[0]["content"]
        if "管理严格" in text:
            row = _school_row(
                "天河华实重点班均分721分", "成绩", ["721"], "天河华实重点班均分721分"
            )
        else:
            row = _school_row(
                "天河华实学费每学期4.2万元", "费用", ["4.2"], "天河华实学费每学期4.2万元"
            )
        return json.dumps([row], ensure_ascii=False), {"truncated": False, "usage": {}}, 0

    monkeypatch.setattr(extract.postprocess, "_complete_multi_with_retry", fake_complete)
    svc.start_build(mode="incremental", gap_seconds=0.0)
    assert _wait_until_idle(svc)["status"] == "completed"

    rows = store.read_published_rows(tmp_path)
    target = next(r for r in rows if "721" in r["claim"])
    target_id = target["id"]

    svc.set_override(target_id, "confirmed", "已核实")
    assert svc.list_overrides()["items"][0]["identity"].startswith("ov:")

    # 插入更早场次，使原 A 的编号从 HS-001 漂移到 HS-002
    _write_transcript(
        runner.transcripts_dir,
        s0,
        "## Z\n- 天河华实今年开放日安排在三月份。",
    )

    def fake_complete2(messages, **kw):
        text = messages[0]["content"]
        if "开放日" in text:
            row = _school_row(
                "天河华实今年开放日安排在三月份", "招生动作", ["三"],
                "天河华实今年开放日安排在三月份",
            )
        elif "管理严格" in text:
            row = _school_row(
                "天河华实重点班均分721分", "成绩", ["721"], "天河华实重点班均分721分"
            )
        else:
            row = _school_row(
                "天河华实学费每学期4.2万元", "费用", ["4.2"], "天河华实学费每学期4.2万元"
            )
        return json.dumps([row], ensure_ascii=False), {"truncated": False, "usage": {}}, 0

    monkeypatch.setattr(extract.postprocess, "_complete_multi_with_retry", fake_complete2)
    svc.start_build(mode="incremental", gap_seconds=0.0)
    assert _wait_until_idle(svc)["status"] == "completed"

    doc = svc.read_document("schools", "华实")["content"]
    lines = {ln.strip(): ln for ln in doc.splitlines()}
    a_line = next(ln for ln in lines if "重点班均分721分" in ln)
    new_line = next(ln for ln in lines if "开放日安排在三月" in ln)
    assert "✅ 已证实" in a_line
    assert "✅ 已证实" not in new_line


def test_legacy_id_override_safely_migrates_when_content_still_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(extract.time, "sleep", lambda *_: None)
    s1 = "20261208_200000_粤知升初_stream"
    s0 = "20261201_200000_小林小道_stream"
    runner = FakeRunner(tmp_path)
    _write_transcript(
        runner.transcripts_dir, s1, "## A\n- 天河华实重点班均分721分，管理严格。"
    )
    svc = InsightsService(runner)

    def fake_complete(messages, **kw):
        text = messages[0]["content"]
        if "开放日" in text:
            row = _school_row(
                "天河华实今年开放日安排在三月份", "招生动作", ["三"],
                "天河华实今年开放日安排在三月份",
            )
        else:
            row = _school_row(
                "天河华实重点班均分721分", "成绩", ["721"], "天河华实重点班均分721分"
            )
        return json.dumps([row], ensure_ascii=False), {"truncated": False, "usage": {}}, 0

    monkeypatch.setattr(extract.postprocess, "_complete_multi_with_retry", fake_complete)
    svc.start_build(mode="incremental", gap_seconds=0.0)
    assert _wait_until_idle(svc)["status"] == "completed"
    assert store.read_published_rows(tmp_path)[0]["id"] == "HS-001"

    # 旧版本只按编号保存的裁决
    store.save_overrides(tmp_path, {"HS-001": {"status": "confirmed", "note": "旧裁决"}})

    # 插入更早场次，原 721 断言的编号漂移到 HS-002
    _write_transcript(
        runner.transcripts_dir, s0,
        "## Z\n- 天河华实今年开放日安排在三月份。",
    )
    svc.start_build(mode="incremental", gap_seconds=0.0)
    assert _wait_until_idle(svc)["status"] == "completed"

    doc = svc.read_document("schools", "华实")["content"]
    a_line = next(ln for ln in doc.splitlines() if "重点班均分721分" in ln)
    new_line = next(ln for ln in doc.splitlines() if "开放日安排在三月" in ln)
    assert "✅ 已证实" in a_line
    assert "✅ 已证实" not in new_line
    # 旧编号已安全迁移为稳定身份
    stored = store.load_overrides(tmp_path)
    assert "HS-001" not in stored
    assert any(k.startswith("ov:") for k in stored)


def test_legacy_id_override_migrates_only_when_published_content_matches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(extract.time, "sleep", lambda *_: None)
    sess = "20261208_200000_粤知升初_stream"
    runner = FakeRunner(tmp_path)
    _write_transcript(
        runner.transcripts_dir, sess, "## A\n- 天河华实重点班均分721分，管理严格。"
    )
    svc = InsightsService(runner)

    def fake_complete(messages, **kw):
        text = messages[0]["content"]
        if "管理严格" in text:
            row = _school_row(
                "天河华实重点班均分721分", "成绩", ["721"], "天河华实重点班均分721分"
            )
        else:
            row = _school_row(
                "天河华实今年开放日安排在三月份", "招生动作", ["三"],
                "天河华实今年开放日安排在三月份",
            )
        return json.dumps([row], ensure_ascii=False), {"truncated": False, "usage": {}}, 0

    monkeypatch.setattr(extract.postprocess, "_complete_multi_with_retry", fake_complete)
    svc.start_build(mode="incremental", gap_seconds=0.0)
    assert _wait_until_idle(svc)["status"] == "completed"
    assert store.read_published_rows(tmp_path)[0]["id"] == "HS-001"

    # 模拟旧版本只按编号保存的裁决
    store.save_overrides(tmp_path, {"HS-001": {"status": "confirmed", "note": "旧裁决"}})

    # 换稿：原 721 断言消失，新断言拿到 HS-001
    _write_transcript(
        runner.transcripts_dir, sess, "## B\n- 天河华实今年开放日安排在三月份。"
    )
    svc.start_build(mode="incremental", gap_seconds=0.0)
    assert _wait_until_idle(svc)["status"] == "completed"

    doc = svc.read_document("schools", "华实")["content"]
    assert "开放日安排在三月" in doc
    assert "✅ 已证实" not in doc
    # 旧编号裁决仍保留待迁移，但未被静默套用
    assert "HS-001" in store.load_overrides(tmp_path)


def test_startup_resets_running_state_to_interrupted_and_hook_safety(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.atomic_write_json(
        store.root(tmp_path) / "run_state.json",
        {"status": "running", "mode": "incremental", "sessions_total": 3, "sessions_done": 1},
    )
    runner = FakeRunner(
        tmp_path,
        cfg={
            "endpoint": "",
            "api_key": "",
            "model": "primary-model",
            "fallback_models": [],
            "effort": "low",
            "auto_switch": True,
            "auto_run": False,
        },
    )
    svc = InsightsService(runner)
    assert svc.get_run_state()["status"] == "interrupted"
    assert runner.on_job_completed_cb == svc.on_session_completed

    # 未配置 endpoint 时，on_session_completed 静默返回，绝不抛异常
    svc.on_session_completed("20261208_200113_粤知升初_stream")
    assert svc.get_run_state()["status"] == "interrupted"


def test_entity_review_in_quick_docs_exported_and_cleaned_when_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from wxlive.insights import registry
    from wxlive.insights.service import aggregate_and_render

    monkeypatch.setattr(extract.time, "sleep", lambda *_: None)

    sess = "20261208_200113_粤知升初_stream"
    digest = "## 白鹤岭中学\n- 白鹤岭中学今年新增特色班，面向区内招生。"
    runner = FakeRunner(tmp_path)
    _write_transcript(runner.transcripts_dir, sess, digest)
    svc = InsightsService(runner)

    def fake_complete(messages, **kw):
        return (
            json.dumps(
                [
                    {
                        "kind": "school",
                        "entity": "白鹤岭中学",
                        "entity_raw": "白鹤岭中学",
                        "attr": "班型",
                        "sub_topic": "特色班",
                        "section": "## 白鹤岭中学",
                        "claim": "白鹤岭中学今年新增特色班",
                        "numbers": [],
                        "period": "今年",
                        "evidence_level": "主播自述",
                        "confidence": "high",
                        "quote": "白鹤岭中学今年新增特色班",
                    }
                ],
                ensure_ascii=False,
            ),
            {"truncated": False, "usage": {}},
            0,
        )

    monkeypatch.setattr(extract.postprocess, "_complete_multi_with_retry", fake_complete)
    svc.start_build(mode="incremental", gap_seconds=0.0)
    assert _wait_until_idle(svc)["status"] == "completed"

    quick_docs = {d["name"]: d for d in svc.list_documents()["quick"]}
    assert "entity_review" in quick_docs
    assert quick_docs["entity_review"]["exists"] is True

    review_doc = svc.read_document("quick", "entity_review")
    assert review_doc["name"] == "entity_review"
    assert "白鹤岭中学" in review_doc["content"]

    zip_bytes, _ = svc.export_zip()
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        assert "entity_review.md" in set(zf.namelist())

    # 后续重汇总若不再有疑似实体，旧的 entity_review.md 必须被清理，不能留陈旧文件
    store.write_full_session_rows(
        tmp_path,
        sess,
        [
            _school_row("天河华实重点班均分721分", "成绩", ["721"], "天河华实重点班均分721分"),
            _school_row("天河华实学费每学期4.2万元", "费用", ["4.2"], "天河华实学费每学期4.2万元"),
        ],
    )
    res = aggregate_and_render(
        tmp_path,
        runner.transcripts_dir,
        registry.build_resolver(include_lexicon_tail=False),
    )
    assert res["health"]["suspect_entities"] == 0
    assert not (store.root(tmp_path) / "entity_review.md").exists()

    quick_after = {d["name"]: d for d in svc.list_documents()["quick"]}
    assert quick_after["entity_review"]["exists"] is False
    with pytest.raises(FileNotFoundError):
        svc.read_document("quick", "entity_review")


def test_aggregate_and_render_removes_orphaned_markdown_and_get_assertion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from wxlive.insights import registry
    from wxlive.insights.service import aggregate_and_render

    monkeypatch.setattr(extract.time, "sleep", lambda *_: None)
    sess = "20261208_200113_粤知升初_stream"
    runner = FakeRunner(tmp_path)
    _write_transcript(
        runner.transcripts_dir,
        sess,
        "## 华实\n- 天河华实重点班均分721分，管理严格。",
    )
    svc = InsightsService(runner)

    topic_row = {
        "kind": "topic",
        "entity": "密考与点招",
        "entity_raw": "密考与点招",
        "attr": "趋势判断",
        "sub_topic": "密考趋势",
        "section": "## 密考与点招",
        "claim": "密考节奏今年明显提前",
        "numbers": [],
        "period": "今年",
        "evidence_level": "主播自述",
        "confidence": "high",
        "quote": "密考节奏今年明显提前",
        "anchor": {"session": sess, "quote": "密考节奏今年明显提前"},
    }
    store.write_full_session_rows(
        tmp_path,
        sess,
        [
            _school_row("天河华实重点班均分721分", "成绩", ["721"], "天河华实重点班均分721分"),
            topic_row,
        ],
    )
    # 预先写入孤立的旧学校/专题 md 文件及同名旧归档，验证原子覆盖归档
    store.write_named_markdown(tmp_path, "schools/过时学校.md", "# 过时学校\n")
    store.write_named_markdown(tmp_path, "topics/过时专题.md", "# 过时专题\n")
    store.write_named_markdown(tmp_path, "_archived/schools/过时学校.md", "# 更早的旧归档\n")

    agg_res = aggregate_and_render(
        tmp_path,
        runner.transcripts_dir,
        registry.build_resolver(include_lexicon_tail=False),
    )

    root = store.root(tmp_path)
    assert (root / "schools" / "华实.md").is_file()
    assert (root / "topics" / "密考与点招.md").is_file()
    assert not (root / "schools" / "过时学校.md").exists()
    assert not (root / "topics" / "过时专题.md").exists()
    assert (root / "_archived" / "schools" / "过时学校.md").read_text(encoding="utf-8") == "# 过时学校\n"
    assert (root / "_archived" / "topics" / "过时专题.md").read_text(encoding="utf-8") == "# 过时专题\n"
    assert sorted(agg_res["archived_orphans"]) == ["schools/过时学校.md", "topics/过时专题.md"]

    report_json = json.loads((root / "full_report.json").read_text(encoding="utf-8"))
    assert sorted(report_json["archived_orphans"]) == ["schools/过时学校.md", "topics/过时专题.md"]

    zip_bytes, _ = svc.export_zip()
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        names = set(zf.namelist())
        assert "schools/华实.md" in names
        assert not any(n.startswith("_archived/") for n in names)
        assert "schools/过时学校.md" not in names
        assert "topics/过时专题.md" not in names

    # get_assertion: 大小写不敏感、无裁决时 override=None、有裁决时附带 override、不存在返回 None
    assert svc.get_assertion("") is None
    assert svc.get_assertion("HS-999") is None

    got = svc.get_assertion("hs-001")
    assert got is not None
    assert got["id"] == "HS-001"
    assert got["claim"] == "天河华实重点班均分721分"
    assert got["override"] is None

    svc.set_override("HS-001", "confirmed", "官网核实一致")
    got_ov = svc.get_assertion("hs-001")
    assert got_ov is not None
    assert got_ov["override"] is not None
    assert got_ov["override"]["status"] == "confirmed"
    assert got_ov["override"]["note"] == "官网核实一致"
    assert got_ov["override"]["identity"].startswith("ov:")
    assert got_ov["override"]["updated_at"]


def test_aggregate_and_render_skips_orphan_archiving_on_empty_render(
    tmp_path: Path,
) -> None:
    from wxlive.insights import registry
    from wxlive.insights.service import aggregate_and_render

    runner = FakeRunner(tmp_path)
    root = store.root(tmp_path)
    store.write_named_markdown(tmp_path, "schools/华实.md", "# 华实旧档案\n")
    store.write_named_markdown(tmp_path, "topics/旧专题.md", "# 旧专题\n")

    # 1. 完全空渲染（all_assigned_rows 为空）：不得归档或删除任何现有学校/专题档案
    res_empty = aggregate_and_render(
        tmp_path,
        runner.transcripts_dir,
        registry.build_resolver(include_lexicon_tail=False),
    )
    assert res_empty["archived_orphans"] == []
    assert (root / "schools" / "华实.md").read_text(encoding="utf-8") == "# 华实旧档案\n"
    assert (root / "topics" / "旧专题.md").read_text(encoding="utf-8") == "# 旧专题\n"
    assert not (root / "_archived").exists()

    # 2. 单侧空渲染（仅有专题断言，schools expected_names 为空）：不得误删 schools/*.md
    sess = "20261208_200113_粤知升初_stream"
    _write_transcript(runner.transcripts_dir, sess, "## 密考\n- 密考节奏今年明显提前。")
    sd = store.scan_transcripts(runner.transcripts_dir)[0]
    chunks = blocks.chunk_digest_for_full(sd.digest, extract.CHUNK_CHARS)
    assert len(chunks) == 1
    store.write_chunk_cache(
        tmp_path,
        sess,
        chunks[0]["chunk_sha"],
        {
            "session": sess,
            "chunk_idx": 0,
            "chunk_sha": chunks[0]["chunk_sha"],
            "model": "cached-model",
            "prompt_version": extract.FULL_PROMPT_VERSION,
            "truncated": False,
            "parse_error": "",
            "rows": [
                {
                    "kind": "topic",
                    "entity": "密考与点招",
                    "entity_raw": "密考与点招",
                    "attr": "趋势判断",
                    "sub_topic": "密考趋势",
                    "section": "## 密考",
                    "claim": "密考节奏今年明显提前",
                    "numbers": [],
                    "period": "今年",
                    "evidence_level": "主播自述",
                    "confidence": "high",
                    "quote": "密考节奏今年明显提前",
                }
            ],
        },
    )
    svc = InsightsService(runner)
    build_res = svc.start_build(mode="no_fetch")
    assert build_res["run"]["status"] == "completed"
    assert (root / "schools" / "华实.md").read_text(encoding="utf-8") == "# 华实旧档案\n"
    assert not (root / "topics" / "旧专题.md").exists()
    assert (root / "_archived" / "topics" / "旧专题.md").read_text(encoding="utf-8") == "# 旧专题\n"
    assert any("已将孤立档案安全归档至 _archived" in ln for ln in build_res["run"]["logs"])


def test_no_fetch_rebuild_normalizes_evidence_levels_and_respects_override(
    tmp_path: Path,
) -> None:
    sess = "20261217_080230_小林升学_stream"
    pw_items = [
        ("定位", "培文外国语占地面积约200亩，校园环境优美"),
        ("费用", "培文外国语每学期学费3.8万元不含住宿"),
        ("住宿", "培文外国语提供四人间带独立卫浴宿舍"),
        ("班型", "培文外国语开设小语种特色实验班"),
        ("招生动作", "培文外国语今年招收8个初一教学班"),
    ]
    lines = "\n".join(f"- {claim}。" for _attr, claim in pw_items) + (
        "\n- 天河中学第三批2026年录取分数为676分，高于第二梯度线4分。\n"
    )
    runner = FakeRunner(tmp_path)
    _write_transcript(runner.transcripts_dir, sess, f"## 专访\n{lines}")
    sd = store.scan_transcripts(runner.transcripts_dir)[0]
    chunks = blocks.chunk_digest_for_full(sd.digest, extract.CHUNK_CHARS)
    assert len(chunks) == 1

    cached_rows = [
        {
            "kind": "school",
            "entity": "培文外国语",
            "entity_raw": "培文外国语",
            "attr": attr,
            "sub_topic": attr,
            "section": "## 专访",
            "claim": claim,
            "numbers": [],
            "period": None,
            "evidence_level": "官方口径",
            "confidence": "high",
            "quote": claim,
        }
        for attr, claim in pw_items
    ] + [
        {
            "kind": "school",
            "entity": "天河中学",
            "entity_raw": "天河中学",
            "attr": "成绩",
            "sub_topic": "录取分数线",
            "section": "## 专访",
            "claim": "天河中学第三批2026年录取分数为676分，高于第二梯度线4分",
            "numbers": ["2026", "676", "4"],
            "period": "2026年",
            "evidence_level": "官方口径",
            "confidence": "high",
            "quote": "天河中学第三批2026年录取分数为676分，高于第二梯度线4分",
        }
    ]
    store.write_chunk_cache(
        tmp_path,
        sess,
        chunks[0]["chunk_sha"],
        {
            "session": sess,
            "chunk_idx": 0,
            "chunk_sha": chunks[0]["chunk_sha"],
            "model": "cached-model",
            "prompt_version": extract.FULL_PROMPT_VERSION,
            "truncated": False,
            "parse_error": "",
            "rows": cached_rows,
        },
    )

    from wxlive.insights import profile

    protected_claim = pw_items[0][1]
    overridden_candidate = {
        "kind": "school",
        "entity": "培文外国语",
        "claim": protected_claim,
        "anchor": {"session": sess},
    }
    store.save_overrides(
        tmp_path,
        {
            profile.row_identity(overridden_candidate): {
                "status": "confirmed",
                "note": "人工核实按官方口径保留",
                "updated_at": "2026-12-18T00:00:00",
            }
        },
    )

    svc = InsightsService(runner)
    resp = svc.start_build(mode="no_fetch")
    assert resp["ok"] is True
    assert resp["run"]["status"] == "completed"

    published = store.read_published_rows(tmp_path)
    pw_rows = [r for r in published if r["entity"] == "培文外国语"]
    th_rows = [r for r in published if r["entity"] == "天河中学"]
    assert len(pw_rows) == 5
    by_claim = {r["claim"]: r for r in pw_rows}
    assert by_claim[protected_claim]["evidence_level"] == "官方口径"
    assert all(
        r["evidence_level"] == "校方宣讲口播"
        for c, r in by_claim.items()
        if c != protected_claim
    )
    assert len(th_rows) == 1
    assert th_rows[0]["evidence_level"] == "官方口径"
