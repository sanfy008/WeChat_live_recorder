"""标题构造与保护判据（King 2026-12-01 需求）。

目标格式：`2026-12-01 老胡侃升学 - 热门民办盘点`
即「录播日期 + 频道 + 简要内容」。
"""

from __future__ import annotations

import time

import pytest

from wxlive import titling


# ---------------- build_title ----------------

def test_build_full_title():
    """三段齐全 → 标准形态。"""
    assert titling.build_title("2026-12-01", "老胡侃升学", "热门民办盘点") == \
        "2026-12-01 老胡侃升学 - 热门民办盘点"


def test_build_without_channel():
    """看不出频道 → 只写日期 + 主题，不硬凑「未知频道」。"""
    assert titling.build_title("2026-12-01", "", "热门民办盘点") == \
        "2026-12-01 热门民办盘点"


def test_build_without_date():
    """没有创建时间 → 不补假日期。"""
    assert titling.build_title("", "老胡侃升学", "热门民办盘点") == \
        "老胡侃升学 - 热门民办盘点"


def test_build_topic_only():
    """什么都没有只剩主题 → 原样返回。"""
    assert titling.build_title("", "", "热门民办盘点") == "热门民办盘点"


def test_build_empty_returns_empty():
    """三段全空 → 空串，调用方据此跳过改名（不能生成 " - " 这种垃圾）。"""
    assert titling.build_title("", "", "") == ""
    assert titling.build_title("  ", "  ", "  ") == ""


def test_build_does_not_double_date():
    """主题里已经带了日期 → 不要加两遍。"""
    out = titling.build_title("", "老胡侃升学", "2026-12-01 热门民办盘点")
    assert out.count("2026-12-01") == 1
    assert out == "2026-12-01 老胡侃升学 - 热门民办盘点"


def test_build_collapses_whitespace():
    """频道/主题里的多余空白要收敛，标题不能出现连续空格。"""
    out = titling.build_title("2026-12-01", "老胡   侃升学", "热门  民办盘点")
    assert "  " not in out
    assert out == "2026-12-01 老胡 侃升学 - 热门 民办盘点"


def test_build_truncates_topic():
    """主题过长要截断，但日期和频道不能被挤掉。"""
    out = titling.build_title("2026-12-01", "频道", "主" * 200)
    assert out.startswith("2026-12-01 频道 - ")
    assert len(out) <= titling.MAX_TITLE_LEN


# ---------------- parse_title ----------------

def test_parse_full_title():
    p = titling.parse_title("2026-12-01 老胡侃升学 - 热门民办盘点")
    assert p["date"] == "2026-12-01"
    assert p["channel"] == "老胡侃升学"
    assert p["topic"] == "热门民办盘点"


def test_parse_legacy_title_without_date():
    """历史标题（无日期）→ 整串当主题，不猜日期。"""
    p = titling.parse_title("老胡侃升学 - 热门民办盘点")
    assert p["date"] == ""
    assert p["channel"] == "老胡侃升学"
    assert p["topic"] == "热门民办盘点"


def test_parse_bare_topic():
    p = titling.parse_title("粤知升初")
    assert p == {"date": "", "channel": "", "topic": "粤知升初"}


def test_parse_empty():
    assert titling.parse_title("") == {"date": "", "channel": "", "topic": ""}


def test_build_parse_roundtrip():
    """构造 → 拆解必须回到原值。两个函数不能各自漂移。"""
    title = titling.build_title("2026-12-01", "老胡侃升学", "热门民办盘点")
    p = titling.parse_title(title)
    assert (p["date"], p["channel"], p["topic"]) == \
        ("2026-12-01", "老胡侃升学", "热门民办盘点")


# ---------------- has_date / needs_retitle ----------------

def test_has_date():
    assert titling.has_date("2026-12-01 老胡侃升学 - 热门民办盘点")
    assert not titling.has_date("老胡侃升学 - 热门民办盘点")
    assert not titling.has_date("")


def test_needs_retitle_respects_lock():
    """**关键**：人工锁定的标题绝不能被自动改名覆盖。

    29 个真实任务的标题都是 King 自己输的。若不加锁，
    下一次批量修整会把它们全部冲掉。
    """
    assert titling.needs_retitle("老胡侃升学", locked=True) is False
    assert titling.needs_retitle("老胡侃升学", locked=False) is True


def test_needs_retitle_skips_already_dated():
    """已经带日期的不要再动，避免每次批量跑都重写。"""
    assert titling.needs_retitle("2026-12-01 老胡侃升学 - 热门民办盘点") is False


def test_needs_retitle_empty():
    assert titling.needs_retitle("") is True


# ---------------- job_date ----------------

def test_job_date_uses_local_timezone():
    """日期取自任务创建时间，且按**本地时区**。

    早 8 点的直播在 UTC 下是前一天 23 点 —— 用 UTC 会写成错误日期，
    跟人记忆里的「今天早上那场」对不上。
    """
    ts = time.mktime((2026, 12, 1, 8, 2, 19, 0, 0, -1))
    assert titling.job_date(ts) == "2026-12-01"


def test_job_date_early_morning_not_shifted_back():
    """凌晨录制不能被写成前一天。"""
    ts = time.mktime((2026, 12, 1, 0, 30, 0, 0, 0, -1))
    assert titling.job_date(ts) == "2026-12-01"


def test_job_date_invalid_input():
    assert titling.job_date(None) == ""
    assert titling.job_date(0) == ""
    assert titling.job_date("not-a-number") == ""
