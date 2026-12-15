"""转写后处理：用 LLM 做纠错、暗语展开、要点整理。

为什么需要单独一步：
  ASR 只负责"听清"，不负责"读懂"。实测即使 Gemini 也会把「白省」写成「白水」、
  把「16南」写成「16难」。用文本 LLM 拿着领域词表再校对一遍，能明显改善。

三个可独立开关的动作：
  1. fix    —— 同音字/专有名词纠错（最轻量，强烈建议开）
  2. codes  —— 暗语展开成正式校名，便于检索
  3. digest —— 生成结构化要点（话题、学校评价、关键结论）

设计原则：
  - 分批处理，单批不超过 N 行，避免超长上下文导致质量下降
  - 任何一步失败都保留原文，不能让后处理把数据搞丢
"""

from __future__ import annotations

import concurrent.futures
import json
import re
import time
import urllib.error
import urllib.request
from typing import Callable

from .config import DEFAULT_REASONING_EFFORT, DEFAULT_TEXT_MODEL, validate_reasoning_effort

DEFAULT_ENDPOINT = "http://127.0.0.1:3425/v1/chat/completions"
# 单一真相在 config.py（TextConfig 的默认值也取同一个常量）。
DEFAULT_MODEL = DEFAULT_TEXT_MODEL
DEFAULT_FIX_WORKERS = 12

# 纠错批次的初始 token 预算与上限。
# 网关把 reasoning_tokens 计入 max_tokens，high/max 档下 8000 很容易被
# 思考吃掉导致 finish_reason="length"；实测重试同样预算仍会截断，
# 所以在重试时逐次放大预算，直到上限。
FIX_MAX_TOKENS = 8000
FIX_MAX_TOKENS_CAP = 32000

# 模型偶尔无视“不要序号”的指令，返回 `1. xxx` / `2、xxx` / `3) xxx`。
# 行数校验能过，但序号会进正文，必须剥离。
# `(?!\d)` 防止误伤小数开头的内容（如“1.5万人报名”不能被改成“5万人报名”）。
_NUMBER_PREFIX = re.compile(r"^\s*\d+\s*[.、)．](?!\d)\s*")


def _strip_number_prefix(line: str) -> str:
    return _NUMBER_PREFIX.sub("", line, count=1).strip()

# 纠错分批的失败重试间隔（秒）。网关会瞬时抖动：实测串行复跑里出现
# 23/40 行、1/40 行、HTTP 502/403，单独重试全部成功且行数正确。
# 默认重试 2 次（共 3 次尝试），总等待 5s，避免把整场耗时拖长。
FIX_RETRY_DELAYS = (1.0, 4.0)

# 要点终稿的 token 预算与续写上限。网关把 reasoning_tokens 计入 max_tokens，
# 实测 8000 会在 3000 字左右触顶返回 finish_reason="length"。
DIGEST_MAX_TOKENS = 16000
DIGEST_MAX_CONTINUATIONS = 3
# 要点分段摘要与终稿的瞬时超时/网关抖动退避间隔（共 3 次尝试）。
DIGEST_RETRY_DELAYS = (2.0, 6.0)


CONTINUE_PROMPT = (
    "上一条回复因长度上限被截断。请从中断处紧接着继续写，"
    "不要重复已输出的内容，不要加任何说明或新标题。"
)


