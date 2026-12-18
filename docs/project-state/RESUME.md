---
updated: 2026-12-18T23:45:00+08:00
session: S-20261218
project_version: v0.6.4
status: active
evidence_level: verified
---

# Resume Card

> 一分钟确认当前契约，再按证据继续工作。历史细节见 `Handover Book.md` 与日复盘。

## Current Contract

- **本轮补充（S-20261218，`v0.6.2→v0.6.4`，提交 `ffd3322`、`f975c90` + Alma 7 项审查全收口，NAS `v0.6.4` 已三层验收）**：
  ① **上游 `wxlive/insights/` 零碰撞、边界收口与安全归档**：`天执` 前缀 `TZX→TZ`、`stable_prefix()` 强制字母开头 + 6 位 SHA-1（消除 `E067C` 碰撞与数字前缀盲区）；`check_full_row()` 增加 `claim` 级 `exclude` 拦截并校正 `白省/省实永平`、`广外/广外外校`、`白雅/云雅`、`执信/执信智慧城` 边界；新增 `校方宣讲口播` 层级，在零 LLM `no_fetch` 中按整场单一未命中官方词学校自动覆盖 `school + topic` 双轴降格；`service.py` 孤立 `.md` 清理改为带空渲染守卫的安全归档至 `insights/_archived/`（不入导出 ZIP）；
  ② **本地 Hydrogen 4 阶段深度复盘流水线与 SSOT 加固**（`scripts/export_review_pack.py` + `scripts/run_deep_review.py` + `config/ground_truth_gz.md`）：总览偏题过滤按 `场 / 条` 双计并配算术恒等式单测；导出侧直接复用 `profile.py` 消除双写漂移；历史简报与 `--baseline` 剥离旧 `[ID]`；断点续跑绑定 `input_fingerprint` SHA-256 防同日静默复用旧结果；Stage 2 增加逐批归属校验、Stage 3 升级为真实 `DATE-OK` 场次日期校验、Stage 4 默认 `medium` 推理并强约束 P0/P1 商业隔离与公历锚定；`config/ground_truth_gz.md` 补齐 `穗教规字〔2025〕1号`、发布日、官方直达入口与强制复核周期；
  ③ **真库与全量测试验收**：本地全量 `1,060 passed`；NAS `v0.6.4` 三层验收全绿（`60/60` 场零成本 `no_fetch` 重算、`verify ok=True, bad=0`、4,313 条断言、19 条 `校方宣讲口播`、0 重复/数字前缀、`_archived` 零泄漏）；四件套文档同步完毕（复盘：`docs/daily__pipeline_reviews/2026-12-18-retro.md`）。

- **本轮补充（S-20261215 晚，主表 `09-WeChat_analysis@3dd34c3` + 14 仓 `861dbe4` / `4b35af3`，NAS 镜像 `c74e09550116`）**：
  ① **词表升至 v6 并单向同步**：基于 52 场全库 56,964 句零误伤核验，在 `09-WeChat_analysis/lexicon/xsc.json` 新增 **24 条**校名同音错形（`黄华路`/`白省`/`南沙朝阳`/`白云华新`/`京师`/`番雅`/`执鸿`/`天河华实`/`万胜围`/`军纪` 家族，门禁 Gate3 拦下与 `花广金狮` 撞子串的 `金狮` 并移入 `_待确认`）、**7 处**单校区合法简称（`荔广`/`名德`/`明德`/`绿翠`/`云英`/`军校`/`军纪`/`万胜围`）与 **7 项**待确认隔离；通过 `sync_lexicon.py` 4 项门禁（09 仓 34 passed、14 仓 224 passed）后单向同步并上线；
  ② **历史失败纠错批补跑 + `refix_failed_job` 三项加固**：先修掉 `refix_failed_job` 中 `raw_text=None` 不留底原文、单批变化数覆写整场累计 `changed_count`、以及补跑漏跑 `lexicon.correct_text` 的问题；实测补跑后又抓出 `compose_md/normalize_digest` 改写老要点括号导致 12-01/12-04 7 个 insights 块缓存哈希失配的连锁反应，立即修为按标题边界逐字节保留旧摘要（`4b35af3`，补回归测试 66 passed）。**实库补跑结果**：全库 5 场共 6 个失败纠错批中 **5/6 恢复、4/5 场转 `ok`**（`11-30` +26、`12-02` +20、`12-04` +15、`12-09` +18、`12-01` batch 31 +26；仅 `12-01` batch 28 因 780 字密集短句触发 `group/deepseek` 39≠40 与 32000 token 思考截断仍为 `partial`）；
  ③ **全库最终验收态**：精准补抽 12-01/12-04 失配块并跑完 `verify-all`：**52/52 场完整、229/229 块、204 校 / 7 专题 / 3954 条断言 / 687 招生节点 / 0 问题**；`entity_review.md` 中原先 6 个高频简称（`荔广`16/`绿翠`9/`名德`9/`云英`7/`军校`7/`明德`6）已全部吸收消失（总待复核 95→93）；`latest_brief.md` 已刷新为 `mode=ai`（`group/deepseek`、引用校验通过）。

