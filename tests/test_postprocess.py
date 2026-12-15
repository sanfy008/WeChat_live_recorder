import pytest

# ---------- 限流退避（2026-12-01 实测缺陷）----------
#
# 任务 `20261201_210433_aadcef`（98 分钟 / 1292 句）：
# `meta.text.fix = {batches:33, retry_count:66, failed_batches:[1..33],
#                   changed:0, elapsed_seconds:34.9}`
#
# **34.9 秒内打了 66 次重试**。`FIX_RETRY_DELAYS=(1.0, 4.0)` 不看错误类型，
# 12 并发一起撞限流 → 33 批全挂 → 1292 句一句没纠。
# 而日志只写「LLM 纠错 0 处」，读起来像「本来就没错」。

def test_is_rate_limited_detects_http_429():
    from wxlive import postprocess

    class _E(Exception):
        pass

    e = _E("HTTP Error 429: Too Many Requests")
    assert postprocess._is_rate_limited(e) is True


def test_is_rate_limited_detects_quota():
    from wxlive import postprocess

    assert postprocess._is_rate_limited(Exception("quota exhausted")) is True
    assert postprocess._is_rate_limited(Exception("rate limit exceeded")) is True


def test_is_rate_limited_ignores_other_errors():
    """负向用例：普通网络错误不能触发限流退避（否则只是变慢）。"""
    from wxlive import postprocess

    assert postprocess._is_rate_limited(Exception("行数不匹配（23≠40）")) is False
    assert postprocess._is_rate_limited(Exception("timed out")) is False
    assert postprocess._is_rate_limited(Exception("HTTP Error 500")) is False


def test_rate_limited_backoff_grows(monkeypatch):
    """429 时退避必须递增，而不是固定 1s/4s。

    用真实 `fix_errors`：所有调用都抛 429，检查实际 sleep 的序列。
    """
    from wxlive import postprocess

    slept: list[float] = []
    monkeypatch.setattr(postprocess.time, "sleep", lambda s: slept.append(s))

    def _boom(*a, **kw):
        raise Exception("HTTP Error 429: Too Many Requests")

    monkeypatch.setattr(postprocess, "_call", _boom)
    out = postprocess.fix_errors(
        ["一", "二"], endpoint="http://fake", api_key="k", workers=1,
        retry_delays=(0.0, 0.0))   # 固定延迟设 0，只看限流退避

    # 2 次尝试 → 1 次限流退避；退避值应 >= 2 秒
    assert slept, f"429 没有触发退避：{slept}"
    assert max(slept) >= 2.0, f"退避太短，仍会撞限流：{slept}"
    # 失败必须保留原文
    assert out == ["一", "二"]


def test_fix_all_batches_failed_is_visible_in_stats(monkeypatch):
    """全批失败时 `failed_batches` 必须完整反映，供上层判断。"""
    from wxlive import postprocess

    monkeypatch.setattr(postprocess.time, "sleep", lambda s: None)
    monkeypatch.setattr(postprocess, "_call",
                        lambda *a, **kw: (_ for _ in ()).throw(
                            Exception("HTTP Error 429: Too Many Requests")))
    stats: dict = {}
    postprocess.fix_errors(
        ["一"] * 3, endpoint="http://fake", api_key="k", workers=1,
        batch_size=1, retry_delays=(0.0,), out_stats=stats)
    assert stats["batches"] == 3
    assert len(stats["failed_batches"]) == 3
    assert stats.get("changed", 0) == 0


