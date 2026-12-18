"""L3 多视图渲染与增量差分（100% 确定性，零 LLM 调用）。

提供 4 个纯函数视图入口：
- `render_calendar`: 跨全部学校与专题汇总 `招生动作` / `时间节点`，生成 `insights/calendar.md`。
- `compute_diff`: 对比前后两份断言快照，产出结构化增量与新增冲突。
- `render_diff`: 将 `compute_diff` 结果渲染为 `insights/weekly_diff.md`。
- `render_index`: 汇总专题、学校、日历、增量与语料健康状态，生成 `insights/INDEX.md`。
"""

from __future__ import annotations

from collections import defaultdict
import re

from . import profile, schema

ACTION_ATTRS: tuple[str, ...] = ("招生动作", "时间节点")
_CALENDAR_TIME_CUE_RE = re.compile(
    r"\d{1,2}月|\d{1,2}[号日]|本周|下周|这周|周末|明天|次日|周[一二三四五六日天]"
    r"|寒假|暑假|春季|秋季|开春|明早|早上\d|月底|月初|中旬|下旬|近期|马上"
    r"|今年|明年|年底|元旦|窗口期|下个月"
)


def _row_key(row: dict) -> tuple[str, str, str, str]:
    anchor = row.get("anchor") or {}
    return (
        str(row.get("kind") or "school"),
        str(row.get("entity") or ""),
        str(anchor.get("session") or ""),
        str(row.get("claim") or "").strip(),
    )


def _format_time(row: dict) -> str:
    period = str(row.get("period") or "").strip()
    target_year = str(row.get("target_year") or "").strip()
    if period and target_year:
        return period if target_year in period else f"{period}/{target_year}"
    return period or target_year


def _row_meta(row: dict) -> tuple[str, str, str]:
    """提取 (date, channel, transcript_ts)，缺失时从 anchor.session 解析兜底。"""
    anchor = row.get("anchor") or {}
    session = str(anchor.get("session") or "")
    parsed = schema.parse_session_meta(session) if session else {"date": "", "channel": ""}
    date = str(anchor.get("date") or parsed.get("date") or "").strip()
    channel = str(anchor.get("channel") or parsed.get("channel") or "").strip()
    ts = str(anchor.get("transcript_ts") or "").strip()
    return date, channel, ts


def _format_action_line(row: dict, *, include_entity: bool = True) -> str:
    entity = str(row.get("entity") or "未标注").strip()
    attr = str(row.get("attr") or "").strip()
    time_str = _format_time(row)
    _, channel, ts = _row_meta(row)
    ts_str = ts if (not ts or ts.startswith("⏱")) else f"⏱{ts}"
    parts = [p for p in (attr, time_str, channel, ts_str) if p]
    meta = f"（{'｜'.join(parts)}）" if parts else ""
    claim = str(row.get("claim") or "").strip()
    mark = " ⚠" if row.get("confidence") == "low" else ""
    rid = str(row.get("id") or "").strip()
    id_part = f" [{rid}]" if rid else ""
    if include_entity:
        return f"- **{entity}**{meta}：{claim}{mark}{id_part}"
    return f"- {claim}{meta}{mark}{id_part}"


def _has_explicit_time_cue(row: dict) -> bool:
    if str(row.get("period") or "").strip() or str(row.get("target_year") or "").strip():
        return True
    claim = str(row.get("claim") or "")
    return bool(_CALENDAR_TIME_CUE_RE.search(claim))


def calendar_rows(rows: list[dict]) -> list[dict]:
    """筛选进入日历视图的 `招生动作` / `时间节点` 断言（剔除纯元叙述废话）。"""
    return [
        r for r in rows
        if r.get("attr") in ACTION_ATTRS
        and not profile.is_meta_chatter(str(r.get("claim") or ""))
    ]


