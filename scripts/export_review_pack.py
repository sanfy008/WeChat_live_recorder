"""本地周期性深度复盘数据包导出工具（Workstream 4）。

从 NAS API（或本地 `data/` / 解压后的 `insights/` 目录）拉取高信噪比、去重后的
跨场断言、近期复盘简报与单场纯 AI 要点（剥离逐字稿原文），打包成适合直接投喂
Gemini 1M / DeepSeek Reasoner / Claude 的精简 Markdown 复盘包。

用法示例：
    # 默认 NAS 模式（读取 config/user.json 中的 nas.base_url 与 nas.token）
    python scripts/export_review_pack.py

    # 指定优先学校与天数窗口
    python scripts/export_review_pack.py --days 14 --schools 华附,白省,云城培英,华实

    # 离线本地目录模式（零网络请求）
    python scripts/export_review_pack.py --data-dir docker/data --out output/review_packs/test
"""

from __future__ import annotations

import argparse
import io
import json
import re
import sys
import urllib.error
import urllib.request
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

try:
    from wxlive import mdview as _mdview
except Exception:  # noqa: BLE001
    _mdview = None

try:
    from wxlive.insights import profile as _profile
    from wxlive.insights import registry as _registry
    from wxlive.insights import schema as _schema
except Exception:  # noqa: BLE001
    _profile = None
    _registry = None
    _schema = None


DEFAULT_TOPIC_ORDER: tuple[str, ...] = (
    "密考与点招",
    "阳光分班与分层",
    "简历与杯赛门槛",
    "摇号与对口政策",
    "中招与出口趋势",
    "学科规划与机构",
    "择校策略与家庭决策",
)

ACTION_ATTRS: frozenset[str] = frozenset({"招生动作", "时间节点"})

# 纯元话术过滤：仅描述“本场讨论了什么”，不含具体数字或明确事实结论
_META_CHATTER_RE = re.compile(
    r"^(?:本场|这场)(?:直播)?(?:主要)?(?:回应|涉及|主要围绕|围绕|讨论|提及|聊到|谈到|讲解|介绍|总结|聚焦)"
)
_BARE_YEAR_RE = re.compile(r"20\d{2}\s*[年届级]")
_CONCRETE_FACT_RE = re.compile(
    r"(?:取消|停招|扩招|缩招|涨价|降价|免费|全免|不招|只招|面向全区|面向全市|截止|开启报名|正式启动|签约|录取)"
)

# 日历时间/窗口/季节线索
_TIME_CUE_RE = re.compile(
    r"(?:"
    r"\d{1,2}\s*月(?:\s*\d{1,2}\s*[日号])?"
    r"|20\d{2}\s*[年届级]"
    r"|(?<!\d)\d{2}\s*[年届级]"
    r"|第[一二三四]季度|Q[1-4]"
    r"|上[半学]年|下[半学]年|年初|年中|年末|年底|月初|月中|月底|上旬|中旬|下旬"
    r"|本周|下周|这周|本月|下月|这个月|下个月|近期|最近|马上|即将|很快|随时|预计|大概|左右"
    r"|春[季招]|夏[季招]|秋[季招]|冬[季招]|寒假|暑假|春节|元旦|清明|五一|端午|中秋|国庆"
    r"|年前|年后|节前|节后|开学[前后]?|放假[前后]?|毕业前|考前|考后"
    r"|周[一二三四五六日末]|周末"
    r"|截止|倒计时|时间表|日程|窗口期"
    r")"
)

_PUNCT_RE = re.compile(r"[^0-9A-Za-z\u4e00-\u9fff]+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_CLAIM_NUM_RE = re.compile(
    r"\d+(?:\.\d+)?\s*[万千百亿%分人届年元折倍名级层]?"
    r"|[零一二三四五六七八九十两百千万亿点]{2,}"
    r"|[零二三四五六七八九十两](?=[万千百亿分人届年元折倍名级层]|等奖)"
    r"|一(?=[万千百亿分人届元折倍名级层]|等奖)"
)

_DIGEST_H1_RE = re.compile(r"^[ \t]*#[ \t]*AI[ \t]*整理要点[ \t]*$", re.MULTILINE)
_RAW_BODY_H_RE = re.compile(r"^[ \t]*#{1,3}[ \t]*(?:微信直播)?(?:逐字稿|原文)\b.*$", re.MULTILINE)
_DIGEST_START_H_RE = re.compile(r"^[ \t]*#{1,3}[ \t]*(?:AI[ \t]*整理要点|AI[ \t]*要点|一句话概括)\b", re.MULTILINE)
_SESSION_DATE_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})(?:_(\d{6})_(.+?)(?:_stream|_rec)?)?$")
_DASH_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")
_TS_LINE_RE = re.compile(r"(?m)^(?:\[\d{1,2}:\d{2}(?::\d{2})?\]|\d{1,2}:\d{2}(?:-\d{1,2}:\d{2})?)\s+")

_CONFIDENCE_RANK = {"high": 0, "mid": 1, "low": 2}
_CITATION_ID_RE = re.compile(r"\[[A-Za-z][A-Za-z0-9]*-\d+\]")
_STRUCTURED_GUEST_RE = re.compile(r"^(?:\d{4}-\d{2}-\d{2}|\d{8})[\s\-—]+([^-\u2014：:]+?)\s+[-—]\s+")
_VOD_TITLE_RE = re.compile(r"^(?:\d{4}-\d{2}-\d{2}|\d{8})?[\s\-—]*(?:深度聊聊|老三区高中)")
_PROMO_CUES_RE = re.compile(r"校长|总校长|副校长|招办|专访|宣讲|探校|校方称|校方回应|校方举例|学校称")
_OFFICIAL_DOC_CUES_RE = re.compile(r"教育局|招考办|招考网|招生指南|梯度线|第三批|官方文件|官网|简章")
_GZ_CHANNEL_WHITELIST: frozenset[str] = frozenset({
    "老胡侃升学",
    "小林升学",
    "小林小道",
    "粤哥讲升学",
    "粤知升初",
    "私家探校",
    "初心教育",
    "崔老师",
    "深度探校VOD",
})
_GZ_KEYWORD_RE = re.compile(
    r"广州|密考|点招|摇号|派位|指标到校|梯度线|杯赛|KET|PET|FCE|"
    r"海珠|越秀|天河|白云|荔湾|番禺|黄埔|南沙|花都|增城|从化|"
    r"华附|省实|广雅|执信|广附|二中|六中|铁一|广外|天外"
)


@dataclass
class SessionDigestItem:
    session_id: str
    date: str
    title: str
    digest: str
    channel: str = ""
    md_path: str = ""


@dataclass
class BriefItem:
    name: str
    date: str
    text: str


@dataclass
class FileStat:
    filename: str
    bytes_count: int
    cjk_chars: int
    total_chars: int
    est_tokens: int


def parse_session_info(session: str) -> tuple[str, str]:
    """从场次名解析 `(YYYY-MM-DD, channel)`；优先复用 `wxlive.insights.schema`。"""
    raw = (session or "").strip()
    if _schema is not None:
        meta = _schema.parse_session_meta(raw)
        date_s = str(meta.get("date") or "").strip()
        channel = str(meta.get("channel") or "").strip()
        if date_s or channel:
            return date_s, channel

    m = _SESSION_DATE_RE.match(raw)
    if m:
        y, mo, d, _hms, rest = m.groups()
        channel = ""
        if rest:
            channel = re.split(r"[-—\s]", rest, maxsplit=1)[0].strip() or rest.strip()
        return f"{y}-{mo}-{d}", channel
    dm = _DASH_DATE_RE.search(raw)
    if dm:
        return dm.group(1), ""
    return "", ""


def extract_date_str(text: str) -> str:
    """从字符串（文件名、场次名或标题）中提取 YYYY-MM-DD 日期。"""
    s = (text or "").strip()
    m = _DASH_DATE_RE.search(s)
    if m:
        return m.group(1)
    m2 = re.search(r"(\d{4})(\d{2})(\d{2})", s)
    if m2:
        y, mo, d = m2.groups()
        try:
            date(int(y), int(mo), int(d))
            return f"{y}-{mo}-{d}"
        except ValueError:
            return ""
    return ""


