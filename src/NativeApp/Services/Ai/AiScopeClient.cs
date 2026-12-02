using System.Collections.Immutable;
using System.Globalization;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services;

namespace WechatMemory.NativeApp.Services.Ai;

/// <summary>
/// Executes the frozen local AI-scope v1 RPCs. Cancellation is observed between RPCs;
/// a worker request already in flight is drained before its scope is released.
/// </summary>
public sealed class AiScopeClient
{
    public const int PageSize = AiBudgets.MaxRpcPageItems;
    private const int MaxPrepareSteps = 20_000;
    private const int MaxContinuationTokenChars = 4_096;
    private const int MaxFieldChars = 16_384;
    private static readonly UTF8Encoding StrictUtf8 = new(false, true);
    private static readonly Regex HashPattern = new("\\A[0-9a-f]{64}\\z", RegexOptions.CultureInvariant | RegexOptions.Compiled);

    public async Task<AiScopeSnapshot> PrepareScopeAsync(
        IWorkerRequestClient worker,
        AiScopeRequest request,
        CancellationToken cancellationToken = default)
    {
        ArgumentNullException.ThrowIfNull(worker);
        ArgumentNullException.ThrowIfNull(request);
        ValidateRequest(request);
        cancellationToken.ThrowIfCancellationRequested();

        string? prepareId = null;
        string? scopeId = null;
        try
        {
            var response = await RequestAsync(worker, "prepare_ai_scope", InitialPayload(request)).ConfigureAwait(false);
            var step = ParsePrepareStep(response, request, expectedPrepareId: null, previousProcessed: -1);
            prepareId = step.PrepareId;
            if (step.Manifest is not null) scopeId = step.Manifest.ScopeId;
            int processed = step.ProcessedMessages;
            var seenTokens = new HashSet<string>(StringComparer.Ordinal);
            int steps = 1;

            while (step.Status == PrepareStatus.Preparing)
            {
                cancellationToken.ThrowIfCancellationRequested();
                if (++steps > MaxPrepareSteps)
                    throw BudgetError("本地范围准备步骤超过安全上限，请缩小范围后重试。");
                if (!seenTokens.Add(step.ContinuationToken!))
                    throw ProtocolError("本地范围续读位置重复，无法证明范围完整。");

                // Do not pass cancellation as the worker timeout. Drain this bounded RPC first.
                response = await RequestAsync(worker, "prepare_ai_scope", new
                {
                    source = request.Source,
                    sourceSessionId = request.SourceSessionId,
                    prepareId,
                    continuationToken = step.ContinuationToken,
                }).ConfigureAwait(false);
                // Parse the drained response even if cancellation arrived during the RPC so we can
                // release the exact ready scope rather than guessing whether preparation completed.
                var nextStep = ParsePrepareStep(response, request, prepareId, processed);
                if (nextStep.ProcessedMessages < processed)
                    throw ProtocolError("本地范围准备进度发生回退。");
                if (nextStep.Status == PrepareStatus.Preparing && nextStep.ProcessedMessages == processed)
                    throw ProtocolError("本地范围准备没有前进。");
                step = nextStep;
                if (step.Manifest is not null) scopeId = step.Manifest.ScopeId;
                processed = step.ProcessedMessages;
                cancellationToken.ThrowIfCancellationRequested();
            }

            cancellationToken.ThrowIfCancellationRequested();
            var manifest = step.Manifest!;
            scopeId = manifest.ScopeId;
            if (manifest.TotalMessages != processed)
                throw ProtocolError("准备进度与冻结范围消息数不一致。");
            var fragments = await ReadAllFragmentsAsync(worker, request, manifest, cancellationToken).ConfigureAwait(false);
            cancellationToken.ThrowIfCancellationRequested();
            return new AiScopeSnapshot(manifest, fragments);
        }
        catch (Exception error)
        {
            // The triggering local RPC has completed before this cleanup runs. Never kill the shared worker.
            if (scopeId is not null)
                await TryReleaseAsync(worker, request.Source, request.SourceSessionId, scopeId, isScope: true).ConfigureAwait(false);
            else if (prepareId is not null)
                await TryReleaseAsync(worker, request.Source, request.SourceSessionId, prepareId, isScope: false).ConfigureAwait(false);
            if (error is OperationCanceledException) throw;
            if (error is WorkerException safe && IsSafeAiCode(safe.Code)) throw safe;
            throw ProtocolError("本地 AI 范围准备或读取失败；未提供任何数据给模型。", error);
        }
    }

    public async Task ReleaseScopeAsync(
        IWorkerRequestClient worker, string source, string sourceSessionId, string scopeId)
    {
        ValidateSource(source, sourceSessionId);
        ValidateOpaqueId(scopeId, "scopeId");
        await ReleaseAsync(worker, source, sourceSessionId, scopeId, isScope: true).ConfigureAwait(false);
    }

    public async Task ReleasePreparationAsync(
        IWorkerRequestClient worker, string source, string sourceSessionId, string prepareId)
    {
        ValidateSource(source, sourceSessionId);
        ValidateOpaqueId(prepareId, "prepareId");
        await ReleaseAsync(worker, source, sourceSessionId, prepareId, isScope: false).ConfigureAwait(false);
    }

