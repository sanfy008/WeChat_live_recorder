"""L3 多视图与增量差分测试：render_calendar / compute_diff / render_diff / render_index。"""

from __future__ import annotations

from wxlive.insights import views


def _row(
    entity: str,
    claim: str,
    *,
    kind: str = "school",
    attr: str = "定位",
    session: str = "20261201_080219_老胡侃升学_stream",
    date: str = "",
    channel: str = "",
    period: str | None = None,
    target_year: str | None = None,
    numbers: list[str] | None = None,
    conf: str = "mid",
    rid: str = "",
    sub_topic: str = "",
) -> dict:
    anchor: dict = {"session": session, "quote": claim}
    if date:
        anchor["date"] = date
    if channel:
        anchor["channel"] = channel
    d: dict = {
        "kind": kind,
        "entity": entity,
        "claim": claim,
        "attr": attr,
        "numbers": numbers or [],
        "period": period,
        "target_year": target_year,
        "confidence": conf,
        "evidence_level": "主播自述",
        "flags": [],
        "anchor": anchor,
    }
    if rid:
        d["id"] = rid
    if sub_topic:
        d["sub_topic"] = sub_topic
    return d


def test_render_calendar_empty():
    rows = [_row("华实", "学费4.2万", attr="费用", rid="HS-001")]
    text = views.render_calendar(rows)
    assert "0 条" in text
    assert "暂无招生动作或时间节点记录" in text


def test_render_calendar_filters_sorts_desc_and_marks_low_conf():
    rows = [
        _row("华实", "学费每学期4.2万", attr="费用", rid="HS-001"),
        _row(
            "华实",
            "周六开启开放日登记",
            attr="招生动作",
            session="20261202_100000_粤知升初_stream",
            date="2026-12-02",
            channel="粤知升初",
            period="26年",
            conf="low",
            rid="HS-002",
        ),
        _row(
            "密考与点招",
            "寒假前后启动首批密考摸底",
            kind="topic",
            attr="时间节点",
            session="20261208_200113_老胡侃升学_stream",
            date="2026-12-08",
            channel="老胡侃升学",
            target_year="2026",
            conf="high",
            rid="TMK-001",
        ),
        _row(
            "天省",
            "春季接收线下面谈材料",
            attr="招生动作",
            session="no_date_session",
            rid="TS-001",
        ),
    ]
    text = views.render_calendar(rows)
    assert "3 条" in text
    assert "HS-001" not in text
    assert "学费每学期4.2万" not in text
    assert "## 2026-12-08" in text
    assert "## 2026-12-02" in text
    assert "## 未知日期" in text
    assert text.index("## 2026-12-08") < text.index("## 2026-12-02") < text.index("## 未知日期")
    assert "**密考与点招**" in text
    assert "2026" in text and "老胡侃升学" in text and "[TMK-001]" in text
    assert "**华实**" in text and "26年" in text and "粤知升初" in text and "⚠" in text and "[HS-002]" in text

    # 确定性复现
    assert views.render_calendar(list(reversed(rows))) == text