- **本轮（S-20261215，提交 `2936089` + `c5e3564` + `0980315`，已推 `main` 并上线 NAS 镜像 `c95902cf2b0d`）**：近 7 天（12-09~12-15，10 场）NAS 日志与文稿质量复盘后，完成「单场整理深化 + 自动复盘简报 + 跨场 Ask 问答」全链路闭环：
  ① **单场整理与防误报**（`postprocess.py` / `digestcheck.py` / `nas_runner.py` / `server.py`）：`build_digest` 约束实体口径并新增确定性清洗（别名归一、重复合并、`vs` 拆分、词表外标 `（转写待核）`、存疑点 ≤10 条），要求关键条目保留原文 `[MM:SS]` 时间戳与结论-条件-依据结构；`digestcheck` 支持中文数字/万单位数值比对（两个半→2.5、两百→200、一万五→1.5万）、模型列式推导单列 `derived_numbers`、剥离时间戳字面量防误报，保留 `700.12` 拼接硬失败；`fix_errors` / `suggest_title_parts` 切 SSE 流式（STALL 判据）+ 失败写 job log；新增 `refix_failed_batches` 与 `/api/jobs/{id}/refix` 轻量补跑失败批；
  ② **档案页可读性升级**（`insights/profile.py`）：0 LLM 新增顶部「近期动态（近 14 天 / 最近 3 场，最多 8 条）」，「说法变化时间线」升级为倒序 + 日期 + 频道 + 代表性断言摘要；
  ③ **自动复盘简报层**（新增 `insights/brief.py`，接线 `service.py` / `views.py` / `cli.py` / `server.py`）：0 LLM 确定性骨架保底 + AI 综合简报（流式 + 备用模型切换 + `BRIEF_MAX_TOKENS=16000` + `[ID]` 强校验且不误判 `[12-15]` 日期，取消构建时跳过 LLM），落盘 `latest_brief.md` / `briefs/YYYY-MM-DD.md` / `brief_meta.json`，四点闭环接入 `_QUICK_DOCS`、`INDEX.md`、`export_zip()`、`/api/insights/brief`、CLI `brief` 与 Web 按钮；
  ④ **跨场 Ask 问答**（新增 `insights/ask.py`，接线 `service.py` / `cli.py` / `server.py`）：基于 `all_assertions.jsonl` + `EntityResolver` 零向量库两阶段检索（实体/别名/属性/关键词/新鲜度/场次多样性），无匹配短路不编造，流式综合回答（`max_tokens=12000`）+ `[ID]` 校验 + 失败降级证据清单，接入 `/api/insights/ask`、CLI `ask` 与 Web 问答框。
  **三层真库验收**：本地全量 1003 passed + 加固后定向 224 passed；容器 11 文件 SHA-256 100% 匹配、`/api/health` 200；真库 `digestcheck` 三场假阳性归零（12-07 `5→0` 且 `14000/7.5/9800` 归 `derived_numbers`、12-10 `1→0`、12-11 `3→0`）且 12-02 `700.12` 拼接硬失败仍在；`build-all --no-fetch` + `verify-all` 通过（**52 场 / 205 校 / 7 专题 / 3893 断言 / 685 动作 / 0 异常**）；实测 `insights brief` 一枪走 `group/deepseek` 出 AI 简报（+178 条、引用校验通过）、`insights ask` 带 `[ID]` 与 quote 作答、`POST /api/insights/ask` 200、Web 读取与 ZIP 导出（224 文件含简报三件套）全闭环；流式 `/api/jobs/20261215_093125_1bb622/auto-title` 200 补齐标题为 `2026-12-15 老胡侃升学 - 广州小升初密考择校分班答疑`。设计文档：`docs/文稿整理与跨场复盘闭环设计-2026-12-15.md`；复盘：`docs/daily__pipeline_reviews/2026-12-15-log-review.md`。

- **上轮（S-20261212，提交 `00a807c` + `080aa18`，已推 `main` 并上线 NAS 镜像 `d6cd10e51830`）**：复盘审查 2026-12-11 Alma 会话 `mxiabl43x9skgyxs4tj` 的 14 个提交（`79dfb6a..c2bf6ac`），修掉 7 处可复现边界漏洞：
  ① `verify.relocate_quote`：单候选补齐最低语义重叠（有数字 ≥0.15 / 无数字 ≥0.35）与数字/小数点边界匹配（拦截 `"3"` 误中 `"2023"` / `"3.5万"`），防止无数字幻觉被伪造合法引用；
  ② `extract.extract_session_full`：先将原始 `r.rows` 写入 `chunks/*.json` 缓存，再对副本执行重锚定，保障原始 LLM 输出不被原地污染；声明 `FullSessionResult.quote_relocated` 并写入 `meta`（CLI/Service 对称），移除死常量 `SWITCH_TIMEOUT_SECONDS`；
  ③ `verify._shares_name_core` / `check_full_row`：禁止纯行政区/通用前缀单独命中主干，且 `entity_raw` 若命中**目录快照内**（`curated_keys()`）其他明确学校则拒收（堵住 `广州六中`→`二中`、`天河外国语`→`天河中学` 等跨校串台，同时避免 `allow_dynamic=True` 动态注册缩写引起顺序漂移）；
  ④ `postprocess._complete_multi` / `_call_stream`：空正文+`length` 立即退出不再白发续写，兼容 `delta.reasoning_content`，累加思考字数，`timeout_budget` 标记 `truncated=True`；
  ⑤ `service.py` / `profile.py` / `server.py`：`entity_review.md` 接入 `_QUICK_DOCS` 与 `export_zip()`、归零自动清理旧文件、前端撤销裁决改传稳定 `identity` 并处理 `ambiguous`/`deleted=false`；补齐 `allow_dynamic=True` 目录快照回归测试。
  **线上实测验收**：全量 950 passed（补测顺序无关用例后 `verify+extract` 54 passed）；容器 7 文件 SHA-256 100% 一致，Web/ZIP 均可读 `entity_review.md`；零成本 `--no-fetch` 重算拦截 29 条低重叠重锚定（`293 → 264`）与 9 条跨校/通用前缀别名（`24 → 15`），终态 **49/49 场完整、217/217 块、3632 条断言、163 丢弃、83 待复核实体、`verify-all` 0 问题**。

- **上轮（S-20261211，`79dfb6a..c2bf6ac`，已推 `main` 并上线 NAS）**：修复 insights 四项架构缺陷（重算缺块保护、裁决绑定稳定身份、设置三探测按钮去副作用、HTTP 400 + `model_not_found` 精确切备用），并完成流式改造（SSE + `STREAM_STALL_SECONDS=60` + `FULL_MAX_TOKENS=24000` + `llm_empty_content` 显式报错）、数字整段复核、`--no-fetch` 解耦模型名过滤与 `anchor.chunk` 补齐。线上终态 **49/49 场完整、217/217 块覆盖、3668 条断言、0 健康问题、84 待复核实体**。复盘：`docs/daily__pipeline_reviews/2026-12-11-insights-fixes.md` 与 `2026-12-11-retro.md`。

- **仍留待办**：`meta.digest_quality` 未进 insights（要点若真截断无法自动发现）；84 个待复核实体人工定表（`entity_review.md`）；模型选择（deepseek vs hydrogen 成本/配额决策）。

- **本轮（S-20261209，全量 815 passed / 82s）**：跨场实体档案 `wxlive/insights/` 落地。
  三层职责：`blocks.py` 按实体筛段落块（先筛再喂，整份要点直接喂时 7 场只出 12 条，
  筛块后 22 场出 55 条）；`extract.py` 抽取断言（quote 必须逐字命中且含实体名）；
  `profile.py` 生成档案（**不调 LLM**）。入口 `python -m wxlive.insights`，
  NAS 上 `python3 -m wxlive.insights build --all --data-dir docker/data`，不需重建容器。

