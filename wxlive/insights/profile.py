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

from .registry import Entity
from .verify import ATTRS

ATTR_ORDER = list(ATTRS)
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


def find_conflicts(rows: list[dict]) -> list[tuple[dict, dict, str]]:
    """启发式冲突检测：同 attr 且话题相近，但数字互斥或正反相反。"""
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
                if not _similar(a.get("claim", ""), b.get("claim", "")):
                    continue
                na = {str(n) for n in (a.get("numbers") or []) if str(n).strip()}
                nb = {str(n) for n in (b.get("numbers") or []) if str(n).strip()}
                if na and nb and not (na & nb):
                    pairs.append((a, b, f"数字互斥 {sorted(na)} vs {sorted(nb)}"))
                elif _has_negation(a.get("claim", "")) != _has_negation(b.get("claim", "")):
                    pairs.append((a, b, "一正一反"))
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


def _line(row: dict) -> str:
    period = row.get("period")
    tail = f"（{period}）" if period else ""
    conf = row.get("confidence")
    mark = " ⚠" if conf == "low" else ""
    return f"- {row.get('claim','').strip()}{tail}{mark} [{row.get('id')}]"


def render(entity: Entity, rows: list[dict], stats: ProfileStats,
           *, uncovered: list[str] | None = None) -> str:
    sessions = sorted({r.get("anchor", {}).get("session", "") for r in rows})
    out: list[str] = []
    out.append(f"# {entity.key} — 跨场档案（{len(sessions)} 场 / {len(rows)} 条断言）")
    out.append("")
    out.append("> 由 `wxlive.insights` 自动生成。每条要点带 `[id]`，"
               "id 可在 `assertions.jsonl` 里查到原文锚点（场次 + 逐字 quote）。")
    out.append(f"> 本档案不含 LLM 二次改写；「疑似冲突」是启发式检测，需人工确认。")
    out.append("")

    by_attr: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_attr[r.get("attr", "未分类")].append(r)

    # 定位速览：挑最短的高置信「定位」断言，不假装是一句话总结
    loc = [r for r in rows if r.get("attr") == "定位"]
    lead = sorted(loc, key=lambda r: (r.get("confidence") != "high",
                                      len(r.get("claim", ""))))[:1]
    if lead:
        out.append("## 定位速览")
        out.append("")
        out.append(f"- {lead[0].get('claim')} [{lead[0].get('id')}]")
        out.append("")

    for attr in ATTR_ORDER:
        group = by_attr.get(attr)
        if not group:
            continue
        out.append(f"## {attr}")
        out.append("")
        for r in sorted(group, key=lambda r: (r.get("anchor", {}).get("session", ""),
                                              r.get("claim", ""))):
            out.append(_line(r))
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
