"""`scripts/export_review_pack.py` 单元测试。"""

from __future__ import annotations

import io
import json
import sys
import zipfile
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import export_review_pack as E  # noqa: E402


def _make_row(
    rid: str,
    entity: str,
    claim: str,
    *,
    kind: str = "school",
    attr: str = "定位",
    session: str = "20261210_200000_小林小道_stream",
    date_str: str = "2026-12-10",
    channel: str = "小林小道",
    confidence: str = "mid",
    period: str = "",
    target_year: str = "",
) -> dict:
    row: dict = {
        "id": rid,
        "kind": kind,
        "entity": entity,
        "attr": attr,
        "claim": claim,
        "confidence": confidence,
        "anchor": {
            "session": session,
            "date": date_str,
            "channel": channel,
        },
    }
    if period:
        row["period"] = period
    if target_year:
        row["target_year"] = target_year
    return row


def test_is_meta_chatter_filters_only_empty_chatter():
    assert E.is_meta_chatter("本场直播主要围绕小升初择校展开讨论")
    assert E.is_meta_chatter("本场回应了家长关心的民办学校摇号问题")
    assert E.is_meta_chatter("本场涉及华附、省实等多所重点校")
    assert E.is_meta_chatter("本场直播提及了2026年小升初相关话题")
    assert E.is_meta_chatter("本场讨论了英语与简历规划")

    # 含具体数字或事实结论的不得误杀
    assert not E.is_meta_chatter("本场提及华附民办方向学费每年约3.8万元")
    assert not E.is_meta_chatter("本场直播回应广附今年扩招至500人，710分以上可投简历")
    assert not E.is_meta_chatter("本场提及华附今年取消住宿名额")
    assert not E.is_meta_chatter("华附奥校面向全市招生，今年拟招约200人")


def test_dedupe_claims_same_entity_session_and_cross_session():
    rows = [
        _make_row("HF-001", "华附", "华附今年学费预计每学期三点八万左右", confidence="low"),
        _make_row("HF-002", "华附", "华附今年学费预计每学期三点八万", confidence="high"),
        _make_row("HF-003", "华附", "华附学校整体加工能力非常强，出口稳居第一梯队", confidence="mid"),
        # 不同场次，相同断言不应合并
        _make_row(
            "HF-004",
            "华附",
            "华附今年学费预计每学期三点八万",
            session="20261215_200000_粤知升初_stream",
            date_str="2026-12-15",
            channel="粤知升初",
            confidence="high",
        ),
        # 不同学校，相同表述不应合并
        _make_row("SS-001", "省实", "华附今年学费预计每学期三点八万", confidence="high"),
    ]
    kept, merged = E.dedupe_claims(rows, threshold=0.65)
    assert merged == 1
    kept_ids = {r["id"] for r in kept}
    # HF-002 (high) 胜出 HF-001 (low)
    assert "HF-002" in kept_ids
    assert "HF-001" not in kept_ids
    assert {"HF-003", "HF-004", "SS-001"}.issubset(kept_ids)


def test_extract_digest_only_strips_raw_transcripts():
    # 新布局：AI 要点在前，逐字稿在后
    new_layout = (
        "# AI 整理要点\n\n"
        "## 一句话概括\n本场聚焦华附与白省招生动态。\n\n"
        "---\n\n"
        "# 微信直播逐字稿\n\n"
        "[00:01] 大家好我是主播，这里是很长的原始口语逐字稿SECRET_RAW_1。\n"
    )
    dig1 = E.extract_digest_only(new_layout)
    assert "本场聚焦华附与白省招生动态" in dig1
    assert "SECRET_RAW_1" not in dig1
    assert "微信直播逐字稿" not in dig1

    # 旧布局：逐字稿在前，AI 要点在后
    old_layout = (
        "# 微信直播逐字稿\n\n"
        "00:01-00:40 原始逐字稿内容 SECRET_RAW_2\n\n"
        "---\n\n"
        "# AI 整理要点\n\n"
        "## 一句话概括\n旧布局提炼要点。\n"
    )
    dig2 = E.extract_digest_only(old_layout)
    assert "旧布局提炼要点" in dig2
    assert "SECRET_RAW_2" not in dig2

    # 简版标题布局：## 逐字稿 / ## 原文
    alt_layout = (
        "## 一句话概括\n白省宿位充足。\n\n"
        "## 逐字稿\n这里是逐字稿 SECRET_RAW_3\n"
    )
    dig3 = E.extract_digest_only(alt_layout)
    assert "白省宿位充足" in dig3
    assert "SECRET_RAW_3" not in dig3

    alt_layout2 = "## 主要话题\n寒假营安排。\n\n## 原文\n这里是原文 SECRET_RAW_4\n"
    dig4 = E.extract_digest_only(alt_layout2)
    assert "寒假营安排" in dig4
    assert "SECRET_RAW_4" not in dig4

    # 纯逐字稿无要点：必须返回空串
    raw_only = "[00:01] 第一句\n[00:10] 第二句\n[00:20] 第三句\n[00:30] 第四句\n"
    assert E.extract_digest_only(raw_only) == ""


def test_is_actionable_calendar_filter():
    # 有 period 或 target_year 或显式时间词 -> 保留
    assert E.is_actionable_calendar(
        _make_row("A-1", "华附", "开放简历投递", attr="招生动作", period="12月中旬")
    )
    assert E.is_actionable_calendar(
        _make_row("A-2", "白省", "开始线上登记", attr="时间节点", target_year="2026")
    )
    assert E.is_actionable_calendar(
        _make_row("A-3", "云城培英", "预计寒假组织研学活动", attr="招生动作")
    )
    assert E.is_actionable_calendar(
        _make_row("A-4", "华实", "下周六上午举办校园开放日", attr="时间节点")
    )

    # 无时间/窗口/届别线索 -> 过滤
    assert not E.is_actionable_calendar(
        _make_row("A-5", "某校", "该校每年都会通过多渠道进行招生", attr="招生动作")
    )
    # 纯元话术 -> 过滤
    assert not E.is_actionable_calendar(
        _make_row("A-6", "密考与点招", "本场直播提及了2026年招生时间节点", attr="时间节点")
    )
    # 非日历 attr -> 过滤
    assert not E.is_actionable_calendar(
        _make_row("A-7", "华附", "2026年学费约4万元", attr="费用", target_year="2026")
    )


