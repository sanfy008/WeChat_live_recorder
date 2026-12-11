"""build 主流程：多轮补跑与失败可见性（不联网，全部注入假实现）。"""

from __future__ import annotations

from wxlive.insights import blocks, cli, extract, registry, store

ENT = registry.Entity(key="华实", prefix="HS", aliases=["华实"])


def _fake_sessions(tmp_path, n=3):
    base = tmp_path / "transcripts"
    out = []
    for i in range(n):
        d = base / f"2026120{i + 1}_000000_s{i}_stream"
        d.mkdir(parents=True)
        (d / "a.md").write_text(
            f"# AI 整理要点\n\n## 主要话题\n- 华实第{i}场：均分 72{i}。\n", encoding="utf-8")
        out.append(d.name)
    return base, out


def _stub_extract(monkeypatch, *, fail_for=(), claims=None):
    """注入假抽取器：默认每场返回一条能通过校验的断言。

    `fail_for` 里的场次第一次被调用时抛错，用来模拟网关 502。
    """
    calls = {"n": 0}
    failed_once: set[str] = set()

    def fake(entity, digest, cfg, session=""):
        calls["n"] += 1
        if session in fail_for and session not in failed_once:
            failed_once.add(session)
            raise RuntimeError("HTTP 502")
        quote = next((ln.strip()[2:] for ln in digest.splitlines()
                      if "华实" in ln), "华实")
        rows = claims if claims is not None else [
            {"claim": quote, "attr": "定位", "numbers": [],
             "anchor": {"quote": quote}, "confidence": "mid",
             "evidence_level": "主播自述"}]
        return extract.SessionResult(rows=list(rows), chunks=1)

    monkeypatch.setattr(cli.extract, "extract_session", fake)
    return calls

def _args(tmp_path, **kw):
    class A:
        pass
    a = A()
    a.data_dir = str(tmp_path)
    a.transcripts = None
    a.entity = ["华实"]
    a.all = False
    a.force = False
    a.dry_run = False
    a.workers = 1
    a.rounds = 3
    a.round_wait = 0.0
    for k, v in kw.items():
        setattr(a, k, v)
    return a


def test_failed_sessions_are_retried_next_round(tmp_path, monkeypatch):
    base, names = _fake_sessions(tmp_path, 3)
    monkeypatch.setattr(cli, "_load_llm", lambda d: extract.LlmConfig("e", "k", "m"))
    _stub_extract(monkeypatch, fail_for={names[0]})

    cli.main(["build", "--data-dir", str(tmp_path), "--entity", "华实",
              "--transcripts", str(base), "--round-wait", "0"])
    rows = store.read_assertions(tmp_path, "华实")
    assert {r["anchor"]["session"] for r in rows} == set(names), "首场应被下一轮补跑成功"


def test_report_lists_problems_when_all_rounds_fail(tmp_path, monkeypatch):
    base, names = _fake_sessions(tmp_path, 1)
    monkeypatch.setattr(cli, "_load_llm", lambda d: extract.LlmConfig("e", "k", "m"))

    def always_fail(entity, sd, cfg, data_dir, args):
        raise RuntimeError("HTTP 502")

    monkeypatch.setattr(cli, "_process_session", always_fail)
    cli.main(["build", "--data-dir", str(tmp_path), "--entity", "华实",
              "--transcripts", str(base), "--round-wait", "0"])
    import json
    data = json.loads((store.entity_dir(tmp_path, "华实") / "report.json")
                      .read_text(encoding="utf-8"))
    assert data["problems"], "全轮失败必须在 report 里体现，不能静默成功"
    assert any("error" in p for p in data["problems"])


