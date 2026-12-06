"""历史任务元数据修复（`wxlive/jobmeta.py`）。

对应的真实缺陷（2026-12-06 复查 40 个 NAS 任务）：

- 9 场末句道别，`truncated` 仍为 True → 网页一直挂「录音可能不完整」。
- 1 场纠错有失败批，`llm_status` 仍是 ok。
"""

from __future__ import annotations

import json
from pathlib import Path

from wxlive.jobmeta import apply_repairs, plan_repairs


def _job(**kw):
    base = {
        "id": "J1",
        "status": "completed",
        "created_at": 1.0,
        "stop_reason": "stream_ended_404",
        "truncated": True,
        "llm_status": "ok",
        "json_path": "",
    }
    base.update(kw)
    return base


def _doc(last_text: str, fix: dict | None = None) -> dict:
    return {
        "segments": [{"start": 0.0, "end": 1.0, "text": last_text}],
        "meta": {"text": {"fix": fix or {}}},
    }


def _fields(repairs, job_id="J1"):
    return {r.field: r.new for r in repairs if r.job_id == job_id}


def test_farewell_clears_truncated():
    doc = _doc("好，我们明天见，拜拜。")
    jobs = {"J1": _job()}
    repairs = plan_repairs(jobs, transcript_loader=lambda p: doc)
    got = _fields(repairs)
    assert got["end_verdict"] == "farewell"
    assert got["truncated"] is False


def test_silence_timeout_mid_sentence_sets_truncated():
    doc = _doc("还有哪一些需要再去冲。")
    jobs = {"J1": _job(stop_reason="silence_timeout", truncated=False)}
    repairs = plan_repairs(jobs, transcript_loader=lambda p: doc)
    got = _fields(repairs)
    assert got["end_verdict"] == "truncated"
    assert got["truncated"] is True


def test_stream_ended_does_not_raise_truncated():
    doc = _doc("那我们先看一下天河区的情况。")
    jobs = {"J1": _job(stop_reason="stream_ended", truncated=False)}
    repairs = plan_repairs(jobs, transcript_loader=lambda p: doc)
    got = _fields(repairs)
    assert got["end_verdict"] == "truncated"
    assert "truncated" not in got


def test_user_stop_normalised_without_touching_truncated():
    jobs = {"J1": _job(stop_reason="user_stop", truncated=True)}
    repairs = plan_repairs(jobs, transcript_loader=lambda p: None)
    got = _fields(repairs)
    assert got["end_verdict"] == "user_stopped"
    assert "truncated" not in got


def test_missing_transcript_is_unknown_not_farewell():
    jobs = {"J1": _job(stop_reason="stream_ended_404", truncated=True)}
    repairs = plan_repairs(jobs, transcript_loader=lambda p: None)
    got = _fields(repairs)
    assert got["end_verdict"] == "unknown"
    # 判不了就不许改截断标记
    assert "truncated" not in got


def test_llm_status_ok_with_failed_batch_becomes_partial():
    doc = _doc("拜拜。", fix={"failed_batches": [3], "batches": 29})
    jobs = {"J1": _job(llm_status="ok")}
    repairs = plan_repairs(jobs, transcript_loader=lambda p: doc)
    got = _fields(repairs)
    assert got["llm_status"] == "partial: 纠错 1/29 批失败，对应句子保留 ASR 原文"


def test_llm_status_partial_already_is_left_alone():
    doc = _doc("拜拜。", fix={"failed_batches": [3], "batches": 29})
    jobs = {"J1": _job(llm_status="partial: 纠错 1/29 批失败，对应句子保留 ASR 原文")}
    repairs = plan_repairs(jobs, transcript_loader=lambda p: doc)
    assert "llm_status" not in _fields(repairs)


def test_apply_is_idempotent():
    doc = _doc("好，明天见，拜拜。")
    jobs = {"J1": _job()}
    repairs = plan_repairs(jobs, transcript_loader=lambda p: doc)
    assert apply_repairs(jobs, repairs) == 2  # end_verdict + truncated
    # 再跑一次不应产生新的改动
    assert plan_repairs(jobs, transcript_loader=lambda p: doc) == []
    assert apply_repairs(jobs, repairs) == 0


def test_loader_reads_real_file(tmp_path: Path):
    """默认 loader 要能读真实 JSON，坏文件不能抛异常。"""
    good = tmp_path / "t.json"
    good.write_text(json.dumps(_doc("拜拜啦。"), ensure_ascii=False), encoding="utf-8")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    jobs = {
        "J1": _job(json_path=str(good)),
        "J2": _job(json_path=str(bad)),
        "J3": _job(json_path=str(tmp_path / "nope.json")),
    }
    repairs = plan_repairs(jobs)
    assert _fields(repairs, "J1")["end_verdict"] == "farewell"
    assert _fields(repairs, "J2")["end_verdict"] == "unknown"
    assert _fields(repairs, "J3")["end_verdict"] == "unknown"


def test_stale_truncated_verdict_recomputed_when_doc_present():
    """旧版判据已写过 end_verdict='truncated' 时，有逐字稿仍应按新判据重算。"""
    doc = {
        "segments": [
            {"start": 0.0, "end": 1.0, "text": "那我们今天就直播到这里，拜拜。"},
            {"start": 1.0, "end": 1.5, "text": "The."},
        ],
        "meta": {"text": {"fix": {}}},
    }
    jobs = {"J1": _job(stop_reason="stream_ended_404", end_verdict="truncated", truncated=True)}
    repairs = plan_repairs(jobs, transcript_loader=lambda p: doc)
    got = _fields(repairs)
    assert got["end_verdict"] == "farewell"
    assert got["truncated"] is False


def test_missing_doc_preserves_existing_end_verdict():
    """逐字稿不存在时，不应把已有的 end_verdict 覆盖成 unknown。"""
    jobs = {"J1": _job(stop_reason="stream_ended_404", end_verdict="farewell", truncated=False)}
    repairs = plan_repairs(jobs, transcript_loader=lambda p: None)
    assert repairs == []
