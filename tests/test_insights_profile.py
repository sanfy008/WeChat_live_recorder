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
    rows = [_row("华实学费每学期4.2万", attr="费用", numbers=["4.2"], session="s1"),
            _row("华实学费每学期6万", attr="费用", numbers=["6"], session="s2")]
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


def test_topic_render_uses_topic_attrs_and_core_summary():
    topic = registry.Entity(key="密考与点招", prefix="TMK", type="专题", kind="topic")
    rows = profile.assign_ids([
        _row("密考窗口通常在寒假前后", attr="时间节点", conf="high", session="20261201_s1"),
        _row("点招一般看简历和杯赛成绩", attr="政策规则", conf="high", session="20261202_s2"),
        _row("今年整体门槛有抬升趋势", attr="趋势判断", conf="mid", session="20261203_s3"),
    ], "TMK")
    text = profile.render(topic, rows, profile.ProfileStats(3, 3, 0, {}))
    assert "## 定位速览" not in text
    assert "## 核心速览" in text
    assert "点招一般看简历和杯赛成绩" in text.split("## 政策规则")[0]
    pos_rule = text.index("## 政策规则")
    pos_time = text.index("## 时间节点")
    pos_trend = text.index("## 趋势判断")
    assert pos_rule < pos_time < pos_trend


def test_topic_render_skips_core_summary_without_high_confidence():
    topic = registry.Entity(key="密考与点招", prefix="TMK", type="专题", kind="topic")
    rows = profile.assign_ids([
        _row("点招一般看简历和杯赛成绩", attr="政策规则", conf="mid", session="20261201_s1"),
    ], "TMK")
    text = profile.render(topic, rows, profile.ProfileStats(1, 1, 0, {}))
    assert "## 定位速览" not in text
    assert "## 核心速览" not in text


def test_enriched_line_displays_year_channel_ts_and_override():
    row = {
        "id": "HS-001",
        "claim": "华实学费每学期4.2万",
        "attr": "费用",
        "numbers": ["4.2"],
        "period": "26年",
        "target_year": "2026",
        "anchor": {
            "session": "20261201_080219_老胡侃升学_stream",
            "channel": "老胡侃升学",
            "transcript_ts": "12:34-13:10",
            "quote": "华实学费每学期4.2万",
        },
        "confidence": "low",
        "evidence_level": "主播自述",
        "flags": [],
    }
    overrides = {
        "HS-001": {"status": "confirmed", "note": "官网收费标准一致", "updated_at": "2026-12-09"},
    }
    line = profile._line(row, overrides=overrides)
    assert "26年/2026" in line
    assert "老胡侃升学" in line
    assert "⏱12:34-13:10" in line
    assert "⚠" in line
    assert "✅ 已证实" in line
    assert "[HS-001]" in line


def test_sub_topic_suppresses_false_conflict_but_keeps_same_sub_topic():
    r1 = {**_row("华实费用每学期4.2万", attr="费用", numbers=["4.2"], session="s1"), "sub_topic": "学费"}
    r2 = {**_row("华实费用每学期0.3万", attr="费用", numbers=["0.3"], session="s2"), "sub_topic": " 报名费 "}
    assert profile.find_conflicts([r1, r2]) == []

    r3 = {**_row("华实费用每学期4.5万", attr="费用", numbers=["4.5"], session="s2"), "sub_topic": " 学费 "}
    pairs = profile.find_conflicts([r1, r3])
    assert len(pairs) == 1
    assert "数字互斥" in pairs[0][2]


def test_cross_year_conflict_labeled_as_cross_cohort_change():
    r1 = {**_row("华实学费每学期4.2万", attr="费用", numbers=["4.2"], session="s1"), "target_year": "2025"}
    r2 = {**_row("华实学费每学期4.8万", attr="费用", numbers=["4.8"], session="s2"), "target_year": "2026"}
    pairs = profile.find_conflicts([r1, r2])
    assert len(pairs) == 1
    reason = pairs[0][2]
    assert "跨届变化 (2025→2026)" in reason
    assert "数字互斥" not in reason

    # Also works when normalized from period
    p1 = {**_row("华实学费每学期4.2万", attr="费用", numbers=["4.2"], session="s1"), "period": "25年"}
    p2 = {**_row("华实学费每学期4.8万", attr="费用", numbers=["4.8"], session="s2"), "period": "26届"}
    pairs2 = profile.find_conflicts([p1, p2])
    assert len(pairs2) == 1
    assert "跨届变化 (2025→2026)" in pairs2[0][2]


