"""末句判据必须落到 `truncated`（2026-12-06 真实数据复盘）。

守的是两个方向都错过的缺陷：

1. **末句是道别，truncated 却还是 True** —— 40 个真实任务里有 9 场
   （12-02 / 12-03 / 12-04）日志写了「属正常收工」，任务字段没改，
   网页详情一直挂「录音可能不完整」。
2. **静音判停切断在正文中间，truncated 却是 False** ——
   `20261204_190756_244f0f` 被 46 秒静音判停，末句是「…需要再去冲」，
   28 分钟后同一场直播才重新开录；旧逻辑对 `silence_timeout` 直接 return。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from wxlive.nas_runner import NasJobRunner


def _runner_and_job(tmp_path: Path, **job_fields) -> tuple[NasJobRunner, str]:
    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: None)
    job_id = "20261204_190756_244f0f"
    runner._jobs[job_id] = {
        "id": job_id,
        "title": "测试场",
        "status": "completed",
        "created_at": time.time(),
        "logs": [],
        **job_fields,
    }
    return runner, job_id


def _seg(text: str) -> list[dict]:
    return [{"start": 0.0, "end": 1.0, "text": text}]


def test_farewell_clears_stale_truncated_flag(tmp_path: Path):
    """404 断流但末句是道别 → truncated 必须归 False。"""
    runner, job_id = _runner_and_job(
        tmp_path, stop_reason="stream_ended_404", truncated=True)
    try:
        verdict = runner._recheck_stream_end(job_id, _seg("好，我们明天见，拜拜。"))
        got = runner._jobs[job_id]
        assert verdict == "farewell"
        assert got["end_verdict"] == "farewell"
        assert got["truncated"] is False
        # 必须落盘，不能只在内存里改
        saved = json.loads((tmp_path / "jobs.json").read_text(encoding="utf-8"))
        assert saved[job_id]["truncated"] is False
        assert "属正常收工" in (got["logs"] or [""])[-1]
    finally:
        runner.shutdown()


def test_silence_timeout_mid_sentence_marks_truncated(tmp_path: Path):
    """静音判停但末句不像道别 → 要标可能不完整，并说清原因。"""
    runner, job_id = _runner_and_job(
        tmp_path, stop_reason="silence_timeout", truncated=False)
    try:
        verdict = runner._recheck_stream_end(
            job_id, _seg("我们就看看校外的这些杯杯碗碗赛赛，还有哪一些需要再去冲。"))
        got = runner._jobs[job_id]
        assert verdict == "truncated"
        assert got["truncated"] is True
        last_log = (got["logs"] or [""])[-1]
        assert "静音判停" in last_log
        assert "可能没录到" in last_log
    finally:
        runner.shutdown()


def test_silence_timeout_with_farewell_stays_complete(tmp_path: Path):
    """静音判停 + 末句道别 → 正常收工，不要误标。"""
    runner, job_id = _runner_and_job(
        tmp_path, stop_reason="silence_timeout", truncated=False)
    try:
        runner._recheck_stream_end(job_id, _seg("今天就讲到这里，大家再见。"))
        got = runner._jobs[job_id]
        assert got["end_verdict"] == "farewell"
        assert got["truncated"] is False
    finally:
        runner.shutdown()


def test_stream_ended_does_not_create_new_truncation_noise(tmp_path: Path):
    """ffmpeg 正常退出时末句没道别很常见，不能据此判截断。"""
    runner, job_id = _runner_and_job(
        tmp_path, stop_reason="stream_ended", truncated=False)
    try:
        runner._recheck_stream_end(job_id, _seg("那我们先看一下天河区的情况。"))
        got = runner._jobs[job_id]
        assert got["end_verdict"] == "truncated"
        assert got["truncated"] is False
    finally:
        runner.shutdown()


def test_user_stop_is_not_judged(tmp_path: Path):
    """用户主动停止：记 user_stopped 并落盘，不改 truncated、不打扰人。"""
    runner, job_id = _runner_and_job(
        tmp_path, stop_reason="user_stop", truncated=False)
    try:
        verdict = runner._recheck_stream_end(job_id, _seg("那先这样，回头再说。"))
        got = runner._jobs[job_id]
        assert verdict == "user_stopped"
        assert got["end_verdict"] == "user_stopped"
        assert got["truncated"] is False
        assert "主播可能还在播" not in "".join(got["logs"])
        saved = json.loads((tmp_path / "jobs.json").read_text(encoding="utf-8"))
        assert saved[job_id]["end_verdict"] == "user_stopped"
    finally:
        runner.shutdown()


def _segs(*texts: str) -> list[dict]:
    return [{"start": float(i), "end": float(i) + 1, "text": t}
            for i, t in enumerate(texts)]


def test_farewell_marker_covers_live_end_phrases():
    """「直播到这里 / 早点休息」也是下播道别。

    真实末句（`20261130_200205_065a80`）：
    「好呗，那我们今天就直播到这里啊，各位早点休息哈。」
    旧词表只有「就到这里」，匹配不到 → 正常收工被判成截断。
    """
    from wxlive.nas_runner import classify_stream_end

    assert classify_stream_end("好呗，那我们今天就直播到这里啊，各位早点休息哈。") == "farewell"
    assert classify_stream_end("今天就到这里，大家晚安。") == "farewell"


def test_asr_fragment_at_tail_falls_back_one_sentence():
    """末句是 `The.` 这类碎片时，往回看一句。

    真实样本 `20261203_190343_fe79a0`：倒数第二句「拜拜。」，最后一句「The.」。
    """
    from wxlive.nas_runner import classify_segments_end, verdict_tail_text

    segs = _segs("那今天先讲这么多。", "拜拜。", "The.")
    assert verdict_tail_text(segs) == "拜拜。"
    assert classify_segments_end(segs) == "farewell"


def test_meaningful_last_sentence_is_not_overridden_by_earlier_farewell():
    """末句是实义内容时不能因为前一句有「再见」就判正常收工。"""
    from wxlive.nas_runner import classify_segments_end

    segs = _segs("好，那我们下次再见。", "还有一个家长问天河区的情况。")
    assert classify_segments_end(segs) == "truncated"


def test_punctuation_only_tail_falls_back():
    from wxlive.nas_runner import classify_segments_end

    assert classify_segments_end(_segs("各位家长拜拜。", "。")) == "farewell"


def test_multiple_asr_fragments_at_tail_all_skipped():
    """尾部连续多个碎片（如 `The.` + `。`）应全部跳过，落回前一句道别。"""
    from wxlive.nas_runner import classify_segments_end, verdict_tail_text

    segs = _segs("各位家长拜拜。", "The.", "。")
    assert verdict_tail_text(segs) == "各位家长拜拜。"
    assert classify_segments_end(segs) == "farewell"


def test_empty_segments_keeps_unknown_and_flag_untouched(tmp_path: Path):
    """没有逐字稿时判不了，不能臆断成正常或截断。"""
    runner, job_id = _runner_and_job(
        tmp_path, stop_reason="stream_ended_404", truncated=True)
    try:
        verdict = runner._recheck_stream_end(job_id, [])
        got = runner._jobs[job_id]
        assert verdict == "unknown"
        assert got["end_verdict"] == "unknown"
        assert got["truncated"] is True
    finally:
        runner.shutdown()
