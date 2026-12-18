# Handover Book — 微信直播录音转录（wxlive）

> 交接簿：给下一个接手的 AI 或未来的自己看。
> 架构：Zone A 活性仪表板（每次 save 更新）｜Zone B 累积知识库（只增不删）｜Zone C 会话归档（冻结）

---

## Zone A — Living Dashboard（每次更新为最新状态）

### A1. 🎯 Core Intent Anchor（意图锚点）

**把电脑端微信直播的声音变成可信的文字。**

三根支柱，任何改动都不许破坏：

1. **不碰微信进程。** 走 WASAPI loopback 从声卡输出端录，不注入、不 hook、不改微信。
   微信升级不影响录制。
2. **"能跑"不等于"可信"。** 采集要能数学级验证（已知信号 → 峰值/RMS 对得上），
   ASR 产物要有第三方基准对照（whisper）才算修对。
3. **原始音频不贬值。** `<会话>.wav` 永不为省空间删除——模型会升级，音频不会。

**反面清单（明确不做）**：不做"看起来成功"的假验证；不做牺牲可复现性的优化；
不引入常驻系统级副作用（如自动改注册表）而不告知用户。

### A2. 📝 Active Handoff Status（任务接力板）

**✅ Milestones Achieved（已达成）**

- **[S-20261218] 周期深度复盘全链路（v0.6.2→v0.6.4：`ffd3322`、`f975c90` + Alma 7 项审查全量收口，NAS 镜像 `v0.6.4` 已三层验收）**：
  ① **v0.6.2 数据净化 + Web 交互升级 + 本地复盘打包器（`ffd3322`）**：`digestcheck` 区分 502 真实丢块（`truncation="hard"`）与纯续写截断；`insights` 扩充排除表、过滤空洞元话术、修复假冲突、拆分可行动日历；Web 端新增可点击 `.cite-pill` 证据弹窗（支持一键确认/证伪与跳回逐字稿）及低频尾校折叠；新增 `scripts/export_review_pack.py`。
  ② **v0.6.3 上游零碰撞收口 + 4 阶段 Hydrogen 深度复盘 v3（`f975c90`）**：`天执` 前缀 `TZX→TZ`、`stable_prefix` 强制字母首字符 + 6 位 SHA-1 消除 `E067C` 与数字前缀盲区；`check_full_row` 增加 `claim` 级 `exclude` 拦截并校正 `白省/省实永平`、`广外/广外外校`、`白雅/云雅`、`执信/执信智慧城` 边界；新增 `校方宣讲口播` 层级与单校专访自动降格；新增 `scripts/run_deep_review.py`（4 阶段 Map-Reduce、历史简报/`--baseline` 剥离旧 `[ID]`、Stage 2 逐批归属校验、Stage 4 默认 `medium` 推理与 P0/P1 商业隔离+公历锚定）及经官网核验的 `config/ground_truth_gz.md`。
  ③ **v0.6.4 响应独立红队审查（Alma 7 项全收口）**：修复总览剔除偏题统计口径为 `场 / 条` 双计并加恒等式单测；导出侧直接复用 `profile.py` 单一真相源消除双写漂移；`run_deep_review.py` 引入输入包 `input_fingerprint` 校验防同日静默命中旧缓存；Stage 3 升级为真实场次日期溯源校验（`DATE-OK`）；`service.py` 孤立 `.md` 清理改为带空渲染守卫的安全归档至 `insights/_archived/`（且不入导出 ZIP）；`config/ground_truth_gz.md` 补齐 `穗教规字〔2025〕1号`、发布日、直达入口与强制复核周期。
  ④ **真库验收**：本地全量 **1,060 passed**；NAS `v0.6.4` 三层验收全绿（**60/60 场完整、4,313 条断言、`verify-all` 0 问题、19 条 `校方宣讲口播`、0 重复/数字前缀、`_archived` 零泄漏**）。复盘：`docs/daily__pipeline_reviews/2026-12-18-retro.md`。

- **[S-20261215] 文稿整理闭环（实体净化/时间戳/复盘简报/Ask问答）+ v6 词表同步 + 失败批补跑（`2936089..68c39d1` + `09@3dd34c3`，已推 `main` 并上线 NAS 镜像 `c74e09550116`）**：
  ① **单场整理与防误报（`2936089`、`c5e3564`）**：`build_digest` 约束实体口径并加确定性清洗（别名归一/合并重复/拆 `vs`/词表外标 `转写待核`/存疑点 ≤10 条），要求关键条目带 `[MM:SS]` 溯源与结论-条件-依据结构；`digestcheck` 支持中文数字/万单位比对、算式推导单列 `derived_numbers`、剥离时间戳防误报，12-07/10/11 三场假阳性归零且 12-02 `700.12` 拼接硬失败仍在；`fix_errors`/`suggest_title_parts` 切 SSE 流式 + 失败写 job log（顺手补齐 12-15 老胡场缺日期标题）。
  ② **红队纠偏 + 复盘简报与 Ask 闭环（`c5e3564`、`0980315`）**：否决「历史档案回注 `build_digest`（回环污染）」与「`superseded_by` 自动覆盖（违背多主播口径分歧现实）」；升级 `profile.py` 顶部「近期动态」与倒序含频道/内容时间线；新增 `insights/brief.py`（0 LLM 骨架保底 + AI 综合 + `BRIEF_MAX_TOKENS=16000` + `[ID]` 强校验且不误判 `[12-15]` 日期 + 四点闭环接入 Web/ZIP/CLI）与 `insights/ask.py`（零向量库两阶段检索 + `max_tokens=12000` + `[ID]` 校验 + 降级证据清单）。
  ③ **v6 词表 SSOT 同步 + 失败批补跑（`09@3dd34c3`、`861dbe4`、`4b35af3`）**：全库 52 场 56,964 句零误伤核验后，`09` 主表新增 24 条校名同音错形、7 处单校区合法简称、7 项 `_待确认`（Gate3 拦下误改 `花广金狮` 的 `金狮→京师`）；修复 `refix_failed_job` 四处隐患（`raw_text=None` 留底、累计 `changed_count`、漏跑 `lexicon.correct_text`、重写 `.md` 逐字节保留旧摘要防震碎 insights 块缓存）。全库 5 场 6 批失败纠错恢复 **5/6（4/5 场转 `ok`）**，仅剩 12-01 batch 28。
  ④ **三层真库验收**：本地全量 **1003 passed** + 加固回归 `224 passed` / `66 passed`；精准补抽 12-01/12-04 7 块后全库 **52/52 场完整、229/229 块、204 校 / 7 专题 / 3954 断言 / 687 节点 / 93 待复核（吸收 6 个高频简称）、`verify-all` 0 问题**；AI 简报与 Ask 真机跑通且引用校验通过。复盘：`docs/daily__pipeline_reviews/2026-12-15-retro.md`。

- **[S-20261212] 审查 12-11 Alma 会话成果并加固 7 处边界防线（`00a807c` + `080aa18`，已推 `main` 并上线 NAS 镜像 `d6cd10e51830`）**：
  独立审计 `mxiabl43x9skgyxs4tj` 14 个提交后，修复 3 处 P1 数据污染防线、3 处 P2/P3 工程缺口及 1 处三层实测抓出的顺序漂移：
  ① `verify.relocate_quote`：单候选补齐最低语义重叠门槛（有数字 ≥0.15、无数字 ≥0.35）与数字/小数点边界匹配（拦截 `"3"` 误命中 `"2023"` / `"3.5万"`），堵住无数字幻觉断言“伪造合法引用”的漏洞；
  ② `extract.extract_session_full`：改为先落盘原始 `r.rows` 到 `chunks/*.json` 再在浅拷贝上执行 `relocate_row_quotes`，防止原始模型输出被原地覆盖不可回溯；声明 `FullSessionResult.quote_relocated` 并写入 `meta`（CLI 与 Service 对称），清理死常量 `SWITCH_TIMEOUT_SECONDS`；
  ③ `verify._shares_name_core` & `check_full_row`：屏蔽广州省市区/通用前缀（`广州/广东/天河/黄埔/越秀` 等）单独命中主干，且若 `entity_raw` 命中**目录快照内**（`curated_keys()`）另一明确学校则拒收——既堵住真实跨校串台（如 `广州六中`→`二中`、`天河外国语`→`天河中学`），又避免 `allow_dynamic=True` 动态注册缩写导致 `build-all` 与 `verify-all` 顺序漂移；
  ④ `postprocess._complete_multi` / `_call_stream`：空正文+`finish_reason="length"` 立即中止不再白发续写请求，兼容 `delta.reasoning_content`，累加续写思考字数，并在 `timeout_budget` 截断时置 `truncated=True`；
  ⑤ `service.py` / `profile.py` / `server.py`：`entity_review.md` 接入 `_QUICK_DOCS` 与 `export_zip()`，待复核归零时清理残留旧文件，移除 `_SUSPECT_TOKENS` 死常量，前端撤销裁决改传稳定 `identity` 并处理 `ambiguous` / `deleted=false` 返回态；补齐 `allow_dynamic=True` 目录快照回归测试。
  验证与线上复核：全量 **950 passed**（补测顺序无关用例后 `verify+extract` **54 passed**）；NAS 镜像 `d6cd10e51830` 三层验收全绿（7 文件 SHA-256 100% 一致、Web/ZIP 可见 `entity_review.md`）；零成本 `--no-fetch` 重算拦截 **29 条**低重叠重锚定（`293 → 264`）与 **9 条**跨校/通用前缀别名（`24 → 15`），终态 **49/49 场完整、217/217 块、3632 条断言、163 丢弃、83 待复核实体、`verify-all` 0 问题**。

- **[S-20261211] insights 缺陷修复 + 流式改造 + 逆向质量治理（`79dfb6a..c2bf6ac`，已推 `main` 并上线 NAS）**：
  上午修复四项架构缺陷（重算缺块保留较完整旧结果、人工裁决绑定 `sha1(kind, entity, session, claim)` 稳定身份与历史快照迁移、三探测按钮改为草稿不落盘不触发清理、HTTP 400 + `error.code=model_not_found` 精确切备用），并用 NAS 47 场量化数据推翻「只读要点大量漏信息」假设。
  下午用固定 9 分 14 秒时间指纹证伪「链接不稳定」，定位为思考吃光 8000 token 预算导致非流式 180s 读超时 → 改 SSE 流式 + `STREAM_STALL_SECONDS=60` 判死线 + `FULL_MAX_TOKENS=24000` + 空正文显式报 `llm_empty_content`，补跑 7 场 38 块及当日 2 场 8 块全绿（0 失败）。
  傍晚完成数字整段复核、`--no-fetch` 解耦模型名过滤、`anchor.chunk` 补齐、quote 重锚定与 `entity_review.md` 清单；线上终态 **49/49 场完整、217/217 块覆盖、3668 条断言、0 健康问题、84 待复核实体**。复盘：`docs/daily__pipeline_reviews/2026-12-11-insights-fixes.md` 与 `2026-12-11-retro.md`。

- **[S-20261209] 跨场实体档案（insights）落地**。45 场要点里同一批学校被反复讲
  （华附 29 场 / 执信 28 / 华实 22 / 天省 21），所以「定期再出一份阶段总结」是错的
  产品形态。改成 `transcripts -> L1 断言 -> L2 实体档案` 两层：L1 每条断言带逐字 quote
  且必须含实体名，L2 不调 LLM（再改写一次就把可核验的东西变成不可核验的）。
  代码 `wxlive/insights/`，入口 `python -m wxlive.insights`，44 条 insights 用例 + 全量 791 passed。
  设计见 `docs/跨场实体档案-设计.md`。

- **[S-20261209] 三处静默丢失已定位并堵上**：
  ① 产物有两种历史排版（早期逐字稿在前），按标题截断会整份丢要点——试点漏 7/9 场且不报错，
  必须用 `mdview.split_md`；
  ② 抽取失败（网关 502）被当成「已完成」缓存，一次抖动永久留空——现在 parse_errors/
  truncated_chunks 的场次不算缓存命中；
  ③ 断言没盖 session，43 条被算成 1 场且跨场去重误删——落盘时强制盖戳。

- **[S-20261209] 网关实测：并发 2 以上就大量 502**。**同一块单独请求 200、连着发三块全 502**，
  是时间窗口不是内容问题。对策：`--workers 1` + 块间 2s + 轮间 60s（`--round-wait`）
  + 块压到 2500 字 / max_tokens 2000 + 截断 JSON 逐级回退。
  **仍有 4 场（华实）/ 10 场（天省）部分块失败**，全部记进 `report.not_fetched_sessions`，
  不当作已完成；失败场次不命中缓存，网关稳定后重跑自动补齐。
  日常看档案用 `build --all --no-fetch`（秒级，不调 LLM）。
  真实结果：华实 19 场 / 57 条、天省 15 场 / 43 条，`verify` 两实体 0 问题。
  另：`digestcheck` 的「数字待核」有两类格式误报（`443000`→「4.43万」单位换算、
  `700—710`→`710` 区间取值），不等于幻觉。

- WASAPI loopback 采集链路**数学级验证通过**（0.25 振幅正弦 → 峰值精确 0.2500）
- 多引擎 ASR + 词表纠错，XSC 暗语词表 194 校名 / 123 术语 / 247 暗语 / 51 纠错
- ASR 质量治理：幻觉拦截 + 分句修复 + `ts_source` 诚信标注（密度双向收敛 ≈5.46-5.47 字/秒）
- 视频号下载：解密拉流 + GUI 列表/下载/解析 + 系统代理防断网
- GUI 子进程黑框闪烁已消除（S-20261116，一次自检子进程 6 → 0）
- 环境精简 `.venv-trim`（316MB，启动脚本优先用）
- **[S-20261117] 后处理从 615s 降到 51–80s（8–12 倍）**。真凶是串行 27 批，
  不是思考强度；并发 + 退避重试后行数恒为 1048
- **[S-20261117] 录音改 16k**（1.82MB/分钟，省 67%），消费侧软件重采样，
  合成信号验证 440Hz → 440.0Hz / RMS 0.2121
- **[S-20261117] 全流程真实录制 10 分钟跑通**：VAD 自适应、170 校名词表、
  LLM 纠错 103 行 0 失败、meta 全可追溯
- **[S-20261117] 产物与音频分目录**：WAV → `recordings/`，
  md/json/jsonl → `transcripts/`，实际运行验证正确
- **[S-20261126] 三路 Swarm 并行治理 + NAS 端重建验收通过**：
  代理上游 10808 探活与 `txTime` 剩余有效期、NAS 断点续转/原片保留/`.dockerignore`、
  统一完整性 `compute_completeness()` + `json`/`md` 原子写盘 + `asr_text` 保留 +
  `max_tokens` 逐轮放大；全量测试 **512 passed, 2 skipped**，NAS 容器重建后健康检查/宿主机 ffmpeg 编码/中文库下载/出网全绿
- **[S-20261126 午间] 思考强度实测定锚 + 产物自检落地**：
  39 轮档位实测确认保持 `low`（`max` 耗时 10x 且静默零纠错）；新增 `wxlive/artifacts.py` 与 `scripts/lexicon_retro.py`，补全 `_TC2SC` 7 个漏网繁体字并拦截幻觉残余
- **[S-20261126~1127] 加密回放直推 + 手机端联调 + 全端鉴权与摘要重试闭环（v0.4.0）**：
  PC 端补齐代理 2023 一键接管、加密回放 `decrypt_key` 自动解密推送至 NAS（`0b08ed4`、`834d5d3`）；扩充 XSC 词表并统一 `build_vocabulary(60, 40)` 注入（`adfa9b9`）；补齐 `summarize_digest` 分块退避重试、禁用 `max` 思考档位、打通 `WXLIVE_TOKEN` / `WXLIVE_ALLOWED_HOSTS` / `WXLIVE_READ_AUTH` 全端鉴权（`043429f`）；排查今早 `08:07` 串台假停播并输出手机端交接清单，随后在 NAS 重建容器并生效强随机 `WXLIVE_TOKEN` + `WXLIVE_ALLOWED_HOSTS=one.20161213.xyz` + `WXLIVE_READ_AUTH=false`，全量测试 **570 passed**
- **[S-20261128] NAS 令牌可用性修复 + 版本号治理（v0.5.0）**：把「推送 401 / 找不到令牌框」
  从「缺功能」翻案为「旧进程跑旧代码」，并顺着修掉三个隐藏缺陷 ——
  ①令牌框 `width=12` 装不下 43 位令牌且无显示开关；②地址/令牌从不落盘（每次重填）；
  ③「体检」只打免令牌的 `/api/health`，令牌错也显示"在线"（**假绿灯**）。
  体检改为 health + 空 body `POST /api/probe` 两步探针，`401`=令牌问题、`422`=通过；
  真实 NAS 三向验证（空/错/对）全部符合预期。版本号收口到 `wxlive.__version__`
  单一真相源，标题栏改为 `v0.5.0 · <源码指纹>`，指纹可在「改了代码没重启」时一眼识别旧窗口。
  全量 **581 passed**（`21858e6`、`a0a8d31`、`05127e2`）

- **[S-20261130] 运行日志巡检（11-28~11-30）修掉两个真实缺陷**：
  ①**纯标点垃圾句**（`8a05d4e`）—— 跨 9 场产物 6 场命中，共 24 处；
  最典型是主播翻资料的 63 秒停顿被切成 9 个 `.`（每个 0.03-0.07 秒）。
  根因：`sensevoice.py` 只过滤空字符串，纯标点能穿过。
  **关键设计**：按「除标点外无实义字符」判定而非按长度 —— 实测极短句里
  `没放。/好吧？/第二。` 都是真实内容，按长度会误删。
  ②**纠错统计未落盘**（`f1a3644`）—— `nas_runner._run_llm_postprocess`
  收了 `fix_stats` 却就地丢弃，产物 `meta` 只有 `llm_status`。
  后果很实际：`20261130_080446_327420`（1106 句）纠错 **0.657 秒/句**，
  而健康值 0.064-0.076 —— **慢 9 倍却无任何字段可归因**。
  已补 `meta.text`（含 `elapsed_seconds` / `seconds_per_line` / `retry_count` / 失败批）。
  全量 **618 passed**（591 → 618）。

- **[S-20261206] 最近一周 17 场运行复盘：收尾判据两个方向都在骗人**：
  ① 9 场末句「拜拜/明天见」`end_verdict=farewell`，但 `truncated` 从未回写 →
  网页一直挂「录音可能不完整」。改为 `truncated` 跟随末句判据
  （farewell→False；silence_timeout/watchdog + 未道别→True）。
  ② `20261204_190756_244f0f` 在正文中间被 46 秒静音切断，28 分钟后
  `20261204_193852_356e35` 才续录，**中间约 18 分钟内容丢失**，两段都显示 completed
  → 默认阈值 40s→120s，静音收尾也要判末句。
  另：道别词补「到这里/早点休息/晚安」；末句是 `The.` 碎片时回退一句；
  摘要标题规整（重复 H1 + prompt 括号说明）；短稿不再报长度比异常；
  历史回填 61 条（`scripts/repair_job_meta.py`）；新增纠错对挖掘
  （6889 种替换，20 条安全候选见 `docs/词表候选-2026-12-06.md`）；
  compose 日志轮转 3×10MB；根 `.dockerignore` 把构建上下文从 1.6 GB 降下来。
  审查收口补充：已合入 `main` 并统一凌晨 WhisperX 评估与上午运行复盘的文档/FAIL 编号；
  补齐 `jobmeta` 有稿必重算、连续多碎片回退、`user_stop` 落盘与设置页提示文案。
  镜像 `1f0eecd070a1`，全量 **804 passed**（767 → 804）。

**🚧 Work In Progress（进行中）**

- **[S-20261128] v0.5.0 已交付并可用**：NAS 令牌可见/可存、体检能鉴别令牌对错、版本号收口单一真相源 + 标题栏源码指纹。全量 **591 passed**。
- **[S-20261128] 2.6 小时真实长播全链路跑通**（`20261128_073432_00dbef`《让孩子爱上学习》）：
  录制 158.5 分 → ASR 266.4s（RTF 0.028）→ 纠错 349 句 → 摘要 4 分钟。
  `transcript_complete=True`、`tail_gap=1.5s`、`llm_status=ok`、1980 句、繁体 0、幻觉 0。
  **补齐了缺两轮的「真实 1h+ 长播」样本**，DEBT-005 转为 `Partially-closed`。
- **[S-20261128] 新增两个只读运维脚本**：`scripts/watch_nas_job.py`（盯任务到终态）、
  `scripts/audit_nas_job.py`（结构层/内容层两段验收，10 个单测）。
- **手机端优化验收完成**（King 于 08:30 告知），DEBT-009 → `User-verified`。

- **[S-20261130] 巡检确认的健康面（不是"没查"，是查过没问题）**：
  ASR `rtf` 全任务稳定 0.028-0.034；6 场繁体残留 **0**、幻觉 **0**；
  密度 4.48-5.91 字/秒；`tail_gap` ≤6.2s；磁盘清理策略正常（已释放 599.7MB，失败 0）；
  **GUI 进程存活 2 天后源码指纹仍与代码一致**（11-28 首提的指纹机制第一次实战生效）。

- **[S-20261130 下午] DEBT-011 已关闭 + 自检盲区修复**（King 提供 NAS sudo 账密后执行）：
  - NAS 容器重建，三层验收全绿；容器内 `version=0.5.0`，5 个服务端文件 MD5 与本地一致
  - 真实产物验证：`meta.quality` 与 `meta.text` 双双出现，**内容层首次可判定**
  - **归因了上一轮的谜**：`20261130_080446_327420` 慢 9 倍的原因是 `retry_count=3`
    （`seconds_per_line=0.3005`、`elapsed_seconds=332.3`），**不是网关整体慢**
  - **发现并修复自检盲区**（`c56477c`）：`check_segments` 只查繁体/幻觉，
    不查纯标点 → 重跑后 `ok=True` 却仍有一个孤立 `.`。
    补 `punct_only` 判据后，端到端实测日志如实报出
    `[punct_only] '.'` 且 `ok=False`。**自检从"给假绿灯"变成"能抓真缺陷"**。
  - 全量 **632 passed**（618 → 632）