def test_channel_comparison_context_in_conflicts():
    a = {
        **_row("华实学费每学期4.2万", attr="费用", numbers=["4.2"]),
        "anchor": {"session": "s1", "channel": "老胡侃升学", "quote": "q1"},
    }
    b_same = {
        **_row("华实学费每学期5.0万", attr="费用", numbers=["5.0"]),
        "anchor": {"session": "s2", "channel": "老胡侃升学", "quote": "q2"},
    }
    b_diff = {
        **_row("华实学费每学期5.0万", attr="费用", numbers=["5.0"]),
        "anchor": {"session": "s3", "channel": "粤知升初", "quote": "q3"},
    }
    same_pairs = profile.find_conflicts([a, b_same])
    assert len(same_pairs) == 1
    assert "[同主播改口: 老胡侃升学]" in same_pairs[0][2]

    diff_pairs = profile.find_conflicts([a, b_diff])
    assert len(diff_pairs) == 1
    assert "[跨主播差异: 老胡侃升学 vs 粤知升初]" in diff_pairs[0][2]


def test_row_identity_binds_content_and_source_not_assertion_id():
    base = {
        "id": "HS-001",
        "kind": "school",
        "entity": "华实",
        "claim": "华实学费每学期4.2万",
        "anchor": {"session": "20261201_s1"},
    }
    ident = profile.row_identity(base)
    # 编号变化不影响身份
    assert profile.row_identity({**base, "id": "HS-099"}) == ident
    # 场次 / 内容 / 来源变化则身份变化
    assert profile.row_identity({**base, "anchor": {"session": "20261202_s2"}}) != ident
    assert profile.row_identity({**base, "claim": "华实学费每学期5万"}) != ident
    assert profile.row_identity({**base, "entity": "执信"}) != ident


def test_normalize_overrides_migrates_legacy_id_only_with_published_snapshot():
    current = [
        {"id": "HS-002", "kind": "school", "entity": "华实",
         "claim": "华实学费每学期4.2万", "anchor": {"session": "s1"}},
    ]
    published = [
        {"id": "HS-001", "kind": "school", "entity": "华实",
         "claim": "华实学费每学期4.2万", "anchor": {"session": "s1"}},
    ]
    raw = {"HS-001": {"status": "confirmed", "note": "官网已确认"}}

    render, storage, info = profile.normalize_overrides(raw, current, published)
    ident = profile.row_identity(current[0])
    assert render[ident]["status"] == "confirmed"
    # 迁移后展示当前行编号（旧编号只用于安全对应）
    assert render[ident]["assertion_id"] == "HS-002"
    assert "HS-001" not in storage and ident in storage
    assert info["changed"] is True

    # 已发布快照里编号对应的内容在本次聚合中不存在 -> 不套用，但保留待迁移
    current_other = [
        {"id": "HS-001", "kind": "school", "entity": "执信",
         "claim": "执信今年摇号比例稳定", "anchor": {"session": "s2"}},
    ]
    render2, storage2, info2 = profile.normalize_overrides(raw, current_other, published)
    assert render2 == {}
    assert storage2["HS-001"]["status"] == "confirmed"
    assert "HS-001" in info2["dropped"]

    # 没有已发布快照 -> 不静默套用
    render3, storage3, _ = profile.normalize_overrides(raw, current_other, [])
    assert render3 == {}
    assert "HS-001" in storage3


