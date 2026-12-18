"""NAS 服务端（NasJobRunner + FastAPI server + 跨平台兼容）测试。"""

from __future__ import annotations

import io
import json
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from wxlive import audio_capture, postprocess
from wxlive import titling
from wxlive.nas_runner import NasJobRunner
from wxlive.server import create_app


class _FakeEngine:
    def __init__(self) -> None:
        self.calls = 0

    def transcribe(self, audio: np.ndarray, sample_rate: int = 16000) -> list[dict]:
        self.calls += 1
        dur = len(audio) / float(sample_rate)
        return [
            {"start": 0.0, "end": round(dur / 2, 2), "text": "今天说说SS和HF的指标到校。"},
            {"start": round(dur / 2, 2), "end": round(dur, 2), "text": "家长要注意时间节点。"},
        ]

    @property
    def stats(self) -> dict:
        return {"backend": "fake", "rtf": 0.05}


def _make_wav_bytes(seconds: float = 2.0, sr: int = 16000) -> bytes:
    buf = io.BytesIO()
    t = np.arange(int(seconds * sr)) / sr
    pcm = (0.15 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    sf.write(buf, pcm, sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def test_audio_capture_graceful_without_pyaudiowpatch(monkeypatch):
    monkeypatch.setattr(audio_capture, "pyaudio", None)
    with pytest.raises(RuntimeError, match="pyaudiowpatch"):
        audio_capture.list_loopback_devices()
    with pytest.raises(RuntimeError, match="pyaudiowpatch"):
        audio_capture.pick_device("")


def test_runner_recovers_interrupted_jobs_on_startup(tmp_path: Path):
    jobs_file = tmp_path / "jobs.json"
    jobs_file.write_text(
        json.dumps(
            {
                "j1": {"id": "j1", "title": "旧直播", "status": "recording", "logs": []},
                "j2": {"id": "j2", "title": "已完成", "status": "completed", "logs": []},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        j1 = runner.get_job("j1")
        j2 = runner.get_job("j2")
        # 录制中的任务无法续录（流连接已随进程消失）→ failed，而不是永远 recording
        assert j1 is not None and j1["status"] == "failed"
        assert j1["stop_reason"] == "service_restart"
        assert j1["truncated"] is True
        assert "服务重启" in j1["error"]
        assert j2 is not None and j2["status"] == "completed"
    finally:
        runner.shutdown()


def test_runner_resumes_queued_job_with_valid_audio(tmp_path: Path):
    """重启后仍有有效音频的 queued/transcribing 任务要自动重新入队。"""
    rec = tmp_path / "recordings"
    rec.mkdir(parents=True)
    audio = rec / "20261123_120000_断点续转_stream.wav"
    audio.write_bytes(_make_wav_bytes(seconds=1.0))

    (tmp_path / "jobs.json").write_text(json.dumps({
        "j_resume": {
            "id": "j_resume", "title": "断点续转", "status": "transcribing",
            "audio_path": str(audio), "created_at": time.time(), "logs": [],
            "progress_pct": 40.0, "error": "",
        },
    }, ensure_ascii=False), encoding="utf-8")

    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        deadline = time.time() + 10.0
        job = {}
        while time.time() < deadline:
            job = runner.get_job("j_resume") or {}
            if job.get("status") in ("completed", "failed"):
                break
            time.sleep(0.05)
        assert job.get("status") == "completed", job
        assert job.get("sentence_count") == 2
    finally:
        runner.shutdown()


def test_runner_resume_marks_failed_when_audio_missing(tmp_path: Path):
    """重启时 queued 但音频已丢失 → failed，不能无限排队。"""
    (tmp_path / "jobs.json").write_text(json.dumps({
        "j_gone": {
            "id": "j_gone", "title": "音频丢了", "status": "queued",
            "audio_path": str(tmp_path / "recordings" / "nope.wav"),
            "created_at": time.time(), "logs": [],
        },
    }, ensure_ascii=False), encoding="utf-8")

    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        job = runner.get_job("j_gone") or {}
        assert job.get("status") == "failed"
        assert "有效音频" in job.get("error", "")
    finally:
        runner.shutdown()


def test_start_stream_failure_marks_job_failed_not_recording(tmp_path: Path, monkeypatch):
    """P0 回归：rec.start() 抛异常时任务必须落 failed，不能永久卡 recording。"""
    from wxlive import stream_capture

    def _boom(self):  # noqa: ANN001
        raise OSError("模拟：宿主 ffmpeg 缺少 .so")

    monkeypatch.setattr(stream_capture.StreamRecorder, "start", _boom, raising=True)
    # 不依赖本机是否装了 ffmpeg，直接让前置检查通过
    import wxlive.nas_runner as _nr
    monkeypatch.setattr(_nr, "find_ffmpeg", lambda: "ffmpeg")

    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        with pytest.raises(RuntimeError, match="启动拉流录制失败"):
            runner.start_stream_job("https://example.com/live.flv", name="启动失败场")

        jobs = runner.list_jobs()
        assert len(jobs) == 1
        job = jobs[0]
        assert job["status"] == "failed", job
        assert "启动拉流录制失败" in job["error"]
        assert job["stop_reason"] == "ffmpeg_error"
        assert job["truncated"] is True
        assert runner._recorders == {}
    finally:
        runner.shutdown()


def test_classify_stop_reason_codes():
    """收尾归因：404 / 403 / 网络错误 / 崩溃 / 用户停止要能区分。"""
    from wxlive.nas_runner import classify_stop_reason

    class _Rec:
        def __init__(self, errors=(), **kw):
            self.errors = list(errors)
            self.user_stopped = kw.get("user_stopped", False)
            self.stall_killed = kw.get("stall_killed", False)

    assert classify_stop_reason(_Rec(["HTTP error 404 Not Found"]))[0] == "stream_ended_404"
    assert classify_stop_reason(_Rec(["Server returned 403 Forbidden"]))[0] == "auth_expired_403"
    assert classify_stop_reason(_Rec(["Connection timed out"]))[0] == "network_error"
    assert classify_stop_reason(_Rec([]), exit_code=1)[0] == "ffmpeg_error"
    assert classify_stop_reason(_Rec([]), exit_code=0)[0] == "stream_ended"
    assert classify_stop_reason(_Rec(user_stopped=True))[0] == "user_stop"
    assert classify_stop_reason(_Rec(stall_killed=True))[0] == "watchdog_stalled"


# ---------- 断流收尾的「是不是被掐断」判据（DEBT-012，2026-12-01）----------
#
# ## 判据从「音量」改成「末句内容」（同日修正）
#
# 旧实现：断流前测到过声音（RMS > 阈值）→ 补「主播可能还在播」。
# 把 9 场 `stream_ended_404` 的末句逐条打出来之后，这个前提被推翻：
# **7 场是明确的下播道别**（「再见」「不见不散」「今天就讲到这里」），
# 只有 1 场是真的半句截断。
#
# 主播说话时当然有声音，所以 RMS 判据在全部 9 场都成立 —— 旧实现会给
# 7 场正常收工的场次都补一句「主播可能还在播，建议重新解析地址续录」。
# 那不是「少说」，是给出错误结论，比不说更糟。
#
# 新判据落在内容上：末句像道别 → 正常收工；不像 → 疑似截断；
# 没有末句 → 只描述「测到过声音」这个事实，不给行动建议。

# 真实场次的末句（本轮从 NAS 产物里逐条取出的原文）
_REAL_FAREWELL_LINES = [
    "好，各位家长，那我们今天直播就到这里哈，好，再见。",
    "今天我们直播到这里结束了，感谢各位的收听，我们下次再见，拜拜。",
    "然后我们明天早上8点不见不散。",
    "家人们没有什么问题，我们今天直播到这里结束了，再次感谢大家的陪伴，大家这两天能睡个好觉了，明天见。",
    "五六年级啊，我们的密考体系好，今天就到这里吧，很高兴见。",
    "我们今天讲到这。",
    "好了，来，那咱们今天的直播就讲到这里了啊，咱们明天不见不散。",
]

# 只有这 1 场是真的半句截断。原先把「那改天再聊哈」也归进 truncated，
# 复核后改判：它出现在一场 388 秒的短场次末尾，语义上是完整的道别
# （主播说完「改天再聊」就散了），不是话没说完。
# **不能为了凑「两类都有」就把边界样本硬塞进某一边** —— 判据要跟事实走。
_REAL_TRUNCATED_LINES = [
    "那家长我们今天。",           # 明确半句，主语+主语，没有谓语
]

_REAL_FAREWELL_LINES_EXTRA = [
    "那改天再聊哈，改天再聊。",   # 短场次的完整道别
]


def test_stream_end_farewell_detected_on_real_lines():
    """8 场真实的下播道别末句 → 必须判成 farewell。

    用真实原文做参数化，不用构造句：夹具用假形态，测试就守不住真形态。
    """
    from wxlive.nas_runner import classify_stream_end

    for line in _REAL_FAREWELL_LINES + _REAL_FAREWELL_LINES_EXTRA:
        assert classify_stream_end(line) == "farewell", line


def test_stream_end_truncated_on_real_half_sentences():
    """真实的半句末句 → 必须判成 truncated，不能因为「有声音」就放过。"""
    from wxlive.nas_runner import classify_stream_end

    for line in _REAL_TRUNCATED_LINES:
        assert classify_stream_end(line) == "truncated", line


def test_stream_end_empty_is_unknown_not_farewell():
    """没有末句 → unknown。不能压成 farewell（那会把真截断当成正常）。"""
    from wxlive.nas_runner import classify_stream_end

    assert classify_stream_end("") == "unknown"
    assert classify_stream_end("   ") == "unknown"


def test_stream_loss_no_note_on_farewell_even_with_voice():
    """**核心回归**：正常下播 + 测到过声音 → 绝不能补「主播还在播」。

    这是旧实现的真实误报路径：9 场 404 里 7 场走的就是这条，
    主播说完「再见」断流，RMS 当然还在阈值之上。
    """
    from wxlive.nas_runner import annotate_stream_loss

    text = "流地址返回 404/410（直播已结束或签名地址失效）"
    for line in _REAL_FAREWELL_LINES:
        out = annotate_stream_loss(
            "stream_ended_404", text, last_heard_rms=0.0452,
            silence_threshold=0.002, last_text=line)
        assert out == text, f"误报：{line}"
        assert "主播" not in out
        assert "掐断" not in out


def test_stream_loss_note_on_truncated():
    """末句是半句 → 必须提示疑似被掐断，并带出末句原文供人核对。"""
    from wxlive.nas_runner import annotate_stream_loss

    text = "流地址返回 404/410（直播已结束或签名地址失效）"
    out = annotate_stream_loss(
        "stream_ended_404", text, last_heard_rms=0.03,
        silence_threshold=0.002, last_text="那家长我们今天。")
    assert "末句不完整" in out
    assert "那家长我们今天" in out
    assert "掐断" in out


def test_stream_loss_unknown_text_describes_without_advising():
    """没有末句可判 + 测到过声音 → 只描述事实，不给「重新解析地址」的建议。"""
    from wxlive.nas_runner import annotate_stream_loss

    text = "流地址返回 404/410（直播已结束或签名地址失效）"
    out = annotate_stream_loss(
        "stream_ended_404", text, last_heard_rms=0.0175, silence_threshold=0.002)
    assert "断流前测到过声音" in out
    assert "RMS 0.0175" in out
    assert "无法区分" in out
    # 不知道就别指挥人去重录
    assert "重新解析地址" not in out
    assert "主播可能还在播" not in out


def test_stream_loss_user_stop_never_annotated():
    """主动停止：King 明确说过这类场次本来就没有下播话术。

    即使末句是半句、即使测到声音，也不能补任何截断提示。
    """
    from wxlive.nas_runner import annotate_stream_loss

    text = "用户手动停止录制"
    out = annotate_stream_loss(
        "user_stop", text, last_heard_rms=0.05,
        silence_threshold=0.002, last_text="那家长我们今天。")
    assert out == text


def test_stream_loss_note_silent_stays_plain():
    """断流前是静音（rms 低于阈值）→ 不加提示，保持原本文案。

    负向用例：没有它，「什么都加提示」的实现也能过正向测试。
    """
    from wxlive.nas_runner import annotate_stream_loss

    text = "流地址返回 404/410（直播已结束或签名地址失效）"
    out = annotate_stream_loss(
        "stream_ended_404", text, last_heard_rms=0.0005, silence_threshold=0.002)
    assert out == text
    assert "主播可能还在播" not in out


def test_stream_loss_note_absent_when_never_sampled():
    """从没采到样本（rms=0）→ 不臆断，原样返回。"""
    from wxlive.nas_runner import annotate_stream_loss

    text = "流地址返回 404/410（直播已结束或签名地址失效）"
    assert annotate_stream_loss("stream_ended_404", text, 0.0, 0.002) == text


def test_watch_recorder_end_to_end_survives_404_stop(tmp_path: Path):
    """端到端：`_watch_recorder` 收尾路径必须真的跑完，不能抛异常。

    ## 为什么需要这条（2026-12-01 实测）

    上面几条纯函数用例**全都通过**，但真实调用点写的是
    `self.silence_rms_threshold` —— 那是 `NasSettings` 的字段，
    `NasJobRunner` 上根本没有这个属性。pytest 只打出一条
    `PytestUnhandledThreadExceptionWarning`，用例依然全绿。

    危害：`_watch_recorder` 跑在看门狗线程里，AttributeError 会被线程吞掉，
    于是 `_update_job(stop_reason=...)` 之后的收尾逻辑整段不执行 ——
    任务永远停在 recording。**纯函数测试测不到调用点，只有跑真路径能。**
    """
    from wxlive import stream_capture

    rec_dir = tmp_path / "recordings"
    rec_dir.mkdir(parents=True)

    class _FakeRec:
        """模拟一个已经断流退出的录制器：有有效音频、进程已停。"""

        def __init__(self) -> None:
            self.out_path = rec_dir / "fake_stream.wav"
            self.out_path.write_bytes(_make_wav_bytes(seconds=1.0))
            self.running = False           # 一进循环就退出 → 走断流收尾分支
            self.errors = ["HTTP error 404 Not Found"]
            self.exit_code = 1
            self.user_stopped = False
            self.stall_killed = False
            self.returncode = 1

        def stop(self) -> None:
            self.running = False

    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        job = runner.add_job(title="断流收尾端到端") if hasattr(runner, "add_job") else None
        job_id = job["id"] if job else "j_e2e"
        if not job:
            runner._jobs[job_id] = {
                "id": job_id, "title": "断流收尾端到端", "status": "recording",
                "logs": [], "created_at": time.time(), "auto_transcribe": False,
            }

        rec = _FakeRec()
        runner._watch_recorder(job_id, rec)

        got = runner.get_job(job_id) or {}
        # 关键断言：收尾逻辑真的执行到了（而不是被 AttributeError 打断）
        assert got.get("stop_reason") == "stream_ended_404", got
        assert got.get("truncated") is True
        # 本次没采到静音样本（running 立刻为 False），所以不该出现臆断文案
        assert "主播可能还在播" not in (got.get("stop_reason_text") or "")
    finally:
        runner.shutdown()


def test_stream_loss_note_only_for_stream_loss_codes():
    """正常收工（静音判停/用户停止）不该被加断流提示。"""
    from wxlive.nas_runner import annotate_stream_loss

    for code, text in [
        ("silence_timeout", "连续静音达到阈值"),
        ("user_stop", "用户手动停止录制"),
        ("stream_ended", "流已结束（ffmpeg 正常退出）"),
    ]:
        assert annotate_stream_loss(code, text, 0.05, 0.002) == text


def test_meta_asr_records_per_job_usage(tmp_path: Path):
    """meta.asr 不能泄漏单例累计统计（audio_seconds=22502.3 那种）。"""
    class _CumulativeEngine(_FakeEngine):
        @property
        def stats(self) -> dict:
            # 模拟进程级单例的累计值
            return {
                "backend": "fake", "model": "fake-model", "num_threads": 2,
                "audio_seconds": 22502.3, "infer_seconds": 9999.0, "rtf": 0.44,
            }

    wav_bytes = _make_wav_bytes(seconds=1.0)
    runner = NasJobRunner(data_dir=tmp_path,
                          engine_factory=lambda t, l: _CumulativeEngine())
    app = create_app(runner=runner)
    try:
        with TestClient(app) as client:
            r = client.post(
                "/api/jobs/upload",
                data={"name": "单场用量", "auto_transcribe": "true"},
                files={"file": ("usage.wav", io.BytesIO(wav_bytes), "audio/wav")},
            )
            jid = r.json()["id"]
            deadline = time.time() + 10.0
            job = {}
            while time.time() < deadline:
                job = client.get(f"/api/jobs/{jid}").json()
                if job["status"] in ("completed", "failed"):
                    break
                time.sleep(0.05)
            assert job["status"] == "completed", job

            doc = json.loads(Path(job["json_path"]).read_text(encoding="utf-8"))
            asr = doc["meta"]["asr"]
            assert asr["backend"] == "fake"
            assert 0.5 <= asr["audio_seconds"] <= 2.0, asr
            assert asr["infer_seconds"] < 60.0, asr
            assert asr["rtf"] != 0.44, "rtf 用了单例累计值"
    finally:
        runner.shutdown()


def test_library_download_allows_chinese_stem(tmp_path: Path):
    """中文标题目录必须能单条下载（此前被 ASCII 正则一律 400）。"""
    from urllib.parse import quote

    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        d = runner.transcripts_dir / "20261123_120000_家长必看专场_stream"
        d.mkdir(parents=True)
        (d / "a.md").write_text("# 标题\n\n中文场次正文。\n", encoding="utf-8")
        (d / "a.json").write_text('{"segments":[]}', encoding="utf-8")

        app = create_app(runner=runner)
        with TestClient(app) as client:
            stem = quote(d.name)
            r = client.get(f"/api/library/{stem}/download/md")
            assert r.status_code == 200, r.text
            assert "中文场次正文" in r.text
            r2 = client.get(f"/api/library/{stem}/download/json")
            assert r2.status_code == 200, r2.text
    finally:
        runner.shutdown()


def test_settings_masking_and_persistence(tmp_path: Path):
    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        s1 = runner.update_settings(
            {
                "local_threads": 6,
                "enable_llm": True,
                "llm_endpoint": "https://example.com/v1/chat/completions",
                "llm_api_key": "sk-secret-1234567890",
                "llm_reasoning_effort": "low",
            }
        )
        assert s1["local_threads"] == 6
        assert s1["has_api_key"] is True
        assert "1234567890" not in s1["llm_api_key_masked"]
        assert s1["llm_api_key_masked"].startswith("sk-s")

        # 局部更新且不传 api_key，或传掩码时，不覆盖原 key
        s2 = runner.update_settings({"llm_api_key": s1["llm_api_key_masked"], "local_threads": 4})
        assert s2["has_api_key"] is True
        assert s2["local_threads"] == 4

        s3 = runner.update_settings({"clear_api_key": True})
        assert s3["has_api_key"] is False
        assert s3["llm_api_key_masked"] == ""
    finally:
        runner.shutdown()


def test_fastapi_upload_transcribe_download_and_repostprocess(tmp_path: Path, monkeypatch):
    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    app = create_app(runner=runner)

    try:
        with TestClient(app) as client:
            r_home = client.get("/")
            assert r_home.status_code == 200
            assert "WXLive NAS" in r_home.text

            r_health = client.get("/api/health")
            assert r_health.status_code == 200
            assert r_health.json()["ok"] is True

            # 无效 URL 探测与启动
            r_probe = client.post("/api/probe", json={"url": "not-a-url"})
            assert r_probe.status_code == 200
            assert r_probe.json()["ok"] is False

            r_bad_stream = client.post("/api/jobs/stream", json={"url": "bad"})
            assert r_bad_stream.status_code == 400

            # 整条 ffmpeg 命令应能被识别（微信下载按钮复制出来的就是这个形态）
            r_cmd = client.post(
                "/api/jobs/stream",
                json={"url": 'ffmpeg -i "https://127.0.0.1:9/nope.flv" -c copy -y x.flv'},
            )
            # 地址不可拉会失败，但绝不能因为"看不懂命令"被判 400
            assert r_cmd.status_code in (200, 500), r_cmd.text
            if r_cmd.status_code == 200:
                job = r_cmd.json()
                client.post(f"/api/jobs/{job['id']}/stop",
                            json={"transcribe": False})

            # 上传 WAV 并自动完成假 ASR 转写
            wav_bytes = _make_wav_bytes(seconds=2.0)
            r_up = client.post(
                "/api/jobs/upload",
                files={"file": ("demo.wav", wav_bytes, "audio/wav")},
                data={"name": "测试场次"},
            )
            assert r_up.status_code == 200
            job_id = r_up.json()["id"]

            final = None
            for _ in range(40):
                cur = client.get(f"/api/jobs/{job_id}").json()
                if cur["status"] in ("completed", "failed"):
                    final = cur
                    break
                time.sleep(0.1)

            assert final is not None and final["status"] == "completed", final
            assert final["sentence_count"] == 2
            assert final["llm_status"] == "skipped: llm_disabled"
            assert final["has_md"] and final["has_json"] and final["has_audio"]

            tr = client.get(f"/api/jobs/{job_id}/transcript").json()
            assert "省实" in tr["md_text"]  # SS 暗语展开验证

            # ---- meta.quality 必须在「首次转写」路径就写入 ----
            #
            # 2026-11-30 实测发现的缺口：`check_segments` 原本只在
            # `repostprocess_job` 里调用，首次转写路径没调。
            # 后果是每场真实录制都缺 meta.quality，只有手动重跑 postprocess
            # 才补上 —— 当时还误以为是容器没重建。
            #
            # 和 meta.text 是同一个模式（功能只实现了一条路径），
            # 所以这里对两条路径都要断言。
            art = client.get(f"/api/jobs/{job_id}/download/json").json()
            meta = art.get("meta") or {}
            assert "quality" in meta, f"首次转写路径缺 meta.quality，实际 keys={sorted(meta)}"
            q = meta["quality"]
            assert q.get("segments") == 2
            assert "punct_only" in q, "quality 缺 punct_only 字段"
            assert "text" in meta, "首次转写路径缺 meta.text"

            dl = client.get(f"/api/jobs/{job_id}/download/md")
            assert dl.status_code == 200
            assert "微信直播逐字稿" in dl.text

            # 启用 LLM 并 mock 后处理重跑
            monkeypatch.setattr(
                postprocess,
                "fix_errors",
                lambda lines, **kw: [line.replace("时间节点", "报名时间节点") for line in lines],
            )
            monkeypatch.setattr(
                postprocess,
                "build_digest",
                lambda segs, **kw: (
                    kw["out_stats"].update({"ok": True}) or "## 一句话概括\n测试整理成功。"
                ),
            )
            client.put(
                "/api/settings",
                json={"enable_llm": True, "llm_endpoint": "http://127.0.0.1:9999/v1/chat/completions"},
            )
            r_re = client.post(f"/api/jobs/{job_id}/postprocess")
            assert r_re.status_code == 200
            assert r_re.json()["llm_status"] == "ok"
            assert r_re.json()["changed_count"] == 1

            tr2 = client.get(f"/api/jobs/{job_id}/transcript").json()
            assert "AI 整理要点" in tr2["md_text"]
            assert "报名时间节点" in tr2["md_text"]

            r_del = client.delete(f"/api/jobs/{job_id}?delete_files=true")
            assert r_del.status_code == 200
            assert client.get(f"/api/jobs/{job_id}").status_code == 404
    finally:
        runner.shutdown()


# ---------------- 磁盘保留策略 API ----------------

def test_cleanup_settings_roundtrip(tmp_path: Path):
    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        s = runner.update_settings({
            "retention_days": 14,
            "cleanup_delete_transcripts": True,
            "cleanup_interval_hours": 12,
        })
        assert s["retention_days"] == 14
        assert s["cleanup_delete_transcripts"] is True
        assert s["cleanup_interval_hours"] == 12

        # 负数要被钳到 0，间隔至少 1 小时
        s2 = runner.update_settings({"retention_days": -5, "cleanup_interval_hours": 0})
        assert s2["retention_days"] == 0
        assert s2["cleanup_interval_hours"] == 1
    finally:
        runner.shutdown()


def test_cleanup_plan_and_run_via_api(tmp_path: Path):
    """API 层的预览与执行：预览不删文件，执行才删。"""
    import time as _t

    rec = tmp_path / "recordings"
    rec.mkdir(parents=True)
    audio = rec / "old.wav"
    audio.write_bytes(b"\0" * 4096)

    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        old_ts = _t.time() - 60 * 86400
        with runner._lock:
            runner._jobs["j_old"] = {
                "id": "j_old", "title": "老场次", "status": "completed",
                "audio_path": str(audio), "md_path": "",
                "created_at": old_ts, "logs": [],
            }
            runner._save_jobs()

        runner.update_settings({"retention_days": 30})
        app = create_app(runner=runner)
        with TestClient(app) as client:
            p = client.post("/api/cleanup/plan").json()
            assert p["enabled"] is True
            assert p["count"] == 1
            assert p["total_bytes"] == 4096
            assert p["total_human"].endswith("KB")
            assert audio.exists(), "预览阶段绝不能删文件"

            r = client.post("/api/cleanup/run", json={"dry_run": False}).json()
            assert r["ok"] is True
            assert r["deleted_count"] == 1
            assert r["freed_human"].endswith("KB")
            assert not audio.exists()

            # 默认 dry_run=True：不带 body 也不能真删
            audio.write_bytes(b"\0" * 100)
            r2 = client.post("/api/cleanup/run").json()
            assert r2["dry_run"] is True
            assert audio.exists()
    finally:
        runner.shutdown()


def test_cleanup_status_endpoint(tmp_path: Path):
    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        runner.update_settings({"retention_days": 0})
        app = create_app(runner=runner)
        with TestClient(app) as client:
            s = client.get("/api/cleanup/status").json()
            assert s["retention_days"] == 0
            assert s["auto_enabled"] is False
    finally:
        runner.shutdown()


def test_library_listing_and_export_zip(tmp_path: Path):
    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        d = runner.transcripts_dir / "session_abc"
        d.mkdir(parents=True)
        (d / "20261123_101010_nas_low.md").write_text(
            "# 标题\n\n- 会话 ID：x\n\n这是正文。\n", encoding="utf-8")
        (d / "20261123_101010_nas_low.json").write_text(
            '{"segments":[]}', encoding="utf-8")

        app = create_app(runner=runner)
        with TestClient(app) as client:
            lib = client.get("/api/library").json()
            assert lib["count"] == 1
            item = lib["items"][0]
            assert item["stem"] == "session_abc"
            assert item["has_md"] and item["has_json"]
            assert "这是正文" in item["preview"]

            z = client.get("/api/library/export")
            assert z.status_code == 200
            assert z.headers["content-type"] == "application/zip"
            assert "attachment" in z.headers["content-disposition"]

            import io as _io
            import zipfile
            with zipfile.ZipFile(_io.BytesIO(z.content)) as zf:
                names = zf.namelist()
            assert any(n.endswith(".md") for n in names)
            assert any(n.endswith(".json") for n in names)

            dl = client.get(f"/api/library/{item['stem']}/download/md")
            assert dl.status_code == 200
            assert "这是正文" in dl.text
    finally:
        runner.shutdown()


def test_library_export_empty_returns_404(tmp_path: Path):
    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        app = create_app(runner=runner)
        with TestClient(app) as client:
            assert client.get("/api/library/export").status_code == 404
    finally:
        runner.shutdown()


@pytest.mark.parametrize("stem", [
    "..", "../..", "../../etc", "a/b", "con", "", "x" * 200,
    # 反斜杠用 chr(92) 拼出来，避免源码里的  被当成退格符
    "a" + chr(92) + "b",
    ".." + chr(92) + ".." + chr(92) + "windows",
])
def test_library_download_rejects_path_traversal(tmp_path: Path, stem: str):
    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        app = create_app(runner=runner)
        with TestClient(app) as client:
            r = client.get(f"/api/library/{stem}/download/md")
            assert r.status_code in (400, 404), f"{stem!r} 应该被拒绝，实际 {r.status_code}"
    finally:
        runner.shutdown()


def test_export_respects_size_cap(tmp_path: Path, monkeypatch):
    """导出上限：超过阈值要明确拒绝（413），而不是把 NAS 内存吃满。"""
    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        # 把上限压到极小，避免真造 256MB 文件
        monkeypatch.setattr(type(runner), "EXPORT_MAX_BYTES", 100)

        d = runner.transcripts_dir / "big"
        d.mkdir(parents=True)
        (d / "a.md").write_text("x" * 500, encoding="utf-8")

        app = create_app(runner=runner)
        with TestClient(app) as client:
            r = client.get("/api/library/export")
            assert r.status_code == 413
            assert "导出上限" in r.json()["detail"]
    finally:
        runner.shutdown()


def test_export_skips_symlinks(tmp_path: Path):
    """符号链接不能被打进 zip（可能指向库外文件）。"""
    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        outside = tmp_path / "secret.txt"
        outside.write_text("do not export", encoding="utf-8")

        d = runner.transcripts_dir / "s1"
        d.mkdir(parents=True)
        (d / "ok.md").write_text("hello", encoding="utf-8")
        link = d / "leak.md"
        try:
            link.symlink_to(outside)
        except OSError:
            pytest.skip("当前系统不支持创建符号链接")

        import io as _io
        import zipfile

        data, _ = runner.export_library()
        # zip 是压缩的，必须解包再比对内容（直接搜明文会假阴性）
        with zipfile.ZipFile(_io.BytesIO(data)) as zf:
            names = zf.namelist()
            joined = b"".join(zf.read(n) for n in names)
        assert "s1/ok.md" in names
        assert not any("leak" in n for n in names), f"符号链接被打包了：{names}"
        assert b"do not export" not in joined
        assert b"hello" in joined
    finally:
        runner.shutdown()


# ---------------- 回归：herdr 对立性审查 C1/C2/C3 ----------------

def test_c1_corrupt_job_entry_does_not_orphan_all_audio(tmp_path: Path):
    """C1 回归：一条畸形任务记录不能拖垮整份任务表（否则老录音全被当孤儿删）。"""
    import os

    rec = tmp_path / "recordings"
    rec.mkdir(parents=True)
    audio = rec / "20260101_120000_老直播_stream.wav"
    audio.write_bytes(b"\0" * 4096)
    old = time.time() - 100 * 86400
    os.utime(audio, (old, old))

    # 一条正常 + 一条畸形
    (tmp_path / "jobs.json").write_text(json.dumps({
        "j1": {"id": "j1", "title": "老直播", "status": "completed",
               "audio_path": str(audio), "md_path": "",
               "created_at": old, "logs": []},
        "j2": "oops",
    }, ensure_ascii=False), encoding="utf-8")

    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        assert len(runner._jobs) == 1, "健康任务记录不该被畸形条目带走"
        assert runner._jobs_load_error, "应记录损坏告警"
        # 坏条目已备份
        assert (tmp_path / "jobs.corrupt.json").exists()

        # 真删必须被拒绝
        res = runner.run_cleanup(dry_run=False, trigger="test")
        assert res["ok"] is False
        assert "损坏" in res["error"]
        assert audio.exists(), "损坏状态下文件被删了"
    finally:
        runner.shutdown()


def test_c1_empty_jobs_but_audio_present_refuses_delete(tmp_path: Path):
    """C1 另一半：任务表为空但有音频 → 疑似损坏，拒绝真删。"""
    rec = tmp_path / "recordings"
    rec.mkdir(parents=True)
    (rec / "20260101_120000_x_stream.wav").write_bytes(b"\0" * 1024)

    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        runner.update_settings({"retention_days": 30})
        res = runner.run_cleanup(dry_run=False, trigger="test")
        assert res["ok"] is False
        assert "疑似任务表损坏" in res["error"]
    finally:
        runner.shutdown()


def test_c2_retention_disabled_by_default(tmp_path: Path):
    """C2 回归：新装默认不自动删（破坏性操作必须由人显式开启）。"""
    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        s = runner.get_settings()
        assert s["retention_days"] == 0, f"默认值应为 0（不自动删），实际 {s['retention_days']}"
        st = runner.cleanup_status()
        assert st["auto_enabled"] is False
    finally:
        runner.shutdown()


def test_c2_cleanup_history_records_paths(tmp_path: Path):
    """C2 另一半：删除清单要落盘，能回答"我哪天那场录音哪去了"。"""
    rec = tmp_path / "recordings"
    rec.mkdir(parents=True)
    audio = rec / "20260101_120000_gone_stream.wav"
    audio.write_bytes(b"\0" * 2048)
    old = time.time() - 100 * 86400
    import os
    os.utime(audio, (old, old))

    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        with runner._lock:
            runner._jobs["j1"] = {
                "id": "j1", "title": "被清的场次", "status": "completed",
                "audio_path": str(audio), "md_path": "",
                "created_at": old, "logs": [],
            }
            runner._save_jobs()
        runner.update_settings({"retention_days": 30})

        res = runner.run_cleanup(dry_run=False, trigger="manual")
        assert res["deleted_count"] == 1
        assert not audio.exists()

        hist = tmp_path / "cleanup_history"
        assert hist.is_dir(), "没有清理历史目录"
        files = list(hist.glob("*.json"))
        assert files, "没有写清理清单"
        doc = json.loads(files[0].read_text(encoding="utf-8"))
        paths = [d["name"] for d in doc.get("deleted", [])]
        assert "20260101_120000_gone_stream.wav" in paths
    finally:
        runner.shutdown()


def test_m2_cleanup_thread_starts_when_enabled_later(tmp_path: Path):
    """M2 回归：启动后把保留天数从 0 改成 >0，定时线程要能起来。"""
    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        assert runner.cleanup_status()["worker_alive"] is False
        runner.update_settings({"retention_days": 30})
        for _ in range(30):
            if runner.cleanup_status()["worker_alive"]:
                break
            time.sleep(0.05)
        assert runner.cleanup_status()["worker_alive"] is True
    finally:
        runner.shutdown()


def test_m9_zero_rms_threshold_clamped(tmp_path: Path):
    """M9 回归：silence_rms_threshold=0 会让判停静默失效，必须钳住。"""
    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        s = runner.update_settings({"silence_rms_threshold": 0})
        assert s["silence_rms_threshold"] >= 1e-6
    finally:
        runner.shutdown()


def test_c3_token_required_for_mutating_endpoints(tmp_path: Path):
    """C3 回归：开了 token 后，写操作必须带令牌；GET 保持开放。"""
    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        app = create_app(runner=runner, require_token="secret-token")
        with TestClient(app) as client:
            # GET 不需要 token
            assert client.get("/api/health").status_code == 200

            # 写操作没 token → 401
            r = client.post("/api/cleanup/run", json={"dry_run": True})
            assert r.status_code == 401

            # 带上就放行
            r = client.post("/api/cleanup/run", json={"dry_run": True},
                            headers={"X-WXLIVE-Token": "secret-token"})
            assert r.status_code == 200
    finally:
        runner.shutdown()


def test_c3_rejects_foreign_host_header(tmp_path: Path):
    """C3 另一半：陌生 Host 头（DNS rebinding）要被挡住。"""
    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        app = create_app(runner=runner)
        with TestClient(app) as client:
            r = client.get("/api/health", headers={"Host": "evil.example.com"})
            assert r.status_code == 400
            # IP 与 localhost 正常放行
            assert client.get("/api/health", headers={"Host": "127.0.0.1"}).status_code == 200
            assert client.get("/api/health", headers={"Host": "localhost"}).status_code == 200
    finally:
        runner.shutdown()


def test_h2_recording_limits_defaults(tmp_path: Path):
    """H2：录制上限必须有默认值（防永不结束的流写满磁盘）。"""
    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        s = runner.get_settings()
        assert s["max_record_hours"] > 0
        assert s["max_record_gb"] > 0
        assert s["min_record_seconds"] == 300
    finally:
        runner.shutdown()


def test_min_record_and_limits_settings_api_roundtrip(tmp_path: Path):
    """min_record_seconds 与录制上限通过 PUT /api/settings 可读写，首页含四标签页。"""
    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        app = create_app(runner=runner)
        with TestClient(app) as client:
            r = client.put(
                "/api/settings",
                json={
                    "min_record_seconds": 600,
                    "max_record_hours": 6,
                    "max_record_gb": 3,
                },
            )
            assert r.status_code == 200
            data = r.json()
            assert data["min_record_seconds"] == 600
            assert data["max_record_hours"] == 6
            assert data["max_record_gb"] == 3

            home = client.get("/").text
            for marker in ("view-workspace", "view-library", "view-storage", "view-settings", "最短录制保护"):
                assert marker in home
    finally:
        runner.shutdown()


def test_is_placeholder_title():
    from wxlive.nas_runner import is_placeholder_title

    assert is_placeholder_title("")
    assert is_placeholder_title("直播_20261123_114405")
    assert is_placeholder_title("orig_2042980977478071617_orig")
    assert is_placeholder_title("音频_20261123_120000")
    assert not is_placeholder_title("北大文辉讲学习 - 欢迎来到我的直播间")


def test_suggest_title_cleans_llm_output(monkeypatch):
    from wxlive import postprocess

    monkeypatch.setattr(
        postprocess,
        "_call",
        lambda **kw: '标题：「积极人生家庭教育 - 厌学六大解法」\n说明：不需要',
    )
    got = postprocess.suggest_title(
        "这是一场关于青少年厌学五大类型与六大解法的家庭教育直播。",
        endpoint="http://fake/v1/chat/completions",
        api_key="k",
    )
    assert got == "积极人生家庭教育 - 厌学六大解法"


def test_rename_and_auto_title_job_endpoints(tmp_path: Path, monkeypatch):
    """手动重命名 + 自动/手动 AI 识别命名会同步更新任务、逐字稿与文件库。"""
    from wxlive import postprocess

    wav_bytes = _make_wav_bytes(seconds=1.0)

    monkeypatch.setattr(postprocess, "fix_errors", lambda lines, **kw: lines)
    monkeypatch.setattr(postprocess, "build_digest", lambda segs, **kw: "## 一句话概括\n测试厌学解法直播。")
    # 桩要跟着**真实调用路径**走：`_maybe_auto_title` 现在用两段式接口，
    # 只桩 `suggest_title` 会让自动命名静默失效（本轮就是这么被测试抓到的）。
    monkeypatch.setattr(
        postprocess,
        "suggest_title_parts",
        lambda src, **kw: {"channel": "积极人生", "topic": "厌学六大解法"},
    )

    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        runner.update_settings({"enable_llm": True, "llm_endpoint": "http://fake", "auto_title": True})
        app = create_app(runner=runner)
        with TestClient(app) as client:
            # 1) 占位名（orig_xxx_orig）在转写整理后应自动被 AI 命名替换
            r = client.post(
                "/api/jobs/upload",
                data={"name": "orig_2079009824565503324_orig", "auto_transcribe": "true"},
                files={"file": ("sample.wav", io.BytesIO(wav_bytes), "audio/wav")},
            )
            assert r.status_code == 200
            jid = r.json()["id"]

            deadline = time.time() + 10.0
            job = {}
            while time.time() < deadline:
                job = client.get(f"/api/jobs/{jid}").json()
                if job["status"] in ("completed", "failed"):
                    break
                time.sleep(0.05)

            assert job["status"] == "completed"
            # 新格式：日期取自 created_at + 频道 + 主题（King 2026-12-01 需求）
            expect = f"{titling.job_date(job.get('created_at'))} 积极人生 - 厌学六大解法"
            assert job["title"] == expect, job["title"]
            assert job.get("auto_named") is True

            # 文件库和 .md 标题行也同步更新
            lib = client.get("/api/library").json()
            assert any(it["title"] == expect for it in lib["items"])
            md_text = client.get(f"/api/jobs/{jid}/transcript").json()["md_text"]
            assert f"# 微信直播逐字稿（{expect}）" in md_text

            # 2) 手动重命名 PATCH /api/jobs/{id}
            r2 = client.patch(f"/api/jobs/{jid}", json={"title": "人工改好的直播名"})
            assert r2.status_code == 200
            assert r2.json()["title"] == "人工改好的直播名"
            assert r2.json()["auto_named"] is False

            # 3) 手动点击 AI 识别命名 POST /api/jobs/{id}/auto-title
            monkeypatch.setattr(
                postprocess,
                "suggest_title_parts",
                lambda src, **kw: {"channel": "积极人生家庭教育", "topic": "六大解法"},
            )
            r3 = client.post(f"/api/jobs/{jid}/auto-title")
            assert r3.status_code == 200
            assert "积极人生家庭教育" in r3.json()["title"]
            assert "六大解法" in r3.json()["title"]
            assert r3.json()["auto_named"] is True
    finally:
        runner.shutdown()


def test_custom_name_not_overwritten_by_auto_title(tmp_path: Path, monkeypatch):
    """用户明确指定的场次名称，不应在转写完成后被自动覆盖。"""
    from wxlive import postprocess

    wav_bytes = _make_wav_bytes(seconds=1.0)

    monkeypatch.setattr(postprocess, "fix_errors", lambda lines, **kw: lines)
    monkeypatch.setattr(postprocess, "build_digest", lambda segs, **kw: "## 一句话概括\n测试。")
    monkeypatch.setattr(postprocess, "suggest_title", lambda src, **kw: "不该覆盖这个名字")

    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        runner.update_settings({"enable_llm": True, "llm_endpoint": "http://fake", "auto_title": True})
        app = create_app(runner=runner)
        with TestClient(app) as client:
            r = client.post(
                "/api/jobs/upload",
                data={"name": "家长必看专场", "auto_transcribe": "true"},
                files={"file": ("sample.wav", io.BytesIO(wav_bytes), "audio/wav")},
            )
            jid = r.json()["id"]
            deadline = time.time() + 10.0
            job = {}
            while time.time() < deadline:
                job = client.get(f"/api/jobs/{jid}").json()
                if job["status"] in ("completed", "failed"):
                    break
                time.sleep(0.05)

            assert job["status"] == "completed"
            assert job["title"] == "家长必看专场"
    finally:
        runner.shutdown()


def test_probe_encrypted_vod_with_and_without_decrypt_key(tmp_path: Path, monkeypatch):
    """加密视频探测：缺 decrypt_key 应给出明确加密提示；提供正确 key 应通过头校验。"""
    from wxlive import sphdecrypt, stream_capture

    seed = 1902534306
    plain_mp4 = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2" + b"\x00" * 100
    ks = sphdecrypt.keystream(seed, 64)
    cipher_mp4 = bytes(b ^ ks[i] for i, b in enumerate(plain_mp4[:64])) + plain_mp4[64:]

    monkeypatch.setattr(sphdecrypt, "head_info", lambda url, timeout=20: {
        "status": 200, "content_length": len(cipher_mp4),
        "enc_flag": 1, "enc_len": 64,
    })
    monkeypatch.setattr(sphdecrypt, "open_decrypted", lambda url, enc_len, k, timeout=60: (
        sphdecrypt.DecryptingStream(io.BytesIO(cipher_mp4), enc_len, k)
    ))

    url = "https://finder.video.qq.com/251/20302/stodownload?encfilekey=ABC"
    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        app = create_app(runner=runner)
        with TestClient(app) as client:
            r1 = client.post("/api/probe", json={"url": url})
            assert r1.status_code == 200
            d1 = r1.json()
            assert d1["ok"] is False
            assert d1["encrypted"] is True
            assert "decrypt_key" in d1["error"]

            r2 = client.post("/api/probe", json={"url": url, "decrypt_key": seed})
            assert r2.status_code == 200
            d2 = r2.json()
            assert d2["ok"] is True
            assert d2["encrypted"] is True

            r3 = client.post("/api/probe", json={"url": url, "decrypt_key": 111111})
            assert r3.status_code == 200
            d3 = r3.json()
            assert d3["ok"] is False
            assert "不匹配" in d3["error"]

            # OpenAPI schema 必须声明 decrypt_key，供 GUI 自动探测能力
            spec = client.get("/openapi.json").json()
            schemas = spec["components"]["schemas"]
            assert "decrypt_key" in schemas["ProbeReq"]["properties"]
            assert "decrypt_key" in schemas["StreamStartReq"]["properties"]
    finally:
        runner.shutdown()


def test_allowed_hosts_and_read_auth_and_legacy_max_effort(tmp_path: Path):
    """验证 WXLIVE_ALLOWED_HOSTS、WXLIVE_READ_AUTH、旧 max 档位降级与 UI Token 注入。"""
    # 预写一个含历史 max 档位的 settings.json，确认不会拖垮其它设置加载
    (tmp_path / "settings.json").write_text(
        json.dumps({"llm_reasoning_effort": "max", "retention_days": 90}),
        encoding="utf-8",
    )
    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    try:
        s = runner.get_settings()
        assert s["llm_reasoning_effort"] == "low"
        assert s["retention_days"] == 90

        app = create_app(
            runner=runner,
            require_token="tok-123",
            allowed_hosts="one.20161213.xyz",
            require_read_auth=True,
        )
        with TestClient(app) as client:
            # 白名单域名放行，未知域名仍 400
            assert client.get(
                "/api/health", headers={"Host": "one.20161213.xyz:16666"}
            ).status_code == 200
            assert client.get(
                "/api/health", headers={"Host": "evil.example.com"}
            ).status_code == 400

            # Web UI 外壳和 /api/health 保持可访问，且告知需要鉴权
            home = client.get("/")
            assert home.status_code == 200
            assert "X-WXLIVE-Token" in home.text
            assert '<option value="max">' not in home.text

            h = client.get("/api/health").json()
            assert h["auth_required"] is True
            assert h["read_auth_required"] is True

            # 开启 read_auth 后，读 API 未带 token → 401，带上放行
            assert client.get("/api/jobs").status_code == 401
            assert client.get(
                "/api/jobs", headers={"X-WXLIVE-Token": "tok-123"}
            ).status_code == 200
            assert client.get(
                "/api/jobs", params={"token": "tok-123"}
            ).status_code == 200
    finally:
        runner.shutdown()





# ---------- 静音监测心跳日志（2026-12-01 实测缺陷）----------
#
# ## 缺陷形状
#
# 心跳日志原来挂在静音检测的 `elif` 上：
#     if verdict.checked:        # 有声音时恒为 True
#         ...
#     elif (now - last_status_log) >= 300:   # ← 永远到不了
#         ...「静音监测正常（已分析 Ns）」
#
# 直播有人说话时 `checked` 恒为真，`elif` 是死代码 → 5 分钟心跳从不输出。
# 实机：任务 `20261201_210433_aadcef` 录到 1302 秒，`logs` 只有 3 条。
#
# ## 为什么必须跑真循环
#
# 上一轮已经吃过一次亏（MEMORY §1.20）：纯函数用例全绿，真实调用点写错属性。
# 心跳的分支可达性只有在 `_watch_recorder` 里才成立，所以这条用例
# 真的调 `_watch_recorder`，用假时钟推进，不靠 `time.sleep`。


class _Clock:
    """可推进的假时钟：让 `_watch_recorder` 的 1 秒节拍瞬间跑完。

    ## 两个必须遵守的语义（都是这条用例踩出来的）

    1. **`time()` 不能自增**。真实墙钟在一轮循环里被读多次，值基本不变；
       如果每次调用都 +1 秒，时间流速就变成「循环体里调了几次 time()」的倍数，
       跟真实节拍完全脱钩 —— 第一版就是这样把 700 轮跑成 95 条心跳。
    2. **只有 `sleep()` 推进时间**。那才是真实世界里时间前进的唯一来源，
       也是 `_watch_recorder` 每轮末尾必然执行的那一句。
    """

    def __init__(self) -> None:
        self.now = 0.0

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += float(seconds or 0.0)


def _run_watch_with_clock(tmp_path: Path, monkeypatch, *, loops: int,
                          step: float = 1.0) -> dict:
    """跑真实的 `_watch_recorder`，时钟由假 Clock 驱动。

    录制器在第 `loops` 轮之后自行退出，从而走正常收尾分支。
    """
    import wxlive.nas_runner as nr

    rec_dir = tmp_path / "recordings"
    rec_dir.mkdir(parents=True, exist_ok=True)
    wav = rec_dir / "heartbeat_stream.wav"
    # 5 秒真实音频：保证 read_since 每轮都能读到内容（verdict.checked=True）
    wav.write_bytes(_make_wav_bytes(seconds=5.0))

    clock = _Clock()
    # `_watch_recorder` 里 `time.time()` 与 `time.sleep()` 都走 nr.time。
    # 只有 sleep 推进时间：那才是真实世界里时间前进的唯一来源。
    # 终止条件按**轮次**（每轮 sleep 一次）算，不能按日志条数 ——
    # 有声音时不写静音日志，日志条数跟循环轮次不是一回事。
    monkeypatch.setattr(nr.time, "time", clock.time)
    monkeypatch.setattr(nr.time, "sleep", clock.sleep)

    class _FakeRec:
        """持续"在录"的录制器：文件不再增长，但进程还活着。"""

        def __init__(self) -> None:
            self.out_path = wav
            self.running = True
            self.errors: list[str] = []
            self.exit_code = 0
            self.user_stopped = False
            self.stall_killed = False
            self.returncode = 0
            self._left = loops

        def tick(self) -> None:
            self._left -= 1
            if self._left <= 0:
                self.running = False

        def stop(self) -> None:
            self.running = False

    runner = NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())
    job_id = "j_heartbeat"
    runner._jobs[job_id] = {
        "id": job_id, "title": "心跳日志", "status": "recording",
        "logs": [], "created_at": time.time(), "auto_transcribe": False,
        "stop_reason": "", "stop_reason_text": "", "truncated": False,
    }
    rec = _FakeRec()

    # 终止条件按轮次算：每轮末尾必调一次 sleep，包在 sleep 上最准。
    # （第一版按 `_append_log` 计数，但"有声音"时不写日志，
    #   于是计数永远凑不满，循环一直跑到 max_record_hours 才停。）
    base_sleep = clock.sleep
    state = {"n": 0}

    def _sleep(s):
        base_sleep(s)
        state["n"] += 1
        if state["n"] >= loops:
            rec.running = False

    monkeypatch.setattr(nr.time, "sleep", _sleep)
    try:
        runner._watch_recorder(job_id, rec)
        return runner.get_job(job_id) or {}
    finally:
        runner.shutdown()


def test_watch_recorder_emits_heartbeat_when_sound_present(tmp_path: Path, monkeypatch):
    """**核心回归**：全程有声音时，5 分钟心跳必须输出。

    这是旧实现的真实失效场景：直播一直在讲话 → `verdict.checked` 恒真
    → `elif` 不可达 → 界面 20 分钟没有任何新日志，看着像卡死。
    """
    got = _run_watch_with_clock(tmp_path, monkeypatch, loops=400, step=1.0)
    logs = got.get("logs") or []
    heartbeats = [l for l in logs if "录制进行中" in l]
    assert heartbeats, f"心跳日志缺失，实际日志：{logs[-5:]}"
    # 400 秒里 300 秒处应出现一次
    assert any("已分析" in l for l in heartbeats), heartbeats


def test_watch_recorder_heartbeat_survives_stalled_file(tmp_path: Path, monkeypatch):
    """文件停止增长（ffmpeg 卡住）时更要打心跳 —— 这正是要报警的状态。

    旧实现把心跳放在 `if audio.size > 0` 里，文件不增长就永远静默，
    恰恰掩盖了最该发现的问题（§1.2 产物看起来正常）。
    """
    got = _run_watch_with_clock(tmp_path, monkeypatch, loops=400, step=1.0)
    logs = got.get("logs") or []
    assert [l for l in logs if "录制进行中" in l], f"卡住时没有心跳：{logs[-5:]}"


def test_watch_recorder_heartbeat_does_not_flood(tmp_path: Path, monkeypatch):
    """心跳每 300 秒一条，不能变成每秒刷屏。"""
    got = _run_watch_with_clock(tmp_path, monkeypatch, loops=700, step=1.0)
    heartbeats = [l for l in (got.get("logs") or []) if "录制进行中" in l]
    # 700 秒 → 最多 2 条（300s、600s）
    assert 1 <= len(heartbeats) <= 2, f"心跳条数异常：{len(heartbeats)}"


# ---------- 标题锁定与批量修整（King 2026-12-01 需求）----------
#
# 目标：`2026-12-01 老胡侃升学 - 热门民办盘点`
#
# ## 为什么必须有锁定
#
# 29 个真实任务的标题全是 King 手动输的。旧 `auto_title` 从未生效
# （`auto_named` 全为 None），所以没有覆盖问题；一旦启用新判据
# （缺日期就补），批量跑一次就会把人工标题全部冲掉。

def _mk_runner(tmp_path: Path):
    return NasJobRunner(data_dir=tmp_path, engine_factory=lambda t, l: _FakeEngine())


def _add_job(runner, jid: str, title: str, created_at: float | None = None):
    runner._jobs[jid] = {
        "id": jid, "title": title, "status": "completed",
        "logs": [], "created_at": created_at or time.time(),
        "auto_transcribe": False, "stop_reason": "", "stop_reason_text": "",
        "truncated": False, "md_path": "", "json_path": "",
    }
    return runner._jobs[jid]


def test_manual_rename_locks_title(tmp_path: Path):
    """人工改名后自动加锁，自动命名不再覆盖。"""
    runner = _mk_runner(tmp_path)
    try:
        _add_job(runner, "j1", "粤知升初")
        runner.rename_job("j1", "我自己的名字")
        got = runner.get_job("j1")
        assert got["title"] == "我自己的名字"
        assert got["title_locked"] is True
        # 原始录入名留底
        assert got["source_name"] == "粤知升初"
    finally:
        runner.shutdown()


def test_rename_with_respect_lock_is_noop(tmp_path: Path):
    """respect_lock=True 时，已锁定的标题不能被改。"""
    runner = _mk_runner(tmp_path)
    try:
        _add_job(runner, "j1", "原名")
        runner.rename_job("j1", "锁住的名字")
        runner.rename_job("j1", "AI 想改成这个", auto_named=True, respect_lock=True)
        assert runner.get_job("j1")["title"] == "锁住的名字"
    finally:
        runner.shutdown()


def test_auto_named_does_not_lock(tmp_path: Path):
    """自动命名不应把标题锁住 —— 否则下次想再自动改就改不动了。"""
    runner = _mk_runner(tmp_path)
    try:
        _add_job(runner, "j1", "粤知升初")
        runner.rename_job("j1", "2026-12-01 粤知升初 - 主题", auto_named=True)
        assert runner.get_job("j1").get("title_locked") in (None, False)
    finally:
        runner.shutdown()


def test_explicit_unlock(tmp_path: Path):
    runner = _mk_runner(tmp_path)
    try:
        _add_job(runner, "j1", "原名")
        runner.rename_job("j1", "锁住的名字")
        assert runner.get_job("j1")["title_locked"] is True
        runner.rename_job("j1", "锁住的名字", auto_named=False, lock=False)
        assert runner.get_job("j1")["title_locked"] is False
    finally:
        runner.shutdown()


def test_source_name_kept_on_repeated_rename(tmp_path: Path):
    """`source_name` 只记第一次，反复改名不能把它覆盖成中间值。"""
    runner = _mk_runner(tmp_path)
    try:
        _add_job(runner, "j1", "最初的录入名")
        runner.rename_job("j1", "第二次")
        runner.rename_job("j1", "第三次")
        assert runner.get_job("j1")["source_name"] == "最初的录入名"
    finally:
        runner.shutdown()


def test_retitle_dry_run_changes_nothing(tmp_path: Path):
    """**默认 dry_run**：批量改名是破坏性的，预览阶段不能动任何数据。"""
    runner = _mk_runner(tmp_path)
    try:
        _add_job(runner, "j1", "老胡侃升学 - 热门民办盘点",
                 created_at=time.mktime((2026, 12, 1, 8, 2, 19, 0, 0, -1)))
        rows = runner.retitle_jobs(["j1"], dry_run=True, use_llm=False)
        assert rows[0]["action"] == "would-rename"
        assert rows[0]["after"] == "2026-12-01 老胡侃升学 - 热门民办盘点"
        # 磁盘/内存里的标题没变
        assert runner.get_job("j1")["title"] == "老胡侃升学 - 热门民办盘点"
    finally:
        runner.shutdown()


def test_retitle_apply_writes_title(tmp_path: Path):
    runner = _mk_runner(tmp_path)
    try:
        _add_job(runner, "j1", "老胡侃升学 - 热门民办盘点",
                 created_at=time.mktime((2026, 12, 1, 8, 2, 19, 0, 0, -1)))
        rows = runner.retitle_jobs(["j1"], dry_run=False, use_llm=False)
        assert rows[0]["action"] == "renamed"
        assert runner.get_job("j1")["title"] == \
            "2026-12-01 老胡侃升学 - 热门民办盘点"
    finally:
        runner.shutdown()


def test_retitle_skips_locked(tmp_path: Path):
    """锁定的标题批量修整时必须跳过 —— 这是「保住人工改名」的最后一道闸。"""
    runner = _mk_runner(tmp_path)
    try:
        _add_job(runner, "j1", "老胡侃升学", created_at=time.time())
        runner.rename_job("j1", "我的名字")
        rows = runner.retitle_jobs(["j1"], dry_run=False, use_llm=False)
        assert rows[0]["action"] == "skip"
        assert "锁定" in rows[0]["reason"]
        assert runner.get_job("j1")["title"] == "我的名字"
    finally:
        runner.shutdown()


def test_retitle_skips_already_dated(tmp_path: Path):
    """已经带日期的不要再改，避免每次批量跑都重写一遍。"""
    runner = _mk_runner(tmp_path)
    try:
        _add_job(runner, "j1", "2026-12-01 老胡侃升学 - 热门民办盘点")
        rows = runner.retitle_jobs(["j1"], dry_run=False, use_llm=False)
        assert rows[0]["action"] == "skip"
        assert "已带日期" in rows[0]["reason"]
    finally:
        runner.shutdown()


def test_retitle_uses_created_at_not_now(tmp_path: Path):
    """日期取自任务创建时间，不是当前时间。

    事后补跑时「今天」跟「那场直播是哪天」完全是两回事。
    """
    runner = _mk_runner(tmp_path)
    try:
        _add_job(runner, "j1", "私家探校",
                 created_at=time.mktime((2026, 11, 27, 21, 32, 27, 0, 0, -1)))
        rows = runner.retitle_jobs(["j1"], dry_run=True, use_llm=False)
        assert rows[0]["after"].startswith("2026-11-27 ")
    finally:
        runner.shutdown()


def test_retitle_skips_placeholder_without_llm(tmp_path: Path):
    """占位名 + 没有 LLM → 保持原样。

    给 `orig_2079009824565503324_orig` 补个日期只会得到
    「2026-11-23 orig_2079..._orig」—— 看起来整理过，实际仍然不可读，
    比不动更糟。这类只能靠 LLM 从内容重命名。
    """
    runner = _mk_runner(tmp_path)
    try:
        _add_job(runner, "j1", "orig_2079009824565503324_orig",
                 created_at=time.mktime((2026, 11, 23, 14, 10, 13, 0, 0, -1)))
        rows = runner.retitle_jobs(["j1"], dry_run=True, use_llm=False)
        assert rows[0]["action"] == "skip"
        assert "占位名" in rows[0]["reason"]
        assert rows[0]["after"] == "orig_2079009824565503324_orig"
    finally:
        runner.shutdown()


def test_retitle_keeps_channel_from_legacy_title(tmp_path: Path):
    """历史标题「频道 - 主题」→ 频道要保留，不能整体塞进主题。"""
    runner = _mk_runner(tmp_path)
    try:
        _add_job(runner, "j1", "TIME北京时间新媒体 - 刘庆朝：如何抓住反弹机会？",
                 created_at=time.mktime((2026, 11, 30, 19, 8, 4, 0, 0, -1)))
        rows = runner.retitle_jobs(["j1"], dry_run=True, use_llm=False)
        assert rows[0]["after"] == \
            "2026-11-30 TIME北京时间新媒体 - 刘庆朝：如何抓住反弹机会？"
    finally:
        runner.shutdown()


# ---------- 标题锁定 / 批量修整接口 ----------

def test_title_lock_endpoint(tmp_path: Path):
    """`POST /api/jobs/{id}/title-lock` 能加锁与解锁。"""
    runner = _mk_runner(tmp_path)
    try:
        runner.update_settings({"enable_llm": True, "llm_endpoint": "http://fake"})
        _add_job(runner, "j1", "粤知升初")
        app = create_app(runner=runner)
        with TestClient(app) as client:
            r = client.post("/api/jobs/j1/title-lock", json={"locked": True, "title": ""})
            assert r.status_code == 200
            assert r.json()["title_locked"] is True
            assert r.json()["title"] == "粤知升初"

            r2 = client.post("/api/jobs/j1/title-lock", json={"locked": False, "title": ""})
            assert r2.status_code == 200
            assert r2.json()["title_locked"] is False
    finally:
        runner.shutdown()


def test_retitle_endpoint_defaults_to_dry_run(tmp_path: Path):
    """批量修整接口**默认 dry_run**：批量改名不可撤销，先看对照表。"""
    runner = _mk_runner(tmp_path)
    try:
        runner.update_settings({"enable_llm": True, "llm_endpoint": "http://fake"})
        _add_job(runner, "j1", "老胡侃升学 - 热门民办盘点",
                 created_at=time.mktime((2026, 12, 1, 8, 2, 19, 0, 0, -1)))
        app = create_app(runner=runner)
        with TestClient(app) as client:
            # 不传 dry_run → 默认预览，不改数据
            r = client.post("/api/jobs/retitle", json={"ids": ["j1"], "use_llm": False})
            assert r.status_code == 200
            body = r.json()
            assert body["dry_run"] is True
            assert body["changed"] == 1
            assert body["rows"][0]["action"] == "would-rename"
            # 内存里的标题没变
            assert runner.get_job("j1")["title"] == "老胡侃升学 - 热门民办盘点"
    finally:
        runner.shutdown()


def test_retitle_endpoint_apply(tmp_path: Path):
    """显式 `dry_run=false` 才真的落盘。"""
    runner = _mk_runner(tmp_path)
    try:
        runner.update_settings({"enable_llm": True, "llm_endpoint": "http://fake"})
        _add_job(runner, "j1", "老胡侃升学 - 热门民办盘点",
                 created_at=time.mktime((2026, 12, 1, 8, 2, 19, 0, 0, -1)))
        app = create_app(runner=runner)
        with TestClient(app) as client:
            r = client.post("/api/jobs/retitle",
                            json={"ids": ["j1"], "dry_run": False, "use_llm": False})
            assert r.status_code == 200
            assert r.json()["rows"][0]["action"] == "renamed"
            assert runner.get_job("j1")["title"] == \
                "2026-12-01 老胡侃升学 - 热门民办盘点"
    finally:
        runner.shutdown()


def test_auto_title_endpoint_uses_new_format(tmp_path: Path, monkeypatch):
    """手动 AI 重命名也走「日期 频道 - 主题」，与自动路径同构。"""
    from wxlive import postprocess

    runner = _mk_runner(tmp_path)
    try:
        runner.update_settings({"enable_llm": True, "llm_endpoint": "http://fake"})
        created = time.mktime((2026, 11, 30, 19, 8, 4, 0, 0, -1))
        job = _add_job(runner, "j1", "TIME北京时间新媒体", created_at=created)
        # 造一份带要点的产物，让 auto_title_job 有内容可用
        md = tmp_path / "t.md"
        md.write_text("# AI 整理要点\n\n## 一句话概括\n"
                      "刘庆朝讲如何抓住反弹机会，涉及仓位管理与止损纪律的具体做法。\n",
                      encoding="utf-8")
        job["md_path"] = str(md)
        monkeypatch.setattr(
            postprocess, "suggest_title_parts",
            lambda src, **kw: {"channel": "TIME北京时间新媒体",
                               "topic": "如何抓住反弹机会"})
        app = create_app(runner=runner)
        with TestClient(app) as client:
            r = client.post("/api/jobs/j1/auto-title")
            assert r.status_code == 200
            assert r.json()["title"] == \
                "2026-11-30 TIME北京时间新媒体 - 如何抓住反弹机会"
    finally:
        runner.shutdown()


# ---------- llm_status 必须反映纠错失败（2026-12-01 实测）----------
#
# 任务 `20261201_210433_aadcef` 重跑 postprocess 后：
#   digest.ok = True  →  原实现直接 return changed, "ok"
# 但 `fix.failed_batches = [1]`，40 句退回 ASR 原文。
# 结果 `llm_status="ok"`，审计结构层打 ✅ —— 只有翻 `meta.text.fix` 才知道丢了东西。
#
# 这是 §1.15「降级不报错」：**摘要的成功掩盖了纠错的失败**。

def _run_postprocess_with(tmp_path, monkeypatch, *, digest_ok, failed_batches):
    """跑真实 `_run_llm_postprocess`，控制 fix/digest 的返回。"""
    from wxlive import postprocess

    runner = _mk_runner(tmp_path)
    runner.update_settings({"enable_llm": True, "llm_endpoint": "http://fake"})

    segs = [{"start": i, "end": i + 1, "text": f"第{i}句"} for i in range(5)]
    sess = _FakeSession(segs)

    def _fix(lines, **kw):
        stats = kw.get("out_stats")
        if stats is not None:
            stats.update({"batches": 3, "retry_count": 1,
                          "failed_batches": list(failed_batches), "changed": 2})
        return lines

    def _digest(segments, **kw):
        stats = kw.get("out_stats")
        if stats is not None:
            stats.update({"ok": digest_ok, "truncated": False,
                          "failed_chunks": [] if digest_ok else ["x"]})
        return "## 一句话概括\n测试。"

    monkeypatch.setattr(postprocess, "fix_errors", _fix)
    monkeypatch.setattr(postprocess, "build_digest", _digest)
    try:
        _changed, status = runner._run_llm_postprocess("j_pp", sess, "标题")
        return status
    finally:
        runner.shutdown()


class _FakeSession:
    """`_run_llm_postprocess` 需要的最小 Session 形状。"""

    def __init__(self, segments):
        self.segments = segments
        self._digest_text = ""


def test_llm_status_partial_when_fix_batches_failed(tmp_path: Path, monkeypatch):
    """**核心回归**：摘要成功 + 纠错批次失败 → 不能报 ok。"""
    status = _run_postprocess_with(
        tmp_path, monkeypatch, digest_ok=True, failed_batches=[1])
    assert status.startswith("partial"), status
    assert "纠错" in status and "1/3" in status


def test_llm_status_ok_when_all_batches_succeed(tmp_path: Path, monkeypatch):
    """负向用例：全部成功时仍要报 ok，否则新判据变成"总是 partial"。"""
    status = _run_postprocess_with(
        tmp_path, monkeypatch, digest_ok=True, failed_batches=[])
    assert status == "ok"


def test_llm_status_partial_when_digest_failed(tmp_path: Path, monkeypatch):
    """摘要失败本来就是 partial，不能被这次改动破坏。"""
    status = _run_postprocess_with(
        tmp_path, monkeypatch, digest_ok=False, failed_batches=[])
    assert status.startswith("partial"), status


# ---------------- 智能分析（Insights）Web UI & API 集成 ----------------

def test_dashboard_html_contains_insights_and_model_chain_ui(tmp_path: Path):
    """首页 HTML 必须包含智能分析标签页、模型自动切换配置与拉取模型入口。"""
    runner = _mk_runner(tmp_path)
    try:
        app = create_app(runner=runner)
        with TestClient(app) as client:
            html = client.get("/").text
            for marker in (
                'data-tab="insights"',
                "view-insights",
                "set-insights-model",
                "set-insights-fallbacks",
                "set-insights-auto-switch",
                "set-insights-auto-run",
                "fetchGatewayModels",
                "gateway-models-list",
                "override-modal",
            ):
                assert marker in html, f"缺少 UI 标记: {marker}"
    finally:
        runner.shutdown()


def test_settings_insights_fields_roundtrip(tmp_path: Path):
    """PUT /api/settings 支持 list 与逗号分隔字符串两种备用模型格式并持久化。"""
    runner = _mk_runner(tmp_path)
    try:
        app = create_app(runner=runner)
        with TestClient(app) as client:
            # 1) 传 list
            r1 = client.put(
                "/api/settings",
                json={
                    "insights_model": "auto/gemini-4-hydrogen",
                    "insights_fallback_models": [
                        "google/gemini-4-hydrogen",
                        "workbuddy/deepseek-v4.1-flash",
                        "google/gemini-4-hydrogen",
                    ],
                    "insights_reasoning_effort": "high",
                    "insights_auto_switch": False,
                    "insights_auto_run": True,
                },
            )
            assert r1.status_code == 200, r1.text
            d1 = r1.json()
            assert d1["insights_model"] == "auto/gemini-4-hydrogen"
            assert d1["insights_fallback_models"] == [
                "google/gemini-4-hydrogen",
                "workbuddy/deepseek-v4.1-flash",
            ]
            assert d1["insights_reasoning_effort"] == "high"
            assert d1["insights_auto_switch"] is False
            assert d1["insights_auto_run"] is True

            # 2) 传逗号/分号分隔字符串
            r2 = client.put(
                "/api/settings",
                json={
                    "insights_fallback_models": "agy-cli/gemini-4-hydrogen, deepseek-chat；agy-cli/gemini-4-hydrogen",
                    "insights_auto_switch": True,
                },
            )
            assert r2.status_code == 200, r2.text
            d2 = r2.json()
            assert d2["insights_fallback_models"] == [
                "agy-cli/gemini-4-hydrogen",
                "deepseek-chat",
            ]
            assert d2["insights_auto_switch"] is True

            # GET /api/settings 返回最新持久化状态
            g = client.get("/api/settings")
            assert g.status_code == 200
            gd = g.json()
            assert gd["insights_model"] == "auto/gemini-4-hydrogen"
            assert gd["insights_fallback_models"] == [
                "agy-cli/gemini-4-hydrogen",
                "deepseek-chat",
            ]
            assert gd["insights_auto_run"] is True
    finally:
        runner.shutdown()


def test_settings_models_and_test_insights_llm_endpoints(tmp_path: Path, monkeypatch):
    """POST /api/settings/models 与 POST /api/settings/test-insights-llm 透传 runner 方法。"""
    runner = _mk_runner(tmp_path)
    try:
        monkeypatch.setattr(
            runner,
            "list_llm_models",
            lambda: {"ok": True, "models": ["m1", "m2"], "count": 2, "seconds": 0.12},
        )
        monkeypatch.setattr(
            runner,
            "test_insights_llm",
            lambda: {
                "ok": True,
                "healthy_model": "m1",
                "auto_switch": True,
                "results": [{"model": "m1", "role": "主模型", "ok": True, "seconds": 0.25}],
            },
        )
        app = create_app(runner=runner)
        with TestClient(app) as client:
            r_m = client.post("/api/settings/models")
            assert r_m.status_code == 200
            assert r_m.json()["models"] == ["m1", "m2"]

            r_t = client.post("/api/settings/test-insights-llm")
            assert r_t.status_code == 200
            assert r_t.json()["healthy_model"] == "m1"
    finally:
        runner.shutdown()


def test_llm_test_endpoints_use_drafts_without_persisting_settings(tmp_path, monkeypatch):
    """拉取模型/测试模型链只用必要草稿，不得整表保存或触发清理。"""
    runner = _mk_runner(tmp_path)
    try:
        runner.update_settings({
            "llm_endpoint": "https://saved.example/v1/chat/completions",
            "llm_api_key": "sk-saved-secret-0001",
            "llm_model": "saved-model",
            "insights_model": "saved-insights",
            "insights_fallback_models": ["saved-fb"],
            "retention_days": 30,
        })
        settings_path = runner.settings_path
        before = settings_path.read_bytes()

        update_calls = []
        real_update = runner.update_settings

        def guarded_update(patch):
            update_calls.append(patch)
            return real_update(patch)

        monkeypatch.setattr(runner, "update_settings", guarded_update)

        calls = {"test_llm": [], "models": [], "insights": []}

        def fake_test_llm(**kw):
            calls["test_llm"].append(kw)
            return {"ok": True, "seconds": 0.01,
                    "model": kw.get("model") or "saved-model", "reply": "OK"}

        def fake_models(**kw):
            calls["models"].append(kw)
            return {"ok": True, "models": ["draft-model"], "count": 1, "seconds": 0.01}

        def fake_insights(**kw):
            calls["insights"].append(kw)
            return {"ok": True, "healthy_model": "draft-insights", "auto_switch": True,
                    "fallback_count": 0,
                    "results": [{"model": "draft-insights", "role": "主模型",
                                 "ok": True, "seconds": 0.01}]}

        monkeypatch.setattr(runner, "test_llm", fake_test_llm)
        monkeypatch.setattr(runner, "list_llm_models", fake_models)
        monkeypatch.setattr(runner, "test_insights_llm", fake_insights)

        app = create_app(runner=runner)
        with TestClient(app) as client:
            # 旧的无 body 调用仍然兼容：读取已保存配置
            assert client.post("/api/settings/test-llm").status_code == 200
            assert calls["test_llm"][-1] == {}

            draft_endpoint = "https://draft.example/v1/chat/completions"
            assert client.post("/api/settings/test-llm", json={
                "endpoint": draft_endpoint,
                "model": "draft-model",
                "effort": "high",
            }).status_code == 200
            assert client.post("/api/settings/models", json={
                "endpoint": draft_endpoint,
            }).status_code == 200
            assert client.post("/api/settings/test-insights-llm", json={
                "endpoint": draft_endpoint,
                "model": "draft-insights",
                "fallback_models": "",
                "effort": "low",
                "auto_switch": True,
            }).status_code == 200

        assert calls["test_llm"][-1]["endpoint"] == draft_endpoint
        assert calls["test_llm"][-1]["model"] == "draft-model"
        assert calls["models"][-1]["endpoint"] == draft_endpoint
        assert calls["insights"][-1]["endpoint"] == draft_endpoint
        assert calls["insights"][-1]["model"] == "draft-insights"
        assert calls["insights"][-1]["fallback_models"] == ""
        assert calls["insights"][-1]["auto_switch"] is True

        # 没有任何 PUT/update_settings，settings.json 字节完全不变
        assert update_calls == []
        assert settings_path.read_bytes() == before
    finally:
        runner.shutdown()


def test_masked_key_and_auto_switch_without_fallback(tmp_path, monkeypatch):
    """掩码 Key 回落已保存值；自动切换开但无备用时只探测主模型，不硬加模型。"""
    runner = _mk_runner(tmp_path)
    try:
        runner.update_settings({
            "llm_endpoint": "https://saved.example/v1/chat/completions",
            "llm_api_key": "sk-saved-secret-0001",
            "llm_model": "saved-model",
            "insights_model": "primary-model",
            "insights_fallback_models": [],
            "insights_auto_switch": True,
        })
        calls = []

        def fake_call(**kw):
            calls.append(kw)
            return "OK"

        monkeypatch.setattr(postprocess, "_call", fake_call)

        # 掩码不是凭据：回落到已保存 Key
        r = runner.test_llm(api_key="sk-s****0001", model="draft-model")
        assert r["ok"] is True
        assert calls[-1]["api_key"] == "sk-saved-secret-0001"
        assert calls[-1]["model"] == "draft-model"

        # 自动切换开启但没有备用：候选链只有主模型
        calls.clear()
        r2 = runner.test_insights_llm(auto_switch=True, fallback_models=[])
        assert [c["model"] for c in calls] == ["primary-model"]
        assert r2["fallback_count"] == 0
        assert r2["auto_switch"] is True

        # 自动切换关闭时，即使配置了备用也不探测
        calls.clear()
        r3 = runner.test_insights_llm(auto_switch=False, fallback_models=["fb1"])
        assert [c["model"] for c in calls] == ["primary-model"]
        assert r3["fallback_count"] == 1
        assert r3["auto_switch"] is False
    finally:
        runner.shutdown()


def test_insights_ui_draft_buttons_and_partial_feedback(tmp_path: Path):
    """测试按钮不整表保存；无备用如实显示；partial/cancelled 刷新后仍可见。"""
    runner = _mk_runner(tmp_path)
    try:
        app = create_app(runner=runner)
        with TestClient(app) as client:
            html = client.get("/").text

        # 三个测试按钮不再调用整表保存（saveSettings 会顺带刷新/触发清理链路）
        assert "await saveSettings(true)" not in html
        assert "function llmDraft()" in html
        assert "function insightsLlmDraft()" in html
        # 测试请求只提交必要草稿
        assert "'/api/settings/test-llm'" in html
        assert "'/api/settings/models'" in html
        assert "'/api/settings/test-insights-llm'" in html
        # 自动切换开但无备用必须明确显示，而不是只显示“开启”
        assert "自动切换：开启（无备用）" in html
        # partial / cancelled 刷新后仍渲染警告，不能伪装成“已完成”
        assert "'partial'" in html
        assert "'cancelled'" in html
        assert "部分完成" in html
        assert "已停止（部分结果已保存）" in html
        assert "未配置备用模型" in html
    finally:
        runner.shutdown()


def test_insights_api_routes_contract(tmp_path: Path, monkeypatch):
    """覆盖 /api/insights/* 全部路由、状态码映射与人工裁决 CRUD。"""
    import io as _io
    import zipfile

    runner = _mk_runner(tmp_path)
    try:
        app = create_app(runner=runner)
        svc = app.state.insights_service
        assert svc is not None

        with TestClient(app) as client:
            # 1) overview & documents & verify（真实 service 空库态）
            ov = client.get("/api/insights/overview")
            assert ov.status_code == 200, ov.text
            ov_j = ov.json()
            assert "summary" in ov_j and "config" in ov_j and "run" in ov_j

            docs = client.get("/api/insights/documents")
            assert docs.status_code == 200, docs.text
            docs_j = docs.json()
            assert "quick" in docs_j and "topics" in docs_j and "schools" in docs_j

            ver = client.post("/api/insights/verify")
            assert ver.status_code == 200, ver.text
            assert "ok" in ver.json()

            # 2) documents 异常映射（400 非法路径/分类 & 404 缺失）
            assert client.get("/api/insights/documents/badcat/foo").status_code == 400
            assert client.get("/api/insights/documents/schools/..%2Fsecret").status_code in (400, 404)
            assert client.get("/api/insights/documents/schools/foo..bar").status_code == 400
            assert client.get("/api/insights/documents/schools/foo%5Cbar").status_code == 400
            assert client.get("/api/insights/documents/schools/不存在的学校").status_code == 404

            # 正常读取文档
            monkeypatch.setattr(
                svc,
                "read_document",
                lambda cat, name: {
                    "category": cat,
                    "name": name,
                    "filename": f"{name}.md",
                    "content": "# 测试学校\n\n内容。",
                    "size_bytes": 24,
                },
            )
            doc_ok = client.get("/api/insights/documents/schools/华附")
            assert doc_ok.status_code == 200
            assert "测试学校" in doc_ok.json()["content"]

            # 3) overrides CRUD
            r_ov_bad = client.post(
                "/api/insights/overrides",
                json={"id": "HS-001", "status": "invalid_status"},
            )
            assert r_ov_bad.status_code == 400

            r_ov_set = client.post(
                "/api/insights/overrides",
                json={"id": "HS-001", "status": "confirmed", "note": "官网已确认"},
            )
            assert r_ov_set.status_code == 200, r_ov_set.text

            r_ov_list = client.get("/api/insights/overrides")
            assert r_ov_list.status_code == 200
            assert r_ov_list.json()["count"] >= 1

            r_ov_del = client.delete("/api/insights/overrides/HS-001")
            assert r_ov_del.status_code == 200

            # 4) build & stop 错误码（409 冲突、400 参数非法）
            def _fake_build(*, mode="incremental", limit=0, sessions=None, force=False):
                if mode == "busy":
                    raise RuntimeError("已有分析任务正在运行")
                if mode == "bad":
                    raise ValueError("不支持的构建模式")
                return {"status": "running", "mode": mode}

            monkeypatch.setattr(svc, "start_build", _fake_build)
            monkeypatch.setattr(svc, "stop_build", lambda: {"status": "stopping"})

            assert client.post("/api/insights/build", json={"mode": "incremental"}).status_code == 200
            assert client.post("/api/insights/build", json={"mode": "busy"}).status_code == 409
            assert client.post("/api/insights/build", json={"mode": "bad"}).status_code == 400
            assert client.post("/api/insights/stop").status_code == 200

            # 5) export（404 空库 / 413 超限 / 200 ZIP）
            assert client.get("/api/insights/export").status_code == 404

            buf = _io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr("INDEX.md", "# 索引\n")
            monkeypatch.setattr(svc, "export_zip", lambda: (buf.getvalue(), "insights.zip"))
            r_zip = client.get("/api/insights/export")
            assert r_zip.status_code == 200
            assert r_zip.headers["content-type"] == "application/zip"
            assert "insights.zip" in r_zip.headers["content-disposition"]

            def _too_big():
                raise ValueError("超出导出上限")

            monkeypatch.setattr(svc, "export_zip", _too_big)
            assert client.get("/api/insights/export").status_code == 413
    finally:
        runner.shutdown()


def test_insights_and_settings_protected_by_token(tmp_path: Path, monkeypatch):
    """开启 WXLIVE_TOKEN 后，/api/insights/* 与 /api/settings/* 写操作必须携带令牌。"""
    runner = _mk_runner(tmp_path)
    try:
        monkeypatch.setattr(runner, "list_llm_models", lambda: {"ok": True, "models": []})
        monkeypatch.setattr(runner, "test_insights_llm", lambda: {"ok": True, "results": []})
        app = create_app(runner=runner, require_token="top-secret", require_read_auth=True)
        svc = app.state.insights_service
        monkeypatch.setattr(svc, "start_build", lambda **kw: {"status": "running"})

        with TestClient(app) as client:
            # 无令牌均应 401
            for method, path, kwargs in (
                ("POST", "/api/settings/models", {}),
                ("POST", "/api/settings/test-insights-llm", {}),
                ("POST", "/api/insights/build", {"json": {"mode": "incremental"}}),
                ("POST", "/api/insights/stop", {}),
                ("POST", "/api/insights/verify", {}),
                ("POST", "/api/insights/overrides", {"json": {"id": "HS-1", "status": "confirmed"}}),
                ("DELETE", "/api/insights/overrides/HS-1", {}),
                ("GET", "/api/insights/overview", {}),
                ("GET", "/api/insights/documents", {}),
                ("GET", "/api/insights/export", {}),
            ):
                r = getattr(client, method.lower())(path, **kwargs)
                assert r.status_code == 401, f"{method} {path} 未鉴权应 401，实际 {r.status_code}"

            # 携带令牌后放行（不再 401）
            hdr = {"X-WXLIVE-Token": "top-secret"}
            assert client.post("/api/settings/models", headers=hdr).status_code == 200
            assert client.post("/api/settings/test-insights-llm", headers=hdr).status_code == 200
            assert client.post("/api/insights/build", json={"mode": "incremental"}, headers=hdr).status_code == 200
            assert client.post("/api/insights/overrides", json={"id": "HS-1", "status": "confirmed"}, headers=hdr).status_code == 200
            assert client.delete("/api/insights/overrides/HS-1", headers=hdr).status_code == 200
            assert client.get("/api/insights/overview", headers=hdr).status_code == 200
    finally:
        runner.shutdown()


def test_insights_ui_delete_override_uses_identity_and_handles_responses(tmp_path: Path):
    """撤销人工裁决时优先传稳定 identity，并正确处理 ambiguous / deleted===false。"""
    runner = _mk_runner(tmp_path)
    try:
        app = create_app(runner=runner)
        with TestClient(app) as client:
            html = client.get("/").text

        assert "it.identity || it.key" in html
        assert "async function deleteOverride(key, label = '')" in html
        assert "r && r.ambiguous" in html
        assert "r && r.deleted === false" in html
    finally:
        runner.shutdown()


def test_insights_assertion_detail_route_and_ui_ux(tmp_path: Path, monkeypatch):
    """GET /api/insights/assertions/{id} 返回详情或 404；首页包含引用胶囊、证据弹窗与长尾校过滤。"""
    runner = _mk_runner(tmp_path)
    try:
        app = create_app(runner=runner)
        svc = app.state.insights_service

        sample = {
            "id": "HF-107",
            "kind": "school",
            "entity": "华附",
            "attr": "定位",
            "claim": "华附今年继续面向全省招生。",
            "confidence": "high",
            "numbers": [],
            "period": None,
            "target_year": 2026,
            "anchor": {
                "session": "20261217_190000_华附专场_stream",
                "date": "2026-12-17",
                "channel": "小林升学",
                "quote": "华附今年还是面向全省招生。",
                "transcript_ts": "1:22:15-1:22:21",
            },
            "override": None,
        }

        monkeypatch.setattr(
            svc,
            "get_assertion",
            lambda aid: sample if aid == "HF-107" else None,
            raising=False,
        )

        with TestClient(app) as client:
            r_ok = client.get("/api/insights/assertions/HF-107")
            assert r_ok.status_code == 200, r_ok.text
            j_ok = r_ok.json()
            assert j_ok["id"] == "HF-107"
            assert j_ok["entity"] == "华附"
            assert j_ok["anchor"]["transcript_ts"] == "1:22:15-1:22:21"

            r_404 = client.get("/api/insights/assertions/HF-999")
            assert r_404.status_code == 404
            assert "HF-999" in r_404.json()["detail"]

            html = client.get("/").text
            assert "cite-pill" in html
            assert "cite-modal" in html
            assert "ins-hide-tail" in html
            assert "openCitationModal" in html
            assert "linkifyCitations" in html
            assert "ins-school-filter-bar" in html
    finally:
        runner.shutdown()