- **[S-20261130 傍晚] 首次转写路径没跑自检（`e961d9f`）**：
  拿新录的 `20261130_153153_c8ea7d`（33.7 分钟）验证时发现
  `meta.text` 有了但 **`meta.quality` 是 null**，日志无自检行。
  查代码：`check_segments` 只在 `repostprocess_job` 里调用，
  **首次转写路径压根没调** —— 之前看到 quality 是因为对那个任务跑过 repostprocess，
  造成"已修好"的错觉。**每场真实直播其实一直缺这个字段。**
  已修并在真机端到端验证（上传合成音频走完整链路）：
  `产物自检通过（1 句，无繁简/幻觉/标点残留）` + `quality` 含 `punct_only` 全字段。
  **这是 FAIL-018 当天第二次被验证**（上轮 `meta.text` 是 GUI 有/NAS 无，
  这轮是 repostprocess 有/首次转写无）。
- **[S-20261130 傍晚] 审计区分历史遗留与新缺陷（`598e2e7`）**：
  扫描 13 场旧产物共 **51 个**纯标点句。**决定不清理** ——
  服务端无改写 segments 的接口，且 `ok=False` 是历史事实，删掉等于抹掉证据。
  改为按 `PUNCT_FIX_AFTER=20261130_152500` 判据区分：
  早于它 → 历史遗留不判失败；晚于它 → 新缺陷判失败。

**🧱 Active Blockers（当前阻塞）**

- ~~DEBT-011（容器未重建）~~ → **已关闭**（2026-11-30 15:12，三层验收通过）
- **🟡 DEBT-012（观察项，判据已修正）**：`stream_ended_404` 会在主播仍在讲时断流。
  已录部分不丢（`tail_gap` 0.5-6.2s），损失的是断流之后。
  **[S-20261201-night] 判据被真实数据推翻并重做**：早先的 `2b5f1fa` 用
  「RMS > 阈值 → 主播可能还在播」，但把 9 场 404 的**末句**逐条打出来看，
  **8 场是明确的下播道别**（「再见」「不见不散」「就讲到这里」），只有 1 场
  真的半句截断。主播说话时当然有声音，所以旧判据在全部 9 场都成立
  → 会给 8 场正常收工的场次都补「建议重新解析地址续录」，**比不说更糟**。
  现改为 `classify_stream_end()` 按**末句内容**判三态（`farewell` /
  `truncated` / `unknown`），真正的判断在转写完成后由
  `_recheck_stream_end()` 补做（录制收尾时还没有逐字稿）。
  **没做自动重连**：404 是「下播」还是「地址失效」服务端不可知。
- 其余待观察项见 A3：DEBT-004（`tk.tcl` 偶发）、DEBT-005（还差 1-2 场长播确认）、
  DEBT-007（字段精简）、DEBT-008（GUI `_run_live`）。
- ~~DEBT-009（手机端）~~ → 已验收，关闭。~~DEBT-010（`git push`）~~ → 已推送，关闭。

- **[S-20261201-night] 运行日志审计 → 5 个 P0 + 标题自动修整**（`223574a`，644 → **719 passed**）：
  King 21:07 让「对最近的运行 log 过一遍」。不照文档念，直接查 29 个真实任务的
  日志与产物，发现 6 条（全部有实机证据）：
  ①**心跳日志永不输出** —— 心跳挂在静音检测的 `elif` 上，而有声音时 `if verdict.checked`
  恒真 → 死代码。任务 `20261201_210433_aadcef` 录到 2506 秒，`logs` 只有 3 条。
  修：提到循环层（放在 `if size > 44` 之外，ffmpeg 卡住时最需要它），独立计时器。
  ②**断流提示大面积误报** —— 见上面 DEBT-012 条目。
  ③**`failed_batches` 无人消费** —— `3da839` 的 `[28,31]`，quality/digest_quality/审计
  全绿；批次 28 里 12 句词表扩写修正被整批丢弃。并入 `QualityReport` 与审计脚本。
  过程中发现审计的 `content_ok` 是硬编码布尔式，新判据不进这一行就等于没加
  （「❌ 打了，结论还是通过」）—— **判据与汇总必须同源**。
  ④**摘要自检看不到截断信号** —— `digest_quality` 完全不读 `meta.text.digest.truncated`。
  但直接判失败也不对：`3da839` 摘要其实五章节齐全、11705 字自然收尾。改为三态
  `hard`（截断+章节缺失）/ `soft`（截断但齐全，疑似误报）/ 不判。
  ⑤**容器跑的不是 main** —— 容器有 `digestcheck.py`/`mdview.py`，`git ls-tree main`
  无此二文件（MD5 与 `middle-slug` 一致）。已移植进 main，md 重排接到**两条**写入路径
  （上一轮是「首次转写缺 quality」，这一轮是「repostprocess 缺 md 重排」—— 同一个坑第二次）。
  ⑥**`auto_title` 是死代码** —— 29 个任务 `auto_named` 全为 `None`。根因是
  `is_placeholder_title()` 只认 `orig_xxx`，真实标题（「粤知升初」）都被判成"已经是好名字"。
  新增 `wxlive/titling.py`，判据改成「有没有日期」，格式
  `2026-12-01 老胡侃升学 - 热门民办盘点`；日期取自 `created_at` 而非当前时间。
  三条保护：`title_locked`（人工改名不被覆盖）/ `source_name`（留底）/ `dry_run`（批量默认不落盘）。
  新接口 `POST /api/jobs/{id}/title-lock`、`POST /api/jobs/retitle`。

- **[S-20261201] 判据缺陷修复 + DEBT-012 低成本处置**（月度复盘时发现的两个假绿灯）：
  ①**审计脚本对截断摘要给绿灯**（`1d3e78b`）—— `audit_nas_job.py` 判 `llm_status`
  写的是 `llm != "partial"`，而真实取值是 `f"partial: {err}"`（带原因后缀），
  永远不等于裸字面量 → **判据恒真**。任务 `20261201_080110_3da839` 摘要被截断
  （1449 句那场），审计一直打 ✅。修法：新增 `llm_state()` 归一成三态
  （`ok` / `partial:` / `skipped:` / 未知），真机复验退出码 **0 → 1**。
  ②**断流收尾说不清主播是否还在讲**（`2b5f1fa`）—— 新增 `annotate_stream_loss()`，
  只在真测到声音时补提示，从没采到样本不臆断。
  **过程中抓到自己的真 bug**：第一版调用点写 `self.silence_rms_threshold`（那是
  `NasSettings` 的字段，runner 上没有），pytest 只吐 warning、5 条纯函数用例全绿。
  补端到端用例 + 判别力验证（注回 bug → FAILED → 恢复 → passed）。
  全量 **646 passed**（636 → 646）。NAS 三层验收全过（镜像 `0a328b3e`）。

- **[S-20261203] 要点自检两个数字缺陷修复**（`469ca5a`）：
  ①**年份/单位不归一 → 误报** —— 逐字稿写「27年」「26年」，摘要归一成「2027」「2026」，
  旧检查只做字面子串比较 → 把正确年份判成「逐字稿中未找到」。新增纯函数
  `_number_candidates()` 双向展开（4 位年份 ↔ 27年/27届，2 位年份仅在
  年/届/级上下文才展开，避免把 `12分` 映射成 2012）+ `_normalize_number_literal()`
  剥单位/百分号。
  ②**跨段拼接造数** —— 上一段 `一梯度上700。` + 下一段 `12分以上` 被模型拼成
  原文不存在的 `700.12`。新增 `stitched_numbers` 检测「只能由相邻段落首尾数字拼出」
  的数字，并**计入 `DigestReport.ok`**；普通未验证数字仍只提示、不判失败。
  真实 12-02 私家探校产物：`unverified ['2027','700.12']` → `['700.12']`，
  `stitched=['700.12']`、`ok=False`。34 份 NAS 产物全扫：2 份差异（均为年份误报消除），
  拼接仅此 1 份命中、**0 假阳性**。
  判别力：注回旧代码 **10 failed / 21 passed**，恢复后 **31 passed**；
  全量 **751 passed / 95.41s**。

- **[S-20261203 追加] 审计消费 `digest_quality`，堵住摘要层假绿灯**：
  `scripts/audit_nas_job.py` 原来只查 `meta.quality` 与 `llm_status`，
  摘要自检 `ok=false` 仍可能整体打绿。新增「摘要层」三态（通过 / 有缺陷 /
  未取到），缺陷项逐条列出并**并入最终退出码**。
  关键发现：落盘 `digest_quality` 可能是**旧版本自检的过期结论** ——
  `20261202_204722_私家探校` 没有 `stitched_numbers` 键、`ok=True`，
  用当前代码重算却是 `ok=false`（`700.12`、ratio 69%）。
  因此遇到旧 schema 时用真实 md 重算，不采信旧 `ok`。
  实测三场：私家探校摘要层**未通过**，12-03 两场**通过**；
  三场结构层仍因既有 `stream_ended_404` 判据为未通过（与本次改动无关）。
  判别力：注回消费逻辑 **11 failed / 22 passed**，恢复 **33 passed**；
  全量 **762 passed / 91.51s**。

- **[S-20261203 追加二] 结构层消费 `end_verdict`，404 后按末句判收工**：
  上一轮两场 12-03 正常场次仍 `EXITCODE=1`，因为只按 `stop_reason` 判截断，
  而这两场 `end_verdict='farewell'`（末句下播道别）。判据改为
  `stop_reason in NORMAL_STOPS or end_verdict == 'farewell'`；
  **不改 `NORMAL_STOPS`**，`truncated` / `unknown` / 缺失仍严格判。
  打印行带实际 `end_verdict`。实测：私家探校 **exit 1**（摘要层 700.12 拦住），
  12-03 两场 **exit 0**。新增 5 条用例；注回判据 **1 failed / 37 passed**，
  恢复 **38 passed**；全量 **767 passed / 99.85s**。

- **[S-20261203 部署] NAS 容器重建完成（镜像 `39c127933791`）**：
  `active_count=0` 后执行，三层验收全过 —— health ok、`job_count` 34→34、
  容器内 `stitched_numbers` 9 处 / `classify_stream_end` 7 处、
  真实调用 `ALL_RUNTIME_CHECKS_PASSED`。
  额外用容器内生产函数 `_attach_digest_quality` 对三份真实产物重算（只写 /tmp）：
  私家探校 `ok=false / stitched=1 / ratio=0.691`，12-03 两场
  `ok=true / stitched=0` → `WRITE_PATH_OK`。
  **剩余**：等下一场真实录制落盘，确认 `meta.digest_quality` 首次写盘即含
  `stitched_numbers`（现有三场仍是旧 schema）。

**🗂️ Latest Daily Review（最近一份日复盘）**

- `docs/daily__pipeline_reviews/2026-12-06.md`（**本轮回溯**：最近一周 17 场任务复盘、
  `truncated` 跟随 `end_verdict`、静音 40→120s 的切段证据、历史回填 61 条）← **接手先读这份**
- `docs/词表候选-2026-12-06.md`（40 份真实逐字稿挖出的 6889 种纠错对，20 条安全候选）
- `docs/同类项目借鉴-2026-12-06.md`（stream-rec / olive / LiveRecorder / finesub / FunASR）
- `docs/daily__pipeline_reviews/2026-12-06-whisperx-eval.md`（**凌晨评估**：WhisperX 引入可行性评估 → **不引入**；
  600s 真实录音四方案同台，含两个度量陷阱复盘）
- `docs/ASR对比-WhisperX-vs-SenseVoice-2026-12-06.md`（完整对比报告 + 原始数据索引）
- `docs/daily__pipeline_reviews/2026-12-03.md`（年份归一 + 跨段拼接防线、
  34 份真实产物扫描、判别力验证）
- `docs/daily__pipeline_reviews/2026-12-01-night-retro.md`（7 个缺陷的共性、
  三条可复用判据、测试工具自身的两个坑、执行层两条经验）
- `docs/daily__pipeline_reviews/2026-12-01-night.md`（S-20261201-night 过程记录 + 部署细节）
- `docs/optimization-plan-2026-12-01-night.md`（计划书与文件所有权矩阵）
- `docs/daily__pipeline_reviews/2026-12-01.md`（S-20261201-1745）

**🚀 Next Prompt Recommendations（下一轮建议 Prompt）**

> 上一版这里有 4 项已完成（DEBT-011 重建、慢 9 倍归因、DEBT-005 长播样本、DEBT-012 文案），
> 编号还重复了两个 3/4。S-20261201 已清理，只留真正待办的。

**🆕 本轮新增（S-20261206）**

1. **🔴 词表候选回流（P1）**：`docs/词表候选-2026-12-06.md` 的 20 条同音词组
   交给 09-WeChat_analysis 主表 → `corrections_asr_only` → `sync_lexicon.py` 门禁同步。
   验收：同步后跑一场真实直播，`mine_corrections.py` 里这些候选 count 归零。
2. **🔴 录音分段 + 合并（P1）**：静音判停后若 URL 仍有效，续录到分段文件再合并，
   根治「一场直播被切成两段、中间十几分钟丢失」。先确认 `ctt` 有效期。
3. **🟡 下一场后跑一次 `repair_job_meta.py`（P2）**：应输出「没有需要修复的字段」。
   **改 `jobs.json` 后必须重启容器**，否则内存副本会覆盖回旧值。

**📌 凌晨评估结论（S-20261206-am）：WhisperX 评估完毕，不引入**

> 详见 `docs/ASR对比-WhisperX-vs-SenseVoice-2026-12-06.md`。600s 真实直播录音四方案同台：
>
> | 方案 | 汉字 | 繁体 | 标点 | 句数 | RTF | 体积 |
> |---|---|---|---|---|---|---|
> | Gemini(云端) | 3407 | 0 | 340 | 188 | 0.041 | — |
> | **SenseVoice(生产)** | **3393** | **0** | **328** | **131** | **0.087** | **239 MB** |
> | WX-small | 3155 | 260 | 0 | 28 | 0.582 | 824 MB |
> | WX-large-v3 | 3247 | 210 | 0 | 28 | 1.748 | 3.26 GB |
>
> **一句话**：WhisperX 中文水平与 SenseVoice 相当（繁转简后 CER 0.084，
> 而 SenseVoice↔Gemini 两个独立引擎互差 0.067），但 13.6 倍体积 / 20 倍耗时 / 0 标点。
> 两个卖点都不成立：词级时间戳 SenseVoice 原生就有（逐字差 <0.1s），说话人分离本项目不需要。
>
> **两条新增可复用判据（已写入日复盘）**：
> 1. 不能用 60s 分桶字数推断「是否漏段」——对跨窗口长段落有系统性偏差。
>    正确判据是逐字对齐后找 ≥25 字整段删除（实测 small/large-v3 均 0 处）。
> 2. 跨模型 CER 必须先繁简归一，否则繁体字形会被误算成识别错误
>    （large-v3 CER 0.178 → 0.084）。

**🆕 上一轮新增（S-20261203）**

- **✅ 部署本轮 `digestcheck` 到 NAS（2026-12-03 已完成）**：容器重建为
  镜像 `39c127933791`，三层验收全过；容器内 `_attach_digest_quality`
  对真实产物重算得到 `stitched_numbers` 与预期一致。
  剩余：下一场真实产物确认首次写盘即含该字段。
- **✅ `audit_nas_job.py` 已消费 `digest_quality`（2026-12-03 第二轮）**：
  摘要层三态并入退出码；旧 schema 自动用真实 md 重算。私有产物实测判失败。
  （原缺口：只查 `meta.quality` 与 `llm_status`，摘要 `ok=false` 仍打绿。）

1. **✅ NAS 部署本轮改动（2026-12-03 已完成）**
   > 容器已重建（镜像 `39c127933791`），`469ca5a` + 审计改动生效。
   > 三层验收：health 200 → 容器内 `stitched_numbers` 9 处 /
   > `classify_stream_end` 7 处 → 容器内真实调用 `ALL_RUNTIME_CHECKS_PASSED`。
   > 容器内生产函数对三份真实产物重算 `WRITE_PATH_OK`。
2. **🔴 历史 29 个任务批量修整标题（先 dry-run 给 King 看）**
   > "`POST /api/jobs/retitle` 默认 `dry_run=true`，先出对照表确认再 `--apply`。
   > 会跳过 `title_locked` 与已带日期的。注意 `source_name` 只留第一次的值 ——
   > 反复覆盖后原始名就找不回来了。"
3. **🟡 GUI：标题锁定与 AI 重命名按钮**（接口已就绪，前端未接）
   > "`POST /api/jobs/{id}/title-lock` 与已有的 `/auto-title` 都已可用；
   > 前端需要在标题旁显示「🔒 已锁定」并提供一键解锁。"
4. **🔴 合并 `5b250ab`（中文标题 400 / 录制中详情 500 / PortAudio 并发闪退）**
   > "分支 `continue-optimization-fix-nas-ui-bugs` 上的 `5b250ab` 是 11-24 的提交，
   > **已核实 main 里确实没有这些修复**（`grep _path_or_none wxlive/server.py` = 0 命中）。
   > 直接 cherry-pick 会在 `test_nas_server.py` / `nas_runner.py` / `server.py` 三个文件全冲突
   > （main 已大幅演进）。需要人工解冲突，或按同样思路在新代码上重做一遍。
   > 注：`mdview.py` / `digestcheck.py` 已在 S-20261201-night 移植完成，剩下的才是这三个 bug。"
5. **字段精简（DEBT-007，已分析未实施，连续五轮遗留）**
   > "删掉 segments 里的 `speaker`（实测 0/1048 非空）和逐句 `ts_source`（提到 meta 记一次）；
   > `raw_text` 改为非空才写；json 写出从 `indent=2` 改 `separators`。
   > 改完必须验证句子一条不少 —— 现在有 1980 句的真实长播产物作基准。"
6. **`txTime` 剩余有效期 + Clash 断网橙色告警条真机实测**（连续五轮遗留）
   > "在正式目录启动桌面 GUI：①查看直播条目上的 `txTime` 剩余有效期显示；
   > ②退出 Clash 让 10808 断掉，确认顶部代理状态条变橙色告警且「一键还原」可用；
   > ③恢复 Clash 后告警解除。"
7. **手机端带 `X-WXLIVE-Token` 真机推送验收**（RESUME 的 One Next Action，未执行）
   > "手机端滑切一个直播间，带 `X-WXLIVE-Token` 推到 `http://one.20161213.xyz:16666`；
   > 验收：弹窗标题/流与实际录制一致、NAS 日志无 401/串台、
   > 结束后 `meta.transcript_complete == true`、`meta.quality.ok == true`、
   > `llm_status` 不是 `partial:` 开头。"
8. **DEBT-012 后续观察**（判据已改为末句内容，等真实样本）
   > "等下一场以 `stream_ended_404` 收工，检查 `end_verdict` 是否为 `farewell`。
   > **注意**：若这场是 King 主动停止的（`user_stop`），`end_verdict` 会是
   > `user_stopped` —— 这类场次本来就没有下播话术，不该被当成截断。
   > 若 `truncated` 占比真的高，再评估「断流时重新解析地址」是否值得做。"

### A3. 🔍 Quality & Gap Analysis（质量缺口）

**已有的好习惯（继续保持）**

- 定量验证优先于"看起来对了"（正弦信号验证采集链路、whisper 基准验证 ASR）
- 桩函数只能验证分支，判据松紧必须用真实数据校准
- 防回归测试盯"因"不盯"果"（盯子进程数，不盯"快不快"）

**当前缺口**

- **真实长跑样本不足**。验证窗口普遍偏短（75 秒、10 分钟），
  真机连续数小时的行为只有回放场景验证过。**S-20261117 又验证一次这个缺口**：
  10 分钟录制里就遇到网关 RTF 飙到 3.8 导致收尾截断，2.4 小时场景下概率更高。
- **GUI 侧测试的环境依赖脆弱**。`tk.tcl` 偶发失败说明 Tk 测试环境不够稳。
- **`README.md` 承担了双重职责**（GitHub 说明 + 事实上的唯一文档入口），
  但缺少面向"下一个接手者"的状态快照——本 Handover Book 是补充。
- **[S-20261117 新增] 产物完整性缺自动校验。** 现在要靠人拿
  `音频时长` vs `转写末句时间` 对比才能发现截断。
  应加一条自动检查：两者差值 > 阈值就告警。
- **[S-20261128 新增] 假绿灯仍是最高频的一类错误。** 本轮又抓到一例：
  「体检」打的是免令牌的 `/api/health`，令牌错也显示"在线"，一推送就 401。
  **可复用判据：绿灯必须来自与失败同一层的检查**；
  用上一层（机器在线）的绿灯推断下一层（鉴权通过）= 假绿灯。
- **[S-20261128 新增] 前端硬编码版本号必然过期。** 标题栏 `1.0` 从首次提交
  起 12 天没动过，同期包版本已到 0.4。**判据：版本号只允许一处定义**，
  并加测试断言"标题栏版本 == 包版本"+"源码里不存在硬编码版本字面量"。
- **[S-20261130 新增] 「只过滤空字符串」不够。** `if not text: continue` 看着规范，
  但纯标点/纯空白能穿过。**凡有"丢弃无效输出"的意图，判据要写"是否含实义字符"。**
  配套硬规则：**写"丢弃器"时第一件事是列出「绝不能丢的样本」并写成测试**
  —— 本轮实测极短句里 `没放。/好吧？/第二。` 都是真实内容，按长度过滤会误删。
