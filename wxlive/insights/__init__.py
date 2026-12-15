"""跨场知识解析与实体档案：把「一场一份要点」转化为「学校档案 + 政策专题 + 招生动作日历 + 周度 Diff」。

## 架构分层

    L1 场次单遍抽取  每场要点按块(<=2500字)一次抽出全部学校 + 7大政策专题断言
                     块级缓存(chunk_sha)，部分 502 不作废已完成块
    L2 确定性校验    quote 必须逐字命中原文；学校按 exclude/ambiguous 防误并；
                     数字原样核验（精确支持万/千单位换算与区间取值标记）
    L3 无 LLM 聚合   学校档案(schools/*.md) + 政策专题(topics/*.md) + 招生动作日历(calendar.md)
                     + 增量周报 Diff(weekly_diff.md) + 总导航(INDEX.md)

## 只读原则

本模块只读 `transcripts/*/*.md`（及可选 `.json` 反查时间戳），写入独立的 `insights/` 目录，
绝不改动录音、转写与单场要点主链路。
"""

from __future__ import annotations

__all__ = [
    "schema",
    "registry",
    "blocks",
    "verify",
    "extract",
    "profile",
    "views",
    "brief",
    "ask",
    "store",
]
