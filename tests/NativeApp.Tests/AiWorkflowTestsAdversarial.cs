using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services.Ai;
using Xunit;

namespace NativeApp.Tests;

public sealed partial class AiWorkflowTests
{
    [Fact]
    public async Task QuestionChecksEveryChunkAndRereadsSupportingContradictoryAndNoHitOriginals()
    {
        var f = new Harness(Enumerable.Range(0, 5).Select(i => (i == 0 ? "SUPPORT 周五交付。" : i == 1 ? "CONTRADICT 不再周五交付。" : "无关合成资料。") +
            new string('a', 3300)).ToArray(), context: 5000, output: 128, estimator: new CharEstimator(),
            limits: new(MaxIntermediateRequestChars: 128));
        f.Worker.PageSize = 1; // Exercise AiScopeClient's paginated evidence retrieval, not a fake scope service.
        f.Provider.Events = (_, request) =>
        {
            var raw = RawItems(request);
            string output;
            if (raw.Length > 0)
            {
                var related = raw.Where(r => r.GetProperty("content").GetString()!.Contains("SUPPORT", StringComparison.Ordinal) ||
                    r.GetProperty("content").GetString()!.Contains("CONTRADICT", StringComparison.Ordinal)).ToArray();
                output = related.Length == 0 ? "【本段无命中】" : "回答：原文明说或矛盾 " +
                    string.Join(" ", related.Select(r => "[" + r.GetProperty("refId").GetString() + "]"));
            }
            else output = "回答：原文存在相反说法，交付时间有矛盾 [M000001] [M000002]";
            return [AiProviderEvent.Delta(output), AiProviderEvent.Finish(AiProviderFinishReason.Completed)];
        };
        var plan = f.Plan(new(AiTaskKind.Question, "到底哪天交付？"));
        Assert.Equal(5, plan.ChunkCount);
        Assert.Equal(5, plan.Requests.Count(r => r.Stage == AiWorkflowStage.EvidenceReview));
        var outcome = await f.Execute(plan, f.Workflow.Confirm(plan, true));
        Assert.True(outcome.Result.IsComplete, string.Join("|", outcome.Result.Warnings));
        Assert.Equal(5, outcome.Coverage.CompletedMessages);
        Assert.Equal(3, outcome.Coverage.Requests.Count(r => r.Stage == AiWorkflowStage.Analyze && r.NoHit));
        Assert.Equal(3, outcome.Coverage.Requests.Count(r => r.Stage == AiWorkflowStage.EvidenceReview && r.NoHit));
        var evidencePayloads = f.Worker.Payloads.Where(p => p.TryGetProperty("refIds", out _)).ToArray();
        var rereadRefs = evidencePayloads.SelectMany(p => p.GetProperty("refIds").EnumerateArray().Select(x => x.GetString())).Distinct().ToArray();
        Assert.Equal(f.Scope.RefIds, rereadRefs);
        foreach (var request in f.Provider.Requests) Assert.Contains("到底哪天交付？", request.UserPrompt);
        var synthesis = f.Provider.Requests.Last();
        Assert.Contains("[M000001]", synthesis.UserPrompt);
        Assert.Contains("[M000002]", synthesis.UserPrompt);
        Assert.Contains("本段无命中", synthesis.UserPrompt);
        var reviews = f.Provider.Requests.Where(r => r.UserPrompt.Contains("【先前本段检查草稿", StringComparison.Ordinal)).ToArray();
        Assert.Contains(reviews, r => r.UserPrompt.Contains("CONTRADICT", StringComparison.Ordinal));
        Assert.All(outcome.Result.Paragraphs.SelectMany(p => p.RefIds), r => Assert.Contains(r, new[] { "M000001", "M000002" }));
    }

