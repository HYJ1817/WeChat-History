# 工程改造与性能测量

本记录描述 v0.4.0 发布源码之后的工程改造，不代表已重新发布安装包或完成真实微信验收。审计与比较基线为 `95639ce0850172f32e2fed85f82d72dae1ad682e`。

## 第一阶段：完整性与上下文查询

已修复的行为：

- Markdown / JSON 附件按完整文件名分别管理，跨格式导出不会清理另一份导出的附件。历史共享目录保留兼容投递。
- PDF 对重复公开消息 ID 使用独立渲染身份，保留每条记录的图片页。
- JSON 在存在重复公开 ID 时导出 v2，以独立 `archive_id` 区分记录；唯一 ID 的归档继续导出 v1。Python 与 Native 均支持 v2 往返导入。
- 最终文件发布原子执行不覆盖规则；导出及场景保存的多个应用实例使用跨进程锁协调。
- 投递验证 manifest 的 size / SHA-256，并从复制句柄验证实际字节；不同内容的既有目标文件不覆盖，完全相同的文件允许重试。附件本身尚未引入独立 manifest 摘要。
- Worker 严格校验 JSON 字段、有限数值、Unicode 和整数协议版本；非法 requestId 不再使连接编码崩溃。
- 搜索摘要将 casefold 匹配位置映射回原文，保留 Unicode 展开字符之后的命中。
- AI Markdown 导出按增量文本累计 UTF-8 字节预算，消除逐段重新编码整个已有输出的开销。

上下文查询不再遍历整个会话。目标消息按物理行身份读取；各分片用有界 keyset 查询提供邻居；表结构验证按快照路径、generation、signature 缓存，快照或内容身份变化仍拒绝旧引用。

### 可复现基准

```powershell
.venv\Scripts\python.exe -I -B -X utf8 scripts\Benchmark-ContextQueries.py --rows 500000 --repeats 5 --output artifacts\context-comparison.json
```

脚本仅在私有临时目录创建合成 SQLite，校验数据未被修改后清理。输出路径已存在时拒绝覆盖。基线查询方法从指定 Git ref 提取；基线与当前方法共用当前 reader 依赖，按交替顺序执行并逐项比较结果。统计为中位耗时，不宣称 OS 冷缓存或整款应用性能。

| 合成记录数 | 邻居范围 | 基线中位耗时 | 当前中位耗时 | 倍数 |
|---|---|---:|---:|---:|
| 100,000，4 分片，7 次 | 前后各 0 条 | 288.85 ms | 6.30 ms | 45.8× |
| 100,000，4 分片，7 次 | 前后各 10 条 | 474.51 ms | 14.36 ms | 33.1× |
| 500,000，4 分片，5 次 | 前后各 0 条 | 1,373.37 ms | 5.87 ms | 234.0× |
| 500,000，4 分片，5 次 | 前后各 10 条 | 1,657.83 ms | 7.16 ms | 231.6× |

单独准备并验证表结构耗时分别约 50.65 ms / 210.62 ms，不计入上表的查询方法耗时。50 万条记录、零邻居时，元数据读取从 500,000 行降至 8 行。返回内容、focusIndex 与前后可读标记保持一致。未测量账户连接、解密、图片、真实语音、AI 网络、JSONL IPC 或 WinUI 端到端耗时。

### 验证与已处理失败

- Python 全套：463/463。
- Native 全套：736/736。
- WinUI x64 Debug 编译：0 警告、0 错误。
- 初次新增的长文本预算测试未声明夹具包含的转写授权，已改正测试输入；另一次测试在 PID 文件写入尚未关闭时读取，已改为关闭后原子发布。生产授权校验未放宽。
- 初次验证脚本清理临时目录时被该次构建的共享编译器占用；确认其加载路径归属于该次临时目录后清理，并在最终验证中关闭共享编译。

本地详细日志与原始 JSON 保存在被忽略的 `artifacts/engineering-20261208*` 和 `artifacts/engineering-phase1-verified`；仓库保留可复测脚本和行为回归。

