# wxlive 夜间优化迭代计划（2026-12-01 21:30）

> 依据：King 21:07 与 21:23 两轮指令 + 本轮对 29 个真实任务的日志/产物审计。
> 原则：每条改动必须绑定一条**能跑出 exit 0 的判据**，且判据落在程序影响不到的事实上。

---

## 0. 本轮审计结论（事实，非推断）

| # | 事实 | 证据 |
|---|---|---|
| A | 静音监测 5 分钟心跳日志**永不输出** | `nas_runner.py:1013-1032` 是 `if/elif`；有声音时 `checked=True` 恒成立 → `elif` 死代码。实机：任务 `20261201_210433_aadcef` 录 1302s，`logs` 仅 3 条 |
| B | `annotate_stream_loss` 判据会**大面积误报** | 9 场 404 任务里 7 场末句是明确下播道别（"再见/不见不散/就到这里"），而 RMS>阈值 在全部 9 场都成立 → 7 场会被补"主播可能还在播" |
| C | `failed_batches` 无人消费 | `3da839` 的 `failed_batches=[28,31]`，审计/quality/digest_quality 全绿；批次 28 有 12 句修正被丢弃 |
| D | 摘要 `partial` 是误报，且自检抓不到真截断 | `3da839` 摘要五章节齐全、11705 字自然收尾，却标 `partial`；同时 `digest_quality.ok=True` 完全不看 `truncated` |
| E | 容器跑的不是 main | 容器有 `digestcheck.py`/`mdview.py`，`git ls-tree main` 无此二文件；`middle-slug` 的 nas_runner 与 main 差异 0 行 |
| F | `auto_title` 是死代码 | 29 个任务 `auto_named` 全为 `None`；无一个标题含日期 |

---

## 1. King 的两点补充（本轮新增需求）

### 1.1 主动停止的场次没有"下播话术"
> "有些直播不是我特别想要的…我自己选择了停止录制并转录，所以可能没有直播时候说的下播的语言标记"

**含义**：`user_stop` 是**用户主动判定"够了"**，本身就是一个强信号 ——
它既不是"截断"，也不需要"主播可能还在播"的提示。

**设计结论**：
- `user_stop` 归入 `COMPLETE_STOP_REASONS`（已如此），**不加任何断流提示**。
- 末句判据必须能处理"无道别话术"的情况：`user_stop` 走独立分支，**不做末句内容判断**。
- 只有 `stream_ended_404` / `auth_expired_403` 这类**服务端掐断**才需要判断末句。

### 1.2 标题自动修整：日期 + 频道 + 简要内容
> "前面是录播时间（一般日期即可）、录播的频道和简要的内容"

**现状**：`auto_title` 存在但从未生效（见 F）；标题全为人工输入，无日期。

**设计结论**：
- 标题格式：`YYYY-MM-DD 频道 - 内容主题`
- 频道来源优先级：① 用户录制时填的名称（若非占位符）→ ② LLM 从内容推断 → ③ 省略
- **必须保住人工改名**：新增 `title_locked`，人工 `rename_job` 后置 true，自动命名不再覆盖
- 新增 `source_name` 保存原始录入名，改名不破坏溯源
- 新增批量修整接口，用于历史 29 个任务

---

## 2. 迭代项与优先级

### P0-1 静音监测心跳日志（`nas_runner.py`）
- 把 `elif` 拆成独立 `if`，用**独立** `last_heartbeat_log` 计时（不能与静音日志共用）
- 心跳间隔 300s，内容含「已分析 Ns / 已录 X MB / 当前 RMS」
- **判据**：`tests/test_nas_server.py::test_watch_recorder_emits_heartbeat_when_sound_present`
  —— 跑真实 `_watch_recorder`，构造"全程有声音"的场景，断言日志里出现心跳且静音日志为 0
- **判别力验证**：把 `if` 改回 `elif`，该用例必须红

### P0-2 断流提示改用末句判据（`nas_runner.py`）
- 新增 `classify_stream_end(last_text)` → `"farewell" | "truncated" | "unknown"`
- 道别词表：再见/拜拜/不见不散/明天见/下次/下播/就到这里/结束了/讲到这/改天聊
- `annotate_stream_loss(stop_code, stop_text, last_text, last_heard_rms, threshold)`：
  - `farewell` → 不加提示（正常下播）
  - `truncated` → 加「末句不完整，疑似被掐断」
  - `unknown`（无末句）→ 退回 RMS 判据，但文案降级为"无法判断"
  - `user_stop` / `silence_timeout` / `stream_ended` → 直接原样返回
- **判据**：用本轮 9 场真实末句做参数化用例，7 场道别断言不加提示，2 场截断断言加提示
- **判别力验证**：旧的 RMS 版本喂进去，7 场道别用例必须红

### P0-3 `failed_batches` 进验收（`scripts/audit_nas_job.py` + `artifacts.py`）
- 审计新增 `[fix.failed_batches]` 检查项，非空即 ❌ 并列出批次号与受影响句数
- `meta.quality` 增加 `fix_failed_batches`（扁平数值，可跨场比对）
- **判据**：`test_audit_nas_job.py::test_failed_batches_reported`；喂 `[28,31]` 必须 ❌，喂 `[]` 必须 ✅

