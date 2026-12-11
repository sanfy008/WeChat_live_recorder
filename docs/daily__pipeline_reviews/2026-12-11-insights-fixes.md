# 2026-12-11 智能分析（insights）缺陷修复复盘

> 触发：King「调取昨天 antigravity 新增的功能历史，看看它优化的功能是否还有瑕疵」→「开始修复」。
> 对象：2026-12-10 的三个提交 `4835ba3`（合并 12-09 档案功能）/ `f4f0ba0`（双轴解构）/
> `3efa54e`（Web 控制台 + 模型自动切换），以及当日下午的方案 A 热修（当时 3 个文件未提交）。
> 本文只记录**可复现**的缺陷与判据；结论以命令输出为准。

## 1. 修前现场（只读核对）

| 项目 | 实测 |
|---|---|
| NAS 容器 | `wxlive-nas` Up；`/app/wxlive/insights/service.py` 924 行 = 昨日版本，本次修复未上线 |
| 语料覆盖 | 47 场：`sessions_complete=39`，`failed_chunks=25`（分布在 7 场），`truncated=1` |
| 断言规模 | `assertions_count=2574`，学校 158，专题 7，人工裁决 0 |
| 模型链 | `auto_switch=true`，但 `fallback_models=[]` —— 开了切换却没有备用可切 |
| 最近一轮 | 2026-12-10 22:48 `cancelled`，该轮只完成 1 场 |

异常场次（全部记在 `report.health.problems`，未当成功）：
`20261203_193759 粤知升初(2块)`、`20261204_080105 老胡侃升学(7块)`、`20261204_081235 小林升学(3块)`、
`20261209_075911 小林升学(1块)`、`20261209_192921 老胡侃升学(6块)`、`20261210_080015 老胡侃升学(3块)`、
`20261210_193009 老胡侃升学(3块)`、`20261123_104627 北大文辉(truncated 1)`。

## 2. 修掉的四个缺陷

### 2.1 重算缺块会覆盖已有断言（commit `a9dab18`）

- **现象**：一场两块分别由主模型与备用模型抽出后，关掉自动切换再点「秒级重算」，
  备用模型那块不命中缓存；服务只在**零块命中**时才保护旧结果，一块命中即整场覆盖。
- **实测**：进程内复现，场次与总表断言从 **2 条降到 1 条**，后端返回 `partial`，
  页面仍提示「已启动秒级重算」。
- **修法**：`store.should_preserve_full_session()` 只在**同一份要点（digest_sha 相同）**
  且本次覆盖块更少时保留旧断言 + 旧 meta；`aggregate_and_render()` 统一以磁盘
  `full_sessions/*` 汇总，`problems` 增加 `recompute_incomplete(...)` 与
  `preserved_previous`，`INDEX.md` 输出「重算不完整场次」。
- **回归**：`test_no_fetch_missing_chunk_preserves_previous_complete_result`、
  `test_cancelled_partial_preserves_previous_complete_result`、
  `test_meta_incomplete_and_preserve_decision`（覆盖 5 种保留/不保留分支）。

### 2.2 人工裁决会贴到另一条断言（commit `a9dab18`）

- **现象**：裁决按断言编号（`HS-001`）存；编号按 `(场次, claim)` 排序生成，
  补录更早场次后整体漂移。复现：给「721 分」标已证实，补入更早的「718 分」后，
  **标记落到 718 分，721 分变 `HS-002` 且失去标记**。
- **修法**：`profile.row_identity()` = `sha1(kind, entity, session, claim)` → `ov:xxxx`，
  渲染与落盘都按稳定身份；旧编号只在**已发布快照能唯一对应且内容仍存在**时迁移
  （`published_rows_for` 按裁决时间取快照），否则保留待迁移、**不静默套用**。
  展示编号跟随当前发布，绑定不随编号漂移。
- **兼容**：`list_overrides()["overrides"]` 仍可按断言编号查到同一条裁决，旧调用方不受影响。
- **回归**：`test_override_binds_to_content_when_assertion_ids_shift`、
  `test_legacy_id_override_safely_migrates_when_content_still_present`、
  `test_legacy_id_override_migrates_only_when_published_content_matches`。

### 2.3 三个「测试」按钮会静默保存整张设置表（commit `e288403`）

