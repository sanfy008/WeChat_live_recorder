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


def _md_with_body(digest: str, body: str) -> str:
    """用指定逐字稿拼产物，避免误带模块级 BODY。"""
    return f"# AI 整理要点\n\n{digest}\n\n---\n\n{body}"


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


def test_short_session_not_flagged_for_high_ratio():
    """短场次的摘要占比天然偏高，不能打「长度比异常（70%）」。

    真实样本：`20261202_204722_9bcd8f`（147 句 / 正文约 4.9k 字），
    摘要 3422 字 = 70%，日志打了「长度比异常」但内容本身正常。
    """
    short_body = "# 微信直播逐字稿\n\n" + "**[00:00-00:30]** 随便说两句。\n" * 40
    md = _md_with_body(GOOD_DIGEST, short_body)
    rep = digestcheck.check_digest(md)
    # 前提成立才有判别力：比例确实超过上限，只是正文不够长
    assert rep.body_chars < digestcheck.MIN_BODY_CHARS
    assert rep.ratio > digestcheck.RATIO_HIGH
    assert rep.ratio_suspicious == ""


def test_long_session_with_overlong_digest_is_still_flagged():
    """正文够长时，摘要占比接近逐字稿 = 像抄原文，仍要报。"""
    long_body = "# 微信直播逐字稿\n\n" + "**[00:00-00:30]** 这是一段足够长的直播记录。\n" * 240
    md = _md_with_body(GOOD_DIGEST * 8, long_body)
    rep = digestcheck.check_digest(md)
    assert rep.body_chars >= digestcheck.MIN_BODY_CHARS
    assert rep.ratio > digestcheck.RATIO_HIGH
    assert rep.ratio_suspicious == "high"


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
        digest_stats={"ok": False, "failed_chunks": ["第1部分摘要续写 2 次后仍被截断"]})
    assert rep.to_meta()["truncation"] == "soft"


def test_truncation_mentioned_in_summary():
    """人读的 summary 要能看出是哪一态。"""
    rep = digestcheck.check_digest(
        _COMPLETE_DIGEST + _BODY,
        digest_stats={"ok": False, "failed_chunks": ["第1部分摘要续写 2 次后仍被截断"]})
    assert "疑似误报" in rep.summary()


def test_real_chunk_failure_http_502_with_all_sections_is_hard_failure():
    """真实分块失败（HTTP 502 等）即使五章节齐全也必须判 hard + ok=False。

    回归案例 `20261216_080927_d04dec`：第2部分摘要 HTTP 502 丢失，
    第1/3部分仍凑齐五个标题，旧实现误判为 soft 且 ok=True。
    """
    err = "第2部分摘要失败: HTTP Error 502: Bad Gateway"
    rep = digestcheck.check_digest(
        _COMPLETE_DIGEST + _BODY,
        digest_stats={"ok": False, "truncated": False, "failed_chunks": [err]})
    assert rep.truncation == "hard"
    assert rep.ok is False
    assert rep.failed_chunks == [err]
    meta = rep.to_meta()
    assert meta["ok"] is False
    assert meta["truncation"] == "hard"
    assert meta["failed_chunks"] == 1
    assert "分块摘要失败 1 块" in rep.summary()
    assert "HTTP Error 502" in rep.summary()


def test_pure_continuation_truncation_remains_soft_and_omits_failed_chunks_meta():
    """纯续写截断在五章节齐全时仍保持 soft + ok=True，不误记 failed_chunks。"""
    rep = digestcheck.check_digest(
        _COMPLETE_DIGEST + _BODY,
        digest_stats={"ok": False, "failed_chunks": ["第1部分摘要续写 2 次后仍被截断"]})
    assert rep.truncation == "soft"
    assert rep.ok is True
    assert rep.failed_chunks == []
    meta = rep.to_meta()
    assert meta["truncation"] == "soft"
    assert "failed_chunks" not in meta


def test_mixed_and_ambiguous_chunk_failures_are_hard():
    """混合列表或「续写失败」不能被续写关键字豁免。"""
    rep_mixed = digestcheck.check_digest(
        _COMPLETE_DIGEST + _BODY,
        digest_stats={
            "ok": False,
            "failed_chunks": [
                "第1部分摘要续写 2 次后仍被截断",
                "第2部分摘要失败: Read timed out",
            ],
        })
    assert rep_mixed.truncation == "hard"
    assert rep_mixed.ok is False
    assert rep_mixed.failed_chunks == ["第2部分摘要失败: Read timed out"]

    rep_cont_err = digestcheck.check_digest(
        _COMPLETE_DIGEST + _BODY,
        digest_stats={"ok": False, "failed_chunks": ["第2部分摘要续写失败: HTTP Error 502"]})
    assert rep_cont_err.truncation == "hard"
    assert rep_cont_err.ok is False

    rep_unknown = digestcheck.check_digest(
        _COMPLETE_DIGEST + _BODY,
        digest_stats={"ok": False, "failed_chunks": ["RemoteDisconnected"]})
    assert rep_unknown.truncation == "hard"
    assert rep_unknown.ok is False