def test_normalize_overrides_uses_snapshot_from_override_time():
    row_a = {"id": "HS-002", "kind": "school", "entity": "华实",
             "claim": "华实重点班均分721", "anchor": {"session": "s1"}}
    row_b = {"id": "HS-001", "kind": "school", "entity": "华实",
             "claim": "华实今年开放日三月", "anchor": {"session": "s0"}}
    default_published = [row_b, row_a]  # 最新快照里 HS-001 已是另一条内容
    original_published = [{"id": "HS-001", **{k: v for k, v in row_a.items() if k != "id"}}]

    raw = {"HS-001": {"status": "confirmed", "updated_at": "2026-12-05T10:00:00"}}
    render, _, _ = profile.normalize_overrides(
        raw,
        [row_a, row_b],
        default_published,
        published_rows_for=lambda entry: original_published,
    )
    assert render[profile.row_identity(row_a)]["status"] == "confirmed"
    assert profile.row_identity(row_b) not in render


def test_normalize_overrides_claim_key_requires_unambiguous_current_row():
    rows = [
        {"id": "HS-001", "kind": "school", "entity": "华实",
         "claim": "华实学费每学期4.2万", "anchor": {"session": "s1"}},
    ]
    render, _, _ = profile.normalize_overrides(
        {"华实学费每学期4.2万": {"status": "refuted"}}, rows, []
    )
    assert render[profile.row_identity(rows[0])]["status"] == "refuted"

    dup = [rows[0], {**rows[0], "id": "HS-002", "anchor": {"session": "s2"}}]
    render_dup, storage_dup, info_dup = profile.normalize_overrides(
        {"华实学费每学期4.2万": {"status": "refuted"}}, dup, []
    )
    assert render_dup == {}
    assert "华实学费每学期4.2万" in storage_dup
    assert "华实学费每学期4.2万" in info_dup["dropped"]


def test_render_pins_overrides_section_near_top():
    rows = profile.assign_ids([
        _row("华实走读管理偏宽松", attr="定位", conf="high", session="s1"),
        _row("华实学费每学期4.2万", attr="费用", numbers=["4.2"], session="s2"),
        _row("华实今年停办创新班", attr="班型", session="s3"),
    ], "HS")
    overrides = {
        "HS-002": {"status": "confirmed", "note": "家长群缴费单已核实", "updated_at": "2026-12-08"},
        "华实今年停办创新班": {"status": "refuted", "note": "招生办辟谣仍在招生", "updated_at": "2026-12-09"},
    }
    text = profile.render(ENT, rows, profile.ProfileStats(3, 3, 0, {}), overrides=overrides)
    assert "## 人工核实裁决" in text
    assert text.index("## 人工核实裁决") < text.index("## 定位速览")
    assert "✅ 已证实 华实学费每学期4.2万 [HS-002]（家长群缴费单已核实 | 2026-12-08）" in text
    assert "❌ 已辟谣 华实今年停办创新班 [HS-003]（招生办辟谣仍在招生 | 2026-12-09）" in text
    assert "华实学费每学期4.2万 ✅ 已证实 [HS-002]" in text
    assert "华实今年停办创新班 ❌ 已辟谣 [HS-003]" in text

    # Unmatched override should not render empty pinned section
    text_none = profile.render(ENT, rows, profile.ProfileStats(3, 3, 0, {}),
                               overrides={"OTHER-999": {"status": "confirmed"}})
    assert "## 人工核实裁决" not in text_none


def test_suspect_entities_flags_non_school_and_catalog_gap():
    """实体复核只出表：非校名（奥班/录取批次）、目录外单条都要被标出，且不改数据。"""
    from wxlive.insights import profile, registry

    r = registry.build_resolver(include_lexicon_tail=False)
    known = registry.Entity(key="华附", prefix="HF", aliases=["华附"])
    rows_known = [{"claim": f"华附第{i}条", "anchor": {"session": "s1"}} for i in range(3)]

    junk = registry.Entity(key="大奥", prefix="DA", aliases=["大奥"])
    rows_junk = [{"claim": "大奥班型", "anchor": {"session": "s1"}}]

    newbie = registry.Entity(key="从化六中", prefix="CH", aliases=["从化六中"])
    rows_new = [{"claim": "从化六中某条", "anchor": {"session": "s1"}}]

    out = profile.suspect_entities(
        [(known, rows_known), (junk, rows_junk), (newbie, rows_new)], r
    )
    keys = {x["key"] for x in out}
    assert "华附" not in keys           # 目录内、多条 → 不标
    assert "大奥" in keys               # 疑似班型
    assert "从化六中" in keys           # 目录外且仅 1 条
    md = profile.render_entity_review(out)
    assert "不做任何合并" in md and "大奥" in md


