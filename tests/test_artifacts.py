"""产物自检的测试。

## 这些测试为什么存在

2026-11-26 复盘 7 份真实产物时抓到两类缺陷，旧验收（行数守恒 / 失败批 0 /
三份产物齐全）一条都查不出来：

1. 某场终稿有 574 句繁体（`to_simplified` 的兜底表缺 7 个高频繁体字）
2. 两场的 Gemini 幻觉句（「我无法访问音频」）进了终稿，还被 LLM 改通顺了

测试要锁住两件事：**能检出真缺陷**、**不误报干净文本**。
只测前者会写出一个「什么都报」的检测器，那个等于没有。
"""

from __future__ import annotations

import pytest

from wxlive.artifacts import check_segments, is_leaked, is_trad_residual
from wxlive.lexicon import to_simplified


# ---------------- 繁简残留 ----------------


@pytest.mark.parametrize("text", [
    "嗯好的就是一個信息的分享嘛",
    "就是給大家去做一個補齊信息差的一個動作啊",
    "好 進階老師怎麼聯繫",
    "所以呢下面我們來感受一下啊",
    "聊小聲出這個號",
])
def test_detects_traditional(text: str) -> None:
    """真实产物里出现过的繁体句必须检出。"""
    assert is_trad_residual(text) is True


@pytest.mark.parametrize("text", [
    "",
    "这是简体文本",
    "普通的句子",
    "年级老师和家长联系",       # 含「级师联」的简体，不能误报
    "小升初的寒假冲刺班",
    "2026年广州中考作文",
])
def test_does_not_flag_simplified(text: str) -> None:
    """简体文本一句都不能误报 —— 否则这个检查会被忽略掉。"""
    assert is_trad_residual(text) is False


def test_tc2sc_covers_measured_gap() -> None:
    """兜底表必须覆盖 2026-11-26 复盘测出的 7 个缺失字。

    这 7 个字在 7 份产物里共出现 186 次，且 to_simplified 原先全部修不掉。
    如果谁把表改回去，这条测试会立刻失败。
    """
    pairs = {
        "級": "级", "師": "师", "階": "阶", "體": "体",
        "聯": "联", "繫": "系", "韓": "韩",
    }
    for trad, simp in pairs.items():
        assert to_simplified(trad) == simp, f"{trad} 应转为 {simp}"


def test_simplified_text_is_idempotent() -> None:
    """对简体文本反复转换必须不变 —— 防止新加的字误伤正常文本。"""
    text = "年级老师和家长联系，寒假冲刺班报名"
    once = to_simplified(text)
    assert once == text
    assert to_simplified(once) == once


# ---------------- 幻觉残留 ----------------


@pytest.mark.parametrize("text", [
    "未检测到音频附件（仅收到 `[attachment audio/wav]` 文本占位符），无法进行音频转写。",
    "无法完成转写。当前会话中未包含可读取的音频文件（仅出现文本标记 `[attachment audio/wav]`）。",
    "我无法访问音频文件",
    "抱歉，我无法读取这段录音",
    "请先上传音频文件",
    "当前没有可用的音频输入",
    "As an AI, I cannot access the audio.",
])
def test_detects_hallucination_leak(text: str) -> None:
    assert is_leaked(text) is True


@pytest.mark.parametrize("text", [
    "",
    "学生要提高阅读速度，抓同义替换。",
    "这个文件很多家长都在等",
    "音频质量不错，听起来很清楚",
    "我们联系了老师",
])
def test_does_not_flag_normal_speech(text: str) -> None:
    """正常口播里出现「音频」「文件」「联系」都不该报。"""
    assert is_leaked(text) is False


# ---------------- 整体体检 ----------------


def _segs(*texts: str) -> list[dict]:
    return [{"start": i * 2.0, "end": i * 2.0 + 2.0, "text": t}
            for i, t in enumerate(texts)]


def test_clean_product_passes() -> None:
    rep = check_segments(_segs("今天讲小升初", "天河岗顶线下课", "寒假冲刺班"))
    assert rep.ok is True
    assert rep.trad_residual == 0
    assert rep.hallucination_residual == 0
    assert "通过" in rep.summary()


def test_flags_traditional_residual() -> None:
    rep = check_segments(_segs("今天讲小升初", "好 進階老師怎麼聯繫"))
    assert rep.ok is False
    assert rep.trad_residual == 1
    assert "trad_residual" in rep.samples


def test_flags_hallucination_residual() -> None:
    rep = check_segments(_segs("正常一句", "我无法访问音频文件"))
    assert rep.ok is False
    assert rep.hallucination_residual == 1
    assert "hallucination_residual" in rep.samples


def test_counts_both_kinds_separately() -> None:
    rep = check_segments(_segs("好 進階老師怎麼聯繫", "我无法访问音频文件", "正常"))
    assert rep.trad_residual == 1
    assert rep.hallucination_residual == 1


def test_empty_text_counted_but_not_fatal() -> None:
    """空文本单独计数，但不影响 ok —— 它是另一个维度的问题。"""
    rep = check_segments(_segs("正常一句", "", "  "))
    assert rep.empty_text == 2
    assert rep.ok is True