def _call(model: str, prompt: str, endpoint: str, api_key: str,
          max_tokens: int = 8000, timeout: int = 240,
          reasoning_effort: str | None = DEFAULT_REASONING_EFFORT,
          messages: list[dict] | None = None,
          out_meta: dict | None = None,
          stream: bool = False) -> str:
    """单次网关调用，默认返回 content 文本（保持旧签名兼容）。

    messages 非 None 时代替 prompt 作为对话历史（多轮续写用）；
    out_meta 非 None 时写入 finish_reason 与 usage。

    `stream=True` 时转给 `_call_stream`（SSE + STALL 判据）。保留 `_call`
    这个入口，是为了让纠错/标题两条调用链与既有测试共用一个可注入的
    桩点：测试只要桩 `_call`，不必区分底层是不是流式。

    实测该网关（workbuddy/deepseek-v4.1-flash）把 reasoning_tokens 计入
    completion_tokens/max_tokens，触顶时返回 finish_reason="length"、
    content 被硬截断。调用方必须检查 finish_reason，不能只看有无内容。
    """
    if stream:
        convo = messages if messages is not None else [{"role": "user", "content": prompt}]
        # 流式下 timeout 是「多久没读到任何字节」，不是整段生成时限。
        return _call_stream(model, convo, endpoint, api_key,
                            max_tokens=max_tokens, timeout=timeout,
                            reasoning_effort=reasoning_effort, out_meta=out_meta)
    payload = {
        "model": model,
        "messages": messages if messages is not None else [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
    }
    # 思考档位只在 VALID_REASONING_EFFORTS 里选。实测 group/deepseek 传 medium
    # 虽返回 200 但行为不稳（reasoning_tokens 2751/5559，同一批 33.7s/63.6s），
    # max 直接 403；质量对比 40 行样本 low 改对 2 行、high 1 行，故取 low。
    if reasoning_effort:
        payload["reasoning_effort"] = reasoning_effort

    req = urllib.request.Request(
        endpoint, data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
        d = json.loads(r.read().decode())
    choice = d["choices"][0]
    if out_meta is not None:
        out_meta["finish_reason"] = choice.get("finish_reason")
        out_meta["usage"] = d.get("usage")
    return (choice["message"].get("content") or "").strip()


# 流式读取的两个上限（秒）。2026-12-11 实测 group/deepseek 单块思考就要
# 8k~14k token：非流式请求必须等整段生成完才返回，于是 180s 读超时必然触发，
# 重试三次就是 9 分钟，日志里清一色 `TimeoutError: The read operation timed out`。
# 改成 SSE 后首包 0.9s、最大间隔 0.4s，思考多久都不会假死。
# STALL 判据：多久没收到任何字节就算连接已死（而不是模型在想）。
STREAM_STALL_SECONDS = 60
STREAM_TOTAL_SECONDS = 900


def _call_stream(model: str, messages: list[dict], endpoint: str, api_key: str,
                 max_tokens: int, timeout: int,
                 reasoning_effort: str | None,
                 out_meta: dict | None = None) -> str:
    """流式调用网关，只累积 `delta.content`，思考（`delta.reasoning`）丢弃。

    为什么必须流式（2026-12-11 实测，同一块 2438 字）：
      - 非流式：成功块 138~195s，失败块固定 180s 读超时 × 3 次 = 9 分钟；
      - 流式：首包 0.9s、最大间隔 0.4s，思考 15987 字也照常返回，不会被判超时。

    网关若不支持流式（Content-Type 不是 event-stream），自动退回整段读取，
    行为与非流式一致，不会因为开流式而失败。
    """
    payload = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "stream": True,
    }
    if reasoning_effort:
        payload["reasoning_effort"] = reasoning_effort
    req = urllib.request.Request(
        endpoint, data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"})

    started = time.monotonic()
    parts: list[str] = []
    reasoning_chars = 0
    finish_reason = None
    usage = None
    streamed = False
    timed_out = False

    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
        ctype = (r.headers.get("Content-Type") or "").lower()
        if "event-stream" not in ctype:
            # 网关忽略了 stream 参数：按整段 JSON 解析（同非流式）。
            d = json.loads(r.read().decode())
            choice = d["choices"][0]
            if out_meta is not None:
                out_meta["finish_reason"] = choice.get("finish_reason")
                out_meta["usage"] = d.get("usage")
                out_meta["streamed"] = False
                out_meta["reasoning_chars"] = 0
                out_meta["timed_out"] = False
            return (choice["message"].get("content") or "").strip()

        streamed = True
        for raw in r:
            if time.monotonic() - started > STREAM_TOTAL_SECONDS:
                finish_reason = finish_reason or "timeout_budget"
                timed_out = True
                break
            if not raw.startswith(b"data:"):
                continue
            body = raw[5:].strip()
            if body == b"[DONE]":
                break
            try:
                j = json.loads(body)
            except json.JSONDecodeError:
                continue
            if j.get("usage"):
                usage = j["usage"]
            choice = (j.get("choices") or [{}])[0]
            delta = choice.get("delta") or {}
            piece = delta.get("content")
            if piece:
                parts.append(piece)
            think = delta.get("reasoning") or delta.get("reasoning_content")
            if think:
                reasoning_chars += len(think)
            if choice.get("finish_reason"):
                finish_reason = choice["finish_reason"]

    if out_meta is not None:
        out_meta["finish_reason"] = finish_reason
        out_meta["usage"] = usage
        out_meta["streamed"] = streamed
        out_meta["reasoning_chars"] = reasoning_chars
        out_meta["timed_out"] = timed_out
    return "".join(parts).strip()


def _merge_continuation(prev: str, piece: str) -> str:
    """拼接续写片段，去掉与上一段结尾重复的前缀（模型偶尔会回吐几字）。"""
    if not prev or not piece:
        return prev + piece
    for k in range(min(len(prev), len(piece), 500), 0, -1):
        if prev.endswith(piece[:k]):
            return prev + piece[k:]
    return prev + piece


def _complete_multi(messages: list[dict], *, model: str, endpoint: str,
                    api_key: str, max_tokens: int, timeout: int,
                    reasoning_effort: str,
                    max_continuations: int = 3,
                    stream: bool = False) -> tuple[str, dict]:
    """调用网关；finish_reason==\"length\" 时自动多轮续写并拼接。

    `stream=True` 时走 SSE（`_call_stream`），否则维持整段读取。
    返回 (text, meta)。meta 字段：finish_reason（最后一轮）、
    continuations（续写次数）、truncated（续写用尽后仍被截断）、usage、
    streamed、reasoning_chars、empty（正文为空——思考吃光预算的典型表现）。
    """
    convo = list(messages)
    text = ""
    cont = 0
    meta: dict = {"finish_reason": None, "continuations": 0,
                  "truncated": False, "usage": None, "empty": False}
    while True:
        call_meta: dict = {}
        if stream:
            piece = _call_stream(model, convo, endpoint, api_key,
                                 max_tokens=max_tokens, timeout=timeout,
                                 reasoning_effort=reasoning_effort,
                                 out_meta=call_meta)
        else:
            piece = _call(model, convo[0]["content"], endpoint, api_key,
                          max_tokens=max_tokens, timeout=timeout,
                          reasoning_effort=reasoning_effort,
                          messages=convo, out_meta=call_meta)
        text = _merge_continuation(text, piece)
        meta["finish_reason"] = call_meta.get("finish_reason")
        meta["streamed"] = call_meta.get("streamed", False)
        meta["reasoning_chars"] = (
            meta.get("reasoning_chars", 0) + call_meta.get("reasoning_chars", 0)
        )
        if call_meta.get("timed_out"):
            meta["timed_out"] = True
        if call_meta.get("usage") is not None:
            meta["usage"] = call_meta["usage"]
        if meta["finish_reason"] == "timeout_budget" or call_meta.get("timed_out"):
            meta["truncated"] = True
            break
        if meta["finish_reason"] != "length":
            break
        if not piece.strip():
            meta["truncated"] = True
            break
        if cont >= max_continuations:
            meta["truncated"] = True
            break
        cont += 1
        meta["continuations"] = cont
        convo = convo + [
            {"role": "assistant", "content": text},
            {"role": "user", "content": CONTINUE_PROMPT},
        ]
    meta["empty"] = not text.strip()
    return text, meta


def _is_rate_limited(exc: BaseException) -> bool:
    """判断异常是不是限流（429 / quota exhausted）。

    ## 为什么必须单独识别

    2026-12-01 实测任务 `20261201_210433_aadcef`（98 分钟 / 1292 句）：
    `meta.text.fix` 显示 `batches=33, retry_count=66, failed_batches=[1..33],
    changed=0, elapsed_seconds=34.9`。

    **34.9 秒内打了 66 次重试** —— 12 并发 × 每批 2 次重试，
    而 `FIX_RETRY_DELAYS=(1.0, 4.0)` 完全不区分错误类型。
    限流窗口内密集重试只会把配额撞得更死：33 批全挂，
    1292 句一句都没纠，而 `quality.ok` 照样 True（续 §1.8 的老问题）。

    限流和「网络抖一下」是两种完全不同的错误，退避策略必须不同。

    判据用**异常文本**而不是只看 `exc.code`：`urllib.error.HTTPError` 有 code，
    但网关也可能把 429 包在普通 Exception 里抛出来（实测两种都出现过）。
    """
    text = str(exc).lower()
    if "429" in text or "too many requests" in text:
        return True
    if "quota" in text or "rate limit" in text or "rate_limit" in text:
        return True
    return getattr(exc, "code", None) == 429


# 错误响应体只读到这个长度为止：足够装下网关的 JSON 错误对象，
# 又不会把异常响应整段读进内存。
_ERROR_BODY_LIMIT = 8192
# 结构化 error.code 的受控字符集。只用于内部判定，不写回日志，
# 防止网关把密钥或正文塞进 code 字段后被意外回显。
_SAFE_ERROR_CODE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
_MODEL_NOT_FOUND_CODE = "model_not_found"


def _http_error_code(exc: BaseException) -> str:
    """安全提取 HTTP 错误响应体里的结构化 ``error.code``。

    只接受 ``{"error": {"code": "<受控字符集>"}}`` 这一种形状，返回 code
    字符串或空串；响应体原文、请求头、API key 一律不外泄。结果缓存在异常
    对象上，重复判定不会二次读取响应体。
    """
    if not isinstance(exc, urllib.error.HTTPError):
        return ""
    cached = getattr(exc, "_wxlive_error_code", None)
    if cached is not None:
        return cached
    code = ""
    try:
        body = exc.read(_ERROR_BODY_LIMIT)
        if isinstance(body, bytes):
            body = body.decode("utf-8", "replace")
        data = json.loads(body)
        err = data.get("error") if isinstance(data, dict) else None
        raw = err.get("code") if isinstance(err, dict) else None
        if isinstance(raw, str) and _SAFE_ERROR_CODE.fullmatch(raw):
            code = raw
    except Exception:  # noqa: BLE001 - 响应体已读/非 JSON/损坏都表示“无结构化码”
        code = ""
    try:
        setattr(exc, "_wxlive_error_code", code)
    except Exception:  # noqa: BLE001
        pass
    return code


def is_model_not_found_error(exc: BaseException) -> bool:
    """主模型 HTTP 400 且响应体 ``error.code`` 精确等于 ``model_not_found``。

    只认结构化字段，不做字符串包含判断：其他 400（参数错误、鉴权错误等）
    不能误切备用模型。判定过程不读取/回显响应体正文与密钥。
    """
    return (getattr(exc, "code", None) == 400
            and _http_error_code(exc) == _MODEL_NOT_FOUND_CODE)


def safe_error_message(exc: BaseException, limit: int = 120) -> str:
    """生成可安全写入产物/日志的错误描述。

    ``urllib.error.HTTPError`` 的 ``str()`` 只含状态码与 reason，但网关/上游
    可能把响应体或请求细节塞进 reason，因此这里只保留状态码。其他异常保持
    原有截断行为，避免改变既有网关/网络错误的诊断信息。
    """
    if isinstance(exc, urllib.error.HTTPError):
        code = getattr(exc, "code", None)
        return f"HTTP {code}" if code is not None else "HTTP error"
    return str(exc)[:limit]


def fix_errors(lines: list[str], model: str = DEFAULT_MODEL,
               endpoint: str = DEFAULT_ENDPOINT, api_key: str = "magpie-alma",
               vocabulary: str = "", batch_size: int = 40,
               progress: Callable[[int, int], None] | None = None,
               workers: int = DEFAULT_FIX_WORKERS,
               retry_delays: tuple[float, ...] | None = None,
               reasoning_effort: str = DEFAULT_REASONING_EFFORT,
               out_stats: dict | None = None) -> list[str]:
    """按领域词表纠正同音字。重试用尽的分批保留原文。

    workers > 1 时用线程池并发请求网关；结果按批下标拼回，顺序与输入一致。
    实测同一份 12 批：并发 3 路 83.7s，并发 12 路 35.4s，网关可横向扩展；
    27 批全量串行约 10 分钟，6 路并发约 102 秒。

    retry_delays 是失败重试的等待序列（默认 1s/4s，共 3 次尝试）。
    HTTP 错误与行数不匹配都会重试；做成可注入是为了测试不必真 sleep。

    out_stats 可选传入一个 dict：会把本次调用的参数与实际统计写进去
    （batches / retry_count / failed_batches / workers / model /
    reasoning_effort / elapsed_seconds），供产物 meta 追溯。
    返回值仍为 list[str]，保持对既有调用方兼容。
    """
    started = time.monotonic()
    reasoning_effort = validate_reasoning_effort(reasoning_effort)
    stats: dict = {
        "model": model,
        "reasoning_effort": reasoning_effort,
        "workers": workers,
        "batches": 0,
        "retry_count": 0,
        "failed_batches": [],
        "elapsed_seconds": 0.0,
    }

    if not lines:
        if out_stats is not None:
            out_stats.update(stats)
        return lines

    delays = tuple(retry_delays) if retry_delays is not None else FIX_RETRY_DELAYS
    total_batches = (len(lines) + batch_size - 1) // batch_size
    batches = [lines[i : i + batch_size] for i in range(0, len(lines), batch_size)]
    stats["batches"] = total_batches

    def process(bi: int, batch: list[str]) -> tuple[list[str], int, str]:
        numbered = "\n".join(f"{i+1}. {t}" for i, t in enumerate(batch))
        prompt = (
            "你是中文 ASR 后处理专家。下面是一段升学规划直播的语音识别结果，存在同音字错误。\n"
            f"{('【领域词表】' + chr(10) + vocabulary + chr(10)) if vocabulary else ''}"
            "要求：\n"
            "- 逐行修正同音字错误，行数必须与输入完全一致\n"
            "- 严禁增加、删除、合并任何一行\n"
            "- 只改明显听错的地方，不确定就保持原样\n"
            "- 输出格式：每行只输出修正后的文本，不要序号、不要解释\n\n"
            f"待修正：\n{numbered}"
        )
        last_err = ""
        retries = 0
        max_tokens = FIX_MAX_TOKENS
        # 429 的退避单独算：见 `_is_rate_limited` 的说明。
        rate_limit_hits = 0
        for attempt in range(len(delays) + 1):
            if attempt:
                retries += 1
                delay = delays[attempt - 1]
                if delay:
                    time.sleep(delay)
            try:
                call_meta: dict = {}
                # 与 build_digest 一致走 SSE：思考变长时非流式必须等整段
                # 生成完，240s 读超时会被判死（2026-12-15 实测 702.8s）。
                res = _call(model, prompt, endpoint, api_key,
                            max_tokens=max_tokens,
                            timeout=STREAM_STALL_SECONDS,
                            reasoning_effort=reasoning_effort,
                            out_meta=call_meta,
                            stream=True)
                if call_meta.get("timed_out"):
                    last_err = "流式读取超时（长时间无数据）"
                    continue
                # 输出被 max_tokens 截断：这批结果不完整，不可信任。
                # 截断常见于 reasoning_tokens 吃满预算，重试时放大预算，
                # 而不是用同样预算再问一遍（那样大概率再次截断）。
                if call_meta.get("finish_reason") == "length":
                    if max_tokens < FIX_MAX_TOKENS_CAP:
                        max_tokens = min(FIX_MAX_TOKENS_CAP, max_tokens * 2)
                        last_err = (f"输出被截断（finish_reason=length，"
                                    f"下一轮预算 {max_tokens}）")
                    else:
                        last_err = "输出被截断（finish_reason=length，已达预算上限）"
                    continue
                fixed = [
                    _strip_number_prefix(x)
                    for x in res.split("\n")
                    if x.strip()
                ]
                fixed = [x for x in fixed if x]
                # 行数不一致时不要用这批结果，避免错位
                if len(fixed) == len(batch):
                    if attempt:
                        print(f"[post] 纠错批次 {bi+1} 重试第 {attempt} 次恢复")
                    return fixed, retries, ""
                last_err = f"行数不匹配（{len(fixed)}≠{len(batch)}）"
            except Exception as e:  # noqa: BLE001
                last_err = str(e)[:120]
                # ---- 限流要退避，不能按固定 1s/4s 猛冲 ----
                #
                # 2026-12-01 实测（任务 `20261201_210433_aadcef`，1292 句）：
                # 12 并发 × 2 次重试，在 **34.9 秒**内打完 66 次重试，
                # 33 个批次全部 429 → `changed=0`，1292 句一句没纠。
                # 限流窗口内密集重试只会把配额撞得更死。
                if _is_rate_limited(e):
                    rate_limit_hits += 1
                    # 指数退避：2s → 4s → 8s（上限 30s）
                    backoff = min(30.0, 2.0 * (2 ** (rate_limit_hits - 1)))
                    time.sleep(backoff)

        print(f"[post] 纠错批次 {bi+1} 重试 {len(delays)} 次后仍失败"
              f"（{last_err}），保留原文")
        return batch, retries, last_err or "未知失败"

    if workers <= 1:
        out: list[str] = []
        for bi, batch in enumerate(batches):
            fixed, retries, err = process(bi, batch)
            out.extend(fixed)
            stats["retry_count"] += retries
            if err:
                stats["failed_batches"].append(bi + 1)
            if progress:
                progress(bi + 1, total_batches)
        stats["elapsed_seconds"] = round(time.monotonic() - started, 2)
        if out_stats is not None:
            out_stats.update(stats)
        return out

    results: list[list[str] | None] = [None] * total_batches
    done = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(process, bi, b): bi
                   for bi, b in enumerate(batches)}
        for fut in concurrent.futures.as_completed(futures):
            bi = futures[fut]
            try:
                fixed, retries, err = fut.result()
                results[bi] = fixed
                stats["retry_count"] += retries
                if err:
                    stats["failed_batches"].append(bi + 1)
            except Exception as e:  # noqa: BLE001
                # process 内部已兜底，这里只防意外；该批仍保留原文
                print(f"[post] 纠错批次 {bi+1} 异常，保留原文: {str(e)[:120]}")
                results[bi] = batches[bi]
                stats["failed_batches"].append(bi + 1)
            done += 1
            # 并发时按完成数递增，不保证批次顺序
            if progress:
                progress(done, total_batches)

    final: list[str] = []
    for bi, batch in enumerate(results):
        if batch is None:  # 理论上不会发生；兜底保留原文，绝不让行数变少
            print(f"[post] 纠错批次 {bi+1} 无结果，保留原文")
            batch = batches[bi]
            stats["failed_batches"].append(bi + 1)
        final.extend(batch)
    stats["failed_batches"] = sorted(set(stats["failed_batches"]))
    stats["elapsed_seconds"] = round(time.monotonic() - started, 2)
    if out_stats is not None:
        out_stats.update(stats)
    return final


def refix_failed_batches(
    lines: list[str],
    failed_batches: list[int],
    *,
    model: str = DEFAULT_MODEL,
    endpoint: str = DEFAULT_ENDPOINT,
    api_key: str = "magpie-alma",
    vocabulary: str = "",
    batch_size: int = 40,
    workers: int = DEFAULT_FIX_WORKERS,
    retry_delays: tuple[float, ...] | None = None,
    reasoning_effort: str = DEFAULT_REASONING_EFFORT,
    out_stats: dict | None = None,
) -> list[str]:
    """只重跑失败纠错批，其余句子原样返回（2026-12-15）。

    复盘里的真实缺口：12-09 晚 1/28、12-04 晚 1/16、12-02 1/29 各有一批
    重试用尽后保留 ASR 原文；现有唯一补救是整场「重跑 AI 整理」（13–24
    分钟，还会重算摘要）。本函数只把失败批的句子重新拼起来送纠错，
    未失败的行不动，也不触发摘要。

    `failed_batches` 与 `fix_errors` 的 `meta.text.fix.failed_batches`
    同口径（1-based）。返回完整行列表，行数与输入一致。
    """
    total = (len(lines) + batch_size - 1) // batch_size
    wanted = sorted({int(b) for b in (failed_batches or []) if 1 <= int(b) <= total})
    if not wanted:
        if out_stats is not None:
            out_stats.update({"batches": 0, "refixed_batches": [],
                              "failed_batches": [], "elapsed_seconds": 0.0})
        return list(lines)

    selected: list[str] = []
    for b in wanted:
        start = (b - 1) * batch_size
        selected.extend(lines[start:start + batch_size])

    sub_stats: dict = {}
    fixed = fix_errors(
        selected,
        model=model,
        endpoint=endpoint,
        api_key=api_key,
        vocabulary=vocabulary,
        batch_size=batch_size,
        workers=workers,
        retry_delays=retry_delays,
        reasoning_effort=reasoning_effort,
        out_stats=sub_stats,
    )

    out = list(lines)
    pos = 0
    for b in wanted:
        start = (b - 1) * batch_size
        end = min(start + batch_size, len(lines))
        n = end - start
        out[start:end] = fixed[pos:pos + n]
        pos += n

    if out_stats is not None:
        out_stats.update(sub_stats)
        # 子批次下标是「选中批次里的第几个」，映射回原始 1-based 批号。
        out_stats["failed_batches"] = [
            wanted[i - 1] for i in (sub_stats.get("failed_batches") or [])
            if 1 <= i <= len(wanted)
        ]
        out_stats["refixed_batches"] = wanted
    return out


def _complete_multi_with_retry(
    messages: list[dict],
    *,
    model: str,
    endpoint: str,
    api_key: str,
    max_tokens: int,
    timeout: int,
    reasoning_effort: str,
    max_continuations: int,
    retry_delays: tuple[float, ...],
    label: str = "摘要",
    stream: bool = False,
) -> tuple[str, dict, int]:
    """带退避重试的多轮补全。用于抵御长文分块摘要/终稿时的偶发 read timeout/502。

    ## 429 要按自己的节奏退避（2026-12-01 实测）

    摘要重试原来只有 `DIGEST_RETRY_DELAYS=(2.0, 6.0)`，同样不看错误类型。
    实测任务 `20261201_210433_aadcef` 重跑 postprocess 时仍出现
    `纠错批次 1 失败` + 摘要 `chunk_retries=6` —— 纠错和摘要**同时在撞同一个限流窗口**，
    而两者的固定 2s/6s 退避都太短。

    这里给 429 单独加指数退避（4s → 8s → 16s，上限 40s），
    比纠错那边的 2/4/8 更保守：摘要请求更大、更贵，撞限流后恢复也更慢。
    """
    last_exc: Exception | None = None
    retries = 0
    rate_limit_hits = 0
    for attempt in range(len(retry_delays) + 1):
        if attempt:
            retries += 1
            delay = retry_delays[attempt - 1]
            if delay > 0:
                time.sleep(delay)
        try:
            text, meta = _complete_multi(
                messages,
                model=model,
                endpoint=endpoint,
                api_key=api_key,
                max_tokens=max_tokens,
                timeout=timeout,
                reasoning_effort=reasoning_effort,
                max_continuations=max_continuations,
                stream=stream,
            )
            if meta.get("empty"):
                # 正文为空但请求成功：思考把 max_tokens 吃光（2026-12-11 实测
                # 8000 预算下思考 15987 字、正文 0 字）。这属于「请求成功但没拿到东西」，
                # 不能当成功返回，否则会变成一条静默的空结果。
                last_exc = RuntimeError(
                    f"empty_content(reasoning_chars={meta.get('reasoning_chars', 0)},"
                    f"finish={meta.get('finish_reason')})")
                if attempt < len(retry_delays):
                    continue
                return text, meta, retries
            if attempt:
                print(f"[post] {label} 重试第 {attempt} 次恢复")
            return text, meta, retries
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if _is_rate_limited(exc):
                rate_limit_hits += 1
                backoff = min(40.0, 4.0 * (2 ** (rate_limit_hits - 1)))
                time.sleep(backoff)
    assert last_exc is not None
    raise last_exc


# ---------------------------------------------------------------- 实体清单清洗
#
# 2026-12-15 复盘：摘要的「提到的学校与评价」把 ASR 错形、对比句、重复条目
# 都当成实体列出来（小林场 95 条里 22 条对不上词表；老胡场 37 条里 15 条
# 是「仅在…提及，无明确评价」）。prompt 已加约束，但模型不一定遵守，
# 所以再做一层确定性的本地清洗：别名归一、合并重复、拆对比条、标注词表外
# 转写名。这一层只改「实体清单」与「需要存疑的点」两节，不碰其余章节。
MAX_DOUBT_ITEMS = 10

_ENTITY_HEADING_RE = re.compile(r"^##\s*提到的学校与评价.*$")
_DOUBT_HEADING_RE = re.compile(r"^##\s*需要存疑的点.*$")
_H2_RE = re.compile(r"^##\s+")
_BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.、)])\s+")
_BOLD_NAME_RE = re.compile(r"^\*\*(.+?)\*\*\s*(.*)$")
_ENTITY_SEP_RE = re.compile(r"\s*(?:—+|–|－|──|:|：)\s*")
_VS_SPLIT_RE = re.compile(r"\s*(?:vs\.?|对比)\s*", re.IGNORECASE)
# 名字里夹带的「（转写）」「（原文如此）」等标记：归一前先剥掉。
_TRANSCRIBE_MARK_RE = re.compile(r"[（(](?:转写|原文如此|存疑|待核)[^）)]*[)）]")
# 琐碎实体：只在直播里被提了一句，没有可用的评价。
_TRIVIAL_ENTITY_RE = re.compile(r"仅在.{0,40}?提及|无(?:明确)?评价|未作评价|没有评价")