def test_suspect_entities_flags_dynamic_resolved_school_not_in_curated_catalog():
    """7178240 回归：resolve(allow_dynamic=True) 插入 _by_key 后仍须标为目录外。"""
    r = registry.build_resolver(include_lexicon_tail=False)
    ent, status = r.resolve("从化六中", allow_dynamic=True)
    assert ent is not None and status == "dynamic"
    assert "从化六中" in r._by_key

    rows = [_row("从化六中今年扩招", session="s1")]
    out = profile.suspect_entities([(ent, rows)], r)
    assert len(out) == 1
    assert out[0]["key"] == "从化六中"
    assert any("目录外·仅 1 条" in reason for reason in out[0]["reasons"])


def test_is_meta_chatter_identifies_filler_but_preserves_facts():
    assert profile.is_meta_chatter("本场直播回应了家长关心的培文外国语招生录取问题。") is True
    assert profile.is_meta_chatter("本场主要围绕广州实验中学2026招生数据展开。") is True
    assert profile.is_meta_chatter("本场涉及广州实验中学2026自招数据。") is True
    assert profile.is_meta_chatter("直播回应了广附招生录取相关问题。") is True
    assert profile.is_meta_chatter("本场直播主要围绕小升初择校展开讨论") is True
    assert profile.is_meta_chatter("这场直播主要聊到民办学校摇号情况") is True
    assert profile.is_meta_chatter("本场谈到了2026年小升初相关话题") is True
    assert profile.is_meta_chatter("这场讲解了英语与简历规划") is True
    assert profile.is_meta_chatter("本场介绍了多所重点校") is True
    assert profile.is_meta_chatter("本场总结了家长关心的问题。") is True
    assert profile.is_meta_chatter("这场主要聚焦民办初中小升初方向") is True

    assert profile.is_meta_chatter("直播中拿华附作师资比较，称师资强于天省。") is False
    assert profile.is_meta_chatter("本场直播回应了培文外国语学费4.5万的问题。") is False
    assert profile.is_meta_chatter("本场提及华附3月15日开放日安排。") is False
    assert profile.is_meta_chatter("本场讨论了华附今年取消密考、全面实行摇号。") is False
    assert profile.is_meta_chatter("华附今年学费4.5万，不含住宿费。") is False
    assert profile.is_meta_chatter("本场直播回应广附今年扩招至500人，710分以上可投简历") is False
    assert profile.is_meta_chatter("这场聊到华附今年缩招") is False
    assert profile.is_meta_chatter("本场谈到某民办校今年涨价") is False
    assert profile.is_meta_chatter("本场提及某校校车费降价") is False
    assert profile.is_meta_chatter("本场讲解了该校提供免费午餐") is False
    assert profile.is_meta_chatter("本场介绍了该校困难生学费全免") is False
    assert profile.is_meta_chatter("这场围绕华附奥校面向全市招生") is False
    assert profile.is_meta_chatter("本场提及该校今年面向全区摇号") is False
    assert profile.is_meta_chatter("本场总结了网报即将截止") is False
    assert profile.is_meta_chatter("本场聊到学校已开启报名") is False
    assert profile.is_meta_chatter("本场提及招生平台正式启动") is False
    assert profile.is_meta_chatter("本场谈到该校已开始提前签约") is False
    assert profile.is_meta_chatter("本场聚焦该校已完成首批录取") is False
    assert profile.is_meta_chatter("这场提及天河中学今年停招") is False