def test_digest_retry_backs_off_on_429(monkeypatch):
    """摘要重试遇到 429 也要指数退避，不能只按固定 2s/6s。

    实测任务 `20261201_210433_aadcef` 重跑时，纠错和摘要在**同一个**限流窗口里，
    纠错那边的退避改了，摘要这边还是固定的 2s/6s → 仍然撞。
    """
    from wxlive import postprocess

    slept: list[float] = []
    monkeypatch.setattr(postprocess.time, "sleep", lambda s: slept.append(s))

    def _boom(*a, **kw):
        raise Exception("HTTP Error 429: Too Many Requests")

    monkeypatch.setattr(postprocess, "_complete_multi", _boom)
    with pytest.raises(Exception):
        postprocess._complete_multi_with_retry(
            [{"role": "user", "content": "x"}],
            model="m", endpoint="http://fake", api_key="k",
            max_tokens=100, timeout=10, reasoning_effort="low",
            max_continuations=1, retry_delays=(0.0, 0.0), label="测试")
    # 至少一次退避，且值明显大于固定延迟
    assert slept, f"429 没有触发退避：{slept}"
    assert max(slept) >= 4.0, f"退避太短：{slept}"


def test_digest_retry_non_429_no_extra_backoff(monkeypatch):
    """负向用例：非 429 错误不能触发限流退避（否则摘要会莫名变慢）。"""
    from wxlive import postprocess

    slept: list[float] = []
    monkeypatch.setattr(postprocess.time, "sleep", lambda s: slept.append(s))
    monkeypatch.setattr(postprocess, "_complete_multi",
                        lambda *a, **kw: (_ for _ in ()).throw(
                            Exception("timed out")))
    with pytest.raises(Exception):
        postprocess._complete_multi_with_retry(
            [{"role": "user", "content": "x"}],
            model="m", endpoint="http://fake", api_key="k",
            max_tokens=100, timeout=10, reasoning_effort="low",
            max_continuations=1, retry_delays=(0.0, 0.0), label="测试")
    assert slept == [], f"非 429 不该额外退避：{slept}"


# ---------------- 实体清单清洗（2026-12-15 复盘）----------------
#
# 12-15 小林场 95 条实体里 22 条对不上词表，`东江` 同场出现两次，
# `花雅（花都广雅）` 与 `花都广雅` 并存，`中大附中 vs 云城培英` 这类
# 对比句也进了实体清单。清洗必须只动这两节，不能丢评价。

_SCHOOLS = ["东江外国语", "花都广雅", "中大附中", "云城培英"]
_ALIASES = {"东江外国语": ["东江"], "花都广雅": ["花雅"]}


def test_normalize_entity_name_alias_and_parenthetical():
    from wxlive import postprocess

    assert postprocess.normalize_entity_name("东江", _SCHOOLS, _ALIASES) == "东江外国语"
    assert postprocess.normalize_entity_name("花雅（花都广雅）", _SCHOOLS, _ALIASES) == "花都广雅"
    assert postprocess.normalize_entity_name("花雅", _SCHOOLS, _ALIASES) == "花都广雅"
    # 词表外 → 空串，由调用方加「转写待核」
    assert postprocess.normalize_entity_name("黄河路", _SCHOOLS, _ALIASES) == ""


def test_clean_digest_entities_merges_dedupes_and_marks_unknown():
    from wxlive import postprocess

    digest = """## 一句话概括
本场讲东江。

## 主要话题
- 话题

## 提到的学校与评价
- **东江** — 评价A
- **东江外国语** — 评价B更详细
- **黄河路** — 评价C
- **中大附中 vs 云城培英** — 对比评价
- **某某学校** — 仅在直播中提及，无明确评价

## 可执行建议
- 建议

## 需要存疑的点
- 原存疑
"""
    out = postprocess.clean_digest_entities(
        digest, schools=_SCHOOLS, aliases=_ALIASES)

    # 别名归一后只留一条，且两条评价都在
    assert out.count("**东江外国语**") == 1
    assert "评价A" in out and "评价B更详细" in out
    # 词表外实体保留但标注
    assert "黄河路（转写待核）" in out
    # 对比句拆成两条，并保留「原对比」注记
    assert "**中大附中**" in out and "**云城培英**" in out
    assert "原对比：中大附中 vs 云城培英" in out
    # 琐碎项移到存疑节，不再占实体条目
    entity = out.split("## 提到的学校与评价", 1)[1].split("## 可执行建议", 1)[0]
    assert "某某学校" not in entity
    doubt = out.split("## 需要存疑的点", 1)[1]
    assert "某某学校" in doubt
    # 标准章节全部保留
    for name in ("一句话概括", "主要话题", "提到的学校与评价", "可执行建议", "需要存疑的点"):
        assert f"## {name}" in out