def render_calendar(rows: list[dict]) -> str:
    """过滤所有学校与专题的 `招生动作` / `时间节点`，按日期倒序渲染日历视图。"""
    actions = calendar_rows(rows)
    out: list[str] = [
        f"# 招生动作与时间节点日历（{len(actions)} 条）",
        "",
        "> 汇总全部学校与专题中的「招生动作」与「时间节点」断言，按场次日期倒序排列。",
        "",
    ]
    if not actions:
        out.append("- 暂无招生动作或时间节点记录。")
        out.append("")
        return "\n".join(out)

    primary_actions: list[dict] = []
    general_actions: list[dict] = []
    for r in actions:
        if _has_explicit_time_cue(r):
            primary_actions.append(r)
        else:
            general_actions.append(r)

    grouped: dict[str, list[dict]] = defaultdict(list)
    for r in primary_actions:
        date, _, _ = _row_meta(r)
        grouped[date or "未知日期"].append(r)

    ordered_dates = sorted(
        grouped.keys(),
        key=lambda d: (1 if d != "未知日期" else 0, d),
        reverse=True,
    )

    for date in ordered_dates:
        out.append(f"## {date}")
        out.append("")
        items = sorted(
            grouped[date],
            key=lambda r: (
                str(r.get("entity") or ""),
                _format_time(r),
                str(r.get("attr") or ""),
                str(r.get("claim") or ""),
                str(r.get("id") or ""),
            ),
        )
        for r in items:
            out.append(_format_action_line(r, include_entity=True))
        out.append("")

    if general_actions:
        out.append(f"## 常规招生动作参考（无明确时间点，{len(general_actions)} 条）")
        out.append("")
        ordered_general = sorted(
            general_actions,
            key=lambda r: (
                -(1 if _row_meta(r)[0] else 0),
                "" if not _row_meta(r)[0] else "".join(
                    chr(255 - ord(c)) for c in _row_meta(r)[0]
                ),
                str(r.get("entity") or ""),
                str(r.get("attr") or ""),
                str(r.get("claim") or ""),
                str(r.get("id") or ""),
            ),
        )
        for r in ordered_general:
            date, _, _ = _row_meta(r)
            date_tag = date or "未知日期"
            bullet = _format_action_line(r, include_entity=True)[2:]
            out.append(f"- [{date_tag}] {bullet}")
        out.append("")

    return "\n".join(out)


def compute_diff(prev_rows: list[dict], cur_rows: list[dict]) -> dict:
    """对比前后两份断言快照，按稳定键 `(kind, entity, anchor.session, claim)` 计算增量。"""
    prev_keys = {_row_key(r) for r in prev_rows}
    cur_keys = {_row_key(r) for r in cur_rows}

    added_rows = sorted(
        [r for r in cur_rows if _row_key(r) not in prev_keys],
        key=_row_key,
    )
    removed_rows = sorted(
        [r for r in prev_rows if _row_key(r) not in cur_keys],
        key=_row_key,
    )

    prev_sessions = {
        str((r.get("anchor") or {}).get("session") or "").strip()
        for r in prev_rows
    } - {""}
    cur_sessions = {
        str((r.get("anchor") or {}).get("session") or "").strip()
        for r in cur_rows
    } - {""}
    new_sessions = sorted(cur_sessions - prev_sessions)

    added_by_entity: dict[str, list[dict]] = defaultdict(list)
    for r in added_rows:
        ent = str(r.get("entity") or "未标注").strip()
        added_by_entity[ent].append(r)
    added_by_entity = {
        k: sorted(v, key=lambda r: (
            str((r.get("anchor") or {}).get("session") or ""),
            str(r.get("attr") or ""),
            str(r.get("claim") or ""),
        ))
        for k, v in sorted(added_by_entity.items())
    }

    new_actions = [r for r in added_rows if r.get("attr") in ACTION_ATTRS]

    # 按 (kind, entity) 分组计算新增冲突，扣减基线中已存在的冲突配对
    prev_by_ent: dict[tuple[str, str], list[dict]] = defaultdict(list)
    cur_by_ent: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in prev_rows:
        prev_by_ent[(str(r.get("kind") or "school"), str(r.get("entity") or ""))].append(r)
    for r in cur_rows:
        cur_by_ent[(str(r.get("kind") or "school"), str(r.get("entity") or ""))].append(r)

    new_conflicts: list[tuple[dict, dict, str]] = []
    for ent_key in sorted(cur_by_ent.keys()):
        prev_pairs = profile.find_conflicts(prev_by_ent.get(ent_key, []))
        prev_pair_sigs = {
            frozenset((_row_key(a), _row_key(b)))
            for a, b, _ in prev_pairs
        }
        cur_pairs = profile.find_conflicts(cur_by_ent[ent_key])
        for a, b, why in cur_pairs:
            sig = frozenset((_row_key(a), _row_key(b)))
            if sig not in prev_pair_sigs:
                new_conflicts.append((a, b, why))

    new_conflicts.sort(
        key=lambda item: (
            str(item[0].get("entity") or ""),
            str(item[0].get("attr") or ""),
            str(item[0].get("claim") or ""),
            str(item[1].get("claim") or ""),
        )
    )

    stats = {
        "prev_rows": len(prev_rows),
        "cur_rows": len(cur_rows),
        "added_rows": len(added_rows),
        "removed_rows": len(removed_rows),
        "new_sessions": len(new_sessions),
        "affected_entities": len(added_by_entity),
        "new_actions": len(new_actions),
        "new_conflicts": len(new_conflicts),
    }

    return {
        "new_sessions": new_sessions,
        "added_rows": added_rows,
        "removed_rows": removed_rows,
        "added_by_entity": added_by_entity,
        "new_actions": new_actions,
        "new_conflicts": new_conflicts,
        "stats": stats,
    }


