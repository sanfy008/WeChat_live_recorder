"""L1：把一场的「AI 整理要点」抽成若干条可核验断言。

一次调用只处理一个要点分块（<= CHUNK_CHARS），避免长上下文导致
后半段漏抽或截断。截断信号（finish_reason=length）会被带出来，
调用方必须据此判断「这场的断言可能不全」，而不是当作抽完了。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

from .. import postprocess
from . import blocks as blocks_mod
from .registry import Entity

PROMPT_VERSION = "insights-v2"
# 块大小与输出上限都压小。实测：单块 6000 字 + max_tokens 4000 时，
# 部分场次反复 502（网关上游超时），而同批其他场次正常——说明跟单请求
# 处理时长有关，不是内容问题。压小后单请求更短，失败率明显下降。
CHUNK_CHARS = 2500
MAX_ROWS_PER_CHUNK = 20

# 块之间的间隔（秒）。见 extract_session 里的实测说明。
CHUNK_GAP_SECONDS = 2.0


@dataclass
class LlmConfig:
    endpoint: str
    api_key: str
    model: str
    effort: str = "low"
    timeout: int = 180


@dataclass
class ChunkResult:
    rows: list[dict] = field(default_factory=list)
    truncated: bool = False
    retries: int = 0
    parse_error: str = ""
    usage: dict | None = None


@dataclass
class SessionResult:
    rows: list[dict] = field(default_factory=list)
    chunks: int = 0
    truncated_chunks: int = 0
    parse_errors: int = 0
    llm_retries: int = 0
    no_blocks: bool = False
    error_samples: list[str] = field(default_factory=list)
    usage: dict = field(default_factory=dict)


def chunk_text(text: str, limit: int = CHUNK_CHARS) -> list[str]:
    """按行累积切块，尽量不把一条要点切断。"""
    if not text:
        return []
    chunks: list[str] = []
    buf: list[str] = []
    size = 0
    for line in text.splitlines():
        ln = len(line) + 1
        if size + ln > limit and buf:
            chunks.append("\n".join(buf))
            buf, size = [], 0
        buf.append(line)
        size += ln
    if buf:
        chunks.append("\n".join(buf))
    return chunks


def build_prompt(entity: Entity, chunk: str, *, max_rows: int = MAX_ROWS_PER_CHUNK) -> str:
    excl = "、".join(entity.exclude) if entity.exclude else "（无）"
    amb = "、".join(entity.ambiguous) if entity.ambiguous else "（无）"
    aliases = "、".join(entity.aliases)
    return f"""你在做信息抽取。下面是从某场微信直播的「AI 整理要点」里
**筛出来的、提到 {entity.key} 的段落**（段落之间可能不连续，`## [场次]` 是来源标记）。

目标实体：{entity.key}（{entity.type}）
可接受的写法：{aliases}
**必须排除**的写法（是别的学校，绝不能算进来）：{excl}
歧义写法（可以抽，但要在 ambiguous 里标注原文用的是哪个）：{amb}

## 抽取规则（逐条都是硬约束）

1. 只抽**明确关于 {entity.key}** 的内容。讲「该校」「这所学校」但没点名的，不要抽。
2. `quote` 必须是从原文**逐字复制**的连续 10–60 字，且**必须包含实体名**。
   不许改写、不许省略号、不许拼接两处。
3. `numbers` 只放 claim 里**原样出现**的数字字符串，不许换算。
   原文写 `443000` 就写 `"443000"`，不许写成 `"4.43万"`。
4. 同一件事在不同场次说法不同时，**分别成条**，不要合并、不要选一个。
5. 原文自己说「好像/据说/不确定」的，`confidence` 给 `low`，不要替它圆。
6. 宁可少抽，不要编。抽不到就返回空数组。

## 输出格式

只输出 JSON 数组，不要任何解释文字、不要 markdown 代码块：

[
  {{"entity_raw": "原文里的写法", "claim": "一句可独立阅读的中文断言",
    "attr": "定位|班型|成绩|门槛|费用|住宿|招生动作|管理风格|风险",
    "numbers": ["721"], "period": "25年" 或 null,
    "evidence_level": "主播自述|家长转述|官方口径|未标注",
    "confidence": "high|mid|low",
    "quote": "从原文逐字复制的连续片段"}}
]

