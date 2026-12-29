# TinyASR 接入核查与本地实现

日期：2026-12-29。项目基线 `daaad1f`；本地实施分支 `feat/tinyasr-local-asr`。

## 结论

**技术上可用，已经实现可选后端，并在本机 Windows x64 上加载真实权重、完成普通话识别及 SILK 往返转写。**
Whisper small 保持默认；新增 TinyASR 普通话（简体）、粤语。真实微信口音、方言、噪声和混说准确率尚未验证，不能据合成样本直接替换默认模型。
GPL 组合分发及现有微软组件许可的兼容性没有在本轮获得总体批准，因此提供本地评估构建，正式发布入口拒绝它。

## 定版来源与已确认的能力

| 项目 | 定版证据 |
|---|---|
| 推理库 | [dkaraush/tinyasr](https://github.com/dkaraush/tinyasr/tree/8bdecc4d2bdd3eb53f3c7961372f8b102ea86dd0)，commit `8bdecc4d2bdd3eb53f3c7961372f8b102ea86dd0` |
| 权重 | [TelegramMessenger/TinyASR](https://huggingface.co/TelegramMessenger/TinyASR/tree/fd84d0d9d53869464859e521b7e783ddae89f056)，revision `fd84d0d9d53869464859e521b7e783ddae89f056` |
| 原生接口 | 实际构建并调用 C API 10；Rust edition 2024；无 Cargo 第三方依赖 |
| 中文语言 | 普通话包实际枚举 `zh-Hans`、`zh-Hant`；本轮 UI 仅提供简体；独立粤语包 `yue` |
| 输入 | 16 kHz、单声道、float32 [-1,1]；应用保留 SILK 解码，转为 PCM16 后按秒分块转换 |
| 中文权重 | 压缩 37,248,428 bytes；解压 49,852,403 bytes |
| 粤语权重 | 压缩 39,728,127 bytes；解压 44,359,429 bytes |
| 共用 VAD | 压缩 1,936,861 bytes；解压 2,204,103 bytes；不是额外引入 ONNX Runtime |
| 本机 DLL | 1,179,648 bytes；Windows x64 MSVC 目标；实际运行清单记录 DLL SHA-256 和工具版本 |

模型按语言选择，75 种语言并非全部装进一个 35 MB 包。每次识别指定一种语言，未知语言或语言列表不传给原生引擎。
这些文件大小不是进程总内存；本版保留 Whisper 依赖，模型下载量减少也不等于整个应用安装体积同比例缩小。
此库不使用 Whisper/CTranslate2 的格式，不能只更换 `WhisperModel` 的模型名称。

## 集成决定

采用现有 Python worker 内的 ctypes/C API 适配，避免再增加常驻 helper 协议或 WebAssembly 宿主。
原生库放在固定的 worker 组件目录，开发环境使用项目 `.tools/tinyasr/runtime`，不搜索 PATH 或工作目录；可显式用 `WECHAT_MEMORY_TINYASR_RUNTIME` 指定开发组件目录。

`voice_status`、`prepare_voice_model`、`transcribe_messages` 接受模型 ID；旧调用不传时仍用 Whisper。
Native 通过 `voice_model_selection` 能力检查，防止新界面搭配旧 worker 时将 TinyASR 选择静默变成 Whisper。
状态检查不联网；首次准备需明确同意。下载和解压的大小、SHA-256 均固定验证，临时文件通过验证才替换目标。
识别始终离线，包括 Whisper 的 `local_files_only=True`。不同模型、版本和语言的转写缓存独立保留，最近成功转写用于浏览和导出。

## 合成功能与时延探针

使用本机现有 Microsoft Huihui Desktop，从三段本次编写的普通话文本生成音频；没有读取真实微信或用户音频。
每个模型各连续识别三次，表中为热加载模型后的三次中位数；不是代表性性能基准。

| 合成样本 | 时长 | TinyASR | Whisper small CPU/int8 | SILK→TinyASR（含重新加载） |
|---|---:|---:|---:|---:|
| 开会与项目报告 | 9.910 s | 0.203 s | 2.457 s | 0.453 s |
| 本地保存与隐私 | 7.785 s | 0.158 s | 2.116 s | 0.420 s |
| 模型体积和效果 | 6.635 s | 0.151 s | 2.409 s | 0.430 s |

本次 TinyASR 首次模型加载约 0.215 s；Whisper（含首次 Python 导入）约 3.156 s；两者加载计时口径不同，不能当作纯权重加载对比。
TinyASR 三段正文可理解且基本符合原文，出现数字规范化（“三点”→“3点”）和标点差异；第三段省去顿号。
Whisper 样本中也出现同音字和简繁差异。未从三个合成样本推导真实语音字错率。
SILK 编解码后三段仍正确走通；重复命中缓存约 0.009–0.015 s。普通话、粤语模型对 1 秒静音均返回空文本，空结果不写成成功转写。
完整原文、结果、音频哈希、每次时间保存在本机 `artifacts/tinyasr-synthetic-evaluation/results.json`。

## 构建和复现

需要现有 .NET/Python 开发环境，以及稳定 Rust MSVC x64 工具链和 Visual C++ Build Tools。
本轮 Rust 工具链仅安装在项目 `.tools/tinyasr/`，未修改全局 PATH。

```powershell
.\scripts\tinyasr\Build-TinyAsr.ps1
# 默认输出 .tools/tinyasr/runtime；输出已存在时改用新的 -OutputDirectory。

.\.venv\Scripts\python.exe -I -X utf8 scripts/tinyasr/component.py validate --directory .tools/tinyasr/runtime

.\scripts\tinyasr\Evaluate-TinyAsr.ps1 `
  -ModelRoot 'C:\path\to\prepared-models' `
  -OutputDirectory 'C:\path\to\new-synthetic-output' `
  -WhisperModelRoot 'C:\path\to\existing-whisper-models'
```

评估脚本只使用本次生成的三段合成音频和调用者明确提供的模型目录，离线加载；粤语只检查加载与静音，未验证粤语准确率。
上游默认产物是 staticlib；构建脚本额外指定 cdylib，且从 Cargo 的实际输出目录寻找唯一的新 DLL。
直接对 partial clone 执行 `git archive` 会触发无关权重大量预取；最终脚本只归档已检出的固定源码文件，并逐项记录哈希。

本地评估应用构建：

```powershell
.\scripts\Publish.ps1 `
  -OutputRoot 'C:\path\to\new-tinyasr-candidate' `
  -AllowDirtySource -SkipDependencyInstall `
  -FfmpegPath 'C:\path\to\the-approved-ffmpeg.exe' `
  -TinyAsrEvaluationDirectory 'C:\path\to\tinyasr-runtime'
```

必须使用新的独立输出目录，不替换现有桌面应用。构建包括打包 worker 的 stdio smoke、全部组件及源文件哈希清单；`BUILD-INFO.json` 是构建完成标记，不代表法律批准或真实微信验收。
产物包含 TinyASR 源码/GPL/例外全文、本应用源码快照与 `TINYASR-EVALUATION.json`。权重仍需在应用中明确同意后准备，不嵌入安装包。
本轮预定交付目录为 `artifacts/tinyasr-candidate-20261229-02/微信记忆App`；最终打包与 UI 结果以相邻 `acceptance.json` 为准，不用本节文字替代实际验收。

## 许可证和仍需验证的边界

源码回归：Python 491 项、Native 762 项通过；固定来源模型下载、压缩/解压校验、两种语言模型加载和三段 SILK 往返均已在本机执行。
UI 验收采用 `scripts/tinyasr/Test-TinyAsrUi.ps1` 与项目现有隔离工具，只对合成演示和取消下载操作保存稳定渲染截图；最终结果单独记入候选旁的验收报告。
01 候选的打包 smoke、两语言原生加载/准备、源码快照核验和真实窗口检查已通过。窗口检查最初三次因验收脚本对 WinUI 弹层重复引用/动画中暂缺控件的处理失败，日志和失败报告保留；修正脚本后第四次通过，应用与其 worker 自然退出、无残留进程。最终 02 候选将收录修正后的脚本与完整文档并单独验收。
发布工具 77 项检查完成，失败/错误为 0；4 个文件符号链接子用例因本进程缺少权限跳过，真实目录 junction 的已有用例仍执行。不把跳过项计作通过。

TinyASR 的库与 ASR 权重采用 GPL-3.0-or-later，附 [应用商店例外](https://github.com/dkaraush/tinyasr/blob/8bdecc4d2bdd3eb53f3c7961372f8b102ea86dd0/LICENSE-EXCEPTION.md)。
该例外没有免除对应源码等义务。MIT 原始代码可以保留其声明，但包含 GPL 库的组合应用不能只宣称 MIT。
随附源码/许可不自动解决 WinUI、Windows SDK 等已有分发条件；本轮不做根许可证变更、不发布、不上传数据。

未验证：真实微信语音、粤语准确率、口音噪声和中英混说、干净 Windows 机器、无 AVX 的旧 CPU、签名与正式组合分发。
官方移动端/Apple Silicon 倍速不作为 Windows 性能承诺。
保留现有串行 worker 与超时/取消行为；模型下载仅提供阶段进度，没有新增字节级进度或进程内安全中断承诺。
