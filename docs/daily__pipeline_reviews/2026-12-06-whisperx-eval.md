# 2026-12-06 日复盘：WhisperX 引入可行性评估（结论：不引入）

## 元信息

- 日期：2026-12-06（凌晨 01:40–02:35）
- 工作性质：**第三方 ASR 方案评估**，无代码改动
- 结论：**不引入 WhisperX**，保持 SenseVoice-Small INT8
- 完整报告：`docs/ASR对比-WhisperX-vs-SenseVoice-2026-12-06.md`
- 复跑脚本：`scripts/asr_bench/`（run_wx.py / run_gemini.py / run_align.py / evaluate.py）

> 上一份复盘：`docs/daily__pipeline_reviews/2026-12-03.md`

---

## 一句话结论

WhisperX 的中文识别水平**与 SenseVoice 相当**（繁转简后 CER 0.084，而 SenseVoice 与 Gemini
两个独立引擎互差 0.067），但代价是 **13.6 倍体积 / 20 倍耗时 / 0 标点 / 210 繁体字**。
它唯一的两个卖点——词级时间戳和说话人分离——**前者 SenseVoice 原生就有且差 <0.1s，
后者本项目（单人主播）不需要**。

**不是 WhisperX 差，是它解决的问题本项目没有。**

---

## 实测数据（600s 真实直播录音，i7-6700 CPU）

| 方案 | 汉字 | 繁体 | 标点 | 句数 | RTF | 体积 |
|---|---|---|---|---|---|---|
| Gemini(云端) | 3407 | 0 | 340 | 188 | 0.041 | — |
| **SenseVoice(生产)** | **3393** | **0** | **328** | **131** | **0.087** | **239 MB** |
| WX-small | 3155 | 260 | 0 | 28 | 0.582 | 824 MB |
| WX-large-v3 | 3247 | 210 | 0 | 28 | 1.748 | 3.26 GB |

---

## 本轮踩到的两个度量陷阱（值得记）

### 陷阱 1：60s 分桶推断「漏段」是错的

初版统计按 60s 窗口算汉字数，看到 large-v3 在 300–360s 只有 214 字（SenseVoice 325），
**差点判定它漏了一整段**。

改用严格判据（逐字对齐后找 ≥25 字整段删除）复查：**small 和 large-v3 都是 0 处**。
那个窗口只是主播语速慢 + 夹英文（"Hurry to 这个词…"）。

→ 复现 MEMORY.md §1.7：**看到明显不合理的数字，先怀疑度量。**
→ 60s 分桶对跨窗口的长段落有系统性偏差，不能用于「是否漏内容」的判断。

### 陷阱 2：繁体字污染 CER，差点判反

原始 CER：large-v3 = 0.178，看起来「明显比 SenseVoice 差一档」。
但其中大部分是**繁体字形**（這個/們/來/時/會），不是识别错误。
用项目自带 `to_simplified` 转简后：**CER 0.178 → 0.084**。

→ 复现 §1.3「结构层绿灯 ≠ 内容层正确」的镜像：**字面差异 ≠ 识别错误**。
→ 任何跨模型 CER 比较，必须先做繁简归一。

---

## 关键发现：SenseVoice 的字级时间戳比想象中好

项目 `sensevoice.py::_split_sentences` 已经在用 SenseVoice 原生的 token 时间戳。
实测与 WhisperX 的 wav2vec2 强制对齐逐字对比，差异全部 < 0.1 秒：

| 字 | WhisperX | SenseVoice |
|---|---|---|
| 反 | 0.05 | 0.12 |
| 应 | 0.17 | 0.24 |
| 过 | 0.29 | 0.30 |
| 来 | 0.43 | 0.42 |
| 了 | 0.55 | 0.54 |
| 你 | 1.01 | 0.96 |
| 背 | 1.51 | 1.50 |
| 词 | 1.79 | 1.74 |

而且 SenseVoice 多保留标点 token（逗号 0.66s），WhisperX 因丢标点把 `了`/`你` 之间
0.46s 的停顿抹平了。

**补充**：项目里 SenseVoice 产物 `ts_source` 全是 `exact`（1273/1273），
Gemini 产物全是 `estimated`（358/358）。
→ playbook §5.2 记的「句级时间戳偏差中位 19.3s」是 **Gemini 路径**的问题，
   **本地 SenseVoice 路径已经是 exact**。这条老问题其实已经有解，只是没写清适用范围。

---

## WhisperX 部署侧的实测坑（供未来参考）

1. 装 whisperx 会拉 pyannote-audio 4.2 + pytorch-lightning + torchvision + optuna + nltk
   ≈3 GB，把 torch 从 2.5.1 顶到 2.8.0。
2. **`whisperx.align()` 首次调用直接失败**：`LookupError` + `[nltk_data] Security Violation`，
   必须手动下载 punkt_tab 解压到 NLTK_DATA。装完 ≠ 能用。
3. torchcodec / FFmpeg 版本不匹配，每次加载刷一屏警告。
4. 对齐开销：120s 音频对齐 53.7s，比转写本身（40.6s）还长。

---

## 未验证项

- 说话人分离（pyannote 3.1）未测，需 HF token + 接受用户协议
- 未做 A/A 重复测量。但 SenseVoice 与 Gemini 两个独立引擎的字数密度互相印证（差 0.4%），
  这个交叉验证强于单引擎重复
- CER 以 SenseVoice 为参考，是「相对一致性」不是绝对正确率（§1.6），
  本报告只据此判断「是否差一档」，未据此给绝对准确率

---

## 下次接手要注意

- 想换 ASR 引擎前，先问「它解决的哪个问题本项目真的存在」。
  WhisperX 的两个卖点在本项目都不成立。
- 若将来上 GPU，large-v3 的 RTF 会从 1.748 掉到 0.1 以下，那时才值得重新评估；
  但**仍需补标点模型和繁转简**，否则下游（按行纠错/按句摘要）会直接失效。
