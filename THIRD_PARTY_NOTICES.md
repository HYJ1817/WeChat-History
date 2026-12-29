# 第三方组件与许可证声明

> 原有组件核验日期：2026-11-27；AI 增量包元数据核验：2026-11-29（第 12 节）
> 版本来源：`src/NativeApp/WeChat-History.csproj`、`obj/project.assets.json`、
> `.tools/packages/*.nuspec`、`.venv/.../dist-info/METADATA` 与包内许可证文件。
> 本文件是工程记录，不构成法律意见；分发前请由权利人复核。

本仓库采用根目录 `LICENSE` 中的 MIT 许可证；本文件列出第三方组件，各组件仍适用
其自身许可证，不能以项目级 MIT 许可证替代。

开发分支的可选 TinyASR 组件与权重采用 **GPL-3.0-or-later**，附上游应用商店额外许可；
它不是 MIT 组件，普通构建不自动包含。`-TinyAsrEvaluationDirectory` 仅生成本地评估构建，
附上游定版源码、GPL/例外全文和本应用源码快照，并写入 `TINYASR-EVALUATION.json`。
根 MIT 仍适用于本项目原有源码，但不把包含 TinyASR 的组合构建改为仅 MIT 分发。
应用商店例外不免除对应源码义务；现有微软等组件的分发要求仍独立适用。
本轮不认定这些组合分发条件已全部满足，正式打包入口拒绝该评估构建。
来源与固定版本见 [TinyASR 接入核查](docs/research/tinyasr-integration.md)。

## 1. 汇总

| 组件 | 版本/来源 | 许可证 | 用途/分发状态 |
|---|---|---|---|
| Microsoft Windows App SDK / WinUI | `Microsoft.WindowsAppSDK.WinUI` **2.7.0**，并解析出 Base/Foundation/InteractiveExperiences **2.7.0** | Microsoft Windows App SDK 软件许可条款（包内 `license.txt`，非 MIT/OSI） | 原生 UI 运行时；随自包含发布输出分发 |
| CommunityToolkit.Mvvm | **8.4.2** | MIT | MVVM 源生成/命令；随应用分发 |
| CPython | **3.11.15**（当前 `.venv`；脚本支持 3.11–3.13 x64） | Python Software Foundation License Version 2 | worker 解释器；源码运行时不随仓库分发；PyInstaller 打包时会进入 worker |
| PyInstaller | **6.22.3**（`requirements-build.txt` 固定） | GPLv2-or-later，带 bootloader 特殊例外 | 仅构建期；用于生成 `WechatMemory.Worker.exe` |
| wechat-ai-memory vendored 代码 | commit `14d94db8b1affa12a2d7d88f0f830c1e0b8d752a`，tag `v0.3.8-alpha.2` | MIT | 微信 4.x 发现/解密/密钥/媒体/语音、PDF/渲染、场景/任务/投递、模型与文本导出；随 worker 分发 |
| Python 运行依赖 | frida 17.28.0、pycryptodome 3.24.1、zstandard 0.25.0、pywinauto 0.6.9、Pillow 11.3.0、reportlab 4.5.1、faster-whisper 1.2.1、silk-python 0.2.9（及传递依赖） | 见第 11 节 | 真实微信读取、图片/PDF、任务、语音；随 worker 分发 |
| FFmpeg 最小独立解码器 | **9.0.3 x64，静态链接 zlib 1.4** | FFmpeg 二进制 `-L` 报告 **LGPL-2.1-or-later**；未进行正式法律审查，也未评估专利许可 | 预期作为普通文件 `worker/ffmpeg/ffmpeg.exe` 分发，不在 PyInstaller `_internal`；2,855,936 bytes / SHA-256 `bebffbc9d60f02bc6c71dadf3e34edd13f1e802e23a0d7839c3f282599664f2d`。对应净化源码包已生成但尚未发布，见 `LICENSES/ffmpeg/SOURCES.json`。 |
| Microsoft .NET 运行时 | `Microsoft.NETCore.App.Runtime.win-x64` / `Microsoft.WindowsDesktop.App.Runtime.win-x64` **10.0.15** | MIT（NuGet 包元数据） | dotnet publish 自包含输出 |
| Microsoft WebView2 | `Microsoft.Web.WebView2` **1.0.3719.77** | Microsoft 提供的 BSD-3-Clause 风格许可（包内 `LICENSE.txt`） | Windows App SDK 依赖；随自包含发布输出分发 |
| Microsoft.Windows.SDK.BuildTools | **10.0.26100.4654**（另有 MSIX 1.7.251221100） | Microsoft Windows SDK 许可（包元数据 `aka.ms/WinSDKLicenseURL`） | 仅构建期 |
| 测试依赖 | xunit **2.9.3**、xunit.runner.visualstudio **4.0.1**、Microsoft.NET.Test.Sdk **18.12.0** | xUnit 两项 Apache-2.0；Test.Sdk MIT | 仅测试，不随应用发布 |
| OpenAI .NET SDK | **2.15.0**（固定引用/实际解析） | MIT（包元数据及固定 commit 原文） | AI Native Chat Completions / Responses；HTTP 请求由 Native 发起，v0.4.0 起随应用分发 |
| Anthropic .NET SDK | **13.14.0**（固定引用/实际解析） | Apache License 2.0；另保留包内历史 MIT 文本 | AI Native Messages；v0.4.0 起随应用分发 |
| System.Security.Cryptography.ProtectedData | **10.0.0**（固定引用/实际解析） | MIT（包元数据及固定 commit 原文） | AI 显式保存密钥的 Windows DPAPI；Windows 合成往返/篡改拒绝已测，非真实凭据或跨机器验收 |

