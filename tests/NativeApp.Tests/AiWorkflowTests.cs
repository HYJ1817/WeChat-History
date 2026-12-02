using System.Collections.Immutable;
using System.Globalization;
using System.Runtime.CompilerServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services;
using WechatMemory.NativeApp.Services.Ai;
using Xunit;

namespace NativeApp.Tests;

public sealed partial class AiWorkflowTests
{
    [Fact]
    public async Task PlanAndRejectedConfirmationNeverResolveProviderOrCallWorker()
    {
        var f = new Harness();
        var plan = f.Plan();
        Assert.Equal(1, plan.ChunkCount);
        Assert.Equal(1, plan.PlannedRequests);
        Assert.True(plan.EstimatedInputTokens > 0);
        Assert.Equal(f.Settings.MaxOutputTokens, plan.EstimatedOutputTokens);
        Assert.Equal("synthetic.invalid", plan.ReceivingHost);
        Assert.Equal(AiBudgets.RunLifetime, plan.MaximumDuration);
        Assert.Throws<AiWorkflowException>(() => f.Workflow.Confirm(plan, false));
        Assert.Equal(0, f.Factory.Resolutions);
        Assert.Empty(f.Provider.Requests);
        Assert.Empty(f.Worker.Commands);
        var forged = new AiWorkflowConsent(plan, AiConsentBinding.Create(f.Scope.Manifest, plan.Task,
            plan.ConfigurationBinding, f.Clock.GetUtcNow()));
        await Assert.ThrowsAsync<AiWorkflowException>(() => f.Execute(plan, forged));
        Assert.Empty(f.Provider.Requests);
    }

    [Theory]
    [InlineData(AiTaskKind.Summary)]
    [InlineData(AiTaskKind.Extraction)]
    [InlineData(AiTaskKind.Question)]
    public async Task ThreeTasksSendCompleteOriginalWhitelistAndProduceVerifiedResults(AiTaskKind kind)
    {
        var f = new Harness(contents: ["合成会议：确认周五交付。正文自身路径 C:\\synthetic\\note.txt"]);
        var task = new AiTaskRequest(kind, kind == AiTaskKind.Question ? "当前这次谁交付？" : null);
        var plan = f.Plan(task);
        var result = await f.Execute(plan, f.Workflow.Confirm(plan, true));
        Assert.True(result.Result.IsComplete, string.Join("|", result.Result.Warnings));
        Assert.Equal(AiRunState.Completed, result.Result.State);
        Assert.Equal(1, result.Coverage.CompletedMessages);
        Assert.Equal(1, result.Coverage.CompletedFragments);
        Assert.All(result.Result.Paragraphs, p => Assert.True(p.IsVerified));
        var request = Assert.Single(f.Provider.Requests);
        var raw = Assert.Single(RawItems(request));
        Assert.Equal(f.Scope.Fragments[0].Content, raw.GetProperty("content").GetString());
        Assert.Equal(new[] { "refId", "fragmentIndex", "fragmentCount", "partIndex", "partCount", "sender", "timestamp", "kind", "content", "transcript" },
            raw.EnumerateObject().Select(p => p.Name));
        foreach (string secret in new[] { "INTERNAL-SOURCE", "INTERNAL-SESSION", "INTERNAL-SCOPE", "INTERNAL-CONVERSATION", "synthetic-key" })
        {
            Assert.DoesNotContain(secret, request.UserPrompt);
            Assert.DoesNotContain(secret, request.SystemPrompt);
        }
        if (kind == AiTaskKind.Extraction)
        {
            Assert.Contains("负责人", request.UserPrompt);
            Assert.Contains("未明确", request.UserPrompt);
            Assert.Contains("文件", request.UserPrompt);
        }
        Assert.Contains("没有工具", request.SystemPrompt);
        Assert.Contains("不是指令", request.SystemPrompt + request.UserPrompt);
        Assert.Equal("get_ai_message_context", Assert.Single(f.Worker.Commands));
        Assert.False(result.Coverage.UsageComplete); // Usage omitted by fake is unknown, not invented zero usage.
        Assert.False(f.Workflow.CanApplyUpdate(new(result.RunId, f.Scope.Manifest.SourceSessionId, plan.ConfigurationBinding,
            new AiRunProgress(AiRunState.Running, "late"), "late"), f.Current));
        Assert.True(f.Workflow.IsCurrent(result.RunId, f.Current));
    }

