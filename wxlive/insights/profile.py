"""L2：断言 -> 跨场档案。

这里**不调 LLM**。档案的每个字都由断言拼出来，每条都带 [id]。
理由：试点证明断言层已经能做 100% 可回原文，如果档案层再用一次 LLM，
就等于把可核验的东西重新变成不可核验的——那正是要避免的。

「互相矛盾」用启发式检测，并且**明确标注是启发式**：
同一 attr 下两条断言话题相近、但数字互斥或一正一反。误报会有，
所以它只用于提示人去看，不作为结论。
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from . import schema
from .registry import Entity

ATTR_ORDER = list(schema.SCHOOL_ATTRS)
_NEG = ("不", "没有", "没", "差", "无", "不如", "低于")
_NEUTRAL_NEG_PHRASES = (
    "不一定", "不完全", "不确定", "不清楚",
    "未说明", "未讲清", "未展开", "未公布",
    "有无", "是否", "能否", "不管", "不论",
    "不仅", "不只", "不止", "不错", "不赖",
    "不差", "不低", "不高", "不少", "不小",
    "不难", "不易",
)
_NEUTRAL_NEG_RE = re.compile("|".join(sorted(_NEUTRAL_NEG_PHRASES, key=len, reverse=True)))
_PUNCT = re.compile(r"[^0-9A-Za-z一-鿿]+")  # 只保留中英文与数字

_META_PREFIX_RE = re.compile(
    r"^(?:(?:本场|这场)(?:直播)?(?:主要)?(?:回应|涉及|围绕|重点|讨论|提及|聊到|谈到|讲解|介绍|总结|聚焦)"
    r"|直播中?(?:主要)?(?:回应|涉及|围绕|重点|讨论|提及|聊到|谈到|讲解|介绍|总结|聚焦))"
)
_BARE_YEAR_RE = re.compile(r"(?:20\d{2}(?:\s*[年届级])?|(?<!\d)[1-3]\d\s*[年届级])")
_CONCRETE_TIME_RE = re.compile(
    r"寒假|暑假|春季|秋季|本周|下周|这周|周末|明天|次日|近期|月初|月中|月底|元旦|期中|期末"
)
_CONCRETE_RULE_RE = re.compile(
    r"：|取消|停办|停招|扩招|缩招|涨价|降价|免费|全免|新增|改为|全面实行|实行|禁止|要求|必须|只招|不招|免学费|包分配|直升|全寄宿|不提供住宿|有独立卫浴|无分班考|有分班考|不低于|不超过|面向全区|面向全市|截止|开启报名|正式启动|签约|录取"
)
_META_TOPIC_TAIL_RE = re.compile(r"(?:问题|情况|话题|内容|疑问|方面|展开)[。.]?$")
_VAGUE_ATTRS = frozenset({"风险", "定位", "趋势判断"})
_NUM_UNIT_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*(万|千|元|块|%|分|人|个|班)?$")
_UNIT_SCALE: dict[str | None, Decimal] = {
    None: Decimal("1"),
    "元": Decimal("1"),
    "块": Decimal("1"),
    "千": Decimal("1000"),
    "万": Decimal("10000"),
}


def is_meta_chatter(claim: str) -> bool:
    """判断断言是否为空洞目录/元叙述废话（如「本场直播回应了……问题」）。

    保守判定：仅当以元叙述引导语开头，且剥离纯年份（如 2026）后无具体数字、
    无明确时间节点或实质规则时才返回 True；避免误杀真实比较或含规则/数字的句子。
    """
    s = (claim or "").strip()
    if not s or not _META_PREFIX_RE.match(s):
        return False
    stripped_years = _BARE_YEAR_RE.sub("", s)
    if re.search(r"\d", stripped_years):
        return False
    if _CONCRETE_TIME_RE.search(s):
        return False
    if _CONCRETE_RULE_RE.search(s) and not _META_TOPIC_TAIL_RE.search(s):
        return False
    return True


def _bigrams(text: str) -> set[str]:
    s = _PUNCT.sub("", text or "")
    return {s[i:i + 2] for i in range(len(s) - 1)} if len(s) > 1 else set()


def _containment(a: str, b: str) -> float:
    """重叠系数：|A∩B| / min(|A|,|B|)。

    近似重复的两种写法通常是一长一短（「……对天河女娃差不多，天河略强」
    vs 「……相比，天河略强」），Jaccard 会被长度差拉低，重叠系数不会。
    """
    x, y = _bigrams(a), _bigrams(b)
    if not x or not y:
        return 0.0
    return len(x & y) / min(len(x), len(y))


def _similar(a: str, b: str, floor: float = 0.25) -> bool:
    x, y = _bigrams(a), _bigrams(b)
    if not x or not y:
        return False
    return len(x & y) / len(x | y) >= floor


def _has_negation(text: str) -> bool:
    cleaned = _NEUTRAL_NEG_RE.sub(" ", text or "")
    return any(n in cleaned for n in _NEG)


_ASSERTION_ID_RE = re.compile(r"^[A-Za-z0-9]+-\d+$")
_IDENTITY_SEP = "\x1f"


def row_identity(row: dict) -> str:
    """断言稳定身份：内容（claim）+ 来源（kind/entity/session）。

    断言编号（HS-001）会随排序和新场次插入而漂移，不能用来绑定人工裁决。
    """
    anchor = row.get("anchor") or {}
    kind = str(row.get("kind") or "school").strip()
    entity = str(row.get("entity") or row.get("entity_raw") or "").strip()
    session = str(anchor.get("session") or "").strip()
    claim = " ".join(str(row.get("claim") or "").split())
    raw = _IDENTITY_SEP.join((kind, entity, session, claim))
    return "ov:" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _looks_like_assertion_id(value: str) -> bool:
    return bool(_ASSERTION_ID_RE.match(str(value or "").strip()))


def find_row_by_assertion_id(rows: list[dict], assertion_id: str) -> dict | None:
    """按断言编号找唯一行；编号缺失或重复时返回 None（不猜）。"""
    aid = str(assertion_id or "").strip()
    if not aid:
        return None
    matches = [r for r in rows if str(r.get("id") or "").strip() == aid]
    return matches[0] if len(matches) == 1 else None


def build_override_entry(
    row: dict,
    status: str,
    note: str = "",
    *,
    assertion_id: str = "",
    updated_at: str = "",
) -> dict:
    """构造一条带稳定身份与展示快照的裁决记录。"""
    anchor = row.get("anchor") or {}
    return {
        "status": str(status or ""),
        "note": str(note or ""),
        "updated_at": str(updated_at or ""),
        "identity": row_identity(row),
        "assertion_id": str(assertion_id or row.get("id") or ""),
        "claim": str(row.get("claim") or ""),
        "session": str(anchor.get("session") or ""),
        "entity": str(row.get("entity") or ""),
        "kind": str(row.get("kind") or ""),
        "resolved": True,
    }


def _claim_key(value: str) -> str:
    return " ".join(str(value or "").split())


def _index_rows_by_id(rows: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        rid = str(r.get("id") or "").strip()
        if rid:
            out[rid].append(r)
    return out


def normalize_overrides(
    overrides: dict | None,
    current_rows: list[dict],
    published_rows: list[dict],
    *,
    published_rows_for=None,
) -> tuple[dict[str, dict], dict[str, dict], dict]:
    """把裁决归一为稳定身份，并区分「可安全套用」与「仅保留待迁移」。

    返回 `(render_overrides, storage_overrides, info)`：

    - `render_overrides`：只含可安全套用的稳定身份条目，交给 `render`。
    - `storage_overrides`：可安全迁移的旧键已改写为稳定身份；无法安全对应的
      旧条目原样保留（但不会进入 render，因此不会静默套用）。
    - `info`：`changed` / `migrated` / `dropped`，供调用方决定是否回写。

    `published_rows_for(entry)` 可按裁决的 `updated_at` 选择「裁决记录当时
    已发布的那份快照」；默认统一使用 `published_rows`。

    旧编号只有在对应快照里能唯一对应、且对应内容仍存在于本次聚合结果中
    时才迁移；否则不套用。
    """
    raw = overrides if isinstance(overrides, dict) else {}
    current_by_identity = {row_identity(r): r for r in current_rows}

    def _published_for(entry: dict) -> list[dict]:
        if published_rows_for is None:
            return published_rows
        rows = published_rows_for(entry)
        return rows if rows is not None else published_rows

    current_by_claim: dict[str, list[dict]] = defaultdict(list)
    for r in current_rows:
        ck = _claim_key(r.get("claim"))
        if ck:
            current_by_claim[ck].append(r)

    render: dict[str, dict] = {}
    storage: dict[str, dict] = {}
    migrated: list[tuple[str, str]] = []
    dropped: list[str] = []
    migrated_old_keys: set[str] = set()

    for key, entry in raw.items():
        if not isinstance(entry, dict):
            dropped.append(str(key))
            continue
        key_s = str(key)
        entry_ident = str(entry.get("identity") or "").strip()

        ident = ""
        if key_s.startswith("ov:"):
            ident = key_s
        elif entry_ident.startswith("ov:"):
            ident = entry_ident
        else:
            entry_published = _published_for(entry)
            published_by_id = _index_rows_by_id(entry_published)
            if _looks_like_assertion_id(key_s) or key_s in published_by_id:
                rows = published_by_id.get(key_s) or []
                if len(rows) == 1:
                    candidate = row_identity(rows[0])
                    if candidate in current_by_identity:
                        ident = candidate
                        migrated.append((key_s, ident))
                    else:
                        dropped.append(key_s)
                else:
                    dropped.append(key_s)
            else:
                rows = current_by_claim.get(_claim_key(key_s)) or []
                if len(rows) == 1:
                    ident = row_identity(rows[0])
                    migrated.append((key_s, ident))
                else:
                    dropped.append(key_s)

        if not ident:
            # 保留原键供以后安全迁移，但不进入 render
            storage[key_s] = dict(entry)
            continue

        new_entry = dict(entry)
        new_entry["identity"] = ident
        source_row = current_by_identity.get(ident)
        if source_row is not None:
            # 编号会漂移：展示始终跟随当前已发布编号，绑定仍靠稳定身份
            new_entry["assertion_id"] = str(source_row.get("id") or key_s)
        elif not new_entry.get("assertion_id"):
            new_entry["assertion_id"] = key_s
        if not new_entry.get("claim") and source_row is not None:
            new_entry["claim"] = str(source_row.get("claim") or "")

        render[ident] = new_entry
        storage[ident] = new_entry
        if key_s != ident:
            migrated_old_keys.add(key_s)

    for old_key in migrated_old_keys:
        storage.pop(old_key, None)

    info = {
        "changed": storage != raw,
        "migrated": migrated,
        "dropped": dropped,
    }
    return render, storage, info


def assign_ids(rows: list[dict], prefix: str) -> list[dict]:
    """稳定 id：先按 (场次, claim) 排序再编号，同样输入必然同样输出。"""
    ordered = sorted(rows, key=lambda r: (r.get("anchor", {}).get("session", ""),
                                          r.get("claim", "")))
    out = []
    for i, row in enumerate(ordered, start=1):
        r = dict(row)
        r["id"] = f"{prefix}-{i:03d}"
        out.append(r)
    return out


_PROMO_SPEAKER_RE = re.compile(r"校长|总校长|副校长|招办|专访|宣讲|探校|校方称|校方回应|校方举例|学校称")
_OFFICIAL_DOC_RE = re.compile(
    r"教育局|招考办|招考网|招生指南|梯度线|第三批|官方文件|官网|简章"
)


def normalize_evidence_levels(
    rows: list[dict],
    *,
    overrides: dict[str, dict] | None = None,
) -> int:
    """将直播间单校宣讲/校长专访误标的「官方口径」降格为「校方宣讲口播」。

    覆盖 ``school`` 与 ``topic`` 两条轴的 ``evidence_level == "官方口径"`` 行（已有人工裁决的行跳过）：
      1. 同场次合计出现 >= 4 条「官方口径」断言，且该场次的 ``school`` 官方口径集中在单一学校
         （典型单校宣讲/校长专访直播，避免误伤纯政策解读场），同时本行未引用教育局/招考办等官方文件；或
      2. claim / quote / anchor.session 含校方宣讲/访谈标识，且未引用教育局/招考办等官方文件标识。
    返回被降格修改的行数。
    """
    session_counts: Counter[str] = Counter()
    session_school_entities: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        if not isinstance(row, dict):
            continue
        if str(row.get("evidence_level") or "").strip() != "官方口径":
            continue
        anchor = row.get("anchor") or {}
        session = str(anchor.get("session") or "").strip()
        if not session:
            continue
        claim = str(row.get("claim") or "")
        quote = str(anchor.get("quote") or row.get("quote") or "")
        if _OFFICIAL_DOC_RE.search("\n".join((claim, quote, session))):
            continue
        session_counts[session] += 1
        kind = str(row.get("kind") or "school").strip()
        if kind == "school":
            ent = str(row.get("entity") or row.get("entity_raw") or "").strip()
            if ent:
                session_school_entities[session].add(ent)

    single_school_promo_sessions = {
        sess
        for sess, cnt in session_counts.items()
        if cnt >= 4 and len(session_school_entities.get(sess, ())) == 1
    }

    changed = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        if str(row.get("evidence_level") or "").strip() != "官方口径":
            continue
        if row.get("override") or (overrides and _match_override(row, overrides) is not None):
            continue

        anchor = row.get("anchor") or {}
        session = str(anchor.get("session") or "").strip()

        claim = str(row.get("claim") or "")
        quote = str(anchor.get("quote") or row.get("quote") or "")
        probe = "\n".join((claim, quote, session))
        promo_hit = bool(_PROMO_SPEAKER_RE.search(probe))
        official_hit = bool(_OFFICIAL_DOC_RE.search(probe))

        if (session in single_school_promo_sessions and not official_hit) or (
            promo_hit and not official_hit
        ):
            row["evidence_level"] = "校方宣讲口播"
            changed += 1
    return changed


def dedupe_similar(rows: list[dict], floor: float = 0.75,
                   min_bigrams: int = 6) -> tuple[list[dict], list[dict]]:
    """同一场次内的近似重复合并（两阶段：同属性去重 + 跨属性近重复去重）。

    Pass 1：场次 + attr 相同、且 containment >= floor 时合并。
    Pass 2：同场次跨 attr，若双方 bigram 数均 >= 8 且 containment >= 0.80，
    或共享相同非空 `anchor.transcript_ts` 且 containment >= 0.60，则合并。

    优先级：高置信度 > 非元叙述 > 具体属性（优于 风险/定位/趋势判断）> 更长断言。
    """
    rank = {"high": 0, "mid": 1, "low": 2}

    def _keep_priority(r: dict) -> tuple:
        claim = str(r.get("claim") or "")
        attr = str(r.get("attr") or "")
        return (
            rank.get(r.get("confidence"), 9),
            1 if is_meta_chatter(claim) else 0,
            1 if attr in _VAGUE_ATTRS else 0,
            -len(claim),
            claim,
        )

    ordered = sorted(
        rows,
        key=lambda r: (
            str((r.get("anchor") or {}).get("session") or ""),
            _keep_priority(r),
        ),
    )

    pass1_kept: list[dict] = []
    merged: list[dict] = []
    buckets: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for row in ordered:
        sess = str((row.get("anchor") or {}).get("session") or "")
        attr = str(row.get("attr") or "")
        key = (sess, attr)
        dup = next((k for k in buckets[key]
                    if len(_bigrams(k.get("claim", ""))) >= min_bigrams
                    and len(_bigrams(row.get("claim", ""))) >= min_bigrams
                    and _containment(k.get("claim", ""), row.get("claim", "")) >= floor), None)
        if dup is not None:
            merged.append(row)
            continue
        buckets[key].append(row)
        pass1_kept.append(row)

    kept: list[dict] = []
    sess_buckets: dict[str, list[dict]] = defaultdict(list)
    for row in pass1_kept:
        sess = str((row.get("anchor") or {}).get("session") or "")
        row_claim = row.get("claim", "")
        row_bg = _bigrams(row_claim)
        row_ts = str((row.get("anchor") or {}).get("transcript_ts") or "").strip()

        def _is_cross_dup(k: dict) -> bool:
            k_claim = k.get("claim", "")
            k_bg = _bigrams(k_claim)
            cont = _containment(k_claim, row_claim)
            if len(k_bg) >= 8 and len(row_bg) >= 8 and cont >= 0.80:
                return True
            k_ts = str((k.get("anchor") or {}).get("transcript_ts") or "").strip()
            if row_ts and k_ts and row_ts == k_ts and cont >= 0.60:
                return True
            return False

        dup = next((k for k in sess_buckets[sess] if _is_cross_dup(k)), None)
        if dup is not None:
            merged.append(row)
            continue
        sess_buckets[sess].append(row)
        kept.append(row)
    return kept, merged


def _norm_sub_topic(text: str | None) -> str:
    return " ".join(str(text or "").split())


def _row_year(row: dict) -> str | None:
    ty = str(row.get("target_year") or "").strip()
    if ty:
        if re.fullmatch(r"\d{4}", ty):
            return ty
        norm = schema.normalize_target_year(ty, "")
        if norm:
            return norm
        return ty
    period = row.get("period")
    if period:
        return schema.normalize_target_year(str(period), "")
    return None


def _to_decimal(text: str) -> Decimal | None:
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def _norm_num_token(tok: str) -> str:
    m = _NUM_UNIT_RE.match(tok.strip())
    if not m:
        return tok.strip()
    d = _to_decimal(m.group(1))
    num_s = format(d.normalize(), "f") if d is not None else m.group(1)
    if "." in num_s:
        num_s = num_s.rstrip("0").rstrip(".") or "0"
    unit = m.group(2) or ""
    return f"{num_s}{unit}"


def _numbers_overlap(na: set[str], nb: set[str], claim_a: str, claim_b: str) -> bool:
    """判断两组数字字符串是否存在等价重叠（含 `'6万'` vs `'6'` 等单位写法差异）。"""
    if na & nb:
        return True
    norm_a = {_norm_num_token(x) for x in na}
    norm_b = {_norm_num_token(y) for y in nb}
    if norm_a & norm_b:
        return True

    def _unit_bare_match(unit_tok: str, bare_tok: str, unit_claim: str, bare_claim: str) -> bool:
        mu = _NUM_UNIT_RE.match(unit_tok)
        mb = _NUM_UNIT_RE.match(bare_tok)
        if not mu or not mb or not mu.group(2) or mb.group(2):
            return False
        du, db = _to_decimal(mu.group(1)), _to_decimal(mb.group(1))
        if du is None or db is None or du != db:
            return False
        # 若带单位形式（如 '6万'）同时出现在另一条 claim 中，必然等价
        if unit_tok in bare_claim:
            return True
        # 否则检查 bare_claim 中该裸数字紧跟的单位是否与 unit 冲突（如 6万 vs 6千）
        unit = mu.group(2)
        pat = re.compile(rf"(?<!\d){re.escape(mb.group(1))}\s*([万千百十元块%分人个班岁年届月日号])")
        for m in pat.finditer(bare_claim):
            other_u = m.group(1)
            if other_u != unit:
                return False
        return True

    for x in norm_a:
        for y in norm_b:
            if _unit_bare_match(x, y, claim_a, claim_b) or _unit_bare_match(y, x, claim_b, claim_a):
                return True
            mx, my = _NUM_UNIT_RE.match(x), _NUM_UNIT_RE.match(y)
            if mx and my:
                ux, uy = mx.group(2), my.group(2)
                if (ux in ("万", "千") or uy in ("万", "千")) and ux in _UNIT_SCALE and uy in _UNIT_SCALE:
                    dx, dy = _to_decimal(mx.group(1)), _to_decimal(my.group(1))
                    if dx is not None and dy is not None and dx * _UNIT_SCALE[ux] == dy * _UNIT_SCALE[uy]:
                        return True
    return False


def find_conflicts(rows: list[dict]) -> list[tuple[dict, dict, str]]:
    """启发式冲突检测：同 attr 且话题相近，但数字互斥或正反相反。

    降噪与增强：
    - 同场次内 `_containment >= 0.55` 的近重复断言不判为冲突；
    - 数字对比前先做单位/裸数等价归一（如 `'6万'` vs `'6'`），避免误报 `数字互斥`；
    - 若两条断言均有非空 `sub_topic` 且归一化后不同，不判为冲突（避免学费 vs 报名费误报）；
    - 若两条断言均有年份（`target_year` 或从 `period` 归一）且年份不同，标注为 `跨届变化 (Y1→Y2)`；
    - 若两条断言均有 `anchor.channel`，附带同主播改口 / 跨主播差异上下文。
    """
    pairs: list[tuple[dict, dict, str]] = []
    by_attr: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        if "ambiguous_alias" in " ".join(r.get("flags") or []):
            continue
        by_attr[r.get("attr", "")].append(r)
    for attr, group in by_attr.items():
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                a, b = group[i], group[j]
                sess_a = str((a.get("anchor") or {}).get("session") or "").strip()
                sess_b = str((b.get("anchor") or {}).get("session") or "").strip()
                claim_a = a.get("claim", "")
                claim_b = b.get("claim", "")
                if sess_a and sess_b and sess_a == sess_b and _containment(claim_a, claim_b) >= 0.55:
                    continue
                sub_a = _norm_sub_topic(a.get("sub_topic"))
                sub_b = _norm_sub_topic(b.get("sub_topic"))
                if sub_a and sub_b and sub_a != sub_b:
                    continue
                if not _similar(claim_a, claim_b):
                    continue
                na = {str(n).strip() for n in (a.get("numbers") or []) if str(n).strip()}
                nb = {str(n).strip() for n in (b.get("numbers") or []) if str(n).strip()}
                disjoint_nums = bool(na and nb and not _numbers_overlap(na, nb, claim_a, claim_b))
                opp_neg = _has_negation(claim_a) != _has_negation(claim_b)
                if not disjoint_nums and not opp_neg:
                    continue

                ya, yb = _row_year(a), _row_year(b)
                if ya and yb and ya != yb:
                    y1, y2 = sorted((ya, yb))
                    reason = f"跨届变化 ({y1}→{y2})"
                elif disjoint_nums:
                    reason = f"数字互斥 {sorted(na)} vs {sorted(nb)}"
                else:
                    reason = "一正一反"

                ch_a = str((a.get("anchor") or {}).get("channel") or "").strip()
                ch_b = str((b.get("anchor") or {}).get("channel") or "").strip()
                if ch_a and ch_b:
                    if ch_a == ch_b:
                        reason = f"{reason} [同主播改口: {ch_a}]"
                    else:
                        reason = f"{reason} [跨主播差异: {ch_a} vs {ch_b}]"

                pairs.append((a, b, reason))
    return pairs


@dataclass
class ProfileStats:
    sessions: int
    rows: int
    dropped: int
    drop_reasons: dict[str, int]


def _session_date(session: str) -> str:
    m = re.match(r"(\d{4})(\d{2})(\d{2})", session or "")
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else session


def _row_date(row: dict) -> str:
    anchor = row.get("anchor") or {}
    date = str(anchor.get("date") or "").strip()
    if date:
        return date
    session = str(anchor.get("session") or "").strip()
    return _session_date(session) if session else ""


def _row_channel(row: dict) -> str:
    anchor = row.get("anchor") or {}
    channel = str(anchor.get("channel") or "").strip()
    if channel:
        return channel
    session = str(anchor.get("session") or "").strip()
    if session:
        return str(schema.parse_session_meta(session).get("channel") or "")
    return ""


def _parse_date(value: str):
    from datetime import date as _date

    try:
        return _date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _recent_rows(rows: list[dict], *, max_sessions: int = 3,
                 window_days: int = 14, max_rows: int = 8) -> list[dict]:
    """近期动态：最近 3 场或距最新场次 ≤14 天内的断言，按时间倒序取最多 8 条。"""
    if not rows:
        return []
    sessions = sorted(
        {str((r.get("anchor") or {}).get("session") or "") for r in rows} - {""},
        reverse=True,
    )
    dates_by_session: dict[str, str] = {}
    for r in rows:
        sess = str((r.get("anchor") or {}).get("session") or "")
        if not sess:
            continue
        d = _row_date(r)
        if d and d > dates_by_session.get(sess, ""):
            dates_by_session[sess] = d
    parsed_dates = [p for p in (_parse_date(d) for d in dates_by_session.values()) if p]
    latest = max(parsed_dates) if parsed_dates else None
    eligible: set[str] = set()
    for idx, sess in enumerate(sessions):
        d = _parse_date(dates_by_session.get(sess, ""))
        within = bool(latest and d and (latest - d).days <= window_days)
        if idx < max_sessions or within:
            eligible.add(sess)
    picked = [
        r for r in rows
        if str((r.get("anchor") or {}).get("session") or "") in eligible
    ]
    picked.sort(
        key=lambda r: (
            _row_date(r),
            str((r.get("anchor") or {}).get("session") or ""),
            str(r.get("claim") or ""),
            str(r.get("id") or ""),
        ),
        reverse=True,
    )
    return picked[:max_rows]


def _match_override(row: dict, overrides: dict[str, dict] | None) -> dict | None:
    if not overrides:
        return None
    # 稳定内容+来源身份优先；编号与 claim 键保留给直接调用 render 的兼容路径。
    ident = row_identity(row)
    if ident in overrides:
        return overrides[ident]
    rid = str(row.get("id") or "").strip()
    if rid and rid in overrides:
        return overrides[rid]
    claim = str(row.get("claim") or "").strip()
    if claim and claim in overrides:
        return overrides[claim]
    return None


def _override_badge(ov: dict | None) -> str:
    if not ov:
        return ""
    status = str(ov.get("status") or "").strip().lower()
    if status == "confirmed":
        return "✅ 已证实"
    if status == "refuted":
        return "❌ 已辟谣"
    return f"[{status}]" if status else ""


def _line(row: dict, overrides: dict[str, dict] | None = None) -> str:
    period = str(row.get("period") or "").strip()
    target_year = str(row.get("target_year") or "").strip()
    if period and target_year:
        time_str = period if target_year in period else f"{period}/{target_year}"
    else:
        time_str = period or target_year

    anchor = row.get("anchor") or {}
    channel = str(anchor.get("channel") or "").strip()
    ts = str(anchor.get("transcript_ts") or "").strip()
    ts_str = ts if (not ts or ts.startswith("⏱")) else f"⏱{ts}"

    meta = [m for m in (time_str, channel, ts_str) if m]
    tail = f"（{' · '.join(meta)}）" if meta else ""
    mark = " ⚠" if row.get("confidence") == "low" else ""
    badge_text = _override_badge(_match_override(row, overrides))
    badge = f" {badge_text}" if badge_text else ""
    return f"- {row.get('claim', '').strip()}{tail}{mark}{badge} [{row.get('id')}]"


def render(entity: Entity, rows: list[dict], stats: ProfileStats,
           *, uncovered: list[str] | None = None,
           overrides: dict[str, dict] | None = None) -> str:
    sessions = sorted({r.get("anchor", {}).get("session", "") for r in rows})
    out: list[str] = []
    out.append(f"# {entity.key} — 跨场档案（{len(sessions)} 场 / {len(rows)} 条断言）")
    out.append("")
    out.append("> 由 `wxlive.insights` 自动生成。每条要点带 `[id]`，"
               "id 可在 `assertions.jsonl` 里查到原文锚点（场次 + 逐字 quote）。")
    out.append("> 本档案不含 LLM 二次改写；「疑似冲突」是启发式检测，需人工确认。")
    out.append("")

    # 人工核实裁决置顶区：只要本档案有命中 overrides 的断言即置顶展示
    overridden: list[tuple[dict, dict]] = []
    if overrides:
        for r in sorted(rows, key=lambda x: (x.get("anchor", {}).get("session", ""),
                                             x.get("claim", ""))):
            ov = _match_override(r, overrides)
            if ov is not None:
                overridden.append((r, ov))
    if overridden:
        out.append("## 人工核实裁决")
        out.append("")
        for r, ov in overridden:
            badge = _override_badge(ov) or "人工裁决"
            note = str(ov.get("note") or "").strip()
            updated_at = str(ov.get("updated_at") or "").strip()
            details = [d for d in (note, updated_at) if d]
            detail_str = f"（{' | '.join(details)}）" if details else ""
            out.append(f"- {badge} {r.get('claim', '').strip()} [{r.get('id')}]{detail_str}")
        out.append("")

    by_attr: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_attr[r.get("attr", "未分类")].append(r)

    if entity.kind == "topic":
        core = [r for r in rows
                if r.get("attr") in ("政策规则", "趋势判断")
                and r.get("confidence") == "high"]
        leads = sorted(
            core,
            key=lambda r: (0 if r.get("attr") == "政策规则" else 1,
                           len(r.get("claim", "")),
                           r.get("anchor", {}).get("session", "")),
        )[:3]
        if leads:
            out.append("## 核心速览")
            out.append("")
            for ld in leads:
                out.append(f"- {ld.get('claim', '').strip()} [{ld.get('id')}]")
            out.append("")
    else:
        # 定位速览：优先非元叙述、高置信「定位」断言，避免空洞短句抢占首屏
        loc = [r for r in rows if r.get("attr") == "定位"]
        lead = sorted(
            loc,
            key=lambda r: (
                is_meta_chatter(str(r.get("claim") or "")),
                r.get("confidence") != "high",
                r.get("confidence") == "low",
                len(str(r.get("claim") or "")),
            ),
        )[:1]
        if lead:
            out.append("## 定位速览")
            out.append("")
            out.append(f"- {lead[0].get('claim')} [{lead[0].get('id')}]")
            out.append("")

    primary_attrs = list(schema.attrs_for_kind(entity.kind))
    extra_attrs = [a for a in schema.ALL_ATTRS if a in by_attr and a not in primary_attrs]
    unknown_attrs = sorted(a for a in by_attr if a not in primary_attrs and a not in schema.ALL_ATTRS)

    # 近期动态：打开档案第一屏就能看到最新说法，不用翻上百条历史断言。
    # 只有 1 场且断言很少时省略，避免与下面分类区完全重复。
    if not (len(sessions) <= 1 and len(rows) <= 5):
        recent = _recent_rows(rows)
        if recent:
            out.append("## 近期动态")
            out.append("")
            for r in recent:
                date = _row_date(r) or "未知日期"
                channel = _row_channel(r) or "未知频道"
                attr = str(r.get("attr") or "未分类")
                out.append(
                    f"- {date}（{channel} · {attr}）：{r.get('claim', '').strip()} "
                    f"[{r.get('id')}]"
                )
            out.append("")

    for attr in (*primary_attrs, *extra_attrs, *unknown_attrs):
        group = by_attr.get(attr)
        if not group:
            continue
        out.append(f"## {attr}")
        out.append("")
        for r in sorted(group, key=lambda r: (r.get("anchor", {}).get("session", ""),
                                              r.get("claim", ""))):
            out.append(_line(r, overrides))
        out.append("")

    out.append("## 说法变化时间线")
    out.append("")
    for sess in sorted(sessions, reverse=True):
        group = [r for r in rows if r.get("anchor", {}).get("session") == sess]
        channel = next((_row_channel(r) for r in group if _row_channel(r)), "")
        date = next((_row_date(r) for r in group if _row_date(r)), _session_date(sess))
        out.append(f"- {date}（{channel or '未知频道'}｜{sess}）")
        reps = sorted(
            group,
            key=lambda r: (
                {"high": 0, "mid": 1, "low": 2}.get(r.get("confidence"), 3),
                str(r.get("attr") or ""),
                str(r.get("claim") or ""),
                str(r.get("id") or ""),
            ),
        )[:3]
        for r in reps:
            out.append(f"  - {r.get('claim', '').strip()} [{r.get('id')}]")
        if len(group) > len(reps):
            out.append(f"  - ……等共 {len(group)} 条")
    out.append("")

    conflicts = find_conflicts(rows)
    out.append("## 疑似冲突（启发式，需人工确认）")
    out.append("")
    if not conflicts:
        out.append("- 未检测到。注意：这只说明没有「话题相近 + 数字互斥/正反相反」的组合，"
                   "不等于说法一致。")
    for a, b, why in conflicts[:40]:
        out.append(f"- {why}：{a.get('claim')} [{a.get('id')}] "
                   f"↔ {b.get('claim')} [{b.get('id')}]")
    if len(conflicts) > 40:
        out.append(f"- ……另有 {len(conflicts) - 40} 组，见 report.json")
    out.append("")

    doubts = [r for r in rows
              if r.get("confidence") == "low"
              or r.get("evidence_level") == "家长转述"
              or any(str(f).startswith("ambiguous_alias") for f in (r.get("flags") or []))]
    out.append("## 存疑/未证实")
    out.append("")
    if not doubts:
        out.append("- 无。")
    for r in doubts:
        why = []
        if r.get("confidence") == "low":
            why.append("主播自述不确定")
        if r.get("evidence_level") == "家长转述":
            why.append("家长转述")
        for f in r.get("flags") or []:
            if str(f).startswith("ambiguous_alias"):
                why.append(f"歧义写法 {str(f).split(':', 1)[-1]}")
        out.append(f"- {r.get('claim')}（{'；'.join(why)}）[{r.get('id')}]")
    out.append("")

    out.append("## 覆盖与缺口")
    out.append("")
    out.append(f"- 已覆盖场次：{len(sessions)}")
    if uncovered:
        out.append(f"- 要点层未覆盖（实体只在逐字稿出现）：{len(uncovered)} 场，"
                   f"这些场次**没有**进入本档案，需要单独从逐字稿抽取：")
        for s in uncovered:
            out.append(f"  - {s}")
    out.append(f"- 抽取丢弃：{stats.dropped} 条"
               + (f"（{stats.drop_reasons}）" if stats.dropped else ""))
    out.append("")
    return "\n".join(out)


# ---------- 实体复核清单（2026-12-11 审计） ----------
#
# 逆向审查发现 181 个学校实体里有相当一部分不该单独成档：
#   - 非校名：「大奥/广奥/执奥」是奥班，「二本」是录取批次，「二系」是学校系；
#   - ASR 噪声：「恒国管播」「军中」「军纪」；
#   - 目录外的新学校：「从化六中」「华工附中」——这些是**真学校**，只是还没进目录。
# 自动合并有风险（校区之间不能混，项目规则明确禁止），所以这里只出清单，
# 由人定表，不自动改数据。

def suspect_entities(
    entity_rows: list[tuple["registry.Entity", list[dict]]],
    resolver: "registry.EntityResolver",
) -> list[dict]:
    """挑出「疑似非校名 / 目录外单条」的实体，供人工定表。

    判据全部可核对：断言条数、是否在目录、名字里是否含已知非校名词。
    不猜测语义，只标记。
    """
    curated = (
        resolver.curated_keys() if hasattr(resolver, "curated_keys")
        else frozenset()
    )
    out: list[dict] = []
    for ent, rows in entity_rows:
        if getattr(ent, "kind", "school") != "school":
            continue
        n = len(rows)
        name = str(ent.key or "")
        in_catalog = name in curated
        reasons: list[str] = []
        if n <= 1 and not in_catalog:
            reasons.append("目录外·仅 1 条（可能需补目录）")
        if len(name) <= 2 and not in_catalog:
            reasons.append("过短·目录外")
        if any(t in name for t in ("奥班", "奥")) and not in_catalog:
            reasons.append("疑似班型而非学校")
        if name in ("二本", "一本", "二系", "军中", "军纪"):
            reasons.append("疑似录取批次/系别/ASR")
        if reasons:
            out.append({"key": name, "rows": n, "reasons": reasons})
    return sorted(out, key=lambda x: (x["rows"], x["key"]))


def render_entity_review(suspects: list[dict]) -> str:
    lines = [
        "# 实体复核清单",
        "",
        "> 自动生成，**不做任何合并**。校区之间不得混为一所（项目规则），",
        "> 这里只标出「可能不是学校」「可能还没进目录」的实体，由人决定怎么处理。",
        "",
        f"共 {len(suspects)} 个待定。",
        "",
        "| 实体 | 断言 | 标记 |",
        "|---|---|---|",
    ]
    for s in suspects:
        lines.append(f"| {s['key']} | {s['rows']} | {'、'.join(s['reasons'])} |")
    lines.append("")
    return "\n".join(lines)
