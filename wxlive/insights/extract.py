"""L1：把一场的「AI 整理要点」抽成若干条可核验断言。

一次调用只处理一个要点分块（<= CHUNK_CHARS），避免长上下文导致
后半段漏抽或截断。截断信号（finish_reason=length）会被带出来，
调用方必须据此判断「这场的断言可能不全」，而不是当作抽完了。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from .. import postprocess
from . import blocks as blocks_mod
from . import schema, store, verify
from .registry import DEFAULT_TOPICS, Entity

PROMPT_VERSION = "insights-v2"
FULL_PROMPT_VERSION = "insights-full-v1"
# 块大小与输出上限都压小。实测：单块 6000 字 + max_tokens 4000 时，
# 部分场次反复 502（网关上游超时），而同批其他场次正常——说明跟单请求
# 处理时长有关，不是内容问题。压小后单请求更短，失败率明显下降。
CHUNK_CHARS = 2500
MAX_ROWS_PER_CHUNK = 20
# 网关把 reasoning_tokens 计入 max_tokens。2026-12-11 同块（2438 字）流式实测：
#   8000  → 思考 15987 字、正文 0 字、无 finish（预算被思考吃光）
#   16000 → 思考 34574 字、正文 2462 字、finish=length（仍然截断）
#   24000 → 思考 22407 字、正文 9116 字、finish=stop、25 条断言、16825 tokens
# 所以 8000/16000 下「抽不到东西」不是网关不稳，是正文没预算。
# 同一块换 auto/gemini-4-hydrogen：23.1s、无思考、23 条、正文 8227 字。
FULL_MAX_TOKENS = 24000

# 块之间的间隔（秒）。见 extract_session 里的实测说明。
CHUNK_GAP_SECONDS = 2.0


@dataclass
class LlmConfig:
    endpoint: str
    api_key: str
    model: str
    effort: str = "low"
    timeout: int = 180
    fallback_models: list[str] = field(default_factory=list)
    auto_switch: bool = True

    def candidate_models(self, preferred: str = "") -> list[str]:
        """返回按优先级排列的候选模型列表（去重）。未启用自动切换时只返回主模型。"""
        raw: list[str] = []
        if preferred and preferred.strip():
            raw.append(preferred.strip())
        if self.model and self.model.strip():
            raw.append(self.model.strip())
        if self.auto_switch:
            for fb in self.fallback_models or []:
                s = str(fb).strip()
                if s:
                    raw.append(s)
        seen: set[str] = set()
        out: list[str] = []
        for m in raw:
            if m not in seen:
                seen.add(m)
                out.append(m)
        return out


@dataclass
class ChunkResult:
    rows: list[dict] = field(default_factory=list)
    truncated: bool = False
    retries: int = 0
    parse_error: str = ""
    usage: dict | None = None
    model_used: str = ""
    switched_from: list[str] = field(default_factory=list)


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


@dataclass
class FullSessionResult:
    rows: list[dict] = field(default_factory=list)
    chunks: int = 0
    cached_chunks: int = 0
    fetched_chunks: int = 0
    missing_chunks: int = 0
    truncated_chunks: int = 0
    parse_errors: int = 0
    llm_retries: int = 0
    quote_relocated: int = 0
    error_samples: list[str] = field(default_factory=list)
    usage: dict = field(default_factory=dict)
    models_used: list[str] = field(default_factory=list)
    switch_events: list[dict] = field(default_factory=list)
    cancelled: bool = False


_SWITCHABLE_TOKENS = (
    "502", "503", "504", "500", "429", "404", "403",
    "bad gateway", "service unavailable", "gateway timeout",
    "timeout", "timed out", "rate limit", "rate_limit", "quota",
    "too many requests", "connection", "remote end closed",
    "not found", "overloaded", "unavailable",
)
# 注意：`model_not_found` 不再走字符串包含判断。只有 HTTP 400 且响应体
# `error.code` 精确等于它时才切换，见 postprocess.is_model_not_found_error。
# 这样其他 400（参数错误/鉴权错误）不会误切，也不会把响应体或密钥带进日志。


def is_switchable_error(err: str) -> bool:
    """判断错误是否适合自动切换至备用模型（网关 5xx/429/超时/模型不可用）。"""
    low = (err or "").lower()
    if not low:
        return False
    return any(tok in low for tok in _SWITCHABLE_TOKENS)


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
6. 严禁抽取空洞目录/元叙述废话（如「本场直播回应了/涉及了/讨论了/主要围绕……问题」）；只抽具体的事实、规则、门槛、数字或实质评价。
7. 宁可少抽，不要编。抽不到就返回空数组。
8. `evidence_level` 区分：`官方口径` 仅限教育局/招考办官方文件、政策细则与公开录取分数线；单校校长/招办在直播间专访或宣讲中的口播必须标注为 `校方宣讲口播`。

## 输出格式

只输出 JSON 数组，不要任何解释文字、不要 markdown 代码块：

[
  {{"entity_raw": "原文里的写法", "claim": "一句可独立阅读的中文断言",
    "attr": "定位|班型|成绩|门槛|费用|住宿|招生动作|管理风格|风险",
    "numbers": ["721"], "period": "25年" 或 null,
    "evidence_level": "主播自述|家长转述|校方宣讲口播|官方口径|未标注",
    "confidence": "high|mid|low",
    "quote": "从原文逐字复制的连续片段"}}
]

最多 {max_rows} 条。

## 原文节选

{chunk}
"""


