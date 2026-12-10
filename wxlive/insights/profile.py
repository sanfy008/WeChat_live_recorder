"""L2：断言 -> 跨场档案。

这里**不调 LLM**。档案的每个字都由断言拼出来，每条都带 [id]。
理由：试点证明断言层已经能做 100% 可回原文，如果档案层再用一次 LLM，
就等于把可核验的东西重新变成不可核验的——那正是要避免的。

「互相矛盾」用启发式检测，并且**明确标注是启发式**：
同一 attr 下两条断言话题相近、但数字互斥或一正一反。误报会有，
所以它只用于提示人去看，不作为结论。
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass

from . import schema
from .registry import Entity

ATTR_ORDER = list(schema.SCHOOL_ATTRS)
_NEG = ("不", "没有", "没", "差", "无", "不如", "低于")
_PUNCT = re.compile(r"[^0-9A-Za-z一-鿿]+")  # 只保留中英文与数字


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
    return any(n in (text or "") for n in _NEG)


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


def dedupe_similar(rows: list[dict], floor: float = 0.75,
                   min_bigrams: int = 6) -> tuple[list[dict], list[dict]]:
    """同一场次内的近似重复合并。

    实测成因：一份要点里同一句话会同时出现在「主要话题」和
    「提到的学校与评价」两节，抽取时两节都命中，就落了两条
    （HS-018/019/020 是同一件事的三种措辞）。

    只在场次 + attr 都相同、且措辞相似度 >= floor 时才合并，
    避免把「同校不同方面」的两条真信息并掉。合并保留 confidence 更高的一条。
    """
    rank = {"high": 0, "mid": 1, "low": 2}
    kept: list[dict] = []
    merged: list[dict] = []
    buckets: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for row in sorted(rows, key=lambda r: (r.get("anchor", {}).get("session", ""),
                                           rank.get(r.get("confidence"), 9),
                                           r.get("claim", ""))):
        key = (row.get("anchor", {}).get("session", ""), row.get("attr", ""))
        dup = next((k for k in buckets[key]
                    if len(_bigrams(k.get("claim", ""))) >= min_bigrams
                    and len(_bigrams(row.get("claim", ""))) >= min_bigrams
                    and _containment(k.get("claim", ""), row.get("claim", "")) >= floor), None)
        if dup is not None:
            merged.append(row)
            continue
        buckets[key].append(row)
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


def find_conflicts(rows: list[dict]) -> list[tuple[dict, dict, str]]:
    """启发式冲突检测：同 attr 且话题相近，但数字互斥或正反相反。

    降噪与增强：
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
                sub_a = _norm_sub_topic(a.get("sub_topic"))
                sub_b = _norm_sub_topic(b.get("sub_topic"))
                if sub_a and sub_b and sub_a != sub_b:
                    continue
                if not _similar(a.get("claim", ""), b.get("claim", "")):
                    continue
                na = {str(n) for n in (a.get("numbers") or []) if str(n).strip()}
                nb = {str(n) for n in (b.get("numbers") or []) if str(n).strip()}
                disjoint_nums = bool(na and nb and not (na & nb))
                opp_neg = _has_negation(a.get("claim", "")) != _has_negation(b.get("claim", ""))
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


def _match_override(row: dict, overrides: dict[str, dict] | None) -> dict | None:
    if not overrides:
        return None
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
        # 定位速览：挑最短的高置信「定位」断言，不假装是一句话总结
        loc = [r for r in rows if r.get("attr") == "定位"]
        lead = sorted(loc, key=lambda r: (r.get("confidence") != "high",
                                          len(r.get("claim", ""))))[:1]
        if lead:
            out.append("## 定位速览")
            out.append("")
            out.append(f"- {lead[0].get('claim')} [{lead[0].get('id')}]")
            out.append("")

    primary_attrs = list(schema.attrs_for_kind(entity.kind))
    extra_attrs = [a for a in schema.ALL_ATTRS if a in by_attr and a not in primary_attrs]
    unknown_attrs = sorted(a for a in by_attr if a not in primary_attrs and a not in schema.ALL_ATTRS)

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
    for sess in sessions:
        group = [r for r in rows if r.get("anchor", {}).get("session") == sess]
        ids = "".join(f"[{r.get('id')}]" for r in group)
        attrs = "、".join(sorted({r.get("attr", "") for r in group}))
        out.append(f"- {_session_date(sess)}（{sess}）：{attrs} {ids}")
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
