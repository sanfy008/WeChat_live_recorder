"""抽取层：不联网，靠注入假的 LLM 调用验证解析与截断信号。"""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request

import pytest

from wxlive.insights import blocks, extract, registry, schema, store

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
    assert "校方宣讲口播" in p
    assert "官方口径" in p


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


def test_build_full_prompt_covers_dual_axis_and_rules():
    p = extract.build_full_prompt(
        "## 主要话题\n- 天河华实重点班均分721分，学费443000。",
        "20261208_200113_粤知升初_stream",
        school_hints=["华实", "天省"],
        topic_names=["密考与点招", "摇号与对口政策"],
    )
    assert 'kind="school"' in p
    assert 'kind="topic"' in p
    assert "华实、天省" in p
    assert "密考与点招、摇号与对口政策" in p
    assert "sub_topic" in p and "section" in p
    assert "443000" in p and "逐字复制" in p
    assert "校方宣讲口播" in p
    assert "官方口径" in p
    for attr in schema.SCHOOL_ATTRS:
        assert attr in p
    for attr in schema.TOPIC_ATTRS:
        assert attr in p


def test_extract_session_full_partial_502_recovery_and_cache(tmp_path, monkeypatch):
    # 构造足够长以切成 2 块的 digest
    monkeypatch.setattr(extract, "CHUNK_CHARS", 60)
    digest = (
        "## 学校信息\n"
        "- 天河华实今年重点班均分721分，天河区排名靠前，管理严格。\n\n"
        "## 政策解读\n"
        "- 密考窗口集中在12月到次年3月，摇号与对口政策保持稳定。"
    )
    chunks = blocks.chunk_digest_for_full(digest, limit=60)
    assert len(chunks) == 2

    sd = store.SessionDigest(
        session="20261208_200113_粤知升初_stream",
        md_path=tmp_path / "rec.md",
        digest=digest,
    )
    cfg = extract.LlmConfig("http://fake", "key", "model-x")

    sleeps: list[float] = []
    monkeypatch.setattr(extract.time, "sleep", lambda s: sleeps.append(s))

    # 第一轮：第 1 块成功并落盘，第 2 块 502 失败
    calls_round1: list[str] = []

    def fake_round1(messages, **kw):
        calls_round1.append(kw["label"])
        if len(calls_round1) == 1:
            return (
                json.dumps([
                    {
                        "kind": "school",
                        "entity": "华实",
                        "entity_raw": "天河华实",
                        "attr": "成绩",
                        "sub_topic": "重点班均分",
                        "section": "## 学校信息",
                        "claim": "天河华实重点班均分721分",
                        "numbers": ["721"],
                        "period": "今年",
                        "evidence_level": "主播自述",
                        "confidence": "high",
                        "quote": "天河华实今年重点班均分721分",
                    }
                ], ensure_ascii=False),
                {"truncated": False, "usage": {"total_tokens": 100}},
                0,
            )
        raise RuntimeError("HTTP 502 Bad Gateway")

    monkeypatch.setattr(extract.postprocess, "_complete_multi_with_retry", fake_round1)
    res1 = extract.extract_session_full(sd, cfg, data_dir=tmp_path, gap_seconds=1.5)
    assert res1.chunks == 2
    assert res1.fetched_chunks == 2
    assert res1.cached_chunks == 0
    assert res1.parse_errors == 1
    assert len(res1.rows) == 1
    assert res1.rows[0]["anchor"] == {
        "session": "20261208_200113_粤知升初_stream",
        # 分块编号必须落盘：否则最终 all_assertions.jsonl 无法按块审计产出
        "chunk": 0,
        "date": "2026-12-08",
        "channel": "粤知升初",
        "section": "## 学校信息",
    }
    assert sleeps == [1.5]  # 两次网络请求之间睡 1 次

    # 第二轮：第 1 块命中缓存直接跳过，只补拉第 2 块，且缓存命中后不再 sleep
    sleeps.clear()
    calls_round2: list[str] = []

    def fake_round2(messages, **kw):
        calls_round2.append(kw["label"])
        assert kw["max_tokens"] == extract.FULL_MAX_TOKENS
        return (
            json.dumps([
                {
                    "kind": "topic",
                    "entity": "密考与点招",
                    "entity_raw": "密考",
                    "attr": "时间节点",
                    "sub_topic": "密考窗口",
                    "section": "## 政策解读",
                    "claim": "密考窗口集中在12月到次年3月",
                    "numbers": ["12", "3"],
                    "period": None,
                    "evidence_level": "主播自述",
                    "confidence": "high",
                    "quote": "密考窗口集中在12月到次年3月",
                }
            ], ensure_ascii=False),
            {"truncated": False, "usage": {"total_tokens": 80}},
            0,
        )

    monkeypatch.setattr(extract.postprocess, "_complete_multi_with_retry", fake_round2)
    res2 = extract.extract_session_full(sd, cfg, data_dir=tmp_path, gap_seconds=1.5)
    assert len(calls_round2) == 1
    assert res2.chunks == 2
    assert res2.cached_chunks == 1
    assert res2.fetched_chunks == 1
    assert res2.parse_errors == 0
    assert len(res2.rows) == 2
    assert sleeps == []  # 只有 1 次真实网络请求，不睡眠


