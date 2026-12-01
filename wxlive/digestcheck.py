"""AI 要点的结构体检：把「总结写得敷衍」变成可量化信号。

## 为什么要单独一项

`artifacts.check_segments` 只看**逐字稿**（繁简/幻觉/纯标点）。它通过，
不等于总结可用。实测 24 场真实产物里就有一类静默缺陷：

| 场次 | 逐字稿 | 总结 | 「提到的学校与评价」 |
|---|---|---|---|
| 方老师5天通关小阶思维首发 | 53,478 字 | 4,181 字 | 2 行（其中 1 行是「无具体学校名」） |
| 英语大招方法技巧 | 31,862 字 | 5,583 字 | **整节缺失** |
| 从校内满分到一线名校 | 49,308 字 | 8,856 字 | **整节缺失** |

这些产物 `llm_status=ok`、结构齐全、读起来通顺 —— 与 `MEMORY.md §1.2`
记的「看起来正常比报错更危险」是同一类问题。数据抓到了才是缺陷，
抓不到就只能靠人一场场翻。

## 判据（全部是廉价本地计算，不调 LLM）

1. `missing_sections` —— 五个约定章节缺了哪个
2. `thin_sections` —— 章节存在但内容量远低于同批次水平
3. `suspicious_ratio` —— 总结长度 / 逐字稿长度 落在异常区间
4. `unverified_numbers` —— 总结里出现、逐字稿里找不到的数字

## 只报告，不改写

和 `artifacts` 一样：负责让问题可见，不猜、不自动重跑，
以免把本来正常的慢场次当成缺陷烧掉预算。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import mdview

# 约定的五个章节。比对时用归一化后的标题前缀，容忍模型加的括号说明。
EXPECTED_SECTIONS = (
    "一句话概括",
    "主要话题",
    "提到的学校与评价",
    "可执行建议",
    "需要存疑的点",
)

# 章节「太薄」的绝对下限（字符）。正常产出里最薄的是逐一校评价，
# 10 行以内基本等于只列了校名没给评价。
THIN_SECTION_CHARS = 120

# 这两节天生就短：「一句话概括」按定义只有一两句；
# 「需要存疑的点」在信息干净的场次里可以一笔带过。
# 拿同一把尺子量它们只会制造噪音。
_NOT_JUDGED_FOR_THINNESS = frozenset({"一句话概括", "需要存疑的点"})

# 总结/逐字稿长度比的异常区间。
#
# 实测 24 场真实产物的分布（逐字稿 >= 8000 字的部分）：
#   最低 7.5%（79,263 字 -> 5,928 字）、7.8%、12.0% … 中位 25.8% … 最高 47.0%
# 所以下限取 6%：低于它才叫「一场两小时直播只总结出几行字」。
# 一开始写的是 5%，但真实最低值就是 7.5% —— 门槛贴着最低值，
# 等于永远不报警，是个能通过却抓不到东西的假判据。
RATIO_HIGH = 0.60
RATIO_LOW = 0.06

# 逐字稿短于这个长度时，不按比例判「敷衍」。
# 实测有 61~62 句、两千多字的短场次（带完整学校对比表，比例 100%+），
# 它们的总结长度由内容决定，拿比例去卡只会误报。
# 5000 的依据：真实产物里最小的「完整场次」正文约 5,584 字。
MIN_BODY_CHARS = 5000

_NUM_RE = re.compile(r"\d+(?:\.\d+)?")


@dataclass
class DigestReport:
    """一次要点体检的结果。0 / 空表示通过。"""

    has_digest: bool = False
    digest_chars: int = 0
    body_chars: int = 0
    missing_sections: list[str] = field(default_factory=list)
    thin_sections: list[str] = field(default_factory=list)
    ratio: float = 0.0
    ratio_suspicious: str = ""          # "high" / "low" / ""
    unverified_numbers: list[str] = field(default_factory=list)
    placeholder_digest: bool = False    # 总结是「(要点整理失败…)」占位符
    # LLM 侧报告的截断/失败（来自 `meta.text.digest`）。三态：
    #   ""        —— 没拿到这个信号（老产物）
    #   "soft"    —— 撞了续写上限，但五个章节齐全、结尾正常 → 疑似误报
    #   "hard"    —— 续写用尽且章节缺失/占位符 → 真的不完整
    truncation: str = ""

    @property
    def ok(self) -> bool:
        return not (
            self.placeholder_digest
            or self.missing_sections
            or self.ratio_suspicious == "low"
            or self.truncation == "hard"
        )

    def summary(self) -> str:
        if not self.has_digest:
            return "AI 要点：未生成"
        if self.ok and not self.thin_sections and not self.unverified_numbers:
            return (f"AI 要点自检通过（{self.digest_chars} 字，"
                    f"占逐字稿 {self.ratio:.0%}）")
        parts = []
        if self.placeholder_digest:
            parts.append("要点是失败占位符")
        if self.missing_sections:
            parts.append("缺章节：" + "、".join(self.missing_sections))
        if self.thin_sections:
            parts.append("章节过薄：" + "、".join(self.thin_sections))
        if self.ratio_suspicious:
            parts.append(f"长度比异常（{self.ratio:.0%}）")
        if self.truncation == "hard":
            parts.append("摘要被截断且章节不全")
        elif self.truncation == "soft":
            parts.append("撞了续写上限但章节齐全（疑似误报）")
        return "AI 要点自检： " + "；".join(parts)

    def to_meta(self) -> dict:
        """扁平数值化，便于跨场次比对（与 artifacts.QualityReport 同风格）。"""
        return {
            "has_digest": self.has_digest,
            "ok": self.ok,
            "digest_chars": self.digest_chars,
            "ratio": round(self.ratio, 3),
            "missing_sections": len(self.missing_sections),
            "thin_sections": len(self.thin_sections),
            "unverified_numbers": len(self.unverified_numbers),
            **({"ratio_suspicious": self.ratio_suspicious} if self.ratio_suspicious else {}),
            **({"placeholder_digest": True} if self.placeholder_digest else {}),
            **({"truncation": self.truncation} if self.truncation else {}),
        }


def _section_texts(digest: str) -> dict[str, str]:
    """把总结按二级标题切块，键为归一化后的标题。"""
    out: dict[str, str] = {}
    cur = ""
    buf: list[str] = []
    for line in (digest or "").splitlines():
        m = re.match(r"^##\s+(.+?)\s*$", line)
        if m:
            if cur:
                out[cur] = "\n".join(buf).strip()
            # 去掉括号补充说明，只留主标题
            cur = re.sub(r"[（(][^（()）]*[)）]\s*$", "", m.group(1).strip()).strip()
            buf = []
            continue
        if cur:
            buf.append(line)
    if cur:
        out[cur] = "\n".join(buf).strip()
    return out


def check_digest(md_text: str, *, max_numbers: int = 8,
                 digest_stats: dict | None = None) -> DigestReport:
    """体检一份产物里的 AI 要点。md_text 是完整产物（含逐字稿）。

    ## digest_stats 为什么必须进来

    2026-12-01 实测：任务 `20261201_080110_3da839` 的
    `meta.text.digest.ok = False`、`failed_chunks = ["第1部分摘要续写 2 次后仍被截断"]`，
    但 `digest_quality.ok = True` —— 因为这个自检**完全没看** LLM 侧的截断信号，
    只查章节齐不齐。真截断也照样打绿勾。

    反方向同样有问题：同一场的摘要其实**五章节齐全、结尾正常**，
    只是分段摘要在 `max_continuations=2` 用尽时被标了 `truncated`。
    直接按 `ok=False` 判失败，就会把一场完好的摘要判成缺陷。

    所以这里做**三态**，而不是二值：
      - 有截断信号 **且** 章节缺失/占位 → `hard`（真的不完整，判失败）
      - 有截断信号 **但** 章节齐全、结尾正常 → `soft`（疑似误报，只提示）
      - 没有截断信号 → 不判（老产物）
    """
    rep = DigestReport()
    body, digest = mdview.split_md(md_text or "")
    rep.body_chars = len(body)
    rep.digest_chars = len(digest)
    rep.has_digest = bool(digest.strip())
    if not rep.has_digest:
        return rep

    # build_digest 失败时会返回 "(要点整理失败: ...)" 并原样落盘
    if digest.lstrip().startswith(("# AI 整理要点",)) and "要点整理失败" in digest[:400]:
        rep.placeholder_digest = True

    secs = _section_texts(digest)
    for name in EXPECTED_SECTIONS:
        if name not in secs:
            rep.missing_sections.append(name)
        elif name not in _NOT_JUDGED_FOR_THINNESS and len(secs[name]) < THIN_SECTION_CHARS:
            rep.thin_sections.append(name)

    if rep.body_chars:
        rep.ratio = rep.digest_chars / rep.body_chars
        if rep.ratio > RATIO_HIGH:
            rep.ratio_suspicious = "high"
        elif rep.ratio < RATIO_LOW and rep.body_chars >= MIN_BODY_CHARS:
            # 只在逐字稿本身够长时才判「敷衍」。
            # 实测有 3 场只有 61~62 句、两千多字的短场次，
            # 它们的总结短是**应该的**，按比例一刀切会把正常产物判成失败。
            rep.ratio_suspicious = "low"

    # 数字回验：总结里出现、逐字稿里找不到的数字。
    # 这是**启发式**，只用来提示人工复核（可能是模型算出来的派生数字，
    # 也可能真是编的），所以不做自动处置。
    nums = sorted({n for n in _NUM_RE.findall(digest) if len(n) >= 2})
    missing = [n for n in nums if n not in body]
    rep.unverified_numbers = missing[:max_numbers]

    # ---- LLM 侧截断信号（见函数注释的三态说明）----
    if digest_stats:
        flagged = (digest_stats.get("ok") is False
                   or bool(digest_stats.get("failed_chunks"))
                   or bool(digest_stats.get("truncated")))
        if flagged:
            # 章节缺失 / 占位符 → 真的不完整；否则只是撞了续写上限
            incomplete = bool(rep.missing_sections or rep.placeholder_digest)
            rep.truncation = "hard" if incomplete else "soft"
    return rep
