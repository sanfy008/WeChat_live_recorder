# 本地 ASR 方案对比：SenseVoice-Small vs WhisperX

**测试日期**：2026-12-06 01:40–02:35（Asia/Shanghai）
**测试机**：Intel i7-6700（4C8T）/ 24 GB RAM / **无 GPU** / Windows 10
**测试音频**：`output/_asr_bench/bench600.wav`
- 取自真实直播录音 `20261120_202520_rec.wav` 的 1880–2480s
- 16 kHz mono PCM16 / 600.0s / VAD 判定语音 597.2s（**99.5% 真人讲话**）
- 选段方法：20s 窗口算 RMS，取语音最密的连续 600s（rms_min=0.1481）

---

## 一、先厘清对比对象

| | 当前生产方案 | 待评估 |
|---|---|---|
| 引擎 | sherpa-onnx **SenseVoice-Small INT8** | **WhisperX 3.8.6** |
| 模型 | `csukuangfj/sense-voice-zh-en-ja-ko-yue-2024-07-17` | faster-whisper small / large-v3 |
| 架构 | 非自回归 CTC（单遍前向） | 编码器-解码器 + 自回归解码 |

> **WhisperX 不是新模型。** 它是 faster-whisper 之上的流水线包装：
> VAD → Whisper 转写 → wav2vec2 强制对齐 →（可选）pyannote 说话人分离。
> 所以「模型对比」的实质是 **SenseVoice vs Whisper**；
> WhisperX 的增量只有 **词级时间戳** 和 **说话人分离**。

---

## 二、模型体积（实测磁盘）

| 方案 | 磁盘 | 倍数 |
|---|---|---|
| **SenseVoice-Small INT8** | **239 MB** | 1.0x |
| WhisperX + small | 464 MB + 对齐模型 ≈360 MB = **824 MB** | 3.4x |
| WhisperX + large-v3 | 2.9 GB + 对齐模型 ≈360 MB = **3.26 GB** | **13.6x** |

---

## 三、速度（CPU int8，600s 音频）

| 方案 | 推理耗时 | RTF | 2h 直播推算 |
|---|---|---|---|
| **SenseVoice-Small (2t)** | **52.2s** | **0.087** | **≈ 10.5 分钟** |
| Gemini hydrogen（云端 8 并发，参考） | 24.6s | 0.041 | ≈ 5 分钟 |
| WhisperX + small (batch=8) | 349.2s | 0.582 | ≈ 70 分钟 |
| WhisperX + large-v3 (batch=4) | **1048.5s** | **1.748** | **≈ 3.5 小时** |

**WhisperX 还要再加对齐开销**：120s 音频对齐 **53.7s**，比转写本身（40.6s）还长。
→ 端到端实际成本再翻一倍。

> ⚠️ small 的 349.2s 是与 large-v3 并行争抢 4C8T 时测得，偏悲观。
> 单独跑的 120s 基准：small RTF 0.338 / large-v3 RTF 1.816。
> 无论取哪个数，**SenseVoice 快 4–20 倍**，结论不受该噪声影响。

---

## 四、质量（600s 同段）

| 指标 | Gemini(云端) | **SenseVoice** | WX-small | WX-large-v3 |
|---|---|---|---|---|
| 汉字数 | 3407 | **3393** | 3155 | 3247 |
| 语速（字/秒 ÷ 597.2s） | 5.70 | **5.68** | 5.28 | 5.44 |
| **繁体残留** | 0 | **0** | **260** | **210** |
| **标点总数** | 340 | **328** | **0** | **0** |
| 句数 | 188 | 131 | 28 | 28 |
| 带句末标点句 | 127 | **131(100%)** | **0** | **0** |
| **>80 字超长句** | 0 | 1 | **23** | **26** |
| 关键短语命中(8项) | 8/8 | **8/8** | 6/8 | **8/8** |
| **CER vs SenseVoice**（繁转简后） | — | — | 0.132 | **0.084** |

### 4.1 一个必须说清的修正

我最初用 60s 分桶统计字数，看到 large-v3 在 300–360s 只有 214 字（SenseVoice 325），
一度判断它「漏了一整段」。**这个判断是错的。**

改用严格判据（逐字对齐后找 ≥25 字的整段删除）复查：

| 模型 | ≥25 字整段缺失 |
|---|---|
| WX-small | **0 处** |
| WX-large-v3 | **0 处** |

那个窗口只是**主播语速慢 + 夹英文**（"Hurry to 这个词…"），不是漏字。
这正是 MEMORY.md §1.7「看到明显不合理的数字，先怀疑度量」的现场复现。

**修正后的结论**：Whisper 系列比 SenseVoice 少 4–7% 汉字，是**零散省略口语虚词**
（"是的是的"→""、"这个这个"→"這個這個"），**不是丢内容**。