## 2. Microsoft Windows App SDK / WinUI 2.7.0

- NuGet 包：`Microsoft.WindowsAppSDK.WinUI/2.7.0`；同时解析
  `Microsoft.WindowsAppSDK.Base/2.7.0`、`Microsoft.WindowsAppSDK.Foundation/2.7.0`、
  `Microsoft.WindowsAppSDK.InteractiveExperiences/2.7.0`。
- 项目引用：`src/NativeApp/WeChat-History.csproj`。
- 许可证：包内 `license.txt` 为 **“MICROSOFT SOFTWARE LICENSE TERMS —
  MICROSOFT WINDOWS APP SDK”**，属于 Microsoft 的软件许可条款，不是 MIT 或
  OSI 开源许可证。条款允许按约定再分发随 NuGet 包 binplace 到应用中的可分发代码；
  分发时需遵守其通知、 indemnity 等要求。
- 第三方通知：包内 `NOTICE.txt` 列出随包组件的通知；其中可见
  `Newtonsoft.Json 13.0.1 - MIT`（Copyright James Newton-King）等条目。完整列表
  以包内 `NOTICE.txt` 为准。
- 本地文件：
  - `.tools/packages/microsoft.windowsappsdk.winui/2.7.0/license.txt`
  - `.tools/packages/microsoft.windowsappsdk.winui/2.7.0/NOTICE.txt`
  - Base/Foundation/InteractiveExperiences 各自包目录下的 `license.txt` / 元数据。
- 项目地址：<https://github.com/microsoft/windowsappsdk>。

## 3. CommunityToolkit.Mvvm 8.4.2

- NuGet 包：`CommunityToolkit.Mvvm/8.4.2`。
- 许可证：**MIT**。包内 `License.md` 的版权行为
  “Copyright © .NET Foundation and Contributors”。
- 包内另有 `ThirdPartyNotices.txt`，列出 DeferredEvents、UWP 通知测试、
  MVVM Light 等第三方来源的通知；完整文本以该文件为准。
- 本地文件：`.tools/packages/communitytoolkit.mvvm/8.4.2/License.md`、
  `.tools/packages/communitytoolkit.mvvm/8.4.2/ThirdPartyNotices.txt`。
- 项目地址：<https://github.com/CommunityToolkit/dotnet>。

## 4. CPython 3.11.15

- 当前项目 `.venv` 的解释器为 **CPython 3.11.15 x64**（本机状态；脚本要求
  64 位、3.11 ≤ 版本 ≤ 3.13，自动发现优先 3.11/3.13）。
