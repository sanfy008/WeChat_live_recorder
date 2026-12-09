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

from .. import mdview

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
    if meta.get("parse_errors") or meta.get("truncated_chunks"):
        # 有失败/截断的场次不能算「已完成」，否则一次限流就被永久缓存成空结果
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
