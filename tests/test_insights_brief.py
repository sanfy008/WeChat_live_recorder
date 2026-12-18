"""模块 3：自动复盘简报（确定性骨架 / LLM 综合 / Citation 强校验 / 降级）。"""

from __future__ import annotations

import json

from wxlive import postprocess
from wxlive.insights import brief, extract, store, views


def _row(rid, entity, claim, *, attr="成绩", session="20261210_080000_小林小道_stream",
         date="2026-12-10", channel="小林小道", kind="school"):
    return {
        "id": rid,
        "kind": kind,
        "entity": entity,
        "attr": attr,
        "claim": claim,
        "anchor": {
            "session": session,
            "date": date,
            "channel": channel,
            "quote": claim,
        },
        "confidence": "high",
        "evidence_level": "主播自述",
        "flags": [],
    }


def _ctx():
    prev = [
        _row("HF-001", "华附", "华附去年学费4万", attr="费用",
             session="20261201_080000_老胡侃升学_stream",
             date="2026-12-01", channel="老胡侃升学"),
    ]
    cur = [
        prev[0],
        _row("HF-002", "华附", "华附今年学费4.5万", attr="费用",
             session="20261210_080000_小林小道_stream",
             date="2026-12-10", channel="小林小道"),
        _row("HF-003", "华附", "华附均分721", attr="成绩"),
        _row("TMK-001", "密考与点招", "密考窗口12月开启", attr="时间节点", kind="topic"),
    ]
    diff = views.compute_diff(prev, cur)
    return brief.build_brief_context(diff, cur, prev)


def test_build_brief_context_history_valid_ids_and_id_map():
    ctx = _ctx()
    assert set(ctx["valid_ids"]) == {"HF-001", "HF-002", "HF-003", "TMK-001"}
    assert ctx["id_to_row"]["HF-002"]["entity"] == "华附"
    assert ctx["added_total"] == 3
    hist = ctx["entity_history"]
    assert hist["华附"]["prev_count"] == 1
    assert hist["华附"]["status"] == "有更新"
    assert hist["华附"]["latest_prev_claim"] == "华附去年学费4万"
    assert hist["密考与点招"]["prev_count"] == 0
    assert hist["密考与点招"]["status"] == "首次出现"
    assert len(ctx["new_actions"]) == 1
    assert ctx["new_actions"][0]["id"] == "TMK-001"


def test_build_brief_context_respects_max_added():
    prev = []
    cur = [_row(f"HF-{i:03d}", "华附", f"断言{i}") for i in range(1, 8)]
    diff = views.compute_diff(prev, cur)
    ctx = brief.build_brief_context(diff, cur, prev, max_added=3, max_actions=2)
    assert len(ctx["added_rows"]) == 3
    assert ctx["added_total"] == 7
    assert len(ctx["valid_ids"]) == 7


def test_render_deterministic_brief_contains_sections_and_ids():
    ctx = _ctx()
    text = brief.render_deterministic_brief(ctx, prev_label="20261201", cur_label="20261210")
    assert text.startswith("# AI 复盘简报")
    for section in ("## 概览指标", "## 本期新增核心动作与时间节点",
                    "## 新增冲突与分歧", "## 重点实体变化"):
        assert section in text
    assert "[HF-002]" in text
    assert "[TMK-001]" in text
    assert "首次出现" in text and "有更新" in text
    assert "20261201" in text and "20261210" in text


def test_render_deterministic_brief_handles_no_added_rows():
    cur = [_row("HF-001", "华附", "华附均分721")]
    diff = views.compute_diff(cur, cur)
    ctx = brief.build_brief_context(diff, cur, cur)
    text = brief.render_deterministic_brief(ctx)
    assert "本期无新增" in text