    /// <summary>Fetches exact scope members for a provider sub-request and rejects any dropped or substituted fragment.</summary>
    public async Task<IReadOnlyList<AiMessageFragment>> GetEvidenceAsync(
        IWorkerRequestClient worker,
        AiScopeSnapshot scope,
        IReadOnlyCollection<string> refIds,
        CancellationToken cancellationToken = default)
    {
        ArgumentNullException.ThrowIfNull(worker);
        ArgumentNullException.ThrowIfNull(scope);
        ArgumentNullException.ThrowIfNull(refIds);
        if (refIds.Count is < 1 or > AiBudgets.MaxCandidates)
            throw new WorkerException(AiErrorCodes.BudgetExceeded, "本次引用证据数量超出安全上限。");
        var wanted = refIds.ToArray();
        if (wanted.Any(string.IsNullOrWhiteSpace) || wanted.Distinct(StringComparer.Ordinal).Count() != wanted.Length)
            throw new WorkerException(AiErrorCodes.InvalidReference, "请求的引用证据无效。");
        var memberSet = scope.RefIds.ToHashSet(StringComparer.Ordinal);
        if (wanted.Any(id => !memberSet.Contains(id)))
            throw new WorkerException(AiErrorCodes.InvalidReference, "请求的引用不属于当前冻结范围。");

        string source = scope.Manifest.Source;
        string sourceSessionId = scope.Manifest.SourceSessionId;
        string scopeId = scope.Manifest.ScopeId;
        var wantedSet = wanted.ToHashSet(StringComparer.Ordinal);
        var expected = scope.Fragments.Where(fragment => wantedSet.Contains(fragment.RefId)).ToArray();
        if (expected.Length > AiBudgets.MaxTotalFragments)
            throw BudgetError("引用证据分片数量超出安全上限。");

        // The frozen request limits a page envelope, not the complete evidence set. Split refIds
        // into bounded batches and compare each returned page against the already-frozen fragments.
        foreach (var refBatch in wanted.Chunk(PageSize))
        {
            cancellationToken.ThrowIfCancellationRequested();
            var batchSet = refBatch.ToHashSet(StringComparer.Ordinal);
            var expectedBatch = expected.Where(fragment => batchSet.Contains(fragment.RefId)).ToArray();
            int matched = 0;
            var seenCursors = new HashSet<string>(StringComparer.Ordinal);
            string? cursor = null;
            while (true)
            {
                cancellationToken.ThrowIfCancellationRequested();
                object payload = cursor is null
                    ? new { source, sourceSessionId, scopeId, refIds = refBatch, limit = PageSize }
                    : new { source, sourceSessionId, scopeId, refIds = refBatch, limit = PageSize, cursor };
                var response = await RequestAsync(worker, "get_ai_scope_page", payload).ConfigureAwait(false);
                cancellationToken.ThrowIfCancellationRequested();
                var page = ParseScopePage(response, scopeId, sourceSessionId, scope.Manifest.IncludeTranscripts);
                if (page.Items.Length > PageSize || matched + page.Items.Length > expectedBatch.Length)
                    throw BudgetError("引用证据分页超出冻结清单或安全上限。");
                foreach (var item in page.Items)
                {
                    if (matched >= expectedBatch.Length || item != expectedBatch[matched])
                        throw ProtocolError("工作进程返回的引用证据与冻结范围不一致。");
                    matched++;
                }
                if (page.NextCursor is null) break;
                if (page.NextCursor.Length > MaxContinuationTokenChars || !seenCursors.Add(page.NextCursor))
                    throw ProtocolError("引用证据分页游标重复或格式错误。");
                if (page.Items.Length == 0)
                    throw ProtocolError("引用证据分页没有前进。");
                cursor = page.NextCursor;
            }
            if (matched != expectedBatch.Length)
                throw ProtocolError("工作进程遗漏了本次请求的部分引用证据。");
        }
        return Array.AsReadOnly(expected);
    }

    public async Task<AiCitationContext> GetMessageContextAsync(
        IWorkerRequestClient worker,
        AiScopeSnapshot scope,
        string refId,
        int before = 20,
        int after = 20,
        CancellationToken cancellationToken = default)
    {
        ArgumentNullException.ThrowIfNull(worker);
        ArgumentNullException.ThrowIfNull(scope);
        ValidateContextRadius(before, nameof(before));
        ValidateContextRadius(after, nameof(after));
        if (!scope.RefIds.Contains(refId, StringComparer.Ordinal))
            throw new WorkerException(AiErrorCodes.InvalidReference, "此引用不属于当前冻结范围。");
        cancellationToken.ThrowIfCancellationRequested();
        var manifest = scope.Manifest;
        var response = await RequestAsync(worker, "get_ai_message_context", new
        {
            source = manifest.Source,
            sourceSessionId = manifest.SourceSessionId,
            scopeId = manifest.ScopeId,
            refId,
            before,
            after,
        }).ConfigureAwait(false);
        cancellationToken.ThrowIfCancellationRequested();
        return ParseCitationContext(response, scope, refId, before, after);
    }

    /// <summary>Fails closed when required AI capabilities are absent on either the worker or selected source.</summary>
    public static void EnsureCapabilities(IEnumerable<string> globalCapabilities, IEnumerable<string>? sourceCapabilities)
    {
        ArgumentNullException.ThrowIfNull(globalCapabilities);
        var global = globalCapabilities.ToHashSet(StringComparer.Ordinal);
        if (!global.Contains("ai_scope_v1") || !global.Contains("message_row_refs_v1"))
            throw new WorkerException(AiErrorCodes.ScopeUnsupported, "当前工作进程不支持安全的 AI 范围与消息引用能力。");
        if (sourceCapabilities is not null)
        {
            var source = sourceCapabilities.ToHashSet(StringComparer.Ordinal);
            if (!source.Contains("ai_scope_v1") || !source.Contains("message_row_refs_v1"))
                throw new WorkerException(AiErrorCodes.ScopeUnsupported, "当前数据源不支持完整 AI 范围或可信消息选择。");
        }
    }