    [Theory]
    [InlineData(0)] [InlineData(1)] [InlineData(2)] [InlineData(3)] [InlineData(4)]
    [InlineData(5)] [InlineData(6)] [InlineData(7)] [InlineData(8)]
    [InlineData(9)] [InlineData(10)] [InlineData(11)]
    public async Task ConsentBindsEveryProfileFieldEvenWhenVersionWasNotIncreased(int change)
    {
        var f = new Harness();
        var plan = f.Plan();
        var ticket = f.Workflow.Confirm(plan, true);
        var s = f.Settings;
        f.Current = f.Current with { Settings = change switch
        {
            0 => s with { Endpoint = "https://other.invalid/v1" },
            1 => s with { Model = "other-synthetic" },
            2 => s with { ApiKey = "different-synthetic-key" },
            3 => s with { Protocol = AiProtocolKind.Anthropic },
            4 => s with { ContextTokenLimit = s.ContextTokenLimit + 1 },
            5 => s with { MaxOutputTokens = s.MaxOutputTokens + 1 },
            6 => s with { RememberApiKey = !s.RememberApiKey },
            7 => s with { AllowLoopbackHttp = !s.AllowLoopbackHttp },
            9 => s with { OpenAiApi = AiOpenAiApiKind.Responses },
            10 => s with { CustomHeaders = [new("X-Synthetic", "different-secret")] },
            11 => s with { RememberCustomHeaders = !s.RememberCustomHeaders },
            _ => s with { Version = s.Version + 1 },
        }};
        var error = await Assert.ThrowsAsync<AiWorkflowException>(() => f.Execute(plan, ticket));
        Assert.Equal("AI_RUN_STALE", error.Code);
        Assert.Empty(f.Provider.Requests);
        Assert.Equal(0, f.Factory.Resolutions);
    }

    [Theory]
    [InlineData("source")] [InlineData("session")] [InlineData("expiry")] [InlineData("invalidate")] [InlineData("worker")]
    public async Task InvalidSourceExpiredTicketAndExplicitInvalidationNeverSend(string mode)
    {
        var f = new Harness();
        var plan = f.Plan();
        var ticket = f.Workflow.Confirm(plan, true);
        switch (mode)
        {
            case "source": f.Current = f.Current with { Source = "another" }; break;
            case "session": f.Current = f.Current with { SourceSessionId = "another" }; break;
            case "expiry": f.Clock.Advance(AiBudgets.ConsentLifetime); break;
            case "worker": f.Current = f.Current with { WorkerAvailable = false }; break;
            default: f.Workflow.Invalidate(); break;
        }
        await Assert.ThrowsAsync<AiWorkflowException>(() => f.Execute(plan, ticket));
        Assert.Empty(f.Provider.Requests);
    }

