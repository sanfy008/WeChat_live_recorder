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


# ---- 双轴 check_full_row / check_full_rows 与消歧/换算/区间新用例 ----


def _resolver():
    return registry.build_resolver(include_lexicon_tail=False)


def _full_row(
    entity,
    quote,
    *,
    claim="天河华实均分第一",
    attr="成绩",
    kind=None,
    numbers=None,
    period=None,
):
    row = {
        "entity": entity,
        "claim": claim,
        "attr": attr,
        "numbers": numbers or [],
        "period": period,
        "anchor": {"session": "s1", "quote": quote},
        "confidence": "high",
        "evidence_level": "主播自述",
    }
    if kind is not None:
        row["kind"] = kind
    return row


def test_full_school_disambiguation_huangpu_huashi_vs_huashi():
    r = _resolver()
    # 正确归属到 黄埔华实
    res_ok = verify.check_full_row(
        _full_row("黄埔华实", "黄埔华初/黄埔华实 — 同一所；分层可达A。", claim="黄埔华实分层可达A", attr="定位"),
        SOURCE,
        r,
    )
    assert res_ok.ok
    assert res_ok.entity_key == "黄埔华实"
    assert res_ok.kind == "school"

    # 误归属到 华实 必须拒收
    res_bad = verify.check_full_row(
        _full_row("华实", "黄埔华初/黄埔华实 — 同一所；分层可达A。", claim="华实分层可达A", attr="定位"),
        SOURCE,
        r,
    )
    assert not res_bad.ok and res_bad.reason == "excluded_alias"


def test_full_school_disambiguation_baisheng_vs_shengshi():
    r = _resolver()
    src = "- 白云省实今年开放日招生，不是省实本部。\n"
    res_ok = verify.check_full_row(
        _full_row("白云省实", "白云省实今年开放日招生", claim="白云省实今年开放日招生", attr="招生动作"),
        src,
        r,
    )
    assert res_ok.ok and res_ok.entity_key == "白省"

    res_bad = verify.check_full_row(
        _full_row("省实", "白云省实今年开放日招生", claim="省实今年开放日招生", attr="招生动作"),
        src,
        r,
    )
    assert not res_bad.ok and res_bad.reason == "excluded_alias"


def test_full_school_ambiguous_tianhe_shengshi_flagged():
    r = _resolver()
    src = "- 天河省实第一年遇冷，摇号没满。\n"
    res = verify.check_full_row(
        _full_row("天河省实", "天河省实第一年遇冷，摇号没满。", claim="天河省实第一年遇冷", attr="定位"),
        src,
        r,
    )
    assert res.ok
    assert res.entity_key == "天省"
    assert "ambiguous_alias:天河省实" in res.flags


def test_full_long_tail_dynamic_school():
    r = _resolver()
    src = "- 星河实验青云校区今年新开实验班。\n"
    res_ok = verify.check_full_row(
        _full_row("星河实验青云校区", "星河实验青云校区今年新开实验班。", claim="星河实验青云校区新开实验班", attr="班型"),
        src,
        r,
    )
    assert res_ok.ok and res_ok.entity_key == "星河实验青云校区"

    res_missing = verify.check_full_row(
        _full_row("另一所长尾学校", "今年新开实验班。", claim="另一所长尾学校新开实验班", attr="班型"),
        "- 今年新开实验班。\n",
        r,
    )
    assert not res_missing.ok and res_missing.reason == "entity_not_in_quote"