### 4.2 繁简是最大干扰项，必须剥掉再比

原始 CER 看起来 large-v3 很差（0.178），但**大部分差异是繁体字形**，不是识别错。
用项目自带的 `lexicon.to_simplified` 转简后：

| 模型 | CER 原样 | **繁转简后** |
|---|---|---|
| WX-small | 0.2530 | **0.1318** |
| WX-large-v3 | 0.1783 | **0.0836** |

参照：SenseVoice 与 Gemini（两个独立引擎）之间 CER 是 **0.0665**。
→ **large-v3 转简后的 CER 0.0836 与「两个不同引擎互相之间的差」同一量级**，
说明它的中文识别水平与 SenseVoice/Gemini 相当，**不是差一档**。

### 4.3 但 large-v3 仍有真实错误

| 音频实际 | WX-large-v3 |
|---|---|
| 使劲背单词 | **词进备单词** ❌ |
| 改革元年 | **改革的元一年** ❌ |
| 试水了 | **失水了** ❌（两处）|
| 成绩出来 | **报告能不能敢** ❌ |

这些是真实的同音字错误，且**不会被繁转简修复**。

### 4.4 标点缺失是硬伤，与准确率无关

Whisper 系列输出 **0 个标点、28 个句块（最长 164 字）**。本项目下游依赖：
- LLM 纠错按「行」批处理 → 无标点 = 无句界，批次语义被打散
- 摘要按句聚合
- 逐字稿要给人读

补标点要么再跑一个标点模型（+时间+体积），要么靠 LLM 重标（+成本且会改字）。
**这一项直接决定 WhisperX 在本项目里不可用。**

---

## 五、WhisperX 的两个卖点，实测都不成立

### 5.1 「词级时间戳」—— SenseVoice 本来就有，且精度相当

WhisperX 的核心卖点是 wav2vec2 强制对齐给每字精确时间戳。
但 **SenseVoice 作为 CTC 模型原生就输出逐 token 时间戳**，项目已在用
（`sensevoice.py::_split_sentences` 拿它切句）。

实测同段 120s 逐字对比（WhisperX 对齐 / SenseVoice 原生）：

| 字 | WhisperX | SenseVoice | 差 |
|---|---|---|---|
| 反 | 0.05 | 0.12 | 0.07 |
| 应 | 0.17 | 0.24 | 0.07 |
| 过 | 0.29 | 0.30 | 0.01 |
| 来 | 0.43 | 0.42 | 0.01 |
| 了 | 0.55 | 0.54 | 0.01 |
| 你 | 1.01 | 0.96 | 0.05 |
| 平 | 1.15 | 1.14 | 0.01 |
| 常 | 1.29 | 1.26 | 0.03 |
| 背 | 1.51 | 1.50 | 0.01 |
| 词 | 1.79 | 1.74 | 0.05 |

**差异全部 < 0.1 秒（一帧量级）。** 而且 SenseVoice 多保留了逗号 token（0.66s），
WhisperX 因丢标点，`了`与`你`之间 0.46s 的停顿被抹平了。

补充证据：项目里 SenseVoice 产物 `ts_source` 是 **`exact`（1273/1273 条）**，
Gemini 产物是 `estimated`（358/358）。
**本项目时间戳最准的那条路恰恰是 SenseVoice。**

### 5.2 「说话人分离」—— 本项目用不上

WhisperX 支持 pyannote 3.1，但需 HuggingFace token 并接受用户协议（本次未测）。
本项目是**单人主播直播**，`speaker` 字段实测 0/1048 非空 —— 零收益。

---

## 六、WhisperX 的额外风险（实测踩到）

1. **依赖链重且脆**：装 whisperx 自动拉 pyannote-audio 4.2 + pytorch-lightning +
   torchvision + optuna + nltk，约 3 GB，并把 torch 从 2.5.1 顶到 2.8.0。
2. **对齐会被 nltk 卡死**：首次 `whisperx.align()` 直接抛 `LookupError` +
   `[nltk_data] Security Violation`，必须手动下载 punkt_tab 解压到 NLTK_DATA 才能跑。
   **这是运行时才暴露的坑，装完不等于能用。**
3. **torchcodec / FFmpeg 不匹配**：每次加载刷一屏警告。
4. Python 3.12 + Windows 不在 WhisperX 主要支持路径上。

对比：SenseVoice 走 sherpa-onnx，纯 onnxruntime，无 torch 依赖，239 MB 单文件。

---

## 七、结论

