"""NAS 无头服务端任务调度器（流录制 + 流式分段 ASR + 可选 LLM 后处理）。

设计目标：
1. 与 HTTP 框架（FastAPI）解耦，便于单元测试和本地/Docker 复用。
2. 零 Windows 依赖：仅使用 ffmpeg（流拉取/转码）+ SenseVoice/ONNX + soundfile + postprocess。
3. 崩溃安全与内存克制：
   - 任务状态持久化到 `<data_dir>/jobs.json`；重启时录制中的任务标为 `failed`
     （服务重启中断），仍有有效音频的排队/转写任务自动重新入队。
   - 音频按 300s 块流式读盘转写，不在内存中一次性加载整场录音。
   - 单 ASR Worker 串行消费转写队列，防止并发推理把 7.6GB NAS 内存撑爆。
"""

from __future__ import annotations

import json
import os
import queue
import re
import shutil
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import IO, Any, Callable

import numpy as np
import soundfile as sf

from . import artifacts, lexicon, postprocess, retention, titling
from .config import (
    DEFAULT_REASONING_EFFORT,
    DEFAULT_TEXT_MODEL,
    OUTPUT_DIR,
    validate_reasoning_effort,
)
from .livesilence import LiveSilenceMonitor, read_since, read_tail_window
from .resample import StreamResampler
from .session import Session
from .stream_capture import AUDIO_EXTS, StreamRecorder, extract_url, find_ffmpeg, is_url
from . import winproc

SUPPORTED_MEDIA_EXTS = set(AUDIO_EXTS) | {".mp4", ".flv", ".mkv", ".webm", ".ts"}
ACTIVE_STATUSES = {"recording", "queued", "converting", "transcribing", "postprocessing"}
CHUNK_SECONDS = 300


def _mask_secret(secret: str) -> str:
    s = (secret or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "*" * len(s)
    return f"{s[:4]}****{s[-4:]}"


def _safe_stem(name: str, fallback: str = "live") -> str:
    cleaned = "".join(c for c in (name or "").strip() if c.isalnum() or c in "-_.")
    return cleaned.strip("._-") or fallback


_PLACEHOLDER_TITLE_RE = re.compile(
    r"^(?:直播_\d{8}_\d{6}|音频_\d{8}_\d{6}|orig_\d+(?:_orig)?|stream|upload|live|audio)$",
    re.IGNORECASE,
)


def is_placeholder_title(title: str) -> bool:
    """判断任务标题是否只是时间占位名或抓流原始数字 ID（适合 AI 自动重命名）。"""
    t = (title or "").strip()
    return (not t) or bool(_PLACEHOLDER_TITLE_RE.match(t))


# ---------------- 录制收尾归因 ----------------
#
# `stop_reason` 是**机器可判**的短码，UI/自动化据此区分"正常收工"与"异常中断"；
# `stop_reason_text` 是给人看的中文说明。历史数据里只有人类字符串，所以
# 读取端一律 `stop_reason_text or stop_reason`。
STOP_REASON_CODES = (
    "user_stop",          # 用户点停止
    "silence_timeout",    # 连续静音达到阈值 → 判定直播结束
    "stream_ended",       # ffmpeg 正常退出（服务端关闭连接）
    "stream_ended_404",   # 地址返回 404/410：主播下播或签名地址失效
    "auth_expired_403",   # 401/403：签名过期或无权限
    "network_error",      # DNS/超时/连接重置等
    "ffmpeg_error",       # ffmpeg 非零退出且原因不明
    "watchdog_stalled",   # 长时间无新数据，看门狗终止
    "max_record_limit",   # 达到单任务时长/体积上限
    "service_restart",    # 服务重启导致录制中断
    "unknown",
)

# 这些原因属于"正常收工"，其余一律视为可能截断（truncated=True）。
# 注意 stream_ended_404 也算截断：正常的"主播下播"通常会先出现静音判停；
# 没看到静音就因为 404 断掉，多半是签名地址先失效了，录音可能不完整。
COMPLETE_STOP_REASONS = {"user_stop", "silence_timeout", "stream_ended"}

# 这些停止方式下，末句不像道别才判「可能丢内容」（truncated=True）。
# 不包含 `stream_ended`（ffmpeg 正常收流退出）：服务端正常关流时，
# 最后一句话没有道别很常见，按它判会制造新的噪音。
# 不包含 `user_stop`：用户主动停止，不算异常。
_TRUNCATION_STOP_CODES = frozenset({
    "stream_ended_404", "auth_expired_403", "silence_timeout", "watchdog_stalled",
})

_NET_ERROR_MARKERS = (
    "no route to host",
    "network is unreachable",
    "connection refused",
    "connection reset",
    "connection timed out",
    "timed out",
    "timeout",
    "temporary failure in name resolution",
    "name or service not known",
    "broken pipe",
)


def classify_stop_reason(rec: Any, exit_code: int | None = None) -> tuple[str, str]:
    """把一次录制收尾归类为 (code, 中文说明)。

    只看 ffmpeg 的 stderr 尾部与退出码，**不解析 URL**：
    签名 URL 里可能恰好出现 "403"/"404" 子串，必须匹配 ffmpeg 的实际措辞。
    """
    if getattr(rec, "user_stopped", False):
        return "user_stop", "用户手动停止录制"
    if getattr(rec, "stall_killed", False):
        return "watchdog_stalled", "连续无新数据，看门狗判定断流并终止"

    errors = getattr(rec, "errors", None) or []
    text = "\n".join(str(e) for e in list(errors)[-20:]).lower()

    if ("404 not found" in text or "server returned 404" in text
            or "http error 404" in text or "server returned 410" in text):
        return "stream_ended_404", "流地址返回 404/410（直播已结束或签名地址失效）"
    if ("403 forbidden" in text or "server returned 403" in text
            or "http error 403" in text or "401 unauthorized" in text
            or "server returned 401" in text):
        return "auth_expired_403", "流地址返回 401/403（签名过期或无权限）"

    for marker in _NET_ERROR_MARKERS:
        if marker in text:
            return "network_error", f"网络错误（{marker}）"

    if exit_code not in (None, 0):
        return "ffmpeg_error", f"ffmpeg 异常退出（码 {exit_code}）"
    return "stream_ended", "流已结束（ffmpeg 正常退出）"


# 下播道别话术。用于区分「主播说完了才断」与「话说到一半被掐断」。
#
# 为什么需要这张表（2026-12-01 实测，推翻同日早先的实现）：
# 旧判据是「断流前测到过声音（RMS > 阈值）→ 主播可能还在播」。但把 9 场
# `stream_ended_404` 的**末句**逐条打出来看，**7 场是明确的下播道别**
# （「再见」「不见不散」「今天就讲到这里」），只有 1 场是真的半句截断。
# 主播说话时当然有声音，所以 RMS 判据在全部 9 场都成立 —— 旧实现会给
# 7 场正常收工的场次都补一句「主播可能还在播，建议重新解析地址续录」。
# 那不是「少说」，是**给出错误结论**，比不说更糟。
#
# 判据必须落在内容上，不能落在音量上。
FAREWELL_MARKERS = (
    "再见", "拜拜", "不见不散", "明天见", "改天", "下次",
    "下播", "就到这里", "讲到这", "结束了", "到此结束",
    # 2026-12-06 从真实末句补的两个漏网说法：
    #   `20261130_200205_065a80` →「好呗，那我们今天就直播到这里啊，各位早点休息哈。」
    # 旧表只有「就到这里」，匹配不到「直播到这里」，把一场正常收工判成了未道别。
    "到这里", "早点休息", "晚安",
)


def classify_stream_end(last_text: str) -> str:
    """按**末句内容**判断这场是被掐断还是正常收工。

    返回三态，不用布尔：
      - `"farewell"` —— 末句是下播道别 → 正常收工，不需要任何提示
      - `"truncated"` —— 有末句但不像道别 → 疑似被掐断
      - `"unknown"`  —— 没有末句（没转写/空串）→ 判不了，不臆断

    三态而不是布尔的理由同 `llm_state()`：把「正常」「异常」「不知道」
    压成一个布尔，就必然有一个被错判成另一个。
    """
    text = (last_text or "").strip()
    if not text:
        return "unknown"
    # 只看末句的尾部：主播常在道别后又补一句闲聊（「我又忘记上预购了」），
    # 真正的收尾信号在最后 40 字内。
    tail = text[-40:]
    if any(m in tail for m in FAREWELL_MARKERS):
        return "farewell"
    return "truncated"


def _looks_like_asr_fragment(text: str) -> bool:
    """末句是不是「不足以代表收尾」的 ASR 碎片。

    真实样本 `20261203_190343_fe79a0` 的末两句是：
        倒数第二句：「拜拜。」
        最后一句  ：「The.」
    ASR 在尾部吐一个英文碎片，旧判据只看最后一句 → 把正常收工判成截断。

    判据刻意保守（只认这三种），错把真内容当碎片会掩盖真正的截断：
      - 去掉标点/空白后没有实义字符
      - 只有一个字符
      - 纯 ASCII 且长度 <= 4（`The.` / `OK` / `bye`）
    """
    core = re.sub(r"[\s\W_]+", "", text or "", flags=re.UNICODE)
    if not core or len(core) <= 1:
        return True
    return all(ord(c) < 128 for c in core) and len(core) <= 4


def verdict_tail_text(segments: list[dict] | None) -> str:
    """返回真正用来判收尾的那一句（末句是 ASR 碎片时往回跳过，最多看 3 句）。"""
    texts = [str((s or {}).get("text") or "").strip()
             for s in (segments or [])[-3:]]
    texts = [t for t in texts if t]
    if not texts:
        return ""
    for t in reversed(texts):
        if not _looks_like_asr_fragment(t):
            return t
    return texts[-1]


def classify_segments_end(segments: list[dict] | None) -> str:
    """按逐字稿**末尾若干句**判断收尾性质（`classify_stream_end` 的加强版）。

    只有末句是 ASR 碎片时才往回看一句，避免把「道别后又闲聊两句」误判成道别；
    往回最多看 3 句。
    """
    tail = verdict_tail_text(segments)
    return classify_stream_end(tail) if tail else "unknown"


def annotate_stream_loss(stop_code: str, stop_text: str,
                         last_heard_rms: float, silence_threshold: float,
                         last_text: str = "") -> str:
    """断流收尾时，补一句「这场是不是被掐断的」（DEBT-012）。

    ## 判据（2026-12-01 修正，见 `classify_stream_end` 的实测数据）

    1. `user_stop` / `silence_timeout` / `stream_ended` → **原样返回**。
       用户主动停止是他自己判定「够了」，这类场次本来就没有下播话术，
       不该被当成截断，也不该被追问「主播是不是还在播」。
    2. `stream_ended_404` / `auth_expired_403`（服务端掐断）：
       - 末句是道别 → 正常收工，不加提示
       - 末句不像道别 → 补「末句不完整，疑似被掐断」
       - 没有末句 → 退回 RMS 判据，但文案降级为「无法判断」，
         只描述观察到的事实（测到过声音），不给行动建议。
         宁可少说，不要编一句看起来严谨的猜测。
    """
    if stop_code not in ("stream_ended_404", "auth_expired_403"):
        return stop_text

    verdict = classify_stream_end(last_text)
    if verdict == "farewell":
        return stop_text
    if verdict == "truncated":
        return (
            f"{stop_text}；末句不完整（「{(last_text or '').strip()[-30:]}」），"
            "疑似话没说完就被掐断 —— 建议回微信确认是否还在播"
        )
    # unknown：没有末句可判。只在真的测到过声音时描述这个事实。
    if last_heard_rms < silence_threshold:
        return stop_text
    return (
        f"{stop_text}；断流前测到过声音（RMS {last_heard_rms:.4f}），"
        "但本次没有可判断的末句，无法区分正常下播与中途断流"
    )


def _is_nonempty_audio(path: Path | str | None) -> bool:
    """文件存在且超过 WAV 头长度（44 字节），才算"有有效音频"。"""
    if not path:
        return False
    try:
        p = Path(path)
        return p.is_file() and p.stat().st_size > 44
    except OSError:
        return False


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _attach_digest_quality(runner, job_id: str, doc: dict, json_p: Path,
                           md_text: str, digest_stats: dict | None = None) -> dict:
    """把 AI 要点的结构体检结果写进 `meta.digest_quality` 并落盘。

    与 `meta.quality`（逐字稿自检）分工不同：那个看正文有没有繁简/幻觉，
    这个看**总结有没有敷衍**（缺章节、长度比异常、数字回验不上）。

    `digest_stats` 是 `meta.text.digest`（LLM 侧统计）。**必须传**：
    不传的话自检就看不到截断信号，真截断也会打绿勾
    （2026-12-01 在任务 `20261201_080110_3da839` 上实测）。

    纯本地计算、毫秒级、只报告不改写 —— 失败了也不能影响产物，
    所以整体包在 try 里：自检本身出错不该让一场两小时的转写白跑。
    """
    from . import digestcheck

    try:
        rep = digestcheck.check_digest(md_text, digest_stats=digest_stats)
        meta = rep.to_meta()
        doc.setdefault("meta", {})["digest_quality"] = meta
        if json_p and Path(json_p).exists():
            _atomic_write_json(Path(json_p), doc)
        runner._append_log(job_id, rep.summary())
        for _n in rep.unverified_numbers[:5]:
            runner._append_log(job_id, f"  [数字待核] {_n}（逐字稿中未找到）")
        for _n in rep.stitched_numbers[:5]:
            runner._append_log(
                job_id, f"  [跨段拼接] {_n}（相邻段落首尾数字拼成，原文不存在）")
        return meta
    except Exception as exc:  # noqa: BLE001
        try:
            runner._append_log(job_id, f"要点自检跳过：{str(exc)[:100]}")
        except Exception:  # noqa: BLE001
            pass
        return {}


def _resolve_draft_api_key(draft: str | None, saved: str) -> str:
    """测试类请求的 API Key 解析：空值或掩码一律回落到已保存的真实 Key。

    前端 Key 输入框永远是空的（只把掩码放在 placeholder 里），旧调用方也可能
    直接把 `sk-a****bcd` 这样的掩码回传。这两种情况都不能当作新 Key 使用：
    - 空串 → 用户没改 Key，用已保存的；
    - 含 `****` → 掩码不是凭据，用已保存的；
    - 其余非空值 → 本次测试用的草稿 Key（**不落盘**）。
    """
    if draft is None:
        return saved
    value = str(draft).strip()
    if not value or "****" in value:
        return saved
    return value


def _normalize_fallback_models(raw: Any) -> list[str]:
    """把备用模型列表（list 或逗号/换行分隔字符串）规范为去重字符串列表。"""
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = re.split(r"[,;\n，；]+", raw)
    elif isinstance(raw, (list, tuple)):
        parts = [str(x) for x in raw]
    else:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for p in parts:
        s = p.strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


@dataclass
class NasSettings:
    """NAS 运行时可持久化配置。"""

    local_threads: int = 4
    use_lexicon: bool = True
    enable_llm: bool = False
    llm_endpoint: str = ""
    llm_api_key: str = ""
    llm_model: str = DEFAULT_TEXT_MODEL
    llm_reasoning_effort: str = DEFAULT_REASONING_EFFORT
    # ---- 跨场 AI 智能整理分析（insights）独立模型与自动切换 ----
    insights_model: str = ""
    insights_fallback_models: list[str] = field(default_factory=list)
    insights_reasoning_effort: str = DEFAULT_REASONING_EFFORT
    insights_auto_switch: bool = True
    insights_auto_run: bool = False
    auto_transcribe: bool = True
    keep_audio: bool = True
    # ---- 直播静音自动停止（2026-11-23 新增，2026-12-06 改默认值）----
    # 直播结束后流不断（CDN 还挂着），不判停就会一直录到地址过期。
    #
    # 为什么从 40 秒改成 120 秒（2026-12-06 复查最近一周日志的实测）：
    #   任务 `20261204_190756_244f0f` 在 19:20:31 以「连续静音 46 秒」判停，
    #   但末句是「…还有哪一些需要再去冲」，内容正在讲华附/广外的准备，
    #   而且 19:38 重新开录的 `20261204_193852_356e35` 开头是
    #   「情况下的这些路径呢…」—— 明显是同一场直播被切成两段，
    #   中间 18 分钟没有录到，两段却都标成「completed」。
    #   40 秒对「主播喝口水/看评论」的正常停顿太短，而误判的代价是
    #   整段后续内容丢失；多录几十秒静音的代价只是几十 KB 音频。
    #   代价不对称，所以把默认值放宽到 120 秒（界面仍可自行调整）。
    auto_stop_on_silence: bool = True
    silence_stop_seconds: int = 120
    # 阈值沿用本地实测：16k mono 归一化 float 的 RMS < 0.002 算静音
    silence_rms_threshold: float = 0.002
    # ---- 磁盘保留策略（2026-11-23 新增）----
    # **默认 0 = 不自动删**（对立性审查 C2 修订）。
    #
    # 原设计默认 30 天，理由是"一场 2 小时直播音频约 220MB，每天一场 6.6GB/月"。
    # 但"新装即生效、第 31 天自动删、不可撤销、无回收站"是不可接受的默认值：
    # 删除是破坏性的，必须由人显式开启并知道后果。
    # 需要自动清理时在网页「⚙ 设置」里填天数即可，或设环境变量 WXLIVE_RETENTION_DAYS。
    retention_days: int = 0
    # 是否连逐字稿一起清。默认 False：文字体积小、价值高，只清音频就够了。
    cleanup_delete_transcripts: bool = False
    # 自动清理的检查间隔（小时）。默认 24 = 每天一次。
    cleanup_interval_hours: int = 24
    # ---- 录制上限（对立性审查 H2）----
    # 永不结束且有声音的流会无限增长，磁盘写满后转写/日志/jobs.json 全挂。
    # 0 = 不限制。默认 8 小时：比常见直播长得多，但能兜住异常。
    max_record_hours: int = 8
    # 单个任务音频上限（GB）。0 = 不限制。8h@16k mono ≈ 0.88GB，留足余量。
    max_record_gb: int = 2
    # ---- 最短录制保护（2026-11-23 新增）----
    # 开播前 N 秒内即使出现连续静音（如主播调试设备、短暂离开）也不自动停录。
    # 默认 300 秒（5 分钟）；0 = 不保护。
    min_record_seconds: int = 300
    # ---- AI 自动识别直播名称 ----
    # 当任务名称未填（或仅为 orig_xxx_orig / 直播_时间戳 等占位符）且启用了 LLM 时，
    # 转写整理完成后自动用 AI 从内容/要点中提炼一场好记的标题。
    auto_title: bool = True

    @classmethod
    def from_env(cls) -> NasSettings:
        endpoint = os.environ.get("WXLIVE_LLM_ENDPOINT", "").strip()
        api_key = os.environ.get("WXLIVE_LLM_API_KEY", "").strip()
        model = os.environ.get("WXLIVE_LLM_MODEL", "").strip() or DEFAULT_TEXT_MODEL
        effort_raw = os.environ.get("WXLIVE_LLM_EFFORT", "").strip() or DEFAULT_REASONING_EFFORT
        try:
            effort = validate_reasoning_effort(effort_raw)
        except ValueError:
            effort = DEFAULT_REASONING_EFFORT
        threads = max(1, min(16, int(os.environ.get("WXLIVE_LOCAL_THREADS", "4") or 4)))
        enable_env = os.environ.get("WXLIVE_ENABLE_LLM", "").strip().lower()
        if enable_env in ("1", "true", "yes", "on"):
            enable_llm = True
        elif enable_env in ("0", "false", "no", "off"):
            enable_llm = False
        else:
            enable_llm = bool(endpoint and api_key)
        # 环境变量未设置时保持 0（不自动删）——见 NasSettings.retention_days 注释
        try:
            retention = int(os.environ.get("WXLIVE_RETENTION_DAYS", "0") or 0)
        except ValueError:
            retention = 0
        try:
            cleanup_hours = int(os.environ.get("WXLIVE_CLEANUP_INTERVAL_HOURS", "24") or 24)
        except ValueError:
            cleanup_hours = 24
        try:
            silence_secs = int(os.environ.get("WXLIVE_SILENCE_STOP_SECONDS", "40") or 40)
        except ValueError:
            silence_secs = 40
        silence_env = os.environ.get("WXLIVE_AUTO_STOP_ON_SILENCE", "").strip().lower()
        if silence_env in ("0", "false", "no", "off"):
            auto_stop_silence = False
        elif silence_env in ("1", "true", "yes", "on"):
            auto_stop_silence = True
        else:
            auto_stop_silence = True
        try:
            max_hours = int(os.environ.get("WXLIVE_MAX_RECORD_HOURS", "8") or 8)
        except ValueError:
            max_hours = 8
        try:
            max_gb = int(os.environ.get("WXLIVE_MAX_RECORD_GB", "2") or 2)
        except ValueError:
            max_gb = 2
        try:
            min_secs = int(os.environ.get("WXLIVE_MIN_RECORD_SECONDS", "300") or 300)
        except ValueError:
            min_secs = 300
        auto_title_env = os.environ.get("WXLIVE_AUTO_TITLE", "").strip().lower()
        auto_title = auto_title_env not in ("0", "false", "no", "off")
        ins_model = os.environ.get("WXLIVE_INSIGHTS_LLM_MODEL", "").strip()
        ins_fallbacks = _normalize_fallback_models(
            os.environ.get("WXLIVE_INSIGHTS_FALLBACK_MODELS", "")
        )
        ins_effort_raw = (
            os.environ.get("WXLIVE_INSIGHTS_LLM_EFFORT", "").strip()
            or effort
        )
        try:
            ins_effort = validate_reasoning_effort(ins_effort_raw)
        except ValueError:
            ins_effort = DEFAULT_REASONING_EFFORT
        ins_switch_env = os.environ.get("WXLIVE_INSIGHTS_AUTO_SWITCH", "").strip().lower()
        ins_auto_switch = ins_switch_env not in ("0", "false", "no", "off")
        ins_run_env = os.environ.get("WXLIVE_INSIGHTS_AUTO_RUN", "").strip().lower()
        ins_auto_run = ins_run_env in ("1", "true", "yes", "on")
        return cls(
            local_threads=threads,
            use_lexicon=True,
            enable_llm=enable_llm,
            llm_endpoint=endpoint,
            llm_api_key=api_key,
            llm_model=model,
            llm_reasoning_effort=effort,
            insights_model=ins_model,
            insights_fallback_models=ins_fallbacks,
            insights_reasoning_effort=ins_effort,
            insights_auto_switch=ins_auto_switch,
            insights_auto_run=ins_auto_run,
            auto_transcribe=True,
            keep_audio=True,
            auto_stop_on_silence=auto_stop_silence,
            silence_stop_seconds=max(10, silence_secs),
            retention_days=max(0, retention),
            cleanup_interval_hours=max(1, cleanup_hours),
            max_record_hours=max(0, max_hours),
            max_record_gb=max(0, max_gb),
            min_record_seconds=max(0, min_secs),
            auto_title=auto_title,
        )

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "local_threads": self.local_threads,
            "use_lexicon": self.use_lexicon,
            "enable_llm": self.enable_llm,
            "llm_endpoint": self.llm_endpoint,
            "llm_api_key_masked": _mask_secret(self.llm_api_key),
            "has_api_key": bool(self.llm_api_key),
            "llm_model": self.llm_model,
            "llm_reasoning_effort": self.llm_reasoning_effort,
            "insights_model": self.insights_model,
            "insights_fallback_models": list(self.insights_fallback_models),
            "insights_reasoning_effort": self.insights_reasoning_effort,
            "insights_auto_switch": self.insights_auto_switch,
            "insights_auto_run": self.insights_auto_run,
            "auto_transcribe": self.auto_transcribe,
            "keep_audio": self.keep_audio,
            "auto_stop_on_silence": self.auto_stop_on_silence,
            "silence_stop_seconds": self.silence_stop_seconds,
            "silence_rms_threshold": self.silence_rms_threshold,
            "retention_days": self.retention_days,
            "cleanup_delete_transcripts": self.cleanup_delete_transcripts,
            "cleanup_interval_hours": self.cleanup_interval_hours,
            "max_record_hours": self.max_record_hours,
            "max_record_gb": self.max_record_gb,
            "min_record_seconds": self.min_record_seconds,
            "auto_title": self.auto_title,
        }