- **[S-20261130 新增] 契约必须覆盖所有执行路径。** `meta.text` 的契约写在
  `test_text_meta_config.py` 开头，GUI 遵守、NAS 没遵守，而测试只覆盖
  `Session.close()` 一层。**同一语义有多条写入路径时，每条都要单独断言。**
- **[S-20261130 新增] 跨场次比性能要先归一化。** 纠错 12.1 分 vs 3.2 分看着差 4 倍，
  换成「秒/句」是 0.657 vs 0.076 —— **差 9 倍**，异常立刻显形。
- **[S-20261130 新增] 假绿灯的固定结构：验证路径 ≠ 使用路径。**
  当天修 5 个 bug，**3 个是同一形状** —— 我验的路径恰好绕过了缺陷所在的层：
  ①验宿主机文件、真实用容器镜像；②验 `ok=True`、产物里仍有垃圾；
  ③验手动 postprocess、自动转写没接。
  **决定性物证**：4 场任务只有「我手动碰过的那场」有 `quality`。
  详见 `docs/daily__pipeline_reviews/2026-11-30-复盘总结.md`。
  **判据：说「我验过了」必须能回答「如果缺陷存在，我这个检查能不能看出来」。**
- **[S-20261130 新增] 断流原因要看断流前一刻的状态。** `stop_reason=stream_ended_404`
  不区分「正常下播」和「提前失效」。判据是断流前最后一条静音监测的 RMS。**光看终止码会误判。**

**🏗️ 技术债务台账**

- **[DEBT-001]** 系统代理还原依赖 GUI 在线 | Introduced: S-20261116-1612 | Status: `Open`
  - 📍 Location: `wxlive/systemproxy.py`
  - ⚡ Impact: Medium。GUI 没开时若抓流工具崩溃，用户不知道代理停在 2023
  - 💡 Suggested Fix: 已有 GUI 状态条兜底（本轮修好后才真正生效），暂不加常驻守护

- **[DEBT-002]** 词表靠手工维护，无自动发现新词 | Introduced: 早期 | Status: `Open`
  - 📍 Location: `lexicon/`
  - ⚡ Impact: Low。新暗语需人工补充
  - 💡 Suggested Fix: 从高频未登录词里半自动挖掘候选

- **[DEBT-003]** 句级时间戳是估算值（`ts_source="estimated"`） | Status: `Open`（有意为之）
  - 📍 Location: `wxlive/gemini_asr.py`
  - ⚡ Impact: Low。已明确标注，块级锚点可信
  - 💡 Suggested Fix: 不修。实测误差中位 19.3s/最大 59.0s，改成"精确"是伪精度

- **[DEBT-004]** pytest 全量偶发 `TclError: Can't find a usable tk.tcl` | Introduced: 未知（早于 S-20261116） | Status: `Open`
  - 📍 Location: Tk 测试环境（`tests/test_gui_fetch.py` fixture）
  - ⚡ Impact: Low（不影响产品，只影响 CI 稳定性）。约 1/3 概率 1 个用例失败
  - 💡 Suggested Fix: 单独开一轮专查。**注意：不要用 skip 掩盖**
  - 🗓️ S-20261117 复查：**仍未定位**。本轮三种结果都出现过
    （`277 passed,1 error` / `292 passed,1 error` / `293 passed`）。

- **[DEBT-005]** 收尾超时的实际触发率未知 | Introduced: S-20261117 | Status: **`Partially-closed`**（2026-11-28 首个真实长场样本通过）
  - 📍 Location: `wxlive/pipeline.py`（`drain_timeout` / `transcript_complete`）
  - ⚡ Impact: Medium。已知 10 分钟测试里会触发；真实 1–2.4 小时场景未测
  - 💡 Suggested Fix: 收集 2–3 次真实长场次的 `meta.transcript_complete`，
    若频繁为 False 则需要更激进的方案（如录制结束自动排队补转）
  - ✅ **2026-11-28 首个样本（`20261128_073432_00dbef`，2 小时 38.5 分）通过**：
    `transcript_complete=True`、`tail_gap_seconds=1.5s`、`rtf=0.028`、
    `llm_status=ok`、1980 句、无 `error`。
    → 说明 1h+ 场景下收尾**没有**出现截断，D-011 的 `drain_timeout` 改造有效。
  - ⏳ 仍需再收集 **1-2 场**长播确认不是偶然（N=1 不足以定论）。
  - ⚠️ 该场 `meta.quality` 缺失，原因是 NAS 容器未重建（见 DEBT-011），与本条无关。

- **[DEBT-006]** 看门狗只检测 stream 存活，不检测"活着但静音" | Introduced: S-20261117 | Status: `Open`（**有意不改**）
  - 📍 Location: `wxlive/audio_capture.py::_guard_loop`
  - ⚡ Impact: Medium。微信暂停/切设备时不会自动重连，只能靠静音自动停止兜底
  - 💡 Suggested Fix: **先不改**。直播有正常静默期（念评论/喝水/看弹幕），
    贸然重连会打断正常录制。现在有 `stop_reason` 可归因，
    先收集 2–3 次真实 stop_reason 再决定

- **[DEBT-007]** 字段冗余未清理 | Introduced: S-20261117 | Status: `Open`
  - 📍 Location: `wxlive/session.py::add_segments`
  - ⚡ Impact: Low。`speaker` 0/1048 非空、`ts_source` 全为常量；
    json 336KB 可降到 132KB
  - 💡 Suggested Fix: 删 `speaker`、`ts_source` 提 meta、`raw_text` 非空才写、
    json 去 `indent=2`。**改完必须验证 1048 句一条不少**

- **[DEBT-008]** `_run_live`（GUI 录制+转写）缺端到端实测 | Introduced: S-20261117 | Status: `Open`
  - 📍 Location: `wxlive/gui.py::_run_live`
  - ⚡ Impact: Medium。`audio_dir` 修复对它有效，但未经真实点击验证
  - 💡 Suggested Fix: GUI 点一次 5 分钟录制，确认产物落点与"打开逐字稿"

- **[DEBT-009]** 手机端插件硬编码微信 `8.0.62`（`versionCode=2881`）R8 混淆符号且暂缺加密回放提取 | Introduced: S-20261127-1430 | Status: `User-verified`（2026-11-28 关闭）
  - 📍 Location: 手机端 `wechat_live_nas_pusher` (`HookEntry.java`)
  - ⚡ Impact: Medium。微信大版本升级即失效，且手机端暂不能直接推送加密回放的 `decrypt_key`
  - 💡 Suggested Fix: 手机端补齐微信版本校验、特征签名动态查找及回放 `decodeKey` 提取
  - ✅ 关闭依据：King 于 2026-11-28 08:30 明确告知「手机端已经完成优化验收」。
    **证据级别：用户口头确认**，手机端为独立项目不在本仓库，本机无法复现验证。
    风险描述保留 —— 「微信大版本升级即失效」是结构性约束，不会因本次验收消失。

- **[DEBT-011]** NAS 容器镜像未重建，导致 `meta.quality` 自检数据缺失 | Introduced: S-20261128-0824 | Status: **`Closed`（2026-11-30 15:12 修复并三层验收）** ✅
  - 📍 Location: NAS `wxlive-nas` 容器镜像（`/vol1/1000/docker/wxlive-nas/docker/docker-compose.yml`）
  - ⚡ Impact: **High**。`nas_runner.py:1505` 的 `doc["meta"]["quality"] = q.to_meta()`
    自 `49cecb6`（2026-11-26 12:28）就在代码里，但容器未重建 → 该行从未执行。
    后果：产出物**永久缺失 `quality` 字段**（`trad_residual` / `hallucination_residual` /
    `ok`），无法跨场次比对内容质量，也无法自动发现「574 句繁体」「幻觉混入正文」这类缺陷。
  - 🔍 决定性证据（非推断）：`20261128_073432_00dbef` 的任务日志从
    「ASR 完成 1980 句，RTF=0.03」**直接跳到**「AI 要点生成完毕 → 全部完成」，
    中间没有 `q.summary()` 那行输出；且产物 json 的 `meta` 键里无 `quality`。
    同时宿主机 `artifacts.py` 存在、`nas_runner.py` 含 `check_segments` → 文件是对的，镜像旧。
  - 💡 Suggested Fix:
    ```
    cd /vol1/1000/docker/wxlive-nas/docker && sudo docker compose up -d --build
    ```
    **`docker restart` 无效** —— 容器是 `COPY` 代码进镜像的，不是挂载。
    验收三层：①宿主机文件 MD5 与本地一致 ②容器内 `import wxlive.artifacts` 成功
    ③跑一场短录，产物 `meta` 含 `quality` 键且日志出现 `summary()` 行。
  - ✅ **关闭证据（2026-11-30，King 提供 NAS sudo 账密后执行）**：
    - **先确认无活跃任务**（`active_count=0`）才动手，避免打断录制/转写
    - **先验证 NAS 代码版本**：NAS 的 `nas_runner.py` 与 git `043429f` **逐字节一致**
      → 确认没有本地缺失的独立改动，可安全同步（这一步避免了覆盖掉 NAS 侧未入库的修补）
    - 同步 5 个服务端文件（`__init__` / `config` / `userconfig` / `nas_runner` / `sensevoice`
      + 后续 `artifacts`），逐个校验 MD5 一致；`gui.py` / `gui_fetch.py` / `audio_capture.py`
      **不同步**（桌面端专用，NAS 无 GUI、无 pyaudiowpatch）
    - `docker compose up -d --build` ×3（分批同步，每批验证后才继续）
    - **三层验收全绿**：
      ① 宿主机 MD5 全部与本地一致
      ② 容器内 `version=0.5.0`、`_is_punct_only`、`check_segments`、
         `stats_out`、`seconds_per_line` 全部存在
      ③ **真实产物验证**：重跑 `20261130_080446_327420` 的 postprocess 后，
         `meta.quality` 与 `meta.text` 双双出现，内容层从「未取到数据」变为可判定
    - 顺带拿到上一轮查不到的归因数据：`meta.text.fix` 显示
      `retry_count=3`、`elapsed_seconds=332.3`、`seconds_per_line=0.3005`
      → **慢的原因是重试 3 次，不是网关整体慢**

- **[DEBT-012]** `stream_ended_404` 在主播仍在讲时断流 | Introduced: S-20261130-1500 | Status: **`Reduced`（方向 3 已落地，等观察）** | Updated: S-20261201-1745
  - 📍 Location: `wxlive/nas_runner.py`（拉流与重连策略）、`wxlive/liveurl.py`（地址解析，仅本机有）
  - ⚡ Impact: Medium。7 场里 **4 场**以 404 结束。已录部分不丢
    （`tail_gap` 0.5-6.2s，`transcript_complete` True），
    损失的是**断流之后那段没录到**。
  - 🔍 判据（区分「正常下播」与「提前失效」）：看断流前最后一条静音监测的 RMS。
    实测 `20261130_080115_0133cb` RMS 0.1029、`20261128_073432_00dbef` RMS 0.08925
    —— **有声音 = 主播还在讲**，不是正常收工。光看 `stop_reason` 会误判。
    今日两场同为 404（`20261201_080219_eb6d8e` / `20261201_080110_3da839`），
    内容层均干净、`tail_gap` 8.4s / 0.5s。
  - ✅ Done（S-20261201 方向 3）：新增 `annotate_stream_loss()`
    （`2b5f1fa`），断流收尾时若 `last_heard_rms >= silence_rms_threshold` 就补
    「断流前一刻仍有声音（RMS x.xxxx），主播可能还在播 —— 建议回微信确认」。
    **`last_heard_rms == 0`（从没采到样本）→ 原样返回，不臆断。**
    NAS 已重建（镜像 `0a328b3e`），容器内实跑验证通过。
  - 🚫 没做自动重连（方向 1/2）：404 是「主播下播」还是「签名地址失效」
    服务端不可知。贸然重连会对已下播场次反复重试，白耗资源还制造假「正在录制」。
    **先让人能判断，再决定要不要自动化。**
  - ⏭️ Next：等下一场 404 收工，检查新文案是否出现且准确。
    若确认主播确实还在讲 → 再评估「断流时重新解析地址」（需先把 `liveurl` 能力搬到 NAS 端）。

- **[DEBT-010]** 公网只读免密暴露面与本地 9 个提交未推送远端 | Introduced: S-20261127-1430 | Status: `Open`
  - 📍 Location: NAS `.env` (`WXLIVE_READ_AUTH=false`) / 本地 `main` 分支
  - ⚡ Impact: Medium。公网知晓地址/端口者可免密浏览任务与下载逐字稿；本地提交尚无远端备份
  - 💡 Suggested Fix: 立即 `git push` 同步远端；若后续公网访问人数扩大，可随时切回 `WXLIVE_READ_AUTH=true` 或在反代层加独立鉴权

### A4. 📊 Skill Dashboard（效用仪表板）

| Skill 名称 | 累计触发 | 用户满意 | 用户纠正 | 效用评分 |
|---|---|---|---|---|
| king-workstyle | 多次（跨会话） | — | — | ⭐⭐⭐⭐⭐ |
| project-save | 3 | — | — | — |
| wxlive-nas-deploy-verify | 2（S-20261126 午间 / S-20261127） | — | — | ⭐⭐⭐⭐⭐ |
| wechat-live-recorder | 多次 | — | — | ⭐⭐⭐⭐⭐ |
| windows-audio-capture | 多次 | — | — | ⭐⭐⭐⭐⭐ |
| tkinter-gui-testing | 多次 | — | — | ⭐⭐⭐⭐⭐ |
| herdr | 2（S-20261117 两次派工） | — | — | ⭐⭐⭐⭐ |

> 本轮未触发的 Skill 保持空白由后续 session 补齐。满意度需用户显式反馈后才计分，不自行判定。
>
> **herdr 评四星的理由**：两次派工都一次做对（4 项改动 / 并发改造），
> 且主动报告了自己测出的数字比预期差 —— 这是诚实的。
> 但**它的端到端验证只跑 1 次，不能替代多次交叉验证**：
> S-20261117 的失败批问题就是复跑才发现的。
> → 验收惯例：**agent 的验证结果必须由我独立复跑一次才算数。**

### A5. 🧪 Experiment Log（实验日志）

| 时间 | Skill | 尝试 | 结果 | 保留? |
|------|-------|------|------|-------|
| 23:10 | — | 探针用 `sys.executable` 起子进程测控制台 | **假阴性**：`sys.executable` 是 `pythonw.exe`，GUI 子系统永不分配控制台，测出"都有/都没有" | discard |
| 23:15 | — | 探针用 `EnumWindows` 抓 `ConsoleWindowClass` 按 PID 过滤 | **假阴性**：控制台窗口归属 `conhost.exe` 不是子进程，抓到 0 个 | discard |
| 23:20 | — | 子进程 `sleep 1.2s` 后再枚举 + 改用 `GetConsoleWindow()` | **成功**：三组对照精确复现差异（python.exe/0 → False；pythonw/0 → True；pythonw/no-window → False） | keep |
| 23:28 | — | 修复候选：给 `reg query` 加 `CREATE_NO_WINDOW` 即可 | **不彻底**：止住闪烁但仍每分钟起 6 个子进程，耗时 180ms | discard |
| 23:30 | — | 修复方案：改 `winreg` 直读 + 统一 `winproc` 封装 | **采纳**：6 → 0 子进程，180ms → 0.94ms，且全部调用点收编 | keep |
| 11:20 | — | 思考强度：直接信 `reasoning_effort="medium"` 生效 | **假象**：magpie 返回 200 但档位非法，两次跑 33.7s/63.6s 不稳；`max` 直接 403 | discard |
| 11:25 | — | 思考强度：三档各跑 40 行做逐行 diff | **成功**：low 改对 2 行 > medium/high 各 1 行 → 退回 low | keep |
| 12:40 | — | 格式压缩：各格式转写一次算相似度（86.6–92.1%） | **不可用**：没测 A/A 基线，噪声 ±3.8% 淹没差异（FAIL-004） | discard |
| 13:00 | — | 格式压缩：同格式跑 6 次 + 格式 A×B 交叉 36 对 | **成功**：10 组全在 ±1pp 内 → 证明格式差异测不出来 | keep |
| 14:00 | — | 格式选型：按体积最小选 Opus-24k（3%） | **否决**：崩溃后丢约 1 秒，直播最怕丢结论那句 | discard |
| 14:05 | — | 格式选型：FLAC（无损） | **否决**：崩溃后 ffprobe duration=N/A，彻底损坏 | discard |
| 14:10 | — | 格式选型：16k WAV（21%） | **采纳**：无损 + 崩溃 30s 完整可读 + 省 67% | keep |
| 15:00 | — | 录制端直接以 16k 打开 WASAPI | **失败**：`[Errno -9997]`，只能原生率打开 | discard |
| 15:05 | — | 消费侧 `StreamResampler` 软件重采样 | **采纳**：0.050ms/块，SNR 181dB，440Hz→440.0Hz 验证通过 | keep |
| 15:40 | — | 用 PowerShell 播放器播测试音验证采集 | **假阴性**：录到自己 `[console]::beep` 的 523Hz（FAIL-005） | discard |
| 15:45 | — | 合成信号直接走代码路径 | **成功**：绕开不确定的播放端 | keep |
| 17:00 | — | 全流程实测：看到 md/jsonl 正常即认为跑通 | **错判**：音频 592s 而转写只到 404.9s，json 根本未生成 | discard |
| 17:05 | — | 补转 405s 之后 + 重建完整产物 | **成功**：证实音频完好，问题在收尾被截断 | keep |
| 11-26 12:20 | — | 39 轮档位实测 + `group/deepseek` `max` 档对比 | **证伪 `max`**：`high` 与 `low` 在 A/A 噪声内；`max` 耗时 10 倍且 2 批零纠错，全端禁用 `max` | keep |
| 11-27 11:00 | — | 检查 NAS 08:07 任务《小林升学》不自动停止原因 | **证伪“静音判停坏了”**：末尾 RMS 0.017~0.096 且实时音频是英语课《滚雪球造句法》，根因是手机端未修串台前推错了流 | keep |
| 11-27 12:55 | wxlive-nas-deploy-verify | 公网鉴权初配 `WXLIVE_READ_AUTH=true` | **违背浏览习惯**：打开网页即弹密码框，用户反馈太繁琐 | discard |
| 11-27 13:02 | wxlive-nas-deploy-verify | 调整为 `WXLIVE_READ_AUTH=false` + `WXLIVE_TOKEN` 锁写操作 + `WXLIVE_ALLOWED_HOSTS` | **采纳**：网页免密只读 200，写操作无令牌 401 / 有令牌通过 | keep |

---

## Zone B — Cumulative Knowledge Base（累积模式，只增不删）

### B1. 🧠 Decision Ledger（决策账本）

- **[DEC-001] 读系统代理改用 winreg 直读，不用 reg.exe** | Session: S-20261116-2345 | 2026-11-16
  - 🔍 Context: 每 60 秒自检起 6 个 `reg query`，在 `pythonw` 下每个都分配控制台窗口 → 屏幕每分钟闪 6 下
  - ✅ Decision: `systemproxy.read_all()` 用 `winreg.OpenKey` 同进程读三个值
  - ❌ Alternatives: ①只给 `reg query` 加 `CREATE_NO_WINDOW`（仍起 6 进程、180ms，浪费且脆弱）；②降低自检频率到 5 分钟（牺牲防断网时效）
  - 📌 Status: `Active`

- **[DEC-002] 子进程统一走 wxlive/winproc.py，不给扫描器开例外** | Session: S-20261116-2345 | 2026-11-16
  - 🔍 Context: 全仓扫描测试拦下 3 处裸 `subprocess`（macOS/Linux 分支 + ffmpeg 录流），当时那些平台不受影响
  - ✅ Decision: 全部收编进 `winproc.run/popen`，测试不留白名单
  - ❌ Alternatives: ①给扫描器加平台判断跳过非 Windows 分支（口子一开规则形同虚设，且 ffmpeg 录流是真的会闪）；②只修 Windows 相关的那处
  - 📌 Status: `Active`

- **[DEC-003] 不覆盖 README.md，状态快照另存 Handover Book** | Session: S-20261116-2345 | 2026-11-16
  - 🔍 Context: project-save skill 要求维护 `ReadMe.md`，但项目已有 `README.md`（21KB，面向 GitHub 用户）。Windows 文件名大小写不敏感，实测两者 inode 相同（`1688849861429484`）→ **是同一个文件**
  - ✅ Decision: 保留 `README.md` 原样不动；交接状态写进 `Handover Book.md` + `docs/daily__pipeline_reviews/`
  - ❌ Alternatives: ①按 skill 覆盖 `README.md`（会摧毁 GitHub 说明，不可接受）；②重命名现有 README（破坏 GitHub 仓库导航和外部链接）
  - 📌 Status: `Active`。**下次接手者不要"按 skill 补 ReadMe.md"，那会覆盖 GitHub 文档**

- **[DEC-004] 修黑框时连带修了 _ui_queue 初始化顺序 bug** | Session: S-20261116-2345 | 2026-11-16
  - 🔍 Context: 验证修复效果时发现状态条恒为「读取中…」，追下去是既有 bug（启动探测早于 `_ui_queue` 创建），导致防断网自检**从上线起就没生效过**
  - ✅ Decision: 一并修，并把 5 个状态变量提前到 `_build_fetch_tab()` 开头
  - ❌ Alternatives: 只报不改（问题会被交接遗漏，而且"防断网"是 DEC 里明确要的中心能力，不能是假的）
  - 📌 Status: `Active`