- **本轮堵住的三个静默丢失**（都是「看起来成功」型缺陷）：
  ① 历史产物逐字稿在前，按标题截断会整份丢要点 → 统一走 `mdview.split_md`；
  ② 网关 502 的失败场次被当「已完成」缓存 → `parse_errors`/`truncated_chunks` 不命中缓存；
  ③ 断言未盖 session → 43 条算成 1 场、跨场去重误删 → 落盘强制盖戳。

- **网关实测（2026-12-09，结论已固化到 docs/跨场实体档案-设计.md §7）**：
  并发 2 以上大量 502；**同一块单独请求 200、连着发三块全 502** → 是时间窗口不是内容；
  多轮补跑不留间隔等于没补跑。当前对策：`--workers 1` + 块间 2s + 轮间 60s +
  块压到 2500 字 / max_tokens 2000 + 截断 JSON 逐级回退。
  **仍有 4 场（华实）/ 10 场（天省）部分块失败**，全部记进 `report.not_fetched_sessions`，
  不当作已完成；失败场次不命中缓存，网关稳定后重跑会自动补齐。

- **日常用法**：`python -m wxlive.insights build --all --no-fetch` 秒级重算档案，
  不调 LLM。全量重抽才用不带 `--no-fetch` 的命令。

- **真实构建结果**：华实 19 场 / 57 条断言；天省 15 场 / 43 条；`verify` 两实体 0 问题。

- **本轮（S-20261206，全量 804 passed / 82.8s）**：最近一周（11-30~12-04）17 场真实任务复盘，
  修掉两类「判据算出来却没落到字段」的问题，并把静音阈值从 40s 放宽到 120s：
  ① `truncated` 不再只由 `stop_reason` 决定，改为跟随 `end_verdict`
     （farewell → False；silence_timeout/watchdog + 末句未道别 → True）——
     此前 9 场末句是「拜拜」的任务一直挂「录音可能不完整」。
  ② `20261204_190756_244f0f` 在正文中间被 46s 静音切断，28 分钟后同场直播才重录
     （`20261204_193852_356e35` 开头直接续讲）→ 默认阈值 120s，且静音收尾也要判末句。
  另：道别词补「到这里/早点休息/晚安」，末句连续 ASR 碎片（如 `The.` / `。`）均回退跳过；
  `jobmeta.plan_repairs()` 有逐字稿时始终按新判据重算；`user_stop` 补持久化；
  摘要标题规整（丢模型自带 H1、去 prompt 括号说明）；短稿不再报「长度比异常」；
  新增 `scripts/repair_job_meta.py`（历史回填 61 条，已执行 + 重启）与
  `scripts/mine_corrections.py`；compose 加日志轮转，根目录新增 `.dockerignore`
  把构建上下文从 1.6 GB 降到 237 KB。已合入 `main`，镜像 `1f0eecd070a1`，健康检查 200。

- **凌晨评估（S-20261206-am，无代码改动）**：评估是否引入 **WhisperX**，结论 **不引入**。
  600s 真实直播录音四方案同台（同音频同切片）：
  SenseVoice(生产) 汉字 3393 / 繁体 0 / 标点 328 / 131 句 / **RTF 0.087** / **239 MB**；
  WhisperX-small 3155 / 260 / **0** / 28 / 0.582 / 824 MB；
  WhisperX-large-v3 3247 / 210 / **0** / 28 / **1.748** / **3.26 GB**。
  **准确率其实相当**（繁转简后 CER 0.084，而 SenseVoice↔Gemini 两个独立引擎互差 0.067），
  但 **0 标点 + 20 倍耗时 + 13.6 倍体积** 使它在现有下游（按行纠错/按句摘要）不可用。
  两个卖点均不成立：词级时间戳 **SenseVoice 原生就有**（逐字差 <0.1s，且产物
  `ts_source` 全 `exact` 1273/1273，而 Gemini 路径全是 `estimated`）；说话人分离本项目不需要。
  详见 `docs/ASR对比-WhisperX-vs-SenseVoice-2026-12-06.md`。
  **两条新增判据**：① 不能用 60s 分桶字数推断漏段（对跨窗口长段落有系统偏差），
  要用「逐字对齐后 ≥25 字整段删除」；② 跨模型 CER 必须先繁简归一
  （large-v3 CER 0.178 → 0.084）。
- **本轮追加二（S-20261203 第三轮，全量 767 passed / 99.85s）**：结构层消费
  `end_verdict`。`normal_stop = stop_reason in NORMAL_STOPS or end_verdict == 'farewell'`。
  **未改 `NORMAL_STOPS`**；`truncated` / `unknown` / 缺失仍严格判可能截断。
  实测：`20261202_204722_9bcd8f` **exit 1**（摘要层 700.12 拦住），
  `20261203_075956_3970f3` / `20261203_080141_d5f609` **exit 0**。
  新增 5 条用例（33→38）；注回判据 **1 failed / 37 passed**，恢复 **38 passed**。
- **本轮追加（S-20261203 第二轮，全量 762 passed / 91.51s）**：审计消费
  `meta.digest_quality`，堵住摘要层假绿灯。`scripts/audit_nas_job.py` 新增
  「摘要层」三态（通过 / 有缺陷 / 未取到），缺陷项逐条列出并**并入退出码**。
  关键发现：落盘 `digest_quality` 可能是旧版本自检的过期结论 ——
  `20261202_204722_私家探校` 无 `stitched_numbers` 键、`ok=True`，
  当前代码重算为 `ok=False`（`700.12`、ratio 69%）。旧 schema 一律按真实 md
  重算，不采信旧 `ok`。实测：私家探校摘要层**未通过**，12-03 两场**通过**；
  三场结构层仍因既有 `stream_ended_404` 判据未通过（与本次改动无关）。
  判别力：注回消费逻辑 **11 failed / 22 passed**，恢复 **33 passed**。
- **本轮（S-20261203，全量 751 passed / 95.41s）**：修复 AI 要点数字回验的两个缺陷（`469ca5a`）。
  ① **年份/单位误报** —— `digestcheck` 原来只做字面子串比较；逐字稿「27年」「26年」、
  摘要归一成「2027」「2026」→ 判未验证。新增 `_number_candidates()` 双向展开
  （4 位年份 ↔ 27年/27届；2 位年份仅在 年/届/级 上下文展开，`12分` 不会变成 2012）
  + `_normalize_number_literal()` 剥单位/百分号。
  ② **跨段拼接造数** —— 上一段 `一梯度上700。` + 下一段 `12分以上` 被模型拼成
  原文不存在的 `700.12`。新增 `stitched_numbers` 检测并**计入 `DigestReport.ok`**；
  普通未验证数字仍只提示。
  真实 12-02 私家探校产物：`['2027','700.12']` → `['700.12']`，`stitched=['700.12']`、`ok=False`。
  34 份 NAS 产物全扫：2 份差异均为年份误报消除，拼接仅 1 份命中、0 假阳性。
  判别力：注回旧代码 **10 failed / 21 passed**，恢复 **31 passed**。
