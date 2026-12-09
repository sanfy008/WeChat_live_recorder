"""实体登记表：canonical 名 + 别名 + 排除项 + 歧义项。

## 为什么排除项要单独一个字段

试点的真实事故：corpus 里有一句「黄埔华初/黄埔华实 — 同一所」。
`黄埔华实` 里含 `华实` 两个字，任何子串匹配都会把它并进天河华实，
凭空造出「华实分层可达 A、与黄埔华初同一所」——而档案里同时存在
「天河华实与黄埔华初不是同一学校」。这不是幻觉数字，是**实体合并错误**，
比数字幻觉更难发现，因为每条 quote 都能在原文里查到。

所以判定顺序是：先把 exclude 词从文本里抹掉，再在残余文本里找别名。
`黄埔华实` 抹掉后不剩 `华实`，自然被拒收。

## ambiguous 字段

`天河省实` 在原文里既可能指天省（天河省实的简称），也可能指另一所学校
（同一场里并列讲「天省费用」和「天河省实第一年遇冷」）。这类不拒收，
但会打 `ambiguous_alias` 标记、进「存疑」区，不参与冲突判定。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_ENTITIES: list[dict] = [
    {
        "key": "华实",
        "prefix": "HS",
        "type": "学校",
        "aliases": ["华实", "天河华实"],
        "exclude": ["黄埔华实", "黄埔华实初"],
        "ambiguous": [],
        "notes": "天河区民办。黄埔华实是另一所，禁止合并。",
    },
    {
        "key": "天省",
        "prefix": "TS",
        "type": "学校",
        "aliases": ["天省"],
        "exclude": [],
        "ambiguous": ["天河省实", "省实天河"],
        "notes": "天河省实/省实天河在原文中口径不一，需人工确认是否同校。",
    },
]


@dataclass
class Entity:
    key: str
    prefix: str = ""
    aliases: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)
    ambiguous: list[str] = field(default_factory=list)
    type: str = "学校"
    notes: str = ""

    def id_prefix(self) -> str:
        return self.prefix or "E"

    @property
    def all_terms(self) -> list[str]:
        return [*self.aliases, *self.ambiguous]

    def strip_excluded(self, text: str) -> str:
        out = text
        for term in self.exclude:
            out = out.replace(term, "")
        return out

    def alias_hit(self, text: str) -> str | None:
        """返回命中的别名；exclude 词已先被抹掉。"""
        residual = self.strip_excluded(text)
        for term in self.aliases:
            if term in residual:
                return term
        return None

    def excluded_hit(self, text: str) -> str | None:
        for term in self.exclude:
            if term in text:
                return term
        return None

    def mention_hit(self, text: str) -> tuple[str, bool] | None:
        """返回 (命中的写法, 是否为歧义写法)。

        歧义写法（如「天河省实」）**不拒收**：它可能真的指该实体，只是
        口径没讲清。拒收会丢信息，合并会造假，所以保留 + 打标 + 进存疑区。
        """
        residual = self.strip_excluded(text)
        for term in self.aliases:
            if term in residual:
                return term, False
        for term in self.ambiguous:
            if term in residual:
                return term, True
        return None

    def ambiguous_hit(self, text: str) -> str | None:
        residual = self.strip_excluded(text)
        for term in self.ambiguous:
            if term in residual:
                return term
        return None

    def mentions(self, text: str) -> bool:
        """整篇文档层面的粗筛：只要出现过任一写法就算提及。"""
        return any(t in text for t in self.all_terms)


def load(path: Path | None) -> list[Entity]:
    """读取登记表；文件不存在时返回内置默认（不落盘）。"""
    if path is None or not path.exists():
        return [Entity(**e) for e in DEFAULT_ENTITIES]
    raw = json.loads(path.read_text(encoding="utf-8"))
    items = raw.get("entities") if isinstance(raw, dict) else raw
    return [Entity(**e) for e in items]


def save(entities: list[Entity], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, "entities": [e.__dict__ for e in entities]}
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def find(entities: list[Entity], key: str) -> Entity | None:
    for e in entities:
        if e.key == key:
            return e
    return None
