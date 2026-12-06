"""`scripts/mine_corrections.py`：从真实纠错对里挖词表候选。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import mine_corrections as M  # noqa: E402


def test_extracts_same_length_replacement():
    pairs = M.extract_pairs("他今天说了利益", "它今天说了立意")
    assert ("他", "它") in pairs
    assert ("利益", "立意") in pairs


def test_ignores_punctuation_only_changes():
    assert M.extract_pairs("好吧", "好吧。") == []
    assert M.extract_pairs("好，吧", "好。吧") == []


def test_ignores_long_replacements():
    """超过 4 字的整句改写统计价值低，还会把表撑爆。"""
    assert M.extract_pairs("abcdef", "甲乙丙丁戊己") == []


def test_ignores_identical_text():
    assert M.extract_pairs("一样", "一样") == []


def test_phrase_pairs_add_one_char_context():
    """单字规则会误伤（富→附 会毁掉「富裕」），词组才适合进词表。"""
    assert M.extract_phrase_pairs("南沙广富的择优", "南沙广附的择优") == [("广富", "广附")]
    assert M.extract_phrase_pairs("天河华师", "天河华附") == [("华师", "华附")]
    # 两侧都没有共同字符可扩 → 不产出，避免造出跨句规则
    assert M.extract_phrase_pairs("甲", "乙") == []


def test_collect_counts_jobs_and_examples(tmp_path: Path):
    d = tmp_path / "transcripts"
    for i, name in enumerate(("jobA", "jobB")):
        sub = d / name
        sub.mkdir(parents=True)
        doc = {
            "segments": [
                {"raw_text": "他讲利益", "text": "它讲立意"},
                {"raw_text": "这里没问题", "text": "这里没问题"},
            ]
        }
        (sub / f"{i}.json").write_text(__import__("json").dumps(doc), encoding="utf-8")

    files = sorted(str(p) for p in d.glob("*/*.json"))
    counter, jobs, example = M.collect(files, top=10)
    assert counter[("他", "它")] == 2
    assert counter[("利益", "立意")] == 2
    assert len(jobs[("他", "它")]) == 2
    # 例取自纠错后的句子，便于判断语境
    assert example[("他", "它")] == "它讲立意"


def test_report_sorted_by_count():
    from collections import Counter
    counter = Counter({("甲", "乙"): 2, ("丙", "丁"): 9})
    jobs = {("甲", "乙"): {"a"}, ("丙", "丁"): {"b", "c"}}
    example = {("甲", "乙"): "x", ("丙", "丁"): "y"}
    out = M.format_report(counter, jobs, example, top=10)
    assert out.index("丙") < out.index("甲")
