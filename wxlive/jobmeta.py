"""历史任务元数据的对齐与修复。

## 为什么需要这一层

2026-12-06 复查 NAS 上 40 个真实任务时，发现两类「判据算出来了，但没落到
用户看得见的字段」：

1. **9 场末句是「拜拜 / 明天见」，日志已经写「属正常收工」，但任务字段
   `truncated` 仍是 True** → 网页详情一直挂「录音可能不完整」。
   根因是 `_recheck_stream_end()` 只写 `end_verdict`，没回写 `truncated`。
2. **1 场 `meta.quality.fix_failed_batches=1`，任务字段 `llm_status="ok"`**
   （`20261201_210433_aadcef`，部署修复之前产生的历史数据）。

写入路径已经在 2026-12-06 修掉；这个模块负责把**历史记录**按同一判据补齐。
原则：

- 只改「可以由已有产物重新推导」的字段（`end_verdict` / `truncated` /
  `llm_status`），不碰标题、时长、句数等原始数据。
- 推导不出来就保持原值（例如逐字稿 JSON 已删、没有末句）——
  宁可显示「判不了」，也不要编一个看起来合理的值。
- 默认 dry-run，显式 `--apply` 才写盘，写前必备份。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .nas_runner import (
    _TRUNCATION_STOP_CODES,
    classify_segments_end,
)

# `transcript_loader(path) -> dict | None`，便于测试注入。
TranscriptLoader = Callable[[str], "dict[str, Any] | None"]


@dataclass(frozen=True)
class Repair:
    job_id: str
    field: str
    old: Any
    new: Any
    reason: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "field": self.field,
            "old": self.old,
            "new": self.new,
            "reason": self.reason,
        }


def load_transcript(path: str | Path | None) -> dict[str, Any] | None:
    """读取逐字稿 JSON；不存在 / 损坏都返回 None（不抛异常）。"""
    if not path:
        return None
    p = Path(path)
    if not p.is_file():
        return None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def _segments(doc: dict[str, Any] | None) -> list[dict]:
    segs = (doc or {}).get("segments") or []
    return [s for s in segs if isinstance(s, dict)] if isinstance(segs, list) else []


def _llm_status_repair(job_id: str, job: dict[str, Any],
                       doc: dict[str, Any] | None) -> Repair | None:
    """`llm_status="ok"` 但纠错有失败批 → 补成 partial。

    真实样本 `20261201_210433_aadcef`：`meta.text.fix.failed_batches=[1]`、
    `meta.quality.ok=false`，但任务字段是 `llm_status="ok"`。
    这正是 §1.15「降级不报错」：失败被摘要的成功掩盖。
    """
    status = str(job.get("llm_status") or "")
    if status != "ok":
        return None
    fix = ((doc or {}).get("meta") or {}).get("text") or {}
    fix = fix.get("fix") if isinstance(fix, dict) else {}
    if not isinstance(fix, dict):
        return None
    failed = fix.get("failed_batches") or []
    batches = fix.get("batches") or 0
    if not failed:
        return None
    return Repair(
        job_id=job_id,
        field="llm_status",
        old=status,
        new=f"partial: 纠错 {len(failed)}/{batches} 批失败，对应句子保留 ASR 原文",
        reason="纠错有失败批，llm_status 却写成 ok",
    )


def plan_repairs(jobs: dict[str, Any],
                 transcript_loader: TranscriptLoader | None = None) -> list[Repair]:
    """按真实产物重新推导可修复字段，返回待改清单（不写任何东西）。"""
    loader = transcript_loader or load_transcript
    repairs: list[Repair] = []

    for job_id in sorted(jobs):
        job = jobs.get(job_id)
        if not isinstance(job, dict):
            continue

        stop = str(job.get("stop_reason") or "")
        old_verdict = str(job.get("end_verdict") or "").strip()
        # 空路径由 loader 自己返回 None（默认实现已处理），这样测试可以注入
        # 一个不依赖 json_path 的 loader，而生产路径行为不变。
        doc = loader(str(job.get("json_path") or ""))

        segs = _segments(doc)
        if stop == "user_stop":
            new_verdict = "user_stopped"
        elif segs:
            # 有逐字稿时始终按当前最新判据重算，避免旧词表/碎片规则留下的错误 verdict 永远修不到。
            new_verdict = classify_segments_end(segs)
        elif old_verdict:
            new_verdict = old_verdict
        else:
            new_verdict = "unknown"

        if new_verdict != old_verdict:
            if stop == "user_stop":
                verdict_reason = "主动停止归一"
            elif not old_verdict:
                verdict_reason = "按末句补判"
            else:
                verdict_reason = "按最新末句判据重算"
            repairs.append(Repair(
                job_id=job_id,
                field="end_verdict",
                old=old_verdict,
                new=new_verdict,
                reason=verdict_reason,
            ))

        old_trunc = job.get("truncated")
        new_trunc = old_trunc
        if new_verdict == "farewell":
            new_trunc = False
        elif new_verdict == "truncated" and stop in _TRUNCATION_STOP_CODES:
            new_trunc = True
        if new_trunc != old_trunc:
            repairs.append(Repair(
                job_id=job_id,
                field="truncated",
                old=old_trunc,
                new=new_trunc,
                reason=(
                    "末句是下播道别，不该再标可能截断"
                    if new_verdict == "farewell"
                    else f"末句不像道别且停止方式={stop}，应提示可能不完整"
                ),
            ))

        status_repair = _llm_status_repair(job_id, job, doc)
        if status_repair:
            repairs.append(status_repair)

    return repairs


def apply_repairs(jobs: dict[str, Any], repairs: list[Repair]) -> int:
    """把修复写回内存中的 jobs 字典，返回实际改动条数。"""
    changed = 0
    for r in repairs:
        job = jobs.get(r.job_id)
        if not isinstance(job, dict):
            continue
        if job.get(r.field) == r.new:
            continue
        job[r.field] = r.new
        changed += 1
    return changed


def format_repairs(repairs: list[Repair], limit: int = 200) -> str:
    """把待改清单排成人能读的表格（控制台输出用）。"""
    if not repairs:
        return "没有需要修复的字段。"
    lines = [f"{'job_id':30} {'field':14} {'old':>8} -> {'new':<8} reason"]
    for r in repairs[:limit]:
        lines.append(
            f"{r.job_id:30} {r.field:14} {str(r.old):>8} -> {str(r.new):<8} {r.reason}")
    if len(repairs) > limit:
        lines.append(f"... 另有 {len(repairs) - limit} 条未显示")
    return "\n".join(lines)
