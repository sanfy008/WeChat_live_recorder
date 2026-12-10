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


def _wait_until_idle(svc: InsightsService, timeout: float = 5.0) -> dict[str, Any]:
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
