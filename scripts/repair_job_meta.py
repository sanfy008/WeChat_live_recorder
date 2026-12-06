"""修复历史任务的元数据不一致（默认 dry-run）。

背景见 `wxlive/jobmeta.py`。典型用途是在 NAS 容器里跑一次：

    docker exec wxlive-nas python scripts/repair_job_meta.py --data-dir /app/data
    docker exec wxlive-nas python scripts/repair_job_meta.py --data-dir /app/data --apply

只改写以下三个字段，且每个新值都必须能从已有产物重新推导：

- `end_verdict`：按逐字稿末句重新判 farewell / truncated / unknown
- `truncated`：跟 `end_verdict` 对齐（道别 → False；静音/断流 + 未道别 → True）
- `llm_status`：`ok` 但 `meta.text.fix.failed_batches` 非空 → partial

`--apply` 写盘前会把原文件备份成 `jobs.json.bak-<时间戳>`。

⚠ **`--apply` 之后必须重启容器**：服务进程在内存里持有一份 jobs 副本，
下一次任何写操作都会把整份副本落盘，把修复覆盖回去（2026-12-06 实测过这个风险）。

    docker restart wxlive-nas
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

for _s in ("stdout", "stderr"):
    _stream = getattr(sys, _s, None)
    if _stream is not None:
        try:
            if (_stream.encoding or "").lower().replace("-", "") != "utf8":
                _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass

from wxlive.jobmeta import (  # noqa: E402
    apply_repairs,
    format_repairs,
    plan_repairs,
)
from wxlive.nas_runner import _atomic_write_json  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="修复 NAS 任务元数据（默认 dry-run）")
    ap.add_argument("--data-dir", default="/app/data", help="包含 jobs.json 的数据目录")
    ap.add_argument("--apply", action="store_true", help="真正写盘（默认只打印）")
    ap.add_argument("--json-out", default="", help="把修复清单另存为 JSON")
    args = ap.parse_args(argv)

    data_dir = Path(args.data_dir)
    jobs_path = data_dir / "jobs.json"
    if not jobs_path.is_file():
        print(f"找不到 {jobs_path}", file=sys.stderr)
        return 2

    jobs = json.loads(jobs_path.read_text(encoding="utf-8"))
    if not isinstance(jobs, dict):
        print("jobs.json 顶层不是对象，拒绝修复", file=sys.stderr)
        return 2

    repairs = plan_repairs(jobs)
    print(format_repairs(repairs))

    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps([r.as_dict() for r in repairs], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    if not repairs:
        return 0
    if not args.apply:
        print(f"\n[dry-run] 共 {len(repairs)} 条待改；确认后加 --apply 写盘。")
        return 0

    backup = jobs_path.with_name(
        f"jobs.json.bak-{time.strftime('%Y%m%d-%H%M%S')}")
    shutil.copy2(jobs_path, backup)
    changed = apply_repairs(jobs, repairs)
    _atomic_write_json(jobs_path, jobs)
    print(f"\n已写盘：{changed} 条；备份 {backup.name}")
    print("⚠ 请重启容器让新值生效：docker restart wxlive-nas")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
