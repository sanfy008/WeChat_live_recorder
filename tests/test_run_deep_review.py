"""`scripts/run_deep_review.py` 单元测试。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import run_deep_review as R  # noqa: E402


def _make_schools_markdown(count: int) -> str:
    lines = [
        f"# 目标学校高密度断言包（共 {count} 所）",
        "",
        "> 优先学校置顶（0 所），其余按断言数降序自动收录。",
        "",
    ]
    for i in range(1, count + 1):
        lines.extend(
            [
                f"## 学校{i:02d}（{i} 场 / 2 条）",
                "",
                f"### 补充说明 {i:02d}",
                f"- [SCH{i:02d}-001] (2026-12-18｜老胡侃升学｜定位) 学校{i:02d}定位测试条目。",
                f"- [SCH{i:02d}-002] (2026-12-17｜小林升学｜门槛) 学校{i:02d}门槛测试条目。",
                "",
            ]
        )
    return "\n".join(lines)


def _create_synthetic_pack(pack_dir: Path, *, school_count: int = 4) -> Path:
    pack_dir.mkdir(parents=True, exist_ok=True)
    (pack_dir / "01_overview_and_briefs.md").write_text(
        "# 总览与简报\n\n- [HF-001] (2026-12-18｜老胡侃升学｜招生动作) 华附预计1月有新动作。\n"
        "- [12-18] 非法日期括号测试，不应识别为 ID。\n",
        encoding="utf-8",
    )
    (pack_dir / "02_schools_pack.md").write_text(
        _make_schools_markdown(school_count),
        encoding="utf-8",
    )
    (pack_dir / "03_topics_pack.md").write_text(
        "# 七大专题\n\n## 密考与点招\n\n- [EDA75-042] (2026-12-17｜小林升学｜政策规则) 密考重速度。\n"
        "- [TZX-355] (2026-12-16｜老胡侃升学｜实操策略) 简历需突出数学。\n",
        encoding="utf-8",
    )
    (pack_dir / "04_recent_digests.md").write_text(
        "# 近 30 天单场 AI 要点合集\n\n## 2026-12-18 老胡侃升学\n"
        "- 本场判断公办与民办差异。[05:12]\n- 建议提前核实住宿条件。[1:15:22]\n",
        encoding="utf-8",
    )
    return pack_dir


def test_extract_pack_ids_ignores_dates_and_timestamps(tmp_path: Path) -> None:
    pack_dir = _create_synthetic_pack(tmp_path / "pack", school_count=2)
    ids = R.extract_pack_ids(pack_dir)

    assert {"HF-001", "EDA75-042", "TZX-355", "SCH01-001", "SCH02-002"} <= ids
    assert "12-18" not in ids
    assert "05:12" not in ids
    assert "1:15:22" not in ids


def test_split_schools_markdown_25_schools_balanced_zero_loss() -> None:
    md_text = _make_schools_markdown(25)
    batches = R.split_schools_markdown(md_text, per_batch=13)

    assert len(batches) == 2
    assert len(batches[0][1]) == 13
    assert len(batches[1][1]) == 12

    all_names = batches[0][1] + batches[1][1]
    assert all_names == [f"学校{i:02d}" for i in range(1, 26)]

    # 验证头部上下文保留、### 子标题未被误拆、且全部断言行无损失
    for batch_md, names in batches:
        assert "# 目标学校高密度断言包（共 25 所）" in batch_md
        for name in names:
            assert f"## {name}（" in batch_md
            idx = int(name.replace("学校", ""))
            assert f"### 补充说明 {idx:02d}" in batch_md
            assert f"[SCH{idx:02d}-001]" in batch_md
            assert f"[SCH{idx:02d}-002]" in batch_md


def test_split_schools_markdown_edge_cases() -> None:
    assert R.split_schools_markdown("", per_batch=13) == []
    assert R.split_schools_markdown("# 仅标题\n\n> 无学校章节", per_batch=13) == []

    small = _make_schools_markdown(5)
    batches = R.split_schools_markdown(small, per_batch=13)
    assert len(batches) == 1
    assert batches[0][1] == [f"学校{i:02d}" for i in range(1, 6)]


def test_dry_run_cli_zero_llm_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    pack_dir = _create_synthetic_pack(tmp_path / "pack", school_count=4)
    out_dir = tmp_path / "out"

    def _forbid_call(*args, **kwargs):
        raise AssertionError("_stream_complete must not be called in --dry-run mode")

    monkeypatch.setattr(R, "_stream_complete", _forbid_call)

    rc = R.main(
        [
            "--pack-dir",
            str(pack_dir),
            "--out",
            str(out_dir),
            "--schools-per-batch",
            "2",
            "--dry-run",
        ]
    )
    assert rc == 0
    assert not out_dir.exists()

    stdout = capsys.readouterr().out
    assert "[DRY-RUN]" in stdout
    assert "valid_ids : 11" in stdout
    assert "stage2_batch1" in stdout
    assert "stage2_batch2" in stdout


def test_full_pipeline_citation_gate_and_checkpoint_resume(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack_dir = _create_synthetic_pack(tmp_path / "pack", school_count=4)
    out_dir = tmp_path / "deep_out"
    calls: list[dict] = []

    def _fake_stream(prompt: str, cfg, *, label: str, max_tokens: int = 24000):
        calls.append({"label": label, "effort": cfg.effort, "prompt": prompt, "max_tokens": max_tokens})
        if label == "stage1":
            return "## 一、趋势演变\n\n- 华附1月预期动作 [HF-001]，密考重速度 [EDA75-042]。", "group/hydrogen", [], ""
        if label == "stage2_batch1":
            return "## 学校对比\n\n| 学校 | 定位梯队 |\n|---|---|\n| 学校01 | 一梯 [SCH01-001] |", "group/hydrogen", [], ""
        if label == "stage2_batch2":
            # 故意混入幻觉 ID [FAKE-999]，验证合并后触发警示与 citation_ok=False
            return "## 学校对比\n\n| 学校 | 定位梯队 |\n|---|---|\n| 学校03 | 幻觉条目 [FAKE-999] |", "google/gemini-4-hydrogen", ["group/hydrogen(timeout)"], ""
        if label == "stage3":
            # 包含日期与时间戳（非断言 ID），不应误报非法引用
            return "## 频道画像\n\n- 2026-12-18 老胡侃升学分析清晰 [05:12] [12-18]。", "group/hydrogen", [], ""
        if label == "stage4":
            return "## 一页纸核心结论\n\n1. 核心结论见 [HF-001] 与 [TZX-355]。", "group/hydrogen", [], ""
        raise AssertionError(f"Unexpected label: {label}")

    monkeypatch.setattr(R, "_stream_complete", _fake_stream)

    rc1 = R.main(
        [
            "--pack-dir",
            str(pack_dir),
            "--out",
            str(out_dir),
            "--schools-per-batch",
            "2",
            "--gap-seconds",
            "0",
            "--effort",
            "low",
            "--synthesis-effort",
            "medium",
        ]
    )
    assert rc1 == 0
    assert [c["label"] for c in calls] == ["stage1", "stage2_batch1", "stage2_batch2", "stage3", "stage4"]
    assert calls[-1]["effort"] == "medium"
    assert "广州小升初三类典型家庭" in calls[-1]["prompt"]

    # 全部 4 份成稿 + 2 份批次缓存 + audit_meta.json 均已落盘
    for fname in list(R.STAGE_OUTPUT_FILES.values()) + ["_stage2_batch1.md", "_stage2_batch2.md", "audit_meta.json"]:
        assert (out_dir / fname).is_file(), f"missing {fname}"

    s1_text = (out_dir / R.STAGE_OUTPUT_FILES["stage1"]).read_text(encoding="utf-8")
    assert "引用校验警示" not in s1_text

    s2_text = (out_dir / R.STAGE_OUTPUT_FILES["stage2"]).read_text(encoding="utf-8")
    assert "引用校验警示" in s2_text
    assert "[FAKE-999]" in s2_text

    meta = json.loads((out_dir / "audit_meta.json").read_text(encoding="utf-8"))
    assert meta["valid_ids_count"] == 11
    assert meta["stages"]["stage1"]["citation_ok"] is True
    assert meta["stages"]["stage1"]["cited_count"] == 2
    assert meta["stages"]["stage2"]["citation_ok"] is False
    assert meta["stages"]["stage2"]["invalid_ids"] == ["FAKE-999"]
    assert meta["stages"]["stage3"]["citation_ok"] is True
    assert meta["stages"]["stage3"]["invalid_ids"] == []
    assert meta["stages"]["stage4"]["citation_ok"] is True

    # 第二次运行不传 --force：应命中全部缓存，0 次 LLM 调用
    calls.clear()
    rc2 = R.main(
        [
            "--pack-dir",
            str(pack_dir),
            "--out",
            str(out_dir),
            "--schools-per-batch",
            "2",
            "--gap-seconds",
            "0",
        ]
    )
    assert rc2 == 0
    assert calls == []
    meta_cached = json.loads((out_dir / "audit_meta.json").read_text(encoding="utf-8"))
    for key in ("stage1", "stage2", "stage3", "stage4"):
        assert meta_cached["stages"][key]["cached"] is True

    # 传入 --force + --profile：强制重跑全部 5 次调用，并注入家庭画像
    profile_file = tmp_path / "profile.md"
    profile_file.write_text("六年级男娃，白云区学籍，数学突出，预算公办或民办皆可。", encoding="utf-8")
    calls.clear()
    rc3 = R.main(
        [
            "--pack-dir",
            str(pack_dir),
            "--out",
            str(out_dir),
            "--profile",
            str(profile_file),
            "--schools-per-batch",
            "2",
            "--gap-seconds",
            "0",
            "--force",
        ]
    )
    assert rc3 == 0
    assert len(calls) == 5
    assert "白云区学籍，数学突出" in calls[-1]["prompt"]
    meta_forced = json.loads((out_dir / "audit_meta.json").read_text(encoding="utf-8"))
    for key in ("stage1", "stage2", "stage3", "stage4"):
        assert meta_forced["stages"][key]["cached"] is False


def test_stage_failure_returns_nonzero_and_resumes_from_batch_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack_dir = _create_synthetic_pack(tmp_path / "pack", school_count=4)
    out_dir = tmp_path / "fail_out"
    fail_batch2 = {"flag": True}
    calls: list[str] = []

    def _flaky_stream(prompt: str, cfg, *, label: str, max_tokens: int = 24000):
        calls.append(label)
        if label == "stage2_batch2" and fail_batch2["flag"]:
            return "", "group/hydrogen", [], "gateway_502"
        return f"## {label}\n\n- 有效引用 [HF-001]。", "group/hydrogen", [], ""

    monkeypatch.setattr(R, "_stream_complete", _flaky_stream)

    rc_fail = R.main(
        [
            "--pack-dir",
            str(pack_dir),
            "--out",
            str(out_dir),
            "--schools-per-batch",
            "2",
            "--gap-seconds",
            "0",
        ]
    )
    assert rc_fail == 1
    assert (out_dir / "_stage2_batch1.md").is_file()
    assert not (out_dir / R.STAGE_OUTPUT_FILES["stage2"]).is_file()
    meta_fail = json.loads((out_dir / "audit_meta.json").read_text(encoding="utf-8"))
    assert meta_fail["stages"]["stage2"]["status"] == "failed"
    assert meta_fail["stages"]["stage4"]["status"] == "failed"

    # 修复 batch2 后断点续跑：stage1、stage2_batch1、stage3 均走缓存，仅跑 stage2_batch2 与 stage4
    fail_batch2["flag"] = False
    calls.clear()
    rc_ok = R.main(
        [
            "--pack-dir",
            str(pack_dir),
            "--out",
            str(out_dir),
            "--schools-per-batch",
            "2",
            "--gap-seconds",
            "0",
        ]
    )
    assert rc_ok == 0
    assert calls == ["stage2_batch2", "stage4"]
    assert (out_dir / R.STAGE_OUTPUT_FILES["stage2"]).is_file()
    assert (out_dir / R.STAGE_OUTPUT_FILES["stage4"]).is_file()


def test_ground_truth_auto_detect_and_baseline_hook(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack_dir = _create_synthetic_pack(tmp_path / "pack", school_count=2)
    (pack_dir / "05_ground_truth.md").write_text(
        "# 外部权威事实锚点\n\n- [GT-001] 官方公布：华附2026年学费为0元（公办）。\n",
        encoding="utf-8",
    )
    baseline_file = tmp_path / "prev_report.md"
    baseline_file.write_text("# 上期总报告\n\n- 上期疑似存在华附收费传闻 [OLD-999]。\n", encoding="utf-8")

    # 校验 pack 内 05_ground_truth.md 的 ID 也被收录进 valid_ids
    ids = R.extract_pack_ids(pack_dir)
    assert "GT-001" in ids

    captured: dict[str, str] = {}

    def _fake_stream(prompt: str, cfg, *, label: str, max_tokens: int = 24000):
        captured[label] = prompt
        if label == "stage1":
            return "## 演变\n- 依据官方锚点 [GT-001] 否定收费传闻。", "group/hydrogen", [], ""
        if label == "stage4":
            return "## 结论\n1. 依据 [GT-001] 与 [HF-001] 完成纠偏。", "group/hydrogen", [], ""
        return f"## {label}\n- [HF-001]", "group/hydrogen", [], ""

    monkeypatch.setattr(R, "_stream_complete", _fake_stream)

    out_dir = tmp_path / "out_gt_base"
    rc = R.main(
        [
            "--pack-dir",
            str(pack_dir),
            "--out",
            str(out_dir),
            "--baseline",
            str(baseline_file),
            "--gap-seconds",
            "0",
        ]
    )
    assert rc == 0
    assert "GT-001" in captured["stage1"]
    assert "GT-001" in captured["stage2_batch1"]
    assert "GT-001" in captured["stage4"]
    assert "Rolling Baseline" in captured["stage4"]
    assert "上期疑似存在华附收费传闻" in captured["stage4"]
    assert "官方口径" in captured["stage1"]

    meta = json.loads((out_dir / "audit_meta.json").read_text(encoding="utf-8"))
    assert meta["ground_truth"].endswith("05_ground_truth.md")
    assert meta["baseline"].endswith("prev_report.md")
    assert meta["stages"]["stage1"]["citation_ok"] is True
    assert meta["stages"]["stage4"]["citation_ok"] is True


def test_missing_ground_truth_or_baseline_returns_2(tmp_path: Path) -> None:
    pack_dir = _create_synthetic_pack(tmp_path / "pack", school_count=2)
    assert R.main(["--pack-dir", str(pack_dir), "--ground-truth", str(tmp_path / "nope.md"), "--dry-run"]) == 2
    assert R.main(["--pack-dir", str(pack_dir), "--baseline", str(tmp_path / "nope_base.md"), "--dry-run"]) == 2

    empty_file = tmp_path / "empty.md"
    empty_file.write_text("   \n", encoding="utf-8")
    assert R.main(["--pack-dir", str(pack_dir), "--ground-truth", str(empty_file), "--dry-run"]) == 2
    assert R.main(["--pack-dir", str(pack_dir), "--baseline", str(empty_file), "--dry-run"]) == 2


def test_explicit_ground_truth_overrides_pack_ground_truth_ids(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pack_dir = _create_synthetic_pack(tmp_path / "pack", school_count=2)
    (pack_dir / "05_ground_truth.md").write_text("- [OLDGT-001] 过期官方文件。", encoding="utf-8")
    ext_gt = tmp_path / "official.md"
    ext_gt.write_text("- [NEWGT-001] 最新官方文件。", encoding="utf-8")

    monkeypatch.setattr(R, "_stream_complete", lambda *a, **kw: ("ok", "group/hydrogen", [], ""))
    # dry-run 验证 valid_ids 不包含被覆盖的 OLDGT-001，仅含 pack 基础 7 个 + NEWGT-001 = 8
    rc = R.main(["--pack-dir", str(pack_dir), "--ground-truth", str(ext_gt), "--dry-run"])
    assert rc == 0
    stdout = capsys.readouterr().out
    base_count = len(R.extract_pack_ids(pack_dir, include_ground_truth=False))
    assert f"valid_ids : {base_count + 1}" in stdout


def test_extract_pack_ids_ignores_digests_and_older_briefs(tmp_path: Path) -> None:
    pack_dir = tmp_path / "pack"
    pack_dir.mkdir(parents=True)
    (pack_dir / "01_overview_and_briefs.md").write_text(
        "# 周期性深度复盘数据包 · 总览与简报\n\n"
        "## 语料统计\n\n- 覆盖场次：3 场\n\n"
        "## 近期 AI 复盘简报（近 30 天最新 2 期）\n\n"
        "### 简报：2026-12-18.md\n\n"
        "## 一句话总览\n\n- 最新简报保留编号 [NEWB-001]。\n\n"
        "### 简报：2026-12-15.md\n\n"
        "> （历史简报：已剥离旧期 [ID]）\n\n"
        "- 遗留旧简报编号 [OLDB-999]。\n\n"
        "## 可行动招生动作与时间节点日历（最新 1 条）\n\n"
        "- [CAL-001] (2026-12-18｜老胡侃升学｜华附｜招生动作) 开放投递。\n",
        encoding="utf-8",
    )
    (pack_dir / "02_schools_pack.md").write_text(
        "## 华附（1 场 / 1 条）\n\n- [HF-001] (2026-12-18｜老胡侃升学｜定位) 本部公办。\n",
        encoding="utf-8",
    )
    (pack_dir / "03_topics_pack.md").write_text(
        "## 密考与点招\n\n- [MK-001] (2026-12-18｜老胡侃升学｜政策规则) 密考节奏前移。\n",
        encoding="utf-8",
    )
    (pack_dir / "04_recent_digests.md").write_text(
        "# 近 30 天单场 AI 要点合集\n\n## 2026-12-18 老胡侃升学\n\n- 混入旧编号 [DIG-999] 不应被采信。\n",
        encoding="utf-8",
    )

    ids = R.extract_pack_ids(pack_dir)
    assert ids == {"NEWB-001", "CAL-001", "HF-001", "MK-001"}
    assert "OLDB-999" not in ids
    assert "DIG-999" not in ids


def test_baseline_strips_citation_ids_before_stage4(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack_dir = _create_synthetic_pack(tmp_path / "pack", school_count=2)
    baseline_file = tmp_path / "baseline.md"
    baseline_file.write_text(
        "# 上期总报告\n\n- 上期核心判断：华附学费传闻待核实 [OLD-999] [STALE-123]。\n",
        encoding="utf-8",
    )

    captured: dict[str, str] = {}

    def _fake_stream(prompt: str, cfg, *, label: str, max_tokens: int = 24000):
        captured[label] = prompt
        return f"## {label}\n\n- 结论 [HF-001]。", "group/hydrogen", [], ""

    monkeypatch.setattr(R, "_stream_complete", _fake_stream)

    out_dir = tmp_path / "out"
    rc = R.main(
        [
            "--pack-dir",
            str(pack_dir),
            "--out",
            str(out_dir),
            "--baseline",
            str(baseline_file),
            "--gap-seconds",
            "0",
        ]
    )
    assert rc == 0
    s4_prompt = captured["stage4"]
    assert "上期核心判断：华附学费传闻待核实。" in s4_prompt
    assert "[OLD-999]" not in s4_prompt
    assert "[STALE-123]" not in s4_prompt


def test_stage2_per_batch_citation_ownership_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack_dir = _create_synthetic_pack(tmp_path / "pack", school_count=4)
    out_dir = tmp_path / "out_ownership"

    def _fake_stream(prompt: str, cfg, *, label: str, max_tokens: int = 24000):
        if label == "stage2_batch1":
            return "| 学校 | 定位梯队 |\n|---|---|\n| 学校01 | 一梯 [SCH01-001] |", "group/hydrogen", [], ""
        if label == "stage2_batch2":
            # 跨批串用第 1 批的 [SCH01-001]（全局合法但不属于第 2 批输入！）
            return "| 学校 | 定位梯队 |\n|---|---|\n| 学校03 | 串批引用 [SCH01-001] 与本批 [SCH03-001] |", "group/hydrogen", [], ""
        return f"## {label}\n\n- 结论 [HF-001]。", "group/hydrogen", [], ""

    monkeypatch.setattr(R, "_stream_complete", _fake_stream)

    rc = R.main(
        [
            "--pack-dir",
            str(pack_dir),
            "--out",
            str(out_dir),
            "--schools-per-batch",
            "2",
            "--gap-seconds",
            "0",
        ]
    )
    assert rc == 0
    meta = json.loads((out_dir / "audit_meta.json").read_text(encoding="utf-8"))
    s2_meta = meta["stages"]["stage2"]
    assert s2_meta["citation_ok"] is True
    assert s2_meta["batch_ownership_warnings"] == [
        {"batch": 2, "cross_batch_ids": ["SCH01-001"]}
    ]

    s2_text = (out_dir / R.STAGE_OUTPUT_FILES["stage2"]).read_text(encoding="utf-8")
    assert "跨批次引用归属警示" in s2_text
    assert "[SCH01-001]" in s2_text

    # 删除合并总文件但保留批次缓存，验证断点续跑也能保留 batch_ownership_warnings
    (out_dir / R.STAGE_OUTPUT_FILES["stage2"]).unlink()
    rc_resume = R.main(
        [
            "--pack-dir",
            str(pack_dir),
            "--out",
            str(out_dir),
            "--schools-per-batch",
            "2",
            "--gap-seconds",
            "0",
        ]
    )
    assert rc_resume == 0
    meta_resumed = json.loads((out_dir / "audit_meta.json").read_text(encoding="utf-8"))
    assert meta_resumed["stages"]["stage2"]["batch_ownership_warnings"] == [
        {"batch": 2, "cross_batch_ids": ["SCH01-001"]}
    ]


def test_synthesis_effort_default_medium_and_ground_truth_flags(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    args = R.parse_args([])
    assert args.synthesis_effort == "medium"

    pack_dir = _create_synthetic_pack(tmp_path / "pack", school_count=2)
    captured_prompts: dict[str, str] = {}

    def _fake_stream(prompt: str, cfg, *, label: str, max_tokens: int = 24000):
        captured_prompts[label] = prompt
        return f"## {label}\n\n- 结论 [HF-001]。", "group/hydrogen", [], ""

    monkeypatch.setattr(R, "_stream_complete", _fake_stream)

    # 1. 未传 --ground-truth 且包内无 05_ground_truth.md -> 自动探测 config/ground_truth_gz.md，且排除 XX-000
    out_auto = tmp_path / "out_auto"
    rc_auto = R.main(["--pack-dir", str(pack_dir), "--out", str(out_auto), "--gap-seconds", "0"])
    assert rc_auto == 0
    meta_auto = json.loads((out_auto / "audit_meta.json").read_text(encoding="utf-8"))
    assert meta_auto["ground_truth"].endswith("ground_truth_gz.md")
    assert meta_auto["valid_ids_count"] == 7
    assert "外部官方权威事实锚点" in captured_prompts["stage1"]

    # 2. 传入 --no-ground-truth -> 禁用自动探测与包内 05_ground_truth.md
    (pack_dir / "05_ground_truth.md").write_text("- [GT-001] 测试锚点。", encoding="utf-8")
    captured_prompts.clear()
    out_nogt = tmp_path / "out_nogt"
    rc_nogt = R.main(
        ["--pack-dir", str(pack_dir), "--out", str(out_nogt), "--no-ground-truth", "--gap-seconds", "0"]
    )
    assert rc_nogt == 0
    meta_nogt = json.loads((out_nogt / "audit_meta.json").read_text(encoding="utf-8"))
    assert meta_nogt["ground_truth"] == ""
    assert meta_nogt["valid_ids_count"] == 7
    assert "外部官方权威事实锚点" not in captured_prompts["stage1"]


def test_prompts_contain_v3_rules() -> None:
    assert "校方宣讲口播" in R._SHARED_STYLE_RULES
    assert "严禁等同于 `官方口径`" in R._SHARED_STYLE_RULES

    s1 = R.build_stage1_prompt("overview", "topics")
    assert "日期锚定要求" in s1
    assert "据12-08播报推算约12月下旬" in s1
    assert "公私隔离红线" in s1

    s4 = R.build_stage4_prompt("s1", "s2", "s3")
    assert "Stage 3 ↔ Stage 1/2 强制反向交叉校验" in s4
    assert "严禁抹平 Stage 2 办学性质或收费冲突" in s4
    assert "核心数字 `[ID]` 零脱落" in s4
    assert "行动路线图公私隔离与日期锚定" in s4


def test_pack_fingerprint_invalidation_on_pack_change_and_missing_meta(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pack_dir = _create_synthetic_pack(tmp_path / "pack", school_count=2)
    out_dir = tmp_path / "out_fp"
    calls: list[str] = []

    def _fake_stream(prompt: str, cfg, *, label: str, max_tokens: int = 24000):
        calls.append(label)
        if label == "stage3":
            return "## 频道画像\n\n- 2026-12-18 老胡侃升学稳定输出。", "group/hydrogen", [], ""
        return f"## {label}\n\n- 结论 [HF-001]。", "group/hydrogen", [], ""

    monkeypatch.setattr(R, "_stream_complete", _fake_stream)

    # 1. 首次运行写入各阶段产出与 audit_meta.json（含 input_fingerprint）
    assert R.main(["--pack-dir", str(pack_dir), "--out", str(out_dir), "--gap-seconds", "0"]) == 0
    assert len(calls) == 4
    meta1 = json.loads((out_dir / "audit_meta.json").read_text(encoding="utf-8"))
    fp1 = meta1["input_fingerprint"]
    assert len(fp1) == 64
    assert "02_schools_pack.md" in meta1["pack_files_sha256"]

    # 2. 相同输入 + 匹配 audit_meta.json -> 命中缓存（0 LLM 调用）
    calls.clear()
    assert R.main(["--pack-dir", str(pack_dir), "--out", str(out_dir), "--gap-seconds", "0"]) == 0
    assert calls == []

    # 3. 修改 02_schools_pack.md（同 out_dir，不传 --force）-> 自动失效陈旧缓存并全量重跑
    schools_file = pack_dir / "02_schools_pack.md"
    schools_file.write_text(
        schools_file.read_text(encoding="utf-8") + "\n- [SCH01-003] (2026-12-18｜老胡侃升学｜费用) 新增条目。\n",
        encoding="utf-8",
    )
    calls.clear()
    capsys.readouterr()
    assert R.main(["--pack-dir", str(pack_dir), "--out", str(out_dir), "--gap-seconds", "0"]) == 0
    out_log = capsys.readouterr().out
    assert "Input pack or config fingerprint changed; invalidating stale cache and re-running." in out_log
    assert calls == ["stage1", "stage2_batch1", "stage3", "stage4"]
    meta2 = json.loads((out_dir / "audit_meta.json").read_text(encoding="utf-8"))
    assert meta2["input_fingerprint"] != fp1
    for key in ("stage1", "stage2", "stage3", "stage4"):
        assert meta2["stages"][key]["cached"] is False

    # 4. 删除 audit_meta.json 但保留阶段产物 -> 也必须触发缓存失效并重跑
    (out_dir / "audit_meta.json").unlink()
    calls.clear()
    assert R.main(["--pack-dir", str(pack_dir), "--out", str(out_dir), "--gap-seconds", "0"]) == 0
    assert calls == ["stage1", "stage2_batch1", "stage3", "stage4"]


def test_stage3_date_grounding_gate_valid_hallucinated_and_zero_dates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pack_dir = _create_synthetic_pack(tmp_path / "pack", school_count=2)

    # 1. 合法日期引用 -> DATE-OK(1)，citation_ok=True，无警示尾注
    out_ok = tmp_path / "out_ok"

    def _stream_valid(prompt: str, cfg, *, label: str, max_tokens: int = 24000):
        if label == "stage3":
            return "## 频道画像\n\n- 2026-12-18 老胡侃升学判断客观。", "group/hydrogen", [], ""
        return f"## {label}\n\n- [HF-001]", "group/hydrogen", [], ""

    monkeypatch.setattr(R, "_stream_complete", _stream_valid)
    capsys.readouterr()
    assert R.main(["--pack-dir", str(pack_dir), "--out", str(out_ok), "--gap-seconds", "0"]) == 0
    stdout_ok = capsys.readouterr().out
    assert "DATE-OK(1)" in stdout_ok
    meta_ok = json.loads((out_ok / "audit_meta.json").read_text(encoding="utf-8"))
    s3_ok = meta_ok["stages"]["stage3"]
    assert s3_ok["gate_type"] == "date_check"
    assert s3_ok["cited_dates_count"] == 1
    assert s3_ok["invalid_dates"] == []
    assert s3_ok["date_check_ok"] is True
    assert s3_ok["citation_ok"] is True
    assert "场次日期溯源校验警示" not in (out_ok / R.STAGE_OUTPUT_FILES["stage3"]).read_text(encoding="utf-8")

    # 2. 幻觉日期 2026-11-01 -> DATE-WARN(1)，附加警示尾注，且缓存重加载不重复叠加尾注
    out_bad = tmp_path / "out_bad"

    def _stream_bad_date(prompt: str, cfg, *, label: str, max_tokens: int = 24000):
        if label == "stage3":
            return "## 频道画像\n\n- 2026-12-18 与幻觉日期 2026-11-01 对比。", "group/hydrogen", [], ""
        return f"## {label}\n\n- [HF-001]", "group/hydrogen", [], ""

    monkeypatch.setattr(R, "_stream_complete", _stream_bad_date)
    capsys.readouterr()
    assert R.main(["--pack-dir", str(pack_dir), "--out", str(out_bad), "--gap-seconds", "0"]) == 0
    stdout_bad = capsys.readouterr().out
    assert "DATE-WARN(1)" in stdout_bad
    meta_bad = json.loads((out_bad / "audit_meta.json").read_text(encoding="utf-8"))
    s3_bad = meta_bad["stages"]["stage3"]
    assert s3_bad["gate_type"] == "date_check"
    assert s3_bad["cited_dates_count"] == 2
    assert s3_bad["invalid_dates"] == ["2026-11-01"]
    assert s3_bad["date_check_ok"] is False
    assert s3_bad["citation_ok"] is False
    s3_bad_text = (out_bad / R.STAGE_OUTPUT_FILES["stage3"]).read_text(encoding="utf-8")
    assert "### ⚠ 场次日期溯源校验警示" in s3_bad_text
    assert "2026-11-01" in s3_bad_text

    # 缓存重加载仍维持 DATE-WARN(1) 且不重复追加警示块
    assert R.main(["--pack-dir", str(pack_dir), "--out", str(out_bad), "--gap-seconds", "0"]) == 0
    s3_bad_reloaded = (out_bad / R.STAGE_OUTPUT_FILES["stage3"]).read_text(encoding="utf-8")
    assert s3_bad_reloaded.count("场次日期溯源校验警示") == 1

    # 3. 零日期引用 -> DATE-WARN(0)，附加警示尾注，不输出误导性 PASS
    out_zero = tmp_path / "out_zero"

    def _stream_zero_date(prompt: str, cfg, *, label: str, max_tokens: int = 24000):
        if label == "stage3":
            return "## 频道画像\n\n- 老胡侃升学总体风格偏稳健。", "group/hydrogen", [], ""
        return f"## {label}\n\n- [HF-001]", "group/hydrogen", [], ""

    monkeypatch.setattr(R, "_stream_complete", _stream_zero_date)
    capsys.readouterr()
    assert R.main(["--pack-dir", str(pack_dir), "--out", str(out_zero), "--gap-seconds", "0"]) == 0
    stdout_zero = capsys.readouterr().out
    assert "DATE-WARN(0)" in stdout_zero
    meta_zero = json.loads((out_zero / "audit_meta.json").read_text(encoding="utf-8"))
    s3_zero = meta_zero["stages"]["stage3"]
    assert s3_zero["gate_type"] == "date_check"
    assert s3_zero["cited_dates_count"] == 0
    assert s3_zero["invalid_dates"] == []
    assert s3_zero["date_check_ok"] is False
    assert s3_zero["citation_ok"] is False
    assert "### ⚠ 场次日期溯源校验警示" in (out_zero / R.STAGE_OUTPUT_FILES["stage3"]).read_text(encoding="utf-8")
