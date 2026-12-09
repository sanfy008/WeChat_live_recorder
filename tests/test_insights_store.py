"""落盘与扫描。

最要紧的一条：**逐字稿排在前面**的老格式必须也能取到要点。
试点就是在这里静默丢了 7 场 / 9 场，而且不报错。
"""

from __future__ import annotations

import json

from wxlive.insights import store

DIGEST = "# AI 整理要点\n\n## 一句话概括\n天河区民办，鸡娃型。\n\n## 主要话题\n- 华实重点班均分 721。\n"
BODY = "# 微信直播逐字稿（2026-12-08 粤知升初）\n\n**[00:00-00:30]** 华实这个学校怎么样。\n"


def _write(p, text):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def test_scan_handles_both_layouts(tmp_path):
    base = tmp_path / "transcripts"
    _write(base / "s_digest_first" / "a.md", DIGEST + "\n" + BODY)
    _write(base / "s_body_first" / "b.md", BODY + "\n" + DIGEST)
    got = {s.session: s for s in store.scan_transcripts(base)}
    assert set(got) == {"s_digest_first", "s_body_first"}
    for s in got.values():
        assert "721" in s.digest, f"{s.session} 要点没取到"
        assert "逐字稿" not in s.digest
        assert "逐字稿" in s.body


def test_scan_picks_latest_md(tmp_path):
    base = tmp_path / "transcripts"
    d = base / "s1"
    _write(d / "old.md", "# AI 整理要点\n\n## 一句话概括\n旧版本。\n")
    _write(d / "new.md", DIGEST)
    import os, time
    os.utime(d / "old.md", (time.time() - 100, time.time() - 100))
    got = store.scan_transcripts(base)
    assert len(got) == 1 and "721" in got[0].digest


def test_cache_key_changes_with_digest(tmp_path):
    data = tmp_path
    store.write_session(data, "华实", "s1", [{"claim": "x"}],
                        {"digest_sha": "aaa", "model": "m", "prompt_version": "v"})
    assert store.is_cached(data, "华实", "s1", digest_sha_value="aaa",
                           model="m", prompt_version="v")
    assert not store.is_cached(data, "华实", "s1", digest_sha_value="bbb",
                               model="m", prompt_version="v")
    assert not store.is_cached(data, "华实", "s1", digest_sha_value="aaa",
                               model="m2", prompt_version="v")


def test_write_session_roundtrip_and_order(tmp_path):
    rows = [{"id": "HS-002", "claim": "b", "anchor": {"session": "s2"}},
            {"id": "HS-001", "claim": "a", "anchor": {"session": "s1"}}]
    store.write_session(tmp_path, "华实", "s1", rows, {"digest_sha": "x"})
    got = store.read_assertions(tmp_path, "华实")
    assert [r["id"] for r in got] == ["HS-002", "HS-001"]
    meta = json.loads((store.session_dir(tmp_path, "华实", "s1") / "meta.json")
                      .read_text(encoding="utf-8"))
    assert meta["digest_sha"] == "x"


def test_write_session_stamps_session_on_every_row(tmp_path):
    """回归：漏盖 session 会让所有场次并成一场，跨场去重还会误删。"""
    rows = [{"claim": "a"}, {"claim": "b"}]
    store.write_session(tmp_path, "华实", "s1", rows, {"digest_sha": "x"})
    got = store.read_assertions(tmp_path, "华实")
    assert all(r["anchor"]["session"] == "s1" for r in got)


def test_same_claim_in_two_sessions_is_not_merged(tmp_path):
    store.write_session(tmp_path, "华实", "s1", [{"claim": "均分第一"}], {})
    store.write_session(tmp_path, "华实", "s2", [{"claim": "均分第一"}], {})
    got = store.read_assertions(tmp_path, "华实")
    assert len(got) == 2
    assert {r["anchor"]["session"] for r in got} == {"s1", "s2"}


def test_failed_session_is_not_cached(tmp_path):
    """回归：一次限流失败被当成「已完成」，之后永远不再重跑。"""
    store.write_session(tmp_path, "华实", "s1", [],
                        {"digest_sha": "aaa", "model": "m", "prompt_version": "v",
                         "parse_errors": 1})
    assert not store.is_cached(tmp_path, "华实", "s1", digest_sha_value="aaa",
                               model="m", prompt_version="v")


def test_truncated_session_is_not_cached(tmp_path):
    store.write_session(tmp_path, "华实", "s1", [],
                        {"digest_sha": "aaa", "model": "m", "prompt_version": "v",
                         "truncated_chunks": 1})
    assert not store.is_cached(tmp_path, "华实", "s1", digest_sha_value="aaa",
                               model="m", prompt_version="v")