def test_dedupe_similar_cross_attr_and_priority():
    # Pass 2: 同场跨 attr 近重复（>=8 bigrams 且 containment >= 0.80），优先保留非 meta-chatter 与具体 attr
    r_vague = _row("华实学费每学期4.2万元，包含部分杂费", attr="风险", session="s1", conf="high")
    r_concrete = _row("华实学费每学期4.2万元，包含部分杂费与学杂", attr="费用", session="s1", conf="high")
    kept, merged = profile.dedupe_similar([r_vague, r_concrete])
    assert len(kept) == 1 and len(merged) == 1
    assert kept[0]["attr"] == "费用"

    # 同场共享非空 transcript_ts 且 containment >= 0.60 合并
    r_ts1 = {
        **_row("培文今年学费4.5万且走读可选", attr="费用", session="s1", conf="mid"),
        "anchor": {"session": "s1", "transcript_ts": "10:00-10:30", "quote": "q1"},
    }
    r_ts2 = {
        **_row("培文今年学费4.5万且走读可选，整体定位偏中上", attr="定位", session="s1", conf="high"),
        "anchor": {"session": "s1", "transcript_ts": "10:00-10:30", "quote": "q2"},
    }
    kept2, merged2 = profile.dedupe_similar([r_ts1, r_ts2])
    assert len(kept2) == 1 and len(merged2) == 1
    assert kept2[0]["confidence"] == "high"


def test_find_conflicts_suppresses_same_session_unit_mismatch_and_neutral_negation():
    # 1. 同场次近重复（containment >= 0.55）不判冲突
    same_sess = [
        _row("华实今年招生计划稳定，不提供跨区补录名额", attr="门槛", session="s1"),
        _row("华实今年招生计划稳定，提供跨区摇号机会", attr="门槛", session="s1"),
    ]
    assert profile.find_conflicts(same_sess) == []

    # 2. '6万' vs '6' 不触发数字互斥，但 '6万' vs '6千' 仍报冲突
    unit_equiv = [
        _row("培文外国语每年学费6万左右", attr="费用", numbers=["6万"], session="s1"),
        _row("培文外国语每年学费6万元", attr="费用", numbers=["6"], session="s2"),
    ]
    assert profile.find_conflicts(unit_equiv) == []

    unit_bare_equiv = [
        _row("培文外国语每年学费6万", attr="费用", numbers=["6万"], session="s1"),
        _row("培文外国语每年学费约6w", attr="费用", numbers=["6"], session="s2"),
    ]
    assert profile.find_conflicts(unit_bare_equiv) == []

    unit_real_diff = [
        _row("培文外国语每年学费6万", attr="费用", numbers=["6万"], session="s1"),
        _row("培文外国语每年学费6千", attr="费用", numbers=["6千"], session="s2"),
    ]
    pairs_diff = profile.find_conflicts(unit_real_diff)
    assert len(pairs_diff) == 1 and "数字互斥" in pairs_diff[0][2]

    # 3. 中性复合词（有无/是否/不错/不确定等）不误触「一正一反」
    neutral_pairs = [
        _row("广附今年有无门槛密考还在观望", attr="门槛", session="s1"),
        _row("广附今年门槛密考具体看杯赛证书", attr="门槛", session="s2"),
    ]
    assert profile.find_conflicts(neutral_pairs) == []

    real_opp = [
        _row("广附今年无门槛密考", attr="门槛", session="s1"),
        _row("广附今年有门槛密考", attr="门槛", session="s2"),
    ]
    opp_pairs = profile.find_conflicts(real_opp)
    assert len(opp_pairs) == 1 and "一正一反" in opp_pairs[0][2]


def test_render_location_summary_skips_meta_chatter_and_low_conf():
    rows = profile.assign_ids([
        _row("本场涉及华实2026招生。", attr="定位", conf="high", session="s1"),
        _row("华实走读管理偏宽松。", attr="定位", conf="low", session="s2"),
        _row("华实是天河区头部民办初中，管理偏鸡娃型。", attr="定位", conf="high", session="s3"),
    ], "HS")
    text = profile.render(ENT, rows, profile.ProfileStats(3, 3, 0, {}))
    loc_section = text.split("## 定位速览", 1)[1].split("## ", 1)[0]
    assert "天河区头部民办初中" in loc_section
    assert "本场涉及" not in loc_section

    # 全为低质量/元叙述时仍正常兜底
    fallback_rows = profile.assign_ids([
        _row("本场涉及华实2026招生。", attr="定位", conf="low", session="s1"),
    ], "HS")
    text_fb = profile.render(ENT, fallback_rows, profile.ProfileStats(1, 1, 0, {}))
    assert "## 定位速览" in text_fb
    assert "本场涉及华实2026招生" in text_fb.split("## 定位速览", 1)[1].split("## ", 1)[0]


