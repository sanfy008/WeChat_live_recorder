"""AI 要点结构体检。

这批用例的重点是**负向**：一个「什么都报」的检测器等于没有，
所以每条缺陷都配一个「正常样本必须放过」的对照。
"""

from __future__ import annotations

from wxlive import digestcheck

# 取真实量级的样本：长约 1.6 万字逐字稿 + 约 3 千字要点（比例 ~19%，
# 落在实测的 7.5%~47% 正常区间内）。
BODY = "# 微信直播逐字稿\n\n" + "**[00:00-00:30]** 白省今年分层做得不错，录取线 635 分。\n" * 150

# 每节都写到真实量级（几百字），否则会误触发「比例过低」规则。
_TOPIC = "- **分层**\n" + "".join(
    f"  - 白省按成绩分{n}层，家长最关心的是分班是否按实际水平拉开、"
    f"以及{ n }层之间的师资与进度差异到底有多大。\n"
    for n in "三二一"
)
_SCHOOL = "- 白省 — 分层到位，录取线 635 分，家长反馈加工能力较强。\n" * 6
_ADVICE = "- 先看分层是否到位，再看录取线，最后才谈班型与费用。\n" * 6
_DOUBT = "- 635 分为主播口述，未见官方文件，需向学校核实。\n" * 6

_PAD = (
    f"## 主要话题\n{_TOPIC}\n\n"
    f"## 提到的学校与评价\n{_SCHOOL}\n"
    f"## 可执行建议\n{_ADVICE}\n"
    f"## 需要存疑的点\n{_DOUBT}"
)

GOOD_DIGEST = "## 一句话概括\n本场讲白省分层与录取线。\n\n" + _PAD


def _md(digest: str) -> str:
    return f"# AI 整理要点\n\n{digest}\n\n---\n\n{BODY}"


def test_healthy_digest_passes():
    rep = digestcheck.check_digest(_md(GOOD_DIGEST))
    assert rep.ok is True
    assert rep.missing_sections == []
    assert rep.thin_sections == []
    assert rep.unverified_numbers == []


def test_no_digest_is_reported_as_missing_not_failed():
    """没有总结不算缺陷（可能没开 LLM），但必须区别于「通过」。"""
    rep = digestcheck.check_digest(BODY)
    assert rep.has_digest is False
    assert rep.summary() == "AI 要点：未生成"


def test_missing_section_detected():
    partial = GOOD_DIGEST.split("## 可执行建议")[0]
    rep = digestcheck.check_digest(_md(partial))
    assert rep.ok is False
    assert "可执行建议" in rep.missing_sections
    assert "需要存疑的点" in rep.missing_sections


def test_placeholder_digest_detected():
    """build_digest 失败时会把报错直接落盘成正文，这不是「有总结」。"""
    rep = digestcheck.check_digest(_md("(要点整理失败: upstream timeout)"))
    assert rep.placeholder_digest is True
    assert rep.ok is False


def test_thin_section_flagged_but_not_fatal():
    """章节短未必是缺陷（例如确实没提学校），所以只提示、不判失败。"""
    thin = GOOD_DIGEST.replace(_SCHOOL, "无\n")
    rep = digestcheck.check_digest(_md(thin))
    assert "提到的学校与评价" in rep.thin_sections
    assert rep.ok is True


def test_unverified_number_detected():
    noisy = GOOD_DIGEST.replace("635", "712")
    rep = digestcheck.check_digest(_md(noisy))
    assert "712" in rep.unverified_numbers


def test_numbers_present_in_transcript_are_not_flagged():
    """逐字稿里出现过的数字不该被报（否则就是个噪音制造机）。"""
    rep = digestcheck.check_digest(_md(GOOD_DIGEST))
    assert "635" not in rep.unverified_numbers


def test_ratio_low_flagged_as_suspicious():
    """两小时直播只总结出两三行字 = 敷衍，必须能看见。"""
    # 正文 6000 字（够长，比例规则生效），总结只有 160 字（~2.7%）
    tiny = GOOD_DIGEST[:160]
    rep = digestcheck.check_digest(_md(tiny))
    assert rep.body_chars >= digestcheck.MIN_BODY_CHARS
    assert rep.ratio_suspicious == "low"
    assert rep.ok is False


def test_short_session_not_penalised_for_short_digest():
    """短场次（两千多字）的总结本来就短，不能按比例判失败 ——
    实测确有三场 61~62 句的短直播。"""
    short_body = "# 微信直播逐字稿\n\n" + "**[00:00-00:30]** 随便说两句。\n" * 60
    md = f"# AI 整理要点\n\n{GOOD_DIGEST}\n\n---\n\n{short_body}"
    rep = digestcheck.check_digest(md)
    assert rep.body_chars < digestcheck.MIN_BODY_CHARS
    assert rep.ratio_suspicious == ""
    assert rep.ok is True