- **[DEC-005] 思考强度退回 `low`，不在 deepseek 上塞非法档位** | Session: S-20261117-1900 | 2026-11-17
  - 🔍 Context: 用户把 `reasoning_effort` 改成 `medium` 想试效果，但 magpie 调用日志显示仍走 low
  - ✅ Decision: 退回 `low`。`/v1/models` 声明 `group/deepseek` 只有 `["low","high","max"]`，
    **没有 medium**；实测传 medium 返回 200 但行为不稳（33.7s/63.6s，reasoning 2751/5559），
    传 max 直接 403。质量对比 40 行：low 改对 2 行、medium/high 各 1 行，**low 反而更准**
  - ❌ Alternatives: ①继续用 medium（行为不保证，且更慢）；②换 `group/hydrogen`
    （支持真 medium/xhigh，但 ASR 已在用它，混用会争抢）——若要更强推理应换模型而非塞非法档
  - 📌 Status: `Active`。**判断档位合法性只看 `/v1/models` 的 `reasoning_levels`，
    不要凭"传了不报错"当支持**

- **[DEC-006] 后处理慢的根因是串行批处理，用并发 + 退避重试解决** | Session: S-20261117-1900 | 2026-11-17
  - 🔍 Context: 用户问"22 分钟纠错是否必须"。时间线证明 10 分 15 秒全在后处理
    （1048 行 ÷ 40 = 27 批串行 HTTP）
  - ✅ Decision: `ThreadPoolExecutor` 并发（最终 12 路）+ `retry_delays=(1.0,4.0)` 退避重试
  - ❌ Alternatives: ①减少行数/合并批（会降低纠错精度）；②换更快模型（质量未知）；
    ③只并发不重试（实测会漏纠 4–12%）
  - 📌 Status: `Active`。实测 615s → **51–80s**，行数恒 1048
  - ⚠️ 关键教训：**并发改造会掩盖失败率问题**。原逻辑把网关瞬时抖动
    （返回 23 行/40、HTTP 502/403）当永久失败整批丢弃，
    表现是"纠错处数变少"而非报错。**改性能前必须先测失败率**

- **[DEC-007] ASR 并发从 4 提到 8（推翻代码里的旧注释）** | Session: S-20261117-1900 | 2026-11-17
  - 🔍 Context: `gemini_asr.py` 原注释写「实测 4 路最优（2.04x），**8 路反而因争抢回落到 1.59x**」
  - ✅ Decision: 复测后提到 **8 路**。真实录音 2400s / 22 块，每档跑 2 次：
    4 路 69.2s / **8 路 37.2s（1.86x）** / 12 路 37.5s（1.85x）
  - ❌ Alternatives: 保持 4 路（慢一倍）；提到 12 路（无额外收益，块数不够跑满）
  - 📌 Status: `Active`
  - ⚠️ 教训：**代码注释里的"实测数据"会过期。** 那条注释可能是旧网关状态下的结论。
    不能因为"注释说测过"就跳过复测。短音频（11 块）测不准，必须用长音频测

- **[DEC-008] 录音改 16k，采用 16k WAV 而非 Opus/FLAC** | Session: S-20261117-1900 | 2026-11-17
  - 🔍 Context: 用户问能否改 mp3/ogg 省空间。四层验证（确定性测量/噪声基线/交叉比对/工程可行性）
  - ✅ Decision: 改 **16k WAV**（省 67%）
  - ❌ Alternatives 及否决理由:
    - **Opus-24k（3% 体积）**：崩溃后丢最后约 1 秒。直播最怕丢的正是结论那一句
    - **FLAC**：**崩溃后彻底损坏**（ffprobe duration=N/A），长度写在头部未 close 就丢
    - 保持 48k：上传前一律重采样 16k，48k 从未进模型，纯冗余
  - 📌 Status: `Active`。实测 1.82MB/分钟，18MB / 9.9min
  - ⚠️ **硬约束**：WASAPI loopback **无法直接以 16k 打开**
    （实测 16000/32000/44100 全抛 `[Errno -9997]`），只能软件重采样，
    且必须放消费侧而非 PortAudio 回调

- **[DEC-009] 音频与文字产物分目录（Session.audio_dir）** | Session: S-20261117-1900 | 2026-11-17
  - 🔍 Context: 体检发现 `pipeline.py` 给 Session 传了 `RECORDINGS_DIR`，
    而 cli/gui/auto_pipeline 都传 `TRANSCRIPTS_DIR`。后果：产物混进 recordings/、
    GUI「打开逐字稿」指向不存在的文件
  - ✅ Decision: `Session` 新增 `audio_dir` 参数（默认等于 `base_dir` 保持兼容）；
    pipeline 改 `TRANSCRIPTS_DIR + audio_dir=RECORDINGS_DIR`
  - ❌ Alternatives: ①录完把 wav 移过去（多一步磁盘操作，且崩溃时两处都不完整）；
    ②全部塞 transcripts/（音频和文字混在一起，语义混乱）
  - 📌 Status: `Active`。实测产物进 transcripts/、音频进 recordings/，向后兼容

- **[DEC-010] 收尾超时不能静默，必须留下"未完成"标记** | Session: S-20261117-1900 | 2026-11-17
  - 🔍 Context: 10 分钟实测中网关 RTF 从 0.35 飙到 3.8，收尾时队列堆到 9，
    进程被外部超时 kill → 音频 592s 但转写只到 404.9s，json 完全没生成，
    **而 md/jsonl 看起来正常**
  - ✅ Decision: `drain_timeout` 600 → 可配置 900；join 超时后 warn +
    `meta.transcript_complete=False` + 结束时打印补转命令；队列 ≥5 提前 warn
  - ❌ Alternatives: ①无限等（进程永远不退出）；②直接 kill ASR 线程
    （线程无法安全终止，且会丢更多）
  - 📌 Status: `Active`
  - ⚠️ 教训：**这类问题最危险——产物看起来正常，只有对比音频时长才能发现少内容。**

- **[DEC-011] 两跳代理必须连带探测上游 10808 存活，列表行以 content_id 精确绑定** | Session: S-20261126-0030 | 2026-11-26
  - 🔍 Context: 抓流代理 2023 存活但 Clash 10808 退出时，旧诊断仍报绿；列表反查依赖“标题+作者+时间”易串台
  - ✅ Decision: `systemproxy.py` 新增 `upstream_fixed_alive()` 探测 `127.0.0.1:10808`，`gui_fetch.py` 直接输出诊断原话并用 `iid=str(content_id)` 配合 `_fetch_rows` 映射，新增 `_tx_remaining_text()` 显示 `txTime` 剩余有效期
  - 📌 Status: `Active`

- **[DEC-012] 统一完整性判据 `compute_completeness()` + 原子写盘 + 保留 `asr_text`** | Session: S-20261126-0030 | 2026-11-26
  - 🔍 Context: 旧版只按 `tail_gap < 120` 判完整，会漏掉丢块/队列丢弃/spill/占位符；`json`/`md` 直接覆盖写有中断损坏风险；词表展开覆盖了引擎原始输出 `raw_text`
  - ✅ Decision: `quality.py` 统一收口 `compute_completeness()`；`session.py` 临时文件 + `os.replace` 原子写盘并保留 `asr_text`；`postprocess.py` 按 `finish_reason=="length"` 逐轮放大 `max_tokens`（8k→16k→32k）
  - 📌 Status: `Active`

- **[DEC-013] `.dockerignore` 置于仓库根目录，NAS 原片按保留天数清理** | Session: S-20261126-0030 | 2026-11-26
  - 🔍 Context: `docker-compose.yml` 的 `build.context` 为 `..`（仓库根），BuildKit 不读 `docker/.dockerignore`；NAS 原片长期堆积需受控清理
  - ✅ Decision: `.dockerignore` 放仓库根；`retention.py` 按任务年龄/保留天数清理原片，跳过进行中任务并把源文件加入 `referenced_audio` 防孤儿扫描二次处理
  - 📌 Status: `Active`

- **[DEC-014] 全端禁用 LLM `max` 思考档位，统一收紧至 `none/low/high`** | Session: S-20261127-1430 | 2026-11-27
  - 🔍 Context: 2026-11-26 午间 39 轮实测确认 `high` 与 `low` 差异落在 A/A 噪声内（0.9933 vs 基线 0.9908），而 `max` 在 `group/deepseek` 上耗时 10 倍（493.8s）且 2 批全部失败、零纠错静默通过
  - ✅ Decision: `wxlive/config.py` 将 `VALID_REASONING_EFFORTS` 收紧为 `("none", "low", "high")`，`server.py` 设置下拉移除 `max`，`nas_runner.py` 读取旧 `settings.json` 中的 `max` 时安全降级为 `low`
  - ❌ Alternatives: 仅在文档口头提醒勿选 `max`（用户或旧配置仍会踩到 10 倍耗时零纠错陷阱）
  - 📌 Status: `Active`

- **[DEC-015] 统一 `lexicon.build_vocabulary(60, 40)` 注入并补齐分块摘要退避重试** | Session: S-20261127-1430 | 2026-11-27
  - 🔍 Context: 昨晚 2.6h 长直播 `20261126_200453_2cea98` ASR 完整但 `build_digest` 第 5 块 `read timeout` 直接落成 `partial`；同时扩充后的 `lexicon/xsc.json` 需要各端统一控制提示词词表规模
  - ✅ Decision: `postprocess.py` 新增 `_complete_multi_with_retry` 与 `DIGEST_RETRY_DELAYS = (2.0, 6.0)`；`lexicon.py` 新增 `build_vocabulary(60, 40)` 并统一接入 `auto_pipeline.py`、`auto_transcribe_after_stop.py`、`gui.py`、`nas_runner.py`
  - ❌ Alternatives: 仅增大单次 timeout（无法抵御网关偶发连接中断或 502）
  - 📌 Status: `Active`

- **[DEC-016] 公网 NAS 采用“网页免密只读 + 写操作/推送强制 Token + Host 白名单”鉴权策略** | Session: S-20261127-1430 | 2026-11-27
  - 🔍 Context: `one.20161213.xyz:16666` 暴露到公网后需防止未授权删改/发起录制，但用户明确拒绝每次打开网页还要弹窗输密码（FAIL-011）
  - ✅ Decision: `server.py` 补全 `WXLIVE_ALLOWED_HOSTS`、`WXLIVE_READ_AUTH` 与 Web UI「🔑 令牌」弹窗/`localStorage`；`fetch.py`/`gui_fetch.py` 透传 `X-WXLIVE-Token`；NAS `.env` 配置 43 位随机 `WXLIVE_TOKEN`、`WXLIVE_ALLOWED_HOSTS=one.20161213.xyz`、`WXLIVE_READ_AUTH=false`
  - ❌ Alternatives: ①强制 `WXLIVE_READ_AUTH=true`（新浏览器/清缓存打开即弹窗阻断，用户否决）；②不设 `WXLIVE_TOKEN`（公网可任意删除任务与启动录制，风险过高）
  - 📌 Status: `Active`

- **[DEC-022] 单场要点与跨场复盘严格单向分层，不做历史回注与 `superseded_by` 自动覆盖** | Session: S-20261215 | 2026-12-15
  - 🔍 Context: 讨论“如何让单场整理更有深度并衔接跨场复盘”时，初版方案提议把 `insights` 历史档案注入 `build_digest` 并给断言加 `superseded_by` 自动废止旧口径
  - ✅ Decision: L1 `build_digest` 100% 忠于本场录音（只深化 `[MM:SS]` 时间戳溯源与结论-条件-依据）；历史对比与综合放到 L2 之后的 L3 `insights/brief.py`（确定性骨架保底 + AI 综合 + `[ID]` 强校验 + 四点闭环）与 L4 `insights/ask.py`（零向量库两阶段检索）；档案页用 0 LLM「近期动态」+ 倒序含频道/内容时间线并列呈现不同主播口径
  - ❌ Alternatives: ①历史回注 `build_digest`（会炸 `digestcheck` 数字回验并导致 insights 重复抽取旧说法形成回环污染）；②自动 `superseded_by`（同周不同主播口径冲突是常态，新日期不等于旧说法失效）
  - 📌 Status: `Active`

- **[DEC-023] 词表死守 09 主表 Gate1–4 单向同步，局部修补 `.md` 必须逐字节保全非目标区** | Session: S-20261215 | 2026-12-15
  - 🔍 Context: 补齐新错形时 Gate3 拦下会破坏真校名 `花广金狮` 的 `金狮→京师`；补跑历史失败批时 `refix_failed_job` 借 `compose_md/normalize_digest` 重写 `.md` 震碎了 12-01/12-04 共 7 个 insights 块级缓存
  - ✅ Decision: 词表改动必须经 `09-WeChat_analysis/scripts/sync_lexicon.py` 四项门禁校验后单向同步至 `14`；`refix_failed_job` 改按标题边界替换逐字稿正文、逐字节原样保留旧摘要，并显式判 `not seg.get("raw_text")` 与重算全量 `total_changed`
  - ❌ Alternatives: ①直接改 `14` 副本或肉眼放行子串替换（会造成真校名误伤与双仓漂移）；②继续调用 `compose_md`（任何规范化微调都会破坏历史缓存哈希）
  - 📌 Status: `Active`

### B2. 🎨 Style DNA（用户偏好档案）

- `[S-20261116-2345]` **用户先提出自己的因果假设，但允许被推翻。** 本轮他说"是不是 GOI 调用了什么工具"，实际是工具在轮询自己的状态条。他接受纠正，关注点在"能不能优化"。→ 不要因为用户给了假设就顺着编解释，要独立验证。
- `[S-20261116-2345]` **对"隔段时间闪一下"这类间歇现象，用户要的是根因 + 定量前后对比**，不是"已经修好了"的一句话。
- `[S-20261116-2345]` 说"复盘总结沉淀经验教训"时，期待的是**带证据路径的结构化档案**，而不是聊天里的一段总结。
- `[S-20261117-1900]` **会为"测不出来的差异"主动踩刹车。** 格式压缩能省 97% 体积，
  但他说"验不出来先不改"——**判据立不住就不动**，这比他自己的直觉更优先。
- `[S-20261117-1900]` **要求把"验证流程设计"本身当作交付物。**
  不是说"跑个对比看看"，而是要设计出能穿透噪声的实验（四层验证法）。
- `[S-20261117-1900]` **会追问"有没有必要"而不只是"能不能"。**
  格式压缩一问里明确问了"多维度因素下你觉得有价值这么做吗"——期待的是判断，不是执行。
- `[S-20261117-1900]` **给指令极简，且信任执行。** "可以"、"去完善项目"、
  "改 16k 吧"——两三个字就放手，不逐步确认。
- `[跨会话]` 偏好 GUI 操作技术工作流；技术讨论到代码/测试/系统配置级别。
- `[跨会话]` 喜欢"双线赛马"——同一任务并行跑多个 AI 再对擂取优。
- `[跨会话]` 说"go ahead"时期待直接从评审进入实现 + 配套回归测试。
- `[S-20261127-1430]` **拒绝把安全策略做得影响日常顺手体验。** 当 `WXLIVE_READ_AUTH=true` 导致打开 NAS 网页要输密码时，明确要求调成只读免密、只锁写操作。→ 上线带“拦截日常只读浏览”的开关前，先给用户说清弹窗感知并确认默认档位。
- `[S-20261127-1430]` **跨设备联调采用“PC 端出交接清单 → 手机端整改确认 → 服务端切配置闭环”的节奏。** 不代猜对端进展，等对方确认修完再合闸开启鉴权。

### B3. ❌ Failed Attempts Archive（失败档案）

- **[FAIL-001] 探针用 `sys.executable` 起子进程，测不出控制台分配** | Session: S-20261116-2345 | 2026-11-16
  - 🔧 Approach: 父进程 `pythonw`，子进程用 `sys.executable`
  - 💥 Failure Reason: `sys.executable` 在 `pythonw` 进程里就是 `pythonw.exe`，GUI 子系统程序**永远不会被分配控制台**。测出 noflag 和 withflag 都是 `has_console=False`，得出"现象无法复现"的错误结论
  - 💡 Lesson: **验证 A 机制时，激励源/被测对象必须是能体现差异的那一类。** 这里子进程必须是 console 子系统（`python.exe`）。同 MEMORY.md 里 `Start-Process` 播 WAV 没发声那次是同一类错误——**验证链路时，两端的行为都必须确定**

- **[FAIL-002] 用 `EnumWindows` 抓 `ConsoleWindowClass` 判断有无控制台** | Session: S-20261116-2345 | 2026-11-16
  - 🔧 Approach: 子进程枚举顶层窗口，按 PID 过滤找控制台类窗口
  - 💥 Failure Reason: 控制台窗口归属 `conhost.exe` 而非子进程，按子进程 PID 过滤恒为 0
  - 💡 Lesson: 判断"进程有没有控制台"用 `GetConsoleWindow()`，不要用窗口枚举

- **[FAIL-003] 只加 `CREATE_NO_WINDOW` 的修复方案被否决** | Session: S-20261116-2345 | 2026-11-16
  - 🔧 Approach: 认为"止住闪烁就够了"，计划只给 `reg query` 加 flags
  - 💥 Failure Reason: 定量的角度看这仍不对——每分钟仍起 6 个子进程、耗 180ms 去做一件 0.94ms 能完成的事。本质是"轮询方式选错了"，不是"调用姿势不对"
  - 💡 Lesson: **修到"现象消失"不够，要修到"这件事本来就不该这么做"。** 问一句"这个操作有没有零成本的替代实现"

- **[FAIL-004] 格式压缩前后对比只跑一次，差点得出错误结论** | Session: S-20261117-1900 | 2026-11-17
  - 🔧 Approach: 各格式转写一次，与原始 48k 的文本算相似度，得到 86.6–92.1%，看着"压缩掉了点质量"
  - 💥 Failure Reason: **没有先测 A/A 基线。** 补测后同一份无损音频连跑 5–6 次，
    组内两两相似度只有 92.14%–97.65%（均值 95.42%）—— **ASR 自身随机性比任何格式差异都大**。
    原测法的 86.6–92.1% 完全落在噪声里，既证明不了"掉了"也证明不了"没掉"
  - 💡 Lesson: **测 A/B 差异前必须先测 A/A 基线。**
    和 FAIL-001/002 是同一类错误：验证一条链路前，必须先量化噪声/
    确认激励源能体现差异

- **[FAIL-005] 用 PowerShell 播放器播测试音，录到的是自己的蜂鸣声** | Session: S-20261117-1900 | 2026-11-17
  - 🔧 Approach: 用 `MediaPlayer` / `SoundPlayer` 播 440Hz WAV，同时用 `LoopbackRecorder` 采集
  - 💥 Failure Reason: 录到 RMS=0.027（测试音本身 0.212，真实直播 0.145），
    主频 523Hz 而非 440Hz —— **那是我自己先前 `[console]::beep` 的蜂鸣声**，
    测试音根本没通过 loopback 播出来。差点误判"重采样坏了"
  - 💡 Lesson: 这是**第三次**踩同类坑（前两次：`Start-Process` 播 WAV 没发声、
    探针子进程用 `pythonw`）。这台机器上 PowerShell 播放器对 WASAPI loopback 不可靠。
    **可靠做法是绕过播放，直接用合成信号走代码路径** ——
    能绕开不确定环节时，绕开比"确保它正确"更省事

- **[FAIL-006] 静态扫描 import 出现次数，误判"未使用的导入"** | Session: S-20261117-1900 | 2026-11-17
  - 🔧 Approach: 体检时用 grep 数 `timedelta` 等符号出现次数，判为未使用导入，写进体检报告
  - 💥 Failure Reason: 复查发现 `time` / `timedelta` / `np` / `sf` **四个全在用**，
    `timedelta` 用于 `_audio_duration` 的类型注解 —— 类型注解也算使用
  - 💡 Lesson: **"出现次数少" ≠ "未使用"。** 静态扫描的结论必须人工复核才能写进报告。
    已在体检报告里明确更正，没让错误待办留在项目里

- **[FAIL-007] ASR 统计口径没考虑"降级不报错"** | Session: S-20261117-1900 | 2026-11-17
  - 🔧 Approach: 依赖 `FallbackEngine` 的 `primary_ok` / `primary_fail` 判断转写健康度
  - 💥 Failure Reason: 90 秒短测时 4 个片段**全部落占位符**，
    但 stats 显示 `primary_ok=4 / primary_fail=0`。根因是 `gemini_asr` 内部
    把「整块失败」吞成占位符**返回值**（不抛异常），上层看到的是"调用成功"
  - 💡 Lesson: **凡是"降级不报错"的设计，都要单独检查统计口径是否还真实。**
    已加 `failed_chunk_count` / `has_content_loss` 字段修正

- **[FAIL-008] `.dockerignore` 放在 `docker/` 子目录下不生效** | Session: S-20261126-0030 | 2026-11-26
  - 🔧 Approach: Swarm-2 初稿将 `.dockerignore` 建在 `docker/.dockerignore`
  - 💥 Failure Reason: `docker-compose.yml` 的 `build.context` 是 `..`（仓库根目录），BuildKit 只认上下文根目录的 `.dockerignore`（或 `docker/Dockerfile.dockerignore`）
  - 💡 Lesson: **先看 `build.context` 再放 `.dockerignore`。** 已移至仓库根目录并同步至 NAS，重建时 `COPY wxlive` 实测仅 2.7s

- **[FAIL-009] 本机 `curl` 探测局域网 NAS 未加 `--noproxy '*'`** | Session: S-20261126-0030 | 2026-11-26
  - 🔧 Approach: 直接在 Windows Git Bash 下 `curl http://192.168.68.49:8910/api/health`
  - 💥 Failure Reason: 系统代理 `10808` 会接管非 `127.0.0.1` 的局域网请求
  - 💡 Lesson: **探测局域网服务必须加 `curl --noproxy '*'`（或容器内 localhost 复测）**

- **[FAIL-010] 档位对比与词表复盘脚本初版度量失真** | Session: S-20261126-1215 | 2026-11-26
  - 🔧 Approach: 统计数字保真时未剥离格式序号 `9.`/`12.`，列表正则漏掉 `1.` 编号，A/A 基线跨语段算出 `0.03`
  - 💥 Failure Reason: 度量口径本身被文本格式污染，产生误导性指标
  - 💡 Lesson: **看到反常指标先查度量脚本本身，再下产品/模型结论**

