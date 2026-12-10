"""命令行入口：build / verify / status。

    python -m wxlive.insights build --entity 华实
    python -m wxlive.insights build --all --force
    python -m wxlive.insights verify --all
    python -m wxlive.insights status

默认数据目录取 `WXLIVE_OUTPUT_DIR`（与录制/转写同一套），LLM 配置取
`<data_dir>/settings.json`，环境变量兜底——和网页设置页共用一份配置，
不另建一套凭据。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from ..config import OUTPUT_DIR
from . import blocks as blocks_mod
from . import extract, profile, registry, store, verify


def _data_dir(arg: str | None) -> Path:
    return Path(arg) if arg else Path(os.environ.get("WXLIVE_OUTPUT_DIR") or OUTPUT_DIR)


def _load_llm(data_dir: Path) -> extract.LlmConfig:
    raw: dict = {}
    sp = data_dir / "settings.json"
    if sp.exists():
        try:
            raw = json.loads(sp.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raw = {}
    endpoint = str(raw.get("llm_endpoint") or os.environ.get("WXLIVE_LLM_ENDPOINT", "")).strip()
    api_key = str(raw.get("llm_api_key") or os.environ.get("WXLIVE_LLM_API_KEY", "")).strip()
    model = str(raw.get("llm_model") or os.environ.get("WXLIVE_LLM_MODEL", "")).strip()
    effort = str(raw.get("llm_reasoning_effort")
                 or os.environ.get("WXLIVE_LLM_EFFORT", "") or "low").strip()
    if raw.get("enable_llm") is False:
        raise SystemExit("settings.json 里 enable_llm=false，先在网页设置里启用 LLM")
    if not endpoint or not api_key:
        raise SystemExit("缺少 llm_endpoint / llm_api_key（settings.json 或环境变量）")
    if not model:
        raise SystemExit("缺少 llm_model")
    return extract.LlmConfig(endpoint=endpoint, api_key=api_key,
                             model=model, effort=effort)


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
    """读一场已落盘的断言（走缓存时用）。

    这里必须补盖 session：早期落盘的文件里没有这个字段，缺了会让
    「跨场去重」把不同场次的相同说法当成重复删掉。
    """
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
    """处理单场：抽取 -> 校验 -> 落盘。返回本场统计（含丢弃原因）。

    单独成函数是为了能并发跑多个场次。写的是各自独立的目录，互不干扰。
    """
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
    return {"session": sd.session, "rows": kept, "raw": len(res.rows),
            "kept": len(kept), "dropped": dropped, "no_blocks": res.no_blocks,
            "parse_errors": res.parse_errors,
            "errors": res.error_samples[:2],
            "truncated": res.truncated_chunks}


def cmd_build(args) -> int:
    data_dir = _data_dir(args.data_dir)
    transcripts = Path(args.transcripts) if args.transcripts else data_dir / "transcripts"
    sessions = store.scan_transcripts(transcripts)
    if not sessions:
        raise SystemExit(f"没有找到场次：{transcripts}")
    cfg = None if args.dry_run else _load_llm(data_dir)
    print(f"数据目录 {data_dir} | 场次 {len(sessions)} | "
          f"{'DRY-RUN（不调 LLM）' if args.dry_run else 'model=' + cfg.model}")

    rc = 0
    for entity in _entities(data_dir, args.entity):
        rows_all: list[dict] = []
        uncovered: list[str] = []
        drop_reasons: Counter = Counter()
        dropped_total = 0
        reused = 0
        stale: list[str] = []
        problems: list[str] = []

        pending = []
        for sd in sessions:
            if not entity.mentions(sd.digest + sd.body):
                continue
            if not sd.digest.strip():
                problems.append(f"{sd.session}:no_digest")
                continue
            picked_blocks = blocks_mod.select(blocks_mod.split_blocks(sd.digest), entity)
            if not picked_blocks:
                # 要点层里没有真正提到它。两种可能：
                #   ① 只在逐字稿出现 -> 记为「未覆盖」，必须显式报出来
                #   ② 只出现在「黄埔华实」这类排除项里 -> 与它无关，跳过
                if entity.mentions(sd.body):
                    uncovered.append(sd.session)
                continue

            cached = (not args.force) and store.is_cached(
                data_dir, entity.key, sd.session,
                digest_sha_value=sd.sha,
                model=cfg.model if cfg else "",
                prompt_version=extract.PROMPT_VERSION)
            if cached:
                reused += 1
                rows_all.extend(_session_rows(data_dir, entity.key, sd.session))
                continue

            if args.dry_run:
                print(f"  [dry] {sd.session}: {len(picked_blocks)} 块 / "
                      f"{sum(len(b) for b in picked_blocks)} 字")
                continue
            pending.append(sd)

        # 多轮补跑：网关 502 是批量性的，一轮里失败的场次换一轮往往就过了。
        # 每轮只挑「仍然没有有效结果」的场次，全部命中缓存时立刻退出。
        for rnd in range(1, max(1, args.rounds) + 1):
            pending = []
            for sd in sessions:
                if not entity.mentions(sd.digest + sd.body):
                    continue
                if not sd.digest.strip():
                    problems.append(f"{sd.session}:no_digest")
                    continue
                picked_blocks = blocks_mod.select(blocks_mod.split_blocks(sd.digest), entity)
                if not picked_blocks:
                    # 要点层里没有真正提到它。两种可能：
                    #   ① 只在逐字稿出现 -> 记为「未覆盖」，必须显式报出来
                    #   ② 只出现在「黄埔华实」这类排除项里 -> 与它无关，跳过
                    if entity.mentions(sd.body) and sd.session not in uncovered:
                        uncovered.append(sd.session)
                    continue

                if store.is_cached(data_dir, entity.key, sd.session,
                                   digest_sha_value=sd.sha,
                                   model=cfg.model if cfg else "",
                                   prompt_version=extract.PROMPT_VERSION):
                    if rnd == 1:
                        reused += 1
                        rows_all.extend(_session_rows(data_dir, entity.key, sd.session))
                        # 丢弃统计必须从 meta 回读：只看当轮内存会让档案
                        # 「丢弃 N 条」这行随第几次运行而变，档案就不可复现了。
                        meta = store.read_meta(data_dir, entity.key, sd.session)
                        dropped_total += int(meta.get("dropped") or 0)
                        drop_reasons.update(meta.get("drop_reasons") or {})
                    continue

                if args.no_fetch:
                    # 只用已有落盘结果重算档案：日常看档案更新不该等 LLM。
                    # 有结果就用（哪怕不完整），并把它记进 stale 让人知道
                    # 这一场的断言不全——不能因为「有文件」就当它抽完了。
                    f = store.session_dir(data_dir, entity.key, sd.session) / "assertions.jsonl"
                    if f.exists():
                        rows_all.extend(_session_rows(data_dir, entity.key, sd.session))
                        meta = store.read_meta(data_dir, entity.key, sd.session)
                        dropped_total += int(meta.get("dropped") or 0)
                        drop_reasons.update(meta.get("drop_reasons") or {})
                        if meta.get("parse_errors") or meta.get("truncated_chunks"):
                            stale.append(sd.session)
                    else:
                        stale.append(sd.session)
                    continue

                if args.dry_run:
                    print(f"  [dry] {sd.session}: {len(picked_blocks)} 块 / "
                          f"{sum(len(b) for b in picked_blocks)} 字")
                    continue
                pending.append(sd)

            if not pending:
                break
            if rnd > 1:
                # 轮间必须真等一会儿：网关 502 是时间窗口性的（同一块单独
                # 请求能成功，但同一分钟内连着重试就一直失败）。不留间隔的
                # 「多轮」等于在同一时刻重试，毫无意义。
                wait = args.round_wait * (rnd - 1)
                print(f"  等 {wait:.0f}s 后第 {rnd} 轮补跑 {len(pending)} 场")
                time.sleep(wait)

            workers = max(1, min(args.workers, len(pending)))
            results: list[dict] = []
            if workers == 1:
                for sd in pending:
                    try:
                        results.append(_process_session(entity, sd, cfg, data_dir, args))
                    except Exception as exc:  # noqa: BLE001
                        problems.append(f"{sd.session}:error:{type(exc).__name__}")
            else:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futs = {pool.submit(_process_session, entity, sd, cfg, data_dir, args): sd
                            for sd in pending}
                    for fut in as_completed(futs):
                        sd = futs[fut]
                        try:
                            results.append(fut.result())
                        except Exception as exc:  # noqa: BLE001
                            problems.append(f"{sd.session}:error:{type(exc).__name__}")
            for r in results:
                rows_all.extend(r["rows"])
                dropped_total += len(r["dropped"])
                drop_reasons.update(d["reason"] for d in r["dropped"])
                if r["no_blocks"]:
                    problems.append(f"{r['session']}:no_blocks")
                if r["parse_errors"]:
                    # 有块失败 -> 这一场的断言不完整。必须显式进 problems，
                    # 否则 report 会显示「没问题」，而实际漏抽了一部分内容。
                    problems.append(
                        f"{r['session']}:partial({r['parse_errors']}块失败)")
                if r["truncated"]:
                    problems.append(f"{r['session']}:truncated({r['truncated']})")
                print(f"  {r['session']}: 抽出 {r['raw']} / 保留 {r['kept']} / "
                      f"丢弃 {len(r['dropped'])}")

        if args.dry_run:
            print(f"[dry] {entity.key}: 要点层未覆盖 {len(uncovered)} 场")
            continue

        # 同场近似重复先并（同一句话在两节里各出现一次）
        rows_all, merged = profile.dedupe_similar(rows_all)
        if merged:
            print(f"  同场近似去重 {len(merged)} 条")

        # 幂等：同一 (场次, claim) 只留一条，重复运行结果一致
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
            rows=len(rows_all), dropped=dropped_total,
            drop_reasons=dict(drop_reasons))
        text = profile.render(entity, rows_all, stats, uncovered=sorted(uncovered))
        p = store.write_profile(data_dir, entity.key, text)
        store.write_report(data_dir, entity.key, {
            "entity": entity.key,
            "sessions_total": len(sessions),
            "sessions_covered": stats.sessions,
            "rows": stats.rows,
            "reused_sessions": reused,
            "dropped": stats.dropped,
            "drop_reasons": stats.drop_reasons,
            "uncovered_sessions": sorted(uncovered),
            "not_fetched_sessions": sorted(stale),
            "problems": sorted(problems),
        })
        print(f"[{entity.key}] 场次 {stats.sessions}/{len(sessions)} | 断言 {stats.rows} | "
              f"复用缓存 {reused} | 丢弃 {stats.dropped} {stats.drop_reasons or ''} | "
              f"要点层未覆盖 {len(uncovered)} 场")
        print(f"          档案 -> {p}")
        if problems:
            print(f"          需注意：{problems}")
            rc = 1
    return rc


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


def cmd_status(args) -> int:
    data_dir = _data_dir(args.data_dir)
    base = store.root(data_dir)
    if not base.exists():
        print(f"还没有 insights 目录：{base}")
        return 0
    for d in sorted(p for p in base.iterdir() if p.is_dir()):
        rep = d / "report.json"
        if not rep.exists():
            print(f"{d.name}: 无 report.json")
            continue
        r = json.loads(rep.read_text(encoding="utf-8"))
        print(f"{r['entity']}: 场次 {r['sessions_covered']}/{r['sessions_total']} | "
              f"断言 {r['rows']} | 丢弃 {r['dropped']} | "
              f"未覆盖 {len(r.get('uncovered_sessions') or [])}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m wxlive.insights")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--data-dir", default=None)
        p.add_argument("--transcripts", default=None)
        p.add_argument("--entity", action="append", default=[])

    b = sub.add_parser("build", help="抽取断言并生成档案")
    common(b)
    b.add_argument("--all", action="store_true")
    b.add_argument("--force", action="store_true", help="忽略缓存全部重跑")
    b.add_argument("--dry-run", action="store_true", help="只统计，不调 LLM、不写文件")
    b.add_argument("--no-fetch", action="store_true",
                   help="不调 LLM，只用已落盘断言重算档案（秒级）。"
                        "没抽过的场次会记进 report.not_fetched_sessions")
    b.add_argument("--round-wait", type=float, default=60.0,
                   help="补跑轮之间的等待秒数（默认 60）。502 是时间窗口性的，"
                        "不留间隔等于没补跑")
    b.add_argument("--rounds", type=int, default=3,
                   help="失败场次最多补跑几轮（默认 3）。网关 502 是批量性的，"
                        "单轮内死等不如换一轮重来")
    b.add_argument("--workers", type=int, default=1,
                   help="并发场次数（默认 1）。实测该网关并发 2 以上就大量 502，"
                        "串行单块约 11s；确实要并发请自己承担失败重试成本")
    b.set_defaults(func=cmd_build)

    v = sub.add_parser("verify", help="用当前产物复核已落盘断言")
    common(v)
    v.add_argument("--all", action="store_true")
    v.set_defaults(func=cmd_verify)

    s = sub.add_parser("status", help="看各实体构建结果")
    s.add_argument("--data-dir", default=None)
    s.set_defaults(func=cmd_status)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if getattr(args, "all", False):
        args.entity = []
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
