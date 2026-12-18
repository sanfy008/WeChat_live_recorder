"""本地 4 阶段 Hydrogen 深度复盘流水线。

基于 `export_review_pack.py` 导出的精简复盘包（`01_overview_and_briefs.md`、
`02_schools_pack.md`、`03_topics_pack.md`、`04_recent_digests.md`），串联本地
Magpie 网关（Hydrogen 路由）顺序执行 4 个阶段，并对每阶段产出执行 `[ID]`
引用校验闸门与断点续跑缓存。

用法示例：
    # 自动读取 output/review_packs/ 最新目录，输出到 output/deep_reviews/<YYYY-MM-DD>
    python scripts/run_deep_review.py

    # 干跑估算各阶段字符/token 与合法 ID 数（0 LLM 调用）
    python scripts/run_deep_review.py --dry-run

    # 注入家庭画像并强制重跑全部阶段
    python scripts/run_deep_review.py --profile config/family_profile.md --force
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from wxlive.insights.brief import (  # noqa: E402
    _stream_complete,
    append_citation_warning,
    validate_brief_citations,
)
from wxlive.insights.extract import LlmConfig  # noqa: E402

DEFAULT_MODEL = "group/hydrogen"
DEFAULT_FALLBACKS = (
    "google/gemini-4-hydrogen,"
    "agy-cli/gemini-4-hydrogen,"
    "agy-tui/gemini-4-hydrogen"
)
DEFAULT_ENDPOINT = "http://127.0.0.1:3425/v1/chat/completions"

PACK_FILENAMES: tuple[str, ...] = (
    "01_overview_and_briefs.md",
    "02_schools_pack.md",
    "03_topics_pack.md",
    "04_recent_digests.md",
)
OPTIONAL_PACK_FILENAMES: tuple[str, ...] = ("05_ground_truth.md",)

STAGE_OUTPUT_FILES: dict[str, str] = {
    "stage1": "01_趋势演变与30天行动清单.md",
    "stage2": "02_学校横向对比与冲突终审.md",
    "stage3": "03_主播立场与可信度审计.md",
    "stage4": "00_月度深度复盘总报告.md",
}

_ID_RE = re.compile(r"\[([A-Za-z][A-Za-z0-9]*-\d+)\]")
_PLACEHOLDER_GT_IDS: frozenset[str] = frozenset({"XX-000"})
_SCHOOL_H2_RE = re.compile(r"^## (?!#)(.+)$", re.MULTILINE)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

_SHARED_STYLE_RULES = """硬性约束（必须严格遵守）：
1. 严禁编造事实、数字或 `[ID]`：正文引用的每一个 `[ID]`（如 `[HF-001]`）必须逐字来自输入材料；严禁篡改、拼接或臆造不存在的 `[ID]`；材料未覆盖的信息统一写“材料未提及”，禁止补全猜测。
2. 严守证据层级边界：断言中括号标注的证据层级（如 `官方口径` / `校方宣讲口播` / `主播自述` / `家长转述` / `未标注`）及 `〔引：...〕` 原文片段、低置信度 `⚠` 标记均为硬约束；其中 `校方宣讲口播`（单校校长或招办直播专访/宣讲）带有校方自宣属性，严禁等同于 `官方口径`（教育局/招考办公开政策与录取线）；绝不允许将 `校方宣讲口播`、`家长转述`、`未标注` 或带 `⚠` 的推测包装成确定性官方事实，发现跨源冲突时须显式写明双方证据层级。
3. 写作克制高密度：采用简洁清晰的 Markdown 分级标题、列表与表格；严禁使用设问句式小标题（如“……为何……”）；严禁堆砌重复性的免责声明与空洞套话。
4. 直接输出最终 Markdown 报告正文，不要附加寒暄或自我解释。"""


def strip_citation_ids(text: str) -> str:
    """剥离 `[XX-000]` 引用编号，避免历史简报/上期基线中的旧编号漂移污染本期校验。"""
    if not text:
        return ""
    out_lines: list[str] = []
    for line in text.splitlines():
        m = re.match(r"^([ \t]*)(.*)$", line)
        indent = m.group(1) if m else ""
        body = m.group(2) if m else line
        cleaned = _ID_RE.sub("", body)
        cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
        cleaned = re.sub(r"[ \t]+([，。、；：！？,.;:!?)）])", r"\1", cleaned)
        cleaned = cleaned.strip()
        out_lines.append(f"{indent}{cleaned}" if cleaned else "")
    result = "\n".join(out_lines)
    if text.endswith("\n"):
        result += "\n"
    return result


def estimate_tokens(text: str) -> int:
    """估算中英混排 Markdown 文本的粗略 Token 数。"""
    if not text:
        return 0
    cjk = len(_CJK_RE.findall(text))
    other = len(text) - cjk
    return max(1, int(round(cjk * 1.2 + other * 0.35)))


def _extract_overview_valid_text(overview_text: str) -> str:
    """仅从 `01_overview_and_briefs.md` 的最新一期简报（`briefs[0]`）与日历区块提取正文。"""
    has_brief_section = bool(re.search(r"^###\s*简报：", overview_text, re.MULTILINE))
    has_calendar_section = bool(re.search(r"^##\s*可行动招生动作与时间节点日历", overview_text, re.MULTILINE))
    has_brief_parent = bool(re.search(r"^##\s*近期\s*AI\s*复盘简报", overview_text, re.MULTILINE))
    if not (has_brief_section or has_calendar_section or has_brief_parent):
        return overview_text

    parts: list[str] = []
    # 1. 仅取第一期 `### 简报：`（到下一期 `### 简报：` 或日历二级标题为止）
    m_brief = re.search(r"^###\s*简报：.*$", overview_text, re.MULTILINE)
    if m_brief:
        rest = overview_text[m_brief.end():]
        m_end = re.search(
            r"^(?:###\s*简报：|##\s*可行动招生动作与时间节点日历)",
            rest,
            re.MULTILINE,
        )
        parts.append(rest[: m_end.start()] if m_end else rest)

    # 2. 日历区块
    m_cal = re.search(r"^##\s*可行动招生动作与时间节点日历.*$", overview_text, re.MULTILINE)
    if m_cal:
        rest = overview_text[m_cal.end():]
        m_end = re.search(r"^##(?!#)\s+", rest, re.MULTILINE)
        parts.append(rest[: m_end.start()] if m_end else rest)

    return "\n".join(parts)


def extract_pack_ids(pack_dir: Path, *, include_ground_truth: bool = True) -> set[str]:
    r"""从复盘包合法来源提取 `[Letter...-\d+]` 编号（跳过 `04_recent_digests.md` 与历史简报）。"""
    pack_path = Path(pack_dir)
    ids: set[str] = set()
    filenames: list[str] = [
        "01_overview_and_briefs.md",
        "02_schools_pack.md",
        "03_topics_pack.md",
    ]
    if include_ground_truth:
        filenames.extend(OPTIONAL_PACK_FILENAMES)
    for fname in filenames:
        fpath = pack_path / fname
        if not fpath.is_file():
            continue
        text = fpath.read_text(encoding="utf-8", errors="replace")
        if fname == "01_overview_and_briefs.md":
            text = _extract_overview_valid_text(text)
        for match in _ID_RE.finditer(text):
            cid = match.group(1)
            if fname in OPTIONAL_PACK_FILENAMES and cid in _PLACEHOLDER_GT_IDS:
                continue
            ids.add(cid)
    return ids


def _extract_school_name(heading_body: str) -> str:
    raw = (heading_body or "").strip()
    for sep in ("（", "("):
        if sep in raw:
            raw = raw.split(sep, 1)[0].strip()
    return raw or heading_body.strip()


def split_schools_markdown(md_text: str, per_batch: int = 13) -> list[tuple[str, list[str]]]:
    """按 `^## ` 学校标题将 `02_schools_pack.md` 均衡拆分为多批，无损保留头部上下文。"""
    text = (md_text or "").strip()
    if not text:
        return []

    matches = list(_SCHOOL_H2_RE.finditer(text))
    if not matches:
        return []

    preamble = text[: matches[0].start()].strip()
    sections: list[tuple[str, str]] = []
    for idx, m in enumerate(matches):
        start = m.start()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        section_md = text[start:end].strip()
        school_name = _extract_school_name(m.group(1))
        sections.append((school_name, section_md))

    total = len(sections)
    step = max(1, int(per_batch))
    num_batches = math.ceil(total / step)
    base, rem = divmod(total, num_batches)

    batches: list[tuple[str, list[str]]] = []
    cursor = 0
    for b_idx in range(num_batches):
        size = base + (1 if b_idx < rem else 0)
        if size <= 0:
            continue
        chunk = sections[cursor : cursor + size]
        cursor += size
        names = [name for name, _ in chunk]
        body = "\n\n".join(sec for _, sec in chunk)
        if preamble:
            batch_md = f"{preamble}\n\n{body}"
        else:
            batch_md = body
        batches.append((batch_md, names))
    return batches


def build_stage1_prompt(
    overview_text: str,
    topics_text: str,
    *,
    ground_truth_text: str = "",
) -> str:
    """构建 Stage 1 Prompt：趋势演变、七大专题规则与 30 天行动清单。"""
    gt_block = ""
    gt_rule = ""
    if ground_truth_text.strip():
        gt_rule = "\n   - 若与《外部官方权威事实锚点》存在口径差异或政策冲突，必须单列对照核验并标注官方口径与直播口径的偏差（若官方锚点本身不含 `[ID]`，直接写明“官方锚点：<来源文件名>”，严禁自行编造 `[GT-xxx]` 编号）。"
        gt_block = f"\n---\n## 输入材料 C：外部官方权威事实锚点（Ground Truth）\n\n{ground_truth_text.strip()}\n"

    return f"""你是一位严谨的广州小升初政策与择校情报分析员。请仅依据下方《总览与近期简报》及《七大专题断言包》（以及如提供的外部权威事实锚点），输出《趋势演变与30天行动清单》。