def test_clean_digest_entities_caps_doubt_items():
    from wxlive import postprocess

    doubts = "\n".join(f"- 存疑{i}" for i in range(12))
    digest = f"""## 提到的学校与评价
- 东江外国语 — 评价

## 需要存疑的点
{doubts}
"""
    out = postprocess.clean_digest_entities(
        digest, schools=_SCHOOLS, aliases=_ALIASES)
    section = out.split("## 需要存疑的点", 1)[1]
    assert section.count("\n- ") + section.startswith("- ") <= 11
    assert "存疑9" in section
    assert "存疑10" not in section
    assert "其余 2 条已省略" in section


def test_build_digest_prompt_has_entity_constraints(monkeypatch):
    """prompt 必须明确禁止对比句/并列清单/ASR 错形进实体清单。"""
    from wxlive import postprocess

    captured = {}

    def fake_complete(messages, **kwargs):
        captured["prompt"] = messages[0]["content"]
        return ("## 一句话概括\nx\n\n## 主要话题\ny\n\n"
                "## 提到的学校与评价\n- **东江** — 好\n- **东江外国语** — 更好\n\n"
                "## 可执行建议\nz\n\n## 需要存疑的点\n- q\n",
                {"finish_reason": "stop", "continuations": 0,
                 "truncated": False, "empty": False}, 0)

    monkeypatch.setattr(postprocess, "_complete_multi_with_retry", fake_complete)
    out = postprocess.build_digest([{"start": 0, "end": 1, "text": "东江"}])

    assert "最多 10 条" in captured["prompt"]
    assert "vs" in captured["prompt"]
    assert "转写名" in captured["prompt"]
    # 清洗在 build_digest 内部生效：同一学校的两种写法合成一条
    assert out.count("**东江外国语**") == 1


# ---------------- 流式纠错 / 标题（2026-12-15）----------------


def test_fix_errors_uses_streaming(monkeypatch):
    """fix_errors 必须走 SSE（与 build_digest 一致），不再用 240s 非流式。"""
    from wxlive import postprocess

    seen = {}

    def fake_call(model, prompt, endpoint, api_key, **kwargs):
        seen.update(kwargs)
        kwargs["out_meta"]["finish_reason"] = "stop"
        return "修正一"

    monkeypatch.setattr(postprocess, "_call", fake_call)
    out = postprocess.fix_errors(["原一"], workers=1)

    assert out == ["修正一"]
    assert seen.get("stream") is True
    assert seen.get("timeout") == postprocess.STREAM_STALL_SECONDS


def test_call_stream_flag_delegates(monkeypatch):
    from wxlive import postprocess

    captured = {}

    def fake_stream(model, messages, endpoint, api_key, **kwargs):
        captured["messages"] = messages
        captured["kwargs"] = kwargs
        return "流式结果"

    monkeypatch.setattr(postprocess, "_call_stream", fake_stream)
    meta: dict = {}
    out = postprocess._call("m", "提示", "http://x", "k",
                            max_tokens=10, timeout=5,
                            reasoning_effort="low", stream=True, out_meta=meta)
    assert out == "流式结果"
    assert captured["messages"] == [{"role": "user", "content": "提示"}]
    assert captured["kwargs"]["max_tokens"] == 10


def test_suggest_title_parts_streams_and_records_failure(monkeypatch):
    from wxlive import postprocess

    seen = {}

    def fake_call(**kwargs):
        seen.update(kwargs)
        raise TimeoutError("The read operation timed out")

    monkeypatch.setattr(postprocess, "_call", fake_call)
    stats: dict = {}
    out = postprocess.suggest_title_parts(
        "这是一场关于小升初择校的直播，内容足够长。" * 2, out_stats=stats)

    assert out == {}
    assert seen.get("stream") is True
    assert seen.get("timeout") == postprocess.STREAM_STALL_SECONDS
    assert stats["ok"] is False
    assert stats["error"] == "TimeoutError"
    assert "timed out" in stats["message"]
    assert "elapsed_seconds" in stats