_ENTITY_LEXICON_CACHE: tuple[list[str], dict[str, list[str]]] | None = None


def _entity_lexicon(schools: list[str] | None = None,
                    aliases: dict[str, list[str]] | None = None
                    ) -> tuple[list[str], dict[str, list[str]]]:
    """取校名/别名表。显式传入优先；否则用 lexicon 的合并结果并缓存。"""
    global _ENTITY_LEXICON_CACHE
    if schools is not None and aliases is not None:
        return list(schools), dict(aliases)
    if _ENTITY_LEXICON_CACHE is None:
        try:
            from . import lexicon
            data = lexicon.load()
            _ENTITY_LEXICON_CACHE = (
                [str(s).strip() for s in (data.get("schools") or []) if str(s).strip()],
                {str(k).strip(): [str(a).strip() for a in (v or []) if str(a).strip()]
                 for k, v in (data.get("school_aliases") or {}).items()},
            )
        except Exception:  # noqa: BLE001 - 词表缺失时退化为不做归一
            _ENTITY_LEXICON_CACHE = ([], {})
    cached_schools, cached_aliases = _ENTITY_LEXICON_CACHE
    return (list(cached_schools) if schools is None else list(schools),
            dict(cached_aliases) if aliases is None else dict(aliases))


def _build_alias_index(schools: list[str],
                       aliases: dict[str, list[str]]) -> dict[str, str]:
    """别名/简称 → 规范校名。规范名自身也进索引（幂等）。"""
    idx: dict[str, str] = {}
    for s in schools:
        name = (s or "").strip()
        if name:
            idx.setdefault(name, name)
    for canon, alist in (aliases or {}).items():
        canon = (canon or "").strip()
        if not canon:
            continue
        idx.setdefault(canon, canon)
        for a in alist or []:
            alias = str(a).strip()
            if alias:
                idx.setdefault(alias, canon)
    return idx