    private async Task<IReadOnlyList<AiMessageFragment>> ReadAllFragmentsAsync(
        IWorkerRequestClient worker, AiScopeRequest request, AiScopeManifest manifest,
        CancellationToken cancellationToken)
    {
        var fragments = new List<AiMessageFragment>(Math.Min(manifest.TotalFragments, 100_000));
        var seenCursors = new HashSet<string>(StringComparer.Ordinal);
        string? cursor = null;
        long contentBytes = 0;
        using var hash = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
        int distinctMessages = 0;
        string? activeRef = null;
        int activeCount = 0;
        int activeNextIndex = 0;

        while (true)
        {
            cancellationToken.ThrowIfCancellationRequested();
            object payload = new
            {
                source = request.Source,
                sourceSessionId = request.SourceSessionId,
                scopeId = manifest.ScopeId,
                cursor,
                limit = PageSize,
            };
            var response = await RequestAsync(worker, "get_ai_scope_page", payload).ConfigureAwait(false);
            cancellationToken.ThrowIfCancellationRequested();
            var page = ParseScopePage(response, manifest.ScopeId, manifest.SourceSessionId, manifest.IncludeTranscripts);
            if (page.Items.Length > PageSize || fragments.Count + page.Items.Length > manifest.TotalFragments ||
                fragments.Count + page.Items.Length > AiBudgets.MaxTotalFragments)
                throw BudgetError("AI 范围分页数量超出冻结清单或安全上限。");
            if (page.Items.Length == 0 && page.NextCursor is not null)
                throw ProtocolError("AI 范围分页没有前进。");

            foreach (var fragment in page.Items)
            {
                cancellationToken.ThrowIfCancellationRequested();
                if (string.IsNullOrEmpty(activeRef) || !string.Equals(activeRef, fragment.RefId, StringComparison.Ordinal))
                {
                    if (activeRef is not null && activeNextIndex != activeCount)
                        throw ProtocolError("AI 消息分片缺失或顺序不连续。");
                    distinctMessages++;
                    if (distinctMessages > manifest.TotalMessages ||
                        !string.Equals(fragment.RefId, FormatRefId(distinctMessages), StringComparison.Ordinal))
                        throw ProtocolError("AI 引用编号不连续或消息顺序不正确。");
                    activeRef = fragment.RefId;
                    activeCount = fragment.FragmentCount;
                    activeNextIndex = 0;
                }
                if (fragment.FragmentCount != activeCount || fragment.FragmentIndex != activeNextIndex)
                    throw ProtocolError("AI 消息分片数量或顺序不一致。");
                activeNextIndex++;

                byte[] content = GetUtf8(fragment.Content);
                byte[] transcript = GetUtf8(fragment.Transcript ?? "");
                checked { contentBytes += (long)content.Length + transcript.Length; }
                if (contentBytes > AiBudgets.MaxScopeTextBytes)
                    throw BudgetError("AI 范围正文超过 16 MiB，未将部分内容当作完整范围处理。");
                AppendCanonicalFragment(hash, fragment, content);
                fragments.Add(fragment);
            }

            if (page.NextCursor is null) break;
            if (page.NextCursor.Length > MaxContinuationTokenChars || !seenCursors.Add(page.NextCursor))
                throw ProtocolError("AI 范围分页游标重复或格式错误。");
            cursor = page.NextCursor;
        }

        if (activeRef is not null && activeNextIndex != activeCount)
            throw ProtocolError("AI 最后一条消息的分片不完整。");
        if (fragments.Count != manifest.TotalFragments || distinctMessages != manifest.TotalMessages || contentBytes != manifest.TextBytes)
            throw ProtocolError("AI 范围消息数、分片数或 UTF-8 字节数与冻结清单不符。");
        string actualHash = Convert.ToHexStringLower(hash.GetHashAndReset());
        if (!CryptographicOperations.FixedTimeEquals(Encoding.ASCII.GetBytes(actualHash), Encoding.ASCII.GetBytes(manifest.ScopeHash)))
            throw ProtocolError("AI 范围摘要与冻结清单不符。");
        if (manifest.TotalMessages == 0 && manifest.TotalFragments != 0 || manifest.TotalMessages > 0 && manifest.TotalFragments < manifest.TotalMessages)
            throw ProtocolError("空范围或消息分片数量不一致。");
        return fragments.AsReadOnly();
    }

    private static void AppendCanonicalFragment(IncrementalHash hash, AiMessageFragment fragment, byte[] content)
    {
        byte[] canonical;
        try
        {
            string text = string.Concat(
                fragment.RefId, "\n",
                fragment.FragmentIndex.ToString(CultureInfo.InvariantCulture), "\n",
                fragment.FragmentCount.ToString(CultureInfo.InvariantCulture), "\n",
                fragment.Sender, "\n",
                fragment.Timestamp, "\n",
                fragment.Kind, "\n",
                fragment.Content, "\n",
                fragment.Transcript ?? "");
            canonical = GetUtf8(text);
        }
        catch (EncoderFallbackException e) { throw ProtocolError("AI 范围包含无效 Unicode 文本。", e); }
        hash.AppendData(Encoding.ASCII.GetBytes(canonical.Length.ToString(CultureInfo.InvariantCulture) + ":"));
        hash.AppendData(canonical);
    }