def test_local_nas_data_dir_export_end_to_end(tmp_path: Path):
    ref_today = date(2026, 12, 18)
    data_dir = tmp_path / "data"
    insights_dir = data_dir / "insights"
    briefs_dir = insights_dir / "briefs"
    transcripts_dir = data_dir / "transcripts"
    briefs_dir.mkdir(parents=True)
    transcripts_dir.mkdir(parents=True)

    # 7 份简报：6 份在 30 天内，1 份超期；应只选近 30 天最新的 5 份
    for idx, delta in enumerate([1, 3, 6, 10, 15, 22, 45]):
        d = (ref_today - timedelta(days=delta)).isoformat()
        (briefs_dir / f"{d}.md").write_text(f"# 简报 {d}\n\n关键情报 #{idx} [HF-001]", encoding="utf-8")

    # 2 场近期转录 + 1 场超期转录
    d_new = (ref_today - timedelta(days=2)).strftime("%Y%m%d")
    d_mid = (ref_today - timedelta(days=10)).strftime("%Y%m%d")
    d_old = (ref_today - timedelta(days=45)).strftime("%Y%m%d")

    s_new = f"{d_new}_200000_小林小道_stream"
    (transcripts_dir / s_new).mkdir()
    (transcripts_dir / s_new / f"{ref_today - timedelta(days=2)} 小林小道 - 冬令营观察.md").write_text(
        "# AI 整理要点\n\n## 一句话概括\n最新场次纯要点。\n\n---\n\n# 微信直播逐字稿\n\nLEAK_NEW_RAW\n",
        encoding="utf-8",
    )

    s_mid = f"{d_mid}_190000_粤知升初_stream"
    (transcripts_dir / s_mid).mkdir()
    (transcripts_dir / s_mid / f"{ref_today - timedelta(days=10)} 粤知升初 - 摇号解析.md").write_text(
        "## 一句话概括\n次新场次要点。\n\n## 逐字稿\nLEAK_MID_RAW\n",
        encoding="utf-8",
    )

    s_old = f"{d_old}_190000_老场次_stream"
    (transcripts_dir / s_old).mkdir()
    (transcripts_dir / s_old / f"{ref_today - timedelta(days=45)} 老场次.md").write_text(
        "# AI 整理要点\n\n## 一句话概括\n超期场次不应出现。\n",
        encoding="utf-8",
    )

    # 构造断言（含优先校、高频校、长尾校、元话术、近似重复、7 大专题、90 条日历以验 80 条上限）
    rows: list[dict] = [
        # 优先校：华附（2 条 < min_rows=3，但因 --schools 必须置顶收录）
        _make_row("HF-001", "华附", "华附奥校面向全市拔尖生", attr="定位", date_str="2026-12-10", session="20261210_200000_小林_stream", channel="小林"),
        _make_row("HF-002", "华附", "华附据传本周五开放密考简历投递", attr="招生动作", confidence="low", date_str="2026-12-16", session="20261216_200000_粤知_stream", channel="粤知"),
        # 优先校：云城培英（1 条，且有 1 条近似重复应被去重 + 1 条元话术应被过滤）
        _make_row("YCPY-001", "云城培英", "云城培英提供全寄宿管理，收费约3.6万/学期", attr="费用", date_str="2026-12-12", session="20261212_190000_小林_stream", channel="小林"),
        _make_row("YCPY-002", "云城培英", "云城培英提供全寄宿管理，收费约3.6万", attr="费用", confidence="low", date_str="2026-12-12", session="20261212_190000_小林_stream", channel="小林"),
        _make_row("YCPY-003", "云城培英", "本场直播主要围绕云城培英展开讨论", attr="定位", date_str="2026-12-12", session="20261212_190000_小林_stream", channel="小林"),
        # 高频校：省实（3 条 >= min_rows=3，应自动收录）
        _make_row("SS-001", "省实", "省实越秀本部走读为主", attr="住宿", date_str="2026-12-09", session="20261209_200000_小林_stream", channel="小林"),
        _make_row("SS-002", "省实", "省实南山班数学竞赛生占比高", attr="班型", date_str="2026-12-11", session="20261211_200000_小林_stream", channel="小林"),
        _make_row("SS-003", "省实", "省实中考高保率稳定在越秀前列", attr="成绩", date_str="2026-12-14", session="20261214_200000_粤知_stream", channel="粤知"),
        # 高频校：广附（4 条 >= min_rows=3，但若 --top-schools 1 且省实只有 3 条，广附排在省实前，省实被截断）
        _make_row("GF-001", "广附", "广附大学城住宿条件较好", attr="住宿", date_str="2026-12-05", session="20261205_200000_A_stream", channel="A"),
        _make_row("GF-002", "广附", "广附国防班体测要求严格", attr="班型", date_str="2026-12-06", session="20261206_200000_A_stream", channel="A"),
        _make_row("GF-003", "广附", "广附数学重拔尖竞赛", attr="门槛", date_str="2026-12-07", session="20261207_200000_B_stream", channel="B"),
        _make_row("GF-004", "广附", "广附一模平均分表现亮眼", attr="成绩", date_str="2026-12-08", session="20261208_200000_B_stream", channel="B"),
        # 长尾校：仅 2 条 < min_rows=3 且不在 --schools，应被过滤
        _make_row("TAIL-001", "长尾某校", "长尾某校只有走读", attr="住宿"),
        _make_row("TAIL-002", "长尾某校", "长尾某校学费2万", attr="费用"),
        # 专题断言
        _make_row("TMK-001", "密考与点招", "今年12月密考节奏比往年提前一周", kind="topic", attr="趋势判断", date_str="2026-12-15", session="20261215_200000_粤知_stream", channel="粤知"),
        _make_row("TZX-001", "择校策略与家庭决策", "广州小升初择校需提前匹配目标", kind="topic", attr="实操策略", date_str="2026-12-15", session="20261215_200000_粤知_stream", channel="粤知"),
        _make_row("TYH-001", "摇号与对口政策", "白云区民办摇号中签率约35%", kind="topic", attr="数据指标", date_str="2026-12-11", session="20261211_200000_小林_stream", channel="小林"),
    ]

    # 追加 85 条含时间线索的日历断言，验证 80 条上限
    for i in range(85):
        day = 1 + (i % 28)
        rows.append(
            _make_row(
                f"CAL-{i:03d}",
                "省实" if i % 2 == 0 else "广附",
                f"2026年1月{day}日第{i}批开放日预约窗口开启",
                attr="招生动作",
                date_str=f"2026-12-{(i % 15) + 1:02d}",
                session=f"202612{(i % 15) + 1:02d}_200000_测试{i}_stream",
                channel="测试",
                period="2026年1月",
            )
        )

    (insights_dir / "all_assertions.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8",
    )

    out_dir = tmp_path / "pack"
    stats = E.export_review_pack(
        data_dir=data_dir,
        days=30,
        top_schools=1,
        priority_schools=["华附", "白省", "云城培英", "华实"],
        min_rows=3,
        out_dir=out_dir,
        max_digest_chars=120_000,
        ref_date=ref_today,
    )

    assert len(stats) == 5
    for fname in (
        "01_overview_and_briefs.md",
        "02_schools_pack.md",
        "03_topics_pack.md",
        "04_recent_digests.md",
        "PROMPT_FOR_LLM.md",
    ):
        assert (out_dir / fname).is_file()

    ov = (out_dir / "01_overview_and_briefs.md").read_text(encoding="utf-8")
    assert "剔除纯元话术 1 条" in ov
    assert "合并近重复 1 条" in ov
    # 最新一期简报保留 [HF-001]，历史简报剥离 [ID] 并附提示
    assert "关键情报 #0 [HF-001]" in ov
    assert "历史简报：为防止重建重排导致旧编号漂移" in ov
    assert "关键情报 #0" in ov
    assert "关键情报 #4" in ov
    assert "关键情报 #4 [HF-001]" not in ov
    assert "关键情报 #5" not in ov
    assert "关键情报 #6" not in ov
    # 日历最多 80 条
    assert "最新 80 条" in ov
    assert ov.count("[CAL-") + ov.count("[HF-002]") == 80

    sc = (out_dir / "02_schools_pack.md").read_text(encoding="utf-8")
    # 优先校全部出现且置顶（即便华附只有 2 条，白省/华实 0 条，云城培英 1 条）
    p_hf = sc.index("## 华附（2 场 / 2 条）")
    p_bs = sc.index("## 白省（0 场 / 0 条）")
    p_yc = sc.index("## 云城培英（1 场 / 1 条）")
    p_hs = sc.index("## 华实（0 场 / 0 条）")
    assert p_hf < p_bs < p_yc < p_hs
    # 广附 + 省实共 2 所，top_schools=1 只自动收录断言数最多的广附
    assert "## 广附（" in sc
    assert "## 省实（" not in sc
    assert "## 长尾某校" not in sc
    # 紧凑格式 & 低置信度 ⚠ & 元话术/重复已清洗
    assert "- [HF-002] (2026-12-16｜粤知｜招生动作) 华附据传本周五开放密考简历投递 ⚠" in sc
    assert sc.index("[HF-002]") < sc.index("[HF-001]")  # 日期倒序
    assert "本场直播主要围绕云城培英展开讨论" not in sc
    assert "[YCPY-002]" not in sc  # 与 YCPY-001 重复且长度更短/置信度更低被合并

    tp = (out_dir / "03_topics_pack.md").read_text(encoding="utf-8")
    for topic in E.DEFAULT_TOPIC_ORDER:
        assert f"## {topic}（" in tp
    assert "- [TMK-001] (2026-12-15｜粤知｜趋势判断) 今年12月密考节奏比往年提前一周" in tp

    dg = (out_dir / "04_recent_digests.md").read_text(encoding="utf-8")
    assert "最新场次纯要点" in dg
    assert "次新场次要点" in dg
    assert "超期场次不应出现" not in dg
    assert "LEAK_NEW_RAW" not in dg
    assert "LEAK_MID_RAW" not in dg
    assert dg.index("2026-12-16") < dg.index("2026-12-08")

    pr = (out_dir / "PROMPT_FOR_LLM.md").read_text(encoding="utf-8")
    for kw in (
        "【家庭与孩子画像（粘贴前请填）】",
        "学籍/户籍区",
        "年级",
        "校内成绩",
        "数学/英语竞赛证书",
        "住宿接受度",
        "民办预算",
        "意向目标校",
        "跨主播语义冲突终审",
        "主播立场与商业带货滤镜",
        "目标校横向对比矩阵",
        "冲 / 稳 / 保",
        "未来 30 天高优先级行动清单",
        "严禁脱离给定材料编造数据",
        "[ID]",
    ):
        assert kw in pr


