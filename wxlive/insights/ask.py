"""L4：跨场 Ask 问答（两阶段检索 + 受约束流式作答 + [ID] 强校验）。

- 检索完全基于 `all_assertions.jsonl` 与 `EntityResolver`，0 向量库依赖。
- 无匹配时直接返回短路提示，**不调 LLM 瞎编**。
- LLM 不可用/失败时降级返回检索到的证据清单，不抛异常。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date as _date
from pathlib import Path
from typing import Any

from . import brief, registry, schema, store
from .extract import LlmConfig

_DOMAIN_TERMS: tuple[str, ...] = tuple(dict.fromkeys((
    *schema.ALL_ATTRS,
    "学费", "住宿", "密考", "分层", "时间", "对比", "变化", "推荐",
    "费用", "分数线", "录取", "均分", "门槛", "简历", "杯赛", "摇号",
    "对口", "指标", "中考", "出口", "管理", "风险", "招生", "开放日",
    "面谈", "报名", "政策", "趋势", "班型", "重点班", "户籍", "学籍",
    "跨区", "补录", "定位", "成绩", "住宿", "走读", "性价比", "择校",
)))

_YEAR_RE = re.compile(r"(20\d{2}|\d{2}\s*[年届级])")
_ASCII_TOKEN_RE = re.compile(r"[A-Za-z0-9]{2,}")
_PUNCT_RE = re.compile(r"[^0-9A-Za-z一-鿿]+")


@dataclass
class AskResult:
    answer: str
    citations: list[dict] = field(default_factory=list)
    matched_count: int = 0
    model: str = ""
    invalid_ids: list[str] = field(default_factory=list)
    fallback: bool = False
    question: str = ""
    cited_ids: list[str] = field(default_factory=list)
    matched_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "answer": self.answer,
            "citations": [dict(c) for c in self.citations],
            "matched_count": self.matched_count,
            "model": self.model,
            "invalid_ids": list(self.invalid_ids),
            "fallback": self.fallback,
            "question": self.question,
            "cited_ids": list(self.cited_ids),
            "matched_ids": list(self.matched_ids),
        }

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)


def _row_entity(row: dict) -> str:
    return str(row.get("entity") or row.get("entity_raw") or "").strip()


def _row_date(row: dict) -> str:
    anchor = row.get("anchor") or {}
    d = str(anchor.get("date") or "").strip()
    if d:
        return d
    session = str(anchor.get("session") or "").strip()
    return str(schema.parse_session_meta(session).get("date") or "") if session else ""


def _row_channel(row: dict) -> str:
    anchor = row.get("anchor") or {}
    ch = str(anchor.get("channel") or "").strip()
    if ch:
        return ch
    session = str(anchor.get("session") or "").strip()
    return str(schema.parse_session_meta(session).get("channel") or "") if session else ""


def _row_text(row: dict) -> str:
    anchor = row.get("anchor") or {}
    return " ".join(str(x or "") for x in (
        row.get("entity"), row.get("entity_raw"), row.get("attr"),
        row.get("sub_topic"), row.get("claim"), anchor.get("quote"),
        row.get("period"), row.get("target_year"),
    ))


def _bigrams(text: str) -> set[str]:
    s = _PUNCT_RE.sub("", text or "")
    return {s[i:i + 2] for i in range(len(s) - 1)} if len(s) > 1 else set()


def _parse_date(value: str) -> _date | None:
    try:
        return _date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _matched_entities(question: str, resolver: registry.EntityResolver) -> dict[str, set[str]]:
    """识别问题命中的实体（含别名/关键词）→ {entity_key: terms}。"""
    matched: dict[str, set[str]] = {}
    for ent in getattr(resolver, "entities", []):
        terms: set[str] = set()
        if ent.key and ent.key in question:
            terms.add(ent.key)
        if ent.kind == "topic":
            hit = ent.keyword_hit(question)
            if hit:
                terms.add(hit)
        else:
            hit = ent.alias_hit(question)
            if hit:
                terms.add(hit)
        if not terms:
            hit = ent.keyword_hit(question)
            if hit:
                terms.add(hit)
        if terms:
            matched[ent.key] = terms
            matched[ent.key].update(ent.aliases)
    return matched


def _question_terms(question: str) -> tuple[list[str], list[str]]:
    """提取问题中的领域关键词/属性词与年份词。"""
    q = question or ""
    terms = [t for t in _DOMAIN_TERMS if t and t in q]
    terms.extend(_ASCII_TOKEN_RE.findall(q))
    years: list[str] = []
    for m in _YEAR_RE.finditer(q):
        raw = re.sub(r"\s+", "", m.group(1))
        if raw[:2] in ("19", "20") and len(raw) == 4:
            years.append(raw)
        else:
            digits = re.match(r"(\d{2})", raw)
            if digits:
                years.append(f"20{digits.group(1)}")
                years.append(f"{digits.group(1)}年")
    return list(dict.fromkeys(terms)), list(dict.fromkeys(years))


def retrieve_assertions(
    question: str,
    rows: list[dict],
    resolver: registry.EntityResolver,
    *,
    limit: int = 30,
) -> list[dict]:
    """纯函数检索：实体/别名 + 属性 + 关键词 + 年份 + 时间新鲜度打分，带场次多样性。"""
    q = (question or "").strip()
    if not q or not rows or limit <= 0:
        return []
    matched = _matched_entities(q, resolver)
    matched_keys = set(matched)
    q_terms, q_years = _question_terms(q)
    q_bigrams = _bigrams(q)

    parsed_dates = [d for d in (_parse_date(_row_date(r)) for r in rows) if d]
    latest = max(parsed_dates) if parsed_dates else None

    scored: list[tuple[float, str, dict]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        entity = _row_entity(row)
        text = _row_text(row)
        attr = str(row.get("attr") or "")
        claim = str(row.get("claim") or "")
        quote = str((row.get("anchor") or {}).get("quote") or "")
        sub_topic = str(row.get("sub_topic") or "")

        relevance = 0.0
        # 1) 实体命中（规范名或别名）：问句点名了实体时只保留命中实体的断言
        if matched_keys:
            ent_obj = resolver.get(entity) if hasattr(resolver, "get") else None
            canonical = ent_obj.key if ent_obj is not None else entity
            if canonical in matched_keys or entity in matched_keys:
                relevance += 5.0
            else:
                continue
        # 2) 属性/子维度/关键词命中
        for term in q_terms:
            if term and term == attr:
                relevance += 3.0
            elif term and term in attr:
                relevance += 2.5
            elif term and term in sub_topic:
                relevance += 2.0
            elif term and (term in claim or term in quote):
                relevance += 1.5
        # 3) 问句与断言文本的二元组重叠
        if q_bigrams:
            rb = _bigrams(f"{claim} {quote} {sub_topic}")
            shared = q_bigrams & rb
            if shared:
                relevance += min(3.0, 0.6 * len(shared))
        # 4) 年份/届别命中
        if q_years:
            row_years = f"{row.get('period') or ''} {row.get('target_year') or ''} {claim}"
            if any(y and y in row_years for y in q_years):
                relevance += 2.0

        if relevance < 1.0:
            continue

        freshness = 0.0
        rd = _parse_date(_row_date(row))
        if latest and rd:
            days = (latest - rd).days
            if days <= 30:
                freshness = 1.5
            elif days <= 90:
                freshness = 0.8
        scored.append((relevance + freshness, claim, row))

    if not scored:
        return []
    scored.sort(
        key=lambda item: (
            -item[0],
            _row_date(item[2]),
            str(item[2].get("id") or ""),
            item[1],
        )
    )

    # 场次多样性：同一实体不同日期的断言优先覆盖，方便回答“变化类”问题。
    remaining = list(scored)
    selected: list[dict] = []
    used_ed: set[tuple[str, str]] = set()
    used_entity: set[str] = set()
    while remaining and len(selected) < limit:
        best_i = 0
        best_key: tuple[float, str, int] | None = None
        for i, (score, _claim, row) in enumerate(remaining):
            ed = (_row_entity(row), _row_date(row))
            bonus = 0.0
            if ed not in used_ed:
                bonus += 1.5
            elif _row_entity(row) not in used_entity:
                bonus += 0.5
            key = (score + bonus, _row_date(row), -i)
            if best_key is None or key > best_key:
                best_key = key
                best_i = i
        _score, _claim, chosen = remaining.pop(best_i)
        selected.append(chosen)
        used_ed.add((_row_entity(chosen), _row_date(chosen)))
        used_entity.add(_row_entity(chosen))
    return selected


def _citation(row: dict) -> dict[str, str]:
    anchor = row.get("anchor") or {}
    return {
        "id": str(row.get("id") or ""),
        "entity": _row_entity(row),
        "attr": str(row.get("attr") or ""),
        "date": _row_date(row),
        "channel": _row_channel(row),
        "claim": str(row.get("claim") or ""),
        "quote": str(anchor.get("quote") or ""),
        "session": str(anchor.get("session") or ""),
        "time": str(anchor.get("transcript_ts") or ""),
    }


def _evidence_lines(rows: list[dict], *, max_rows: int = 30) -> list[str]:
    out: list[str] = []
    for row in rows[:max_rows]:
        rid = str(row.get("id") or "").strip()
        rid_s = f"[{rid}] " if rid else ""
        date = _row_date(row)
        channel = _row_channel(row)
        meta = " ".join(p for p in (date, channel) if p)
        quote = str((row.get("anchor") or {}).get("quote") or "").strip()
        out.append(
            f"- {rid_s}{meta} {_row_entity(row)}（{row.get('attr') or ''}）："
            f"{str(row.get('claim') or '').strip()}"
            + (f" ｜原文：{quote}" if quote else "")
        )
    return out


def _fallback_answer(rows: list[dict], *, reason: str = "") -> tuple[str, list[dict]]:
    top = rows[:8]
    lines = [
        reason or "当前 AI 综合暂不可用，以下为检索到的相关已验证记录：",
        "",
        *_evidence_lines(top),
    ]
    return "\n".join(lines), top


def build_ask_prompt(question: str, rows: list[dict]) -> str:
    return (
        "你在做广州小升初跨场直播知识库问答。请只根据下方给定的已验证断言证据回答问题。\n\n"
        "硬约束：\n"
        "1. 只能使用给定证据，不要编造证据里没有的事实或数字；证据不足就明确说「现有证据未覆盖」。\n"
        "2. 每条关键结论末尾必须附对应断言编号 [ID]，只能使用证据中出现的 [ID]。\n"
        "3. 如果证据之间存在矛盾或不同主播口径不同，直接并列列出并注明各自 [ID]，不要替用户选边。\n"
        "4. 回答控制在 500 字以内，条理清晰。\n\n"
        "## 证据\n"
        + "\n".join(_evidence_lines(rows))
        + f"\n\n## 问题\n{question}\n"
    )


def ask_knowledge_base(
    question: str,
    data_dir: Path | str,
    cfg: LlmConfig | None,
    *,
    limit: int = 30,
) -> AskResult:
    q = (question or "").strip()
    if not q:
        raise ValueError("问题不能为空")
    limit = max(1, min(int(limit or 30), 100))
    root_dir = store.root(data_dir)
    rows = brief._read_all_rows(root_dir / "all_assertions.jsonl")
    resolver = registry.build_resolver(root_dir / "entities.json")
    matched = retrieve_assertions(q, rows, resolver, limit=limit)
    if not rows or not matched:
        return AskResult(
            answer="当前知识库未检索到与该问题相关的已验证记录。",
            citations=[],
            matched_count=0,
            model="",
            invalid_ids=[],
            fallback=False,
            question=q,
        )

    matched_ids = [str(r.get("id") or "") for r in matched if str(r.get("id") or "")]
    if cfg is None or not str(getattr(cfg, "endpoint", "") or "").strip() \
            or not str(getattr(cfg, "model", "") or "").strip():
        answer, cites = _fallback_answer(matched)
        return AskResult(
            answer=answer,
            citations=[_citation(r) for r in cites],
            matched_count=len(matched),
            model="",
            invalid_ids=[],
            fallback=True,
            question=q,
            cited_ids=[],
            matched_ids=matched_ids,
        )

    prompt = build_ask_prompt(q, matched)
    text, model_name, _switched, err = brief._stream_complete(
        prompt, cfg, label="insights:ask", max_tokens=12000,
    )
    if not text:
        answer, cites = _fallback_answer(
            matched, reason=f"AI 综合暂不可用（{err or 'llm_failed'}），以下为检索到的相关已验证记录：",
        )
        return AskResult(
            answer=answer,
            citations=[_citation(r) for r in cites],
            matched_count=len(matched),
            model=model_name,
            invalid_ids=[],
            fallback=True,
            question=q,
            cited_ids=[],
            matched_ids=matched_ids,
        )

    check = brief.validate_brief_citations(text, matched_ids)
    if not check.citation_ok:
        text = brief.append_citation_warning(text, check.invalid_ids)
    by_id = {
        str(r.get("id") or ""): r for r in matched if str(r.get("id") or "")
    }
    cited_rows = [by_id[cid] for cid in check.cited_ids if cid in by_id]
    if not cited_rows:
        cited_rows = matched[: min(6, len(matched))]
    return AskResult(
        answer=text.strip(),
        citations=[_citation(r) for r in cited_rows],
        matched_count=len(matched),
        model=model_name,
        invalid_ids=check.invalid_ids,
        fallback=False,
        question=q,
        cited_ids=check.cited_ids,
        matched_ids=matched_ids,
    )