def test_second_run_is_idempotent(tmp_path, monkeypatch):
    base, names = _fake_sessions(tmp_path, 2)
    monkeypatch.setattr(cli, "_load_llm", lambda d: extract.LlmConfig("e", "k", "m"))
    _stub_extract(monkeypatch)

    cli.main(["build", "--data-dir", str(tmp_path), "--entity", "华实",
              "--transcripts", str(base), "--round-wait", "0"])
    first = (store.entity_dir(tmp_path, "华实") / "profile.md").read_text(encoding="utf-8")
    cli.main(["build", "--data-dir", str(tmp_path), "--entity", "华实",
              "--transcripts", str(base), "--round-wait", "0"])
    second = (store.entity_dir(tmp_path, "华实") / "profile.md").read_text(encoding="utf-8")
    assert first == second, "同输入两次构建，档案必须逐字一致"


def test_dropped_count_survives_cache_reuse(tmp_path, monkeypatch):
    """回归：复用时若丢掉 meta 里的丢弃统计，档案的「丢弃 N 条」会随运行次数变。"""
    base, names = _fake_sessions(tmp_path, 1)
    monkeypatch.setattr(cli, "_load_llm", lambda d: extract.LlmConfig("e", "k", "m"))
    # 一条合法 + 一条 quote 不在原文（必然被丢弃）
    _stub_extract(monkeypatch, claims=[
        {"claim": "华实均分721", "attr": "成绩", "numbers": ["721"],
         "anchor": {"quote": "华实第0场：均分 720"}, "confidence": "high",
         "evidence_level": "主播自述"},
        {"claim": "编造的一条", "attr": "定位", "numbers": [],
         "anchor": {"quote": "这句话原文里没有"}, "confidence": "mid",
         "evidence_level": "主播自述"}])

    cli.main(["build", "--data-dir", str(tmp_path), "--entity", "华实",
              "--transcripts", str(base), "--round-wait", "0"])
    first = (store.entity_dir(tmp_path, "华实") / "profile.md").read_text(encoding="utf-8")
    cli.main(["build", "--data-dir", str(tmp_path), "--entity", "华实",
              "--transcripts", str(base), "--round-wait", "0"])
    second = (store.entity_dir(tmp_path, "华实") / "profile.md").read_text(encoding="utf-8")
    assert first == second
    # 两条都被拒（第一条 numbers 与 quote 不符，第二条 quote 不在原文）
    assert "丢弃：2 条" in second



def test_partial_failure_is_reported_not_silent(tmp_path, monkeypatch):
    """回归：某场部分块抽取失败时，report 必须报出来。

    之前的写法只在 truncated 时记 problem，parse_errors 不记，
    结果 14 个场次抽取不完整但 report.problems 显示 0 —— 假绿灯。
    """
    base, names = _fake_sessions(tmp_path, 1)
    monkeypatch.setattr(cli, "_load_llm", lambda d: extract.LlmConfig("e", "k", "m"))

    def partial(entity, digest, cfg, session=""):
        return extract.SessionResult(rows=[], chunks=3, parse_errors=2,
                                     error_samples=["llm_error:502"])

    monkeypatch.setattr(cli.extract, "extract_session", partial)
    cli.main(["build", "--data-dir", str(tmp_path), "--entity", "华实",
              "--transcripts", str(base), "--round-wait", "0", "--rounds", "1"])
    import json
    data = json.loads((store.entity_dir(tmp_path, "华实") / "report.json")
                      .read_text(encoding="utf-8"))
    assert any("partial" in p for p in data["problems"]), data["problems"]


def test_uncovered_is_not_duplicated_across_rounds(tmp_path, monkeypatch):
    """回归：多轮循环里 uncovered 曾按轮重复 append，同一场出现三次。"""
    base = tmp_path / "transcripts"
    d = base / "20261201_000000_s0_stream"
    d.mkdir(parents=True)
    # 要点里没有华实，只有逐字稿里有 -> 应记为未覆盖
    (d / "a.md").write_text(
        "# AI 整理要点" + chr(10)*2 + "## 主要话题" + chr(10) + "- 只讲别的学校。"
        + chr(10)*2 + "# 微信直播逐字稿" + chr(10) + "**[00:00]** 华实怎么样。" + chr(10),
        encoding="utf-8")
    monkeypatch.setattr(cli, "_load_llm", lambda x: extract.LlmConfig("e", "k", "m"))
    _stub_extract(monkeypatch)
    cli.main(["build", "--data-dir", str(tmp_path), "--entity", "华实",
              "--transcripts", str(base), "--round-wait", "0", "--rounds", "3"])
    import json
    data = json.loads((store.entity_dir(tmp_path, "华实") / "report.json")
                      .read_text(encoding="utf-8"))
    assert data["uncovered_sessions"] == [d.name], data["uncovered_sessions"]



