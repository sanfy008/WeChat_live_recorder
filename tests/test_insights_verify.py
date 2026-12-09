"""断言校验：重点在**该拒的要拒**。

每条正向用例都配一条反向用例——一个什么都放行的校验器等于没有。
"""

from __future__ import annotations

from wxlive.insights import registry, verify

ENT = registry.Entity(key="华实", prefix="HS", aliases=["华实", "天河华实"],
                      exclude=["黄埔华实", "黄埔华实初"])

SOURCE = (
    "## 定位与口碑\n"
    "- 天河华实 — 天河区全科均分第一；择优率约70，均分第一不等于比天省好。\n"
    "- 华实可以不住宿；住宿生走「夜校模式」，下午 5 点到晚上 9 点半。\n"
    "- 黄埔华初/黄埔华实 — 同一所；分层可达A。\n"
)


def _row(quote, claim="天河华实均分第一", attr="成绩", numbers=None):
    return {"claim": claim, "attr": attr, "numbers": numbers or [],
            "anchor": {"session": "s1", "quote": quote},
            "confidence": "high", "evidence_level": "主播自述"}


def test_quote_verbatim_passes():
    res = verify.check_row(_row("天河华实 — 天河区全科均分第一"), SOURCE, ENT)
    assert res.ok and res.flags == []


def test_quote_with_only_whitespace_diff_is_repaired():
    # 模型把换行/空格改了，但不是编造：修回原文并打标
    res = verify.check_row(_row("天河华实—天河区全科均分第一"), SOURCE, ENT)
    assert res.ok
    assert "quote_repaired" in res.flags
    assert res.quote == "天河华实 — 天河区全科均分第一"


def test_paraphrased_quote_is_rejected():
    res = verify.check_row(_row("天河华实是全区均分第一名"), SOURCE, ENT)
    assert not res.ok and res.reason == "quote_not_found"


def test_excluded_school_is_rejected_even_though_it_contains_alias():
    # 「黄埔华实」里含「华实」，但它不是天河华实——这是试点真实踩过的坑
    res = verify.check_row(_row("黄埔华初/黄埔华实 — 同一所"), SOURCE, ENT)
    assert not res.ok and res.reason == "excluded_alias"


def test_quote_without_entity_name_is_rejected():
    res = verify.check_row(_row("下午 5 点到晚上 9 点半"), SOURCE, ENT)
    assert not res.ok and res.reason == "entity_not_in_quote"


def test_number_must_appear_verbatim_in_quote():
    bad = _row("天河华实 — 天河区全科均分第一", numbers=["721"])
    res = verify.check_row(bad, SOURCE, ENT)
    assert not res.ok and res.reason == "number_not_in_quote"


def test_number_inside_quote_passes():
    src = SOURCE + "- 天河华实 25年重点班均分721。\n"
    res = verify.check_row(_row("天河华实 25年重点班均分721", numbers=["721"]), src, ENT)
    assert res.ok


def test_bad_attr_is_rejected():
    res = verify.check_row(_row("天河华实 — 天河区全科均分第一", attr="瞎写"), SOURCE, ENT)
    assert not res.ok and res.reason == "bad_attr"


def test_ambiguous_alias_is_kept_but_flagged():
    ent = registry.Entity(key="天省", prefix="TS", aliases=["天省"],
                          ambiguous=["天河省实"])
    src = "- 天河省实第一年遇冷，摇号没满。\n"
    res = verify.check_row(_row("天河省实第一年遇冷", claim="天河省实第一年遇冷",
                                attr="定位"), src, ent)
    assert res.ok
    assert any(f.startswith("ambiguous_alias") for f in res.flags)


def test_batch_reports_every_drop_with_reason():
    rows = [
        _row("天河华实 — 天河区全科均分第一"),
        _row("下午 5 点到晚上 9 点半"),          # entity_not_in_quote
        _row("这句话原文里根本没有"),             # quote_not_found
    ]
    kept, dropped = verify.check_rows(rows, SOURCE, ENT)
    assert len(kept) == 1 and len(dropped) == 2
    assert {d["reason"] for d in dropped} == {"entity_not_in_quote", "quote_not_found"}
    assert all("row" in d for d in dropped)
