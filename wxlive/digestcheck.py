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

# 年份后缀：逐字稿里的 `27年` / `27届` / `27级` 都指 2027。
_YEAR_SUFFIXES = ("年", "届", "级")
_YEAR4_RE = re.compile(r"^20\d{2}$")

# 段落切分与首尾数字。逐字稿段落之间用空行分隔；每段开头的
# `**[mm:ss-mm:ss]**` 时间戳必须在取「段首数字」前剥掉，
# 否则每段都会以 `15`、`22` 这类时间戳数字开头，制造大量假边界。
_PARA_SPLIT_RE = re.compile(r"\n\s*\n")
_LEAD_TS_RE = re.compile(r"^\s*(?:\*\*\[[^\]]+\]\*\*|\[[^\]]+\])\s*")
_TRAILING_NUM_RE = re.compile(r"(\d+(?:\.\d+)?)\D*$")
_LEADING_NUM_RE = re.compile(r"^\D*(\d+(?:\.\d+)?)")
_META_LINE_RE = re.compile(
    r"^[-*]\s*(会话|开始时间|时长|句数|段落|音频文件|本文件|需要)")


def _number_candidates(n: str, *, year_context: bool = False) -> list[str]:
    """返回数字 n 在逐字稿里所有可接受的字面形态。

    纯函数，便于单测。判据是「归一后能找到」，不是「字面相等」：

    | 摘要写法 | 逐字稿写法 | 归一后候选 |
    |---|---|---|
    | `2027`（4 位年份） | `27年` / `27届` | `2027`, `27年`, `27届`, `27级` |
    | `27年`（2 位年份） | `2027年` / `2027` | `27年`, `2027`, `2027年` … |
    | `700分` | `700` | `700` |
    | `85%` | `85` | `85` |

    单位/百分号在 `_normalize_number_literal` 里先剥掉；这里只处理年份的
    双向映射。2 位数字只有在**摘要里紧跟 年/届/级**时才按年份展开，
    避免把 `12分` 这种普通数量误映射成 `2012`。
    """
    m = _NUM_RE.match((n or "").strip())
    if not m:
        return []
    n = m.group(0)
    forms = [n]

    if _YEAR4_RE.match(n):
        yy = n[-2:]
        forms += [f"{yy}{suffix}" for suffix in _YEAR_SUFFIXES]
    elif year_context and n.isdigit() and len(n) == 2:
        full = f"20{n}"
        forms.append(full)
        forms += [f"{full}{suffix}" for suffix in _YEAR_SUFFIXES]
        forms += [f"{n}{suffix}" for suffix in _YEAR_SUFFIXES]

    # 去重且保持顺序，便于测试断言。
    seen: set[str] = set()
    out: list[str] = []
    for form in forms:
        if form not in seen:
            seen.add(form)
            out.append(form)
    return out


def _normalize_number_literal(token: str) -> str:
    """把 `700分` / `85%` / `12人` 归一成裸数字 `700` / `85` / `12`。

    单独抽出来是为了让「摘要带单位、逐字稿不带单位」这条规则可单测，
    而不是散落在 `check_digest` 里。
    """
    m = _NUM_RE.match((token or "").strip())
    return m.group(0) if m else ""


def _number_in_text(form: str, text: str) -> bool:
    """form 是否出现在 text 里。

    这里**故意保留宽松的子串语义**，不做数字边界匹配。原因是 ASR 会把
    相邻的两个数字粘成一个 token：摘要 `116/120`、`120—125`，逐字稿却是
    `116120`、`120125`。若按边界判，`116`/`125` 会被误报成「逐字稿里没有」。
    旧行为就是子串匹配，这里不回退它。

    「凭空造数」由 `_stitched_numbers` 单独判断：拼接出来的形态在原文里
    根本不存在（`700.12` 不会出现在 `700。12` 里），子串匹配同样找不到。
    """
    return bool(form) and form in (text or "")


def _digest_numbers(digest: str) -> dict[str, bool]:
    """摘要里的数字 → 是否处于年份上下文（紧跟 年/届/级）。"""
    out: dict[str, bool] = {}
    text = digest or ""
    for m in _NUM_RE.finditer(text):
        n = m.group(0)
        if len(n) < 2:
            continue
        tail = text[m.end():m.end() + 1]
        out[n] = out.get(n, False) or (tail in _YEAR_SUFFIXES)
    return out