def _clean_entity_name(name: str) -> str:
    name = (name or "").strip().strip("*_`").strip()
    name = _TRANSCRIBE_MARK_RE.sub("", name).strip()
    name = name.strip("“”\"'《》「」『』【】[]")
    return name.strip("，,。.;；：: ").strip()


def _lookup_entity(name: str, idx: dict[str, str]) -> str:
    """返回规范名；词表外返回空串。ASCII 别名按大小写不敏感处理。"""
    if not name:
        return ""
    if name in idx:
        return idx[name]
    upper = name.upper()
    if upper in idx:
        return idx[upper]
    # `花雅（花都广雅）`：外名是别名、内名是规范名，两者都试。
    m = re.match(r"^(.*?)[（(]([^（()）]+)[)）]\s*$", name)
    if m:
        for cand in (m.group(2).strip(), m.group(1).strip()):
            if cand in idx:
                return idx[cand]
            if cand.upper() in idx:
                return idx[cand.upper()]
    return ""


def normalize_entity_name(name: str, schools: list[str] | None = None,
                          aliases: dict[str, list[str]] | None = None) -> str:
    """把实体名归一成词表里的规范校名；词表外返回空串。

    纯函数，便于单测。只做「精确名 / 别名 / 括号内名」的确定性匹配，
    不做模糊子串匹配 —— 后者会把 `东江外国语青苗` 这类真实校区名误并。
    """
    s, a = _entity_lexicon(schools, aliases)
    return _lookup_entity(_clean_entity_name(name), _build_alias_index(s, a))