- **本轮（S-20261201-night，全量 646 → 719 passed）**：King 让「对最近的运行 log 过一遍」，
  随后补充两点需求并要「全力推进」。不照文档念，直接查 NAS 上 29 个真实任务的日志与产物，
  发现 6 条（5 条 P0），全部修掉并做判别力验证（`223574a`）：
  ① **心跳日志永不输出** —— 心跳挂在静音检测的 `elif` 上，有声音时 `if verdict.checked`
  恒真 → 死代码。实机：任务 `20261201_210433_aadcef` 录到 2506 秒，`logs` 只有 3 条。
  ② **断流判据被真实数据推翻** —— 9 场 404 里 8 场末句是明确下播道别，旧 RMS 判据
  在全部 9 场成立 → 8 场正常收工被建议重录。改 `classify_stream_end()` 按末句判三态；
  `user_stop`（King 主动停止）不参与判断。
  ③ **`failed_batches` 无人消费** —— `3da839` 的 `[28,31]` 全绿，12 句修正被丢弃。
  过程中发现审计的 `content_ok` 是硬编码布尔式，新判据不进这行等于没加（FAIL-024）。
  ④ **摘要自检看不到截断** —— 改三态 `hard`/`soft`/不判（`3da839` 摘要其实完整）。
  ⑤ **容器跑的不是 main** —— `digestcheck.py`/`mdview.py` 只在 `middle-slug` 工作树里
  （MD5 已核对一致）。已移植进 main，md 重排接到**两条**写入路径（FAIL-027）。
  ⑥ **`auto_title` 从未生效** —— 29 个任务 `auto_named` 全为 `None`。新增 `wxlive/titling.py`，
  格式 `2026-12-01 老胡侃升学 - 热门民办盘点`，日期取 `created_at`；人工改名自动加锁，
  批量修整默认 `dry_run`。
- **Goal**: 巩固「PC 抓流/解密直推 + 手机端公网直推 + NAS 无人值守录制/转写/摘要」全链路；
  **本轮（S-20261201）聚焦判据本身的质量** —— 月度复盘时发现两个「我的验收在给假绿灯」，
  修判据比加功能优先。
- **Scope（本轮 S-20261201-1745，全量 636 → 646 passed）**:
  - **审计判据 `llm_status`（`1d3e78b`）**：`audit_nas_job.py` 原写 `llm != "partial"`，
    而真实取值是 `f"partial: {err}"` → 恒为真 → **截断的摘要一直打 ✅**。
    新增 `llm_state()` 归一三态（`ok` / `partial:` / `skipped:` / 未知），
    真机复验任务 `20261201_080110_3da839` 退出码 **0 → 1**。+4 用例（按真实取值形态）
  - **DEBT-012 低成本处置（`2b5f1fa`）**：新增 `annotate_stream_loss()`，
    断流收尾时若测到过声音就补「主播可能还在播 —— 建议回微信确认」；
    没采到样本（`last_heard_rms==0`）则原样返回不臆断。**未做自动重连**（404 归因不可知）
  - **过程中抓到自己一个真 bug**：调用点写了 `self.silence_rms_threshold`，
    那是 `NasSettings` 的字段、`NasJobRunner` 上没有 → 看门狗线程吞掉 AttributeError
    → 收尾逻辑整段不执行。补端到端用例 + 判别力验证（注回 bug → FAILED → 恢复 → passed）
  - **NAS 三层验收**：健康 200 / 容器内 `grep -c annotate_stream_loss` = 2 / 容器内实跑函数正确。
    镜像 `0a328b3e`，重建时 `active_count=0`
- **Scope（上一轮 S-20261130-1500）**:
  - **纯标点垃圾句过滤（`8a05d4e`）**：静音片段被 SenseVoice 吐成孤立标点，
    跨 9 场产物 6 场命中、共 24 处。新增 `_is_punct_only()`，
    **按「除标点外无实义字符」判定而非按长度** —— 实测极短句里
    `没放。/好吧？/第二。` 全是真实内容，按长度会误删。+25 用例（12 负向）
  - **纠错/摘要统计落盘（`f1a3644`）**：`nas_runner._run_llm_postprocess`
    收了 `fix_stats` 却丢弃，产物 `meta` 只有 `llm_status`。
    已补 `meta.text`（`elapsed_seconds` / `seconds_per_line` / `retry_count` /
    `failed_batches`），两条调用路径都覆盖，失败路径也写。+2 用例
  - **巡检确认健康面**：`rtf` 0.028-0.034、繁体 0、幻觉 0、密度 4.48-5.91、
    `tail_gap` ≤6.2s、磁盘清理正常（释放 599.7MB / 失败 0）
- **Scope（上一轮 S-20261128-0824，v0.5.0）**:
  - **NAS 令牌可用性修复（`21858e6`）**：令牌框 `width` 12→44 并加「显示」开关（NAS 令牌 43 位）；新增 `NasConfig(base_url/token)` 接入 `SAVEABLE` 白名单，失焦/回车落盘、启动回填（环境变量 `WXLIVE_TOKEN` 仍可临时覆盖）；修掉「保存设置整体覆盖写会抹掉令牌」的静默丢失；「体检」由单打免令牌 `/api/health` 改为 `health` + 空 body `POST /api/probe` 两步探针（`401`=令牌问题、`422`=通过）；401 弹窗改为可执行三步指引
  - **版本号治理（`a0a8d31`）**：`wxlive.__version__` 收口为唯一真相源，删除 `gui.py` 硬编码 `APP_VER = "1.0"`；标题栏改为 `v0.5.0 · <源码指纹>`；新增 `build_stamp()`（对 `wxlive/*.py` mtime+size 取 6 位哈希，识别"改了代码没重启"）；启动写日志留痕；新增 `tests/test_version.py`
  - **测试污染治理（`05127e2`）**：fixture 隔离 `wxlive.gui.OUTPUT_DIR`（注意必须改 gui 模块名，改 config 无效），避免每跑一次 pytest 就往生产日志写假「启动」记录
