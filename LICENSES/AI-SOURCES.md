# AI SDK 许可材料来源

记录日期：2026-11-29。仅对应当前项目/本地包可见的固定版本，**不是最新版本查询、最终发布 SBOM 或法律合规结论**。包元数据和上游许可原文分别留存；最终传递依赖与实际发布包仍须复核。SDK 代码许可不替代 API 服务条款。

## 本地包原样复制

| 留存文件 | 缓存来源（相对仓库根） | SHA-256 |
|---|---|---|
| `Anthropic-13.14.0-LICENSE.txt` | `.tools/packages/anthropic/13.14.0/LICENSE` | `7fc343be7ec189b803c1872267cbaf0381b12ffdb22d972b8ea7b21b262ba563` |
| `Anthropic-13.14.0-LICENSE-MIT.txt` | `.tools/packages/anthropic/13.14.0/LICENSE-MIT` | `b96c2d2c933003d118fd2d0796e24cd1ba5fc116d238fad56c95f7df6073eecd` |
| `Anthropic-13.14.0.nuspec` | `.tools/packages/anthropic/13.14.0/anthropic.nuspec` | `9f7d8308cd2aed714b933fb8b9c3424aaed4b56d295356abc3395afc82b76811` |
| `OpenAI-2.15.0.nuspec` | `.tools/packages/openai/2.15.0/openai.nuspec` | `f17fdef592875e9c1bbd58ce7a928a82995f6cfe7dcc83434a8c9af661851967` |
| `ProtectedData-10.0.0.nuspec` | `.tools/packages/system.security.cryptography.protecteddata/10.0.0/system.security.cryptography.protecteddata.nuspec` | `6f2769743da544fc8bcca74ffd58b319185aa24964cd737ad91c08473f159e6c` |
| `ProtectedData-10.0.0-THIRD-PARTY-NOTICES.txt` | `.tools/packages/system.security.cryptography.protecteddata/10.0.0/THIRD-PARTY-NOTICES.TXT` | `6d15e10a101c6bfff2ab4429ed061bf76c456fc4b23ad6b03e0d0f8377148a21` |
| `System.ClientModel-1.16.0.nuspec` | `.tools/packages/system.clientmodel/1.16.0/system.clientmodel.nuspec` | `47d0681f5b0240516beff6162daa4ee1a2cfc975b9e290007179e07fdde98fd2` |

上述 7 份材料在复制时逐字节及 SHA-256 比对缓存一致。保留其中版权、历史许可说明与元数据原文，不改写版本、日期或许可表达式。

Anthropic 当前包 `LICENSE` 为 Apache License 2.0；其 `LICENSE-MIT` 明确保留历史 MIT 适用范围，不能将当前整个包改标为 MIT。

## 从包元数据指定 commit 补取的上游 MIT 全文

OpenAI、System.ClientModel、ProtectedData 的本地包元数据标注 MIT，但缓存未见对应独立 MIT 全文。以下只 GET 该包 `.nuspec` 的 repository commit 上的公开许可文件，不访问模型、API Key 或聊天服务，不跟随 main/latest 推测许可。

| 留存文件 | 原始来源 | 字节数 | SHA-256 |
|---|---|---:|---|
| `OpenAI-2.15.0-upstream/LICENSE.txt` | `https://raw.githubusercontent.com/openai/openai-dotnet/df2ac26b0f466aa022d5418833cdf70d86cfd40a/LICENSE` | 1095 | `5b1ac9960dc46756e316a2962c77fb8cbdee8fa87c9ab1825671235fac6a1f96` |
| `System.ClientModel-1.16.0-upstream/LICENSE.txt` | `https://raw.githubusercontent.com/Azure/azure-sdk-for-net/dcd5b3aadd7fe3ebc73a22408cb514bd18ec3e6f/LICENSE.txt` | 1076 | `9b45236978bb5cd5de992021769e1eeaa79f0116d3b02cf8ba065a1ed603d5fa` |
| `ProtectedData-10.0.0-upstream/LICENSE.txt` | `https://raw.githubusercontent.com/dotnet/dotnet/b0f34d51fccc69fd334253924abd8d6853fad7aa/LICENSE.TXT` | 1115 | `ae48df11a335dc1a615f4f938b69cba73bcf4485c4f97af49b38efb0f216353b` |

下载字节原样保留到每组件新建目录并计算 hash；仅把内容当文本，不执行。OpenAI 上游原文的版权为 2024，包元数据为 2026，分别按来源保留；不擅自统一年份。

## 发布前仍须执行

- 按最终 app `project.assets.json`、发布 `.deps.json` 和实际 DLL/worker 文件重新列举传递依赖，不能把最低依赖声明当最终版本。
- 对其他实际分发组件逐项补齐适用 LICENSE/NOTICE/版权；当前材料不是完整依赖图。
- `Publish.ps1` 现按本次 `project.assets.json`、发布 `.deps.json` 和精确 runtime download 版本收集，不再按固定包名/所有缓存版本收集；同时校验 `LICENSES/nuget/<id>/<version>/SOURCES.json` 的逐文件来源/字节/hash。`collection-report.json` 单列全文缺口，收集不代表法律审计。仍须检查新隔离输出，不能只看退出码。
- 此材料不追认任何既有安装包或便携目录；本轮新隔离打包的实际状态见 `artifacts/ai-packaging-handoff.md`，本地构建不等于分发/上传/发布授权。

## 2026-11-29：按实际解析 AI 依赖闭包补齐