    private static AiScopePage ParseScopePage(JsonElement response, string expectedScopeId, string expectedSession, bool includeTranscripts)
    {
        ValidateObject(response, ["scopeId", "sourceSessionId", "items", "nextCursor"], []);
        if (Encoding.UTF8.GetByteCount(response.GetRawText()) > AiBudgets.MaxRpcPageBytes ||
            !Text(response, "scopeId", out var scopeId, MaxFieldChars) ||
            !Text(response, "sourceSessionId", out var sourceSessionId, MaxFieldChars) ||
            !response.TryGetProperty("items", out var array) || array.ValueKind != JsonValueKind.Array ||
            !response.TryGetProperty("nextCursor", out var cursorElement))
            throw ProtocolError("AI 范围分页格式不正确或超出 512 KiB。");
        if (!string.Equals(scopeId, expectedScopeId, StringComparison.Ordinal) ||
            !string.Equals(sourceSessionId, expectedSession, StringComparison.Ordinal))
            throw ProtocolError("AI 范围分页与当前冻结范围或数据源不匹配。");
        string? cursor = ParseNullableText(cursorElement, "nextCursor", MaxContinuationTokenChars);
        var items = new List<AiMessageFragment>(array.GetArrayLength());
        if (array.GetArrayLength() > PageSize) throw BudgetError("AI 范围分页超过 100 个分片。");
        foreach (var item in array.EnumerateArray()) items.Add(ParseFragment(item, includeTranscripts));
        return new AiScopePage(items.ToArray(), cursor);
    }

    private static AiMessageFragment ParseFragment(JsonElement element, bool includeTranscripts)
    {
        ValidateObject(element,
            ["refId", "fragmentIndex", "fragmentCount", "sender", "timestamp", "kind", "content"],
            ["transcript"]);
        if (!Text(element, "refId", out var refId, 32) || !Regex.IsMatch(refId, "\\AM[0-9]{6,}\\z", RegexOptions.CultureInvariant) ||
            !Integer(element, "fragmentIndex", out int fragmentIndex) || fragmentIndex < 0 ||
            !Integer(element, "fragmentCount", out int fragmentCount) || fragmentCount < 1 || fragmentCount > AiBudgets.MaxTotalFragments ||
            fragmentIndex >= fragmentCount ||
            !TextAllowEmpty(element, "sender", out var sender, MaxFieldChars) ||
            !Text(element, "timestamp", out var timestamp, 128) || !IsUtcTimestamp(timestamp) ||
            !Text(element, "kind", out var kind, 128) ||
            !TextAllowEmpty(element, "content", out var content, AiBudgets.MaxScopeTextBytes) ||
            !TryReadOptionalNullableText(element, "transcript", AiBudgets.MaxScopeTextBytes, out var transcript))
            throw ProtocolError("AI 范围包含格式不正确的消息分片。");
        if (!includeTranscripts && transcript is not null)
            throw ProtocolError("未获准包含转写的 AI 范围却返回了转写。");
        try
        {
            _ = GetUtf8(content);
            if (transcript is not null) _ = GetUtf8(transcript);
            _ = GetUtf8(sender);
            _ = GetUtf8(kind);
        }
        catch (EncoderFallbackException e) { throw ProtocolError("AI 范围包含无效 Unicode 文本。", e); }
        return new AiMessageFragment(refId, fragmentIndex, fragmentCount, sender, timestamp, kind, content, transcript);
    }

    private static PrepareStep ParsePrepareStep(JsonElement response, AiScopeRequest request, string? expectedPrepareId, int previousProcessed)
    {
        if (response.ValueKind != JsonValueKind.Object || !Text(response, "status", out var status, 16) ||
            !Text(response, "prepareId", out var prepareId, MaxFieldChars) ||
            expectedPrepareId is not null && !string.Equals(expectedPrepareId, prepareId, StringComparison.Ordinal))
            throw ProtocolError("AI 范围准备响应格式或身份不正确。");

        if (status == "preparing")
        {
            ValidateObject(response, ["status", "prepareId", "continuationToken", "processedMessages"], []);
            if (!Text(response, "continuationToken", out var continuationToken, MaxContinuationTokenChars) ||
                !Integer(response, "processedMessages", out int processed) || processed < 0 || processed > AiBudgets.MaxCandidates ||
                previousProcessed >= 0 && processed < previousProcessed)
                throw ProtocolError("AI 范围准备进度格式不正确。");
            return new PrepareStep(PrepareStatus.Preparing, prepareId, continuationToken, processed, null);
        }

        if (status != "ready") throw ProtocolError("AI 范围准备返回了未知状态。");
        ValidateObject(response, ["status", "prepareId", "manifest"], []);
        if (!response.TryGetProperty("manifest", out var manifestElement)) throw ProtocolError("AI 范围清单缺失。");
        var manifest = ParseManifest(manifestElement);
        ValidateManifestAgainstRequest(manifest, request);
        return new PrepareStep(PrepareStatus.Ready, prepareId, null, manifest.TotalMessages, manifest);
    }