- **重要结论（推翻上轮表述）**: 「桌面 GUI 令牌输入框待实测」这条遗留项**表述有误** —— 不是没测，而是当时运行的进程（2026-11-26 17:55 启动）里**根本没有该控件**（重码于 11-27 11:14）。已更正并写入 FAIL 记录。
- **Non-goals（故意不做）**:
  - **不实现 `X-WXLIVE-Token` 的"自动获取"**（DEC-017）：它是用户在 NAS `.env` 自设的密钥，能自动拿到 = 鉴权失效。只做「存一次免填」。
  - **不覆盖 `README.md`**（Windows 下与 `ReadMe.md` 为同一文件，保留 GitHub 用户文档，DEC-003）
  - **不开启 `WXLIVE_READ_AUTH=true`**（用户明确偏好网页免密只读浏览，仅对写操作/推送强制 `WXLIVE_TOKEN`，DEC-016）
  - **不给 Tk 测试加 skip 消掉 `tk.tcl` 偶发 error**
  - **不把句级时间戳改成精确值**（保持 `ts_source="estimated"`）
- **Acceptance check**:
  - 本地全量测试：`cd /d/File/01_Vibe_Coding/14-WeChat_live && .venv-trim/Scripts/python.exe -m pytest -q` → **751 passed / 95.41s**
  - 令牌三向探针（真实 NAS）：空令牌→`在线，但令牌没通过 · 令牌为空`/`verified=False`；错令牌→`…与服务端不一致`/`False`；正确令牌→`在线 · 令牌有效 · ffmpeg=有`/`True`
  - 推送链路：带真实令牌 `POST /api/probe` → **200**（修复前必然 401）
  - 版本一致性：包 `0.5.0` == 标题栏 `v0.5.0` == RESUME `v0.5.0`
  - **长播验收（新判据）**：`python scripts/audit_nas_job.py --job <id>`
    → 结构层看 `stop_reason`/`truncated`/`llm_status`/`sentence_count`；
    内容层看 `quality.trad_residual==0` 且 `hallucination_residual==0`；
    完整性看 `tail_gap_seconds` ≤ 30s
- **Non-goals（故意不做）**:
  - **不覆盖 `README.md`**（Windows 下与 `ReadMe.md` 为同一文件，保留 GitHub 用户文档，DEC-003）
  - **不开启 `WXLIVE_READ_AUTH=true`**（用户明确偏好网页免密只读浏览，仅对写操作/推送强制 `WXLIVE_TOKEN`，DEC-016）
  - **不给 Tk 测试加 skip 消掉 `tk.tcl` 偶发 error**
  - **不把句级时间戳改成精确值**（保持 `ts_source="estimated"`）
- **Acceptance check**:
  - 本地全量测试：`cd /d/File/01_Vibe_Coding/14-WeChat_live && .venv-trim/Scripts/python.exe -m pytest -q` → **570 passed** (96.92s)
  - NAS 内网与公网鉴权实测：`GET /api/health` → `200` (`auth_required=True`, `read_auth_required=False`)；无令牌 `GET /` 与 `GET /api/jobs` → `200` (`jobs=16`)；无令牌 `POST /api/probe` → `401`；带有效 `X-WXLIVE-Token` `POST /api/probe` → `422`

## Verified State

- [verified] 正式目录 `D:/File/01_Vibe_Coding/14-WeChat_live`（`main` 分支）全量测试通过：`.venv-trim/Scripts/python.exe -m pytest -q` → **581 passed**
- [verified] NAS 容器 `wxlive-nas` 基于最新代码重建并重载 `.env`（镜像 `sha256:dca75fdff`，`WXLIVE_TOKEN` 已生效、`WXLIVE_ALLOWED_HOSTS=one.20161213.xyz`、`WXLIVE_READ_AUTH=false`）
- [verified] 内网（`http://192.168.68.49:8910`）与公网（`http://one.20161213.xyz:16666`）双端实测：网页/只读 API 免密 `200`，写接口无令牌 `401`、携带有效 `X-WXLIVE-Token` 通过鉴权
- [verified] **GUI 令牌链路端到端可用**：真实 NAS 三向探针（空/错/对）判定正确；带真实令牌 `POST /api/probe` 返回 `200`；磁盘 `config/user.json` 的 `nas` 段写入并重开回填；`_save_settings()` 前后令牌长度不变（41→41）
- [verified] **运行中的 GUI 确认为 v0.5.0**：进程 PID `25768` @ `08:20:10`，日志 `启动 微信直播录音转写 v0.5.0 · 源码指纹 4b20f7 · PID 25768`
- [verified] **测试零污染**：跑 `tests/test_gui_fetch.py` 前后生产日志行数均为 `206`（原会写入 107 条假「启动」）
- [verified] **新测试有效性反证**：`git stash` 回退修复后 6 个 NAS 用例 6/6 失败，恢复后 6/6 通过
- [verified] **NAS 容器已重建并按三层验收**（2026-11-30 15:12）：
  容器内 `version=0.5.0`、`is_punct_only`/`check_segments`/`stats_out`/`seconds_per_line` 全在；
  真实产物重跑后 `meta.quality={segments:1106, trad_residual:0, hallucination_residual:0,
  punct_only:1, ok:False}` + `meta.text.fix={retry_count:3, elapsed_seconds:332.3,
  seconds_per_line:0.3005}` 双双落盘
- [verified] **首次转写路径的自检已补上并真机验证**（`e961d9f`）：
  上传 3 秒合成音频走完整首次转写链路，日志输出
  `产物自检通过（1 句，无繁简/幻觉/标点残留）`，
  `meta.quality={"segments":1,"trad_residual":0,"hallucination_residual":0,
  "punct_only":0,"ok":true}`，`meta.text` 同时存在。
  → **三条路径全部就位**：ASR 过滤 → 首次转写自检 → repostprocess 自检
- [verified] **自检盲区已修复并端到端实测**：重建后重跑 postprocess，
  日志如实输出 `[15:32:23] 产物自检异常：纯标点句 1 句` / `[punct_only] '.'`，
  `ok` 由 True 变 False —— 检测器从"给假绿灯"变成"能抓真缺陷"
- [verified] **纠错慢 9 倍的归因**：`20261130_080446_327420` 是 `retry_count=3`
  导致 `seconds_per_line=0.3005`，不是网关整体慢
- [verified] **运行日志巡检（11-28~11-30，7 场 / 11.5 小时）**：
  健康面全部达标 —— ASR `rtf` **0.028-0.034**、繁体残留 **0**、幻觉 **0**、
  密度 4.48-5.91 字/秒、`tail_gap` ≤6.2s、磁盘清理已释放 599.7MB/失败 0
- [verified] **纯标点垃圾句修复有效**：用修好的判定器回扫 6 场历史产物，
  精确命中 24 个垃圾句（如 63 秒停顿切出的 9 个 `.`），**正常短句零误删**
