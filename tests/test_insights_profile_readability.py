"""模块 2：档案页「近期动态」与倒序「说法变化时间线」。"""

from __future__ import annotations

from wxlive.insights import profile, registry

ENT = registry.Entity(key="华附", prefix="HF", aliases=["华附"])


def _row(claim, attr="成绩", session="20261201_080000_老胡侃升学_stream",
         conf="high", rid=""):
    d = {
        "claim": claim,
        "attr": attr,
        "numbers": [],
        "anchor": {"session": session, "quote": claim},
        "confidence": conf,
        "evidence_level": "主播自述",
        "flags": [],
    }
    if rid:
        d["id"] = rid
    return d


def test_recent_dynamic_block_position_order_and_format():
    rows = profile.assign_ids([
        _row("旧说法：华附学费4万", attr="费用",
             session="20261101_080000_老胡侃升学_stream"),
        _row("新说法：华附学费4.5万", attr="费用",
             session="20261210_080000_小林小道_stream"),
        _row("华附均分721", attr="成绩",
             session="20261209_080000_粤知升初_stream"),
    ], "HF")
    text = profile.render(ENT, rows, profile.ProfileStats(3, 3, 0, {}))
    assert "## 近期动态" in text
    pos_loc = text.index("## 定位速览") if "## 定位速览" in text else -1
    pos_recent = text.index("## 近期动态")
    pos_attr = text.index("## 成绩")
    if pos_loc >= 0:
        assert pos_loc < pos_recent < pos_attr
    else:
        assert pos_recent < pos_attr

    recent_section = text.split("## 近期动态", 1)[1].split("## ", 1)[0]
    lines = [ln for ln in recent_section.splitlines() if ln.startswith("- ")]
    assert len(lines) == 3
    # 时间倒序，最新场次在最前
    assert "2026-12-10" in lines[0]
    assert "2026-12-09" in lines[1]
    assert "2026-11-01" in lines[2]
    # 格式：- YYYY-MM-DD（频道 · attr）：claim [ID]
    assert "小林小道" in lines[0] and "费用" in lines[0]
    assert "华附学费4.5万" in lines[0]
    assert "[HF-" in lines[0]


def test_recent_dynamic_caps_at_8_rows_and_recent_sessions():
    rows = []
    for i in range(6):
        rows.append(_row(f"旧场断言{i}", session="20261101_080000_老胡侃升学_stream"))
    for s, d in (
        ("20261210_080000_小林小道_stream", "12-10"),
        ("20261209_080000_小林小道_stream", "12-09"),
        ("20261208_080000_小林小道_stream", "12-08"),
        ("20261207_080000_小林小道_stream", "12-07"),
    ):
        for i in range(3):
            rows.append(_row(f"{d}断言{i}", session=s))
    assigned = profile.assign_ids(rows, "HF")
    text = profile.render(ENT, assigned, profile.ProfileStats(5, len(assigned), 0, {}))
    recent_section = text.split("## 近期动态", 1)[1].split("## ", 1)[0]
    lines = [ln for ln in recent_section.splitlines() if ln.startswith("- ")]
    assert len(lines) == 8
    assert all("2026-11-01" not in ln for ln in lines)
    # 最多 3 个最近场次（12-10 / 12-09 / 12-08）或 14 天内（12-07 也在 14 天内）
    assert any("2026-12-10" in ln for ln in lines)


def test_recent_dynamic_omitted_for_single_session_with_few_rows():
    rows = profile.assign_ids([
        _row("华附学费4万", attr="费用"),
        _row("华附均分721", attr="成绩"),
    ], "HF")
    text = profile.render(ENT, rows, profile.ProfileStats(1, 2, 0, {}))
    assert "## 近期动态" not in text

    # 单场但断言 >5 时仍展示
    more = profile.assign_ids(
        [_row(f"华附断言{i}", attr="成绩") for i in range(6)], "HF"
    )
    text2 = profile.render(ENT, more, profile.ProfileStats(1, 6, 0, {}))
    assert "## 近期动态" in text2


def test_timeline_reverse_order_with_channel_claims_and_ids():
    rows = profile.assign_ids([
        _row("旧场说法一", session="20261101_080000_老胡侃升学_stream", conf="mid"),
        _row("新场说法一", session="20261210_080000_小林小道_stream"),
        _row("新场说法二", session="20261210_080000_小林小道_stream", conf="mid"),
        _row("新场说法三", session="20261210_080000_小林小道_stream", conf="low"),
        _row("新场说法四", session="20261210_080000_小林小道_stream", conf="low"),
    ], "HF")
    text = profile.render(ENT, rows, profile.ProfileStats(2, len(rows), 0, {}))
    timeline = text.split("## 说法变化时间线", 1)[1].split("## ", 1)[0]
    assert timeline.index("2026-12-10") < timeline.index("2026-11-01")
    assert "小林小道" in timeline
    assert "新场说法一" in timeline
    assert "等共 4 条" in timeline
    assert "[HF-" in timeline
    # 每场最多展示 3 条代表断言
    assert "新场说法四" not in timeline
    assert timeline.count("  - ") == 5  # 新场 3 条 + 1 条“等共” + 旧场 1 条
