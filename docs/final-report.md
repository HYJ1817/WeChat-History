# 最终实现与验证报告

> 日期：历史阶段报告（2026-11-27 起，增量记录至 2026-12-01）
> 范围：保留 v0.2.0/v0.3.0 已完成工作的可追溯历史，并记录 v0.4.0 候选状态；本文不是当前发布批准或当前候选最终验收报告。
> 说明：本报告只记录工程结果，不包含任何真实聊天内容、账户名、私人绝对数据路径或密钥。
> 命名说明：本报告记录的历史交付物曾使用 `NativeApp.exe`；当前仓库项目、程序集与本地便携版统一使用 `WeChat-History`。历史验证记录保留原名以确保可追溯。

<a id="v040-validation"></a>

## v0.4.0 收口状态（2026-12-02；candidate11 验收完成）

当前版本为 `0.4.0` / `0.4.0.0`。**candidate11 为本次发布的验收候选**，全部验收窗口在 2026-12-01/02 完成；历史候选（candidate01–10）的失败与部分通过保留于下文详细表，不与 candidate11 的单一窗口结果拼接，也不改判。

- **冻结实物**（`artifacts/candidate11-build-package-20261201-21c9b195c019413386cd03fa6fb073b0/packages-completed/`，开发目录 artifacts 不进 git）：便携 ZIP SHA-256 `60e936de70e937b4f65398d218c151c865fa0fe842cf9187aef50f7a67fa033b`；安装器 SHA-256 `19d2d899a7a8fd86280378d1161494a15a44ea682ef1d6eaec66297d4144f311`；RELEASE-MANIFEST SHA-256 `7c63925c1e09c85c8a8cd6c9af998028fb0e721d1e46a85dc71dc044aa557821`；同批含 FFmpeg 净化源码包 `ffmpeg-9.0.3-zlib-1.4-minimal-sources-20261130-public-sanitized.zip`（SHA-256 `6a6f96238d207ef60c7a8a09e818c35ed0ef3b3fb21a8e414b7c7f18a955de43`）。应用目录载荷 1080 文件逐文件 hash 绑定；卸载清单 1078 个交付文件。
- **最终源码回归窗口**（`artifacts/candidate11-source-obswait-rebind-final-20261202-c40c92af3182417b99ddec4111bd9d36/`，单一窗口全部通过、无重试、无拼接）：Native Release **733/733** 执行实例（0 failure/error/skip，exit 0）；Python **443/443**；AI 基础设施 **30/30**；release tooling **73/74**（1 个 method 内的 file-symlink subcase 因本机权限 skip，非 method 失败）。该窗口绑定精确输入清单，不覆盖其后任何文件变化；更早的 calendar/spawnfix 窗口为独立历史结果，windowless/fixture 两轮失败记录保留不改判。
- **正式打包 UI 验收**（`artifacts/candidate11-ui-r6-20261202-6148610a7cef4ea3a95f299cced2c54a/`，同一候选单一窗口 `allPassed=true`）：Settings 6 cells/21 checks、Core 6/10、Edges 10/6、Guards 0/14、Selection 0/8、SettingsRestart 0/13 全部通过；HTTP 计数与 loopback 假服务预期精确一致。证据边界不变：合成离线数据、loopback 假服务、本机单一 144-DPI 深色环境。
- **便携版入口验收**（`artifacts/entrypoint-acceptance-draft/portable-matrix-run6/`，21/21 单一窗口）：20 例 passed + 1 例 blocked-by-design（见下文披露 5）。涵盖全部 sidecar/应用/许可证缺失与畸形布局、7 种非法参数形态、同意 Y/N、同意后 sidecar 撤回拒止、启动失败 exit 3。
- **安装器入口验收**（`artifacts/entrypoint-acceptance-draft/installer-matrix-run3/`，19/19 单一窗口）：18 例 passed + 1 例 blocked-by-design（文件符号链接需管理员，见披露 5）。涵盖 sidecar/演示缺失与畸形布局、3 种 silent 拒绝的零窗口 WinEvent 证明、7 种非法参数形态、两页许可分别取消（exit 1）、Finish 时 sidecar 撤回的启动失败链路（exit 3）、以及完整安装-运行-卸载循环（含演示应用启动 UIA 证据、双重所有权短路保护、载荷逐字节 SHA-256 删除验证、注册表精确值与哨兵保留、快捷方式创建/清除、机器零残留）。

### 入口验收的机器限定事实与如实披露

1. **同意输入层**：便携版 Y/N 同意以控制台输入记录（WriteConsoleInputW，证据标注 `console-input-records`）注入经归属证明的受证控制台；这是 choice.exe 读取的真实输入面，但**不是键盘输入**——SendInput/AttachThreadInput 在本机 pseudo-console 线程上结构性不可用（win32 87）。安装器交互为原生消息层（WM_COMMAND 投递、BM_GETCHECK/SETCHECK 状态机双向转换证明），同样不声称键盘/鼠标。
2. **许可证查看器**：本机 shell 文件关联激活对全部文件类型损坏（`start`/ShellExecuteEx/Shell.Application/rundll32/计划任务中转均静默不产生查看器进程，连 `.html` 亦然；URL 激活与直接查看器执行正常）——本机 OS 层缺陷，非产品行为。已验证：两份许可文件字节精确、hash 绑定、查看器能力经**直接执行**证明（RTF→WINWORD 全文 hash `190ce1b6…`；TXT→notepad 全文 hash `a9be3e30…`）；**屏幕上的查看器窗口未在活体流程中验证**——用户机器关联正常时不受影响。安装器两页许可的页面内容（全文长度+hash）与同意/拒绝交互已在安装矩阵中完整验证。
3. **conhost 退出码 109**：ConPTY 托管下控制台会话自然拆除的确定性退出码（6/6 次重复、有无 harness 交互均一致，证据 `qualification/conhost-exit-results.json`），属 OS 层非产品行为；退出策略仅对精确 System32 路径绑定的 conhost.exe 接受 0/109。
4. **start 失败对话框**：cmd `start` 对缺失可执行文件弹出模态任务对话框（DirectUIHWND 内容、单个“确定”按钮，标题为缺失路径），**批处理在对话框解除前无法到达 errorlevel 门禁**——隐藏控制台中同样出现，且不会自动解除。验收以 PostMessage WM_COMMAND 执行用户解除动作（证据 `dialog-start-failure.json`），随后精确验证根进程 exit 3。即：LaunchFailure 的 exit 3 契约成立，但依赖用户解除该对话框——产品行为如实记录。
5. **SidecarLeafReparse**：文件符号链接在本机需管理员权限，该负向用例记为 blocked（如实结果，矩阵不因此停止）；无需特权的 SidecarAncestorReparse（junction）实际验证通过。
6. **机器洁净**：每例前后验证无 WeChatMemory 注册表残留、无快捷方式残留、worker-temp 空或不存在、无僵尸进程；完整安装-卸载循环验证载荷逐字节 SHA-256、注册表精确值、以及非自有哨兵文件/注册数据在卸载后完整保留。
7. **NSIS 临时卸载程序残留**：`%TEMP%\~nsuN.tmp\Un.exe` 的自删除在验收机上**任何**已观察运行中都未完成——包括完全正常的成功卸载（载荷/注册表/快捷方式精确删除、exit 0）。残留为惰性静态副本（无进程持有、无文件锁、无重启待删注册项、不会再次执行，随普通临时目录清理回收）。这是 NSIS 平台层行为（运行中的映像无法删除自身，依赖脆弱的外部删除步骤），**不是产品删除失败**；产品的卸载正确性门禁（载荷精确删除、哨兵保留、注册表/快捷方式清理、退出码、完整进程谱系）均逐项断言通过。证据中如实记录 `naturalCleanup:false` 并由验收工具逐字节核验后精确清理；最终用户机器上可能出现同样残留。本机存在数月前的空 `~nsu` 壳目录，证明空壳驻留是通用 NSIS 行为。
8. **安装路径长度边界**：目标目录完整路径超过约 259 字符时 NSIS 解压弹出模态写入错误对话框（中止/重试/忽略）而无法完成；载荷最深许可路径约 140 字符。用户遇此边界看到显式对话框，无静默损坏；README 与发布说明均已披露。验收矩阵使用短临时根下含非 ASCII 叶名的安装目标。
9. **仍未验证**：真实微信/聊天、真实 provider/API、干净机器、完整 DPI/主题矩阵、中文 IME、Narrator、代码签名。演示 fixture 全部合成，不含真实聊天。