def test_full_topic_verification_and_inference():
    r = _resolver()
    src = "- 今年第一梯度线大概在700—710分之间，指标到校竞争更激烈。\n"
    # 省略 kind 时从 TOPIC_ATTRS 自动推断为 topic；quote 无需包含“中招与出口趋势”字面
    res = verify.check_full_row(
        _full_row(
            "中招与出口趋势",
            "今年第一梯度线大概在700—710分之间，指标到校竞争更激烈。",
            claim="今年第一梯度线在700到710分之间",
            attr="趋势判断",
        ),
        src,
        r,
    )
    assert res.ok
    assert res.kind == "topic"
    assert res.entity_key == "中招与出口趋势"
    assert "topic_weak_keyword" not in res.flags

    # 标准专题但 quote+claim 未命中关键词时保留并打标 topic_weak_keyword
    weak_src = "- 今年整体形势比较微妙，家长都在观望。\n"
    res_weak = verify.check_full_row(
        _full_row(
            "中招与出口趋势",
            "今年整体形势比较微妙，家长都在观望。",
            claim="家长对今年整体形势保持观望",
            attr="趋势判断",
            kind="topic",
        ),
        weak_src,
        r,
    )
    assert res_weak.ok
    assert "topic_weak_keyword" in res_weak.flags

    # topic 轴使用 school attr 必须拒收
    res_bad_attr = verify.check_full_row(
        _full_row(
            "中招与出口趋势",
            "今年第一梯度线大概在700—710分之间",
            claim="第一梯度线在700到710分",
            attr="成绩",
            kind="topic",
        ),
        src,
        r,
    )
    assert not res_bad_attr.ok and res_bad_attr.reason == "bad_attr"

    # 未知 topic 拒收
    res_unknown = verify.check_full_row(
        _full_row(
            "火星升学专题",
            "今年整体形势比较微妙，家长都在观望。",
            claim="火星升学专题情况不明",
            attr="政策规则",
            kind="topic",
        ),
        weak_src,
        r,
    )
    assert not res_unknown.ok and res_unknown.reason == "unknown_topic"


def test_full_number_unit_conversion_and_range_and_fabrication():
    r = _resolver()
    src_tuition = "- 天河华实每年学费44300元，住宿费另外算。\n"
    # 1) check_row 默认严格模式：4.43 对 44300 拒收
    strict_res = verify.check_row(
        _row("天河华实每年学费44300元", claim="华实每年学费4.43万", attr="费用", numbers=["4.43"]),
        src_tuition,
        ENT,
    )
    assert not strict_res.ok and strict_res.reason == "number_not_in_quote"

    # 2) check_full_row 允许单位换算并打标：4.43 / 4.43万 <-> 44300
    res_wan = verify.check_full_row(
        _full_row("华实", "天河华实每年学费44300元", claim="华实学费4.43万", attr="费用", numbers=["4.43"]),
        src_tuition,
        r,
    )
    assert res_wan.ok and "number_unit_converted" in res_wan.flags

    src_wan = "- 天河华实每年学费44.3万元，包含部分杂费。\n"
    res_raw = verify.check_full_row(
        _full_row("华实", "天河华实每年学费44.3万元", claim="华实学费443000元", attr="费用", numbers=["443000"]),
        src_wan,
        r,
    )
    assert res_raw.ok and "number_unit_converted" in res_raw.flags

    src_qian = "- 天河华实住宿费每年3500元左右。\n"
    res_qian = verify.check_full_row(
        _full_row("华实", "天河华实住宿费每年3500元左右", claim="华实住宿费3.5千元", attr="住宿", numbers=["3.5千"]),
        src_qian,
        r,
    )
    assert res_qian.ok and "number_unit_converted" in res_qian.flags

    # 10 倍量级错误（4.43 vs 443000）不得误放行
    src_443k = "- 天河华实三年总费用443000元。\n"
    res_10x_err = verify.check_full_row(
        _full_row("华实", "天河华实三年总费用443000元", claim="华实费用4.43万", attr="费用", numbers=["4.43"]),
        src_443k,
        r,
    )
    assert not res_10x_err.ok and res_10x_err.reason == "number_not_in_quote"

    # 3) 区间取值与端点打标（710 / 705 取自 700—710）
    src_range = "- 执信今年第一梯度参考线700—710分。\n"
    res_bound = verify.check_full_row(
        _full_row("执信", "执信今年第一梯度参考线700—710分", claim="执信参考线710分", attr="门槛", numbers=["710"]),
        src_range,
        r,
    )
    assert res_bound.ok and "number_from_range" in res_bound.flags

    res_mid = verify.check_full_row(
        _full_row("执信", "执信今年第一梯度参考线700—710分", claim="执信参考线约705分", attr="门槛", numbers=["705"]),
        src_range,
        r,
    )
    assert res_mid.ok and "number_from_range" in res_mid.flags

    # 原样写出整个区间时不打 number_from_range
    res_full_range = verify.check_full_row(
        _full_row("执信", "执信今年第一梯度参考线700—710分", claim="执信参考线700—710分", attr="门槛", numbers=["700—710"]),
        src_range,
        r,
    )
    assert res_full_range.ok and "number_from_range" not in res_full_range.flags

    # 4) 真正编造的数字必须拒收
    res_fake = verify.check_full_row(
        _full_row("执信", "执信今年第一梯度参考线700—710分", claim="执信参考线999分", attr="门槛", numbers=["999"]),
        src_range,
        r,
    )
    assert not res_fake.ok and res_fake.reason == "number_not_in_quote"