- 许可证：**Python Software Foundation License Version 2**（解释器安装目录内
  的 `LICENSE.txt`；当前环境对应 CPython 3.11.15 的许可证文本）。
- 分发状态：源码运行时不把 Python 复制进仓库；PyInstaller 构建的
  `WechatMemory.Worker.exe` 会携带 Python 运行时。若要分发该 worker，应把
  Python 的 `LICENSE.txt` 及其历史/第三方通知一并放入发布材料。
- 项目地址：<https://www.python.org/>。

## 5. PyInstaller 6.22.3

- 版本来源：`src/PythonWorker/requirements-build.txt` 固定
  `pyinstaller==6.22.3`；当前 `.venv` 的 `dist-info` 也是 **6.22.3**。
- 许可证：**GNU General Public License v2-or-later，带 bootloader 特殊例外**。
  包元数据原文：
  “GPLv2-or-later with a special exception which allows to use PyInstaller to
  build and distribute non-free programs (including commercial ones)”。
- 例外允许把编译后的 bootloader/相关文件链接或嵌入其他程序并分发，且不因这些
  文件触发 GPL 限制；但 PyInstaller 本身仍是 GPL，修改 PyInstaller 源码或分发
  其非 bootloader 部分仍需遵守 GPL。
- 本地文件：
  `.venv/Lib/site-packages/pyinstaller-6.22.3.dist-info/licenses/COPYING.txt`。
- 使用方式：仅构建期使用；`scripts/Publish.ps1` 以 `--onedir` 生成
  `worker/WechatMemory.Worker.exe` 与 `worker/_internal/`。构建依赖（如 altgraph 0.17.5 MIT、
  pefile 2024.8.26 MIT、pywin32-ctypes 0.2.3 BSD-3-Clause、packaging 26.4
  Apache-2.0 OR BSD-2-Clause、pyinstaller-hooks-contrib 2026.10）也有各自许可证；
  它们只在构建环境使用，正式分发前应按需审查。
- 项目地址：<https://pyinstaller.org/>。

## 6. wechat-ai-memory vendored 代码

- 来源：`https://github.com/HYJ1817/wechat-ai-memory`，commit
  `14d94db8b1affa12a2d7d88f0f830c1e0b8d752a`，tag `v0.3.8-alpha.2`。
- 许可证：**MIT**；版权行为
  “Copyright (c) 2026 WeChat AI Memory contributors”。
- vendored 目录/文件（均保留来源 commit、MIT 归属与许可证路径）：
  - `models.py`、`text_exporters.py`
  - `sources/base.py`、`wechat4_discovery.py`、`wechat4_crypto.py`、
    `wechat4_key_capture.py`、`wechat4_media.py`、`wechat4_voice.py`
  - `pdf_exporter.py`、`rendering/*`
  - `voice.py`
  - `jobs/*`、`scenes/*`、`delivery/*`
- 使用方式：worker 使用其微信 4.x 读取、图片/语音缓存、PDF 渲染、任务/场景/投递
  与数据模型；`worker.py` 与本项目新增的 `wechat_memory/*` 适配层不属于上游。
- 完整 MIT 文本：`LICENSES/wechat-ai-memory-LICENSE.txt`（上游 `LICENSE` 的
  逐字副本，保留版权行）。
- 上游 `THIRD_PARTY_NOTICES.md` 提到的 `tzwkb/wechat-decrypt`（MIT）与
  `fanyuantaier/wechatauto-replica`（Apache-2.0）与其微信 4.x/图片兼容代码相关；
  本仓库 vendored 的是上游仓库自身的文件，未单独复制这两个仓库。若上游文件内
  继承了额外条款，分发前应结合上游通知复核。

## 7. Microsoft .NET 运行时 10.0.15

- `Microsoft.NETCore.App.Runtime.win-x64/10.0.15` 与
  `Microsoft.WindowsDesktop.App.Runtime.win-x64/10.0.15` 的 NuGet 元数据
  均标注 **MIT**。
- `scripts/Publish.ps1` 使用 `--self-contained true`，因此发布目录包含 .NET
  运行时文件。