- A/B/C 跨会话搜索、上下文、游标/关键词分页与规范正文已包含在 v0.3.0 发布源码（`254403b`）；当前候选继承这些能力并新增 AI 助手，不把 A/B/C 改写成 v0.4.0 首次新增，也不以源码核对替代最终分发包验收。
- Native 端独立负责 HTTP/SDK、端点、API Key 与自定义请求头；Python worker 只做本地 AI scope 准备、证据读取和引用定位，不持有服务凭据或自定义请求头，也不调用模型。
- OpenAI 兼容 Chat Completions / Responses 和 Anthropic 原生 Messages 都需明确选择；协议/API 间不自动 fallback。OpenAI 兼容两种接口每次都在请求中设置 `store:false`，不使用 `previous_response_id`、conversation ID 或历史记录。该值是客户端请求选项，不保证第三方服务遵从或不保留数据。
- OpenAI 与 Anthropic 配置分别支持多行自定义请求头；Key 与自定义头均默认只在内存，可按协议分别选择使用 Windows DPAPI `CurrentUser` 加密保存。密钥/头值不进入普通 JSON 配置、日志、导出或 worker。用户主动获取模型列表会通过当前协议的地址和鉴权头执行 GET；目录分页/去重后供用户选择，手填模型 ID 保留且不会自动切换模型/API。
- 每个 AI 任务先在本机完整准备并校验范围，显示收件方、任务、范围与正文预览并取得明确的一次性同意后，Native 才外发。编辑协议/API、服务配置、问题或范围会撤销旧授权。模型输出按不可信文本处理，不作为操作指令执行。
- UI 证据限于合成离线数据、loopback 假服务和本机单一 144-DPI 深色环境。candidate04 的 SettingsRestart 确有实际运行记录，保留原断言，仅增补截图 driver，不能再写成“仅 AST / 从未运行”；但它属于 dirty、未提交的历史候选，不是当前快照验收。最新正式 UI candidate10 的失败与未运行项见下表。真实 provider/API、真实微信/聊天、干净机器、完整 DPI/主题、中文 IME、Narrator、签名安装器/代码签名仍未验证。
- 历史 postfix 源码回归窗口的分别结果为 Native Release **682/682**、Python **433/433**、基础设施 **25/25**、发布脚本静态检查 **39/39**、许可证恢复 **6/6**，详见 `artifacts/ai-v040-postfix-regression-20261130-01/final-summary.json`。摘要记录 305 文件来源清单 SHA-256 `93c0ab8a2f77edb96e8b45076c73f98d2b406c1ae6cd7b9172eb47cf116b5f87`，仅标识该测试窗口，不证明随后文档、许可索引与静态断言编辑后的当前文件 bytes 相同；窗口后的定向检查与材料逐文件核验记录在 `artifacts/ai-v040-doc-static-20261130-01/`。更早独立窗口的 Native **682/682**、Python **425/425** 与基础设施 **23/23** 见 `artifacts/ai-v040-full-regression-20261130-01/final-summary.json`；新增 SettingsRestart 结构检查后，基础设施 **24/24** 另行通过，见 `artifacts/ai-settings-restart-acceptance-20261130-01/final/validation.md`；再修复重启阶段匹配、重复关窗并严格读取 UIA 设置值后，基础设施 **25/25** 另行通过（45.650 秒），见 `artifacts/ai-settings-property-reads-green-20261130-01/verification.md`。这些是不同执行窗口，不是一次合并计数；更早的 Python 425/425 也保留为该窗口历史结果。后者包含 17 个 UIA 元数据边界用例，手填模型 ID 也已纳入重启套件断言，但这些仍不是实际设置持久化或 WinUI 验收。不能把不同窗口计数相加，也不可据此宣布正式打包 UI 通过。最初一次 Python 环境运行失败的原始记录及根因调查保留在同一回归证据目录；修正到仓库外的合成 TEMP 后，该轮完整 Python 重跑为 425/425。另有一项证据命名更正：full-regression runner 的 `nativeAssetsSha256*` 字段实际对应 `tests/NativeApp.Tests/obj/project.assets.json`（SHA-256 `94f0bf74ec06c21fcb42865299bfc226ba30041b1d6e80f72cc921c008b303a7`），不是发布工程输入。`Publish.ps1` 读取的是 `src/NativeApp/obj/project.assets.json`；该文件独立实测 SHA-256 为 `721964045279479bcb01a70f67d820a749e1019fa920e7dcc95d19b69819a4f6`。因此旧字段只证明测试项目 assets 在该轮稳定，不作为最终应用发布资产或依赖闭包证据。
- 历史 -04 WinUI 候选在正式 Settings 测试中失败，并停止依赖的 Core/Edges/Guards/Selection 与双协议重启测试；独立的关闭按钮视觉/未保存编辑保留检查通过。失败的原始报告保持在 `artifacts/ai-continuation-ui-20261129-04/`，不改判通过。`artifacts/ai-status-presence-fix-20261130-01/handoff.md` 是测试 harness 的八个 RED 反例和两项 GREEN 方法结果，不是产品验收。
- SDK 许可全文收集、上游依赖与候选发布包快照应分别核对。根 `LICENSES/AI-RESOLVED-SOURCES.json` 已为 schema 2：只保留 `ai-continuation-publish-20261129-04` 为 `historical_frozen_candidate` / `not_asserted`，不含 `currentSnapshot`，`candidateSnapshots` 有意为空；各生成 build 应由其 `BUILD-INFO.json` / `BUILD-SOURCE-MANIFEST.json` 绑定精确 source index、assets/deps、license report 与 payload，不能把生成物 hash 回写 source index。故不能据此写“新包已许可闭包”。Windows SDK NET.Ref 精确包的官方 REDIST 再分发依据及 NuGet/DLL 对应关系已建立，不再将取得额外微软书面确认列为工程来源证据门禁；但官方 RTF 要求分发方及外部用户接受至少同等保护条款，并限定 setup 中可分发代码须未修改且仅作为 setup 一部分。当前 v0.4 NSIS 的两页许可证已用 NSIS 3.10 编译，并含 silent-install abort；**该段此后的运行时验证已在 candidate11 完成**：安装器入口矩阵 run3 单一窗口验证了真实向导的逐页许可全文（长度+hash 绑定）、同意/拒绝/取消交互、silent 拒绝零窗口与完整安装-卸载循环；便携入口矩阵 run6 单一窗口验证了交互 Y/N 同意分支、缺失/畸形布局拒止与应用启动。便携脚本可被直接运行 EXE 绕过，不是应用强制接受机制；查看器活体窗口受本机 shell 关联层缺陷限制（披露 2）。README 已列明相对于应用目录的两份预期全文路径，最终归档中的文件与路径已在矩阵中逐字节核对。本节其余历史判断（-04 冻结候选、编译期与负向布局检查）按原样保留为当时记录。仅附 notices/RTF 或成功编译不代表已满足。最小 FFmpeg 的来源、许可文件、当前 EXE 与独立脱敏源码 ZIP 已有带 hash 的材料记录，但 ZIP 尚未公开发布，实际新候选 payload 闭包仍待核验，字节可复现性未建立，专利清查及正式法律审查未进行；历史 Gyan GPL 候选记录保留但不是当前最小 payload。材料收齐不等于发布批准。入口脚本后续证据见 `artifacts/entrypoint-draft-fixcheck-20261130-01/summary.md`；当前发布门禁见 `artifacts/ai-v040-doc-closure-20261130-01/release-notes.md`。