def test_no_fetch_skips_llm_and_lists_unfetched(tmp_path, monkeypatch):
    """--no-fetch 只重算档案：不调 LLM，没抽过的场次必须显式列出。"""
    base, names = _fake_sessions(tmp_path, 2)
    monkeypatch.setattr(cli, "_load_llm", lambda d: extract.LlmConfig("e", "k", "m"))
    called = {"n": 0}

    def boom(*a, **k):
        called["n"] += 1
        raise AssertionError("--no-fetch 不应调用 LLM")

    monkeypatch.setattr(cli.extract, "extract_session", boom)
    cli.main(["build", "--data-dir", str(tmp_path), "--entity", "华实",
              "--transcripts", str(base), "--no-fetch", "--round-wait", "0"])
    assert called["n"] == 0
    import json
    data = json.loads((store.entity_dir(tmp_path, "华实") / "report.json")
                      .read_text(encoding="utf-8"))
    assert sorted(data["not_fetched_sessions"]) == sorted(names)
    assert data["rows"] == 0


def test_reused_sessions_not_double_counted_and_force_works(tmp_path, monkeypatch):
    """回归：修复双循环 bug 后，reused_sessions 不再双倍计数，且 --force 真正重抽。"""
    import json

    base, names = _fake_sessions(tmp_path, 2)
    monkeypatch.setattr(cli, "_load_llm", lambda d, **kw: extract.LlmConfig("e", "k", "m"))
    calls = _stub_extract(monkeypatch)

    cli.main(["build", "--data-dir", str(tmp_path), "--entity", "华实",
              "--transcripts", str(base), "--round-wait", "0"])
    assert calls["n"] == 2

    # 第二次应全部命中缓存，reused_sessions == 2（旧 bug 会算出 4）
    cli.main(["build", "--data-dir", str(tmp_path), "--entity", "华实",
              "--transcripts", str(base), "--round-wait", "0"])
    assert calls["n"] == 2
    rep = json.loads((store.entity_dir(tmp_path, "华实") / "report.json").read_text(encoding="utf-8"))
    assert rep["reused_sessions"] == 2

    # 传 --force 必须真正重新调用抽取器
    cli.main(["build", "--data-dir", str(tmp_path), "--entity", "华实",
              "--transcripts", str(base), "--round-wait", "0", "--force"])
    assert calls["n"] == 4


def _cli_row(claim: str, attr: str, numbers: list[str], quote: str) -> dict:
    return {
        "kind": "school",
        "entity": "华实",
        "entity_raw": "天河华实",
        "attr": attr,
        "sub_topic": "测试",
        "section": "## 测试",
        "claim": claim,
        "numbers": numbers,
        "period": None,
        "evidence_level": "主播自述",
        "confidence": "high",
        "quote": quote,
    }


def _build_all(tmp_path, base, *extra):
    return cli.main([
        "build-all", "--data-dir", str(tmp_path), "--transcripts", str(base),
        "--gap", "0", "--round-wait", "0", *extra,
    ])