def render_diff(diff: dict, *, prev_label: str = "", cur_label: str = "") -> str:
    """渲染 L3 增量变动报告（`insights/weekly_diff.md`）。"""
    stats = diff.get("stats") or {}
    new_sessions = diff.get("new_sessions") or []
    new_actions = diff.get("new_actions") or []
    new_conflicts = diff.get("new_conflicts") or []
    added_by_entity = diff.get("added_by_entity") or {}

    label_suffix = ""
    if prev_label or cur_label:
        label_suffix = f"（{prev_label or '基线'} → {cur_label or '最新'}）"

    out: list[str] = [
        f"# 增量情报速览{label_suffix}",
        "",
        "## 变动概览",
        "",
        f"- 断言总量：{stats.get('prev_rows', 0)} → {stats.get('cur_rows', 0)} 条"
        f"（新增 {stats.get('added_rows', len(diff.get('added_rows') or []))} / "
        f"移除 {stats.get('removed_rows', len(diff.get('removed_rows') or []))}）",
        f"- 新增场次：{stats.get('new_sessions', len(new_sessions))} 场",
        f"- 涉及实体：{stats.get('affected_entities', len(added_by_entity))} 个",
        f"- 新增招生动作/时间节点：{stats.get('new_actions', len(new_actions))} 条",
        f"- 新增疑似冲突：{stats.get('new_conflicts', len(new_conflicts))} 组",
        "",
        "## 新增场次",
        "",
    ]

    if not new_sessions:
        out.append("- 无新增场次。")
    else:
        for sess in new_sessions:
            meta = schema.parse_session_meta(sess)
            date = meta.get("date") or ""
            ch = meta.get("channel") or ""
            extra = "｜".join(p for p in (date, ch) if p)
            out.append(f"- `{sess}`" + (f"（{extra}）" if extra else ""))
    out.append("")

    out.append("## 新增招生动作与时间节点")
    out.append("")
    if not new_actions:
        out.append("- 无。")
    else:
        for r in new_actions:
            out.append(_format_action_line(r, include_entity=True))
    out.append("")

    out.append("## 新增疑似冲突")
    out.append("")
    if not new_conflicts:
        out.append("- 无。")
    else:
        for a, b, why in new_conflicts:
            ent = str(a.get("entity") or b.get("entity") or "未标注").strip()
            aid = f" [{a.get('id')}]" if a.get("id") else ""
            bid = f" [{b.get('id')}]" if b.get("id") else ""
            out.append(
                f"- **{ent}**（{why}）：{str(a.get('claim') or '').strip()}{aid}"
                f" ↔ {str(b.get('claim') or '').strip()}{bid}"
            )
    out.append("")

    out.append("## 新增情报（按专题与学校）")
    out.append("")
    if not added_by_entity:
        out.append("- 本期无新增情报。")
        out.append("")
        return "\n".join(out)

    topic_entities: dict[str, list[dict]] = defaultdict(list)
    school_entities: dict[str, list[dict]] = defaultdict(list)
    for ent, ent_rows in added_by_entity.items():
        for r in ent_rows:
            if r.get("kind") == "topic":
                topic_entities[ent].append(r)
            else:
                school_entities[ent].append(r)

    if topic_entities:
        out.append("### 专题")
        out.append("")
        for ent in sorted(topic_entities.keys()):
            out.append(f"#### {ent}（+{len(topic_entities[ent])}）")
            out.append("")
            for r in topic_entities[ent]:
                out.append(_format_action_line(r, include_entity=False))
            out.append("")

    if school_entities:
        out.append("### 学校")
        out.append("")
        for ent in sorted(school_entities.keys()):
            out.append(f"#### {ent}（+{len(school_entities[ent])}）")
            out.append("")
            for r in school_entities[ent]:
                out.append(_format_action_line(r, include_entity=False))
            out.append("")

    return "\n".join(out)


def _int_field(item: dict, *keys: str) -> int:
    for k in keys:
        val = item.get(k)
        if val is not None:
            try:
                return int(val)
            except (TypeError, ValueError):
                continue
    return 0


def _summary_stem(item: dict) -> str:
    raw = str(item.get("filename") or "").strip()
    if not raw:
        raw = schema.safe_filename(str(item.get("key") or "unknown"))
    if raw.endswith(".md"):
        return raw[:-3]
    return raw


