"""模块 4：跨场 Ask 问答（检索排序 / 无匹配短路 / Citation 校验 / 降级）。"""

from __future__ import annotations

import json
from pathlib import Path

from wxlive import postprocess
from wxlive.insights import ask, registry, store


def _row(rid, entity, claim, *, attr="费用", date="2026-12-10",
         channel="小林小道", session=None, kind="school"):
    session = session or f"{date.replace('-', '')}_080000_{channel}_stream"
    return {
        "id": rid,
        "kind": kind,
        "entity": entity,
        "attr": attr,
        "sub_topic": attr,
        "claim": claim,
        "anchor": {
            "session": session,
            "date": date,
            "channel": channel,
            "quote": claim,
            "transcript_ts": "12:34-13:00",
        },
        "confidence": "high",
        "evidence_level": "主播自述",
        "flags": [],
    }


def _resolver():
    return registry.build_resolver(include_lexicon_tail=False)


def _seed(tmp_path: Path, rows: list[dict]) -> None:
    root = store.root(tmp_path)
    root.mkdir(parents=True, exist_ok=True)
    (root / "all_assertions.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
        encoding="utf-8",
    )


ROWS = [
    _row("HF-001", "华附", "华附学费每学期4.5万", attr="费用", date="2026-12-10"),
    _row("HF-002", "华附", "华附学费去年4万", attr="费用", date="2026-12-01"),
    _row("HF-003", "华附", "华附提供住宿", attr="住宿", date="2026-12-10"),
    _row("ZX-001", "执信", "执信学费每学期3万", attr="费用", date="2026-12-10"),
    _row("TMK-001", "密考与点招", "密考窗口12月开启", attr="时间节点",
         kind="topic", date="2026-12-10"),
]


def test_retrieve_assertions_entity_alias_and_attribute_ranking():
    res = ask.retrieve_assertions("华附学费怎么样", ROWS, _resolver(), limit=10)
    ids = [r["id"] for r in res]
    assert ids[0] == "HF-001"
    assert "ZX-001" not in ids  # 不同实体且未提及其属性，不应混入
    assert "HF-003" in ids  # 同实体但住宿属性弱于学费，仍可召回

    # 别名命中：华南师大附中 -> 华附
    res2 = ask.retrieve_assertions("华南师大附中今年学费多少", ROWS, _resolver(), limit=5)
    assert res2 and res2[0]["id"] == "HF-001"


def test_retrieve_assertions_multi_session_diversity():
    rows = [
        _row("HF-001", "华附", "华附学费4.5万", attr="费用", date="2026-12-10"),
        _row("HF-002", "华附", "华附学费4.5万补充", attr="费用", date="2026-12-10"),
        _row("HF-003", "华附", "华附学费4.2万", attr="费用", date="2026-11-01"),
    ]
    res = ask.retrieve_assertions("华附学费变化", rows, _resolver(), limit=2)
    dates = {r["anchor"]["date"] for r in res}
    assert dates == {"2026-12-10", "2026-11-01"}, "不同日期的断言应优先覆盖"


def test_retrieve_assertions_no_match_returns_empty():
    assert ask.retrieve_assertions("zzzz qqqq", ROWS, _resolver()) == []
    assert ask.retrieve_assertions("", ROWS, _resolver()) == []
    assert ask.retrieve_assertions("华附学费", [], _resolver()) == []


def test_ask_no_match_short_circuits_without_llm(tmp_path, monkeypatch):
    _seed(tmp_path, ROWS)

    def boom(*a, **kw):
        raise AssertionError("无匹配时不应调用 LLM")

    monkeypatch.setattr(postprocess, "_complete_multi_with_retry", boom)
    res = ask.ask_knowledge_base("zzzz qqqq", tmp_path, None, limit=10)
    assert res.answer == "当前知识库未检索到与该问题相关的已验证记录。"
    assert res.citations == []
    assert res.matched_count == 0
    assert res.fallback is False


def test_ask_success_citations_and_invalid_ids(tmp_path, monkeypatch):
    _seed(tmp_path, ROWS)

    def fake_complete(messages, **kw):
        return (
            "华附学费每学期4.5万 [HF-001]；去年为4万 [HF-002]。",
            {"truncated": False, "usage": {}},
            0,
        )

    monkeypatch.setattr(postprocess, "_complete_multi_with_retry", fake_complete)
    from wxlive.insights import extract

    cfg = extract.LlmConfig("http://fake", "k", "primary-model")
    res = ask.ask_knowledge_base("华附学费变化", tmp_path, cfg, limit=10)
    assert res.fallback is False
    assert res.model == "primary-model"
    assert res.invalid_ids == []
    assert res.matched_count >= 2
    assert {c["id"] for c in res.citations} == {"HF-001", "HF-002"}
    first = res.citations[0]
    for key in ("id", "entity", "attr", "date", "channel", "claim", "quote", "session", "time"):
        assert key in first

    def bad_complete(messages, **kw):
        return (
            "编造结论 [BAD-999] 与真实结论 [HF-001]。",
            {"truncated": False, "usage": {}},
            0,
        )

    monkeypatch.setattr(postprocess, "_complete_multi_with_retry", bad_complete)
    res2 = ask.ask_knowledge_base("华附学费变化", tmp_path, cfg, limit=10)
    assert "BAD-999" in res2.invalid_ids
    assert "引用校验警示" in res2.answer


def test_ask_llm_failure_and_no_llm_degrade_to_evidence(tmp_path, monkeypatch):
    _seed(tmp_path, ROWS)

    def raise_complete(messages, **kw):
        raise RuntimeError("HTTP Error 502: Bad Gateway")

    monkeypatch.setattr(postprocess, "_complete_multi_with_retry", raise_complete)
    from wxlive.insights import extract

    cfg = extract.LlmConfig("http://fake", "k", "primary-model")
    res = ask.ask_knowledge_base("华附学费", tmp_path, cfg, limit=10)
    assert res.fallback is True
    assert res.citations
    assert "HF-001" in res.answer
    assert res.matched_count >= 1

    res2 = ask.ask_knowledge_base("华附学费", tmp_path, None, limit=10)
    assert res2.fallback is True
    assert res2.citations
    assert "HF-001" in res2.answer


def test_ask_empty_content_degrades(tmp_path, monkeypatch):
    _seed(tmp_path, ROWS)

    def empty_complete(messages, **kw):
        return "", {"empty": True, "reasoning_chars": 100, "finish_reason": "length"}, 0

    monkeypatch.setattr(postprocess, "_complete_multi_with_retry", empty_complete)
    from wxlive.insights import extract

    res = ask.ask_knowledge_base(
        "华附学费", tmp_path, extract.LlmConfig("http://fake", "k", "m"), limit=10
    )
    assert res.fallback is True
    assert "llm_empty_content" in res.answer
    assert res.citations
