# WeChat-History · 微信记忆

Windows 原生的本地微信聊天记录整理与导出工具。

## 下载

**[下载最新正式版](https://github.com/HYJ1817/WeChat-History/releases/latest)**

选择 `.exe` 当前用户安装包（无需管理员权限），或 `.zip` 便携包（解压即用）。两者均未签名，可能触发 Windows SmartScreen 或杀毒软件提示。

## 核心功能

- **微信 4.x**：只读连接本机账户，浏览与搜索会话、消息，按日期筛选。
- **离线 JSON**：导入本应用 JSON v1 / v2 或兼容的演示 JSON，只读浏览；v2 保留重复公开消息 ID 的独立归档记录。不恢复外部图片，保留已有语音转写。
- **本地导出**：Markdown / JSON / PDF，PDF 页面可另存为 PNG；连接微信后可选图片恢复和本地语音转写。
- **场景与任务**：保存常用设置、查看任务历史，投递到普通文件夹或 Obsidian；可手动清理已完成的旧任务，不会自动清理。
- **消息搜索与阅读（A/B/C）**：跨会话搜索并查看命中上下文、有界游标/关键词分页，以及支持的复杂消息规范正文；v0.3.0 发布源码已包含这些能力，当前候选继续沿用，不是 v0.4.0 首次新增。范围与兼容边界见 [本地协议](docs/protocol.md#message-query-roadmap)。

**v0.4.0 新功能**：新增 AI 总结、信息提取和独立问答，支持明确选择 OpenAI 兼容 Chat Completions / Responses 或 Anthropic 原生 Messages，不自动回退。模型 HTTP 由 Native 发起，Python worker 只处理本地范围与引用。candidate11 验收已完成（最终源码回归、同一候选六套正式打包 UI、便携与安装器入口矩阵各自单一窗口通过）；真实服务/真实微信/干净机器/签名仍未验证。用法见 [AI 助手说明](docs/ai-assistant.md)，验收边界与披露见[验证记录](docs/final-report.md#v040-validation)。

**v0.4.1 工程改进**（无新功能）：导出/归档原子性修复、引用上下文查询 232-234×、深翻页 156×、关键词首轮扫描 2.5-2.9×、正文预览快照约减半、AI 流式输出缓冲（合成 CPU helper 60.9×）、长正文按需分块读取。真实微信/真实 AI 服务/干净机器/签名仍未验证。

## 快速开始

开发分支增加了可选的 **TinyASR 普通话 / 粤语本地转写**，Whisper small 仍为默认。
普通话首次准备约下载 39 MB，粤语约 42 MB（均含可共用的语音检测模型）；音频不上传。
TinyASR 组件需显式构建，默认发布流程不附带。它的代码和权重采用 GPL-3.0-or-later，
包含该组件的本地评估包有单独的源码、许可证和分发边界，不能视为仅 MIT 的正式版本。
实测、复现命令与限制见 [TinyASR 接入核查](docs/research/tinyasr-integration.md)。

**环境**：Windows 10 build 19041+ 或 Windows 11，**x64**。发布版自带运行时，无需另装 .NET 或 Python；读取本机聊天需已安装并登录过微信 4.x，兼容性可能随微信版本变化。

1. 安装后打开“微信记忆”；便携版解压后运行 `微信记忆App\WeChat-History.exe`，请保留整个应用文件夹。
2. 选择账户，点击“连接微信”并确认。**连接会关闭并重启微信一次，请先保存未发送内容**，按提示完成手机确认。也可选择“导入离线 JSON…”，无需启动微信。
3. 选择会话，设置关键词或日期并应用筛选，在“导出”页选择格式，或在“任务”页生成任务。

## 隐私与清理提醒

- 微信原始数据库只读，但读取时会生成本地明文临时副本；聊天记录与导出文件请妥善保管。
- 应用无遥测；核心浏览、搜索与导出不因新增 AI 自动上传聊天。首次准备语音模型仍需明确同意联网下载。AI 网络请求由 Native 端独立执行：主动获取模型列表会向当前编辑的端点发送带鉴权/自定义头的目录 GET，不发送聊天；主动测试连接会发送固定合成文本；分析聊天须先在本机准备完整授权范围并预览，再由用户明确确认。Python worker 的 AI 范围/引用命令只做本地读取和定位，不联网、不持有 API Key 或自定义请求头。
- 使用 AI 会把已确认的消息文本及必要的发送者、时间、类型等字段交给所选服务，正文自身可能含隐私；不承诺自动脱敏或服务方不留存。OpenAI 兼容 Chat Completions 与 Responses 请求均设置 `store:false`，且不带旧 response ID 或历史；这是客户端请求选项，不保证第三方服务遵从或零保留。取消不能撤回已发送的数据，也不保证服务端立即停止处理或计费。密钥与自定义请求头默认仅在内存，可分别选择用 Windows DPAPI `CurrentUser` 加密保存；秘密不传给 worker，也不写入普通配置、日志或导出。实现与验证状态见 [AI 隐私与设置](docs/ai-assistant.md#privacy)。**本地运行不等于外部接收应用安全**，请自行确认端点、服务条款、导出位置、访问权限与同步设置。

> **任务清理是永久删除，不进回收站**。须先预览再确认，仅在本地固定 NTFS 卷且能建立保护时执行；错误可能导致部分删除，不保证回滚。NTFS 备用数据流（ADS）不受预览、指纹或防写保护，但会随文件删除，有此类资料请先备份。清理不涉及用户 JSON 原件或外部投递副本。详见[清理边界](docs/protocol.md#手动清理与保护边界)。

## 开发与文档

- [开发、打包与验证记录](docs/final-report.md) · [构建与发布脚本](scripts/)
- [工程改造与性能测量](docs/engineering-progress.md)：导出与投递完整性修复、引用上下文查询基准及下一阶段边界。
- [数据格式与 worker 协议](docs/protocol.md) · [AI 助手用法与验证边界](docs/ai-assistant.md)

## 许可与致谢

本项目采用 [MIT 许可证](LICENSE)。感谢 wechat-ai-memory 上游项目，复用模块保留其 [MIT 版权与许可](LICENSES/wechat-ai-memory-LICENSE.txt)；其他组件见[第三方声明](THIRD_PARTY_NOTICES.md)。

**v0.4.0 许可交付**：以下两份 Microsoft 许可全文随应用目录分发，路径均相对于包含 `WeChat-History.exe` 的应用目录，而非保证 ZIP 顶层目录名：

- Windows SDK：`LICENSES/microsoft-windows-sdk/sdk_license.rtf`
- Windows App SDK：`LICENSES/native-runtime/microsoft.windowsappsdk.winui/2.7.0/license.txt`

安装器在安装前两页依次展示两份许可全文，须逐页同意后继续；静默安装（`/S`）被拒绝。便携版入口脚本在启动前用系统默认查看器打开两份全文并要求明确 Y/N 同意；该脚本只是入口 wrapper，直接运行应用 EXE 可绕过，不是应用内强制机制。入口验收矩阵（同意/拒绝/缺失/畸形布局/非法参数/启动失败）已在验收机上单一窗口通过，边界与披露（含 shell 文件关联环境的查看器限制）见[分发边界](docs/final-report.md#v040-validation)。**注意：安装目标路径总长度受 NSIS 经典路径限制——目标目录过深（完整路径超过约 259 字符）时安装会弹出“无法打开要写入的文件”对话框而无法完成，请选择较浅的安装位置。**