必须严格包含以下三个一级/二级结构模块（标题采用凝练名词短语，禁止反问句）：
1. 近30天政策与密考节奏核心演变
   - 提炼跨期变化、窗口期前移/后移信号、招录口径收紧或松动趋势，核心判断强制附原始 `[ID]` 并留意证据层级（`官方口径` vs `主播自述` / `家长转述`）。{gt_rule}
2. 七大专题硬规则与实操红线浓缩
   - 逐专题提炼可落地规则、硬门槛、明确数据与避坑红线（无信息写“材料未提及”），关键规则强制附 `[ID]`。
3. 未来30天高优先级行动清单与待核实项（P0 / P1 / P2 分级）
   - 明确动作内容、触发条件、时间窗口与待核实口径，每一条行动项或待核实项强制附 `[ID]`。
   - **日期锚定要求**：所有相对时间表述（如 `约20天后`、`本周末起两三周`、`月底左右` 等）必须结合原断言的播报日期换算并写明具体公历日期窗口（例如 `据12-08播报推算约12月下旬`），严禁只留裸相对时间词。
   - **公私隔离红线**：严禁将纯机构商业付费课、付费诊断赛或未具名活动列入 P0 / P1（商业活动仅可单列提醒或置于 P2 末位并标明商业属性）。

{_SHARED_STYLE_RULES}

---
## 输入材料 A：01_overview_and_briefs.md

{overview_text.strip()}

---
## 输入材料 B：03_topics_pack.md

{topics_text.strip()}{gt_block}
"""


def build_stage2_batch_prompt(
    batch_md: str,
    school_names: list[str],
    *,
    batch_index: int = 1,
    total_batches: int = 1,
    ground_truth_text: str = "",
) -> str:
    """构建 Stage 2 分批 Prompt：学校同屏横向对比表 + 跨主播语义冲突终审。"""
    schools_line = "、".join(school_names) if school_names else "本批学校"
    gt_rule = ""
    gt_block = ""
    if ground_truth_text.strip():
        gt_rule = "（c）直播口径与《外部官方权威事实锚点》存在实质出入的条目（官方数据优先作为事实基准；若官方锚点无 `[ID]`，写明“官方锚点：<来源>”，严禁臆造 `[GT-xxx]`）。"
        gt_block = f"\n---\n## 外部官方权威事实锚点（Ground Truth）\n\n{ground_truth_text.strip()}\n"

    return f"""你是一位严谨的广州小升初学校情报审计员。当前处理《目标学校高密度断言包》第 {batch_index}/{total_batches} 批（共 {len(school_names)} 所：{schools_line}）。

必须完整覆盖本批全部 {len(school_names)} 所学校，不得遗漏任何一所，并严格输出以下两个模块：

1. 同屏横向对比表（Markdown 表格）
   - 表头严格使用：`| 学校 | 定位梯队 | 班型分层 | 加工能力 | 门槛证书 | 费用奖学金 | 住宿管理 | 近期动作 | 核心风险 |`
   - 每所学校占 1 行；所有关键事实、分数、比例、时间节点强制在单元格内附原始 `[ID]`；材料未提及的字段明确写“材料未提及”，禁止留空或猜测；涉及 `家长转述` 或 `⚠` 信息须显式标注“待核实/存疑”。
2. 跨主播语义冲突终审
   - 重点识别两类冲突：（a）同一主播前后改口或口径矛盾；（b）不同主播对同一学校/班型/门槛的实质分歧（含 `⚠` 低置信度条目与 `家长转述` 引发的矛盾）。{gt_rule}
   - 每条冲突须列明：涉及学校、冲突类型（同主播改口 / 跨主播分歧 / 直播与官方口径偏差）、甲方观点（含证据层级）与 `[ID]`、乙方观点（含证据层级）与 `[ID]`、线下核实建议。若本批确无实质冲突，写“本批材料暂未发现实质口径冲突”。

{_SHARED_STYLE_RULES}

---
## 输入材料：学校断言批次 {batch_index}/{total_batches}