def test_full_target_year_and_batch_output():
    r = _resolver()
    src = (
        "- 天河华实25年重点班均分721。\n"
        "- 执信每次考试扣12分算正常。\n"
        "- 编造的一条断言。\n"
    )
    rows = [
        _full_row("天河华实", "天河华实25年重点班均分721", claim="华实25年重点班均分721", attr="成绩", numbers=["721"], period="25年"),
        _full_row("执信", "执信每次考试扣12分算正常", claim="执信考试扣12分正常", attr="管理风格", numbers=["12"], period="12分"),
        _full_row("华实", "原文根本没有这句话", claim="无中生有的断言", attr="定位"),
    ]
    kept, dropped = verify.check_full_rows(rows, src, r)
    assert len(kept) == 2 and len(dropped) == 1
    assert dropped[0]["reason"] == "quote_not_found"

    assert kept[0]["entity"] == "华实"
    assert kept[0]["kind"] == "school"
    assert kept[0]["target_year"] == "2025"
    assert kept[0]["anchor"]["quote"] == "天河华实25年重点班均分721"

    assert kept[1]["entity"] == "执信"
    assert kept[1]["target_year"] is None


def test_max_quote_chars_140_boundary():
    r = _resolver()
    q130 = "天河华实" + "很不错" * 42  # 4 + 126 = 130 chars
    q141 = "天河华实" + "很不错" * 45 + "啊" * 2  # 4 + 135 + 2 = 141 chars
    src = f"- {q130}\n- {q141}\n"

    res_130 = verify.check_full_row(_full_row("华实", q130, claim="天河华实评价不错", attr="定位"), src, r)
    assert res_130.ok

    res_141 = verify.check_full_row(_full_row("华实", q141, claim="天河华实评价不错", attr="定位"), src, r)
    assert not res_141.ok and res_141.reason == "quote_too_long"


def test_dedicated_school_heading_anchoring_and_multi_school_rejection():
    """专属单校标题下的要点允许继承标题校名；多校合讲/排除校/正文提他校一律拒收。"""
    r = _resolver()
    src = (
        "### 1. 天河中学介绍\n"
        "- 老牌公办、免学费、较保守；无分班考，校内290有望进重点班。\n"
        "- 但清湾近期也在收简历。\n"
        "\n"
        "### 2. 家长问答：华实与天省\n"
        "- 费用约4.2万/学期，三年约30万。\n"
        "\n"
        "### 3. 黄埔华实介绍\n"
        "- 宿位充足，学费34000元/学期。\n"
    )
    # 专属单校标题：放行并打 section_heading_anchored 标记
    res_ok = verify.check_full_row(
        _full_row("天河中学", "老牌公办、免学费、较保守；无分班考，校内290有望进重点班。",
                  claim="天河中学免学费，校内290有望进重点班", attr="费用", numbers=["290"]),
        src, r,
    )
    assert res_ok.ok and "section_heading_anchored" in res_ok.flags

    # 专属标题下但 quote 本身提了其他学校（清湾）：严禁继承给天河中学
    res_other = verify.check_full_row(
        _full_row("天河中学", "但清湾近期也在收简历。", claim="天河中学近期在收简历", attr="招生动作"),
        src, r,
    )
    assert not res_other.ok and res_other.reason == "entity_not_in_quote"

    # 多校合讲标题：严禁继承
    res_multi = verify.check_full_row(
        _full_row("天省", "费用约4.2万/学期，三年约30万。", claim="天省学费4.2万/学期", attr="费用"),
        src, r,
    )
    assert not res_multi.ok and res_multi.reason == "entity_not_in_quote"

    # 排除校标题（黄埔华实）：严禁继承给华实
    res_excl = verify.check_full_row(
        _full_row("华实", "宿位充足，学费34000元/学期。", claim="华实学费34000元/学期", attr="费用"),
        src, r,
    )
    assert not res_excl.ok and res_excl.reason == "entity_not_in_quote"