- [verified] **反证测试有效性**：过滤改 `if False` → 用例报
  `仍有纯标点句: ['。', '好，我们开始。', '？']`；
  `stats_out = None` 模拟修复前 → 报 `fix 统计丢失，实际: {}`
- [verified] **测试零污染**：全量跑完 `output/logs/` 无 11-29/11-30 新文件
- [verified] **GUI 源码指纹机制首次实战**：进程存活 2 天后标题栏 `4b20f7`
  与当前代码算出的一致，一眼确认跑的不是旧代码
- [verified] **2.6 小时真实长播全链路跑通**（`20261128_073432_00dbef`《让孩子爱上学习》）：
  录制 158.5 分钟 / 290.3 MB / 16 kHz → ASR 266.4s（RTF **0.028**）→ 纠错 349/1980 句（17.6%）→ 摘要约 4 分钟。
  `transcript_complete=True`、`tail_gap_seconds=1.5s`、`llm_status=ok`、`error` 空。
  独立内容层扫描（不依赖服务端自报）：`_TC2SC` 繁体残留 **0 处**、
  幻觉痕迹 **0 处**、正文密度 **5.91 字/秒**（历史 5.4）、相邻重复句 0、最长句 119 字。

**未验证（明确标注）**:

- [user-confirmed] 手机端 `wechat_live_nas_pusher` 读入 NAS `.env` 令牌并修复串台后的真实直播间滑切推送与公网带令牌闭环 — **King 于 2026-11-28 08:30 明确告知「手机端已经完成优化验收」**。
  证据级别：用户口头确认，非本机可复现（手机端代码不在本仓库，`wechat_live_nas_pusher` 为独立项目）。
  台账动作：DEBT-009 由 `Open` 转为 `User-verified`，仍保留「微信大版本升级即失效」的风险描述。
- [verified] 2 小时以上长直播的分块摘要：`20261128_073432_00dbef`（158.5 分钟）
  `llm_status=ok`（非 partial），摘要耗时约 4 分钟 → **分块重试机制在该场次有效**
- [unknown] `meta.quality` 落盘 —— **该场产物完全没有这个字段**。
  不是"值不对"，是代码根本没执行（容器未重建），见上「最高优先待办」DEBT-011。
  内容层结论已用独立扫描替代（繁体 0 / 幻觉 0 / 密度 5.91），
  但**服务端自检这一路仍然是断的**，需重建镜像后再验
- [inferred] `txTime` 剩余有效期显示与 Clash 断网态橙色告警条的真实点击验证 — 仅自动化单测覆盖（**连续两轮遗留**）

## 已完成：DEBT-011 容器重建（2026-11-30 15:12）

**✅ 已关闭**，三层验收全绿：

| 层 | 验收结果 |
|---|---|
| ① 宿主机文件 | 5 个服务端文件 MD5 与本地逐一一致 |
| ② 容器内代码 | `version=0.5.0`、`_is_punct_only`、`check_segments`、`stats_out`、`seconds_per_line` 全在 |
| ③ 真实产物 | 重跑 postprocess 后 `meta.quality` + `meta.text` 双双出现，内容层首次可判定 |

**动手前的两道保险**（值得沿用）：
1. **先确认 `active_count=0`**，避免打断录制/转写
2. **先验证 NAS 现有代码版本**（与 git `043429f` 逐字节比对一致），
   确认没有 NAS 侧未入库的独立改动，才敢覆盖同步

**顺带归因了上一轮的谜**：`20261130_080446_327420` 纠错慢 9 倍的原因是
`retry_count=3`（`elapsed_seconds=332.3` / `seconds_per_line=0.3005`），
**不是网关整体慢**。

**同步范围**：`__init__` / `config` / `userconfig` / `nas_runner` / `sensevoice` / `artifacts`
共 6 个文件。`gui*.py` / `audio_capture.py` **不同步**（桌面端专用，NAS 无 GUI/声卡）。

---

## 历史记录：DEBT-011 原始描述（保留备查）

**🔴 DEBT-011：重建 `wxlive-nas` 容器镜像**（连续两轮未处理）

> 11-30 复核：三场任务的日志里质量自检相关行数仍为 **0**，
> 产物 `meta` 仍无 `quality` 字段 → **该债至今未动**。
> 同一批任务也没有 `meta.text`（本轮 `f1a3644` 才补），
> 所以那两场纠错慢 9 倍的样本同样查不出原因。

```
cd /vol1/1000/docker/wxlive-nas/docker && sudo docker compose up -d --build
```

`nas_runner.py:1505` 的 `doc["meta"]["quality"] = q.to_meta()` 自 `49cecb6`（11-26 12:28）
就在代码里，但容器是 `COPY` 代码进镜像的 —— **`docker restart` 无效，必须 `--build`**。
导致 2026-11-28 那场 2.6 小时长播的产物 `meta` 里**完全没有 `quality` 字段**，
内容层自检（繁体/幻觉）永久缺数据。

三层验收：
1. 宿主机 `wxlive/artifacts.py` 的 MD5 与本地一致
2. `docker exec wxlive-nas python -c "import wxlive.artifacts; print(hasattr(wxlive.artifacts,'check_segments'))"` → True
3. 跑一场短录，产物 `meta` 含 `quality` 键，且任务日志出现 `summary()` 输出行

## Blockers and Do-Not-Repeat

- **跑 `pytest` 必须先 `cd` 进入目标仓库根目录**：从其他工作树目录用绝对路径调用 `pytest D:/.../tests` 会导入旧工作树的 `wxlive` 包并报 `ModuleNotFoundError: No module named 'wxlive.artifacts'`（FAIL-012）。
- **不得擅自将 `WXLIVE_READ_AUTH` 设为 `true`**：用户明确拒绝打开网页弹窗输密码（FAIL-011 / DEC-016）。
- **报告「GUI 缺某功能」前必须先比对进程启动时间与代码 mtime**（FAIL-013）：`pythonw` 起的窗口不打印任何东西，多天不退出的进程跑的是旧代码。本轮「找不到令牌输入框」就是窗口比重码早 17 小时导致的误判。**现在的判据：看标题栏的源码指纹**（`v0.5.0 · 4b20f7`），指纹与当前代码算出来的不一致 = 旧进程。
- **验证鉴权不得用免鉴权端点**（FAIL-014）：`/api/health` 刻意放开令牌，拿它当体检 = 令牌错也显示"在线"。必须打需要鉴权的端点（如空 body `POST /api/probe`）。**绿灯必须与失败同层。**
- **新增配置段要检查整体覆盖写会不会抹掉它**（FAIL-015）：`save_user_config` 是覆盖写，`_collect_settings` 漏带 `nas` 段就会在点「保存设置」时静默清零令牌。
- **给运行中产物加写副作用前，先确认测试 fixture 已隔离对应目录**（FAIL-016）：启动日志曾每跑一次 pytest 就往生产日志写一条假「启动」，一轮全量 107 条。判据：跑测试前后比对目标文件行数。
- **「只过滤空字符串」是过滤器的常见漏网**（FAIL-017）：`if not text: continue` 挡不住纯标点/纯空白。凡有"丢弃无效输出"的意图，判据要写「是否含实义字符」。**且过滤逻辑必须做负向验证** —— 本轮实测极短句里 `没放。/好吧？/第二。` 都是真实内容，按长度过滤会静默删掉真实转写。
- **同一个语义有多条写入路径时，每条都要单独断言**（FAIL-018）：当天被验证了**两次** ——
  ①`meta.text`：GUI 写了、NAS 没写；②`meta.quality`：`repostprocess_job` 写了、**首次转写没写**。
  后者更隐蔽：对那个任务跑过 repostprocess 就能看到 quality，
  于是误以为"已修好"，而**每场真实直播其实一直在缺**。
  判据：改完一条路径，必须问「还有哪条路径会产出同一个字段」。