def test_suggest_title_parts_success_writes_stats(monkeypatch):
    from wxlive import postprocess

    monkeypatch.setattr(postprocess, "_call",
                        lambda **kw: "频道：老胡侃升学\n主题：热门民办盘点")
    stats: dict = {}
    out = postprocess.suggest_title_parts("x" * 40, out_stats=stats)
    assert out == {"channel": "老胡侃升学", "topic": "热门民办盘点"}
    assert stats["ok"] is True
    assert stats["error"] == ""


def test_maybe_auto_title_logs_failure(monkeypatch):
    """suggest_title_parts 返回空时，job logs 必须留下失败原因与耗时。"""
    import threading
    from types import SimpleNamespace

    from wxlive import nas_runner, postprocess

    logs: list[str] = []

    class _Runner:
        _lock = threading.Lock()
        _jobs = {"j1": {"title": "老胡侃升学", "title_locked": False,
                        "created_at": 0.0, "logs": []}}
        _settings = SimpleNamespace(
            auto_title=True, enable_llm=True, llm_endpoint="http://x",
            llm_model="m", llm_api_key="k", llm_reasoning_effort="low")

        def _append_log(self, job_id, msg):
            logs.append(msg)

        def get_job(self, job_id):
            return self._jobs.get(job_id)

    monkeypatch.setattr(postprocess, "_call",
                        lambda **kw: (_ for _ in ()).throw(TimeoutError("timed out")))

    got = nas_runner.NasJobRunner._maybe_auto_title(
        _Runner(), "j1", "这是一场关于小升初择校的直播，内容足够长。" * 2)

    assert got == ""
    assert any("自动命名未生效" in m and "TimeoutError" in m for m in logs)


def test_refix_failed_batches_only_reruns_selected(monkeypatch):
    from wxlive import postprocess

    calls: list[str] = []

    def fake_call(model, prompt, endpoint, api_key, **kwargs):
        calls.append(prompt)
        kwargs["out_meta"]["finish_reason"] = "stop"
        body = prompt.split("待修正：\n", 1)[-1]
        n = sum(1 for ln in body.split("\n") if ln.strip())
        return "\n".join(["修正"] * n)

    monkeypatch.setattr(postprocess, "_call", fake_call)
    lines = [f"原{i}" for i in range(6)]
    stats: dict = {}
    out = postprocess.refix_failed_batches(
        lines, [2], batch_size=2, workers=1, retry_delays=(), out_stats=stats)

    assert len(calls) == 1, "只应重跑失败批，不能触发全量纠错"
    assert out[:2] == lines[:2]
    assert out[2:4] == ["修正", "修正"]
    assert out[4:] == lines[4:]
    assert stats["refixed_batches"] == [2]


