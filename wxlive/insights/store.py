"""落盘与缓存。

布局（全部在 `<data_dir>/insights/` 下，和 transcripts/ 平级、互不干扰）：

    insights/
      entities.json                     实体登记表（可手改）
      <实体>/sessions/<场次>/assertions.jsonl
      <实体>/sessions/<场次>/meta.json   缓存键 + 丢弃原因 + 统计
      <实体>/profile.md                 跨场档案
      <实体>/report.json                本次构建的统计

缓存键 = sha256(要点正文) + 模型 + prompt 版本。
要点没变就不重跑 LLM；要点变了（例如重跑过 AI 整理）自动失效。
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path

from .. import mdview, render as _render
from .schema import safe_filename

TRANSCRIPT_MARK = "# 微信直播逐字稿"


@dataclass
class SessionDigest:
    session: str
    md_path: Path
    digest: str
    body: str = ""
    body_chars: int = 0

    @property
    def sha(self) -> str:
        return digest_sha(self.digest)


def digest_sha(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:16]


def root(data_dir: Path | str) -> Path:
    return Path(data_dir) / "insights"


def entity_dir(data_dir: Path | str, key: str) -> Path:
    return root(data_dir) / key


def session_dir(data_dir: Path | str, key: str, session: str) -> Path:
    return entity_dir(data_dir, key) / "sessions" / session


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    os.replace(tmp, path)


def atomic_write_json(path: Path, payload: dict) -> None:
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2))


def scan_transcripts(transcripts_dir: Path | str) -> list[SessionDigest]:
    """扫场次，取每场最新的一份 .md，并用 mdview.split_md 分离要点/逐字稿。

    必须用 mdview.split_md：早期产物把逐字稿排在**前面**，按标题截断会
    静默丢掉整份要点（试点漏过 7 场 / 9 场，且不报错）。
    """
    base = Path(transcripts_dir)
    out: list[SessionDigest] = []
    if not base.exists():
        return out
    for sess in sorted(os.listdir(base)):
        d = base / sess
        if not d.is_dir():
            continue
        mds = sorted((p for p in d.glob("*.md")),
                     key=lambda p: p.stat().st_mtime)
        if not mds:
            continue
        md_path = mds[-1]
        try:
            text = md_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        body, digest = mdview.split_md(text)
        out.append(SessionDigest(session=sess, md_path=md_path,
                                 digest=digest or "", body=body or "",
                                 body_chars=len(body or "")))
    return out


def read_meta(data_dir: Path | str, key: str, session: str) -> dict:
    p = session_dir(data_dir, key, session) / "meta.json"
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def is_cached(data_dir: Path | str, key: str, session: str, *,
              digest_sha_value: str, model: str, prompt_version: str) -> bool:
    meta = read_meta(data_dir, key, session)
    if (meta.get("parse_errors") or meta.get("truncated_chunks")
            or meta.get("missing_chunks") or meta.get("cancelled")):
        # 有失败/截断/缺块/取消的场次不能算「已完成」，否则一次限流就被永久缓存成空结果
        return False
    return (meta.get("digest_sha") == digest_sha_value
            and meta.get("model") == model
            and meta.get("prompt_version") == prompt_version)


def write_session(data_dir: Path | str, key: str, session: str,
                  rows: list[dict], meta: dict) -> Path:
    d = session_dir(data_dir, key, session)
    d.mkdir(parents=True, exist_ok=True)
    lines = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    atomic_write_text(d / "assertions.jsonl", lines)
    atomic_write_json(d / "meta.json", meta)
    return d


def read_assertions(data_dir: Path | str, key: str) -> list[dict]:
    """读全部场次的断言，按 (场次, 原文位置) 排序，保证可复现。"""
    base = entity_dir(data_dir, key) / "sessions"
    rows: list[dict] = []
    if not base.exists():
        return rows
    for d in sorted(base.iterdir()):
        f = d / "assertions.jsonl"
        if not f.exists():
            continue
        for line in f.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            row.setdefault("anchor", {})
            row["anchor"].setdefault("session", d.name)
            rows.append(row)
    return rows


def write_profile(data_dir: Path | str, key: str, text: str) -> Path:
    p = entity_dir(data_dir, key) / "profile.md"
    atomic_write_text(p, text)
    return p


def write_report(data_dir: Path | str, key: str, payload: dict) -> Path:
    p = entity_dir(data_dir, key) / "report.json"
    atomic_write_json(p, payload)
    return p


# ── 全量单遍抽取（chunk 级持久化缓存 + 场次汇总） ─────────────────────────────────

def full_session_dir(data_dir: Path | str, session: str) -> Path:
    """全量单遍抽取的场次目录：`<data_dir>/insights/full_sessions/<session>`。"""
    return root(data_dir) / "full_sessions" / session


def chunk_cache_path(data_dir: Path | str, session: str, chunk_sha: str) -> Path:
    """chunk 缓存文件路径：`full_sessions/<session>/chunks/<chunk_sha>.json`。"""
    return full_session_dir(data_dir, session) / "chunks" / f"{chunk_sha}.json"


def _read_json_dict(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def read_chunk_cache(
    data_dir: Path | str,
    session: str,
    chunk_sha: str,
    *,
    model: str,
    prompt_version: str,
    allowed_models: list[str] | set[str] | tuple[str, ...] | None = None,
) -> dict | None:
    """读取 chunk 级缓存；仅当模型匹配、prompt 版本一致且无解析错误或截断时命中。

    - 若传入 `allowed_models`（自动切换模型链），则缓存模型在集合内即视为有效；
    - 若 `model` 为空且未指定 `allowed_models`（如无模型参数的 `--no-fetch`），
      只要 prompt 版本匹配且无错误即复用。
    """
    p = chunk_cache_path(data_dir, session, chunk_sha)
    data = _read_json_dict(p)
    if not data:
        return None
    if data.get("parse_error") or data.get("truncated"):
        return None
    if data.get("prompt_version") != prompt_version:
        return None
    cached_model = str(data.get("model") or "")
    if allowed_models:
        valid = {str(m).strip() for m in allowed_models if str(m).strip()}
        if valid and cached_model not in valid:
            return None
    elif model and cached_model != model:
        return None
    return data


def write_chunk_cache(
    data_dir: Path | str,
    session: str,
    chunk_sha: str,
    payload: dict,
) -> Path:
    """原子写入单个 chunk 的缓存载荷；绝不用失败/截断结果覆盖已落盘的成功缓存。"""
    p = chunk_cache_path(data_dir, session, chunk_sha)
    if payload.get("parse_error") or payload.get("truncated"):
        existing = _read_json_dict(p)
        if existing and not existing.get("parse_error") and not existing.get("truncated"):
            return p
    atomic_write_json(p, payload)
    return p


def write_full_session_meta(
    data_dir: Path | str,
    session: str,
    meta: dict,
) -> Path:
    """原子写入全量抽取的场次元数据。"""
    p = full_session_dir(data_dir, session) / "meta.json"
    atomic_write_json(p, meta)
    return p


def read_full_session_meta(data_dir: Path | str, session: str) -> dict:
    """读取全量抽取的场次元数据；缺失或损坏时返回空字典。"""
    return _read_json_dict(full_session_dir(data_dir, session) / "meta.json")


def write_full_session_rows(
    data_dir: Path | str,
    session: str,
    rows: list[dict],
) -> Path:
    """原子写入全量抽取的单场断言列表（JSONL）。"""
    p = full_session_dir(data_dir, session) / "assertions.jsonl"
    lines = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    atomic_write_text(p, lines)
    return p


def read_full_session_rows(data_dir: Path | str, session: str) -> list[dict]:
    """读取全量抽取的单场断言列表。"""
    p = full_session_dir(data_dir, session) / "assertions.jsonl"
    if not p.exists():
        return []
    rows: list[dict] = []
    try:
        content = p.read_text(encoding="utf-8")
    except OSError:
        return []
    for line in content.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            row.setdefault("anchor", {})
            if isinstance(row["anchor"], dict):
                row["anchor"].setdefault("session", session)
            rows.append(row)
    return rows


def has_full_session_rows(data_dir: Path | str, session: str) -> bool:
    """场次是否已有落盘断言文件（空文件也算存在）。"""
    return (full_session_dir(data_dir, session) / "assertions.jsonl").is_file()


def _meta_int(meta: dict | None, key: str) -> int:
    try:
        return int((meta or {}).get(key) or 0)
    except (TypeError, ValueError):
        return 0


def meta_stats(meta: dict | None) -> dict[str, int]:
    """抽取完成度指标：已覆盖块、失败块、保留断言数。"""
    m = meta or {}
    return {
        "chunks": _meta_int(m, "chunks"),
        "covered": _meta_int(m, "cached_chunks") + _meta_int(m, "fetched_chunks"),
        "failed": (
            _meta_int(m, "parse_errors")
            + _meta_int(m, "missing_chunks")
            + _meta_int(m, "truncated_chunks")
        ),
        "kept": _meta_int(m, "kept"),
    }


def meta_is_incomplete(meta: dict | None) -> bool:
    """本次抽取是否不完整（缺块 / 失败 / 截断 / 取消）。"""
    m = meta or {}
    return bool(
        _meta_int(m, "parse_errors")
        or _meta_int(m, "missing_chunks")
        or _meta_int(m, "truncated_chunks")
        or m.get("cancelled")
    )


def describe_incomplete(meta: dict | None) -> str:
    """把不完整原因压缩成一行，供 health / problems 展示。"""
    m = meta or {}
    parts: list[str] = []
    mc = _meta_int(m, "missing_chunks")
    pe = _meta_int(m, "parse_errors")
    tc = _meta_int(m, "truncated_chunks")
    if mc:
        parts.append(f"{mc}块未覆盖")
    if pe:
        parts.append(f"{pe}块失败")
    if tc:
        parts.append(f"{tc}块截断")
    if m.get("cancelled"):
        parts.append("任务取消")
    return "、".join(parts) or "结果不完整"


def should_preserve_full_session(
    *,
    existing_meta: dict | None,
    existing_rows_present: bool,
    digest_sha: str,
    new_meta: dict | None,
) -> bool:
    """本次重算不完整、且磁盘上已有更完整的同源结果时，应保留旧结果。

    只有 digest 相同（同一份要点）才允许保留，避免把旧内容套到新稿上。
    首次产物（没有旧 rows/meta）不保留，部分结果照常落盘。
    """
    if not existing_meta or not existing_rows_present:
        return False
    if str((existing_meta or {}).get("digest_sha") or "") != str(digest_sha or ""):
        return False
    if not meta_is_incomplete(new_meta):
        return False
    old = meta_stats(existing_meta)
    new = meta_stats(new_meta)
    old_score = (old["covered"] - old["failed"], old["kept"])
    new_score = (new["covered"] - new["failed"], new["kept"])
    return old_score > new_score


# ── 逐字稿时间戳反查 ──────────────────────────────────────────────────────────────

def load_session_segments(md_path: Path | str) -> list[dict]:
    """从 md 同目录加载对应场次 JSON 的 `segments`（优先同 stem，否则取最新 .json）。"""
    p = Path(md_path)
    parent = p.parent
    if not parent.exists():
        return []
    candidate = p.with_suffix(".json")
    if not candidate.is_file():
        jsons = sorted(
            (j for j in parent.glob("*.json") if j.is_file()),
            key=lambda j: (j.stat().st_mtime, j.name),
        )
        if not jsons:
            return []
        candidate = jsons[-1]
    data = _read_json_dict(candidate)
    segs = data.get("segments")
    if not isinstance(segs, list):
        return []
    return [s for s in segs if isinstance(s, dict)]


def _norm_for_match(text: str) -> str:
    """保留中英文与数字并转小写，消除标点和空白对二元组匹配的影响。"""
    out: list[str] = []
    for ch in (text or "").lower():
        if ch.isalnum() or "\u4e00" <= ch <= "\u9fff":
            out.append(ch)
    return "".join(out)


def _char_bigrams(norm_text: str) -> set[str]:
    if not norm_text:
        return set()
    if len(norm_text) == 1:
        return {norm_text}
    return {norm_text[i:i + 2] for i in range(len(norm_text) - 1)}


def _seg_bounds(seg: dict) -> tuple[float, float] | None:
    try:
        start = float(seg["start"])
        end = float(seg["end"])
    except (KeyError, TypeError, ValueError):
        return None
    if end < start:
        end = start
    return start, end


def locate_transcript_ts(
    quote: str,
    numbers: list[str],
    segments: list[dict],
) -> str | None:
    """根据 quote 的字符二元组与数字重叠度，在逐字稿 segments 中反查最接近的时间段。"""
    if not quote or not segments:
        return None
    q_norm = _norm_for_match(quote)
    q_bg = _char_bigrams(q_norm)
    if not q_bg:
        return None
    num_list = [str(n).strip() for n in (numbers or []) if str(n).strip()]

    candidates: list[tuple[float, float, int, int, int, float, float]] = []

    def score_window(raw_text: str, start: float, end: float, seg_count: int) -> None:
        w_norm = _norm_for_match(raw_text)
        w_bg = _char_bigrams(w_norm)
        if not w_bg:
            return
        bg_hits = len(q_bg & w_bg)
        if bg_hits == 0:
            return
        bg_recall = bg_hits / len(q_bg)
        num_hits = sum(1 for n in num_list if n in raw_text or n.lower() in w_norm)
        num_recall = (num_hits / len(num_list)) if num_list else 0.0
        primary = (0.7 * bg_recall + 0.3 * num_recall) if num_list else bg_recall
        dice = (2.0 * bg_hits) / (len(q_bg) + len(w_bg))
        candidates.append((round(primary, 6), dice, -seg_count, bg_hits, num_hits, start, end))

    valid_segs: list[tuple[str, float, float]] = []
    for seg in segments:
        bounds = _seg_bounds(seg)
        raw_t = str(seg.get("text") or "")
        if bounds is None or not raw_t.strip():
            continue
        valid_segs.append((raw_t, bounds[0], bounds[1]))

    for idx, (raw_t, s0, e0) in enumerate(valid_segs):
        score_window(raw_t, s0, e0, 1)
        if idx + 1 < len(valid_segs):
            raw_t2, _s1, e1 = valid_segs[idx + 1]
            score_window(raw_t + raw_t2, s0, e1, 2)

    if not candidates:
        return None

    best = max(candidates)
    _primary, _dice, _neg_cnt, best_bg_hits, best_num_hits, start, end = best
    best_bg_recall = best_bg_hits / len(q_bg)

    if len(q_bg) <= 2:
        ok = best_bg_hits >= 1 and best_bg_recall >= 0.5
    else:
        ok = best_bg_hits >= 2 and (
            best_bg_recall >= 0.22
            or (best_num_hits >= 1 and best_bg_hits >= 3 and best_bg_recall >= 0.12)
        )
    if not ok:
        return None
    return _render._fmt_span(start, end)


# ── 人工覆写与增量快照 ────────────────────────────────────────────────────────────

def overrides_path(data_dir: Path | str) -> Path:
    return root(data_dir) / "overrides.json"


def load_overrides(data_dir: Path | str) -> dict:
    return _read_json_dict(overrides_path(data_dir))


def save_overrides(data_dir: Path | str, data: dict) -> Path:
    p = overrides_path(data_dir)
    atomic_write_json(p, data)
    return p


def _read_jsonl_rows(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows: list[dict] = []
    try:
        content = path.read_text(encoding="utf-8")
    except OSError:
        return []
    for line in content.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def read_published_rows(data_dir: Path | str) -> list[dict]:
    """读取当前已发布断言（all_assertions.jsonl，缺失时回退到最近快照）。"""
    rows = _read_jsonl_rows(root(data_dir) / "all_assertions.jsonl")
    if rows:
        return rows
    return read_latest_snapshot_rows(data_dir)


def read_latest_snapshot_rows(data_dir: Path | str) -> list[dict]:
    """读取最近一份已发布快照里的断言列表。"""
    snap = read_latest_snapshot(data_dir)
    if not snap:
        return []
    raw = snap[1].get("rows")
    if not isinstance(raw, list):
        return []
    return [r for r in raw if isinstance(r, dict)]


def set_override_for_id(
    data_dir: Path | str,
    assertion_id: str,
    status: str,
    note: str = "",
    *,
    updated_at: str = "",
) -> dict:
    """把 UI/CLI 传入的断言编号解析成稳定内容+来源身份后落盘。

    能解析到已发布断言时，键为 `profile.row_identity` 生成的稳定身份；
    解析不到时仍保存为旧编号键，但标记 `resolved=False`，重算时不会静默套用。
    """
    from . import profile as profile_mod

    aid = str(assertion_id or "").strip()
    if not aid:
        raise ValueError("assertion_id 不能为空")
    overrides = load_overrides(data_dir)
    rows = read_published_rows(data_dir)
    match = profile_mod.find_row_by_assertion_id(rows, aid)

    if match is not None:
        ident = profile_mod.row_identity(match)
        entry = profile_mod.build_override_entry(
            match, status, note, assertion_id=aid, updated_at=updated_at
        )
        # 旧编号键若存在，迁移后删除，避免同一裁决出现两份
        overrides.pop(aid, None)
        overrides[ident] = entry
        save_overrides(data_dir, overrides)
        return {"key": ident, "entry": entry, "resolved": True, "identity": ident}

    if aid.startswith("ov:"):
        entry = dict(overrides.get(aid) or {})
        entry.update({
            "status": status,
            "note": str(note or ""),
            "updated_at": updated_at,
            "identity": aid,
            "resolved": True,
        })
        overrides[aid] = entry
        save_overrides(data_dir, overrides)
        return {"key": aid, "entry": entry, "resolved": True, "identity": aid}

    entry = {
        "status": status,
        "note": str(note or ""),
        "updated_at": updated_at,
        "identity": "",
        "assertion_id": aid,
        "resolved": False,
    }
    overrides[aid] = entry
    save_overrides(data_dir, overrides)
    return {"key": aid, "entry": entry, "resolved": False, "identity": ""}


def delete_override_for_id(data_dir: Path | str, assertion_id: str) -> dict:
    """按稳定身份 / 断言编号 / 旧键删除裁决，编号对应多条时不猜。"""
    from . import profile as profile_mod

    aid = str(assertion_id or "").strip()
    overrides = load_overrides(data_dir)
    if not aid:
        return {
            "key": "",
            "deleted": False,
            "ambiguous": False,
            "count": len(overrides),
        }
    removed_key = ""
    removed: dict | None = None

    if aid in overrides:
        removed_key = aid
        removed = overrides.pop(aid)
    else:
        # 优先用当前已发布断言把编号解析成稳定身份
        match = profile_mod.find_row_by_assertion_id(read_published_rows(data_dir), aid)
        if match is not None:
            ident = profile_mod.row_identity(match)
            if ident in overrides:
                removed_key = ident
                removed = overrides.pop(ident)

        if removed is None:
            matches = [
                k for k, v in overrides.items()
                if isinstance(v, dict)
                and (str(v.get("identity") or "") == aid
                     or str(v.get("assertion_id") or "") == aid)
            ]
            if len(matches) == 1:
                removed_key = matches[0]
                removed = overrides.pop(matches[0])
            elif len(matches) > 1:
                return {
                    "key": "",
                    "deleted": False,
                    "ambiguous": True,
                    "count": len(overrides),
                }

    if removed is not None:
        save_overrides(data_dir, overrides)
    return {
        "key": removed_key,
        "deleted": removed is not None,
        "ambiguous": False,
        "count": len(overrides),
    }


def write_snapshot(data_dir: Path | str, label: str, payload: dict) -> Path:
    p = root(data_dir) / "snapshots" / f"{safe_filename(label)}.json"
    atomic_write_json(p, payload)
    return p


def read_snapshots(data_dir: Path | str) -> list[tuple[str, dict]]:
    """读取全部快照，按 `generated_at` 升序（缺失时按标签）排列。"""
    snap_dir = root(data_dir) / "snapshots"
    if not snap_dir.is_dir():
        return []
    out: list[tuple[str, dict]] = []
    for p in snap_dir.glob("*.json"):
        if not p.is_file():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            out.append((p.stem, data))
    out.sort(key=lambda item: (str(item[1].get("generated_at") or ""), item[0]))
    return out


def read_latest_snapshot(
    data_dir: Path | str,
    exclude_label: str = "",
) -> tuple[str, dict] | None:
    snap_dir = root(data_dir) / "snapshots"
    if not snap_dir.exists():
        return None
    excluded = {exclude_label, safe_filename(exclude_label)} if exclude_label else set()
    files = sorted(
        (p for p in snap_dir.glob("*.json") if p.is_file() and p.stem not in excluded),
        key=lambda p: (p.stat().st_mtime, p.stem),
        reverse=True,
    )
    for p in files:
        if not p.exists():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            return p.stem, data
    return None


def write_named_markdown(data_dir: Path | str, rel_path: str, text: str) -> Path:
    """在 `<data_dir>/insights/<rel_path>` 下原子写入命名 Markdown 文件。"""
    base = root(data_dir).resolve()
    target = (base / rel_path).resolve()
    if base not in target.parents:
        raise ValueError(f"rel_path escapes insights root: {rel_path}")
    atomic_write_text(target, text)
    return target