### Picker 源码迁移与后续改动

`MainWindow.xaml.cs` 的 JSON 导入、普通导出、共享文件夹选择 helper（目标文件夹 / Obsidian vault）和 AI Markdown 保存四处调用点，已由旧 picker 迁至 `Microsoft.Windows.Storage.Pickers`，以 `AppWindow.Id` 绑定所属窗口。`SuggestedFolder` 使用目录字符串，文件/文件夹结果读取 `.Path`；这不是只编译 API 探针而未迁移产品的阶段。

`PickerPathPolicy` 对 demo 要求显式合成 JSON fixture 文件，创建 picker 前验证、返回选择后重新校验；无效或缺失 fixture 在 worker 启动前 fail-closed，不改用仓库默认数据或真实模式。`SuggestedFolder` 只是 Shell 提示，不是访问沙箱；demo 的返回路径另有 fixture 根边界检查，非 demo 不受该目录限制。`SettingsIdentifier` 按 ImportJson / Export / TargetFolder / ObsidianVault / AiMarkdown 五种操作分开，demo 另用进程内随机标识，不能由源码/编译通过推断 Shell 历史隔离或 setter 运行时接受。

已归档的通过窗口包含针对大小写敏感 sibling 越界及映射网络盘 / SUBST 的策略修正。其后独立复核发现逐段 `*` 枚举所有兄弟项不必要地读取额外名称并要求目录列表权限；随后 policy/tests 的已知路径只读句柄 metadata 与真实 file identity 查询修复已落地。**这项后续改动不由前一绿色窗口覆盖，待新回归及运行验证；picker 运行时窄验证尚未执行，Settings gate 未解决。**

### 单一详细验证表：窗口、候选与未验证项

2026-11-30 的 candidate04–10 均为独立候选，不与 2026-11-29 的 `ai-continuation-...-04` 混淆；不覆盖旧证据，不把旧包改名 final，也不跨候选拼接部分通过。

| 窗口 / 候选 | 已有记录 | 接受边界 |
|---|---|---|
| candidate01（历史） | finalize 因 `LICENSES/python-runtime/av-18.1.1.dist-info/__pycache__` 被拒绝，exit 1，无 BUILD-INFO | 该次 worker/UI 未运行；之后确有新构建，不再写“从未重建” |
| candidate04（历史） | 完整候选校验、packaged worker 15/15 stages / 52 RPC、Settings / Core / Edges / Guards / Selection / SettingsRestart 六套及生命周期通过 | dirty、未提交快照；SettingsRestart 是原断言加仅截图增补 driver，不是当前源码或 final 验收 |
| candidate05 | Settings/Core 通过；Edges 最后一 cell 的草稿保存等精确文件超时，另有 app force | Edges 失败；Guards / Selection / SettingsRestart 未运行；根因未唯一确定 |
| candidate06 | Settings import 严格 filename-field 选择失败 | 后五套未运行，生命周期未通过 |
| candidate07 | PowerShell NativeCommandError 导致构建 exit 1，无 BUILD-INFO / packaged worker | worker/UI 未运行；不是一次 picker UI 结果 |
| candidate08 | Settings filename readiness 超时 | 后五套未运行，生命周期未通过 |
| candidate09 | fresh Publish、完整校验和 worker 通过；Settings foreground 失败 | 未进入 filename readiness；后五套未运行，生命周期未通过 |
| candidate10（最近正式 UI） | fresh Publish、完整 provenance/inventory 与 packaged worker 15/15 stages / 52 RPC 通过；Settings 仅运行一次，严格 filename readiness 超时 | Core / Edges / Guards / Selection / SettingsRestart 五套 NOT RUN；app 被 harness force，`lifecyclePassed=false`，HTTP 0；整体未接受 |
| candidate10 离线预检（历史） | picker/readiness/foreground 合同 13 tests，0 failure/error/skip；release 55 tests，0 failure/error、3 个 symlink 权限 skips | 定向/离线，不抵消 UI 失败，不加进 Native/Python 全量 |
| repo 内 TEMP/TMP 回归（历史） | Native Release 686/686；Python 435 discovered/run，356 passed、1 failed testcase、78 errored testcases、0 skipped，exit 1；79 error entries 包含一个用例的两个 subtest errors | jobs_root 安全保护拒绝仓库内路径，是 harness/环境布局错误，不是已确认产品缺陷；保留失败，不再称最新未绿 |
| 外部 scratch runner 错误（历史） | 收集 435 项，在首个测试方法运行前因日志二进制流触发 `TypeError` 而 exit 1 | 无有效 pass/fail/error/skip 计数；不是产品测试结果，不把 runner 修正冒充 suite 通过 |
| 初次现代 picker 迁移（历史） | Debug / test build 成功；留存的定向 TRX 为 38/38 passed；最初 32 passed、2 failed 的权限受限尝试也保留 | 无运行时 picker；真实文件 symlink / dangling symlink 遍历未实测；这一旧定向结果不覆盖后续策略修改 |
| 中间源码窗口（历史） | Native 724/724、Python 435/435 通过，但 policy 文件在该测试窗口前后发生变化 | 来源完整性未通过，不作为当前冻结快照接受依据 |
| 修复后源码窗口 `b36ebe30a67a4b3ababaef457bf4240f` | Native Release 731 条独立 executionId 全部通过，0 failure/error/skip；Python 435 discovered/run/passed，0 failure/error/skip；两套各一次、无重试、exit 0 | 310 文件 before/after 哈希、HEAD、branch、git status 未变，仅绑定该窗口；不覆盖之后文档或身份查询代码变更，不是 UI 验收 |
| 2026-12-01 离线基础设施自检 | AI infrastructure 28 methods、release tooling 55 methods、NSIS identity 15 methods，均无 failure/error，各 suite 及顶层 exit 0 | release 的一个 method 含 3 个 file-symlink subcases 因权限 skip，不是 3 个完整 methods；不与 Native/Python 合成总数，不是 candidate/UI/installer/portable 接受 |
| 通过窗口后的身份查询修复（已落地） | policy/tests 已改为已知路径只读句柄 metadata + 真实文件身份，避免兄弟项枚举 | 已由 candidate11-source-obswait-rebind-final 单一窗口覆盖（Native 733/733、Python 443/443、infra 30/30、release 73/74） |
| candidate11 构建与打包（2026-12-01/02） | 完整 provenance/inventory、packaged worker 验收、NSIS v3.10 编译；冻结 zip/setup/manifest 哈希见上文 | 实物在 artifacts，不进 git；release 分发物为同一冻结字节 |
| candidate11 六套正式 UI（r6 单一窗口） | Settings 6/21、Core 6/10、Edges 10/6、Guards 0/14、Selection 0/8、SettingsRestart 0/13 全部通过，allPassed=true，HTTP 计数精确 | 合成离线数据 + loopback 假服务 + 单 144-DPI 深色环境边界不变；历史 C10 失败不拼接不改判 |
| candidate11 便携入口矩阵（run6 单一窗口） | 21/21：20 passed + 1 blocked-by-design（文件符号链接需管理员）；同意/拒绝/撤回/启动失败全链路退出码精确，机器零残留 | 查看器活体窗口受本机关联层缺陷限制未验证（见披露 2）；输入层为 console-input-records 非键盘（见披露 1） |
| candidate11 安装器入口矩阵（run3 单一窗口） | 19/19：18 passed + 1 blocked-by-design（文件符号链接需管理员）；负向/取消/silent/启动失败退出码全部精确；完整循环双向运行选择与哨兵保留全部验证 | silent 零窗口 WinEvent 证明；对话框文本精确断言；安装/卸载完整循环含载荷逐字节、注册表精确值与哨兵保留；交互层为原生消息投递（WM_COMMAND/BM_*），非键盘鼠标 |
| 当前产品与分发状态 | candidate11 验收完成，本提交即 v0.4.0 发布内容 | 真实微信/真实 provider/干净机器/完整 DPI-主题/中文 IME/Narrator/代码签名仍未验证 |