- 构建工具链本身为 **.NET SDK 10.0.404**（`global.json`）；SDK 包内
  `.tools/dotnet/LICENSE.txt` 是“MICROSOFT .NET LIBRARY”软件许可条款，属于
  构建期工具许可，不等同于运行时包的 MIT 标注。分发时以实际随应用复制的运行时
  文件及其包许可证为准。
- 项目地址：<https://dotnet.microsoft.com/>。

## 8. Microsoft WebView2 1.0.3719.77

- NuGet 包：`Microsoft.Web.WebView2/1.0.3719.77`（Windows App SDK 的传递依赖）。
- 许可证：包内 `LICENSE.txt` 为 Microsoft 提供的 BSD-3-Clause 风格许可
  （保留版权声明、二进制再分发需在文档/材料中重现声明、不得用 Microsoft 名称
  背书）。包内另有 `NOTICE.txt`。
- 本地文件：`.tools/packages/microsoft.web.webview2/1.0.3719.77/LICENSE.txt`
  与 `NOTICE.txt`。
- 发布目录包含 WebView2 相关 DLL；正式分发时应同时提供上述许可证/通知。

## 9. 构建工具与测试依赖

- `Microsoft.Windows.SDK.BuildTools/10.0.26100.4654` 与
  `Microsoft.Windows.SDK.BuildTools.MSIX/1.7.251221100`：仅构建期；许可证由
  NuGet 元数据指向 `https://aka.ms/WinSDKLicenseURL`。
- 测试依赖（不随应用分发）：
  - `xunit/2.9.3`：Apache-2.0；
  - `xunit.runner.visualstudio/4.0.1`：Apache-2.0；
  - `Microsoft.NET.Test.Sdk/18.12.0`：MIT。
  版本来自 `.tools/packages/*/*.nuspec`。

## 10. 分发注意事项

- `scripts/Publish.ps1` 复制本文件、项目 `LICENSE`、`README.md`、`LICENSES/` 与 `docs/`，并收集
  CPython、PyInstaller、已安装 Python 包的 `dist-info/licenses` 及根级许可证/通知文本到
  `LICENSES/python-runtime/`；缓存中原生运行时、Windows App SDK、WebView2 与 MVVM 包的
  许可证/通知文本收集到 `LICENSES/native-runtime/`。当前接受的 FFmpeg 构建许可、来源包身份与可用状态
  记录在 `LICENSES/ffmpeg/SOURCES.json`；包尚未发布，不能把计划中的来源 URL 当作已提供链接。
  收集和记录文件不代表完成法律合规审查或专利评估。
- 当前 `微信记忆App` 快照已补齐本文件、`README.md`、
  `LICENSES/` 与 `docs/`；以后重新运行 `Publish.ps1` 时会自动复制当时存在的文件。
- 本仓库根目录的项目级 `LICENSE` 为 MIT；它不替代第三方二进制的许可证、通知与
  源码提供义务，尤其不意味着 FFmpeg 的再分发已完成法律复核。
- 若未来复用 DeskBox 代码，请先阅读 `reference/DeskBox/LICENSING.md`：其为
  GPL-3.0-only + 商业双许可，与 MIT 不兼容；当前仓库未复用其代码，故未附带其
  许可证。

## 11. Python 运行依赖与 FFmpeg

版本来自 `.venv` 的 `dist-info`（2026-11-27）：

| 包 | 版本 | 许可证 |
|---|---|---|
| frida | 17.28.0 | wxWindows Library Licence 3.1（LGPL 风格，带例外） |
| pycryptodome | 3.24.1 | BSD / Public Domain 组合 |
| zstandard | 0.25.0 | BSD-3-Clause |
| pywinauto | 0.6.9 | BSD-3-Clause |
| Pillow | 11.3.0 | MIT-CMU（HPND 风格） |
| reportlab | 4.5.1 | BSD-3-Clause 风格 |
| faster-whisper | 1.2.1 | MIT |
| silk-python / pysilk | 0.2.9 | BSD |
| ctranslate2 | 4.9.1 | MIT |
| av | 18.1.1 | BSD-3-Clause |
| onnxruntime | 1.32.0 | MIT |
| numpy | 2.4.6 | BSD-3-Clause 及组合许可 |
| tokenizers / huggingface_hub | 0.23.3 / 2.5.0 | 见各自 `dist-info` 元数据 |
| comtypes | 1.5.0 | MIT |
| pywin32 | 312 | PSF |
| cffi | 2.1.1 | MIT-0 |