{batch_md.strip()}{gt_block}
"""


def build_stage3_prompt(digests_text: str) -> str:
    """构建 Stage 3 Prompt：主播立场画像、商业倾向审计与隐性信号挖掘。"""
    return f"""你是一位独立第三方信息源审计员。请仅依据下方《近 30 天单场 AI 要点合集》，输出《主播立场与可信度审计》。

注意：输入材料主要使用场次日期（如 `2026-12-18`）、频道名与 `[HH:MM]` 时间戳，不包含 `[XX-000]` 断言编号；因此本阶段**引用场次日期与频道/标题**即可，严禁自行编造 `[XX-000]` 格式编号。

必须严格包含以下三个模块：
1. 核心频道画像
   - 分别梳理主要频道（如老胡、小林、粤知/粤哥、私家探校及其他高频频道）的擅长领域、高频覆盖学校、话术特点与信息盲区。
2. 商业带货/推课/合作校宣讲倾向审计与“去水分”使用指南
   - 识别潜在利益关联、推课/会员引导、合作校美颜或拉踩倾向；给出可操作的信息过滤与交叉印证方法。
3. 单场要点中的高价值隐性信号
   - 提炼容易被忽略的细节线索、弱信号或非共识判断，每一条必须明确标注对应的场次日期与频道/标题。

{_SHARED_STYLE_RULES}

---
## 输入材料：04_recent_digests.md

{digests_text.strip()}
"""


def build_stage4_prompt(
    stage1_text: str,
    stage2_text: str,
    stage3_text: str,
    *,
    profile_text: str = "",
    ground_truth_text: str = "",
    baseline_text: str = "",
) -> str:
    """构建 Stage 4 总报告 Prompt：综合前三阶段产出、家庭画像、外部权威锚点与上期基线。"""
    if profile_text.strip():
        profile_block = (
            "## 家庭与孩子画像（专属输入）\n\n"
            f"{profile_text.strip()}\n\n"
            "决策组合要求：严格围绕上述画像给出**冲 / 稳 / 保学校组合**与**明确排除项**（含预算、通勤/住宿、加工风格匹配度说明）。"
        )
    else:
        profile_block = (
            "## 家庭与孩子画像（未提供专属画像，采用广州三档通用版）\n\n"
            "决策组合要求：分别针对广州小升初三类典型家庭——"
            "（1）冲一线牛娃、（2）强加工中上娃、（3）稳妥保底普娃——"
            "逐档给出**冲 / 稳 / 保学校组合**、**明确排除项**与**预算及风险提示**。"
        )

    gt_block = ""
    if ground_truth_text.strip():
        gt_block = (
            "\n---\n## 外部权威事实锚点（Ground Truth）\n\n"
            "核查要求：优先采信官方政策与公开录取线；若直播间口径与外部权威锚点冲突，必须在结论或 Top 10 冲突中显式标注（无 `[ID]` 的官方条目直接注明“官方锚点：<来源>”，严禁编造 `[GT-xxx]`）。\n\n"
            f"{ground_truth_text.strip()}\n"
        )

    baseline_block = ""
    baseline_rule = ""
    clean_baseline = strip_citation_ids(baseline_text).strip() if baseline_text.strip() else ""
    if clean_baseline:
        baseline_rule = (
            "\n5. 上期基线增量演变对比（Delta Synthesis）\n"
            "   - 基于《上期已核验基线报告》，明确提炼本周期相比上期的新增变化、口径收敛或被推翻的旧判断；"
            "引用 `[ID]` 时只能使用本期材料中实际存在的 `[ID]`，严禁照搬或猜测任何历史编号。"
        )
        baseline_block = (
            "\n---\n## 上期已核验基线报告（Rolling Baseline）\n\n"
            f"{clean_baseline}\n"
        )

    return f"""你是首席择校决策顾问。请综合下方 Stage 1、Stage 2、Stage 3 三份阶段审计报告，生成最终《月度深度复盘总报告》。

必须严格包含以下核心模块（标题凝练，禁止设问句）：
1. 一页纸核心结论
   - 提炼正好 5 条结构性判断，直击政策、密考窗口、校际分化与风险底线，每条强制附原始 `[ID]`。
2. 择校分层决策组合
   - 按画像要求给出清晰可执行的冲/稳/保组合与排除项，关键依据附 `[ID]`。
3. Top 10 必须线下核实的冲突与高风险口径
   - 汇总最影响决策的 10 项口径冲突、存疑数据或时间陷阱，每项明确冲突双方（含证据层级）、风险后果、核实动作与 `[ID]`。
4. 未来 30 天执行路线图（P0 / P1 / P2）
   - 列出时间节点、核心动作、对应责任/准备材料及关键依据 `[ID]`。
   - **公私隔离与日期锚定**：未来 30 天执行路线图必须将**官方/目标校实质招录节点**与**机构商业课/付费诊断赛/宣讲活动**严格隔离——**严禁将商业卖课、付费诊断赛或未具名活动列入 P0/P1**；所有相对时间表述必须结合原断言播报日期换算为具体公历区间（如 `据12-08播报推算约12月下旬`）。{baseline_rule}

Stage 4 终审交叉校验铁律（违反任一条均视为审计失败）：
1. **Stage 3 ↔ Stage 1/2 强制反向交叉校验**：必须把 Stage 3 审计出的“合作校美颜/商业推课/单源专访”风险反向注入总报告结论与学校评估，严禁给 Stage 3 警示的商业专访校颁发 `官方口径` 背书（如 `校方宣讲口播` 不可等同官方政策）。
2. **严禁抹平 Stage 2 办学性质或收费冲突**：若 Stage 2 或官方锚点已标出某校存在公办/民办性质或收费冲突（如公办校却传高额择校费），严禁在未标注冲突的情况下前后矛盾地陈述，必须直列 Top 10 冲突。
3. **核心数字 `[ID]` 零脱落**：提炼关键结论、分数线、金额、比例、年限数字时，必须原样保留 Stage 1/2 中附带的原始 `[ID]`（或标注“官方锚点：...”），严禁为了行文简洁删掉数字后的 `[ID]`。
4. **行动路线图公私隔离与日期锚定**：严格执行模块 4 的 P0/P1 商业活动剔除与播报日期公历区间换算。

{_SHARED_STYLE_RULES}

---
{profile_block}{gt_block}{baseline_block}

---
## Stage 1 产出：趋势演变与30天行动清单

{stage1_text.strip()}

---
## Stage 2 产出：学校横向对比与冲突终审

{stage2_text.strip()}

---
## Stage 3 产出：主播立场与可信度审计