def render_index(
    school_summaries: list[dict],
    topic_summaries: list[dict],
    *,
    calendar_count: int = 0,
    diff_summary: dict | None = None,
    health: dict | None = None,
) -> str:
    """渲染一站式知识库导航门户 `insights/INDEX.md`。"""
    sorted_topics = sorted(
        topic_summaries,
        key=lambda d: (
            -_int_field(d, "rows", "row_count"),
            -_int_field(d, "sessions", "session_count"),
            str(d.get("key") or ""),
        ),
    )
    sorted_schools = sorted(
        school_summaries,
        key=lambda d: (
            -_int_field(d, "sessions", "session_count"),
            -_int_field(d, "rows", "row_count"),
            str(d.get("key") or ""),
        ),
    )

    out: list[str] = [
        "# 广州小升初跨场知识库（INDEX）",
        "",
        "> 一站式索引入口：汇总招生动作日历、增量变动、政策专题与学校档案。",
        "",
        "## 快捷视图",
        "",
        "- [最新复盘简报](latest_brief.md)",
        f"- [招生动作与时间节点日历](calendar.md)（{calendar_count} 条）",
    ]

    if diff_summary is not None:
        ds = (
            diff_summary.get("stats")
            if isinstance(diff_summary.get("stats"), dict)
            else diff_summary
        )
        added = _int_field(ds, "added_rows")
        new_sess = _int_field(ds, "new_sessions")
        new_conf = _int_field(ds, "new_conflicts")
        out.append(
            f"- [增量情报速览](weekly_diff.md)"
            f"（+{added} 条断言 / +{new_sess} 场次 / +{new_conf} 组冲突）"
        )
    else:
        out.append("- [增量情报速览](weekly_diff.md)")
    out.append("")

    out.append("## 语料健康与覆盖概览")
    out.append("")
    if health:
        total_sessions = health.get("total_sessions", health.get("sessions", 0))
        extracted_chunks = health.get("extracted_chunks", health.get("chunks", 0))
        failed_chunks = health.get(
            "failed_chunks",
            _int_field(health, "parse_errors") + _int_field(health, "truncated_chunks"),
        )
        verify_status = str(health.get("verify_status") or "未知")
        out.append(f"- 总场次：{total_sessions}")
        out.append(f"- 已抽取分块：{extracted_chunks}")
        out.append(f"- 异常/失败分块：{failed_chunks}")
        recompute_incomplete = _int_field(health, "recompute_incomplete_count")
        if recompute_incomplete:
            out.append(
                f"- 重算不完整场次：{recompute_incomplete}"
                "（本次重算缺块/取消，已保留上次较完整结果）"
            )
        out.append(f"- 核验状态：{verify_status}")
        if health.get("kept_rows") is not None or health.get("dropped_rows") is not None:
            out.append(
                f"- 断言留存：保留 {health.get('kept_rows', 0)} 条 / "
                f"丢弃 {health.get('dropped_rows', 0)} 条"
            )
    else:
        total_topic_rows = sum(_int_field(d, "rows", "row_count") for d in sorted_topics)
        total_school_rows = sum(_int_field(d, "rows", "row_count") for d in sorted_schools)
        out.append(
            f"- 已归档：{len(sorted_topics)} 个专题（{total_topic_rows} 条断言）、"
            f"{len(sorted_schools)} 所学校（{total_school_rows} 条断言）"
        )
        out.append("- 核验状态：未提供构建健康快照")
    out.append("")

    out.append(f"## 政策与专题档案（{len(sorted_topics)}）")
    out.append("")
    if not sorted_topics:
        out.append("- 暂无专题档案。")
    else:
        for item in sorted_topics:
            key = str(item.get("key") or "unknown")
            stem = _summary_stem(item)
            sess = _int_field(item, "sessions", "session_count")
            rows_cnt = _int_field(item, "rows", "row_count")
            conflicts = _int_field(item, "conflicts")
            extra = f" · 冲突 {conflicts} 组" if conflicts else ""
            out.append(
                f"- [{key}](topics/{stem}.md)（{rows_cnt} 条断言 / {sess} 场{extra}）"
            )
    out.append("")

    out.append(f"## 学校档案（{len(sorted_schools)}）")
    out.append("")
    if not sorted_schools:
        out.append("- 暂无学校档案。")
    else:
        for item in sorted_schools:
            key = str(item.get("key") or "unknown")
            stem = _summary_stem(item)
            sess = _int_field(item, "sessions", "session_count")
            rows_cnt = _int_field(item, "rows", "row_count")
            conflicts = _int_field(item, "conflicts")
            extra = f" · 冲突 {conflicts} 组" if conflicts else ""
            out.append(
                f"- [{key}](schools/{stem}.md)（{sess} 场 / {rows_cnt} 条断言{extra}）"
            )
    out.append("")

    return "\n".join(out)
