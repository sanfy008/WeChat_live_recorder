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


def test_chunk_cache_roundtrip_and_invalidation(tmp_path):
    sess = "20261208_200113_粤知升初_stream"
    sha = "0123456789abcdef"
    assert store.read_chunk_cache(tmp_path, sess, sha, model="m1", prompt_version="v1") is None

    payload = {
        "model": "m1",
        "prompt_version": "v1",
        "parse_error": "",
        "truncated": False,
        "rows": [{"claim": "华实均分721"}],
    }
    p = store.write_chunk_cache(tmp_path, sess, sha, payload)
    assert p == store.chunk_cache_path(tmp_path, sess, sha)
    assert store.read_chunk_cache(tmp_path, sess, sha, model="m1", prompt_version="v1") == payload
    assert store.read_chunk_cache(tmp_path, sess, sha, model="m2", prompt_version="v1") is None
    assert store.read_chunk_cache(tmp_path, sess, sha, model="m1", prompt_version="v2") is None

    # 失败/截断结果不得覆盖已成功缓存（防并发/切模型重试冲掉有效结果）
    store.write_chunk_cache(tmp_path, sess, sha, {**payload, "parse_error": "llm_error:502"})
    assert store.read_chunk_cache(tmp_path, sess, sha, model="m1", prompt_version="v1") == payload

    store.write_chunk_cache(tmp_path, sess, sha, {**payload, "truncated": True})
    assert store.read_chunk_cache(tmp_path, sess, sha, model="m1", prompt_version="v1") == payload

    # 新分块首次写入失败或截断时，不命中缓存
    sha_err = "fedcba9876543210"
    store.write_chunk_cache(tmp_path, sess, sha_err, {**payload, "parse_error": "llm_error:502"})
    assert store.read_chunk_cache(tmp_path, sess, sha_err, model="m1", prompt_version="v1") is None

    sha_trunc = "1122334455667788"
    store.write_chunk_cache(tmp_path, sess, sha_trunc, {**payload, "truncated": True})
    assert store.read_chunk_cache(tmp_path, sess, sha_trunc, model="m1", prompt_version="v1") is None


def test_full_session_meta_and_rows_roundtrip(tmp_path):
    sess = "s_full"
    assert store.read_full_session_meta(tmp_path, sess) == {}
    assert store.read_full_session_rows(tmp_path, sess) == []

    store.write_full_session_meta(tmp_path, sess, {"chunks": 3, "cached_chunks": 1})
    assert store.read_full_session_meta(tmp_path, sess) == {"chunks": 3, "cached_chunks": 1}

    store.write_full_session_rows(tmp_path, sess, [{"claim": "a"}, {"claim": "b"}])
    got = store.read_full_session_rows(tmp_path, sess)
    assert len(got) == 2
    assert all(r["anchor"]["session"] == sess for r in got)


def test_load_session_segments_and_locate_ts(tmp_path):
    sess_dir = tmp_path / "transcripts" / "s1"
    sess_dir.mkdir(parents=True)
    md_path = sess_dir / "rec.md"
    md_path.write_text("# 标题", encoding="utf-8")
    assert store.load_session_segments(md_path) == []

    segs = [
        {"start": 10.0, "end": 22.0, "text": "大家好，欢迎来到今晚的广州小升初直播间。"},
        {"start": 125.0, "end": 140.0, "text": "有家长问天河华实今年中考情况，"},
        {"start": 140.0, "end": 158.0, "text": "重点班均分有721分，学费4.2万一学期。"},
        {"start": 3665.0, "end": 3685.0, "text": "最后提醒一下简历投递在三月份就要准备好。"},
    ]
    (sess_dir / "rec.json").write_text(
        json.dumps({"segments": segs}, ensure_ascii=False), encoding="utf-8"
    )
    loaded = store.load_session_segments(md_path)
    assert len(loaded) == 4

    # 命中单句
    ts_single = store.locate_transcript_ts("重点班均分有721分，学费4.2万", ["721", "4.2"], loaded)
    assert ts_single == "02:20-02:38"

    # 跨两句命中
    ts_two = store.locate_transcript_ts("天河华实今年中考重点班均分721分", ["721"], loaded)
    assert ts_two == "02:05-02:38"

    # 超过 1 小时格式为 h:mm:ss-h:mm:ss
    ts_hour = store.locate_transcript_ts("简历投递在三月份就要准备好", [], loaded)
    assert ts_hour == "1:01:05-1:01:25"

    # 完全无关的文本不得乱匹配
    assert store.locate_transcript_ts("玉岩中学宿舍有空调和独立卫浴", ["800"], loaded) is None


