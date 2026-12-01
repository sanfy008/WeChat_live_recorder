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
