"""`scripts/audit_nas_job.py` 的判定逻辑测试。

## 为什么测这个脚本

它是「直播录完到底行不行」的唯一自动化判据。判据本身写错，比没有判据更危险 ——
会给出一个看起来严谨的错结论。

本轮实测就踩到两个「照字面判会判错」的字段：

1. **`truncated` 不能一刀切看 True/False。**
   代码里 `COMPLETE_STOP_REASONS = {"user_stop", "silence_timeout", "stream_ended"}`，
   其余原因（如 `stream_ended_404`）**刻意**判为截断：没看到静音就 404，
   多半是签名地址先失效、录音可能不完整。这是设计行为。
   所以判据是「停止原因是否属于正常收工」，不是 `truncated` 的字面值。

2. **`meta.quality` 可能整个不存在。**
   老镜像产出的 json 里没有这一段（quality 是后加的）。
   不能当成"检查通过"，也不能当成"检查失败"，必须报「未取到数据」。

这两条都属于「静默偏差」：字段存在与否不影响脚本跑完，但结论会反。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import audit_nas_job as A  # noqa: E402


# ---------------- 桩 ----------------

def _job(**kw):
    base = {
        "id": "J1", "status": "completed", "title": "t",
        "audio_seconds": 3600.0, "audio_bytes": 110 * 1048576,
        "md_path": "/x/a.md", "json_path": "/x/a.json",
        "sentence_count": 500, "truncated": False,
        "llm_status": "ok", "error": "",
        "stop_reason": "silence_timeout", "stop_reason_text": "",
        "done_seconds": 3600.0,
    }
    base.update(kw)
    return base


@pytest.fixture
def run(monkeypatch, capsys):
    """跑一次 main()，返回 (退出码, stdout)。"""
    def _run(job, meta=None, md="", recompute=None):
        monkeypatch.setattr(A, "fetch_job", lambda op, base, jid: job)
        monkeypatch.setattr(A, "fetch_artifact_meta", lambda op, base, jid: meta or {})
        # 默认 md 取不到：只有显式测「旧 schema 重算」的用例才给 md。
        monkeypatch.setattr(A, "fetch_artifact_md", lambda op, base, jid: md)
        if recompute is not None:
            monkeypatch.setattr(A, "_recompute_digest", recompute)
        code = A.main(["--job", "J1", "--base", "http://127.0.0.1:1"])
        return code, capsys.readouterr().out
    return _run


# ---------------- 用例 ----------------

def test_normal_stop_passes_structure(run):
    """正常收工 + 产物齐全 → 结构层通过。"""
    code, out = run(_job())
    assert code == 0
    assert "结构层: 通过" in out


def test_stream_ended_404_counts_as_abnormal_stop(run):
    """`stream_ended_404` 是刻意的截断判定，不能被当成正常收工。

    这是本轮实测踩到的：历史任务 truncated=True 看起来像 bug，
    实际是代码有意为之（地址先失效 → 录音可能不完整）。
    """
    code, out = run(_job(truncated=True, stop_reason="stream_ended_404"))
    assert code == 1
    assert "结构层: 未通过" in out
    assert "❌ [truncated]" in out
    assert "未取到末句判据" in out


# ---------- 404 + 末句判据（2026-12-03 追加）----------
#
# `stop_reason` 只说明怎么停的，`end_verdict` 才是「主播讲完没有」。
# 12-03 两场 404 的末句是下播道别（`farewell`），审计却继续按 404 判截断
# → 正常收工被误判。判据改为 `stop_reason in NORMAL_STOPS or farewell`。
# 注意：不改 NORMAL_STOPS，truncated / unknown / 缺失仍按严格判。

def test_stream_ended_404_with_farewell_is_normal_stop(run):
    """404 + 末句道别 → 正常收工（绿），并且打印实际 end_verdict。"""
    code, out = run(_job(truncated=True, stop_reason="stream_ended_404",
                         end_verdict="farewell"))
    assert code == 0
    assert "结构层: 通过" in out
    assert "end_verdict='farewell'" in out
    assert "末句是下播道别" in out


def test_stream_ended_404_with_truncated_verdict_fails(run):
    """末句判据为 truncated → 仍判可能截断，不能打绿。"""
    code, out = run(_job(truncated=True, stop_reason="stream_ended_404",
                         end_verdict="truncated"))
    assert code == 1
    assert "结构层: 未通过" in out
    assert "end_verdict='truncated'" in out
    assert "末句不完整" in out


def test_stream_ended_404_with_unknown_verdict_fails(run):
    """end_verdict='unknown' 是「判不了」，不能当绿灯。"""
    code, out = run(_job(truncated=True, stop_reason="stream_ended_404",
                         end_verdict="unknown"))
    assert code == 1
    assert "结构层: 未通过" in out
    assert "end_verdict='unknown'" in out
    assert "末句无法判定" in out


def test_stream_ended_404_with_missing_verdict_fails(run):
    """老产物没有 end_verdict → 维持严格判法，不能凭 404 打绿。"""
    code, out = run(_job(truncated=True, stop_reason="stream_ended_404"))
    assert code == 1
    assert "结构层: 未通过" in out
    assert "end_verdict=''" in out
    assert "未取到末句判据" in out


def test_farewell_does_not_relax_user_stop_path(run):
    """farewell 是新增的「或」分支，不能反过来破坏白名单路径。"""
    code, out = run(_job(stop_reason="silence_timeout", end_verdict="farewell"))
    assert code == 0
    assert "结构层: 通过" in out


def test_missing_quality_is_unknown_not_pass(run):
    """没有 quality 字段时必须报「未取到数据」，不能报通过。

    老镜像产物就是这种情况。把它当通过 = 用结构层绿灯推断内容层。
    """
    code, out = run(_job(), meta={"transcript_complete": True})
    assert "内容层: 未取到数据" in out
    assert "内容层: 通过" not in out
    assert "没有 quality 字段" in out


def test_quality_ok_passes_content(run):
    """quality.ok=True 且残留为 0 → 内容层通过。"""
    meta = {
        "quality": {"ok": True, "trad_residual": 0, "hallucination_residual": 0},
        "transcript_complete": True,
        "tail_gap_seconds": 0.9,
    }
    code, out = run(_job(), meta=meta)
    assert "内容层: 通过" in out
    assert code == 0


def test_residual_traditional_fails_content(run):
    """残留繁体字 > 0 必须判不通过（这是真实踩过的缺陷）。"""
    meta = {
        "quality": {"ok": False, "trad_residual": 574, "hallucination_residual": 0},
        "transcript_complete": True,
    }
    code, out = run(_job(), meta=meta)
    assert "内容层: 未通过" in out


def test_residual_hallucination_fails_content(run):
    """幻觉残留 > 0 必须判不通过。"""
    meta = {
        "quality": {"ok": False, "trad_residual": 0, "hallucination_residual": 2},
        "transcript_complete": True,
    }
    code, out = run(_job(), meta=meta)
    assert "内容层: 未通过" in out


def test_tail_gap_uses_meta_value_when_present(run):
    """有 meta.tail_gap_seconds 时优先用它，而不是自己算 done_seconds。"""
    meta = {"transcript_complete": True, "tail_gap_seconds": 999.0}
    code, out = run(_job(stop_reason="stream_ended", done_seconds=3600.0), meta=meta)
    assert "tail_gap_seconds=999.0s" in out
    assert "❌ [tail_gap]" in out


def test_silence_cut_mid_sentence_fails_structure(run):
    """静音判停 + 末句没道别 = 我们自己切断了正文，结构层不能打绿。

    真实样本 `20261204_190756_244f0f`：46 秒静音判停，末句「…需要再去冲」，
    28 分钟后同场直播才续录。旧判据把 `silence_timeout` 一律当正常收工。
    """
    code, out = run(_job(stop_reason="silence_timeout", truncated=True,
                         end_verdict="truncated"))
    assert code == 1
    assert "结构层: 未通过" in out
    assert "末句不完整" in out


def test_silence_timeout_tail_silence_is_not_a_content_defect(run):
    """静音判停的尾静音是规则切出来的，不能按 30s 阈值判内容缺陷。"""
    meta = {
        "quality": {"ok": True, "trad_residual": 0, "hallucination_residual": 0},
        "transcript_complete": True,
        "tail_gap_seconds": 50.5,
    }
    code, out = run(_job(stop_reason="silence_timeout", end_verdict="farewell"),
                    meta=meta)
    assert "✅ [tail_gap]" in out
    assert "静音判停" in out
    assert "内容层: 通过" in out


def test_tail_gap_failure_now_enters_content_summary(run):
    """tail_gap 的 ❌ 必须进结论 —— 旧代码打了 ❌ 结论仍写「通过」（FAIL-024）。"""
    meta = {
        "quality": {"ok": True, "trad_residual": 0, "hallucination_residual": 0},
        "transcript_complete": True,
        "tail_gap_seconds": 187.0,
    }
    code, out = run(_job(stop_reason="stream_ended_404", end_verdict="farewell"),
                    meta=meta)
    assert "❌ [tail_gap]" in out
    assert "内容层: 未通过" in out
    assert code == 1


def test_llm_partial_fails_structure(run):
    """长直播下 llm_status=partial 说明摘要没跑完，结构层不通过。"""
    code, out = run(_job(llm_status="partial"))
    assert code == 1
    assert "结构层: 未通过" in out


# ---------- llm_status 的三种真实取值形态（2026-12-01）----------
#
# 真实产物里 `llm_status` 不是裸的 "partial"，而是带原因后缀：
#   ok
#   partial: 第1部分摘要续写 2 次后仍被截断     ← nas_runner.py:1524
#   skipped: llm_disabled                      ← nas_runner.py:1449
# 原判据 `llm != "partial"` 拿裸字面量比，永远为真 → 截断的摘要打 ✅。
# 任务 20261201_080110_3da839 实测踩到。下面三条按**真实形态**断言。

def test_llm_partial_with_reason_fails_structure(run):
    """带原因后缀的 partial 必须判失败 —— 这是原判据漏掉的真实形态。"""
    code, out = run(_job(
        llm_status="partial: 第1部分摘要续写 2 次后仍被截断"))
    assert code == 1
    assert "结构层: 未通过" in out
    assert "❌ [llm_status]" in out


def test_llm_skipped_is_not_failure(run):
    """`skipped:` 是按配置主动跳过，不算失败，但必须显式显示而不是打绿勾。"""
    code, out = run(_job(llm_status="skipped: llm_disabled"))
    assert code == 0
    assert "… [llm_status]" in out
    assert "按配置跳过" in out


def test_llm_ok_passes(run):
    """正常路径不能被上面的改动带坏。"""
    code, out = run(_job(llm_status="ok"))
    assert code == 0
    assert "✅ [llm_status]" in out


def test_llm_empty_is_unknown_not_pass(run):
    """老产物没有该字段 → 未取到数据，不能打绿勾冒充通过。"""
    code, out = run(_job(llm_status=""))
    assert code == 0
    assert "… [llm_status]" in out
    assert "未执行" in out


def test_missing_sentences_fails_structure(run):
    """句子数为 0 = 转写没产出，必须判不通过。"""
    code, out = run(_job(sentence_count=0))
    assert code == 1


def test_job_not_found_returns_2(monkeypatch):
    """任务不存在时退出码 2（区别于"跑通了但不合格"的 1）。"""
    monkeypatch.setattr(A, "fetch_job", lambda op, base, jid: None)
    assert A.main(["--job", "nope", "--base", "http://127.0.0.1:1"]) == 2


# ---------- 纯标点句的「历史遗留 vs 新缺陷」判定（2026-11-30）----------
#
# 背景：`sensevoice` 从 8a05d4e 起会丢弃纯标点句，NAS 容器 15:25 才重建生效。
# 这之前转写出的产物有纯标点句是**当时没这功能**，属历史事实，
# 删掉反而丢证据 —— 所以不能拿新判据去否定旧产物。
#
# 判据用任务 ID 的时间前缀，不依赖机器时钟、不改历史数据。

def test_job_dt_parses_timestamp():
    assert A._job_dt("20261130_153153_c8ea7d") == "20261130_153153"
    assert A._job_dt("20261130_080446_327420") == "20261130_080446"
    assert A._job_dt("bad-id") == ""
    assert A._job_dt("") == ""


def test_punct_only_before_fix_is_historical(monkeypatch, capsys):
    """过滤上线前的任务：有纯标点句算历史遗留，不能判成新缺陷。"""
    monkeypatch.setattr(A, "fetch_job", lambda op, b, j: _job(
        id="20261130_080446_327420", sentence_count=1106))
    monkeypatch.setattr(A, "fetch_artifact_meta", lambda op, b, j: {
        "quality": {"ok": False, "trad_residual": 0,
                    "hallucination_residual": 0, "punct_only": 1},
        "transcript_complete": True,
    })
    A.main(["--job", "20261130_080446_327420", "--base", "http://127.0.0.1:1"])
    out = capsys.readouterr().out
    assert "历史遗留" in out
    assert "新缺陷" not in out


def test_punct_only_after_fix_is_new_defect(monkeypatch, capsys):
    """过滤上线后的任务：再出现纯标点句必须判成新缺陷。"""
    monkeypatch.setattr(A, "fetch_job", lambda op, b, j: _job(
        id="20261130_160000_aaaaaa", sentence_count=500))
    monkeypatch.setattr(A, "fetch_artifact_meta", lambda op, b, j: {
        "quality": {"ok": False, "trad_residual": 0,
                    "hallucination_residual": 0, "punct_only": 2},
        "transcript_complete": True,
    })
    A.main(["--job", "20261130_160000_aaaaaa", "--base", "http://127.0.0.1:1"])
    out = capsys.readouterr().out
    assert "新缺陷" in out
    assert "内容层: 未通过" in out


def test_clean_punct_after_fix_passes(monkeypatch, capsys):
    """过滤上线后 punct_only=0 → 内容层通过（防止新判据把正常产物判死）。"""
    monkeypatch.setattr(A, "fetch_job", lambda op, b, j: _job(
        id="20261130_160000_bbbbbb", sentence_count=500))
    monkeypatch.setattr(A, "fetch_artifact_meta", lambda op, b, j: {
        "quality": {"ok": True, "trad_residual": 0,
                    "hallucination_residual": 0, "punct_only": 0},
        "transcript_complete": True,
    })
    A.main(["--job", "20261130_160000_bbbbbb", "--base", "http://127.0.0.1:1"])
    out = capsys.readouterr().out
    assert "内容层: 通过" in out


# ---------------- 纠错批次失败（2026-12-01 新增）----------------
#
# 真实案例：任务 `20261201_080110_3da839` 的
# `meta.text.fix.failed_batches = [28, 31]`，
# 而审计 / quality.ok / digest_quality.ok 全绿。
# 批次 28 覆盖第 1081-1120 句，其中 12 句模型给的修正（词表扩写）
# 整批退回 ASR 原文 —— 逐字稿仍通顺，结构层完全看不出来。

def _meta_with_fix(failed):
    return {
        "quality": {"ok": True, "trad_residual": 0, "hallucination_residual": 0},
        "transcript_complete": True,
        "tail_gap_seconds": 0.5,
        "text": {"fix": {"failed_batches": failed, "changed": 507}},
    }


def test_failed_batches_reported_as_failure(run):
    """纠错批次失败 → 内容层必须不通过，不能因为逐字稿通顺就放过。"""
    code, out = run(_job(), meta=_meta_with_fix([28, 31]))
    assert "fix.failed_batches" in out
    assert "内容层: 未通过" in out
    assert "纠错批次失败 2 个" in out
    assert code == 1


def test_failed_batches_lists_numbers(run):
    """必须把批次号打出来 —— 只说"有失败"没法定位。"""
    code, out = run(_job(), meta=_meta_with_fix([28, 31]))
    assert "[28, 31]" in out


def test_empty_failed_batches_passes(run):
    """负向用例：失败批为空不能误报。"""
    code, out = run(_job(), meta=_meta_with_fix([]))
    assert "fix.failed_batches" in out
    assert "内容层: 通过" in out
    assert code == 0


def test_missing_failed_batches_is_unknown_not_pass(run):
    """老产物没有该字段 → 报「未取到」，不能当通过。

    与 `quality` 缺失同一条原则：不知道 ≠ 通过。
    """
    meta = {
        "quality": {"ok": True, "trad_residual": 0, "hallucination_residual": 0},
        "transcript_complete": True,
        "tail_gap_seconds": 0.5,
        "text": {},
    }
    code, out = run(_job(), meta=meta)
    assert "未取到（老产物没有该字段）" in out


# ---------------- 摘要层 meta.digest_quality（2026-12-03 新增）----------------
#
# 背景：`meta.digest_quality` 落盘已久，但审计只消费 `quality` 与
# `llm_status`，摘要自检 ok=false 仍会整体打绿。
# 真实案例 `20261202_204722_私家探校`：stitched_numbers=1、ratio=69%，
# 逐字稿层完全正常 —— 旧审计给不出任何信号。
#
# 这是 MEMORY §1.23 的复发：**判据不进汇总布尔式 = 没加。**
# 所以下面既测「打印了」，也测「结论/退出码变了」。

def _meta_with_digest(**kw):
    dq = {
        "has_digest": True,
        "ok": True,
        "digest_chars": 3200,
        "ratio": 0.069,
        "missing_sections": 0,
        "thin_sections": 0,
        "unverified_numbers": 0,
        "stitched_numbers": 0,
    }
    dq.update(kw)
    return {
        "quality": {"ok": True, "trad_residual": 0, "hallucination_residual": 0},
        "transcript_complete": True,
        "tail_gap_seconds": 0.5,
        "text": {"fix": {"failed_batches": []}},
        "digest_quality": dq,
    }


def test_digest_ok_passes(run):
    """摘要自检 ok=True → 摘要层通过，退出码 0。"""
    code, out = run(_job(), meta=_meta_with_digest())
    assert "摘要层: 通过" in out
    assert "✅ [digest_quality]" in out
    assert code == 0


def test_digest_stitched_numbers_fails(run):
    """跨段拼接数字（真实案例 700.12）→ 摘要层未通过、退出码 1。

    这是 20261202_204722_私家探校 的形态：逐字稿全绿，只有摘要层能发现。
    """
    meta = _meta_with_digest(ok=False, stitched_numbers=1,
                             ratio_suspicious="high", ratio=0.69)
    code, out = run(_job(), meta=meta)
    assert "摘要层: 未通过" in out
    assert "❌ [digest_quality]" in out
    assert "跨段拼接数字 1 个" in out
    assert code == 1


def test_digest_defects_are_listed(run):
    """缺陷必须逐项列出，不能只说"有缺陷"。"""
    meta = _meta_with_digest(ok=False, missing_sections=2, stitched_numbers=1,
                             unverified_numbers=4, ratio_suspicious="low",
                             ratio=0.02, truncation="hard")
    code, out = run(_job(), meta=meta)
    assert "缺章节 2 个" in out
    assert "跨段拼接数字 1 个" in out
    assert "未回验数字 4 个" in out
    assert "长度比异常(low, 2%)" in out
    assert "摘要被截断且章节不全" in out
    assert code == 1


def test_digest_missing_field_is_unknown_not_fail(run):
    """老产物没有 digest_quality → 摘要层未取到，不能当失败、也不能当通过。"""
    meta = _meta_with_digest()
    del meta["digest_quality"]
    code, out = run(_job(), meta=meta)
    assert "摘要层: 未取到数据" in out
    assert "摘要层: 通过" not in out
    assert "老产物没有 meta.digest_quality" in out
    assert code == 0


def test_digest_not_generated_is_unknown(run):
    """has_digest=False（按配置未生成要点）→ 未取到，不能冒充通过。"""
    meta = _meta_with_digest(has_digest=False)
    code, out = run(_job(), meta=meta)
    assert "摘要层: 未取到数据" in out
    assert "未生成 AI 要点" in out
    assert code == 0


def test_digest_unverified_only_is_diagnostic_not_fail(run):
    """ok=True 但有个别未回验数字 → 只作诊断提示，不改变结论。"""
    code, out = run(_job(), meta=_meta_with_digest(unverified_numbers=2))
    assert "摘要层: 通过" in out
    assert "未回验数字 2 个" in out
    assert code == 0


def test_digest_soft_truncation_not_fail(run):
    """truncation=soft 是疑似误报，digestcheck 不据此判失败，审计也不判。"""
    code, out = run(_job(), meta=_meta_with_digest(truncation="soft"))
    assert "摘要层: 通过" in out
    assert "摘要撞续写上限但章节齐全" in out
    assert code == 0


def test_digest_stale_schema_is_unknown_not_pass(run):
    """老版本自检的 `ok=True` 不能打绿：它没算 stitched_numbers。

    真实形态：20261202_204722_私家探校 落盘的 digest_quality 没有
    `stitched_numbers` 键，ok=True；用当前代码重算 ok=False（700.12）。
    把旧 ok 当通过 = 用过期判据给新结论背书。
    """
    meta = _meta_with_digest()
    del meta["digest_quality"]["stitched_numbers"]
    code, out = run(_job(), meta=meta)
    assert "摘要层: 未取到数据" in out
    assert "未计算 stitched_numbers" in out
    assert code == 0


def test_digest_stale_schema_recomputed_defect_fails(run):
    """旧 schema + md 可取 → 按当前判据重算，真实缺陷必须判失败。

    这就是 20261202_204722_私家探校 的真实链路：落盘 ok=True 且无
    stitched_numbers 键；用当前 digestcheck 重算得到 stitched_numbers=1
    （700.12）、ok=False。审计必须采信重算结果，不能沿用旧 ok。
    """
    meta = _meta_with_digest()
    del meta["digest_quality"]["stitched_numbers"]

    def _fake_recompute(meta_, md_text):
        return _meta_with_digest(ok=False, stitched_numbers=1,
                                 unverified_numbers=1,
                                 ratio_suspicious="high", ratio=0.691)[
                                     "digest_quality"]

    code, out = run(_job(), meta=meta, md="# 逐字稿\n...",
                    recompute=_fake_recompute)
    assert "已按当前判据重算" in out
    assert "摘要层: 未通过" in out
    assert "跨段拼接数字 1 个" in out
    assert code == 1


def test_digest_stale_schema_recompute_failure_is_unknown(run):
    """旧 schema 且 md 取不到 → 未取到，不能拿旧 ok 冒充通过。"""
    meta = _meta_with_digest()
    del meta["digest_quality"]["stitched_numbers"]
    code, out = run(_job(), meta=meta)
    assert "摘要层: 未取到数据" in out
    assert "md 取不到，无法重算" in out
    assert code == 0


def test_digest_defect_independent_of_content(run):
    """内容层通过但摘要层有缺陷 → 最终退出码仍必须是 1（并入汇总）。"""
    meta = _meta_with_digest(ok=False, stitched_numbers=1)
    code, out = run(_job(), meta=meta)
    assert "内容层: 通过" in out
    assert "摘要层: 未通过" in out
    assert code == 1