- **[FAIL-011] 公网开启鉴权时默认打开 `WXLIVE_READ_AUTH=true` 阻断网页免密浏览** | Session: S-20261127-1430 | 2026-11-27
  - 🔧 Approach: 为追求“公网全锁”默认将 `.env` 的 `WXLIVE_READ_AUTH` 设为 `true`
  - 💥 Failure Reason: 用户打开 NAS 网页直接弹密码框，反馈“不想登录网页还要输密码，太复杂了”，随即改为 `false` 重建
  - 💡 Lesson: **对改变日常浏览门槛的安全开关，上线前应确认只读是否需要鉴权，默认保持读写分级**

- **[FAIL-012] 在工作树 CWD 下以绝对路径运行正式目录的 `pytest`** | Session: S-20261127-1430 | 2026-11-27
  - 🔧 Approach: 未切换工作目录，直接在 worktree 中通过绝对路径参数对正式目录 `tests/` 运行 `pytest -q`
  - 💥 Failure Reason: Python 按 CWD 优先导入旧 worktree 里的 `wxlive` 包，收集阶段即报 `ModuleNotFoundError: No module named 'wxlive.artifacts'`
  - 💡 Lesson: **运行测试前必须显式 `cd` 到目标仓库根目录**

- **[FAIL-013] 报告「GUI 缺某功能」前没有比对进程启动时间与代码 mtime** | Session: S-20261128-0824 | 2026-11-28
  - 🔧 Approach: 用户说「GUI 没有输入 token 的选项」，直接按「功能缺失」方向排查
  - 💥 Failure Reason: 正在跑的 GUI 进程启动于 11-26 17:55，而令牌输入框是 11-27 11:14 的提交 `043429f` 加的 —— **窗口比重码早 17 小时**。`pythonw` 起的窗口不打印任何东西，多天不退出的进程跑的是旧代码。
  - 💡 Lesson: 判据是**标题栏的源码指纹**（`v0.5.0 · <哈希>`）。指纹与当前代码算出来的不一致 = 旧进程，先让用户重启再谈功能缺失。
  - 📌 Evidence: `wxlive/__init__.py#build_stamp`、`a0a8d31`

- **[FAIL-014] 用免鉴权端点验证鉴权，令牌错也显示「在线」** | Session: S-20261128-0824 | 2026-11-28
  - 🔧 Approach: 「体检」按钮只打 `/api/health`
  - 💥 Failure Reason: `/api/health` 刻意放开令牌（为了监控探活），所以令牌是错的也返回 200 → 显示「在线」。**绿灯与失败不在同一层。**
  - 💡 Lesson: 必须打需要鉴权的端点（空 body `POST /api/probe`）：`401`=令牌问题、`422`=通过。
  - 📌 Evidence: `21858e6`、真实 NAS 三向验证（空/错/对）

- **[FAIL-015] 新增配置段没检查「整体覆盖写」会不会抹掉它** | Session: S-20261128-0824 | 2026-11-28
  - 🔧 Approach: 加了 `nas` 配置段，但 `_collect_settings` 没带它
  - 💥 Failure Reason: `save_user_config` 是**整体覆盖写**，点一次「保存设置」就把已存的令牌静默清零。
  - 💡 Lesson: 新增可持久化字段必须同时改三处 —— 读取回填、`_collect_settings`（写入）、`SAVEABLE` 白名单。
  - 📌 Evidence: `21858e6`

- **[FAIL-016] 给运行中产物加写副作用前，没确认测试 fixture 已隔离目录** | Session: S-20261128-0824 | 2026-11-28
  - 🔧 Approach: GUI 启动时写一条启动日志
  - 💥 Failure Reason: 测试 fixture 没隔离 `OUTPUT_DIR`，每跑一次 pytest 就往**生产日志**写一条假「启动」，一轮全量 107 条。
  - 💡 Lesson: 判据是**跑测试前后比对目标文件行数**。且 fixture 要改 `wxlive.gui.OUTPUT_DIR`（改 `config` 无效）。
  - 📌 Evidence: `05127e2`

- **[FAIL-017] 只过滤空字符串，挡不住纯标点/纯空白** | Session: S-20261130-1500 | 2026-11-30
  - 🔧 Approach: `if not text: continue`
  - 💥 Failure Reason: `"."` / `"。"` / `"  "` 都非空，能穿过过滤进入产物。静音片段被 SenseVoice 吐成孤立标点，9 场里 6 场命中、共 24 处。
  - 💡 Lesson: 凡有「丢弃无效输出」的意图，判据要写「**是否含实义字符**」而非长度或空判断。且**必须做负向验证** —— 极短句 `没放。/好吧？/第二。` 都是真实内容。
  - 📌 Evidence: `wxlive/sensevoice.py#_is_punct_only`、`8a05d4e`、DEC-020

- **[FAIL-018] 同一语义有多条写入路径时，只验了一条** | Session: S-20261130-1500 | 2026-11-30
  - 🔧 Approach: 修完一条路径就以为好了
  - 💥 Failure Reason: 当天被验证**两次** —— ①`meta.text`：GUI 写了、NAS 没写；②`meta.quality`：`repostprocess_job` 写了、**首次转写没写**。后者更隐蔽：对那个任务跑过 repostprocess 就能看到 quality，于是误以为「已修好」，而**每场真实直播其实一直在缺**。
  - 💡 Lesson: 改完一条路径，必须问「**还有哪条路径会产出同一个字段**」，并逐条断言。
  - 📌 Evidence: `f1a3644`、`e961d9f`

- **[FAIL-019] 跨场次比性能没归一化，被句数掩盖** | Session: S-20261130-1500 | 2026-11-30
  - 🔧 Approach: 拿总耗时比（纠错 12.1 分 vs 3.2 分，看着差 4 倍）
  - 💥 Failure Reason: 换算成「秒/句」是 0.657 vs 0.076 —— **实际差 9 倍**。总耗时会被句数稀释。
  - 💡 Lesson: 跨场次比性能必须归一化到单位量（秒/句、秒/分钟音频）。
  - 📌 Evidence: `20261130_080446_327420`、`meta.text.fix.seconds_per_line`

- **[FAIL-020] 判 `stop_reason` 只看终止码，不看断流前一刻的状态** | Session: S-20261130-1500 | 2026-11-30
  - 🔧 Approach: `stream_ended_404` 一律理解为「直播已结束」
  - 💥 Failure Reason: 该码不区分「正常下播」与「提前失效」。7 场里 4 场断流前一刻 RMS 仍有 0.0175-0.1029（阈值 0.002）—— **主播还在讲**。
  - 💡 Lesson: 判据是断流前最后一条静音监测的 RMS，不是终止码本身。
  - 📌 Evidence: DEBT-012、`annotate_stream_loss()`（`2b5f1fa`）

- **[FAIL-021] `audit_nas_job.py` 用等值比较判 `llm_status`，对带原因后缀的 `partial` 恒为真** | Session: S-20261201-1745 | 2026-12-01
  - 🔧 Approach: 判据写成 `llm != "partial"`
  - 💥 Failure Reason: `nas_runner._run_llm_postprocess` 失败时返回 `f"partial: {err}"`（带原因后缀，见 `nas_runner.py:1524`/`1531`），真实值 `"partial: 第1部分摘要续写 2 次后仍被截断"` 永远不等于裸字面量 → 条件恒真 → 摘要被截断仍打 ✅、退出码 0。任务 `20261201_080110_3da839`（1449 句）命中。
  - 💡 Lesson: **状态串判据一律用 `startswith` 归一成三态（通过/失败/未取到），不要等值比较。写判据前先 `repr` 一次真实取值看形态。** 且 `skipped`（按配置跳过）/`partial`（跑失败）/空串（老产物）三者不能打同一个绿勾。
  - 📌 Evidence: `scripts/audit_nas_job.py#llm_state`、修复后同任务退出码 0→1、`1d3e78b`

- **[FAIL-022] 纯函数测试全绿，但真实调用点写错属性（线程吞掉 AttributeError）** | Session: S-20261201-1745 | 2026-12-01
  - 🔧 Approach: 把断流提示抽成纯函数 `annotate_stream_loss()` 并写 5 条用例，调用点传 `self.silence_rms_threshold`
  - 💥 Failure Reason: 该属性是 `NasSettings` 的字段，`NasJobRunner` 上没有。pytest 只吐一条 `PytestUnhandledThreadExceptionWarning`，5 条用例全绿。而这段跑在看门狗线程里，AttributeError 被吞 → `_update_job(stop_reason=...)` 之后收尾整段不执行 → 任务永远卡 recording。
  - 💡 Lesson: **新增逻辑必须有一条走真实调用路径的用例**（纯函数只证明算法对，不证明接得对）；**写完测试要做判别力验证** —— 把 bug 注回去，测试必须红。判据：测试通过 ≠ 测试有效。
  - 📌 Evidence: `tests/test_nas_server.py#test_watch_recorder_end_to_end_survives_404_stop`、注入 bug 后 FAILED / 恢复后 passed、`2b5f1fa`

- **[FAIL-023] 心跳日志挂在 `elif` 上，主分支恒真 → 死代码，直播全程零日志** | Session: S-20261201-night | 2026-12-01
  - 🔧 Approach: `_watch_recorder` 里写 `if verdict.checked: ... elif (now - last_status_log) >= 300: 打心跳`
  - 💥 Failure Reason: 有声音时 `verdict.checked` **恒为真**，`elif` 永不可达。实机：任务 `20261201_210433_aadcef` 录到 2506 秒，`logs` 只有 3 条（全是启动时的）；11-30 那场录了 8913 秒，全程没有一条「静音监测正常」。界面看起来完全停滞，人无法判断是在正常录还是卡死 —— 是 §1.2「看起来正常」的镜像：**看起来卡死**。
  - 💡 Lesson: **`elif` 挂在一个"常态为真"的条件后面，就是死代码**。写监控日志时先问：这个分支在主流程正常时会执行吗？另外计时器要独立 —— 共用 `last_status_log` 会被静音日志（每 30 秒刷新）挤掉，300 秒永远凑不满。心跳还必须放在 `if size > 44` **之外**：ffmpeg 卡住不写盘时恰恰最需要它。
  - 📌 Evidence: `tests/test_nas_server.py#test_watch_recorder_emits_heartbeat_when_sound_present`（注入 `if False and ...` → 3 红 → 恢复 → 绿）、`223574a`

- **[FAIL-024] 判据写在打印行里，但结论汇总没读它 → 「❌ 打了，结论还是通过」** | Session: S-20261201-night | 2026-12-01
  - 🔧 Approach: 给审计脚本新增 `[fix.failed_batches]` 检查项并 `crows.append(line(..., False, ...))`
  - 💥 Failure Reason: 汇总行 `content_ok = (qok is True and trad == 0 and hall == 0 and _punct_ok)` 是**硬编码几个字段**的布尔式，新判据不进这一行就等于没加。表现：明细里 ❌ 打出来了，`内容层: 通过` 照旧。测试先红（断言 `内容层: 未通过` 失败），才暴露出来。
  - 💡 Lesson: **判据与汇总是两个地方，必须同源**。新增任何检查项后，要确认它进了最终 `ok` 的布尔式；最省事的做法是让汇总额外读一遍明细的失败集合，而不是重新列一遍字段。
  - 📌 Evidence: `scripts/audit_nas_job.py#content_ok`、`tests/test_audit_nas_job.py#test_failed_batches_reported_as_failure`

- **[FAIL-025] 判据前提被真实数据推翻：用音量判断"主播还在播"，9 场里 8 场误报** | Session: S-20261201-night | 2026-12-01
  - 🔧 Approach: `annotate_stream_loss()` 用「断流前测到过声音（RMS > 阈值）→ 主播可能还在播，建议重新解析地址续录」
  - 💥 Failure Reason: 把 9 场 `stream_ended_404` 的**末句**逐条打出来看，**8 场是明确的下播道别**（「再见」「不见不散」「就讲到这里」），只有 1 场真半句截断。主播说话时当然有声音 → 判据在全部 9 场成立 → 8 场正常收工会被建议去重录。**这不是「少说」，是给出错误结论。**
  - 💡 Lesson: **判据要落在"与结论直接相关"的维度上**。音量只说明"有声音"，不说明"话有没有说完"；末句内容才说明。另外：先拿一批真实样本把每个取值打出来看分布，再决定阈值/判据 —— 只看几个案例就写规则，很容易把 8/9 的情况判反。
  - 📌 Evidence: `wxlive/nas_runner.py#classify_stream_end`、`tests/test_nas_server.py#test_stream_loss_no_note_on_farewell_even_with_voice`、`223574a`

- **[FAIL-026] 自动命名从未生效：判据是「是不是占位名」，而真实标题都不匹配** | Session: S-20261201-night | 2026-12-01
  - 🔧 Approach: `_maybe_auto_title` 只在 `is_placeholder_title(title)` 为真时命名
  - 💥 Failure Reason: 该函数只认 `orig_xxx_orig` / `直播_时间戳` 形态；真实标题（「粤知升初」「私家探校」）都被判成"已经是好名字"→ 直接 return。29 个任务的 `auto_named` **全为 `None`**，没有一个标题带日期。功能"存在"但从未跑过一次。
  - 💡 Lesson: **"功能存在"要用产出物验证，不能看代码里有没有这段**。判据：这个功能跑过吗？产出里能看到它的痕迹吗（`auto_named` 字段、日志行）？另外 King 要的是「带日期」，所以判据应该是"缺日期就补"，而不是"是不是占位名"。
  - 📌 Evidence: `wxlive/titling.py#needs_retitle`、`223574a`

- **[FAIL-027] 修一条写入路径后忘了另一条（同一坑的第二次）** | Session: S-20261201-night | 2026-12-01
  - 🔧 Approach: 把 md 重排（总结排到最前）接到首次转写路径
  - 💥 Failure Reason: `repostprocess_job` 仍是旧的「header + body + 追加总结」写法。上一轮（S-20261201-1745）刚踩过同一个坑：`check_segments` 只接在 repostprocess、首次转写漏了。**同一个语义有两个写入点，改一个漏一个。**
  - 💡 Lesson: **修完一条路径立刻 grep 同一字段的所有写入点**（`grep -n "compose_md\|write_text" wxlive/nas_runner.py`），不要等真机暴露。判据：新增/修改产物格式时，先列出所有 `write_text` 调用点。
  - 📌 Evidence: `wxlive/nas_runner.py` 两处 `_mdview.compose_md`、`223574a`

- **[FAIL-028] 429 限流打空全部纠错，而日志说「纠错 0 处」** | Session: S-20261201-night | 2026-12-01
  - 🔧 Approach: `FIX_RETRY_DELAYS=(1.0, 4.0)` 固定退避，12 并发，不看错误类型
  - 💥 Failure Reason: 任务 `20261201_210433_aadcef`（98 分钟 / 1292 句）实测
    `retry_count=66, failed_batches=[1..33], changed=0, elapsed_seconds=34.9`
    —— **34.9 秒内打了 66 次重试**，限流窗口内密集重试把配额撞得更死，33 批全挂。
    最毒的是日志只写「LLM 纠错 0 处」：这个数字在"本来就没错误"和"一个都没纠成"
    两种情况下完全一样，读起来像前者。
  - 💡 Lesson: **重试必须区分错误类型**。429/quota 单独识别并指数退避
    （纠错 2→4→8s，摘要 4→8→16s，后者请求更大）。**全失败必须说出来**：
    日志分「全部失败 / 部分失败 / 正常」三口径。这与 §1.15「降级不报错」同源。
  - 📌 Evidence: `wxlive/postprocess.py#_is_rate_limited`、`aa526f4`、
    重跑后同任务 `changed: 0 → 409`

- **[FAIL-029] 摘要成功掩盖了纠错失败：`llm_status` 报 ok，实际丢了 40 句纠错** | Session: S-20261201-night | 2026-12-01
  - 🔧 Approach: `if digest_stats.get("ok"): return changed, "ok"`
  - 💥 Failure Reason: 重跑任务 `20261201_210433_aadcef` 时 `digest.ok=True`
    但 `fix.failed_batches=[1]`，40 句退回 ASR 原文。`llm_status="ok"` →
    审计结构层打 ✅，只有翻 `meta.text.fix` 才知道丢了东西。
  - 💡 Lesson: **链路上任何一环成功都不能代表整条链路成功**。
    多阶段流程的终态字段要做成"最差一环"的反映，而不是"最后一环"的结果。
  - 📌 Evidence: `wxlive/nas_runner.py#_run_llm_postprocess`、`6c2dd63`

- **[FAIL-030] 批量改名会给占位名补日期，产出"看起来整理过"的假标题** | Session: S-20261201-night | 2026-12-01
  - 🔧 Approach: `retitle_jobs` 对所有非锁定、无日期的标题统一补日期
  - 💥 Failure Reason: 真实 29 条 dry-run 才发现
    `orig_2079009824565503324_orig` → `2026-11-23 orig_2079..._orig`。
    构造样本里没有这种形态，所以测试全绿。这类标题只能靠 LLM 从内容重命名。
  - 💡 Lesson: **批量操作必须在真实数据集上 dry-run 并逐条肉眼过**。
    构造样本能验证逻辑，验证不了形态。
  - 📌 Evidence: `wxlive/nas_runner.py#retitle_jobs`、`651315a`

- **[FAIL-031] 数字回验用字面子串比较，年份/单位写法不同就误报** | Session: S-20261203 | 2026-12-03
  - 🔧 Approach: `digestcheck` 抽摘要里的数字后直接 `n not in body`
  - 💥 Failure Reason: 逐字稿写「27年」「26年」，摘要归一成「2027」「2026」→ 字面找不到 → 判未验证。2026-12-02 私家探校真实产物报出 `['2027','700.12']`，其中 `2027` 是误报。单位/百分号同理：`700分`、`85%`。
  - 💡 Lesson: **同一语义有多种写法时，判据要先归一，再比较「归一后能否找到」。** 但归一必须配负向用例：`2028` 仍要报、`700` 不能匹配 `600`、`12分` 不能展开成 `2012` —— 否则就是把检测器改成「什么都放过」。
  - 📌 Evidence: `wxlive/digestcheck.py#_number_candidates` / `#_normalize_number_literal`、`tests/test_digestcheck.py`、`469ca5a`

- **[FAIL-032] 「原文找不到的数字」不分派生值与跨段拼接造数，真缺陷只提示不判失败** | Session: S-20261203 | 2026-12-03
  - 🔧 Approach: `unverified_numbers` 对所有找不到的数字一视同仁，只写日志、不进 `ok`
  - 💥 Failure Reason: 逐字稿上一段以 `一梯度上700。` 结束、下一段以 `12分以上` 开头，摘要生成了原文不存在的 `700.12`。旧检查确实把它列进 `unverified_numbers`，但因为「未验证数字可能只是模型算出来的派生值」，这一列不参与 `ok` → 真造数也被当成普通待核项放过。
  - 💡 Lesson: **未验证数字要分两类**：模型派生值（提示人工核）与物理上不存在于原文的拼接造数（硬缺陷）。跨段拼接的判据是「上一段结尾数字 + 下一段开头数字」的拼接形态，且逐字稿里找不到。新增这类判据必须进最终 `ok` 汇总（§1.23），否则等于没加。
  - 📌 Evidence: `wxlive/digestcheck.py#_paragraph_join_forms` / `#_stitched_numbers`、`DigestReport.ok`、真实产物 `20261202_210246_nas_low.md`、`469ca5a`

- **[FAIL-033] 摘要自检有 `ok` 字段，但审计不消费它 —— 摘要缺陷照样打绿** | Session: S-20261203（追加） | 2026-12-03
  - 🔧 Approach: `audit_nas_job.py` 的结论只读 `meta.quality` 与 `llm_status`
  - 💥 Failure Reason: 12-02 私家探校 `digest_quality.ok=false`（跨段拼接 `700.12`、长度比 69%），
    逐字稿层却全绿，旧审计给不出任何信号。字段落盘≠判据生效。
  - 💡 Lesson: **任何新判据都必须进最终汇总布尔式与退出码**（§1.23）。
    本轮还多踩一层：落盘 `ok` 可能是**旧版本自检**写的 —— 没有 `stitched_numbers`
    键就说明它没算过这个判据，不能直接采信；要用真实 md 按当前代码重算。
  - 📌 Evidence: `scripts/audit_nas_job.py#digest_state` / `#_recompute_digest`、`tests/test_audit_nas_job.py`

- **[FAIL-034] 审计用 `stop_reason` 判「是否截断」，没读已经算好的 `end_verdict`** | Session: S-20261203（追加二） | 2026-12-03
  - 🔧 Approach: `normal_stop = stop in NORMAL_STOPS`，`stream_ended_404` 一律判可能截断
  - 💥 Failure Reason: 12-03 两场 404 的 `end_verdict` 都是 `'farewell'`（末句「再见」类），
    系统自己已经判定正常收工，审计却仍 `EXITCODE=1`。判据落在「怎么停的」，
    没落在「主播讲完没有」。
  - 💡 Lesson: **判据要落在与结论相关的维度**（§1.24）。上游已有更贴近结论的信号时，
    消费它，而不是拿一个粗粒度字段一刀切；但放宽必须限定组合（`404 + farewell`），
    **禁止扩充 `NORMAL_STOPS`**，且 `unknown`/缺失不能当绿灯。
  - 📌 Evidence: `scripts/audit_nas_job.py#main` 结构层、`wxlive/nas_runner.py#_recheck_stream_end`、
    `tests/test_audit_nas_job.py` 4 条末句判据用例

