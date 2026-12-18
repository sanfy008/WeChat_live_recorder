"""L3.5：自动复盘简报（确定性骨架 0 LLM 保底 + 可选 AI 综合 + [ID] 强校验）。

设计要点：
- 简报只消费 L2 已验证断言与 `compute_diff` 结果，**不读单场要点**，
  因此不会反向污染单场整理/抽取主链路。
- 任何 LLM 异常、空正文、无新增断言都会降级到 `render_deterministic_brief`
  并记录 `mode="fallback"` 与原因，绝不阻塞构建主流程。
- 落盘：`insights/latest_brief.md`、`insights/briefs/YYYY-MM-DD.md`、
  `insights/brief_meta.json`。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .. import postprocess
from . import extract, profile, schema, store, views

# 编号必须以字母开头（如 HF-001 / E4BEF-009 / TXK-676），避免把方括号日期
# `[12-15]` / `[2026-12]` 误判为非法断言 ID。
_CITE_RE = re.compile(r"\[([A-Za-z][A-Za-z0-9]*-\d+)\]")
# 网关将 reasoning_tokens 计入 max_tokens：6000 在 deepseek 思考变长时易触发
# finish_reason=length 空正文，放到 16000 不增加正常停止时的输出成本。
BRIEF_MAX_TOKENS = 16000

_BRIEF_HEADERS = (
    "## 一句话总览",
    "## 本期核心新情报（相对历史）",
    "## 口径变化与值得留意的分歧",
    "## 近期招生动作与时间节点提醒",
    "## 重点学校一句话更新",
)


@dataclass
class CitationCheck:
    cited_ids: list[str] = field(default_factory=list)
    invalid_ids: list[str] = field(default_factory=list)
    citation_ok: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "cited_ids": list(self.cited_ids),
            "invalid_ids": list(self.invalid_ids),
            "citation_ok": self.citation_ok,
        }

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)


@dataclass
class BriefResult:
    text: str
    mode: str = "deterministic"      # ai / deterministic / fallback
    model: str = ""
    cited_ids: list[str] = field(default_factory=list)
    invalid_ids: list[str] = field(default_factory=list)
    citation_ok: bool = True
    added_rows: int = 0
    new_sessions: int = 0
    reason: str = ""
    switched_from: list[str] = field(default_factory=list)
    prev_label: str = ""
    cur_label: str = ""
    generated_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))

    def to_meta(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "mode": self.mode,
            "model": self.model,
            "cited_ids": list(self.cited_ids),
            "invalid_ids": list(self.invalid_ids),
            "citation_ok": self.citation_ok,
            "added_rows": self.added_rows,
            "new_sessions": self.new_sessions,
            "reason": self.reason,
            "switched_from": list(self.switched_from),
            "prev_label": self.prev_label,
            "cur_label": self.cur_label,
        }

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)


def validate_brief_citations(text: str, valid_ids: set[str] | list[str] | tuple[str, ...]) -> CitationCheck:
    """提取文本中的全部 `[ID]` 并核对是否在合法断言集合内。

    不存在于 `valid_ids` 的编号必须显式记录为 `invalid_ids`，绝不静默放行。
    """
    valid = {str(x).strip() for x in (valid_ids or []) if str(x).strip()}
    cited: list[str] = []
    invalid: list[str] = []
    for m in _CITE_RE.finditer(text or ""):
        cid = m.group(1)
        if cid not in cited:
            cited.append(cid)
        if cid not in valid and cid not in invalid:
            invalid.append(cid)
    return CitationCheck(cited_ids=cited, invalid_ids=invalid, citation_ok=not invalid)


def append_citation_warning(text: str, invalid_ids: list[str]) -> str:
    if not invalid_ids:
        return text
    ids = "、".join(f"[{i}]" for i in invalid_ids)
    return (
        (text or "").rstrip()
        + "\n\n---\n\n"
        + "### ⚠ 引用校验警示\n\n"
        + f"以下引用编号不存在于本期合法断言集合中，相关内容请勿采信：{ids}\n"
    )


def _row_date(row: dict) -> str:
    anchor = row.get("anchor") or {}
    date = str(anchor.get("date") or "").strip()
    if date:
        return date
    session = str(anchor.get("session") or "").strip()
    if not session:
        return ""
    return str(schema.parse_session_meta(session).get("date") or "")


def _row_channel(row: dict) -> str:
    anchor = row.get("anchor") or {}
    channel = str(anchor.get("channel") or "").strip()
    if channel:
        return channel
    session = str(anchor.get("session") or "").strip()
    if not session:
        return ""
    return str(schema.parse_session_meta(session).get("channel") or "")


def _row_entity(row: dict) -> str:
    return str(row.get("entity") or row.get("entity_raw") or "未标注").strip() or "未标注"


def build_brief_context(
    diff: dict,
    all_rows: list[dict],
    prev_rows: list[dict],
    *,
    max_added: int = 60,
    max_actions: int = 20,
    max_conflicts: int = 10,
) -> dict[str, Any]:
    """构造结构化复盘上下文（纯函数，0 LLM）。"""
    added = [r for r in (diff.get("added_rows") or []) if isinstance(r, dict)]
    new_sessions = list(diff.get("new_sessions") or [])
    actions = [
        r for r in (diff.get("new_actions") or [])
        if isinstance(r, dict) and not profile.is_meta_chatter(str(r.get("claim") or ""))
    ]
    conflicts = list(diff.get("new_conflicts") or [])

    valid_ids: list[str] = []
    id_to_row: dict[str, dict] = {}
    for r in all_rows or []:
        if not isinstance(r, dict):
            continue
        rid = str(r.get("id") or "").strip()
        if rid:
            id_to_row[rid] = r
            if rid not in valid_ids:
                valid_ids.append(rid)

    prev_by_entity: dict[str, list[dict]] = {}
    for r in prev_rows or []:
        if not isinstance(r, dict):
            continue
        prev_by_entity.setdefault(_row_entity(r), []).append(r)

    added_by_entity: dict[str, list[dict]] = {}
    for r in added:
        added_by_entity.setdefault(_row_entity(r), []).append(r)

    entity_history: dict[str, dict[str, Any]] = {}
    for ent in sorted(set(added_by_entity) | set((diff.get("added_by_entity") or {}).keys())):
        prevs = sorted(
            prev_by_entity.get(ent, []),
            key=lambda r: (
                _row_date(r),
                str((r.get("anchor") or {}).get("session") or ""),
                str(r.get("id") or ""),
            ),
        )
        latest = prevs[-1] if prevs else None
        added_list = added_by_entity.get(ent) or []
        if not added_list and isinstance(diff.get("added_by_entity"), dict):
            added_list = list(diff.get("added_by_entity").get(ent) or [])
        entity_history[ent] = {
            "entity": ent,
            "kind": str((latest or (added_list[0] if added_list else {})).get("kind") or "school"),
            "prev_count": len(prevs),
            "latest_prev_claim": str(latest.get("claim") or "") if latest else "",
            "latest_prev_date": _row_date(latest) if latest else "",
            "latest_prev_id": str(latest.get("id") or "") if latest else "",
            "added_count": len(added_list),
            "status": "首次出现" if not prevs else "有更新",
        }

    stats = dict(diff.get("stats") or {})
    return {
        "stats": stats,
        "new_sessions": new_sessions,
        "added_rows": added[:max_added],
        "added_total": len(added),
        "added_by_entity": added_by_entity,
        "new_actions": actions[:max_actions],
        "new_actions_total": len(actions),
        "new_conflicts": conflicts[:max_conflicts],
        "new_conflicts_total": len(conflicts),
        "entity_history": entity_history,
        "valid_ids": valid_ids,
        "id_to_row": id_to_row,
    }


def _id_suffix(row: dict) -> str:
    rid = str(row.get("id") or "").strip()
    return f" [{rid}]" if rid else ""


def render_deterministic_brief(
    ctx: dict,
    *,
    prev_label: str = "",
    cur_label: str = "",
) -> str:
    """0 LLM 确定性骨架：任何情况下都能产出结构完整、可核验的简报。"""
    stats = ctx.get("stats") or {}
    added_rows = ctx.get("added_rows") or []
    added_total = int(ctx.get("added_total", len(added_rows)) or 0)
    new_sessions = ctx.get("new_sessions") or []
    actions = ctx.get("new_actions") or []
    actions_total = int(ctx.get("new_actions_total", len(actions)) or 0)
    conflicts = ctx.get("new_conflicts") or []
    conflicts_total = int(ctx.get("new_conflicts_total", len(conflicts)) or 0)
    added_by_entity = ctx.get("added_by_entity") or {}
    entity_history = ctx.get("entity_history") or {}

    out: list[str] = [
        "# AI 复盘简报",
        "",
        f"> 基线：{prev_label or '无历史基线'} → 当前：{cur_label or '最新'}｜确定性骨架（0 LLM 保底）",
        "",
        "## 概览指标",
        "",
        f"- 断言总量：{stats.get('prev_rows', 0)} → {stats.get('cur_rows', 0)} 条"
        f"（本期新增 {added_total} / 移除 {stats.get('removed_rows', 0)}）",
        f"- 新增场次：{len(new_sessions)} 场",
        f"- 涉及实体：{len(added_by_entity)} 个",
        f"- 新增招生动作/时间节点：{actions_total} 条",
        f"- 新增疑似冲突：{conflicts_total} 组",
        "",
        "## 本期新增核心动作与时间节点",
        "",
    ]
    if not actions:
        out.append("- 本期无新增招生动作或时间节点。")
    else:
        for r in actions:
            ent = _row_entity(r)
            attr = str(r.get("attr") or "").strip()
            date = _row_date(r)
            channel = _row_channel(r)
            meta = "｜".join(p for p in (attr, date, channel) if p)
            meta_str = f"（{meta}）" if meta else ""
            out.append(f"- **{ent}**{meta_str}：{str(r.get('claim') or '').strip()}{_id_suffix(r)}")
        if actions_total > len(actions):
            out.append(f"- ……另有 {actions_total - len(actions)} 条，见 weekly_diff.md")
    out.append("")

    out.append("## 新增冲突与分歧")
    out.append("")
    if not conflicts:
        out.append("- 本期未检测到新增疑似冲突。")
    else:
        for item in conflicts:
            try:
                a, b, why = item
            except (TypeError, ValueError):
                continue
            ent = _row_entity(a) if isinstance(a, dict) else "未标注"
            out.append(
                f"- **{ent}**（{why}）：{str(a.get('claim') or '').strip()}{_id_suffix(a)}"
                f" ↔ {str(b.get('claim') or '').strip()}{_id_suffix(b)}"
            )
        if conflicts_total > len(conflicts):
            out.append(f"- ……另有 {conflicts_total - len(conflicts)} 组，见 weekly_diff.md")
    out.append("")

    out.append("## 重点实体变化")
    out.append("")
    if not added_by_entity:
        out.append("- 本期无新增断言。")
    else:
        for ent in sorted(added_by_entity, key=lambda k: (-len(added_by_entity[k]), k)):
            rows = sorted(
                added_by_entity[ent],
                key=lambda r: (_row_date(r), str(r.get("claim") or "")),
                reverse=True,
            )
            hist = entity_history.get(ent) or {}
            status = str(hist.get("status") or ("首次出现" if not hist.get("prev_count") else "有更新"))
            prev_count = int(hist.get("prev_count") or 0)
            out.append(
                f"- **{ent}**（{status}｜本期 +{len(rows)} 条 / 历史 {prev_count} 条）"
            )
            for r in rows[:3]:
                out.append(f"  - {str(r.get('claim') or '').strip()}{_id_suffix(r)}")
            if len(rows) > 3:
                out.append(f"  - ……另有 {len(rows) - 3} 条")
            latest_prev = str(hist.get("latest_prev_claim") or "").strip()
            if latest_prev:
                pid = str(hist.get("latest_prev_id") or "").strip()
                pid_s = f" (历史快照 {pid})" if pid else ""
                pdate = str(hist.get("latest_prev_date") or "").strip()
                when = f"（{pdate}）" if pdate else ""
                out.append(f"  - 历史最近口径{when}：{latest_prev}{pid_s}")
    out.append("")
    return "\n".join(out)


def _stream_complete(
    prompt: str,
    cfg: extract.LlmConfig,
    *,
    label: str,
    max_tokens: int = BRIEF_MAX_TOKENS,
) -> tuple[str, str, list[str], str]:
    """流式补全 + 备用模型自动切换。返回 (text, model, switched_from, error)。"""
    candidates = cfg.candidate_models() or ([cfg.model] if cfg.model else [])
    switched_from: list[str] = []
    last_err = ""
    for idx, model_name in enumerate(candidates):
        has_next = idx + 1 < len(candidates)
        delays: tuple[float, ...] = () if has_next else (3.0, 8.0)
        timeout = min(int(getattr(cfg, "timeout", 180) or 180), postprocess.STREAM_STALL_SECONDS)
        try:
            text, meta, _retries = postprocess._complete_multi_with_retry(
                [{"role": "user", "content": prompt}],
                model=model_name,
                endpoint=cfg.endpoint,
                api_key=cfg.api_key,
                max_tokens=max_tokens,
                timeout=timeout,
                reasoning_effort=cfg.effort,
                max_continuations=1,
                retry_delays=delays,
                label=f"{label}[{model_name}]",
                stream=True,
            )
        except Exception as exc:  # noqa: BLE001
            model_not_found = postprocess.is_model_not_found_error(exc)
            err = (
                f"llm_error:{type(exc).__name__}:"
                f"{postprocess.safe_error_message(exc)}"
            )
            last_err = err
            if has_next and (model_not_found or extract.is_switchable_error(err)):
                switched_from.append(f"{model_name}({err[:60]})")
                continue
            return "", model_name, switched_from, err
        if meta.get("empty"):
            err = (
                f"llm_empty_content(reasoning_chars={meta.get('reasoning_chars', 0)},"
                f"finish={meta.get('finish_reason')})"
            )
            last_err = err
            if has_next:
                switched_from.append(f"{model_name}({err[:60]})")
                continue
            return "", model_name, switched_from, err
        txt = (text or "").strip()
        if not txt:
            last_err = "empty_content"
            if has_next:
                switched_from.append(f"{model_name}(empty_content)")
                continue
            return "", model_name, switched_from, last_err
        return txt, model_name, switched_from, ""
    return "", (candidates[-1] if candidates else ""), switched_from, last_err or "no_model"


def _build_ai_prompt(ctx: dict, *, prev_label: str = "", cur_label: str = "") -> str:
    lines: list[str] = []
    for r in ctx.get("added_rows") or []:
        rid = str(r.get("id") or "").strip()
        rid_s = f"[{rid}] " if rid else ""
        date = _row_date(r)
        channel = _row_channel(r)
        ent = _row_entity(r)
        attr = str(r.get("attr") or "").strip()
        claim = str(r.get("claim") or "").strip()
        quote = str((r.get("anchor") or {}).get("quote") or "").strip()[:80]
        meta = " ".join(p for p in (date, channel) if p)
        lines.append(
            f"- {rid_s}{meta} {ent}（{attr}）：{claim}"
            + (f" ｜原文：{quote}" if quote else "")
        )
    if not lines:
        lines.append("- （本期无新增断言）")
    history_lines = []
    for ent in sorted(ctx.get("entity_history") or {}):
        h = ctx["entity_history"][ent]
        latest = str(h.get("latest_prev_claim") or "").strip()
        history_lines.append(
            f"- {ent}：{h.get('status', '')}，历史 {h.get('prev_count', 0)} 条"
            + (f"，最近口径：{latest}" if latest else "")
        )
    if not history_lines:
        history_lines.append("- （无历史对照）")
    conflict_lines = []
    for item in ctx.get("new_conflicts") or []:
        try:
            a, b, why = item
        except (TypeError, ValueError):
            continue
        conflict_lines.append(
            f"- {_row_entity(a)}（{why}）：{str(a.get('claim') or '').strip()}"
            f"{_id_suffix(a)} ↔ {str(b.get('claim') or '').strip()}{_id_suffix(b)}"
        )
    if not conflict_lines:
        conflict_lines.append("- （无新增冲突）")
    action_lines = []
    for r in ctx.get("new_actions") or []:
        action_lines.append(
            f"- {_row_entity(r)}（{r.get('attr') or ''}）"
            f"{str(r.get('claim') or '').strip()}{_id_suffix(r)}"
        )
    if not action_lines:
        action_lines.append("- （无新增动作）")
    stats = ctx.get("stats") or {}
    return (
        "你在做广州小升初跨场直播情报的复盘简报。\n"
        f"基线：{prev_label or '无历史基线'} → 当前：{cur_label or '最新'}。\n"
        f"概览：新增断言 {ctx.get('added_total', 0)} 条、"
        f"新增场次 {len(ctx.get('new_sessions') or [])} 场、"
        f"涉及实体 {len(ctx.get('entity_history') or {})} 个、"
        f"新增动作 {ctx.get('new_actions_total', len(ctx.get('new_actions') or []))} 条、"
        f"新增冲突 {ctx.get('new_conflicts_total', len(ctx.get('new_conflicts') or []))} 组"
        f"（快照总量 {stats.get('prev_rows', 0)} → {stats.get('cur_rows', 0)}）。\n\n"
        "硬约束：\n"
        "1. 只能基于下方给定的已验证断言综合提炼，不要编造未提供的事实或数字。\n"
        "2. 每条关键结论末尾必须附断言编号 [ID]，只能使用下方出现的 [ID]。\n"
        "3. 全文不超过 1500 字，语言精炼，不要写客套话。\n"
        "4. 固定使用以下结构（标题原样保留）：\n"
        + "\n".join(_BRIEF_HEADERS)
        + "\n\n## 本期新增断言（已校验）\n"
        + "\n".join(lines)
        + "\n\n## 实体历史对照\n"
        + "\n".join(history_lines)
        + "\n\n## 新增冲突\n"
        + "\n".join(conflict_lines)
        + "\n\n## 新增动作与时间节点\n"
        + "\n".join(action_lines)
        + "\n"
    )


def deterministic_brief_result(
    ctx: dict,
    *,
    prev_label: str = "",
    cur_label: str = "",
    mode: str = "deterministic",
    reason: str = "",
    model: str = "",
) -> BriefResult:
    text = render_deterministic_brief(ctx, prev_label=prev_label, cur_label=cur_label)
    check = validate_brief_citations(text, ctx.get("valid_ids") or [])
    # 确定性骨架里的编号由程序自己写入，不追加警示区；校验结果仍在 meta 显式记录。
    return BriefResult(
        text=text,
        mode=mode,
        model=model,
        cited_ids=check.cited_ids,
        invalid_ids=check.invalid_ids,
        citation_ok=check.citation_ok,
        added_rows=int(ctx.get("added_total", len(ctx.get("added_rows") or [])) or 0),
        new_sessions=len(ctx.get("new_sessions") or []),
        reason=reason,
        prev_label=prev_label,
        cur_label=cur_label,
    )


def generate_ai_brief(
    ctx: dict,
    cfg: extract.LlmConfig,
    *,
    prev_label: str = "",
    cur_label: str = "",
) -> BriefResult:
    """AI 综合复盘简报；任何失败/空正文/无新增都自动降级为确定性骨架。"""
    added_total = int(ctx.get("added_total", len(ctx.get("added_rows") or [])) or 0)
    if added_total <= 0:
        return deterministic_brief_result(
            ctx, prev_label=prev_label, cur_label=cur_label,
            mode="fallback", reason="no_added_rows",
        )
    if cfg is None or not str(getattr(cfg, "endpoint", "") or "").strip() \
            or not str(getattr(cfg, "model", "") or "").strip():
        return deterministic_brief_result(
            ctx, prev_label=prev_label, cur_label=cur_label,
            mode="fallback", reason="llm_not_configured",
        )
    try:
        prompt = _build_ai_prompt(ctx, prev_label=prev_label, cur_label=cur_label)
        text, model_name, switched_from, err = _stream_complete(
            prompt, cfg, label="insights:brief", max_tokens=BRIEF_MAX_TOKENS,
        )
        if not text:
            return deterministic_brief_result(
                ctx, prev_label=prev_label, cur_label=cur_label,
                mode="fallback", reason=err or "llm_failed", model=model_name,
            )
        text = text.strip()
        if not text.lstrip().startswith("# "):
            text = "# AI 复盘简报\n\n" + text
        if not any(h in text for h in _BRIEF_HEADERS):
            # 模型完全没按结构输出：按空正文处理，退回确定性骨架
            return deterministic_brief_result(
                ctx, prev_label=prev_label, cur_label=cur_label,
                mode="fallback", reason="missing_required_headers", model=model_name,
            )
        check = validate_brief_citations(text, ctx.get("valid_ids") or [])
        if not check.citation_ok:
            text = append_citation_warning(text, check.invalid_ids)
        return BriefResult(
            text=text,
            mode="ai",
            model=model_name,
            cited_ids=check.cited_ids,
            invalid_ids=check.invalid_ids,
            citation_ok=check.citation_ok,
            added_rows=added_total,
            new_sessions=len(ctx.get("new_sessions") or []),
            reason="",
            switched_from=switched_from,
            prev_label=prev_label,
            cur_label=cur_label,
        )
    except Exception as exc:  # noqa: BLE001 - 简报失败绝不阻塞主链路
        return deterministic_brief_result(
            ctx, prev_label=prev_label, cur_label=cur_label,
            mode="fallback", reason=f"exception:{type(exc).__name__}:{str(exc)[:120]}",
        )


def write_brief(
    data_dir: Path | str,
    result: BriefResult,
    *,
    prev_label: str = "",
    cur_label: str = "",
    date_label: str = "",
) -> dict[str, Any]:
    root_dir = store.root(data_dir)
    date_label = date_label or datetime.now().strftime("%Y-%m-%d")
    store.write_named_markdown(data_dir, "latest_brief.md", result.text)
    store.write_named_markdown(data_dir, f"briefs/{date_label}.md", result.text)
    meta = result.to_meta()
    meta["brief_date"] = date_label
    meta["prev_label"] = prev_label or meta.get("prev_label", "")
    meta["cur_label"] = cur_label or meta.get("cur_label", "")
    store.atomic_write_json(root_dir / "brief_meta.json", meta)
    return meta


def _read_all_rows(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows: list[dict] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def generate_and_save_brief(
    data_dir: Path | str,
    cfg: extract.LlmConfig | None = None,
    *,
    use_llm: bool = True,
) -> dict[str, Any]:
    """从磁盘已发布断言生成并落盘复盘简报（服务/CLI 共用）。"""
    root_dir = store.root(data_dir)
    rows = _read_all_rows(root_dir / "all_assertions.jsonl")
    cur_label = datetime.now().strftime("%Y%m%d")
    prev_snap = store.read_latest_snapshot(data_dir, exclude_label=cur_label)
    prev_label = prev_snap[0] if prev_snap else ""
    prev_rows = (prev_snap[1].get("rows") or []) if prev_snap else []
    diff = views.compute_diff(prev_rows, rows)
    ctx = build_brief_context(diff, rows, prev_rows)
    if use_llm and cfg is not None and str(getattr(cfg, "endpoint", "") or "").strip() \
            and str(getattr(cfg, "model", "") or "").strip():
        result = generate_ai_brief(ctx, cfg, prev_label=prev_label, cur_label=cur_label)
    else:
        result = deterministic_brief_result(
            ctx,
            prev_label=prev_label,
            cur_label=cur_label,
            mode="deterministic" if not use_llm else "fallback",
            reason="" if not use_llm else "llm_not_configured",
            model=str(getattr(cfg, "model", "") or "") if cfg is not None else "",
        )
    return write_brief(data_dir, result, prev_label=prev_label, cur_label=cur_label)
