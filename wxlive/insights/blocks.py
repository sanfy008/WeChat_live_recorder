"""要点分层切块 + 按实体筛选。

## 为什么要先筛块再喂模型

试点对比（同一批语料）：

| 喂法 | 华实产出 |
|---|---|
| 只喂「提及华实」的段落块（22 场 / 82 块） | 55 条 |
| 整份要点直接喂（22 场，每场 7k–18k 字） | 实测 7 场只有 12 条 |

差别不在模型，在信噪比：整份要点里绝大部分内容与目标实体无关，模型
按「宁可少抽」的规则会把真正的提及一起漏掉。先筛块还能顺带省 token。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .registry import Entity

HEADING = re.compile(r"^#{1,6}\s")


@dataclass
class Block:
    heading: str
    body: str

    @property
    def text(self) -> str:
        return (self.heading + chr(10) + self.body).strip()

    def __len__(self) -> int:
        return len(self.text)


def split_blocks(text: str) -> list[Block]:
    """按任意级标题切块。标题下的正文归到该块，直到下一个标题。"""
    out: list[Block] = []
    heading, body = "", []
    for line in (text or "").splitlines():
        if HEADING.match(line):
            if heading or body:
                out.append(Block(heading, chr(10).join(body).strip()))
            heading, body = line.strip(), []
        else:
            body.append(line)
    if heading or body:
        out.append(Block(heading, chr(10).join(body).strip()))
    return [b for b in out if b.heading or b.body]


def select(blocks: list[Block], entity: Entity) -> list[Block]:
    """只留真正提到该实体的块。

    判定在「标题 + 正文」整体上做，且先抹掉 exclude 词：
    整块只有「黄埔华实」的段落必须被丢掉，不能因为含「华实」两个字混进来。
    """
    picked: list[Block] = []
    for b in blocks:
        text = b.text
        if entity.mention_hit(text) is None:
            continue
        residual = entity.strip_excluded(text)
        if entity.mention_hit(residual) is None:
            continue
        picked.append(b)
    return picked


def scrub_lines(text: str, entity: Entity) -> str:
    """行级清洗：删掉只提到排除项的行。

    块级筛选挡不住这种情况——「提到的学校与评价」一节里，
    `黄埔华初/黄埔华实 — 同一所` 和 `天河华实 — 全科均分第一` 是相邻两行，
    整块含真提及所以会被保留，黄埔那行就跟着进了 prompt。
    校验层会拒收，但没必要让模型看见——看见了就容易照抄。
    """
    kept: list[str] = []
    for line in text.splitlines():
        if entity.excluded_hit(line) and entity.mention_hit(entity.strip_excluded(line)) is None:
            continue
        kept.append(line)
    return chr(10).join(kept)


def render_for_prompt(blocks: list[Block], session: str,
                      entity: Entity | None = None) -> str:
    """拼成带场次头的文本，供 prompt 使用。"""
    parts: list[str] = []
    for b in blocks:
        body = scrub_lines(b.body, entity) if entity is not None else b.body
        if entity is not None and b.body.strip() and not body.strip():
            continue  # 正文被清空，留个空标题只会误导模型
        head = f"## [{session}] {b.heading}"
        parts.append(head + (chr(10) + body if body else ""))
    return (chr(10) * 2).join(parts)


def chunk_blocks(blocks: list[Block], limit: int) -> list[list[Block]]:
    """按块累积分组，尽量不把一个段落块劈成两半。"""
    groups: list[list[Block]] = []
    cur: list[Block] = []
    size = 0
    for b in blocks:
        n = len(b) + 2
        if cur and size + n > limit:
            groups.append(cur)
            cur, size = [], 0
        cur.append(b)
        size += n
    if cur:
        groups.append(cur)
    return groups
