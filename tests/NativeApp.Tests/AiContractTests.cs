using System.Collections.Immutable;
using System.Globalization;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services;
using WechatMemory.NativeApp.Services.Ai;
using Xunit;

namespace NativeApp.Tests;

public sealed class AiContractTests
{
    [Fact]
    public void ConsentIsBoundToScopeTaskQuestionAndProfileVersionAndExpires()
    {
        var scope = Fixture.Create();
        var task = new AiTaskRequest(AiTaskKind.Question, "谁负责？");
        DateTimeOffset now = DateTimeOffset.UtcNow;
        var consent = AiConsentBinding.Create(scope.Manifest, task, "profile-v3", now);

        Assert.True(consent.Matches(scope.Manifest, task, "profile-v3", now.AddMinutes(1)));
        Assert.False(consent.Matches(scope.Manifest, task with { Question = "什么时候？" }, "profile-v3", now));
        Assert.False(consent.Matches(scope.Manifest, task, "profile-v4", now));
        Assert.False(consent.Matches(scope.Manifest with { ScopeHash = new string('a', 64) }, task, "profile-v3", now));
        Assert.False(consent.Matches(scope.Manifest, task, "profile-v3", consent.ExpiresAt));

        var states = new AiRunStateMachine();
        states.TransitionTo(AiRunState.Preparing);
        states.TransitionTo(AiRunState.AwaitingConsent);
        states.TransitionTo(AiRunState.Running);
        states.TransitionTo(AiRunState.Verifying);
        states.TransitionTo(AiRunState.Completed);
        Assert.Throws<InvalidOperationException>(() => states.TransitionTo(AiRunState.Running));
        states.TransitionTo(AiRunState.Idle);
    }

    [Fact]
    public async Task ScopeClientReadsEveryFragmentAndVerifiesCountBytesAndCanonicalHash()
    {
        var fixture = Fixture.Create();
        var worker = fixture.CreateWorker();
        var client = new AiScopeClient();
        var request = AiScopeRequest.ForConversation("offline", "source-session", "conversation-1",
            "2026-11-01", "2026-11-29", includeTranscripts: true);

        var scope = await client.PrepareScopeAsync(worker, request);

        Assert.Equal(fixture.Manifest.ScopeHash, scope.Manifest.ScopeHash);
        Assert.Equal(2, scope.Manifest.TotalMessages);
        Assert.Equal(3, scope.Manifest.TotalFragments);
        Assert.Equal(Encoding.UTF8.GetByteCount("你好，世界next语音"), scope.Manifest.TextBytes);
        Assert.Equal("你好，世界", scope.GetMessageText("M000001"));
        Assert.Equal("语音", scope.GetMessageText("M000001", transcript: true));
        Assert.Equal(new[] { "M000001", "M000002" }, scope.RefIds);
        Assert.Equal(new[] { "prepare_ai_scope", "get_ai_scope_page", "get_ai_scope_page" }, worker.Commands);
        Assert.All(worker.Timeouts, timeout => Assert.Equal(AiBudgets.LocalRpcTimeout, timeout));

        var initial = worker.Payloads[0];
        Assert.Equal("conversation", initial.GetProperty("mode").GetString());
        Assert.Equal("2026-11-01", initial.GetProperty("startDate").GetString());
        Assert.Equal("2026-11-29", initial.GetProperty("endDate").GetString());
        Assert.False(initial.TryGetProperty("query", out _));
        Assert.False(initial.TryGetProperty("rowTokens", out _));
        Assert.False(initial.TryGetProperty("sourcePath", out _));
    }