def _split_entity_line(line: str) -> tuple[str, str] | None:
    """拆出 `(实体名, 评价)`。兼容 `- **校名** — 评价` 与 `- 校名：评价`。"""
    body = _BULLET_RE.sub("", line.strip(), count=1).strip()
    if not body:
        return None
    m = _BOLD_NAME_RE.match(body)
    if m:
        return m.group(1).strip(), m.group(2).lstrip("—-–－:： ").strip()
    m2 = _ENTITY_SEP_RE.search(body)
    if m2:
        name = body[:m2.start()].strip()
        if name:
            return name, body[m2.end():].strip()
    return body, ""


def _merge_evaluations(evals: list[str]) -> str:
    """合并同一实体的多条评价：包含关系取更全的，否则保留并列。"""
    merged = ""
    for raw in evals:
        ev = (raw or "").strip()
        if not ev:
            continue
        if not merged:
            merged = ev
        elif ev in merged:
            continue
        elif merged in ev:
            merged = ev
        else:
            merged = f"{merged}；{ev}"
    return merged


def _section_end(lines: list[str], start: int) -> int:
    for j in range(start + 1, len(lines)):
        if _H2_RE.match(lines[j]):
            return j
    return len(lines)


def _collect_bullet_items(lines: list[str]) -> list[str]:
    """把一节里的 bullet 收成条目；续行并入上一条，避免丢内容。"""
    items: list[str] = []
    for line in lines:
        if _BULLET_RE.match(line):
            items.append(line.rstrip())
        elif line.strip():
            if items:
                items[-1] += "\n" + line.rstrip()
            else:
                items.append(line.rstrip())
    return items