    [Fact]
    public async Task EvidenceRequestsBatchAtOneHundredAndPageAllFragmentsWithoutDroppingNoHits()
    {
        // Large raw-message metadata forces multiple initial chunks but >100 refs per evidence chunk.
        var f = new Harness(Enumerable.Range(0, 260).Select(_ => new string('x', 10)).ToArray(), context: 28_000,
            output: 128, estimator: new CharEstimator(), limits: new(MaxIntermediateRequestChars: 128));
        f.Worker.PageSize = 17;
        f.Provider.Events = (_, _) => [AiProviderEvent.Delta("【本段无命中】"), AiProviderEvent.Finish(AiProviderFinishReason.Completed)];
        var plan = f.Plan(new(AiTaskKind.Question, "合成资料中是否有火星站点？"));
        Assert.True(plan.ChunkCount > 1);
        var outcome = await f.Execute(plan, f.Workflow.Confirm(plan, true));
        Assert.True(outcome.Result.IsComplete, string.Join("|", outcome.Result.Warnings));
        Assert.Equal(260, outcome.Coverage.CompletedMessages);
        Assert.Contains(f.Worker.Payloads, p => p.TryGetProperty("refIds", out var ids) && ids.GetArrayLength() == 100);
        Assert.Contains(f.Worker.Payloads, p => p.TryGetProperty("cursor", out var cursor) && cursor.ValueKind == JsonValueKind.String);
        Assert.Contains("不证明现实", outcome.Result.PlainText);
    }

    [Fact]
    public async Task QuestionIsIndependentAndNeverReusesPriorAssistantAnswerOrQuestion()
    {
        var f = new Harness();
        var first = f.Plan(new(AiTaskKind.Question, "OLD-QUESTION"));
        f.Provider.Events = (_, req) => [AiProviderEvent.Delta("回答：OLD-ANSWER [M000001]"), AiProviderEvent.Finish(AiProviderFinishReason.Completed)];
        _ = await f.Execute(first, f.Workflow.Confirm(first, true));
        var second = f.Plan(new(AiTaskKind.Question, "NEW-QUESTION"));
        f.Provider.Events = (_, req) => [AiProviderEvent.Delta("回答：新问题 [M000001]"), AiProviderEvent.Finish(AiProviderFinishReason.Completed)];
        var answer = await f.Execute(second, f.Workflow.Confirm(second, true));
        Assert.True(answer.Result.IsComplete);
        Assert.DoesNotContain("OLD-QUESTION", f.Provider.Requests[^1].UserPrompt);
        Assert.DoesNotContain("OLD-ANSWER", f.Provider.Requests[^1].UserPrompt);
        Assert.Contains("NEW-QUESTION", f.Provider.Requests[^1].UserPrompt);
    }

    [Theory]
    [InlineData("事实无出处")]
    [InlineData("伪引用 [M999999]")]
    [InlineData("伪引用 [M000001evil]")]
    [InlineData("未闭合引用 [M000001")]
    [InlineData("混合伪引用 [M000001] [M999999]")]
    [InlineData("真实引用一段 [M000001]\n另一个事实没有出处")]
    [InlineData("主题：\n结论：\n分歧与未决事项：")]
    [InlineData("事实 [m000001]")]
    [InlineData("【未完成】事实 [M000001]")]
    public async Task FakeMalformedUncitedAndHeadingOnlyOutputNeverCompletes(string output)
    {
        var f = new Harness();
        f.Provider.Events = (_, _) => [AiProviderEvent.Delta(output), AiProviderEvent.Finish(AiProviderFinishReason.Completed)];
        var plan = f.Plan();
        var outcome = await f.Execute(plan, f.Workflow.Confirm(plan, true));
        Assert.False(outcome.Result.IsComplete);
        Assert.Equal("AI_UNVERIFIED_OUTPUT", outcome.Coverage.EndReason);
        Assert.All(outcome.Result.Paragraphs, p => { Assert.False(p.IsVerified); Assert.Empty(p.RefIds); });
        Assert.Empty(f.Worker.Commands);
    }

    [Fact]
    public async Task KnownScopeReferenceNotSentInThisSubrequestCannotBeLaunderedIntoSynthesis()
    {
        var f = new Harness([new string('a', 3000), new string('b', 3000)], context: 5000, output: 128,
            estimator: new CharEstimator(), limits: new(MaxIntermediateRequestChars: 128));
        f.Provider.Events = (_, _) => [AiProviderEvent.Delta("主题：伪造跨段出处 [M000002]"), AiProviderEvent.Finish(AiProviderFinishReason.Completed)];
        var plan = f.Plan();
        Assert.Equal(2, plan.ChunkCount);
        var outcome = await f.Execute(plan, f.Workflow.Confirm(plan, true));
        Assert.False(outcome.Result.IsComplete);
        Assert.Single(f.Provider.Requests); // No downstream request can bless the forged upstream reference.
        Assert.Equal(new[] { "M000001" }, outcome.Coverage.Requests[0].RawEvidenceRefIds);
        Assert.Empty(outcome.Coverage.Requests[0].ValidatedOutputRefIds);
        Assert.Equal(0, outcome.Coverage.CompletedMessages);
    }