    [Fact]
    public async Task SelectionPayloadContainsOnlyExplicitTokensAndNeverFreezesThemIntoTheManifest()
    {
        var fixture = Fixture.Create(mode: AiScopeMode.Selection);
        var worker = fixture.CreateWorker();
        var scope = await new AiScopeClient().PrepareScopeAsync(worker,
            AiScopeRequest.ForSelection("offline", "source-session", "conversation-1", ["opaque-row-token"], includeTranscripts: true));

        var payload = worker.Payloads[0];
        Assert.Equal("selection", payload.GetProperty("mode").GetString());
        Assert.Equal(JsonValueKind.Null, payload.GetProperty("startDate").ValueKind);
        Assert.Equal(JsonValueKind.Null, payload.GetProperty("endDate").ValueKind);
        Assert.Equal("opaque-row-token", Assert.Single(payload.GetProperty("rowTokens").EnumerateArray()).GetString());
        Assert.DoesNotContain("opaque-row-token", JsonSerializer.Serialize(scope.Manifest, Protocol.Json), StringComparison.Ordinal);
        Assert.Equal(AiScopeMode.Selection, scope.Manifest.Mode);

        var invalidWorker = fixture.CreateWorker();
        await Assert.ThrowsAsync<WorkerException>(() => new AiScopeClient().PrepareScopeAsync(invalidWorker,
            AiScopeRequest.ForSelection("offline", "source-session", "conversation-1", [], includeTranscripts: true)));
        Assert.Empty(invalidWorker.Commands);
    }

    [Fact]
    public async Task ScopeClientRejectsIncompletePageAndReleasesTheExactScope()
    {
        var fixture = Fixture.Create();
        var worker = fixture.CreateWorker(omitLastFragment: true);
        var request = AiScopeRequest.ForConversation("offline", "source-session", "conversation-1", null, null, includeTranscripts: true);
        var error = await Assert.ThrowsAsync<WorkerException>(() => new AiScopeClient().PrepareScopeAsync(worker, request));

        Assert.Equal(AiErrorCodes.ScopeProtocolError, error.Code);
        Assert.Equal("release_ai_scope", worker.Commands[^1]);
        var release = worker.Payloads[^1];
        Assert.Equal(fixture.Manifest.ScopeId, release.GetProperty("scopeId").GetString());
        Assert.False(release.TryGetProperty("prepareId", out _));
    }

    [Fact]
    public async Task CancellationDuringInflightPrepareDrainsResponseAndReleasesReadyScope()
    {
        var fixture = Fixture.Create();
        var entered = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var prepareResult = new TaskCompletionSource<JsonElement>(TaskCreationOptions.RunContinuationsAsynchronously);
        var worker = new FakeWorker(async (command, payload) =>
        {
            if (command == "prepare_ai_scope")
            {
                entered.TrySetResult();
                return await prepareResult.Task.ConfigureAwait(false);
            }
            if (command == "release_ai_scope") return Json("""{"released":true}""");
            throw new InvalidOperationException("unexpected synthetic command");
        });
        using var cancellation = new CancellationTokenSource();
        var task = new AiScopeClient().PrepareScopeAsync(worker,
            AiScopeRequest.ForConversation("offline", "source-session", "conversation-1", null, null, includeTranscripts: true), cancellation.Token);
        await entered.Task;
        cancellation.Cancel();
        prepareResult.SetResult(fixture.ReadyResponse());

        await Assert.ThrowsAnyAsync<OperationCanceledException>(() => task);
        Assert.Equal(new[] { "prepare_ai_scope", "release_ai_scope" }, worker.Commands);
        Assert.Equal(fixture.Manifest.ScopeId, worker.Payloads[^1].GetProperty("scopeId").GetString());
        Assert.False(worker.Payloads[^1].TryGetProperty("prepareId", out _));
    }