def test_unpacked_dir_and_max_digest_chars_cap(tmp_path: Path):
    ref_today = date(2026, 12, 18)
    unpacked = tmp_path / "unpacked_insights"
    (unpacked / "transcripts").mkdir(parents=True)

    rows = [
        _make_row("HS-001", "华实", "华实今年小升初稳居天河民办第一梯队", attr="定位"),
    ]
    (unpacked / "all_assertions.jsonl").write_text(
        json.dumps(rows[0], ensure_ascii=False) + "\n", encoding="utf-8"
    )

    # 3 份单场要点，每份 ~260 字，限制 max_digest_chars=350，应只保留最新 1 场
    for delta, tag in [(1, "NEWEST"), (2, "MIDDLE"), (3, "OLDEST")]:
        d_s = (ref_today - timedelta(days=delta)).strftime("%Y%m%d")
        d_dash = (ref_today - timedelta(days=delta)).isoformat()
        (unpacked / "transcripts" / f"{d_s}_200000_频道_{tag}.md").write_text(
            f"## 一句话概括\n{tag}:" + ("测试内容" * 60) + "\n\n## 原文\nRAW_" + tag,
            encoding="utf-8",
        )
        assert d_dash  # sanity

    out_dir = tmp_path / "out_unpacked"
    E.export_review_pack(
        data_dir=unpacked,
        days=30,
        priority_schools=["华实"],
        out_dir=out_dir,
        max_digest_chars=350,
        ref_date=ref_today,
    )

    dg = (out_dir / "04_recent_digests.md").read_text(encoding="utf-8")
    assert "NEWEST:" in dg
    assert "MIDDLE:" not in dg
    assert "OLDEST:" not in dg
    assert "RAW_NEWEST" not in dg