    private static AiScopeManifest ParseManifest(JsonElement element)
    {
        ValidateObject(element,
            ["scopeId", "sourceSessionId", "source", "conversation", "mode", "startDate", "endDate", "totalMessages", "totalFragments", "textBytes", "scopeHash", "rangeComplete", "coverage", "createdAt", "expiresAt", "includeTranscripts"], []);
        if (!Text(element, "scopeId", out var scopeId, MaxFieldChars) ||
            !Text(element, "sourceSessionId", out var sourceSessionId, MaxFieldChars) ||
            !Text(element, "source", out var source, 32) ||
            !element.TryGetProperty("conversation", out var conversationElement) ||
            !Text(element, "mode", out var modeText, 32) ||
            !element.TryGetProperty("startDate", out var startElement) ||
            !element.TryGetProperty("endDate", out var endElement) ||
            !Integer(element, "totalMessages", out int totalMessages) || totalMessages < 0 || totalMessages > AiBudgets.MaxCandidates ||
            !Integer(element, "totalFragments", out int totalFragments) || totalFragments < 0 || totalFragments > AiBudgets.MaxTotalFragments ||
            !Long(element, "textBytes", out long textBytes) || textBytes < 0 || textBytes > AiBudgets.MaxScopeTextBytes ||
            !Text(element, "scopeHash", out var scopeHash, 64) || !HashPattern.IsMatch(scopeHash) ||
            !Boolean(element, "rangeComplete", out bool rangeComplete) || !rangeComplete ||
            !element.TryGetProperty("coverage", out var coverageElement) ||
            !Text(element, "createdAt", out var createdText, 128) ||
            !Text(element, "expiresAt", out var expiresText, 128) ||
            !Boolean(element, "includeTranscripts", out bool includeTranscripts))
            throw ProtocolError("AI 冻结范围清单字段缺失、格式错误或超出预算。");
        AiScopeMode mode = modeText switch
        {
            "conversation" => AiScopeMode.Conversation,
            "selection" => AiScopeMode.Selection,
            _ => throw ProtocolError("AI 冻结范围模式不正确。"),
        };
        string? startDate = ParseNullableText(startElement, "startDate", 10);
        string? endDate = ParseNullableText(endElement, "endDate", 10);
        ValidateDates(startDate, endDate, selection: mode == AiScopeMode.Selection);
        var conversation = ParseConversationIdentity(conversationElement);
        var coverage = ParseCoverage(coverageElement, totalMessages);
        if (!IsUtcTimestamp(createdText) || !IsUtcTimestamp(expiresText) ||
            !DateTimeOffset.TryParse(createdText, CultureInfo.InvariantCulture, DateTimeStyles.RoundtripKind, out var createdAt) ||
            !DateTimeOffset.TryParse(expiresText, CultureInfo.InvariantCulture, DateTimeStyles.RoundtripKind, out var expiresAt) ||
            expiresAt <= createdAt || expiresAt - createdAt > AiBudgets.ScopeLifetime)
            throw ProtocolError("AI 冻结范围有效期或时间戳不正确。");
        if (expiresAt <= DateTimeOffset.UtcNow) throw new WorkerException(AiErrorCodes.ScopeExpired, "AI 范围已过期，请重新准备。");
        if (totalMessages == 0 && (totalFragments != 0 || textBytes != 0) || totalMessages > 0 && totalFragments < totalMessages)
            throw ProtocolError("AI 冻结范围消息、分片或正文数量不一致。");

        return new AiScopeManifest(scopeId, sourceSessionId, source, conversation, mode, startDate, endDate,
            totalMessages, totalFragments, textBytes, scopeHash, rangeComplete, coverage,
            createdAt.ToUniversalTime(), expiresAt.ToUniversalTime(), includeTranscripts);
    }

    private static AiConversationIdentity ParseConversationIdentity(JsonElement element)
    {
        ValidateObject(element, ["id", "title", "kind"], []);
        if (!Text(element, "id", out var id, MaxFieldChars) ||
            !TextAllowEmpty(element, "title", out var title, MaxFieldChars) ||
            !Text(element, "kind", out var kind, 128))
            throw ProtocolError("AI 范围会话身份格式不正确。");
        return new AiConversationIdentity(id, title, kind);
    }

    private static AiConversationIdentity ParseContextConversationIdentity(JsonElement element)
    {
        ValidateObject(element, ["id", "title", "kind"], ["messageCount", "countKnown"]);
        if (!Text(element, "id", out var id, MaxFieldChars) ||
            !TextAllowEmpty(element, "title", out var title, MaxFieldChars) ||
            !Text(element, "kind", out var kind, 128) ||
            element.TryGetProperty("messageCount", out _) && (!Integer(element, "messageCount", out int count) || count < 0) ||
            element.TryGetProperty("countKnown", out _) && !Boolean(element, "countKnown", out _))
            throw ProtocolError("AI 原文上下文会话身份格式不正确。");
        return new AiConversationIdentity(id, title, kind);
    }

    private static AiCoverage ParseCoverage(JsonElement element, int totalMessages)
    {
        ValidateObject(element, ["complete", "partialMessages", "warnings"], []);
        if (!Boolean(element, "complete", out bool complete) ||
            !Integer(element, "partialMessages", out int partial) || partial < 0 || partial > totalMessages ||
            !element.TryGetProperty("warnings", out var warnings) || warnings.ValueKind != JsonValueKind.Array ||
            complete != (partial == 0) || warnings.GetArrayLength() > 256)
            throw ProtocolError("AI 覆盖状态格式不正确。");
        var entries = new List<string>(warnings.GetArrayLength());
        foreach (var item in warnings.EnumerateArray())
        {
            if (item.ValueKind != JsonValueKind.String || (item.GetString()?.Length ?? 0) > 2_048)
                throw ProtocolError("AI 覆盖警告格式不正确。");
            entries.Add(item.GetString() ?? "");
        }
        return AiCoverage.Create(complete, partial, entries);
    }

    private static void ValidateManifestAgainstRequest(AiScopeManifest manifest, AiScopeRequest request)
    {
        if (!string.Equals(manifest.Source, request.Source, StringComparison.Ordinal) ||
            !string.Equals(manifest.SourceSessionId, request.SourceSessionId, StringComparison.Ordinal) ||
            !string.Equals(manifest.Conversation.Id, request.ConversationId, StringComparison.Ordinal) ||
            manifest.Mode != request.Mode || manifest.StartDate != request.StartDate || manifest.EndDate != request.EndDate ||
            manifest.IncludeTranscripts != request.IncludeTranscripts)
            throw ProtocolError("AI 冻结范围与用户选择的会话、日期或转写设置不匹配。");
    }