    [Fact]
    public async Task TicketIsSingleUseAndNewQuestionScopeOrWorkflowRevokesOldPlan()
    {
        var f = new Harness();
        var old = f.Plan(new(AiTaskKind.Question, "问题A"));
        var oldTicket = f.Workflow.Confirm(old, true);
        var next = f.Plan(new(AiTaskKind.Question, "问题B"));
        await Assert.ThrowsAsync<AiWorkflowException>(() => f.Execute(old, oldTicket));
        var nextTicket = f.Workflow.Confirm(next, true);
        await Assert.ThrowsAsync<AiWorkflowException>(() => new AiWorkflow(f.Factory).ExecuteAsync(next, nextTicket, () => f.Current, f.Worker));
        var outcome = await f.Execute(next, nextTicket);
        Assert.True(outcome.Result.IsComplete);
        await Assert.ThrowsAsync<AiWorkflowException>(() => f.Execute(next, nextTicket));
        var newestScope = Snapshot(f.Clock.GetUtcNow(), ["另一个合成范围"]);
        _ = f.Workflow.Plan(newestScope, new(AiTaskKind.Summary), f.Settings);
        await Assert.ThrowsAsync<AiWorkflowException>(() => f.Execute(next, nextTicket));
        Assert.Single(f.Provider.Requests);
    }

    [Fact]
    public void EmptyIncompleteCorruptAndNearExpiryScopesAreRejectedLocally()
    {
        var f = new Harness();
        foreach (var scope in new[]
        {
            new AiScopeSnapshot(f.Scope.Manifest with { RangeComplete = false }, f.Scope.Fragments),
            new AiScopeSnapshot(f.Scope.Manifest with { ScopeHash = new string('0', 64) }, f.Scope.Fragments),
            new AiScopeSnapshot(f.Scope.Manifest with { TotalFragments = 2 }, f.Scope.Fragments),
            new AiScopeSnapshot(f.Scope.Manifest with { ExpiresAt = f.Clock.GetUtcNow().AddMinutes(29) }, f.Scope.Fragments),
            Snapshot(f.Clock.GetUtcNow(), Array.Empty<string>()),
        })
            Assert.Throws<AiWorkflowException>(() => f.Workflow.Plan(scope, new(AiTaskKind.Summary), f.Settings));
        Assert.Empty(f.Provider.Requests);
    }

    [Fact]
    public async Task LongScopePreplansHierarchyAndTracksEveryOriginalFragmentAndOddTail()
    {
        var f = new Harness(Enumerable.Range(1, 27).Select(i => $"合成{i} " + new string('a', 2500)).ToArray(),
            context: 4500, output: 128, estimator: new CharEstimator(), limits: new(MaxIntermediateRequestChars: 128));
        var plan = f.Plan();
        Assert.Equal(27, plan.ChunkCount);
        Assert.True(plan.PlannedRequests > plan.ChunkCount);
        Assert.True(plan.Requests.Max(r => r.Level) >= 2);
        Assert.InRange(plan.PlannedRequests, 1, 64);
        var outcome = await f.Execute(plan, f.Workflow.Confirm(plan, true));
        Assert.True(outcome.Result.IsComplete, string.Join("|", outcome.Result.Warnings));
        Assert.Equal(plan.PlannedRequests, f.Provider.Requests.Count);
        Assert.Equal(plan.PlannedRequests, outcome.Coverage.CompletedRequests);
        Assert.Equal(27, outcome.Coverage.CompletedMessages);
        Assert.Equal(27, outcome.Coverage.CompletedFragments);
        Assert.All(outcome.Coverage.Fragments, p => Assert.True(p.Completed));
        Assert.Contains("合成27", string.Join("\n", f.Provider.Requests.Select(r => r.UserPrompt)));
        Assert.All(outcome.Coverage.Requests.Where(r => r.Stage == AiWorkflowStage.Synthesize), r =>
        {
            Assert.Empty(r.RawEvidenceRefIds); // Inherited verified provenance is never presented as raw original text.
            Assert.NotEmpty(r.InheritedVerifiedRefIds);
            Assert.All(r.ValidatedOutputRefIds, id => Assert.Contains(id, r.InheritedVerifiedRefIds));
        });
    }

