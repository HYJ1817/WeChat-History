# Voice Workflow Implementation Plan

> 执行方式：使用 executing-plans 在当前会话依次实施。用户已授权开始，不重复请求设计批准；提交、推送、合并及发布另按用户指令处理。

**Goal:** 逐条容错、取消及失败续做，并让明确选择的已有语音转写参与全局搜索与 AI 引用。

**Architecture:** `voice_backend.py` 输出批次报告；worker 绑定重试范围并轮询 Native 管理目录的取消标记。新增账号隔离的关联索引，检索仅按原始消息指纹读取已有文本；版本绑定在来源查询上下文，保留纯投影与物理身份。

**Tech Stack:** Python unittest/sqlite3、现有 ctypes ASR、.NET/WinUI、xUnit、现有隔离 UI 脚本。

## 1. 批次结果与容错

文件：`voice_backend.py`、`tests/PythonWorker.Tests/test_voice_backend.py`。

- [x] 先新增坏音频夹在好音频之间的回归，断言后续仍识别且失败未写缓存。
- [x] 运行 `.venv/Scripts/python.exe -I -X utf8 -m unittest discover -s tests/PythonWorker.Tests -p test_voice_backend.py -v`，确认新增断言失败。
- [x] 新增批次报告与固定失败码，保留 `transcribe_messages()` 返回消息列表的兼容接口。
- [x] 用 `engine.transcribe_wav.side_effect = ["第一条", VoiceError("TRANSCRIBE_FAILED", "本地语音识别失败。"), "第三条"]` 验证计数、继续处理和释放。
- [x] 覆盖取消前/处理后边界、空识别、缓存写入失败及模型级故障。

## 2. 已有转写关联与版本

文件：新增 `wechat_memory/transcript_index.py`、`tests/PythonWorker.Tests/test_transcript_index.py`；修改现有缓存与 `wechat4_source.py`。

- [x] 先验证不同账号同一行指纹互不命中、同公开 ID 不同原始行不混淆、重建对象后仍能查询。
- [x] 索引保存原始行指纹至音频 SHA-256；文本仍用原缓存，不复制成另一套正文。
- [x] 增加按已验证指纹加载缓存和缓存写入版本标识；版本在写入开始/完成均变化。
- [x] 来源仅在显式媒体读取时登记关联，纯检索路径不调用媒体恢复。

## 3. worker 取消、报告和重试

文件：`worker.py`、`wechat4_source.py`、worker voice 回归、`WorkerClient.cs` 及其回归。

- [x] 新增取消标记只影响当前转写、完成后清理、不终止 worker 的失败测试。
- [x] 返回批次计数和有界失败详情，保留 `total/transcribed`。
- [x] 新增一次重试令牌，绑定源实例和原消息；拒绝替换模型/范围、过期令牌及跨源重试。
- [x] 转写 finally 清除搜索、关键词及 AI 范围；取消后的成功缓存可再次利用。

## 4. 搜索与 AI 联动

文件：`worker.py`、`wechat4_source.py`、`ai_scopes.py`、搜索/AI Python 回归；Native 搜索状态、模型及 XAML。

- [x] 测试默认纯搜索仍零媒体/转写缓存读取；显式选中才匹配转写。
- [x] 搜索上下文和 AI 引用保持同一原始行身份；索引/文本版本变化使旧范围失效。
- [x] AI 的 `includeTranscripts=false` 不读取索引，正文和上下文均不泄漏转写；true 包含已有转写并走现有授权预览。
- [x] 增加 Native 开关、状态摘要、取消和重试入口及相关 ViewModel/worker 端到端回归。

## 5. 最终验证与交付

- [x] 更新协议、README 和本轮结果记录，明确旧缓存关联迁移及取消边界。
- [x] 运行 `.venv/Scripts/python.exe -I -X utf8 -m unittest discover -s tests/PythonWorker.Tests -q`。
- [x] 运行 `dotnet test tests/NativeApp.Tests/NativeApp.Tests.csproj -c Release` 与 Native 构建。
- [x] 对独立新目录运行打包 worker smoke 和真实窗口检查，保留失败原始结果，不覆盖现有应用。
- [x] 核对源差异、测试结果、产物路径及真实录音评测缺口后交付，不自动提交发布。

以上勾选对应历史候选 02：Python 508 / Native 769、5 张真实 packaged worker 模型 UI 截图和 4 张合成批次 UI 截图，`acceptance.json` 绑定源码快照 `2140116fcf52362e5dd91a05ee5f41a87b32df6d6a6d71819e90f01bc6f6bef8`。其余四项在 `2026-12-29-workflow-completion.md` 继续实施，不能用该验收替代新功能验证。