def test_meta_is_flat_and_numeric():
    rep = digestcheck.check_digest(_md(GOOD_DIGEST))
    meta = rep.to_meta()
    assert all(isinstance(v, (bool, int, float)) for v in meta.values())
    assert meta["has_digest"] is True
    assert meta["ok"] is True


# ---------------- LLM 侧截断信号（2026-12-01 新增）----------------
#
# 真实案例：任务 `20261201_080110_3da839`
#   meta.text.digest = {"ok": False,
#                       "failed_chunks": ["第1部分摘要续写 2 次后仍被截断"]}
# 而 `digest_quality.ok = True` —— 自检压根没看这个信号。
#
# 反方向也有问题：同一场的摘要其实五章节齐全、结尾正常，
# 只是分段摘要在 max_continuations 用尽时被标了 truncated。
# 直接按 ok=False 判失败，会把一场完好的摘要判成缺陷。
#
# 所以做三态：hard（真不完整）/ soft（疑似误报）/ 不判（老产物）。

_COMPLETE_DIGEST = """# AI 整理要点

## 一句话概括
老胡侃升学盘点广州热门民办与公办择校，围绕签约逻辑与分数档位给出建议。

## 主要话题（每个话题列出讨论的具体内容）
- **签约与择校逻辑**：白省指向省实、省高；烧鸡偏二中、执信。签约额度看当年初三质量，历史比例参考意义不大。番禺户籍优选荔广，710分左右选荔广可本区生报七中、十六中。

## 提到的学校与评价（逐条列：学校名 — 评价/分数/建议）
- **白省** — 指向省实、省高；拉上执信后 A12、A1、A2 引发舆论，A2 去执信南山。年后机会还多，现在拿票更多目的地是公办重点班，白省南山 vs 广外选广外。

## 可执行建议（家长该怎么做）
- **先全市、再本区，多考再筛**：不要一上来限定不住宿、只本区、不去白云；可以最终不去，但考的时候要多考，小升初过程中想法会变。

## 需要存疑的点（说错或没讲清的地方）
- **多处校名为语音识别原文**：白省、烧鸡、荔广、云雅、培文等，均需核对。
"""

_BODY = "\n\n# 微信直播逐字稿\n\n" + ("逐字稿正文。" * 800)


def test_truncated_with_all_sections_is_soft_not_failure():
    """**核心回归**：截断信号 + 章节齐全 → soft，不能判失败。

    这正是 `3da839` 的形态：摘要五章节齐全、11705 字自然收尾，
    只是分段摘要在续写上限用尽时被标了 truncated。
    """
    rep = digestcheck.check_digest(
        _COMPLETE_DIGEST + _BODY,
        digest_stats={"ok": False,
                      "failed_chunks": ["第1部分摘要续写 2 次后仍被截断"]})
    assert rep.truncation == "soft"
    assert rep.ok is True, f"完好摘要被误判：{rep.missing_sections}"


def test_truncated_with_missing_sections_is_hard():
    """截断信号 + 章节缺失 → hard，必须判失败。"""
    partial = _COMPLETE_DIGEST.split("## 可执行建议")[0]
    rep = digestcheck.check_digest(
        partial + _BODY,
        digest_stats={"ok": False, "truncated": True})
    assert rep.truncation == "hard"
    assert rep.ok is False


def test_truncated_with_placeholder_is_hard():
    """截断 + 占位符 → hard。"""
    rep = digestcheck.check_digest(
        "# AI 整理要点\n\n(要点整理失败: 网关超时)\n" + _BODY,
        digest_stats={"ok": False})
    assert rep.truncation == "hard"
    assert rep.ok is False


def test_no_digest_stats_keeps_old_behaviour():
    """不传 digest_stats（老产物/老调用点）→ 不判截断，行为不变。"""
    rep = digestcheck.check_digest(_COMPLETE_DIGEST + _BODY)
    assert rep.truncation == ""
    assert rep.ok is True


def test_clean_digest_with_ok_stats_not_flagged():
    """负向用例：摘要正常且 LLM 报 ok → 不能被新判据误报。"""
    rep = digestcheck.check_digest(_COMPLETE_DIGEST + _BODY, digest_stats={"ok": True})
    assert rep.truncation == ""
    assert rep.ok is True


def test_truncation_in_to_meta():
    """三态必须写进 meta，才能跨场次区分「真截断」与「疑似误报」。"""
    rep = digestcheck.check_digest(
        _COMPLETE_DIGEST + _BODY,
        digest_stats={"ok": False, "failed_chunks": ["x"]})
    assert rep.to_meta()["truncation"] == "soft"


def test_truncation_mentioned_in_summary():
    """人读的 summary 要能看出是哪一态。"""
    rep = digestcheck.check_digest(
        _COMPLETE_DIGEST + _BODY,
        digest_stats={"ok": False, "failed_chunks": ["x"]})
    assert "疑似误报" in rep.summary()