- **[FAIL-035] 用 60s 分桶字数推断「漏段」，把语速慢误判成丢内容** | Session: S-20261206-am | 2026-12-06
  - 🔧 Approach: 按 60s 窗口统计各引擎汉字数，逐窗对比找「明显偏少」的窗口
  - 💥 Failure Reason: large-v3 在 300–360s 只有 214 字（SenseVoice 325），据此判定它「漏了一整段」。
    改用「逐字对齐后找 ≥25 字整段删除」复查：**small 与 large-v3 都是 0 处**。
    那个窗口只是主播语速慢 + 夹英文（"Hurry to 这个词…"）。
  - 💡 Lesson: **分桶统计对跨窗口的长段落有系统性偏差**，不能用来判「是否漏内容」。
    漏段判据要用对齐后的连续删除区间，且阈值要能容忍口语压缩（≥25 字）。
    这是 §1.7「看到明显不合理的数字先怀疑度量」的又一次现场复现。
  - 📌 Evidence: `docs/ASR对比-WhisperX-vs-SenseVoice-2026-12-06.md` §4.1、`scripts/asr_bench/evaluate.py`

- **[FAIL-036] 跨模型 CER 未做繁简归一，把字形差异算成识别错误** | Session: S-20261206-am | 2026-12-06
  - 🔧 Approach: 直接对 Whisper 输出与 SenseVoice 输出算字级 CER
  - 💥 Failure Reason: large-v3 原始 CER 0.178，看起来「明显比 SenseVoice 差一档」。
    但差异大部分是繁体字形（這個/們/來/時/會），不是识别错。
    用项目自带 `lexicon.to_simplified` 转简后 CER → **0.084**，
    与 SenseVoice↔Gemini 两个独立引擎互差 **0.067** 同一量级。
  - 💡 Lesson: **任何跨模型/跨引擎的文本相似度比较，必须先做字形归一**（繁简、全半角、大小写）。
    否则度量测的是「输出习惯差异」而不是「准确率差异」。
    这是 §1.3「结构层 ≠ 内容层」的镜像：**字面差异 ≠ 识别错误**。
  - 📌 Evidence: `docs/ASR对比-WhisperX-vs-SenseVoice-2026-12-06.md` §4.2、`wxlive/lexicon.py#to_simplified`

- **[FAIL-037] `end_verdict` 算出来却不回写 `truncated`，UI 一直挂假警告** | Session: S-20261206 | 2026-12-06
  - 🔧 Approach: `_recheck_stream_end()` 只 `_update_job(end_verdict=verdict)`；
    `truncated` 在录制收尾时按 `stop_reason` 定死，之后没人改。UI 只看 `truncated`。
  - 💥 Failure Reason: 9 场 `stream_ended_404` 的末句都是「拜拜 / 明天见」，
    日志已经打印「属正常收工」，详情页仍显示「录音可能不完整」。
    **判据、日志、展示字段三个地方各说各话。**
  - 💡 Lesson: **谁消费哪个字段，就必须把那个字段改对**。做判据时问一句
    「这个结论最终由哪个字段展示给用户？」，而不是「我算出来了就算完成」。
  - 📌 Evidence: 12-02~12-04 共 9 场 `farewell + truncated=True`；
    `tests/test_stream_end_verdict.py` 6 条；修复后全库 `farewell=32 / truncated 标记=3`

- **[FAIL-038] 静音判停默认值拍自单次测试，在真实数据上把正文切断** | Session: S-20261206 | 2026-12-06
  - 🔧 Approach: `silence_stop_seconds=40`，依据是「2026-11-17 那场末尾正好 40.0 秒静音」。
  - 💥 Failure Reason: `20261204_190756_244f0f` 在 19:20:31 因 46 秒静音停止，
    末句「…还有哪一些需要再去冲」正在讲华附/广外；19:38 的下一场开头
    「情况下的这些路径呢…」直接续讲 —— 同一场直播被切成两段，
    **中间约 18 分钟没录到，两段都标 completed**。
  - 💡 Lesson: **默认值要按「误判代价」定，不是按「上次观察到的边界值」定**。
    少录 18 分钟的代价远大于多录 2 分钟静音；代价不对称就往安全侧偏。
    另外 `silence_timeout` 一直被当成「正常收工」跳过末句判据，等于关掉了一道保险。
  - 📌 Evidence: `20261204_190756_244f0f` + `20261204_193852_356e35` 的末句/首句；
    `docs/daily__pipeline_reviews/2026-12-06.md`

- **[FAIL-039] 审计对「被自己切断」的场次打绿灯，且 `tail_gap` 的 ❌ 不进结论** | Session: S-20261206 | 2026-12-06
  - 🔧 Approach: `NORMAL_STOPS = {user_stop, silence_timeout, stream_ended}`，
    `silence_timeout` 一律算正常收工；`tail_gap` 的判定打印在明细里，
    但 `content_ok` 的布尔式没读它。
  - 💥 Failure Reason: `20261204_190756_244f0f` 被 46 秒静音切断、末句正在讲华附，
    审计仍 `结构层: 通过`；同时 `tail_gap=50.5s` 打了 ❌，结论仍写 `内容层: 通过`。
    这正是本轮要抓的缺陷，**审计自己却看不见**。
  - 💡 Lesson: ①「我们主动切的」不能算「正常收工」—— 必须结合末句判据；
    ② 明细里出现 ❌ 就要回答「它进没进最终布尔式」（FAIL-024 第三次复发）。
  - 📌 Evidence: `scripts/audit_nas_job.py#main`；修复后三场复验
    `3970f3 → exit 0`、`244f0f / 6460dc → exit 1`；
    `tests/test_audit_nas_job.py` 新增 4 条（41 passed）

- **[FAIL-040] `refix_failed_job` 复用 `compose_md` 重写 `.md`，顺手规范化老摘要震碎 7 个 insights 块缓存** | Session: S-20261215 | 2026-12-15
  - 🔧 Approach: 补跑完失败纠错批后，调用 `mdview.compose_md(body, digest, header=header)` 重新拼装 `.md`。
  - 💥 Failure Reason: `compose_md` 内部会调用 `normalize_digest()` 剥离老产物二级标题括号说明，导致 12-01 和 12-04 两场在摘要语义零变动的情况下，7 个 `insights` 块级缓存 `chunk_sha` 全部失配，`build-all --no-fetch` 报错且总断言由 `3893` 跌至 `3777`。
  - 💡 Lesson: 局部修补接口严禁对未修改区域跑规范化函数，必须按标题边界切片**逐字节保留原摘要**，并配脏标题回归用例。
  - 📌 Evidence: 提交 `4b35af3`；`tests/test_postprocess.py::test_refix_failed_job_preserves_raw_text_and_total_changed`；精准 `--session` 补抽 2 场后恢复 52/52 完整、3954 断言、0 问题。

- **[FAIL-041] `setdefault` 防不住显式 `None`、局部补跑覆写累计值、且全局子串替换易撞真校名** | Session: S-20261215 | 2026-12-15
  - 🔧 Approach: 初版 `refix_failed_job` 用 `seg.setdefault("raw_text", ...)` 留底、直接 `changed_count=changed` 更新任务；词表扩充初稿将 `金狮 -> 京师` 加入 `corrections_common`。
  - 💥 Failure Reason: ①真实产物未改句存 `"raw_text": null`，`setdefault` 不覆写导致丢原文；②单批变化 20 处覆盖了原本累计 500+ 处；③`sync_lexicon.py` Gate3 实测 `金狮 -> 京师` 会把花都真校名 `花广金狮` 改成 `花广京师`。
  - 💡 Lesson: 可为空的 JSON 字段判真值不靠 `setdefault`；局部补跑必须按全量重算累计指标；全局子串替换词表必须过自动化门禁，绝不靠肉眼放行。
  - 📌 Evidence: 提交 `09@3dd34c3`、`14@861dbe4`；Gate3 实时拦截日志与 66 passed 回归用例。

- **[FAIL-042] 单校专访降格规则漏扫 `topic` 轴，且同逻辑在服务端与导出脚本双写漂移** | Session: S-20261218 | 2026-12-18
  - 🔧 Approach: 初版 `normalize_evidence_levels()` 仅统计 `kind == "school"` 且按 `(session, entity)` 计数，同时在 `scripts/export_review_pack.py` 复制了一份 `normalize_promo_evidence_level` 与 `is_meta_chatter`。
  - 💥 Failure Reason: 培文总校长专访（`20261217` 小林升学）的 19 条误标 `官方口径` 中有 17 条落在 `topic` 轴、仅 2 条落在 `school` 轴，导致初版在真库中命中 0 条；随后修补时因双写被迫同步修改两处文件，还险些误伤同场引用官方梯度线的他校条目。
  - 💡 Lesson: 涉及整场属性（如单校专访）的归一化必须按场次覆盖 `school + topic` 双轴并先排除明确引用官方文件词的条目；跨脚本共用规则必须统一 import `wxlive.insights.profile` 作为单一真相源，禁止复制粘贴。
  - 📌 Evidence: NAS 实测 `校方宣讲口播` `0 → 19`、`培文外国语` `官方口径 2 → 0`；`tests/test_insights_service.py::test_no_fetch_rebuild_normalizes_evidence_levels_and_respects_override`。

- **[FAIL-043] 复盘包统计口径混用“场/条”、缓存未校输入指纹且 Stage 3 空保护误显 `PASS`** | Session: S-20261218 | 2026-12-18
  - 🔧 Approach: `filter_off_topic_sessions()` 返回被剔除场次数（5）直接格式化为“剔除 5 条”；`run_deep_review.py` 续跑仅判目标文件非空；Stage 3 因不要求 `[ID]` 导致 `citation_ok=True` 直接显示 `PASS`。
  - 💥 Failure Reason: 被独立红队审查（Alma）抓出总览算式 `4201 - 4 - 0 - 5 ≠ 4057`（实为 5 场 140 条）；同日重导新包不带 `--force` 会静默复用旧报告；Stage 3 4815 字无任何溯源检验却挂绿灯。
  - 💡 Lesson: ①凡输出过滤前后统计必配算术恒等式单测；②任何断点缓存必绑定输入文件 SHA-256 指纹；③不适用 `[ID]` 校验的阶段必须替换为真实可证伪的 `DATE-OK` 场次日期校验，严禁空保护显示 `PASS`。
  - 📌 Evidence: `tests/test_export_review_pack.py::test_export_stats_accounting_identity`、`tests/test_run_deep_review.py::test_pack_fingerprint_invalidation_on_pack_change_and_missing_meta` 与 `test_stage3_date_grounding_gate_valid_hallucinated_and_zero_dates`。

- **[FAIL-044] `TZX` 前缀冲突、16-bit 哈希碰撞与历史简报 `[ID]` 漂移穿透引用闸门** | Session: S-20261218 | 2026-12-18
  - 🔧 Approach: `registry.py` 给 `天执` 与专题 `择校策略与家庭决策` 同时分配了 `TZX`；`stable_prefix()` 截 4 位 SHA-1 且允许数字首字符；`01_overview_and_briefs.md` 保留 3 期历史简报的旧 `[ID]` 并被 `extract_pack_ids()` 收进合法集。
  - 💥 Failure Reason: 产生 34 条 `TZX` 跨轴撞号、`广州实验中学`/`南外实验` 撞 `E067C`、21 条数字前缀 ID 逃逸 `_CITE_RE`；历史简报 84% 旧编号已漂移却仍放行，引发 v2 报告错引 `[EE392-025]`。
  - 💡 Lesson: 全目录前缀唯一性与字母首字符必须写进单测门禁；历史简报与 `--baseline` 输入下游前必须剥离旧 `[ID]`；分批聚合必须加逐批归属校验。
  - 📌 Evidence: 提交 `f975c90`；220 实体目录唯一性单测 + NAS 全库 0 重复/0 数字前缀 + v3/v4 0 跨批越界。

### B4. 🏗️ Technical Debt Register

见 Zone A3 的台账（DEBT-001 ~ DEBT-012）。此处不重复，保持单一事实来源。

---

## Zone C — Session Archive（冻结区，新快照在最上方）

---

### 📸 Session Snapshot: S-20261218 | v0.6.4 | 2026-12-18 23:50

**Session Summary**: 围绕「NAS 近一个月直播解析质量评估 + 本地周期性深度复盘闭环」，全天完成四波演进并吸纳独立红队（Alma）7 项审查意见全量收口：

1. **v0.6.2 数据净化、Web 交互升级与本地复盘打包器（`ffd3322`）**：修复 `digestcheck` 502 真丢块判据；上游 `insights` 扩充排除项/过滤元话术/修假冲突/拆可行动日历；Web 端上线 `.cite-pill` 证据弹窗与尾校过滤；新增 `scripts/export_review_pack.py`。
2. **v0.6.3 上游零碰撞与 Hydrogen 4 阶段深度复盘 v3（`f975c90`）**：修复 `TZX` 碰撞（`天执→TZ`）、`stable_prefix` 字母首字符 + 6 位哈希、`check_full_row` `claim` 级排除拦截、易混校边界及 `校方宣讲口播` 单校专访降格；落地 `scripts/run_deep_review.py` 与 `config/ground_truth_gz.md`。
3. **v0.6.4 响应 Alma 7 项审查全量收口**：① 统计口径改 `场 / 条` 双计并加恒等式单测；② 回写 `Handover Book.md`、`TODO.md`、`RESUME.md` 与 `2026-12-18-retro.md` 四件套；③ 复盘缓存绑定 `input_fingerprint` 防同日静默命中旧报告；④ 导出侧复用 `profile.py` 单一真相源；⑤ `ground_truth_gz.md` 补齐 `穗教规字〔2025〕1号`、发布日、直链与复核周期；⑥ `service.py` 孤立档案清理改带空渲染守卫的安全归档至 `_archived/`；⑦ Stage 3 空保护升级为真实 `DATE-OK` 场次日期校验。

**终态验收**：本地全量 **1,060 passed**；NAS `v0.6.4` 三层验收全绿（**60/60 场完整、4,313 条断言、`verify-all` 0 问题、`_archived` 零泄漏**）；已基于最新 60 场数据重跑 v4 深度复盘。复盘：`docs/daily__pipeline_reviews/2026-12-18-retro.md`。

---

### 📸 Session Snapshot: S-20261215 | v0.6.1 | 2026-12-15 22:30

**Session Summary**: 从「对 NAS 近 7 天日志与文稿整理质量复盘」出发，全天完成三波闭环上线并经 NAS 真库三层验收（镜像 `c74e09550116`）：

1. **文稿整理与流式加固（`2936089`）**：实体清单确定性清洗（别名归一/合并重复/拆 `vs`/词表外标 `转写待核`/存疑点 ≤10 条）；`digestcheck` 支持中文数字与列式推导降噪（12-07/10/11 假阳性 `5/1/3 → 0`，12-02 `700.12` 硬失败仍在）；`fix_errors` / `suggest_title_parts` 切 SSE 流式 + 失败写 job log（顺手补齐 12-15 老胡场缺日期标题）；新增 `refix_failed_batches` 与 `/api/jobs/{id}/refix`。
2. **红队纠偏 + 复盘简报与 Ask 问答闭环（`c5e3564`、`0980315`）**：审查 DeepSeek 方案，否决「历史档案回注 `build_digest`（回环污染）」与「`superseded_by` 自动覆盖」；落地 `[MM:SS]` 溯源 + 时间戳防误报、`profile.py` 顶部「近期动态」+ 倒序含频道/内容时间线、`insights/brief.py`（0 LLM 骨架保底 + AI 综合 + `16000` 预算 + `[ID]` 强校验且不误判日期 + Web/ZIP/CLI 四点闭环）与 `insights/ask.py`（零向量库两阶段检索 + `12000` 预算）。全量 `1003 passed`。
3. **v6 词表 SSOT 同步 + 历史失败批补跑（`09@3dd34c3`、`861dbe4`、`4b35af3`）**：全库 52 场 56,964 句零误伤核验，`09` 主表新增 24 条校名错形、7 处单校区简称、7 项 `_待确认`（Gate3 拦下 `金狮→京师` 误改 `花广金狮`）；修掉 `refix_failed_job` 四处实测隐患（`raw_text=None`、累计 `changed_count`、词表纠错、逐字节保留旧摘要防震碎 insights 缓存）。全库 5 场 6 批失败纠错恢复 5/6（4/5 场转 `ok`，仅剩 12-01 batch 28）。

**终态验收**：精准 `--session` 补抽 12-01/12-04 7 块后，全库 **52/52 场完整、229/229 块、204 校 / 7 专题 / 3954 断言 / 687 招生节点 / 93 待复核（吸收 6 个高频简称）、`verify-all` 0 问题**；AI 简报（`group/deepseek`、引用校验通过）与 Ask 问答真机全通。复盘：`docs/daily__pipeline_reviews/2026-12-15-retro.md`。

---

### 📸 Session Snapshot: S-20261211 | v0.5.0 | 2026-12-11 09:55

**Session Summary**: King 让审 2026-12-10 Antigravity 新增的 insights 功能「还有没有瑕疵」，
审完直接修。修前先把现场钉住（只读）：NAS 容器 `service.py` 924 行 = 昨日版本；
47 场里 39 场完整、25 个失败块散在 7 场、1 场 truncated；`auto_switch=true` 但
`fallback_models=[]`。四个缺陷都复现过才动手：

1. **重算覆盖**：两块分别由主/备模型抽出，关掉自动切换再「秒级重算」，备用那块不命中缓存，
   服务只在零块命中时保护旧结果 → 断言 2 条降到 1 条，页面仍报「已启动」。
   修：同源（digest_sha 相同）且本次覆盖更少时保留旧断言与旧 meta，
   `problems` 标 `recompute_incomplete` / `preserved_previous`。
2. **裁决错绑**：裁决按编号存，编号按 `(场次, claim)` 排序生成；补入更早场次后
   「已证实」从 721 分漂到 718 分。修：绑定 `sha1(kind, entity, session, claim)`，
   旧编号仅在已发布快照可唯一对应且内容仍在时迁移，否则保留待迁移、不静默套用。
3. **设置副作用**：三个「测试」按钮都先 `PUT /api/settings`，探测失败也会把未保存的
   保留天数 / 清理逐字稿落盘并启动清理线程。修：只传本次草稿，后端参数全可选，
   掩码与空值回落已保存 Key。
4. **切换判据**：网关以 400 + `error.code=model_not_found` 表示模型不存在，
   抽取侧只看异常文本 → 备用调用 0 次；换成 502 就能切。修：结构化解析错误码，
   仅 400 且 code 精确匹配才切，错误文本只留状态码。

**被推翻的假设（重要）**：初稿判断「只读 AI 要点、不读逐字稿会大量漏内容」。
NAS 47 场量化后不成立：要点/正文压缩比中位 5–13 倍、要点很密；抽样「正文有数字而要点没有」
3 场各剩 1 条且多为噪声；本地 20261119_223040 的 1479 字截断是历史产物，NAS 同批正常收尾。
**结论：要点不是主要漏点，失败块与重算覆盖才是。**

**验收**：分支全量 922 passed / 2 skipped / 143s（基线 901）；insights 子集 118 passed。
**未上线**：容器仍是昨日版本，8 场异常待补跑。
复盘：`docs/daily__pipeline_reviews/2026-12-11-insights-fixes.md`。

---

### 📸 Session Snapshot: S-20261206 | v0.5.0 | 2026-12-06 09:55

**Session Summary**: King 要求「对最近一周的运行做全面复盘」。直接查 NAS 上 40 个真实任务
（17 场在 11-30~12-04），发现**收尾判据两个方向都在骗人**：

1. **9 场末句是「拜拜 / 明天见」，网页却一直挂「录音可能不完整」** ——
   `_recheck_stream_end()` 算了 `end_verdict=farewell`，但从不回写 `truncated`，
   而 UI 只看 `truncated`。
2. **12-04 19:07 那场在正文中间被 46 秒静音切断**：末句「…还有哪一些需要再去冲」，
   19:38 的下一场开头「情况下的这些路径呢…」—— 同一场直播被切成两段，
   中间约 18 分钟没录到，两段都显示 completed。默认阈值 40s 太短。

修复：`truncated` 跟随末句判据；静音默认 120s；道别词补「到这里/早点休息/晚安」；
末句是 `The.` 这类 ASR 碎片时回退一句；摘要标题规整（重复 H1 + prompt 括号说明）；
短稿不再报长度比异常。新增 `scripts/repair_job_meta.py`（历史回填 61 条）与
`scripts/mine_corrections.py`（6889 种纠错对，20 条安全候选）。同类项目调研见
`docs/同类项目借鉴-2026-12-06.md`（stream-rec / olive / LiveRecorder / finesub / FunASR）。

**Delta from Previous Save (增量变化)**

- 📁 New files:
  - `wxlive/jobmeta.py`（历史元数据修复的纯函数层）
  - `scripts/repair_job_meta.py`（dry-run 默认，写前备份）
  - `scripts/mine_corrections.py`（字符级 + 词组级纠错对挖掘）
  - `tests/test_stream_end_verdict.py`（13 条）、`tests/test_jobmeta.py`（8 条）、
    `tests/test_mine_corrections.py`（7 条）
  - `.dockerignore`（根目录，构建上下文 1.6 GB → 几 MB）
  - `docs/daily__pipeline_reviews/2026-12-06.md`
  - `docs/词表候选-2026-12-06.md`、`docs/同类项目借鉴-2026-12-06.md`
- ✏️ Modified files:
  - `wxlive/nas_runner.py`：`_recheck_stream_end` 回写 `truncated`；
    `_TRUNCATION_STOP_CODES`；`classify_segments_end` / `verdict_tail_text`；
    静音默认 120s；道别词 +3
  - `wxlive/mdview.py`：`normalize_digest()`，`compose_md` 统一走它
  - `wxlive/digestcheck.py`：长度比上限加短稿豁免
  - `wxlive/server.py`：详情页「末句: 已正常收工」chip；网页静音默认值 120
  - `docker/Dockerfile`：`COPY scripts /app/scripts`
  - `docker/docker-compose.yml`：日志轮转 3×10MB

