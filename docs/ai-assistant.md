# AI 助手：用法、隐私与验证边界

> 文档状态：2026-12-02，v0.4.0（candidate11 验收完成：最终源码回归、同一候选六套正式打包 UI、便携与安装器入口矩阵各自单一窗口通过）。详细计数、逐候选历史、分发边界与入口验收披露统一见[验证记录](final-report.md#v040-validation)；以下用法不构成真实服务、真实微信、干净机器或最终分发环境差异的验收声明。

## 1. 目标与非目标

首版闭环：**选择范围 → 本地准备 → 预览并确认外发 → 总结/提取/回答 → 引用核对 → 主动复制或保存**。

| 任务 | 结果要求 |
|---|---|
| 总结聊天 | 主题、明确结论、分歧及未决事项；重要结论有出处 |
| 提取信息 | 待办、负责人、时间、地点、地址、文件线索；未说明的字段写“未明确” |
| 自由提问 | 只依据当前范围，区分原文明说、推断、矛盾和未找到 |

每次提问是独立任务，可复用仍有效的本地范围，但不隐式夹带旧问题、旧回答或整段聊天机器人历史。“未找到”只说明在本次处理范围与覆盖边界内未找到，不证明现实中不存在。提取待办仅生成文字，不创建提醒或执行操作。

首版不做跨账户/跨会话自动检索、向量库、联网搜索、OCR、新增语音转写、附件上传、MCP/工具/Shell 执行、自动发微信、修改记录、本地模型安装、定时运行或自动持久化 AI 历史。既有场景模板/任务导出不是 AI 总结，不因本功能而自动调用模型。模型返回的文字是不可信内容，不会被当作本机操作指令；客户端不提供工具调用、Shell、微信发送或文件操作能力。

**进程边界**：Native 端负责 HTTP、SDK 调用、端点配置、API Key 和自定义请求头；Python worker 只负责本地范围准备、证据读取与引用定位，不持有 Key/自定义头，也不调用模型。OpenAI 兼容 Chat Completions 与 Responses 必须由用户明确选择，彼此不自动回退；每次请求只含当前任务，不附加旧问题、答案、`previous_response_id` 或对话历史。两种 OpenAI 兼容请求均设置 `store:false`，但这是客户端请求选项，不是第三方服务留存行为的保证。

## 2. 双协议设置

在“模型设置”中明确选一个活动配置；两个协议的地址、模型、密钥与自定义请求头分别配置，不共用隐式环境凭据。

| 协议 | 文本接口 | 地址填写方式 |
|---|---|---|
| OpenAI 兼容 | 可明确选择 Chat Completions 或 Responses | 填服务方说明的 base URL，例如其要求的 `/v1` 前缀；SDK 追加 `/chat/completions` 或 `/responses`，不把完整单次请求路径当 base URL |
| Anthropic 原生 | Messages | 填原生服务 base URL，SDK 追加 `/v1/messages`；不经 OpenAI shim 转接 |

- OpenAI 请求 API 由用户明确选择，失败不会自动在 Chat Completions / Responses 间回退。两种接口都按每次独立文本请求发送并设置 `store:false`，不传 `previous_response_id`、conversation ID、工具或会话历史；这是客户端发送的请求选项，不保证第三方服务遵从或不留存。有效的隐藏 reasoning 不作为结果或引文显示。
- 模型 ID 可直接手填，或点击“获取模型列表（联网，不发送聊天）”后主动选择。该按钮使用**该协议当前编辑中的**地址、Key 和自定义头，无需先保存或先填模型；OpenAI 使用 base URL + `/models` 的单次 GET，Anthropic 使用 base URL + `/v1/models`，按每页 100 条、有界读取最多 16 页。列表按 ID 精确去重；累计最多处理 1,000 条（去重前），单页响应最多 256 KiB，总超时 30 秒。超限或失败不返回部分成功，可继续手填。
- 目录请求**会联网并携带鉴权/自定义头**，但只做 GET，不发送聊天、问题、旧结果，也不生成模型回复。启动、打开设置、编辑地址或选择 API 都不会自动获取列表；获取成功、为空或失败均不清空或替换手填 ID，也不自动选中首个模型或切换服务。只有主动选择列表项才将该 ID 填入模型框。列表只说明服务返回了该 ID，**不保证模型支持当前 API 或文本任务**。
- 自定义请求头两协议独立，作用于生成、连接测试和模型列表。支持多行，每行 `Header-Name: value`，以本行第一个冒号分隔；CR、LF、CRLF 均为行分隔，名称和值两端的普通空格会去除，不支持单个值跨行或折叠续行。
- 重复名称**不区分大小写**，不合并；名称须为 ASCII HTTP token，值限可打印 ASCII（不接受中文、Tab 或其他控制字符）。禁止 Host、内容/传输、Cookie、代理/转发、追踪/幂等及 SDK 协议控制等受限头，如 `Accept`、`Content-*`、`Proxy-*`、`X-Forwarded-*`、`anthropic-version`、`anthropic-beta`、`OpenAI-Beta`、`X-Stainless-*`、`X-MS-*`；受限匹配也不区分大小写。最多 32 项，名称最多 128 字符、单值最多 8,192 字符，总计最多 32 KiB（含名称、值和每项 4 字节分隔开销）；输入框另限 32,768 字符。任一项不合法则整组拒绝，不发送请求。
- **鉴权覆盖警示**：同名自定义头会覆盖 SDK 值，包括 `Authorization` / `x-api-key`；即使同时填了 API Key，同名鉴权头也以自定义值为准。提供非空的上述鉴权头时可以留空 API Key，不会隐式读取环境凭据。请在获取模型、测试连接或生成前核对端点和头值，勿将真实凭据交给不信任的服务。
- 自定义头也可能包含密钥，默认仅在内存；必须单独勾选“用 DPAPI CurrentUser 保存此协议的自定义请求头”才加密持久化，**不写入普通配置 JSON、日志或导出**。该选项与 API Key 保存相互独立；取消勾选后须成功保存设置，才撤销相应持久化，不承诺磁盘安全擦除。设置框会明文展示用户输入的头值，截屏/共享屏幕前请自行遮挡。
- 模型名可编辑，不提供“所有兼容服务/模型均支持”的保证。只面向经测试的文本流式子集，不依赖厂商工具或专属 citations。
- 默认 HTTPS。HTTP 仅允许明确开启的本机回环开发服务，不是任意局域网豁免。拒绝 URL 用户名/密码/密钥；不得自动重定向并携带鉴权到另一端点。
- 不自动切协议、服务商、端点或模型，不从开发机环境自动取 Key。配置改变即使尚未保存，也必须使现有确认失效。
- “测试连接”也需用户主动点击，并先显示协议、接收主机和模型。测试仅发固定合成文本，不带聊天；成功只能证明该次合成请求完成，不能证明所有长文本/用量/流事件兼容。
- 失败后以明确的手动重试为主；不暗中重跑全范围，不叠加不可见重试。调整分块/预算或设置后重新预览与确认，不沿用旧授权。

具体依赖版本以项目固定引用与本地包元数据为准，见[第三方声明](../THIRD_PARTY_NOTICES.md)。本文不声明其为最新版本，也不提供未经核实的模型名、价格或服务方留存保证。

## 3. 选取和准备范围

### 会话日期范围

选择当前来源中的一个会话；默认复制中栏**已经应用**的日期，不采用尚未应用的编辑值。起止日按 UTC+08:00 包含。此范围分析完整日期区间，不暗中沿用中栏关键词；有关键词时应提示“分析该日期范围的完整会话，不限当前搜索命中”，并在发送前再次确认。

已加载的预览页、20 页有界窗口、全局搜索 Top-K 和引用邻居上下文都不是完整会话。worker 必须独立准备全范围，Native 取齐冻结片段并验证数量、字节与摘要后才能提交确认。空范围在本地结束，不请求模型。

### 选中消息

进入独立的“选择用于 AI”模式，勾选同一来源/会话中的消息，可跨页选择。选择不改变原导出筛选；页被释放不应静默丢选。

公开消息 ID 可能重复，不能用它或相同正文/时间代替可信身份。选择依靠有预算、有寿命的随机行 token；任何选中项过期均需明确重新选择，不按相同 ID 自动重绑，也不能漏几条后继续。选择模式没有额外日期/关键词过滤。

### 文本与媒体

模型只接收必要的发送者展示名、时间、类型、规范正文、应用级消息引用编号，以及用户授权的既有转写文字。不上传图片/语音二进制、附件、原始 XML、内部 locator、rowToken、账户目录、数据库表名或本机资源路径字段。**正文自己可能包含真实路径、姓名、地址等隐私**；预览必须如实展示，首版不承诺自动脱敏。

离线导入可以使用已有转写。live 勾选“包含既有转写”时，通过账号隔离的本地消息关联读取已经保存的转写文字；未勾选时不读取该索引/缓存，语音正文仍为占位。旧转写需在启用语音后再次正常浏览相应消息以建立关联。两种选择均不触发媒体恢复、语音解码、模型下载或普通导出。关联/转写版本变化会使旧范围失效，需要重新准备并检查外发预览。选择“包含既有转写”不是授权生成新转写。

## 4. 发送前确认

固定顺序为：**完整本地准备并校验 → 显示预览 → 用户明确确认 → 模型 HTTP**。启动、切页、切会话和选择消息本身都不应请求模型。

发送确认至少显示：

- 协议、接收端主机、模型 ID；
- 来源、会话、日期/选中数量、消息数、正文 UTF-8 字节数；
- 发送字段与可展开的发送者/时间/类型/正文预览；
- 是否包含既有转写，解析不全、未知/截断复杂消息及媒体缺失告警；
- 预计分段与请求次数、覆盖边界；token 数只是本地保守估计，不是准确计费或费用承诺。

确认绑定范围 hash、任务/问题与完整配置，有效期 10 分钟。范围、问题、协议、Chat/Responses API、地址、模型、密钥、自定义请求头（含值及保存选项）或预算规划变化后，即使未增加版本号也不能复用旧确认。取消确认不发模型请求。不得为了估 token 在确认前发送聊天到远程 token-counting 接口。

## 5. 覆盖、引用和完成标识

范围完整与解析完整分开：`rangeComplete:true` 表示已取齐该范围；`coverage.complete` 表示正文解析覆盖，不代表全部媒体/XML 都已理解，也不证明所选数据库集合覆盖现实中的所有消息。live 只处理适配器发现且能读的分片/表；逐分片复核不构成跨库原子快照或全文件防篡改证明。

长范围按时间和消息边界分段；单条长消息可拆片但保留同一 `refId`。总结/提取的中间结果保留原消息引用，问答汇总前从冻结范围取回支持及矛盾原文；不能用一份旧摘要回答所有新问题。覆盖账本需记录计划/完成段、消息/片段、失败步骤与输出完整性。重叠片段不重复计算覆盖，未命中段也不能被当作未处理后仍宣称完整扫描。

- 流式文字是临时草稿，只有正常结束、覆盖与引用校验完成后才标记完成。缺段、断流、拒绝、输出长度上限、预算错误或无效引用都不能伪报完整成功；已生成草稿可保留，但须说明未完成/未核实原因。
- 模型只看到本次授权的应用级编号（如 `M000001`）。引用必须既属于 scope，又属于相应子请求实际提供的证据集合；未知/跨 scope/伪造编号不生成可点击导航。
- 点击可信引用时重新检查成员资格、目标身份和内容指纹，再显示原消息与有限邻居，并可返回此前浏览位置。邻居不自动加入外发范围。
- 冻结引文摘录不等于已重新验证的原库定位。失效只能明确报错，不能跳到 ID/正文近似的另一条消息。**引用有效只证明出处存在/可定位，不证明模型结论正确**；缺可靠出处的事实段落要标为未核实。
- token 用量缺失显示“未知”，不能显示为 0 或推定费用；成功建立连接也不是任务成功。
- **超大单条引用边界**：范围分页可以无损拆分长消息，但当前原文上下文/目标重新验证仍要求整条目标连同 JSONL 信封不超过 512 KiB。若目标无法放入该预算（例如约 550,000 字节正文），引用验证会失败并保留明确的未完成草稿，不能用冻结摘录冒充原库验证或生成可点击导航。应缩小所需分析/引用对象；首版不承诺任意大小单条消息都能完成引用验证。

## 6. 生命周期、预算和取消

状态按契约为 `Idle → Preparing → AwaitingConsent → Running → Verifying → Completed`，可转入 `Cancelled / Failed / Stale`。单次仅一个 AI 任务，明确替换当前任务/结果，不隐藏并发。

普通切换会话不修改已冻结范围，AI 页签须持续显示原来源与会话，防止“浏览 B 却无提示地分析 A”。切源、重导入、重连、worker 退出使任务取消/失效并禁用跳转；配置编辑使旧确认失效并停止旧配置任务。确认和每次请求/流事件还实时检查当前 worker 是否可用、是否仍为准备范围时的同一实例，不依赖排队中的 UI 断连通知。迟到文本/引用须按 runId、source epoch、配置版本与 worker 实例丢弃，不写进新任务。

worker 在证据重读、最终引用核验或点击引用时明确返回范围失效/过期后，本地缓存立即失去复用资格；同条件“重新准备”必须再次读取完整范围，而不是重新确认旧正文。已有文字可保留为失效草稿，不能跳转；迟到的旧范围错误不能清掉替换后的新范围。

本地 RPC 与模型网络独立；确认等待及 HTTP 全程不持有全局 OperationGate，不锁住普通浏览/检索。取消停止后续准备步骤和模型分段/流读取；已经进入 worker 的短步骤需排空再释放，必要时显示“正在结束当前本地读取”。不能保证中断任意磁盘读取/解密，也不能缩短共享 RPC 超时来假装取消。

**已发送数据无法撤回，停止接收不保证第三方立即停止处理或计费。** 关闭先取消，再有界等待释放，沿用已有 worker 回收兜底；释放/切源后移除 scope 引用和敏感内存对象，不承诺托管内存物理安全擦除。

| 冻结首版预算 | 上限/含义 |
|---|---|
| 本地候选/冻结正文 | 200,000 条 / 16 MiB UTF-8 正文 |
| worker AI 状态 | 最多 2 个准备态/scope，共用 32 MiB 估算账本；不是 RSS 上限，也不与 A/B3 缓存混为一项 |
| 本地 scope 页 | 最多 100 片，完整 JSONL 信封加换行 ≤ 512 KiB |
| scope / 确认 / 单任务 | 硬 TTL 2 小时 / 10 分钟 / 30 分钟 |
| 模型请求 | 计划总数最多 64，默认逐段串行；增加预算需重新确认 |

Native 结果、中间文本与引用另有累计上限。超限明确停止/要求缩小范围，不静默裁掉尾部、隐藏漏选或后台扩大授权。这些是防失控约束，不是性能承诺；完整 wire/hash/错误码见[本地协议](protocol.md#ai-wire-v1)。

<a id="privacy"></a>

## 7. 隐私、密钥与保存

- worker 的 AI 路径仅做本地内容与定位，不持有 Key、不调用模型；**不能据此宣称整款应用或整个 worker 绝不联网**：语音模型下载是独立的已确认网络行为，Native AI 也会按授权访问配置服务。
- API Key 和自定义请求头默认只留当前进程内存；两协议可分别、独立勾选 Key 保存与头保存，使用 Windows DPAPI `CurrentUser` 加密，普通配置 JSON 仅保存非秘密字段及保存选项，不含 Key 或头值。取消勾选并成功保存后撤销相应持久化；不承诺磁盘安全擦除。DPAPI 不是同用户恶意进程隔离，复制便携目录到其他用户/机器不保证能解密。
- 不把 Key 或自定义头传给 Python，不写命令行、环境变量、日志、导出文件或仓库；不启用正文追踪，原始 SDK 异常与响应体不得进入应用日志。错误显示固定安全说明。
- 聊天和模型输出均不可信，不赋予工具、微信、Shell 或本机文件操作权限。提示词不能被当作彻底防注入的保证。
- 结果使用安全原生文本/受限 Markdown，不执行 HTML、不加载远端图片、不自动打开模型链接；只有应用核验过的内部引用有导航动作。
- 默认不新增持久 AI 聊天/草稿文件。复制/保存由用户触发；Markdown 应保留来源、引文摘录和未完成/解析不全提示，移除危险链接、HTML 与远端图片，不将 scopeId/rowToken 当可迁移引用写出。经系统 picker 与原子提交保存，失败不可报成功。
- 已保存文件不承诺重启后仍可跳回本机原消息。剪贴板、导出目录和同步盘是新的隐私边界，请自行管理；第三方服务的留存、训练用途、地域和计费受所选服务条款/账户设置影响，本应用不能替其保证不留存。

<a id="verification"></a>

## 8. 实现与验证状态

### 当前实现与验证边界（2026-12-02）

当前源码已包含自定义请求头、显式 Chat/Responses 选择、主动模型目录获取和完整本地 AI 范围/引用流程。JSON 导入、普通导出、文件夹选择和 AI Markdown 保存四处调用点已迁移到 `Microsoft.Windows.Storage.Pickers`，使用所属窗口的 `AppWindow.Id`、路径结果和按操作区分的 `SettingsIdentifier`。demo 使用独立的进程内随机标识；`PickerPathPolicy` 要求显式 fixture 文件，拒绝无效 demo 回退，并在返回路径交给 ViewModel 前再次检查。`SuggestedFolder` 是提示，不是沙箱；非 demo 不套用 fixture 目录限制。

**candidate11 验收（2026-12-01/02，各自单一窗口、无拼接）**：

- 最终源码回归（`artifacts/candidate11-source-obswait-rebind-final-20261202-c40c92af3182417b99ddec4111bd9d36/`）：Native Release **733/733**、Python **443/443**、AI 基础设施 **30/30**、release tooling **73/74**（1 个 file-symlink subcase 权限 skip），全部 exit 0。picker 迁移与其后的路径身份查询修复均在该窗口覆盖内。
- 正式打包 UI 六套（`artifacts/candidate11-ui-r6-20261202-6148610a7cef4ea3a95f299cced2c54a/`，`allPassed=true`）：Settings 6 cells/21 checks、Core 6/10、Edges 10/6、Guards 0/14、Selection 0/8、SettingsRestart 0/13；HTTP 计数精确匹配 loopback 假服务；picker 实际打开/选择行为在 Settings/Core 中经窗口语义证据验证。
- 便携与安装器入口矩阵：见[验证记录](final-report.md#v040-validation)的入口验收段落与如实披露（console-input-records 输入层、查看器活体窗口的本机关联层限制、start 失败对话框语义、conhost 109 实证）。candidate01–10 的独立失败与部分结果保留在详细表，不拼接、不改判。

仍未验证：真实服务/API、真实微信/聊天、干净机器、完整 DPI/主题、中文 IME、Narrator 与代码签名；下方 2026-11-29 记录保持为独立历史。

### 历史证据（2026-11-29 lifecycle baseline；不是当前 v0.4.0 结果）

以下计数、Build、旧隔离包及 WinUI 通过矩阵均是 2026-11-29 先前生命周期修复基线的可追溯历史证据。它们不代表包含本轮变更的当前构建，不是本轮 Native/Python/基础设施最终计数，也不表示正式发布完成。

| 层级 | 2026-11-29 历史实际记录 | 不能据此推断为当前候选验收 |
|---|---|---|
| 功能目标/契约 | wire v1、三任务、双协议、显式授权、完整范围、引用和取消边界已实现并有交接记录 | 不等于真实服务、真实微信或公开发布已经验收 |
| Native/Python 实现 | 本地 scope、可信 rowToken、Native 契约、provider/settings、编排和原生 AI 页签已集成；源码结构和能力门控仍以实际测试为准 | 不凭类型/按钮存在宣布任意来源或任意兼容服务均可用 |
| 自动化回归 | Python **425/425**、Native **487/487**、Provider **116/116**、Workflow **68/68**、Contract **16/16**、AI ViewModel **33/33**；Build 0 warning/0 error | 包含 Windows DPAPI 的合成保护/解密与篡改拒绝，但不等于真实聊天、真实服务、跨用户/跨机器密钥迁移或无障碍矩阵 |
| 合成交叉/打包 | 实际 worker-to-Native cross-wire **3/3**（demo / offline / 合成 wechat4，计入 Native 全量）；基础设施 **8/8**；发布目录 packaged worker smoke **15/15 stages，packagedPassed=true** | packaged worker smoke 不等于 packaged Native UI/provider HTTP 全链路、安装器或干净机器验收 |
| WinUI 源码 worker 历史合成验收 | 修复前 Debug/source-worker Core **6/6 cells**、Edges **6/6 cells**（当时三模式子集）、Selection **4/4 checks**；跨 21 页选择及原导出回归有历史证据 | 不是修复后源码 worker 全矩阵重跑；不冒充后来扩展的 10-cell Edges；source Guards 未验证 |
| WinUI 修复后打包链路合成验收 | 新 packaged EXE + 真正 packaged worker、无源码回退：Core **6/6 cells、7/7 checks**；Edges **10/10 cells**；Guards **11/11 checks**；Selection **5/5 checks**。双协议三任务、授权失效、26-request 计划首段取消、精确引用/返回、跨 21 页选择和原导出独立性均通过；四组自然回收 | Selection 的模型请求使用 OpenAI 兼容协议，不外推 Anthropic Selection 专项；不等于 source Guards、所有 suite × worker 模式组合、真实服务、安装器/干净机器/签名或正式发布验收 |

Provider、Workflow、Contract、AI ViewModel 和 cross-wire 为 Native 全量中的子集，不另行累加；cross-wire 按最终 TRX 中三个来源的 Theory 结果计为 3 项，更正此前 6 项的计数错误。修复后 Native 报告：`artifacts/ai-lifecycle-validation-native/ai-lifecycle-native.trx`。新增 14 个回归结果覆盖实时 worker 守卫、实例替换、失效/过期范围重新准备以及迟到引用错误隔离。旧的 `ai-final-validation-native/ai-final-native.trx` 为修复前 473 项历史基线，其中 AI ViewModel 实际为 21 项（更正先前文档的 20 项）。

2026-11-29 在仓库根目录执行（没有读取真实聊天或调用真实模型服务）：

```powershell
& '.\.venv\Scripts\python.exe' -I -X utf8 -m unittest discover -s tests/PythonWorker.Tests -q
# exit 0；425 passed，0 failed，0 skipped
& '.\.tools\dotnet\dotnet.exe' test tests/NativeApp.Tests/NativeApp.Tests.csproj -c Debug --nologo
# exit 0；487 passed，0 failed，0 skipped
```

完整报告和交接：`artifacts/ai-lifecycle-handoff.md`、`artifacts/ai-python-handoff.md`、`artifacts/ai-packaging-handoff.md`、`artifacts/ai-ui-acceptance-handoff.md`。以下为**修复后新包**报告，均使用合成离线 JSON 和仅监听 `127.0.0.1` 的假服务，不代表真实服务或真实微信：

- 四组 packaged WinUI 原始 `report.json` 保存在当时的本机临时目录；存档摘要与验证边界见 `artifacts/ai-ui-acceptance-handoff.md` 和 `artifacts/ai-lifecycle-handoff.md`，不在文档中写入用户配置目录路径。

四组均核对同一新 DLL、真实 owned packaged worker、无源码回退、自然 app/worker/server 退出、stderr 为空、零活动请求、无强杀或残留进程及剪贴板恢复。Selection 的两条消息在 21 次真实翻页及展示窗口淘汰后仍恰为 2 条 / 53 bytes；原导出仍独立导出当前会话 1,103 条 / 68,507 bytes，不被 AI 选择替换。Core 的原日期/关键词导出回归为 1 条 / 144 bytes。独立生命周期缺陷由确定性 Native 回归复现/验证，不把普通 UI Guards 误称为控制了 Dispatcher 竞态或真实两小时过期。

修复前源码 worker Core 的历史报告保存在当时的本机临时目录；摘要与旧 binary hash 记录在 `artifacts/ai-ui-acceptance-handoff.md`，不覆盖或移植其通过结论。

UI 子代理在报告生成后因 provider 会话 100 轮上限中断，父代理读取已落盘结果并补齐交接；不把该代理错误当作应用测试失败，也不把早期失败报告改判通过。UIA 粘贴/普通 Enter 不等于真实中文 IME，截图/控件边界检查不等于 Narrator、完整 DPI/主题/无障碍矩阵。独立生命周期正确性核查与这些 UI 行为报告分开记录。

**保留的历史 -04 失败证据**：旧隔离包路径为 `artifacts/ai-continuation-publish-20261129-04/微信记忆App/`，UI 证据在 `artifacts/ai-continuation-ui-20261129-04/`，其 `acceptance-summary.json` 明确记录 `overallAccepted:false`。正式 Settings suite 在 `settings-unsaved-api-revokes-consent` 因“Dialog button not unique: 关闭”断言失败、根因未确定并按失败即停；Core、Edges、Guards、Selection 及两协议独立重启测试因此未运行。该轮单独的 close-only 视觉和“关闭后仍保留未保存编辑”检查通过，不改变整体失败结论。该历史 UI 记录中的本机 144-DPI 深色观察仅为单一环境观察，不代表 v0.4.0 完整验收或 DPI/主题矩阵。**不得将 -04 或其历史成功包改写为当前候选通过。**

`artifacts/ai-status-presence-fix-20261130-01/handoff.md` 记录的是测试 harness 对准备状态缺失的八个 AST-imported 反例 RED 及两项 harness 方法 GREEN；它不是产品 UI 验收、v0.4.0 测试计数或发布证据。

历史隔离包 `artifacts/ai-smoke-publish-lifecycle-20261129-01/` 的 packaged worker 报告位于该目录下 `ai-worker-smoke/report.json`：当时记录 `packagedPassed:true`、15/15 stages、52 RPC、自然退出 0、无强杀或残留。其 Native DLL SHA-256 为 `DBD5C3437FF7A292A60F0EFD3F9D6C081735EE6083513F06F2EDCA6E9D4A92C4`；不能仅凭未变的 apphost EXE hash 识别代码。该历史打包仍警告可选 pycparser hidden imports 和 Windows SDK 许可证全文缺口，不是无警告或完整法律合规声明。真实服务/微信/凭据、DPAPI 跨用户/机器迁移、mutable live database tamper、clean machine/installer/signature 和 physical memory erasure 未验证。此包文档是旧构建快照；其本地通过记录不代表当前候选验收或正式分发。

真实 API 验证另需用户明确授权，先用固定虚构聊天及指定端点/模型；同意实现功能不等于同意收费或外发真实聊天。真实微信兼容性也需单独授权，不能由合成测试推断。所有后续记录应分别写明：目标、源码已实现、合成已验证、真实服务已验证、仍未验证。