### 一句话
**不建议引入 WhisperX。** 它的**中文识别水平确实与 SenseVoice 相当**（转简后 CER 0.084 vs
两个独立引擎互差 0.067），但代价是 **13.6 倍体积、20 倍耗时、0 标点、繁体残留**，
而它唯一的两个卖点——词级时间戳（SenseVoice 原生就有且差 <0.1s）和说话人分离（本项目不需要）——
都不成立。

**这不是「WhisperX 差」，是「它解决的问题本项目没有」。**

### 分维度

| 维度 | 谁更好 | 差距 |
|---|---|---|
| 模型体积 | **SenseVoice** | 239 MB vs 3.26 GB（13.6x）|
| 速度 | **SenseVoice** | RTF 0.087 vs 1.748（**20x**）|
| 中文准确率 | **平手** | 转简后 CER 0.084 vs 独立引擎互差 0.067 |
| 标点/分句 | **SenseVoice** | 328 标点/131 句 vs 0 标点/28 块 |
| 繁简 | **SenseVoice** | 0 繁体 vs 210 繁体（需额外后处理）|
| 数字规范化 | 平手 | 都正确输出 85/500 |
| 词级时间戳 | **平手** | 差 <0.1s，SenseVoice 还多保留标点 token |
| 说话人分离 | WhisperX | 本项目不需要 |
| 部署复杂度 | **SenseVoice** | 单 onnx 文件 vs 3 GB 依赖 + nltk 手动补数据 |

### 什么情况下才值得回头看 WhisperX

1. **多说话人**（圆桌、连麦、访谈）—— 需要 pyannote 分离时
2. **有 GPU** 时 RTF 1.748 会掉到 0.1 以下，速度劣势消失；那时 large-v3 的准确率优势才划算
3. 需要**英文/多语种混合**（large-v3 多语种更强，实测它把 "Hurry to" 正确识别出来了）

### 建议的下一步（按收益排序）

1. **不改架构**，继续用 SenseVoice。RTF 0.087 + 字级 `exact` 时间戳，已是 CPU 上的合理上限。
2. **真正值得投入的是已有短板**，不是换引擎：
   - 本项目 Gemini 路径句级时间戳偏差中位 19.3s（playbook §5.2）→ 本地 SenseVoice 路径已是 `exact`，
     把默认引擎稳定在 local 即可解决
   - 领域词表命中率实测只有 1/555（本段内容未涉及校名）→ **词表覆盖与本段内容不匹配**，值得专项
3. 若要提升准确率，性价比最高的是**在 SenseVoice 输出上做 LLM 纠错**（项目已有），
   而不是换一个更慢的 ASR。

### 如果未来一定要试 Whisper 路线

只在大-v3 + GPU 的组合下有意义，且必须补两样：
- **标点模型**（否则下游全部失效）
- **繁转简**（项目已有 `to_simplified`，直接接上即可）

---

## 附：原始数据（已于 2026-12-06 09:10 清理）

> 结论是「不引入 WhisperX」，故测试期产生的 venv（2.3GB）、HF 权重（5.8GB）、
> pip 缓存（1.27GB）与中间产物**全部清理**，共回收约 **9.4GB**。
> 项目真实 HF 缓存（`E:\DevCaches\huggingface`，含 SenseVoice 与 faster-whisper 全系列）未动。

复跑方式（脚本已归档，不依赖被删的中间产物）：

| 脚本 | 用途 |
|---|---|
| `scripts/asr_bench/run_wx.py` | WhisperX 跑批（需先装 whisperx 到独立 venv）|
| `scripts/asr_bench/run_gemini.py` | Gemini 跑批（走项目自带 `wxlive.gemini_asr`）|
| `scripts/asr_bench/run_align.py` | WhisperX 词级对齐（需 nltk punkt_tab）|
| `scripts/asr_bench/evaluate.py` | 指标评估 |

复跑步骤：
1. 从 `output/recordings/` 任选一段真实录音，切 600s（16k mono）
2. 用 `run_gemini.py` / `run_wx.py` 各跑一遍，输出 json
3. `python scripts/asr_bench/evaluate.py <各json>` 出对比表

**注意**：`run_wx.py` 依赖 whisperx 环境，本次已删除。
若将来重新评估，需重建 venv 并补 nltk punkt_tab（见 §6 第 2 条）。

**未验证项（诚实声明）**：
- 说话人分离未测（需 HF token + 接受协议）
- 未做 A/A 重复测量（§1.4）。但 SenseVoice 与 Gemini 两个独立引擎的字数密度互相印证
  （差 0.4%），这个交叉验证比单引擎重复更有说服力
- CER 以 SenseVoice 为参考，属「相对一致性」而非绝对正确率（§1.6：
  相似度只能排除差异，不能排优劣）。本报告用它只做「是否差一档」的判断，未据此给绝对准确率