**Lessons**

- 💡 **「判据算出来了」和「字段被改了」是两件事**：`end_verdict` 写了三个月，
  `truncated` 一次都没跟着动。UI 消费哪个字段，就必须把那个字段改对。
- 💡 **代价不对称时，默认值往安全侧偏**：误停丢 18 分钟内容，晚停只多几十 KB 静音。
- 💡 **改 `jobs.json` 后必须重启容器**：运行中的进程持有内存副本，
  下一次写盘会把回填结果覆盖回去（本轮实测过这个风险）。
- 📌 Evidence: `20261204_190756_244f0f` / `20261204_193852_356e35` 的末句与首句可直接拼接；
  `docs/词表候选-2026-12-06.md` 的复现命令。

---

### 📸 Session Snapshot: S-20261201-1745 | v0.5.0 | 2026-12-01 17:45

**Session Summary**: 月度复盘时对今天两场真实产物做审计，**发现验收脚本本身在给假绿灯**。
`audit_nas_job.py` 判 `llm_status` 写的是 `llm != "partial"`，而真实取值是
`f"partial: {err}"`（带原因后缀）→ 恒为真。任务 `20261201_080110_3da839`（1449 句）
摘要真的被截断了，一直打 ✅。修成三态归一后真机复验退出码 **0 → 1**。

顺势做掉 DEBT-012 的低成本处置：断流收尾时若真测到过声音，明确提示
「主播可能还在播 —— 建议回微信确认」。**没做自动重连** —— 404 归因服务端不可知，
先让人能判断。**过程中又抓到自己一个真 bug**：调用点写了 `self.silence_rms_threshold`，
那是 `NasSettings` 的字段、`NasJobRunner` 上没有，pytest 只吐 warning、5 条纯函数用例全绿，
而看门狗线程会吞掉 AttributeError → 收尾逻辑整段不执行。补端到端用例 + 判别力验证。

**Delta from Previous Save (增量变化)**

- 📁 New files:
  - `docs/daily__pipeline_reviews/2026-12-01.md`（本轮日复盘）
- ✏️ Modified files:
  - `scripts/audit_nas_job.py`：新增 `llm_state()` 三态归一，6 处比较统一走它
  - `wxlive/nas_runner.py`：新增 `annotate_stream_loss()`；`_watch_recorder`
    循环记 `last_heard_rms = verdict.rms`，收尾时调该函数（阈值取 `self._settings.*`）
  - `tests/test_audit_nas_job.py`：+4 用例（按真实取值形态：`partial: <原因>` / `skipped:` / `ok` / 空串）
  - `tests/test_nas_server.py`：+6 用例（5 纯函数 + 1 端到端 `_watch_recorder`）

**Decisions Made**

- **[DEC-022] 状态串判据必须用前缀归一，禁止等值比较**
  | Session: S-20261201-1745 | 2026-12-01
  - ❌ Problem: 程序自己拼的状态串是 `"<状态>: <原因>"`，拿裸字面量等值比会恒真/恒假。
  - ✅ Decision: 一律 `startswith` 归一成三态（通过 / 失败 / 未取到）。写判据前先 `repr` 真实取值。
  - 🔒 Constraint: `skipped`（配置跳过）/ `partial`（跑失败）/ 空串（老产物）**不能打同一个绿勾**。
  - 📌 Evidence: `scripts/audit_nas_job.py#llm_state`、FAIL-021

- **[DEC-023] DEBT-012 先解决「可判断」，暂不做自动重连**
  | Session: S-20261201-1745 | 2026-12-01
  - ❌ Problem: 404 断流时无法区分「主播下播」与「地址失效」，自动化重连会误伤已下播场次。
  - ✅ Decision: 只在**真测到过声音**时补一句人可判断的提示；没采到样本不臆断。
  - 🔒 Constraint: 自动化留到「新文案确认准确」之后再评估。
  - 📌 Evidence: `wxlive/nas_runner.py#annotate_stream_loss`、DEBT-012

- **[DEC-024] 测试通过 ≠ 测试有效，必须做判别力验证**
  | Session: S-20261201-1745 | 2026-12-01
  - ❌ Problem: 5 条纯函数用例全绿，真实调用点却写错属性，缺陷被线程吞掉。
  - ✅ Decision: 新增逻辑必须有一条走真实调用路径的用例；写完把 bug 注回去验证会红。
  - 📌 Evidence: `tests/test_nas_server.py#test_watch_recorder_end_to_end_survives_404_stop`、FAIL-022

**测试状态**: 636 → **646 passed**（83.6s，无 warning）
**NAS 状态**: 镜像 `sha256:0a328b3e`，三层验收全过，`job_count=28`、`active_count=0`

---

### 📸 Session Snapshot: S-20261201-night | v0.5.0 | 2026-12-01 21:00

**Session Summary**: King 让「对最近的运行 log 过一遍」，随后补充两点需求
（主动停止的场次没有下播话术；标题要带日期+频道+内容）并要求「全力推进」。
不照文档念，直接查 NAS 上 29 个真实任务的日志与产物 → 6 条问题，5 条 P0。

**关键判断：本轮不适合 swarm 拆路**。P0-1/2/4/5 与 P1-1 **全部落在
`wxlive/nas_runner.py`**，多路并行写必然撞车（herdr-swarm 规则要求
"每路绑定互不重叠的可写文件白名单"）。所以单路顺序推进 + 每步全量回归，
没有为了"看起来并行"而拆。

**Delta from Previous Save**

- 📁 New files:
  - `wxlive/titling.py`（标题构造/拆分/锁定判据）
  - `wxlive/mdview.py`、`wxlive/digestcheck.py`（从 `middle-slug` 移植进 main）
  - `tests/test_titling.py`、`tests/test_mdview.py`、`tests/test_digestcheck.py`
  - `docs/daily__pipeline_reviews/2026-12-01-night.md`
  - `docs/optimization-plan-2026-12-01-night.md`
- ✏️ Modified files:
  - `wxlive/nas_runner.py`：心跳提循环层 + 独立计时器；`classify_stream_end()`；
    `_recheck_stream_end()`；`_attach_digest_quality()`；`rename_job` 加锁；
    `retitle_jobs()`；`_maybe_auto_title` 改用日期判据；两处 md 重排
  - `wxlive/artifacts.py`：`QualityReport.fix_failed_batches` 并入 `ok`
  - `wxlive/digestcheck.py`：`truncation` 三态（hard/soft）
  - `wxlive/postprocess.py`：`suggest_title_parts()` 两段式，`suggest_title` 复用它
  - `wxlive/server.py`：`POST /api/jobs/{id}/title-lock`、`POST /api/jobs/retitle`
  - `scripts/audit_nas_job.py`：`[fix.failed_batches]` 检查项 + 结论汇总同源
  - `.dockerignore`：`*.bak` / `*.bak-*` / `*.orig` / `*.rej`
- 📊 Metrics: 644 → **719 passed**（+75），2 skipped，95s

**本次新增决策**

- **[DEC-025] 断流归因看末句内容，不看音量**
  | Session: S-20261201-night | 2026-12-01
  - ❌ Problem: RMS 判据在 9 场里 8 场误报（主播说完「再见」断流时当然有声音）。
  - ✅ Decision: `classify_stream_end()` 按末句判三态；`user_stop` 不参与判断
    （King 明确：主动停止的场次本来就没有下播话术）。
  - 📌 Evidence: `wxlive/nas_runner.py#classify_stream_end`、FAIL-025

- **[DEC-026] 标题格式定为「日期 频道 - 主题」，日期取 `created_at`**
  | Session: S-20261201-night | 2026-12-01
  - ❌ Problem: `auto_title` 从未生效；标题无日期，事后无法按时间定位场次。
  - ✅ Decision: 模型只负责识别「频道 / 主题」，日期与拼装规则留在本地
    （`titling.build_title`）。日期取录制开始时间，不取当前时间。
    人工改名自动加锁，批量修整默认 `dry_run`。
  - 📌 Evidence: `wxlive/titling.py`、FAIL-026

- **[DEC-027] 摘要截断分三态，不用二值**
  | Session: S-20261201-night | 2026-12-01
  - ❌ Problem: `digest_quality` 不看截断信号 → 真截断也绿；但直接判失败也会误伤
    （`3da839` 摘要五章节齐全、11705 字自然收尾，只是撞了续写上限）。
  - ✅ Decision: `hard`（截断+章节缺失，判失败）/ `soft`（截断但齐全，只提示）/
    不判（无信号）。同 `llm_state()` 的三态思路。
  - 📌 Evidence: `wxlive/digestcheck.py#check_digest`、DEC-022

- **[DEC-028] 本地 ASR 引擎维持 SenseVoice-Small INT8，不引入 WhisperX**
  | Session: S-20261206 | 2026-12-06
  - 🔍 Context: King 提出评估 `github.com/m-bain/whisperX`。用 600s 真实直播录音
    做四方案同台对比（同音频同切片）。
  - ✅ Decision: **不引入**。理由不是「WhisperX 差」，而是**它解决的问题本项目没有**：
    ① 准确率其实相当（繁转简后 CER 0.084 vs SenseVoice↔Gemini 互差 0.067）；
    ② 代价是 13.6 倍体积（3.26 GB）、20 倍耗时（RTF 1.748 vs 0.087）；
    ③ **0 标点 / 28 个 164 字长块**，下游「按行纠错 + 按句摘要」直接失效；
    ④ 两个卖点均不成立 —— 词级时间戳 SenseVoice 原生就有（逐字差 <0.1s，
       产物 `ts_source` 全 `exact` 1273/1273，Gemini 路径反而全 `estimated`）；
       说话人分离对单人主播零收益（`speaker` 实测 0/1048 非空）。
  - ❌ Alternatives: ①WhisperX+large-v3+GPU（RTF 会掉到 <0.1，但本项目无 GPU）；
    ②只借 WhisperX 的对齐能力补时间戳（已证明无收益，SenseVoice 时间戳精度相当）
  - 🔁 Revisit When: **上 GPU** / 需要**多说话人分离** / 需要**多语种混合**。
    即使满足，也必须先补**标点模型 + 繁转简**，否则下游不可用。
  - 📌 Evidence: `docs/ASR对比-WhisperX-vs-SenseVoice-2026-12-06.md`、
    `scripts/asr_bench/`、FAIL-035、FAIL-036

---

### 📸 Session Snapshot: S-20261130-1500 | v0.5.0 | 2026-11-30 15:00

**Session Summary**: King 要求「看一下这两天运行 log，看还有没有明显 bug」。先确认数据源 ——
本地 `gui_20261129/1130.log` **都不存在**，`gui_20261128.log` 里 08:15-08:19 那段是
单元测试假数据（11-28 那次"测试污染日志"修复前遗留），真实活动**全在 NAS**：
11-28 有 4 场、11-30 有 3 场（合计 7.5 小时 / 5331 句）。

巡检三路（结构/内容/性能）后修掉两个真实缺陷：
①**纯标点垃圾句**——9 场里 6 场命中共 24 处，最典型是主播翻资料的 63 秒停顿
被切成 9 个 `.`（每个 0.03-0.07 秒）。根因是 `sensevoice.py` 只过滤空字符串。
修法**按「除标点外无实义字符」而非按长度**——实测 `没放。/好吧？/第二。` 都是真实内容。
②**纠错统计未落盘**——`nas_runner._run_llm_postprocess` 收了 `fix_stats` 却丢弃，
导致 `20261130_080446_327420` 纠错 0.657 秒/句（健康值 0.064-0.076，**慢 9 倍**）时
无任何字段可归因。已补 `meta.text` 含耗时与秒/句。

另登记 DEBT-012（404 提前断流）。**DEBT-011 仍未修**（连续两轮，卡在 sudo 密码）。

**Delta from Previous Save (增量变化)**

- 📁 New files:
  - `docs/daily__pipeline_reviews/2026-11-30.md`（本轮日复盘）
- ✏️ Modified files:
  - `wxlive/sensevoice.py`：新增 `_PUNCT_ONLY_RE` + `_is_punct_only()`，在输出处过滤
  - `wxlive/nas_runner.py`：`_run_llm_postprocess` 增 `stats_out` 参数，
    补 `elapsed_seconds` / `seconds_per_line`；两处调用点写 `meta.text`
  - `tests/test_sensevoice.py`：+25 用例（12 个负向验证）
  - `tests/test_text_meta_config.py`：+2 用例（NAS 路径 stats + 失败路径）

**Decisions Made**

- **[DEC-020] 垃圾句过滤按「实义字符」判定，禁止按长度**
  | Session: S-20261130-1500 | 2026-11-30
  - ❌ Problem: 静音片段被模型吐成孤立标点。最直觉的修法是"过短的句子丢掉"。
  - ✅ Decision: 用正则判「除标点/空白外无实义字符」。
    **依据**：实测极短句（≤3 字）里 `没放。/好吧？/第二。/不行。/请问。` 全是真实内容，
    按长度会静默删除真实转写。
  - 🔒 Constraint: 必须做负向验证 —— 列出「绝不能丢的样本」并写成测试。
  - 📌 Evidence: `wxlive/sensevoice.py#_is_punct_only`、`tests/test_sensevoice.py`

- **[DEC-021] NAS 后处理统计必须落盘 `meta.text`**
  | Session: S-20261130-1500 | 2026-11-30
  - ❌ Problem: `fix_stats` 收下即丢，产物只有 `llm_status`，性能异常无法归因。
  - ✅ Decision: `_run_llm_postprocess(stats_out=...)` 带出统计，
    含 `elapsed_seconds` / `seconds_per_line` / `retry_count` / `failed_batches`，
    **失败路径也写**。两条调用路径（首次转写 + repostprocess）都覆盖。
  - 📌 Evidence: `wxlive/nas_runner.py`、`tests/test_text_meta_config.py`

**Verification Evidence**

- 全量 `pytest -q`：**618 passed**（基线 591 → +25 标点用例 +2 meta 用例）
- 反证 ①：过滤改成 `if False` → `test_transcribe_drops_punct_only_segments` 失败，
  报 `仍有纯标点句: ['。', '好，我们开始。', '？']`
- 反证 ②：`stats_out = None` 模拟修复前 → 两个 meta 用例均失败，报 `fix 统计丢失，实际: {}`
- 回扫验证：用修好的判定器扫 6 场历史产物，精确命中 24 个垃圾句，正常短句**零误删**
- 测试零污染：跑完全量后 `output/logs/` **无 11-29/11-30 新文件**
- 健康面实测：`rtf` 0.028-0.034、繁体 0、幻觉 0、密度 4.48-5.91、`tail_gap` ≤6.2s
- GUI 指纹机制首次实战：进程存活 2 天，标题栏 `4b20f7` 与代码算出来的一致 → 确认非旧代码

**Open Items Carried Forward**

- 🔴 DEBT-011 重建 NAS 容器镜像（连续两轮，卡 sudo 密码）
- 查 `20261130_080446_327420` 纠错慢 9 倍（依赖上一项）
- 评估 DEBT-012（404 提前断流）
- DEBT-005 可关闭（已有 4 场 1h+ 长播全部正常）
- `txTime` / Clash 告警条真机实测（连续三轮）
- DEBT-007 字段精简（连续三轮）

---

### 📸 Session Snapshot: S-20261128-0824 | v0.5.0 | 2026-11-28 08:24

**Session Summary**: 由 King 一句「推送 NAS 有错误，需要 token，但 GUI 没有输入 token 的选项」触发的排障。
查实**不是缺功能，而是屏幕上那个 GUI 进程是 11-26 17:55 启动的，比令牌输入框的重码提交
（`043429f`，11-27 11:14）早 17 小时** —— 功能在代码里，只是从未被加载。
顺着查下去修掉三个隐藏缺陷：令牌框宽 12 字符装不下 43 位令牌且无显示开关；地址与令牌从不落盘
（每次开窗口重填）；「体检」只打免令牌的 `/api/health`，令牌错也显示"在线"（假绿灯）。
体检改为 `health` + 空 body `POST /api/probe` 两步探针。随后应 King 追问「版本号是不是一直没变」，
查实项目里并存三个互不相干的版本号（标题栏 `1.0` 从首提交起 12 天未动 / 包 `0.2.0` / RESUME `v0.4.0`），
收口到 `wxlive.__version__` 单一真相源，并给标题栏加**源码指纹**以识别「改了代码没重启」的旧窗口。
最后修掉自己引入的测试污染（启动日志写进了生产日志，一轮全量 107 条）。

**Delta from Previous Save (增量变化)**

- 📁 New files:
  - `tests/test_version.py`（版本号一致性 5 用例）
  - `docs/daily__pipeline_reviews/2026-11-28.md`（本轮日复盘）
- ✏️ Modified files:
  - `wxlive/__init__.py`：新增 `__version__ = "0.5.0"`、`VERSION_LABEL`、`build_stamp()`
  - `wxlive/config.py`：新增 `NasConfig`（`base_url` / `token`）
  - `wxlive/userconfig.py`：`SAVEABLE` 增 `nas` 段，`build_config_from_user` 合并 nas
  - `wxlive/gui.py`：删硬编码 `APP_VER = "1.0"`，标题栏改 `v0.5.0 · <指纹>`；启动写日志；加载/回填 nas
  - `wxlive/gui_fetch.py`：NAS 目标框改两行布局（令牌 width 44 + 显示开关）、落盘、体重写为两步探针、401 改可执行指引
  - `tests/test_gui_fetch.py`：+6 NAS 用例；fixture 隔离 `OUTPUT_DIR`；修 2 个旧桩签名
- 🔄 Superseded:
  - 「GUI 令牌输入框待真机实测」这条遗留项**表述有误** —— 不是"没测"，
    而是当时跑的进程里根本没有该控件。已更正。

**Decisions Made**

- **[DEC-017] 访问令牌不做"自动获取"，只做"存一次免填"**
  | Session: S-20261128-0824 | 2026-11-28
  - ❌ Problem: King 提出能否「自动获取解密 token」。核实后发现混淆了两个 token：
    `decodeKey`（加密回放的 DRM key，早已全自动）与 `X-WXLIVE-Token`（NAS 鉴权，43 位随机）。
  - ✅ Decision: `X-WXLIVE-Token` **原理上不可自动获取**（它是用户自己设在 NAS `.env` 的密钥，
    能自动拿到 = 鉴权失效）。实施的是「写入 `config/user.json`（已 gitignore）+ 启动回填」。
  - 🔒 Constraint: 令牌不得进版本库、不得回显在日志/对话中。
  - 📌 Evidence: `wxlive/config.py#NasConfig`、`wxlive/userconfig.py#SAVEABLE`、`tests/test_version.py`

- **[DEC-018] 健康检查必须能鉴别鉴权，不能只探活**
  | Session: S-20261128-0824 | 2026-11-28
  - ❌ Problem: 「体检」只打 `/api/health`（免令牌端点），令牌错也报"在线"，实测推送仍 401。
  - ✅ Decision: 两步探针 —— `health` 判在线，空 body `POST /api/probe` 判鉴权。
    `401` = 令牌问题，`422`/`2xx` = 通过。探针无副作用（不建任务、不碰磁盘）。
  - 📌 Evidence: `wxlive/gui_fetch.py#_fetch_nas_health`；真实 NAS 三向实测
    （空令牌 / 错令牌 / 正确令牌 分别 False/False/True）

- **[DEC-019] 版本号单一真相源 + 标题栏带源码指纹**
  | Session: S-20261128-0824 | 2026-11-28
  - ❌ Problem: 三个版本号并存且标题栏 12 天未变，无法回答「屏幕上是哪一版」。
  - ✅ Decision: `wxlive.__version__` 为唯一真相源；`build_stamp()` 对 `wxlive/*.py`
    的 mtime+size 取 6 位哈希，用于识别「改了代码没重启」的旧窗口。
    刻意不依赖 git（`pythonw` 下跑 git 会弹黑框）。
  - 🔒 Constraint: 新增 `tests/test_version.py` 锁死一致性，防止再次漂移。
  - 📌 Evidence: `wxlive/__init__.py`、`wxlive/gui.py#APP_STAMP`、`tests/test_version.py`

**Verification Evidence**

- 全量 `pytest -q`：**581 passed**（基线 570，+6 NAS +5 版本，另修 2 个旧桩）
- 新测试有效性反证：`git stash` 回退修复后 6 个 NAS 用例 **6/6 失败**，恢复后 6/6 通过
- 真实 NAS 三向探针：空令牌→`令牌为空`/False；错令牌→`与服务端不一致`/False；正确令牌→`令牌有效`/True
- 推送链路：带真实令牌 `POST /api/probe` 返回 **200**（修复前必然 401）
- 持久化：磁盘 `config/user.json` 的 `nas` 段写入且重开回填；`_save_settings()` 前后令牌长度不变（41→41）
- 版本：真实窗口标题 `微信直播录音转写 v0.5.0 · 72698a`；`touch` 任一 `.py` → 指纹变 `41ab05`
- 测试零污染：跑 `tests/test_gui_fetch.py` 前后生产日志行数均为 **206**
- 运行确认：GUI 进程 PID 25768 @ 08:20:10，日志 `启动 … v0.5.0 · 源码指纹 4b20f7 · PID 25768`

**后续追加（本 Session 后半段，King 要求盯直播 + 整体规划）**

- **[新增] 2.6 小时真实长播全链路验收**：`20261128_073432_00dbef`《让孩子爱上学习》，
  07:34:32 → 10:13:02（158.5 分钟 / 290.3 MB / 16k）。
  ASR 266.4s（RTF 0.028）、1980 句、纠错 349 句（17.6%，与 18% 基线吻合）、
  后处理约 4 分钟。`transcript_complete=True`、`tail_gap=1.5s`、`llm_status=ok`。
  独立内容层扫描：繁体 0、幻觉 0、正文密度 5.91 字/秒、无复读。
  → **DEBT-005 转 `Partially-closed`**（还需 1-2 场确认）。