# ---------------- 数字归一化（2026-12-03 新增）----------------
#
# 真实误报（2026-12-02 私家探校）：逐字稿写「27年」「26年」，
# 摘要归一成「2027」「2026」；旧检查器只做字面子串比较，直接判未验证。
# 判据必须是「归一后能找到」，不是「字面相等」。


def test_number_candidates_expands_year_both_ways():
    """4 位年份 → 2 位写法；2 位年份上下文 → 4 位写法。"""
    assert "2027" in digestcheck._number_candidates("2027")
    assert "27年" in digestcheck._number_candidates("2027")
    assert "27届" in digestcheck._number_candidates("2027")

    reverse = digestcheck._number_candidates("27", year_context=True)
    assert "2027" in reverse
    assert "2027年" in reverse
    assert "27年" in reverse


def test_number_candidates_does_not_treat_every_two_digit_as_year():
    """负向：`12分` 里的 12 不能被展开成 2012。"""
    assert digestcheck._number_candidates("12", year_context=False) == ["12"]
    assert "2012" not in digestcheck._number_candidates("12", year_context=False)


def test_normalize_number_literal_strips_units_and_percent():
    assert digestcheck._normalize_number_literal("700分") == "700"
    assert digestcheck._normalize_number_literal("85%") == "85"
    assert digestcheck._normalize_number_literal("12人") == "12"
    assert digestcheck._normalize_number_literal("无") == ""


def test_year_normalization_removes_false_positive():
    """摘要 2027 / 2026，逐字稿 27年 / 26年 → 不该报未验证。"""
    body = ("# 微信直播逐字稿\n\n"
            "**[00:00-00:30]** 27年的家长要看第二梯度线。\n\n"
            "**[00:30-01:00]** 26年的门槛线是627，27年不变。\n")
    digest = _complete_digest(
        "- **报考**：2027届最好有第二梯度线；2026年门槛627分，2027年不变。")
    rep = digestcheck.check_digest(_md_with_body(digest, body))
    assert "2027" not in rep.unverified_numbers
    assert "2026" not in rep.unverified_numbers


def test_year_reverse_normalization():
    """反向：摘要写「27年」，逐字稿写「2027年」/「2027届」，也要能匹配。"""
    body = ("# 微信直播逐字稿\n\n"
            "**[00:00-00:30]** 2027年招一年级新生，2027届家长注意。\n")
    digest = _complete_digest("- **招生**：27年招一年级新生，27届家长注意。")
    rep = digestcheck.check_digest(_md_with_body(digest, body))
    assert "27" not in rep.unverified_numbers


def test_year_normalization_still_reports_wrong_year():
    """判别力：归一不是「什么都放过」—— 2028 在逐字稿里没有，必须报。"""
    body = "# 微信直播逐字稿\n\n**[00:00-00:30]** 27年的家长注意。\n"
    digest = _complete_digest("- **报考**：2028届最好有第二梯度线。")
    rep = digestcheck.check_digest(_md_with_body(digest, body))
    assert "2028" in rep.unverified_numbers


def test_unit_and_percent_normalization():
    """摘要带单位/百分号，逐字稿只有裸数字 → 视为同一数字。"""
    body = "# 微信直播逐字稿\n\n**[00:00-00:30]** 录取线700，特控率85，共12人达到。\n"
    digest = _complete_digest(
        "- **分数**：录取线700分，特控率85%，共12人达到。\n"
        "- **人数**：12人。\n")
    rep = digestcheck.check_digest(_md_with_body(digest, body))
    assert "700" not in rep.unverified_numbers
    assert "85" not in rep.unverified_numbers
    assert "12" not in rep.unverified_numbers


def test_unit_normalization_still_reports_wrong_number():
    """判别力：700分 只能匹配 700，不能匹配 600。"""
    body = "# 微信直播逐字稿\n\n**[00:00-00:30]** 录取线600。\n"
    digest = _complete_digest("- **分数**：录取线700分。")
    rep = digestcheck.check_digest(_md_with_body(digest, body))
    assert "700" in rep.unverified_numbers