def test_nas_mode_mocked_http_and_cli_summary(tmp_path: Path, monkeypatch, capsys):
    today_str = date.today().strftime("%Y%m%d")
    today_iso = date.today().isoformat()

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        row = _make_row(
            "HF-001",
            "华附",
            "华附奥校招生计划稳定",
            date_str=today_iso,
            session=f"{today_str}_200000_小林_stream",
            channel="小林",
        )
        zf.writestr("all_assertions.jsonl", json.dumps(row, ensure_ascii=False) + "\n")
        zf.writestr(f"briefs/{today_iso}.md", "# 今日简报\n\n重点关注华附 [HF-001]\n")

    zip_payload = buf.getvalue()
    seen_tokens: list[str] = []

    def fake_get_bytes(url: str, *, token: str = "", timeout: int = 60) -> bytes:
        seen_tokens.append(token)
        assert url.endswith("/api/insights/export")
        return zip_payload

    def fake_get_json(url: str, *, token: str = "", timeout: int = 30):
        seen_tokens.append(token)
        if url.endswith("/api/jobs"):
            return {
                "jobs": [
                    {"id": f"{today_str}_200000_小林", "status": "completed", "title": f"{today_iso} 小林专场"},
                    {"id": "20200101_100000_太旧", "status": "completed", "title": "太旧场次"},
                    {"id": f"{today_str}_210000_未完成", "status": "recording", "title": "录制中"},
                ]
            }
        if f"/api/jobs/{today_str}_200000_小林/transcript" in url:
            return {
                "md_text": "# AI 整理要点\n\n## 一句话概括\nNAS 直拉纯要点。\n\n# 微信直播逐字稿\n\nSHOULD_STRIP_RAW\n"
            }
        raise AssertionError(f"unexpected url: {url}")

    monkeypatch.setattr(E, "_http_get_bytes", fake_get_bytes)
    monkeypatch.setattr(E, "_http_get_json", fake_get_json)

    out_dir = tmp_path / "nas_out"
    rc = E.main([
        "--base-url", "http://127.0.0.1:8910",
        "--token", "secret-tok",
        "--schools", "华附",
        "--out", str(out_dir),
    ])
    assert rc == 0
    assert seen_tokens and all(t == "secret-tok" for t in seen_tokens)

    dg = (out_dir / "04_recent_digests.md").read_text(encoding="utf-8")
    assert "NAS 直拉纯要点" in dg
    assert "SHOULD_STRIP_RAW" not in dg
    assert "太旧场次" not in dg

    stdout = capsys.readouterr().out
    assert "01_overview_and_briefs.md" in stdout
    assert "PROMPT_FOR_LLM.md" in stdout
    assert "预估Tokens" in stdout
    assert "Gemini (1M):" in stdout
    assert "DeepSeek (64K-128K):" in stdout


def test_dedupe_claims_number_and_evidence_conflict_guards():
    rows = [
        # 相同学校、同场次、高字面重合，但数字不同（162 vs 185）-> 绝不合并
        {
            **_make_row("ZDF-1", "中大附", "中大附今年按约162分准备可进校，需提前刷题"),
            "numbers": ["162"],
            "evidence_level": "主播自述",
        },
        {
            **_make_row("ZDF-2", "中大附", "中大附今年按约185分准备可冲奖，需提前刷题"),
            "numbers": ["185"],
            "evidence_level": "主播自述",
        },
        # 数字相同，但证据层级不同（官方口径 vs 家长转述）-> 绝不合并
        {
            **_make_row("ZDF-3", "中大附", "中大附今年数学英语满分200分"),
            "numbers": ["200"],
            "evidence_level": "官方口径",
        },
        {
            **_make_row("ZDF-4", "中大附", "中大附今年数学英语满分200分"),
            "numbers": ["200"],
            "evidence_level": "家长转述",
        },
        # 证据层级与数字均一致且高度重复 -> 合并低置信度
        {
            **_make_row("ZDF-5", "中大附", "中大附今年招生计划约300人左右", confidence="low"),
            "numbers": ["300"],
            "evidence_level": "官方口径",
        },
        {
            **_make_row("ZDF-6", "中大附", "中大附今年招生计划约300人左右参考", confidence="high"),
            "numbers": ["300"],
            "evidence_level": "官方口径",
        },
    ]
    kept, merged = E.dedupe_claims(rows, threshold=0.85, min_bigrams=6)
    kept_ids = {r["id"] for r in kept}
    assert merged == 1
    assert {"ZDF-1", "ZDF-2", "ZDF-3", "ZDF-4", "ZDF-6"} == kept_ids

    # 中文数字冲突（六七万 vs 七八万）与单位冲突（710分 vs 710人）均不得合并
    cn_unit_rows = [
        _make_row("CN-1", "中大附", "中大附今年学费预计六七万左右需一次缴清"),
        _make_row("CN-2", "中大附", "中大附今年学费预计七八万左右需一次缴清"),
        _make_row("UN-1", "中大附", "中大附今年录取分数线大约710分左右"),
        _make_row("UN-2", "中大附", "中大附今年计划招生人数大约710人左右"),
    ]
    kept_cn, merged_cn = E.dedupe_claims(cn_unit_rows, threshold=0.80, min_bigrams=5)
    assert merged_cn == 0
    assert {r["id"] for r in kept_cn} == {"CN-1", "CN-2", "UN-1", "UN-2"}


def test_format_compact_assertion_preserves_evidence_level_and_concise_quote():
    row = {
        **_make_row("HF-099", "华附", "华附面向全市招生约200人", confidence="low"),
        "evidence_level": "家长转述",
        "quote": "有家长群里说华附今年还是面向全市招差不多200个人左右，具体等官宣。" + "多余尾巴" * 20,
    }
    line = E.format_compact_assertion(row)
    assert "(2026-12-10｜小林小道｜定位｜家长转述)" in line
    assert "⚠" in line
    assert "〔引：" in line
    assert "…〕" in line

    # quote 与 claim 完全一致时不重复输出引文
    row_same = {
        **_make_row("HF-100", "华附", "华附面向全市招生"),
        "evidence_level": "官方口径",
        "quote": "华附面向全市招生",
    }
    line_same = E.format_compact_assertion(row_same)
    assert "官方口径" in line_same
    assert "〔引：" not in line_same