最多 {max_rows} 条。

## 原文节选

{chunk}
"""


def _parse_array(text: str) -> tuple[list[dict], str]:
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        if raw.lower().startswith("json"):
            raw = raw[4:]
    start = raw.find("[")
    if start < 0:
        return [], "no_array"
    end = raw.rfind("]")
    if end <= start:
        # 被截断时可能连收尾的 `]` 都没有：把剩余部分当整体尝试修复
        repaired = _repair_truncated_array(raw[start:])
        if repaired is None:
            return [], "no_array"
        return repaired, ""
    body = raw[start:end + 1]
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        # 输出被截断时最后一个对象往往不完整。逐级回退到上一个完整的 `}`，
        # 保住前面已经抽好的条目，而不是整块丢弃。
        repaired = _repair_truncated_array(body)
        if repaired is None:
            return [], f"json_error:{exc.msg}"
        data = repaired
    if not isinstance(data, list):
        return [], "not_list"
    return [r for r in data if isinstance(r, dict)], ""


def _repair_truncated_array(text: str) -> list[dict] | None:
    """把被截断的 JSON 数组修成「已完成的那些条目」。"""
    for cut in range(len(text) - 1, 0, -1):
        if text[cut] != "}":
            continue
        try:
            data = json.loads(text[:cut + 1] + "]")
        except json.JSONDecodeError:
            continue
        if isinstance(data, list):
            return [r for r in data if isinstance(r, dict)]
    return None


def extract_chunk(entity: Entity, chunk: str, cfg: LlmConfig) -> ChunkResult:
    prompt = build_prompt(entity, chunk)
    messages = [{"role": "user", "content": prompt}]
    out = ChunkResult()
    try:
        text, meta, retries = postprocess._complete_multi_with_retry(
            messages,
            model=cfg.model,
            endpoint=cfg.endpoint,
            api_key=cfg.api_key,
            max_tokens=2000,
            timeout=cfg.timeout,
            reasoning_effort=cfg.effort,
            max_continuations=1,
            retry_delays=(3.0, 8.0),
            label=f"insights:{entity.key}",
        )
    except Exception as exc:  # noqa: BLE001 - 网络/限流失败要带出去，不能吞
        out.parse_error = f"llm_error:{type(exc).__name__}:{str(exc)[:120]}"
        return out
    out.retries = retries
    out.truncated = bool(meta.get("truncated"))
    out.usage = meta.get("usage")
    out.rows, out.parse_error = _parse_array(text)
    return out


def extract_session(entity: Entity, digest: str, cfg: LlmConfig,
                    session: str = "") -> SessionResult:
    """先按实体筛块再抽。

    整份要点直接喂模型时信噪比太差：实测 7 场只抽出 12 条，而试点
    「只喂命中块」是 55 条 / 22 场。所以这里必须先 select。
    """
    res = SessionResult()
    picked = blocks_mod.select(blocks_mod.split_blocks(digest), entity)
    if not picked:
        res.no_blocks = True
        return res
    groups = blocks_mod.chunk_blocks(picked, CHUNK_CHARS)
    res.chunks = len(groups)
    for idx, group in enumerate(groups):
        if idx:
            # 块间留间隔。实测：同一块单独请求 200，但连续发三块全 502；
            # 网关对连续请求的处理能力有限，间隔比退避重试更有效。
            time.sleep(CHUNK_GAP_SECONDS)
        chunk = blocks_mod.render_for_prompt(group, session, entity)
        r = extract_chunk(entity, chunk, cfg)
        # 失败不在块内死等：网关 502 是批量性的，在单块上反复退避会把
        # 整轮吞吐拖死（实测 12 分钟推进不了几场）。失败记下来，
        # 由 build 的多轮补跑统一重试——失败场次不命中缓存。
        res.rows.extend(r.rows)
        res.truncated_chunks += 1 if r.truncated else 0
        res.parse_errors += 1 if r.parse_error else 0
        if r.parse_error:
            res.error_samples.append(r.parse_error)
        res.llm_retries += r.retries
        if r.usage:
            for k, v in r.usage.items():
                if isinstance(v, (int, float)):
                    res.usage[k] = res.usage.get(k, 0) + v
    return res
