# TinyASR 本地语音后端设计

日期：2026-12-29。基线：`daaad1f`，实施分支 `feat/tinyasr-local-asr`。

## 目标与采用条件

增加可选的 TinyASR 普通话和粤语转写，保留 faster-whisper small 为默认选项。
音频始终留在本机；只有用户点击并同意“准备模型”才允许下载模型。
实施、测试和本地候选构建已获用户授权；本轮不提交、推送、发版或改写根许可证。

一手来源：

- 模型：https://huggingface.co/TelegramMessenger/TinyASR
- 模型固定版本：`fd84d0d9d53869464859e521b7e783ddae89f056`
- 推理库：https://github.com/dkaraush/tinyasr
- 源码固定版本：`8bdecc4d2bdd3eb53f3c7961372f8b102ea86dd0`
- C API 版本：10；输入为 16 kHz、单声道、[-1,1] float32。
- 普通话压缩权重 37,248,428 bytes，粤语 39,728,127 bytes；共享 VAD 1,936,861 bytes。
- 每次识别选择一种语言；本轮不做语言自动识别或任意中英混说承诺。

## 方案比较与决定

1. **Python ctypes 调用原生 C ABI（采用）**：复用现有 worker、SILK 解码、转写进度和导出，不引入额外推理框架。
2. 独立常驻 Rust helper：隔离原生崩溃，但新增进程协议、生命周期与打包负担。
3. WebAssembly：复用官方 Web 构建，但增加宿主和音频跨边界成本，不作为 Windows 首选。

先构建固定版本 Windows x64 DLL 并检查实际 API；失败则重新评估方案，不用空适配器冒充接入。

## 数据流与模块

原始 SILK -> 本地 pysilk 解码 -> 16 kHz PCM16 -> float32 分块 -> TinyASR file API -> UTF-8 文本 -> 本地缓存。
Whisper 路径维持现有 CPU/int8、中文、beam=5、VAD 配置。

- `wechat_memory/tinyasr.py`：固定来源的下载、压缩/解压后校验、组件状态、ctypes 资源生命周期、分块识别。
- `wechat_memory/voice_backend.py`：三个显式模型配置、状态/准备/批量转写调度、统一错误。
- vendored `VoiceTranscriptCache`：按音频和模型版本保存独立缓存，并保留最近转写用于浏览、搜索及导出；兼容旧 small 缓存。
- `wechat4_source.py`：转写调用新调度器；读取最近已有转写；转写后的快照失效规则保持有效。
- worker 三个语音命令添加可选 `model`，缺省保持 Whisper，未知值拒绝；状态命令无网络，转写不隐式下载。
- Native：语音页模型选择、对应说明与下载同意文案；请求携带选择值；切换模型只影响之后转写。
- `scripts/tinyasr/`：可重现的固定源码构建、来源与哈希清单、本地功能探针。

空识别仅显示占位，不缓存成成功文本；不跨模型复用 `message.transcript`。
模型下载失败不覆盖已验证文件；损坏模型不标为 installed；缺组件和缺权重分别报告。
DLL 仅从应用自有固定目录或显式开发配置读取，不搜索 PATH/当前工作目录。

## 许可与分发边界

代码和权重均为 GPL-3.0-or-later；app-store exception 不免除源码和许可义务。
根 MIT 声明继续适用于本项目原有源码；不能据此把包含 TinyASR 的组合产物称为仅 MIT。
本轮首先形成可运行的本地评估组件与应用集成。默认发布流程不自动附带该组件。
任何显式包含组件的构建必须携带 GPL、例外文本、上游固定源码与来源记录，并标记分发条件仍需核对。
微软运行时等已有分发条件不会因开源而消失；本轮不声称完成组合产品法律审查或正式发布批准。

## 验证与验收

- 真实 Windows x64 编译、ctypes API 加载、中文路径、释放后重新加载。
- 固定版本真实中文权重 + Windows Huihui 合成语音；SILK 编解码后通过应用后端识别。
- 静音不产生已缓存的成功转写；失败/无同意不联网；损坏/截断下载不污染旧权重。
- A -> B -> A 缓存复用、旧 small 缓存兼容、同音频不同模型互不覆盖。
- Worker 的 model 参数、错误码、stdout JSON、已有关键词快照失效回归。
- Native 模型选择对应请求和下载文案、构建通过；实际 UI 可用性单独记录。
- 全部合成样本；不读取真实聊天、数据库或音频。合成语音只证明功能，不代表真实微信准确率。

## 验证记录

实际 Windows 构建与 C API=10 已通过；真实定版权重下载与解压校验通过；三段 Huihui 普通话及 SILK 往返、静音和缓存探针通过。
Python 源码回归 491 项、Native 762 项通过；真实微信、真实粤语准确率和组合产品正式分发未验收。
复现命令、数字和限制见 `docs/research/tinyasr-integration.md`；最终候选的打包与窗口证据单独保存于 `artifacts/tinyasr-candidate-20261229-02/acceptance.json`，不通过回写已构建源码冒充同一快照。