def _body_paragraphs(body: str) -> list[str]:
    """切出逐字稿正文段落，剥掉标题、元信息与段首时间戳。"""
    out: list[str] = []
    for block in _PARA_SPLIT_RE.split(body or ""):
        block = block.strip()
        if not block:
            continue
        first = block.splitlines()[0].strip()
        if first.startswith(("#", ">", "---", "|")):
            continue
        if _META_LINE_RE.match(first):
            continue
        block = _LEAD_TS_RE.sub("", block, count=1).strip()
        if block:
            out.append(block)
    return out


def _paragraph_join_forms(body: str) -> set[str]:
    """所有「上一段结尾数字 + 下一段开头数字」拼出来的数字形态。

    真实缺陷（2026-12-02 私家探校）：上一段以 `一梯度上700。` 结束，
    下一段以 `12分以上…` 开头，摘要生成了逐字稿里不存在的 `700.12`。
    这里同时给出无小数点（`70012`）与带小数点（`700.12`）两种形态。
    """
    forms: set[str] = set()
    paras = _body_paragraphs(body)
    for left, right in zip(paras, paras[1:]):
        lm = _TRAILING_NUM_RE.search(left)
        rm = _LEADING_NUM_RE.match(right)
        if not lm or not rm:
            continue
        lnum, rnum = lm.group(1), rm.group(1)
        if len((lnum + rnum).replace(".", "")) < 3:
            continue
        for form in (lnum + rnum, f"{lnum}.{rnum}"):
            if form.count(".") <= 1:
                forms.add(form)
    return forms


def _stitched_numbers(body: str, numbers: list[str]) -> list[str]:
    """numbers 里哪些只能由相邻段落首尾拼接得到（逐字稿中并不存在）。"""
    forms = _paragraph_join_forms(body)
    if not forms:
        return []
    return [n for n in numbers if n in forms and not _number_in_text(n, body)]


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
    # 跨段拼接数字：逐字稿里不存在，只有把相邻两段的首尾数字粘起来才
    # 能得到（真实案例 `700。` + `12分` → `700.12`）。这比普通
    # unverified 更硬：普通未验证数字可能是模型算出来的派生值，而拼接
    # 数字在物理上就不存在于原文，属于凭空造数，因此进 ok 汇总。
    stitched_numbers: list[str] = field(default_factory=list)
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
            or self.stitched_numbers
        )

    def summary(self) -> str:
        if not self.has_digest:
            return "AI 要点：未生成"
        if (self.ok and not self.thin_sections and not self.unverified_numbers
                and not self.stitched_numbers):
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
        if self.stitched_numbers:
            parts.append("跨段拼接数字：" + "、".join(self.stitched_numbers))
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
            "stitched_numbers": len(self.stitched_numbers),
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
        if rep.ratio > RATIO_HIGH and rep.body_chars >= MIN_BODY_CHARS:
            # 上限和下限用同一个「短稿豁免」门槛，理由对称：
            # 2026-12-02 `20261202_204722_9bcd8f`（147 句 / 正文约 4.9k 字）
            # 摘要 3422 字 = 70%，日志打了「长度比异常（70%）」——
            # 但一场 15 分钟的直播写出 3.4k 字的结构化要点是正常的，
            # 短稿的摘要占比天然偏高。只在正文够长时才判「像抄逐字稿」。
            rep.ratio_suspicious = "high"
        elif rep.ratio < RATIO_LOW and rep.body_chars >= MIN_BODY_CHARS:
            # 只在逐字稿本身够长时才判「敷衍」。
            # 实测有 3 场只有 61~62 句、两千多字的短场次，
            # 它们的总结短是**应该的**，按比例一刀切会把正常产物判成失败。
            rep.ratio_suspicious = "low"

    # 数字回验：总结里出现、逐字稿里找不到的数字。
    # 这是**启发式**，只用来提示人工复核（可能是模型算出来的派生数字，
    # 也可能真是编的），所以普通未验证数字不做自动处置。
    #
    # 但「跨段拼接数字」是另一回事：它物理上不存在于原文，是模型把
    # 上一段结尾和下一段开头的数字粘起来造的（真实案例 700。+12分 →
    # 700.12）。这类进 ok 汇总，不能只当提示。
    numbers = _digest_numbers(digest)
    missing: list[str] = []
    for n, year_context in sorted(numbers.items()):
        forms = _number_candidates(n, year_context=year_context)
        if not any(_number_in_text(form, body) for form in forms):
            missing.append(n)
    rep.unverified_numbers = missing[:max_numbers]
    rep.stitched_numbers = _stitched_numbers(body, missing)[:max_numbers]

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
