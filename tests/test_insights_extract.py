"""抽取层：不联网，靠注入假的 LLM 调用验证解析与截断信号。"""

from __future__ import annotations

import json

from wxlive.insights import extract, registry

ENT = registry.Entity(key="华实", prefix="HS", aliases=["华实", "天河华实"],
                      exclude=["黄埔华实"], ambiguous=[])


def test_chunk_text_keeps_every_line_and_respects_limit():
    text = "\n".join(f"- 第{i}行：华实的一些说明文字，用来凑长度。" for i in range(200))
    chunks = extract.chunk_text(text, limit=500)
    assert len(chunks) > 1
    assert all(len(c) <= 500 + 40 for c in chunks)
    assert sum(len(c.splitlines()) for c in chunks) == 200


def test_parse_array_accepts_fence_and_plain():
    rows, err = extract._parse_array('```json\n[{"claim":"x"}]\n```')
    assert err == "" and rows == [{"claim": "x"}]
    rows, err = extract._parse_array('[{"claim":"y"}]')
    assert err == "" and rows == [{"claim": "y"}]


def test_parse_array_reports_failure_instead_of_silently_empty():
    rows, err = extract._parse_array("模型说了一堆话但没有数组")
    assert rows == [] and err == "no_array"
    rows, err = extract._parse_array("[{bad json}]")
    assert rows == [] and err.startswith("json_error")


def test_prompt_states_exclusions_and_verbatim_rules():
    p = extract.build_prompt(ENT, "- 华实重点班均分 721。")
    assert "黄埔华实" in p          # 排除项必须写进 prompt
    assert "逐字复制" in p
    assert "不许换算" in p
    assert "分别成条" in p


def test_extract_session_propagates_truncation(monkeypatch):
    monkeypatch.setattr(extract, "CHUNK_GAP_SECONDS", 0)
    def fake(messages, **kw):
        return '[{"claim":"华实均分721","attr":"成绩","quote":"华实均分721"}]', \
               {"truncated": True, "usage": {"total_tokens": 10}}, 1

    monkeypatch.setattr(extract.postprocess, "_complete_multi_with_retry", fake)
    res = extract.extract_session(ENT, "- 华实均分721。", extract.LlmConfig("e", "k", "m"))
    assert res.chunks == 1
    assert res.truncated_chunks == 1     # 截断必须带出来，不能当抽完了
    assert len(res.rows) == 1
    assert res.usage["total_tokens"] == 10


def test_extract_session_surfaces_llm_error(monkeypatch):
    def boom(messages, **kw):
        raise TimeoutError("read timeout")

    monkeypatch.setattr(extract.postprocess, "_complete_multi_with_retry", boom)
    res = extract.extract_session(ENT, "- 华实。", extract.LlmConfig("e", "k", "m"))
    assert res.parse_errors == 1
    assert res.rows == []


def test_block_level_does_not_retry(monkeypatch):
    monkeypatch.setattr(extract, "CHUNK_GAP_SECONDS", 0)
    """块级不自己重试：网关 502 是批量性的，单块死等会把整轮吞吐拖死。

    重试交给 `_complete_multi_with_retry` 内部退避 + build 的 --rounds 补跑。
    """
    calls = {"n": 0}

    def flaky(messages, **kw):
        calls["n"] += 1
        raise TimeoutError("read timeout")

    monkeypatch.setattr(extract.postprocess, "_complete_multi_with_retry", flaky)
    res = extract.extract_session(ENT, "- 华实均分721。", extract.LlmConfig("e", "k", "m"))
    assert calls["n"] == 1, "块级不应再自己重试"
    assert res.parse_errors == 1 and res.rows == []


def test_persistent_llm_error_keeps_message(monkeypatch):
    monkeypatch.setattr(extract, "CHUNK_GAP_SECONDS", 0)
    def boom(messages, **kw):
        raise TimeoutError("read timeout")

    monkeypatch.setattr(extract.postprocess, "_complete_multi_with_retry", boom)
    monkeypatch.setattr(extract.time, "sleep", lambda *_: None)
    res = extract.extract_session(ENT, "- 华实均分721。", extract.LlmConfig("e", "k", "m"))
    assert res.parse_errors == 1
    assert res.error_samples and "llm_error" in res.error_samples[0]


def test_truncated_json_is_repaired_not_dropped():
    """输出被截断时要保住已完成的条目，不能整块丢。"""
    text = '[{"claim":"a"},{"claim":"b"},{"claim":"c'
    rows, err = extract._parse_array(text)
    assert err == ""
    assert [r["claim"] for r in rows] == ["a", "b"]


def test_repair_gives_up_on_garbage():
    assert extract._repair_truncated_array("[{not json at all") is None
