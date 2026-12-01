"""任务标题的构造、拆分与保护判据。

## 为什么要单独一层

King 2026-12-01 提的格式：

    前面是录播时间（一般日期即可）、录播的频道和简要的内容

即 `2026-12-01 老胡侃升学 - 热门民办盘点`。

现状（本轮实测 29 个真实任务）：标题**全部**是人工输入的裸内容，
没有一个带日期；`auto_title` 虽然存在，但从未生效过 ——
因为 `is_placeholder_title()` 只认 `orig_xxx` / `直播_时间戳` 这类形态，
而真实标题（「粤知升初」「私家探校」）都被判成"已经是好名字"，于是跳过。

## 三条设计约束

1. **人工改名必须保得住**。`title_locked=True` 之后自动命名不再覆盖，
   否则用户精心起的名字会在下次重跑 postprocess 时被冲掉。
2. **原始录入名要留底**。`source_name` 保存改名前的值，
   便于溯源「这个标题本来叫什么」。
3. **频道推断要保守**。看不出频道就只写主题，不硬凑一个 `未知频道`。

日期一律取自任务 `created_at`（录制开始时间），不用当前时间 ——
事后补跑标题时，「今天」跟「那场直播是哪天」完全是两回事。
"""

from __future__ import annotations

import re
import time

# 标题里的分隔符：统一用 ` - `（前后带空格的半角连字符）。
# 不用 `—`/`－`：混排时视觉重量不一致，也不方便按分隔符拆回来。
SEP = " - "

# 日期的标准形态 `YYYY-MM-DD`
_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})\s*")

# 标题长度上限。与 `rename_job` 的截断保持一致。
MAX_TITLE_LEN = 120

# 「主题」部分的上限：给日期和频道留够空间，同时不至于挤爆列表页。
MAX_TOPIC_LEN = 48


def job_date(created_at: float | None) -> str:
    """把任务创建时间转成 `YYYY-MM-DD`（本地时区）。

    为什么不用 UTC：直播是本地发生的，「12-01 早上 8 点那场」
    在 UTC 下会变成 11-30，跟人的记忆对不上。
    """
    if not created_at:
        return ""
    try:
        return time.strftime("%Y-%m-%d", time.localtime(float(created_at)))
    except (ValueError, OSError, OverflowError):
        return ""


def build_title(date: str, channel: str, topic: str) -> str:
    """按 `日期 频道 - 主题` 拼标题，缺哪段就跳过哪段。

    三个部分都可以为空，但至少要有一段，否则返回空串（调用方据此跳过改名）。

    - 只有主题：`热门民办盘点`
    - 有日期+主题：`2026-12-01 热门民办盘点`
    - 齐全：`2026-12-01 老胡侃升学 - 热门民办盘点`
    """
    d = (date or "").strip()
    ch = " ".join((channel or "").split())
    tp = " ".join((topic or "").split())

    # 主题里若已含日期前缀，不要重复加
    m = _DATE_RE.match(tp)
    if m and not d:
        d = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        tp = tp[m.end():].strip()

    if not tp:
        # 没有主题时，频道就是全部内容
        tp, ch = ch, ""
    if not tp:
        return d

    tp = tp[:MAX_TOPIC_LEN].strip()
    head = " ".join(x for x in (d, ch) if x)
    # 分隔符只在**真的有频道**时出现。
    # 没有频道却写成 `2026-12-01 - 主题`，会留下一个悬空的 ` - `，
    # 读起来像少了一段，而且 `parse_title` 会把它拆成空频道。
    if not head:
        out = tp
    elif ch:
        out = f"{head}{SEP}{tp}"
    else:
        out = f"{head} {tp}"
    return out[:MAX_TITLE_LEN].strip()


def parse_title(title: str) -> dict:
    """把标题拆回 `{date, channel, topic}`，用于展示与增量改写。

    认得出就拆，认不出就把整串当 topic —— **不猜**。
    判据宽松：只要首段是 `YYYY-MM-DD` 就当日期，剩下的按 ` - ` 切。
    """
    t = (title or "").strip()
    out = {"date": "", "channel": "", "topic": t}
    if not t:
        return out

    m = _DATE_RE.match(t)
    if m:
        out["date"] = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        t = t[m.end():].strip()

    if SEP in t:
        ch, tp = t.split(SEP, 1)
        out["channel"] = ch.strip()
        out["topic"] = tp.strip()
    else:
        out["topic"] = t
    return out


def has_date(title: str) -> bool:
    """标题是否已经带标准日期前缀。批量修整时用它决定要不要动。"""
    return bool(_DATE_RE.match((title or "").strip()))


def needs_retitle(title: str, *, locked: bool = False) -> bool:
    """这个标题是否需要修整成「日期 频道 - 主题」。

    - 锁定的人工标题 → 不动
    - 已经带日期 → 不动（避免每次批量跑都重写一遍）
    - 空标题 → 需要
    """
    if locked:
        return False
    t = (title or "").strip()
    if not t:
        return True
    return not has_date(t)