def test_refix_failed_batches_maps_sub_batches_back(monkeypatch):
    """子批次失败下标必须映射回原始批号，否则 meta 会指向错误批次。"""
    from wxlive import postprocess

    monkeypatch.setattr(postprocess, "_call",
                        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    lines = ["一", "二", "三", "四"]
    stats: dict = {}
    out = postprocess.refix_failed_batches(
        lines, [2, 4], batch_size=1, workers=1, retry_delays=(),
        out_stats=stats)

    assert out == lines
    assert stats["refixed_batches"] == [2, 4]
    assert stats["failed_batches"] == [2, 4]


def test_refix_failed_batches_noop_when_none_failed():
    from wxlive import postprocess

    lines = ["一", "二", "三"]
    assert postprocess.refix_failed_batches(lines, []) == lines


def test_refix_failed_job_preserves_raw_text_and_total_changed(tmp_path, monkeypatch):
    """调用点回归：raw_text=None 时必须留底原文，changed_count 必须保持累计值。"""
    import json
    from wxlive import lexicon, nas_runner, postprocess

    # 保护全局词表，避免按不同测试顺序执行时污染 test_lexicon.py 的内置表断言
    monkeypatch.setattr(lexicon, "SCHOOLS", list(lexicon.SCHOOLS))
    monkeypatch.setattr(lexicon, "TERMS", list(lexicon.TERMS))
    monkeypatch.setattr(lexicon, "CODES", dict(lexicon.CODES))
    monkeypatch.setattr(lexicon, "CORRECTIONS", dict(lexicon.CORRECTIONS))

    runner = nas_runner.NasJobRunner(data_dir=tmp_path)
    runner._settings.enable_llm = True
    runner._settings.llm_endpoint = "http://fake/v1/chat/completions"
    runner._settings.llm_model = "fake-model"
    runner._settings.use_lexicon = True

    tdir = tmp_path / "transcripts" / "20261215_test"
    tdir.mkdir(parents=True)
    jp = tdir / "test.json"
    mp = tdir / "test.md"
    # 批 1（0..39）已有 1 处旧纠错；批 2（40..41）是失败批且 raw_text 显式为 None
    segments = [
        {"start": 0.0, "end": 1.0, "text": "旧改后", "raw_text": "旧原文", "ts_source": "exact"}
    ] + [
        {"start": float(i), "end": float(i + 1), "text": f"正常{i}", "raw_text": None, "ts_source": "exact"}
        for i in range(1, 40)
    ] + [
        {"start": 40.0, "end": 41.0, "text": "百审很好", "raw_text": None, "ts_source": "exact"},
        {"start": 41.0, "end": 42.0, "text": "保持不变", "raw_text": None, "ts_source": "exact"},
    ]
    doc = {
        "session_id": "20261215_test",
        "duration_seconds": 42.0,
        "audio_file": "a.wav",
        "segments": segments,
        "full_text": "".join(s["text"] for s in segments),
        "meta": {
            "text": {"fix": {"batches": 2, "failed_batches": [2], "changed": 1}},
            "quality": {"ok": False, "fix_failed_batches": 1},
        },
    }
    jp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    orig_digest = "# AI 整理要点\n\n## 主要话题（保留原始括号不许被改写）\n保留摘要。\n\n---\n\n"
    mp.write_text(orig_digest + "# 微信直播逐字稿\n\n旧正文", encoding="utf-8")

    job_id = "20261215_test_job"
    runner._jobs[job_id] = {
        "id": job_id,
        "title": "测试场",
        "status": "completed",
        "json_path": str(jp),
        "md_path": str(mp),
        "changed_count": 1,
        "llm_status": "partial: 纠错 1/2 批失败",
        "logs": [],
    }

    def fake_refix(lines, failed, **kw):
        out = list(lines)
        out[40] = "百审很好"  # 模拟 LLM 未改但 lexicon.correct_text 应把百审->白省
        kw["out_stats"].update({"refixed_batches": [2], "failed_batches": []})
        return out

    monkeypatch.setattr(postprocess, "refix_failed_batches", fake_refix)
    res = runner.refix_failed_job(job_id)

    saved = json.loads(jp.read_text(encoding="utf-8"))
    assert saved["segments"][40]["text"] == "白省很好"
    assert saved["segments"][40]["raw_text"] == "百审很好", "raw_text=None 必须被原文覆盖留底"
    assert saved["meta"]["text"]["fix"]["failed_batches"] == []
    assert saved["meta"]["text"]["fix"]["changed"] == 2
    assert saved["meta"]["text"]["fix"]["refix"]["changed"] == 1
    assert saved["meta"]["quality"]["ok"] is True
    assert res["changed_count"] == 2, "应保持累计纠错数，而非被单批变化覆盖为 1"
    assert res["llm_status"] == "ok"
    updated_md = mp.read_text(encoding="utf-8")
    assert updated_md.startswith(orig_digest), "补跑纠错不得改写旧要点字节，避免震碎 insights 缓存"
    assert "白省很好" in updated_md