# ---------------- 跨段拼接（2026-12-03 新增）----------------
#
# 真实缺陷（2026-12-02 私家探校）：逐字稿上一段以「一梯度上700。」结束，
# 下一段以「12分以上…」开头，摘要生成了原文不存在的「700.12」。
# 普通未验证数字只提示；拼接数字物理上不存在于原文，必须进 ok 汇总。


def _stitch_body() -> str:
    pad = "这是一段用于拉长逐字稿的普通口语内容。" * 120
    return (
        "# 微信直播逐字稿\n\n"
        "- 会话 ID：`20261202_210246_nas_low`\n"
        "- 时长：00:15:21\n\n"
        "---\n\n"
        "**[14:22-15:00]** 27年的家长注意，还有个家长问给你说一梯度上700。\n\n"
        "**[15:00-15:21]** 12分以上能进天中的创新书院班是吧，我不知道哈。\n\n"
        f"{pad}\n"
    )


def test_paragraph_join_forms_finds_real_boundary():
    forms = digestcheck._paragraph_join_forms(_stitch_body())
    assert "700.12" in forms
    assert "70012" in forms


def test_stitched_number_detected_and_fails_ok():
    digest = _complete_digest(
        "- **报考**：2027届参考；家长提「一梯度上700.12分以上能进创新书院班」。")
    rep = digestcheck.check_digest(_md_with_body(digest, _stitch_body()))
    assert rep.stitched_numbers == ["700.12"]
    assert "700.12" in rep.unverified_numbers
    assert rep.ok is False, "拼接数字必须进 ok 汇总，不能只当提示"
    assert "跨段拼接" in rep.summary()


def test_stitched_detection_does_not_flag_the_two_source_numbers():
    """负向：700 和 12 各自都真实存在于逐字稿，不能被当成拼接数字。"""
    digest = _complete_digest(
        "- **报考**：2027届参考；一梯度上700分、12分以上都要看清楚。")
    rep = digestcheck.check_digest(_md_with_body(digest, _stitch_body()))
    assert rep.stitched_numbers == []
    assert rep.ok is True


def test_stitched_detection_not_triggered_by_normal_paragraphs():
    """负向：正常段落边界不能制造假阳性。"""
    body = (
        "# 微信直播逐字稿\n\n"
        "**[00:00-00:30]** 录取线700。\n\n"
        "**[00:30-01:00]** 12月还有一场直播。\n"
    )
    digest = _complete_digest("- **分数**：录取线700分；12月有直播。")
    rep = digestcheck.check_digest(_md_with_body(digest, body))
    assert rep.stitched_numbers == []
    assert rep.ok is True


def test_stitched_meta_is_flat_and_counted():
    digest = _complete_digest(
        "- **报考**：2027届参考；一梯度上700.12分以上。")
    rep = digestcheck.check_digest(_md_with_body(digest, _stitch_body()))
    meta = rep.to_meta()
    assert meta["stitched_numbers"] == 1
    assert all(isinstance(v, (bool, int, float)) for v in meta.values())


# ---------------- 中文数字与列式推导（2026-12-15 复盘）----------------
#
# 近 7 天 unverified_numbers 命中 3 场，逐条核对全是假阳性：
#   `两个半` → 摘要 `2.5小时`；`两百` → `200`；`一万五` → `1.5万`；
#   模型自己列式 `280元×50节=14000`、`7折约9800` 也被当成未验证数字。


def test_cn_number_value_core_cases():
    assert digestcheck._cn_number_value("两百") == 200
    assert digestcheck._cn_number_value("十二") == 12
    assert digestcheck._cn_number_value("一万五") == 15000
    assert digestcheck._cn_number_value("两千零五") == 2005
    assert digestcheck._cn_number_value("一点五") == 1.5
    assert digestcheck._cn_number_value("一百二十三") == 123
    assert digestcheck._cn_number_value("abc") is None


def test_two_and_half_matches_chinese_transcript():
    body = "# 微信直播逐字稿\n\n**[00:00-00:30]** 这场直播讲了两个半小时。\n"
    digest = _complete_digest("- **时长**：本场约 2.5 小时。")
    rep = digestcheck.check_digest(_md_with_body(digest, body))
    assert "2.5" not in rep.unverified_numbers