def test_full_catalog_prefixes_unique_and_letter_led():
    import re
    from wxlive.insights import schema

    ents = registry.load_full_catalog()
    prefixes = [e.id_prefix() for e in ents]
    assert len(prefixes) == len(set(prefixes)), "目录中存在重复的断言 ID 前缀"
    assert all(re.match(r"^[A-Za-z][A-Za-z0-9]*$", p) for p in prefixes)

    by_key = {e.key: e for e in ents}
    assert by_key["天执"].id_prefix() == "TZ"
    assert by_key["择校策略与家庭决策"].id_prefix() == "TZX"
    assert "校方宣讲口播" in schema.EVIDENCE_LEVELS


def test_stable_prefix_digit_names_and_6hex_collision_free():
    import re
    from wxlive.insights import schema

    for name in ("41中", "113中", "65中"):
        p = schema.stable_prefix(name)
        assert re.match(r"^E[0-9A-F]{6}$", p), f"{name} -> {p}"
    p_gz = schema.stable_prefix("广州实验中学")
    p_nw = schema.stable_prefix("南外实验")
    assert re.match(r"^E[0-9A-F]{6}$", p_gz)
    assert re.match(r"^E[0-9A-F]{6}$", p_nw)
    assert p_gz != p_nw
    assert schema.stable_prefix("JGF") == "JGF"


def test_normalize_evidence_levels_downgrades_promo_and_preserves_official():
    sess_interview = "20261217_080230_小林升学_stream"
    interview_rows = [
        {
            "id": f"PW-{i:03d}",
            "kind": "school",
            "entity": "培文外国语",
            "claim": f"培文外国语第{i}条办学特色介绍",
            "attr": "定位",
            "evidence_level": "官方口径",
            "anchor": {"session": sess_interview, "quote": f"培文外国语第{i}条办学特色介绍"},
        }
        for i in range(1, 20)
    ]
    official_row = {
        "id": "THZX-001",
        "kind": "school",
        "entity": "天河中学",
        "claim": "天河中学第三批2026年录取分数为676分，高于第二梯度线4分",
        "attr": "成绩",
        "evidence_level": "官方口径",
        "anchor": {
            "session": "20261216_200000_粤知升初_探校_stream",
            "quote": "天河中学第三批2026年录取分数为676分，高于第二梯度线4分",
        },
    }
    promo_single = {
        "id": "HS-001",
        "kind": "school",
        "entity": "华实",
        "claim": "华实总校长在专访中称今年重点班稳定扩招",
        "attr": "班型",
        "evidence_level": "官方口径",
        "anchor": {"session": "20261210_200000_s1_stream", "quote": "华实总校长介绍重点班情况"},
    }
    topic_row = {
        "id": "TYH-001",
        "kind": "topic",
        "entity": "摇号与对口政策",
        "claim": "广州教育局发布今年公办摇号细则",
        "attr": "政策规则",
        "evidence_level": "官方口径",
        "anchor": {"session": sess_interview, "quote": "广州教育局发布今年公办摇号细则"},
    }
    overridden_row = {
        "id": "PW-099",
        "kind": "school",
        "entity": "培文外国语",
        "claim": "培文外国语经人核实按官方口径保留",
        "attr": "定位",
        "evidence_level": "官方口径",
        "anchor": {"session": sess_interview, "quote": "培文外国语经人核实"},
    }
    overrides = {
        profile.row_identity(overridden_row): {"status": "confirmed", "note": "人工确认"},
    }

    all_rows = [*interview_rows, official_row, promo_single, topic_row, overridden_row]
    changed = profile.normalize_evidence_levels(all_rows, overrides=overrides)

    assert changed == 20  # 19 interview rows + 1 promo_single
    assert all(r["evidence_level"] == "校方宣讲口播" for r in interview_rows)
    assert promo_single["evidence_level"] == "校方宣讲口播"
    assert official_row["evidence_level"] == "官方口径"
    assert topic_row["evidence_level"] == "官方口径"
    assert overridden_row["evidence_level"] == "官方口径"