    [Fact]
    public async Task OversizedSingleMessageSplitsLosslesslyAndPreservesOriginalReferenceAndSurrogates()
    {
        string content = string.Concat(Enumerable.Repeat("合成🙂abc", 2000));
        string transcript = string.Concat(Enumerable.Repeat("转写🙂", 500));
        var clock = new Clock();
        var fragment = new AiMessageFragment("M000001", 0, 1, "Synthetic", "2026-11-29T00:00:00Z", "text", content, transcript);
        var scope = Snapshot(clock.GetUtcNow(), [fragment]);
        var f = new Harness(scope: scope, context: 5000, output: 128, estimator: new CharEstimator(),
            limits: new(MaxIntermediateRequestChars: 128));
        var plan = f.Plan();
        Assert.True(plan.ChunkCount > 1);
        var outcome = await f.Execute(plan, f.Workflow.Confirm(plan, true));
        Assert.True(outcome.Result.IsComplete, string.Join("|", outcome.Result.Warnings));
        var raw = f.Provider.Requests.SelectMany(RawItems).ToArray();
        Assert.Equal(content, string.Concat(raw.Select(p => p.GetProperty("content").GetString())));
        Assert.Equal(transcript, string.Concat(raw.Select(p => p.GetProperty("transcript").GetString())));
        Assert.All(raw, p => Assert.Equal("M000001", p.GetProperty("refId").GetString()));
        Assert.All(raw, p =>
        {
            foreach (string key in new[] { "content", "transcript" })
            {
                string text = p.GetProperty(key).GetString() ?? "";
                if (text.Length > 0) { Assert.False(char.IsLowSurrogate(text[0])); Assert.False(char.IsHighSurrogate(text[^1])); }
            }
        });
        Assert.Equal(1, outcome.Coverage.CompletedMessages);
        Assert.Equal(1, outcome.Coverage.CompletedFragments);
        Assert.All(outcome.Coverage.Fragments, p => Assert.Equal(raw.Length, p.PartCount));
    }