读取 app `obj/project.assets.json` 的 `net10.0-windows10.0.19041.0/win-x64` target，沿 OpenAI / Anthropic / ProtectedData 的实际 dependency ID 闭包，而非最低版本声明，解析 14 个包。材料原文放入各自**新建**的 `nuget/<lowercase-id>/<exact-version>/`；每组件 `SOURCES.json` 及总索引 `AI-RESOLVED-SOURCES.json` 记录原始来源、固定提交、字节、SHA-256；总索引也冻结本次 assets hash。

| 实际解析包 | 版本 | 原文来源 |
|---|---|---|
| OpenAI | 2.15.0 | 上节已有固定提交 MIT 原文/包 nuspec |
| Anthropic | 13.14.0 | 缓存 LICENSE / LICENSE-MIT / nuspec |
| System.ClientModel | 1.16.0 | 上节已有固定提交 MIT 原文/包 nuspec |
| System.Security.Cryptography.ProtectedData | 10.0.0 | 上节已有固定提交 MIT、包 THIRD-PARTY-NOTICES / nuspec |
| Microsoft.Extensions.AI.Abstractions | 10.5.1 | dotnet/extensions commit `2d4d2df0ba38ee9aa0ed363ddab33d7ae7880b6d` 的 LICENSE 与 THIRD-PARTY-NOTICES.TXT |
| Microsoft.Extensions.Configuration.Abstractions / DependencyInjection.Abstractions / Diagnostics.Abstractions / FileProviders.Abstractions / Hosting.Abstractions / Logging.Abstractions / Options / Primitives；System.Memory.Data | 各 10.0.10 | 各包 nuspec/THIRD-PARTY-NOTICES.TXT；各 nuspec 指定 dotnet/dotnet commit `f7d90799ce4ef09a0bb257852a57248d2a8fb8dd` 的 LICENSE.TXT |

共 40 份 LICENSE/NOTICE/nuspec 原样材料，另有 14 份组件来源索引。只 GET 公开固定提交许可/NOTICE，不上传项目文件、聊天或密钥，不在下载目录执行代码。既有三份上游 MIT 证据按原始字节复用；其余分别在每组件新空目录保存，核对来源 commit 和原样 hash。未用别的组件的 MIT 模板替代。

本轮已对本地隔离输出的 `.deps.json` 和 native license collection report 做核对；AI 闭包材料及被收集的来源/hash 记录仍不是完整 SBOM 或法律审计。最终报告位于 `artifacts/ai-smoke-publish-final-c6c903d6f2414f9eb39f22860d916366/native-license-report.json`；它明确保留 `microsoft.windows.sdk.buildtools/10.0.26100.4654`（`published:false`）与 `microsoft.windows.sdk.net.ref/10.0.19041.57`（`published:true`）两个未发现独立许可证全文的条目。元数据中的许可 URL 不冒充已留存的全文；不能把补齐 AI 闭包外推为产品全部许可义务已满足，也不据此宣称可以公开分发。

## 2026-11-30：冻结候选 -04 的复核快照

- 本轮核验的 app assets 为 197476 bytes，SHA-256 `721964045279479bcb01a70f67d820a749e1019fa920e7dcc95d19b69819a4f6`；`net10.0-windows10.0.19041.0/win-x64` 中的 AI 闭包仍为上述 14 个精确版本，40 份原始材料的字节数和 SHA-256 均匹配，未改写原文。
- 对照候选为 `artifacts/ai-continuation-publish-20261129-04/微信记忆App`；其 `WeChat-History.deps.json` 为 47004 bytes / SHA-256 `ced0289fd35dc6f1f0e99c7f25f25ad19b0911ea0e0c98adf77303eb18586d61`，对应 `native-license-report.json` SHA-256 为 `379f260f7bc942ee566a1bbc4ac0ba02567a240aec98a5b68288968a16b2c02e`。
- `AI-RESOLVED-SOURCES.json` schema v2 将本记录明确标为冻结历史候选 `ai-continuation-publish-20261129-04`，状态 `historical_frozen_candidate`、验收 `not_asserted`；2026-11-29 的 assets hash 与原索引 hash 保留在 `history`，旧候选 assets/deps/report 字节标识保留在 `historicalSnapshots`。`candidateSnapshots` 为空；不得把 -04 称为当前 v0.4.0 构建。新 app build 的完整源索引、assets/deps、license report、BUILD-INFO 与 payload 关系由该 build 自己的 `BUILD-INFO.json` / `BUILD-SOURCE-MANIFEST.json` 绑定；避免把生成物哈希反写进源码索引造成自引用。
- 本节记录的 -04 冻结快照当时尚未解决 FFmpeg 对应源码与 NET.Ref 精确版本条款适用性；这是该旧快照的历史状态，不应写成当前材料状态。后续已补齐最小 FFmpeg payload 的来源/许可材料及 Windows SDK NET.Ref 精确包的官方 REDIST 适用依据，分别见 `ffmpeg/SOURCES.json` 与 `microsoft-windows-sdk/SOURCES.json`。FFmpeg 当前 EXE 为 2,855,936 bytes / SHA-256 `bebffbc9d60f02bc6c71dadf3e34edd13f1e802e23a0d7839c3f282599664f2d`；脱敏独立源码 ZIP 为 17,481,689 bytes / SHA-256 `6a6f96238d207ef60c7a8a09e818c35ed0ef3b3fb21a8e414b7c7f18a955de43`，但 ZIP 尚未公开发布、当前候选实际 payload 尚未完成逐件闭包核验，字节可复现性未建立，专利清查与正式法律审查未进行。NET.Ref 的工程再分发依据已有证据但不是法律意见。保留旧 Gyan GPL 候选历史记录，不将其误称当前最小 FFmpeg payload；也不据材料核验宣称发布门禁、整体验收或 Selection 已通过。
