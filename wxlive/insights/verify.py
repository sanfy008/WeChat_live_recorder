"""断言的确定性校验：能回原文才算数。

这里的每一条判据都是**外部事实**（子串命中），不是「模型说自己对」。
试点 74 条断言靠这套判据做到 100% 可回原文；也正是这套判据在
`digestcheck` 那边暴露出两个格式误报（单位换算 / 区间取值），
说明「数字必须原样出现」这条必须由调用方决定宽严，不能含糊。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from .registry import DEFAULT_TOPICS, Entity, EntityResolver
from .schema import (
    CONFIDENCES,
    EVIDENCE_LEVELS,
    SCHOOL_ATTRS,
    TOPIC_ATTRS,
    attrs_for_kind,
    normalize_target_year,
)

ATTRS = SCHOOL_ATTRS

# 归一化时忽略的字符：空白而已。标点要保留——「700—710」和「700 710」
# 是两回事，抹掉标点会把区间和并列混为一谈。
_IGNORED = frozenset(" \t\r\n\u3000\u00a0")

MAX_CLAIM_CHARS = 200
MIN_CLAIM_CHARS = 4
MAX_QUOTE_CHARS = 140

_DEFAULT_TOPIC_KEYS = frozenset(t["key"] for t in DEFAULT_TOPICS)
_SINGLE_NUM_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*(万|千)?$")
_QUOTE_NUM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(万|千)?")
_RANGE_RE = re.compile(
    r"(?<![\d.\-—])(\d+(?:\.\d+)?)\s*(?:-|—+|–|－|~|～|到|至)\s*(\d+(?:\.\d+)?)(?![\d.\-—])"
)
_UNIT_SCALE: dict[str | None, Decimal] = {
    None: Decimal("1"),
    "千": Decimal("1000"),
    "万": Decimal("10000"),
}


@dataclass
class CheckResult:
    ok: bool
    reason: str = ""
    quote: str = ""
    flags: list[str] = field(default_factory=list)
    entity_key: str = ""
    kind: str = "school"
    target_year: str | None = None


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


CONTEXT_MAX_CHARS = 1200


_GENERIC_NAME_PREFIXES = frozenset({
    "广州", "广州市",
    "广东", "广东省",
    "天河", "天河区",
    "越秀", "越秀区",
    "海珠", "海珠区",
    "荔湾", "荔湾区",
    "白云", "白云区",
    "黄埔", "黄埔区",
    "番禺", "番禺区",
    "南沙", "南沙区",
    "花都", "花都区",
    "从化", "从化区",
    "增城", "增城区",
    "华南", "实验", "外国语",
})


def _shares_name_core(raw: str, ent: Entity, min_prefix: int = 2) -> bool:
    """raw 叫法与实体是否共享名字主干（「十六妹」↔「十六中」共享「十六」）。

    没有这道闸，任何在 quote 里出现过的词都能当别名用 —— 实测把
    「越秀区」当成「十六中」的别名直接放行，等于校验器失效。
    同时屏蔽省市区及通用词前缀，避免「广州二中」↔「广州六中」等跨校误判。
    """
    raw = (raw or "").strip()
    if len(raw) < max(2, min_prefix):
        return False
    for cand in (ent.key, *ent.aliases):
        cand = (cand or "").strip()
        if not cand:
            continue
        n = 0
        for a, b in zip(raw, cand):
            if a != b:
                break
            n += 1
        if n >= min_prefix and raw[:n] not in _GENERIC_NAME_PREFIXES:
            return True
    return False


def context_block(source: str, start: int, end: int,
                  max_chars: int = CONTEXT_MAX_CHARS) -> str:
    """取 quote 所在的整段原文（以空行为界），用于邻近复核。

    为什么要它（2026-12-11 审计）：数字校验只看 quote，而模型给的 quote
    经常在句子中间被截断。样本「天河中学23年最高787，普高率不超过70%」
    的 quote 停在「…示范性高中」，787/70% 在原文下一句里，
    于是整条断言被判 number_not_in_quote 丢掉 —— 属于判据过窄的误杀。
    这里只放宽到「同一段落」，仍然是原文子串命中，不引入模型自证。
    """
    if not source:
        return ""
    lo = source.rfind("\n\n", 0, start)
    lo = 0 if lo < 0 else lo + 2
    hi = source.find("\n\n", end)
    hi = len(source) if hi < 0 else hi
    if hi - lo > max_chars:
        pad = max(0, (max_chars - (end - start)) // 2)
        lo = max(lo, start - pad)
        hi = min(hi, end + pad)
    return source[lo:hi]


def _resolve_kind(row: dict, attr: str) -> str:
    """归一维度标记；未显式指定且 attr 仅属于 TOPIC_ATTRS 时自动判为 topic。"""
    raw = str(row.get("kind") or "").strip().lower()
    if raw in ("topic", "专题", "政策"):
        return "topic"
    if raw in ("school", "学校"):
        return "school"
    if attr in TOPIC_ATTRS and attr not in SCHOOL_ATTRS:
        return "topic"
    return "school"


def _to_decimal(text: str) -> Decimal | None:
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def _mask_ranges(fixed: str) -> tuple[str, list[tuple[Decimal, Decimal]]]:
    """屏蔽形如 a—b 的升序数字区间，返回 (屏蔽后的文本, [(low, high), ...])。"""
    ranges: list[tuple[Decimal, Decimal]] = []
    chars = list(fixed)
    for m in _RANGE_RE.finditer(fixed):
        lo = _to_decimal(m.group(1))
        hi = _to_decimal(m.group(2))
        if lo is None or hi is None or lo >= hi:
            continue
        ranges.append((lo, hi))
        for i in range(m.start(), m.end()):
            chars[i] = " "
    return "".join(chars), ranges


def _check_number_in_quote(
    num_str: str,
    fixed: str,
    *,
    allow_unit_range: bool = True,
) -> tuple[bool, str]:
    """校验单个数字是否在原文片段中可核验。

    返回 (ok, flag):
      - 原样命中（且非仅作为区间端点被截取）：(True, "")
      - allow_unit_range=True 时支持 万(10000)/千(1000) 换算与区间取值：(True, flag)
      - 未命中：(False, "number_not_in_quote")
    """
    s = str(num_str or "").strip()
    if not s:
        return True, ""

    if not allow_unit_range:
        return (True, "") if s in fixed else (False, "number_not_in_quote")

    m_single = _SINGLE_NUM_RE.match(s)
    if m_single is None:
        return (True, "") if s in fixed else (False, "number_not_in_quote")

    s_val = _to_decimal(m_single.group(1))
    s_unit = m_single.group(2)
    if s_val is None:
        return (False, "number_not_in_quote")

    outside_ranges, ranges = _mask_ranges(fixed)
    if s in outside_ranges:
        return True, ""

    # 1. 区间取值/端点命中（如 700 / 710 / 705 取自 700—710）
    if s_unit is None:
        for lo, hi in ranges:
            if lo <= s_val <= hi:
                return True, "number_from_range"

    # 若仅出现在区间外但被屏蔽逻辑漏掉的字面匹配，作为兜底
    if s in fixed and not ranges:
        return True, ""

    # 2. 单位换算（万=10000，千=1000）
    s_base = s_val * _UNIT_SCALE[s_unit]
    for qm in _QUOTE_NUM_RE.finditer(fixed):
        q_val = _to_decimal(qm.group(1))
        if q_val is None:
            continue
        q_unit = qm.group(2)
        q_base = q_val * _UNIT_SCALE[q_unit]

        if (s_unit is not None or q_unit is not None) and s_base == q_base:
            return True, "number_unit_converted"

        if s_unit is None and q_unit is None:
            if q_val >= Decimal("10000") and s_val * Decimal("10000") == q_val:
                return True, "number_unit_converted"
            if q_val >= Decimal("1000") and s_val * Decimal("1000") == q_val:
                return True, "number_unit_converted"
            if s_val >= Decimal("10000") and q_val * Decimal("10000") == s_val:
                return True, "number_unit_converted"
            if s_val >= Decimal("1000") and q_val * Decimal("1000") == s_val:
                return True, "number_unit_converted"

    return False, "number_not_in_quote"


def check_row(
    row: dict,
    source: str,
    entity: Entity,
    *,
    allow_unit_range: bool = False,
) -> CheckResult:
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

    flags: list[str] = []
    for num in row.get("numbers") or []:
        if not str(num).strip():
            continue
        ok_num, num_flag = _check_number_in_quote(
            str(num), fixed, allow_unit_range=allow_unit_range
        )
        if not ok_num:
            return CheckResult(False, "number_not_in_quote", fixed)
        if num_flag and num_flag not in flags:
            flags.append(num_flag)

    if how == "normalized":
        flags.append("quote_repaired")
    if mention[1]:
        flags.append(f"ambiguous_alias:{mention[0]}")
    if str(row.get("confidence") or "") not in CONFIDENCES:
        flags.append("bad_confidence")
    if str(row.get("evidence_level") or "") not in EVIDENCE_LEVELS:
        flags.append("bad_evidence_level")
    return CheckResult(True, "", fixed, flags)


def check_rows(
    rows: list[dict],
    source: str,
    entity: Entity,
    *,
    allow_unit_range: bool = False,
) -> tuple[list[dict], list[dict]]:
    """批量校验。返回 (通过的行, 被丢弃的行[含 reason])。

    被丢弃的行必须原样带出原因，不能静默丢——过滤器的静默丢失是
    本模块明确要避免的第一类错误。
    """
    kept: list[dict] = []
    dropped: list[dict] = []
    for row in rows:
        res = check_row(row, source, entity, allow_unit_range=allow_unit_range)
        if not res.ok:
            dropped.append({"reason": res.reason, "row": row})
            continue
        out = dict(row)
        out["anchor"] = dict(row.get("anchor") or {})
        out["anchor"]["quote"] = res.quote
        out["flags"] = res.flags
        kept.append(out)
    return kept, dropped


def _enclosing_heading(source: str, pos: int) -> str:
    """从原文中 quote 命中的起始位置回溯，找到最近的 Markdown 标题行。"""
    prefix = source[: max(0, pos)]
    for line in reversed(prefix.splitlines()):
        stripped = line.strip()
        if stripped.startswith("#"):
            return stripped
    return ""


def _is_dedicated_school_heading(
    heading: str, ent: Entity, fixed: str, resolver: EntityResolver
) -> tuple[bool, bool]:
    """判断 heading 是否为该校专属单校标题，且 quote 本身未提及别的学校。

    返回 (是否成立, 标题命中的是否为歧义写法)。
    多校合讲标题（如「家长问答：广中小创、清湾、华实、天省」）一律返回 False，
    杜绝跨校串台。
    """
    if not heading:
        return False, False
    if ent.excluded_hit(heading):
        return False, False
    h_hit = ent.mention_hit(heading)
    if h_hit is None:
        return False, False
    # 标题或 quote 里若出现其他明确学校，禁止继承，防止把邻校评价误归本节学校
    for other in resolver.schools():
        if other.key == ent.key:
            continue
        if other.mention_hit(heading) is not None:
            return False, False
        if other.mention_hit(fixed) is not None:
            return False, False
    return True, bool(h_hit[1])


def check_full_row(
    row: dict,
    source: str,
    resolver: EntityResolver,
    *,
    allow_unit_range: bool = True,
) -> CheckResult:
    """双轴（school + topic）断言校验，结合 EntityResolver 做消歧与归一。"""
    claim = str(row.get("claim") or "").strip()
    if len(claim) < MIN_CLAIM_CHARS:
        return CheckResult(False, "claim_too_short")
    if len(claim) > MAX_CLAIM_CHARS:
        return CheckResult(False, "claim_too_long")

    attr = str(row.get("attr") or "").strip()
    kind = _resolve_kind(row, attr)
    if attr not in attrs_for_kind(kind):
        return CheckResult(False, "bad_attr", kind=kind)

    quote = str((row.get("anchor") or {}).get("quote") or row.get("quote") or "").strip()
    if not quote:
        return CheckResult(False, "no_quote", kind=kind)
    if len(quote) > MAX_QUOTE_CHARS:
        return CheckResult(False, "quote_too_long", kind=kind)

    hit = locate(quote, source)
    if hit is None:
        return CheckResult(False, "quote_not_found", kind=kind)
    start, end, how = hit
    fixed = source[start:end]

    raw_name = str(row.get("entity") or row.get("entity_raw") or "").strip()
    ent, status = resolver.resolve(raw_name, kind=kind, quote=fixed)
    if status == "excluded":
        return CheckResult(False, "excluded_alias", fixed, kind=kind)
    if ent is None:
        reason = "unknown_topic" if kind == "topic" else "unknown_entity"
        return CheckResult(False, reason, fixed, kind=kind)

    flags: list[str] = []
    if row.get("quote_relocated"):
        flags.append("quote_relocated")
    if kind == "school":
        mention = ent.mention_hit(fixed)
        if ent.excluded_hit(fixed) and mention is None:
            return CheckResult(
                False, "excluded_alias", fixed, entity_key=ent.key, kind=kind
            )
        if ent.excluded_hit(claim) and ent.mention_hit(claim) is None:
            return CheckResult(
                False, "excluded_alias", fixed, entity_key=ent.key, kind=kind
            )
        if mention is None:
            # 别名兜底：模型给的 entity_raw 常是直播里的叫法（「十六妹」），
            # 归一后的标准名（「十六中」）当然不在 quote 里。
            # 审计实测 59 条 entity_not_in_quote 里 36 条属于这类误杀。
            # 仍然要求 raw 在原文片段里逐字出现，不是让模型自证。
            raw_hit = str(row.get("entity_raw") or "").strip()
            # 只与「目录快照内」的其他学校比对，避免 allow_dynamic=True 动态挂上的
            # 缩写/别名（如「暨大附」先被当成动态实体注册）在后续校验里误杀标准实体
            # （如「暨大附中」），确保 build-all 与 verify-all 顺序无关且完全一致。
            curated = (
                resolver.curated_keys() if hasattr(resolver, "curated_keys")
                else None
            )
            if (
                raw_hit
                and (raw_hit in fixed)
                and _shares_name_core(raw_hit, ent)
                and not any(
                    other.key != ent.key
                    and (curated is None or other.key in curated)
                    and other.mention_hit(raw_hit) is not None
                    for other in resolver.schools()
                )
            ):
                mention = (raw_hit, False)
                flags.append("raw_alias_in_quote")
        if mention is None:
            heading = _enclosing_heading(source, start)
            ok_head, head_amb = _is_dedicated_school_heading(heading, ent, fixed, resolver)
            if not ok_head:
                return CheckResult(
                    False, "entity_not_in_quote", fixed, entity_key=ent.key, kind=kind
                )
            flags.append("section_heading_anchored")
            if head_amb or status == "ambiguous":
                amb_term = ent.ambiguous_hit(heading) or ent.ambiguous_hit(raw_name) or raw_name
                flags.append(f"ambiguous_alias:{amb_term}")
        else:
            if mention[1]:
                flags.append(f"ambiguous_alias:{mention[0]}")
            elif status == "ambiguous":
                amb_term = ent.ambiguous_hit(raw_name) or raw_name or mention[0]
                flags.append(f"ambiguous_alias:{amb_term}")
    else:
        kw_hit = ent.keyword_hit(f"{fixed} {claim}")
        is_canonical_topic = (
            ent.key in _DEFAULT_TOPIC_KEYS
            or raw_name == ent.key
            or raw_name in ent.aliases
            or raw_name in ent.ambiguous
        )
        if kw_hit is None and not is_canonical_topic:
            return CheckResult(
                False, "unknown_topic", fixed, entity_key=ent.key, kind=kind
            )
        if kw_hit is None:
            flags.append("topic_weak_keyword")
        if status == "ambiguous":
            amb_term = ent.ambiguous_hit(raw_name) or raw_name or ent.key
            flags.append(f"ambiguous_alias:{amb_term}")

    context = ""
    for num in row.get("numbers") or []:
        num_s = str(num).strip()
        if not num_s:
            continue
        ok_num, num_flag = _check_number_in_quote(
            num_s, fixed, allow_unit_range=allow_unit_range
        )
        if not ok_num:
            # quote 被截断时，数字常在紧随其后的同一段里。放宽到整段复核，
            # 命中就打 number_in_context，仍然算「回原文可查」。
            if not context:
                context = context_block(source, start, end)
            if context:
                ok_ctx, _ = _check_number_in_quote(
                    num_s, context, allow_unit_range=allow_unit_range
                )
                if ok_ctx:
                    ok_num, num_flag = True, "number_in_context"
        if not ok_num:
            return CheckResult(
                False,
                "number_not_in_quote",
                fixed,
                entity_key=ent.key,
                kind=kind,
            )
        if num_flag and num_flag not in flags:
            flags.append(num_flag)

    if how == "normalized":
        flags.append("quote_repaired")
    if str(row.get("confidence") or "") not in CONFIDENCES:
        flags.append("bad_confidence")
    if str(row.get("evidence_level") or "") not in EVIDENCE_LEVELS:
        flags.append("bad_evidence_level")

    target_year = normalize_target_year(row.get("period"), claim)
    return CheckResult(
        True,
        "",
        fixed,
        flags,
        entity_key=ent.key,
        kind=kind,
        target_year=target_year,
    )


def check_full_rows(
    rows: list[dict],
    source: str,
    resolver: EntityResolver,
    *,
    allow_unit_range: bool = True,
) -> tuple[list[dict], list[dict]]:
    """双轴批量校验，回写标准 entity/kind/target_year/quote/flags 并保留丢弃原因。"""
    kept: list[dict] = []
    dropped: list[dict] = []
    for row in rows:
        res = check_full_row(row, source, resolver, allow_unit_range=allow_unit_range)
        if not res.ok:
            dropped.append({"reason": res.reason, "row": row})
            continue
        out = dict(row)
        out["entity"] = res.entity_key
        out["kind"] = res.kind
        out["target_year"] = res.target_year
        out["anchor"] = dict(row.get("anchor") or {})
        out["anchor"]["quote"] = res.quote
        out["flags"] = res.flags
        kept.append(out)
    return kept, dropped


# ---------- quote 重锚定（2026-12-11 审计） ----------
#
# 365/3641 条断言的 quote 在要点和逐字稿里都找不到 —— 模型把原文改写成了
# 自己的话。整条丢弃会损失真信息，直接放行又没法回原文。折中：
# 到原文里找「同时包含该行全部数字与实体名」的唯一句子，用它当 quote。
# 只有在唯一命中（或有明显优势的命中）时才改，宁可漏，不可错锚。

_SENT_SPLIT = re.compile(r"[。；;!?！？\n]")


def _bigrams(text: str) -> set[str]:
    text = re.sub(r"[\s　]+", "", text or "")
    return {text[i:i + 2] for i in range(len(text) - 1)}


def _claim_overlap(claim: str, seg: str) -> float:
    x, y = _bigrams(claim), _bigrams(seg)
    if not x or not y:
        return 0.0
    return len(x & y) / len(x)


def _number_in_segment(num: str, seg: str) -> bool:
    """带数字/小数点边界的数字匹配：避免 '3' 误命中 '2023'、'30%'、'3.5万' 或 '4.3万'。"""
    if not num:
        return False
    prefix = r"(?<!\d)(?<!\d\.)" if ("0" <= num[0] <= "9") else ""
    suffix = r"(?!\d)(?!\.\d)" if ("0" <= num[-1] <= "9") else ""
    if not prefix and not suffix:
        return num in seg
    return re.search(f"{prefix}{re.escape(num)}{suffix}", seg) is not None


def relocate_quote(row: dict, text: str, *, margin: float = 0.2) -> str | None:
    """把改写过的 quote 重新锚定到原文片段；无法唯一确定时返回 None。"""
    claim = str(row.get("claim") or "").strip()
    nums = [str(n).strip() for n in (row.get("numbers") or []) if str(n).strip()]
    names = [
        s for s in (str(row.get(k) or "").strip() for k in ("entity_raw", "entity")) if s
    ]
    if not nums and not names:
        return None
    cands: list[tuple[float, str]] = []
    for seg in _SENT_SPLIT.split(text or ""):
        seg = seg.strip(" \t-—·|")
        if len(seg) < 6 or len(seg) > MAX_QUOTE_CHARS:
            continue
        if nums and not all(_number_in_segment(n, seg) for n in nums):
            continue
        if names and not any(n in seg for n in names):
            continue
        cands.append((_claim_overlap(claim, seg), seg))
    if not cands:
        return None
    if len(cands) == 1:
        min_overlap = 0.15 if nums else 0.35
        return cands[0][1] if cands[0][0] >= min_overlap else None
    cands.sort(key=lambda x: -x[0])
    top, second = cands[0][0], cands[1][0]
    min_overlap = 0.3 if nums else 0.35
    if top >= min_overlap and top - second >= margin:
        return cands[0][1]
    return None
