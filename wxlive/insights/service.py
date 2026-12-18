"""NAS Web Console 跨场 AI 智能整理分析（insights）后端服务。

以独立服务类 `InsightsService(runner)` 封装后台构建、块级进度、模型自动切换、
人工核实裁决、视图读取、一致性复核与知识库 ZIP 导出，避免膨胀 `nas_runner.py`
或 `server.py`。
"""

from __future__ import annotations

import io
import json
import threading
import time
import zipfile
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from . import blocks as blocks_mod
from . import ask as ask_mod
from . import brief as brief_mod
from . import extract, profile, registry, schema, store, verify, views

_VALID_MODES = ("incremental", "full", "no_fetch")
_VALID_CATEGORIES = ("quick", "topics", "schools")
_QUICK_DOCS: tuple[tuple[str, str], ...] = (
    ("INDEX", "总览导航"),
    ("latest_brief", "最新复盘简报"),
    ("calendar", "招生动作与时间节点日历"),
    ("weekly_diff", "增量情报速览"),
    ("entity_review", "实体复核清单"),
)
_QUICK_NAMES = frozenset(name for name, _ in _QUICK_DOCS)
_MAX_LOGS = 200
_EXPORT_MAX_BYTES = 128 * 1024 * 1024


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _now_hms() -> str:
    return datetime.now().strftime("%H:%M:%S")


def _default_run_state() -> dict[str, Any]:
    return {
        "status": "idle",
        "mode": "",
        "started_at": "",
        "finished_at": "",
        "sessions_total": 0,
        "sessions_done": 0,
        "current_session": "",
        "chunks_total": 0,
        "chunks_done": 0,
        "chunks_cached": 0,
        "chunks_fetched": 0,
        "chunks_failed": 0,
        "active_model": "",
        "switched_events": [],
        "logs": [],
        "error": "",
    }


def _copy_state(state: dict[str, Any]) -> dict[str, Any]:
    out = dict(state)
    out["switched_events"] = [dict(ev) for ev in (state.get("switched_events") or [])]
    out["logs"] = list(state.get("logs") or [])
    return out


def _read_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _dedupe_entity_rows(rows: list[dict], prefix: str) -> tuple[list[dict], int]:
    kept, merged = profile.dedupe_similar(rows)
    seen: set[tuple[str, str]] = set()
    deduped: list[dict] = []
    for r in kept:
        k = (str((r.get("anchor") or {}).get("session") or ""), str(r.get("claim") or ""))
        if k in seen:
            continue
        seen.add(k)
        deduped.append(r)
    return profile.assign_ids(deduped, prefix), len(merged)


def published_rows_resolver(data_dir: Path, default_rows: list[dict]):
    """按裁决 `updated_at` 选出「记录裁决时已发布」的那份快照。

    旧编号只在当时那份快照里唯一对应、且内容仍在本次聚合结果中时才迁移。
    没有更早快照时返回空列表（宁可不套用，也不拿新快照的编号猜）。
    """
    snapshots = store.read_snapshots(data_dir)

    def resolve(entry: dict) -> list[dict]:
        ts = str(entry.get("updated_at") or "").strip()
        if not ts:
            # 旧数据可能没有时间戳：退回最近快照，但仍受内容身份校验约束
            return default_rows
        eligible = [
            payload for _label, payload in snapshots
            if str(payload.get("generated_at") or "")
            and str(payload.get("generated_at") or "") <= ts
        ]
        if not eligible:
            return []
        payload = max(eligible, key=lambda p: str(p.get("generated_at") or ""))
        raw = payload.get("rows")
        return [r for r in raw if isinstance(r, dict)] if isinstance(raw, list) else []

    return resolve


def _load_render_overrides(
    data_dir: Path,
    rows: list[dict],
) -> dict[str, dict]:
    """加载并安全归一人工裁决；仅在可安全对应时迁移旧编号。"""
    raw = store.load_overrides(data_dir)
    if not raw:
        return {}
    published_rows = store.read_latest_snapshot_rows(data_dir)
    if not published_rows:
        published_rows = store.read_published_rows(data_dir)
    render_overrides, storage_overrides, info = profile.normalize_overrides(
        raw,
        rows,
        published_rows,
        published_rows_for=published_rows_resolver(data_dir, published_rows),
    )
    if info.get("changed"):
        try:
            store.save_overrides(data_dir, storage_overrides)
        except OSError:
            pass
    return render_overrides


