"""模块 3/4 四点闭环集成：service / CLI / server / Web UI。"""

from __future__ import annotations

import io
import json
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from wxlive import postprocess
from wxlive.insights import brief, cli, extract, store
from wxlive.insights.service import InsightsService, _QUICK_DOCS
from wxlive.nas_runner import NasJobRunner
from wxlive.server import create_app


class FakeRunner:
    def __init__(self, base_dir: Path) -> None:
        self.output_dir = base_dir
        self.transcripts_dir = base_dir / "transcripts"
        self.transcripts_dir.mkdir(parents=True, exist_ok=True)
        self._cfg = {
            "endpoint": "http://fake-llm/v1/chat/completions",
            "api_key": "sk-secret",
            "model": "primary-model",
            "fallback_models": ["fallback-model"],
            "effort": "low",
            "auto_switch": True,
            "auto_run": False,
        }

    def get_insights_llm_config(self) -> dict[str, Any]:
        return dict(self._cfg)

    def set_on_job_completed(self, callback: Any) -> None:
        self.on_job_completed_cb = callback


def _write_transcript(transcripts_dir: Path, session: str, digest: str) -> None:
    d = transcripts_dir / session
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{session}.md").write_text(f"# AI 整理要点\n\n{digest}\n", encoding="utf-8")


def _extract_response() -> tuple[str, dict, int]:
    rows = [
        {
            "kind": "school",
            "entity": "华附",
            "entity_raw": "华附",
            "attr": "费用",
            "sub_topic": "学费",
            "section": "## 华附",
            "claim": "华附学费每学期4.5万",
            "numbers": ["4.5"],
            "period": "今年",
            "evidence_level": "主播自述",
            "confidence": "high",
            "quote": "华附学费每学期4.5万",
        }
    ]
    return json.dumps(rows, ensure_ascii=False), {"truncated": False, "usage": {}}, 0


def test_service_auto_brief_closure_quick_docs_index_zip_and_no_fetch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = "20261210_080000_小林小道_stream"
    runner = FakeRunner(tmp_path)
    _write_transcript(runner.transcripts_dir, session, "## 华附\n- 华附学费每学期4.5万。")
    svc = InsightsService(runner)

    calls: list[str] = []

    def fake_complete(messages, **kw):
        prompt = str(messages[0].get("content") or "")
        calls.append(kw.get("label", ""))
        if "复盘简报" in prompt:
            return (
                "# AI 复盘简报\n\n## 一句话总览\n华附学费4.5万 [HF-001]",
                {"truncated": False, "usage": {}},
                0,
            )
        return _extract_response()

    monkeypatch.setattr(postprocess, "_complete_multi_with_retry", fake_complete)
    monkeypatch.setattr(extract.time, "sleep", lambda *_: None)

    svc.start_build(mode="incremental", gap_seconds=0.0)
    deadline = datetime.now().timestamp() + 10
    while svc.get_run_state()["status"] == "running" and datetime.now().timestamp() < deadline:
        pass
    assert svc.get_run_state()["status"] == "completed"

    root = store.root(tmp_path)
    assert (root / "latest_brief.md").is_file()
    assert (root / "brief_meta.json").is_file()
    today = datetime.now().strftime("%Y-%m-%d")
    assert (root / "briefs" / f"{today}.md").is_file()
    meta = json.loads((root / "brief_meta.json").read_text(encoding="utf-8"))
    assert meta["mode"] in ("ai", "fallback")

    # _QUICK_DOCS / list_documents / read_document / INDEX.md / export_zip 四点闭环
    quick_names = [name for name, _ in _QUICK_DOCS]
    assert "latest_brief" in quick_names
    quick = {d["name"]: d for d in svc.list_documents()["quick"]}
    assert quick["latest_brief"]["exists"] is True
    doc = svc.read_document("quick", "latest_brief")
    assert doc["content"].startswith("# AI 复盘简报")
    index_text = (root / "INDEX.md").read_text(encoding="utf-8")
    assert "latest_brief.md" in index_text
    zip_bytes, _ = svc.export_zip()
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        names = set(zf.namelist())
    assert "latest_brief.md" in names
    assert "brief_meta.json" in names
    assert f"briefs/{today}.md" in names

    # no_fetch 仅刷新确定性骨架，不调用 LLM
    calls.clear()

    def no_llm(*a, **kw):
        raise AssertionError("no_fetch 不应调用 LLM")

    monkeypatch.setattr(postprocess, "_complete_multi_with_retry", no_llm)
    svc.start_build(mode="no_fetch")
    meta2 = json.loads((root / "brief_meta.json").read_text(encoding="utf-8"))
    assert meta2["mode"] == "deterministic"
    assert calls == []


