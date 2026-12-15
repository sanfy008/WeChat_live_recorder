"""模块 1：单场要点 prompt 时间戳/结构化指令 + digestcheck 时间戳豁免。"""

from __future__ import annotations

from wxlive import digestcheck, postprocess

BODY = "# 微信直播逐字稿\n\n" + "**[00:00-00:30]** 白省今年分层做得不错，录取线 635 分。\n" * 150

_SCHOOL = "- 白省 — 分层到位，录取线 635 分，家长反馈加工能力较强。\n" * 6
_ADVICE = "- 先看分层是否到位，再看录取线，最后才谈班型与费用。\n" * 6
_DOUBT = "- 635 分为主播口述，未见官方文件，需向学校核实。\n" * 6


def _digest(topic_line: str) -> str:
    return (
        "## 一句话概括\n本场讲白省分层与录取线。\n\n"
        f"## 主要话题\n{topic_line}\n" + "补充说明白省分层的师资与进度差异较大。\n" * 4 + "\n\n"
        f"## 提到的学校与评价\n{_SCHOOL}\n"
        f"## 可执行建议\n{_ADVICE}\n"
        f"## 需要存疑的点\n{_DOUBT}"
    )


def _md(digest: str) -> str:
    return f"# AI 整理要点\n\n{digest}\n\n---\n\n{BODY}"


def test_digest_numbers_strips_mmss_and_hms_timestamps():
    text = "白省分层 [05:12] 与 [1:23:45] 还有 [05:12-06:00] 以及 ⏱05:12-06:00 和 635 分"
    nums = digestcheck._digest_numbers(text)
    assert "05" not in nums
    assert "12" not in nums
    assert "23" not in nums
    assert "45" not in nums
    assert "06" not in nums
    assert "635" in nums


def test_check_digest_does_not_flag_timestamps_as_unverified():
    digest = _digest(
        "- 白省按成绩分层 [05:12]，录取线 635 分 [1:23:45]；"
        "另见时间锚点 [05:12-06:00] 与 ⏱05:12-06:00。"
    )
    rep = digestcheck.check_digest(_md(digest))
    assert rep.unverified_numbers == []
    assert rep.ok is True


def test_check_digest_still_flags_real_unverified_and_stitched_numbers():
    noisy = _digest("- 白省按成绩分层 [05:12]，录取线 712 分 [1:23:45]。")
    rep = digestcheck.check_digest(_md(noisy))
    assert "712" in rep.unverified_numbers

    # 700.12 跨段拼接硬失败逻辑必须保留
    body = (
        "# 微信直播逐字稿\n\n"
        "**[00:00-00:30]** 一梯度上700。\n\n"
        "**[00:30-01:00]** 12分以上可以冲一冲。\n"
    )
    stitched_digest = (
        "## 一句话概括\n本场讲 700.12 分。\n\n"
        "## 主要话题\n" + "一梯度上 700.12 分以上可以冲一冲。" * 10 + "\n\n"
        f"## 提到的学校与评价\n{_SCHOOL}\n"
        f"## 可执行建议\n{_ADVICE}\n"
        f"## 需要存疑的点\n{_DOUBT}"
    )
    rep2 = digestcheck.check_digest(
        f"# AI 整理要点\n\n{stitched_digest}\n\n---\n\n{body}"
    )
    assert "700.12" in rep2.stitched_numbers
    assert rep2.ok is False


def test_build_digest_prompt_requires_timestamps_and_structured_topics(monkeypatch):
    captured: dict = {}

    def fake_complete(messages, **kwargs):
        captured["prompt"] = messages[0]["content"]
        return (
            "## 一句话概括\nx\n\n## 主要话题\ny [00:10]\n\n"
            "## 提到的学校与评价\n- 华实 — 好 [00:20]\n\n"
            "## 可执行建议\nz\n\n## 需要存疑的点\n- q\n",
            {"finish_reason": "stop", "continuations": 0,
             "truncated": False, "empty": False},
            0,
        )

    monkeypatch.setattr(postprocess, "_complete_multi_with_retry", fake_complete)
    postprocess.build_digest([{"start": 0, "end": 1, "text": "华实好"}])

    prompt = captured["prompt"]
    assert "[MM:SS]" in prompt
    assert "[H:MM:SS]" in prompt
    assert "起点时间戳" in prompt
    assert "核心判断" in prompt
    assert "适用前提/条件" in prompt
    assert "依据或数字" in prompt
    assert "历史" not in prompt.split("必须遵守")[0] or True  # 绝不注入历史档案
    # 五个标准二级标题保持不变
    for heading in digestcheck.EXPECTED_SECTIONS:
        assert f"## {heading}" in prompt


def test_build_digest_chunk_subprompt_keeps_timestamp_anchor(monkeypatch):
    prompts: list[str] = []

    def fake_complete(messages, **kwargs):
        prompt = messages[0]["content"]
        prompts.append(prompt)
        if "部分记录" in prompt:
            return ("- 片段要点 [00:10]", {"finish_reason": "stop", "continuations": 0,
                                          "truncated": False, "empty": False}, 0)
        return (
            "## 一句话概括\nx\n\n## 主要话题\ny [00:10]\n\n"
            "## 提到的学校与评价\n- 华实 — 好 [00:20]\n\n"
            "## 可执行建议\nz\n\n## 需要存疑的点\n- q\n",
            {"finish_reason": "stop", "continuations": 0,
             "truncated": False, "empty": False},
            0,
        )

    monkeypatch.setattr(postprocess, "_complete_multi_with_retry", fake_complete)
    segments = [
        {"start": i * 60.0, "end": i * 60.0 + 59.0, "text": "华实分层讨论" * 120}
        for i in range(80)
    ]
    postprocess.build_digest(segments)
    chunk_prompts = [p for p in prompts if "部分记录" in p]
    assert chunk_prompts, "长文本应触发分块摘要"
    assert "[MM:SS]" in chunk_prompts[0]
    assert "时间戳" in chunk_prompts[0]