# ---------- 2026-12-11 审计修正：数字看整段、实体认原始叫法 ----------
#
# 背景：3161 条断言里有 480 条（13%）在抽取阶段被丢弃，抽样核实发现
#   - number_not_in_quote 44 条：quote 在句中截断，数字在紧随的同一段里 → 误杀；
#   - entity_not_in_quote 65 条：其中 36 条是「十六妹」这类直播叫法，
#     归一后成了「十六中」，标准名当然不在 quote 里 → 误杀。
# 放宽后仍然要求原文子串命中，只是把「哪段原文算原文」从 quote 扩到整段。


def test_number_in_same_paragraph_is_recovered_by_context():
    r = _resolver()
    src = ("- 天河中学 — 老牌公办，无分班考看校内。\n"
           "- 天河中学23年最高787分，普高率不超过70%。\n")
    row = _full_row("天河中学", "- 天河中学 — 老牌公办，无分班考看校内。",
                    claim="天河中学23年最高787分", attr="成绩", numbers=["787"])
    res = verify.check_full_row(row, src, r)
    assert res.ok
    assert "number_in_context" in res.flags


def test_number_absent_from_whole_paragraph_is_still_rejected():
    r = _resolver()
    src = ("- 天河中学 — 老牌公办，无分班考看校内。\n"
           "- 天河中学23年最高787分，普高率不超过70%。\n")
    row = _full_row("天河中学", "- 天河中学 — 老牌公办，无分班考看校内。",
                    claim="天河中学23年最高999分", attr="成绩", numbers=["999"])
    res = verify.check_full_row(row, src, r)
    assert not res.ok
    assert res.reason == "number_not_in_quote"


def test_raw_alias_in_quote_is_accepted():
    """直播里叫「十六妹」，归一成「十六中」；原文只有叫法，也应算可核验。"""
    r = _resolver()
    src = "- 十六妹是越秀优秀学校，属二线梯度，加工能力抵准一线。\n"
    row = _full_row("十六中", "- 十六妹是越秀优秀学校，属二线梯度",
                    claim="十六妹是越秀优秀学校，属二线梯度", attr="定位")
    row["entity_raw"] = "十六妹"
    res = verify.check_full_row(row, src, r)
    assert res.ok, res.reason
    assert "raw_alias_in_quote" in res.flags


def test_entity_absent_without_raw_alias_is_still_rejected():
    r = _resolver()
    src = "- 越秀区整体生源不错，家长普遍比较配合。\n"
    row = _full_row("十六中", "- 越秀区整体生源不错，家长普遍比较配合",
                    claim="越秀区整体生源不错，家长普遍比较配合", attr="定位")
    row["entity_raw"] = "越秀区"
    res = verify.check_full_row(row, src, r)
    assert not res.ok
    assert res.reason in ("entity_not_in_quote", "unknown_entity")


# ---------- quote 重锚定（零 token 救回改写过的引用） ----------


def test_relocate_quote_finds_unique_sentence():
    src = ("- 天河中学 — 老牌公办，无分班考看校内。\n"
           "- 天河中学23年最高787分，普高率不超过70%，约30%没高中读。\n")
    row = {"claim": "天河中学23年最高787分，普高率不超过70%",
           "numbers": ["787", "70%"], "entity_raw": "天河中学", "entity": "天河中学"}
    got = verify.relocate_quote(row, src)
    assert got is not None and "787" in got and "天河中学" in got


def test_relocate_quote_refuses_when_number_absent():
    """宁可漏，不可错锚：数字在原文里没有，就不许重锚。"""
    src = "- 天河中学 — 老牌公办，无分班考看校内。\n"
    row = {"claim": "天河中学23年最高999分", "numbers": ["999"],
           "entity_raw": "天河中学", "entity": "天河中学"}
    assert verify.relocate_quote(row, src) is None


def test_relocated_row_passes_with_flag():
    r = _resolver()
    src = "- 天河中学23年最高787分，普高率不超过70%。\n"
    row = _full_row("天河中学", "天河中学23年最高787分，普高率不超过70%",
                    claim="天河中学23年最高787分", attr="成绩", numbers=["787"])
    row["quote_relocated"] = True
    res = verify.check_full_row(row, src, r)
    assert res.ok and "quote_relocated" in res.flags