## 第二阶段：有界正文读取与关键词首扫开销

已完成的行为改造：

- 列表与关键词分页可协商 `bodyPreview`：线协议与展示快照中正文 / 转写最多保留前 1,024 个 Unicode scalar，并附完整长度与 UTF-8 文本 SHA-256。匹配、扫描、导出与归档仍始终使用完整正文，不按预览匹配。
- 新增 `get_message_body` 分段正文读取：每次最多 8,192 个 Unicode scalar，只接受 worker 签发的短期 `rowToken`，不接受任何调用方路径或物理定位；切片前重新验证来源 generation、物理行身份与正文哈希，重新导入 / 修订 / 哈希不符即拒绝。
- 修复了原来「离线可导入超过 JSONL 行上限的长消息，却在任何 limit 下都无法分页浏览」的缺口；阅读窗口分段展示，UI 不拼接长期保留完整长文。
- 关键词首扫在为命中行构建完整身份之前，先按与 `casefold()` 字面匹配一致的谓词预过滤；候选数、解码、转换（解压 / XML 解析 / 恢复投影）工作量不变，快照内容与排序与逐条构建路径一致。
- 修复跨分片表结构验证缓存未绑定快照 generation 的问题。

### 可复现基准（与第一阶段同口径，仅合成 SQLite，同机同配置）

```powershell
.venv\Scripts\python.exe -I -B -X utf8 scripts\Benchmark-MessageQueries.py --rows 100000 --conversations 1 --long-every 0 --compress-every 0 --card-percent 0 --media-percent 0 --repeats 5 --no-tracemalloc [--keyword-prefilter] [--body-preview] --cases b3_keyword_first --output <唯一输出路径>
```

| 场景 | 对照中位耗时 | 当前中位耗时 | 结论范围 |
|---|---:|---:|---|
| 100,000 条 / 稀疏命中 1,031 条，首扫 | 4,100.7 ms（--keyword-prefilter 关闭的逐条构建对照） | 1,644.8 ms | 预过滤约 2.5×，仅限该 helper 延迟 |
| 100,000 条 / 零命中，首扫 | 4,539.9 ms | 1,549.2 ms | 同上，约 2.9× |
| 2,000 条 / 全部命中，首扫 | 350.5 ms | 341.4 ms | 稠密命中无净收益也未退化（测量噪声内） |
| 2,000 条含 100 条 32K 字符长正文，快照缓存账本 | 25,734,980 B | 13,064,740 B | `bodyPreview` 降低约 49%；响应字节 74,614 → 11,262 |
| 2,000 条含 500 条 32K 字符长正文 | 关闭预览时 `SEARCH_CACHE_LIMIT` 失败 | 开启预览成功，账本 14,812,556 B | 预览扩大了在 32 MiB 账本内可完整快照的场景，不是放宽预算 |

候选计数、扫描进度、解码与转换次数在对照和预过滤之间完全一致；页内排序 / 身份哈希与生成器 oracle 一致。所有数字都只是 helper 延迟或账本计量，不是端到端 UI 性能；未测量真实微信数据。

### 验证

- Python 全套：470/470。
- Native 全套：746/746。
- WinUI x64 Debug 编译：0 警告、0 错误。
- 修复过程中曾发现 4 个 stdio 端到端旧断言要求“所有候选都构建 wire 字典”；该断言本身就是被优化的开销，已改为按命中数计 7 次并保留候选计数断言。

## 后续阶段