- **现象**：「拉取可用模型」「测试模型链」「测试 LLM 接口」都先 `PUT /api/settings`
  再探测；探测失败时，页面上**未点保存**的保留天数、「同时清理逐字稿」也一并落盘，
  满足条件还会启动清理线程。
- **修法**：三个按钮改为只提交本次草稿（endpoint / api_key / model / fallback / effort），
  后端 `test_llm` / `list_llm_models` / `test_insights_llm` 全部参数可选，
  不传时行为与旧接口一致；掩码 `****` 与空值一律回落到已保存 Key，不当作新凭据。
  另：`auto_switch` 开但无备用时，页面明确显示「未配置备用模型」，不凭空补模型。
- **回归**：`test_insights_ui_draft_buttons_and_partial_feedback`（断言页面不再出现
  `await saveSettings(true)`）、`test_nas_server.py` 中草稿/掩码/无备用三组用例。

### 2.4 HTTP 400 + `model_not_found` 不切换（commit `197ff35`）

- **现象**：网关把「模型不存在」以 HTTP 400 + 响应体 `error.code=model_not_found` 返回；
  抽取侧只看异常文本，`urllib` 的异常串里没有该词 → 主模型重试两次，备用调用 **0 次**；
  同样的失败换成 502 却能切换。
- **修法**：`postprocess._http_error_code()` 只从真实 `HTTPError` 读 ≤8KB 响应体并解析
  `{"error":{"code":...}}`（受控字符集），`is_model_not_found_error()` 仅在
  **HTTP 400 且 code 精确等于** `model_not_found` 时成立；`extract.py` 用它参与切换判定，
  并从 `_SWITCHABLE_TOKENS` 移除该词避免字符串包含误判。错误文本只留状态码，
  响应体与密钥不进产物。
- **回归**：阳性 1 组（切备用，调用次数 m1/m2 各 1，超时 75/180）+ 阴性 3 组
  （其他业务码 / `model_not_found_v2` / 只在 message 里出现）均不切换且不回显密钥。

## 3. 一个被量化推翻的假设（记录在此，避免后人重复）

审计初稿判断「全量分析只读 AI 要点、不读逐字稿，会大量漏掉小升初信息」。
用 NAS 真实产物量化后**不成立**：

- 47 场逐字稿与要点都齐全，`digest/body` 压缩比中位数约 5–13 倍（要点本身很密，
  例如某场正文 44.7K 字 → 要点 24.1K 字）；
- 抽样「正文有数字事实、要点无该数字」的候选，3 场各只剩 1 条且多为噪声
  （「三科180分」被要点改写为别的表述、「8点06分」属于寒暄）。
- 本地旧产物 `20261119_223040` 的要点确实在 1479 字处截断（结尾「…不保证进二中/执信/」），
  但那是**本地历史产物**，NAS 上同一套 47 场要点全部以正常标点收尾，无截断。

结论：**要点输入不是当前的主要漏点**，真正丢数据的是抽取失败块与重算覆盖。
遗留观察：`meta.digest_quality` 只写在任务 doc 里，insights 读不到；
若日后出现要点截断，insights 无法自行发现（暂列待办，未改动）。

## 4. 验收

| 项 | 结果 |
|---|---|
| 修复分支全量 | **922 passed, 2 skipped / 143s**（基线 3efa54e + 热修为 901） |
| insights 子集 | 118 passed |
| 容器代码版本 | 仍为昨日 924 行版本 —— **本次修复尚未部署** |
| 线上数据 | 只读查询，未触发任何分析任务、未改设置 |

## 5. Next Action

1. **部署**：`docker compose -f docker/docker-compose.yml up -d --build`，
   三层验收（文件行数 → 容器内 import → 用新函数跑真实产物）。
2. **补跑**：上表 7 场 partial + 1 场 truncated，用修复后的抽取（8000 tokens / 75s 快切 /
   精确 400 切换）重跑，目标 `failed_chunks=0`。
3. **配置**：确认 `insights_fallback_models` 是否应恢复（当前空列表 + `auto_switch=true`）。
4. 待办：insights 消费 `digest_quality`，要点截断时不让该场算「完整」。

---

# 追加（2026-12-11 下午）：所谓「LLM 链接不稳定」其实是 token 预算被思考吃光

King 反馈「当前还是 llm 链接不稳定，停止解析，优化逻辑之后重跑失败的」。
读 NAS 运行日志 + 容器内实测后，结论与「链接不稳」不同：

