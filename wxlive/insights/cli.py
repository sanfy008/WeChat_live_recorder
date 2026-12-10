"""命令行入口：build-all / build / verify-all / verify / override / status。

推荐全量双轴（学校 + 7大政策专题 + 日历 + 周报 Diff + 总导航）：

    python -m wxlive.insights build-all --dry-run
    python -m wxlive.insights build-all --data-dir docker/data
    python -m wxlive.insights build-all --data-dir docker/data --no-fetch
    python -m wxlive.insights verify-all --data-dir docker/data
    python -m wxlive.insights override --id HS-001 --status confirmed --note "已向学校核实"

单实体传统入口（保持兼容）：

    python -m wxlive.insights build --entity 华实
    python -m wxlive.insights build --all --no-fetch
    python -m wxlive.insights verify --all
    python -m wxlive.insights status

默认数据目录取 `WXLIVE_OUTPUT_DIR`（与录制/转写同一套），LLM 配置优先级：
命令行参数 > `WXLIVE_INSIGHTS_LLM_*` > `<data_dir>/settings.json` > `WXLIVE_LLM_*`。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from ..config import OUTPUT_DIR
from . import blocks as blocks_mod
from . import extract, profile, registry, schema, store, verify, views


def _data_dir(arg: str | None) -> Path:
    return Path(arg) if arg else Path(os.environ.get("WXLIVE_OUTPUT_DIR") or OUTPUT_DIR)


def _load_llm(
    data_dir: Path,
    *,
    endpoint: str = "",
    api_key: str = "",
    model: str = "",
    effort: str = "",
) -> extract.LlmConfig:
    raw: dict = {}
    sp = data_dir / "settings.json"
    if sp.exists():
        try:
            raw = json.loads(sp.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raw = {}

    ep = (
        endpoint
        or os.environ.get("WXLIVE_INSIGHTS_LLM_ENDPOINT", "")
        or str(raw.get("llm_endpoint") or "")
        or os.environ.get("WXLIVE_LLM_ENDPOINT", "")
    ).strip()
    key = (
        api_key
        or os.environ.get("WXLIVE_INSIGHTS_LLM_API_KEY", "")
        or str(raw.get("llm_api_key") or "")
        or os.environ.get("WXLIVE_LLM_API_KEY", "")
    ).strip()
    mdl = (
        model
        or os.environ.get("WXLIVE_INSIGHTS_LLM_MODEL", "")
        or str(raw.get("insights_model") or "")
        or str(raw.get("llm_model") or "")
        or os.environ.get("WXLIVE_LLM_MODEL", "")
    ).strip()
    eff = (
        effort
        or os.environ.get("WXLIVE_INSIGHTS_LLM_EFFORT", "")
        or str(raw.get("insights_reasoning_effort") or "")
        or str(raw.get("llm_reasoning_effort") or "")
        or os.environ.get("WXLIVE_LLM_EFFORT", "")
        or "low"
    ).strip()
    fb_raw = raw.get("insights_fallback_models") or []
    fallbacks = [str(x).strip() for x in fb_raw if str(x).strip()] if isinstance(fb_raw, list) else []
    auto_switch = raw.get("insights_auto_switch", True) is not False

    has_override = bool(endpoint or os.environ.get("WXLIVE_INSIGHTS_LLM_ENDPOINT"))
    if not has_override and raw.get("enable_llm") is False:
        raise SystemExit("settings.json 里 enable_llm=false，先在网页设置里启用 LLM 或传入 --endpoint")
    if not ep or not key:
        raise SystemExit("缺少 llm_endpoint / llm_api_key（settings.json、WXLIVE_INSIGHTS_LLM_* 或命令行参数）")
    if not mdl:
        raise SystemExit("缺少 llm_model")
    return extract.LlmConfig(
        endpoint=ep,
        api_key=key,
        model=mdl,
        effort=eff,
        fallback_models=fallbacks,
        auto_switch=auto_switch,
    )


def _load_llm_optional(data_dir: Path, args) -> extract.LlmConfig:
    """dry-run / no-fetch 模式下允许没有 API 凭据，回读本地缓存时尽量匹配已有模型名。"""
    ep = getattr(args, "endpoint", "") or ""
    key = getattr(args, "api_key", "") or ""
    mdl = getattr(args, "model", "") or ""
    eff = getattr(args, "effort", "") or ""
    try:
        if ep or key or mdl or eff:
            return _load_llm(data_dir, endpoint=ep, api_key=key, model=mdl, effort=eff)
        return _load_llm(data_dir)
    except SystemExit:
        if getattr(args, "dry_run", False) or getattr(args, "no_fetch", False):
            fallback_mdl = (
                mdl
                or os.environ.get("WXLIVE_INSIGHTS_LLM_MODEL", "")
                or os.environ.get("WXLIVE_LLM_MODEL", "")
                or ""
            ).strip()
            return extract.LlmConfig(endpoint="", api_key="", model=fallback_mdl, effort="low")
        raise


def _entities(data_dir: Path, wanted: list[str]) -> list[registry.Entity]:
    reg_path = store.root(data_dir) / "entities.json"
    ents = registry.load(reg_path)
    if not reg_path.exists():
        registry.save(ents, reg_path)
    if not wanted:
        return ents
    picked = []
    for key in wanted:
        e = registry.find(ents, key)
        if e is None:
            raise SystemExit(f"登记表里没有实体：{key}（已有：{[x.key for x in ents]}）")
        picked.append(e)
    return picked


def _session_rows(data_dir: Path, key: str, session: str) -> list[dict]:
    """读一场已落盘的断言（走缓存时用），并补盖 session 防止跨场误去重。"""
    f = store.session_dir(data_dir, key, session) / "assertions.jsonl"
    if not f.exists():
        return []
    out = []
    for line in f.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            row = json.loads(line)
            row.setdefault("anchor", {})["session"] = session
            out.append(row)
    return out


def _process_session(entity, sd, cfg, data_dir: Path, args) -> dict:
    """单实体传统路径：处理单场（抽取 -> 校验 -> 落盘）。"""
    res = extract.extract_session(entity, sd.digest, cfg, session=sd.session)
    kept, dropped = verify.check_rows(res.rows, sd.digest, entity)
    for row in kept:
        row.setdefault("anchor", {})["session"] = sd.session
    kept = profile.assign_ids(kept, entity.id_prefix())
    meta = {
        "digest_sha": sd.sha,
        "model": cfg.model,
        "prompt_version": extract.PROMPT_VERSION,
        "chunks": res.chunks,
        "truncated_chunks": res.truncated_chunks,
        "parse_errors": res.parse_errors,
        "llm_retries": res.llm_retries,
        "usage": res.usage,
        "kept": len(kept),
        "dropped": len(dropped),
        "drop_reasons": dict(Counter(d["reason"] for d in dropped)),
        "dropped_samples": dropped[:20],
        "error_samples": res.error_samples[:5],
    }
    store.write_session(data_dir, entity.key, sd.session, kept, meta)
    return {
        "session": sd.session,
        "rows": kept,
        "raw": len(res.rows),
        "kept": len(kept),
        "dropped": dropped,
        "no_blocks": res.no_blocks,
        "parse_errors": res.parse_errors,
        "errors": res.error_samples[:2],
        "truncated": res.truncated_chunks,
    }


def cmd_build(args) -> int:
    """单实体抽取并生成档案（已修复历史双循环导致的 reused 双计与 --force 失效缺陷）。"""
    data_dir = _data_dir(args.data_dir)
    transcripts = Path(args.transcripts) if args.transcripts else data_dir / "transcripts"
    sessions = store.scan_transcripts(transcripts)
    if not sessions:
        raise SystemExit(f"没有找到场次：{transcripts}")
    cfg = None if args.dry_run else _load_llm_optional(data_dir, args)
    overrides = store.load_overrides(data_dir)
    print(
        f"数据目录 {data_dir} | 场次 {len(sessions)} | "
        f"{'DRY-RUN（不调 LLM）' if args.dry_run else 'model=' + (cfg.model if cfg else '')}"
    )

    rc = 0
    for entity in _entities(data_dir, args.entity):
        rows_by_session: dict[str, list[dict]] = {}
        drop_by_session: dict[str, tuple[int, dict[str, int]]] = {}
        uncovered: set[str] = set()
        reused = 0
        stale: set[str] = set()
        problems_by_session: dict[str, list[str]] = {}

        max_rounds = 1 if (args.dry_run or args.no_fetch) else max(1, args.rounds)
        for rnd in range(1, max_rounds + 1):
            pending = []
            for sd in sessions:
                if not entity.mentions(sd.digest + sd.body):
                    continue
                if not sd.digest.strip():
                    problems_by_session[sd.session] = [f"{sd.session}:no_digest"]
                    continue
                picked_blocks = blocks_mod.select(blocks_mod.split_blocks(sd.digest), entity)
                if not picked_blocks:
                    if entity.mentions(sd.body):
                        uncovered.add(sd.session)
                    continue

                # 仅首轮响应 --force；后续补跑轮次复用已在首轮成功的场次
                force_now = bool(args.force and rnd == 1)
                is_hit = (not force_now) and store.is_cached(
                    data_dir,
                    entity.key,
                    sd.session,
                    digest_sha_value=sd.sha,
                    model=cfg.model if cfg else "",
                    prompt_version=extract.PROMPT_VERSION,
                )
                if is_hit:
                    if sd.session not in rows_by_session:
                        reused += 1
                        rows_by_session[sd.session] = _session_rows(data_dir, entity.key, sd.session)
                        meta = store.read_meta(data_dir, entity.key, sd.session)
                        drop_by_session[sd.session] = (
                            int(meta.get("dropped") or 0),
                            dict(meta.get("drop_reasons") or {}),
                        )
                    problems_by_session.pop(sd.session, None)
                    continue

                if args.no_fetch:
                    f = store.session_dir(data_dir, entity.key, sd.session) / "assertions.jsonl"
                    if f.exists():
                        rows_by_session[sd.session] = _session_rows(data_dir, entity.key, sd.session)
                        meta = store.read_meta(data_dir, entity.key, sd.session)
                        drop_by_session[sd.session] = (
                            int(meta.get("dropped") or 0),
                            dict(meta.get("drop_reasons") or {}),
                        )
                        if meta.get("parse_errors") or meta.get("truncated_chunks"):
                            stale.add(sd.session)
                    else:
                        stale.add(sd.session)
                    continue

                if args.dry_run:
                    print(
                        f"  [dry] {sd.session}: {len(picked_blocks)} 块 / "
                        f"{sum(len(b) for b in picked_blocks)} 字"
                    )
                    continue
                pending.append(sd)

            if not pending or args.dry_run or args.no_fetch:
                break
            if rnd > 1:
                wait = args.round_wait * (rnd - 1)
                print(f"  等 {wait:.0f}s 后第 {rnd} 轮补跑 {len(pending)} 场")
                if wait > 0:
                    time.sleep(wait)

            workers = max(1, min(args.workers, len(pending)))
            results: list[dict] = []
            if workers == 1:
                for sd in pending:
                    try:
                        results.append(_process_session(entity, sd, cfg, data_dir, args))
                    except Exception as exc:  # noqa: BLE001
                        problems_by_session[sd.session] = [f"{sd.session}:error:{type(exc).__name__}"]
            else:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futs = {
                        pool.submit(_process_session, entity, sd, cfg, data_dir, args): sd
                        for sd in pending
                    }
                    for fut in as_completed(futs):
                        sd = futs[fut]
                        try:
                            results.append(fut.result())
                        except Exception as exc:  # noqa: BLE001
                            problems_by_session[sd.session] = [f"{sd.session}:error:{type(exc).__name__}"]

            for r in results:
                sess = r["session"]
                rows_by_session[sess] = r["rows"]
                drop_by_session[sess] = (
                    len(r["dropped"]),
                    dict(Counter(d["reason"] for d in r["dropped"])),
                )
                sess_probs: list[str] = []
                if r["no_blocks"]:
                    sess_probs.append(f"{sess}:no_blocks")
                if r["parse_errors"]:
                    sess_probs.append(f"{sess}:partial({r['parse_errors']}块失败)")
                if r["truncated"]:
                    sess_probs.append(f"{sess}:truncated({r['truncated']})")
                if sess_probs:
                    problems_by_session[sess] = sess_probs
                else:
                    problems_by_session.pop(sess, None)
                print(
                    f"  {sess}: 抽出 {r['raw']} / 保留 {r['kept']} / "
                    f"丢弃 {len(r['dropped'])}"
                )

        if args.dry_run:
            print(f"[dry] {entity.key}: 要点层未覆盖 {len(uncovered)} 场")
            continue

        rows_all: list[dict] = []
        for sess in sorted(rows_by_session):
            rows_all.extend(rows_by_session[sess])
        dropped_total = 0
        drop_reasons: Counter = Counter()
        for cnt, reasons in drop_by_session.values():
            dropped_total += cnt
            drop_reasons.update(reasons)
        problems = sorted(p for plist in problems_by_session.values() for p in plist)

        rows_all, merged = profile.dedupe_similar(rows_all)
        if merged:
            print(f"  同场近似去重 {len(merged)} 条")

        seen, deduped = set(), []
        for r in rows_all:
            k = (r.get("anchor", {}).get("session"), r.get("claim"))
            if k in seen:
                continue
            seen.add(k)
            deduped.append(r)
        rows_all = profile.assign_ids(deduped, entity.id_prefix())

        stats = profile.ProfileStats(
            sessions=len({r.get("anchor", {}).get("session") for r in rows_all}),
            rows=len(rows_all),
            dropped=dropped_total,
            drop_reasons=dict(drop_reasons),
        )
        text = profile.render(
            entity,
            rows_all,
            stats,
            uncovered=sorted(uncovered),
            overrides=overrides or None,
        )
        p = store.write_profile(data_dir, entity.key, text)
        store.write_report(
            data_dir,
            entity.key,
            {
                "entity": entity.key,
                "sessions_total": len(sessions),
                "sessions_covered": stats.sessions,
                "rows": stats.rows,
                "reused_sessions": reused,
                "dropped": stats.dropped,
                "drop_reasons": stats.drop_reasons,
                "uncovered_sessions": sorted(uncovered),
                "not_fetched_sessions": sorted(stale),
                "problems": problems,
            },
        )
        print(
            f"[{entity.key}] 场次 {stats.sessions}/{len(sessions)} | 断言 {stats.rows} | "
            f"复用缓存 {reused} | 丢弃 {stats.dropped} {stats.drop_reasons or ''} | "
            f"要点层未覆盖 {len(uncovered)} 场"
        )
        print(f"          档案 -> {p}")
        if problems:
            print(f"          需注意：{problems}")
            rc = 1
    return rc


def _process_full_session(
    sd: store.SessionDigest,
    cfg: extract.LlmConfig,
    resolver: registry.EntityResolver,
    data_dir: Path,
    *,
    force: bool,
    no_fetch: bool,
    school_hints: list[str],
    topic_names: list[str],
    gap_seconds: float,
    locate_ts: bool = True,
) -> dict:
    """场次单遍全量处理：块级缓存抽取 -> 双轴校验 -> 时间戳反查 -> 落盘。"""
    res = extract.extract_session_full(
        sd,
        cfg,
        data_dir=data_dir,
        force=force,
        no_fetch=no_fetch,
        school_hints=school_hints,
        topic_names=topic_names,
        gap_seconds=gap_seconds,
    )
    kept, dropped = verify.check_full_rows(res.rows, sd.digest, resolver)

    segments = store.load_session_segments(sd.md_path) if (locate_ts and kept) else []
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
        "model": cfg.model,
        "prompt_version": extract.FULL_PROMPT_VERSION,
        "chunks": res.chunks,
        "cached_chunks": res.cached_chunks,
        "fetched_chunks": res.fetched_chunks,
        "missing_chunks": res.missing_chunks,
        "truncated_chunks": res.truncated_chunks,
        "parse_errors": res.parse_errors,
        "llm_retries": res.llm_retries,
        "usage": res.usage,
        "raw": len(res.rows),
        "kept": len(kept),
        "dropped": len(dropped),
        "drop_reasons": dict(Counter(d["reason"] for d in dropped)),
        "dropped_samples": dropped[:20],
        "error_samples": res.error_samples[:5],
    }
    store.write_full_session_rows(data_dir, sd.session, kept)
    store.write_full_session_meta(data_dir, sd.session, meta)
    return {"session": sd.session, "rows": kept, "dropped": dropped, "meta": meta}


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


def cmd_build_all(args) -> int:
    """场次单遍全量解构：同步产出 学校档案 + 7大政策专题 + 招生日历 + 周报 Diff + 总导航。"""
    data_dir = _data_dir(args.data_dir)
    transcripts = Path(args.transcripts) if args.transcripts else data_dir / "transcripts"
    sessions = store.scan_transcripts(transcripts)
    if not sessions:
        raise SystemExit(f"没有找到场次：{transcripts}")

    if args.session:
        wanted = set(args.session)
        sessions = [s for s in sessions if s.session in wanted]
    if args.limit and args.limit > 0:
        sessions = sessions[-args.limit:]
    if not sessions:
        raise SystemExit("过滤后没有可处理的场次")

    cfg = _load_llm_optional(data_dir, args)
    resolver = registry.build_resolver(store.root(data_dir) / "entities.json")
    overrides = store.load_overrides(data_dir)
    school_hints = [e.key for e in registry.curated_schools()]
    topic_names = [t.key for t in resolver.topics()]

    print(
        f"[build-all] 数据目录 {data_dir} | 场次 {len(sessions)} | "
        f"目录学校 {len(resolver.schools())} / 专题 {len(topic_names)} | "
        f"{'DRY-RUN' if args.dry_run else ('NO-FETCH' if args.no_fetch else 'model=' + cfg.model)}"
    )

    if args.dry_run:
        total_chunks = 0
        cached_chunks = 0
        for sd in sessions:
            chunks = blocks_mod.chunk_digest_for_full(sd.digest, extract.CHUNK_CHARS)
            total_chunks += len(chunks)
            hits = 0
            if cfg.model:
                for ch in chunks:
                    if store.read_chunk_cache(
                        data_dir,
                        sd.session,
                        ch["chunk_sha"],
                        model=cfg.model,
                        prompt_version=extract.FULL_PROMPT_VERSION,
                    ) is not None:
                        hits += 1
            cached_chunks += hits
            print(
                f"  [dry] {sd.session}: {len(chunks)} 块 / {len(sd.digest)} 字"
                + (f"（已缓存 {hits}/{len(chunks)}）" if hits else "")
            )
        print(
            f"[dry] 合计 {len(sessions)} 场 / {total_chunks} 块"
            f"（已缓存 {cached_chunks} 块，待抽取 {total_chunks - cached_chunks} 块）"
        )
        return 0

    session_outcomes: dict[str, dict] = {}
    problems_by_session: dict[str, list[str]] = {}
    max_rounds = 1 if args.no_fetch else max(1, args.rounds)

    for rnd in range(1, max_rounds + 1):
        pending: list[store.SessionDigest] = []
        for sd in sessions:
            if not sd.digest.strip():
                problems_by_session[sd.session] = [f"{sd.session}:no_digest"]
                continue
            if rnd == 1:
                pending.append(sd)
            else:
                prev = session_outcomes.get(sd.session)
                if prev is None:
                    pending.append(sd)
                else:
                    m = prev["meta"]
                    if m.get("parse_errors") or m.get("truncated_chunks") or m.get("missing_chunks"):
                        pending.append(sd)

        if not pending:
            break
        if rnd > 1:
            wait = args.round_wait * (rnd - 1)
            print(f"  等 {wait:.0f}s 后第 {rnd} 轮补跑 {len(pending)} 场（仅重试失败块）")
            if wait > 0:
                time.sleep(wait)

        workers = max(1, min(args.workers, len(pending)))
        force_now = bool(args.force and rnd == 1)

        def _run_one(sd_item: store.SessionDigest) -> dict:
            return _process_full_session(
                sd_item,
                cfg,
                resolver,
                data_dir,
                force=force_now,
                no_fetch=args.no_fetch,
                school_hints=school_hints,
                topic_names=topic_names,
                gap_seconds=args.gap,
                locate_ts=not args.no_ts,
            )

        if workers == 1:
            for sd in pending:
                try:
                    out = _run_one(sd)
                    session_outcomes[sd.session] = out
                except Exception as exc:  # noqa: BLE001
                    problems_by_session[sd.session] = [f"{sd.session}:error:{type(exc).__name__}"]
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = {pool.submit(_run_one, sd): sd for sd in pending}
                for fut in as_completed(futs):
                    sd = futs[fut]
                    try:
                        out = fut.result()
                        session_outcomes[sd.session] = out
                    except Exception as exc:  # noqa: BLE001
                        problems_by_session[sd.session] = [f"{sd.session}:error:{type(exc).__name__}"]

        for sd in pending:
            out = session_outcomes.get(sd.session)
            if out is None:
                continue
            m = out["meta"]
            probs: list[str] = []
            if m["parse_errors"]:
                probs.append(f"{sd.session}:partial({m['parse_errors']}块失败)")
            if m["truncated_chunks"]:
                probs.append(f"{sd.session}:truncated({m['truncated_chunks']})")
            if m["missing_chunks"]:
                probs.append(f"{sd.session}:not_fetched({m['missing_chunks']}块未抽)")
            if probs:
                problems_by_session[sd.session] = probs
            else:
                problems_by_session.pop(sd.session, None)
            print(
                f"  {sd.session}: 块 {m['chunks']}（缓存 {m['cached_chunks']} / 新抽 {m['fetched_chunks']}）| "
                f"抽出 {m['raw']} / 保留 {m['kept']} / 丢弃 {m['dropped']}"
                + (f" | ⚠ {probs}" if probs else "")
            )

    # 汇总全量断言，按 (kind, entity) 分组渲染
    grouped: dict[tuple[str, str], list[dict]] = defaultdict(list)
    total_dropped = 0
    drop_reasons_all: Counter = Counter()
    total_chunks = 0
    cached_chunks_total = 0
    failed_chunks_total = 0
    missing_chunks_total = 0

    for sess in sorted(session_outcomes):
        out = session_outcomes[sess]
        m = out["meta"]
        total_chunks += int(m.get("chunks") or 0)
        cached_chunks_total += int(m.get("cached_chunks") or 0)
        failed_chunks_total += int(m.get("parse_errors") or 0)
        missing_chunks_total += int(m.get("missing_chunks") or 0)
        total_dropped += int(m.get("dropped") or 0)
        drop_reasons_all.update(m.get("drop_reasons") or {})
        for row in out["rows"]:
            kind = str(row.get("kind") or "school")
            ent_key = str(row.get("entity") or row.get("entity_raw") or "").strip()
            if ent_key:
                grouped[(kind, ent_key)].append(row)

    all_assigned_rows: list[dict] = []
    school_summaries: list[dict] = []
    topic_summaries: list[dict] = []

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
        all_assigned_rows.extend(assigned)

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
        md_text = profile.render(ent, assigned, stats, overrides=overrides or None)
        rel_dir = "topics" if kind == "topic" else "schools"
        store.write_named_markdown(data_dir, f"{rel_dir}/{ent.filename}.md", md_text)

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

    # 全量断言落盘（供 verify-all 与外部检索）
    all_assigned_rows.sort(
        key=lambda r: (
            str(r.get("kind") or ""),
            str(r.get("entity") or ""),
            str(r.get("id") or ""),
        )
    )
    jsonl_body = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in all_assigned_rows)
    store.atomic_write_text(store.root(data_dir) / "all_assertions.jsonl", jsonl_body)

    # 视图 1：招生动作与时间节点日历
    cal_rows = [r for r in all_assigned_rows if r.get("attr") in ("招生动作", "时间节点")]
    store.write_named_markdown(data_dir, "calendar.md", views.render_calendar(all_assigned_rows))

    # 视图 2：增量周报 Diff（与最近一份历史 snapshot 对比）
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

    if not args.no_snapshot:
        store.write_snapshot(
            data_dir,
            cur_label,
            {
                "label": cur_label,
                "generated_at": datetime.now().isoformat(timespec="seconds"),
                "sessions_total": len(sessions),
                "rows_count": len(all_assigned_rows),
                "rows": all_assigned_rows,
            },
        )

    # 视图 3：总导航 INDEX.md
    problems = sorted(p for plist in problems_by_session.values() for p in plist)
    extracted_chunks = sum(
        int((session_outcomes[s]["meta"].get("cached_chunks") or 0))
        + int((session_outcomes[s]["meta"].get("fetched_chunks") or 0))
        for s in session_outcomes
    )
    verify_status = "通过（0 异常）" if not problems else f"需注意（{len(problems)} 项）"
    health = {
        "total_sessions": len(sessions),
        "sessions_total": len(sessions),
        "sessions_complete": sum(
            1
            for s in sessions
            if s.session in session_outcomes and s.session not in problems_by_session
        ),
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

    store.atomic_write_json(
        store.root(data_dir) / "full_report.json",
        {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "schools_count": len(school_summaries),
            "topics_count": len(topic_summaries),
            "assertions_count": len(all_assigned_rows),
            "calendar_count": len(cal_rows),
            "diff_stats": diff.get("stats"),
            "health": health,
            "schools": sorted(school_summaries, key=lambda x: (-x["sessions"], -x["rows"], x["key"])),
            "topics": sorted(topic_summaries, key=lambda x: (-x["rows"], x["key"])),
        },
    )

    print(
        f"[build-all] 完成 | 学校 {len(school_summaries)} 所 / 专题 {len(topic_summaries)} 个 / "
        f"总断言 {len(all_assigned_rows)} 条 / 招生节点 {len(cal_rows)} 条 | 丢弃 {total_dropped}"
    )
    print(f"            总导航 -> {index_path}")
    if problems:
        print(f"            需注意（{len(problems)} 项）：{problems[:10]}")
        return 1
    return 0


def cmd_verify(args) -> int:
    data_dir = _data_dir(args.data_dir)
    transcripts = Path(args.transcripts) if args.transcripts else data_dir / "transcripts"
    by_session = {sd.session: sd for sd in store.scan_transcripts(transcripts)}
    bad_total = 0
    for entity in _entities(data_dir, args.entity):
        rows = store.read_assertions(data_dir, entity.key)
        if not rows:
            print(f"[{entity.key}] 没有已落盘断言")
            continue
        problems: Counter = Counter()
        samples: list[str] = []
        for row in rows:
            sess = row.get("anchor", {}).get("session", "")
            sd = by_session.get(sess)
            if sd is None:
                problems["session_missing"] += 1
                samples.append(f"{row.get('id')} 场次不存在 {sess}")
                continue
            res = verify.check_row(row, sd.digest, entity)
            if not res.ok:
                problems[res.reason] += 1
                samples.append(f"{row.get('id')} {res.reason}")
        bad = sum(problems.values())
        bad_total += bad
        print(f"[{entity.key}] 断言 {len(rows)} | 问题 {bad} {dict(problems) or ''}")
        for s in samples[:10]:
            print("   -", s)
    return 1 if bad_total else 0


def cmd_verify_all(args) -> int:
    """用当前产物全量复核 all_assertions.jsonl。"""
    data_dir = _data_dir(args.data_dir)
    transcripts = Path(args.transcripts) if args.transcripts else data_dir / "transcripts"
    by_session = {sd.session: sd for sd in store.scan_transcripts(transcripts)}
    resolver = registry.build_resolver(store.root(data_dir) / "entities.json")

    path = store.root(data_dir) / "all_assertions.jsonl"
    if not path.exists():
        print(f"还没有全量断言文件：{path}")
        return 0

    rows = [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    problems: Counter = Counter()
    samples: list[str] = []
    for row in rows:
        sess = (row.get("anchor") or {}).get("session", "")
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
    print(f"[verify-all] 断言 {len(rows)} | 问题 {bad} {dict(problems) or ''}")
    for s in samples[:15]:
        print("   -", s)
    return 1 if bad else 0


def cmd_override(args) -> int:
    """记录人工核实裁决（confirmed / refuted），下次 --no-fetch 构建即置顶生效。"""
    data_dir = _data_dir(args.data_dir)
    overrides = store.load_overrides(data_dir)
    if args.delete:
        removed = overrides.pop(args.id, None)
        store.save_overrides(data_dir, overrides)
        print(f"已删除裁决：{args.id}" if removed is not None else f"未找到裁决：{args.id}")
        return 0
    overrides[args.id] = {
        "status": args.status,
        "note": args.note or "",
        "updated_at": datetime.now().isoformat(timespec="seconds"),
    }
    p = store.save_overrides(data_dir, overrides)
    print(f"已记录裁决 {args.id} -> {args.status}（{p}）")
    return 0


def cmd_status(args) -> int:
    data_dir = _data_dir(args.data_dir)
    base = store.root(data_dir)
    if not base.exists():
        print(f"还没有 insights 目录：{base}")
        return 0

    full_rep = base / "full_report.json"
    if full_rep.exists():
        fr = json.loads(full_rep.read_text(encoding="utf-8"))
        h = fr.get("health") or {}
        print(
            f"[全量双轴] 学校 {fr.get('schools_count', 0)} 所 / 专题 {fr.get('topics_count', 0)} 个 | "
            f"断言 {fr.get('assertions_count', 0)} 条 | 招生节点 {fr.get('calendar_count', 0)} 条 | "
            f"完整场次 {h.get('sessions_complete', 0)}/{h.get('sessions_total', 0)} | "
            f"问题 {len(h.get('problems') or [])}"
        )

    for d in sorted(p for p in base.iterdir() if p.is_dir()):
        rep = d / "report.json"
        if not rep.exists():
            continue
        r = json.loads(rep.read_text(encoding="utf-8"))
        print(
            f"{r['entity']}: 场次 {r['sessions_covered']}/{r['sessions_total']} | "
            f"断言 {r['rows']} | 丢弃 {r['dropped']} | "
            f"未覆盖 {len(r.get('uncovered_sessions') or [])}"
        )
    return 0


def _add_llm_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--endpoint", default="", help="覆盖 LLM endpoint（优先于 settings.json）")
    p.add_argument("--api-key", default="", help="覆盖 LLM API key")
    p.add_argument("--model", default="", help="覆盖 LLM 模型名")
    p.add_argument("--effort", default="", help="覆盖思考档位（low/medium/high）")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m wxlive.insights")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--data-dir", default=None)
        p.add_argument("--transcripts", default=None)

    # 新推荐入口：全量双轴单遍解析
    ba = sub.add_parser("build-all", help="场次单遍全量抽取（学校 + 7大政策专题 + 日历 + 周报 Diff）")
    common(ba)
    _add_llm_args(ba)
    ba.add_argument("--session", action="append", default=[], help="只处理指定场次目录名（可多次传）")
    ba.add_argument("--limit", type=int, default=0, help="只处理最近 N 场（0=全部）")
    ba.add_argument("--force", action="store_true", help="忽略块级缓存强制重抽")
    ba.add_argument("--dry-run", action="store_true", help="只统计分块与缓存命中，不调 LLM")
    ba.add_argument("--no-fetch", action="store_true", help="不调 LLM，仅用已落盘块级缓存重算全部档案与视图")
    ba.add_argument("--no-snapshot", action="store_true", help="不写入本次快照")
    ba.add_argument("--no-ts", action="store_true", help="跳过逐字稿时间戳反查")
    ba.add_argument("--gap", type=float, default=extract.CHUNK_GAP_SECONDS, help="实际请求间的节流间隔秒数")
    ba.add_argument("--round-wait", type=float, default=60.0, help="补跑轮间等待秒数")
    ba.add_argument("--rounds", type=int, default=3, help="失败块最多补跑轮数")
    ba.add_argument("--workers", type=int, default=1, help="并发场次数（默认 1）")
    ba.set_defaults(func=cmd_build_all)

    # 传统单实体入口（保持兼容）
    b = sub.add_parser("build", help="按指定实体抽取断言并生成档案")
    common(b)
    _add_llm_args(b)
    b.add_argument("--entity", action="append", default=[])
    b.add_argument("--all", action="store_true")
    b.add_argument("--force", action="store_true", help="忽略缓存全部重跑")
    b.add_argument("--dry-run", action="store_true", help="只统计，不调 LLM、不写文件")
    b.add_argument(
        "--no-fetch",
        action="store_true",
        help="不调 LLM，只用已落盘断言重算档案（秒级）。没抽过的场次会记进 report.not_fetched_sessions",
    )
    b.add_argument("--round-wait", type=float, default=60.0, help="补跑轮之间的等待秒数（默认 60）")
    b.add_argument("--rounds", type=int, default=3, help="失败场次最多补跑几轮（默认 3）")
    b.add_argument("--workers", type=int, default=1, help="并发场次数（默认 1）")
    b.set_defaults(func=cmd_build)

    va = sub.add_parser("verify-all", help="复核 build-all 产出的全量断言")
    common(va)
    va.set_defaults(func=cmd_verify_all)

    v = sub.add_parser("verify", help="用当前产物复核传统单实体断言")
    common(v)
    v.add_argument("--entity", action="append", default=[])
    v.add_argument("--all", action="store_true")
    v.set_defaults(func=cmd_verify)

    ov = sub.add_parser("override", help="记录或删除人工核实裁决")
    ov.add_argument("--data-dir", default=None)
    ov.add_argument("--id", required=True, help="断言 ID，如 HS-001")
    ov.add_argument("--status", choices=("confirmed", "refuted"), default="confirmed")
    ov.add_argument("--note", default="", help="核实说明")
    ov.add_argument("--delete", action="store_true", help="删除该条裁决")
    ov.set_defaults(func=cmd_override)

    s = sub.add_parser("status", help="看各实体与全量双轴构建状态")
    s.add_argument("--data-dir", default=None)
    s.set_defaults(func=cmd_status)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if getattr(args, "all", False) and hasattr(args, "entity"):
        args.entity = []
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