- **跨场次比性能必须先归一化**（FAIL-019）：纠错 12.1 分 vs 3.2 分看着差 4 倍，换成「秒/句」是 0.657 vs 0.076，**差 9 倍**才叫异常。总耗时会被句数掩盖。
- **判 `stop_reason` 要看断流前一刻的状态**（FAIL-020）：`stream_ended_404` 不区分「正常下播」与「提前失效」。判据是断流前最后一条静音监测的 RMS —— 有声音说明主播还在讲。光看终止码会把提前失效误判成正常收工。
- **状态串判据用前缀，禁止等值比较**（FAIL-021）：`audit_nas_job.py` 曾写 `llm != "partial"`，而真实取值是 `f"partial: {err}"`（带原因后缀）→ 恒为真 → 截断的摘要一直打 ✅。改用 `startswith` 归一成三态（`ok`/`partial:`/`skipped:`/未知）。**写判据前先 `repr` 一次真实取值看形态。**
- **纯函数测试证明不了「接得对」**（FAIL-022）：抽纯函数能让逻辑可测，但真实调用点写错属性时（`self.silence_rms_threshold` 在 `NasSettings` 上，`NasJobRunner` 没有）pytest 只吐一条 `PytestUnhandledThreadExceptionWarning`，用例全绿。而看门狗线程会把 AttributeError 吞掉 → 收尾逻辑整段不执行 → 任务永远卡 recording。**新增逻辑必须有一条走真实调用路径的用例 + 判别力验证（把 bug 注回去，测试必须红）。**
- **`elif` 挂在"常态为真"的条件后面就是死代码**（FAIL-023）：心跳日志一直挂在静音检测的 `elif` 上，而有声音时 `if verdict.checked` 恒真 → 5 分钟心跳永不输出。1900 秒的场次 `logs` 只有 3 条，界面像卡死。**写监控日志时先问：主流程正常时这个分支会执行吗？** 且计时器要独立（共用会被静音日志挤掉）。
- **判据与汇总是两个地方，新判据不进汇总就等于没加**（FAIL-024）：明细里 ❌ 打出来了，但结论行 `content_ok` 是硬编码几个字段的布尔式 → 仍然显示"通过"。**新增检查项后确认它进了最终 `ok`**，最省事的做法是让汇总读明细的失败集合。
- **判据要落在与结论直接相关的维度上**（FAIL-025）：断流提示用「测到过声音」判「主播还在播」，而 9 场 404 里 8 场末句是明确道别 —— 音量判据在全部 9 场成立。**先拿一批真实样本把每个取值打出来看分布，再定阈值。**
- **"功能存在"要用产出物验证**（FAIL-026）：`auto_title` 代码一直在，但 29 个任务 `auto_named` 全 `None` —— 从没跑过。判据是"这个功能跑过吗、产出里有痕迹吗"，不是"代码里有没有"。
- **修一条写入路径后立刻 grep 同字段的其他写入点**（FAIL-027）：md 重排只接了首次转写、漏了 repostprocess。**上一轮刚踩过同一个坑**（`check_segments` 只接在 repostprocess）。改产物格式前先 `grep -n "write_text"`。
- **重试必须区分错误类型**（FAIL-028）：429 时限流窗口内密集重试只会把配额撞得更死 —— 实测 34.9 秒打 66 次重试，33 批全挂、1292 句一句没纠。**且全失败必须说出来**：日志要分「全部失败/部分失败/正常」三口径，不能让 "changed=0" 同时表示"没错"和"全失败"。
- **链路上任一环成功不代表整条链路成功**（FAIL-029）：摘要 `ok=True` 就 `return "ok"`，而 `fix.failed_batches=[1]` 被忽略。多阶段流程的终态字段要反映**最差一环**，不是最后一环。
- **批量操作必须在真实数据上 dry-run**（FAIL-030）：构造样本能验证逻辑，验证不了形态 —— `orig_2079..._orig` 被补成 `2026-11-23 orig_2079..._orig`，看着整理过实际仍不可读。
- **测试工具本身也会伪装成被测代码的缺陷**：假时钟每次 `time()` 都自增 → 时间流速 5 倍；终止条件按日志条数算 → 有声音时不写日志就永远凑不满。**假时钟只有 `sleep()` 推进时间**。用例红了先问"是产品错了还是测量工具错了"。
- **`.dockerignore` 放错位置会静默失效**：compose 的 `build.context` 是 `..`（仓库根），必须保留在仓库根 `.dockerignore`。
- **本机 curl 访问局域网 NAS 必须加 `--noproxy '*'`**，否则会被 `HTTP_PROXY=10808` 拦截。
- **NAS `docker compose` 必须在 `/vol1/1000/docker/wxlive-nas/docker/` 目录执行**（非交互 SSH 使用管理员 `wong` 授权提权）。

## One Next Action

> **2026-12-06 更新**：最近一周 17 场任务复盘完毕，判据已修并部署；凌晨 WhisperX 评估亦已完结（结论：不引入，ASR 维持 SenseVoice）。下一步让真实数据验证，并推进下面 P1 项。

- **action（P1）**: 把 `docs/词表候选-2026-12-06.md` 里 20 条「可安全进」的同音词组
  交给 09-WeChat_analysis 主表的 `corrections_asr_only`，走 `scripts/sync_lexicon.py`
  门禁同步到本项目。