- **[新增] 发现 DEBT-011（High）**：NAS 容器镜像未重建 → `meta.quality` 永久缺失。
  决定性证据是任务日志从「ASR 完成」直接跳到「全部完成」，中间没有 `q.summary()` 输出。
- **[新增] 两个只读运维脚本**：`scripts/watch_nas_job.py`、`scripts/audit_nas_job.py`
  （+`tests/test_audit_nas_job.py` 10 用例）。
- **手机端优化验收完成**（King 于 08:30 告知）→ DEBT-009 `User-verified`。

**Open Items Carried Forward**

- 🔴 DEBT-011 重建 NAS 容器镜像（下一轮首件事）
- 再收集 1-2 场长播确认 DEBT-005
- `txTime` 剩余有效期 + Clash 断网告警条真机实测（连续两轮遗留）
- DEBT-007 字段精简（连续两轮遗留）

---

### 📸 Session Snapshot: S-20261127-1430 | v0.4.0 | 2026-11-27 14:30

**Session Summary**: 围绕“项目演进复盘 + 手机端公网直推短板修补 + 全端鉴权闭环”展开工作。在 11-26 下午完成代理 2023 体检接管与加密回放自动解密推 NAS（`0b08ed4`、`834d5d3`）的基础上，今日整理提交 XSC 词表扩充与 `build_vocabulary(60, 40)` 统一注入（`adfa9b9`），修复长直播分块摘要超时无重试、全端禁用 `max` 思考档位并打通 `WXLIVE_TOKEN` / `WXLIVE_ALLOWED_HOSTS` / `WXLIVE_READ_AUTH` 全端鉴权闭环（`043429f`）；排查今早 `08:07` 假停播实为手机端修复前预加载串台，指导手机端完成整改后在 NAS 重建容器（`sha256:dca75fdff`）并按用户偏好调优为“网页免密只读 + 写操作 Token 保护”。

**Delta from Previous Save (增量变化)**

- 📁 New files:
  - `wxlive/artifacts.py`、`tests/test_artifacts.py`（产物繁简/幻觉自检，11-26 午间合入）
  - `scripts/bench_effort.py`、`scripts/lexicon_retro.py`
  - `docs/思考强度档位复测-2026-11-26.md`、`docs/词表定期复盘可行性-2026-11-26.md`
  - `docs/daily__pipeline_reviews/2026-11-27.md`（本轮日复盘）
- ✏️ Modified files:
  - 本地抓流/加密回放推 NAS：`wxlive/systemproxy.py`、`wxlive/fetch.py`、`wxlive/gui_fetch.py`、`wxlive/nas_runner.py`、`wxlive/stream_capture.py`
  - 词表与 ASR 注入：`lexicon/xsc.json`、`wxlive/lexicon.py`、`auto_pipeline.py`、`scripts/auto_transcribe_after_stop.py`、`wxlive/gui.py`
  - 分块重试、禁用 `max` 与全端鉴权：`wxlive/postprocess.py`、`wxlive/config.py`、`wxlive/server.py`、`docker/docker-compose.yml`、`docker/.env.example`
  - 测试与档案：`tests/test_{artifacts,gui_fetch,lexicon,live_stream_url,nas_server,postprocess_truncation,text_meta_config}.py`、`Handover Book.md`、`docs/project-state/RESUME.md`
- 🔑 Key changes:
  - 全量单元测试从 512 passed, 2 skipped 增长至 **570 passed**（正式目录 `.venv-trim` 实测 `96.92s`）
  - NAS 容器使用最新代码重建并完成内网/公网鉴权实测（`GET /` & `GET /api/jobs` 无令牌 `200`；`POST /api/probe` 无令牌 `401`、带有效 `X-WXLIVE-Token` 达 `422`）

**Decisions Made This Session**: DEC-014, DEC-015, DEC-016

**Failed Attempts This Session**: FAIL-010, FAIL-011, FAIL-012

**Cognitive State at Close（会话关闭时的思维状态）**

- PC 端与 NAS 端代码及 `.env` 鉴权配置已全部落盘并验证；手机端 `wechat_live_nas_pusher` 已由用户确认按交接清单修改，但尚未在开启 `WXLIVE_TOKEN` 后的真实直播中做端到端滑切推送实测。
- 本地 `main` 分支已有 9 个提交领先 `origin/main`（含本次存档待提交），尚未 `git push`。

**Context Window Highlights**

- 用户对“打开 NAS 网页还要输密码”明确表示太复杂，要求关闭 `WXLIVE_READ_AUTH`，保留写操作 `WXLIVE_TOKEN`；这一权衡已在 `DEC-016` 与 `RESUME.md` 固定，避免后续会话误翻回。
- 对 `08:07` 任务持续录制 3 小时的排查证明了音频抽样转写（RMS + 实际内容识别）比猜开关状态更可靠。

**Session Reflect Report**

- **R1 — 成功模式**:
  - **真音频抽样定位**：直接拉取现网进行中任务的末尾/分段音频跑 RMS 与本地转写，一举排除“静音判停失效”的假象，定位出“手机端串台导致标题与流错配”的真根因。
  - **`king-workstyle` 凭据保护 + 可逆部署**：NAS `.env` 先备份再改，43 位强随机 Token 全程不进对话或日志，从 `WXLIVE_READ_AUTH=true` 秒级回切 `false` 并双端验证。
- **R2 — 边界案例**:
  - **`WXLIVE_READ_AUTH` 默认值冲突**：从纯公网安全角度默认开了 `true`，但与用户“网页免密看列表、只锁写入/推送”的直觉冲突（FAIL-011）。已沉淀到风格档案和 `DEC-016`。
  - **跨工作树跑测试的 CWD 陷阱**：worktree 目录下直接用绝对路径跑主目录 tests 会加载旧代码（FAIL-012）。
- **R3 — 改进信号**:
  - 下次跨端（PC/NAS + 手机 Termux）联调涉及鉴权开关时，先明确读写分级策略，再落盘配置。
  - `project-save` 的校验器 `validate_closure.py` 仍期待 `ReadMe.md` 含版本头、且对 `Handover Book - Archive.md` 在未归档时也报缺少文件；在本项目仍坚持 `DEC-003` 不覆盖 `README.md`，验证时需明确说明该预期差异，不把脚本失败粉饰为全部通过。

---

### 📸 Session Snapshot: S-20261126-0030 | v0.3.0 | 2026-11-26 00:30

**Session Summary**: 围绕“微信直播解析 → 飞牛 NAS 远程录音转码 → 文字整理”全链路做架构体检与 GitHub 同类经验对照，分三路 Swarm（`hc:t9` / `hc:t10` / `hc:t12`）并行修复并补充测试，随后将改动同步至飞牛 NAS 重建 `wxlive-nas` 容器并完成全套验收。

**Delta from Previous Save (增量变化)**

- 📁 New files:
  - `.dockerignore`（仓库根构建排除规则）
  - `docs/daily__pipeline_reviews/2026-11-26.md`（当日复盘）
- ✏️ Modified files:
  - 本地抓流/代理：`wxlive/systemproxy.py`、`wxlive/gui_fetch.py`、`wxlive/fetch.py`
  - NAS 拉流/转码/保留：`wxlive/nas_runner.py`、`wxlive/stream_capture.py`、`wxlive/server.py`、`wxlive/retention.py`
  - ASR/后处理/完整性：`wxlive/quality.py`、`wxlive/session.py`、`wxlive/engine.py`、`wxlive/pipeline.py`、`wxlive/postprocess.py`、`wxlive/lexicon.py`、`wxlive/gemini_asr.py`、`scripts/auto_transcribe_after_stop.py`
  - 对应测试：`tests/test_{engine,gemini_asr,gui_fetch,gui_support,lexicon_path,nas_server,postprocess_truncation,quality,retention,stream_capture}.py`
  - 档案：`Handover Book.md`、`docs/project-state/RESUME.md`

**📊 Metrics**

| 指标 | 结果 |
|---|---|
| 全量测试 (`python -m pytest -q`) | **512 passed, 2 skipped** (55.43s) |
| NAS 健康检查 (`/api/health`) | 200 OK (`ok: true`, `ffmpeg_path: "/host-ffmpeg/ffmpeg"`, `job_count: 10`) |
| NAS 宿主机 ffmpeg 编码 | `8.1.1-mediasrv` 产出 `59844B` flv |
| NAS 中文库下载回归 | `200` (`112544B`) |
| NAS 容器出网 | `baidu.com` / `channels.weixin.qq.com` 均 `200` |

**Decisions Made This Session**: DEC-011, DEC-012, DEC-013

**Failed Attempts This Session**: FAIL-008, FAIL-009

**📋 Session Reflect Report**

- **R1 — 成功模式**: Swarm 三路按“代理抓流 / NAS 拉流保留 / ASR 后处理”边界清晰拆分并行，主会话统一收口 `.dockerignore` 位置与全量测试，最后用 NAS 实机重建闭环验收。
- **R2 — 边界案例**: `wong` 不在 NAS `docker` 组导致普通 SSH `docker` 命令报错，经用户授权后通过 `sudo -S` 完成重建；容器内无 `curl`，改用 Python `urllib` 完成容器内出网与健康检查。
- **R3 — 改进信号**: 真实桌面 GUI（Clash 断网态）与新版 NAS 容器真实 1h+ 直播推流仍待下一场开播实机验证。

---

### 📸 Session Snapshot: S-20261117-1900 | v0.2.0 | 2026-11-17 19:00

**Session Summary**: 用户提了四个问题（思考强度档位 / 音频格式 / 字段冗余 / 纠错耗时），
随后追加「设计验证流程跑格式对比」「改 16k」「完善项目」「跑一次全流程实测」「复盘」。

三个最有价值的发现都不是从代码里读出来的，而是实测逼出来的：

1. **22 分钟纠错耗时的真凶是串行批处理**（27 批），不是思考强度。
   并发 + 退避重试后 **615s → 51–80s**。顺带发现原逻辑把网关瞬时抖动
   当永久失败，导致 **4–12% 句子静默漏纠**。
2. **格式压缩"省 97%"是个陷阱**。四层验证后发现 ASR 自身噪声（±3.8%）
   比任何格式差异都大；而崩溃恢复测试中 **FLAC 彻底损坏、Opus 丢约 1 秒**。
   结论是**不改压缩格式**，改 16k WAV（无损、崩溃安全、省 67%）。
3. **全流程实测暴露「产物看起来正常但少了 3 分钟」**。网关 RTF 飙到 3.8 时
   收尾被截断，json 完全没生成，而 md/jsonl 看起来分布正常。

**Delta from Previous Save (增量变化)**

- 📁 New files:
  - `tests/test_output_layout.py`（11 条：分目录/兼容性/收尾落盘/停止原因/统计真实性）
  - `tests/test_lexicon_path.py`（4 条：路径归一化）
  - `docs/思考强度与后处理耗时实测.md`（436 行，四层验证法完整数据）
  - `docs/项目体检-2026-11-17.md`（165 行，含 7 项发现 + 修复记录）
  - `docs/全流程实测-2026-11-17.md`（130 行，10 分钟真实录制数据）
  - `docs/daily__pipeline_reviews/2026-11-17.md`
- ✏️ Modified files:
  - `wxlive/postprocess.py`（并发 + 退避重试 + `out_stats` 可追溯）
  - `wxlive/gemini_asr.py`（workers 4→8，推翻旧注释）
  - `wxlive/audio_capture.py`（`out_rate` 消费侧重采样 + `stop(reason=)`）
  - `wxlive/pipeline.py`（产物目录修正 + `_enqueue_tail` + `drain_timeout`）
  - `wxlive/session.py`（`audio_dir` 支持）
  - `wxlive/engine.py`（`failed_chunk_count` / `has_content_loss`）
  - `wxlive/config.py` / `userconfig.py`（`TextConfig` + 词表路径归一化）
  - `record_only.py` / `wxlive/gui.py` / `wxlive/cli.py`（16k + 停止原因）
- 🗑️ Deleted: `output/recordings/20261116_100221_wechat_live_real.wav`（16.5MB，
  零引用测试录音，用户批准）；6 个错位产物迁移到 `output/transcripts/`

**📊 Metrics**

| 指标 | 变化 |
|---|---|
| 测试数 | 277 → **293 passed** |
| 后处理耗时（1048 行） | 615s → **51–80s**（8–12x） |
| 录音体积 | 5.76 → **1.82 MB/分钟**（-67%） |
| ASR 并发 | 4 → 8 路（1.86x） |
| 提交数 | 10 个（`3260cab` → `6969cd4`） |

**⚠️ Failed Attempts This Session**

7 条，见 Zone B3 的 FAIL-004 ~ FAIL-007（本轮新增 4 条）。
其中 3 条是同一类错误：**验证链路前没有先量化噪声/确认激励源**。

**📋 Session Reflect Report**

**R1 — 成功模式（Success Patterns）**

- **`king-workstyle` 的"证据优先"规则在本轮价值最大。** 格式压缩那个任务，
  如果直接按"省 97% 就改"执行，会引入「崩溃丢最后 1 秒」的故障模式而不自知。
  正是因为坚持"先测噪声基线"，才发现 ASR 噪声比格式差异还大，
  从而得出"测不出来就不该改"的正确结论。
- **`wechat-live-recorder` 技能的"已确认实测结论"表避免了重复劳动。**
  多次想重新验证"2 倍速是否影响质量"时被这张表拦住，直接引用既有结论。

**R2 — 边界案例（Edge Cases）**

- **「跑一次全流程」这个要求让我纠结过要不要报告失败。**
  第一次跑 10 分钟，进程退出码 1、转写少 3 分钟、json 没生成。
  当时有两个选择：①报告"跑通了"（因为音频完整、md 有内容）；
  ②报告真实缺陷。选了 ②，并定位到根因是外部超时 + 收尾无告警。
  **这个选择是对的还是靠"用户要求实测"这个外部约束推着走的** ——
  如果用户只说"跑一下看看效果"，很可能就滑过去了。
- **用户在格式压缩上明确问了"有没有价值做"，而我第一版分析给的是"技术可行"。**
  这两者不是一回事：可行 ≠ 值得。补了工程维度（崩溃恢复）才回答问题。

**R3 — 改进信号（Improvement Signals）**

| 规则 | 本 Session 是否应触发 | 是否实际执行 |
|---|---|---|
| A1 先述计划 | Y（四个任务） | Y（先给 plan + AskUserQuestion） |
| A4 先问后做 | Y（格式策略/字段兼容/落地范围/派活方式） | Y |
| B1 强制核查 | Y（多处） | **部分 Y** —— 见下 |

**漏触发项**：`B1 强制核查` 在"体检报告写 session.py 有未使用导入"时没做到。
用 grep 数出现次数就下了结论，没做人工复核 → FAIL-006。
这是本轮唯一的"未核查就下结论"。

**需要细化的规则**：现有规则没覆盖「静态扫描结论的可信度」这一类 ——
建议加一条：**任何基于 grep / 正则的自动化结论，写进报告前必须至少抽查一处原文。**

**Skill 触发精度问题**：`herdr` 派工两次都成功（一次做对 4 项改动），
但**它的端到端验证只跑 1 次，不能替代我的多次交叉验证** ——
本轮失败批问题就是我复跑才发现的。这条应写进 herdr 派工的验收惯例：
**要求 agent 的验证结果，必须由我独立复跑一次才算数。**

---

### 📸 Session Snapshot: S-20261116-2345 | v0.1.0 | 2026-11-16 23:45

**Session Summary**: 用户报「GUI 隔段时间闪一下黑框」。定位到根因不是后台进程，而是状态条每 60 秒自检时用 `reg query` 读注册表——`pythonw` 无控制台，每个 console 子进程都会分配一个新控制台窗口。改用 `winreg` 直读（一次自检子进程 6 → 0）+ 新增 `winproc` 统一注入 `CREATE_NO_WINDOW`。途中撞出一个既有 bug：`_ui_queue` 初始化顺序错误导致防断网自检**从上线起从未生效**，一并修复。

**Delta from Previous Save (增量变化)**

- 📁 New files:
  - `wxlive/winproc.py`（54 行，统一隐藏窗口封装）
  - `tests/test_no_console_flash.py`（210 行 / 9 条断言）
  - `docs/GUI黑框闪烁治理.md`（142 行）
  - `Handover Book.md`（本文件）
  - `docs/daily__pipeline_reviews/2026-11-16.md` + `_TEMPLATE.md`
  - `docs/project-state/RESUME.md`
- ✏️ Modified files:
  - `wxlive/systemproxy.py`（+110/-58，`winreg` 直读 + 共享状态）
  - `wxlive/gui_fetch.py`（+48/-23，状态变量前移 + 不可见时跳过自检）
  - `wxlive/fetch.py`（ffmpeg/ffprobe 改 `winproc`）
  - `wxlive/stream_capture.py`（ffprobe/ffmpeg 改 `winproc`）
  - `auto_pipeline.py`（powershell 改 `winproc`）
  - `tests/test_gui_fetch.py`（+1 用例）
  - `TODO.md`
- 🗑️ Deleted files: 无
- 🔑 Key changes: 一次完整自检的子进程调用次数 **6 → 0**，耗时 180ms → 0.94ms；
  防回归测试盯"子进程个数"这个因，而非"看起来不闪"这个果

**Decisions Made This Session**: DEC-001, DEC-002, DEC-003, DEC-004

**Failed Attempts This Session**: FAIL-001, FAIL-002, FAIL-003

**Cognitive State at Close（会话关闭时的思维状态）**

- 主线已收口：修复、测试、文档、提交全部完成，工作区干净，236 passed 连跑三轮。
- 一条未闭合的线索：`tk.tcl` 偶发错误仍未定位。已确认是既有问题（HEAD 对照），
  但根因不明。**下一位接手者别急着用 skip 消掉它**。
- 另一个待验证的细节：`_fetch_view_visible()` 在"最小化到任务栏"时是否真返回 False。
  本轮只在一个 `withdraw()` 的场景验证过不抛异常，**没有验证跳过逻辑真的生效**。

**Context Window Highlights**

- 用户一开始猜"是不是 Go 之类的在后台跑"，这个假设被证伪。真正的洞察是：
  **间歇性 UI 现象先怀疑周期性动作，而周期性动作先查自己代码里的 `after()` 定时器。**
- 用户明确要求"我不想每次隔段时间屏幕就闪烁一下"——这不是洁癖，是可用性问题。

**Session Reflect Report**

- **R1 — 成功模式**
  - **"定量验证优先"救了这个任务。** 如果只满足于"黑框不见了"，就会停在
    "加个 flags"（FAIL-003）。正是因为绕回来看"一次自检到底起了几个进程"，
    才发现根因是轮询方式选错，而不是调用姿势不对。
  - **防回归测试盯因不盯果。** 把 `subprocess.run` patch 成炸弹 + 全仓扫描，
    这两条断言以后能自动拦住同类问题，而不是等用户再报"又闪了"。
  - **HEAD worktree 对照实验**（`git worktree add /tmp/head-probe HEAD`）是判断
    "这个 bug 是不是我改出来的"的高效手段，比反复 stash 干净。本轮用它证明了
    `tk.tcl` 错误与改动无关。

- **R2 — 边界案例**
  - **两次探针假阴性**（FAIL-001/002）。连续两次测出"现象无法复现"，
    差点得出"用户描述有误"的错误结论。转折点是想清楚"我测的对象本身
    就不可能体现出差异"。
  - **`ReadMe.md` / `README.md` 冲突**。skill 要求写 `ReadMe.md`，
    但那个名字在 Windows 上就是 GitHub 的 `README.md`。
    直接按 skill 执行会摧毁已提交的文档——这类"规则与现实的冲突"需要停下来判断，
    不能机械执行（见 DEC-003）。

- **R3 — 改进信号**
  - **下次做"间歇性 UI 现象"排查时，第一步就该问"有没有周期性定时器"，而不是
    "有没有后台进程"。** 本轮绕了远路（先去想 Go 后台），虽然最终收敛，但
    次序可以更好。
  - **验证探针本身要先自检。** 两次假阴性都是"探针没有能力体现差异"。
    以后写验证脚本前先问一句："如果 bug 存在，我这段代码能看出来吗？"
  - **project-save skill 的文件名假设需要适配 Windows**（`ReadMe.md` vs `README.md`）。
    已在 DEC-003 记录，但 skill 层面若继续在其他 Windows 项目复用，会重复踩。

**Compact File Tree Snapshot**

```
14-WeChat_live/
├── README.md                    # GitHub 面向用户说明（勿覆盖）
├── Handover Book.md             # ← 本文件（交接簿）
├── TODO.md
├── auto_pipeline.py
├── 启动.bat / 启动-调试.bat
├── wxlive/                      # 27 个模块
│   ├── winproc.py               # ★本轮新增：统一隐藏窗口
│   ├── systemproxy.py           # ★winreg 直读
│   ├── gui_fetch.py             # ★状态变量前移
│   ├── audio_capture.py / stream_capture.py
│   ├── gemini_asr.py / quality.py / transcriber.py
│   ├── lexicon.py / postprocess.py / render.py
│   └── ...
├── tests/                       # 18 个文件 / 236 用例
│   ├── test_no_console_flash.py # ★本轮新增 9 条
│   └── test_gui_fetch.py        # ★+1 条
├── docs/                        # 13 篇文档
│   ├── GUI黑框闪烁治理.md        # ★本轮新增
│   ├── daily__pipeline_reviews/ # ★本轮建立
│   └── project-state/RESUME.md  # ★本轮建立
├── lexicon/ / config/ / output/
└── tools/
```

---