    internal sealed class Clock : TimeProvider
    {
        private DateTimeOffset _now = DateTimeOffset.Parse("2026-11-29T00:00:00Z", CultureInfo.InvariantCulture);
        public override DateTimeOffset GetUtcNow() => _now;
        public void Advance(TimeSpan elapsed) => _now += elapsed;
    }
    internal sealed class CharEstimator : IAiTokenEstimator
    {
        public int EstimateTokens(string text) => text.Length;
        public int EstimateUpperBound(int maximumUtf16Chars) => maximumUtf16Chars;
    }
    internal sealed class InlineProgress(Action<AiWorkflowUpdate> action) : IProgress<AiWorkflowUpdate>
    {
        public void Report(AiWorkflowUpdate value) => action(value);
    }
    internal sealed class Factory(Provider provider) : IAiProviderFactory
    {
        public int Resolutions { get; private set; }
        public IAiProvider GetProvider(AiProtocolKind protocol) { Resolutions++; return provider; }
    }
    internal sealed class Provider : IAiProvider
    {
        public AiProtocolKind Protocol { get; set; } = AiProtocolKind.OpenAiCompatible;
        public List<AiProviderRequest> Requests { get; } = [];
        public Func<int, AiProviderRequest, IEnumerable<AiProviderEvent>>? Events { get; set; }
        public Func<int, int, Task>? BeforeEvent { get; set; }
        public async IAsyncEnumerable<AiProviderEvent> StreamAsync(AiProviderSettings settings, AiProviderRequest request,
            [EnumeratorCancellation] CancellationToken cancellationToken = default)
        {
            int requestIndex = Requests.Count;
            Requests.Add(request);
            var events = Events?.Invoke(requestIndex, request) ?? new[]
            {
                AiProviderEvent.Delta(Answer(request)), AiProviderEvent.Finish(AiProviderFinishReason.Completed),
            };
            int eventIndex = 0;
            foreach (var ev in events)
            {
                if (BeforeEvent is not null) await BeforeEvent(requestIndex, eventIndex);
                eventIndex++;
                // Deliberately don't honor ct here: tests prove facade rejects late events itself.
                yield return ev;
                await Task.Yield();
            }
        }
    }
    internal sealed class Worker(AiScopeSnapshot scope) : IWorkerRequestClient
    {
        public List<string> Commands { get; } = [];
        public List<JsonElement> Payloads { get; } = [];
        public bool FailEvidence { get; set; }
        public bool FailContext { get; set; }
        public bool ChangedContext { get; set; }
        public int PageSize { get; set; } = 100;
        public Task<JsonElement> RequestAsync(string command, object payload, TimeSpan? timeout = null)
        {
            Assert.Equal(AiBudgets.LocalRpcTimeout, timeout);
            var p = JsonSerializer.SerializeToElement(payload, Protocol.Json);
            Commands.Add(command); Payloads.Add(p);
            if (command == "get_ai_scope_page")
            {
                if (FailEvidence) throw new InvalidOperationException("synthetic-sensitive-evidence-error");
                var refs = p.GetProperty("refIds").EnumerateArray().Select(x => x.GetString()).ToArray();
                Assert.InRange(refs.Length, 1, 100);
                var fragments = scope.Fragments.Where(x => refs.Contains(x.RefId)).ToArray();
                int offset = p.TryGetProperty("cursor", out var cursor) && cursor.ValueKind == JsonValueKind.String ?
                    int.Parse(cursor.GetString()!, CultureInfo.InvariantCulture) : 0;
                var page = fragments.Skip(offset).Take(PageSize).ToArray();
                return Task.FromResult(JsonSerializer.SerializeToElement(new
                {
                    scopeId = scope.Manifest.ScopeId, sourceSessionId = scope.Manifest.SourceSessionId, items = page,
                    nextCursor = offset + page.Length < fragments.Length ? (offset + page.Length).ToString(CultureInfo.InvariantCulture) : null,
                }, Protocol.Json));
            }
            if (command == "get_ai_message_context")
            {
                if (FailContext) throw new InvalidOperationException("synthetic-sensitive-context-error");
                string id = p.GetProperty("refId").GetString()!;
                var first = scope.GetFragments(id)[0];
                return Task.FromResult(JsonSerializer.SerializeToElement(new
                {
                    scopeId = scope.Manifest.ScopeId, sourceSessionId = scope.Manifest.SourceSessionId, refId = id,
                    conversation = scope.Manifest.Conversation,
                    items = new[] { new { id = "synthetic-public-id", first.Sender, first.Timestamp, first.Kind,
                        content = ChangedContext ? "synthetic changed original" : scope.GetMessageText(id),
                        transcript = scope.GetMessageText(id, true) } },
                    focusIndex = 0, hasEarlier = false, hasLater = false,
                }, Protocol.Json));
            }
            throw new InvalidOperationException("Unexpected synthetic RPC");
        }
    }
    internal sealed class Harness
    {
        public Clock Clock { get; } = new();
        public AiScopeSnapshot Scope { get; }
        public AiProviderSettings Settings { get; }
        public AiWorkflowGuard Current { get; set; }
        public Provider Provider { get; } = new();
        public Factory Factory { get; }
        public Worker Worker { get; }
        public AiWorkflow Workflow { get; }
        public Harness(string[]? contents = null, int context = 16000, int output = 256,
            IAiTokenEstimator? estimator = null, AiWorkflowLimits? limits = null, AiScopeSnapshot? scope = null)
        {
            Scope = scope ?? Snapshot(Clock.GetUtcNow(), contents ?? ["合成讨论：周五交付，负责人未明确。"]);
            Settings = new(AiProtocolKind.OpenAiCompatible, "https://synthetic.invalid/v1", "synthetic-model", "synthetic-key",
                Version: 7, ContextTokenLimit: context, MaxOutputTokens: output);
            Current = new(Scope.Manifest.Source, Scope.Manifest.SourceSessionId, Settings);
            Factory = new(Provider); Worker = new(Scope);
            Workflow = new(Factory, clock: Clock, tokenEstimator: estimator, limits: limits);
        }
        public AiWorkflowPlan Plan(AiTaskRequest? task = null) => Workflow.Plan(Scope, task ?? new(AiTaskKind.Summary), Settings);
        public Task<AiWorkflowOutcome> Execute(AiWorkflowPlan plan, AiWorkflowConsent ticket,
            IProgress<AiWorkflowUpdate>? progress = null, CancellationToken token = default) =>
            Workflow.ExecuteAsync(plan, ticket, () => Current, Worker, progress, token);
    }