def test_relocate_quote_rejects_numberless_low_overlap_and_accepts_high_overlap():
    """无数字断言即使只有一条候选句，重叠度低于 0.35 也必须拒收；高重叠改写可放行。"""
    src = "- 华附2026年校园开放日安排在5月10日，上午8点半开始入场参观。\n"
    hallucinated = {
        "claim": "华附今年全面取消点招",
        "numbers": [],
        "entity_raw": "华附",
        "entity": "华附",
    }
    assert verify.relocate_quote(hallucinated, src) is None

    paraphrase_src = "- 华附今年住宿条件很好，宿舍配备独立卫浴和空调。\n"
    paraphrase = {
        "claim": "华附今年住宿条件很好，宿舍有独立卫浴",
        "numbers": [],
        "entity_raw": "华附",
        "entity": "华附",
    }
    got = verify.relocate_quote(paraphrase, paraphrase_src)
    assert got == "华附今年住宿条件很好，宿舍配备独立卫浴和空调"


def test_relocate_quote_number_boundary_prevents_substring_collision():
    """数字必须遵守边界：'3' 不得误命中 '2023'/'30%'/'3.5万'/'4.3万'，但能命中 '3个'/'787分'/'70%'/'4.43万'。"""
    src_2023 = "- 天河中学2023年录取线公布，普高率约30%，住宿费3.5万元或4.3万元。\n"
    row_3 = {
        "claim": "天河中学今年共设3个重点班",
        "numbers": ["3"],
        "entity_raw": "天河中学",
        "entity": "天河中学",
    }
    assert verify.relocate_quote(row_3, src_2023) is None

    src_3_classes = "- 天河中学今年重点班共有3个班，每班约45人。\n"
    got_3 = verify.relocate_quote(row_3, src_3_classes)
    assert got_3 == "天河中学今年重点班共有3个班，每班约45人"

    src_units = "- 华实今年重点班最高787分，普高率70%，学费4.43万元。\n"
    row_units = {
        "claim": "华实今年重点班最高787分，普高率70%，学费4.43万",
        "numbers": ["787", "70%", "4.43万"],
        "entity_raw": "华实",
        "entity": "华实",
    }
    got_units = verify.relocate_quote(row_units, src_units)
    assert got_units == "华实今年重点班最高787分，普高率70%，学费4.43万元"


def test_relocate_quote_returns_none_when_no_numbers_and_no_names():
    src = "- 天河中学今年重点班共有3个班，管理非常严格。\n"
    row = {"claim": "天河中学今年重点班共有3个班，管理非常严格", "numbers": [], "entity_raw": "", "entity": ""}
    assert verify.relocate_quote(row, src) is None


def test_check_full_row_rejects_cross_school_prefix_collisions():
    """省市区及通用前缀不能当跨校别名；十六妹 -> 十六中 仍可正常放行。"""
    r = _resolver()
    cases = [
        ("二中", "广州六中", "广州六中今年重高率大幅提升，口碑不错。", "二中重高率大幅提升"),
        ("天河中学", "天河外国语", "天河外国语今年自主招生名额增加，成绩亮眼。", "天河中学自主招生名额增加"),
        ("黄埔华实", "黄埔广附", "黄埔广附今年新开两个特色班，宿位充足。", "黄埔华实新开特色班"),
        ("省实", "广东广雅中学", "广东广雅中学今年中考最高分突破750分。", "省实中考最高分突破750分"),
    ]
    for entity, entity_raw, quote, claim in cases:
        row = _full_row(entity, quote, claim=claim, attr="定位")
        row["entity_raw"] = entity_raw
        res = verify.check_full_row(row, f"- {quote}\n", r)
        assert not res.ok, f"误放行跨校碰撞: {entity} <- {entity_raw}"
        assert res.reason == "entity_not_in_quote"

    ok_row = _full_row("十六中", "十六妹是越秀老牌公办学校。", claim="十六妹是越秀老牌公办学校", attr="定位")
    ok_row["entity_raw"] = "十六妹"
    res_ok = verify.check_full_row(ok_row, "- 十六妹是越秀老牌公办学校。\n", r)
    assert res_ok.ok and "raw_alias_in_quote" in res_ok.flags


