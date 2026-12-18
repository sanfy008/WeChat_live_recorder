"""实体登记表：支持学校（school）与政策/专题（topic）双轴，并与 lexicon/xsc.json 对齐。

## 为什么排除项要单独一个字段

试点的真实事故：corpus 里有一句「黄埔华初/黄埔华实 — 同一所」。
`黄埔华实` 里含 `华实` 两个字，任何子串匹配都会把它并进天河华实，
凭空造出「华实分层可达 A、与黄埔华初同一所」——而档案里同时存在
「天河华实与黄埔华初不是同一学校」。这不是幻觉数字，是**实体合并错误**，
比数字幻觉更难发现，因为每条 quote 都能在原文里查到。

所以判定顺序是：先把 exclude 词从文本里抹掉，再在残余文本里找别名。
`黄埔华实` 抹掉后不剩 `华实`，自然被拒收。

## 双轴设计（school + topic）

- school：内置广州小升初高频校（带多校区 exclude 防误并），并自动挂接 `lexicon/xsc.json`
  中的 `school_aliases` / `schools` 实现长尾学校不遗漏。
- topic：内置 7 大高频政策与专题维度（密考与点招 / 阳光分班与分层 / 简历与杯赛门槛 /
  摇号与对口政策 / 中招与出口趋势 / 学科规划与机构 / 择校策略与家庭决策）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from .schema import safe_filename, stable_prefix

# 保留最小默认表供旧单测与显式 --entity 路径兼容
DEFAULT_ENTITIES: list[dict] = [
    {
        "key": "华实",
        "prefix": "HS",
        "type": "学校",
        "kind": "school",
        "aliases": ["华实", "天河华实"],
        "exclude": ["黄埔华实", "黄埔华实初", "黄埔华初"],
        "ambiguous": [],
        "notes": "天河区民办。黄埔华实是另一所，禁止合并。",
    },
    {
        "key": "天省",
        "prefix": "TS",
        "type": "学校",
        "kind": "school",
        "aliases": ["天省"],
        "exclude": [],
        "ambiguous": ["天河省实", "省实天河"],
        "notes": "天河省实/省实天河在原文中口径不一，需人工确认是否同校。",
    },
]

# 基于 46 场真实语料频次与多校区防碰撞规则整理的高频校表
CURATED_SCHOOLS: list[dict] = [
    *DEFAULT_ENTITIES,
    {
        "key": "黄埔华实",
        "prefix": "HPHS",
        "type": "学校",
        "kind": "school",
        "aliases": ["黄埔华实", "黄埔华初", "黄埔华实初", "华初"],
        "exclude": ["天河华实"],
        "ambiguous": [],
        "notes": "黄埔区学校（又常称黄埔华初），与天河华实区分。",
    },
    {
        "key": "华附",
        "prefix": "HF",
        "type": "学校",
        "kind": "school",
        "aliases": ["华附", "华南师大附中", "华南师范大学附属中学", "华附奥校", "神学院"],
        "exclude": [
            "华附知识城校区", "华附知识城", "知识城华附",
            "黄埔华附", "华附黄埔",
            "华附南沙", "南沙华附",
            "华附番禺", "番禺华附",
            "天河华附", "华附天河",
            "华附京师", "华附博学", "华附春华", "华附南山",
            "华附新世界", "太和华附", "海珠华附",
            "增城华附", "大壮华附",
        ],
        "ambiguous": [],
        "notes": "华附本部/奥校。",
    },
    {
        "key": "省实",
        "prefix": "SS",
        "type": "学校",
        "kind": "school",
        "aliases": ["省实", "广东实验中学", "省实本部", "省实越秀", "农讲所"],
        "exclude": [
            "广东实验中学荔湾学校", "白云区省实实验学校", "省实天河学校",
            "白省", "白云省实", "省实白云", "省实永平",
            "荔省", "荔湾省实", "省实荔湾",
            "天省", "天河省实", "省实天河",
            "省实花都", "花都省实",
            "省实南沙", "南沙省实",
            "省实增城", "增城省实",
        ],
        "ambiguous": [],
        "notes": "省实本部/越秀；与白省/荔省/天省/花都等分校隔离。",
    },
    {
        "key": "白省",
        "prefix": "BS",
        "type": "学校",
        "kind": "school",
        "aliases": ["白省", "白云省实", "省实白云", "白云区省实实验学校"],
        "exclude": ["省实永平"],
        "ambiguous": [],
        "notes": "白云省实（民办）；与公办省实永平校区隔离。",
    },
    {
        "key": "荔省",
        "prefix": "LS",
        "type": "学校",
        "kind": "school",
        "aliases": ["荔省", "荔湾省实", "广东实验中学荔湾学校"],
        "exclude": [],
        "ambiguous": [],
        "notes": "荔湾省实。",
    },
    {
        "key": "执信",
        "prefix": "ZX",
        "type": "学校",
        "kind": "school",
        "aliases": ["执信", "执信中学", "执信本部", "区庄"],
        "exclude": [
            "执信中学琶洲实验学校", "执信中学增城实验学校", "执信中学天河校区",
            "执信中学智慧城", "执信智慧城", "智慧城执信",
            "天执", "天河执信", "执信天河", "天河执信中学",
            "琶执", "琶洲执信", "执信琶洲",
            "星执", "番禺星执", "执信番禺校区", "番禺执信", "执信番禺",
            "南沙执信", "执信南沙",
            "增城执信", "执信增城",
            "花都执信", "执信花都",
        ],
        "ambiguous": [],
        "notes": "执信本部；与天执/琶执/星执/增城等分校隔离。",
    },
    {
        "key": "天执",
        "prefix": "TZ",
        "type": "学校",
        "kind": "school",
        "aliases": ["天执", "天河执信", "执信天河"],
        "exclude": [],
        "ambiguous": [],
        "notes": "天河执信。",
    },
    {
        "key": "广附",
        "prefix": "GF",
        "type": "学校",
        "kind": "school",
        "aliases": ["广附", "广大附", "广大附中", "大学城广附"],
        "exclude": [
            "广大附中实验学校", "广大附中黄埔实验学校", "广大附中南沙实验学校", "广大附中高新实验学校",
            "金广附", "金广实验", "金山广附",
            "黄埔广附", "广附黄埔",
            "花都广附", "广附花都",
            "增城广附实验", "增城广附", "广附增城",
            "南沙广附", "广附南沙",
            "荔湾广附", "广附荔湾", "芳村广附",
            "番禺广附", "广附番禺", "番广附",
            "广附万博城", "广附万博", "广附创新城", "广附云湖", "广附英豪",
        ],
        "ambiguous": [],
        "notes": "广大附中本部/大学城。",
    },
    {
        "key": "金广附",
        "prefix": "JGF",
        "type": "学校",
        "kind": "school",
        "aliases": ["金广附", "金广实验", "金广实验学校", "广大附中实验学校", "JGF"],
        "exclude": [],
        "ambiguous": [],
        "notes": "白云金沙洲广大附中实验学校。",
    },
    {
        "key": "二中",
        "prefix": "EZ",
        "type": "学校",
        "kind": "school",
        "aliases": ["二中", "广州二中", "广州市第二中学", "二中本部"],
        "exclude": [
            "二苏", "二中苏元", "苏元二中",
            "二应", "二中应元", "应元二中",
            "二中天元", "天元二中",
            "二中开元", "开元二中",
            "二中会元", "会元二中",
            "二中南沙", "南沙二中",
            "二中黄埔", "黄埔二中",
            "二中增城", "增城二中",
        ],
        "ambiguous": [],
        "notes": "广州二中本部。",
    },
    {
        "key": "二苏",
        "prefix": "ES",
        "type": "学校",
        "kind": "school",
        "aliases": ["二苏", "二中苏元", "苏元学校", "苏元"],
        "exclude": [],
        "ambiguous": [],
        "notes": "二中苏元。",
    },
    {
        "key": "六中",
        "prefix": "LZ",
        "type": "学校",
        "kind": "school",
        "aliases": ["六中", "广州六中", "六中本部", "芝麻鸡"],
        "exclude": [
            "六中万胜围校区", "六中万胜围", "万胜围六中",
            "六中逸景校区", "六中逸景", "逸景六中",
            "六中从化校区", "六中从化", "从化六中",
            "白六", "白云六中", "六中白云",
            "花都六中", "六中花都",
            "南沙六中", "六中南沙",
            "十六中实验", "十六中", "八十六中",
        ],
        "ambiguous": [],
        "notes": "广州六中本部。",
    },
    {
        "key": "白六",
        "prefix": "BL",
        "type": "学校",
        "kind": "school",
        "aliases": ["白六", "白云六中"],
        "exclude": [],
        "ambiguous": [],
        "notes": "白云六中。",
    },
    {
        "key": "广雅",
        "prefix": "GY",
        "type": "学校",
        "kind": "school",
        "aliases": ["广雅", "广雅中学", "荔湾广雅", "广雅本部", "流花湖"],
        "exclude": [
            "西关广雅东风校区", "西关广雅", "广雅西关",
            "白雅", "白云广雅", "广雅白云", "云雅",
            "花都广雅", "广雅花都",
            "番禺广雅", "广雅番禺",
            "广雅莲花湾", "莲花湾广雅",
        ],
        "ambiguous": [],
        "notes": "广雅中学本部。",
    },
    {
        "key": "白雅",
        "prefix": "BY",
        "type": "学校",
        "kind": "school",
        "aliases": ["白雅", "白云广雅", "白鸭", "云雅", "云雅实验", "云雅实验学校"],
        "exclude": [],
        "ambiguous": [],
        "notes": "白云广雅。",
    },
    {
        "key": "铁一",
        "prefix": "TY",
        "type": "学校",
        "kind": "school",
        "aliases": ["铁一", "铁一中学", "铁一本部", "越秀铁一", "鸡腿"],
        "exclude": [
            "白铁", "白云铁一", "白云区铁一", "铁一白云",
            "番铁", "番禺铁一", "铁一番禺",
            "亚运城铁一", "铁一亚运城",
            "黄埔铁英", "番禺铁英", "铁英",
            "黄埔铁一", "铁一黄埔",
            "增城铁一", "铁一增城",
        ],
        "ambiguous": [],
        "notes": "铁一中学本部。",
    },
    {
        "key": "白铁",
        "prefix": "BT",
        "type": "学校",
        "kind": "school",
        "aliases": ["白铁", "白云铁一", "白云区铁一"],
        "exclude": [],
        "ambiguous": [],
        "notes": "白云铁一。",
    },
    {
        "key": "广外",
        "prefix": "GW",
        "type": "学校",
        "kind": "school",
        "aliases": ["广外", "广州外国语", "广外附中"],
        "exclude": [
            "广外外校", "广实外校", "广州市实验外语学校",
            "广外增城实验", "广外增城", "增城广外",
            "广外实验",
            "广外番禺外校", "广外番禺", "番禺广外",
            "广外黄埔", "黄埔广外",
            "广外从化", "从化广外",
            "广外花都", "花都广外",
            "广外佛山", "佛山广外",
        ],
        "ambiguous": [],
        "notes": "广州外国语学校（南沙市属公办）；与白云民办广外外校/广实外校隔离。",
    },
    {
        "key": "天外",
        "prefix": "TW",
        "type": "学校",
        "kind": "school",
        "aliases": ["天外", "天河外国语", "天河外国语学校"],
        "exclude": [],
        "ambiguous": [],
        "notes": "天河外国语。",
    },
    {
        "key": "清湾",
        "prefix": "QW",
        "type": "学校",
        "kind": "school",
        "aliases": ["清湾", "清华附中湾区", "清华附中湾区学校"],
        "exclude": [],
        "ambiguous": [],
        "notes": "清华附中湾区学校。",
    },
    {
        "key": "广中小创",
        "prefix": "GZ",
        "type": "学校",
        "kind": "school",
        "aliases": ["广中小创", "广州中学", "广中", "广州中学小创"],
        "exclude": [],
        "ambiguous": [],
        "notes": "广州中学及小创班。",
    },
    {
        "key": "中大附",
        "prefix": "ZDF",
        "type": "学校",
        "kind": "school",
        "aliases": ["中大附", "中大附中"],
        "exclude": [],
        "ambiguous": [],
        "notes": "中大附中。",
    },
    {
        "key": "育才实验",
        "prefix": "YCSY",
        "type": "学校",
        "kind": "school",
        "aliases": ["育才实验", "育实"],
        "exclude": [],
        "ambiguous": [],
        "notes": "育才实验学校。",
    },
    {
        "key": "十六中",
        "prefix": "SLZ",
        "type": "学校",
        "kind": "school",
        "aliases": ["十六中", "16中", "十六南", "16南", "十六中实验"],
        "exclude": [],
        "ambiguous": [],
        "notes": "十六中/十六南。",
    },
    {
        "key": "七中",
        "prefix": "QZ",
        "type": "学校",
        "kind": "school",
        "aliases": ["七中", "七中实验", "七中东山"],
        "exclude": [],
        "ambiguous": [],
        "notes": "七中及实验。",
    },
    {
        "key": "培正",
        "prefix": "PZ",
        "type": "学校",
        "kind": "school",
        "aliases": ["培正", "培正中学"],
        "exclude": [],
        "ambiguous": [],
        "notes": "培正中学。",
    },
    {
        "key": "天河中学",
        "prefix": "THZX",
        "type": "学校",
        "kind": "school",
        "aliases": ["天河中学", "天中"],
        "exclude": [],
        "ambiguous": [],
        "notes": "天河中学。",
    },
    {
        "key": "玉岩",
        "prefix": "YY",
        "type": "学校",
        "kind": "school",
        "aliases": ["玉岩", "玉岩中学"],
        "exclude": [],
        "ambiguous": [],
        "notes": "玉岩中学。",
    },
    {
        "key": "南武",
        "prefix": "NW",
        "type": "学校",
        "kind": "school",
        "aliases": ["南武", "南武中学", "南武实验"],
        "exclude": [],
        "ambiguous": [],
        "notes": "南武中学/南武实验。",
    },
    {
        "key": "暨大附中",
        "prefix": "JDFZ",
        "type": "学校",
        "kind": "school",
        "aliases": ["暨大附中", "暨附"],
        "exclude": [],
        "ambiguous": [],
        "notes": "暨大附中。",
    },
]

# 基于 46 场真实语料梳理的 7 大政策与专题维度
DEFAULT_TOPICS: list[dict] = [
    {
        "key": "密考与点招",
        "prefix": "TMK",
        "type": "专题",
        "kind": "topic",
        "aliases": ["密考与点招", "密考", "MK", "HD", "点招", "秘考"],
        "keywords": ["密考", "MK", "HD", "活动", "点招", "秘考", "摸底", "测试", "研学", "冬令营", "开放日", "上岸", "下车", "通知", "考三科", "考两科"],
        "notes": "MK/HD/点招流程、时间窗口、考试科目与上岸机制。",
    },
    {
        "key": "阳光分班与分层",
        "prefix": "TYG",
        "type": "专题",
        "kind": "topic",
        "aliases": ["阳光分班与分层", "阳光分班", "分层教学", "分班"],
        "keywords": ["阳光分班", "分层", "走班", "重点班", "实验班", "特色班", "创新班", "次重", "普通班", "分班考", "保班", "平行班"],
        "notes": "阳光分班政策落地、明暗分层、走班制与班型承诺。",
    },
    {
        "key": "简历与杯赛门槛",
        "prefix": "TJL",
        "type": "专题",
        "kind": "topic",
        "aliases": ["简历与杯赛门槛", "简历", "杯赛", "证书"],
        "keywords": ["简历", "杯赛", "一等", "二等", "获奖", "证书", "奥数", "PET", "KET", "FCE", "YM", "杯碗", "敲门砖", "收简历", "投简历"],
        "notes": "小升初简历投递时机、数英杯赛证书含金量与门槛变化。",
    },
    {
        "key": "摇号与对口政策",
        "prefix": "TYH",
        "type": "专题",
        "kind": "topic",
        "aliases": ["摇号与对口政策", "摇号", "对口", "统筹", "派位"],
        "keywords": ["摇号", "派位", "对口", "统筹", "民办", "公办", "跨区", "返穗", "学籍", "户籍", "积分", "地段", "公民同招", "补录", "摇中"],
        "notes": "公办对口/派位、民办摇号、跨区返穗与学籍户籍规则。",
    },
    {
        "key": "中招与出口趋势",
        "prefix": "TZZ",
        "type": "专题",
        "kind": "topic",
        "aliases": ["中招与出口趋势", "指标到校", "中考出口", "中招"],
        "keywords": ["指标到校", "普高", "重高", "高保", "第一梯度", "一梯度", "中考", "均分", "出口", "自主招生", "700", "710", "720", "730", "名额分配"],
        "notes": "指标到校、梯度线、重高/普高率与中考出口评估逻辑。",
    },
    {
        "key": "学科规划与机构",
        "prefix": "TXK",
        "type": "专题",
        "kind": "topic",
        "aliases": ["学科规划与机构", "学科规划", "刷题", "机构"],
        "keywords": ["机构", "刷题", "数学", "英语", "语文", "奥数", "浅奥", "超前学", "小升初规划", "学习方法", "寒假", "暑假", "五年级", "六年级", "校内"],
        "notes": "五六年级时间规划、数英语文学习策略与培训机构/刷题班选择。",
    },
    {
        "key": "择校策略与家庭决策",
        "prefix": "TZX",
        "type": "专题",
        "kind": "topic",
        "aliases": ["择校策略与家庭决策", "择校策略", "择校", "梯队"],
        "keywords": ["择校", "梯队", "住宿", "走读", "学费", "性价比", "管理风格", "加工能力", "保底", "冲刺", "避坑", "定位费", "普娃", "牛娃", "女生", "男生"],
        "notes": "按娃分层择校策略、公办vs民办取舍、住宿管理与避坑指南。",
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
    kind: str = ""
    keywords: list[str] = field(default_factory=list)
    notes: str = ""

    def __post_init__(self) -> None:
        if not self.kind:
            self.kind = "topic" if self.type in ("专题", "政策", "topic") else "school"
        if not self.aliases:
            self.aliases = [self.key]

    def id_prefix(self) -> str:
        return stable_prefix(self.key, self.prefix)

    @property
    def filename(self) -> str:
        return safe_filename(self.key)

    @property
    def all_terms(self) -> list[str]:
        return [*self.aliases, *self.ambiguous, *self.keywords]

    def strip_excluded(self, text: str) -> str:
        out = text
        for term in self.exclude:
            out = out.replace(term, "")
        return out

    def alias_hit(self, text: str) -> str | None:
        """返回命中的别名；exclude 词已先被抹掉。"""
        residual = self.strip_excluded(text)
        for term in self.aliases:
            if term and term in residual:
                return term
        return None

    def excluded_hit(self, text: str) -> str | None:
        for term in self.exclude:
            if term and term in text:
                return term
        return None

    def mention_hit(self, text: str) -> tuple[str, bool] | None:
        """返回 (命中的写法, 是否为歧义写法)。

        歧义写法（如「天河省实」）**不拒收**：它可能真的指该实体，只是
        口径没讲清。拒收会丢信息，合并会造假，所以保留 + 打标 + 进存疑区。
        """
        residual = self.strip_excluded(text)
        for term in self.aliases:
            if term and term in residual:
                return term, False
        for term in self.ambiguous:
            if term and term in residual:
                return term, True
        return None

    def keyword_hit(self, text: str) -> str | None:
        """专题类关键词命中检测。"""
        residual = self.strip_excluded(text)
        for kw in (*self.aliases, *self.keywords):
            if kw and kw in residual:
                return kw
        return None

    def ambiguous_hit(self, text: str) -> str | None:
        residual = self.strip_excluded(text)
        for term in self.ambiguous:
            if term and term in residual:
                return term
        return None

    def mentions(self, text: str) -> bool:
        """整篇文档层面的粗筛：只要出现过任一写法就算提及。"""
        return any(t and t in text for t in self.all_terms)

    def to_dict(self) -> dict:
        d = {
            "key": self.key,
            "prefix": self.prefix,
            "type": self.type,
            "kind": self.kind,
            "aliases": list(self.aliases),
            "exclude": list(self.exclude),
            "ambiguous": list(self.ambiguous),
            "notes": self.notes,
        }
        if self.keywords:
            d["keywords"] = list(self.keywords)
        return d


def _from_dict(raw: dict) -> Entity:
    allowed = {
        "key", "prefix", "aliases", "exclude", "ambiguous",
        "type", "kind", "keywords", "notes",
    }
    clean = {k: v for k, v in raw.items() if k in allowed}
    return Entity(**clean)


def default_lexicon_path() -> Path:
    """定位仓库自带的 lexicon/xsc.json。"""
    return Path(__file__).resolve().parents[2] / "lexicon" / "xsc.json"


def load_lexicon_schools(lexicon_path: Path | None = None) -> list[Entity]:
    """从 lexicon/xsc.json 的 school_aliases / schools 生成长尾学校实体列表。"""
    path = lexicon_path or default_lexicon_path()
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []

    out: list[Entity] = []
    seen: set[str] = set()
    school_aliases = raw.get("school_aliases") or {}
    for canonical, als in school_aliases.items():
        if not isinstance(canonical, str) or len(canonical.strip()) < 2:
            continue
        key = canonical.strip()
        if key in seen:
            continue
        seen.add(key)
        clean_als = [key]
        if isinstance(als, list):
            for a in als:
                a_s = str(a).strip()
                if len(a_s) >= 2 and a_s not in clean_als:
                    clean_als.append(a_s)
        out.append(Entity(key=key, type="学校", kind="school", aliases=clean_als))

    for sc in raw.get("schools") or []:
        key = str(sc).strip()
        if len(key) < 2 or key in seen:
            continue
        seen.add(key)
        out.append(Entity(key=key, type="学校", kind="school", aliases=[key]))
    return out


def default_topics() -> list[Entity]:
    return [_from_dict(t) for t in DEFAULT_TOPICS]


def curated_schools() -> list[Entity]:
    return [_from_dict(s) for s in CURATED_SCHOOLS]


def load(path: Path | None) -> list[Entity]:
    """读取登记表；文件不存在时返回内置默认（不落盘）。"""
    if path is None or not path.exists():
        return [_from_dict(e) for e in DEFAULT_ENTITIES]
    raw = json.loads(path.read_text(encoding="utf-8"))
    items = raw.get("entities") if isinstance(raw, dict) else raw
    return [_from_dict(e) for e in items]


def load_full_catalog(
    entities_path: Path | None = None,
    *,
    lexicon_path: Path | None = None,
    include_lexicon_tail: bool = True,
) -> list[Entity]:
    """加载完整双轴目录（用户自定义 entities.json > 精选高频校+7大专题 > lexicon 长尾校）。

    设计原则：
    - 精选校的 exclude / ambiguous 规则始终生效，不会被 lexicon 长尾覆盖；
    - 用户手改的 entities.json 同名条目优先级最高；
    - 合并后保持稳定顺序。
    """
    by_key: dict[str, Entity] = {}
    order: list[str] = []

    def add(ent: Entity, *, override: bool = False) -> None:
        if ent.key not in by_key:
            by_key[ent.key] = ent
            order.append(ent.key)
        elif override:
            by_key[ent.key] = ent

    for e in curated_schools():
        add(e)
    for t in default_topics():
        add(t)
    if entities_path is not None and entities_path.exists():
        for e in load(entities_path):
            add(e, override=True)

    if include_lexicon_tail:
        # 收集已有实体覆盖的别名，避免 lexicon 里的别名再建重复实体
        claimed_aliases: set[str] = set()
        for e in by_key.values():
            if e.kind == "school":
                claimed_aliases.add(e.key)
                claimed_aliases.update(e.aliases)
                claimed_aliases.update(e.ambiguous)
        for le in load_lexicon_schools(lexicon_path):
            if le.key in by_key or le.key in claimed_aliases:
                continue
            if any(a in claimed_aliases for a in le.aliases):
                continue
            add(le)

    return [by_key[k] for k in order]


class EntityResolver:
    """将单遍抽取产出的原始实体名归一到标准 Entity（含多校区防误并与长尾兜底）。"""

    def __init__(self, entities: list[Entity]) -> None:
        self.entities: list[Entity] = list(entities)
        self._by_key: dict[str, Entity] = {e.key: e for e in self.entities}
        # 目录快照：resolve(allow_dynamic=True) 会把长尾名注册进 _by_key，
        # 之后就无法区分「目录里本来就有」和「抽取时临时挂上的」。
        # 实体复核需要这个区分，所以在构造时留一份。
        self._curated_keys: frozenset[str] = frozenset(self._by_key)
        # 优先按「别名长度降序」匹配，确保「黄埔华实」优先于「华实」、「白云省实」优先于「省实」
        self._school_aliases: list[tuple[str, Entity]] = []
        self._topic_aliases: list[tuple[str, Entity]] = []
        for e in self.entities:
            target = self._topic_aliases if e.kind == "topic" else self._school_aliases
            for term in (*e.aliases, *e.ambiguous):
                if term:
                    target.append((term, e))
        self._school_aliases.sort(key=lambda pair: len(pair[0]), reverse=True)
        self._topic_aliases.sort(key=lambda pair: len(pair[0]), reverse=True)

    def get(self, key: str) -> Entity | None:
        return self._by_key.get(key)

    def curated_keys(self) -> frozenset[str]:
        """构造时就在目录里的实体名（不含抽取过程中动态挂上的长尾名）。"""
        return self._curated_keys

    def schools(self) -> list[Entity]:
        return [e for e in self.entities if e.kind == "school"]

    def topics(self) -> list[Entity]:
        return [e for e in self.entities if e.kind == "topic"]

    def resolve(
        self,
        raw_name: str,
        *,
        kind: str = "school",
        quote: str = "",
        allow_dynamic: bool = True,
    ) -> tuple[Entity | None, str]:
        """解析原始实体名，返回 (Entity | None, status)。

        status 取值：
          - "matched"          命中标准实体（含别名）
          - "ambiguous"        命中歧义写法（如 天河省实 -> 天省）
          - "excluded"         命中明确排除项，拒绝并入
          - "dynamic"          不在词表中，但作为合法长尾学校保留
          - "unmatched"        无法归属（如 topic 不在 7 大专题内或空名）
        """
        name = (raw_name or "").strip()
        if not name:
            return None, "unmatched"

        # 1. 精确命中 canonical key
        direct = self._by_key.get(name)
        if direct is not None and direct.kind == kind:
            if quote and direct.excluded_hit(quote) and direct.mention_hit(quote) is None:
                return None, "excluded"
            return direct, "matched"

        # 2. 按别名最长匹配
        table = self._topic_aliases if kind == "topic" else self._school_aliases
        for term, ent in table:
            if name == term or (kind == "school" and term in name and not ent.excluded_hit(name)):
                if quote and ent.excluded_hit(quote) and ent.mention_hit(quote) is None:
                    return None, "excluded"
                if term in ent.ambiguous and term not in ent.aliases:
                    return ent, "ambiguous"
                return ent, "matched"

        # 3. topic 类按关键词兜底归类（只归到已知专题，不凭空造专题名）
        if kind == "topic":
            probe = f"{name} {quote}"
            for ent in self.topics():
                if ent.keyword_hit(probe):
                    return ent, "matched"
            return None, "unmatched"

        # 4. school 类长尾兜底：不丢弃未收录但真实出现在原文的学校
        if allow_dynamic and len(name) >= 2:
            dyn = Entity(key=name, type="学校", kind="school", aliases=[name], notes="长尾自动发现")
            self._by_key[name] = dyn
            self.entities.append(dyn)
            return dyn, "dynamic"
        return None, "unmatched"


def build_resolver(
    entities_path: Path | None = None,
    *,
    lexicon_path: Path | None = None,
    include_lexicon_tail: bool = True,
) -> EntityResolver:
    return EntityResolver(
        load_full_catalog(
            entities_path,
            lexicon_path=lexicon_path,
            include_lexicon_tail=include_lexicon_tail,
        )
    )


def save(entities: list[Entity], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": 2, "entities": [e.to_dict() for e in entities]}
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def find(entities: list[Entity], key: str) -> Entity | None:
    for e in entities:
        if e.key == key:
            return e
    return None