def test_generate_ai_brief_success_and_prompt_constraints(monkeypatch):
    captured: dict = {}

    def fake_complete(messages, **kw):
        captured["prompt"] = messages[0]["content"]
        captured["stream"] = kw.get("stream")
        return (
            "# AI 复盘简报\n\n## 一句话总览\n华附学费上调 [HF-002]\n\n"
            "## 本期核心新情报（相对历史）\n- 华附学费4.5万 [HF-002]\n\n"
            "## 口径变化与值得留意的分歧\n- 无\n\n"
            "## 近期招生动作与时间节点提醒\n- 密考12月开启 [TMK-001]\n\n"
            "## 重点学校一句话更新\n- 华附 [HF-003]",
            {"truncated": False, "usage": {}},
            0,
        )

    monkeypatch.setattr(postprocess, "_complete_multi_with_retry", fake_complete)
    ctx = _ctx()
    cfg = extract.LlmConfig("http://fake", "k", "primary-model")
    res = brief.generate_ai_brief(ctx, cfg, prev_label="20261201", cur_label="20261210")

    assert res.mode == "ai"
    assert res.model == "primary-model"
    assert res.citation_ok is True
    assert set(res.cited_ids) == {"HF-002", "TMK-001", "HF-003"}
    assert res.invalid_ids == []
    prompt = captured["prompt"]
    assert captured["stream"] is True
    assert "1500" in prompt
    for header in brief._BRIEF_HEADERS:
        assert header in prompt
    assert "[HF-002]" in prompt


def test_generate_ai_brief_captures_invalid_citation_ids(monkeypatch):
    def fake_complete(messages, **kw):
        return (
            "# AI 复盘简报\n\n## 一句话总览\n编造结论 [BAD-999]\n\n"
            "## 本期核心新情报（相对历史）\n- 华附 [HF-002]",
            {"truncated": False, "usage": {}},
            0,
        )

    monkeypatch.setattr(postprocess, "_complete_multi_with_retry", fake_complete)
    res = brief.generate_ai_brief(
        _ctx(), extract.LlmConfig("http://fake", "k", "m")
    )
    assert res.mode == "ai"
    assert res.citation_ok is False
    assert "BAD-999" in res.invalid_ids
    assert "HF-002" in res.cited_ids
    assert "引用校验警示" in res.text
    assert "[BAD-999]" in res.text


def test_generate_ai_brief_falls_back_on_exception_and_empty(monkeypatch):
    calls = {"n": 0}

    def raise_complete(messages, **kw):
        calls["n"] += 1
        raise RuntimeError("HTTP Error 502: Bad Gateway")

    monkeypatch.setattr(postprocess, "_complete_multi_with_retry", raise_complete)
    ctx = _ctx()
    res = brief.generate_ai_brief(ctx, extract.LlmConfig("http://fake", "k", "m"))
    assert res.mode == "fallback"
    assert res.reason.startswith("llm_error")
    assert res.text.startswith("# AI 复盘简报")
    assert "## 概览指标" in res.text
    assert calls["n"] >= 1

    def empty_complete(messages, **kw):
        return "", {"empty": True, "reasoning_chars": 999, "finish_reason": "length"}, 0

    monkeypatch.setattr(postprocess, "_complete_multi_with_retry", empty_complete)
    res2 = brief.generate_ai_brief(ctx, extract.LlmConfig("http://fake", "k", "m"))
    assert res2.mode == "fallback"
    assert "llm_empty_content" in res2.reason
    assert res2.text.startswith("# AI 复盘简报")


def test_generate_ai_brief_switches_to_fallback_model(monkeypatch):
    called: list[str] = []

    def fake_complete(messages, **kw):
        called.append(kw["model"])
        if kw["model"] == "primary-model":
            raise RuntimeError("HTTP Error 502: Bad Gateway")
        return (
            "# AI 复盘简报\n\n## 一句话总览\n正常 [HF-002]",
            {"truncated": False, "usage": {}},
            0,
        )

    monkeypatch.setattr(postprocess, "_complete_multi_with_retry", fake_complete)
    cfg = extract.LlmConfig(
        "http://fake", "k", "primary-model",
        fallback_models=["fallback-model"], auto_switch=True,
    )
    res = brief.generate_ai_brief(_ctx(), cfg)
    assert res.mode == "ai"
    assert res.model == "fallback-model"
    assert res.switched_from
    assert called == ["primary-model", "fallback-model"]