    [Fact]
    public async Task EvidenceAndContextAreBoundToScopeAndRereadContent()
    {
        var fixture = Fixture.Create();
        var worker = fixture.CreateWorker();
        var client = new AiScopeClient();
        var scope = await client.PrepareScopeAsync(worker,
            AiScopeRequest.ForConversation("offline", "source-session", "conversation-1", null, null, includeTranscripts: true));

        var evidence = await client.GetEvidenceAsync(worker, scope, ["M000002"]);
        Assert.Collection(evidence, fragment => Assert.Equal("M000002", fragment.RefId));
        Assert.Equal(new[] { "M000002" }, worker.Payloads[^1].GetProperty("refIds").EnumerateArray().Select(item => item.GetString()));
        await Assert.ThrowsAsync<WorkerException>(() => client.GetEvidenceAsync(worker, scope, ["M000099"]));

        var context = await client.GetMessageContextAsync(worker, scope, "M000001", before: 0, after: 0);
        Assert.Equal("message-1", context.Focus.Id);
        Assert.Equal("你好，世界", context.Focus.Content);
        Assert.Equal("语音", context.Focus.Transcript);
        Assert.Equal("M000001", context.RefId);
        Assert.Throws<WorkerException>(() => AiScopeClient.EnsureCapabilities(["ai_scope_v1"], ["ai_scope_v1", "message_row_refs_v1"]));
        AiScopeClient.EnsureCapabilities(["ai_scope_v1", "message_row_refs_v1"], ["ai_scope_v1", "message_row_refs_v1"]);
    }

    [Fact]
    public async Task CitationValidationMarksUncitedAndCrossRequestClaimsUnverified()
    {
        var fixture = Fixture.Create();
        var worker = fixture.CreateWorker();
        var scope = await new AiScopeClient().PrepareScopeAsync(worker,
            AiScopeRequest.ForConversation("offline", "source-session", "conversation-1", null, null, includeTranscripts: true));
        var service = new AiCitationService();
        var result = service.ValidateParagraphs(scope, ["M000001"],
        [
            AiAnswerParagraph.Create("supported", ["M000001"]),
            AiAnswerParagraph.Create("fabricated", ["M000002"]),
            AiAnswerParagraph.Create("uncited"),
        ]);

        Assert.True(result[0].IsVerified);
        Assert.Equal(new[] { "M000001" }, result[0].RefIds);
        Assert.False(result[1].IsVerified);
        Assert.Empty(result[1].RefIds);
        Assert.Contains("本次请求证据", result[1].VerificationNotice);
        Assert.False(result[2].IsVerified);
        Assert.Contains("未核实", result[2].VerificationNotice);
    }

    [Fact]
    public async Task ContextVerificationIsRequiredBeforeCitationCanBeMarkedVerified()
    {
        var fixture = Fixture.Create();
        var worker = fixture.CreateWorker();
        var scope = await new AiScopeClient().PrepareScopeAsync(worker,
            AiScopeRequest.ForConversation("offline", "source-session", "conversation-1", null, null, includeTranscripts: true));
        var result = await new AiCitationService().VerifyContextsAsync(worker, scope, ["M000001"],
            [AiAnswerParagraph.Create("fact", ["M000001"])]);

        Assert.True(Assert.Single(result).IsVerified);
        Assert.Equal("get_ai_message_context", worker.Commands[^1]);
    }