def test_extract_session_full_no_fetch_and_force(tmp_path, monkeypatch):
    monkeypatch.setattr(extract, "CHUNK_CHARS", 40)
    digest = "## 第一节\n- 华实重点班均分721分，管理非常严格。\n\n## 第二节\n- 执信今年指标到校情况整体保持稳定。"
    chunks = blocks.chunk_digest_for_full(digest, limit=40)
    assert len(chunks) == 2

    sd = store.SessionDigest(session="20261208_200113_粤知升初_stream", md_path=tmp_path / "r.md", digest=digest)
    cfg = extract.LlmConfig("http://fake", "key", "model-x")

    # 预先只缓存第 0 块
    store.write_chunk_cache(
        tmp_path,
        sd.session,
        chunks[0]["chunk_sha"],
        {
            "model": cfg.model,
            "prompt_version": extract.FULL_PROMPT_VERSION,
            "parse_error": "",
            "truncated": False,
            "rows": [{"kind": "school", "entity": "华实", "claim": "c0", "section": "## 第一节"}],
        },
    )

    def should_not_call(*args, **kwargs):
        raise AssertionError("no_fetch=True 时不应调用 LLM")

    monkeypatch.setattr(extract.postprocess, "_complete_multi_with_retry", should_not_call)
    res_nf = extract.extract_session_full(sd, cfg, data_dir=tmp_path, no_fetch=True)
    assert res_nf.chunks == 2
    assert res_nf.cached_chunks == 1
    assert res_nf.fetched_chunks == 0
    assert res_nf.missing_chunks == 1
    assert res_nf.parse_errors == 0
    assert len(res_nf.rows) == 1

    # force=True 应忽略已有缓存并重抽全部 2 块
    fetched_labels: list[str] = []

    def fake_force(messages, **kw):
        fetched_labels.append(kw["label"])
        return '[{"kind":"school","entity":"执信","claim":"cx"}]', {"truncated": False, "usage": {"total_tokens": 10}}, 0

    monkeypatch.setattr(extract.postprocess, "_complete_multi_with_retry", fake_force)
    res_force = extract.extract_session_full(sd, cfg, data_dir=tmp_path, force=True, gap_seconds=0)
    assert len(fetched_labels) == 2
    assert res_force.cached_chunks == 0
    assert res_force.fetched_chunks == 2
    assert res_force.missing_chunks == 0
    assert len(res_force.rows) == 2


def test_extract_chunk_raw_fast_failover_and_cancel(monkeypatch):
    """存在备用模型时零重试快切且收紧超时；触发 cancel_event 时不再继续尝试备用模型。"""
    import threading

    seen: list[dict] = []

    def fake_retry(messages, **kw):
        seen.append({
            "model": kw["model"],
            "delays": kw["retry_delays"],
            "timeout": kw["timeout"],
        })
        if kw["model"] == "m1":
            raise TimeoutError("timed out")
        return '[{"kind":"school","entity":"华实","claim":"c1"}]', {"truncated": False, "usage": {}}, 0

    monkeypatch.setattr(extract.postprocess, "_complete_multi_with_retry", fake_retry)
    cfg = extract.LlmConfig(
        "http://fake",
        "key",
        "m1",
        timeout=180,
        fallback_models=["m2"],
        auto_switch=True,
    )
    res = extract.extract_chunk_raw("prompt", cfg)
    assert res.model_used == "m2"
    assert len(res.rows) == 1
    # 流式下 timeout 是「多久没收到字节」的判死线，两个候选都按 STALL 收紧
    assert seen[0] == {"model": "m1", "delays": (), "timeout": extract.postprocess.STREAM_STALL_SECONDS}
    assert seen[1] == {"model": "m2", "delays": (3.0, 8.0), "timeout": extract.postprocess.STREAM_STALL_SECONDS}

    # 若在主模型失败后触发 cancel_event，应立即中断而不继续调备用模型
    seen.clear()
    ev = threading.Event()

    def cancel_on_m1(messages, **kw):
        seen.append({"model": kw["model"]})
        ev.set()
        raise TimeoutError("timed out")

    monkeypatch.setattr(extract.postprocess, "_complete_multi_with_retry", cancel_on_m1)
    res2 = extract.extract_chunk_raw("prompt", cfg, cancel_event=ev)
    assert [x["model"] for x in seen] == ["m1"]
    assert res2.parse_error.startswith("llm_error:TimeoutError")