def aggregate_and_render(
    data_dir: Path,
    transcripts_dir: Path,
    resolver: registry.EntityResolver,
    *,
    extra_problems: dict[str, list[str]] | None = None,
    write_snapshot: bool = True,
    brief_use_llm: bool = False,
    brief_cfg: extract.LlmConfig | None = None,
) -> dict[str, Any]:
    """跨磁盘全量场次汇总渲染（服务与 CLI 共用）。

    无论本次只处理了部分场次、取消还是部分失败，都以磁盘上已落盘的
    `full_sessions/*` 为准汇总，确保历史场次与较完整的旧结果不会被抹掉。
    """
    root_dir = store.root(data_dir)
    disk_sessions = store.scan_transcripts(transcripts_dir)
    disk_names = [sd.session for sd in disk_sessions]

    full_sessions_dir = root_dir / "full_sessions"
    persisted_names: list[str] = []
    if full_sessions_dir.is_dir():
        for d in sorted(full_sessions_dir.iterdir()):
            if d.is_dir() and ((d / "assertions.jsonl").is_file() or (d / "meta.json").is_file()):
                persisted_names.append(d.name)

    all_session_names = sorted(set(disk_names) | set(persisted_names))

    grouped: dict[tuple[str, str], list[dict]] = defaultdict(list)
    problems_by_session: dict[str, list[str]] = {
        k: list(v) for k, v in (extra_problems or {}).items()
    }
    total_dropped = 0
    drop_reasons_all: Counter = Counter()
    total_chunks = 0
    cached_chunks_total = 0
    fetched_chunks_total = 0
    failed_chunks_total = 0
    missing_chunks_total = 0
    sessions_complete = 0

    loaded_any_session_rows = False
    for sess in all_session_names:
        rows = store.read_full_session_rows(data_dir, sess)
        meta = store.read_full_session_meta(data_dir, sess)
        if rows:
            loaded_any_session_rows = True
        for row in rows:
            kind = str(row.get("kind") or "school")
            ent_key = str(row.get("entity") or row.get("entity_raw") or "").strip()
            if ent_key:
                grouped[(kind, ent_key)].append(row)

        if meta:
            total_chunks += int(meta.get("chunks") or 0)
            cached_chunks_total += int(meta.get("cached_chunks") or 0)
            fetched_chunks_total += int(meta.get("fetched_chunks") or 0)
            pe = int(meta.get("parse_errors") or 0)
            tc = int(meta.get("truncated_chunks") or 0)
            mc = int(meta.get("missing_chunks") or 0)
            failed_chunks_total += pe
            missing_chunks_total += mc
            total_dropped += int(meta.get("dropped") or 0)
            drop_reasons_all.update(meta.get("drop_reasons") or {})

            probs: list[str] = []
            if pe:
                probs.append(f"{sess}:partial({pe}块失败)")
            if tc:
                probs.append(f"{sess}:truncated({tc})")
            if mc:
                probs.append(f"{sess}:not_fetched({mc}块未抽)")
            if meta.get("cancelled"):
                probs.append(f"{sess}:cancelled")
            if probs:
                existing = problems_by_session.setdefault(sess, [])
                for p in probs:
                    if p not in existing:
                        existing.append(p)
            elif sess not in problems_by_session:
                sessions_complete += 1

    # 兜底：若尚无 full_sessions 目录但存在 all_assertions.jsonl（如最小测试夹具）
    all_assertions_file = root_dir / "all_assertions.jsonl"
    if not loaded_any_session_rows and all_assertions_file.is_file():
        for line in all_assertions_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                kind = str(row.get("kind") or "school")
                ent_key = str(row.get("entity") or row.get("entity_raw") or "").strip()
                if ent_key:
                    grouped[(kind, ent_key)].append(row)

    # 先给所有实体分配稳定编号，再归一人工裁决：裁决展示的编号要跟当前发布一致
    entity_rows: list[tuple[registry.Entity, list[dict]]] = []
    all_assigned_rows: list[dict] = []
    for (kind, ent_key), rows in sorted(grouped.items()):
        ent = resolver.get(ent_key)
        if ent is None:
            ent = registry.Entity(
                key=ent_key,
                type="专题" if kind == "topic" else "学校",
                kind=kind,
                aliases=[ent_key],
            )
        assigned, _merged = _dedupe_entity_rows(rows, ent.id_prefix())
        entity_rows.append((ent, assigned))
        all_assigned_rows.extend(assigned)

    render_overrides = _load_render_overrides(data_dir, all_assigned_rows)
    profile.normalize_evidence_levels(all_assigned_rows, overrides=render_overrides or None)
    school_summaries: list[dict] = []
    topic_summaries: list[dict] = []
    rendered_files: dict[str, set[str]] = {"schools": set(), "topics": set()}

    for ent, assigned in entity_rows:
        kind = ent.kind
        sess_set = {
            str((r.get("anchor") or {}).get("session") or "")
            for r in assigned
            if (r.get("anchor") or {}).get("session")
        }
        conflicts = profile.find_conflicts(assigned)
        stats = profile.ProfileStats(
            sessions=len(sess_set),
            rows=len(assigned),
            dropped=0,
            drop_reasons={},
        )
        md_text = profile.render(
            ent, assigned, stats, overrides=render_overrides or None
        )
        rel_dir = "topics" if kind == "topic" else "schools"
        fname = f"{ent.filename}.md"
        store.write_named_markdown(data_dir, f"{rel_dir}/{fname}", md_text)
        rendered_files[rel_dir].add(fname)

        summary_item = {
            "key": ent.key,
            "filename": ent.filename,
            "kind": kind,
            "sessions": len(sess_set),
            "rows": len(assigned),
            "conflicts": len(conflicts),
        }
        if kind == "topic":
            topic_summaries.append(summary_item)
        else:
            school_summaries.append(summary_item)

    # 安全归档上次渲染遗留但本次已不存在的孤立档案文件（空渲染或无断言时绝不清理）
    archived_orphans: list[str] = []
    if all_assigned_rows:
        for rel_dir, expected_names in rendered_files.items():
            if not expected_names:
                continue
            sub_dir = root_dir / rel_dir
            if not sub_dir.is_dir():
                continue
            for md_path in sorted(sub_dir.glob("*.md")):
                if md_path.is_file() and md_path.name not in expected_names:
                    archive_dir = root_dir / "_archived" / rel_dir
                    try:
                        archive_dir.mkdir(parents=True, exist_ok=True)
                        dst = archive_dir / md_path.name
                        md_path.replace(dst)
                        archived_orphans.append(f"{rel_dir}/{md_path.name}")
                    except OSError:
                        pass

    all_assigned_rows.sort(
        key=lambda r: (
            str(r.get("kind") or ""),
            str(r.get("entity") or ""),
            str(r.get("id") or ""),
        )
    )
    jsonl_body = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in all_assigned_rows)
    store.atomic_write_text(all_assertions_file, jsonl_body)

    cal_rows = views.calendar_rows(all_assigned_rows)
    store.write_named_markdown(data_dir, "calendar.md", views.render_calendar(all_assigned_rows))

    cur_label = datetime.now().strftime("%Y%m%d")
    prev_snap = store.read_latest_snapshot(data_dir, exclude_label=cur_label)
    prev_label = prev_snap[0] if prev_snap else ""
    prev_rows = (prev_snap[1].get("rows") or []) if prev_snap else []
    diff = views.compute_diff(prev_rows, all_assigned_rows)
    store.write_named_markdown(
        data_dir,
        "weekly_diff.md",
        views.render_diff(diff, prev_label=prev_label, cur_label=cur_label),
    )

    if write_snapshot:
        store.write_snapshot(
            data_dir,
            cur_label,
            {
                "label": cur_label,
                "generated_at": _now_iso(),
                "sessions_total": len(disk_sessions),
                "rows_count": len(all_assigned_rows),
                "rows": all_assigned_rows,
            },
        )

    brief_ctx = brief_mod.build_brief_context(diff, all_assigned_rows, prev_rows)
    if brief_use_llm and brief_cfg is not None:
        brief_result = brief_mod.generate_ai_brief(
            brief_ctx, brief_cfg, prev_label=prev_label, cur_label=cur_label
        )
    else:
        brief_result = brief_mod.deterministic_brief_result(
            brief_ctx, prev_label=prev_label, cur_label=cur_label
        )
    brief_meta = brief_mod.write_brief(
        data_dir, brief_result, prev_label=prev_label, cur_label=cur_label
    )

    problems = sorted(p for plist in problems_by_session.values() for p in plist)
    recompute_incomplete = sorted(
        sess for sess, plist in problems_by_session.items()
        if any(":recompute_incomplete(" in p for p in plist)
    )
    extracted_chunks = cached_chunks_total + fetched_chunks_total
    verify_status = "通过（0 异常）" if not problems else f"需注意（{len(problems)} 项）"
    # 实体复核清单：只出表、不合并（校区不可混，见项目规则）
    suspects = profile.suspect_entities(entity_rows, resolver)
    review_path = root_dir / "entity_review.md"
    if suspects:
        store.write_named_markdown(
            data_dir, "entity_review.md", profile.render_entity_review(suspects)
        )
    else:
        try:
            if review_path.is_file():
                review_path.unlink(missing_ok=True)
        except OSError:
            pass

    health = {
        "total_sessions": len(disk_sessions),
        "suspect_entities": len(suspects),
        "sessions_total": len(disk_sessions),
        "sessions_complete": sessions_complete,
        "extracted_chunks": extracted_chunks,
        "chunks_total": total_chunks,
        "chunks_cached": cached_chunks_total,
        "failed_chunks": failed_chunks_total + missing_chunks_total,
        "chunks_failed": failed_chunks_total,
        "chunks_missing": missing_chunks_total,
        "kept_rows": len(all_assigned_rows),
        "dropped_rows": total_dropped,
        "dropped_total": total_dropped,
        "drop_reasons": dict(drop_reasons_all),
        "recompute_incomplete": recompute_incomplete,
        "recompute_incomplete_count": len(recompute_incomplete),
        "verify_status": verify_status,
        "problems": problems,
    }
    index_md = views.render_index(
        school_summaries,
        topic_summaries,
        calendar_count=len(cal_rows),
        diff_summary=diff.get("stats"),
        health=health,
    )
    index_path = store.write_named_markdown(data_dir, "INDEX.md", index_md)

    report_payload = {
        "generated_at": _now_iso(),
        "schools_count": len(school_summaries),
        "topics_count": len(topic_summaries),
        "assertions_count": len(all_assigned_rows),
        "calendar_count": len(cal_rows),
        "diff_stats": diff.get("stats"),
        "health": health,
        "schools": sorted(school_summaries, key=lambda x: (-x["sessions"], -x["rows"], x["key"])),
        "topics": sorted(topic_summaries, key=lambda x: (-x["rows"], x["key"])),
        "archived_orphans": archived_orphans,
    }
    store.atomic_write_json(root_dir / "full_report.json", report_payload)

    return {
        "health": health,
        "schools": school_summaries,
        "topics": topic_summaries,
        "calendar_count": len(cal_rows),
        "diff": diff,
        "report": report_payload,
        "index_path": index_path,
        "brief": brief_meta,
        "archived_orphans": archived_orphans,
    }