class NasJobRunner:
    """管理拉流录制、媒体上传、SenseVoice 转写队列与可选 LLM 后处理。"""

    def __init__(
        self,
        data_dir: Path | str | None = None,
        engine_factory: Callable[[int, bool], Any] | None = None,
    ) -> None:
        self.data_dir = Path(data_dir) if data_dir else Path(OUTPUT_DIR)
        self.recordings_dir = self.data_dir / "recordings"
        self.transcripts_dir = self.data_dir / "transcripts"
        self.jobs_path = self.data_dir / "jobs.json"
        self.settings_path = self.data_dir / "settings.json"

        self.recordings_dir.mkdir(parents=True, exist_ok=True)
        self.transcripts_dir.mkdir(parents=True, exist_ok=True)

        self._lock = threading.RLock()
        self._engine_lock = threading.Lock()
        self._engine: Any = None
        self._engine_key: tuple[int, bool] | None = None
        self._engine_factory = engine_factory

        self._settings = self._load_settings()
        # 这两个字段由 _load_jobs 写入，必须在调用前先定义
        self._jobs_load_error: str = ""
        self._jobs_load_skipped: int = 0
        self._jobs: dict[str, dict[str, Any]] = self._load_jobs()
        self._recorders: dict[str, StreamRecorder] = {}
        self._stop_overrides: dict[str, bool] = {}

        self._asr_queue: queue.Queue[str | None] = queue.Queue()
        self._shutdown_event = threading.Event()
        self._worker = threading.Thread(
            target=self._worker_loop, daemon=True, name="nas-asr-worker"
        )
        self._worker.start()

        # 服务重启前未跑完的转写，音频还在就自动接上（_load_jobs 已判过有效性）
        for resume_id in self._resume_queue:
            self._asr_queue.put(resume_id)

        # 保留策略状态（供 UI 展示"上次清理时间/释放了多少"）
        self._last_cleanup: dict[str, Any] = {}
        self._cleanup_thread: threading.Thread | None = None
        self._on_job_completed: Any = None
        self._start_cleanup_loop()

    def set_on_job_completed(self, callback: Any) -> None:
        """注册单场转写完成后的异步钩子（供 insights 增量入库订阅，解耦录制主链路）。"""
        self._on_job_completed = callback

    # ---------------- 配置持久化 ----------------

    def _load_settings(self) -> NasSettings:
        cfg = NasSettings.from_env()
        if not self.settings_path.exists():
            return cfg
        try:
            raw = json.loads(self.settings_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for key in (
                    "local_threads", "use_lexicon", "enable_llm",
                    "llm_endpoint", "llm_api_key", "llm_model",
                    "llm_reasoning_effort", "auto_transcribe", "keep_audio",
                    "auto_title",
                    "insights_model", "insights_reasoning_effort",
                    "insights_auto_switch", "insights_auto_run",
                    "retention_days", "cleanup_delete_transcripts",
                    "cleanup_interval_hours",
                    "auto_stop_on_silence", "silence_stop_seconds",
                    "silence_rms_threshold",
                    "max_record_hours", "max_record_gb", "min_record_seconds",
                ):
                    if key in raw and raw[key] is not None:
                        setattr(cfg, key, raw[key])
                if "insights_fallback_models" in raw and raw["insights_fallback_models"] is not None:
                    cfg.insights_fallback_models = _normalize_fallback_models(
                        raw["insights_fallback_models"]
                    )
                cfg.local_threads = max(1, min(16, int(cfg.local_threads)))
                try:
                    cfg.llm_reasoning_effort = validate_reasoning_effort(cfg.llm_reasoning_effort)
                except ValueError:
                    cfg.llm_reasoning_effort = DEFAULT_REASONING_EFFORT
                try:
                    cfg.insights_reasoning_effort = validate_reasoning_effort(
                        cfg.insights_reasoning_effort
                    )
                except ValueError:
                    cfg.insights_reasoning_effort = DEFAULT_REASONING_EFFORT
                cfg.retention_days = max(0, int(cfg.retention_days))
                cfg.cleanup_interval_hours = max(1, int(cfg.cleanup_interval_hours))
                cfg.silence_stop_seconds = max(10, int(cfg.silence_stop_seconds))
                cfg.silence_rms_threshold = max(0.0, float(cfg.silence_rms_threshold))
                cfg.min_record_seconds = max(0, int(cfg.min_record_seconds))
        except Exception:
            pass
        return cfg

    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            return self._settings.to_public_dict()

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            s = self._settings
            if "local_threads" in patch and patch["local_threads"] is not None:
                s.local_threads = max(1, min(16, int(patch["local_threads"])))
            for bool_key in ("use_lexicon", "enable_llm", "auto_transcribe",
                             "keep_audio", "cleanup_delete_transcripts",
                             "auto_stop_on_silence", "auto_title",
                             "insights_auto_switch", "insights_auto_run"):
                if bool_key in patch and patch[bool_key] is not None:
                    setattr(s, bool_key, bool(patch[bool_key]))
            if "retention_days" in patch and patch["retention_days"] is not None:
                s.retention_days = max(0, int(patch["retention_days"]))
            if "cleanup_interval_hours" in patch and patch["cleanup_interval_hours"] is not None:
                s.cleanup_interval_hours = max(1, int(patch["cleanup_interval_hours"]))
            if "silence_stop_seconds" in patch and patch["silence_stop_seconds"] is not None:
                # 下限 10 秒：比说话的自然停顿还短的话会频繁误判
                s.silence_stop_seconds = max(10, int(patch["silence_stop_seconds"]))
            if "silence_rms_threshold" in patch and patch["silence_rms_threshold"] is not None:
                # 下限钳到 1e-6：0 会让 rms>=0 恒真，静音永不累计，
                # 自动停止静默失效（对立性审查 M9）
                v = float(patch["silence_rms_threshold"])
                s.silence_rms_threshold = min(0.05, max(1e-6, v))
            if "max_record_hours" in patch and patch["max_record_hours"] is not None:
                s.max_record_hours = max(0, int(patch["max_record_hours"]))
            if "max_record_gb" in patch and patch["max_record_gb"] is not None:
                s.max_record_gb = max(0, int(patch["max_record_gb"]))
            if "min_record_seconds" in patch and patch["min_record_seconds"] is not None:
                s.min_record_seconds = max(0, int(patch["min_record_seconds"]))
            if "llm_endpoint" in patch and patch["llm_endpoint"] is not None:
                s.llm_endpoint = str(patch["llm_endpoint"]).strip()
            if "llm_model" in patch and patch["llm_model"] is not None:
                val = str(patch["llm_model"]).strip()
                if val:
                    s.llm_model = val
            if "llm_reasoning_effort" in patch and patch["llm_reasoning_effort"] is not None:
                s.llm_reasoning_effort = validate_reasoning_effort(str(patch["llm_reasoning_effort"]))
            if "insights_model" in patch and patch["insights_model"] is not None:
                s.insights_model = str(patch["insights_model"]).strip()
            if "insights_fallback_models" in patch and patch["insights_fallback_models"] is not None:
                s.insights_fallback_models = _normalize_fallback_models(
                    patch["insights_fallback_models"]
                )
            if "insights_reasoning_effort" in patch and patch["insights_reasoning_effort"] is not None:
                s.insights_reasoning_effort = validate_reasoning_effort(
                    str(patch["insights_reasoning_effort"])
                )
            if patch.get("clear_api_key"):
                s.llm_api_key = ""
            elif "llm_api_key" in patch and patch["llm_api_key"] is not None:
                new_key = str(patch["llm_api_key"]).strip()
                if new_key and "****" not in new_key:
                    s.llm_api_key = new_key
            _atomic_write_json(self.settings_path, asdict(s))
            started_cleanup = s.retention_days > 0
            needs_start = started_cleanup and (
                self._cleanup_thread is None or not self._cleanup_thread.is_alive()
            )

        # 锁外启动线程：_start_cleanup_loop 自己会再加锁判重
        if needs_start:
            self._start_cleanup_loop()
        return self.get_settings()

    def test_llm(
        self,
        *,
        endpoint: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        effort: str | None = None,
    ) -> dict[str, Any]:
        """测试文本模型连通性。

        所有参数都是**可选草稿**：传入时只用于本次探测，不写回 settings.json。
        不传任何参数时行为与旧接口完全一致（读取已保存配置），保证旧调用兼容。
        """
        with self._lock:
            endpoint = (endpoint if endpoint is not None
                        else self._settings.llm_endpoint).strip()
            api_key = _resolve_draft_api_key(api_key, self._settings.llm_api_key.strip())
            model = (model or "").strip() or self._settings.llm_model.strip() or DEFAULT_TEXT_MODEL
            effort = effort or self._settings.llm_reasoning_effort
        try:
            effort = validate_reasoning_effort(str(effort))
        except ValueError:
            effort = DEFAULT_REASONING_EFFORT
        if not endpoint:
            return {"ok": False, "error": "未配置 LLM Endpoint"}
        t0 = time.monotonic()
        try:
            reply = postprocess._call(
                model=model,
                prompt="只回复 OK 两个字即可。",
                endpoint=endpoint,
                api_key=api_key,
                max_tokens=64,
                timeout=30,
                reasoning_effort=effort,
            )
            return {
                "ok": True,
                "seconds": round(time.monotonic() - t0, 2),
                "reply": reply[:80],
                "model": model,
            }
        except Exception as e:  # noqa: BLE001
            return {
                "ok": False,
                "seconds": round(time.monotonic() - t0, 2),
                "error": str(e)[:200],
            }

    def get_insights_llm_config(self) -> dict[str, Any]:
        """返回跨场 AI 智能分析使用的完整 LLM 参数（内部调用，含真实 Key，绝不透传前端）。"""
        with self._lock:
            s = self._settings
            primary = s.insights_model.strip() or s.llm_model.strip() or DEFAULT_TEXT_MODEL
            fallbacks = [m for m in s.insights_fallback_models if m and m != primary]
            return {
                "endpoint": s.llm_endpoint.strip(),
                "api_key": s.llm_api_key.strip(),
                "model": primary,
                "fallback_models": fallbacks,
                "effort": s.insights_reasoning_effort or s.llm_reasoning_effort or DEFAULT_REASONING_EFFORT,
                "auto_switch": bool(s.insights_auto_switch),
                "auto_run": bool(s.insights_auto_run),
            }

    def list_llm_models(
        self,
        *,
        endpoint: str | None = None,
        api_key: str | None = None,
    ) -> dict[str, Any]:
        """从已配置的 OpenAI 兼容网关拉取可用模型列表（`/v1/models`）。

        `endpoint` / `api_key` 是可选的**探测草稿**，不会写回配置；不传时沿用
        已保存配置，保持旧调用兼容。
        """
        import urllib.request

        with self._lock:
            endpoint = (endpoint if endpoint is not None
                        else self._settings.llm_endpoint).strip()
            api_key = _resolve_draft_api_key(api_key, self._settings.llm_api_key.strip())
        if not endpoint:
            return {"ok": False, "models": [], "error": "未配置 LLM Endpoint"}
        base = endpoint.rstrip("/")
        if base.endswith("/chat/completions"):
            models_url = base[: -len("/chat/completions")] + "/models"
        elif base.endswith("/v1"):
            models_url = base + "/models"
        else:
            models_url = base + "/models"

        headers = {"Accept": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        t0 = time.monotonic()
        try:
            req = urllib.request.Request(models_url, headers=headers)
            with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310
                payload = json.loads(r.read().decode("utf-8", errors="replace"))
            items = payload.get("data") if isinstance(payload, dict) else payload
            ids: list[str] = []
            seen: set[str] = set()
            if isinstance(items, list):
                for item in items:
                    mid = str(item.get("id") if isinstance(item, dict) else item or "").strip()
                    if mid and mid not in seen:
                        seen.add(mid)
                        ids.append(mid)
            return {
                "ok": True,
                "models": ids,
                "count": len(ids),
                "seconds": round(time.monotonic() - t0, 2),
                "models_url": models_url,
            }
        except Exception as e:  # noqa: BLE001
            return {
                "ok": False,
                "models": [],
                "count": 0,
                "seconds": round(time.monotonic() - t0, 2),
                "error": str(e)[:200],
            }

    def test_insights_llm(
        self,
        *,
        endpoint: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        fallback_models: list[str] | str | None = None,
        effort: str | None = None,
        auto_switch: bool | None = None,
    ) -> dict[str, Any]:
        """逐个探测跨场分析模型链（主模型 + 备用模型），返回可用状态与首选健康模型。

        参数均为可选**探测草稿**：只影响本次探测，不写回 settings.json。
        不传参数时读取已保存配置，保持旧调用兼容。

        **自动切换开启但没有备用模型时，只探测主模型** —— 不会凭空补一个
        备用模型；返回值用 `fallback_count=0` 让页面如实显示“无备用”。
        """
        cfg = self.get_insights_llm_config()
        if endpoint is not None:
            cfg["endpoint"] = str(endpoint).strip()
        if api_key is not None:
            cfg["api_key"] = _resolve_draft_api_key(api_key, cfg.get("api_key", ""))
        if model is not None and str(model).strip():
            cfg["model"] = str(model).strip()
        if fallback_models is not None:
            cfg["fallback_models"] = _normalize_fallback_models(fallback_models)
        if effort is not None:
            try:
                cfg["effort"] = validate_reasoning_effort(str(effort))
            except ValueError:
                pass
        if auto_switch is not None:
            cfg["auto_switch"] = bool(auto_switch)

        endpoint = cfg["endpoint"]
        if not endpoint:
            return {
                "ok": False,
                "error": "未配置 LLM Endpoint",
                "results": [],
                "auto_switch": bool(cfg.get("auto_switch")),
                "fallback_count": 0,
            }
        primary = cfg["model"]
        fallbacks = [
            m for m in cfg.get("fallback_models") or [] if m and m != primary
        ]
        candidates = [primary] + (fallbacks if cfg.get("auto_switch") else [])
        results: list[dict[str, Any]] = []
        healthy_model = ""
        for idx, mdl in enumerate(candidates):
            t0 = time.monotonic()
            role = "主模型" if idx == 0 else f"备用#{idx}"
            try:
                reply = postprocess._call(
                    model=mdl,
                    prompt="只回复 OK 两个字即可。",
                    endpoint=endpoint,
                    api_key=cfg["api_key"],
                    max_tokens=64,
                    timeout=25,
                    reasoning_effort=cfg["effort"],
                )
                results.append({
                    "model": mdl,
                    "role": role,
                    "ok": True,
                    "seconds": round(time.monotonic() - t0, 2),
                    "reply": reply[:60],
                })
                if not healthy_model:
                    healthy_model = mdl
            except Exception as e:  # noqa: BLE001
                results.append({
                    "model": mdl,
                    "role": role,
                    "ok": False,
                    "seconds": round(time.monotonic() - t0, 2),
                    "error": str(e)[:160],
                })
        return {
            "ok": bool(healthy_model),
            "healthy_model": healthy_model,
            "auto_switch": bool(cfg.get("auto_switch")),
            "fallback_count": len(fallbacks),
            "results": results,
        }

    # ---------------- 任务存储 ----------------

    def _load_jobs(self) -> dict[str, dict[str, Any]]:
        """加载任务表。**逐条容错**，绝不因单条畸形而丢掉整份。

        ## 为什么必须逐条容错（2026-11-23 对立性审查 C1）

        旧实现是 `for j in raw.values(): j.get(...)`，只要有**一条**不是 dict
        （JSON 手改出错、外部工具写坏、磁盘半写），`AttributeError` 就会被外层
        `except Exception: return {}` 吞掉 —— 整份任务表变成空字典。

        后果是链式的、灾难性的：
        1. `referenced_audio` 为空 → 清理时所有老音频都被当"孤儿"
        2. 下一次任何 `_save_jobs` 会把空表**写回磁盘**，原始记录永久消失
        3. 启动 60 秒后自动清理线程真删，全程无人确认

        实测复现：`{"j1":{正常}, "j2":"oops"}` → 加载后 jobs 为空 →
        健康任务的 100 天前录音被列入待删清单。

        所以这里改成：坏条目单独跳过并计数，好的照常加载。
        并且把"是否发生过损坏"记在 `self._jobs_load_error` 上，
        供清理逻辑做二次保护（损坏时拒绝真删）。
        """
        self._jobs_load_error = ""
        self._jobs_load_skipped = 0
        # 启动后要自动重新入队的任务（仍有有效音频的 queued/transcribing）
        self._resume_queue: list[str] = []

        if not self.jobs_path.exists():
            return {}
        try:
            raw = json.loads(self.jobs_path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            self._jobs_load_error = f"{type(exc).__name__}: {exc}"[:300]
            return {}
        if not isinstance(raw, dict):
            self._jobs_load_error = f"jobs.json 顶层不是对象，而是 {type(raw).__name__}"
            return {}

        good: dict[str, dict[str, Any]] = {}
        bad_keys: list[str] = []
        changed = False

        for key, job in raw.items():
            if not isinstance(job, dict):
                bad_keys.append(str(key))
                continue
            # 逐字段容错：status 读不出来也不能拖垮整条
            try:
                status = job.get("status")
            except Exception:  # noqa: BLE001
                bad_keys.append(str(key))
                continue
            if status in ACTIVE_STATUSES:
                # 重启后的恢复策略：
                #   recording    → 流连接已随进程消失，无法续录，标 failed 并保留音频
                #   queued/transcribing → 音频文件还在，自动重新排队（无人值守场景
                #                          升级/重启后不必人工逐个点"重新转写"）
                #   converting/postprocessing → 标 interrupted，产物需人工确认重跑
                if status in ("queued", "transcribing"):
                    if _is_nonempty_audio(job.get("audio_path")):
                        job["status"] = "queued"
                        job["error"] = ""
                        job["progress_pct"] = 0.0
                        self._resume_queue.append(str(key))
                        note = "服务重启，检测到有效音频，已自动重新加入转写队列"
                    else:
                        job["status"] = "failed"
                        job["error"] = "服务重启，且找不到有效音频文件，无法继续转写"
                        job["truncated"] = True
                        note = "服务重启，音频缺失，任务标记为 failed"
                elif status == "recording":
                    job["status"] = "failed"
                    job["error"] = "服务重启，录制已中断（音频可能不完整，可点击重新转写）"
                    job["stop_reason"] = job.get("stop_reason") or "service_restart"
                    job["stop_reason_text"] = (
                        job.get("stop_reason_text") or "服务重启，录制中断")
                    job["truncated"] = True
                    note = "服务重启，录制中断，状态恢复为 failed"
                else:
                    job["status"] = "interrupted"
                    job["error"] = "服务重启，任务已中断（可点击重新转写或重跑 AI 整理）"
                    note = "服务重启，状态恢复为 interrupted"
                try:
                    job.setdefault("logs", []).append(
                        f"[{time.strftime('%H:%M:%S')}] {note}"
                    )
                except Exception:  # noqa: BLE001
                    job["logs"] = []
                changed = True
            if not isinstance(job.get("logs"), list):
                job["logs"] = []
            # id 缺失时用 key 补上，否则后续按 job_id 索引会失效
            if not job.get("id"):
                job["id"] = str(key)
            good[str(key)] = job

        if bad_keys:
            self._jobs_load_skipped = len(bad_keys)
            self._jobs_load_error = (
                f"{len(bad_keys)} 条任务记录格式非法已跳过："
                + "、".join(bad_keys[:5])
            )
            # 把坏条目另存一份，避免被 _save_jobs 覆盖后彻底丢失
            try:
                _atomic_write_json(
                    self.data_dir / "jobs.corrupt.json",
                    {k: raw.get(k) for k in bad_keys},
                )
            except Exception:  # noqa: BLE001
                pass

        if changed:
            try:
                _atomic_write_json(self.jobs_path, good)
            except Exception:  # noqa: BLE001
                pass
        return good

    def _save_jobs(self) -> None:
        with self._lock:
            # 加载失败或有过损坏时，仍然允许保存（否则新任务无法落盘），
            # 但清理逻辑会自己拒绝真删 —— 见 run_cleanup 的保护。
            _atomic_write_json(self.jobs_path, self._jobs)

    def _append_log(self, job_id: str, msg: str) -> None:
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            logs = job.setdefault("logs", [])
            logs.append(line)
            if len(logs) > 200:
                del logs[:-200]
            job["updated_at"] = time.time()

    def _update_job(self, job_id: str, persist: bool = True, **fields: Any) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return None
            job.update(fields)
            job["updated_at"] = time.time()
            snap = dict(job)
        if persist:
            self._save_jobs()
        return snap

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            items = [self._serialize_job(j) for j in self._jobs.values()]
        items.sort(key=lambda x: x.get("created_at", 0), reverse=True)
        return items

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            j = self._jobs.get(job_id)
            return self._serialize_job(j) if j else None

    def _serialize_job(self, j: dict[str, Any]) -> dict[str, Any]:
        out = dict(j)
        audio_p = Path(out["audio_path"]) if out.get("audio_path") else None
        if audio_p and audio_p.exists():
            try:
                size = audio_p.stat().st_size
                out["audio_bytes"] = size
                if out.get("status") == "recording":
                    out["audio_seconds"] = round(max(0, size - 44) / 32000.0, 1)
            except OSError:
                pass
        out["has_md"] = bool(out.get("md_path") and Path(out["md_path"]).exists())
        out["has_json"] = bool(out.get("json_path") and Path(out["json_path"]).exists())
        out["has_audio"] = bool(audio_p and audio_p.exists())
        # 不对外暴露完整流签名 URL（可能含认证参数）
        if out.get("source_url"):
            u = str(out["source_url"])
            out["source_url_preview"] = u[:80] + ("…" if len(u) > 80 else "")
            out.pop("source_url", None)
        return out

    # ---------------- 引擎管理 ----------------

    def _get_engine(self):
        with self._lock:
            threads = self._settings.local_threads
            use_lexicon = self._settings.use_lexicon
        key = (threads, use_lexicon)
        with self._engine_lock:
            if self._engine is not None and self._engine_key == key:
                return self._engine
            if self._engine_factory is not None:
                self._engine = self._engine_factory(threads, use_lexicon)
            else:
                from .sensevoice import SenseVoiceTranscriber

                if use_lexicon:
                    lexicon.apply_loaded(lexicon.load(None))
                self._engine = SenseVoiceTranscriber(
                    num_threads=threads,
                    language="auto",
                    correct_after=use_lexicon,
                )
            self._engine_key = key
            return self._engine

    def engine_loaded(self) -> bool:
        with self._engine_lock:
            return self._engine is not None

    # ---------------- 流录制任务 ----------------

    def start_stream_job(
        self,
        url: str,
        name: str = "",
        auto_transcribe: bool | None = None,
        decrypt_key: int = 0,
    ) -> dict[str, Any]:
        # 允许直接粘贴微信"下载"按钮复制出来的整条 ffmpeg 命令；
        # 也允许特殊值 "auto"（由调用方先去本机 ffmpeg 进程里找地址）
        clean_url = extract_url(url)
        if not is_url(clean_url):
            raise ValueError(
                "没识别出流地址。可以直接粘贴 URL，"
                "或整条 `ffmpeg -i \"https://...\" -c copy -y x.flv` 命令。"
            )
        if not find_ffmpeg():
            raise RuntimeError("系统未找到 ffmpeg，无法拉流录制")

        with self._lock:
            auto_tx = self._settings.auto_transcribe if auto_transcribe is None else bool(auto_transcribe)

        stamp = time.strftime("%Y%m%d_%H%M%S")
        job_id = f"{stamp}_{uuid.uuid4().hex[:6]}"
        title = (name or "").strip() or f"直播_{stamp}"
        safe = _safe_stem(title, fallback="stream")

        job: dict[str, Any] = {
            "id": job_id,
            "kind": "stream",
            "title": title,
            "status": "recording",
            "source_url": clean_url,
            "created_at": time.time(),
            "updated_at": time.time(),
            "audio_path": "",
            "audio_bytes": 0,
            "audio_seconds": 0.0,
            "md_path": "",
            "json_path": "",
            "progress_pct": 0.0,
            "done_seconds": 0.0,
            "total_seconds": 0.0,
            "sentence_count": 0,
            "changed_count": 0,
            "rtf": 0.0,
            "llm_status": "",
            "error": "",
            # 收尾归因：录制结束后由 _watch_recorder 写入结构化原因
            "stop_reason": "",
            "stop_reason_text": "",
            "truncated": False,
            "source_path": "",
            "auto_transcribe": auto_tx,
            "logs": [],
        }

        if decrypt_key and int(decrypt_key) > 0:
            with self._lock:
                self._jobs[job_id] = job
                self._save_jobs()
            self._append_log(job_id, f"开始下载并解密回放：{title}")
            t = threading.Thread(
                target=self._run_decrypted_vod_job,
                args=(job_id, clean_url, int(decrypt_key), safe),
                daemon=True,
                name=f"vod-{job_id}",
            )
            t.start()
            return self.get_job(job_id) or job

        rec = StreamRecorder(
            clean_url,
            self.recordings_dir,
            name=safe,
            log_cb=lambda m: self._append_log(job_id, m),
        )

        with self._lock:
            self._jobs[job_id] = job
            self._recorders[job_id] = rec
            self._save_jobs()

        # 启动失败必须立刻落到 failed：job 已经持久化为 recording，若异常直接
        # 冒泡，任务会永久卡在"录制中"（清理跳过、删除拒绝、无 API 可清）。
        try:
            rec.start()
        except Exception as exc:  # noqa: BLE001
            err = f"启动拉流录制失败：{exc}"[:300]
            with self._lock:
                self._recorders.pop(job_id, None)
            # 清掉可能已生成的空壳文件（0/44 字节）
            try:
                if rec.out_path and rec.out_path.exists() and rec.out_path.stat().st_size <= 44:
                    rec.out_path.unlink(missing_ok=True)
            except OSError:
                pass
            self._update_job(
                job_id,
                status="failed",
                error=err,
                truncated=True,
                stop_reason="ffmpeg_error",
                stop_reason_text=err,
            )
            self._append_log(job_id, err)
            raise RuntimeError(err) from exc

        if rec.out_path:
            self._update_job(job_id, audio_path=str(rec.out_path))
        self._append_log(job_id, f"开始拉流录制：{title}")

        t = threading.Thread(
            target=self._watch_recorder,
            args=(job_id, rec),
            daemon=True,
            name=f"watch-{job_id}",
        )
        t.start()
        return self.get_job(job_id) or job

    def _run_decrypted_vod_job(
        self,
        job_id: str,
        url: str,
        decrypt_key: int,
        safe: str,
    ) -> None:
        """在 NAS 上直接拉取并解密加密点播/回放 MP4，抽取 16k WAV 后入队转写。"""
        from .sphdecrypt import open_decrypted, probe_encryption

        stamp = time.strftime("%Y%m%d_%H%M%S")
        tmp_mp4 = self.recordings_dir / f"{stamp}_{safe}.mp4.part"
        wav_out = self.recordings_dir / f"{stamp}_{safe}_vod.wav"
        try:
            enc_flag, enc_len = probe_encryption(url, timeout=20)
            key = decrypt_key if enc_flag else 0
            stream = open_decrypted(url, enc_len if enc_flag else 0, key, timeout=60)
            total = 0
            last_log = 0.0
            try:
                with tmp_mp4.open("wb") as f:
                    while not self._shutdown_event.is_set():
                        chunk = stream.read(1 << 20)
                        if not chunk:
                            break
                        f.write(chunk)
                        total += len(chunk)
                        now = time.monotonic()
                        if now - last_log >= 2.0:
                            last_log = now
                            self._update_job(job_id, persist=False, audio_bytes=total)
                            self._append_log(job_id, f"已解密下载 {total / 1048576:.1f} MB…")
            finally:
                stream.close()

            if self._shutdown_event.is_set():
                self._update_job(job_id, status="interrupted", error="服务正在关闭")
                return
            if total == 0:
                raise RuntimeError("下载到 0 字节（地址可能已过期）")

            self._append_log(job_id, f"下载完成（{total / 1048576:.1f} MB），开始抽取 16k 音频…")
            self._update_job(job_id, status="converting", audio_bytes=total)
            ff = find_ffmpeg()
            if not ff:
                raise RuntimeError("系统未找到 ffmpeg")
            cmd = [
                ff, "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(tmp_mp4),
                "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
                str(wav_out),
            ]
            r = winproc.run(cmd, capture_output=True, text=True, timeout=1800)
            if r.returncode != 0 or not wav_out.exists() or wav_out.stat().st_size <= 44:
                err = (r.stderr or "ffmpeg 抽音频失败").strip()[:200]
                raise RuntimeError(err)

            size = wav_out.stat().st_size
            with self._lock:
                job = self._jobs.get(job_id)
                auto_tx = job.get("auto_transcribe", True) if job else True
            if auto_tx and not self._shutdown_event.is_set():
                self._update_job(
                    job_id,
                    status="queued",
                    audio_path=str(wav_out),
                    audio_bytes=size,
                    error="",
                )
                self._append_log(job_id, "已抽取音频并加入转写队列")
                self._asr_queue.put(job_id)
            else:
                self._update_job(
                    job_id,
                    status="recorded",
                    audio_path=str(wav_out),
                    audio_bytes=size,
                )
        except Exception as exc:  # noqa: BLE001
            err = str(exc)[:300] or type(exc).__name__
            self._append_log(job_id, f"加密回放拉取失败：{err}")
            self._update_job(job_id, status="failed", error=err)
        finally:
            tmp_mp4.unlink(missing_ok=True)

    def _watch_recorder(self, job_id: str, rec: StreamRecorder) -> None:
        """监控录制进度，并按静音判停（直播结束后自动收工）。

        静音检测为什么要放在这个循环里而不是单独线程：
        它需要读**正在增长**的 WAV 尾段，与进度更新共用同一个 1 秒节拍，
        分两个线程会各自 stat 一遍文件、还要加锁协调，得不偿失。
        """
        with self._lock:
            auto_stop = self._settings.auto_stop_on_silence
            stop_secs = self._settings.silence_stop_seconds
            rms_thr = self._settings.silence_rms_threshold
            max_hours = self._settings.max_record_hours
            max_gb = self._settings.max_record_gb
            min_secs = self._settings.min_record_seconds

        max_bytes = max_gb * 1024 * 1024 * 1024 if max_gb > 0 else 0
        max_secs = max_hours * 3600 if max_hours > 0 else 0

        monitor = LiveSilenceMonitor(
            silence_rms=rms_thr,
            stop_after_seconds=stop_secs,
            require_sound_before=True,
            min_record_seconds=min_secs,
        )
        # 结构化归因：code 给机读，text 给人读；两者都会持久化到 job
        stop_code = ""
        stop_text = ""
        # 每 3 秒做一次静音采样：块长 0.5s，3 秒窗口能覆盖 6 个块，
        # 既够判静音，又不会因为频繁 seek 拖慢磁盘。
        silence_every = 3.0
        last_silence_check = 0.0
        last_status_log = 0.0
        # 心跳日志单独计时，**不能**与 last_status_log 共用：
        # 静音时 last_status_log 每 30 秒被刷新一次，心跳的 300 秒永远凑不满。
        last_heartbeat_log = 0.0
        last_grow_log = 0.0
        # 静音分析进度（秒）。用绝对位置而不是"上次读到的块"，
        # 这样无论 ffmpeg 的写盘节奏怎么变，都不会漏块或重算。
        analyzed_until = 0.0
        # 最后一次采样测到的 RMS。断流收尾时用它判断「主播是不是还在讲」
        # （DEBT-012）。0.0 表示从没采到过样本，此时不做任何推断。
        last_heard_rms = 0.0
        # 录制结束时**还没有逐字稿**（转写要等录制收工后才开始），
        # 所以这里拿不到末句。留空 → classify_stream_end 返回 "unknown"，
        # 只描述「测到过声音」的事实，不臆断成「主播还在播」。
        # 真正的末句判据在转写完成后由 `_recheck_stream_end()` 补做。
        last_text = ""
        _t0 = time.time()

        while not self._shutdown_event.is_set() and rec.running:
            now = time.time()
            size = 0
            if rec.out_path and rec.out_path.exists():
                try:
                    size = rec.out_path.stat().st_size
                    self._update_job(
                        job_id,
                        persist=False,
                        audio_bytes=size,
                        audio_seconds=round(max(0, size - 44) / 32000.0, 1),
                    )
                except OSError:
                    pass

            # ---- 录制上限（对立性审查 H2）----
            # 永不结束且有声音的流会无限增长；磁盘写满后转写/日志全挂。
            if size > 0 and max_bytes and size >= max_bytes:
                stop_code, stop_text = (
                    "max_record_limit", f"达到单任务体积上限 {max_gb} GB，自动停止")
                self._append_log(job_id, stop_text)
                break
            if max_secs and (now - _t0) >= max_secs:
                stop_code, stop_text = (
                    "max_record_limit", f"达到单任务时长上限 {max_hours} 小时，自动停止")
                self._append_log(job_id, stop_text)
                break

            # ---- 静音判停 ----
            if auto_stop and rec.out_path and size > 44 and \
                    (now - last_silence_check) >= silence_every:
                last_silence_check = now
                audio_elapsed = max(now - _t0, max(0, size - 44) / 32000.0)

                # ---- 从"上次分析到的位置"读到现在 ----
                # 为什么不用 read_tail_window（真机实测 2026-11-23）：
                #   ffmpeg 写 WAV 是每 8 秒落一块、每块刚好 8 秒音频
                #   （实测 7.8s->262144B、16.1s->524288B、24.1s->786432B）。
                #   旧代码每 3 秒读"末尾 4.5 秒"，于是：
                #     · 8 秒周期里只有 1 次读到新数据，另 2 次纯空转
                #     · 4.5 秒窗口只覆盖 8 秒块的一半，另一半永远没被分析
                #   真实后果：一场 150 分钟的直播，静音检测**只成功跑了 3 次**，
                #   判停完全失效，最后靠播放地址 404 才收工，白录 1 小时以上。
                #
                # 改成按位置增量读之后，每块音频都被完整分析一次：
                # 不丢、不重、不空转。合成场景实测 40s 静音在 48s 准确判停。
                audio, sr, chunk_start = read_since(rec.out_path, analyzed_until)
                if audio.size > 0 and sr > 0:
                    verdict = monitor.poll(
                        audio, sr, audio_offset=chunk_start,
                        elapsed_seconds=audio_elapsed,
                    )
                    # 严格按"实际读到的音频"推进，不用文件大小推算，
                    # 免得多算一段还没落盘的区域。
                    analyzed_until = chunk_start + audio.size / float(sr)

                    if verdict.checked:
                        last_heard_rms = verdict.rms
                        if verdict.silent_seconds > 0 and (now - last_status_log) >= 30:
                            last_status_log = now
                            self._append_log(
                                job_id,
                                f"静音监测：连续静音 {verdict.silent_seconds:.0f}s"
                                f"（阈值 {stop_secs}s，RMS {verdict.rms}）",
                            )
                        if verdict.should_stop:
                            stop_code, stop_text = "silence_timeout", verdict.reason
                            self._append_log(job_id, f"自动停止：{verdict.reason}")
                            break

                # audio.size == 0 表示这一轮还没写新块，直接等下一轮。
                # 不算异常、也不推进 analyzed_until —— 否则会跳着漏音频。

            # ---- 心跳日志（放在循环层，不在静音分支里）----
            #
            # 2026-12-01 实测的缺陷：这行原来挂在静音检测的 `elif` 上，
            # 而 `if verdict.checked` 在**有声音时恒为真**，于是 `elif`
            # 是死代码 —— 只要直播有人说话，5 分钟心跳永远不输出。
            #
            # 实机证据：任务 `20261201_210433_aadcef` 录到 1302 秒，
            # `logs` 只有 3 条（全是启动时的）；11-30 那场录了 8913 秒，
            # 全程没有一条「静音监测正常」。界面看起来完全停滞，
            # 人无法判断到底是在正常录还是卡死。
            #
            # 三个修正：
            # 1. 提到循环层，不再依赖 `verdict.checked` 的真假；
            # 2. 放在 `if size > 44` 之外 —— ffmpeg 卡住不写盘时
            #    恰恰最需要这条日志（"文件不再增长"才是要报警的状态）；
            # 3. 用**独立**的 `last_heartbeat_log` 计时。共用
            #    `last_status_log` 会让静音日志把心跳挤掉（静音时
            #    每 30 秒就刷新一次它，心跳的 300 秒永远凑不满）。
            if (now - last_heartbeat_log) >= 300:
                last_heartbeat_log = now
                self._append_log(
                    job_id,
                    f"录制进行中（已分析 {analyzed_until:.0f}s，"
                    f"{size / 1048576:.1f} MB，"
                    f"RMS {last_heard_rms:.4f}）",
                )

            time.sleep(1.0)

        rec.stop()

        # 循环结束但没有任何显式判停 → 进程自己退出了（断流/404/403/网络错误/
        # 崩溃）。这是最容易把"异常中断"伪装成"正常收工"的分支，必须归因。
        # exit_code 在 stop() 之前自然退出时会保留真实退出码。
        if not stop_code and self._shutdown_event.is_set():
            stop_code, stop_text = "service_restart", "服务正在关闭，录制中断"
        if not stop_code:
            stop_code, stop_text = classify_stop_reason(rec, rec.exit_code)
        # 断流收工时补一句「这场是不是被掐断的」（DEBT-012），
        # 判据见 `classify_stream_end` / `annotate_stream_loss` 的注释。
        #
        # 阈值必须从 self._settings 取：`silence_rms_threshold` 是 NasSettings
        # 的字段，NasJobRunner 上并没有这个属性（写错会抛 AttributeError，
        # 被看门狗线程吞掉 → 录制收尾逻辑整段不执行）。
        #
        # 末句内容取自**上一次已落盘的转写**（若有）。断流收尾时通常还没开始
        # 转写，此时 last_text 为空 → 返回 "unknown" → 只描述「测到过声音」
        # 这个事实，不臆断成「主播还在播」。
        stop_text = annotate_stream_loss(
            stop_code, stop_text, last_heard_rms,
            self._settings.silence_rms_threshold, last_text)
        truncated = stop_code not in COMPLETE_STOP_REASONS

        # 末句判据要落到内容上才有意义，但录制刚结束时还没有逐字稿。
        # 把「等转写完成后再判一次」记进 job，供后续 repostprocess 复查：
        # 这样主动停止的场次不会被追问，被掐断的场次也不会漏。
        end_verdict = classify_stream_end(last_text)

        # 必须持久化：容器重启/进程崩溃后要能知道"这场是静音收工还是异常中断"，
        # 否则事后完全无法归因（persist=False 只写内存，重启即丢，实测复现）。
        self._update_job(
            job_id,
            stop_reason=stop_code,
            stop_reason_text=stop_text,
            truncated=truncated,
            persist=True,
        )
        self._append_log(job_id, f"停止原因：{stop_text}（{stop_code}）")

        with self._lock:
            self._recorders.pop(job_id, None)
            override = self._stop_overrides.pop(job_id, None)
            job = self._jobs.get(job_id)
            auto_tx = job.get("auto_transcribe", True) if job else True
            if override is not None:
                auto_tx = override

        out_path = rec.out_path
        if not out_path or not out_path.exists() or out_path.stat().st_size <= 44:
            err_tail = rec.errors[-1] if rec.errors else "未录到有效音频（流地址可能已失效或无音频轨）"
            self._append_log(job_id, f"录制失败：{err_tail}")
            self._update_job(
                job_id, status="failed", error=err_tail, truncated=True,
                stop_reason=stop_code, stop_reason_text=stop_text,
            )
            return

        size = out_path.stat().st_size
        self._append_log(job_id, f"录制结束，文件 {out_path.name}（{size / 1048576:.1f} MB）")
        if auto_tx and not self._shutdown_event.is_set():
            self._update_job(
                job_id,
                status="queued",
                audio_path=str(out_path),
                audio_bytes=size,
                error="",
            )
            self._append_log(job_id, "已自动加入转写队列")
            self._asr_queue.put(job_id)
        else:
            self._update_job(
                job_id,
                status="recorded",
                audio_path=str(out_path),
                audio_bytes=size,
            )

    def stop_stream_job(self, job_id: str, transcribe: bool | None = None) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                raise KeyError(f"任务不存在: {job_id}")
            rec = self._recorders.get(job_id)
            if transcribe is not None:
                self._stop_overrides[job_id] = bool(transcribe)
        if rec is None:
            raise ValueError("该任务当前不在录制中")
        self._append_log(job_id, "收到停止指令，正在收尾 WAV 头…")
        # 标记成"用户主动停止"，让 watcher 的归因分支不会把它算成 ffmpeg 异常
        rec.user_stopped = True
        rec.stop()
        # 给 watcher 一点时间完成状态切换
        for _ in range(25):
            cur = self.get_job(job_id)
            if cur and cur["status"] != "recording":
                return cur
            time.sleep(0.1)
        return self.get_job(job_id) or job

    # ---------------- 上传与已有音频转写 ----------------

    def create_upload_job(
        self,
        filename: str,
        file_obj: IO[bytes],
        name: str = "",
        auto_transcribe: bool = True,
    ) -> dict[str, Any]:
        orig_name = Path(filename or "audio.wav").name
        ext = Path(orig_name).suffix.lower()
        if ext not in SUPPORTED_MEDIA_EXTS:
            raise ValueError(
                f"不支持的媒体格式 {ext or '(无扩展名)'}，支持：{', '.join(sorted(SUPPORTED_MEDIA_EXTS))}"
            )

        stamp = time.strftime("%Y%m%d_%H%M%S")
        job_id = f"{stamp}_{uuid.uuid4().hex[:6]}"
        title = (name or "").strip() or Path(orig_name).stem or f"音频_{stamp}"
        safe = _safe_stem(title, fallback="upload")
        dest = self.recordings_dir / f"{stamp}_{safe}{ext}"

        with dest.open("wb") as out:
            shutil.copyfileobj(file_obj, out, length=1024 * 1024)

        size = dest.stat().st_size
        if size == 0:
            dest.unlink(missing_ok=True)
            raise ValueError("上传的文件为空（0 字节）")

        job: dict[str, Any] = {
            "id": job_id,
            "kind": "upload",
            "title": title,
            "status": "queued" if auto_transcribe else "recorded",
            "created_at": time.time(),
            "updated_at": time.time(),
            "audio_path": str(dest),
            "audio_bytes": size,
            "audio_seconds": 0.0,
            "md_path": "",
            "json_path": "",
            "progress_pct": 0.0,
            "done_seconds": 0.0,
            "total_seconds": 0.0,
            "sentence_count": 0,
            "changed_count": 0,
            "rtf": 0.0,
            "llm_status": "",
            "error": "",
            "stop_reason": "",
            "stop_reason_text": "",
            "truncated": False,
            # 上传源文件（转码后指向原始 .mp4/.m4a 等），供保留策略清理
            "source_path": "",
            "auto_transcribe": bool(auto_transcribe),
            "logs": [f"[{time.strftime('%H:%M:%S')}] 已接收上传文件 {dest.name}（{size / 1048576:.1f} MB）"],
        }
        with self._lock:
            self._jobs[job_id] = job
            self._save_jobs()

        if auto_transcribe:
            self._asr_queue.put(job_id)
        return self.get_job(job_id) or job

    def enqueue_transcribe(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                raise KeyError(f"任务不存在: {job_id}")
            if job["status"] in ACTIVE_STATUSES:
                raise ValueError(f"任务当前状态为 {job['status']}，不能重复入队")
            audio_p = Path(job.get("audio_path") or "")
            if not audio_p.exists():
                raise FileNotFoundError("原始音频文件不存在，无法转写")
            job["status"] = "queued"
            job["error"] = ""
            job["progress_pct"] = 0.0
            self._save_jobs()
        self._append_log(job_id, "重新加入转写队列")
        self._asr_queue.put(job_id)
        return self.get_job(job_id) or job

    # ---------------- ASR + 后处理 Worker ----------------

    def _worker_loop(self) -> None:
        while not self._shutdown_event.is_set():
            try:
                job_id = self._asr_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if job_id is None:
                break
            try:
                self._process_asr_job(job_id)
            except Exception as e:  # noqa: BLE001
                self._append_log(job_id, f"任务异常：{e}")
                self._update_job(job_id, status="failed", error=str(e)[:300])

    def _ensure_16k_wav(self, job_id: str, src: Path) -> Path:
        """把非 WAV 或采样率不规范的媒体转为 16k mono PCM WAV（仅当需要时）。"""
        if src.suffix.lower() == ".wav":
            try:
                info = sf.info(str(src))
                if int(info.frames) > 0:
                    return src
            except Exception:
                pass

        ff = find_ffmpeg()
        if not ff:
            raise RuntimeError(f"文件 {src.name} 需要 ffmpeg 解码，但系统未找到 ffmpeg")

        self._update_job(job_id, status="converting")
        self._append_log(job_id, f"正在用 ffmpeg 提取 16k 单声道 WAV：{src.name}")
        target = src.with_suffix(".16k.wav")
        cmd = [
            ff, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(src),
            "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
            str(target),
        ]
        r = winproc.run(cmd, capture_output=True, text=True, timeout=1800)
        if r.returncode != 0 or not target.exists() or target.stat().st_size <= 44:
            err = (r.stderr or "ffmpeg 转码失败").strip()[:200]
            raise RuntimeError(err)
        # 记下源文件：转码后 audio_path 指向 .16k.wav，原始 .mp4/.m4a 不再是
        # audio_path 的引用对象，若不登记就永远不会被保留策略清理（只增不减）。
        self._update_job(
            job_id,
            audio_path=str(target),
            audio_bytes=target.stat().st_size,
            source_path=str(src),
        )
        return target

    def _process_asr_job(self, job_id: str) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            src = Path(job["audio_path"])
            title = job.get("title") or src.stem
            keep_audio = self._settings.keep_audio

        wav_path = self._ensure_16k_wav(job_id, src)
        info = sf.info(str(wav_path))
        sr = int(info.samplerate)
        total = int(info.frames)
        dur = total / sr if sr else 0.0
        if dur <= 0:
            raise RuntimeError("音频时长为 0，无法转写")

        self._update_job(
            job_id,
            status="transcribing",
            total_seconds=round(dur, 1),
            audio_seconds=round(dur, 1),
        )
        self._append_log(job_id, f"加载 SenseVoice 模型并开始转写（{dur / 60:.1f} 分钟 @ {sr}Hz）")

        engine = self._get_engine()
        with self._lock:
            effort = self._settings.llm_reasoning_effort
            use_lexicon = self._settings.use_lexicon
        fp = f"nas_{effort}"
        sess = Session(
            self.transcripts_dir,
            name=title,
            sample_rate=sr,
            record_audio=False,
            audio_stem=wav_path.stem,
            fingerprint=fp,
            audio_path=wav_path,
        )
        sess.source_audio_name = wav_path.name

        rs = StreamResampler(in_rate=sr, out_rate=16000)
        block = sr * CHUNK_SECONDS
        n = max(1, (total + block - 1) // block)
        t0 = time.monotonic()

        with sf.SoundFile(str(wav_path)) as f:
            for bi in range(n):
                if self._shutdown_event.is_set():
                    # 保持 queued（而不是 interrupted）：启动恢复逻辑会把
                    # "有有效音频的 queued/transcribing" 自动重新入队。
                    self._update_job(
                        job_id, status="queued",
                        error="服务正在关闭，已排回队列，重启后继续转写",
                    )
                    self._append_log(job_id, "服务关闭，任务保留在队列，重启后继续")
                    return
                piece = f.read(block, dtype="float32", always_2d=False)
                if piece is None or len(piece) == 0:
                    break
                if piece.ndim > 1:
                    piece = piece.mean(axis=1)
                pcm = rs.process(piece)
                if len(pcm) == 0:
                    continue
                res = engine.transcribe(pcm, 16000)
                if res:
                    sess.add_segments(res, offset=(bi * block) / sr, expand_codes=use_lexicon)
                done = min(total, (bi + 1) * block) / sr
                pct = min(95.0, round(done / dur * 90.0, 1)) if dur else 90.0
                self._update_job(
                    job_id,
                    persist=False,
                    done_seconds=round(done, 1),
                    progress_pct=pct,
                    sentence_count=len(sess.segments),
                )
                self._append_log(
                    job_id,
                    f"块 {bi + 1}/{n} 完成（{done / 60:.1f}/{dur / 60:.1f} min，累计 {len(sess.segments)} 句）",
                )

        tail = rs.flush()
        if len(tail):
            res = engine.transcribe(tail, 16000)
            if res:
                sess.add_segments(res, offset=total / sr, expand_codes=use_lexicon)

        asr_elapsed = time.monotonic() - t0
        rtf = round(asr_elapsed / dur, 3) if dur else 0.0
        last_ts = float(sess.segments[-1]["end"]) if sess.segments else 0.0
        gap = dur - last_ts
        self._append_log(
            job_id,
            f"ASR 完成：{len(sess.segments)} 句，耗时 {asr_elapsed:.1f}s（RTF={rtf:.2f}）",
        )

        # text_stats 与 repostprocess 路径保持一致：把纠错/摘要统计（含耗时、
        # 秒/句、重试次数、失败批）写进 meta.text，供事后归因。
        text_stats: dict[str, Any] = {}
        changed, llm_status = self._run_llm_postprocess(
            job_id, sess, title, stats_out=text_stats)

        # engine.stats 是**进程级累计**（单例复用），直接写进每场 meta 会得到
        # "audio_seconds=22502.3" 这种不属于本场的数字。这里只取后端静态字段，
        # 用量一律用本场实测的 dur / asr_elapsed。
        try:
            eng_stats = dict(getattr(engine, "stats", {}) or {})
        except Exception:  # noqa: BLE001
            eng_stats = {}
        asr_meta = {
            k: eng_stats[k]
            for k in ("backend", "model", "num_threads")
            if k in eng_stats
        }
        asr_meta.update({
            "audio_seconds": round(dur, 1),
            "infer_seconds": round(asr_elapsed, 1),
            "rtf": rtf,
        })

        # 产物自检：必须在**首次转写**路径也跑一遍。
        #
        # 2026-11-30 实测发现的缺口：`check_segments` 原本只在
        # `repostprocess_job` 里调用，首次转写路径完全没调。
        # 后果是**每场真实录制都缺 `meta.quality`**，只有手动重跑
        # postprocess 才补上 —— 这正是 DEBT-011 修好后仍然看不到
        # quality 的真正原因（当时误以为是容器问题）。
        #
        # 和 `meta.text` 是同一个模式：功能实现了一条路径，另一条漏了。
        # 所以两条路径的 extra_meta 必须保持同构。
        q = artifacts.check_segments(
            sess.segments, fix_stats=(text_stats or {}).get("fix"))

        doc = sess.close(
            extra_meta={
                "engine": "nas_runner",
                "asr": asr_meta,
                "audio_seconds": round(dur, 1),
                "last_segment_end": round(last_ts, 1),
                "tail_gap_seconds": round(gap, 1),
                "transcript_complete": bool(sess.segments) and gap < 120,
                "llm_status": llm_status,
                # 纠错/摘要的详细统计：批次数、重试次数、失败批、耗时、秒/句。
                # 改之前这一段完全缺失，导致"纠错慢 9 倍"无法归因（2026-11-30）。
                "text": text_stats,
                # 产物自检结果（繁简/幻觉/纯标点）。与 repostprocess 路径同构。
                "quality": q.to_meta(),
            }
        )
        self._append_log(job_id, q.summary())
        for _kind, _samples in q.samples.items():
            for _s in _samples:
                self._append_log(job_id, f"  [{_kind}] {_s[:60]}")

        # 要点重排到文件最前面。
        #
        # 旧写法是把总结 `+=` 追加到文末，于是「想看一眼结论」要先滚过
        # 4 万~8 万字逐字稿（实测最长一场总结位于文件 93% 处）。
        # 这里改成用 mdview 重排整份文件，**可重入**：即使这段逻辑跑两次
        # 也不会像旧的追加写法那样出现两份总结。
        if getattr(sess, "_digest_text", ""):
            from . import mdview as _mdview

            _old = sess.md_path.read_text(encoding="utf-8")
            _body, _ = _mdview.split_md(_old)
            _new_md = _mdview.compose_md(_body, sess._digest_text)
            sess.md_path.write_text(_new_md, encoding="utf-8")
            # 与 repostprocess 路径同构：只报告，不改写产物内容。
            _attach_digest_quality(
                self, job_id, doc, sess.json_path, _new_md,
                digest_stats=(text_stats or {}).get("digest"))

        dropped_source = False
        if not keep_audio and wav_path.exists():
            wav_path.unlink(missing_ok=True)
            if src != wav_path and src.exists():
                src.unlink(missing_ok=True)
                dropped_source = True

        self._update_job(
            job_id,
            persist=False,
            **({"source_path": ""} if dropped_source or not keep_audio else {}),
            done_seconds=round(dur, 1),
            sentence_count=len(doc["segments"]),
            changed_count=changed,
            rtf=rtf,
            llm_status=llm_status,
            md_path=str(sess.md_path),
            json_path=str(sess.json_path),
            error="",
        )
        self._maybe_auto_title(job_id, getattr(sess, "_digest_text", "") or sess.segments)
        # 转写完成后才知道末句内容 —— 此时补判一次「这场是不是被掐断的」。
        # 录制收尾时没有逐字稿，只能给 "unknown"；真正的判据在这里。
        self._recheck_stream_end(job_id, sess.segments)
        self._update_job(job_id, status="completed", progress_pct=100.0)
        self._append_log(job_id, f"全部完成：{sess.md_path.name}（{len(doc['segments'])} 句）")
        if self._on_job_completed is not None:
            try:
                with self._lock:
                    should_auto = bool(self._settings.insights_auto_run)
                if should_auto:
                    self._on_job_completed(sess.md_path.parent.name)
            except Exception:  # noqa: BLE001 - 绝不影响转写主链路完成态
                pass

    def _recheck_stream_end(self, job_id: str, segments: list[dict] | None) -> str:
        """转写完成后，用**真实末句**复查这场是被掐断还是正常收工。

        ## 为什么必须在转写之后再做一次

        录制收尾时逐字稿还不存在，`annotate_stream_loss` 只能给 "unknown"。
        真正能判断的只有末句内容 —— 而末句要等 ASR 跑完才有。

        实测 9 场 `stream_ended_404`：7 场末句是明确下播道别（「再见」
        「不见不散」「今天就讲到这里」），2 场是真的半句截断。
        在录制收尾阶段区分不了这两种，硬判就必然误报。

        ## 主动停止的场次

        `user_stop` 是用户自己判定「够了」，这类场次本来就没有下播话术
        （King 2026-12-01 明确指出）。所以：
          - 不改 `stop_reason`
          - 不补任何「主播可能还在播」的提示
        只把末句判据结果记进 `end_verdict`，供事后统计，不打扰人。

        ## 2026-12-06：判据的两个方向都要落到 `truncated`

        见下方 `updates` 处的详细实测。一句话：`truncated` 是给人看的
        「录音可能不完整」，它必须跟着末句判据走，不能只由 `stop_reason` 决定。
        """
        segs = segments or []
        # 用「末尾若干句」判，而不是死磕最后一句：ASR 尾部常吐 `The.` 这类碎片。
        last_text = verdict_tail_text(segs)
        verdict = classify_segments_end(segs)

        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return verdict
            stop_code = str(job.get("stop_reason") or "")

        # 主动停止：记录判据并落盘，但不改 truncated、不打扰人（用户已经明确表示不需要这场）。
        if stop_code == "user_stop":
            self._update_job(job_id, end_verdict="user_stopped", persist=True)
            return "user_stopped"

        # ---- truncated 必须跟着末句判据走，而不是只由停止方式决定 ----
        #
        # 2026-12-06 复查 40 个真实任务发现两个方向都错：
        #
        # ① 末句是明确道别，`truncated` 却还是 True：
        #    12-02 / 12-03 / 12-04 共 9 场 `stream_ended_404` 的末句都是
        #    「拜拜」「明天见」，日志也写了「属正常收工」，但任务字段
        #    `truncated` 从来没人改 → 网页详情一直挂「录音可能不完整」。
        #    原因：这里原来只写 `end_verdict`，没有把 `truncated` 归零。
        #
        # ② 静音判停切断在正文中间，`truncated` 却是 False：
        #    `20261204_190756_244f0f` 被 46 秒静音判停，末句「…需要再去冲」
        #    不是道别，28 分钟后同一场直播才重新开录（见 NasSettings 注释）。
        #    旧逻辑对 `silence_timeout` 直接 return，连末句都不看。
        #
        # 所以：farewell → False；末句不像道别且停止方式属于「可能丢内容」
        # → True。`stream_ended`（ffmpeg 正常退出）不据此判截断 —— 服务端
        # 正常收流时最后一句话没有道别很常见，按它判会制造新的噪音。
        updates: dict[str, Any] = {"end_verdict": verdict}
        if verdict == "farewell":
            updates["truncated"] = False
        elif verdict == "truncated" and stop_code in _TRUNCATION_STOP_CODES:
            updates["truncated"] = True
        self._update_job(job_id, persist=True, **updates)

        if verdict == "truncated":
            if stop_code == "silence_timeout":
                self._append_log(
                    job_id,
                    f"末句不像下播道别（「{last_text[-30:]}」），而本场是被静音判停"
                    f"切断的 —— 可能只是主播暂停，后续内容可能没录到；"
                    f"建议回微信确认是否还在播")
            else:
                self._append_log(
                    job_id,
                    f"末句不完整（「{last_text[-30:]}」），疑似话没说完就被掐断")
        elif verdict == "farewell":
            self._append_log(job_id, f"末句是下播道别（「{last_text[-20:]}」），属正常收工")
        return verdict

    def _run_llm_postprocess(self, job_id: str, sess: Session, title: str,
                             stats_out: dict[str, Any] | None = None) -> tuple[int, str]:
        """执行 LLM 纠错 + 要点整理，返回 (纠错处数, llm_status)。

        `stats_out`（2026-11-30 新增）：把纠错/摘要的详细统计带出去，由调用方
        写进产物 `meta.text`。

        ## 为什么必须带出去

        改之前 `fix_stats` 收完就地丢弃 —— 产物 `meta` 里**只有 `llm_status` 一个字段**，
        看不到批次数、重试次数、失败批、耗时。后果很实际：2026-11-30 那场
        `20261130_080446_327420`（1106 句）纠错耗时 **12.1 分钟**，
        而 2492 句那场只用 3.2 秒/百句 → 单句慢 9 倍，
        **但产物里没有任何字段能证明它重试过**，只能靠日志时间戳猜。

        GUI 路径（`gui.py` 的 `text_meta`）一直写了这一段，NAS 路径漏了。
        """
        with self._lock:
            enable_llm = self._settings.enable_llm
            endpoint = self._settings.llm_endpoint.strip()
            api_key = self._settings.llm_api_key.strip()
            model = self._settings.llm_model.strip() or DEFAULT_TEXT_MODEL
            effort = self._settings.llm_reasoning_effort
            use_lexicon = self._settings.use_lexicon

        if not sess.segments:
            return 0, "skipped: empty_segments"
        if not enable_llm or not endpoint:
            return 0, "skipped: llm_disabled"

        self._update_job(job_id, status="postprocessing", progress_pct=93.0)
        self._append_log(job_id, f"LLM 纠错与要点整理中（{model} / {effort}）…")

        vocab = ""
        if use_lexicon:
            try:
                lexicon.apply_loaded(lexicon.load(None))
                vocab = lexicon.build_vocabulary(60, 40)
            except Exception:
                vocab = ""

        lines = [s["text"] for s in sess.segments]
        changed = 0
        fix_stats: dict[str, Any] = {}
        # 计时：单句耗时异常（本轮实测慢 9 倍）时，光有 retry_count 不够，
        # 还要能区分「网关慢」和「自己重试多」。两者都要落盘。
        _t_fix0 = time.time()
        try:
            fixed = postprocess.fix_errors(
                lines,
                model=model,
                endpoint=endpoint,
                api_key=api_key,
                vocabulary=vocab,
                reasoning_effort=effort,
                out_stats=fix_stats,
            )
            changed = sum(1 for a, b in zip(lines, fixed) if a and b and a != b)
            for seg, new in zip(sess.segments, fixed):
                if new and new != seg["text"]:
                    seg["raw_text"] = seg["text"]
                    seg["text"] = new
            # ---- 全批失败时不能说「0 处」----
            #
            # 2026-12-01 实测任务 `20261201_210433_aadcef`：
            # 33 批全部 429，`changed=0`，日志只写「LLM 纠错 0 处」——
            # 读起来像「这场本来就没错」，实际是**一次都没纠成**。
            # 和 §1.15「降级不报错」同一个形状：失败伪装成了"没有需要"。
            _fb = fix_stats.get("failed_batches") or []
            _bt = fix_stats.get("batches") or 0
            if _fb and len(_fb) >= _bt:
                self._append_log(
                    job_id,
                    f"LLM 纠错**全部失败**（{len(_fb)}/{_bt} 批）—— "
                    f"逐字稿保留 ASR 原文，未做任何纠错")
            elif _fb:
                self._append_log(
                    job_id,
                    f"LLM 纠错 {changed} 处；**{len(_fb)}/{_bt} 批失败**，"
                    f"对应句子保留 ASR 原文")
            else:
                self._append_log(job_id, f"LLM 纠错 {changed} 处")
        except Exception as e:  # noqa: BLE001
            self._append_log(job_id, f"LLM 纠错失败（保留原文）：{str(e)[:120]}")
            if stats_out is not None:
                stats_out["fix"] = dict(fix_stats, elapsed_seconds=round(time.time() - _t_fix0, 1),
                                        error=str(e)[:200])
            return 0, f"failed: {str(e)[:120]}"

        fix_elapsed = round(time.time() - _t_fix0, 1)
        # 单句耗时是判断「是不是有问题」最快的一眼判据：
        # 实测健康值 0.064-0.076 s/句；出现 0.22 / 0.66 就是异常。
        per_line = round(fix_elapsed / len(lines), 4) if lines else 0.0
        if stats_out is not None:
            stats_out["fix"] = dict(
                fix_stats,
                elapsed_seconds=fix_elapsed,
                seconds_per_line=per_line,
                changed=changed,
            )

        digest_stats: dict[str, Any] = {}
        _t_dg0 = time.time()
        try:
            digest = postprocess.build_digest(
                sess.segments,
                model=model,
                endpoint=endpoint,
                api_key=api_key,
                title=title,
                reasoning_effort=effort,
                out_stats=digest_stats,
            )
            sess._digest_text = digest  # type: ignore[attr-defined]
            if stats_out is not None:
                stats_out["digest"] = dict(digest_stats,
                                           elapsed_seconds=round(time.time() - _t_dg0, 1))
            if digest_stats.get("ok"):
                self._append_log(job_id, "AI 要点整理完成")
                # 摘要成功 ≠ 整条链路成功。
                #
                # 2026-12-01 实测任务 `20261201_210433_aadcef` 重跑：
                # `digest.ok=True` 但 `fix.failed_batches=[1]`，
                # 原实现直接 `return changed, "ok"` —— 40 句退回 ASR 原文
                # 这件事在 `llm_status` 里完全看不见，只有翻 `meta.text.fix` 才知道。
                # 这又是 §1.15「降级不报错」：失败被摘要的成功掩盖。
                _fb2 = fix_stats.get("failed_batches") or []
                _bt2 = fix_stats.get("batches") or 0
                if _fb2:
                    return changed, (
                        f"partial: 纠错 {len(_fb2)}/{_bt2} 批失败，"
                        f"对应句子保留 ASR 原文")
                return changed, "ok"
            err = digest_stats.get("error") or "digest_incomplete"
            self._append_log(job_id, f"AI 要点未完全成功：{err}")
            return changed, f"partial: {err}"
        except Exception as e:  # noqa: BLE001
            self._append_log(job_id, f"AI 要点失败：{str(e)[:120]}")
            if stats_out is not None:
                stats_out["digest"] = dict(digest_stats,
                                           elapsed_seconds=round(time.time() - _t_dg0, 1),
                                           error=str(e)[:200])
            return changed, f"partial: {str(e)[:120]}"

    def repostprocess_job(self, job_id: str) -> dict[str, Any]:
        """对已完成转写的任务重新执行 LLM 纠错与要点整理（不重跑 ASR）。"""
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                raise KeyError(f"任务不存在: {job_id}")
            json_p = Path(job.get("json_path") or "")
            if not json_p.exists():
                raise FileNotFoundError("找不到逐字稿 JSON，无法重新 AI 整理")
            if not self._settings.enable_llm or not self._settings.llm_endpoint.strip():
                raise ValueError("请先在设置中启用 LLM 并填写 Endpoint")

        doc = json.loads(json_p.read_text(encoding="utf-8"))
        segments = doc.get("segments") or []
        if not segments:
            raise ValueError("逐字稿为空，无法整理")

        # 回退到 raw_text 以便换模型重跑时不被上次改写叠加污染
        for seg in segments:
            if seg.get("raw_text"):
                seg["text"] = seg["raw_text"]

        from . import render
        from .session import _ts

        class _TempSess:
            def __init__(self, segs):
                self.segments = segs
                self._digest_text = ""

        tmp = _TempSess(segments)
        # text_stats 必须落盘：改之前 fix_stats 收完就地丢弃，产物 meta 里
        # 只有 llm_status 一个字段 —— 2026-11-30 那场纠错慢 9 倍却无法归因。
        text_stats: dict[str, Any] = {}
        changed, llm_status = self._run_llm_postprocess(
            job_id, tmp, job.get("title") or json_p.stem,  # type: ignore[arg-type]
            stats_out=text_stats,
        )

        doc["segments"] = tmp.segments
        doc["full_text"] = "".join(s["text"] for s in tmp.segments)
        doc.setdefault("meta", {})["llm_status"] = llm_status
        doc["meta"]["text"] = text_stats
        # 产物自检：行数守恒 / 失败批 0 / 三份产物齐全，产物仍可能是坏的。
        # 2026-11-26 复盘发现某场终稿 574 句繁体、另两场幻觉句混进正文，
        # 旧验收一条都查不出来。纯本地计算，毫秒级，只报告不改写。
        q = artifacts.check_segments(
            tmp.segments, fix_stats=(text_stats or {}).get("fix"))
        doc["meta"]["quality"] = q.to_meta()
        _atomic_write_json(json_p, doc)
        self._append_log(job_id, q.summary())
        for _kind, _samples in q.samples.items():
            for _s in _samples:
                self._append_log(job_id, f"  [{_kind}] {_s[:60]}")

        md_p = Path(job.get("md_path") or "")
        if md_p.exists():
            from . import mdview as _mdview

            groups = render.group_segments(tmp.segments)
            body = render.render_paragraphs(tmp.segments)
            dur_s = _ts(float(doc.get("duration_seconds") or 0))
            header = (
                f"# 微信直播逐字稿（{job.get('title') or json_p.stem}）\n\n"
                f"- 会话 ID：`{doc.get('session_id', json_p.stem)}`\n"
                f"- 时长：{dur_s}\n"
                f"- 句数：{len(tmp.segments)}\n"
                f"- 段落：{len(groups)}\n"
                f"- 音频文件：`{doc.get('audio_file', '')}`\n"
            )
            # 总结排在前面（与首次转写路径同构），见 mdview.compose_md 的说明。
            # 两条路径必须保持同构 —— 上一轮就是因为只改了一条，
            # 首次转写缺 quality，这一轮是 repostprocess 缺 md 重排。
            full_md = _mdview.compose_md(body, tmp._digest_text, header=header)
            md_p.write_text(full_md, encoding="utf-8")
            _attach_digest_quality(
                self, job_id, doc, json_p, full_md,
                digest_stats=(text_stats or {}).get("digest"))

        self._maybe_auto_title(job_id, tmp._digest_text or tmp.segments)
        return self._update_job(
            job_id,
            status="completed",
            progress_pct=100.0,
            changed_count=changed,
            llm_status=llm_status,
        ) or job

    def refix_failed_job(self, job_id: str) -> dict[str, Any]:
        """只补跑失败纠错批（2026-12-15）。

        「重跑 AI 整理」会重算纠错 + 摘要（13–24 分钟）；但 12-09 晚等场次
        只是 1 批纠错失败、摘要本身没问题。这里只读 `meta.text.fix.failed_batches`，
        重跑对应批次的句子，摘要与其余正文原样保留。
        """
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                raise KeyError(f"任务不存在: {job_id}")
            json_p = Path(job.get("json_path") or "")
            if not json_p.exists():
                raise FileNotFoundError("找不到逐字稿 JSON，无法补跑纠错")
            if not self._settings.enable_llm or not self._settings.llm_endpoint.strip():
                raise ValueError("请先在设置中启用 LLM 并填写 Endpoint")
            endpoint = self._settings.llm_endpoint.strip()
            api_key = self._settings.llm_api_key.strip()
            model = self._settings.llm_model.strip() or DEFAULT_TEXT_MODEL
            effort = self._settings.llm_reasoning_effort
            use_lexicon = self._settings.use_lexicon

        doc = json.loads(json_p.read_text(encoding="utf-8"))
        segments = doc.get("segments") or []
        if not segments:
            raise ValueError("逐字稿为空，无法补跑纠错")
        text_meta = ((doc.get("meta") or {}).get("text") or {})
        fix_meta = text_meta.get("fix") or {}
        failed = fix_meta.get("failed_batches") or []
        if not failed:
            raise ValueError("没有失败的纠错批次")

        vocab = ""
        if use_lexicon:
            try:
                lexicon.apply_loaded(lexicon.load(None))
                vocab = lexicon.build_vocabulary(60, 40)
            except Exception:
                vocab = ""

        lines = [str(s.get("text") or "") for s in segments]
        self._append_log(job_id, f"补跑失败纠错批：{failed}")
        stats: dict[str, Any] = {}
        started = time.time()
        fixed = postprocess.refix_failed_batches(
            lines, failed, model=model, endpoint=endpoint, api_key=api_key,
            vocabulary=vocab, reasoning_effort=effort, out_stats=stats)
        if use_lexicon:
            batch_size = 40
            selected_indices: set[int] = set()
            for b in stats.get("refixed_batches") or []:
                s_idx = (int(b) - 1) * batch_size
                selected_indices.update(range(s_idx, min(s_idx + batch_size, len(fixed))))
            for idx in selected_indices:
                fixed[idx] = lexicon.correct_text(fixed[idx])
        changed = sum(1 for a, b in zip(lines, fixed) if a and b and a != b)
        for seg, new in zip(segments, fixed):
            if new and new != seg.get("text"):
                # 真实产物未改句常显式存 raw_text=None，setdefault 不会覆写 None。
                if not seg.get("raw_text"):
                    seg["raw_text"] = seg.get("text")
                seg["text"] = new

        total_changed = sum(
            1 for s in segments
            if s.get("raw_text") and s.get("raw_text") != s.get("text")
        )
        doc["segments"] = segments
        doc["full_text"] = "".join(str(s.get("text") or "") for s in segments)
        new_fix = dict(fix_meta)
        new_fix["failed_batches"] = stats.get("failed_batches", [])
        new_fix["changed"] = total_changed
        new_fix["refix"] = {
            "refixed_batches": stats.get("refixed_batches", []),
            "failed_batches": stats.get("failed_batches", []),
            "changed": changed,
            "elapsed_seconds": round(time.time() - started, 1),
        }
        text_meta["fix"] = new_fix
        doc.setdefault("meta", {})["text"] = text_meta
        q = artifacts.check_segments(segments, fix_stats=new_fix)
        doc["meta"]["quality"] = q.to_meta()
        _atomic_write_json(json_p, doc)

        md_p = Path(job.get("md_path") or "")
        if md_p.exists():
            from . import mdview as _mdview
            from . import render
            from .session import _ts

            old_md = md_p.read_text(encoding="utf-8")
            body = render.render_paragraphs(segments)
            dur_s = _ts(float(doc.get("duration_seconds") or 0))
            header = (
                f"# 微信直播逐字稿（{job.get('title') or json_p.stem}）\n\n"
                f"- 会话 ID：`{doc.get('session_id', json_p.stem)}`\n"
                f"- 时长：{dur_s}\n"
                f"- 句数：{len(segments)}\n"
                f"- 段落：{len(render.group_segments(segments))}\n"
                f"- 音频文件：`{doc.get('audio_file', '')}`\n"
            )
            # 严禁借 compose_md/normalize_digest 改写既有要点字节，否则会让老产物的
            # insights 块级缓存哈希失效（2026-12-15 实测 12-01/12-04 7 块失配）。
            m_body = _mdview._BODY_RE.search(old_md)
            m_dig = _mdview._DIGEST_RE.search(old_md)
            new_body_block = f"{header.rstrip()}\n\n{body.strip()}\n"
            if m_body and m_dig and m_dig.start() < m_body.start():
                prefix = old_md[:m_body.start()]
                new_md = prefix + new_body_block
            elif m_body and m_dig and m_body.start() < m_dig.start():
                suffix = old_md[m_dig.start():]
                new_md = new_body_block + "\n---\n\n" + suffix
            else:
                _, digest = _mdview.split_md(old_md)
                new_md = _mdview.compose_md(body, digest, header=header)
            md_p.write_text(new_md, encoding="utf-8")

        remaining = stats.get("failed_batches") or []
        self._append_log(
            job_id,
            f"补跑完成：变化 {changed} 处"
            + (f"，仍有 {len(remaining)} 批失败" if remaining else "，失败批已全部恢复"))
        return self._update_job(
            job_id, status="completed", progress_pct=100.0,
            changed_count=total_changed,
            llm_status=("partial: 仍有纠错批失败" if remaining else "ok"),
        ) or job

    # ---------------- 任务重命名与 AI 自动识别标题 ----------------

    def rename_job(
        self,
        job_id: str,
        new_title: str,
        *,
        auto_named: bool | None = None,
        lock: bool | None = None,
        respect_lock: bool = False,
    ) -> dict[str, Any]:
        """更新任务名称，并同步更新磁盘上的 .md 标题行与 .json 元数据。

        ## 锁定语义（2026-12-01）

        - 人工改名（`auto_named=False`，默认）→ 自动置 `title_locked=True`，
          之后自动命名不会覆盖它。
        - 自动命名（`auto_named=True`）→ 不改变锁定状态；传 `respect_lock=True`
          时若已被锁定则直接返回，不改名。
        - `lock` 显式传入时以它为准（用于「解锁」或强制加锁）。

        `source_name` 只在**第一次**改名时记录，保存最初的录入名，便于溯源。
        """
        clean = " ".join((new_title or "").split())[:120].strip()
        if not clean:
            raise ValueError("任务名称不能为空")

        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                raise KeyError(f"任务不存在: {job_id}")
            if respect_lock and job.get("title_locked"):
                return self.get_job(job_id) or {}
            # 留底：第一次改名前的值
            if not job.get("source_name"):
                job["source_name"] = str(job.get("title") or "")
            job["title"] = clean
            if auto_named is not None:
                job["auto_named"] = bool(auto_named)
            else:
                job["auto_named"] = False
            # 锁定状态
            if lock is not None:
                job["title_locked"] = bool(lock)
            elif auto_named:
                pass                      # 自动命名不改锁定状态
            else:
                job["title_locked"] = True  # 人工改名 → 默认锁定
            job["updated_at"] = time.time()
            md_raw = str(job.get("md_path") or "")
            json_raw = str(job.get("json_path") or "")
            self._save_jobs()

        md_p = Path(md_raw) if md_raw else None
        if md_p and md_p.exists():
            try:
                text = md_p.read_text(encoding="utf-8")
                # 不能只看 `lines[0]`：mdview.compose_md 把 AI 要点排在文件
                # 最前面，首行已不是逐字稿标题。这里按标题行定位，两种布局都改得对。
                lines = text.splitlines(keepends=True)
                for _i, _line in enumerate(lines):
                    if _line.startswith("# 微信直播逐字稿"):
                        eol = "\n" if _line.endswith("\n") else ""
                        lines[_i] = f"# 微信直播逐字稿（{clean}）{eol}"
                        md_p.write_text("".join(lines), encoding="utf-8")
                        break
            except OSError:
                pass

        json_p = Path(json_raw) if json_raw else None
        if json_p and json_p.exists():
            try:
                doc = json.loads(json_p.read_text(encoding="utf-8"))
                if isinstance(doc, dict):
                    doc["title"] = clean
                    _atomic_write_json(json_p, doc)
            except Exception:  # noqa: BLE001
                pass

        return self.get_job(job_id) or {}

    def _maybe_auto_title(self, job_id: str, source: str | list[dict]) -> str:
        """按「日期 + 频道 + 简要内容」自动命名，并保住人工改名。

        ## 与旧实现的三个差别（2026-12-01）

        1. **判据从「是不是占位名」改成「有没有日期」。**
           旧实现只在 `is_placeholder_title()` 为真时才命名，而真实标题
           （「粤知升初」「私家探校」）都不匹配占位模式，于是 29 个真实任务
           **一次都没被自动命名过**（`auto_named` 全为 None）。
           King 要的是「前面带日期」，所以判据应该是"缺日期就补"。
        2. **日期取自 `created_at`**，不是当前时间 —— 事后补跑时
           「今天」跟「那场直播是哪天」是两回事。
        3. **`title_locked` 保护人工改名**，否则用户精心起的名字
           会在下次重跑 postprocess 时被冲掉。
        """
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return ""
            if not self._settings.auto_title:
                return ""
            if not self._settings.enable_llm or not self._settings.llm_endpoint.strip():
                return ""
            cur_title = str(job.get("title") or "")
            locked = bool(job.get("title_locked"))
            created = job.get("created_at")
            # 已经带日期的不再重复命名（除非它还是纯占位名）
            if titling.has_date(cur_title) and not is_placeholder_title(cur_title):
                return ""
            model = self._settings.llm_model.strip() or DEFAULT_TEXT_MODEL
            endpoint = self._settings.llm_endpoint.strip()
            api_key = self._settings.llm_api_key.strip()
            effort = self._settings.llm_reasoning_effort

        if not titling.needs_retitle(cur_title, locked=locked):
            return ""

        title_stats: dict = {}
        parts = postprocess.suggest_title_parts(
            source,
            model=model,
            endpoint=endpoint,
            api_key=api_key,
            reasoning_effort=effort,
            out_stats=title_stats,
        )
        if not parts:
            # 12-15 老胡场标题缺日期、日志里却没有任何 AI 命名记录：
            # `except: return {}` 把失败吞成了「不需要命名」。现在至少留一条
            # 带异常类型与耗时的日志。
            reason = title_stats.get("error") or "未返回有效结果"
            message = title_stats.get("message") or ""
            elapsed = title_stats.get("elapsed_seconds")
            elapsed_txt = f"{elapsed}s" if elapsed is not None else "未知"
            self._append_log(
                job_id,
                f"AI 自动命名未生效：{reason}"
                f"{f'（{message}）' if message else ''}，耗时 {elapsed_txt}")
            return ""

        # 频道：优先用模型识别出的；识别不出时，若原标题是人工起的名字，
        # 那个名字本身就是频道线索（King 一直用「老胡侃升学」这种写法）。
        channel = parts.get("channel", "")
        if not channel and cur_title and not is_placeholder_title(cur_title):
            channel = titling.parse_title(cur_title).get("channel", "") or cur_title
        topic = parts.get("topic", "")

        suggested = titling.build_title(
            titling.job_date(created), channel, topic)
        if not suggested or suggested == cur_title:
            return ""
        # respect_lock=True：从加锁到实际改名的这段窗口里，
        # 用户可能刚好手动改过一次名，不能把那次改动冲掉。
        self.rename_job(job_id, suggested, auto_named=True, respect_lock=True)
        self._append_log(job_id, f"AI 自动命名：{suggested}")
        return suggested

    def retitle_jobs(
        self,
        job_ids: list[str] | None = None,
        *,
        dry_run: bool = True,
        use_llm: bool = True,
    ) -> list[dict[str, Any]]:
        """批量把历史任务标题修整成「日期 频道 - 主题」。

        ## 为什么默认 dry_run

        这是批量改写 29 个任务名称的操作，属于**破坏性且不可撤销**
        （`source_name` 只留一份，多次覆盖后原始名就丢了）。
        按 MEMORY 的约定，破坏性操作默认必须是"不做事"。

        ## 跳过规则

        - `title_locked=True` → 跳过（人工改过的名字不动）
        - 已经带标准日期 → 跳过（不重复改）
        - 没有逐字稿且 `use_llm=True` → 只用原标题拆出频道，补日期，不调 LLM

        返回每个任务的 `{id, before, after, action, reason}` 对照表。
        """
        with self._lock:
            ids = list(job_ids) if job_ids else list(self._jobs.keys())
            snapshot = []
            for jid in ids:
                job = self._jobs.get(jid)
                if not job:
                    continue
                snapshot.append({
                    "id": jid,
                    "title": str(job.get("title") or ""),
                    "locked": bool(job.get("title_locked")),
                    "created_at": job.get("created_at"),
                    "md_path": str(job.get("md_path") or ""),
                    "json_path": str(job.get("json_path") or ""),
                })
            model = self._settings.llm_model.strip() or DEFAULT_TEXT_MODEL
            endpoint = self._settings.llm_endpoint.strip()
            api_key = self._settings.llm_api_key.strip()
            effort = self._settings.llm_reasoning_effort
            llm_on = bool(use_llm and self._settings.enable_llm and endpoint)

        out: list[dict[str, Any]] = []
        for item in snapshot:
            jid, before = item["id"], item["title"]
            row = {"id": jid, "before": before, "after": before,
                   "action": "skip", "reason": ""}

            if item["locked"]:
                row["reason"] = "已锁定（人工改名），不动"
                out.append(row)
                continue
            if titling.has_date(before):
                row["reason"] = "已带日期，不动"
                out.append(row)
                continue

            # 拆出原标题里的频道/主题。历史标题多为「频道 - 主题」或裸主题。
            parsed = titling.parse_title(before)
            channel = parsed["channel"]
            topic = parsed["topic"]

            # 占位名（`orig_2079009824565503324_orig` / `直播_20260801_080219`）
            # 不是内容，补个日期只会得到「2026-11-23 orig_2079..._orig」——
            # 看起来像整理过，实际仍然不可读。
            # 这类只能靠 LLM 从内容重新命名；没有 LLM 就保持原样。
            placeholder = is_placeholder_title(topic)

            # 有逐字稿且启用了 LLM → 用内容重新提炼（比裸标题准）
            if llm_on and item["md_path"]:
                src = ""
                md_p = Path(item["md_path"])
                if md_p.is_file():
                    try:
                        md_text = md_p.read_text(encoding="utf-8")
                        marker = "# AI 整理要点"
                        src = (md_text.split(marker, 1)[1].strip()
                               if marker in md_text else md_text)
                    except OSError:
                        src = ""
                if src and len(src) >= 20:
                    parts = postprocess.suggest_title_parts(
                        src, model=model, endpoint=endpoint,
                        api_key=api_key, reasoning_effort=effort)
                    if parts.get("topic"):
                        topic = parts["topic"]
                        channel = parts.get("channel") or channel
                        row["reason"] = "LLM 重新提炼"
            # 占位名 + 没能用 LLM 提炼出主题 → 不改。
            # 给 `orig_2079..._orig` 加个日期只会得到一条"看起来整理过、
            # 实际仍然不可读"的标题，比不动更糟。
            if placeholder and not row["reason"]:
                row["reason"] = "占位名且无法用 LLM 提炼，保持原样"
                out.append(row)
                continue
            if not row["reason"]:
                row["reason"] = "补日期（沿用原标题）"

            after = titling.build_title(
                titling.job_date(item["created_at"]), channel, topic)
            if not after or after == before:
                row["reason"] = "无法生成更好的标题"
                out.append(row)
                continue

            row["after"] = after
            row["action"] = "would-rename" if dry_run else "renamed"
            out.append(row)
            if not dry_run:
                try:
                    self.rename_job(jid, after, auto_named=True)
                except (KeyError, ValueError) as exc:
                    row["action"] = "failed"
                    row["reason"] = str(exc)[:80]
        return out

    def auto_title_job(self, job_id: str) -> dict[str, Any]:
        """手动触发：根据已完成任务的 AI 要点或逐字稿，用 LLM 识别并命名。"""
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                raise KeyError(f"任务不存在: {job_id}")
            if not self._settings.enable_llm or not self._settings.llm_endpoint.strip():
                raise ValueError("请先在「系统设置」中启用 LLM 并填写 Endpoint")
            md_raw = str(job.get("md_path") or "")
            json_raw = str(job.get("json_path") or "")
            model = self._settings.llm_model.strip() or DEFAULT_TEXT_MODEL
            endpoint = self._settings.llm_endpoint.strip()
            api_key = self._settings.llm_api_key.strip()
            effort = self._settings.llm_reasoning_effort

        source: str | list[dict] = ""
        md_p = Path(md_raw) if md_raw else None
        if md_p and md_p.exists():
            md_text = md_p.read_text(encoding="utf-8")
            marker = "# AI 整理要点"
            if marker in md_text:
                source = md_text.split(marker, 1)[1].strip()
            else:
                source = md_text

        if not source or len(str(source)) < 20:
            json_p = Path(json_raw) if json_raw else None
            if json_p and json_p.exists():
                doc = json.loads(json_p.read_text(encoding="utf-8"))
                source = doc.get("segments") or doc.get("full_text") or ""

        if not source:
            raise ValueError("任务暂无可用的逐字稿或 AI 要点，无法自动识别名称")

        title_stats: dict = {}
        parts = postprocess.suggest_title_parts(
            source,
            model=model,
            endpoint=endpoint,
            api_key=api_key,
            reasoning_effort=effort,
            out_stats=title_stats,
        )
        if not parts:
            reason = title_stats.get("error") or "未返回有效结果"
            message = title_stats.get("message") or ""
            elapsed = title_stats.get("elapsed_seconds")
            elapsed_txt = f"{elapsed}s" if elapsed is not None else "未知"
            self._append_log(
                job_id,
                f"AI 识别命名失败：{reason}"
                f"{f'（{message}）' if message else ''}，耗时 {elapsed_txt}")
            raise RuntimeError("AI 未能提炼出有效标题，请检查 LLM 接口连通性或手动重命名")

        # 手动触发也走同一套格式：日期 + 频道 + 主题。
        # 与 `_maybe_auto_title` 保持同构 —— 两个入口产出不同格式会让人困惑。
        cur_title = str((self.get_job(job_id) or {}).get("title") or "")
        created = (self.get_job(job_id) or {}).get("created_at")
        channel = parts.get("channel", "")
        if not channel and cur_title and not is_placeholder_title(cur_title):
            channel = titling.parse_title(cur_title).get("channel", "") or cur_title
        suggested = titling.build_title(
            titling.job_date(created), channel, parts.get("topic", ""))
        if not suggested:
            raise RuntimeError("AI 未能提炼出有效标题，请检查 LLM 接口连通性或手动重命名")

        updated = self.rename_job(job_id, suggested, auto_named=True)
        self._append_log(job_id, f"AI 识别命名：{suggested}")
        return updated

    # ---------------- 磁盘保留策略 ----------------

    def _start_cleanup_loop(self) -> None:
        """后台定时清理线程（幂等，可由 update_settings 在 0→>0 时懒启动）。

        为什么是"启动后延迟 60 秒再跑第一次"：
        容器刚起来时 CPU/IO 都很忙（模型加载、任务恢复），
        清理是纯磁盘扫描，没必要抢这个时间窗。

        ## 为什么允许重复调用（对立性审查 M2）

        旧实现只在 __init__ 且 retention_days>0 时建线程。
        用户在网页里把保留天数从 0 改成 30 后，定时清理**永远不会启动**，
        直到重启容器 —— 表现是"设置了但没生效"。
        现在 update_settings 会在 0→>0 时调本方法，靠 `_cleanup_thread` 判重。
        """
        with self._lock:
            if self._settings.retention_days <= 0:
                return
            if self._cleanup_thread is not None and self._cleanup_thread.is_alive():
                return

        def loop() -> None:
            # 首次延迟，避开启动高峰
            if self._shutdown_event.wait(60):
                return
            while not self._shutdown_event.is_set():
                try:
                    with self._lock:
                        enabled = self._settings.retention_days > 0
                    if enabled:
                        self.run_cleanup(dry_run=False, trigger="auto")
                except Exception as exc:  # noqa: BLE001
                    self._last_cleanup = {
                        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "ok": False,
                        "error": f"{type(exc).__name__}: {exc}"[:300],
                        "trigger": "auto",
                    }
                hours = max(1, int(self._settings.cleanup_interval_hours))
                if self._shutdown_event.wait(hours * 3600):
                    return

        self._cleanup_thread = threading.Thread(
            target=loop, daemon=True, name="nas-cleanup"
        )
        self._cleanup_thread.start()

    def cleanup_plan(self) -> dict[str, Any]:
        """预览清理计划（不删任何东西）。"""
        with self._lock:
            days = self._settings.retention_days
            del_tr = self._settings.cleanup_delete_transcripts
            jobs = dict(self._jobs)
        return retention.plan_cleanup(
            jobs,
            self.recordings_dir,
            self.transcripts_dir,
            retention_days=days,
            delete_transcripts=del_tr,
        ).to_dict()

    def run_cleanup(self, dry_run: bool = True, trigger: str = "manual") -> dict[str, Any]:
        """计算并（可选）执行清理。

        dry_run=True 只返回计划，供 UI 预览；dry_run=False 才真删。

        ## 二次保护（对立性审查 C1）

        真删前再检查一遍"任务表是否可信"：
        - `_jobs_load_error` 非空（jobs.json 损坏过）→ 拒绝真删
        - 任务表为空、但 recordings 目录里有音频 → 拒绝真删
          （正常情况下不可能：有音频就必然有任务记录。
            为空只能是"表读坏了"，这时删任何东西都可能误伤）

        预览(dry_run)不拦，否则用户看不到问题在哪。
        """
        with self._lock:
            days = self._settings.retention_days
            del_tr = self._settings.cleanup_delete_transcripts
            jobs = dict(self._jobs)
            load_error = self._jobs_load_error

        if not dry_run:
            if load_error:
                return {
                    "ok": False, "dry_run": False, "trigger": trigger,
                    "error": f"任务表存在损坏，为安全起见拒绝自动删除：{load_error}",
                    "deleted_count": 0, "failed_count": 0,
                    "freed_bytes": 0, "freed_mb": 0, "freed_human": "0 B",
                    "deleted": [], "failed": [],
                }
            if not jobs and self._has_audio_files():
                return {
                    "ok": False, "dry_run": False, "trigger": trigger,
                    "error": ("任务表为空但录制目录里有音频 —— 疑似任务表损坏，"
                              "拒绝自动删除。请先检查 jobs.json。"),
                    "deleted_count": 0, "failed_count": 0,
                    "freed_bytes": 0, "freed_mb": 0, "freed_human": "0 B",
                    "deleted": [], "failed": [],
                }

        plan = retention.plan_cleanup(
            jobs,
            self.recordings_dir,
            self.transcripts_dir,
            retention_days=days,
            delete_transcripts=del_tr,
        )
        if dry_run:
            payload = plan.to_dict()
            payload["dry_run"] = True
            payload["trigger"] = trigger
            # 预览时把"任务表不安全"直接摆出来，让人知道真删会被拒绝
            if load_error:
                payload["warning"] = (
                    f"任务表损坏（{load_error}）。预览基于已加载的有效任务，"
                    "但真删会被拒绝，请先修复 jobs.json。"
                )
            elif not jobs and self._has_audio_files():
                payload["warning"] = (
                    "任务表为空但录制目录有音频 —— 疑似任务表损坏，真删会被拒绝。"
                )
            return payload

        result = retention.execute_cleanup(plan)
        payload = {**result.to_dict(), "plan": plan.to_dict(),
                   "dry_run": False, "trigger": trigger,
                   "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        self._last_cleanup = payload

        if result.deleted:
            self._log_cleanup(payload)
        return payload

    # cleanup.log 体积上限。每日一次清理，留 200KB 足够回溯几个月。
    CLEANUP_LOG_MAX_BYTES = 200 * 1024

    def _log_cleanup(self, payload: dict[str, Any]) -> None:
        """把清理结果落盘：一行摘要 + 一份**完整删除清单**。

        对立性审查 C2 指出：只记"删了几项、多少 MB"无法事后审计
        （"我哪天的那场录音哪去了？"）。所以除了摘要行，
        每批删除都把完整路径清单写成 JSON 存进 `cleanup_history/`。
        """
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        line = (
            f"[{ts}] 清理：删除 {payload.get('deleted_count', 0)} 项，"
            f"释放 {payload.get('freed_human') or (str(payload.get('freed_mb', 0)) + ' MB')}"
            f"（阈值 {self._settings.retention_days} 天，触发方式 {payload.get('trigger', '?')}）\n"
        )
        path = self.data_dir / "cleanup.log"
        try:
            # 必须 with：旧写法 `open().write()` 不关文件，
            # 7x24 常驻会累积句柄泄漏。
            if path.exists() and path.stat().st_size > self.CLEANUP_LOG_MAX_BYTES:
                # 超限就截断重来，不做轮转：这日志只用于人工回溯，保留最近的更有用
                with path.open("w", encoding="utf-8") as fh:
                    fh.write(line)
            else:
                with path.open("a", encoding="utf-8") as fh:
                    fh.write(line)
        except OSError:
            pass

        # 完整清单：只保留最近 100 批，避免无限堆积
        try:
            hist = self.data_dir / "cleanup_history"
            hist.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%d_%H%M%S")
            _atomic_write_json(hist / f"{stamp}.json", {
                "at": ts,
                "trigger": payload.get("trigger", ""),
                "retention_days": self._settings.retention_days,
                "deleted": payload.get("deleted", []),
                "failed": payload.get("failed", []),
            })
            files = sorted(hist.glob("*.json"))
            for old in files[:-100]:
                try:
                    old.unlink()
                except OSError:
                    pass
        except OSError:
            pass

    def _has_audio_files(self) -> bool:
        """录制目录里是否有任何音频文件（不含临时残骸）。"""
        try:
            if not self.recordings_dir.is_dir():
                return False
            for p in self.recordings_dir.iterdir():
                if p.is_file() and p.suffix.lower() == ".wav" and not p.is_symlink():
                    return True
        except OSError:
            return False
        return False

    def cleanup_status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "retention_days": self._settings.retention_days,
                "cleanup_delete_transcripts": self._settings.cleanup_delete_transcripts,
                "cleanup_interval_hours": self._settings.cleanup_interval_hours,
                "auto_enabled": self._settings.retention_days > 0,
                "worker_alive": bool(self._cleanup_thread and self._cleanup_thread.is_alive()),
                "last_cleanup": self._last_cleanup,
            }

    # ---------------- 转录文件库 ----------------

    def library(self) -> list[dict[str, Any]]:
        """列出磁盘上所有转录产物（以磁盘为准，不依赖 jobs.json）。"""
        with self._lock:
            jobs = dict(self._jobs)
        return retention.scan_library(self.transcripts_dir, jobs)

    # 导出上限。NAS 实测可用内存只有约 4.2GB，整包进内存必须有硬上限，
    # 否则一次导出就能把容器顶到 OOM（转写任务会跟着挂）。
    EXPORT_MAX_BYTES = 256 * 1024 * 1024     # 256 MB

    def export_library(self) -> tuple[bytes, str]:
        """把整个转录文件库打包成 zip，返回 (字节内容, 建议文件名)。

        在内存里打包：转录产物总量很小（每场几十 KB），
        不值得为它写临时文件再删。但加了两道保护：

        1. **先算总量再打包**：超过 `EXPORT_MAX_BYTES` 直接拒绝并说明原因，
           而不是打一半把内存吃满。
        2. **跳过符号链接**：`rglob` 本身不跟随目录链接，但文件级链接
           可能指向库外的大文件，一并跳过更安全。
        """
        import io
        import zipfile

        tr_root = self.transcripts_dir
        if not tr_root.is_dir():
            raise FileNotFoundError("转录文件库是空的，没有可导出的内容")

        files: list[Path] = []
        total = 0
        for p in sorted(tr_root.rglob("*")):
            try:
                if p.is_symlink() or not p.is_file():
                    continue
                size = p.stat().st_size
            except OSError:
                continue
            total += size
            if total > self.EXPORT_MAX_BYTES:
                raise ValueError(
                    f"转录库超过导出上限（{self.EXPORT_MAX_BYTES // 1048576} MB），"
                    "请改用逐个下载或先归档清理"
                )
            files.append(p)

        if not files:
            raise FileNotFoundError("转录文件库是空的，没有可导出的内容")

        buf = io.BytesIO()
        count = 0
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for p in files:
                try:
                    zf.write(p, arcname=str(p.relative_to(tr_root)))
                    count += 1
                except OSError:
                    continue
        if count == 0:
            raise FileNotFoundError("转录文件库是空的，没有可导出的内容")
        stamp = time.strftime("%Y%m%d_%H%M%S")
        return buf.getvalue(), f"wxlive_transcripts_{stamp}.zip"

    # ---------------- 查看与删除 ----------------

    def get_transcript(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                raise KeyError(f"任务不存在: {job_id}")
            md_p = Path(job.get("md_path") or "")
            json_p = Path(job.get("json_path") or "")

        md_text = md_p.read_text(encoding="utf-8") if md_p.exists() else ""
        doc = json.loads(json_p.read_text(encoding="utf-8")) if json_p.exists() else {}
        return {
            "job": self.get_job(job_id),
            "md_text": md_text,
            "segments": doc.get("segments") or [],
            "duration_seconds": doc.get("duration_seconds", 0),
        }

    def delete_job(self, job_id: str, delete_files: bool = False) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return False
            if job["status"] in ("recording", "transcribing", "converting", "postprocessing"):
                raise ValueError("任务正在运行中，请先停止后再删除")
            self._jobs.pop(job_id, None)
            self._save_jobs()

        if delete_files:
            ap = Path(job.get("audio_path") or "")
            if ap.exists() and ap.parent == self.recordings_dir:
                ap.unlink(missing_ok=True)
            # 上传转码任务的原始 .mp4/.m4a 也要一起删，否则删任务后仍占盘
            sp = Path(job.get("source_path") or "")
            if sp.exists() and sp.parent == self.recordings_dir and sp != ap:
                sp.unlink(missing_ok=True)
            mp = Path(job.get("md_path") or "")
            if mp.exists() and mp.parent.parent == self.transcripts_dir:
                shutil.rmtree(mp.parent, ignore_errors=True)
        return True

    def shutdown(self) -> None:
        self._shutdown_event.set()
        with self._lock:
            recs = list(self._recorders.values())
        for r in recs:
            try:
                r.stop()
            except Exception:
                pass
        self._asr_queue.put(None)
        if self._worker.is_alive():
            self._worker.join(timeout=3.0)