def test_compute_diff_empty_baseline_and_incremental():
    r1 = _row("华实", "华实学费每学期4.2万", attr="费用", numbers=["4.2"],
              session="20261201_080219_老胡侃升学_stream", rid="HS-001")
    r2 = _row("密考与点招", "元旦前开始通知第一批", kind="topic", attr="时间节点",
              session="20261201_080219_老胡侃升学_stream", rid="TMK-001")

    # 空基线 -> 全量新增
    empty_diff = views.compute_diff([], [r1, r2])
    assert empty_diff["new_sessions"] == ["20261201_080219_老胡侃升学_stream"]
    assert len(empty_diff["added_rows"]) == 2
    assert empty_diff["removed_rows"] == []
    assert len(empty_diff["new_actions"]) == 1
    assert empty_diff["stats"]["added_rows"] == 2
    assert empty_diff["stats"]["new_sessions"] == 1

    # 增量对比：新增场次 + 冲突
    # 模拟 id 重排（r1 在 cur 中 id 变成 HS-099，但不应被视为新增/移除）
    r1_renumbered = {**r1, "id": "HS-099"}
    r3_conflict = _row("华实", "华实学费每学期5.5万", attr="费用", numbers=["5.5"],
                       session="20261208_200000_粤知升初_stream", rid="HS-002")
    r4_action = _row("执信", "下周开放校园参观预约", attr="招生动作",
                     session="20261208_200000_粤知升初_stream", rid="ZX-001")

    diff = views.compute_diff([r1, r2], [r1_renumbered, r2, r3_conflict, r4_action])
    assert diff["new_sessions"] == ["20261208_200000_粤知升初_stream"]
    assert len(diff["added_rows"]) == 2
    assert diff["removed_rows"] == []
    assert set(diff["added_by_entity"].keys()) == {"华实", "执信"}
    assert len(diff["new_actions"]) == 1 and diff["new_actions"][0]["entity"] == "执信"
    assert len(diff["new_conflicts"]) == 1
    assert "数字互斥" in diff["new_conflicts"][0][2]
    assert diff["stats"]["new_conflicts"] == 1


def test_compute_diff_subtracts_existing_conflicts():
    a = _row("华实", "华实学费每学期4.2万", attr="费用", numbers=["4.2"],
             session="s1", rid="HS-001")
    b = _row("华实", "华实学费每学期5.0万", attr="费用", numbers=["5.0"],
             session="s2", rid="HS-002")
    c = _row("华实", "华实学费每学期6.0万", attr="费用", numbers=["6.0"],
             session="s3", rid="HS-003")

    diff = views.compute_diff([a, b], [a, b, c])
    # (a, b) 已在 prev_rows 中，不应重复计入 new_conflicts；仅 (a, c) 和 (b, c) 是新增冲突
    assert len(diff["new_conflicts"]) == 2
    sigs = {frozenset((x["claim"], y["claim"])) for x, y, _ in diff["new_conflicts"]}
    assert frozenset((a["claim"], b["claim"])) not in sigs
    assert frozenset((a["claim"], c["claim"])) in sigs
    assert frozenset((b["claim"], c["claim"])) in sigs


def test_render_diff_contains_all_sections():
    prev_rows = [
        _row("华实", "华实学费每学期4.2万", attr="费用", numbers=["4.2"],
             session="20261201_080219_老胡侃升学_stream", rid="HS-001"),
    ]
    cur_rows = prev_rows + [
        _row("华实", "华实学费每学期5.5万", attr="费用", numbers=["5.5"],
             session="20261208_200000_粤知升初_stream", rid="HS-002"),
        _row("密考与点招", "冬令营窗口推迟到1月中旬", kind="topic", attr="时间节点",
             session="20261208_200000_粤知升初_stream", period="26年", rid="TMK-001"),
    ]
    diff = views.compute_diff(prev_rows, cur_rows)
    md = views.render_diff(diff, prev_label="2026-12-01", cur_label="2026-12-08")
    assert "# 增量情报速览（2026-12-01 → 2026-12-08）" in md
    assert "20261208_200000_粤知升初_stream" in md
    assert "冬令营窗口推迟到1月中旬" in md
    assert "数字互斥" in md
    assert "### 专题" in md and "#### 密考与点招（+1）" in md
    assert "### 学校" in md and "#### 华实（+1）" in md
    assert views.render_diff(diff, prev_label="2026-12-01", cur_label="2026-12-08") == md