def _clean_entity_section(lines: list[str], idx: dict[str, str]
                          ) -> tuple[list[str], list[str]]:
    """清洗实体节，返回 (新正文行, 需要移入「存疑」的条目)。"""
    # key -> {display, evals}；order 保持首次出现顺序。
    groups: dict[str, dict] = {}
    order: list[str] = []
    other: list[str] = []
    moved: list[str] = []

    def add(display: str, known: bool, ev: str, raw_name: str) -> None:
        if not known:
            display = f"{display}（转写待核）"
        # 只在直播里被提了一句、没有评价的，不占实体条目。
        if (not ev or _TRIVIAL_ENTITY_RE.search(ev)) and len(ev) <= 60:
            moved.append(f"- {raw_name}" + (f"：{ev}" if ev else "：仅在原文提及，无明确评价"))
            return
        key = display
        if key not in groups:
            groups[key] = {"display": display, "evals": []}
            order.append(key)
        groups[key]["evals"].append(ev)

    for line in lines:
        if not line.strip():
            continue
        parsed = _split_entity_line(line) if _BULLET_RE.match(line) else None
        if parsed is None:
            # 非 bullet（小标题/说明/续行）原样保留，不参与归一。
            if groups and other == [] and not line.lstrip().startswith("#"):
                # 紧跟在实体后面的续行：并入最后一条，避免丢评价。
                last = order[-1]
                groups[last]["evals"].append(line.strip())
            else:
                other.append(line.rstrip())
            continue

        raw_name, ev = parsed
        clean = _clean_entity_name(raw_name)
        sides = [x.strip() for x in _VS_SPLIT_RE.split(clean) if x.strip()]
        if len(sides) > 1:
            # `A vs B` 是对比句，不是实体。拆成两条并保留「原对比」注记。
            note = f"（原对比：{clean}）"
            for side in sides:
                canon = _lookup_entity(side, idx)
                display = canon or _clean_entity_name(side)
                add(display, bool(canon), f"{note}{ev}".strip(), side)
            continue

        canon = _lookup_entity(clean, idx)
        add(canon or clean, bool(canon), ev, clean or raw_name)

    out: list[str] = [""]
    for key in order:
        g = groups[key]
        ev = _merge_evaluations(g["evals"])
        out.append(f"- **{g['display']}**" + (f" — {ev}" if ev else ""))
    if other:
        out.extend([""] + other)
    out.append("")
    return out, moved


def clean_digest_entities(digest: str, *, schools: list[str] | None = None,
                          aliases: dict[str, list[str]] | None = None,
                          max_doubts: int = MAX_DOUBT_ITEMS) -> str:
    """对要点摘要做实体清单清洗，并把「需要存疑的点」限制在 max_doubts 条。

    - 别名/简称 → 规范校名；归一后重复的条目合并（保留评价更全的）
    - `A vs B` 拆成两条实体，并保留原对比注记
    - 词表外实体保留，但名字后标 `（转写待核）`
    - 「仅在…提及，无明确评价」的琐碎项移入「需要存疑的点」
    - 存疑条目超过上限时截断，并注明省略条数

    只改这两节，其余章节与原文逐字保留。任何解析异常都由调用方兜底。
    """
    if not digest:
        return digest
    s, a = _entity_lexicon(schools, aliases)
    idx = _build_alias_index(s, a)
    lines = digest.splitlines()
    moved: list[str] = []

    e_start = next((i for i, l in enumerate(lines) if _ENTITY_HEADING_RE.match(l)), None)
    if e_start is not None:
        e_end = _section_end(lines, e_start)
        new_body, moved = _clean_entity_section(lines[e_start + 1:e_end], idx)
        if moved or any(_BULLET_RE.match(l) for l in lines[e_start + 1:e_end]):
            lines[e_start + 1:e_end] = new_body

    d_start = next((i for i, l in enumerate(lines) if _DOUBT_HEADING_RE.match(l)), None)
    if d_start is not None:
        d_end = _section_end(lines, d_start)
        items = _collect_bullet_items(lines[d_start + 1:d_end])
        items.extend(moved)
        if items:
            omitted = max(0, len(items) - max_doubts)
            if omitted:
                items = items[:max_doubts] + [f"（其余 {omitted} 条已省略）"]
            lines[d_start + 1:d_end] = [""] + items + [""]
    return "\n".join(lines)


def _school_name_hint(max_schools: int = 120) -> str:
    """给 summary prompt 用的规范校名参考串（过长会稀释注意力，取前 N 个）。"""
    schools, _ = _entity_lexicon()
    return "、".join(schools[:max_schools])