补充：第二阶段已以 [PR #4](https://github.com/HYJ1817/WeChat-History/pull/4) 合并入 main。

### 深页测量缺口已补齐

`--rows 100000 --deep-offset 50000`、其余分布为零、3 次交替中位数（artifact `engineering-phase3-deep50k.json`，passed=true、fixture 未变）：

| 路径 | 中位耗时 | 读取行数口径 |
|---|---:|---|
| legacy 深页 | 1,541.6 ms | 产出 100,000 行、转换 / 解码 100,000 次 |
| B1 无关键词优化 | 403.8 ms | 元数据 100,000 行、仅末页转换 50 次 |
| B2 稳定游标 | 9.9 ms | keyset 204 行、转换 50 次 |

B2 对 legacy 约 156×、对 B1 约 41×，仅为该合成 fixture 的 helper 延迟；B1 自身已有大幅优化且不受本阶段改动影响。

## 第三阶段设计冻结（跨查询复用，未实现）

已排除两条诱人但错误的方向：

1. **SQL 级 LIKE 预过滤不可行**：正文 BLOB 可能压缩，且 Unicode `casefold()` 语义不是 SQLite LIKE；更关键的是压缩行必须解压后才能知道是否匹配，无解。
2. **预过滤跳过 appmsg 解析或媒体投影不可行**：kind 49 的匹配对象是 `canonical_text`（XML 解析后），图片/语音的匹配对象依赖媒体投影与转写缓存；任何跳过都会改变命中语义，属于数据正确性回退。

剩余可行空间是**有界内存投影缓存**：以（分片快照 generation, relative, table, physical_rowid）为键缓存已投影行的预过滤输入；键绑定快照签名使数据变化自动失效；必须计入 A/B3 共用的 32 MiB 查询缓存账本并保持淘汰优先级最低（缓存只加速，不饿死正在进行的查询），因此大结果集自然退化为现有行为。设计风险与账本挤占的量化评估尚未完成，本阶段未写实现代码。

## 第三阶段 A：流式 AI 结果缓冲

已完成的行为改造：

- `AiAssistantViewModel` 不再对每个流式 delta 重建不可变字符串。新组件 `AiDraftTextBuffer` 以 `StringBuilder` 摊还追加；首条 delta 立即上屏，后续 delta 由唯一 100 ms 窗口定时器合并发布，UI 每次重绘只复制一次当前前缀。
- 复制、保存 Markdown、取消、来源失效、配置变化和关闭前，已接受的尾部先完整刷入展示文本；取消后保留的文字仍标注为未完成草稿。定时器回调经代次票据失效，已排队旧回调不能覆盖核验后的最终结果或清空后的界面。
- 核验成功的终态文本始终来自 `outcome.Result.PlainText`（含段落规范化），缓冲只影响流式期间的展示路径。

### 可复现基准（合成 CPU helper，不含 UI 渲染 / IPC / 网络）

```powershell
.tools\dotnet\dotnet.exe run --project scripts\benchmarks\AiDraftBuffer\AiDraftBuffer.csproj -c Release --no-launch-profile -- artifacts\draft-benchmark.json
```

10,000 个 100 UTF-16 字符 delta（合计 1,000,000 字符），手工时钟每 100 个 delta 推进一个 100 ms 窗口，5 次交替中位数；两路径输出 SHA-256 完全一致：

| 路径 | 中位耗时 | 线程累计分配 | 发布次数 |
|---|---:|---:|---:|
| 逐段不可变字符串拼接 | 1,763.8 ms | 10,001,239,776 B | 10,000 |
| 缓冲 + 时间窗合并发布 | 29.0 ms | 105,448,464 B | 101 |

约 60.9× 的 CPU 耗时差异与约 94.8× 的累计分配差异仅反映该 helper；不能推算端到端 UI 帧率或真实模型吞吐。完整字符串快照仍按每个可见刷新复制一次前缀，这是刻意的正确性取舍。

### 验证

- 失败先行：6 个新行为用例在实现前全部失败（复制/保存丢尾、短回答停在首段、四种停止路径丢尾），实现后全部转绿。
- 可控时钟验证：100 ms 窗口内 1,000 个 delta 仅发布一次；非 BMP 字符按 UTF-16 代码单元计数；超预算拒绝追加；已 dispose 的排队回调无法复活文本；过期代次不冲刷新尾部；显式停止保留先前已接受文本。
- Python 全套：470/470。Native 全套：758/758（新增 7 项）。WinUI x64 Debug 编译：0 警告、0 错误。
- 证据目录：`artifacts/engineering-stream-buffer-final`（status/logs/trx）与 `artifacts/engineering-stream-buffer/benchmark-report.json`。

## 跨查询投影缓存：定量预评估后放弃（2026-12-08）

`scripts/Evaluate-ProjectionCache.py` 在 100k 行合成夹具上测量（证据：`artifacts/eval-projectioncache-100k.json`；20k 冒烟 `artifacts/eval-projectioncache-smoke.json`）：

- 单次全量扫描 3,922.8 ms 中 `_row_to_message`（transform，缓存命中唯一能跳过的完整转换）占 2,817.2 ms（**71.8%**）；其中 appmsg 解析 982.3 ms、解码 188.0 ms（均在 transform 内部，不可相加）。SQL 行迭代 503.8 ms 无论如何不能跳过——缓存不改变逐行读取的正确性语义。
- 明文行均值 138.9 UTF-8 字节（p90 161）：32 MiB 账本里 16 MiB 份额仅容约 **49,501 行投影**（含对象固定开销），小于一个 100k 行会话的扫描量。
- **决定性事实：对容量小于扫描量的循环全量扫描，朴素 LRU 重扫命中率为 0**（复用距离恒大于容量；LRU 逐出的恰是下一轮最先需要的行）。冻结设计要求投影缓存"淘汰优先级最低"，正是 LRU 行为——按冻结设计实现的东西在最贵的场景（大结果集重扫）下命中率为零。
- 若改成扫描抵抗保留策略，16 MiB 下理想命中 49.5%、节省 35.5% 扫描延迟；但这推翻冻结设计另行设计，且收益仍依赖合成数据无法测量的真实重扫频率（同一用户多常在缓存未被逐出前重扫同一覆盖范围）。

预注册裁决规则（测量前冻结于脚本内）："16 MiB 下理想节省 ≥ 20% 且容量覆盖扫描量才实现"。容量条件不满足（49,501 < 100,000），裁决**放弃实现**。记录保留：若未来出现真实重扫频率证据，已测得上限是扫描抵抗策略 16 MiB 节省 35.5%、24 MiB 节省 53.3%；任何重启必须先回答驱逐策略与账本挤占问题，而不是直接写代码。

## 后续阶段

1. ~~跨查询投影缓存~~：已量化放弃（见上节）。
2. 按职责合并消息身份、投影与 UI 状态，衡量实际代码减少量。审计口径自有生产代码 21,501 行（当前 22,015）；目前未实现减半，也不以移动 vendor、删除测试或压缩排版计数。
3. 完成 DPI / IME / 可访问性验收。~~正式打包验收~~：已完成（见下节）。真实微信、真实 AI 服务和干净机器另需实测，不能用合成测试代替。

## 正式打包验收（2026-12-08）

产物 `artifacts/publish-20261208/微信记忆App`（1,079 文件 / 675.6 MB）：

- 首次打包被 fail-closed 校验正确拒绝：`core.autocrlf=true` 把 `LICENSES/nuget` 28 个法律文件 LF→CRLF，字节与 provenance 记录不符。修复链：`.gitattributes` `LICENSES/** -text` + 从已验证副本恢复字节（48/48 通过）+ `release_tooling.py check-nuget-licenses` + 回归测试（76/76），PR #7 合并。
- AI 打包 worker 冒烟 15/15 ×2；新增 `scripts/Probe-PackagedMessageBody.py` 验证打包 exe 正文分块协议 **17/17**（多轮 nextOffset 精确还原、篡改 hash/token 拒绝、越界 offset、path 走私、自然退出）。
- 禁带项独立复核零命中；LICENSES 254 文件含 nuspec；FFmpeg sha256 与 BUILD-INFO 字节级一致。
- 已知边界：`-SkipDependencyInstall/-SkipSmokeTest` 继承启动参数，冒烟事后对同一未变产物补跑；干净机器/真实微信/真实 AI 不可替代。