- 完整的包许可证文本由 `Publish.ps1` 收集到发布目录
  `LICENSES/python-runtime/<dist-info>/`。
- **FFmpeg 最小 WXGF 解码器**：独立构建 FFmpeg 9.0.3 x64，静态链接 zlib 1.4；接受的
  2,855,936-byte 二进制 SHA-256 为
  `bebffbc9d60f02bc6c71dadf3e34edd13f1e802e23a0d7839c3f282599664f2d`。其运行时 `-L`
  输出声明 LGPL-2.1-or-later，原文保留于 `LICENSES/ffmpeg/BINARY-LICENSE.txt`；准确构建选项
  与配置记录见 `LICENSES/ffmpeg/BUILD-CONFIG.json`，精确配置 recipe 见
  `scripts/ffmpeg/configure-ffmpeg.sh`。构建关闭自动探测、GPL、nonfree、version3、网络、
  x264/x265、共享库、ffplay/ffprobe 等，并仅启用所需 HEVC 解码与 PNG 输出路径（包括
  `scale` filter）。预计以普通文件 `worker/ffmpeg/ffmpeg.exe` 随 worker 分发，而不是放在
  PyInstaller `_internal` 或 imageio 包内。精确 FFmpeg/zlib 源档、签名、Make 构建工具对应
  源码、配方、许可证/通知及合成解码证据已收录在净化源码包；当前包文件名、大小、SHA-256
  和“计划发布、尚无在线 URL”状态见 `LICENSES/ffmpeg/SOURCES.json`。本机合成 WXGF 解码通过，
  但**未建立逐字节可复现性**（清洁 FFmpeg 重建相差 117,973 bytes 且复用了既有 zlib），
  未进行专利许可评估或正式法律审查，未测试广泛 HEVC 素材或真实微信数据。历史 GPL/Gyan
  候选材料已移至 `LICENSES/ffmpeg/historical-gyan-9.0.2/`，不属于当前候选载荷。
- 语音模型权重不随包分发；用户同意后从模型仓库下载，适用其各自许可证（当前默认
  faster-whisper `small` / Whisper 权重，需在分发前复核）。

## 12. AI 分支增量：SDK、密钥保护与发布材料缺口

本节依据 `artifacts/ai-provider-handoff.md`、当前项目引用、本地包内容与包元数据
指定 commit 的上游许可原文记录，**不推测最新版本**。Provider/settings 已通过 116 项合成测试，
并已有本地隔离打包输出；这些不等于真实服务兼容性或公开发布验收。以下为工程证据，不是完整 SBOM 或法律审计。

### 直接引用

- `OpenAI/2.15.0`：`.tools/packages/openai/2.15.0/openai.nuspec` 声明 MIT，
  版权 `Copyright (c) 2026 OpenAI (https://openai.com)`；元数据仓库 commit
  `df2ac26b0f466aa022d5418833cdf70d86cfd40a`。本地包未见独立 LICENSE/NOTICE 全文；
  已保留 `LICENSES/OpenAI-2.15.0.nuspec`，并从该固定 commit 取得上游 MIT 原文，存为
  `LICENSES/OpenAI-2.15.0-upstream/LICENSE.txt`。该原文版权年为 2024，与包元数据
  的 2026 不同，均按来源原样保留，不自行改写。
- `Anthropic/13.14.0`：包内 `LICENSE` 明示 Apache License, Version 2.0；
  `LICENSE-MIT` 说明自 13.0.0 起改为 Apache 2.0，历史已发布 MIT 版本及变更前贡献
  仍适用其中 MIT 文本。两份原文均已逐字复制为
  `LICENSES/Anthropic-13.14.0-LICENSE.txt` 与
  `LICENSES/Anthropic-13.14.0-LICENSE-MIT.txt`；另保留对应 `.nuspec`。
  元数据版权为 `Copyright 2023 Anthropic, PBC.`，仓库 commit
  `57449956808aa6528f901d12312758426b2b0cee`。不能因同时存在历史 MIT 文本就把
  当前整个 SDK 标为 MIT。