### 计数、来源清单与证据定位

- **修复后源码窗口**：[result.json](../artifacts/source-regression-post-picker-20261201-b36ebe30a67a4b3ababaef457bf4240f/result.json)、[evidence-audit.json](../artifacts/source-regression-post-picker-20261201-b36ebe30a67a4b3ababaef457bf4240f/evidence-audit.json) 与 [Native 发现口径](../artifacts/source-regression-post-picker-20261201-b36ebe30a67a4b3ababaef457bf4240f/native-discovery-interpretation.json)。Native TRX 有 682 个 UnitTest definitions、731 个唯一 executionId；一项定义关联多条执行结果，不能把它们叫作 731 个预发现用例。adapter 只报告发现 1 个程序集，没有预执行 case 数；原始 JSON 的 `discovered:682` 指 TRX definitions，不是额外 list-tests 或 suite 重跑。
- **快照边界与隔离**：该窗口 310 文件 manifest SHA-256 为 `46ee1b0b29b5a9d96a26be7431b80fcc5ec3f7bd81ab0dba2e8a419f51be6293`，只标识该窗口。本次文档修改及后续 policy/tests 变化后，不声称全树仍与它相同。KnownFolder（LocalApplicationData）和 TEMP 均实测落在仓库外的自有 GUID scratch；没有实际使用真实用户 profile 例外。cleanup 仅精确清理自有 scratch，其父目录/兄弟目录未被清理步骤枚举或删除；该事实不替后续 picker 路径查询设计背书。
- **离线基础设施**：[run-results.json](../artifacts/offline-infrastructure-selfcheck-20261201-614fa023af38442baa7c6cf7d3919d63/run-results.json) 保留三组 method 与 subcase skip 口径。固定 NSIS 编译器仅实际调用一次 `makensis /VERSION`，精确 stdout 为 `v3.10`（5 bytes）、stderr 为 0；其余为离线/静态合成基础设施，不是运行安装器或新编译完整候选。
- **保留的源码/runner 历史**：repo TEMP 失败见 `artifacts/source-regression-20261130-test-agent-01/summary.json`；二进制日志流错误见 `artifacts/source-regression-python-external-20261130-01/outcome.md`；中间绿色但来源漂移的窗口见 `artifacts/source-regression-20261201-test-agent-01/outcome.md`。现代迁移实现/构建及初始定向结果见 `artifacts/picker-modern-migration-20261130-01/summary.json` 和 `tests-attempt-02/results/picker-policy.trx`；这些旧档案不更新为后续代码的证据。
- **C04/C10 原始依据**：C04 为 `artifacts/ai-v040-settings-fix-20261130-01/final-runtime-and-integrity-summary.json`，source snapshot SHA-256 `5e12b9bd9793a33e227665a3023a8c4918c5f5c5f94a7c0d2edc274033508a22`，`dirty=true`、`snapshotCommitted=false`；SettingsRestart 限定见同目录 `SettingsRestart-screenshot-driver-proof.json`，不改其 BUILD-INFO 的 `not-asserted` / `skipped` 标记。C10 见 `artifacts/ai-v040-candidate-20261130-10/HANDOFF.md`、`ui/settings/suite-gate.json`、`worker-gate.json`；离线预检见 `artifacts/ai-v040-candidate-20261130-10-preflight-reviewed/preflight-summary.json`。HTTP 0、零残留或剪贴板/环境恢复不把 app force 改成生命周期通过。
- **C05–09 定位**：C05 / C06 分别见 `artifacts/ai-v040-settings-fix-20261130-01/candidate-05-build/diagnosis-readonly-01/diagnosis.md`、`candidate-06-build/picker-field-readonly-analysis.md`；C07 为 `artifacts/ai-v040-candidate-20261130-07-failure-evidence/failure-summary.json`；C08 为 `artifacts/ai-v040-candidate08-picker-readonly-handoff-20261130-01/handoff.md`；C09 为 `artifacts/ai-v040-candidate-20261130-09/HANDOFF.md`。旧证据原样保留，不按新状态回写。