    [Fact]
    public async Task SynthesisMayNotCiteRawReferenceOmittedFromAllValidatedUpstreamOutputs()
    {
        var f = new Harness([new string('a', 3000), new string('b', 3000), new string('c', 1)], context: 5000, output: 128,
            estimator: new CharEstimator(), limits: new(MaxIntermediateRequestChars: 128));
        f.Provider.Events = (_, req) => RawItems(req).Length > 0 ?
            [AiProviderEvent.Delta(Answer(req)), AiProviderEvent.Finish(AiProviderFinishReason.Completed)] :
            [AiProviderEvent.Delta("主题：洗白未传递的出处 [M000003]"), AiProviderEvent.Finish(AiProviderFinishReason.Completed)];
        var plan = f.Plan();
        var outcome = await f.Execute(plan, f.Workflow.Confirm(plan, true));
        Assert.False(outcome.Result.IsComplete);
        Assert.Equal("AI_UNVERIFIED_OUTPUT", outcome.Coverage.EndReason);
        Assert.DoesNotContain("M000003", outcome.Coverage.Requests[^1].InheritedVerifiedRefIds);
        Assert.Empty(outcome.Coverage.Requests[^1].RawEvidenceRefIds);
    }

    [Theory]
    [InlineData(AiProviderFinishReason.OutputLimit)] [InlineData(AiProviderFinishReason.Refused)]
    [InlineData(AiProviderFinishReason.Interrupted)] [InlineData(AiProviderFinishReason.Error)]
    [InlineData(AiProviderFinishReason.UnsupportedContent)] [InlineData(AiProviderFinishReason.Cancelled)]
    public async Task ProviderNonSuccessKeepsBoundedIncompleteDraftAndDoesNotRetry(AiProviderFinishReason finish)
    {
        var f = new Harness();
        f.Provider.Events = (_, _) => [AiProviderEvent.Delta("合成未完成草稿"), AiProviderEvent.Finish(finish)];
        var plan = f.Plan();
        var outcome = await f.Execute(plan, f.Workflow.Confirm(plan, true));
        Assert.False(outcome.Result.IsComplete);
        Assert.Contains("合成未完成草稿", outcome.Result.PlainText);
        Assert.Equal(finish == AiProviderFinishReason.OutputLimit, outcome.Result.OutputTruncated);
        Assert.Single(f.Provider.Requests);
        Assert.Equal(0, outcome.Coverage.CompletedRequests);
        Assert.Equal(finish, outcome.Coverage.Requests[0].FinishReason);
    }

    [Fact]
    public async Task DisconnectDuplicateFinishAndRawProviderExceptionsNeverLeakOrComplete()
    {
        foreach (int mode in new[] { 0, 1, 2 })
        {
            var f = new Harness();
            f.Provider.Events = (_, _) => mode switch
            {
                0 => [AiProviderEvent.Delta("合成断流草稿")],
                1 => [AiProviderEvent.Finish(AiProviderFinishReason.Completed), AiProviderEvent.Finish(AiProviderFinishReason.Completed)],
                _ => throw new InvalidOperationException("synthetic-private-key-and-body"),
            };
            var plan = f.Plan();
            var outcome = await f.Execute(plan, f.Workflow.Confirm(plan, true));
            Assert.False(outcome.Result.IsComplete);
            Assert.DoesNotContain("synthetic-private", string.Join("\n", outcome.Result.Warnings));
            Assert.Single(f.Provider.Requests);
        }
    }

    [Theory]
    [InlineData("主题：只有一个栏目 [M000001]")]
    [InlineData("主题：有出处 [M000001]\n结论：\n分歧与未决事项：")]
    [InlineData("主题：有出处 [M000001]\n结论：[M000001]\n分歧与未决事项：[M000001]")]
    public async Task MissingFinalRequiredSectionsCannotReportTaskSuccess(string text)
    {
        var f = new Harness();
        f.Provider.Events = (_, _) => [AiProviderEvent.Delta(text), AiProviderEvent.Finish(AiProviderFinishReason.Completed)];
        var plan = f.Plan();
        var outcome = await f.Execute(plan, f.Workflow.Confirm(plan, true));
        Assert.False(outcome.Result.IsComplete);
        Assert.Contains(outcome.Result.Warnings, w => w.Contains("全部栏目", StringComparison.Ordinal));
    }

