"""从「ASR 原文 → LLM 纠错后」的差异里挖高频替换，供词表复盘用。

## 思路来源

`caca2331/finesub` 的 `--knowledge update`：把每场出现的主播术语/角色名
写回本地知识库，下一场自动带上（https://github.com/caca2331/finesub）。
我们的对应物是 `lexicon/` 词表 + `docs/词表演进记录.md`，但一直缺一个
**从真实产物里自动汇总改法**的入口 —— 靠人翻 1000 句逐字稿看不出规律。

## 判据

只统计「1~4 个字的等长/近等长替换」，忽略纯标点与空白差异。
输出按出现次数排序，并给出场次数与一个上下文档例。

## 用法

    python scripts/mine_corrections.py --data-dir /app/data --top 40
    python scripts/mine_corrections.py --data-dir /app/data --json-out pairs.json

只读：不修改任何产物。
"""

from __future__ import annotations

import argparse
import difflib
import glob
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

for _s in ("stdout", "stderr"):
    _stream = getattr(sys, _s, None)
    if _stream is not None:
        try:
            if (_stream.encoding or "").lower().replace("-", "") != "utf8":
                _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass

_PUNCT_RE = re.compile(r"^[\s，。！？、；：,.!?;:\"'“”‘’（）()【】\[\]—-]+$")
_MAX_PAIR_LEN = 4


def _is_noise(old: str, new: str) -> bool:
    if old == new:
        return True
    if not old and not new:
        return True
    if len(old) > _MAX_PAIR_LEN or len(new) > _MAX_PAIR_LEN:
        return True
    if _PUNCT_RE.match(old or "") and _PUNCT_RE.match(new or ""):
        return True
    # 纯空白/换行差异不算
    if not (old or "").strip() and not (new or "").strip():
        return True
    return False


def extract_pairs(raw: str, fixed: str) -> list[tuple[str, str]]:
    """按字符级 diff 抽出替换对；等长优先，插入/删除也保留但更短。"""
    if not raw or not fixed or raw == fixed:
        return []
    sm = difflib.SequenceMatcher(None, raw, fixed, autojunk=False)
    pairs: list[tuple[str, str]] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag != "replace":
            continue
        old, new = raw[i1:i2], fixed[j1:j2]
        if _is_noise(old, new):
            continue
        pairs.append((old, new))
    return pairs


def _expand_context(raw: str, fixed: str, i1: int, i2: int,
                    j1: int, j2: int, span: int = 1) -> tuple[str, str] | None:
    """把「富→附」扩成「广富→广附」，只在两侧字符确实相同时扩。"""
    # 只向左扩，不向右扩：右边的字通常是「的/啊」这类虚词，
    # 扩进来会得到「广富的→广附的」这种没法直接进词表的形态。
    left = 0
    while (left < span and i1 - left - 1 >= 0 and j1 - left - 1 >= 0
           and raw[i1 - left - 1] == fixed[j1 - left - 1]):
        left += 1
    if left == 0:
        return None
    return raw[i1 - left:i2], fixed[j1 - left:j2]


def extract_phrase_pairs(raw: str, fixed: str) -> list[tuple[str, str]]:
    """带左右各 1 字的词组替换对（单字规则容易误伤，词组才适合进词表）。"""
    if not raw or not fixed or raw == fixed:
        return []
    sm = difflib.SequenceMatcher(None, raw, fixed, autojunk=False)
    pairs: list[tuple[str, str]] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag != "replace":
            continue
        if _is_noise(raw[i1:i2], fixed[j1:j2]):
            continue
        pair = _expand_context(raw, fixed, i1, i2, j1, j2)
        if pair and len(pair[0]) <= 6 and len(pair[1]) <= 6:
            pairs.append(pair)
    return pairs


def _collect(files: list[str], extractor) -> tuple[Counter, dict, dict]:
    counter: Counter = Counter()
    jobs: dict[tuple[str, str], set[str]] = defaultdict(set)
    example: dict[tuple[str, str], str] = {}

    for f in files:
        try:
            doc = json.loads(Path(f).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        job_key = Path(f).parent.name
        for seg in doc.get("segments") or []:
            if not isinstance(seg, dict):
                continue
            raw = str(seg.get("raw_text") or "")
            fixed = str(seg.get("text") or "")
            for pair in extractor(raw, fixed):
                counter[pair] += 1
                jobs[pair].add(job_key)
                if pair not in example:
                    text = fixed or raw
                    example[pair] = text[:60]
    return counter, jobs, example


def collect(files: list[str], top: int = 40) -> tuple[Counter, dict, dict]:
    return _collect(files, extract_pairs)


def collect_phrases(files: list[str]) -> tuple[Counter, dict, dict]:
    return _collect(files, extract_phrase_pairs)


def format_report(counter: Counter, jobs: dict, example: dict, top: int) -> str:
    if not counter:
        return "没有可统计的纠错对。"
    lines = [
        "| 次数 | 场次 | ASR 原文 | 纠错后 | 例 |",
        "|---:|---:|---|---|---|",
    ]
    for (old, new), n in counter.most_common(top):
        ex = example.get((old, new), "").replace("|", "\\|")
        lines.append(f"| {n} | {len(jobs[(old, new)])} | `{old}` | `{new}` | {ex} |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="挖掘 ASR→LLM 高频替换（只读）")
    ap.add_argument("--data-dir", default="/app/data")
    ap.add_argument("--top", type=int, default=40)
    ap.add_argument("--json-out", default="")
    args = ap.parse_args(argv)

    files = sorted(glob.glob(str(Path(args.data_dir) / "transcripts" / "*" / "*.json")))
    if not files:
        print(f"{args.data_dir} 下没有逐字稿 JSON", file=sys.stderr)
        return 2

    counter, jobs, example = collect(files, args.top)
    print(f"扫描 {len(files)} 份逐字稿，得到 {len(counter)} 种字符级替换\n")
    print(format_report(counter, jobs, example, args.top))

    phrases, pjobs, pexample = collect_phrases(files)
    print(f"\n## 带上下文词组（适合进 `corrections_asr_only`）\n")
    print(f"共 {len(phrases)} 种；下面是前 {args.top}：\n")
    print(format_report(phrases, pjobs, pexample, args.top))

    if args.json_out:
        rows = [
            {"old": o, "new": n, "count": c, "jobs": len(jobs[(o, n)]),
             "example": example.get((o, n), "")}
            for (o, n), c in counter.most_common(args.top)
        ]
        Path(args.json_out).write_text(
            json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
