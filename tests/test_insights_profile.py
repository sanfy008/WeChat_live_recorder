"""档案生成：确定性、幂等、以及「不编」。

档案层不调 LLM，所以这里的用例都是「同样的输入必须给同样的输出」，
以及「没有 id 支撑的内容不许出现」。
"""

from __future__ import annotations

from wxlive.insights import profile, registry

ENT = registry.Entity(key="华实", prefix="HS", aliases=["华实"])


def _row(claim, attr="定位", numbers=None, session="20261201_080219_x",
         conf="mid", flags=None):
    return {"claim": claim, "attr": attr, "numbers": numbers or [],
            "anchor": {"session": session, "quote": claim},
            "confidence": conf, "evidence_level": "主播自述",
            "flags": flags or []}


def test_assign_ids_is_stable_under_input_order():
    rows = [_row("乙", session="s2"), _row("甲", session="s1")]
    a = profile.assign_ids(rows, "HS")
    b = profile.assign_ids(list(reversed(rows)), "HS")
    assert [(r["id"], r["claim"]) for r in a] == [(r["id"], r["claim"]) for r in b]
    assert [r["id"] for r in a] == ["HS-001", "HS-002"]


def test_conflict_detected_on_disjoint_numbers():
    rows = [_row("华实学费每学期4.2万", attr="费用", numbers=["4.2"]),
            _row("华实学费每学期6万", attr="费用", numbers=["6"])]
    pairs = profile.find_conflicts(rows)
    assert pairs and "数字互斥" in pairs[0][2]


def test_no_conflict_for_same_number():
    rows = [_row("华实学费每学期4.2万", attr="费用", numbers=["4.2"]),
            _row("华实学费每学期4.2万左右", attr="费用", numbers=["4.2"])]
    assert profile.find_conflicts(rows) == []


def test_ambiguous_rows_are_excluded_from_conflict_scan():
    rows = [_row("天河省实第一年遇冷", attr="定位",
                 flags=["ambiguous_alias:天河省实"]),
            _row("天河省实招生火爆", attr="定位")]
    assert profile.find_conflicts(rows) == []


def test_render_has_ids_and_no_unsupported_text():
    rows = profile.assign_ids([
        _row("天河区全科均分第一", attr="成绩", conf="high"),
        _row("可以不住宿", attr="住宿"),
    ], "HS")
    stats = profile.ProfileStats(sessions=1, rows=2, dropped=3,
                                 drop_reasons={"quote_not_found": 3})
    text = profile.render(ENT, rows, stats, uncovered=["20261203_x"])
    assert "[HS-001]" in text and "[HS-002]" in text
    assert "疑似冲突" in text and "启发式" in text
    assert "20261203_x" in text          # 未覆盖场次必须显式列出
    assert "quote_not_found" in text     # 丢弃原因必须显式列出


def test_render_marks_low_confidence():
    rows = profile.assign_ids([_row("好像是这样的", conf="low")], "HS")
    text = profile.render(ENT, rows, profile.ProfileStats(1, 1, 0, {}))
    assert "⚠" in text
    assert "主播自述不确定" in text


def test_dedupe_similar_merges_same_claim_in_one_session():
    rows = [_row("天河华实与黄埔华初对天河女娃差不多，天河略强", session="s1"),
            _row("天河华实与黄埔华初相比，天河略强", session="s1")]
    kept, merged = profile.dedupe_similar(rows)
    assert len(kept) == 1 and len(merged) == 1


def test_dedupe_similar_keeps_same_claim_across_sessions():
    rows = [_row("天河华实与黄埔华初差不多", session="s1"),
            _row("天河华实与黄埔华初差不多", session="s2")]
    kept, merged = profile.dedupe_similar(rows)
    assert len(kept) == 2 and merged == []


def test_dedupe_similar_keeps_different_aspects():
    rows = [_row("华实学费每学期4.2万", attr="费用", session="s1"),
            _row("华实住宿为夜校模式", attr="住宿", session="s1")]
    kept, _ = profile.dedupe_similar(rows)
    assert len(kept) == 2