- `System.Security.Cryptography.ProtectedData/10.0.0`：对应 `.nuspec` 声明 MIT，
  `© Microsoft Corporation. All rights reserved.`；已保留
  `LICENSES/ProtectedData-10.0.0.nuspec`。缓存包的 `THIRD-PARTY-NOTICES.TXT` 已原样
  保留为 `LICENSES/ProtectedData-10.0.0-THIRD-PARTY-NOTICES.txt`；按该包元数据的
  dotnet/dotnet commit `b0f34d51fccc69fd334253924abd8d6853fad7aa` 取得根 MIT 原文，存为
  `LICENSES/ProtectedData-10.0.0-upstream/LICENSE.txt`。

7 份本地复制材料均与缓存原件按 SHA-256/字节比对一致；另 3 份固定 commit 上游 MIT
原文按下载字节保留并记录 hash，见 `LICENSES/AI-SOURCES.md`。不修改包或应用实现。
许可证文本不是服务使用条款：API 留存、计费、地域和数据处理须另由用户
核对配置服务商，参见 [AI 隐私说明](docs/ai-assistant.md#privacy)。OpenAI 兼容
Chat Completions 与 Responses 请求均由 Native 客户端设置 `store:false`，且不携带
旧 response ID 或对话历史；该请求参数不能证明第三方服务遵从该选项或不保留数据。

### 已见传递依赖，不冒充最终解析清单

- OpenAI 的 `net10.0` 依赖组声明 `System.ClientModel/1.16.0`（本地 `.nuspec` 为 MIT）；
  其 `.nuspec` 及元数据 commit `dcd5b3aadd7fe3ebc73a22408cb514bd18ec3e6f` 的上游 MIT
  原文亦已留存为 `LICENSES/System.ClientModel-1.16.0.nuspec` 与
  `LICENSES/System.ClientModel-1.16.0-upstream/LICENSE.txt`。
  后者的 `net10.0` 组又声明 `Microsoft.Extensions.Configuration.Abstractions`、
  `Microsoft.Extensions.Hosting.Abstractions`、`Microsoft.Extensions.Logging.Abstractions`
  与 `System.Memory.Data` 均为 `10.0.10`。这是包声明，不表示所有最低声明值都等于
  最终资产解析值；还须追踪各自传递依赖。
- Anthropic 的 `net8.0` / `net9.0` 组声明
  `Microsoft.Extensions.AI.Abstractions/10.5.1`（本地 `.nuspec` 为 MIT）、
  `System.Net.ServerSentEvents/10.0.1` 与 `System.Text.Json/10.0.6`。
  这些是组内声明，不能在最终恢复前据此声称发布运行时选定了同版本或额外 DLL。
- 最终须按应用的 `obj/project.assets.json` 与发布 `.deps.json`/实际文件重新枚举，
  区分由共享/自包含运行时提供和实际复制的组件，再逐项检查本地 `.nuspec`、
  LICENSE、NOTICE 与版权，不套用项目 MIT 或 SDK 本身许可证覆盖全部依赖。

### 2026-11-29 解析闭包材料与打包收集补充

在上述初次文档核验之后，按 app `project.assets.json` 实际 win-x64 target 的 AI 三根
依赖闭包核对 14 个包，而非把最低声明版本冒充最终版本。除上述三直接包和
System.ClientModel 外，实际包括 `Microsoft.Extensions.AI.Abstractions/10.5.1`，以及
Configuration.Abstractions、DependencyInjection.Abstractions、Diagnostics.Abstractions、
FileProviders.Abstractions、Hosting.Abstractions、Logging.Abstractions、Options、Primitives
和 System.Memory.Data 各 `10.0.10`。

- 40 份原始 LICENSE/NOTICE/nuspec 位于 `LICENSES/nuget/<id>/<exact-version>/`。
  每组件 `SOURCES.json` 与 `LICENSES/AI-RESOLVED-SOURCES.json` 记录原始来源、包指定
  repository commit、字节/SHA-256；`LICENSES/AI-SOURCES.md` 说明来源与范围。
- 缺少全文的 Extensions.AI 从该包 commit 的 dotnet/extensions `LICENSE` 及
  `THIRD-PARTY-NOTICES.TXT` 取得；各 10.0.10 包从各自 nuspec 指定的 dotnet/dotnet
  固定 commit 补取 MIT 全文，并保留各包原带第三方通知。未套用许可证模板或改版权。
- `scripts/Publish.ps1` 现按本次 assets / 发布 deps / 精确 runtime download 版本收集
  原生许可，不再使用固定包名白名单或遍历所有缓存版本；合并、校验上述逐组件材料。
  它复制 LICENSE、THIRD_PARTY_NOTICES、README、使用说明、LICENSES 和 docs，并产生
  `LICENSES/native-runtime/collection-report.json`，单列未发现许可全文的组件。
- 本轮隔离本地打包和实际输出核验的命令/结果见 `artifacts/ai-packaging-handoff.md`；
  本地构建不等于上传/分发/正式发布，不能据此追认旧便携目录或安装包。

仍须按实际分发图复核版权、NOTICE、源代码提供及平台条款。2026-11-30 的单独核验已建立旧 Windows SDK NET.Ref 精确包的官方工程再分发依据，并补齐 RTF / REDIST 归档；它纠正“仅有非版本化许可 URL、必须另取微软书面确认”的旧工程判断，但不替代下述产品级条款接受机制，也不改变旧候选包缺少新增归档的事实。上述均为工程收集，不是完整 SBOM、法律审计或“可发布/已合规”结论；SDK 代码许可与第三方 API 服务条款仍须分别审查。

## 13. 2026-11-30 冻结候选 -04 许可复核与未解决阻塞

> **2026-12-02 状态注记：**本节是冻结 -04 候选的历史取证记录，原文保留不改写。其后事实如下：(1) v0.4.0 正式验收已在 candidate11 上完成（最终源码回归、同一候选六套正式打包 UI、便携与安装器入口矩阵各自单一窗口通过），许可接受机制（安装器双许可页 + 便携入口同意门）已在验收机上经真实交互验证，见[验证记录](docs/final-report.md#v040-validation)；(2) v0.4.0 载荷中的 FFmpeg 是最小 LGPL-2.1-or-later 9.0.3 独立构建（`bebffbc9…`），不是本节所述 Gyan 9.0.2 二进制，因此 Gyan 源码闭包阻塞仅约束历史 -04 候选及已发布的 v0.2.0/v0.3.0 档案，不构成 v0.4.0 的分发阻塞；v0.4.0 的净化源码包记录见 `LICENSES/ffmpeg/SOURCES.json`（未公开发布 ZIP，分发治理决定见发布说明）。

本节仅适用于 `artifacts/ai-continuation-publish-20261129-04/微信记忆App` 的取证快照，
不是 v0.4.0 构建确认、完整 SBOM 或法律批准。原始许可文本未被改写。2026-12-01 的源码回归通过仅属于明确窗口；其后的路径身份查询改动及 picker 运行时尚待验证，最近正式 UI candidate10 仍失败。这些工程进度不改变本节法律边界或证明条款接受已履行；详见[当前验证记录](docs/final-report.md#v040-validation)。

- **FFmpeg：**候选、v0.2.0 和 v0.3.0 ZIP 内的 `ffmpeg-win-x86_64-v9.0.2.exe` 均为
  105423872 bytes / SHA-256 `3256173f3f8bffd7df12227c68adf68025edb1832273a9530688a7bb1ed8edec`。
  在确认二进制相同后，已把 v0.2.0 的 `COPYING.GPLv3.txt`、`BINARY-LICENSE.txt` 和
  `SOURCE.txt` 原样补入根 `LICENSES/ffmpeg/historical-gyan-9.0.2/`；v0.3.0 ZIP 与冻结 -04 候选未含这三项。
  imageio-ffmpeg v0.8.1 的固定来源记录与核验 hash 见该历史目录 `SOURCES.json`。
  **完整对应源码仍为发布阻塞：**下载的 FFmpeg core commit 尚未证明对应此 Gyan 9.0.2
  二进制，完整 Gyan 构建脚本/工具链和启用的静态外部依赖（包括 x264/x265）源码闭包也
  未取得。旧 `SOURCE.txt` 的链接不是源码交付；须锁定、保留并提供上述精确材料，或不分发该二进制。
- **Windows SDK：**BuildTools/10.0.26100.4654 在冻结 -04 候选中为 `published:false`；NET.Ref/10.0.19041.57 为 `published:true`，候选实际含 `Microsoft.Windows.SDK.NET.dll` 与 `WinRT.Runtime.dll`，不能按构建专用包一并豁免。官方许可和精确 NuGet provenance 核查现已建立工程依据：微软官方 [Windows SDK REDIST.TXT](https://learn.microsoft.com/en-us/legal/windows-sdk/redist) 明列 `Microsoft.Windows.SDK.NET.Ref` NuGet 包及候选中的两个 DLL 路径，并说明包内文件可原样作为 NuGet 包或程序的一部分分发；精确 `10.0.19041.57` 包及 nuspec 已核验，冻结 -04 候选中的两个 DLL 与对应包成员逐字节相同。官方 REDIST 页面归档于 `LICENSES/microsoft-windows-sdk/windows-sdk-redist.html`；定版 RTF 原文仍在 `LICENSES/microsoft-windows-sdk/sdk_license.rtf`（246945 bytes / SHA-256 `dd07eb178e00c6bba4148457fc00ff77cd4887eb521d504186fe59c9ec8bbe62`），逐包来源索引位于 `LICENSES/nuget/microsoft.windows.sdk.{buildtools,net.ref}/<exact-version>/SOURCES.json`，核查摘要为 `artifacts/sdk-license-integration-20261130-01/sdk-license-integration.md`。因此，先前因 URL 非版本化、RTF 本机字节不同而要求书面确认的工程证据缺口已关闭；**无需把取得额外书面确认列为当前工程门禁**。这不等于法律意见或总体分发批准。官方 RTF 的分发条件仍须在产品交付中兑现：包括有效版权声明、分发方及外部终端用户接受至少同等保护条款，以及将可分发代码未经修改且仅作为 setup program 的一部分纳入安装包。冻结的 v0.3 installer 只有 Welcome / Directory / InstFiles / Finish 页面，没有 License 接受页。当前工作树中的 v0.4 NSIS 草稿在 Welcome 之前声明了两个 MUI license 页面，分别指向官方 SDK RTF 与 Windows App SDK 2.7.0 `license.txt`；NSIS 3.10 已对合成假 payload 编译两页流程及 silent-install abort，便携入口七个安全负向布局检查也已通过（见 `artifacts/entrypoint-draft-fixcheck-20261130-01/summary.md`）；这些不等于产品接受。未执行安装器、同意/拒绝或 silent abort 的运行时检查，便携交互 Y/N、查看器与应用启动也未测。便携入口可被直接运行 EXE 绕过，不是应用强制接受机制；最终 ZIP 归档、文件与路径及实际接受行为仍待验收。README 已列明相对于应用目录的两份预期全文路径；当前工程与分发门禁统一见[验证记录](docs/final-report.md#v040-validation)。单纯在 notices 中写条款或附上原文不等同于收集该接受。冻结 -04 候选没有包含这次新增归档/索引，不把该旧包改写为完整材料快照。
- **AI 闭包：**复核 14 个精确包版本及 40 份原始材料的字节/hash，见
  `LICENSES/AI-SOURCES.md` 与 `LICENSES/AI-RESOLVED-SOURCES.json`；保留旧快照，不外推为
  全产品许可完成。未来打包会递归复制根 `LICENSES/`，但不会修改旧候选，也不自动完成 SDK RTF 所要求的产品级条款接受机制、消除 native collection report 的其他全文缺口，或关闭上文 FFmpeg 对应源码等独立门禁。发布门禁、整体验收及 Selection 未在本轮标记通过。
