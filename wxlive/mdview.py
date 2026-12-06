"""产物 .md 的「AI 要点 / 逐字稿」拆分读取与重排。

## 为什么需要这一层

产物 `.md` 的历史布局是 **逐字稿在前、AI 总结追加在文末**。
实测 24 场真实产物，总结的起始位置分布如下：

| 场次 | 逐字稿 | AI 总结 | 总结在文件中的位置 |
|---|---|---|---|
| 父母洞见（2492 句） | 79,271 字 | 5,929 字 | 93% |
| 各豪门一线业主的进度 | 42,139 字 | 10,557 字 | 80% |
| 深度聊聊广附 | 32,909 字 | 11,520 字 | 74% |
| 北师大三三讲英语 | 12,434 字 | 2,845 字 | 81% |

想看一眼结论，得先滚过 4 万~8 万字的逐字稿。**内容是对的，摆放顺序把它埋掉了。**

## 两件事

1. `compose_md()` —— 写入端用它把总结排在最前面。新产物直接可读。
2. `split_md()` —— 读取端用它把一份 md 拆成两段，供网页分成两个页签。

`split_md` **必须同时认两种布局**：磁盘上已有的旧产物不重写、不迁移，
读的时候照样要拆得对。判据是 `# AI 整理要点` 与 `# 微信直播逐字稿` 两个标题的
相对位置 —— 正文是口语转写，不会自然出现这两行。
"""

from __future__ import annotations

import re

# 追加段落的分隔标记。与 nas_runner / session 的写入端保持同一字面量。
DIGEST_HEADING = "# AI 整理要点"

_DIGEST_RE = re.compile(r"^[ \t]*#[ \t]*AI[ \t]*整理要点[ \t]*$", re.MULTILINE)
_BODY_RE = re.compile(r"^[ \t]*#[ \t]*微信直播逐字稿", re.MULTILINE)

# 段与段之间的 `---` 分隔线，切分时要剥掉，否则某一侧会渲染出悬空横线。
_RULE_TAIL_RE = re.compile(r"(?:\s*\n\s*---\s*)+\s*$")
_RULE_HEAD_RE = re.compile(r"^\s*---\s*\n+")

# `build_digest` 要求模型输出的五个二级标题。
# prompt 里带了括号说明（「## 主要话题（每个话题列出讨论的具体内容）」），
# 模型有时会原样抄进标题，于是成品里出现一整句操作说明。
_CANONICAL_SECTIONS = (
    "一句话概括",
    "主要话题",
    "提到的学校与评价",
    "可执行建议",
    "需要存疑的点",
)
_TRAILING_PAREN_RE = re.compile(r"[（(][^（()）]*[)）]\s*$")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")


def normalize_digest(digest: str) -> str:
    """规整模型返回的要点正文（只动标题，不动内容）。

    2026-12-06 扫了 17 份新布局产物，发现两类标题问题：

    1. **重复的一级标题** —— 模型偶尔自带 `# 小林升学直播结构化整理`，
       而写入端又会补 `# AI 整理要点`（`split_md` 靠它切分），
       一份文件因此有两个 H1。出现在开头的「文档标题」直接丢弃；
       出现在正文中间的 H1 降为 H2，避免把一个文件切成两篇。
    2. **括号说明漏进标题** —— 模型把 prompt 里的
       `## 主要话题（每个话题列出讨论的具体内容）` 当标题抄了下来。
       只对五个标准章节名去掉尾部括号，`### 1. xxx（一）` 这类真标题不动。

    函数本身必须幂等：`normalize(normalize(x)) == normalize(x)`。
    """
    out: list[str] = []
    emitted = False
    for line in (digest or "").splitlines():
        m = _HEADING_RE.match(line)
        if not m:
            if line.strip():
                emitted = True
            out.append(line)
            continue

        level = len(m.group(1))
        title = m.group(2).strip()
        if level == 1:
            if title == DIGEST_HEADING.lstrip("# ").strip():
                out.append(DIGEST_HEADING)
                emitted = True
                continue
            if not emitted:
                # 开头的文档标题：写入端会补 `# AI 整理要点`，
                # 留着等于两个 H1，而且它下面没有正文。
                continue
            level = 2

        if level == 2:
            base = _TRAILING_PAREN_RE.sub("", title).strip()
            if base in _CANONICAL_SECTIONS:
                title = base

        out.append("#" * level + " " + title)
        emitted = True

    # 去掉因丢标题而留下的开头空行。
    while out and not out[0].strip():
        out.pop(0)
    return "\n".join(out).strip()