def test_arabic_matches_chinese_hundred_and_wan():
    body = ("# 微信直播逐字稿\n\n"
            "**[00:00-00:30]** 今年报名两百人，学费一万五。\n")
    digest = _complete_digest(
        "- **规模**：报名 200 人，学费 1.5万。\n")
    rep = digestcheck.check_digest(_md_with_body(digest, body))
    assert "200" not in rep.unverified_numbers
    assert "1.5" not in rep.unverified_numbers


def test_chinese_normalization_still_reports_wrong_number():
    """判别力：换算是为了消噪，不是什么都放过。"""
    body = "# 微信直播逐字稿\n\n**[00:00-00:30]** 今年报名两百人。\n"
    digest = _complete_digest("- **规模**：报名 300 人。\n")
    rep = digestcheck.check_digest(_md_with_body(digest, body))
    assert "300" in rep.unverified_numbers


def test_formula_derived_numbers_are_classified_separately():
    body = "# 微信直播逐字稿\n\n**[00:00-00:30]** 一节课 280 元，共 50 节。\n"
    digest = _complete_digest(
        "- **费用**：一节课 280 元，共 50 节，280元乘50节为14000元。\n"
        "- **折扣**：按 7折约9800元 计算。\n")
    rep = digestcheck.check_digest(_md_with_body(digest, body))
    assert "14000" not in rep.unverified_numbers
    assert "9800" not in rep.unverified_numbers
    assert "14000" in rep.derived_numbers
    assert "9800" in rep.derived_numbers
    assert rep.ok is True


def test_formula_detection_does_not_hide_prose_number():
    """普通叙述里的「约 712 分」不是列式，仍必须报未验证。"""
    body = "# 微信直播逐字稿\n\n**[00:00-00:30]** 录取线 600 分。\n"
    digest = _complete_digest("- **分数**：录取线约 712 分。\n")
    rep = digestcheck.check_digest(_md_with_body(digest, body))
    assert "712" in rep.unverified_numbers
    assert rep.derived_numbers == []


def test_formula_does_not_weaken_stitched_detection():
    """列式过滤不能吞掉 700.12 跨段拼接（既有硬失败语义）。"""
    digest = _complete_digest(
        "- **报考**：700.12乘2约1400，一梯度上700.12分以上。")
    rep = digestcheck.check_digest(_md_with_body(digest, _stitch_body()))
    assert "700.12" in rep.stitched_numbers
    assert rep.ok is False


def test_derived_numbers_in_meta():
    body = "# 微信直播逐字稿\n\n**[00:00-00:30]** 一节课 280 元，共 50 节。\n"
    digest = _complete_digest("- **费用**：280元乘50节=14000元。\n")
    rep = digestcheck.check_digest(_md_with_body(digest, body))
    assert rep.to_meta()["derived_numbers"] == len(rep.derived_numbers)

#
# 纯函数全绿不代表调用点正确：`to_meta()` 漏字段、`_attach_digest_quality`
# 写错属性，pytest 都只会吐一条 warning。这里必须走一遍 NAS 真实调用点。


def test_attach_digest_quality_real_call_path(tmp_path):
    """走 nas_runner._attach_digest_quality：meta 落盘且日志可见。"""
    from wxlive import nas_runner

    digest = _complete_digest(
        "- **报考**：2027届参考；一梯度上700.12分以上。")
    md = _md_with_body(digest, _stitch_body())
    json_p = tmp_path / "job.json"
    json_p.write_text("{}", encoding="utf-8")

    class _Runner:
        def __init__(self):
            self.logs: list[tuple[str, str]] = []

        def _append_log(self, job_id, msg):
            self.logs.append((job_id, msg))

    doc: dict = {}
    runner = _Runner()
    meta = nas_runner._attach_digest_quality(
        runner, "j1", doc, json_p, md, digest_stats=None)

    assert meta["stitched_numbers"] == 1
    assert meta["ok"] is False
    assert doc["meta"]["digest_quality"]["stitched_numbers"] == 1
    assert any("跨段拼接" in msg for _, msg in runner.logs)


def _complete_digest(topic: str) -> str:
    """五章节齐全的摘要，避免「缺章节」掩盖数字判据的效果。"""
    return (
        "## 一句话概括\n本场讲天河中学的名额分配与报考建议。\n\n"
        f"## 主要话题\n{topic}\n\n"
        "## 提到的学校与评价\n"
        + "- 天河中学 — 名额分配门槛627分，2026年第三批676分。\n" * 3
        + "\n## 可执行建议\n"
        + "- 先看第二梯度线，再看名额分配控制线627分。\n" * 3
        + "\n## 需要存疑的点\n"
        + "- 627分为直播口述，需以官方文件为准。\n" * 3
    )