{stage3_text.strip()}
"""


def build_stage_prompts(
    overview_text: str,
    topics_text: str,
    school_batches: list[tuple[str, list[str]]],
    digests_text: str,
    *,
    profile_text: str = "",
    ground_truth_text: str = "",
    baseline_text: str = "",
    stage1_text: str = "",
    stage2_text: str = "",
    stage3_text: str = "",
) -> dict[str, Any]:
    """统一构建 4 个阶段的 Prompt 字典。"""
    total_batches = len(school_batches)
    stage2_prompts = [
        build_stage2_batch_prompt(
            batch_md,
            school_names,
            batch_index=idx + 1,
            total_batches=total_batches,
            ground_truth_text=ground_truth_text,
        )
        for idx, (batch_md, school_names) in enumerate(school_batches)
    ]
    return {
        "stage1": build_stage1_prompt(overview_text, topics_text, ground_truth_text=ground_truth_text),
        "stage2_batches": stage2_prompts,
        "stage3": build_stage3_prompt(digests_text),
        "stage4": build_stage4_prompt(
            stage1_text,
            stage2_text,
            stage3_text,
            profile_text=profile_text,
            ground_truth_text=ground_truth_text,
            baseline_text=baseline_text,
        ),
    }


def resolve_pack_dir(pack_dir_arg: str | None, root: Path = _ROOT) -> Path:
    """解析复盘包目录；未传时自动选取 `output/review_packs/` 下最新子目录。"""
    if pack_dir_arg:
        candidate = Path(pack_dir_arg)
        if not candidate.is_dir() and not candidate.is_absolute():
            candidate = root / pack_dir_arg
        if not candidate.is_dir():
            raise FileNotFoundError(f"Review pack directory not found: {pack_dir_arg}")
        return candidate.resolve()

    packs_root = root / "output" / "review_packs"
    if not packs_root.is_dir():
        raise FileNotFoundError(f"Review packs root not found: {packs_root}")
    subdirs = [p for p in packs_root.iterdir() if p.is_dir()]
    if not subdirs:
        raise FileNotFoundError(f"No review pack subdirectories found under: {packs_root}")
    subdirs.sort(key=lambda p: (p.name, p.stat().st_mtime), reverse=True)
    return subdirs[0].resolve()


def load_gateway_config(
    endpoint_arg: str | None,
    api_key_arg: str | None,
    config_path: Path | None = None,
) -> tuple[str, str]:
    """从 `config/user.json` 读取网关配置，并支持 CLI 参数覆盖。"""
    cfg_path = config_path or (_ROOT / "config" / "user.json")
    endpoint = DEFAULT_ENDPOINT
    api_key = ""
    if cfg_path.is_file():
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            asr = data.get("asr") or {}
            if asr.get("gemini_endpoint"):
                endpoint = str(asr["gemini_endpoint"]).strip()
            if asr.get("gemini_api_key"):
                api_key = str(asr["gemini_api_key"]).strip()
        except (OSError, json.JSONDecodeError):
            pass
    if endpoint_arg is not None and endpoint_arg.strip():
        endpoint = endpoint_arg.strip()
    if api_key_arg is not None and api_key_arg.strip():
        api_key = api_key_arg.strip()
    return endpoint, api_key


def _parse_fallbacks(raw: str) -> list[str]:
    return [item.strip() for item in (raw or "").split(",") if item.strip()]


def _resolve_existing_path(path_arg: str, root: Path = _ROOT) -> Path:
    candidate = Path(path_arg)
    if not candidate.exists() and not candidate.is_absolute():
        candidate = root / path_arg
    if not candidate.exists():
        raise FileNotFoundError(path_arg)
    return candidate.resolve()


def _load_ground_truth_input(
    gt_arg: str | None,
    pack_dir: Path,
    root: Path = _ROOT,
    *,
    no_ground_truth: bool = False,
) -> tuple[str, str]:
    """加载外部权威事实锚点；优先级：`--ground-truth` > `pack_dir/05_ground_truth.md` > `config/ground_truth_gz.md`。"""
    if no_ground_truth:
        return "", ""

    if gt_arg:
        resolved = _resolve_existing_path(gt_arg, root=root)
        if resolved.is_file():
            content = resolved.read_text(encoding="utf-8", errors="replace").strip()
            if not content:
                raise ValueError(f"Ground truth file is empty: {gt_arg}")
            return content, str(resolved)
        if resolved.is_dir():
            parts: list[str] = []
            for p in sorted(
                [f for f in resolved.iterdir() if f.is_file() and f.suffix.lower() in {".md", ".txt"}],
                key=lambda x: x.name,
            ):
                txt = p.read_text(encoding="utf-8", errors="replace").strip()
                if txt:
                    parts.append(f"### {p.name}\n\n{txt}")
            if not parts:
                raise ValueError(f"Ground truth directory contains no readable .md/.txt files: {gt_arg}")
            return "\n\n".join(parts), str(resolved)
        raise FileNotFoundError(gt_arg)

    pack_gt = pack_dir / "05_ground_truth.md"
    if pack_gt.is_file():
        content = pack_gt.read_text(encoding="utf-8", errors="replace").strip()
        if content:
            return content, str(pack_gt.resolve())

    default_gt = root / "config" / "ground_truth_gz.md"
    if default_gt.is_file():
        content = default_gt.read_text(encoding="utf-8", errors="replace").strip()
        if content:
            return content, str(default_gt.resolve())
    return "", ""


def _read_pack_file(pack_dir: Path, filename: str) -> str:
    fpath = pack_dir / filename
    if not fpath.is_file():
        return ""
    return fpath.read_text(encoding="utf-8", errors="replace")


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(path)


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    _atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


class _CallPacer:
    """仅在实际发起 LLM 调用之间插入礼貌间隔，跳过首个调用与缓存命中。"""

    def __init__(self, gap_seconds: float) -> None:
        self.gap_seconds = max(0.0, float(gap_seconds))
        self.calls_made = 0

    def before_call(self) -> None:
        if self.calls_made > 0 and self.gap_seconds > 0:
            time.sleep(self.gap_seconds)
        self.calls_made += 1


def _apply_citation_gate(
    text: str,
    valid_ids: set[str],
) -> tuple[str, list[str], list[str], bool]:
    check = validate_brief_citations(text, valid_ids)
    final_text = text
    if check.invalid_ids:
        final_text = append_citation_warning(text, check.invalid_ids)
    return final_text, list(check.cited_ids), list(check.invalid_ids), bool(check.citation_ok)


def compute_input_fingerprint(
    pack_dir: Path,
    *,
    profile_text: str = "",
    ground_truth_text: str = "",
    baseline_text: str = "",
    model: str = "",
    effort: str = "",
    synthesis_effort: str = "",
    schools_per_batch: int = 13,
) -> tuple[str, dict[str, str]]:
    """计算输入复盘包与运行配置的 SHA-256 指纹，用于缓存失效检测。"""
    pack_files_sha256: dict[str, str] = {}
    pack_path = Path(pack_dir)
    for fname in (*PACK_FILENAMES, *OPTIONAL_PACK_FILENAMES):
        fpath = pack_path / fname
        if fpath.is_file():
            pack_files_sha256[fname] = hashlib.sha256(fpath.read_bytes()).hexdigest()

    payload = {
        "pack_files_sha256": pack_files_sha256,
        "profile_sha256": hashlib.sha256(profile_text.encode("utf-8")).hexdigest(),
        "ground_truth_sha256": hashlib.sha256(ground_truth_text.encode("utf-8")).hexdigest(),
        "baseline_sha256": hashlib.sha256(baseline_text.encode("utf-8")).hexdigest(),
        "model": model,
        "effort": effort,
        "synthesis_effort": synthesis_effort,
        "schools_per_batch": int(schools_per_batch),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest(), pack_files_sha256


def validate_stage3_dates(text: str, digests_text: str) -> dict[str, Any]:
    """校验 Stage 3 输出中引用的场次日期是否真实存在于 `04_recent_digests.md`。"""
    valid_dates = set(re.findall(r"^##\s*(\d{4}-\d{2}-\d{2})\b", digests_text or "", flags=re.MULTILINE))
    cited_dates = list(dict.fromkeys(re.findall(r"\b(20\d{2}-\d{2}-\d{2})\b", text or "")))
    invalid_dates = [d for d in cited_dates if valid_dates and d not in valid_dates]
    if valid_dates:
        date_check_ok = len(cited_dates) > 0 and not invalid_dates
    else:
        date_check_ok = True
    return {
        "cited_dates": cited_dates,
        "invalid_dates": invalid_dates,
        "valid_dates_count": len(valid_dates),
        "date_check_ok": date_check_ok,
    }


def _append_stage3_date_warning(text: str, invalid_dates: list[str], valid_dates_count: int) -> str:
    if invalid_dates:
        detail = (
            f"以下引用日期未出现在输入单场要点标题中（共 {valid_dates_count} 场）："
            + "、".join(invalid_dates)
        )
    else:
        detail = f"未引用任何输入材料中的场次日期（共 {valid_dates_count} 场），无法核验场次溯源。"
    return (
        (text or "").rstrip()
        + "\n\n---\n\n"
        + "### ⚠ 场次日期溯源校验警示\n\n"
        + f"{detail}\n"
    )


def _run_llm_stage(
    *,
    stage_key: str,
    out_path: Path,
    prompt: str,
    cfg: LlmConfig,
    max_tokens: int,
    valid_ids: set[str],
    force: bool,
    pacer: _CallPacer,
) -> tuple[str, dict[str, Any]]:
    """执行单阶段生成或断点续跑加载，并运行引用校验闸门。"""
    if not force and out_path.is_file():
        cached_text = out_path.read_text(encoding="utf-8", errors="replace").strip()
        if cached_text:
            check = validate_brief_citations(cached_text, valid_ids)
            return cached_text, {
                "file": out_path.name,
                "status": "ok",
                "cached": True,
                "model": "cached",
                "switched_from": [],
                "elapsed_seconds": 0.0,
                "chars": len(cached_text),
                "cited_count": len(check.cited_ids),
                "invalid_ids": list(check.invalid_ids),
                "citation_ok": bool(check.citation_ok),
                "error": "",
            }

    pacer.before_call()
    t0 = time.monotonic()
    text, model_used, switched_from, err = _stream_complete(
        prompt,
        cfg,
        label=stage_key,
        max_tokens=max_tokens,
    )
    elapsed = round(time.monotonic() - t0, 2)

    if not (text or "").strip():
        return "", {
            "file": out_path.name,
            "status": "failed",
            "cached": False,
            "model": model_used,
            "switched_from": list(switched_from),
            "elapsed_seconds": elapsed,
            "chars": 0,
            "cited_count": 0,
            "invalid_ids": [],
            "citation_ok": False,
            "error": err or "empty_output",
        }

    final_text, cited_ids, invalid_ids, citation_ok = _apply_citation_gate(text.strip(), valid_ids)
    _atomic_write_text(out_path, final_text + "\n")
    return final_text, {
        "file": out_path.name,
        "status": "ok",
        "cached": False,
        "model": model_used,
        "switched_from": list(switched_from),
        "elapsed_seconds": elapsed,
        "chars": len(final_text),
        "cited_count": len(cited_ids),
        "invalid_ids": invalid_ids,
        "citation_ok": citation_ok,
        "error": err,
    }


def _merge_stage2_batches(batch_outputs: list[tuple[int, list[str], str]]) -> str:
    """将多批学校对比与冲突终审结果无损合成为单份 Markdown 报告。"""
    total_schools = sum(len(names) for _, names, _ in batch_outputs)
    lines: list[str] = [
        f"# 学校横向对比与冲突终审（共 {total_schools} 所 / {len(batch_outputs)} 批）",
        "",
    ]
    for batch_idx, names, body in batch_outputs:
        label = "、".join(names) if names else f"第 {batch_idx} 批"
        lines.append(f"## 第 {batch_idx} 批（{len(names)} 所：{label}）")
        lines.append("")
        lines.append(body.strip())
        lines.append("")
    return "\n".join(lines).strip()


def _append_batch_ownership_warning(
    text: str,
    cross_batch_ids: list[str],
    batch_idx: int,
) -> str:
    if not cross_batch_ids:
        return text
    ids = "、".join(f"[{i}]" for i in cross_batch_ids)
    return (
        (text or "").rstrip()
        + "\n\n---\n\n"
        + f"### ⚠ 第 {batch_idx} 批跨批次引用归属警示\n\n"
        + f"以下引用编号未出现在第 {batch_idx} 批输入材料中（属跨批串用或幻觉编号），相关陈述请勿采信：{ids}\n"
    )


def _run_stage2(
    *,
    out_dir: Path,
    out_path: Path,
    school_batches: list[tuple[str, list[str]]],
    cfg: LlmConfig,
    max_tokens: int,
    valid_ids: set[str],
    force: bool,
    pacer: _CallPacer,
    ground_truth_text: str = "",
) -> tuple[str, dict[str, Any]]:
    """执行 Stage 2（分批对比 + 批次引用归属闸门 + 缓存续跑 + 合并 + 引用终检）。"""
    gt_ids = (
        {m.group(1) for m in _ID_RE.finditer(ground_truth_text) if m.group(1) not in _PLACEHOLDER_GT_IDS}
        if ground_truth_text
        else set()
    )

    if not force and out_path.is_file():
        cached_text = out_path.read_text(encoding="utf-8", errors="replace").strip()
        if cached_text:
            check = validate_brief_citations(cached_text, valid_ids)
            cached_ownership_warnings: list[dict[str, Any]] = []
            for idx, (batch_md, _names) in enumerate(school_batches, start=1):
                batch_cache = out_dir / f"_stage2_batch{idx}.md"
                if batch_cache.is_file():
                    b_txt = batch_cache.read_text(encoding="utf-8", errors="replace").strip()
                    if b_txt:
                        b_valid = set(_ID_RE.findall(batch_md)) | gt_ids
                        b_chk = validate_brief_citations(b_txt, b_valid)
                        if b_chk.invalid_ids:
                            cached_ownership_warnings.append(
                                {"batch": idx, "cross_batch_ids": list(b_chk.invalid_ids)}
                            )
            return cached_text, {
                "file": out_path.name,
                "status": "ok",
                "cached": True,
                "model": "cached",
                "switched_from": [],
                "elapsed_seconds": 0.0,
                "chars": len(cached_text),
                "cited_count": len(check.cited_ids),
                "invalid_ids": list(check.invalid_ids),
                "citation_ok": bool(check.citation_ok),
                "batch_ownership_warnings": cached_ownership_warnings,
                "error": "",
            }

    if not school_batches:
        empty_md = "# 学校横向对比与冲突终审\n\n- 材料未提及任何学校章节。\n"
        _atomic_write_text(out_path, empty_md)
        return empty_md.strip(), {
            "file": out_path.name,
            "status": "ok",
            "cached": False,
            "model": "none",
            "switched_from": [],
            "elapsed_seconds": 0.0,
            "chars": len(empty_md.strip()),
            "cited_count": 0,
            "invalid_ids": [],
            "citation_ok": True,
            "batch_ownership_warnings": [],
            "error": "",
        }

    total_batches = len(school_batches)
    batch_outputs: list[tuple[int, list[str], str]] = []
    batch_ownership_warnings: list[dict[str, Any]] = []
    models_used: list[str] = []
    switched_all: list[str] = []
    elapsed_total = 0.0
    errors: list[str] = []

    for idx, (batch_md, school_names) in enumerate(school_batches, start=1):
        batch_valid_ids = set(_ID_RE.findall(batch_md)) | gt_ids
        batch_cache = out_dir / f"_stage2_batch{idx}.md"
        if not force and batch_cache.is_file():
            cached_batch = batch_cache.read_text(encoding="utf-8", errors="replace").strip()
            if cached_batch:
                batch_check = validate_brief_citations(cached_batch, batch_valid_ids)
                if batch_check.invalid_ids:
                    batch_ownership_warnings.append(
                        {"batch": idx, "cross_batch_ids": list(batch_check.invalid_ids)}
                    )
                    if "跨批次引用归属警示" not in cached_batch:
                        cached_batch = _append_batch_ownership_warning(
                            cached_batch, list(batch_check.invalid_ids), idx
                        )
                        _atomic_write_text(batch_cache, cached_batch + "\n")
                batch_outputs.append((idx, school_names, cached_batch))
                if "cached" not in models_used:
                    models_used.append("cached")
                continue

        prompt = build_stage2_batch_prompt(
            batch_md,
            school_names,
            batch_index=idx,
            total_batches=total_batches,
            ground_truth_text=ground_truth_text,
        )
        pacer.before_call()
        t0 = time.monotonic()
        text, model_used, switched_from, err = _stream_complete(
            prompt,
            cfg,
            label=f"stage2_batch{idx}",
            max_tokens=max_tokens,
        )
        elapsed_total += time.monotonic() - t0
        switched_all.extend(switched_from)

        if not (text or "").strip():
            errors.append(f"batch{idx}:{err or 'empty_output'}")
            continue

        cleaned_batch = text.strip()
        batch_check = validate_brief_citations(cleaned_batch, batch_valid_ids)
        if batch_check.invalid_ids:
            batch_ownership_warnings.append(
                {"batch": idx, "cross_batch_ids": list(batch_check.invalid_ids)}
            )
            cleaned_batch = _append_batch_ownership_warning(
                cleaned_batch, list(batch_check.invalid_ids), idx
            )
        _atomic_write_text(batch_cache, cleaned_batch + "\n")
        batch_outputs.append((idx, school_names, cleaned_batch))
        if model_used and model_used not in models_used:
            models_used.append(model_used)
        if err:
            errors.append(f"batch{idx}:{err}")

    if len(batch_outputs) != total_batches:
        return "", {
            "file": out_path.name,
            "status": "failed",
            "cached": False,
            "model": ", ".join(models_used),
            "switched_from": switched_all,
            "elapsed_seconds": round(elapsed_total, 2),
            "chars": 0,
            "cited_count": 0,
            "invalid_ids": [],
            "citation_ok": False,
            "batch_ownership_warnings": batch_ownership_warnings,
            "error": "; ".join(errors) or "stage2_incomplete_batches",
        }

    merged = _merge_stage2_batches(batch_outputs)
    final_text, cited_ids, invalid_ids, citation_ok = _apply_citation_gate(merged, valid_ids)
    _atomic_write_text(out_path, final_text + "\n")
    return final_text, {
        "file": out_path.name,
        "status": "ok",
        "cached": False,
        "model": ", ".join(models_used) if models_used else cfg.model,
        "switched_from": switched_all,
        "elapsed_seconds": round(elapsed_total, 2),
        "chars": len(final_text),
        "cited_count": len(cited_ids),
        "invalid_ids": invalid_ids,
        "citation_ok": citation_ok,
        "batch_ownership_warnings": batch_ownership_warnings,
        "error": "; ".join(errors),
    }


def _print_dry_run(
    *,
    pack_dir: Path,
    out_dir: Path,
    valid_ids: set[str],
    overview_text: str,
    topics_text: str,
    school_batches: list[tuple[str, list[str]]],
    digests_text: str,
    profile_text: str,
    ground_truth_text: str,
    baseline_text: str,
    args: argparse.Namespace,
) -> None:
    s1_prompt = build_stage1_prompt(overview_text, topics_text, ground_truth_text=ground_truth_text)
    s2_prompts = [
        build_stage2_batch_prompt(
            b_md,
            names,
            batch_index=i + 1,
            total_batches=len(school_batches),
            ground_truth_text=ground_truth_text,
        )
        for i, (b_md, names) in enumerate(school_batches)
    ]
    s3_prompt = build_stage3_prompt(digests_text)

    print(f"[DRY-RUN] pack_dir  : {pack_dir}")
    print(f"[DRY-RUN] out_dir   : {out_dir}")
    print(f"[DRY-RUN] valid_ids : {len(valid_ids)}")
    print(f"[DRY-RUN] model     : {args.model} (fallbacks: {args.fallbacks})")
    print(f"[DRY-RUN] effort    : pass1-3={args.effort}, pass4={args.synthesis_effort}, max_tokens={args.max_tokens}")
    print(f"[DRY-RUN] profile   : {'loaded (' + str(len(profile_text)) + ' chars)' if profile_text else 'none (3-tier universal)'}")
    print(f"[DRY-RUN] ground_gt : {'loaded (' + str(len(ground_truth_text)) + ' chars)' if ground_truth_text else 'none'}")
    print(f"[DRY-RUN] baseline  : {'loaded (' + str(len(baseline_text)) + ' chars)' if baseline_text else 'none'}")
    print("")
    print(f"{'Stage':<18} {'Output File':<34} {'Input Chars':>12} {'Est Tokens':>11} {'Detail'}")
    print("-" * 92)
    print(
        f"{'stage1':<18} {STAGE_OUTPUT_FILES['stage1']:<34} "
        f"{len(s1_prompt):>12,} {estimate_tokens(s1_prompt):>11,} overview+topics"
    )
    for i, (p_txt, (_, names)) in enumerate(zip(s2_prompts, school_batches), start=1):
        print(
            f"{f'stage2_batch{i}':<18} {f'_stage2_batch{i}.md -> merge':<34} "
            f"{len(p_txt):>12,} {estimate_tokens(p_txt):>11,} {len(names)} schools"
        )
    if not s2_prompts:
        print(f"{'stage2':<18} {STAGE_OUTPUT_FILES['stage2']:<34} {0:>12,} {0:>11,} 0 schools")
    print(
        f"{'stage3':<18} {STAGE_OUTPUT_FILES['stage3']:<34} "
        f"{len(s3_prompt):>12,} {estimate_tokens(s3_prompt):>11,} digests"
    )
    print(
        f"{'stage4':<18} {STAGE_OUTPUT_FILES['stage4']:<34} "
        f"{'depends':>12} {'depends':>11} stage1+2+3+profile"
    )


def _print_summary_table(stages_meta: dict[str, dict[str, Any]], out_dir: Path) -> None:
    print("")
    print(f"Deep review outputs -> {out_dir}")
    print(
        f"{'File':<34} {'Status':<8} {'Cached':<7} {'Chars':>8} "
        f"{'Elapsed':>8} {'Cited':>6} {'Gate':<13} {'Model'}"
    )
    print("-" * 109)
    for key in ("stage1", "stage2", "stage3", "stage4"):
        info = stages_meta.get(key) or {}
        if info.get("status") != "ok":
            gate = "FAIL"
        elif info.get("gate_type") == "date_check":
            gate = (
                f"DATE-OK({info.get('cited_dates_count', 0)})"
                if info.get("citation_ok")
                else f"DATE-WARN({len(info.get('invalid_dates') or [])})"
            )
        else:
            gate = "PASS" if info.get("citation_ok") else f"WARN({len(info.get('invalid_ids') or [])})"
        print(
            f"{str(info.get('file') or STAGE_OUTPUT_FILES[key]):<34} "
            f"{str(info.get('status') or 'missing'):<8} "
            f"{str(bool(info.get('cached'))):<7} "
            f"{int(info.get('chars') or 0):>8,} "
            f"{float(info.get('elapsed_seconds') or 0.0):>7.1f}s "
            f"{int(info.get('cited_count') or 0):>6} "
            f"{gate:<13} "
            f"{str(info.get('model') or '')}"
        )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run local 4-stage Hydrogen deep-review pipeline on an exported review pack.",
    )
    parser.add_argument("--pack-dir", default=None, help="Path to review pack directory (default: latest under output/review_packs/).")
    parser.add_argument(
        "--out",
        default=None,
        help="Output directory (default: output/deep_reviews/<YYYY-MM-DD>).",
    )
    parser.add_argument("--profile", default=None, help="Optional family/child profile .md/.txt path for Stage 4.")
    parser.add_argument(
        "--ground-truth",
        default=None,
        help="Optional external official ground-truth file or directory (auto-detects pack_dir/05_ground_truth.md or config/ground_truth_gz.md if omitted).",
    )
    parser.add_argument(
        "--no-ground-truth",
        action="store_true",
        help="Disable ground-truth loading and config/ground_truth_gz.md auto-detection.",
    )
    parser.add_argument(
        "--baseline",
        default=None,
        help="Optional prior verified report .md path for Stage 4 rolling delta synthesis.",
    )
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Primary model (default: {DEFAULT_MODEL}).")
    parser.add_argument("--fallbacks", default=DEFAULT_FALLBACKS, help="Comma-separated fallback models.")
    parser.add_argument("--effort", default="low", help="Reasoning effort for Stage 1-3 (default: low).")
    parser.add_argument("--synthesis-effort", default="medium", help="Reasoning effort for Stage 4 (default: medium).")
    parser.add_argument("--max-tokens", type=int, default=24000, help="Max tokens per completion (default: 24000).")
    parser.add_argument("--endpoint", default=None, help="Override LLM chat completions endpoint.")
    parser.add_argument("--api-key", default=None, help="Override LLM API key.")
    parser.add_argument("--gap-seconds", type=float, default=3.0, help="Sleep seconds between LLM calls (default: 3.0).")
    parser.add_argument("--schools-per-batch", type=int, default=13, help="Max schools per Stage 2 batch (default: 13).")
    parser.add_argument("--force", action="store_true", help="Re-run stages even if output files already exist.")
    parser.add_argument("--dry-run", action="store_true", help="Print stage plan, size estimates, and valid_ids count without calling LLM.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        pack_dir = resolve_pack_dir(args.pack_dir)
    except FileNotFoundError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2

    today_str = datetime.now().strftime("%Y-%m-%d")
    out_dir = Path(args.out) if args.out else (_ROOT / "output" / "deep_reviews" / today_str)
    if not out_dir.is_absolute():
        out_dir = (_ROOT / out_dir).resolve()

    profile_text = ""
    profile_path_str = ""
    if args.profile:
        p_path = Path(args.profile)
        if not p_path.is_file() and not p_path.is_absolute():
            p_path = _ROOT / args.profile
        if not p_path.is_file():
            print(f"[ERROR] Profile file not found: {args.profile}", file=sys.stderr)
            return 2
        profile_path_str = str(p_path.resolve())
        profile_text = p_path.read_text(encoding="utf-8", errors="replace")

    try:
        ground_truth_text, ground_truth_path_str = _load_ground_truth_input(
            args.ground_truth,
            pack_dir,
            no_ground_truth=args.no_ground_truth,
        )
    except (FileNotFoundError, ValueError) as exc:
        print(f"[ERROR] Invalid ground truth path: {exc}", file=sys.stderr)
        return 2

    baseline_text = ""
    baseline_path_str = ""
    if args.baseline:
        try:
            b_path = _resolve_existing_path(args.baseline)
        except FileNotFoundError:
            print(f"[ERROR] Baseline file not found: {args.baseline}", file=sys.stderr)
            return 2
        if not b_path.is_file():
            print(f"[ERROR] Baseline path is not a file: {args.baseline}", file=sys.stderr)
            return 2
        raw_baseline = b_path.read_text(encoding="utf-8", errors="replace").strip()
        if not raw_baseline:
            print(f"[ERROR] Baseline file is empty: {args.baseline}", file=sys.stderr)
            return 2
        baseline_text = strip_citation_ids(raw_baseline).strip()
        baseline_path_str = str(b_path)

    overview_text = _read_pack_file(pack_dir, "01_overview_and_briefs.md")
    schools_text = _read_pack_file(pack_dir, "02_schools_pack.md")
    topics_text = _read_pack_file(pack_dir, "03_topics_pack.md")
    digests_text = _read_pack_file(pack_dir, "04_recent_digests.md")

    valid_ids = extract_pack_ids(
        pack_dir,
        include_ground_truth=(not args.no_ground_truth) and (not bool(args.ground_truth)),
    )
    if ground_truth_text:
        for match in _ID_RE.finditer(ground_truth_text):
            cid = match.group(1)
            if cid not in _PLACEHOLDER_GT_IDS:
                valid_ids.add(cid)
    school_batches = split_schools_markdown(schools_text, per_batch=args.schools_per_batch)

    if args.dry_run:
        _print_dry_run(
            pack_dir=pack_dir,
            out_dir=out_dir,
            valid_ids=valid_ids,
            overview_text=overview_text,
            topics_text=topics_text,
            school_batches=school_batches,
            digests_text=digests_text,
            profile_text=profile_text,
            ground_truth_text=ground_truth_text,
            baseline_text=baseline_text,
            args=args,
        )
        return 0

    endpoint, api_key = load_gateway_config(args.endpoint, args.api_key)
    fallbacks = _parse_fallbacks(args.fallbacks)
    cfg_pass13 = LlmConfig(
        endpoint=endpoint,
        api_key=api_key,
        model=args.model,
        effort=args.effort,
        fallback_models=fallbacks,
        auto_switch=True,
    )
    cfg_pass4 = LlmConfig(
        endpoint=endpoint,
        api_key=api_key,
        model=args.model,
        effort=args.synthesis_effort,
        fallback_models=fallbacks,
        auto_switch=True,
    )

    out_dir.mkdir(parents=True, exist_ok=True)
    input_fingerprint, pack_files_sha256 = compute_input_fingerprint(
        pack_dir,
        profile_text=profile_text,
        ground_truth_text=ground_truth_text,
        baseline_text=baseline_text,
        model=args.model,
        effort=args.effort,
        synthesis_effort=args.synthesis_effort,
        schools_per_batch=args.schools_per_batch,
    )

    effective_force = bool(args.force)
    if not effective_force:
        has_stage_outputs = any((out_dir / fname).is_file() for fname in STAGE_OUTPUT_FILES.values()) or any(
            out_dir.glob("_stage2_batch*.md")
        )
        if has_stage_outputs:
            meta_path = out_dir / "audit_meta.json"
            old_fp = ""
            if meta_path.is_file():
                try:
                    old_meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    if isinstance(old_meta, dict):
                        old_fp = str(old_meta.get("input_fingerprint") or "")
                except (OSError, json.JSONDecodeError):
                    old_fp = ""
            if old_fp != input_fingerprint:
                effective_force = True
                print("[INFO] Input pack or config fingerprint changed; invalidating stale cache and re-running.")

    pacer = _CallPacer(args.gap_seconds)
    stages_meta: dict[str, dict[str, Any]] = {}

    s1_text, s1_meta = _run_llm_stage(
        stage_key="stage1",
        out_path=out_dir / STAGE_OUTPUT_FILES["stage1"],
        prompt=build_stage1_prompt(overview_text, topics_text, ground_truth_text=ground_truth_text),
        cfg=cfg_pass13,
        max_tokens=args.max_tokens,
        valid_ids=valid_ids,
        force=effective_force,
        pacer=pacer,
    )
    stages_meta["stage1"] = s1_meta

    s2_text, s2_meta = _run_stage2(
        out_dir=out_dir,
        out_path=out_dir / STAGE_OUTPUT_FILES["stage2"],
        school_batches=school_batches,
        cfg=cfg_pass13,
        max_tokens=args.max_tokens,
        valid_ids=valid_ids,
        force=effective_force,
        pacer=pacer,
        ground_truth_text=ground_truth_text,
    )
    stages_meta["stage2"] = s2_meta

    s3_text, s3_meta = _run_llm_stage(
        stage_key="stage3",
        out_path=out_dir / STAGE_OUTPUT_FILES["stage3"],
        prompt=build_stage3_prompt(digests_text),
        cfg=cfg_pass13,
        max_tokens=args.max_tokens,
        valid_ids=valid_ids,
        force=effective_force,
        pacer=pacer,
    )
    if s3_meta.get("status") == "ok" and s3_text:
        date_info = validate_stage3_dates(s3_text, digests_text)
        if not date_info["date_check_ok"] and "场次日期溯源校验警示" not in s3_text:
            s3_text = _append_stage3_date_warning(
                s3_text,
                date_info["invalid_dates"],
                date_info["valid_dates_count"],
            )
            _atomic_write_text(out_dir / STAGE_OUTPUT_FILES["stage3"], s3_text + "\n")
            s3_meta["chars"] = len(s3_text)
        s3_meta["gate_type"] = "date_check"
        s3_meta["cited_dates_count"] = len(date_info["cited_dates"])
        s3_meta["invalid_dates"] = list(date_info["invalid_dates"])
        s3_meta["date_check_ok"] = bool(date_info["date_check_ok"])
        s3_meta["citation_ok"] = bool(s3_meta.get("citation_ok") and date_info["date_check_ok"])
    stages_meta["stage3"] = s3_meta

    if s1_text and s2_text and s3_text:
        s4_prompt = build_stage4_prompt(
            s1_text,
            s2_text,
            s3_text,
            profile_text=profile_text,
            ground_truth_text=ground_truth_text,
            baseline_text=baseline_text,
        )
        _s4_text, s4_meta = _run_llm_stage(
            stage_key="stage4",
            out_path=out_dir / STAGE_OUTPUT_FILES["stage4"],
            prompt=s4_prompt,
            cfg=cfg_pass4,
            max_tokens=args.max_tokens,
            valid_ids=valid_ids,
            force=effective_force,
            pacer=pacer,
        )
        stages_meta["stage4"] = s4_meta
    else:
        missing = [k for k, txt in (("stage1", s1_text), ("stage2", s2_text), ("stage3", s3_text)) if not txt]
        stages_meta["stage4"] = {
            "file": STAGE_OUTPUT_FILES["stage4"],
            "status": "failed",
            "cached": False,
            "model": "",
            "switched_from": [],
            "elapsed_seconds": 0.0,
            "chars": 0,
            "cited_count": 0,
            "invalid_ids": [],
            "citation_ok": False,
            "error": f"prerequisite_stage_failed:{','.join(missing)}",
        }

    audit_meta = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "pack_dir": str(pack_dir),
        "out_dir": str(out_dir),
        "input_fingerprint": input_fingerprint,
        "pack_files_sha256": pack_files_sha256,
        "profile": profile_path_str,
        "ground_truth": ground_truth_path_str,
        "baseline": baseline_path_str,
        "valid_ids_count": len(valid_ids),
        "model_config": {
            "model": args.model,
            "fallbacks": fallbacks,
            "effort": args.effort,
            "synthesis_effort": args.synthesis_effort,
            "max_tokens": args.max_tokens,
            "endpoint": endpoint,
            "schools_per_batch": args.schools_per_batch,
            "gap_seconds": args.gap_seconds,
        },
        "stages": stages_meta,
    }
    _atomic_write_json(out_dir / "audit_meta.json", audit_meta)
    _print_summary_table(stages_meta, out_dir)

    any_failed = any(info.get("status") != "ok" for info in stages_meta.values())
    return 1 if any_failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