def test_raw_alias_fallback_ignores_dynamically_registered_shorthand():
    """动态注册的长尾缩写（如「暨大附」）不得在后续校验中误杀目录内标准实体（「暨大附中」）。"""
    r = _resolver()
    # 先模拟另一条断言把缩写作为动态实体写进 resolver._by_key
    r.resolve("暨大附", kind="school", quote="暨大附在天河区。", allow_dynamic=True)
    row = _full_row("暨大附中", "暨大附考浅奥，WMO题居多。", claim="暨大附中主要考浅奥", attr="定位")
    row["entity_raw"] = "暨大附"
    res = verify.check_full_row(row, "- 暨大附考浅奥，WMO题居多。\n", r)
    assert res.ok, res.reason
    assert "raw_alias_in_quote" in res.flags


def test_curated_schools_cross_campus_excludes_block_contamination():
    """华附、省实、执信、广附、二中、六中、广雅、铁一、广外的分校/倒装别名不得污染本部。"""
    r = _resolver()

    hf_branches = [
        "黄埔华附", "华附知识城", "知识城华附", "华附知识城校区",
        "华附南沙", "南沙华附", "华附番禺", "番禺华附",
        "天河华附", "华附京师", "华附博学", "华附春华",
        "华附南山", "华附新世界", "太和华附", "海珠华附",
    ]
    for branch in hf_branches:
        quote = f"{branch}今年新开两个实验班。"
        res = verify.check_full_row(
            _full_row("华附", quote, claim=f"{branch}新开实验班", attr="班型"),
            f"- {quote}\n",
            r,
        )
        assert not res.ok and res.reason == "excluded_alias", f"{branch} 误归入华附"

    branch_cases = [
        ("省实", "省实花都今年首年招生。"),
        ("省实", "花都省实宿舍条件不错。"),
        ("执信", "执信增城今年招收4个班。"),
        ("执信", "增城执信属于民办还是公办。"),
        ("广附", "广附南沙今年摇号人数较多。"),
        ("广附", "南沙广附住宿环境较好。"),
        ("广附", "广附荔湾今年整体稳定。"),
        ("广附", "荔湾广附加工能力不错。"),
        ("二中", "苏元二中今年出口成绩稳定。"),
        ("二中", "天元二中位于南沙区。"),
        ("六中", "六中花都今年开始招生。"),
        ("六中", "花都六中宿舍条件不错。"),
        ("六中", "六中万胜围今年热度较高。"),
        ("广雅", "广雅花都今年整体不错。"),
        ("广雅", "花都广雅今年分数线稳中有升。"),
        ("铁一", "铁一白云今年宿舍管理严格。"),
        ("铁一", "铁一番禺今年招生计划稳定。"),
        ("广外", "广外增城今年开设外语特色班。"),
        ("广外", "增城广外今年学费有所调整。"),
    ]
    for parent_key, quote in branch_cases:
        res = verify.check_full_row(
            _full_row(parent_key, quote, claim=quote[:-1], attr="定位"),
            f"- {quote}\n",
            r,
        )
        assert not res.ok and res.reason == "excluded_alias", f"{quote} 误归入 {parent_key}"

    # 本部正向样本仍正常归属
    positive_cases = [
        ("华附", "华附奥校今年继续面向全省招生。"),
        ("省实", "省实本部今年高分人数稳定。"),
        ("执信", "执信本部在区庄附近。"),
        ("广附", "大学城广附今年出口不错。"),
        ("二中", "二中本部今年重高率稳定。"),
        ("六中", "六中本部今年住宿生较多。"),
        ("广雅", "荔湾广雅今年生源质量高。"),
        ("铁一", "越秀铁一今年管理严格。"),
        ("广外", "广州外国语今年招生计划稳定。"),
    ]
    for parent_key, quote in positive_cases:
        res = verify.check_full_row(
            _full_row(parent_key, quote, claim=quote[:-1], attr="定位"),
            f"- {quote}\n",
            r,
        )
        assert res.ok and res.entity_key == parent_key, f"{parent_key} 本部被误杀: {res.reason}"