    [Theory]
    [InlineData(false)] [InlineData(true)]
    public async Task NecessaryRawRereadFailuresHaveFixedSafeErrors(bool context)
    {
        var f = context ? new Harness() : new Harness([new string('a', 3000), new string('b', 3000)],
            context: 5000, output: 128, estimator: new CharEstimator(), limits: new(MaxIntermediateRequestChars: 128));
        f.Worker.FailContext = context; f.Worker.FailEvidence = !context;
        var plan = f.Plan(context ? new(AiTaskKind.Summary) : new(AiTaskKind.Question, "合成问题？"));
        var outcome = await f.Execute(plan, f.Workflow.Confirm(plan, true));
        Assert.False(outcome.Result.IsComplete);
        Assert.Equal(context ? "AI_CITATION_READ_FAILED" : "AI_EVIDENCE_READ_FAILED", outcome.Coverage.EndReason);
        Assert.DoesNotContain("synthetic-sensitive", string.Join("\n", outcome.Result.Warnings));
        if (!context) Assert.Equal(plan.ChunkCount, f.Provider.Requests.Count); // Stop before raw review/synthesis, no retries.
    }

    [Fact]
    public async Task ChangedOriginalDisablesNavigationAndCompleteStatus()
    {
        var f = new Harness();
        f.Worker.ChangedContext = true;
        var plan = f.Plan();
        var outcome = await f.Execute(plan, f.Workflow.Confirm(plan, true));
        Assert.False(outcome.Result.IsComplete);
        Assert.All(outcome.Result.Paragraphs, p => { Assert.False(p.IsVerified); Assert.Empty(p.RefIds); });
    }

    [Fact]
    public async Task IntermediateFinalAndCitationBudgetsAreEnforcedWithoutSuccessTruncation()
    {
        foreach (int mode in new[] { 0, 1, 2 })
        {
            var limits = mode switch
            {
                0 => new AiWorkflowLimits(MaxResultChars: 20),
                1 => new AiWorkflowLimits(MaxIntermediateChars: 30, MaxIntermediateRequestChars: 128),
                _ => new AiWorkflowLimits(MaxCitationOccurrences: 1),
            };
            var f = mode == 1 ? new Harness([new string('a', 3000), new string('b', 3000)], context: 5000,
                output: 128, estimator: new CharEstimator(), limits: limits) : new Harness(limits: limits);
            var plan = f.Plan();
            var outcome = await f.Execute(plan, f.Workflow.Confirm(plan, true));
            Assert.False(outcome.Result.IsComplete);
            Assert.Equal("AI_BUDGET_EXCEEDED", outcome.Coverage.EndReason);
            Assert.InRange(outcome.Result.PlainText.Length, 0, limits.MaxResultChars);
            if (mode != 2) Assert.True(outcome.Result.OutputTruncated);
            Assert.Single(f.Provider.Requests);
        }
    }

    [Fact]
    public void InputAndWorstCaseHierarchyRequestBudgetsAreRejectedBeforeConsent()
    {
        var tiny = new Harness(context: 512, output: 128);
        Assert.Equal("AI_BUDGET_EXCEEDED", Assert.Throws<AiWorkflowException>(() => tiny.Plan()).Code);
        var total = new Harness(Enumerable.Range(0, 33).Select(_ => new string('a', 3000)).ToArray(),
            context: 5000, output: 128, estimator: new CharEstimator(), limits: new(MaxIntermediateRequestChars: 128));
        Assert.Equal("AI_BUDGET_EXCEEDED", Assert.Throws<AiWorkflowException>(() => total.Plan(new(AiTaskKind.Question, "合成问题"))).Code);
        Assert.Equal(0, total.Factory.Resolutions);
        Assert.Empty(total.Provider.Requests);
        var hierarchy = new Harness([new string('a', 3000), new string('b', 3000)], context: 5000, output: 128,
            estimator: new CharEstimator(), limits: new(MaxRequests: 2, MaxIntermediateRequestChars: 128));
        Assert.Equal("AI_BUDGET_EXCEEDED", Assert.Throws<AiWorkflowException>(() => hierarchy.Plan()).Code);
        Assert.Empty(hierarchy.Provider.Requests);
    }