def build_digest(segments: list[dict], model: str = DEFAULT_MODEL,
                 endpoint: str = DEFAULT_ENDPOINT, api_key: str = "magpie-alma",
                 title: str = "",
                 group_seconds: float = 60.0,
                 reasoning_effort: str = DEFAULT_REASONING_EFFORT,
                 out_stats: dict | None = None,
                 retry_delays: tuple[float, ...] | None = None) -> str:
    """生成结构化要点。长文本超限时自动按段摘要再归并。

    ## 为什么按段落喂而不是逐句喂

    实测同一份 81 分钟转录（863 句）：

    | 形态 | 输入字符 | 是否触发 30000 分块 |
    |---|---|---|
    | 逐句 + 句级时间戳 | 34,205 | **是**（27.8% 是时间戳） |
    | 段落聚合 + 段级时间 | 26,065 | 否 |

    降 23.8%，而且**不再触发分块**——分块意味着全片被切成几段分别摘要再归并，
    全局视野丢失，这是实实在在的质量损失，不只是省钱。

    另外句级时间戳本来是"按字数摊"的估算值（实测中位偏差 19.3s），
    拿 27.8% 的 token 去喂一个假的精度，本身也不划算。
    段落边界取的是聚合后的真实块起点，比句级估算可信。
    """
    if not segments:
        return ""

    started = time.monotonic()
    reasoning_effort = validate_reasoning_effort(reasoning_effort)
    delays = tuple(retry_delays) if retry_delays is not None else DIGEST_RETRY_DELAYS
    stats: dict = {
        "model": model,
        "reasoning_effort": reasoning_effort,
        "seconds": 0.0,
        "ok": False,
        "chunk_retries": 0,
        "digest_retries": 0,
    }

    def finish(text: str, ok: bool) -> str:
        stats["seconds"] = round(time.monotonic() - started, 2)
        stats["ok"] = ok
        if out_stats is not None:
            out_stats.update(stats)
        return text

    from . import render as _render

    groups = _render.group_segments(segments, max_seconds=group_seconds)
    if not groups:
        return ""

    text = "\n".join(f"[{_span(g['start'], g['end'])}] {g['text']}" for g in groups)

    # 上下文保护：太长就先分块摘要
    if len(text) > 30000:
        chunks, cur = [], []
        size = 0
        for g in groups:
            line = f"[{_span(g['start'], g['end'])}] {g['text']}"
            if size + len(line) > 12000 and cur:
                chunks.append("\n".join(cur))
                cur, size = [], 0
            cur.append(line)
            size += len(line)
        if cur:
            chunks.append("\n".join(cur))

        partials = []
        chunk_errors: list[str] = []
        chunk_continuations = 0
        chunk_retries = 0
        for i, c in enumerate(chunks):
            p = (f"下面是直播的部分记录（第{i+1}/{len(chunks)}部分），请提炼要点，"
                 f"保留具体学校名、分数、建议，不要泛泛而谈；"
                 f"每条关键要点末尾保留对应原文起点时间戳（[MM:SS] 或 [H:MM:SS]），"
                 f"时间戳必须来自输入段落，不要自己编：\n\n{c}")
            try:
                part, pmeta, r_cnt = _complete_multi_with_retry(
                    [{"role": "user", "content": p}],
                    model=model,
                    endpoint=endpoint,
                    api_key=api_key,
                    max_tokens=4000,
                    timeout=240,
                    reasoning_effort=reasoning_effort,
                    max_continuations=2,
                    retry_delays=delays,
                    label=f"第{i+1}/{len(chunks)}部分摘要",
                )
                chunk_retries += r_cnt
                chunk_continuations += pmeta["continuations"]
                if pmeta["truncated"]:
                    chunk_errors.append(
                        f"第{i+1}部分摘要续写 {pmeta['continuations']} 次后仍被截断")
                partials.append(part)
            except Exception as e:  # noqa: BLE001
                chunk_retries += len(delays)
                chunk_errors.append(f"第{i+1}部分摘要失败: {str(e)[:60]}")
                partials.append(f"(第{i+1}部分摘要失败: {str(e)[:60]})")
        stats["chunk_continuations"] = chunk_continuations
        stats["chunk_retries"] = chunk_retries
        stats["failed_chunks"] = chunk_errors
        text = "\n\n".join(f"### 片段{i+1}\n{p}" for i, p in enumerate(partials))
        text = text[:60000]
    else:
        chunk_errors = []

    school_hint = _school_name_hint()
    prompt = (
        f"下面是一场升学规划直播的完整记录{f'（{title}）' if title else ''}。\n"
        "请输出结构化整理，用 Markdown：\n\n"
        "## 一句话概括\n"
        "## 主要话题（每个话题列出讨论的具体内容）\n"
        "## 提到的学校与评价（逐条列：学校名 — 评价/分数/建议）\n"
        "## 可执行建议（家长该怎么做）\n"
        "## 需要存疑的点（说错或没讲清的地方）\n\n"
        "必须遵守：\n"
        "- 「主要话题」每条尽量写清：核心判断 + 适用前提/条件（年级/学籍/成绩档）+ 依据或数字，不写空泛废话。\n"
        "- 「主要话题」与「提到的学校与评价」的关键条目末尾必须保留对应原文起点时间戳，"
        "格式统一为 [MM:SS]（超过 1 小时用 [H:MM:SS]）；时间戳必须取自输入段落，不要自己编。\n"
        "- 「提到的学校与评价」只列能确认的学校/机构，同一学校只列一条，尽量用规范校名。\n"
        "- 不要把「A vs B」对比句、顿号并列清单（A、B、C）、"
        "「仅在……提及，无明确评价」的琐碎项写成实体。\n"
        "- 无法确认的 ASR 转写名（如 黄河路/黄华鹿/金狮眼/记大/潘化/还清 这类）"
        "不要进实体清单，统一放到「需要存疑的点」。\n"
        "- 「需要存疑的点」最多 10 条，只列明显口误、自相矛盾或关键未讲清的地方。\n"
        "- 短场次按实际内容写，宁短勿长，总字数不要超过记录本身。\n"
        "- 保留具体数字和校名，不要编造，不要写客套话。\n"
        + (f"- 可用规范校名参考：{school_hint}。\n" if school_hint else "")
        + f"\n{text}"
    )
    stats.setdefault("finish_reason", None)
    stats.setdefault("continuations", 0)
    stats.setdefault("truncated", False)
    try:
        digest, dmeta, d_retries = _complete_multi_with_retry(
            [{"role": "user", "content": prompt}],
            model=model,
            endpoint=endpoint,
            api_key=api_key,
            max_tokens=DIGEST_MAX_TOKENS,
            timeout=600,
            reasoning_effort=reasoning_effort,
            max_continuations=DIGEST_MAX_CONTINUATIONS,
            retry_delays=delays,
            label="要点终稿",
        )
        stats["digest_retries"] = d_retries
    except Exception as e:  # noqa: BLE001
        stats["digest_retries"] = len(delays)
        stats["error"] = str(e)[:150]
        return finish(f"(要点整理失败: {str(e)[:150]})", False)

    stats["finish_reason"] = dmeta["finish_reason"]
    stats["continuations"] = dmeta["continuations"]
    stats["truncated"] = dmeta["truncated"]

    # 实体清单清洗：只改「提到的学校与评价」「需要存疑的点」两节。
    # 清洗本身出错不能影响已拿到的摘要，所以失败就保留原文。
    try:
        digest = clean_digest_entities(digest)
    except Exception as e:  # noqa: BLE001
        stats["entity_clean_error"] = str(e)[:120]

    errors = list(chunk_errors)
    if dmeta["truncated"]:
        errors.append(f"要点整理续写 {dmeta['continuations']} 次后仍被截断"
                      f"（finish_reason=length），内容不完整")
    if errors:
        stats["error"] = "；".join(errors)[:300]
        return finish(digest, False)
    return finish(digest, True)


def _clean_suggested_title(raw: str, max_len: int = 48) -> str:
    """清洗 LLM 返回的标题文本，去掉引号、前缀与多余符号。"""
    for line in (raw or "").splitlines():
        t = line.strip()
        if not t:
            continue
        t = t.lstrip("#*-•·> ").strip()
        for prefix in ("直播标题：", "直播标题:", "场次名称：", "场次名称:", "标题：", "标题:"):
            if t.startswith(prefix):
                t = t[len(prefix):].strip()
        t = t.strip(" \t\"'“”‘’《》「」『』【】`")
        if not t:
            continue
        return t[:max_len].strip()
    return ""


# 频道与主题之间的分隔符（与 titling.SEP 一致）。
# 放在这里而不是 import titling，是为了不让 postprocess 反向依赖上层模块。
SEP_HINT = " - "