def test_build_all_session_subset_keeps_previous_sessions(tmp_path, monkeypatch):
    """回归：build-all 只处理子集时，汇总必须跨磁盘保留其他历史场次。"""
    import json

    base = tmp_path / "transcripts"
    s1 = "20261201_200000_粤知升初_stream"
    s2 = "20261202_200000_小林小道_stream"
    for sess, digest in (
        (s1, "## A\n- 天河华实重点班均分721分，管理严格。"),
        (s2, "## B\n- 天河华实学费每学期4.2万元，住宿可选。"),
    ):
        d = base / sess
        d.mkdir(parents=True)
        (d / "a.md").write_text("# AI 整理要点\n\n" + digest + "\n", encoding="utf-8")

    monkeypatch.setattr(cli, "_load_llm", lambda d, **kw: extract.LlmConfig("e", "k", "m"))

    def fake_complete(messages, **kw):
        text = messages[0]["content"]
        if "管理严格" in text:
            row = _cli_row("天河华实重点班均分721分", "成绩", ["721"],
                           "天河华实重点班均分721分")
        else:
            row = _cli_row("天河华实学费每学期4.2万元", "费用", ["4.2"],
                           "天河华实学费每学期4.2万元")
        return json.dumps([row], ensure_ascii=False), {"truncated": False, "usage": {}}, 0

    monkeypatch.setattr(extract.postprocess, "_complete_multi_with_retry", fake_complete)
    assert _build_all(tmp_path, base) == 0

    def claims():
        return {r["claim"] for r in store.read_published_rows(tmp_path)}

    assert claims() == {"天河华实重点班均分721分", "天河华实学费每学期4.2万元"}

    # 只处理 s2 的秒级重算：s1 不应从汇总里消失
    rc = _build_all(tmp_path, base, "--session", s2, "--no-fetch")
    assert rc == 0
    assert claims() == {"天河华实重点班均分721分", "天河华实学费每学期4.2万元"}
    doc = (store.root(tmp_path) / "schools" / "华实.md").read_text(encoding="utf-8")
    assert "721" in doc and "4.2" in doc


def test_build_all_no_fetch_missing_chunk_preserves_previous(tmp_path, monkeypatch):
    """回归：no-fetch 缺块时不得用部分结果覆盖已完整的场次。"""
    import json

    monkeypatch.setattr(extract, "CHUNK_CHARS", 40)
    base = tmp_path / "transcripts"
    sess = "20261208_200113_粤知升初_stream"
    d = base / sess
    d.mkdir(parents=True)
    digest = (
        "## A\n- 天河华实重点班均分721分，管理严格。\n\n"
        "## B\n- 天河华实学费每学期4.2万元，住宿可选。"
    )
    (d / "a.md").write_text("# AI 整理要点\n\n" + digest + "\n", encoding="utf-8")

    monkeypatch.setattr(cli, "_load_llm", lambda x, **kw: extract.LlmConfig("e", "k", "m"))

    def fake_complete(messages, **kw):
        text = messages[0]["content"]
        if "管理严格" in text:
            row = _cli_row("天河华实重点班均分721分", "成绩", ["721"],
                           "天河华实重点班均分721分")
        else:
            row = _cli_row("天河华实学费每学期4.2万元", "费用", ["4.2"],
                           "天河华实学费每学期4.2万元")
        return json.dumps([row], ensure_ascii=False), {"truncated": False, "usage": {}}, 0

    monkeypatch.setattr(extract.postprocess, "_complete_multi_with_retry", fake_complete)
    assert _build_all(tmp_path, base) == 0
    original = store.read_full_session_meta(tmp_path, sess)
    assert original["kept"] == 2

    chunks = blocks.chunk_digest_for_full(
        store.scan_transcripts(base)[0].digest, 40
    )
    victim = next(ch for ch in chunks if "住宿可选" in ch["text"])
    store.chunk_cache_path(tmp_path, sess, victim["chunk_sha"]).unlink()

    rc = _build_all(tmp_path, base, "--no-fetch")
    assert rc == 1  # 不完整必须进入 problems/退出码

    meta = store.read_full_session_meta(tmp_path, sess)
    assert meta["kept"] == 2 and meta["missing_chunks"] == 0
    claims = {r["claim"] for r in store.read_full_session_rows(tmp_path, sess)}
    assert "天河华实学费每学期4.2万元" in claims
    health = json.loads(
        (store.root(tmp_path) / "full_report.json").read_text(encoding="utf-8")
    )["health"]
    assert health["recompute_incomplete_count"] == 1