def test_stratified_digest_sampling_covers_all_active_channels_across_window(tmp_path: Path):
    ref_today = date(2026, 12, 18)
    data_dir = tmp_path / "data"
    (data_dir / "insights").mkdir(parents=True)
    (data_dir / "transcripts").mkdir(parents=True)
    (data_dir / "insights" / "all_assertions.jsonl").write_text("", encoding="utf-8")

    # 构造 4 个频道：老胡/小林集中在最近 6 天（各 5 场），粤知/粤哥在 10-22 天前（各 3 场）
    specs = [
        ("老胡侃升学", [1, 2, 3, 4, 20]),
        ("小林升学", [1, 2, 3, 5, 21]),
        ("粤知升初", [10, 14, 22]),
        ("粤哥讲升学", [11, 15, 24]),
    ]
    for ch, deltas in specs:
        for delta in deltas:
            d_s = (ref_today - timedelta(days=delta)).strftime("%Y%m%d")
            d_iso = (ref_today - timedelta(days=delta)).isoformat()
            sess = f"{d_s}_200000_{ch}_stream"
            (data_dir / "transcripts" / sess).mkdir()
            (data_dir / "transcripts" / sess / f"{d_iso} {ch}.md").write_text(
                f"## 一句话概括\n{ch}@{d_iso}：" + ("要点内容" * 40) + "\n\n## 逐字稿\nRAW",
                encoding="utf-8",
            )

    out_dir = tmp_path / "pack"
    # 每条约 210 字，限制 1900 字符（约容 8 条 < 总计 16 场），必须覆盖全部 4 个频道且包含早晚跨度
    E.export_review_pack(
        data_dir=data_dir,
        days=30,
        out_dir=out_dir,
        max_digest_chars=1900,
        ref_date=ref_today,
    )
    dg = (out_dir / "04_recent_digests.md").read_text(encoding="utf-8")
    for ch in ("老胡侃升学", "小林升学", "粤知升初", "粤哥讲升学"):
        assert f"{ch}@" in dg, f"missing channel {ch}"
    # 覆盖到早期日期（20 天前的老胡/小林或 22/24 天前的粤知/粤哥）
    assert "2026-11-28" in dg or "2026-11-27" in dg or "2026-11-26" in dg or "2026-11-24" in dg


def test_schools_pack_ranks_by_cross_channel_breadth_over_raw_count(tmp_path: Path):
    ref_today = date(2026, 12, 18)
    data_dir = tmp_path / "data"
    (data_dir / "insights").mkdir(parents=True)
    rows: list[dict] = []

    # 单场带货校：10 条全来自同一频道同一场次（含广州小升初关键词，避免被偏题过滤误删，纯验证排名逻辑）
    for i in range(10):
        rows.append(
            _make_row(
                f"PW-{i:03d}",
                "单一宣讲校",
                f"单一宣讲校广州小升初宣讲亮点第{i}条测试数据",
                session="20261217_080000_单频道_stream",
                date_str="2026-12-17",
                channel="单频道",
            )
        )
    # 跨频道讨论校：仅 4 条，但来自 4 个不同白名单频道与 4 个不同场次
    for i, ch in enumerate(["老胡侃升学", "小林升学", "粤知升初", "私家探校"]):
        rows.append(
            _make_row(
                f"TY-{i:03d}",
                "跨频道公认校",
                f"跨频道公认校客观表现第{i}条",
                session=f"2026121{i}_200000_{ch}_stream",
                date_str=f"2026-12-1{i}",
                channel=ch,
            )
        )

    (data_dir / "insights" / "all_assertions.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8",
    )

    out_dir = tmp_path / "pack"
    E.export_review_pack(
        data_dir=data_dir,
        days=30,
        top_schools=1,
        min_rows=3,
        out_dir=out_dir,
        ref_date=ref_today,
    )
    sc = (out_dir / "02_schools_pack.md").read_text(encoding="utf-8")
    assert "## 跨频道公认校（" in sc
    assert "## 单一宣讲校（" not in sc