def suggest_title_parts(
    source: str | list[dict],
    model: str = DEFAULT_MODEL,
    endpoint: str = DEFAULT_ENDPOINT,
    api_key: str = "magpie-alma",
    reasoning_effort: str = DEFAULT_REASONING_EFFORT,
    out_stats: dict | None = None,
) -> dict:
    """提炼 `{"channel": ..., "topic": ...}`，失败时返回空字典。

    `out_stats`（2026-12-15 新增）：写入 `ok / error / message /
    elapsed_seconds`。失败原本是静默的（`except: return {}`），12-15 老胡场
    标题缺日期、日志里也没有任何 AI 命名记录，无法判断是超时还是解析失败。
    调用方拿到这个 dict 就能把失败原因写进 job logs。

    ## 为什么改成两段而不是一整串

    King 2026-12-01 要的格式是「日期 + 频道 + 简要内容」。
    让模型一次吐出三段（含日期）有两个问题：
      - 日期它只能猜，而真实日期在任务 `created_at` 里，是确定值；
      - 拼装规则（分隔符、缺段怎么省）属于本地逻辑，不该交给模型。

    所以模型只负责它真正擅长的部分：**看出这是谁在讲、讲了什么**。
    日期由 `titling.build_title` 用 `created_at` 拼。

    输出约定（两行，便于解析）：
        频道：老胡侃升学
        主题：热门民办盘点
    """
    reasoning_effort = validate_reasoning_effort(reasoning_effort)
    started = time.monotonic()
    stats: dict = {"ok": False, "error": "", "elapsed_seconds": 0.0}

    def finish(parts: dict, error: str = "", message: str = "") -> dict:
        stats["ok"] = bool(parts)
        stats["error"] = error
        if message:
            stats["message"] = message[:200]
        stats["elapsed_seconds"] = round(time.monotonic() - started, 2)
        if out_stats is not None:
            out_stats.update(stats)
        return parts

    if isinstance(source, str):
        snippet = source.strip()[:3500]
    else:
        parts: list[str] = []
        total = 0
        for s in source or []:
            txt = str(s.get("text") or "").strip() if isinstance(s, dict) else str(s).strip()
            if not txt:
                continue
            parts.append(txt)
            total += len(txt) + 1
            if total >= 3500:
                break
        snippet = "\n".join(parts)[:3500]

    if len(snippet) < 20:
        return finish({}, "内容过短")

    prompt = (
        "请根据下面这场微信视频号直播的内容，提炼两行信息。\n"
        "规则：\n"
        "1. 第一行写「频道：」，指主播名、老师名或机构名。"
        "**看不出来就写「频道：」，不要编、不要写「未知」「无」。**\n"
        "2. 第二行写「主题：」，8~20 个字，概括这场讲了什么。\n"
        "3. 不要写日期、不要加引号/书名号/序号/Markdown 符号/任何解释。\n\n"
        f"{snippet}"
    )
    try:
        raw = _call(
            model=model,
            prompt=prompt,
            endpoint=endpoint,
            api_key=api_key,
            max_tokens=1024,
            timeout=STREAM_STALL_SECONDS,
            reasoning_effort=reasoning_effort,
            stream=True,
        )
    except Exception as e:  # noqa: BLE001
        return finish({}, type(e).__name__, safe_error_message(e))

    out: dict[str, str] = {}
    leftovers: list[str] = []
    for line in (raw or "").splitlines():
        t = line.strip().lstrip("#*-•·> ").strip()
        if not t:
            continue
        matched = False
        for key, labels in (("channel", ("频道", "主播", "机构")),
                            ("topic", ("主题", "标题", "内容"))):
            for label in labels:
                for colon in ("：", ":"):
                    if t.startswith(f"{label}{colon}"):
                        val = t[len(label) + 1:].strip().strip(
                            " \t\"'“”‘’《》「」『』【】`")
                        # 「未知」「无」「看不出来」这类占位词当没写
                        if val in ("未知", "无", "不详", "看不出来",
                                   "N/A", "n/a", "-"):
                            val = ""
                        if val and key not in out:
                            out[key] = val
                        matched = True
                        break
                if matched:
                    break
            if matched:
                break
        if not matched:
            leftovers.append(t)

    # ---- 兼容模型不按格式走的情况 ----
    #
    # 实测网关偶尔无视"两行"指令，直接给一整串
    # `标题：「积极人生家庭教育 - 厌学六大解法」` 或裸的 `频道 - 主题`。
    # 这里退化成按分隔符拆，而不是直接返回空 —— 返回空会让
    # 整条自动命名链静默失效（§1.2 那种"看起来正常"的失败）。
    if not raw.strip():
        return finish({}, "empty_content", "模型返回空内容")
    if "topic" not in out and leftovers:
        cand = _clean_suggested_title(leftovers[0])
        if cand:
            if SEP_HINT in cand and "channel" not in out:
                ch, tp = cand.split(SEP_HINT, 1)
                out["channel"] = ch.strip()
                out["topic"] = tp.strip()
            else:
                out["topic"] = cand
    if not out:
        return finish({}, "unparsed_output", f"模型输出无法解析：{raw[:80]}")
    return finish(out)


def suggest_title(
    source: str | list[dict],
    model: str = DEFAULT_MODEL,
    endpoint: str = DEFAULT_ENDPOINT,
    api_key: str = "magpie-alma",
    reasoning_effort: str = DEFAULT_REASONING_EFFORT,
) -> str:
    """根据 AI 要点文本或转写片段提炼一个简短准确的场次标题。失败时返回空串。

    保留这个单串接口给老的调用点；新代码请用 `suggest_title_parts`。
    单串形态拼成「频道 - 主题」，与历史标题的风格一致。
    """
    reasoning_effort = validate_reasoning_effort(reasoning_effort)
    if isinstance(source, str):
        snippet = source.strip()[:3500]
    else:
        parts: list[str] = []
        total = 0
        for s in source or []:
            txt = str(s.get("text") or "").strip() if isinstance(s, dict) else str(s).strip()
            if not txt:
                continue
            parts.append(txt)
            total += len(txt) + 1
            if total >= 3500:
                break
        snippet = "\n".join(parts)[:3500]

    if len(snippet) < 20:
        return ""

    # 复用两段式接口，避免两套 prompt 各自漂移。
    # 单串形态拼成「频道 - 主题」，与历史标题风格一致。
    parts = suggest_title_parts(
        snippet, model=model, endpoint=endpoint,
        api_key=api_key, reasoning_effort=reasoning_effort)
    if not parts:
        return ""
    ch, tp = parts.get("channel", ""), parts.get("topic", "")
    if ch and tp:
        return _clean_suggested_title(f"{ch} - {tp}")
    return _clean_suggested_title(tp or ch)


def _ts(seconds: float) -> str:
    s = max(0, int(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{sec:02d}"


def _span(start: float, end: float) -> str:
    """段落时间范围，mm:ss（超过 1 小时用 h:mm:ss）。

    与 render._fmt_span 保持同样的口径：段级时间来自聚合后的真实块边界，
    比句级"按字数摊"的估算值可信，所以不带秒级伪精度。
    """

    def one(sec: float) -> str:
        sec = max(0, int(sec))
        h, rem = divmod(sec, 3600)
        m, s = divmod(rem, 60)
        return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"

    return f"{one(start)}-{one(end)}"