    [Theory]
    [InlineData("cancel")] [InlineData("external")] [InlineData("invalidate")] [InlineData("config")] [InlineData("source")] [InlineData("timeout")] [InlineData("worker")]
    public async Task LateContentAfterCancellationOrSourceConfigChangeIsNeverCommitted(string mode)
    {
        var f = new Harness();
        using var external = new CancellationTokenSource();
        var entered = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var release = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        f.Provider.Events = (_, _) => [AiProviderEvent.Delta("ACCEPTED-DRAFT"), AiProviderEvent.Delta("LATE-PRIVATE-TEXT"),
            AiProviderEvent.Finish(AiProviderFinishReason.Completed)];
        f.Provider.BeforeEvent = async (_, index) => { if (index == 1) { entered.TrySetResult(); await release.Task; } };
        var updates = new List<AiWorkflowUpdate>();
        var plan = f.Plan();
        var ticket = f.Workflow.Confirm(plan, true);
        var running = f.Execute(plan, ticket, new InlineProgress(updates.Add), external.Token);
        await entered.Task;
        switch (mode)
        {
            case "cancel": f.Workflow.Cancel(); break;
            case "external": external.Cancel(); break;
            case "invalidate": f.Workflow.Invalidate(); break;
            case "config": f.Current = f.Current with { Settings = f.Settings with { ApiKey = "changed-same-version" } }; break;
            case "source": f.Current = f.Current with { SourceSessionId = "changed-session" }; break;
            case "worker": f.Current = f.Current with { WorkerAvailable = false }; break;
            case "timeout": f.Clock.Advance(TimeSpan.FromMinutes(30)); break;
        }
        release.TrySetResult();
        var outcome = await running;
        Assert.False(outcome.Result.IsComplete);
        Assert.DoesNotContain("LATE-PRIVATE-TEXT", outcome.Result.PlainText);
        Assert.DoesNotContain(updates, u => u.TextDelta.Contains("LATE-PRIVATE-TEXT", StringComparison.Ordinal));
        Assert.Contains("ACCEPTED-DRAFT", outcome.Result.PlainText);
        Assert.Single(f.Provider.Requests);
        Assert.All(updates, u => Assert.False(f.Workflow.CanApplyUpdate(u, f.Current)));
        if (mode is "invalidate" or "config" or "source" or "worker")
        {
            Assert.Equal(AiRunState.Stale, outcome.Result.State);
            Assert.False(f.Workflow.IsCurrent(outcome.RunId, f.Current));
        }
        else if (mode == "timeout") Assert.Equal("AI_RUN_TIMEOUT", outcome.Coverage.EndReason);
        else Assert.Equal(AiRunState.Cancelled, outcome.Result.State);
    }

    [Fact]
    public async Task ConcurrentRunsAreRejectedAndUsageIsOnlyReportedWhenActuallyAvailable()
    {
        var f = new Harness();
        var entered = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var release = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        f.Provider.Events = (_, req) => [AiProviderEvent.Delta(Answer(req)), AiProviderEvent.Finish(AiProviderFinishReason.Completed, new(31, 17))];
        f.Provider.BeforeEvent = async (_, index) => { if (index == 0) { entered.TrySetResult(); await release.Task; } };
        var plan = f.Plan();
        var ticket = f.Workflow.Confirm(plan, true);
        var running = f.Execute(plan, ticket);
        await entered.Task;
        await Assert.ThrowsAsync<AiWorkflowException>(() => f.Execute(plan, ticket));
        Assert.Throws<AiWorkflowException>(() => f.Plan());
        release.TrySetResult();
        var outcome = await running;
        Assert.True(outcome.Result.IsComplete);
        Assert.True(outcome.Coverage.UsageComplete);
        Assert.Equal(31, outcome.Coverage.InputTokensReported);
        Assert.Equal(17, outcome.Coverage.OutputTokensReported);
        Assert.Single(f.Provider.Requests);
    }
}