# ---------- HTTP 400 结构化错误码：只认 model_not_found ----------
#
# 回归背景：主模型返回 HTTP 400 时，urllib 抛的是 `HTTPError`，其
# `str()` 只有「HTTP Error 400: Bad Request」，既不含响应体里的
# `error.code`，也无法据此区分「模型不存在」和「参数/鉴权错误」。
# 直接做字符串包含判断既会漏切，又可能把响应体里的密钥写进日志。
#
# 这里不 mock 抽取层，而是替换 `urllib.request.urlopen`，让**真实的
# HTTPError 对象**走完整链路：`_call` → `_complete_multi` →
# `_complete_multi_with_retry` → `extract_chunk_raw`。全程不联网。

def _http_error(status: int, body: dict, reason: str = "Bad Request") -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "http://fake/v1/chat/completions",
        status,
        reason,
        {},
        io.BytesIO(json.dumps(body, ensure_ascii=False).encode("utf-8")),
    )


def _ok_response(content: str) -> dict:
    return {
        "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
        "usage": {"total_tokens": 42},
    }


class _FakeResp:
    """假的 urlopen 响应：既能当整段 JSON 读，也能按 SSE 逐行迭代。

    `content_type` 决定走哪条路：`application/json` 触发流式请求的降级分支，
    `text/event-stream` 走真正的 SSE 解析。
    """

    def __init__(self, payload: dict | list[str], content_type: str = "application/json"):
        self._payload = payload
        self.headers = {"Content-Type": content_type}

    def read(self) -> bytes:
        return json.dumps(self._payload, ensure_ascii=False).encode("utf-8")

    def __iter__(self):
        for line in self._payload:  # type: ignore[union-attr]
            yield line.encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _sse(lines: list[str]) -> _FakeResp:
    return _FakeResp(lines, content_type="text/event-stream")


def _install_urlopen(monkeypatch, responses: list):
    """按调用顺序返回响应或抛出真实传输异常；记录每次请求的模型与超时。"""
    calls: list[dict] = []
    queue = list(responses)

    def fake_urlopen(req, timeout=None):
        payload = json.loads(req.data.decode())
        calls.append({"model": payload["model"], "timeout": timeout})
        item = queue.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item if hasattr(item, "headers") else _FakeResp(item)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    return calls


def test_http_400_model_not_found_switches_to_fallback(monkeypatch):
    calls = _install_urlopen(monkeypatch, [
        _http_error(400, {"error": {"code": "model_not_found",
                                   "message": "unknown model"}}),
        _ok_response('[{"kind":"school","entity":"华实","claim":"c1"}]'),
    ])
    cfg = extract.LlmConfig(
        "http://fake", "sk-test", "m1", timeout=180,
        fallback_models=["m2"], auto_switch=True,
    )

    res = extract.extract_chunk_raw("prompt", cfg)

    assert res.model_used == "m2"
    assert res.parse_error == ""
    assert len(res.rows) == 1
    # 主模型一次（有备用时零重试快切），备用模型一次；超时按流式判死线收紧。
    assert calls == [
        {"model": "m1", "timeout": extract.postprocess.STREAM_STALL_SECONDS},
        {"model": "m2", "timeout": extract.postprocess.STREAM_STALL_SECONDS},
    ]
    assert res.switched_from and res.switched_from[0].startswith("m1(")