def strip_citation_ids(text: str) -> str:
    """剥离 `[XX-000]` 引用编号，同时避免留下多余双空格或标点前悬空空格。"""
    if not text:
        return ""
    out_lines: list[str] = []
    for line in text.splitlines():
        m = re.match(r"^([ \t]*)(.*)$", line)
        indent = m.group(1) if m else ""
        body = m.group(2) if m else line
        cleaned = _CITATION_ID_RE.sub("", body)
        cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
        cleaned = re.sub(r"[ \t]+([，。、；：！？,.;:!?)）])", r"\1", cleaned)
        cleaned = cleaned.strip()
        out_lines.append(f"{indent}{cleaned}" if cleaned else "")
    result = "\n".join(out_lines)
    if text.endswith("\n"):
        result += "\n"
    return result


def normalize_promo_evidence_level(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """导出侧兜底重标：防止单校宣讲/校长专访（含其衍生 topic 断言）被误标为 `官方口径`。"""
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        copied = dict(row)
        if isinstance(copied.get("anchor"), dict):
            copied["anchor"] = dict(copied["anchor"])
        out.append(copied)

    if _profile is not None:
        _profile.normalize_evidence_levels(out)
        return out

    session_official_counts: dict[str, int] = defaultdict(int)
    session_school_entities: dict[str, set[str]] = defaultdict(set)
    for row in out:
        ev = str(row.get("evidence_level") or "").strip()
        if ev != "官方口径":
            continue
        sess = str((row.get("anchor") or {}).get("session") or "").strip()
        if not sess:
            continue
        probe = f"{row.get('claim') or ''} {row.get('quote') or ''} {sess}"
        if _OFFICIAL_DOC_CUES_RE.search(probe):
            continue
        session_official_counts[sess] += 1
        kind = str(row.get("kind") or "school").strip()
        if kind == "school":
            ent = str(row.get("entity") or row.get("entity_raw") or "").strip()
            if ent:
                session_school_entities[sess].add(ent)

    single_school_promo_sessions = {
        sess
        for sess, cnt in session_official_counts.items()
        if cnt >= 4 and len(session_school_entities.get(sess, ())) == 1
    }

    for copied in out:
        ev = str(copied.get("evidence_level") or "").strip()
        if ev == "官方口径":
            sess = str((copied.get("anchor") or {}).get("session") or "").strip()
            probe = f"{copied.get('claim') or ''} {copied.get('quote') or ''} {sess}"
            official_hit = bool(_OFFICIAL_DOC_CUES_RE.search(probe))
            promo_hit = bool(_PROMO_CUES_RE.search(probe)) and not official_hit
            if (sess in single_school_promo_sessions and not official_hit) or promo_hit:
                copied["evidence_level"] = "校方宣讲口播"
    return out


def _build_known_gz_schools() -> frozenset[str]:
    schools: set[str] = set()
    if _registry is not None:
        for item in getattr(_registry, "CURATED_SCHOOLS", ()) or ():
            if str(item.get("kind") or "school").strip() == "school":
                key = str(item.get("key") or "").strip()
                if key:
                    schools.add(key)
        load_catalog = getattr(_registry, "load_full_catalog", None)
        if callable(load_catalog):
            try:
                for ent in load_catalog():
                    if getattr(ent, "kind", "") == "school":
                        key = str(getattr(ent, "key", "") or "").strip()
                        if key:
                            schools.add(key)
            except Exception:  # noqa: BLE001
                pass
    return frozenset(schools)


def _strip_session_suffix(session: str) -> str:
    return re.sub(r"(?:_stream|_rec)$", "", (session or "").strip())


def filter_off_topic_sessions(
    rows: list[dict[str, Any]],
    digests: list[SessionDigestItem] | None = None,
) -> tuple[list[dict[str, Any]], list[SessionDigestItem], int, int]:
    """复合过滤非广州升学/偏题场次，并同步剔除对应单场要点。

    返回 `(kept_rows, kept_digests, off_topic_sessions_count, dropped_rows_count)`。
    """
    valid_rows = [r for r in rows if isinstance(r, dict)]
    known_gz_schools = _build_known_gz_schools()

    alias_inputs = [_row_canonical_channel(r) for r in valid_rows]
    if digests:
        alias_inputs.extend(_item_canonical_channel(d) for d in digests)
    channel_aliases = _build_channel_alias_map(alias_inputs)

    by_session: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in valid_rows:
        sess = str((row.get("anchor") or {}).get("session") or "").strip()
        if sess:
            by_session[sess].append(row)

    off_topic_sessions: set[str] = set()
    for sess, sess_rows in by_session.items():
        gz_school_rows = 0
        gz_keyword_hits = 0
        canonical_channels: set[str] = set()
        for r in sess_rows:
            kind = str(r.get("kind") or "school").strip()
            ent = str(r.get("entity") or r.get("entity_raw") or "").strip()
            if kind != "topic" and ent in known_gz_schools:
                gz_school_rows += 1
            ch = _row_canonical_channel(r, channel_aliases)
            if ch:
                canonical_channels.add(ch)
            probe = f"{r.get('claim') or ''} {r.get('quote') or ''}"
            if _GZ_KEYWORD_RE.search(probe):
                gz_keyword_hits += 1

        if (
            gz_school_rows == 0
            and not (canonical_channels & _GZ_CHANNEL_WHITELIST)
            and gz_keyword_hits < 2
        ):
            off_topic_sessions.add(sess)

    kept_rows = [
        r for r in valid_rows
        if str((r.get("anchor") or {}).get("session") or "").strip() not in off_topic_sessions
    ]
    dropped_rows_count = len(valid_rows) - len(kept_rows)

    if digests is None:
        return kept_rows, [], len(off_topic_sessions), dropped_rows_count

    off_topic_stripped = {_strip_session_suffix(s) for s in off_topic_sessions}
    off_topic_meta: list[tuple[str, str, str]] = []
    for s in off_topic_sessions:
        s_date, s_ch = parse_session_info(s)
        off_topic_meta.append((s, s_date, s_ch))

    kept_digests: list[SessionDigestItem] = []
    for d in digests:
        sid = (d.session_id or "").strip()
        parent_name = Path(d.md_path.replace("\\", "/")).parent.name if d.md_path else ""
        if sid in off_topic_sessions or _strip_session_suffix(sid) in off_topic_stripped:
            continue
        if parent_name and (
            parent_name in off_topic_sessions
            or _strip_session_suffix(parent_name) in off_topic_stripped
        ):
            continue

        matched_fallback = False
        # 仅当 session_id 与 md_path 父目录均非完整 YYYYMMDD_HHMMSS_... 场次名时使用日期+标题兜底匹配
        has_explicit_sess = bool(_SESSION_DATE_RE.match(sid)) or (
            bool(parent_name) and bool(_SESSION_DATE_RE.match(parent_name))
        )
        if not has_explicit_sess:
            for s, s_date, s_ch in off_topic_meta:
                if s_date and d.date == s_date and s_ch and (
                    s_ch in (d.title or "") or s_ch == (d.channel or "") or s in (d.title or "")
                ):
                    matched_fallback = True
                    break
        if matched_fallback:
            continue
        kept_digests.append(d)

    return kept_rows, kept_digests, len(off_topic_sessions), dropped_rows_count


def is_meta_chatter(claim: str) -> bool:
    """判断是否为纯元话术（如“本场直播主要围绕……展开讨论”且无具体事实/数字）。"""
    text = " ".join((claim or "").split())
    if not text:
        return True
    if _profile is not None:
        return bool(_profile.is_meta_chatter(text))
    if not _META_CHATTER_RE.match(text):
        return False
    without_year = _BARE_YEAR_RE.sub("", text)
    if re.search(r"\d", without_year):
        return False
    if _CONCRETE_FACT_RE.search(text):
        return False
    return True


def _bigrams(text: str) -> set[str]:
    s = _PUNCT_RE.sub("", text or "")
    return {s[i : i + 2] for i in range(len(s) - 1)} if len(s) > 1 else set()


def bigram_containment(a: str, b: str) -> float:
    """重叠系数：|A ∩ B| / min(|A|, |B|)。"""
    xa, xb = _bigrams(a), _bigrams(b)
    if not xa or not xb:
        return 0.0
    return len(xa & xb) / min(len(xa), len(xb))


def _extract_number_tokens(row: dict[str, Any]) -> frozenset[str]:
    """提取断言中的规范化数字集合（兼顾 row['numbers'] 与 claim 内数字）。"""
    tokens: set[str] = set()
    raw_nums = row.get("numbers")
    if isinstance(raw_nums, (list, tuple)):
        for n in raw_nums:
            s = re.sub(r"\s+", "", str(n or ""))
            if s:
                tokens.add(s)
    claim = str(row.get("claim") or "")
    for m in _CLAIM_NUM_RE.findall(claim):
        s = re.sub(r"\s+", "", m)
        if s:
            tokens.add(s)
    return frozenset(tokens)


def dedupe_claims(
    rows: list[dict[str, Any]],
    *,
    threshold: float = 0.85,
    min_bigrams: int = 6,
) -> tuple[list[dict[str, Any]], int]:
    """在同一 `(entity, session)` 内去重极高度重复的断言（带数字冲突与证据层级保护）。

    仅当两段断言具备相同的 `evidence_level`、相同的规范化数字集合，且字面 bigram 重合度
    `containment >= threshold` 时才视为重复并合并；任何数字差异或证据层级差异都会完整保留，
    以 NAS `v0.6.2` 校验集为单一事实来源（SSOT）。
    保留优先级：confidence 高者优先（high > mid > low），其次保留表述更完整（更长）者。
    返回 `(kept_rows, merged_count)`。
    """
    ordered = sorted(
        rows,
        key=lambda r: (
            str((r.get("anchor") or {}).get("session") or ""),
            str(r.get("entity") or r.get("entity_raw") or ""),
            _CONFIDENCE_RANK.get(str(r.get("confidence") or ""), 9),
            -len(str(r.get("claim") or "")),
            str(r.get("id") or ""),
        ),
    )

    kept: list[dict[str, Any]] = []
    buckets: dict[tuple[str, str], list[tuple[str, str, frozenset[str]]]] = defaultdict(list)
    exact_seen: dict[tuple[str, str], set[tuple[str, str, frozenset[str]]]] = defaultdict(set)
    merged = 0

    for row in ordered:
        anchor = row.get("anchor") or {}
        session = str(anchor.get("session") or "").strip()
        entity = str(row.get("entity") or row.get("entity_raw") or "").strip()
        claim = str(row.get("claim") or "").strip()
        if not claim:
            merged += 1
            continue

        ev_level = str(row.get("evidence_level") or "").strip()
        num_tokens = _extract_number_tokens(row)
        norm = _PUNCT_RE.sub("", claim)
        bucket_key = (entity, session)
        if norm and (norm, ev_level, num_tokens) in exact_seen[bucket_key]:
            merged += 1
            continue

        bg = _bigrams(claim)
        is_dup = False
        if len(bg) >= min_bigrams:
            for prev_claim, prev_ev, prev_nums in buckets[bucket_key]:
                if (
                    prev_ev == ev_level
                    and prev_nums == num_tokens
                    and len(_bigrams(prev_claim)) >= min_bigrams
                    and bigram_containment(prev_claim, claim) >= threshold
                ):
                    is_dup = True
                    break

        if is_dup:
            merged += 1
            continue

        if norm:
            exact_seen[bucket_key].add((norm, ev_level, num_tokens))
        buckets[bucket_key].append((claim, ev_level, num_tokens))
        kept.append(row)

    return kept, merged


def extract_digest_only(md_text: str) -> str:
    """从单场产物 Markdown 中仅提取 AI 要点，彻底剥离逐字稿原文。"""
    text = (md_text or "").strip()
    if not text:
        return ""

    digest = ""
    if _mdview is not None:
        try:
            _body, dig = _mdview.split_md(text)
            if dig and dig.strip():
                digest = dig.strip()
        except Exception:  # noqa: BLE001
            digest = ""

    if not digest:
        d_match = _DIGEST_H1_RE.search(text)
        b_match = _RAW_BODY_H_RE.search(text)
        if d_match and (b_match is None or d_match.start() < b_match.start()):
            digest = text[d_match.start() : b_match.start()] if b_match else text[d_match.start() :]
        elif d_match:
            digest = text[d_match.start() :]
        elif b_match:
            # 常见简版格式：前面是 AI 要点，后面接 `## 逐字稿` 或 `## 原文`
            digest = text[: b_match.start()]
        else:
            # 无任何逐字稿分隔标题时，仅当不含明显逐字稿时间戳流且含有总结结构时保留
            ts_hits = len(_TS_LINE_RE.findall(text))
            if ts_hits >= 3 and not _DIGEST_START_H_RE.search(text):
                return ""
            digest = text

    # 二次兜底防线：无论走哪条分支，一旦发现逐字稿/原文标题，强制截断其后全部内容
    cut = _RAW_BODY_H_RE.search(digest)
    if cut:
        digest = digest[: cut.start()]

    # 去掉顶部的 `# AI 整理要点` 与尾部游离 `---` 分隔线
    lines = digest.splitlines()
    while lines and (_DIGEST_H1_RE.match(lines[0]) or not lines[0].strip()):
        lines.pop(0)
    while lines and (lines[-1].strip() == "---" or not lines[-1].strip()):
        lines.pop()

    cleaned = "\n".join(lines).strip()
    # 若只剩空标题或纯时间戳正文，拒收
    if not cleaned:
        return ""
    if len(_TS_LINE_RE.findall(cleaned)) >= 5 and not _DIGEST_START_H_RE.search(cleaned):
        return ""
    return cleaned


def row_date_channel(row: dict[str, Any]) -> tuple[str, str]:
    anchor = row.get("anchor") or {}
    session = str(anchor.get("session") or "").strip()
    p_date, p_channel = parse_session_info(session)
    date_s = str(anchor.get("date") or p_date or "").strip()
    channel = str(anchor.get("channel") or p_channel or "").strip()
    return date_s, channel


def _extract_digest_channel(
    session_id: str,
    *,
    md_path: str = "",
    source_name: str = "",
    title: str = "",
) -> str:
    """尽最大可能解析单场要点的真实频道名（兼容 NAS job_id 哈希、嘉宾前缀与 VOD 折叠）。"""
    parent_name = Path(md_path.replace("\\", "/")).parent.name if md_path else ""
    if (
        session_id.strip().endswith("_vod")
        or parent_name.endswith("_vod")
        or _VOD_TITLE_RE.match((title or "").strip())
        or _VOD_TITLE_RE.match((source_name or "").strip())
    ):
        return "深度探校VOD"

    if title:
        m_guest = _STRUCTURED_GUEST_RE.match(title.strip())
        if m_guest:
            guest = m_guest.group(1).strip()
            if 2 <= len(guest) <= 16 and not guest.startswith("orig_") and not guest.isdigit():
                return _canonical_channel(guest)

    if parent_name:
        _, ch = parse_session_info(parent_name)
        if ch:
            return _canonical_channel(ch)
    _, ch = parse_session_info(session_id)
    if ch:
        return _canonical_channel(ch)
    if source_name:
        cleaned = re.split(r"\s+[-—]\s+|[-—]", source_name.strip(), maxsplit=1)[0].strip()
        if cleaned:
            return _canonical_channel(cleaned)
    if title:
        no_date = re.sub(r"^(?:\d{4}-\d{2}-\d{2}|\d{8})[\s\-—]*", "", title.strip())
        cleaned = re.split(r"\s+[-—]\s+|[-—]", no_date, maxsplit=1)[0].strip()
        if cleaned:
            return _canonical_channel(cleaned)
    return _canonical_channel(session_id.strip())


def format_compact_assertion(row: dict[str, Any], *, include_entity: bool = False) -> str:
    """格式化为紧凑单行断言：`- [ID] (YYYY-MM-DD｜频道｜attr｜证据层级) claim 〔引：...〕`。"""
    rid = str(row.get("id") or "").strip()
    date_s, channel = row_date_channel(row)
    attr = str(row.get("attr") or "").strip()
    entity = str(row.get("entity") or row.get("entity_raw") or "").strip()
    evidence_level = str(row.get("evidence_level") or "").strip()

    meta_parts: list[str] = []
    if date_s:
        meta_parts.append(date_s)
    if channel:
        meta_parts.append(channel)
    if include_entity and entity:
        meta_parts.append(entity)
    if attr:
        meta_parts.append(attr)
    if evidence_level:
        meta_parts.append(evidence_level)

    period = str(row.get("period") or "").strip()
    target_year = str(row.get("target_year") or "").strip()
    if include_entity:
        if period and target_year and target_year not in period:
            meta_parts.append(f"{period}/{target_year}")
        elif period or target_year:
            meta_parts.append(period or target_year)

    meta_str = f"({'｜'.join(meta_parts)})" if meta_parts else ""
    id_part = f"[{rid}] " if rid else ""
    claim = " ".join(str(row.get("claim") or "").split())
    warn = " ⚠" if str(row.get("confidence") or "").strip().lower() == "low" else ""

    quote = " ".join(str(row.get("quote") or "").split())
    quote_part = ""
    if quote and _PUNCT_RE.sub("", quote) != _PUNCT_RE.sub("", claim):
        if len(quote) > 64:
            quote = quote[:63].rstrip() + "…"
        quote = quote.replace("[", "〔").replace("]", "〕")
        quote_part = f" 〔引：{quote}〕"

    prefix = f"- {id_part}{meta_str}".strip()
    return f"{prefix} {claim}{warn}{quote_part}"


def is_actionable_calendar(row: dict[str, Any]) -> bool:
    """日历过滤：仅保留含明确时间/届别/窗口/季节线索且非元话术的 招生动作/时间节点。"""
    if str(row.get("attr") or "").strip() not in ACTION_ATTRS:
        return False
    claim = str(row.get("claim") or "").strip()
    if not claim or is_meta_chatter(claim):
        return False
    period = str(row.get("period") or "").strip()
    target_year = str(row.get("target_year") or "").strip()
    if period or target_year:
        return True
    return bool(_TIME_CUE_RE.search(claim))


def _load_jsonl(text: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in (text or "").splitlines():
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            rows.append(obj)
    return rows


def _load_user_nas_config(config_path: Path | None = None) -> tuple[str, str]:
    path = config_path or (_ROOT / "config" / "user.json")
    if not path.is_file():
        return "", ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "", ""
    nas = data.get("nas") if isinstance(data, dict) else None
    if not isinstance(nas, dict):
        return "", ""
    return str(nas.get("base_url") or "").strip(), str(nas.get("token") or "").strip()


def _http_get_bytes(url: str, *, token: str = "", timeout: int = 60) -> bytes:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    headers: dict[str, str] = {}
    if token:
        headers["X-WXLIVE-Token"] = token
    req = urllib.request.Request(url, headers=headers, method="GET")
    with opener.open(req, timeout=timeout) as resp:
        return resp.read()


def _http_get_json(url: str, *, token: str = "", timeout: int = 30) -> Any:
    raw = _http_get_bytes(url, token=token, timeout=timeout)
    return json.loads(raw.decode("utf-8"))


def _within_days(date_str: str, cutoff: date) -> bool:
    if not date_str:
        return False
    try:
        d = date.fromisoformat(date_str[:10])
    except ValueError:
        return False
    return d >= cutoff


def load_from_local(
    data_dir: Path,
    *,
    days: int,
    ref_date: date,
) -> tuple[list[dict[str, Any]], list[BriefItem], list[SessionDigestItem]]:
    """从本地目录加载断言、简报与近 N 天单场纯 AI 要点（零网络请求）。

    支持两种目录结构：
    1. NAS `data/` 目录（含 `insights/` 与可选 `transcripts/`）
    2. 已解压的 `insights/` 目录（直接含 `all_assertions.jsonl`、可选 `briefs/`、可选 `transcripts/`）
    """
    base = Path(data_dir)
    if not base.exists():
        raise FileNotFoundError(f"本地目录不存在: {base}")

    if (base / "insights").is_dir() and (
        (base / "insights" / "all_assertions.jsonl").is_file()
        or (base / "insights" / "full_sessions").is_dir()
        or (base / "insights" / "briefs").is_dir()
    ):
        insights_dir = base / "insights"
        transcripts_candidates = [base / "transcripts"]
    else:
        insights_dir = base
        transcripts_candidates = [base / "transcripts", base.parent / "transcripts"]

    # 1. 读取断言
    rows: list[dict[str, Any]] = []
    all_jsonl = insights_dir / "all_assertions.jsonl"
    if all_jsonl.is_file():
        rows = _load_jsonl(all_jsonl.read_text(encoding="utf-8", errors="replace"))
    elif (insights_dir / "full_sessions").is_dir():
        for sess_dir in sorted((insights_dir / "full_sessions").iterdir()):
            f = sess_dir / "assertions.jsonl"
            if f.is_file():
                rows.extend(_load_jsonl(f.read_text(encoding="utf-8", errors="replace")))

    # 2. 读取简报
    cutoff = ref_date - timedelta(days=max(0, days))
    briefs: list[BriefItem] = []
    briefs_dir = insights_dir / "briefs"
    has_brief_files = False
    if briefs_dir.is_dir():
        brief_paths = sorted(briefs_dir.glob("*.md"), key=lambda x: x.name, reverse=True)
        has_brief_files = bool(brief_paths)
        for p in brief_paths:
            b_date = extract_date_str(p.stem)
            if b_date and not _within_days(b_date, cutoff):
                continue
            txt = p.read_text(encoding="utf-8", errors="replace").strip()
            if txt:
                briefs.append(BriefItem(name=p.name, date=b_date, text=txt))
    if not has_brief_files and (insights_dir / "latest_brief.md").is_file():
        txt = (insights_dir / "latest_brief.md").read_text(encoding="utf-8", errors="replace").strip()
        if txt:
            l_date = extract_date_str(txt)
            if not l_date or _within_days(l_date, cutoff):
                briefs.append(BriefItem(name="latest_brief.md", date=l_date, text=txt))

    # 3. 读取近 N 天单场纯 AI 要点
    digests: list[SessionDigestItem] = []
    seen_sessions: set[str] = set()
    for t_dir in transcripts_candidates:
        if not t_dir.is_dir():
            continue
        entries = sorted(t_dir.iterdir(), key=lambda x: x.name, reverse=True)
        for entry in entries:
            if entry.is_dir():
                mds = sorted(entry.glob("*.md"), key=lambda x: x.stat().st_mtime)
                if not mds:
                    continue
                md_path = mds[-1]
                sess_id = entry.name
                raw_title = md_path.stem
            elif entry.is_file() and entry.suffix.lower() == ".md":
                md_path = entry
                sess_id = entry.stem
                raw_title = entry.stem
            else:
                continue

            if sess_id in seen_sessions:
                continue
            s_date, s_ch = parse_session_info(sess_id)
            if not s_date:
                s_date = extract_date_str(raw_title)
            if not _within_days(s_date, cutoff):
                continue
            text = md_path.read_text(encoding="utf-8", errors="replace")
            dig = extract_digest_only(text)
            if not dig:
                continue
            seen_sessions.add(sess_id)
            title = raw_title if raw_title != sess_id else (s_ch or sess_id)
            local_md_path = str(md_path) if entry.is_dir() else ""
            ch = _extract_digest_channel(sess_id, md_path=local_md_path, title=title)
            digests.append(
                SessionDigestItem(
                    session_id=sess_id,
                    date=s_date,
                    title=title,
                    digest=dig,
                    channel=ch,
                    md_path=local_md_path,
                )
            )

    digests.sort(key=lambda d: (d.date, d.session_id), reverse=True)
    return rows, briefs[:5], digests


def load_from_nas(
    base_url: str,
    token: str,
    *,
    days: int,
    ref_date: date,
) -> tuple[list[dict[str, Any]], list[BriefItem], list[SessionDigestItem]]:
    """从 NAS HTTP API 拉取 insights ZIP 与近 N 天已完成的单场 AI 要点。"""
    base = base_url.rstrip("/")
    if not base:
        raise ValueError("未配置 NAS base_url，请检查 config/user.json 或传入 --base-url")

    cutoff = ref_date - timedelta(days=max(0, days))

    # 1. 下载 /api/insights/export ZIP 到内存
    zip_bytes = _http_get_bytes(f"{base}/api/insights/export", token=token, timeout=90)
    rows: list[dict[str, Any]] = []
    briefs: list[BriefItem] = []

    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        names = set(zf.namelist())
        if "all_assertions.jsonl" in names:
            rows = _load_jsonl(zf.read("all_assertions.jsonl").decode("utf-8", errors="replace"))

        brief_names = sorted(
            [n for n in names if n.startswith("briefs/") and n.endswith(".md")],
            reverse=True,
        )
        for bname in brief_names:
            stem = Path(bname).stem
            b_date = extract_date_str(stem)
            if b_date and not _within_days(b_date, cutoff):
                continue
            txt = zf.read(bname).decode("utf-8", errors="replace").strip()
            if txt:
                briefs.append(BriefItem(name=Path(bname).name, date=b_date, text=txt))
        if not brief_names and "latest_brief.md" in names:
            txt = zf.read("latest_brief.md").decode("utf-8", errors="replace").strip()
            if txt:
                l_date = extract_date_str(txt)
                if not l_date or _within_days(l_date, cutoff):
                    briefs.append(BriefItem(name="latest_brief.md", date=l_date, text=txt))

    # 2. 获取 /api/jobs，拉取近 N 天已完成场次的 /api/jobs/{id}/transcript
    jobs_payload = _http_get_json(f"{base}/api/jobs", token=token, timeout=30)
    jobs = jobs_payload if isinstance(jobs_payload, list) else (jobs_payload.get("jobs") or [])

    digests: list[SessionDigestItem] = []
    for job in jobs:
        if not isinstance(job, dict) or job.get("status") != "completed":
            continue
        jid = str(job.get("id") or "").strip()
        if not jid:
            continue
        j_date = extract_date_str(jid)
        if not j_date and isinstance(job.get("created_at"), (int, float)):
            j_date = datetime.fromtimestamp(float(job["created_at"])).strftime("%Y-%m-%d")
        if not j_date:
            j_date = extract_date_str(str(job.get("title") or ""))
        if not _within_days(j_date, cutoff):
            continue

        try:
            tr_payload = _http_get_json(f"{base}/api/jobs/{jid}/transcript", token=token, timeout=45)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            print(f"[warn] 拉取任务 {jid} 产物失败，已跳过: {exc}", file=sys.stderr)
            continue

        md_text = str((tr_payload or {}).get("md_text") or "")
        dig = extract_digest_only(md_text)
        if not dig:
            continue
        title = str(job.get("title") or jid).strip()
        job_md_path = str(job.get("md_path") or "")
        ch = _extract_digest_channel(
            jid,
            md_path=job_md_path,
            source_name=str(job.get("source_name") or ""),
            title=title,
        )
        digests.append(
            SessionDigestItem(
                session_id=jid,
                date=j_date,
                title=title,
                digest=dig,
                channel=ch,
                md_path=job_md_path,
            )
        )

    digests.sort(key=lambda d: (d.date, d.session_id), reverse=True)
    return rows, briefs[:5], digests


def _sort_rows_newest_first(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        rows,
        key=lambda r: (
            row_date_channel(r)[0],
            str((r.get("anchor") or {}).get("session") or ""),
            str(r.get("id") or ""),
        ),
        reverse=True,
    )


def _distinct_sessions(rows: list[dict[str, Any]]) -> int:
    sessions = {
        str((r.get("anchor") or {}).get("session") or "").strip()
        for r in rows
    } - {""}
    return len(sessions)


def _build_channel_alias_map(channels: list[str]) -> dict[str, str]:
    """将带后缀的同频道衍生名（如 `老胡侃升学789...` / `私家探校聊聊天外`）归并至高频规范频道名。"""
    counts: dict[str, int] = defaultdict(int)
    for ch in channels:
        c = (ch or "").strip()
        if c:
            counts[c] += 1
    bases = sorted(
        [k for k, cnt in counts.items() if cnt >= 2 and len(k) >= 4 and not k.startswith("orig_")],
        key=len,
        reverse=True,
    )
    aliases: dict[str, str] = {}
    for ch in counts:
        if ch.startswith("orig_"):
            continue
        for base in bases:
            if ch != base and ch.startswith(base):
                aliases[ch] = base
                break
    return aliases


def _canonical_channel(channel: str, channel_aliases: dict[str, str] | None = None) -> str:
    c = (channel or "").strip()
    if not c:
        return ""
    if c.endswith("_vod") or c.startswith("深度聊聊") or c.startswith("老三区高中"):
        return "深度探校VOD"
    if channel_aliases and c in channel_aliases:
        return channel_aliases[c]
    return c


def _row_canonical_channel(
    row: dict[str, Any],
    channel_aliases: dict[str, str] | None = None,
) -> str:
    anchor = row.get("anchor") or {}
    sess = str(anchor.get("session") or "").strip()
    if sess.endswith("_vod"):
        return "深度探校VOD"
    return _canonical_channel(row_date_channel(row)[1], channel_aliases)


def _distinct_channels(
    rows: list[dict[str, Any]],
    channel_aliases: dict[str, str] | None = None,
) -> int:
    channels = {_row_canonical_channel(r, channel_aliases) for r in rows} - {""}
    return len(channels)


def _render_overview_and_briefs(
    *,
    now_str: str,
    source_label: str,
    days: int,
    raw_count: int,
    meta_filtered: int,
    dedup_merged: int,
    off_topic_sessions: int = 0,
    off_topic_rows: int = 0,
    cleaned_rows: list[dict[str, Any]],
    selected_schools_count: int,
    total_schools_count: int,
    topic_count: int,
    briefs: list[BriefItem],
    calendar_rows: list[dict[str, Any]],
) -> str:
    all_sessions = _distinct_sessions(cleaned_rows)
    out: list[str] = [
        "# 周期性深度复盘数据包 · 总览与简报",
        "",
        f"- 导出时间：{now_str}",
        f"- 数据来源：{source_label}",
        f"- 近期窗口：近 {days} 天",
        "",
        "## 语料统计",
        "",
        f"- 覆盖场次：{all_sessions} 场",
        f"- 原始断言：{raw_count} 条 → 清洗去重后：{len(cleaned_rows)} 条（剔除纯元话术 {meta_filtered} 条，合并近重复 {dedup_merged} 条，剔除偏题/非广州场次 {off_topic_sessions} 场 / {off_topic_rows} 条）",
        f"- 涉及学校：{total_schools_count} 所（本包精选入档 {selected_schools_count} 所）",
        f"- 政策/专题：{topic_count} 个",
        f"- 可行动招生时间节点：{len(calendar_rows)} 条",
        "",
        f"## 近期 AI 复盘简报（近 {days} 天最新 {len(briefs)} 期）",
        "",
    ]

    if not briefs:
        out.append("- 暂无符合时间窗口的复盘简报。")
        out.append("")
    else:
        for idx, b in enumerate(briefs):
            out.append(f"### 简报：{b.name}")
            out.append("")
            if idx >= 1:
                out.append("> （历史简报：为防止重建重排导致旧编号漂移，已剥离旧期 [ID]，正文引用请以本期断言包为准）")
                out.append("")
                out.append(strip_citation_ids(b.text).strip())
            else:
                out.append(b.text)
            out.append("")

    out.append(f"## 可行动招生动作与时间节点日历（最新 {len(calendar_rows)} 条）")
    out.append("")
    if not calendar_rows:
        out.append("- 暂无含明确时间/窗口线索的招生动作或时间节点。")
        out.append("")
    else:
        for r in calendar_rows:
            out.append(format_compact_assertion(r, include_entity=True))
        out.append("")

    return "\n".join(out)


def _render_schools_pack(
    school_groups: dict[str, list[dict[str, Any]]],
    *,
    priority_schools: list[str],
    top_schools: int,
    min_rows: int,
    channel_aliases: dict[str, str] | None = None,
) -> tuple[str, list[str]]:
    priority_order: list[str] = []
    seen_prio: set[str] = set()
    for s in priority_schools:
        name = s.strip()
        if name and name not in seen_prio:
            seen_prio.add(name)
            priority_order.append(name)

    remaining: list[tuple[str, list[dict[str, Any]]]] = [
        (name, rows)
        for name, rows in school_groups.items()
        if name not in seen_prio and len(rows) >= min_rows
    ]
    remaining.sort(
        key=lambda item: (
            -_distinct_sessions(item[1]),
            -_distinct_channels(item[1], channel_aliases),
            -len(item[1]),
            item[0],
        )
    )
    auto_selected = [name for name, _ in remaining[: max(0, top_schools)]]

    final_order = priority_order + auto_selected

    out: list[str] = [
        f"# 目标学校高密度断言包（共 {len(final_order)} 所）",
        "",
        f"> 优先学校置顶（{len(priority_order)} 所），其余按跨场次与跨频道覆盖广度降序自动收录"
        f"（场次数 → 频道数 → 断言数，门槛 ≥ {min_rows} 条，上限 {top_schools} 所）；"
        "断言按日期倒序排列并保留 `evidence_level` 与 `〔引：...〕` 原文溯源，`⚠` 表示低置信度。",
        "",
    ]

    if not final_order:
        out.append("- 暂无符合条件的学校断言。")
        out.append("")
        return "\n".join(out), final_order

    for name in final_order:
        rows = _sort_rows_newest_first(school_groups.get(name, []))
        sess_cnt = _distinct_sessions(rows)
        out.append(f"## {name}（{sess_cnt} 场 / {len(rows)} 条）")
        out.append("")
        if not rows:
            out.append("- 暂无已归档断言。")
        else:
            for r in rows:
                out.append(format_compact_assertion(r, include_entity=False))
        out.append("")

    return "\n".join(out), final_order


def _render_topics_pack(topic_groups: dict[str, list[dict[str, Any]]]) -> str:
    ordered_keys = list(DEFAULT_TOPIC_ORDER)
    for k in sorted(topic_groups.keys()):
        if k not in ordered_keys:
            ordered_keys.append(k)

    out: list[str] = [
        "# 七大政策与升学专题断言包",
        "",
        "> 已过滤元话术并按数字/证据层级保护去重，断言按场次日期倒序排列，保留 `evidence_level` 与 `〔引：...〕` 原文溯源，`⚠` 表示低置信度。",
        "",
    ]
    for topic in ordered_keys:
        rows = _sort_rows_newest_first(topic_groups.get(topic, []))
        sess_cnt = _distinct_sessions(rows)
        out.append(f"## {topic}（{sess_cnt} 场 / {len(rows)} 条）")
        out.append("")
        if not rows:
            out.append("- 暂无该专题断言。")
        else:
            for r in rows:
                out.append(format_compact_assertion(r, include_entity=False))
        out.append("")

    return "\n".join(out)


def _temporal_spread_order(items: list[SessionDigestItem]) -> list[SessionDigestItem]:
    """将按日期倒序排列的场次重排为覆盖全窗口的时间分散序列（最新 → 最早 → 中点二分）。"""
    n = len(items)
    if n <= 2:
        return list(items)
    order: list[int] = [0, n - 1]
    seen = {0, n - 1}
    queue: list[tuple[int, int]] = [(0, n - 1)]
    while queue:
        lo, hi = queue.pop(0)
        if hi - lo <= 1:
            continue
        mid = (lo + hi) // 2
        if mid not in seen:
            seen.add(mid)
            order.append(mid)
        queue.append((lo, mid))
        queue.append((mid, hi))
    return [items[i] for i in order]


def _item_canonical_channel(
    item: SessionDigestItem,
    channel_aliases: dict[str, str] | None = None,
) -> str:
    raw = (item.channel or "").strip() or _extract_digest_channel(item.session_id, title=item.title)
    return _canonical_channel(raw, channel_aliases)


def _stratified_digest_candidates(
    digests: list[SessionDigestItem],
    *,
    channel_aliases: dict[str, str] | None = None,
) -> list[SessionDigestItem]:
    """按规范化频道分层 + 全时间窗跨度抽样，均衡覆盖多期活跃频道与独立专场。"""
    if not digests:
        return []

    by_channel: dict[str, list[SessionDigestItem]] = defaultdict(list)
    for item in digests:
        ch = _item_canonical_channel(item, channel_aliases)
        by_channel[ch].append(item)

    multi_queues: list[tuple[str, list[SessionDigestItem]]] = []
    single_items: list[tuple[str, SessionDigestItem]] = []

    for ch, grp in by_channel.items():
        grp_sorted = sorted(grp, key=lambda d: (d.date, d.session_id), reverse=True)
        if len(grp_sorted) >= 2:
            multi_queues.append((ch, _temporal_spread_order(grp_sorted)))
        else:
            single_items.append((ch, grp_sorted[0]))

    multi_queues.sort(
        key=lambda kv: (kv[1][0].date, len(kv[1]), kv[0]),
        reverse=True,
    )
    # 具名专场优先于未解析的 orig_* 原始流编号，并按日期倒序排列
    single_items.sort(
        key=lambda kv: (
            kv[0].startswith("orig_"),
            -int((kv[1].date or "0000-00-00").replace("-", "")),
            kv[0],
        )
    )

    if not multi_queues:
        return [item for _, item in single_items]

    candidates: list[SessionDigestItem] = []
    single_idx = 0
    max_rounds = max(len(q) for _, q in multi_queues)
    for rnd in range(max_rounds):
        for _, q in multi_queues:
            if rnd < len(q):
                candidates.append(q[rnd])
        # 第 0/1 轮先确保全部活跃频道各有最新+最早两端样本，同时穿插具名独立专场；第 2 轮起优先补齐剩余专场
        single_quota = 2 if rnd == 0 else (4 if rnd == 1 else 2)
        for _ in range(single_quota):
            if single_idx < len(single_items):
                candidates.append(single_items[single_idx][1])
                single_idx += 1

    while single_idx < len(single_items):
        candidates.append(single_items[single_idx][1])
        single_idx += 1
    return candidates


def _render_recent_digests(
    digests: list[SessionDigestItem],
    *,
    days: int,
    max_digest_chars: int,
    channel_aliases: dict[str, str] | None = None,
) -> str:
    if channel_aliases is None:
        channel_aliases = _build_channel_alias_map(
            [_item_canonical_channel(d) for d in digests]
        )
    candidates = _stratified_digest_candidates(digests, channel_aliases=channel_aliases)
    included: list[SessionDigestItem] = []
    used_chars = 0
    for item in candidates:
        header = f"## {item.date or '未知日期'} {item.title}".strip()
        block = f"{header}\n\n{item.digest}\n\n"
        if used_chars > 0 and used_chars + len(block) > max_digest_chars:
            break
        included.append(item)
        used_chars += len(block)

    included.sort(key=lambda d: (d.date, d.session_id), reverse=True)
    included_channels = {
        _item_canonical_channel(d, channel_aliases) for d in included
    } - {""}
    total_channels = {
        _item_canonical_channel(d, channel_aliases) for d in digests
    } - {""}

    omitted = len(digests) - len(included)
    out: list[str] = [
        f"# 近 {days} 天单场 AI 要点合集（{len(included)} / {len(digests)} 场）",
        "",
        f"> 仅保留纯 AI 整理要点（已剥离逐字稿原文），采用跨频道全时间窗分层抽样（覆盖 {len(included_channels)} / {len(total_channels)} 个频道），"
        f"正文按日期倒序排列；软上限 {max_digest_chars:,} 字符"
        + (f"，另有 {omitted} 场因预算上限未纳入。" if omitted > 0 else "。"),
        "",
    ]
    if not included:
        out.append("- 近窗口期内暂无可用的单场 AI 要点。")
        out.append("")
        return "\n".join(out)

    for item in included:
        header = f"## {item.date or '未知日期'} {item.title}".strip()
        out.append(header)
        out.append("")
        out.append(item.digest)
        out.append("")

    return "\n".join(out)


def _load_ground_truth_content(gt_path: Path) -> str:
    """从外部文件或目录读取官方政策/分数线等权威事实锚点，生成 `05_ground_truth.md`。"""
    path = Path(gt_path)
    if not path.exists():
        raise FileNotFoundError(f"外部权威事实锚点路径不存在: {path}")

    blocks: list[str] = []
    if path.is_file():
        txt = path.read_text(encoding="utf-8", errors="replace").strip()
        if txt:
            blocks.append(f"## 来源：{path.name}\n\n{txt}")
    elif path.is_dir():
        files = sorted(
            [p for p in path.iterdir() if p.is_file() and p.suffix.lower() in {".md", ".txt"}],
            key=lambda p: p.name,
        )
        for f in files:
            txt = f.read_text(encoding="utf-8", errors="replace").strip()
            if txt:
                blocks.append(f"## 来源：{f.name}\n\n{txt}")

    if not blocks:
        raise ValueError(f"外部权威事实锚点未检测到有效 .md / .txt 内容: {path}")

    out: list[str] = [
        "# 外部官方权威事实锚点（Ground Truth）",
        "",
        f"> 数据源：{path}",
        "> 用途：作为交叉核验基准，与直播间口径（`主播自述` / `家长转述` / `未标注`）对照，识别夸大、过时或矛盾宣传。",
        "",
    ]
    out.extend(blocks)
    out.append("")
    return "\n".join(out)


def _render_prompt_for_llm(*, days: int, priority_schools: list[str], has_ground_truth: bool = False) -> str:
    prio_hint = "、".join(priority_schools) if priority_schools else "（如：华附、白省、云城培英、华实）"
    gt_line = "\n- `05_ground_truth.md`：外部官方权威事实锚点（用于交叉核验直播口径）" if has_ground_truth else ""
    gt_constraint = (
        "\n4. **外部权威锚点优先**：当直播间口径与 `05_ground_truth.md` 冲突时，必须以官方权威锚点为准并显式指出偏差。"
        if has_ground_truth
        else ""
    )
    return f"""# 广州小升初周期性深度复盘分析指令

请结合我随附的情报数据包文件，完成一次深度的周期性（近 {days} 天）升学情报审计与个体化择校推演：
- `01_overview_and_briefs.md`：语料统计、近期简报与可行动招生时间节点日历
- `02_schools_pack.md`：目标学校高密度去重断言（含 `[ID]` 编号、`evidence_level`、`〔引：...〕` 原文溯源与低置信度 `⚠` 标记）
- `03_topics_pack.md`：七大政策与升学策略专题断言
- `04_recent_digests.md`：近 {days} 天跨频道分层抽样单场纯 AI 要点（已剥离逐字稿原文）{gt_line}

---

## 【家庭与孩子画像（粘贴前请填）】

- **学籍/户籍区**：[请填写，如：白云区户籍+白云区学籍 / 越秀区学籍等]
- **年级**：[请填写，如：六年级上 / 五年级下]
- **校内成绩**：[请填写，如：语数英全优、年级前10% / 数学拔尖语文中等]
- **数学/英语竞赛证书**：[请填写，如：希望杯/YMO情况、KET/PET/FCE 成绩、暂无]
- **住宿接受度**：[请填写，如：可全寄宿 / 仅走读 / 优先走读也可接受半寄宿]
- **民办预算**：[请填写，如：可接受 6-10 万/年 / 仅考虑公办或 4 万以内民办]
- **意向目标校**：[请填写，如：{prio_hint}]

---

## 请严格按以下 5 项交付物输出

### 1. 近 {days} 天核心动态演变与跨主播语义冲突终审
- 梳理近 {days} 天政策风向、密考/点招节奏、重点校口径的关键变化。
- 对矛盾信息执行**语义冲突终审**：严格附带 `[ID]` 溯源，明确区分 **同主播前后改口** vs **跨主播口径分歧**，判断哪一侧更贴近最新事实，并单独列出**仍未解的疑点**。

### 2. 主播立场与商业带货滤镜
- 基于各频道在 `02_schools_pack.md` / `03_topics_pack.md` / `04_recent_digests.md` 中的高频推荐、避坑话术与断言倾向，识别各主播的潜在利益关联（如合作机构/课包推销、固定合作民办校倾向、制造焦虑或过度捧杀的口径偏差）。

### 3. 目标校横向对比矩阵
- 以**同屏 Markdown 表格**对比重点学校（优先覆盖画像中的意向目标校及包内高频校），维度必须包含：
  `学校 | 定位 | 班型分层 | 加工能力 | 门槛 | 费用 | 住宿 | 近期动作 | 风险`
- 单元格内关键数字/结论必须附 `[ID]` 或场次日期；包内未出现的维度一律填“材料未提及”，严禁脑补。

### 4. 个体化择校组合策略（冲 / 稳 / 保）
- 严格对照【家庭与孩子画像】的户籍学籍、成绩证书、住宿与预算硬约束，给出 **冲 / 稳 / 保** 三档可执行组合建议。
- 必须给出**明确排除项及排除理由**（例如：超出预算、不满足区属/户籍条件、住宿/管理风格不匹配、性价比偏低等）。

### 5. 未来 30 天高优先级行动清单
- 按紧迫度（P0 本周 / P1 两周内 / P2 本月）排序，结合 `01_overview_and_briefs.md` 日历与各校最新动作，列出具体动作（投简历、探校、查官网等）。
- 明确标注**哪些主播宣传口径必须通过学校官网/公众号/线下招生办核实**（尤其是带 `⚠` 标记或存在分歧的信息）。

---

## 铁律与防幻觉约束

1. **严禁脱离给定材料编造数据、分数线、学费或招生计划**；所有事实性判断、数据引用与对比结论，**必须附带 `[ID]` 编号或具体场次日期**。
2. 遇到包内信息缺失或存在未解矛盾时，必须直白标注“**材料未提及**”或“**口径冲突待核实**”，禁止用模型先验记忆填补空白。
3. `⚠` 标记的断言属于低置信度或歧义来源，不得单独作为确定性结论的唯一依据。{gt_constraint}
"""


def _compute_file_stat(filename: str, text: str) -> FileStat:
    raw = text.encode("utf-8")
    cjk = len(_CJK_RE.findall(text))
    total = len(text)
    est = round(total / 1.5)
    return FileStat(
        filename=filename,
        bytes_count=len(raw),
        cjk_chars=cjk,
        total_chars=total,
        est_tokens=est,
    )


def _fit_assessment(total_tokens: int) -> tuple[str, str]:
    if total_tokens <= 800_000:
        pct = total_tokens / 1_000_000 * 100
        gemini = f"✅ 极充裕（约占 Gemini 1M 上下文 {pct:.1f}%）"
    elif total_tokens <= 950_000:
        gemini = "⚠️ 接近 Gemini 1M 上限，建议适当压低 --max-digest-chars"
    else:
        gemini = "❌ 超过 Gemini 1M，请缩减 --top-schools 或 --max-digest-chars"

    if total_tokens <= 55_000:
        deepseek = "✅ 可单次直喂 DeepSeek 64K / 128K"
    elif total_tokens <= 110_000:
        deepseek = "⚠️ 适配 DeepSeek 128K（若用 64K 端建议拆掉 04_recent_digests.md 分两轮喂）"
    else:
        deepseek = "❌ 超过 DeepSeek 128K（建议调小 --max-digest-chars / --top-schools 或分批喂）"

    return gemini, deepseek


def export_review_pack(
    *,
    data_dir: Path | None = None,
    base_url: str = "",
    token: str = "",
    days: int = 30,
    top_schools: int = 25,
    priority_schools: list[str] | None = None,
    min_rows: int = 3,
    out_dir: Path,
    max_digest_chars: int = 120_000,
    ref_date: date | None = None,
    ground_truth_path: Path | None = None,
) -> list[FileStat]:
    """执行导出并写入复盘文件（默认 5 份；传入 ground_truth_path 时额外生成 05_ground_truth.md），返回各文件统计信息。"""
    today = ref_date or datetime.now().date()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    prio = list(priority_schools or [])

    gt_md = _load_ground_truth_content(ground_truth_path) if ground_truth_path is not None else ""

    if data_dir is not None:
        raw_rows, briefs, digests = load_from_local(data_dir, days=days, ref_date=today)
        source_label = f"本地目录 ({data_dir})"
    else:
        cfg_url, cfg_tok = _load_user_nas_config()
        eff_url = (base_url or cfg_url).strip()
        eff_tok = (token or cfg_tok).strip()
        raw_rows, briefs, digests = load_from_nas(eff_url, eff_tok, days=days, ref_date=today)
        source_label = f"NAS ({eff_url})"

    valid_raw_count = sum(1 for r in raw_rows if isinstance(r, dict))

    # 偏题/非广州场次复合过滤
    filtered_rows, digests, off_topic_sessions, off_topic_rows = filter_off_topic_sessions(raw_rows, digests)

    # 清洗：过滤纯元话术
    non_meta_rows: list[dict[str, Any]] = []
    meta_filtered = 0
    for r in filtered_rows:
        if not isinstance(r, dict):
            continue
        if is_meta_chatter(str(r.get("claim") or "")):
            meta_filtered += 1
            continue
        non_meta_rows.append(r)

    # 保护性去重：以 NAS v0.6.2 为 SSOT，仅合并同 (entity, session) 内相同证据层级与相同数字集合的极高相似度重复
    cleaned_rows, dedup_merged = dedupe_claims(non_meta_rows, threshold=0.85, min_bigrams=6)

    # 导出侧宣讲口播证据层级兜底修正
    cleaned_rows = normalize_promo_evidence_level(cleaned_rows)

    # 按 school / topic 分组
    school_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    topic_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in cleaned_rows:
        kind = str(r.get("kind") or "school").strip()
        ent = str(r.get("entity") or r.get("entity_raw") or "未标注").strip() or "未标注"
        if kind == "topic":
            topic_groups[ent].append(r)
        else:
            school_groups[ent].append(r)

    # 日历过滤（最新 80 条）
    calendar_rows = _sort_rows_newest_first(
        [r for r in cleaned_rows if is_actionable_calendar(r)]
    )[:80]

    # 构建频道归并映射（兼容历史单场带后缀频道名，防止刷高学校频道计数或挤占专场配额）
    digest_channel_aliases = _build_channel_alias_map(
        [_item_canonical_channel(d) for d in digests]
    )
    row_channel_aliases = _build_channel_alias_map(
        [_item_canonical_channel(d) for d in digests]
        + [_row_canonical_channel(r) for r in cleaned_rows]
    )

    schools_md, selected_schools = _render_schools_pack(
        school_groups,
        priority_schools=prio,
        top_schools=top_schools,
        min_rows=min_rows,
        channel_aliases=row_channel_aliases,
    )
    overview_md = _render_overview_and_briefs(
        now_str=now_str,
        source_label=source_label,
        days=days,
        raw_count=valid_raw_count,
        meta_filtered=meta_filtered,
        dedup_merged=dedup_merged,
        off_topic_sessions=off_topic_sessions,
        off_topic_rows=off_topic_rows,
        cleaned_rows=cleaned_rows,
        selected_schools_count=len(selected_schools),
        total_schools_count=len(school_groups),
        topic_count=len({k for k, v in topic_groups.items() if v} | set(DEFAULT_TOPIC_ORDER)),
        briefs=briefs,
        calendar_rows=calendar_rows,
    )
    topics_md = _render_topics_pack(topic_groups)
    digests_md = _render_recent_digests(
        digests,
        days=days,
        max_digest_chars=max_digest_chars,
        channel_aliases=digest_channel_aliases,
    )
    prompt_md = _render_prompt_for_llm(
        days=days,
        priority_schools=prio,
        has_ground_truth=bool(gt_md),
    )

    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    outputs: list[tuple[str, str]] = [
        ("01_overview_and_briefs.md", overview_md),
        ("02_schools_pack.md", schools_md),
        ("03_topics_pack.md", topics_md),
        ("04_recent_digests.md", digests_md),
    ]
    if gt_md:
        outputs.append(("05_ground_truth.md", gt_md))
    outputs.append(("PROMPT_FOR_LLM.md", prompt_md))

    stats: list[FileStat] = []
    for fname, content in outputs:
        (out_path / fname).write_text(content, encoding="utf-8", newline="\n")
        stats.append(_compute_file_stat(fname, content))

    return stats


def _print_summary(out_dir: Path, stats: list[FileStat]) -> None:
    print(f"已导出深度复盘包至: {out_dir}")
    print("-" * 74)
    print(f"{'文件名':<28} {'字节数':>10} {'汉字数':>10} {'总字符':>10} {'预估Tokens':>11}")
    print("-" * 74)
    total_bytes = 0
    total_cjk = 0
    total_chars = 0
    total_tokens = 0
    for s in stats:
        total_bytes += s.bytes_count
        total_cjk += s.cjk_chars
        total_chars += s.total_chars
        total_tokens += s.est_tokens
        print(
            f"{s.filename:<28} {s.bytes_count:>10,} {s.cjk_chars:>10,} "
            f"{s.total_chars:>10,} {s.est_tokens:>11,}"
        )
    print("-" * 74)
    print(
        f"{'合计':<28} {total_bytes:>10,} {total_cjk:>10,} "
        f"{total_chars:>10,} {total_tokens:>11,}"
    )
    print("-" * 74)
    gemini_fit, deepseek_fit = _fit_assessment(total_tokens)
    print(f"Gemini (1M):         {gemini_fit}")
    print(f"DeepSeek (64K-128K): {deepseek_fit}")


def _parse_schools_arg(raw: str) -> list[str]:
    if not raw:
        return []
    return [p.strip() for p in re.split(r"[,，]", raw) if p.strip()]


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="导出精简、去重后的周期性深度复盘数据包（适用于 Gemini / DeepSeek / Claude）"
    )
    p.add_argument("--data-dir", default="", help="本地 data/ 或 unpacked insights/ 目录（开启离线零网络模式）")
    p.add_argument("--base-url", default="", help="覆盖 config/user.json 中的 nas.base_url")
    p.add_argument("--token", default="", help="覆盖 config/user.json 中的 nas.token")
    p.add_argument("--days", type=int, default=30, help="近 N 天单场要点与简报时间窗口（默认 30）")
    p.add_argument("--top-schools", type=int, default=25, help="自动收录高频学校上限（默认 25）")
    p.add_argument("--schools", default="", help="逗号分隔的优先学校，如 华附,白省,云城培英,华实（强制置顶）")
    p.add_argument("--min-rows", type=int, default=3, help="自动收录学校的最低断言数（默认 3）")
    p.add_argument(
        "--out",
        default="",
        help="输出目录（默认 output/review_packs/<YYYY-MM-DD>）",
    )
    p.add_argument("--max-digest-chars", type=int, default=120000, help="04_recent_digests.md 字符软上限（默认 120000）")
    p.add_argument("--ground-truth", default="", help="可选外部官方政策/分数线锚点文件或目录（导出 05_ground_truth.md）")
    p.add_argument("--no-ground-truth", action="store_true", help="禁用自动探测 config/ground_truth_gz.md")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    out_dir = Path(args.out) if args.out else (_ROOT / "output" / "review_packs" / datetime.now().strftime("%Y-%m-%d"))
    data_dir = Path(args.data_dir) if args.data_dir else None
    if args.no_ground_truth:
        gt_path = None
    elif args.ground_truth:
        gt_path = Path(args.ground_truth)
    else:
        default_gt = _ROOT / "config" / "ground_truth_gz.md"
        gt_path = default_gt if default_gt.is_file() else None
    prio_schools = _parse_schools_arg(args.schools)

    try:
        stats = export_review_pack(
            data_dir=data_dir,
            base_url=args.base_url,
            token=args.token,
            days=args.days,
            top_schools=args.top_schools,
            priority_schools=prio_schools,
            min_rows=args.min_rows,
            out_dir=out_dir,
            max_digest_chars=args.max_digest_chars,
            ground_truth_path=gt_path,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"导出失败: {exc}", file=sys.stderr)
        return 1

    _print_summary(out_dir, stats)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