def build_full_prompt(
    chunk_text: str,
    session: str,
    *,
    school_hints: list[str] | None = None,
    topic_names: list[str] | None = None,
    max_rows: int = 25,
) -> str:
    """构造单遍全量抽取 prompt，同时抽取学校（school）与政策/专题（topic）断言。"""
    topics = list(topic_names) if topic_names else [t["key"] for t in DEFAULT_TOPICS]
    topics_str = "、".join(topics)
    school_attrs = "|".join(schema.SCHOOL_ATTRS)
    topic_attrs = "|".join(schema.TOPIC_ATTRS)
    hints_block = ""
    if school_hints:
        hints_str = "、".join(school_hints)
        hints_block = (
            "\n常见学校标准名参考（请尽量使用标准名，严禁把多校区混为一所，"
            f"例如天河华实≠黄埔华实、省实本部≠白省/荔省/天省）：{hints_str}\n"
        )
    return f"""你在做广州小升初直播要点的一体化全量信息抽取。
下面是从场次「{session}」的「AI 整理要点」中切出的一个语义分块，请在同一遍抽取中**全面提取**其中所有有实质信息量的事实（不遗漏学校与政策/专题两类内容）。

请覆盖两个维度（`kind`）：
1. `kind="school"`（学校事实）：`entity` 填学校名（尽量用规范简称），`attr` 只能取 `{school_attrs}` 之一。
2. `kind="topic"`（政策与专题事实）：`entity` 必须从以下规范专题名中选取：`{topics_str}`；`attr` 只能取 `{topic_attrs}` 之一。{hints_block}
## 抽取规则（逐条都是硬约束）

1. **`quote` 逐字原句**：必须是本分块原文中**逐字复制**的连续 10–80 字片段；不许改写、不许加省略号、不许拼接两处。对于 `kind="school"` 的条目，`quote` 中**必须包含学校名**。
2. **`numbers` 不许换算**：只放原文中**原样出现**的数字字符串，严禁换算（原文写 `443000` 就写 `"443000"`，不许写成 `"4.43万"`）。
3. **冲突说法分别成条**：同一件事说法不同、存在矛盾或不确定时，**分别成条**，不要合并或替它选边；原文自己说「好像/据说/不确定」的，`confidence` 给 `low`。
4. **子维度与章节锚点**：每条必须包含 `sub_topic`（2–8 字短标签，如 `学费`、`报名费`、`重点班`、`分班考`、`密考窗口`、`指标到校`）和 `section`（该条所属的 markdown 小节标题）。
5. **严禁空洞目录与元叙述**：不要抽取「本场直播回应了/涉及了/讨论了/主要围绕……问题」这类没有实质信息量的提纲句；只抽具体的事实、规则、门槛、数字或实质评价。
6. **`evidence_level` 区分**：`官方口径` 仅限教育局/招考办官方文件、政策细则与公开录取分数线；单校校长/招办在直播间专访或宣讲中的口播必须标注为 `校方宣讲口播`。
7. 宁可少抽，不要编。抽不到就返回空数组 `[]`。

## 输出格式

只输出 JSON 数组，不要任何解释文字、不要 markdown 代码块：

[
  {{
    "kind": "school|topic",
    "entity": "学校名或规范专题名",
    "entity_raw": "原文里的写法",
    "attr": "对应 kind 的允许属性之一",
    "sub_topic": "2-8字子维度标签",
    "section": "所属小节标题",
    "claim": "一句可独立阅读的中文断言",
    "numbers": ["721"],
    "period": "25年" 或 null,
    "evidence_level": "主播自述|家长转述|校方宣讲口播|官方口径|未标注",
    "confidence": "high|mid|low",
    "quote": "从本分块原文逐字复制的连续10-80字片段"
  }}
]

最多 {max_rows} 条。

## 本分块原文

{chunk_text}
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


def _copy_rows(rows: list) -> list[dict]:
    """浅拷贝行列表及每行的 anchor 字典，避免重锚定或加锚污染原始缓存行。"""
    copied: list[dict] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        row = dict(r)
        if isinstance(row.get("anchor"), dict):
            row["anchor"] = dict(row["anchor"])
        copied.append(row)
    return copied


def relocate_row_quotes(rows: list[dict], chunk_text: str) -> int:
    """把模型改写过的 quote 重新锚定到本块原文，返回改锚条数。

    2026-12-11 审计：365/3641 条断言的 quote 在要点和逐字稿里都找不到，
    全是模型把原文改写成了自己的话，整条被丢弃。离线实测：在本块原文里
    找「同时含该行全部数字与实体名」的句子，可救回 217/365（59%），
    零 token 成本。无法唯一确定时保持原样，交给校验器丢。
    """
    fixed = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        raw_anchor = row.get("anchor")
        quote = str(
            (raw_anchor.get("quote") if isinstance(raw_anchor, dict) else "")
            or row.get("quote")
            or ""
        )
        if quote and verify.locate(quote, chunk_text) is not None:
            continue
        newq = verify.relocate_quote(row, chunk_text)
        if not newq:
            continue
        anchor_ = dict(raw_anchor) if isinstance(raw_anchor, dict) else {}
        anchor_["quote"] = newq
        row["anchor"] = anchor_
        row["quote_relocated"] = True
        fixed += 1
    return fixed


def extract_chunk_raw(
    prompt: str,
    cfg: LlmConfig,
    *,
    label: str = "insights:full",
    max_tokens: int = FULL_MAX_TOKENS,
    preferred_model: str = "",
    cancel_event=None,
) -> ChunkResult:
    """按原始 prompt 调用 LLM 抽取单块并解析 JSON 数组，支持异常时按备用链自动切换模型。"""
    messages = [{"role": "user", "content": prompt}]
    candidates = cfg.candidate_models(preferred=preferred_model) or [cfg.model]
    switched_from: list[str] = []
    last_out = ChunkResult()

    for idx, model_name in enumerate(candidates):
        if cancel_event is not None and cancel_event.is_set():
            break
        out = ChunkResult(model_used=model_name, switched_from=list(switched_from))
        has_next = idx + 1 < len(candidates)
        # 有备用模型时零重试直接秒切；最后一个候选才完整退避。
        delays: tuple[float, ...] = () if has_next else (3.0, 8.0)
        # 流式下 timeout 是「多久没收到任何字节」的判死线，不再是整段生成的预算。
        # 实测思考 15987 字仍持续有包、最大间隔 0.4s，所以 60s 足够判死，
        # 也不会像非流式那样把「慢但正常」的块误判成超时（那是 9 分钟/块的来源）。
        call_timeout = min(cfg.timeout, postprocess.STREAM_STALL_SECONDS)
        try:
            text, meta, retries = postprocess._complete_multi_with_retry(
                messages,
                model=model_name,
                endpoint=cfg.endpoint,
                api_key=cfg.api_key,
                max_tokens=max_tokens,
                timeout=call_timeout,
                reasoning_effort=cfg.effort,
                max_continuations=1,
                retry_delays=delays,
                label=f"{label}[{model_name}]",
                stream=True,
            )
        except Exception as exc:  # noqa: BLE001 - 网络/限流失败要带出去，不能吞
            # 主模型 HTTP 400 + 结构化 error.code=model_not_found 才切换；
            # 其余 400 不误切。错误文本只保留状态码，不回显响应体/密钥。
            model_not_found = postprocess.is_model_not_found_error(exc)
            err_msg = (f"llm_error:{type(exc).__name__}:"
                       f"{postprocess.safe_error_message(exc)}")
            out.parse_error = err_msg
            last_out = out
            if has_next and (model_not_found or is_switchable_error(err_msg)):
                switched_from.append(f"{model_name}({err_msg[:60]})")
                continue
            return out

        out.retries = retries
        out.truncated = bool(meta.get("truncated"))
        out.usage = meta.get("usage")
        if meta.get("empty"):
            # 正文为空：思考把预算吃光（实测 8000 预算 → 思考 15987 字、正文 0 字）。
            # 这不是「抽取到 0 条」，必须显式报错，否则会静默变成空结果。
            out.parse_error = (
                f"llm_empty_content(reasoning_chars={meta.get('reasoning_chars', 0)},"
                f"finish={meta.get('finish_reason')})")
            last_out = out
            if has_next:
                switched_from.append(f"{model_name}({out.parse_error[:60]})")
                continue
            return out
        out.rows, out.parse_error = _parse_array(text)
        if not out.parse_error:
            return out
        last_out = out
        if has_next and is_switchable_error(out.parse_error):
            switched_from.append(f"{model_name}({out.parse_error[:60]})")
            continue
        return out

    return last_out


def extract_chunk(entity: Entity, chunk: str, cfg: LlmConfig) -> ChunkResult:
    prompt = build_prompt(entity, chunk)
    return extract_chunk_raw(
        prompt,
        cfg,
        label=f"insights:{entity.key}",
        max_tokens=2000,
    )


def _merge_usage(dst: dict, src: dict | None) -> None:
    if not src:
        return
    for k, v in src.items():
        if isinstance(v, (int, float)):
            dst[k] = dst.get(k, 0) + v


def _attach_anchor(row: dict, session_meta: dict[str, str],
                   chunk_idx: int | None = None) -> dict:
    """盖场次戳；`chunk_idx` 一并落盘，便于按块审计「哪一块抽得少」。

    2026-12-11 审计发现：最终 `all_assertions.jsonl` 里 3161 条断言的 anchor
    全都没有 chunk 字段，只能按场次统计，无法定位是哪个分块产出偏低。
    """
    out = dict(row)
    anchor = dict(out.get("anchor") or {})
    anchor["session"] = session_meta["session"]
    if chunk_idx is not None:
        anchor["chunk"] = chunk_idx
    if not anchor.get("date"):
        anchor["date"] = session_meta.get("date", "")
    if not anchor.get("channel"):
        anchor["channel"] = session_meta.get("channel", "")
    sec = str(out.get("section") or anchor.get("section") or "").strip()
    if sec:
        anchor["section"] = sec
    out["anchor"] = anchor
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
        _merge_usage(res.usage, r.usage)
    return res


def extract_session_full(
    sd: store.SessionDigest,
    cfg: LlmConfig,
    *,
    data_dir: Path | None = None,
    force: bool = False,
    no_fetch: bool = False,
    school_hints: list[str] | None = None,
    topic_names: list[str] | None = None,
    gap_seconds: float = CHUNK_GAP_SECONDS,
    cancel_event=None,
    on_chunk=None,
    active_model_holder: list[str] | None = None,
) -> FullSessionResult:
    """单遍全量抽取一场要点，支持 chunk 级持久化缓存、模型自动切换、进度回调与安全取消。"""
    chunks = blocks_mod.chunk_digest_for_full(sd.digest, CHUNK_CHARS)
    res = FullSessionResult(chunks=len(chunks))
    if not chunks:
        return res

    session_meta = schema.parse_session_meta(sd.session)
    did_network_call = False
    allowed = cfg.candidate_models() if (cfg.model or cfg.fallback_models) else None

    for chunk in chunks:
        if cancel_event is not None and cancel_event.is_set():
            res.cancelled = True
            break

        chunk_idx = chunk["chunk_idx"]
        chunk_sha = chunk["chunk_sha"]
        chunk_text_str = chunk["text"]

        if data_dir is not None and not force:
            # no_fetch（秒级重算）**不按模型名卡缓存**：它的语义是「用已落盘的分块
            # 重新校验并重渲染」，不该因为模型名变了就当成没抽过。
            # 实测 2026-12-11：库里 211 个块分属 5 个模型名（auto/gemini-4-hydrogen、
            # asari/deepseek-v4.1-flash-1017、google/gemini-4-hydrogen …），
            # 按名匹配时整库都命中不了，49 场里有 40 多场被标成
            # recompute_incomplete + preserved_previous（98 条噪音），
            # 而实际数据一直都在。
            cached = store.read_chunk_cache(
                data_dir,
                sd.session,
                chunk_sha,
                model="" if no_fetch else cfg.model,
                prompt_version=FULL_PROMPT_VERSION,
                allowed_models=None if no_fetch else allowed,
            )
            if cached is not None:
                res.cached_chunks += 1
                cm = str(cached.get("model") or "")
                if cm and cm not in res.models_used:
                    res.models_used.append(cm)
                cached_rows = _copy_rows(cached.get("rows") or [])
                # 缓存里的行也可能是改写过的 quote：本块原文就在手上，同样重锚定，
                # 这样秒级重算也能吃到修好（无需再调 LLM）。
                relocated = relocate_row_quotes(cached_rows, chunk_text_str)
                if relocated:
                    res.quote_relocated += relocated
                for row in cached_rows:
                    res.rows.append(
                        _attach_anchor(row, session_meta, chunk_idx))
                if on_chunk is not None:
                    on_chunk({
                        "session": sd.session,
                        "chunk_idx": chunk_idx,
                        "chunks": len(chunks),
                        "status": "cached",
                        "model": cm or cfg.model,
                        "rows": len(cached.get("rows") or []),
                    })
                continue

        if no_fetch:
            res.missing_chunks += 1
            if on_chunk is not None:
                on_chunk({
                    "session": sd.session,
                    "chunk_idx": chunk_idx,
                    "chunks": len(chunks),
                    "status": "missing",
                    "model": cfg.model,
                    "rows": 0,
                })
            continue

        if did_network_call and gap_seconds > 0:
            time.sleep(gap_seconds)
        did_network_call = True

        preferred = (
            active_model_holder[0]
            if (active_model_holder and active_model_holder[0])
            else cfg.model
        )
        prompt = build_full_prompt(
            chunk_text_str,
            sd.session,
            school_hints=school_hints,
            topic_names=topic_names,
        )
        r = extract_chunk_raw(
            prompt,
            cfg,
            label=f"insights:full:{sd.session}:{chunk_idx}",
            max_tokens=FULL_MAX_TOKENS,
            preferred_model=preferred,
            cancel_event=cancel_event,
        )
        used_model = r.model_used or preferred or cfg.model
        if used_model and used_model not in res.models_used:
            res.models_used.append(used_model)
        if r.switched_from:
            ev = {
                "session": sd.session,
                "chunk_idx": chunk_idx,
                "from": list(r.switched_from),
                "to": used_model,
                "ok": not bool(r.parse_error),
            }
            res.switch_events.append(ev)
            if not r.parse_error and active_model_holder is not None:
                if active_model_holder:
                    active_model_holder[0] = used_model
                else:
                    active_model_holder.append(used_model)

        res.fetched_chunks += 1
        res.truncated_chunks += 1 if r.truncated else 0
        res.parse_errors += 1 if r.parse_error else 0
        if r.parse_error:
            res.error_samples.append(r.parse_error)
        res.llm_retries += r.retries
        _merge_usage(res.usage, r.usage)

        if data_dir is not None:
            store.write_chunk_cache(
                data_dir,
                sd.session,
                chunk_sha,
                {
                    "session": sd.session,
                    "chunk_idx": chunk_idx,
                    "chunk_sha": chunk_sha,
                    "headings": chunk.get("headings") or [],
                    "model": used_model,
                    "prompt_version": FULL_PROMPT_VERSION,
                    "truncated": r.truncated,
                    "parse_error": r.parse_error,
                    "retries": r.retries,
                    "usage": r.usage,
                    "rows": r.rows,
                },
            )

        # 落盘原始抽取结果后再复制并重锚定，确保 chunks/*.json 保留模型原始输出
        out_rows = _copy_rows(r.rows)
        relocated = relocate_row_quotes(out_rows, chunk_text_str)
        if relocated:
            res.quote_relocated += relocated

        for row in out_rows:
            res.rows.append(_attach_anchor(row, session_meta, chunk_idx))

        if on_chunk is not None:
            on_chunk({
                "session": sd.session,
                "chunk_idx": chunk_idx,
                "chunks": len(chunks),
                "status": "error" if r.parse_error else "fetched",
                "model": used_model,
                "switched_from": list(r.switched_from),
                "error": r.parse_error,
                "rows": len(r.rows),
            })

    return res