def test_cli_override_binds_to_content_across_renumbering(tmp_path, monkeypatch):
    """CLI 裁决在断言编号漂移后仍绑定原内容，而不是套到新编号上。"""
    import json

    base = tmp_path / "transcripts"
    s1 = "20261208_200000_粤知升初_stream"
    s0 = "20261201_200000_小林小道_stream"
    d = base / s1
    d.mkdir(parents=True)
    (d / "a.md").write_text(
        "# AI 整理要点\n\n## A\n- 天河华实重点班均分721分，管理严格。\n\n"
        "## B\n- 天河华实学费每学期4.2万元，住宿可选。\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(cli, "_load_llm", lambda x, **kw: extract.LlmConfig("e", "k", "m"))

    def fake_complete(messages, **kw):
        text = messages[0]["content"]
        if "开放日" in text:
            row = _cli_row("天河华实今年开放日安排在三月份", "招生动作", ["三"],
                           "天河华实今年开放日安排在三月份")
        elif "管理严格" in text:
            row = _cli_row("天河华实重点班均分721分", "成绩", ["721"],
                           "天河华实重点班均分721分")
        else:
            row = _cli_row("天河华实学费每学期4.2万元", "费用", ["4.2"],
                           "天河华实学费每学期4.2万元")
        return json.dumps([row], ensure_ascii=False), {"truncated": False, "usage": {}}, 0

    monkeypatch.setattr(extract.postprocess, "_complete_multi_with_retry", fake_complete)
    assert _build_all(tmp_path, base) == 0

    target = next(r for r in store.read_published_rows(tmp_path) if "721" in r["claim"])
    assert cli.main([
        "override", "--data-dir", str(tmp_path),
        "--id", target["id"], "--status", "confirmed", "--note", "已核实",
    ]) == 0

    d0 = base / s0
    d0.mkdir(parents=True)
    (d0 / "a.md").write_text(
        "# AI 整理要点\n\n## Z\n- 天河华实今年开放日安排在三月份。\n",
        encoding="utf-8",
    )
    assert _build_all(tmp_path, base) == 0

    doc = (store.root(tmp_path) / "schools" / "华实.md").read_text(encoding="utf-8")
    a_line = next(ln for ln in doc.splitlines() if "重点班均分721分" in ln)
    new_line = next(ln for ln in doc.splitlines() if "开放日安排在三月" in ln)
    assert "✅ 已证实" in a_line
    assert "✅ 已证实" not in new_line


def test_build_all_dual_axis_end_to_end_verify_and_override(tmp_path, monkeypatch):
    """build-all 全链路：学校 + 政策专题 + 日历 + 周报 Diff + 总导航 + 时间戳反查 + verify-all + override。"""
    import json

    base = tmp_path / "transcripts"
    sess_dir = base / "20261208_200113_粤知升初_stream"
    sess_dir.mkdir(parents=True)
    digest_text = (
        "# AI 整理要点\n\n"
        "## 主要话题\n\n"
        "### 1. 华实与天河密考动态\n"
        "- 华实25年博学班均分721，6上共有三场公开活动，一站下车考三科。\n"
        "- 今年天河民办密考节奏提前，11月开始陆续通知家长参测。\n"
    )
    (sess_dir / "20261208_210000_nas_low.md").write_text(digest_text, encoding="utf-8")
    (sess_dir / "20261208_210000_nas_low.json").write_text(
        json.dumps(
            {
                "segments": [
                    {"start": 65.0, "end": 78.0, "text": "华实25年博学班均分721，六上共有三场公开活动。"},
                    {"start": 120.0, "end": 135.0, "text": "今年天河民办密考节奏提前，十一月开始通知家长。"},
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(cli, "_load_llm", lambda d, **kw: extract.LlmConfig("e", "k", "m"))

    fake_payload = json.dumps(
        [
            {
                "kind": "school",
                "entity": "华实",
                "entity_raw": "华实",
                "attr": "成绩",
                "sub_topic": "重点班均分",
                "claim": "华实25年博学班均分721",
                "numbers": ["721"],
                "period": "25年",
                "evidence_level": "主播自述",
                "confidence": "high",
                "quote": "华实25年博学班均分721",
                "section": "### 1. 华实与天河密考动态",
            },
            {
                "kind": "school",
                "entity": "华实",
                "entity_raw": "华实",
                "attr": "招生动作",
                "sub_topic": "公开活动",
                "claim": "华实6上共有三场公开活动，一站下车考三科",
                "numbers": [],
                "period": "6上",
                "evidence_level": "主播自述",
                "confidence": "mid",
                "quote": "华实25年博学班均分721，6上共有三场公开活动，一站下车考三科。",
                "section": "### 1. 华实与天河密考动态",
            },
            {
                "kind": "topic",
                "entity": "密考与点招",
                "entity_raw": "密考",
                "attr": "时间节点",
                "sub_topic": "天河民办密考节奏",
                "claim": "天河民办密考节奏提前，11月开始陆续通知家长参测",
                "numbers": ["11"],
                "period": "11月",
                "evidence_level": "主播自述",
                "confidence": "mid",
                "quote": "今年天河民办密考节奏提前，11月开始陆续通知家长参测。",
                "section": "### 1. 华实与天河密考动态",
            },
        ],
        ensure_ascii=False,
    )

    calls = {"n": 0}

    def fake_complete(*args, **kwargs):
        calls["n"] += 1
        return fake_payload, {"truncated": False, "usage": {"total_tokens": 200}}, 0

    monkeypatch.setattr(extract.postprocess, "_complete_multi_with_retry", fake_complete)

    rc = cli.main([
        "build-all", "--data-dir", str(tmp_path), "--transcripts", str(base),
        "--gap", "0", "--round-wait", "0",
    ])
    assert rc == 0
    assert calls["n"] == 1

    root = store.root(tmp_path)
    assert (root / "INDEX.md").exists()
    assert (root / "calendar.md").exists()
    assert (root / "weekly_diff.md").exists()
    assert (root / "schools" / "华实.md").exists()
    assert (root / "topics" / "密考与点招.md").exists()

    hs_md = (root / "schools" / "华实.md").read_text(encoding="utf-8")
    assert "721" in hs_md
    assert "粤知升初" in hs_md
    assert "⏱01:05-01:18" in hs_md

    cal_md = (root / "calendar.md").read_text(encoding="utf-8")
    assert "三场公开活动" in cal_md
    assert "11月开始陆续通知家长参测" in cal_md

    idx_md = (root / "INDEX.md").read_text(encoding="utf-8")
    assert "schools/华实.md" in idx_md
    assert "topics/密考与点招.md" in idx_md

    # verify-all 应返回 0
    assert cli.main(["verify-all", "--data-dir", str(tmp_path), "--transcripts", str(base)]) == 0

    # 记录人工裁决 + --no-fetch 秒级重算（不调 LLM），应置顶显示
    assert cli.main([
        "override", "--data-dir", str(tmp_path),
        "--id", "HS-001", "--status", "confirmed", "--note", "已核实官方喜报",
    ]) == 0
    rc2 = cli.main([
        "build-all", "--data-dir", str(tmp_path), "--transcripts", str(base),
        "--no-fetch", "--gap", "0", "--round-wait", "0",
    ])
    assert rc2 == 0
    assert calls["n"] == 1  # 未再次调 LLM
    hs_md2 = (root / "schools" / "华实.md").read_text(encoding="utf-8")
    assert "## 人工核实裁决" in hs_md2
    assert "✅ 已证实" in hs_md2
    assert "已核实官方喜报" in hs_md2