    private static AiCitationContext ParseCitationContext(
        JsonElement response, AiScopeSnapshot scope, string refId, int before, int after)
    {
        ValidateObject(response,
            ["scopeId", "sourceSessionId", "refId", "conversation", "items", "focusIndex", "hasEarlier", "hasLater"], []);
        if (Encoding.UTF8.GetByteCount(response.GetRawText()) > AiBudgets.MaxRpcPageBytes ||
            !Text(response, "scopeId", out var scopeId, MaxFieldChars) ||
            !Text(response, "sourceSessionId", out var sourceSessionId, MaxFieldChars) ||
            !Text(response, "refId", out var returnedRef, 32) ||
            !response.TryGetProperty("conversation", out var conversationElement) ||
            !response.TryGetProperty("items", out var itemsElement) || itemsElement.ValueKind != JsonValueKind.Array ||
            !Integer(response, "focusIndex", out int focusIndex) ||
            !Boolean(response, "hasEarlier", out bool hasEarlier) || !Boolean(response, "hasLater", out bool hasLater))
            throw ProtocolError("AI 原文上下文响应格式不正确。");
        if (!string.Equals(scopeId, scope.Manifest.ScopeId, StringComparison.Ordinal) ||
            !string.Equals(sourceSessionId, scope.Manifest.SourceSessionId, StringComparison.Ordinal) ||
            !string.Equals(returnedRef, refId, StringComparison.Ordinal))
            throw new WorkerException(AiErrorCodes.InvalidReference, "原文上下文与当前引用不匹配。");
        if (itemsElement.GetArrayLength() < 1 || itemsElement.GetArrayLength() > before + after + 1 ||
            focusIndex < 0 || focusIndex >= itemsElement.GetArrayLength() || focusIndex > before ||
            itemsElement.GetArrayLength() - focusIndex - 1 > after)
            throw ProtocolError("AI 原文上下文超出请求的邻居范围。");

        var conversation = ParseContextConversationIdentity(conversationElement);
        if (!string.Equals(conversation.Id, scope.Manifest.Conversation.Id, StringComparison.Ordinal) ||
            !string.Equals(conversation.Kind, scope.Manifest.Conversation.Kind, StringComparison.Ordinal))
            throw new WorkerException(AiErrorCodes.InvalidReference, "原文上下文不属于当前 AI 会话。");
        var contextMessages = ImmutableArray.CreateBuilder<AiContextMessage>(itemsElement.GetArrayLength());
        foreach (var item in itemsElement.EnumerateArray()) contextMessages.Add(ParseContextMessage(item));
        var focused = contextMessages[focusIndex];
        var frozenFragments = scope.GetFragments(refId);
        if (frozenFragments.IsEmpty ||
            !string.Equals(focused.Sender, frozenFragments[0].Sender, StringComparison.Ordinal) ||
            !string.Equals(focused.Timestamp, frozenFragments[0].Timestamp, StringComparison.Ordinal) ||
            !string.Equals(focused.Kind, frozenFragments[0].Kind, StringComparison.Ordinal) ||
            !string.Equals(focused.Content, string.Concat(frozenFragments.Select(fragment => fragment.Content)), StringComparison.Ordinal) ||
            scope.Manifest.IncludeTranscripts && !string.Equals(focused.Transcript ?? "", string.Concat(frozenFragments.Select(fragment => fragment.Transcript ?? "")), StringComparison.Ordinal))
            throw new WorkerException(AiErrorCodes.InvalidReference, "原消息已变化或与冻结范围不一致，不能导航到近似记录。");
        return new AiCitationContext(scopeId, sourceSessionId, refId, conversation,
            contextMessages.MoveToImmutable(), focusIndex, hasEarlier, hasLater);
    }

    private static AiContextMessage ParseContextMessage(JsonElement element)
    {
        ValidateObject(element,
            ["id", "sender", "timestamp", "content", "kind"],
            ["transcript", "isOutgoing", "durationMs", "displayKind", "replyTo", "quoteSummary", "quoteSender", "forwardItems", "parseStatus", "truncated", "omittedCount"]);
        if (!Text(element, "id", out var id, MaxFieldChars) ||
            !TextAllowEmpty(element, "sender", out var sender, MaxFieldChars) ||
            !Text(element, "timestamp", out var timestamp, 128) || !IsUtcTimestamp(timestamp) ||
            !Text(element, "kind", out var kind, 128) ||
            !TextAllowEmpty(element, "content", out var content, AiBudgets.MaxScopeTextBytes) ||
            !TryReadOptionalNullableText(element, "transcript", AiBudgets.MaxScopeTextBytes, out var transcript) ||
            element.TryGetProperty("isOutgoing", out _) && !Boolean(element, "isOutgoing", out _) ||
            element.TryGetProperty("durationMs", out _) && (!Integer(element, "durationMs", out int duration) || duration < 0))
            throw ProtocolError("AI 原文上下文包含格式错误的消息。");
        try { _ = MessageProjectionReader.Read(element, new ChatMessage(id, sender, timestamp, content, kind, Transcript: transcript)); }
        catch { throw ProtocolError("AI 原文上下文包含无效的消息展示字段。"); }
        return new AiContextMessage(id, sender, timestamp, kind, content, transcript);
    }

    private static object InitialPayload(AiScopeRequest request) => request.Mode switch
    {
        AiScopeMode.Conversation => new
        {
            source = request.Source,
            sourceSessionId = request.SourceSessionId,
            conversationId = request.ConversationId,
            mode = "conversation",
            startDate = request.StartDate,
            endDate = request.EndDate,
            includeTranscripts = request.IncludeTranscripts,
        },
        AiScopeMode.Selection => new
        {
            source = request.Source,
            sourceSessionId = request.SourceSessionId,
            conversationId = request.ConversationId,
            mode = "selection",
            startDate = (string?)null,
            endDate = (string?)null,
            rowTokens = request.RowTokens,
            includeTranscripts = request.IncludeTranscripts,
        },
        _ => throw new WorkerException(AiErrorCodes.ScopeProtocolError, "AI 范围模式无效。"),
    };