def test_meta_incomplete_and_preserve_decision(tmp_path):
    old = {
        "digest_sha": "same",
        "chunks": 3,
        "cached_chunks": 2,
        "fetched_chunks": 1,
        "kept": 5,
    }
    partial = {
        "digest_sha": "same",
        "chunks": 3,
        "cached_chunks": 1,
        "fetched_chunks": 0,
        "missing_chunks": 2,
        "kept": 2,
    }
    assert store.meta_is_incomplete(partial)
    assert not store.meta_is_incomplete(old)
    assert store.should_preserve_full_session(
        existing_meta=old,
        existing_rows_present=True,
        digest_sha="same",
        new_meta=partial,
    )
    # 首次产物不保留（没有旧 rows/meta）
    assert not store.should_preserve_full_session(
        existing_meta={},
        existing_rows_present=False,
        digest_sha="same",
        new_meta=partial,
    )
    # 不同源稿不允许保留
    assert not store.should_preserve_full_session(
        existing_meta=old,
        existing_rows_present=True,
        digest_sha="changed",
        new_meta=partial,
    )
    # 新结果完整时正常覆盖
    assert not store.should_preserve_full_session(
        existing_meta=old,
        existing_rows_present=True,
        digest_sha="same",
        new_meta={**old, "kept": 4},
    )
    # 旧结果反而不如新结果时也不保留
    assert not store.should_preserve_full_session(
        existing_meta={**old, "parse_errors": 2, "kept": 1},
        existing_rows_present=True,
        digest_sha="same",
        new_meta={**partial, "missing_chunks": 1, "cached_chunks": 2, "kept": 3},
    )


def test_cancelled_or_missing_session_is_not_cached(tmp_path):
    store.write_session(tmp_path, "华实", "s1", [],
                        {"digest_sha": "aaa", "model": "m", "prompt_version": "v",
                         "cancelled": True})
    assert not store.is_cached(tmp_path, "华实", "s1", digest_sha_value="aaa",
                               model="m", prompt_version="v")
    store.write_session(tmp_path, "华实", "s2", [],
                        {"digest_sha": "aaa", "model": "m", "prompt_version": "v",
                         "missing_chunks": 1})
    assert not store.is_cached(tmp_path, "华实", "s2", digest_sha_value="aaa",
                               model="m", prompt_version="v")


def test_overrides_snapshots_and_named_markdown(tmp_path):
    assert store.load_overrides(tmp_path) == {}
    store.save_overrides(tmp_path, {"rules": [{"id": "OV-1", "action": "hide"}]})
    assert store.load_overrides(tmp_path) == {"rules": [{"id": "OV-1", "action": "hide"}]}

    assert store.read_latest_snapshot(tmp_path) is None
    store.write_snapshot(tmp_path, "2026-12-01", {"count": 10})
    store.write_snapshot(tmp_path, "2026-12-02", {"count": 15})

    latest = store.read_latest_snapshot(tmp_path)
    assert latest == ("2026-12-02", {"count": 15})
    prev = store.read_latest_snapshot(tmp_path, exclude_label="2026-12-02")
    assert prev == ("2026-12-01", {"count": 10})

    # 按 generated_at 升序读取全部快照，供旧编号按裁决时间迁移
    store.write_snapshot(tmp_path, "2026-12-03", {
        "generated_at": "2026-12-03T08:00:00", "rows": [],
    })
    labels = [label for label, _ in store.read_snapshots(tmp_path)]
    assert labels == ["2026-12-01", "2026-12-02", "2026-12-03"]

    md_out = store.write_named_markdown(tmp_path, "schools/华实.md", "# 华实\n")
    assert md_out == (store.root(tmp_path) / "schools" / "华实.md").resolve()
    assert md_out.read_text(encoding="utf-8") == "# 华实\n"


def test_no_fetch_reuses_cache_written_under_another_model(tmp_path):
    """秒级重算（no_fetch）不该因为模型名不同就当成「没抽过」。

    实测 2026-12-11：库里 211 个块分属 5 个模型名，按名匹配时整库命中不了，
    49 场里 40 多场被标成 recompute_incomplete + preserved_previous。
    """
    from wxlive.insights import extract, schema

    payload = {
        "session": "s1", "chunk_idx": 0, "chunk_sha": "abc",
        "model": "asari/deepseek-v4.1-flash-1017", "prompt_version": extract.FULL_PROMPT_VERSION,
        "truncated": False, "parse_error": "", "rows": [{"claim": "c1"}],
    }
    store.write_chunk_cache(tmp_path, "s1", "abc", payload)

    # 严格模式：模型不匹配 → 不命中
    assert store.read_chunk_cache(
        tmp_path, "s1", "abc", model="group/deepseek",
        prompt_version=extract.FULL_PROMPT_VERSION,
    ) is None
    # no_fetch：model="" 且 allowed_models=None → 命中
    got = store.read_chunk_cache(
        tmp_path, "s1", "abc", model="",
        prompt_version=extract.FULL_PROMPT_VERSION, allowed_models=None,
    )
    assert got is not None and got["model"].startswith("asari/")