def test_service_generate_brief_ai_and_ask_methods(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = "20261210_080000_小林小道_stream"
    runner = FakeRunner(tmp_path)
    _write_transcript(runner.transcripts_dir, session, "## 华附\n- 华附学费每学期4.5万。")
    svc = InsightsService(runner)

    def fake_complete(messages, **kw):
        prompt = str(messages[0].get("content") or "")
        if "知识库问答" in prompt:
            return ("华附学费每学期4.5万 [HF-001]", {"truncated": False, "usage": {}}, 0)
        if "复盘简报" in prompt:
            return (
                "# AI 复盘简报\n\n## 一句话总览\n华附学费4.5万 [HF-001]",
                {"truncated": False, "usage": {}},
                0,
            )
        return _extract_response()

    monkeypatch.setattr(postprocess, "_complete_multi_with_retry", fake_complete)
    monkeypatch.setattr(extract.time, "sleep", lambda *_: None)
    svc.start_build(mode="incremental", gap_seconds=0.0)
    deadline = datetime.now().timestamp() + 10
    while svc.get_run_state()["status"] == "running" and datetime.now().timestamp() < deadline:
        pass

    rows = store.read_published_rows(tmp_path)
    rid = rows[0]["id"]
    assert rid

    res = svc.generate_brief(use_llm=True)
    assert res["ok"] is True
    assert res["mode"] == "ai"
    assert res["model"] == "primary-model"

    # ask：LLM 不可用时降级证据清单
    ans = svc.ask("华附学费多少", limit=10, use_llm=False)
    assert ans["fallback"] is True
    assert ans["citations"]
    assert "华附学费每学期4.5万" in ans["answer"]
    with pytest.raises(ValueError):
        svc.ask("   ")


def test_cli_brief_and_ask_no_llm(tmp_path: Path, capsys) -> None:
    root = store.root(tmp_path)
    root.mkdir(parents=True, exist_ok=True)
    rows = [
        {
            "id": "HF-001",
            "kind": "school",
            "entity": "华附",
            "attr": "费用",
            "claim": "华附学费每学期4.5万",
            "anchor": {
                "session": "20261210_080000_小林小道_stream",
                "date": "2026-12-10",
                "channel": "小林小道",
                "quote": "华附学费每学期4.5万",
            },
            "confidence": "high",
            "evidence_level": "主播自述",
            "flags": [],
        }
    ]
    (root / "all_assertions.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
        encoding="utf-8",
    )

    rc = cli.main(["brief", "--data-dir", str(tmp_path), "--no-llm"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "mode=deterministic" in out
    assert (root / "latest_brief.md").is_file()

    rc2 = cli.main(["ask", "华附学费多少", "--data-dir", str(tmp_path), "--no-llm"])
    assert rc2 == 0
    out2 = capsys.readouterr().out
    assert "HF-001" in out2
    assert "华附学费每学期4.5万" in out2


class _NoopEngine:
    def transcribe(self, audio, sample_rate=16000):
        return []


def test_server_brief_and_ask_routes_and_ui(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = store.root(tmp_path)
    root.mkdir(parents=True, exist_ok=True)
    rows = [
        {
            "id": "HF-001",
            "kind": "school",
            "entity": "华附",
            "attr": "费用",
            "claim": "华附学费每学期4.5万",
            "anchor": {
                "session": "20261210_080000_小林小道_stream",
                "date": "2026-12-10",
                "channel": "小林小道",
                "quote": "华附学费每学期4.5万",
            },
            "confidence": "high",
            "evidence_level": "主播自述",
            "flags": [],
        }
    ]
    (root / "all_assertions.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
        encoding="utf-8",
    )
    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _NoopEngine())
    try:
        app = create_app(runner=runner)
        with TestClient(app) as client:
            html = client.get("/").text
            assert "ins-ask-input" in html
            assert "askInsights" in html
            assert "generateInsightsBrief" in html
            assert "ins-brief-btn" in html

            r_brief = client.post("/api/insights/brief", json={"use_llm": False})
            assert r_brief.status_code == 200, r_brief.text
            body = r_brief.json()
            assert body["ok"] is True
            assert body["mode"] == "deterministic"

            r_ask = client.post(
                "/api/insights/ask",
                json={"question": "华附学费多少", "limit": 10, "use_llm": False},
            )
            assert r_ask.status_code == 200, r_ask.text
            ask_j = r_ask.json()
            assert ask_j["fallback"] is True
            assert ask_j["citations"]
            assert "华附学费每学期4.5万" in ask_j["answer"]

            r_empty = client.post(
                "/api/insights/ask",
                json={"question": "   ", "limit": 10, "use_llm": False},
            )
            assert r_empty.status_code == 400
    finally:
        runner.shutdown()