    private static void ValidateRequest(AiScopeRequest request)
    {
        ValidateSource(request.Source, request.SourceSessionId);
        ValidateOpaqueId(request.ConversationId, "conversationId");
        if (!Enum.IsDefined(request.Mode)) throw new WorkerException(AiErrorCodes.ScopeProtocolError, "AI 范围模式无效。");
        if (request.Mode == AiScopeMode.Conversation)
        {
            if (!request.RowTokens.IsDefaultOrEmpty) throw new WorkerException(AiErrorCodes.ScopeProtocolError, "会话日期范围不能夹带选中消息 token。");
            ValidateDates(request.StartDate, request.EndDate, selection: false);
        }
        else
        {
            if (request.StartDate is not null || request.EndDate is not null || request.RowTokens.IsDefaultOrEmpty ||
                request.RowTokens.Length > AiBudgets.MaxSelectionTokens ||
                request.RowTokens.Any(string.IsNullOrWhiteSpace) ||
                request.RowTokens.Distinct(StringComparer.Ordinal).Count() != request.RowTokens.Length)
                throw new WorkerException(AiErrorCodes.InvalidReference, "选中消息范围为空、重复或已超出上限，请重新选择。");
            long tokenChars = 0;
            foreach (string token in request.RowTokens)
            {
                ValidateOpaqueId(token, "rowToken");
                tokenChars += token.Length + 4L; // include quotes and comma in the lower-bound request estimate
                if (tokenChars > AiBudgets.MaxRpcPageBytes)
                    throw BudgetError("选中消息引用超过本地 RPC 请求预算，请缩小选区后重试。");
            }
        }
    }

    private static void ValidateDates(string? startDate, string? endDate, bool selection)
    {
        if (selection && (startDate is not null || endDate is not null))
            throw ProtocolError("选中消息范围不能包含日期条件。");
        DateOnly? start = ParseDate(startDate);
        DateOnly? end = ParseDate(endDate);
        if (start is not null && end is not null && start > end)
            throw new WorkerException("INVALID_ARGUMENT", "开始日期不能晚于结束日期。");
    }

    private static DateOnly? ParseDate(string? value)
    {
        if (value is null) return null;
        if (value.Length != 10 || !DateOnly.TryParseExact(value, "yyyy-MM-dd", CultureInfo.InvariantCulture, DateTimeStyles.None, out var date))
            throw new WorkerException("INVALID_ARGUMENT", "AI 日期格式不正确。");
        return date;
    }

    private static void ValidateSource(string source, string sourceSessionId)
    {
        if (source is not ("wechat4" or "offline" or "demo") || string.IsNullOrWhiteSpace(sourceSessionId) || sourceSessionId.Length > MaxFieldChars)
            throw new WorkerException(AiErrorCodes.ScopeProtocolError, "当前数据源或来源会话不可用于 AI 范围操作。");
    }

    private static void ValidateOpaqueId(string value, string name)
    {
        if (string.IsNullOrWhiteSpace(value) || value.Length > MaxFieldChars || value.Any(char.IsControl))
            throw new WorkerException(AiErrorCodes.ScopeProtocolError, $"{name} 格式无效。");
    }

    private static void ValidateContextRadius(int value, string name)
    {
        if (value is < 0 or > 20) throw new ArgumentOutOfRangeException(name, "上下文范围必须在 0 到 20 条之间。");
    }

    private static void EnsureRequestPayloadWithinBudget(object payload)
    {
        try
        {
            byte[] encoded = JsonSerializer.SerializeToUtf8Bytes(payload, Protocol.Json);
            // Reserve room for the protocol envelope, request ID, command and terminating LF.
            if (encoded.Length > AiBudgets.MaxRpcPageBytes - 1_024)
                throw BudgetError("AI 本地请求超过 512 KiB 协议预算，未发送请求。");
        }
        catch (WorkerException) { throw; }
        catch
        {
            throw ProtocolError("AI 本地请求无法安全序列化；未发送请求。");
        }
    }

    private static async Task<JsonElement> RequestAsync(IWorkerRequestClient worker, string command, object payload)
    {
        EnsureRequestPayloadWithinBudget(payload);
        try
        {
            return await worker.RequestAsync(command, payload, AiBudgets.LocalRpcTimeout).ConfigureAwait(false);
        }
        catch (OperationCanceledException) { throw; }
        catch (WorkerException e)
        {
            string code = IsSafeAiCode(e.Code) || e.Code == "INVALID_ARGUMENT" ? e.Code : AiErrorCodes.ScopeProtocolError;
            throw new WorkerException(code, SafeMessage(code));
        }
        catch
        {
            throw ProtocolError("本地 AI 范围请求失败；未提供任何数据给模型。");
        }
    }

    private static async Task ReleaseAsync(IWorkerRequestClient worker, string source, string sourceSessionId, string id, bool isScope)
    {
        ArgumentNullException.ThrowIfNull(worker);
        ValidateSource(source, sourceSessionId);
        ValidateOpaqueId(id, isScope ? "scopeId" : "prepareId");
        object payload = isScope
            ? new { source, sourceSessionId, scopeId = id }
            : new { source, sourceSessionId, prepareId = id };
        var response = await RequestAsync(worker, "release_ai_scope", payload).ConfigureAwait(false);
        ValidateObject(response, ["released"], []);
        if (!Boolean(response, "released", out bool released) || !released)
            throw ProtocolError("本地 AI 范围未能确认释放。");
    }

