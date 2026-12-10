"""断言的确定性校验：能回原文才算数。

这里的每一条判据都是**外部事实**（子串命中），不是「模型说自己对」。
试点 74 条断言靠这套判据做到 100% 可回原文；也正是这套判据在
`digestcheck` 那边暴露出两个格式误报（单位换算 / 区间取值），
说明「数字必须原样出现」这条必须由调用方决定宽严，不能含糊。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .registry import Entity

ATTRS = (
    "定位", "班型", "成绩", "门槛", "费用", "住宿", "招生动作", "管理风格", "风险",
)
EVIDENCE_LEVELS = ("主播自述", "家长转述", "官方口径", "未标注")
CONFIDENCES = ("high", "mid", "low")

# 归一化时忽略的字符：空白而已。标点要保留——「700—710」和「700 710」
# 是两回事，抹掉标点会把区间和并列混为一谈。
_IGNORED = frozenset(" \t\r\n\u3000\u00a0")

MAX_CLAIM_CHARS = 200
MIN_CLAIM_CHARS = 4
MAX_QUOTE_CHARS = 120


@dataclass
class CheckResult:
    ok: bool
    reason: str = ""
    quote: str = ""
    flags: list[str] = field(default_factory=list)


def normalize(text: str) -> tuple[str, list[int]]:
    """去掉空白并返回「归一化字符 -> 原串下标」的映射。"""
    chars: list[str] = []
    index: list[int] = []
    for i, ch in enumerate(text or ""):
        if ch in _IGNORED:
            continue
        chars.append(ch)
        index.append(i)
    return "".join(chars), index


def locate(quote: str, source: str) -> tuple[int, int, str] | None:
    """在 source 里定位 quote，返回 (start, end, how)。

    how = "exact"（逐字命中）| "normalized"（仅空白不同，已修回原文片段）。
    """
    q = (quote or "").strip()
    if not q or not source:
        return None
    pos = source.find(q)
    if pos >= 0:
        return pos, pos + len(q), "exact"
    nq, _ = normalize(q)
    if not nq:
        return None
    ns, idx = normalize(source)
    p = ns.find(nq)
    if p < 0:
        return None
    start = idx[p]
    end = idx[p + len(nq) - 1] + 1
    return start, end, "normalized"


def check_row(row: dict, source: str, entity: Entity) -> CheckResult:
    """校验一条断言。返回的 quote 是修回原文后的片段（可能比入参更准）。"""
    claim = str(row.get("claim") or "").strip()
    if len(claim) < MIN_CLAIM_CHARS:
        return CheckResult(False, "claim_too_short")
    if len(claim) > MAX_CLAIM_CHARS:
        return CheckResult(False, "claim_too_long")

    attr = str(row.get("attr") or "").strip()
    if attr not in ATTRS:
        return CheckResult(False, "bad_attr")

    quote = str((row.get("anchor") or {}).get("quote") or row.get("quote") or "").strip()
    if not quote:
        return CheckResult(False, "no_quote")
    if len(quote) > MAX_QUOTE_CHARS:
        return CheckResult(False, "quote_too_long")

    # 先判「原文里到底有没有这句」：编造比归属错误更严重，
    # 先报 quote_not_found，别让 entity_not_in_quote 把幻觉说成归属问题。
    hit = locate(quote, source)
    if hit is None:
        return CheckResult(False, "quote_not_found")
    start, end, how = hit
    fixed = source[start:end]

    if entity.excluded_hit(fixed):
        # 黄埔华实 ≠ 天河华实。宁可少一条，也不制造实体合并错误。
        return CheckResult(False, "excluded_alias")

    mention = entity.mention_hit(fixed)
    if mention is None:
        return CheckResult(False, "entity_not_in_quote")

    for num in row.get("numbers") or []:
        if not str(num).strip():
            continue
        if str(num) not in fixed:
            return CheckResult(False, "number_not_in_quote", fixed)

    flags: list[str] = []
    if how == "normalized":
        flags.append("quote_repaired")
    if mention[1]:
        flags.append(f"ambiguous_alias:{mention[0]}")
    if str(row.get("confidence") or "") not in CONFIDENCES:
        flags.append("bad_confidence")
    if str(row.get("evidence_level") or "") not in EVIDENCE_LEVELS:
        flags.append("bad_evidence_level")
    return CheckResult(True, "", fixed, flags)


def check_rows(rows: list[dict], source: str, entity: Entity
               ) -> tuple[list[dict], list[dict]]:
    """批量校验。返回 (通过的行, 被丢弃的行[含 reason])。

    被丢弃的行必须原样带出原因，不能静默丢——过滤器的静默丢失是
    本模块明确要避免的第一类错误。
    """
    kept: list[dict] = []
    dropped: list[dict] = []
    for row in rows:
        res = check_row(row, source, entity)
        if not res.ok:
            dropped.append({"reason": res.reason, "row": row})
            continue
        out = dict(row)
        out["anchor"] = dict(row.get("anchor") or {})
        out["anchor"]["quote"] = res.quote
        out["flags"] = res.flags
        kept.append(out)
    return kept, dropped