## 1. 日志证据

补跑（8 场 / 41 块）从 10:21 跑到 15:04，**25 块失败、清一色同一个错**：

```
llm_error:TimeoutError:The read operation timed out
```

每个失败块的间隔是 **9 分 14 秒**（12:26:49 → 12:36:03 → 12:45:16），
即 `180s 读超时 × 3 次尝试 + 3s/8s 退避`。成功的块要 138~195 秒。

## 2. 同一块（2438 字）的实测对照

| max_tokens | 思考字数 | 正文字数 | finish | 断言条数 | 耗时 |
|---|---|---|---|---|---|
| 8000 | 15987 | **0** | 无 | 0 | 31.5s |
| 16000 | 34574 | 2462 | length | 截断 | 59.6s |
| 24000 | 22407 | 9116 | stop | 25 | 77.8s |
| 24000（hydrogen） | 0 | 8227 | stop | 23 | 23.1s |

`reasoning: {"effort":"minimal"}` 反而更糟（思考 40447 字、正文 0）。

**结论**：该模型（group/deepseek → 网关解析为 `asari/deepseek-v4.1-flash-1017`）
是思考型，单块固定消耗 ~14k reasoning tokens。非流式请求必须等整段生成完才返回，
于是 180s 读超时必然触发 —— 不是网络抖动，是「正文根本没预算生成」。

## 3. 改法

- `postprocess._call_stream()`：SSE 流式读取，只累积 `delta.content`，
  `delta.reasoning` 丢弃；网关不认 `stream` 时自动降级整段读取。
- `_complete_multi` / `_complete_multi_with_retry` 增加 `stream` 参数与 `empty` 标记。
- `extract_chunk_raw` 走流式，`timeout` 从「整段生成预算」改成「判死线」：
  `STREAM_STALL_SECONDS=60`，即 60 秒收不到任何字节才判连接已死。
- 正文为空时报 `llm_empty_content(reasoning_chars=..., finish=...)`，
  不再静默变成「抽到 0 条」。
- `FULL_MAX_TOKENS` 8000 → 24000。

## 4. 效果（真实线上）

- 单场验证 `20261210_193009`：修复前 3 块全失败；修复后 **3/3 完成、0 失败**
  （76s / 104s / 102s），`kept=52, dropped=0, parse_errors=0, truncated=0`。
- 其余 7 场补跑中：前 5 块全部成功、每块 60~83 秒、每块 +25 条（单块上限）。

## 5. 遗留

- deepseek 单块 ~16.8k tokens；同内容 hydrogen 23s 且无思考（成本约 1/4）。
  是否换模型是配额决策，需 King 定。
- 今天两场新直播（20261211_080044 / 20261211_081023）尚未分析。

---

# 追加二：从结果逆向审查（2026-12-11 傍晚）

补跑完成后知识库 3161 条断言，按「结果」反查质量，得到 4 个可量化问题。

## 1. 校验器在做真事（先确认这一点）

抽取 3641 条、落盘 3161 条，丢弃 480 条（13%）。抽样核实：

| 原因 | 条数 | 核实结果 |
|---|---|---|
| quote_not_found | 363 | 抽 233 条，**逐字稿里也找不到** → 模型改写/编造 quote，拦对了 |
| entity_not_in_quote | 65 | 36/59 是别名误杀（`entity_raw=十六妹` → 归一成 `十六中`） |
| number_not_in_quote | 44 | 4/4 抽样是 quote 句中截断，数字在紧随同段 → 误杀 |
| excluded_alias / quote_too_long | 8 | 正常 |

## 2. 改了两处过窄判据（commit `0af0f17`）

- **数字**：quote 命中失败后，再在同一段落（`context_block`，空行分界、≤1200 字）复核，
  命中打 `number_in_context`。仍是原文子串，不引入模型自证。
- **实体**：接受 `entity_raw`，但**必须与实体共享名字主干**（`_shares_name_core`，前缀 ≥2 字）。
  这道闸是必须的：不加时实测把「越秀区」当成「十六中」的别名直接放行，等于校验器失效。
- 同一批 211 个缓存块 A/B：旧判据丢 **483**，新判据丢 **418**，救回 **65 条**
  （数字 44 全救回、实体别名 21）。

## 3. 秒级重算被模型名挡住（commit `4ccc501`）