class InsightsService:
    """跨场知识库后端服务。"""

    def __init__(self, runner: Any) -> None:
        self.runner = runner
        base_dir = getattr(runner, "data_dir", None) or getattr(runner, "output_dir", None)
        self.data_dir = Path(base_dir)
        self.transcripts_dir = Path(
            getattr(runner, "transcripts_dir", None) or (self.data_dir / "transcripts")
        )
        self._lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._state: dict[str, Any] = self._load_initial_state()
        if hasattr(runner, "set_on_job_completed"):
            runner.set_on_job_completed(self.on_session_completed)

    def _run_state_path(self) -> Path:
        return store.root(self.data_dir) / "run_state.json"

    def _load_initial_state(self) -> dict[str, Any]:
        base = _default_run_state()
        raw = _read_json_dict(self._run_state_path())
        if not raw:
            return base

        for key in (
            "status", "mode", "started_at", "finished_at",
            "current_session", "active_model", "error",
        ):
            if raw.get(key) is not None:
                base[key] = str(raw[key])
        for key in (
            "sessions_total", "sessions_done",
            "chunks_total", "chunks_done", "chunks_cached",
            "chunks_fetched", "chunks_failed",
        ):
            if raw.get(key) is not None:
                try:
                    base[key] = int(raw[key])
                except (TypeError, ValueError):
                    pass
        if isinstance(raw.get("switched_events"), list):
            base["switched_events"] = [
                dict(ev) for ev in raw["switched_events"] if isinstance(ev, dict)
            ]
        if isinstance(raw.get("logs"), list):
            base["logs"] = [str(x) for x in raw["logs"]][-_MAX_LOGS:]

        if base["status"] == "running":
            base["status"] = "interrupted"
            if not base["finished_at"]:
                base["finished_at"] = _now_iso()
            base["logs"] = (base["logs"] + [f"[{_now_hms()}] 检测到上次任务未正常结束，状态已重置为 interrupted"])[-_MAX_LOGS:]
            try:
                store.atomic_write_json(self._run_state_path(), base)
            except OSError:
                pass
        return base

    def _persist_state_locked(self) -> None:
        try:
            store.atomic_write_json(self._run_state_path(), self._state)
        except OSError:
            pass

    def _append_log_locked(self, msg: str) -> None:
        logs = self._state.setdefault("logs", [])
        logs.append(f"[{_now_hms()}] {msg}")
        if len(logs) > _MAX_LOGS:
            del logs[:-_MAX_LOGS]

    def _is_running_locked(self) -> bool:
        return bool(self._thread is not None and self._thread.is_alive())

    def get_run_state(self) -> dict[str, Any]:
        with self._lock:
            return _copy_state(self._state)

    def _get_llm_raw_config(self) -> dict[str, Any]:
        if hasattr(self.runner, "get_insights_llm_config"):
            raw = self.runner.get_insights_llm_config() or {}
            if isinstance(raw, dict):
                return raw
        return {}

    def get_overview(self) -> dict[str, Any]:
        root_dir = store.root(self.data_dir)
        report_dict = _read_json_dict(root_dir / "full_report.json")
        disk_sessions = store.scan_transcripts(self.transcripts_dir)
        overrides = store.load_overrides(self.data_dir)
        cfg = self._get_llm_raw_config()
        health = report_dict.get("health") if isinstance(report_dict.get("health"), dict) else {}

        return {
            "run": self.get_run_state(),
            "report": report_dict,
            "summary": {
                "has_data": bool(report_dict) or (root_dir / "INDEX.md").exists(),
                "schools_count": int(report_dict.get("schools_count") or 0),
                "topics_count": int(report_dict.get("topics_count") or 0),
                "assertions_count": int(report_dict.get("assertions_count") or 0),
                "calendar_count": int(report_dict.get("calendar_count") or 0),
                "sessions_total": len(disk_sessions),
                "sessions_complete": int(health.get("sessions_complete") or 0),
                "problems_count": len(health.get("problems") or []),
                "recompute_incomplete_count": int(health.get("recompute_incomplete_count") or 0),
                "recompute_incomplete": list(health.get("recompute_incomplete") or []),
                "generated_at": str(report_dict.get("generated_at") or ""),
            },
            "config": {
                "model": str(cfg.get("model") or ""),
                "fallback_models": list(cfg.get("fallback_models") or []),
                "effort": str(cfg.get("effort") or "low"),
                "auto_switch": bool(cfg.get("auto_switch", True)),
                "auto_run": bool(cfg.get("auto_run", False)),
            },
            "overrides_count": len(overrides),
        }

    def list_documents(self) -> dict[str, Any]:
        root_dir = store.root(self.data_dir)
        report_dict = _read_json_dict(root_dir / "full_report.json")

        quick: list[dict[str, Any]] = []
        for name, title in _QUICK_DOCS:
            p = root_dir / f"{name}.md"
            exists = p.is_file()
            size_bytes = 0
            if exists:
                try:
                    size_bytes = p.stat().st_size
                except OSError:
                    size_bytes = 0
            quick.append({
                "category": "quick",
                "name": name,
                "title": title,
                "exists": exists,
                "size_bytes": size_bytes,
            })

        def _collect_category(category: str) -> list[dict[str, Any]]:
            by_stem: dict[str, dict[str, Any]] = {}
            raw_list = report_dict.get(category)
            if isinstance(raw_list, list):
                for item in raw_list:
                    if not isinstance(item, dict):
                        continue
                    title = str(item.get("key") or item.get("filename") or "").strip()
                    stem_raw = str(item.get("filename") or schema.safe_filename(title)).strip()
                    if stem_raw.endswith(".md"):
                        stem_raw = stem_raw[:-3]
                    if not stem_raw:
                        continue
                    by_stem[stem_raw] = {
                        "category": category,
                        "name": stem_raw,
                        "title": title or stem_raw,
                        "sessions": int(item.get("sessions") or 0),
                        "rows": int(item.get("rows") or 0),
                        "conflicts": int(item.get("conflicts") or 0),
                    }

            folder = root_dir / category
            if folder.is_dir():
                for p in sorted(folder.glob("*.md")):
                    if not p.is_file():
                        continue
                    stem = p.stem
                    if stem not in by_stem:
                        by_stem[stem] = {
                            "category": category,
                            "name": stem,
                            "title": stem,
                            "sessions": 0,
                            "rows": 0,
                            "conflicts": 0,
                        }
            items = list(by_stem.values())
            if category == "schools":
                items.sort(key=lambda x: (-x["sessions"], -x["rows"], x["title"]))
            else:
                items.sort(key=lambda x: (-x["rows"], x["title"]))
            return items

        return {
            "quick": quick,
            "topics": _collect_category("topics"),
            "schools": _collect_category("schools"),
        }

    def read_document(self, category: str, name: str) -> dict[str, Any]:
        if category not in _VALID_CATEGORIES:
            raise ValueError(f"非法的文档分类：{category}")
        if (
            not isinstance(name, str)
            or not name
            or "\x00" in name
            or "/" in name
            or "\\" in name
            or ".." in name
        ):
            raise ValueError("非法的文档名称")

        root_dir = store.root(self.data_dir)
        if category == "quick":
            if name not in _QUICK_NAMES:
                raise ValueError("非法的文档名称")
            clean_name = name
            base = root_dir
            target = base / f"{clean_name}.md"
        else:
            clean_name = name[:-3] if name.endswith(".md") else name
            if (
                not clean_name
                or clean_name in (".", "..")
                or "/" in clean_name
                or "\\" in clean_name
                or ".." in clean_name
                or "\x00" in clean_name
            ):
                raise ValueError("非法的文档名称")
            base = root_dir / category
            target = base / f"{clean_name}.md"

        try:
            resolved_target = target.resolve()
            resolved_target.relative_to(base.resolve())
        except (OSError, ValueError) as exc:
            raise ValueError("非法的文档名称") from exc

        if not resolved_target.is_file():
            raise FileNotFoundError(f"文档不存在：{category}/{clean_name}.md")

        text = resolved_target.read_text(encoding="utf-8")
        return {
            "category": category,
            "name": clean_name,
            "filename": target.name,
            "content": text,
            "size_bytes": len(text.encode("utf-8")),
        }

    def start_build(
        self,
        *,
        mode: str = "incremental",
        limit: int = 0,
        sessions: list[str] | None = None,
        force: bool = False,
        gap_seconds: float = 1.0,
    ) -> dict[str, Any]:
        if mode not in _VALID_MODES:
            raise ValueError(f"不支持的构建模式：{mode}")

        raw_cfg = self._get_llm_raw_config()
        endpoint = str(raw_cfg.get("endpoint") or "").strip()
        api_key = str(raw_cfg.get("api_key") or "").strip()
        model = str(raw_cfg.get("model") or "").strip()
        effort = str(raw_cfg.get("effort") or "low").strip() or "low"
        fallbacks = [
            str(m).strip()
            for m in (raw_cfg.get("fallback_models") or [])
            if str(m).strip()
        ]
        auto_switch = bool(raw_cfg.get("auto_switch", True))

        if mode in ("incremental", "full"):
            if not endpoint:
                raise ValueError("缺少 LLM Endpoint，请先在设置中配置")
            if not model:
                raise ValueError("缺少主模型名称，请先在设置中配置")

        llm_cfg = extract.LlmConfig(
            endpoint=endpoint,
            api_key=api_key,
            model=model,
            effort=effort,
            fallback_models=fallbacks,
            auto_switch=auto_switch,
        )

        disk_sessions = store.scan_transcripts(self.transcripts_dir)
        target_sessions = list(disk_sessions)
        if sessions:
            wanted = {str(s).strip() for s in sessions if str(s).strip()}
            target_sessions = [s for s in target_sessions if s.session in wanted]
        if limit and limit > 0:
            target_sessions = target_sessions[-limit:]

        chunks_total = sum(
            len(blocks_mod.chunk_digest_for_full(sd.digest, extract.CHUNK_CHARS))
            for sd in target_sessions
            if sd.digest.strip()
        )

        with self._lock:
            if self._is_running_locked():
                raise RuntimeError("已有智能分析任务正在运行中")

            self._cancel_event.clear()
            self._state = _default_run_state()
            self._state.update({
                "status": "running",
                "mode": mode,
                "started_at": _now_iso(),
                "sessions_total": len(target_sessions),
                "chunks_total": chunks_total,
                "active_model": llm_cfg.model,
            })
            self._append_log_locked(
                f"启动分析（模式={mode}，场次={len(target_sessions)}，分块={chunks_total}"
                + (f"，模型={llm_cfg.model}" if llm_cfg.model else "")
                + "）"
            )
            self._persist_state_locked()

            if mode == "no_fetch":
                self._thread = threading.current_thread()
            else:
                t = threading.Thread(
                    target=self._run_build,
                    args=(mode, target_sessions, llm_cfg, bool(force), float(gap_seconds)),
                    daemon=True,
                    name="insights-build",
                )
                self._thread = t
                t.start()
                return {
                    "ok": True,
                    "started": True,
                    "run": _copy_state(self._state),
                }

        self._run_build(mode, target_sessions, llm_cfg, bool(force), float(gap_seconds))
        return {
            "ok": True,
            "started": False,
            "run": self.get_run_state(),
        }

    def _run_build(
        self,
        mode: str,
        target_sessions: list[store.SessionDigest],
        llm_cfg: extract.LlmConfig,
        force: bool,
        gap_seconds: float,
    ) -> None:
        no_fetch = mode == "no_fetch"
        active_model_holder = [llm_cfg.model] if llm_cfg.model else []
        problems_by_session: dict[str, list[str]] = {}
        recompute_incomplete: dict[str, str] = {}
        has_missing_or_failed = False

        try:
            resolver = registry.build_resolver(store.root(self.data_dir) / "entities.json")
            school_hints = [e.key for e in registry.curated_schools()]
            topic_names = [t.key for t in resolver.topics()]

            for sd in target_sessions:
                if self._cancel_event.is_set():
                    break

                with self._lock:
                    self._state["current_session"] = sd.session
                    self._append_log_locked(f"处理场次：{sd.session}")
                    self._persist_state_locked()

                if not sd.digest.strip():
                    problems_by_session[sd.session] = [f"{sd.session}:no_digest"]
                    with self._lock:
                        self._state["sessions_done"] += 1
                        self._append_log_locked(f"跳过空要点场次：{sd.session}")
                        self._persist_state_locked()
                    continue

                def _on_chunk(ev: dict[str, Any]) -> None:
                    st = ev.get("status")
                    ev_model = str(ev.get("model") or "")
                    switched_from = list(ev.get("switched_from") or [])
                    c_idx = int(ev.get("chunk_idx") or 0) + 1
                    c_total = int(ev.get("chunks") or 1)
                    sess_name = str(ev.get("session") or sd.session)

                    with self._lock:
                        self._state["chunks_done"] += 1
                        if st == "cached":
                            self._state["chunks_cached"] += 1
                        elif st == "fetched":
                            self._state["chunks_fetched"] += 1
                        elif st == "error":
                            self._state["chunks_fetched"] += 1
                            self._state["chunks_failed"] += 1
                        elif st == "missing":
                            self._state["chunks_failed"] += 1

                        if switched_from and ev_model:
                            self._state["switched_events"].append({
                                "session": sess_name,
                                "chunk_idx": int(ev.get("chunk_idx") or 0),
                                "from": switched_from,
                                "to": ev_model,
                                "ok": st != "error",
                                "at": _now_iso(),
                            })
                            self._append_log_locked(
                                f"模型自动切换：{' -> '.join(switched_from)} => {ev_model}"
                                f"（{sess_name} #{c_idx}）"
                            )
                        if ev_model and st in ("fetched", "cached"):
                            self._state["active_model"] = ev_model

                        if st == "fetched":
                            self._append_log_locked(
                                f"{sess_name} 块 {c_idx}/{c_total} 完成（{ev_model}，+{int(ev.get('rows') or 0)} 条）"
                            )
                        elif st == "error":
                            self._append_log_locked(
                                f"{sess_name} 块 {c_idx}/{c_total} 失败：{str(ev.get('error') or '')[:120]}"
                            )
                        if st in ("fetched", "error"):
                            self._persist_state_locked()

                res = extract.extract_session_full(
                    sd,
                    llm_cfg,
                    data_dir=self.data_dir,
                    force=force,
                    no_fetch=no_fetch,
                    school_hints=school_hints,
                    topic_names=topic_names,
                    gap_seconds=gap_seconds,
                    cancel_event=self._cancel_event,
                    on_chunk=_on_chunk,
                    active_model_holder=active_model_holder if active_model_holder else None,
                )

                # 取消发生在任何块之前：不写空结果，只记不完整，保留已有产物
                if res.cancelled and res.fetched_chunks == 0 and res.cached_chunks == 0:
                    has_missing_or_failed = True
                    recompute_incomplete[sd.session] = "任务取消（尚未处理任何分块）"
                    with self._lock:
                        self._state["sessions_done"] += 1
                        self._persist_state_locked()
                    break

                kept, dropped = verify.check_full_rows(res.rows, sd.digest, resolver)
                segments = store.load_session_segments(sd.md_path) if kept else []
                smeta = schema.parse_session_meta(sd.session)
                for row in kept:
                    anc = dict(row.get("anchor") or {})
                    anc["session"] = sd.session
                    if smeta["date"]:
                        anc.setdefault("date", smeta["date"])
                    if smeta["channel"]:
                        anc.setdefault("channel", smeta["channel"])
                    if segments and not anc.get("transcript_ts"):
                        ts = store.locate_transcript_ts(
                            str(anc.get("quote") or ""),
                            [str(n) for n in (row.get("numbers") or [])],
                            segments,
                        )
                        if ts:
                            anc["transcript_ts"] = ts
                    row["anchor"] = anc

                meta = {
                    "session": sd.session,
                    "digest_sha": sd.sha,
                    "model": res.models_used[-1] if res.models_used else llm_cfg.model,
                    "models_used": list(res.models_used),
                    "prompt_version": extract.FULL_PROMPT_VERSION,
                    "chunks": res.chunks,
                    "cached_chunks": res.cached_chunks,
                    "fetched_chunks": res.fetched_chunks,
                    "missing_chunks": res.missing_chunks,
                    "truncated_chunks": res.truncated_chunks,
                    "parse_errors": res.parse_errors,
                    "llm_retries": res.llm_retries,
                    "quote_relocated": int(getattr(res, "quote_relocated", 0)),
                    "usage": res.usage,
                    "raw": len(res.rows),
                    "kept": len(kept),
                    "dropped": len(dropped),
                    "drop_reasons": dict(Counter(d["reason"] for d in dropped)),
                    "dropped_samples": dropped[:20],
                    "error_samples": res.error_samples[:5],
                    "cancelled": res.cancelled,
                }
                existing_meta = store.read_full_session_meta(self.data_dir, sd.session)
                preserve = store.should_preserve_full_session(
                    existing_meta=existing_meta,
                    existing_rows_present=store.has_full_session_rows(self.data_dir, sd.session),
                    digest_sha=sd.sha,
                    new_meta=meta,
                )

                if preserve:
                    has_missing_or_failed = True
                    reason = store.describe_incomplete(meta)
                    recompute_incomplete[sd.session] = reason
                    with self._lock:
                        self._state["sessions_done"] += 1
                        self._append_log_locked(
                            f"场次 {sd.session} 本次重算不完整（{reason}），已保留上次较完整结果"
                        )
                        self._persist_state_locked()
                    if res.cancelled:
                        break
                    continue

                store.write_full_session_rows(self.data_dir, sd.session, kept)
                store.write_full_session_meta(self.data_dir, sd.session, meta)

                if store.meta_is_incomplete(meta):
                    has_missing_or_failed = True
                    recompute_incomplete[sd.session] = store.describe_incomplete(meta)

                with self._lock:
                    self._state["sessions_done"] += 1
                    self._persist_state_locked()

                if res.cancelled:
                    break

            # 本次重算不完整的场次单独标记，health 里能看出「重算不完整」而不是假绿
            for sess, reason in recompute_incomplete.items():
                marker = f"{sess}:recompute_incomplete({reason})"
                plist = problems_by_session.setdefault(sess, [])
                if marker not in plist:
                    plist.append(marker)

            cancelled = self._cancel_event.is_set()
            # 无论是否提前取消或部分失败，均跨磁盘全量场次汇总渲染，确保增量构建不会抹掉历史场次；
            # 若已被用户取消，只刷新确定性简报骨架，不再额外发起 LLM 请求。
            agg_result = self._aggregate_and_render(
                resolver,
                problems_by_session,
                brief_use_llm=(mode in ("incremental", "full") and not cancelled),
                brief_cfg=(llm_cfg if (llm_cfg.endpoint and llm_cfg.model) else None),
            )

            cancelled = self._cancel_event.is_set()
            brief_meta = (agg_result or {}).get("brief") or {}
            archived_orphans = list((agg_result or {}).get("archived_orphans") or [])
            with self._lock:
                self._state["current_session"] = ""
                self._state["finished_at"] = _now_iso()
                if archived_orphans:
                    preview = "、".join(archived_orphans[:5])
                    suffix = (
                        f" 等共 {len(archived_orphans)} 个"
                        if len(archived_orphans) > 5
                        else f"（共 {len(archived_orphans)} 个）"
                    )
                    self._append_log_locked(
                        f"已将孤立档案安全归档至 _archived：{preview}{suffix}"
                    )
                if brief_meta:
                    self._append_log_locked(
                        f"复盘简报已生成（mode={brief_meta.get('mode', '')}，"
                        f"引用校验={'通过' if brief_meta.get('citation_ok') else '含非法引用'}，"
                        f"新增 {brief_meta.get('added_rows', 0)} 条）"
                    )
                if cancelled:
                    self._state["status"] = "cancelled"
                    self._append_log_locked("任务已安全停止，已完成部分已汇总落盘")
                elif has_missing_or_failed or self._state["chunks_failed"] > 0:
                    self._state["status"] = "partial"
                    self._append_log_locked("任务完成（部分分块失败或未缓存，已保存可用结果）")
                else:
                    self._state["status"] = "completed"
                    self._append_log_locked("任务完成")
                self._persist_state_locked()
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                self._state["current_session"] = ""
                self._state["finished_at"] = _now_iso()
                self._state["status"] = "error"
                self._state["error"] = f"{type(exc).__name__}: {exc}"
                self._append_log_locked(f"构建异常：{self._state['error']}")
                self._persist_state_locked()
        finally:
            with self._lock:
                if self._thread is threading.current_thread():
                    self._thread = None

    def _aggregate_and_render(
        self,
        resolver: registry.EntityResolver,
        extra_problems: dict[str, list[str]] | None = None,
        *,
        brief_use_llm: bool = False,
        brief_cfg: extract.LlmConfig | None = None,
    ) -> dict[str, Any]:
        return aggregate_and_render(
            self.data_dir,
            self.transcripts_dir,
            resolver,
            extra_problems=extra_problems,
            brief_use_llm=brief_use_llm,
            brief_cfg=brief_cfg,
        )

    def _configured_llm_cfg(self) -> extract.LlmConfig | None:
        raw_cfg = self._get_llm_raw_config()
        endpoint = str(raw_cfg.get("endpoint") or "").strip()
        model = str(raw_cfg.get("model") or "").strip()
        if not endpoint or not model:
            return None
        fallbacks = [
            str(m).strip()
            for m in (raw_cfg.get("fallback_models") or [])
            if str(m).strip()
        ]
        return extract.LlmConfig(
            endpoint=endpoint,
            api_key=str(raw_cfg.get("api_key") or "").strip(),
            model=model,
            effort=str(raw_cfg.get("effort") or "low").strip() or "low",
            fallback_models=fallbacks,
            auto_switch=bool(raw_cfg.get("auto_switch", True)),
        )

    def generate_brief(self, use_llm: bool = True) -> dict[str, Any]:
        """按需生成/刷新复盘简报；LLM 失败自动降级确定性骨架，不抛异常。"""
        cfg = self._configured_llm_cfg() if use_llm else None
        meta = brief_mod.generate_and_save_brief(self.data_dir, cfg, use_llm=bool(use_llm))
        return {"ok": True, **meta}

    def ask(self, question: str, *, limit: int = 30, use_llm: bool = True) -> dict[str, Any]:
        """跨场知识库问答。"""
        q = str(question or "").strip()
        if not q:
            raise ValueError("问题不能为空")
        cfg = self._configured_llm_cfg() if use_llm else None
        res = ask_mod.ask_knowledge_base(q, self.data_dir, cfg, limit=limit)
        return res.to_dict()

    def stop_build(self) -> dict[str, Any]:
        self._cancel_event.set()
        with self._lock:
            is_running = self._is_running_locked()
            self._append_log_locked("收到停止请求，将在当前分块完成后安全停止…")
            self._persist_state_locked()
            state_copy = _copy_state(self._state)
        return {
            "ok": True,
            "stopping": is_running,
            "run": state_copy,
        }

    def verify_all(self) -> dict[str, Any]:
        root_dir = store.root(self.data_dir)
        path = root_dir / "all_assertions.jsonl"
        if not path.is_file():
            return {"ok": True, "total": 0, "bad": 0, "problems": {}, "samples": []}

        by_session = {sd.session: sd for sd in store.scan_transcripts(self.transcripts_dir)}
        resolver = registry.build_resolver(root_dir / "entities.json")

        rows: list[dict] = []
        problems: Counter = Counter()
        samples: list[str] = []

        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                problems["json_error"] += 1
                samples.append("invalid json line")
                continue
            if not isinstance(row, dict):
                continue
            rows.append(row)
            sess = str((row.get("anchor") or {}).get("session") or "")
            sd = by_session.get(sess)
            if sd is None:
                problems["session_missing"] += 1
                samples.append(f"{row.get('id')} 场次不存在 {sess}")
                continue
            res = verify.check_full_row(row, sd.digest, resolver)
            if not res.ok:
                problems[res.reason] += 1
                samples.append(f"{row.get('id')} ({row.get('entity')}) {res.reason}")

        bad = sum(problems.values())
        return {
            "ok": bad == 0,
            "total": len(rows),
            "bad": bad,
            "problems": dict(problems),
            "samples": samples[:20],
        }

    def _maybe_refresh_views(self) -> bool:
        root_dir = store.root(self.data_dir)
        has_persisted = (root_dir / "all_assertions.jsonl").is_file() or (root_dir / "full_sessions").is_dir()
        if not has_persisted:
            return False
        with self._lock:
            if self._is_running_locked():
                return False
        try:
            self.start_build(mode="no_fetch")
            return True
        except RuntimeError:
            return False

    def get_assertion(self, assertion_id: str) -> dict[str, Any] | None:
        """按断言编号（大小写不敏感）从 all_assertions.jsonl 查找单条断言并附带裁决状态。"""
        aid_raw = str(assertion_id or "").strip()
        if not aid_raw:
            return None
        aid_lower = aid_raw.lower()
        root_dir = store.root(self.data_dir)
        rows = store._read_jsonl_rows(root_dir / "all_assertions.jsonl")
        target: dict[str, Any] | None = None
        for r in rows:
            if str(r.get("id") or "").strip().lower() == aid_lower:
                target = dict(r)
                break
        if target is None:
            return None

        ident = profile.row_identity(target)
        actual_id = str(target.get("id") or "").strip()
        overrides = store.load_overrides(self.data_dir)
        matched_ov: dict[str, Any] | None = None
        if isinstance(overrides, dict):
            if isinstance(overrides.get(ident), dict):
                matched_ov = overrides[ident]
            else:
                for k, v in overrides.items():
                    if not isinstance(v, dict):
                        continue
                    v_ident = str(v.get("identity") or "").strip()
                    if v_ident:
                        if v_ident == ident:
                            matched_ov = v
                            break
                        continue
                    k_s = str(k or "").strip()
                    v_aid = str(v.get("assertion_id") or "").strip()
                    if (
                        (actual_id and k_s.lower() == actual_id.lower())
                        or (actual_id and v_aid.lower() == actual_id.lower())
                        or (k_s and k_s == str(target.get("claim") or "").strip())
                    ):
                        matched_ov = v
                        break

        if matched_ov is not None:
            target["override"] = {
                "status": str(matched_ov.get("status") or ""),
                "note": str(matched_ov.get("note") or ""),
                "updated_at": str(matched_ov.get("updated_at") or ""),
                "identity": str(matched_ov.get("identity") or ident),
            }
        else:
            target["override"] = None
        return target

    def list_overrides(self) -> dict[str, Any]:
        overrides = store.load_overrides(self.data_dir)
        items: list[dict[str, Any]] = []
        for key, entry in overrides.items():
            if not isinstance(entry, dict):
                continue
            ident = str(entry.get("identity") or (key if str(key).startswith("ov:") else ""))
            items.append({
                "id": str(entry.get("assertion_id") or key),
                "key": str(key),
                "identity": ident,
                "status": str(entry.get("status") or ""),
                "note": str(entry.get("note") or ""),
                "updated_at": str(entry.get("updated_at") or ""),
                "claim": str(entry.get("claim") or ""),
                "session": str(entry.get("session") or ""),
                "entity": str(entry.get("entity") or ""),
                "kind": str(entry.get("kind") or ""),
                "resolved": bool(ident),
            })
        items.sort(key=lambda it: (it["updated_at"], it["id"]), reverse=True)
        # 兼容旧调用方：overrides 字典仍可按断言编号查到同一条裁决
        compat = dict(overrides)
        for key, entry in overrides.items():
            if not isinstance(entry, dict):
                continue
            aid = str(entry.get("assertion_id") or "")
            if aid and aid not in compat:
                compat[aid] = entry
        return {
            "ok": True,
            "count": len(items),
            "items": items,
            "overrides": compat,
        }

    def set_override(self, assertion_id: str, status: str, note: str = "") -> dict[str, Any]:
        aid = str(assertion_id or "").strip()
        if not aid:
            raise ValueError("assertion_id 不能为空")
        st = str(status or "").strip().lower()
        if st not in ("confirmed", "refuted"):
            raise ValueError("status 必须为 confirmed 或 refuted")

        result = store.set_override_for_id(
            self.data_dir, aid, st, str(note or "").strip(), updated_at=_now_iso()
        )
        refreshed = self._maybe_refresh_views()
        return {
            "ok": True,
            "id": aid,
            "identity": result["identity"],
            "resolved": result["resolved"],
            "override": result["entry"],
            "count": len(store.load_overrides(self.data_dir)),
            "refreshed": refreshed,
        }

    def delete_override(self, assertion_id: str) -> dict[str, Any]:
        aid = str(assertion_id or "").strip()
        if not aid:
            raise ValueError("assertion_id 不能为空")

        result = store.delete_override_for_id(self.data_dir, aid)
        refreshed = self._maybe_refresh_views() if result["deleted"] else False
        return {
            "ok": True,
            "id": aid,
            "deleted": result["deleted"],
            "ambiguous": bool(result.get("ambiguous")),
            "count": int(result.get("count") or 0),
            "refreshed": refreshed,
        }

    def export_zip(self) -> tuple[bytes, str]:
        root_dir = store.root(self.data_dir)
        if not root_dir.is_dir():
            raise FileNotFoundError("知识库是空的，没有可导出的内容")

        resolved_root = root_dir.resolve()
        core_candidates: list[Path] = []
        for fname in (
            "INDEX.md",
            "calendar.md",
            "weekly_diff.md",
            "full_report.json",
            "all_assertions.jsonl",
        ):
            core_candidates.append(root_dir / fname)

        for subdir in ("schools", "topics"):
            sub_path = root_dir / subdir
            if sub_path.is_dir() and not sub_path.is_symlink():
                core_candidates.extend(sorted(sub_path.glob("*.md")))

        has_core = any(p.exists() and not p.is_symlink() and p.is_file() for p in core_candidates)
        if not has_core:
            raise FileNotFoundError("知识库是空的，没有可导出的内容")

        candidates = [
            *core_candidates,
            root_dir / "entity_review.md",
            root_dir / "overrides.json",
            root_dir / "latest_brief.md",
            root_dir / "brief_meta.json",
        ]
        briefs_dir = root_dir / "briefs"
        if briefs_dir.is_dir() and not briefs_dir.is_symlink():
            candidates.extend(sorted(briefs_dir.glob("*.md")))

        files: list[tuple[Path, str]] = []
        total_bytes = 0
        for p in candidates:
            try:
                if not p.exists() or p.is_symlink() or not p.is_file():
                    continue
                resolved = p.resolve()
                rel = resolved.relative_to(resolved_root)
                size = resolved.stat().st_size
            except (OSError, ValueError):
                continue
            total_bytes += size
            if total_bytes > _EXPORT_MAX_BYTES:
                raise ValueError("知识库超过导出上限（128 MB）")
            files.append((resolved, rel.as_posix()))

        if not files:
            raise FileNotFoundError("知识库是空的，没有可导出的内容")

        buf = io.BytesIO()
        count = 0
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for p, arcname in files:
                try:
                    zf.write(p, arcname=arcname)
                    count += 1
                except OSError:
                    continue

        if count == 0:
            raise FileNotFoundError("知识库是空的，没有可导出的内容")

        stamp = time.strftime("%Y%m%d_%H%M%S")
        return buf.getvalue(), f"wxlive_insights_{stamp}.zip"

    def on_session_completed(self, session_name: str) -> None:
        if not session_name:
            return
        with self._lock:
            if self._is_running_locked():
                return
        cfg = self._get_llm_raw_config()
        if not str(cfg.get("endpoint") or "").strip() or not str(cfg.get("model") or "").strip():
            return
        try:
            self.start_build(mode="incremental", sessions=[session_name])
        except (RuntimeError, ValueError):
            pass
