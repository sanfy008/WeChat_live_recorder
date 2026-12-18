"""insights 模块共享数据契约与纯函数工具。

单点定义学校维度（school）与政策/专题维度（topic）的枚举、场次元数据解析、
届别年份归一与稳定前缀生成，避免 extract / verify / profile / views 各自维护一份常量。
"""

from __future__ import annotations

import hashlib
import re

KINDS: tuple[str, ...] = ("school", "topic")

SCHOOL_ATTRS: tuple[str, ...] = (
    "定位",
    "班型",
    "成绩",
    "门槛",
    "费用",
    "住宿",
    "招生动作",
    "管理风格",
    "风险",
)

TOPIC_ATTRS: tuple[str, ...] = (
    "政策规则",
    "时间节点",
    "门槛条件",
    "实操策略",
    "趋势判断",
    "风险提示",
    "数据指标",
)

ALL_ATTRS: tuple[str, ...] = tuple(dict.fromkeys((*SCHOOL_ATTRS, *TOPIC_ATTRS)))

EVIDENCE_LEVELS: tuple[str, ...] = ("主播自述", "家长转述", "校方宣讲口播", "官方口径", "未标注")
CONFIDENCES: tuple[str, ...] = ("high", "mid", "low")

_SESSION_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})_(\d{6})_(.+?)(?:_stream|_rec)?$")
_DATE_ONLY_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})")
_YEAR4_RE = re.compile(r"\b(20[1-3]\d)\s*(?:年|届|级)?")
_YEAR2_RE = re.compile(r"(?<!\d)([1-3]\d)\s*(?:年|届|级)")


def attrs_for_kind(kind: str) -> tuple[str, ...]:
    """返回指定维度允许的 attr 枚举。默认按 school 处理以兼容历史数据。"""
    return TOPIC_ATTRS if kind == "topic" else SCHOOL_ATTRS


def parse_session_meta(session: str) -> dict[str, str]:
    """从场次目录名解析 date / channel。

    例：
      '20261208_200113_粤知升初_stream' ->
          {'session': '20261208_200113_粤知升初_stream', 'date': '2026-12-08', 'channel': '粤知升初'}
      '20261130_080446_小林小道-广州mk哪家强_stream' ->
          {'session': ..., 'date': '2026-11-30', 'channel': '小林小道'}
    """
    raw = (session or "").strip()
    m = _SESSION_RE.match(raw)
    if m:
        y, mo, d, _hms, rest = m.groups()
        # 频道与主题间常见 '-' 或 ' ' 分隔，取首段作为频道名；若过短则保留原段
        channel = re.split(r"[-—\s]", rest, maxsplit=1)[0].strip() or rest.strip()
        return {"session": raw, "date": f"{y}-{mo}-{d}", "channel": channel}
    dm = _DATE_ONLY_RE.match(raw)
    date_s = f"{dm.group(1)}-{dm.group(2)}-{dm.group(3)}" if dm else ""
    return {"session": raw, "date": date_s, "channel": ""}


def normalize_target_year(period: str | None, claim: str = "") -> str | None:
    """把 period 或 claim 中的届别/年份归一为 4 位年份字符串（如 '2025'/'2026'）。

    只在明确带 年/届/级 上下文或 4 位 20xx 年份时提取，避免把 '25万' / '12分' 误判为年份。
    """
    for src in (period or "", claim or ""):
        if not src:
            continue
        m4 = _YEAR4_RE.search(src)
        if m4:
            return m4.group(1)
        m2 = _YEAR2_RE.search(src)
        if m2:
            return f"20{m2.group(1)}"
    return None


def stable_prefix(key: str, prefix: str = "") -> str:
    """生成稳定、文件系统友好的断言 ID 前缀。"""
    if prefix:
        return prefix
    ascii_only = re.sub(r"[^A-Za-z0-9]+", "", key or "").upper()
    if len(ascii_only) >= 2 and ascii_only[0].isalpha():
        return ascii_only[:4]
    digest = hashlib.sha1((key or "").encode("utf-8")).hexdigest()[:6].upper()
    return f"E{digest}"


def safe_filename(key: str) -> str:
    """把实体名清洗为跨平台安全的文件名/目录名。"""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", (key or "").strip())
    return cleaned.strip(" .") or "unknown"