def test_ground_truth_export_file_and_directory(tmp_path: Path):
    ref_today = date(2026, 12, 18)
    data_dir = tmp_path / "data"
    (data_dir / "insights").mkdir(parents=True)
    (data_dir / "insights" / "all_assertions.jsonl").write_text(
        json.dumps(_make_row("HF-001", "华附", "华附奥校招生计划稳定"), ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    gt_dir = tmp_path / "gt"
    gt_dir.mkdir()
    (gt_dir / "2026_policy.md").write_text("- [GT-001] 市教育局：民办摇号6月13日开始。", encoding="utf-8")

    out_dir = tmp_path / "pack"
    stats = E.export_review_pack(
        data_dir=data_dir,
        days=30,
        out_dir=out_dir,
        ref_date=ref_today,
        ground_truth_path=gt_dir,
    )
    assert len(stats) == 6
    gt_out = (out_dir / "05_ground_truth.md").read_text(encoding="utf-8")
    assert "[GT-001]" in gt_out
    assert "市教育局" in gt_out
    pr = (out_dir / "PROMPT_FOR_LLM.md").read_text(encoding="utf-8")
    assert "05_ground_truth.md" in pr

    with pytest.raises(FileNotFoundError):
        E.export_review_pack(
            data_dir=data_dir,
            out_dir=tmp_path / "bad_pack",
            ground_truth_path=tmp_path / "nonexistent_gt.md",
        )

    empty_gt_dir = tmp_path / "empty_gt"
    empty_gt_dir.mkdir()
    with pytest.raises(ValueError):
        E.export_review_pack(
            data_dir=data_dir,
            out_dir=tmp_path / "empty_gt_pack",
            ground_truth_path=empty_gt_dir,
        )


def test_channel_alias_canonicalization_and_orig_deprioritization(tmp_path: Path):
    ref_today = date(2026, 12, 18)
    data_dir = tmp_path / "data"
    (data_dir / "insights").mkdir(parents=True)
    (data_dir / "transcripts").mkdir(parents=True)

    # 3 条老胡侃升学 + 1 条带后缀衍生名老胡侃升学789；另有 XSC 与 XSC常规答疑（3字符不误并）及 orig_ 原始流
    sessions = [
        ("20261216_080000_老胡侃升学_stream", "老胡16"),
        ("20261212_080000_老胡侃升学_stream", "老胡12"),
        ("20261201_080000_老胡侃升学789专题_stream", "老胡789"),
        ("20261215_080000_XSC_stream", "XSC正场"),
        ("20261214_080000_XSC常规答疑_stream", "XSC答疑"),
        ("20261217_080000_orig_999999_orig_stream", "ORIG流"),
    ]
    for sess, tag in sessions:
        (data_dir / "transcripts" / sess).mkdir()
        (data_dir / "transcripts" / sess / f"{sess}.md").write_text(
            f"## 一句话概括\n{tag}：" + ("内容" * 70) + "\n\n## 逐字稿\nRAW",
            encoding="utf-8",
        )

    # 学校排名：宽泛校（3 场、2 规范频道）应胜过 同频道衍生校（2 场、表面3后缀频道但归并后仅1规范频道）
    rows = [
        _make_row("W-1", "宽泛校", "宽泛校第一条", session="20261216_080000_老胡侃升学_stream", date_str="2026-12-16", channel="老胡侃升学"),
        _make_row("W-2", "宽泛校", "宽泛校第二条", session="20261212_080000_老胡侃升学_stream", date_str="2026-12-12", channel="老胡侃升学"),
        _make_row("W-3", "宽泛校", "宽泛校第三条广州密考动态", session="20261215_080000_XSC_stream", date_str="2026-12-15", channel="XSC"),
        _make_row("XSC-T1", "密考与点招", "广州小升初政策提醒", kind="topic", session="20261215_080000_XSC_stream", date_str="2026-12-15", channel="XSC"),
        _make_row("A-1", "同频道衍生校", "衍生第一条", session="20261216_080000_老胡侃升学_stream", date_str="2026-12-16", channel="老胡侃升学"),
        _make_row("A-2", "同频道衍生校", "衍生第二条", session="20261201_080000_老胡侃升学789专题_stream", date_str="2026-12-01", channel="老胡侃升学789专题"),
        _make_row("A-3", "同频道衍生校", "衍生第三条", session="20261201_080000_老胡侃升学789专题_stream", date_str="2026-12-01", channel="老胡侃升学789专题"),
    ]
    (data_dir / "insights" / "all_assertions.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8",
    )

    out_dir = tmp_path / "pack"
    # max_digest_chars 容纳 4 场（~185 字/场）：老胡2场 + XSC正场 + XSC答疑；orig_ 应被排到最后而被排除
    E.export_review_pack(
        data_dir=data_dir,
        days=30,
        top_schools=1,
        min_rows=3,
        out_dir=out_dir,
        max_digest_chars=820,
        ref_date=ref_today,
    )
    sc = (out_dir / "02_schools_pack.md").read_text(encoding="utf-8")
    assert "## 宽泛校（" in sc
    assert "## 同频道衍生校（" not in sc

    dg = (out_dir / "04_recent_digests.md").read_text(encoding="utf-8")
    assert "XSC正场：" in dg
    assert "XSC答疑：" in dg
    assert "ORIG流：" not in dg


def test_strip_citation_ids_and_historical_brief_drift_guard():
    sample = (
        "## 核心要点\n"
        "- 华附预计1月有新动作 [HF-001]。\n"
        "  - 依据 [HF-001] 与 [TZX-355] 分析。\n"
        "结尾无多余空格 [SS-002]\n"
    )
    cleaned = E.strip_citation_ids(sample)
    assert "[HF-001]" not in cleaned
    assert "[TZX-355]" not in cleaned
    assert "[SS-002]" not in cleaned
    assert "  " not in cleaned.replace("  - ", "")  # 除列表缩进外无双空格
    assert "- 华附预计1月有新动作。" in cleaned
    assert "  - 依据 与 分析。" in cleaned
    assert "结尾无多余空格\n" in cleaned

    briefs = [
        E.BriefItem(name="2026-12-18.md", date="2026-12-18", text="最新结论 [HF-001]。"),
        E.BriefItem(name="2026-12-15.md", date="2026-12-15", text="旧期结论 [OLD-123]。"),
    ]
    ov = E._render_overview_and_briefs(
        now_str="2026-12-18 10:00:00",
        source_label="test",
        days=30,
        raw_count=1,
        meta_filtered=0,
        dedup_merged=0,
        off_topic_sessions=2,
        off_topic_rows=15,
        cleaned_rows=[],
        selected_schools_count=0,
        total_schools_count=0,
        topic_count=7,
        briefs=briefs,
        calendar_rows=[],
    )
    assert "剔除偏题/非广州场次 2 场 / 15 条" in ov
    assert "最新结论 [HF-001]。" in ov
    assert "[OLD-123]" not in ov
    assert "旧期结论。" in ov
    assert "历史简报：为防止重建重排导致旧编号漂移" in ov


def test_normalize_promo_evidence_level_guards():
    rows = [
        # 同一 (session, entity) 有 4 条 school 官方口径 -> 全部重标为 校方宣讲口播
        {**_make_row("P1", "某民校", "开设创新班", session="s1"), "evidence_level": "官方口径"},
        {**_make_row("P2", "某民校", "宿舍四人一间", session="s1"), "evidence_level": "官方口径"},
        {**_make_row("P3", "某民校", "重本率持续提升", session="s1"), "evidence_level": "官方口径"},
        {**_make_row("P4", "某民校", "设奖学金制度", session="s1"), "evidence_level": "官方口径"},
        # 单条含校长/专访但无官方文件词 -> 重标为 校方宣讲口播
        {**_make_row("S1", "华附", "王校长在专访中称今年扩招", session="s2"), "evidence_level": "官方口径", "extra_key": "keep"},
        # 含校长但同时明确引述教育局/官方文件（且该场次 < 4 条）-> 保持 官方口径
        {**_make_row("S2", "省实", "招办老师依据市教育局招生指南公布计划", session="s3"), "evidence_level": "官方口径"},
        # topic 维度不受 school 规则影响
        {**_make_row("T1", "摇号与对口政策", "政策1", kind="topic", session="s4"), "evidence_level": "官方口径"},
        {**_make_row("T2", "摇号与对口政策", "政策2", kind="topic", session="s4"), "evidence_level": "官方口径"},
        {**_make_row("T3", "摇号与对口政策", "政策3", kind="topic", session="s4"), "evidence_level": "官方口径"},
        {**_make_row("T4", "摇号与对口政策", "政策4", kind="topic", session="s4"), "evidence_level": "官方口径"},
    ]
    orig_snapshot = [dict(r) for r in rows]
    res = E.normalize_promo_evidence_level(rows)
    # 原输入不被就地修改
    assert rows == orig_snapshot

    by_id = {r["id"]: r for r in res}
    for pid in ("P1", "P2", "P3", "P4", "S1"):
        assert by_id[pid]["evidence_level"] == "校方宣讲口播"
    assert by_id["S1"]["extra_key"] == "keep"
    assert by_id["S2"]["evidence_level"] == "官方口径"
    for tid in ("T1", "T2", "T3", "T4"):
        assert by_id[tid]["evidence_level"] == "官方口径"


def test_extract_digest_channel_guest_prefix_and_vod_folding():
    # 结构化嘉宾前缀优先于父目录频道名
    assert (
        E._extract_digest_channel(
            "job1",
            md_path="20261211_200000_小林升学_stream/2026-12-11 初心教育 - 广州小升初密考解析.md",
            title="2026-12-11 初心教育 - 广州小升初密考解析",
        )
        == "初心教育"
    )
    assert (
        E._extract_digest_channel(
            "job2",
            md_path="20261211_200000_老胡侃升学_stream/2026-12-11 崔老师 - 广州升学路径.md",
            title="2026-12-11 崔老师 - 广州升学路径",
        )
        == "崔老师"
    )
    assert (
        E._extract_digest_channel(
            "job3",
            md_path="20261216_200000_小林升学_stream/2026-12-16 私家探校 - 探校实录.md",
            title="2026-12-16 私家探校 - 探校实录",
        )
        == "私家探校"
    )
    # orig_ 与纯数字不触发嘉宾提取，回落至父目录
    assert (
        E._extract_digest_channel(
            "job4",
            md_path="20261211_200000_老胡侃升学_stream/x.md",
            title="2026-12-11 orig_12345 - 原始流",
        )
        == "老胡侃升学"
    )
    assert (
        E._extract_digest_channel(
            "job5",
            md_path="20261211_200000_老胡侃升学_stream/x.md",
            title="2026-12-11 12345 - 编号标题",
        )
        == "老胡侃升学"
    )

    # VOD 折叠
    assert E._extract_digest_channel("20261125_200000_场1_vod", title="任何标题") == "深度探校VOD"
    assert (
        E._extract_digest_channel(
            "job_vod",
            md_path="20261128_200000_老三区_vod/a.md",
            title="2026-11-28 嘉宾 - 复盘",
        )
        == "深度探校VOD"
    )
    assert E._extract_digest_channel("job_d1", title="2026-11-25 深度聊聊 - 老三区") == "深度探校VOD"
    assert E._extract_digest_channel("job_d2", title="2026-11-28 老三区高中深度对比") == "深度探校VOD"
    assert E._canonical_channel("深度聊聊_vod") == "深度探校VOD"

    # 分层抽样时多个 VOD 归入同一频道队列，不占用多个独立单场席位
    vod_digests = [
        E.SessionDigestItem("20261125_190000_a_vod", "2026-11-25", "2026-11-25 深度聊聊 - 第一期", "要点1", channel="深度探校VOD"),
        E.SessionDigestItem("20261126_190000_b_vod", "2026-11-26", "2026-11-26 深度聊聊 - 第二期", "要点2", channel="深度探校VOD"),
        E.SessionDigestItem("20261128_190000_c_vod", "2026-11-28", "2026-11-28 老三区高中盘点", "要点3", channel="深度探校VOD"),
        E.SessionDigestItem("20261215_200000_小林升学_stream", "2026-12-15", "2026-12-15 小林升学", "要点4", channel="小林升学"),
        E.SessionDigestItem("20261216_200000_老胡侃升学_stream", "2026-12-16", "2026-12-16 老胡侃升学", "要点5", channel="老胡侃升学"),
    ]
    ordered = E._stratified_digest_candidates(vod_digests)
    # 第一轮每个活跃频道各取 1 条（老胡、小林、深度探校VOD）
    top3_channels = {E._item_canonical_channel(d) for d in ordered[:3]}
    assert top3_channels == {"老胡侃升学", "小林升学", "深度探校VOD"}


def test_filter_off_topic_sessions_composite_edges():
    rows = [
        # 1. 粤哥讲升学：0 所已知学校，但频道在白名单且含杯赛 -> 保留
        _make_row(
            "YG-1",
            "信奥杯赛",
            "杯赛与信奥路线规划建议",
            kind="topic",
            session="20261202_192530_粤哥讲升学_stream",
            date_str="2026-12-02",
            channel="粤哥讲升学",
        ),
        # 2. 北京非广州场次（orig_* + 北大系非广州校 + 0 广州关键词）-> 剔除
        _make_row(
            "BJ-1",
            "北大幼儿园",
            "北大幼儿园早教衔接分享",
            session="20261123_112745_orig_2042980977478071617_orig_stream",
            date_str="2026-11-23",
            channel="orig_2042980977478071617",
        ),
        _make_row(
            "BJ-2",
            "北大附中",
            "北大附中海淀走读体验",
            session="20261123_112745_orig_2042980977478071617_orig_stream",
            date_str="2026-11-23",
            channel="orig_2042980977478071617",
        ),
        _make_row(
            "BJ-3",
            "北大附小",
            "北大附小课后延时课程",
            session="20261123_112745_orig_2042980977478071617_orig_stream",
            date_str="2026-11-23",
            channel="orig_2042980977478071617",
        ),
        # 3. 其余 4 场偏题/带货无关场次 -> 剔除
        _make_row(
            "OT-1",
            "某英语机构",
            "北大文辉真实学习方法分享",
            session="20261123_104627_北大文辉_真实直播验证_stream",
            date_str="2026-11-23",
            channel="北大文辉",
        ),
        _make_row(
            "OT-2",
            "某英语机构",
            "英语大招方法技巧背单词",
            session="20261123_152747_英语大招方法技巧_stream",
            date_str="2026-11-23",
            channel="英语大招方法技巧",
        ),
        _make_row(
            "OT-3",
            "某思维机构",
            "5天通关小阶思维方法课",
            session="20261123_152917_方老师5天通关小阶思维首发_stream",
            date_str="2026-11-23",
            channel="方老师5天通关小阶思维首发",
        ),
        _make_row(
            "OT-4",
            "未知实体",
            "家庭亲子沟通与作息习惯",
            session="20261123_141013_orig_2079009824565503324_orig_stream",
            date_str="2026-11-23",
            channel="orig_2079009824565503324",
        ),
        # 4. 陌生频道但含已知广州名校（华附）-> 保留
        _make_row(
            "GZ-1",
            "华附",
            "校园参观感想",
            session="20261210_100000_匿名家长_stream",
            date_str="2026-12-10",
            channel="匿名家长",
        ),
        # 5. 陌生频道且无已知广州名校，但命中 >=2 条广州关键词 -> 保留
        _make_row(
            "KW-1",
            "某未知新校",
            "广州小升初民办摇号说明",
            session="20261211_100000_新主播_stream",
            date_str="2026-12-11",
            channel="新主播",
        ),
        _make_row(
            "KW-2",
            "某未知新校",
            "天河区公办派位政策解读",
            session="20261211_100000_新主播_stream",
            date_str="2026-12-11",
            channel="新主播",
        ),
    ]

    digests = [
        E.SessionDigestItem("20261202_192530_粤哥讲升学_stream", "2026-12-02", "粤哥讲升学", "保留1", channel="粤哥讲升学"),
        # 匹配 session_id
        E.SessionDigestItem("20261123_112745_orig_2042980977478071617_orig_stream", "2026-11-23", "2026-11-23 北大", "删1", channel="orig_2042980977478071617"),
        # 匹配 md_path parent
        E.SessionDigestItem("nas_hash_99", "2026-11-23", "文辉分享", "删2", channel="北大文辉", md_path="data/transcripts/20261123_104627_北大文辉_真实直播验证_stream/x.md"),
        # 匹配 date + title
        E.SessionDigestItem("nas_hash_100", "2026-11-23", "2026-11-23 英语大招方法技巧 分享", "删3", channel="英语大招方法技巧"),
        E.SessionDigestItem("20261123_152917_方老师5天通关小阶思维首发_stream", "2026-11-23", "方老师", "删4", channel="方老师5天通关小阶思维首发"),
        E.SessionDigestItem("20261123_141013_orig_2079009824565503324_orig_stream", "2026-11-23", "orig流", "删5", channel="orig_2079009824565503324"),
        E.SessionDigestItem("20261210_100000_匿名家长_stream", "2026-12-10", "匿名家长", "保留2", channel="匿名家长"),
    ]

    kept_rows, kept_digests, filtered_sessions, filtered_rows = E.filter_off_topic_sessions(rows, digests)
    assert filtered_sessions == 5
    assert filtered_rows == 7
    assert {r["id"] for r in kept_rows} == {"YG-1", "GZ-1", "KW-1", "KW-2"}
    assert {d.digest for d in kept_digests} == {"保留1", "保留2"}


def test_cli_ground_truth_auto_detect_and_no_ground_truth_flag(tmp_path: Path):
    data_dir = tmp_path / "data"
    (data_dir / "insights").mkdir(parents=True)
    today_iso = date.today().isoformat()
    today_s = date.today().strftime("%Y%m%d")
    (data_dir / "insights" / "all_assertions.jsonl").write_text(
        json.dumps(_make_row("HF-001", "华附", "华附奥校招生计划稳定", date_str=today_iso, session=f"{today_s}_200000_小林升学_stream", channel="小林升学"), ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    out_auto = tmp_path / "out_auto"
    assert E.main(["--data-dir", str(data_dir), "--out", str(out_auto)]) == 0
    assert (out_auto / "05_ground_truth.md").is_file()

    out_no_gt = tmp_path / "out_no_gt"
    assert E.main(["--data-dir", str(data_dir), "--out", str(out_no_gt), "--no-ground-truth"]) == 0
    assert not (out_no_gt / "05_ground_truth.md").exists()


def test_export_stats_accounting_identity(tmp_path: Path):
    import re

    ref_today = date(2026, 12, 18)
    data_dir = tmp_path / "data"
    (data_dir / "insights").mkdir(parents=True)

    rows = [
        # 2 场偏题/非广州场次，共 5 条断言
        _make_row("OT-1", "北大附中", "海淀走读体验", session="20261210_100000_orig_1_stream", date_str="2026-12-10", channel="orig_1"),
        _make_row("OT-2", "北大附小", "海淀小学课程", session="20261210_100000_orig_1_stream", date_str="2026-12-10", channel="orig_1"),
        _make_row("OT-3", "北大幼儿园", "海淀早教", session="20261210_100000_orig_1_stream", date_str="2026-12-10", channel="orig_1"),
        _make_row("OT-4", "英语机构", "背单词大招分享", session="20261211_100000_英语技巧_stream", date_str="2026-12-11", channel="英语技巧"),
        _make_row("OT-5", "思维机构", "五天思维训练课", session="20261211_100000_英语技巧_stream", date_str="2026-12-11", channel="英语技巧"),
        # 2 条纯元话术
        _make_row("MC-1", "华附", "本场直播主要围绕华附展开讨论", session="20261212_200000_小林小道_stream", date_str="2026-12-12", channel="小林小道"),
        _make_row("MC-2", "省实", "本场回应了省实相关问题", session="20261212_200000_小林小道_stream", date_str="2026-12-12", channel="小林小道"),
        # 2 条近重复（合并 1 条）
        _make_row("HF-1", "华附", "华附今年学费预计每学期三点八万元", attr="费用", confidence="high", session="20261212_200000_小林小道_stream", date_str="2026-12-12", channel="小林小道"),
        _make_row("HF-2", "华附", "华附今年学费预计每学期三点八万", attr="费用", confidence="low", session="20261212_200000_小林小道_stream", date_str="2026-12-12", channel="小林小道"),
        # 1 条有效保留
        _make_row("SS-1", "省实", "省实越秀本部以走读为主", attr="住宿", session="20261213_200000_老胡侃升学_stream", date_str="2026-12-13", channel="老胡侃升学"),
    ]
    (data_dir / "insights" / "all_assertions.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8",
    )

    out_dir = tmp_path / "pack"
    E.export_review_pack(
        data_dir=data_dir,
        days=30,
        priority_schools=["华附", "省实"],
        out_dir=out_dir,
        ref_date=ref_today,
    )
    ov = (out_dir / "01_overview_and_briefs.md").read_text(encoding="utf-8")
    m = re.search(
        r"原始断言：(\d+) 条 → 清洗去重后：(\d+) 条（剔除纯元话术 (\d+) 条，合并近重复 (\d+) 条，剔除偏题/非广州场次 (\d+) 场 / (\d+) 条）",
        ov,
    )
    assert m is not None, f"overview line missing: {ov}"
    raw_c, cleaned_c, meta_c, dedup_c, ot_sess_c, ot_rows_c = map(int, m.groups())
    assert (raw_c, meta_c, dedup_c, ot_sess_c, ot_rows_c, cleaned_c) == (10, 2, 1, 2, 5, 2)
    assert raw_c - meta_c - dedup_c - ot_rows_c == cleaned_c
