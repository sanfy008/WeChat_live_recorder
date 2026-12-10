"""build 主流程：多轮补跑与失败可见性（不联网，全部注入假实现）。"""

from __future__ import annotations

from wxlive.insights import cli, extract, registry, store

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