def _strip_rule_tail(text: str) -> str:
    return _RULE_TAIL_RE.sub("", text.rstrip()).strip()


def compose_md(body: str, digest: str = "", *, header: str = "") -> str:
    """拼装产物 md：**AI 总结在前，逐字稿在后**。

    没有总结时退化成「header + 逐字稿」，与旧行为一致。

    注意：`build_digest` 返回的正文以 `## 一句话概括` 开头，**不带**大标题。
    旧代码由写入端补 `# AI 整理要点`，这里必须同样补上 —— 否则新产物
    失去切分标记，`split_md` 就再也拆不出总结了。
    """
    digest = normalize_digest(digest)
    body = (body or "").strip()
    transcript = (header.rstrip() + "\n\n" + body).strip() if header else body
    if not digest:
        return transcript + "\n"
    if not _DIGEST_RE.search(digest.split("\n", 1)[0] + "\n"):
        digest = f"{DIGEST_HEADING}\n\n{digest}"
    return f"{digest}\n\n---\n\n{transcript}\n"


def split_md(md_text: str) -> tuple[str, str]:
    """把产物 md 拆成 (逐字稿, AI 总结)。两者都自带标题行。

    - 没有总结段 → `(全文, "")`，调用方无需分支。
    - 同时支持「总结在末尾」（历史布局）与「总结在开头」（新布局）。
    - 只按**第一个**标记切分：正文若恰好引用了这句话，不会被当成第二段。
    """
    text = md_text or ""
    if not text.strip():
        return "", ""

    d = _DIGEST_RE.search(text)
    t = _BODY_RE.search(text)

    if d and (t is None or d.start() < t.start()):
        # 新布局：总结在前
        head = text[: d.start()]
        if t is not None:
            digest = text[d.start(): t.start()]
            body = text[t.start():]
        else:
            digest, body = text[d.start():], ""
        # 有的产物没有逐字稿标题，此时 head 属于逐字稿一侧
        if t is None and head.strip():
            body = head + (("\n\n" + body) if body else "")
        return _strip_rule_tail(body), _strip_rule_tail(digest)

    if d:
        # 历史布局：总结在末尾
        return _strip_rule_tail(text[: d.start()]), _strip_rule_tail(text[d.start():])

    return _strip_rule_tail(text), ""


def has_digest(md_text: str) -> bool:
    """这份产物是否带 AI 总结。"""
    return bool(_DIGEST_RE.search(md_text or ""))


def digest_stats(md_text: str) -> dict:
    """给列表页/接口用的轻量摘要：有没有总结、各段多大。"""
    body, dig = split_md(md_text)
    return {
        "has_digest": bool(dig),
        "body_chars": len(body),
        "digest_chars": len(dig),
    }


def digest_sections(digest: str) -> list[dict]:
    """列出总结里的二级标题，供网页做章节导航。

    返回 `[{"title": "一句话概括", "level": 2}, ...]`。
    标题里的括号说明（如「主要话题（每个话题列出讨论的具体内容）」）一并清掉：
    那是写给模型的指令，不该出现在目录里。
    """
    out: list[dict] = []
    for line in (digest or "").splitlines():
        m = re.match(r"^(#{2,3})\s+(.+?)\s*$", line)
        if not m:
            continue
        title = m.group(2).strip()
        # 去掉结尾的括号补充说明（中英文括号都处理）
        title = re.sub(r"[（(][^（()）]*[)）]\s*$", "", title).strip()
        if title:
            out.append({"title": title, "level": len(m.group(1))})
    return out