@pytest.mark.parametrize("body", [
    # 其他业务错误码：不能误切
    {"error": {"code": "invalid_request_error", "message": "bad params",
               "api_key": "sk-SECRET-LEAK"}},
    # 近似但不精确：不能误切
    {"error": {"code": "model_not_found_v2"}},
    # 只把 code 写在 message 里、没有结构化 code：不能误切
    {"error": {"message": "model_not_found"}},
])
def test_http_400_without_exact_model_not_found_does_not_switch(monkeypatch, body):
    calls = _install_urlopen(monkeypatch, [_http_error(400, body)])
    cfg = extract.LlmConfig(
        "http://fake", "sk-test", "m1", timeout=180,
        fallback_models=["m2"], auto_switch=True,
    )

    res = extract.extract_chunk_raw("prompt", cfg)

    assert calls == [{"model": "m1", "timeout": extract.postprocess.STREAM_STALL_SECONDS}]
    assert res.model_used == "m1"
    assert res.rows == []
    # 错误文本只保留状态码，响应体（含密钥/正文）绝不回显。
    assert res.parse_error == "llm_error:HTTPError:HTTP 400"
    for token in ("SECRET", "bad params", "invalid_request_error", "model_not_found"):
        assert token not in res.parse_error


# ---------- 流式抽取：思考与正文分开，正文为空必须报错 ----------
#
# 回归背景（2026-12-11 实测同一块 2438 字，group/deepseek）：
#   8000  → 思考 15987 字、正文 0 字、无 finish；
#   16000 → 思考 34574 字、正文 2462 字、finish=length；
#   24000 → 思考 22407 字、正文 9116 字、finish=stop、25 条。
# 非流式请求要等整段生成完才返回，思考一长就撞 180s 读超时，
# 重试三次 = 9 分钟/块，日志里全是 `TimeoutError: The read operation timed out`。
# 所以：走 SSE（首包 0.9s、最大间隔 0.4s），只累积 delta.content；
# 正文为空时显式报 llm_empty_content，不能当成「抽到 0 条」。


def _sse_line(*, content: str | None = None, reasoning: str | None = None,
              finish: str | None = None, usage: dict | None = None) -> str:
    delta = {}
    if content:
        delta["content"] = content
    if reasoning:
        delta["reasoning"] = reasoning
    choice = {"delta": delta}
    if finish:
        choice["finish_reason"] = finish
    payload = {"choices": [choice]}
    if usage:
        payload["usage"] = usage
    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n"


def test_streaming_extracts_content_and_discards_reasoning(monkeypatch):
    monkeypatch.setattr(extract.postprocess.time, "sleep", lambda *_: None)
    captured: list[dict] = []

    def fake_urlopen(req, timeout=None):
        captured.append(json.loads(req.data.decode()))
        return _sse([
            _sse_line(reasoning="我们先看这段直播讲了什么"),
            _sse_line(reasoning="华实今年的重点班均分"),
            _sse_line(content='[{"kind":"school","entity":"华实",'),
            _sse_line(content='"claim":"重点班均分721分"}]'),
            _sse_line(finish="stop", usage={"completion_tokens": 12}),
            "data: [DONE]\n",
        ])

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    cfg = extract.LlmConfig("http://fake", "k", "m1", timeout=180)

    res = extract.extract_chunk_raw("prompt", cfg)

    assert captured[0]["stream"] is True
    assert res.parse_error == ""
    assert [r["claim"] for r in res.rows] == ["重点班均分721分"]
    assert res.usage == {"completion_tokens": 12}
    assert res.retries == 0


def test_streaming_empty_content_is_explicit_error(monkeypatch):
    """只有思考、没有正文：必须报 llm_empty_content，而不是返回空 rows。"""
    monkeypatch.setattr(extract.postprocess.time, "sleep", lambda *_: None)
    only_reasoning = [
        _sse_line(reasoning="思考" * 500),
        _sse_line(finish="stop"),
        "data: [DONE]\n",
    ]
    calls = {"n": 0}

    def fake_urlopen(req, timeout=None):
        calls["n"] += 1
        return _sse(only_reasoning)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    cfg = extract.LlmConfig("http://fake", "k", "m1", timeout=180)

    res = extract.extract_chunk_raw("prompt", cfg)

    assert res.rows == []
    assert res.parse_error.startswith("llm_empty_content")
    assert "reasoning_chars=1000" in res.parse_error
    # 单候选按 (3.0, 8.0) 退避重试，共 3 次尝试
    assert calls["n"] == 3


def test_streaming_falls_back_when_gateway_ignores_stream(monkeypatch):
    """网关忽略 stream 参数（返回 application/json）时按整段解析，不能因此失败。"""
    calls = _install_urlopen(monkeypatch, [
        _ok_response('[{"kind":"school","entity":"华实","claim":"c9"}]'),
    ])
    cfg = extract.LlmConfig("http://fake", "k", "m1", timeout=180)

    res = extract.extract_chunk_raw("prompt", cfg)

    assert len(calls) == 1
    assert res.parse_error == ""
    assert [r["claim"] for r in res.rows] == ["c9"]