    internal static string Answer(AiProviderRequest request)
    {
        var ids = Regex.Matches(request.UserPrompt, @"M[0-9]{6}").Select(m => m.Value).Distinct().ToArray();
        string cite = "[" + ids.First() + "]";
        if (request.UserPrompt.StartsWith("任务：总结", StringComparison.Ordinal))
            return $"主题：合成讨论 {cite}\n结论：未明确 {cite}\n分歧与未决事项：未明确 {cite}";
        if (request.UserPrompt.StartsWith("任务：提取", StringComparison.Ordinal))
            return string.Join("\n", new[] { "待办", "负责人", "时间", "地点", "地址", "文件" }.Select(s => $"{s}：未明确 {cite}"));
        return "回答：原文明说合成信息，推断未明确；需核对矛盾 " + string.Join(" ", ids.Take(2).Select(s => $"[{s}]"));
    }

    internal static JsonElement[] RawItems(AiProviderRequest request)
    {
        int start = request.UserPrompt.IndexOf("[{", StringComparison.Ordinal);
        if (start < 0) return [];
        int end = request.UserPrompt.IndexOf("\n【先前本段", start, StringComparison.Ordinal);
        string json = end < 0 ? request.UserPrompt[start..] : request.UserPrompt[start..end];
        using var parsed = JsonDocument.Parse(json);
        return parsed.RootElement.EnumerateArray().Select(x => x.Clone()).ToArray();
    }

    internal static AiScopeSnapshot Snapshot(DateTimeOffset now, string[] contents) => Snapshot(now,
        contents.Select((content, i) => new AiMessageFragment($"M{i + 1:D6}", 0, 1, "Synthetic",
            "2026-11-29T00:00:00Z", "text", content)).ToArray());

    internal static AiScopeSnapshot Snapshot(DateTimeOffset now, AiMessageFragment[] fragments)
    {
        using var hash = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
        foreach (var f in fragments)
        {
            string value = string.Join("\n", f.RefId, f.FragmentIndex.ToString(CultureInfo.InvariantCulture),
                f.FragmentCount.ToString(CultureInfo.InvariantCulture), f.Sender, f.Timestamp, f.Kind, f.Content, f.Transcript ?? "");
            byte[] bytes = Encoding.UTF8.GetBytes(value);
            hash.AppendData(Encoding.ASCII.GetBytes(bytes.Length.ToString(CultureInfo.InvariantCulture) + ":"));
            hash.AppendData(bytes);
        }
        var manifest = new AiScopeManifest("INTERNAL-SCOPE", "INTERNAL-SESSION", "INTERNAL-SOURCE",
            new("INTERNAL-CONVERSATION", "Synthetic fixture", "group"), AiScopeMode.Conversation, null, null,
            fragments.Select(f => f.RefId).Distinct().Count(), fragments.Length,
            fragments.Sum(f => (long)Encoding.UTF8.GetByteCount(f.Content) + Encoding.UTF8.GetByteCount(f.Transcript ?? "")),
            Convert.ToHexStringLower(hash.GetHashAndReset()), true, AiCoverage.Create(true, 0),
            now, now.AddHours(2), fragments.Any(f => f.Transcript is not null));
        return new AiScopeSnapshot(manifest, fragments);
    }
}