def test_generate_ai_brief_no_added_rows_short_circuits(monkeypatch):
    called = {"n": 0}

    def fake_complete(messages, **kw):
        called["n"] += 1
        raise AssertionError("无新增断言时不应调用 LLM")

    monkeypatch.setattr(postprocess, "_complete_multi_with_retry", fake_complete)
    cur = [_row("HF-001", "华附", "华附均分721")]
    diff = views.compute_diff(cur, cur)
    ctx = brief.build_brief_context(diff, cur, cur)
    res = brief.generate_ai_brief(ctx, extract.LlmConfig("http://fake", "k", "m"))
    assert res.mode == "fallback"
    assert res.reason == "no_added_rows"
    assert called["n"] == 0


def test_write_brief_persists_latest_dated_and_meta(tmp_path):
    ctx = _ctx()
    res = brief.deterministic_brief_result(ctx, prev_label="20261201", cur_label="20261210")
    meta = brief.write_brief(tmp_path, res, prev_label="20261201", cur_label="20261210",
                             date_label="2026-12-15")
    root = store.root(tmp_path)
    assert (root / "latest_brief.md").read_text(encoding="utf-8").startswith("# AI 复盘简报")
    assert (root / "briefs" / "2026-12-15.md").is_file()
    meta_file = json.loads((root / "brief_meta.json").read_text(encoding="utf-8"))
    assert meta_file["mode"] == "deterministic"
    assert meta_file["brief_date"] == "2026-12-15"
    assert meta["added_rows"] == 3


def test_validate_brief_citations_ignores_bracketed_dates():
    text = (
        "## 一句话总览\n"
        "- [12-15] 与 [2026-12] 华附有更新 [HF-002]，另外伪造编号 [FAKE-999]。\n"
    )
    check = brief.validate_brief_citations(text, {"HF-002"})
    assert check.cited_ids == ["HF-002", "FAKE-999"]
    assert check.invalid_ids == ["FAKE-999"]
    assert check.citation_ok is False


def test_brief_filters_meta_chatter_actions_and_avoids_cross_snapshot_false_invalid_id():
    prev = [
        _row("ES-025", "二苏", "二苏去年重点班均分710", attr="成绩",
             session="20261201_080000_老胡侃升学_stream", date="2026-12-01"),
    ]
    cur = [
        _row("ES-001", "二苏", "二苏今年重点班均分715", attr="成绩",
             session="20261210_080000_小林小道_stream", date="2026-12-10"),
        _row("PW-001", "培文外国语", "本场直播回应了家长关心的培文外国语招生录取问题。", attr="招生动作",
             session="20261210_080000_小林小道_stream", date="2026-12-10"),
        _row("HF-001", "华附", "华附5月10日举办开放日", attr="招生动作",
             session="20261210_080000_小林小道_stream", date="2026-12-10"),
    ]
    diff = views.compute_diff(prev, cur)
    ctx = brief.build_brief_context(diff, cur, prev)

    # meta-chatter 不进入 new_actions
    assert [r["id"] for r in ctx["new_actions"]] == ["HF-001"]
    assert "本场直播回应了" not in brief.render_deterministic_brief(ctx).split("## 新增冲突与分歧")[0]

    # ES-025 仅在历史快照 prev 中，确定性简报不得将它标成 invalid_ids
    res = brief.deterministic_brief_result(ctx, prev_label="20261201", cur_label="20261210")
    assert "(历史快照 ES-025)" in res.text
    assert res.invalid_ids == []
    assert res.citation_ok is True