def test_meta_is_flat_and_numeric() -> None:
    """写进 meta 的形态要扁平、可跨场次比对。"""
    rep = check_segments(_segs("正常", "好 進階老師怎麼聯繫"))
    meta = rep.to_meta()
    assert meta["segments"] == 2
    assert meta["trad_residual"] == 1
    assert meta["ok"] is False
    assert all(isinstance(v, (int, bool)) for v in meta.values())


def test_report_does_not_mutate_input() -> None:
    """体检只读。改坏入参会让下游写出被污染的数据。"""
    segs = _segs("好 進階老師怎麼聯繫")
    before = [dict(s) for s in segs]
    check_segments(segs)
    assert segs == before


@pytest.mark.parametrize("bad", [None, [], [{}], [{"text": None}]])
def test_handles_degenerate_input(bad) -> None:
    """缺字段 / 空列表不能抛异常 —— 它在收尾路径上，抛了就丢产物。"""
    rep = check_segments(bad or [])
    assert rep.segments == len(bad or [])


# ---------- 纯标点句自检（2026-11-30 新增）----------
#
# 加这一段的原因很直接：当天重跑 `20261130_080446_327420` 后
# `quality.ok=True`，可产物里**仍有一个孤立的 `.`** ——
# 因为旧的自检只看繁体/幻觉，压根不看纯标点。
#
# **自检的价值在于「发现既有缺陷」，不是「确认新代码没问题」。**
# 判据不覆盖某一类垃圾，它就会给出 ok=True 的假安心。


@pytest.mark.parametrize("text", [".", "。", "？", "...", " ，"])
def test_punct_only_detected(text):
    """纯标点句必须被计入 punct_only 且拉低 ok。"""
    rep = check_segments([{"text": text}])
    assert rep.punct_only == 1, f"{text!r} 没被识别为纯标点"
    assert rep.ok is False


@pytest.mark.parametrize("text", ["没放。", "好吧？", "第二。", "不行。", "请问。", "ok", "1"])
def test_real_short_utterance_not_flagged(text):
    """**负向验证**：真实短回答不能被误报成垃圾。

    实测极短句里这些全是真实内容，按长度判会误删/误报。
    """
    rep = check_segments([{"text": text}])
    assert rep.punct_only == 0, f"{text!r} 被误报为纯标点"
    assert rep.ok is True


def test_punct_only_in_to_meta():
    """`punct_only` 必须写进 meta，才能跨场次比对。"""
    rep = check_segments([{"text": "。"}, {"text": "正常一句"}])
    m = rep.to_meta()
    assert m["punct_only"] == 1
    assert m["ok"] is False
    assert m["segments"] == 2


def test_clean_segments_still_ok():
    """干净产物不受影响（防止加了新判据就什么都报）。"""
    rep = check_segments([{"text": "这是一句正常的话。"}, {"text": "再来一句"}])
    assert rep.ok is True
    assert rep.punct_only == 0


# ---------- 纠错批次失败进自检（2026-12-01 新增）----------
#
# `meta.text.fix.failed_batches` 这个字段一直存在，但**没有任何判据消费它**。
# 任务 `20261201_080110_3da839` 的 `failed_batches=[28, 31]`，
# 而 quality.ok / digest_quality.ok / 审计全绿 —— 静默降级。
# 这是 MEMORY §1.8「并发改造掩盖失败率」的复发形态：字段有了、没人看。

def test_fix_failed_batches_breaks_ok():
    """纠错有批次失败 → 整体 ok 必须为 False，不能只看繁简/幻觉/标点。"""
    rep = check_segments(
        [{"text": "这是一句正常的话。"}],
        fix_stats={"failed_batches": [28, 31], "changed": 507})
    assert rep.fix_failed_batches == 2
    assert rep.ok is False


def test_fix_no_failed_batches_stays_ok():
    """负向用例：失败批为空时不能误报（否则新判据变成「什么都报」）。"""
    rep = check_segments(
        [{"text": "这是一句正常的话。"}],
        fix_stats={"failed_batches": [], "changed": 376})
    assert rep.fix_failed_batches == 0
    assert rep.ok is True


def test_fix_stats_absent_keeps_backward_compat():
    """不传 fix_stats（老调用点）→ 记 0，不能因此判失败。"""
    rep = check_segments([{"text": "这是一句正常的话。"}])
    assert rep.fix_failed_batches == 0
    assert rep.ok is True


def test_fix_failed_batches_in_to_meta():
    """必须写进 meta，才能跨场次比对。"""
    rep = check_segments(
        [{"text": "正常"}], fix_stats={"failed_batches": [7]})
    m = rep.to_meta()
    assert m["fix_failed_batches"] == 1
    assert m["ok"] is False


def test_fix_failed_batches_appears_in_summary():
    """summary 是人读的，必须能看出是哪一类缺陷。"""
    rep = check_segments(
        [{"text": "正常"}], fix_stats={"failed_batches": [1, 2]})
    assert "纠错失败批次 2 个" in rep.summary()


def test_fix_stats_malformed_does_not_crash():
    """fix_stats 形态异常时不能抛异常 —— 自检本身不该让转写白跑。"""
    rep = check_segments([{"text": "正常"}], fix_stats={"failed_batches": None})
    assert rep.fix_failed_batches == 0