库里的块分属 5 个模型名（`auto/gemini-4-hydrogen` 144、`asari/deepseek-v4.1-flash-1017` 39、
`google/gemini-4-hydrogen` 24、`workbuddy/deepseek-v4.1-flash` 2、`group/deepseek` 2）。
`--no-fetch` 原本仍按 `cfg.model` 匹配 → 整库命中不了，40 多场被标
`recompute_incomplete + preserved_previous`（98 条噪音），而数据其实都在。
`no_fetch` 语义是「用已落盘分块重新校验并重渲染」，不该被模型名挡住 → 改为不按名匹配。

## 4. 锚点补分块号（commit `0af0f17`）

原先 3161 条断言的 `anchor` 全都没有 `chunk`，只能按场次统计，无法定位「哪一块抽得少」。
现在 3244/3244 行都带 `anchor.chunk`。

## 5. 一个被排除的假设

怀疑「同一学校反复讲导致断言重复」：实测 **261,189 对跨场同实体断言，近似重复 0 对**
（度量先自检：同义句判 True、无关句判 False）。断言是事实级的，去重不用再投入。

## 6. 效果（线上，秒级重算）

| 指标 | 改前 | 改后 |
|---|---|---|
| 断言 | 3161 | **3244**（+83） |
| 丢弃 | 480 | **418**（-62） |
| 健康问题 | 98（噪音） | **4**（只剩今天 2 场未分析） |
| chunk 归属 | 0 / 3161 | **3244 / 3244** |

## 7. 仍待处理

- **实体归一**：181 个学校实体里 72 个只有 1 条断言；`二本`/`二系`/`军中`/`侨城` 是 ASR 噪声；
  `113` / `113中` / `113沿岗` / `113金融城` 是**四个校区**（按项目规则不能合并，但需要
  明确的校区归属表）。这一步要人工定表，不能自动合并。
- **quote 编造率 10%**：365/3641 的 quote 在要点和逐字稿里都不存在。可在校验失败时
  对该块做一次「只返回能逐字引用的条目」的重试，成本约 +1 次/块。
- 今天两场直播（`20261211_080044` / `20261211_081023`）仍未分析（7 块）。

---

# 追加三：零成本救回改写过的 quote（2026-12-11 晚）

追加二里最贵的问题是「365 条 quote 在原文里根本不存在」。再查一步发现：
这些行并不是凭空编的，而是**模型把原文改写成了自己的话**（大量是「需要存疑的点」
那类归纳句）。既然原文就在手上，就没必要再花 token 重抽。

## 做法（commit `36bca92`）

`verify.relocate_quote(row, text)`：到原文里找「同时含该行**全部数字**与**实体名**」的句子，
唯一命中、或相似度明显领先第二名（差 ≥0.2 且 ≥0.3）才改；否则返回 None 交给校验器丢。
`extract.relocate_row_quotes()` 在**落盘前**执行，缓存分支也执行 —— 所以秒级重算就能全库生效。

## 效果

| 指标 | 追加二后 | 追加三后 |
|---|---|---|
| 断言 | 3387 | **3668** |
| 丢弃 | 436 | **126**（-71%） |
| `quote_not_found` | 365 | **61** |
| 重锚定行 | 0 | **293**（flags 可查 `quote_relocated`） |
| 完整场次 | 47 / 49 | **49 / 49** |
| verify-all | — | 断言 3668 / 问题 0 |

抽样核对重锚定行：quote 都是要点里真实存在的句子，claim 与 quote 讲的是同一件事
（例：quote「**一中655分"超第三梯度23分"与第三梯度627不符**：按627应超28分…」，
claim「一中655分超第三梯度23分的说法与第三梯度线627分不符」）。

## 实体复核清单（commit `36bca92` + `7178240`）

新增 `insights/entity_review.md`：只标记、不合并（校区不可混）。共 84 个待定，
分三类：目录外仅 1 条（可能需补目录）、过短、疑似班型/批次/ASR（`二本`/`二系`/`军中`/`大奥`…）。

修这一版时踩了个坑：`resolve(allow_dynamic=True)` 会把长尾名注册进 resolver，
导致「是否在目录」永远为真、清单只剩硬编码的 4 个。改为构造时留 `curated_keys()` 快照
（commit `7178240`），清单从 4 个恢复到 84 个。