- **为什么**: 40 份逐字稿里挖出 6889 种字符级替换，Top 20 全是学校名同音字
  （`华富→华附` 187 次 / 21 场、`广富→广附` 176 次 / 21 场、`省时→省实` 117 次 / 18 场）。
  这些本可以确定性纠正，不该依赖 LLM；LLM 某批失败时它们就整段漏掉。
- **completion check**: 同步后跑一场真实直播，再跑
  `docker exec wxlive-nas python scripts/mine_corrections.py --data-dir /app/data --top 40`，
  这 20 条候选的 count 应降到 0（新产物不再出现）——不是「词表里已经有了」。

- **action（P1，独立）**: 录音分段 + 合并。静音判停后若签名 URL 仍有效，续录到分段文件，
  收尾合并。根治 `20261204_190756_244f0f` 那种「一场直播被切成两段、中间 18 分钟丢失」。
- **blocker**: 先确认签名 URL 的 `ctt` 有效期与续录是否会被 CDN 拒绝（参考
  `playbooks/proxy-network.md` 与 `docs/同类项目借鉴-2026-12-06.md`）。
- **completion check**: 合成一场「中途静音 150 秒再恢复」的测试流，产物应为**一个**任务，
  句数与音频时长覆盖连续，且 `end_verdict=farewell`。

- **action（P2）**: 下一场真实直播后跑
  `docker exec wxlive-nas python scripts/repair_job_meta.py --data-dir /app/data`
  → 应输出「没有需要修复的字段」，并确认 `meta.digest_quality` 首次写盘即含 `stitched_numbers`。
  **注意：任何直接改 `jobs.json` 的操作之后都必须重启容器**，否则运行中的进程
  会用内存副本覆盖回旧值（本轮实测）。

- **🚫 不要再做**: 重新评估 WhisperX / 换本地 ASR 引擎。除非满足以下**之一**：
  ① 上 GPU（RTF 1.748 → <0.1 才划算）；② 需要多说话人分离；③ 需要多语种。
  且即使满足，也必须先补 **标点模型 + 繁转简**，否则下游按行纠错/按句摘要直接失效。

> 历史（2026-12-03）：NAS 容器已重建（镜像 `39c127933791`），
> `469ca5a` + 审计改动已生效并通过三层验收。

- **✅ 已完成（2026-12-03 部署）**: NAS 容器已重建，镜像 `39c127933791`，
  `active_count=0` 时执行；三层验收全过（health/job_count 34→34、
  容器内 `stitched_numbers` 9 处、`classify_stream_end` 7 处、真实调用
  `ALL_RUNTIME_CHECKS_PASSED`）。容器内用生产函数 `_attach_digest_quality`
  对三份真实产物重算：私家探校 `ok=false / stitched=1 / ratio=0.691`，
  12-03 两场 `ok=true / stitched=0` → `WRITE_PATH_OK`。
- **剩余**: 等下一场真实录制落盘后确认 `meta.digest_quality` 首次写盘即含
  `stitched_numbers`（当前三场仍是旧 schema，验证走的是重算路径）。
- **✅ 已完成（S-20261203 第二轮）**: `audit_nas_job.py` 已消费
  `meta.digest_quality`，摘要层并入退出码；旧 schema 自动用真实 md 重算。
  下一场真实产物的 completion check 增加一条：摘要层必须显示「通过」或
  明确的缺陷项，不能再出现「审计绿、摘要 ok=false」。
- **✅ 已完成（S-20261203 第三轮）**: 结构层消费 `end_verdict`，
  `404 + farewell` 判正常收工；`truncated`/`unknown`/缺失仍严格。
  两场 12-03 正常场次复跑 **exit 0**，私家探校仍 **exit 1**（摘要缺陷）。

> 历史 Next Action（仍有效）：
> `223574a` / `aa526f4` / `6c2dd63` 已部署上线（镜像三次重建，三层验收全过），
> 标题 27/29 已落盘，`20261201_210433_aadcef` 已重新纠错（409 处）。

- **action**: 清理 `20261201_210433_aadcef` 剩余的 1 批纠错失败。
  该场 `quality.ok=False`（`fix_failed_batches=1`，前 40 句退回 ASR 原文）
  + `digest_quality.missing_sections=1`（摘要缺「需要存疑的点」章节）。
- **blocker**: 需要再跑一次 postprocess（约 5 分钟 + LLM 配额）。
  **先确认限流窗口已过** —— 连续重跑很可能又撞 429。
  建议间隔 ≥ 10 分钟，或换一个 provider 再跑。
- **completion check**: `python scripts/audit_nas_job.py --job 20261201_210433_aadcef`
  退出码 0，且 `fix.failed_batches=[]`、`digest_quality.missing_sections=0`、
  `llm_status=="ok"`。**三条同时满足才算干净** —— 只看 `llm_status` 会漏掉
  `digest_quality`（那是本地自检，不参与 `llm_status`）。

**次优先（不阻塞）**：
- 2 条 `orig_xxx` 占位名标题需 LLM 从内容重命名（`POST /api/jobs/{id}/auto-title`）
- DEBT-007 字段精简（连续五轮遗留）
- `5b250ab` 剩余三个 bug（中文标题 400 / 录制中详情 500 / PortAudio 并发闪退）

## Read First

- `docs/daily__pipeline_reviews/2026-12-06.md`（**先读这份**：最近一周 17 场复盘、
  `truncated` 跟随末句判据、静音 40→120s 的真实切段证据、失效率清单）
- `docs/词表候选-2026-12-06.md`（6889 种纠错对里可安全进词表的 20 条）
- `docs/同类项目借鉴-2026-12-06.md`（stream-rec / olive / finesub / FunASR 等 9 个项目）
- `docs/daily__pipeline_reviews/2026-12-03.md`（年份/单位归一、跨段拼接防线、
  34 份真实产物扫描、判别力验证；追加节：审计消费 `digest_quality`、旧 schema 重算；
  追加二：结构层消费 `end_verdict`，404 + farewell 判正常收工）
- `docs/daily__pipeline_reviews/2026-12-01-night-retro.md`（7 个缺陷的共性、
  三条可复用判据、测试工具自身的两个坑、执行层两条经验）
- `Handover Book.md`（Zone A 仪表板 + B3 FAIL-020~032 + Zone C `S-20261201-night`）
- `docs/daily__pipeline_reviews/2026-12-01-night.md`（过程记录：6 条发现、部署细节、429 追加）
- `docs/optimization-plan-2026-12-01-night.md`（计划书与文件所有权矩阵）
- `docs/daily__pipeline_reviews/2026-12-01.md`（上一轮复盘 + 上次事项追踪）