    [Fact]
    public async Task ExportSanitizesUntrustedMarkdownAndSavesAtomicallyWithoutScopeTokens()
    {
        var fixture = Fixture.Create();
        var scope = await new AiScopeClient().PrepareScopeAsync(fixture.CreateWorker(),
            AiScopeRequest.ForConversation("offline", "source-session", "conversation-1", null, null, includeTranscripts: true));
        var result = new AiTaskResult(AiRunState.Completed, AiTaskKind.Summary,
        [
            new AiValidatedParagraph("结论 [safe](https://example.com) [bad](javascript:alert(1)) <img src=x onerror=alert(1)> ![remote](https://example.com/x.png)",
                ["M000001"], true, null),
            new AiValidatedParagraph("不确定的事实", [], false, "此段未核实。"),
        ], true, false, [], DateTimeOffset.UtcNow);
        var exporter = new AiResultExporter();
        string markdown = exporter.BuildMarkdown(scope, result);

        Assert.Contains("https://example.com", markdown);
        Assert.DoesNotContain("javascript:", markdown, StringComparison.OrdinalIgnoreCase);
        Assert.DoesNotContain("onerror", markdown, StringComparison.OrdinalIgnoreCase);
        Assert.DoesNotContain("<img", markdown, StringComparison.OrdinalIgnoreCase);
        Assert.DoesNotContain("remote", markdown, StringComparison.Ordinal);
        Assert.Contains("**未核实**", markdown);
        Assert.Contains("原文摘录", markdown);
        Assert.DoesNotContain(scope.Manifest.ScopeId, markdown, StringComparison.Ordinal);
        Assert.DoesNotContain(scope.Manifest.SourceSessionId, markdown, StringComparison.Ordinal);

        string directory = Path.Combine(Path.GetTempPath(), "ai-contract-test-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(directory);
        try
        {
            string path = Path.Combine(directory, "result.md");
            long bytes = await exporter.SaveAtomicallyAsync(path, markdown);
            Assert.Equal(Encoding.UTF8.GetByteCount(markdown), bytes);
            Assert.Equal(markdown, await File.ReadAllTextAsync(path, Encoding.UTF8));
            await Assert.ThrowsAsync<IOException>(() => exporter.SaveAtomicallyAsync(path, "replacement"));
            await exporter.SaveAtomicallyAsync(path, "replacement", overwriteConfirmed: true);
            Assert.Equal("replacement", await File.ReadAllTextAsync(path, Encoding.UTF8));
            Assert.Empty(Directory.EnumerateFiles(directory, "*.tmp"));
        }
        finally { Directory.Delete(directory, recursive: true); }
    }

    [Theory]
    [InlineData(4000, false)]
    [InlineData(9000, true)]
    public async Task ManyUnicodeParagraphsKeepExactTextAndEnforceCumulativeUtf8Budget(int count, bool exceedsBudget)
    {
        var scope = await new AiScopeClient().PrepareScopeAsync(Fixture.Create().CreateWorker(),
            AiScopeRequest.ForConversation("offline", "source-session", "conversation-1", null, null, includeTranscripts: true));
        string text = new string('中', 80) + "🙂";
        var paragraphs = Enumerable.Range(0, count)
            .Select(i => new AiValidatedParagraph(text + i, [], false, "Synthetic unverified paragraph"))
            .ToImmutableArray();
        var result = new AiTaskResult(AiRunState.Failed, AiTaskKind.Summary, paragraphs, false, false, [], DateTimeOffset.UtcNow);
        var exporter = new AiResultExporter();
        if (exceedsBudget)
        {
            var error = Assert.Throws<WorkerException>(() => exporter.BuildMarkdown(scope, result));
            Assert.Equal(AiErrorCodes.BudgetExceeded, error.Code);
        }
        else
        {
            string markdown = exporter.BuildMarkdown(scope, result);
            Assert.Contains(text + (count - 1), markdown);
            Assert.InRange(Encoding.UTF8.GetByteCount(markdown), 1, AiBudgets.MaxExportBytes);
        }
    }

    [Theory]
    [InlineData(AiErrorCodes.ScopeReadFailed, AiErrorCodes.ScopeReadFailed)]
    [InlineData("UNTRUSTED_WORKER_ERROR", AiErrorCodes.ScopeProtocolError)]
    public async Task WorkerReadErrorsUseFixedSafeMessagesWithoutRawDetails(string workerCode, string expectedCode)
    {
        const string privateDetail = "private-chat-body-and-internal-path";
        var worker = new FakeWorker((_, _) => Task.FromException<JsonElement>(
            new WorkerException(workerCode, privateDetail, new InvalidOperationException(privateDetail))));

        var error = await Assert.ThrowsAsync<WorkerException>(() => new AiScopeClient().PrepareScopeAsync(worker,
            AiScopeRequest.ForConversation("offline", "source-session", "conversation-1", null, null)));

        Assert.Equal(expectedCode, error.Code);
        Assert.DoesNotContain(privateDetail, error.ToString(), StringComparison.Ordinal);
        Assert.Null(error.InnerException);
    }

    [Theory]
    [InlineData("content")]
    [InlineData("fragmentIndex")]
    [InlineData("sourceSessionId")]
    public async Task MutatedScopePagesFailClosedAndReleaseScope(string changedField)
    {
        var fixture = Fixture.Create();
        var inner = fixture.CreateWorker();
        var worker = new FakeWorker(async (command, payload) =>
        {
            var response = await inner.RequestAsync(command, payload);
            if (command != "get_ai_scope_page") return response;
            var node = JsonNode.Parse(response.GetRawText())!.AsObject();
            if (changedField == "sourceSessionId") node[changedField] = "another-source";
            else if (changedField == "fragmentIndex") node["items"]![0]![changedField] = 1;
            else node["items"]![0]![changedField] = "substituted synthetic body";
            return Json(node.ToJsonString());
        });

        var error = await Assert.ThrowsAsync<WorkerException>(() => new AiScopeClient().PrepareScopeAsync(worker,
            AiScopeRequest.ForConversation("offline", "source-session", "conversation-1", null, null, includeTranscripts: true)));

        Assert.Equal(AiErrorCodes.ScopeProtocolError, error.Code);
        Assert.Equal("release_ai_scope", worker.Commands[^1]);
        Assert.Equal(fixture.Manifest.ScopeId, worker.Payloads[^1].GetProperty("scopeId").GetString());
    }

    [Fact]
    public async Task EvidenceSubstitutionAndContextFocusSubstitutionAreRejected()
    {
        var fixture = Fixture.Create();
        var client = new AiScopeClient();
        var inner = fixture.CreateWorker();
        var scope = await client.PrepareScopeAsync(inner,
            AiScopeRequest.ForConversation("offline", "source-session", "conversation-1", null, null, includeTranscripts: true));
        var worker = new FakeWorker(async (command, payload) =>
        {
            var response = await inner.RequestAsync(command, payload);
            var node = JsonNode.Parse(response.GetRawText())!.AsObject();
            if (command is "get_ai_scope_page" or "get_ai_message_context")
                node["items"]![0]!["content"] = "different synthetic row sharing the same public ID";
            return Json(node.ToJsonString());
        });

        var evidenceError = await Assert.ThrowsAsync<WorkerException>(() => client.GetEvidenceAsync(worker, scope, ["M000001"]));
        Assert.Equal(AiErrorCodes.ScopeProtocolError, evidenceError.Code);
        var contextError = await Assert.ThrowsAsync<WorkerException>(() => client.GetMessageContextAsync(worker, scope, "M000001", 0, 0));
        Assert.Contains(contextError.Code, new[] { AiErrorCodes.InvalidReference, AiErrorCodes.ScopeProtocolError });
    }

    [Fact]
    public void CitationBudgetIsCumulativeAcrossParagraphs()
    {
        var fixture = Fixture.Create();
        var scope = new AiScopeSnapshot(fixture.Manifest, fixture.Fragments);
        var oneParagraph = AiAnswerParagraph.Create("synthetic", Enumerable.Repeat("M000001", AiBudgets.MaxCitationsPerParagraph));
        var paragraphs = Enumerable.Repeat(oneParagraph, AiBudgets.MaxResultCitations / AiBudgets.MaxCitationsPerParagraph + 1);

        var error = Assert.Throws<WorkerException>(() => new AiCitationService().ValidateParagraphs(scope, ["M000001"], paragraphs));
        Assert.Equal(AiErrorCodes.BudgetExceeded, error.Code);
    }

    private static JsonElement Json(string text)
    {
        using var document = JsonDocument.Parse(text);
        return document.RootElement.Clone();
    }

    private sealed class FakeWorker(Func<string, JsonElement, Task<JsonElement>> handler) : IWorkerRequestClient
    {
        public List<string> Commands { get; } = [];
        public List<JsonElement> Payloads { get; } = [];
        public List<TimeSpan?> Timeouts { get; } = [];

        public Task<JsonElement> RequestAsync(string command, object payload, TimeSpan? timeout = null)
        {
            Commands.Add(command);
            var element = JsonSerializer.SerializeToElement(payload, Protocol.Json);
            Payloads.Add(element.Clone());
            Timeouts.Add(timeout);
            return handler(command, element);
        }
    }

    private sealed class Fixture
    {
        private readonly bool _omitLastFragment;
        private Fixture(bool omitLastFragment, AiScopeMode mode)
        {
            _omitLastFragment = omitLastFragment;
            DateTimeOffset now = DateTimeOffset.UtcNow;
            Fragments =
            [
                new AiMessageFragment("M000001", 0, 2, "Alice", "2026-11-01T01:02:03.0000000+00:00", "text", "你好，", "语"),
                new AiMessageFragment("M000001", 1, 2, "Alice", "2026-11-01T01:02:03.0000000+00:00", "text", "世界", "音"),
                new AiMessageFragment("M000002", 0, 1, "Bob", "2026-11-02T01:02:03.0000000+00:00", "text", "next", null),
            ];
            Manifest = new AiScopeManifest("scope-secret-test", "source-session", "offline",
                new AiConversationIdentity("conversation-1", "合成会话", "group"), mode,
                null, null, 2, 3, Encoding.UTF8.GetByteCount("你好，世界next语音"), Hash(Fragments), true,
                AiCoverage.Create(true, 0), now.AddMinutes(-1), now.AddHours(1), true);
        }

        public AiScopeManifest Manifest { get; }
        public AiMessageFragment[] Fragments { get; }
        public static Fixture Create(bool omitLastFragment = false, AiScopeMode mode = AiScopeMode.Conversation) => new(omitLastFragment, mode);

        public JsonElement ReadyResponse(string? startDate = null, string? endDate = null,
            AiScopeMode? mode = null, bool? includeTranscripts = null)
        {
            var manifest = Manifest with
            {
                StartDate = startDate,
                EndDate = endDate,
                Mode = mode ?? Manifest.Mode,
                IncludeTranscripts = includeTranscripts ?? Manifest.IncludeTranscripts,
            };
            return Json(JsonSerializer.Serialize(new
            {
                status = "ready",
                prepareId = "preparation-test",
                manifest = new
                {
                    scopeId = manifest.ScopeId,
                    sourceSessionId = manifest.SourceSessionId,
                    source = manifest.Source,
                    conversation = new { id = manifest.Conversation.Id, title = manifest.Conversation.Title, kind = manifest.Conversation.Kind },
                    mode = manifest.Mode == AiScopeMode.Conversation ? "conversation" : "selection",
                    startDate = manifest.StartDate,
                    endDate = manifest.EndDate,
                    totalMessages = manifest.TotalMessages,
                    totalFragments = manifest.TotalFragments,
                    textBytes = manifest.TextBytes,
                    scopeHash = manifest.ScopeHash,
                    rangeComplete = manifest.RangeComplete,
                    coverage = new { complete = manifest.Coverage.Complete, partialMessages = manifest.Coverage.PartialMessages, warnings = manifest.Coverage.Warnings },
                    createdAt = manifest.CreatedAt.ToString("O", CultureInfo.InvariantCulture),
                    expiresAt = manifest.ExpiresAt.ToString("O", CultureInfo.InvariantCulture),
                    includeTranscripts = manifest.IncludeTranscripts,
                },
            }, Protocol.Json));
        }

        public FakeWorker CreateWorker(bool omitLastFragment = false) => new((command, payload) =>
        {
            if (command == "prepare_ai_scope")
            {
                string? startDate = payload.TryGetProperty("startDate", out var start) && start.ValueKind == JsonValueKind.String ? start.GetString() : null;
                string? endDate = payload.TryGetProperty("endDate", out var end) && end.ValueKind == JsonValueKind.String ? end.GetString() : null;
                AiScopeMode mode = payload.TryGetProperty("mode", out var modeElement) && modeElement.GetString() == "selection"
                    ? AiScopeMode.Selection : AiScopeMode.Conversation;
                bool includeTranscripts = payload.TryGetProperty("includeTranscripts", out var include) && include.GetBoolean();
                return Task.FromResult(ReadyResponse(startDate, endDate, mode, includeTranscripts));
            }
            if (command == "release_ai_scope") return Task.FromResult(Json("""{"released":true}"""));
            if (command == "get_ai_message_context") return Task.FromResult(Context(payload.GetProperty("refId").GetString()!));
            if (command == "get_ai_scope_page")
            {
                string scopeId = payload.GetProperty("scopeId").GetString()!;
                string session = payload.GetProperty("sourceSessionId").GetString()!;
                if (payload.TryGetProperty("refIds", out var refIds))
                {
                    var wanted = refIds.EnumerateArray().Select(item => item.GetString()).ToHashSet(StringComparer.Ordinal);
                    var selected = Fragments.Where(fragment => wanted.Contains(fragment.RefId)).ToArray();
                    return Task.FromResult(Page(scopeId, session, selected, null));
                }
                bool omit = _omitLastFragment || omitLastFragment;
                string? cursor = payload.TryGetProperty("cursor", out var cursorValue) && cursorValue.ValueKind == JsonValueKind.String
                    ? cursorValue.GetString() : null;
                var all = omit ? Fragments[..^1] : Fragments;
                if (cursor is null) return Task.FromResult(Page(scopeId, session, all[..Math.Min(2, all.Length)], all.Length > 2 ? "cursor-1" : null));
                if (cursor == "cursor-1") return Task.FromResult(Page(scopeId, session, all[2..], null));
                throw new InvalidOperationException("unexpected synthetic cursor");
            }
            throw new InvalidOperationException("unexpected synthetic command");
        });

        private JsonElement Context(string refId)
        {
            var fragments = Fragments.Where(fragment => fragment.RefId == refId).ToArray();
            string content = string.Concat(fragments.Select(fragment => fragment.Content));
            string? transcript = string.Concat(fragments.Select(fragment => fragment.Transcript ?? ""));
            return Json(JsonSerializer.Serialize(new
            {
                scopeId = Manifest.ScopeId,
                sourceSessionId = Manifest.SourceSessionId,
                refId,
                conversation = new { id = Manifest.Conversation.Id, title = Manifest.Conversation.Title, kind = Manifest.Conversation.Kind, messageCount = 2, countKnown = true },
                items = new[] { new { id = "message-1", sender = fragments[0].Sender, timestamp = fragments[0].Timestamp, kind = fragments[0].Kind, content, transcript } },
                focusIndex = 0,
                hasEarlier = false,
                hasLater = false,
            }, Protocol.Json));
        }

        private static JsonElement Page(string scopeId, string session, IReadOnlyCollection<AiMessageFragment> fragments, string? nextCursor) =>
            Json(JsonSerializer.Serialize(new { scopeId, sourceSessionId = session, items = fragments, nextCursor }, Protocol.Json));

        private static string Hash(IEnumerable<AiMessageFragment> fragments)
        {
            using var hash = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
            foreach (var fragment in fragments)
            {
                string canonical = string.Concat(fragment.RefId, "\n", fragment.FragmentIndex.ToString(CultureInfo.InvariantCulture), "\n",
                    fragment.FragmentCount.ToString(CultureInfo.InvariantCulture), "\n", fragment.Sender, "\n", fragment.Timestamp, "\n",
                    fragment.Kind, "\n", fragment.Content, "\n", fragment.Transcript ?? "");
                byte[] bytes = new UTF8Encoding(false, true).GetBytes(canonical);
                hash.AppendData(Encoding.ASCII.GetBytes(bytes.Length.ToString(CultureInfo.InvariantCulture) + ":"));
                hash.AppendData(bytes);
            }
            return Convert.ToHexStringLower(hash.GetHashAndReset());
        }
    }
}