def test_render_index_sorting_links_and_health():
    topics = [
        {"key": "阳光分班与分层", "filename": "阳光分班与分层", "sessions": 10, "rows": 15},
        {"key": "密考与点招", "filename": "密考与点招", "sessions": 12, "rows": 40, "conflicts": 2},
    ]
    schools = [
        {"key": "天省", "filename": "天省", "sessions": 10, "rows": 30},
        {"key": "华附", "filename": "华附", "sessions": 20, "rows": 25},
        {"key": "执信", "filename": "执信", "sessions": 20, "rows": 50, "conflicts": 3},
    ]
    health = {
        "total_sessions": 46,
        "extracted_chunks": 180,
        "failed_chunks": 2,
        "verify_status": "passed (2 warnings)",
        "kept_rows": 520,
        "dropped_rows": 14,
    }
    diff_summary = {"added_rows": 18, "new_sessions": 3, "new_conflicts": 1}

    md = views.render_index(
        schools,
        topics,
        calendar_count=27,
        diff_summary=diff_summary,
        health=health,
    )

    assert "[招生动作与时间节点日历](calendar.md)（27 条）" in md
    assert "[增量情报速览](weekly_diff.md)（+18 条断言 / +3 场次 / +1 组冲突）" in md
    assert "总场次：46" in md
    assert "已抽取分块：180" in md
    assert "异常/失败分块：2" in md
    assert "核验状态：passed (2 warnings)" in md

    # 专题按 rows 降序：密考与点招(40) 在 阳光分班与分层(15) 之前
    assert md.index("topics/密考与点招.md") < md.index("topics/阳光分班与分层.md")
    # 学校按 sessions 降序 & rows 降序：执信(20,50) < 华附(20,25) < 天省(10,30)
    assert (
        md.index("schools/执信.md")
        < md.index("schools/华附.md")
        < md.index("schools/天省.md")
    )
    # 确定性复现
    assert views.render_index(
        list(reversed(schools)),
        list(reversed(topics)),
        calendar_count=27,
        diff_summary=diff_summary,
        health=health,
    ) == md


def test_render_index_reports_incomplete_recompute():
    health = {
        "total_sessions": 3,
        "extracted_chunks": 9,
        "failed_chunks": 0,
        "recompute_incomplete_count": 2,
        "recompute_incomplete": ["s1", "s2"],
        "verify_status": "需注意（2 项）",
    }
    md = views.render_index([], [], health=health)
    assert "重算不完整场次：2" in md
    assert "已保留上次较完整结果" in md


def test_render_calendar_excludes_meta_chatter_and_splits_undated_actions():
    rows = [
        _row(
            "培文外国语",
            "本场直播回应了家长关心的培文外国语招生录取问题。",
            attr="招生动作",
            session="20261208_200000_老胡侃升学_stream",
            date="2026-12-08",
            rid="PW-001",
        ),
        _row(
            "华附",
            "华附将于5月10日举办校园开放日。",
            attr="招生动作",
            session="20261208_200000_老胡侃升学_stream",
            date="2026-12-08",
            channel="老胡侃升学",
            rid="HF-001",
        ),
        _row(
            "执信",
            "执信常规接收家长线下面谈咨询。",
            attr="招生动作",
            session="20261202_100000_粤知升初_stream",
            date="2026-12-02",
            channel="粤知升初",
            rid="ZX-001",
        ),
    ]
    text = views.render_calendar(rows)
    # 剔除 meta-chatter 后剩余 2 条
    assert "（2 条）" in text
    assert "PW-001" not in text
    assert "本场直播回应了" not in text
    # 有明确时间点的在主日历区
    main_part, ref_part = text.split("## 常规招生动作参考（无明确时间点，1 条）", 1)
    assert "## 2026-12-08" in main_part
    assert "[HF-001]" in main_part
    assert "[ZX-001]" not in main_part
    # 无明确时间点的归入底部参考区
    assert "- [2026-12-02] **执信**（招生动作｜粤知升初）：执信常规接收家长线下面谈咨询。 [ZX-001]" in ref_part
    # 确定性复现
    assert views.render_calendar(list(reversed(rows))) == text