### P0-4 摘要自检消费 truncated（`digestcheck.py` 移植 + `nas_runner.py`）
- `digest_quality` 增加 `truncated` / `failed_chunks` 入参；`ok=False` 当 truncated 为真
- 修正误报：`max_continuations` 用尽但**章节齐全**时，标 `partial_soft` 而非 `partial`
- **判据**：`test_digestcheck.py::test_truncated_forces_not_ok` + `test_complete_sections_not_flagged`

### P0-5 容器版本收敛
- 把 `middle-slug` 的 `digestcheck.py` / `mdview.py` / `test_digestcheck.py` / `test_mdview.py` 移植进 main
- 手工合并 `nas_runner.py` 的 5 处改动（**保留** main 今天的 `annotate_stream_loss`）
- `.dockerignore` 增加 `*.bak*`、`*.bak-*`
- **判据**：`git ls-tree -r main --name-only | grep digestcheck` 有输出；容器 `grep -c digestcheck /app/wxlive/` ≥1

### P1-1 标题自动修整（`postprocess.py` + `nas_runner.py` + `server.py` + GUI）
- 新增 `build_title(date, channel, topic)` 纯函数
- `suggest_title` 升级：同时返回 `{channel, topic}`，而非单串
- `rename_job` 增加 `lock` 参数；新增 `title_locked` / `source_name` 字段
- 新增 `POST /api/jobs/{id}/auto-title`（已存在）扩展 + `POST /api/jobs/auto-title-all`
- 前端：标题旁加「🔒 已锁定」与「AI 重命名」按钮
- **判据**：`test_title.py` 覆盖格式、频道推断、锁定保护、日期取自 `created_at`

### P1-2 历史任务批量修整
- 一次性脚本 `scripts/retitle_jobs.py`，dry-run 默认，`--apply` 才写
- 保护：`title_locked=True` 跳过；无 LLM 时只补日期
- **判据**：dry-run 输出 29 行对照表；`--apply` 后 `git diff` 无源码改动，jobs.json 有 29 处 title 变化

---

## 3. 文件所有权矩阵（本轮单路推进的原因）

| 文件 | 涉及项 |
|---|---|
| `wxlive/nas_runner.py` | P0-1, P0-2, P0-4, P0-5, P1-1 |
| `wxlive/postprocess.py` | P1-1 |
| `wxlive/digestcheck.py` | P0-4（新文件） |
| `scripts/audit_nas_job.py` | P0-3 |
| `wxlive/server.py` | P1-1 |

**结论：P0-1 / P0-2 / P0-4 / P0-5 / P1-1 全部落在 `nas_runner.py`，多路并行写必然撞车。**
故本轮**不用 swarm 拆路**，改为单路顺序推进 + 每步全量回归。
（swarm 适合本轮的只有 P0-3 审计脚本，但它只有 40 行，单独开一路的成本高于收益。）

---

## 4. 执行记录（实际落地情况）

| 项 | 状态 | 提交 |
|---|---|---|
| P0-1 心跳日志 | ✅ 完成，判别力验证通过（注入 → 3 红 → 恢复 → 绿） | `223574a` |
| P0-2 断流判据改内容 | ✅ 完成，8 场真实道别末句 + 1 场半句做参数化用例 | `223574a` |
| P0-3 `failed_batches` 进验收 | ✅ 完成，真机 `3da839` 内容层 通过 → 未通过 | `223574a` |
| P0-4 摘要截断三态 | ✅ 完成，判别力验证通过（注入 → 5 红 → 恢复 → 绿） | `223574a` |
| P0-5 容器版本收敛 | ✅ 代码已同步 NAS（MD5 逐文件核对一致），**待重建镜像** | `223574a` |
| P1-1 标题自动修整 | ✅ 完成，含 GUI 按钮与锁定指示 | `223574a` / `ee65f05` |
| P1-2 历史批量修整 | ✅ 接口与 dry-run 就绪，真实 29 条预览：27 可改 / 2 占位名跳过 | `651315a` |
| 文档回写 | ✅ 日复盘 + Handover Zone A/B/C + RESUME | `2798671` |

**测试**：644 → **725 passed**（+81），2 skipped。

### 执行中的两个额外发现

1. **`retitle_jobs` 会给占位名补日期** —— dry-run 预览 29 条真实数据时发现
   `orig_2079009824565503324_orig` 会变成 `2026-11-23 orig_2079..._orig`，
   看起来整理过实际仍不可读。已改为跳过（`651315a`）。
   **教训**：批量操作必须在真实数据上 dry-run，构造样本看不出这类问题。

2. **审计的 `content_ok` 是硬编码布尔式** —— 新判据不进这一行，
   ❌ 打了结论还是"通过"。这是 FAIL-024，已记入 Handover。

### 未完成

- **NAS 镜像重建**：等录制结束（`active_count` 归零）。
  代码已同步到 `/vol1/1000/docker/wxlive-nas/wxlive/`（MD5 已核对），
  旧代码备份在 NAS `/tmp/wxlive_code_backup.tgz`（240 KB）。
- **历史标题实际落盘**：需要 King 确认 dry-run 对照表后再 `--apply`。

---

## 5. 验收总闸

1. 每项各自的专项用例全绿
2. 全量 `pytest tests/ -q` 通过数 ≥ 644 + 新增数
3. 每条新用例做**判别力验证**（把 bug 注回去必须红）
4. 部署后三层验收：health 200 → 容器内 `grep` 到新函数 → 真实任务产物含新字段
5. 回写四份项目文档（日复盘 / Handover Zone A / Zone B/C / RESUME）