def test_extract_session_full_preserves_raw_chunk_cache_on_relocation(tmp_path, monkeypatch):
    """chunks/*.json 缓存必须保留模型原始输出；重锚定只在内存中生效并计入 res.quote_relocated。"""
    digest = "## 学校信息\n- 天河中学23年最高787分，普高率不超过70%，约30%没高中读。\n"
    chunks = blocks.chunk_digest_for_full(digest, limit=extract.CHUNK_CHARS)
    assert len(chunks) == 1
    chunk_sha = chunks[0]["chunk_sha"]

    sd = store.SessionDigest(
        session="20261208_200113_粤知升初_stream",
        md_path=tmp_path / "rec.md",
        digest=digest,
    )
    cfg = extract.LlmConfig("http://fake", "key", "model-x")
    paraphrased_quote = "天河中学23年最高分达到了787，普高率不到70%"

    def fake_llm(messages, **kw):
        return (
            json.dumps([
                {
                    "kind": "school",
                    "entity": "天河中学",
                    "entity_raw": "天河中学",
                    "attr": "成绩",
                    "sub_topic": "中考出口",
                    "section": "## 学校信息",
                    "claim": "天河中学23年最高787分，普高率不超过70%",
                    "numbers": ["787", "70%"],
                    "period": "23年",
                    "evidence_level": "主播自述",
                    "confidence": "high",
                    "quote": paraphrased_quote,
                }
            ], ensure_ascii=False),
            {"truncated": False, "usage": {"total_tokens": 50}},
            0,
        )

    monkeypatch.setattr(extract.postprocess, "_complete_multi_with_retry", fake_llm)
    res_fresh = extract.extract_session_full(sd, cfg, data_dir=tmp_path, gap_seconds=0)
    assert res_fresh.quote_relocated == 1
    assert len(res_fresh.rows) == 1
    assert res_fresh.rows[0]["quote_relocated"] is True
    assert res_fresh.rows[0]["anchor"]["quote"] == "天河中学23年最高787分，普高率不超过70%，约30%没高中读"

    cache_file = store.chunk_cache_path(tmp_path, sd.session, chunk_sha)
    cached_payload = json.loads(cache_file.read_text(encoding="utf-8"))
    assert len(cached_payload["rows"]) == 1
    cached_row = cached_payload["rows"][0]
    assert cached_row["quote"] == paraphrased_quote
    assert "quote_relocated" not in cached_row
    assert "anchor" not in cached_row

    # 二次 --no-fetch 命中缓存重算时，同样触发重锚定并保留磁盘原始缓存不变
    def should_not_call(*args, **kwargs):
        raise AssertionError("no_fetch=True 时不应调用 LLM")

    monkeypatch.setattr(extract.postprocess, "_complete_multi_with_retry", should_not_call)
    res_cached = extract.extract_session_full(sd, cfg, data_dir=tmp_path, no_fetch=True)
    assert res_cached.cached_chunks == 1
    assert res_cached.quote_relocated == 1
    assert res_cached.rows[0]["quote_relocated"] is True
    assert res_cached.rows[0]["anchor"]["quote"] == "天河中学23年最高787分，普高率不超过70%，约30%没高中读"

    cached_payload_after = json.loads(cache_file.read_text(encoding="utf-8"))
    assert cached_payload_after["rows"][0]["quote"] == paraphrased_quote
    assert "quote_relocated" not in cached_payload_after["rows"][0]


def test_relocate_row_quotes_does_not_mutate_nested_anchor():
    chunk_text = "- 天河中学23年最高787分，普高率不超过70%。\n"
    orig_anchor = {"session": "s1", "quote": "天河中学23年最高分787且普高率不到70%"}
    rows = [{
        "entity": "天河中学",
        "entity_raw": "天河中学",
        "claim": "天河中学23年最高787分，普高率不超过70%",
        "numbers": ["787", "70%"],
        "anchor": orig_anchor,
    }]
    fixed = extract.relocate_row_quotes(rows, chunk_text)
    assert fixed == 1
    assert orig_anchor["quote"] == "天河中学23年最高分787且普高率不到70%"
    assert rows[0]["anchor"]["quote"] == "天河中学23年最高787分，普高率不超过70%"


def test_prompts_forbid_meta_chatter_table_of_contents():
    p_single = extract.build_prompt(ENT, "- 华实重点班均分 721。")
    p_full = extract.build_full_prompt("- 华实重点班均分 721。", "20261208_200113_粤知升初_stream")
    for p in (p_single, p_full):
        assert "空洞目录" in p
        assert "本场直播回应了" in p