def test_check_full_row_claim_level_exclude_guard():
    """多校同句时，quote 含本部名称但 claim 讲的是排除分校，仍必须拒收；真正对比则保留。"""
    r = _resolver()
    src = (
        "- 天河华附今年摇号很热门，教学资源部分参考华附本部。\n"
        "- 华附博学班型设置与华附本部略有差异。\n"
        "- 华附本部与华附知识城师资打通，共享教研。\n"
    )
    res_th = verify.check_full_row(
        _full_row(
            "华附",
            "天河华附今年摇号很热门，教学资源部分参考华附本部。",
            claim="天河华附今年摇号很热门",
            attr="定位",
        ),
        src,
        r,
    )
    assert not res_th.ok and res_th.reason == "excluded_alias"

    res_bx = verify.check_full_row(
        _full_row(
            "华附",
            "华附博学班型设置与华附本部略有差异。",
            claim="华附博学班型设置较灵活",
            attr="班型",
        ),
        src,
        r,
    )
    assert not res_bx.ok and res_bx.reason == "excluded_alias"

    res_cmp = verify.check_full_row(
        _full_row(
            "华附",
            "华附本部与华附知识城师资打通，共享教研。",
            claim="华附本部与华附知识城师资打通",
            attr="定位",
        ),
        src,
        r,
    )
    assert res_cmp.ok and res_cmp.entity_key == "华附"


def test_registry_disambiguation_baisheng_guangwai_baiya_zhixin():
    """白省/省实永平、广外/广外外校、白雅/云雅、执信/执信智慧城消歧规则。"""
    r = registry.build_resolver(include_lexicon_tail=True)

    # 1. 白省（民办）与公办省实永平隔离
    src_bs = "- 省实永平今年是公办摇号，白云省实为民办收费。\n"
    res_bs_excl = verify.check_full_row(
        _full_row("白省", "省实永平今年是公办摇号", claim="省实永平今年是公办摇号", attr="定位"),
        src_bs,
        r,
    )
    assert not res_bs_excl.ok and res_bs_excl.reason == "excluded_alias"
    ent_ssyp, st_ssyp = r.resolve("省实永平", kind="school", quote="省实永平今年是公办摇号")
    assert ent_ssyp is not None and ent_ssyp.key == "省实永平" and st_ssyp in ("matched", "dynamic")
    ent_bs, st_bs = r.resolve("白云省实", kind="school", quote="白云省实为民办收费")
    assert ent_bs is not None and ent_bs.key == "白省" and st_bs == "matched"

    # 2. 广外（南沙公办）与民办广外外校/广实外校/广州市实验外语学校隔离
    for wx_name in ("广外外校", "广实外校", "广州市实验外语学校"):
        q = f"{wx_name}今年民办学费有所调整。"
        res_gw_excl = verify.check_full_row(
            _full_row("广外", q, claim=f"{wx_name}学费有所调整", attr="费用"),
            f"- {q}\n",
            r,
        )
        assert not res_gw_excl.ok and res_gw_excl.reason == "excluded_alias"
    ent_gwwx, _ = r.resolve("广外外校", kind="school", quote="广外外校今年民办学费有所调整。")
    assert ent_gwwx is not None and ent_gwwx.key == "广外外校"

    # 3. 白雅更名云雅实验学校 -> 仍归一到白雅，且与广雅隔离
    for ya_name in ("云雅", "云雅实验", "云雅实验学校"):
        q = f"{ya_name}今年招生规模保持稳定。"
        res_by = verify.check_full_row(
            _full_row(ya_name, q, claim=f"{ya_name}招生规模稳定", attr="定位"),
            f"- {q}\n",
            r,
        )
        assert res_by.ok and res_by.entity_key == "白雅"

    # 4. 执信本部排除执信智慧城/智慧城执信/执信中学智慧城/执信番禺校区
    for zx_branch in ("执信智慧城", "智慧城执信", "执信中学智慧城", "执信番禺校区"):
        q = f"{zx_branch}今年新开初一班级。"
        res_zx_excl = verify.check_full_row(
            _full_row("执信", q, claim=f"{zx_branch}新开初一班级", attr="班型"),
            f"- {q}\n",
            r,
        )
        assert not res_zx_excl.ok and res_zx_excl.reason == "excluded_alias"