这些门禁是工程事实，不解释成撤销已有用户授权，也不是发布承诺。installer/portable 的接受/拒绝、查看器/应用启动与最终归档实物仍须实际验证；合成编译、静态检查、材料收齐或源码绿色均不能替代。其他产品用法与隐私边界见 [AI 助手说明](ai-assistant.md#verification)。

## v0.2.0 增量交付（2026-11-28）

- 新增离线 JSON 导入：支持本应用 JSON v1 导出与兼容 demo 结构，完整验证后原子切换为内存快照；失败保留当前来源，不读取内容指向的外部媒体路径，保留已有语音转写与时长。
- 新增任务历史详情及手动保留期清理：只读预览、10 分钟单次 token、永久删除双确认、全流程操作互斥，以及部分失败的保守提示。
- 清理仅在本地固定 NTFS 卷且建立保护后执行；不进回收站、不保证原子回滚，ADS 不受预览/指纹/防写保护但随宿主文件删除。完整边界见 `docs/protocol.md`。
- 修复多行元数据的 PDF 渲染边界，并补齐 UTF-8、重复字段、时间范围、来源切换和任务维护的合成回归测试。
- 发布授权前的最新全量结果：Python **177/177**、Native **55/55**；Debug 编译 **0 警告 / 0 错误**。本版另做 Release 打包与包内协议冒烟，具体记录随本次发布产物保留。
- 此次增量**没有人工窗口、安装/卸载或真实微信验收**；下文 2026-11-27 的 UI、安装器与真实微信记录属于历史验证，不能视为 v0.2.0 的重新验收。
- 主程序为 `WeChat-History.exe`；便携 ZIP 与当前用户安装版仍沿用 `WeChat-Memory-*-v<版本>` 下载命名，均未签名。

## 1. 交付物与启动方式

### 已发布的可运行版本

```text
微信记忆App/
├─ NativeApp.exe                       WinUI 3 原生应用（自包含 win-x64）
├─ NativeApp.pri
├─ worker/
│  ├─ WechatMemory.Worker.exe          PyInstaller onedir worker
│  └─ _internal/                       Python、frida、ffmpeg、报告/语音依赖
├─ README.md / LICENSE / BUILD-INFO.txt / THIRD_PARTY_NOTICES.md
├─ LICENSES/                           上游 MIT、CPython/PyInstaller、Python 包许可证
├─ docs/                               协议、评估、本报告
└─ logs/                               首次运行后生成
```

- 目录大小：**约 718.5 MiB（883 个文件）**，包含 README、LICENSE、`BUILD-INFO.txt`、许可证与 `docs/` 文档；
  Release 另提供约 193 MiB 的当前用户安装包。`publish-report.json` 保留在开发目录
  `artifacts/publish` 中；以资源管理器显示为准。
- 启动：在项目根目录双击 `微信记忆` 快捷方式，或直接运行

  ```powershell
  .\微信记忆App\NativeApp.exe
  ```

  开发目录中的 `artifacts`、`.tools`、`.venv`、`reference`、`demo` 默认设为隐藏，
  避免和源码混在一起；资源管理器打开“显示隐藏的项目”仍可查看。

- 发布版**不包含演示数据**，启动后只检测本机微信账户；选择账户并确认后才连接。
- 运行时不要求系统安装 .NET、Python 或 PyInstaller；需要 x64 Windows 10 build 19041+ / Windows 11 和交互式桌面。
- 同时提供**便携文件夹**与**当前用户安装包**；便携分发时要复制整个文件夹，不能只发 `NativeApp.exe`。
- 未签名 EXE 可能触发 SmartScreen 或杀毒软件提示；Frida 组件也可能被安全软件拦截。

### 源码运行

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\Prepare-Python.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\Run.ps1
```

## 2. 实际改动

### 2.1 C# / WinUI 3 原生界面

- 重写 `src/NativeApp/MainWindow.xaml` 与代码后置：
  - 三栏布局：左侧数据源/账户/会话筛选；中间日期、关键词、分页消息；右侧“导出 / 任务 / 场景 / 语音”页签。
  - 窄窗口把右侧页签移到底部；保留原生日历、文件/文件夹选择器、InfoBar、进度条。
  - 标题栏跟随应用主题：设置 `AppWindowTitleBar` 的背景/前景/按钮各状态颜色，并用 DWM immersive dark mode 兼容 Windows 10；主题切换时重新应用，避免深色界面顶部出现白色系统标题栏。
  - 隐藏系统标题栏左上角的图标与文字：`ExtendsContentIntoTitleBar` + 32px 自定义拖动区，保留右侧最小化/最大化/关闭按钮；应用名称改在内容区顶部显示。
  - 真实微信优先：启动只检测账户，不读取聊天、不重启微信；点击“连接微信”并确认后才连接。
  - 明确提示“会重启微信一次”，并提示手机确认与登录超时后的处理方式。
  - 图片恢复按钮、JSON/PDF/PNG 导出、任务目标（文件夹/Obsidian）、场景保存/删除、语音模型同意对话框。
- 重写 `MainViewModel`：
  - 真实微信优先的启动/账户发现/连接流程（6 分钟命令级超时）、进度事件消费。
  - 连接成功后从只读联系人表取本机微信昵称并更新账户下拉框；连接前因数据库加密只显示最近使用时间，不伪造昵称。联系人表读取失败只影响昵称，不阻断连接。
  - `--demo` 仅作为自动化测试入口，读取仓库外部的虚构 fixture；发布版没有演示入口或演示数据。
  - 会话/消息筛选、搜索、分页；消息预览默认最新在前（`order:"desc"`），导出仍按时间正序；导出 Markdown/JSON/PDF；图片开关。
  - 场景应用/保存/删除；任务创建/历史/重新投递；语音状态、模型准备（用户同意后）、转写。
  - 所有错误以固定中文消息显示；日志只写事件名/错误码。
- 扩展 `ChatModels.cs`：账户、场景、任务、语音、导出详情 DTO。
- 扩展 `Protocol.cs` / `WorkerClient.cs`：识别并转发 `type:"progress"`，不把它当最终响应。
- `WorkerLocator` 同时支持发布版 onedir worker 与源码 venv；只启动本应用自己的子进程。

### 2.2 Python worker 与真实微信适配

- `src/PythonWorker/wechat_memory/wechat4_source.py`（新增，核心适配层）：
  - 账户发现（受限路径，token 为哈希）；微信主程序定位（Program Files、磁盘根目录及一层子目录）。
  - Frida 内存密钥捕获 + pywinauto 登录点击线程（微信 4.2 的 UIA invoke 不可用）。
  - 只读解密到 `%LOCALAPPDATA%\WechatMemoryNative\worker-temp` 下每个 worker 独立的私有根；正常关闭/超时/强杀由桌面端删除，崩溃遗留由下一个 worker 按锁文件清理。
  - 会话/联系人/消息分表查询、UTC+08 包含式日期、关键词、分页、最多 20 万条内存保护。
  - 图片密钥按需捕获、图片解密缓存；语音缓存与本地转写入口。
  - 固定安全错误码；不返回账户目录、数据库路径、密钥或正文到错误中。
- `src/PythonWorker/worker.py` 重写：
  - 保留演示命令用于自动化测试；发布版不提供演示入口，也不分发 demo JSON。
  - 新命令：`list_accounts`、`connect`、`disconnect`、真实/演示 `list_conversations`、`get_messages`（搜索/分页）、`export_json`、`export_pdf`、场景、任务、投递、语音。
  - 进度事件：`{"type":"progress","current":...,"total":...,"label":...}`。
  - 演示图片仅当 `content` 指向可读本地文件时才按图片导出；占位文本仍转为显式系统占位，不伪造链接。
  - 结构化异常映射；只有未知异常写 stderr（客户端不显示/不记录正文）。
- vendored 上游 MIT 模块（commit `14d94db8b1affa12a2d7d88f0f830c1e0b8d752a`）：
  - 微信 4.x 发现/加解密/密钥捕获/媒体/语音、PDF/渲染、场景/任务/投递。
  - 修改 `DecryptedDatabaseCache` / `DecryptedImageCache` 支持私有 `temp_root`。
- `wechat_memory/exporters.py`（新增）：
  - Markdown、JSON v1、PDF + PNG 页；图片可读且在界面启用图片时，每张图片追加一个独立高清页；原子写入；图片资产复制；空范围明确说明。普通导出读取上限为 200,000 条消息；PDF 另限 20,000 条消息和 500 页；固定中文错误。
- `wechat_memory/tasks.py`（新增）：
  - 场景内置/自定义存储；任务 staging → SHA-256 清单 → 原子提交；失败恢复；任务历史不带消息预览。
  - 文件夹与 Obsidian 投递；Obsidian 不覆盖已有笔记；剪贴板/Agent 不执行。

### 2.3 打包、依赖与文档

- 新增 `src/PythonWorker/requirements.txt`（固定 frida/pycryptodome/zstandard/pywinauto/Pillow/reportlab/faster-whisper/silk-python/imageio-ffmpeg）。
- `requirements-build.txt` 改为包含运行依赖 + PyInstaller + hooks。
- `scripts/Publish.ps1`：
  - 从 onefile 改为 **onedir**，避免每次启动解压数百 MB、降低杀软误报。
  - 增加 frida、pysilk、faster-whisper、imageio-ffmpeg、pywinauto/comtypes、reportlab、vendored 包的 hidden imports/submodules/binaries。
  - 复制 CPython、PyInstaller 与 Python 包许可证到发布目录。
- 重写 `README.md`、`docs/protocol.md`、本报告；更新第三方组件说明。
- 测试脚本保留在 `artifacts/`（不提交），包括演示协议、真实协议、图片恢复、打包 worker、UI 自动化。

### 2.4 本轮缺陷修复（2026-11-27）

本轮针对代码审查确认的 11 个缺陷和 10 条未验证线索逐项处理；所有数据库、目录、会话和图片均为合成数据，未操作真实微信。

1. **SQLite URI 编码**：新增 `sqlite_read_only_uri()`（`Path.resolve().as_uri() + "?mode=ro"`），替换真实来源、解密、语音中所有字符串拼接；含 `#`、`%` 的目录有回归测试。
2. **解密明文与 PDF 中间页残留**：桌面端为每个 worker 创建独立私有根并设置 `WECHAT_MEMORY_TEMP_ROOT`；正常关闭、请求超时、读取失败、异常退出和释放时删除；worker 启动时按锁文件清理崩溃遗留根和旧 `%TEMP%\wechat-memory-pdf-*`；PDF 中间页写入同一私有根。
3. **多实例误删缓存**：worker 根与会话目录使用跨进程锁（Windows `msvcrt.locking` / POSIX `flock`），清理只删除无活动锁的目录；解密缓存命中前校验明文文件仍存在，缺失则重新解密。
4. **误杀微信**：不再使用 `Kill(entireProcessTree: true)`，只终止持有的 worker 进程；新增集成测试用 worker 启动的普通子进程代表微信，确认超时后子进程仍存活。
5. **PDF 先渲染后判限**：改为先布局并统计页数，超过 500 页直接返回 `PAGE_LIMIT_EXCEEDED`；渲染逐页保存并立即释放，避免 501 条消息先产出约 12 GiB 位图。
6. **覆盖导出残留**：资产目录和图片页改为暂存后替换；覆盖时清理旧 `<stem>_assets` 与多余的 `page_*_image.png`，失败回滚。
7. **同日同会话任务混写**：文件夹投递目录名加入任务 ID；同一日期、同一会话的多次导出各自独立。清单中的工件缺失时投递失败，不再静默跳过。
8. **Markdown/HTML 注入**：聊天正文、发送者、标题统一转义；代码围栏按内容动态加长；图片只引用本地文件；JSON 保留原文；空范围 Markdown 也走同一安全导出器。
9. **重新投递假成功**：解析响应中的 `delivery.status`，只有 delivered/copied 才显示成功；failed 更新任务状态并显示固定错误。
10. **场景丢日期**：保存场景写入当前显式 `start`/`end`、关键词和输出选项；应用支持显式日期、`days` 和无界窗口，显式日期优先；无效日期报错，无窗口场景清空旧筛选。
11. **UI 测试假通过**：`Test-NativeFlow.ps1` 整段粘贴完整路径并比较规范化后的实际路径；不一致立即抛出，不再出现 `customPathUsed=false` 但 `ok=true`；测试后恢复剪贴板。

未验证线索中确认并修复的：

- 图片索引不失效：解析失败后按 30 秒节流重建索引。
- 毫秒时间戳：按表内 `MAX(create_time)` 识别秒/毫秒，筛选边界先换算再查询。
- 分页内存：查询改为游标流式读取；完整命中范围仍需在 20 万条上限内物化（见第 5 节）。
- 连接后切换图片/语音：记录连接时能力，切换后要求重新连接，不自动重启微信。
- `prune(keep_unfinished=True)` 误删 FAILED：保留除 DELIVERED/COPIED/EXPIRED 外的所有任务。
- 单日显示“前一天”：新增 UTC+8 的 `display_date()`，任务摘要、Obsidian frontmatter 和提示词统一使用。
- 多格式导出快照不一致：任务导出复用同一消息快照，不再按格式重新查询。
- Obsidian 覆盖竞态：改为排他创建（`open("x")`），不会覆盖已有笔记。

未修复或仅部分改善：

- 分页查询仍会把时间范围内的匹配行读入内存后再切片；已用游标避免 `fetchall()` 的整表副本，但极端范围仍受 `MAX_MESSAGES`（20 万）限制。
- 损坏任务 JSON：列出任务时已跳过并记录 `last_warnings`，不会遮蔽其他任务；本轮未新增 UI 展示该警告。
- 未在真实微信/真实 Obsidian 仓库上复跑本轮新增的界面流程。

## 3. 验证结果

### 3.1 自动化测试

| 测试 | 命令/入口 | 结果 |
|---|---|---|
| Python 测试 | `.venv/Scripts/python.exe -I -X utf8 -m unittest discover -s tests/PythonWorker.Tests -q` | **84/84 通过**，约 57 秒 |
| C# 测试 | `.tools/dotnet/dotnet test tests/NativeApp.Tests/NativeApp.Tests.csproj -c Debug` | **42/42 通过**，约 2 秒；含新增场景/投递/媒体测试 18 个 |
| UI 自动化（`--demo` 测试 fixture） | `scripts/Test-NativeFlow.ps1`（Debug） | 通过：3 个会话、筛选 4/4 条、导出 546 字节、自定义保存路径精确匹配、worker 回收、退出码 0。fixture 来自仓库，不进入发布包 |
| 发布版 UI 端到端（测试 fixture） | 同上，`-Executable 微信记忆App/NativeApp.exe` | 通过：3 个会话、筛选 4/4 条、导出 546 字节、自定义保存路径精确匹配、实际 worker 为 `WechatMemory.Worker.exe`、回收成功、退出码 0（2026-11-27 缺陷修复后发布构建复跑） |
| 当前用户安装包 | `WeChat-Memory-Setup-v0.1.0.exe /S /D=<临时目录>` | 通过：静默安装退出码 0；`NativeApp.exe`、`worker/WechatMemory.Worker.exe`、`Uninstall.exe`、`LICENSE` 存在；桌面/开始菜单快捷方式与卸载注册表创建；静默卸载退出码 0，目录、快捷方式和注册表清除 |
| 发布版真实优先启动 | `artifacts/Probe-RealFirst.ps1 -Executable 微信记忆App/NativeApp.exe` | 通过：0 个会话（未连接）、发现 2 个账户、连接按钮可用、无 demo 开关；未重启微信 |
| 演示任务/场景/语音 UI | `artifacts/Test-TaskFlow.ps1` | 通过：任务列表出现 1 条；场景下拉可展开；语音按钮可用 |
| 打包 worker 协议 | `artifacts/packaged_protocol_smoke.py` | 通过：capabilities 15、JSON 12 条/3,703 字节、PDF 2 页/412,960 字节、场景 4、任务 delivered、账户 2、voice 组件可用、stderr 空、退出码 0 |
| 打包 worker 消息顺序 | 直接 stdio 请求 `order:"desc"` / 默认 `asc` | 通过：`desc` 返回 m012→m001，默认返回 m001→m012，desc 首位时间 2026-11-25 16:20 |
| 发布版 UI 消息顺序 | `artifacts/Check-MessageOrder.ps1` | 通过：12 条消息，首条 m012（2026-11-25 16:20），末条 m001（2026-11-23 09:12），`newestFirst=true` |
| 发布版自定义标题栏 | `artifacts/Capture-Published.ps1` + 截图 | 通过：左上角系统图标/标题已移除，右侧窗口按钮保留，深色标题栏与内容一致 |
| 打包 worker 账户字段 | 直接 stdio 请求 `list_accounts` | 通过：返回 `token/label/lastUsed/recent`，`lastUsed` 为 25 字符 ISO 时间；账户标签不含编号 |
| PDF 独立图片页（打包 worker） | `artifacts/pdf_image_protocol_smoke.py` | 通过：启用图片时 2 页（1 聊天页 + 1 图片页）、`page_0002_image.png` 写入、PDF 魔数有效；禁用图片时 1 页/0 图片页；stderr 空、退出码 0 |
| 真实协议（源码 worker） | `artifacts/real_protocol_smoke.py` | 通过：167 会话、首批 20 条（总计 152）、关键词查询 40、Markdown 152 条/39,868 字节、无密钥泄漏、stderr 空 |
| 真实图片恢复（源码 worker） | `artifacts/image_protocol_smoke.py` | 通过：图片密钥可用、找到图片、9,480 字节、PNG/JPEG 魔数有效、位于私有临时目录、断开后临时文件删除 |
| 真实 UI 端到端（早期版本） | `artifacts/Test-RealFlow.ps1` | 通过：切换真实模式→确认重启→自动发现账户→连接→浏览→Markdown 导出 170,615 字节→worker 回收 |
| 真实 UI 端到端（真实优先重构后） | 同上 | 启动与账户发现通过；点击“连接微信”并确认后，约 5 分钟返回 `WECHAT_CONNECT_FAILED`，未进入会话列表。日志只有错误码，无法区分是微信未及时关闭、登录确认未完成还是密钥捕获失败；需人工在微信窗口完成确认后重试 |
| 打包 worker 真实连接 | `artifacts/packaged_real_smoke.py` | 通过：账户 2、会话 4、9 条消息、Markdown 554 字节、stderr 空、退出码 0 |
| 打包 worker 真实连接 + 昵称（最终构建） | `artifacts/real_nickname_probe.py` | 通过：连接成功、167 会话/167 消息表、`accountLabel` 非通用标签（`nickname_available=true`）、会话列表 167、断开成功、stderr 空、退出码 0；测试不打印昵称 |

本机微信版本为 **4.2.0.13**；真实验证在 2026-11-27 完成。最后的源代码修改
（自定义标题栏、账户标签去编号、昵称读取、消息最新在前、发布脚本防旧 worker）
之后重新发布了 881 个文件（含报告）；发布版 UI（外部测试 fixture）、打包 worker
协议、PDF 独立图片页和真实优先启动探针通过。新增验证：打包 worker 的
`order:"desc"` 返回 m012→m001，默认仍为 m001→m012；发布版 UI 的 12 条消息
`newestFirst=true`；自定义标题栏截图确认左上角系统图标/标题已移除。`Publish.ps1`
的烟雾测试现在同时断言消息顺序和 worker SHA-256，避免再次发布旧 worker。

2026-11-27 20:52 又完成一次缺陷修复后的重新发布：881 个文件、约 753.4 MB。
打包 worker 协议冒烟（hello、3 个会话、4 条日期筛选、消息倒序、shutdown）
通过，stderr 为 0；发布版 UI 自动化再次通过（自定义保存路径、筛选 4/4 条、
worker 回收、退出码 0）。本轮没有重新执行真实微信连接。

早期真实优先重构后的 UI 复跑曾返回 `WECHAT_CONNECT_FAILED`，未进入会话列表；
日志未记录具体环节，可能是微信未及时关闭、登录确认未完成或密钥捕获失败。最终
构建的打包 worker 真实连接探针随后通过：167 个会话/167 张消息表，`accountLabel`
为非通用昵称（`nickname_available=true`），说明联系人表昵称读取在真实 4.2.0.13
数据上可用。探针不打印昵称；发布版 UI 下拉框直接绑定同一个 `accountLabel`，但本轮
没有再次自动点击发布版 UI 的“连接微信”按钮做截图确认。

### 3.2 真实数据链路

已验证的链路：

```text
账户发现 → Frida 内存密钥捕获 → 点击登录（重启微信一次）
→ 只读解密到私有临时目录 → 会话/消息查询 → 日期/关键词筛选
→ Markdown/JSON/PDF 导出 → 图片恢复（可选） → 断开清理
```

- 原始微信数据库未被修改；没有在测试中发送消息、添加联系人或改变微信设置。
- 密钥没有写入磁盘、日志、协议、命令行或环境变量；测试脚本只打印数量/状态。
- 真实测试产生的导出文件在断言后删除；没有把聊天内容复制进仓库、README 或本报告。
- 发布版 worker 也完成了真实连接和导出，说明 onedir 打包包含 frida/pywinauto 等动态组件。

### 3.3 遇到并解决的问题

1. **微信 4.2 登录窗口的 UIA invoke 无效**：改为 pywinauto 真实鼠标点击登录按钮；连接从超时变为成功。
2. **`extract_database_keys()` 在 4.2 找不到密钥**：改用 Frida 内存捕获。
3. **微信安装在 `C:\微信\Weixin`，不在上游候选路径**：增加受限的主程序定位；捕获失败时恢复启动微信。
4. **图片连接测试首次 `WECHAT_LOGIN_TIMEOUT`**：登录窗口残留；重试后成功，说明捕获依赖微信登录状态，属于环境限制，不是导出逻辑错误。为验证真实图片 PDF 页再次复跑时，连续两次登录超时；因此改用确定性 PNG 验证导出器与打包 worker，真实微信图片恢复的既有验证不受影响。
5. **首次发布构建失败**：新增 XAML `x:Name` 后使用了旧的生成代码，报 `ScenesCombo`/`JobsList` 不存在；清理并重新构建/发布后通过。
6. **PyInstaller onefile 体积/启动问题**：改为 onedir；frida `_frida.pyd` 约 162 MiB、ffmpeg 约 101 MiB，最终发布约 718.5 MiB。
7. **PowerShell 5.1 读取无 BOM 的 UTF-8 测试脚本导致中文匹配失败**：测试脚本改用 AutomationId/ASCII 断言；这是测试脚本问题，不是产品问题。
8. **`Publish.ps1` 无 BOM 导致发布到乱码目录**：脚本里的 `微信记忆App` 中文字面量被 Windows PowerShell 5.1 按 ANSI 解码，实际目标变成 `寰俊璁板繂App`；真实 `微信记忆App` 一直是旧文件，这正是“发布后仍是旧 worker/旧消息顺序”的根因。已把 `Publish.ps1` 保存为 UTF-8 with BOM，并加入 worker SHA-256 校验与 `order:"desc"` 烟雾断言；复跑确认哈希一致、目标目录正确。乱码目录已删除。

## 4. 安全与隐私实现

- **原始数据库只读**：不写回微信数据库；不使用微信的发送接口。
- **微信数据库密钥内存隔离**：只在 worker 进程内使用；不通过协议/argv/env/日志/磁盘传递。此项不指 AI 服务 API Key；后者属于 Native 独立配置，默认内存、显式保存时按设计使用 DPAPI，见 [AI 隐私边界](ai-assistant.md#privacy)。
- **私有临时根**：`%LOCALAPPDATA%\WechatMemoryNative\worker-temp`；每个 worker 使用独立根目录，正常关闭/超时/强杀后由桌面端删除；崩溃遗留由下一个 worker 启动时按锁文件清理，锁文件同时防止多实例误删活跃缓存。使用期间存在解密后的本地明文数据库/图片/PDF 中间页，这是功能必需风险。
- **最小化日志**：固定事件名与错误码；不写路径、账户、消息、发送者、stderr 正文。
- **网络边界（随 AI 分支修订）**：应用无遥测，核心浏览/搜索/导出不自动上传聊天；语音模型下载需单独同意。AI 分支另约定 Native 仅在用户主动测试连接（固定合成文本）或确认范围后访问配置服务，worker 的 AI 范围/引用命令仍不联网、不持有 API Key。因此不能沿用“应用绝不联网/不调用远程 AI”的绝对表述。此处更新隐私边界，不追认本报告早期测试已验证 AI；实际状态见 [AI 验证记录](ai-assistant.md#verification)。
- **发布版不含演示数据**：`--demo` 只供自动化测试从仓库外部 fixture 启动，产品界面没有演示入口。
- **投递边界**：只写用户选择的文件夹或 Obsidian 仓库；不自动执行剪贴板/Agent。
- **进程边界**：只启动/终止自己的 worker；超时只终止 worker 本身，不终止其启动的微信。连接微信时按上游实现关闭并重启微信，这是用户确认后的行为。

## 5. 未完成、未验证与外部限制

### 未完成（需要外部资产，不能仅靠代码）

- **安装器**：已提供 NSIS 当前用户安装包（未签名，不需要管理员权限）；MSIX/带签名安装器未实现。
- **代码签名**：没有证书，无法签 EXE/安装器；未签名会触发 SmartScreen/AV。
- **自动更新**：需要更新服务器、签名与发布通道，未实现。
- **崩溃上报/遥测**：按隐私要求默认不实现。

### 对外分发评估（2026-11-27 历史结论）

当时构建适合**本机自用或懂技术的试用者**，不适合直接交给普通用户；这不是当前 v0.4.0 的发布批准：

- 未签名；安装器是当前用户级，SmartScreen/杀毒软件可能拦截，Frida 组件尤其容易被拦截。
- 真实连接需要用户在微信窗口完成扫码/手机确认；无人值守测试已复现失败，不能承诺“一键连接”。
- 只在本机微信 4.2.0.13 验证；其他 4.x 版本、数据库结构和多账户组合未验证。
- 项目已采用 MIT LICENSE；FFmpeg 的 GPL 分发风险未完成法律复核。
- 未在干净 Windows VM、Windows 10 全版本、无 .NET 环境和多款杀毒软件上验收。
- 没有自动更新、崩溃上报或远程支持通道。

要把它变成“给别人用”的产品，至少还需要：安装器签名与代码签名、杀软白名单/兼容性测试、
微信版本矩阵、清晰的人工登录引导与失败回退、许可证/隐私说明，以及更新通道。

### 已实现但未端到端验证

- **微信昵称显示**：联系人表读取优先级（备注 > 昵称 > 别名 > wxid）有单元测试；最终打包 worker 真实连接确认 `accountLabel` 为非通用昵称。尚未单独截图确认发布版 UI 下拉框的最终显示，但 UI 直接使用同一返回字段。
- **语音转写**：依赖、worker 命令、UI 和缓存路径已完成，`voice_status` 显示组件可用；但本次**没有下载 Whisper `small` 模型**，因此没有实际转写音频。首次使用需用户同意下载（约 460 MB）并联网。
- **PDF 独立图片页**：已实现，并通过导出器测试与打包 worker 协议测试用生成的 PNG 验证（`page_NNNN_image.png`、`imagePageCount`、页数上限）；真实微信图片恢复此前已验证，但本次追加的真实图片 PDF 复跑连续两次遇到 `WECHAT_LOGIN_TIMEOUT`，未能在本次生成真实图片页。
- **多账户同时连接**：一次只连接一个账户。
- **所有微信 4.x 小版本/数据库结构**：只在本机 4.2.0.13 验证；版本变化可能报 `WECHAT_DB_UNSUPPORTED`。
- **干净机器/Windows 10/无 .NET/无 Python 环境**：发布版自包含，但未在干净 VM 验收。
- **杀毒软件/Frida 兼容性**：未做多款 AV 测试；Frida 可能被拦截或需要管理员权限。
- **场景保存/应用与投递失败提示**：有 helper 单元测试和真实 `TaskService` 合成 payload 验证；完整 UI 流程未自动化。
- **连接后切换图片/语音的重连提示**：有 `ConnectionMedia` 单元测试；未在真实微信上执行。
- **PDF 500 页上限的内存收益**：有导出器测试；未在 501 条真实规模下测量 RSS。
- **长时间运行/大规模导出/fuzz/正式安全审计**：未做。

### 历史 AI 生命周期基线（2026-11-29；不是当前 v0.4.0 回归结果）

当时记录了 AI 助手闭环：明确范围 → 本地完整准备与预览 → 用户确认后外发 → OpenAI-compatible Chat Completions 或 Anthropic 原生 Messages → 引用核对 → 复制/Markdown 保存。范围、rowToken、scope hash、覆盖账本、取消、配置/来源失效和安全错误采用独立 AI wire v1；Python worker 不持有 API Key、不调用模型，模型 HTTP 由 Native 独立执行。当前版本新增的 Responses、请求头、模型目录等说明见 [AI 助手说明](ai-assistant.md)，不以本节旧证据替代本轮验收。

下表和下方结果是合成验证历史，均不读取真实聊天、不调用真实服务。最终独立核查发现的“Dispatcher 断连回调延迟仍可能继续外发”和“已知失效范围仍被复用”当时已修复：确认/每次请求实时核对同一 worker 实例，失效/过期错误贯穿证据与引用核验并撤销缓存。历史 Native 报告位于 `artifacts/ai-lifecycle-validation-native/ai-lifecycle-native.trx`，当时 Build 为 0 warnings / 0 errors。旧 473 项基线中的 AI ViewModel 实际为 21 项，更正先前 20 项记载。下列新包 Core/Edges/Guards/Selection 的通过结果属于该历史生命周期修复，不表示含当前候选的新版已验收。

| 层级 | 结果 |
|---|---|
| Python 全量 | 425 passed / 0 failed / 0 skipped |
| Native 全量（生命周期修复后） | 487 passed / 0 failed / 0 skipped |
| Provider / settings | 116 passed |
| Workflow | 68 passed |
| Scope contract | 16 passed |
| AI ViewModel | 33 passed |
| 实际 worker-to-Native cross-wire | 3 passed（demo / offline / 合成 wechat4；计入 Native 全量） |
| fake server/infrastructure | 8 passed |
| Debug/source-worker WinUI（修复前历史） | Core 6/6 cells；Edges 6/6 cells（当时三模式子集）；Selection 4/4 checks；不追认为修复后源码 worker 全矩阵 |
| 新 packaged worker smoke | 15/15 stages passed，`packagedPassed=true`；1101 条范围消息、1105 个分片、52 RPC、自然退出、无 forced cleanup |
| 修复后 packaged Native UI/provider | 新 DLL + 真正 packaged worker、无源码回退；Core 6/6 cells、7/7 checks；Edges 10/10 cells；Guards 11/11 checks；Selection 5/5 checks。双协议三任务、授权失效、26-request 计划首段取消、跨 21 页选择、原导出独立性、自然退出通过 |

证据路径：

- 修复前 source-worker Core 与修复后 packaged Core / Edges / Guards / Selection 的报告保存在当时的本机临时目录；汇总和追溯说明见 `artifacts/ai-ui-acceptance-handoff.md`、`artifacts/ai-lifecycle-handoff.md`。
- 新 packaged worker：`artifacts/ai-smoke-publish-lifecycle-20261129-01/ai-worker-smoke/report.json`。
- 详细边界及新 binary hash：`docs/ai-assistant.md`、`artifacts/ai-lifecycle-handoff.md`、`artifacts/ai-python-handoff.md`、`artifacts/ai-packaging-handoff.md`、`artifacts/ai-ui-acceptance-handoff.md`

上述结果是合成/本机验收，不是正式发布声明。Windows DPAPI 已用合成密钥实际调用并验证往返保护/篡改拒绝；这不等于真实用户凭据或跨用户/跨机器迁移验收。真实模型/API、收费服务、真实聊天上传、真实微信兼容性、真实凭据的 DPAPI 使用及迁移、mutable live database tamper、source Guards / Anthropic Selection 专项等未跑组合、干净机器/安装器/签名、真实中文 IME、Narrator、完整 DPI/主题/无障碍矩阵仍未验证。此历史候选的 Windows SDK 发布包许可证据与当前工程收集状态已由 2026-11-30 的官方 REDIST / 精确 NuGet 核验补充：NET.Ref 包文件存在官方未修改再分发依据；但官方 SDK RTF 仍要求分发方及外部终端用户接受至少同等保护条款，并对 setup 中的可分发代码施加未修改且仅作为 setup 一部分的条件。历史安装器没有 License 页面；便携包与未来安装器仍待落实明确的接受机制。该更新只关闭工程来源/再分发依据的证据缺口，不构成法律意见或整体发布批准；完整条件见 `THIRD_PARTY_NOTICES.md` 第 13 节。未经另外授权不执行真实服务、真实微信、commit、push 或发布。

## 6. 环境限制说明

- 真实连接会关闭并重启微信一次；若微信要求扫码/手机确认，自动点击可能无法完成，界面会提示超时。连接过程中不要在微信里编辑未发送内容。
- 微信登录窗口的按钮布局、进程名 `Weixin.exe`、数据库结构都可能随版本变化；适配层已把失败映射为固定错误码，但无法保证未来版本。
- `taskkill` 只用于微信（用户已授权）；应用自身的 worker 只终止持有的 worker 进程，不使用进程树终止，也不按名称杀其他 Python；worker 启动的微信和短命辅助进程不受影响。
- 发布目录包含 frida 与 ffmpeg，体积大；这是真实功能与本地转写/图片解码的代价。
- UI 自动化依赖中文界面、交互式桌面和真实窗口焦点；无头 CI 不适用。

## 7. 后续建议

1. 在干净 Windows 11/10 VM 上运行发布版，验证自包含运行时、杀软与 Frida。
2. 复核项目 MIT LICENSE 与第三方许可证（尤其 FFmpeg）后，再扩大对外分发。
3. 若要正式分发，补充安装器签名、代码签名、许可证文件收集与更新通道。
4. 若需要完整语音体验，提供模型下载镜像/离线导入，并在目标机器上跑一次真实转写回归。
5. 若要支持更多微信版本，建立数据库 schema 探测与版本矩阵测试，而不是假设结构不变。