    private static async Task TryReleaseAsync(IWorkerRequestClient worker, string source, string sessionId, string id, bool isScope)
    {
        try { await ReleaseAsync(worker, source, sessionId, id, isScope).ConfigureAwait(false); }
        catch { /* Preserve the primary error; worker shutdown/source invalidation may already have released it. */ }
    }

    private static void ValidateObject(JsonElement element, string[] required, string[] optional)
    {
        if (element.ValueKind != JsonValueKind.Object) throw ProtocolError("AI 工作进程响应不是对象。");
        var names = new HashSet<string>(StringComparer.Ordinal);
        foreach (var property in element.EnumerateObject())
        {
            if (!names.Add(property.Name) || !required.Contains(property.Name, StringComparer.Ordinal) && !optional.Contains(property.Name, StringComparer.Ordinal))
                throw ProtocolError("AI 工作进程响应包含重复或未定义字段。");
        }
        if (required.Any(name => !names.Contains(name))) throw ProtocolError("AI 工作进程响应缺少必要字段。");
    }

    private static bool Text(JsonElement element, string name, out string value, int maxChars)
    {
        value = "";
        if (element.ValueKind != JsonValueKind.Object || !element.TryGetProperty(name, out var property) || property.ValueKind != JsonValueKind.String)
            return false;
        value = property.GetString() ?? "";
        return value.Length is > 0 && value.Length <= maxChars;
    }

    private static bool TextAllowEmpty(JsonElement element, string name, out string value, long maxChars)
    {
        value = "";
        if (element.ValueKind != JsonValueKind.Object || !element.TryGetProperty(name, out var property) || property.ValueKind != JsonValueKind.String)
            return false;
        value = property.GetString() ?? "";
        return value.Length <= maxChars;
    }

    private static bool Integer(JsonElement element, string name, out int value)
    {
        value = 0;
        return element.ValueKind == JsonValueKind.Object && element.TryGetProperty(name, out var property) &&
            property.ValueKind == JsonValueKind.Number && property.TryGetInt32(out value);
    }

    private static bool Long(JsonElement element, string name, out long value)
    {
        value = 0;
        return element.ValueKind == JsonValueKind.Object && element.TryGetProperty(name, out var property) &&
            property.ValueKind == JsonValueKind.Number && property.TryGetInt64(out value);
    }

    private static bool Boolean(JsonElement element, string name, out bool value)
    {
        value = false;
        if (element.ValueKind != JsonValueKind.Object || !element.TryGetProperty(name, out var property) ||
            property.ValueKind is not (JsonValueKind.True or JsonValueKind.False)) return false;
        value = property.GetBoolean();
        return true;
    }

    private static string? ParseNullableText(JsonElement element, string name, int maxChars)
    {
        if (element.ValueKind == JsonValueKind.Null) return null;
        if (element.ValueKind != JsonValueKind.String || (element.GetString()?.Length ?? 0) > maxChars)
            throw ProtocolError($"AI 字段 {name} 必须为字符串或 null。");
        return element.GetString();
    }

    private static bool TryReadOptionalNullableText(JsonElement element, string name, long maxChars, out string? value)
    {
        value = null;
        if (!element.TryGetProperty(name, out var property)) return true;
        if (property.ValueKind == JsonValueKind.Null) return true;
        if (property.ValueKind != JsonValueKind.String || (property.GetString()?.Length ?? 0) > maxChars) return false;
        value = property.GetString();
        return value is not null;
    }

    private static bool IsUtcTimestamp(string value) =>
        DateTimeOffset.TryParse(value, CultureInfo.InvariantCulture, DateTimeStyles.RoundtripKind, out var parsed) &&
        parsed.Offset == TimeSpan.Zero && value.Length <= 128;

    private static string FormatRefId(int ordinal) => "M" + ordinal.ToString("D6", CultureInfo.InvariantCulture);

    private static byte[] GetUtf8(string value)
    {
        try { return StrictUtf8.GetBytes(value); }
        catch (EncoderFallbackException) { throw; }
    }

    private static WorkerException BudgetError(string message) => new(AiErrorCodes.BudgetExceeded, message);
    private static WorkerException ProtocolError(string message, Exception? inner = null) => new(AiErrorCodes.ScopeProtocolError, message, inner);
    private static bool IsSafeAiCode(string code) => code is AiErrorCodes.ScopeExpired or AiErrorCodes.ScopeStale or
        AiErrorCodes.SelectionExpired or AiErrorCodes.InvalidReference or AiErrorCodes.BudgetExceeded or
        AiErrorCodes.ScopeProtocolError or AiErrorCodes.ScopeUnsupported or AiErrorCodes.ScopeReadFailed;
    private static string SafeMessage(string code) => code switch
    {
        AiErrorCodes.ScopeExpired => "AI 范围已过期，请重新准备。",
        AiErrorCodes.ScopeStale => "数据源已变化，AI 范围已失效。",
        AiErrorCodes.SelectionExpired => "选中消息已失效，请重新选择。",
        AiErrorCodes.InvalidReference => "AI 引用不属于当前范围或已失效。",
        AiErrorCodes.BudgetExceeded => "AI 范围超过安全预算，未发送部分内容。",
        AiErrorCodes.ScopeUnsupported => "当前工作进程或数据源不支持安全的 AI 范围能力。",
        AiErrorCodes.ScopeReadFailed => "本地 AI 范围读取失败；未向模型发送此次范围。",
        _ => "本地 AI 范围协议失败；未提供任何数据给模型。",
    };

    private enum PrepareStatus { Preparing, Ready }
    private sealed record PrepareStep(PrepareStatus Status, string PrepareId, string? ContinuationToken, int ProcessedMessages, AiScopeManifest? Manifest);
    private sealed record AiScopePage(AiMessageFragment[] Items, string? NextCursor);
}
