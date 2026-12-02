using System.Globalization;
using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services.Ai;
using Xunit;

namespace NativeApp.Tests;

public sealed partial class AiWorkflowTests
{
    [Fact]
    public async Task ExactlySixtyFourRequestsIncludesTheFinalSynthesisAndNextBoundaryIsRefusedLocally()
    {
        var f = new Harness(Enumerable.Range(0, 63).Select(_ => new string('x', 34_000)).ToArray(),
            context: 40_000, output: 128, estimator: new CharEstimator(), limits: new(MaxIntermediateRequestChars: 128));
        var plan = f.Plan();
        Assert.Equal(63, plan.ChunkCount);
        Assert.Equal(64, plan.PlannedRequests);
        var outcome = await f.Execute(plan, f.Workflow.Confirm(plan, true));
        Assert.True(outcome.Result.IsComplete, string.Join("|", outcome.Result.Warnings));
        Assert.Equal(64, f.Provider.Requests.Count);
        Assert.Equal(63, outcome.Coverage.CompletedMessages);
        for (int index = 0; index < f.Provider.Requests.Count; index++)
        {
            var request = f.Provider.Requests[index];
            int estimate = request.SystemPrompt.Length + request.UserPrompt.Length + 64;
            Assert.True(estimate <= plan.Requests[index].EstimatedInputTokens);
            Assert.True(estimate + f.Settings.MaxOutputTokens + Math.Max(plan.Limits.PromptSafetyTokens,
                f.Settings.ContextTokenLimit / 10) <= f.Settings.ContextTokenLimit);
        }
        var tooMany = new Harness(Enumerable.Range(0, 64).Select(_ => new string('x', 34_000)).ToArray(),
            context: 40_000, output: 128, estimator: new CharEstimator(), limits: new(MaxIntermediateRequestChars: 128));
        Assert.Equal("AI_BUDGET_EXCEEDED", Assert.Throws<AiWorkflowException>(() => tooMany.Plan()).Code);
        Assert.Empty(tooMany.Provider.Requests);
    }

    [Fact]
    public async Task BothProtocolsUseTheSameWorkflowWithoutSdkLeakingToConsumer()
    {
        var f = new Harness();
        f.Provider.Protocol = AiProtocolKind.Anthropic;
        var settings = f.Settings with { Protocol = AiProtocolKind.Anthropic, Endpoint = "https://anthropic-synthetic.invalid" };
        f.Current = f.Current with { Settings = settings };
        var plan = f.Workflow.Plan(f.Scope, new(AiTaskKind.Extraction), settings);
        var outcome = await f.Execute(plan, f.Workflow.Confirm(plan, true));
        Assert.True(outcome.Result.IsComplete, string.Join("|", outcome.Result.Warnings));
        Assert.Equal(AiProtocolKind.Anthropic, plan.Protocol);
        Assert.Single(f.Provider.Requests);
    }

    [Fact]
    public async Task CancellationFinishesLocallyWhileProviderIgnoresTokenAndNeverSubmitsItsLateText()
    {
        var f = new Harness();
        var entered = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var release = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        f.Provider.BeforeEvent = async (_, _) => { entered.TrySetResult(); await release.Task; };
        var updates = new List<AiWorkflowUpdate>();
        var plan = f.Plan();
        var running = f.Execute(plan, f.Workflow.Confirm(plan, true), new InlineProgress(updates.Add));
        await entered.Task;
        f.Workflow.Cancel();
        AiWorkflowOutcome outcome;
        try { outcome = await running.WaitAsync(TimeSpan.FromSeconds(2)); }
        finally { release.TrySetResult(); }
        Assert.Equal(AiRunState.Cancelled, outcome.Result.State);
        Assert.False(outcome.Result.IsComplete);
        Assert.Empty(outcome.Result.PlainText);
        Assert.DoesNotContain(updates, u => u.TextDelta.Length > 0);
        Assert.All(updates, u => Assert.False(f.Workflow.CanApplyUpdate(u, f.Current)));
    }

    [Fact]
    public async Task ExternalCancellationRejectsAlreadyQueuedProgressEvenBeforeProviderResumes()
    {
        var f = new Harness();
        var entered = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var release = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        f.Provider.Events = (_, req) => [AiProviderEvent.Delta("ACCEPTED-DRAFT"), AiProviderEvent.Delta("LATE-DRAFT"),
            AiProviderEvent.Finish(AiProviderFinishReason.Completed)];
        f.Provider.BeforeEvent = async (_, index) => { if (index == 1) { entered.TrySetResult(); await release.Task; } };
        using var token = new CancellationTokenSource();
        var pending = new List<AiWorkflowUpdate>();
        var plan = f.Plan();
        var running = f.Execute(plan, f.Workflow.Confirm(plan, true), new InlineProgress(pending.Add), token.Token);
        await entered.Task;
        token.Cancel();
        Assert.All(pending, update => Assert.False(f.Workflow.CanApplyUpdate(update, f.Current)));
        try
        {
            var outcome = await running.WaitAsync(TimeSpan.FromSeconds(2));
            Assert.Equal(AiRunState.Cancelled, outcome.Result.State);
            Assert.DoesNotContain("LATE-DRAFT", outcome.Result.PlainText);
        }
        finally { release.TrySetResult(); }
    }

    [Fact]
    public async Task TransportFragmentsAndWorkflowPiecesAreBothCountedWithoutDuplicateMessageIdentity()
    {
        var clock = new Clock();
        var fragments = new[]
        {
            new AiMessageFragment("M000001", 0, 2, "Synthetic", "2026-11-29T00:00:00Z", "text", new string('a', 5000)),
            new AiMessageFragment("M000001", 1, 2, "Synthetic", "2026-11-29T00:00:00Z", "text", new string('b', 5000)),
            new AiMessageFragment("M000002", 0, 1, "Synthetic", "2026-11-29T00:00:00Z", "text", "最后一条合成内容"),
        };
        var f = new Harness(scope: Snapshot(clock.GetUtcNow(), fragments), context: 5000, output: 128,
            estimator: new CharEstimator(), limits: new(MaxIntermediateRequestChars: 128));
        var plan = f.Plan();
        var outcome = await f.Execute(plan, f.Workflow.Confirm(plan, true));
        Assert.True(outcome.Result.IsComplete, string.Join("|", outcome.Result.Warnings));
        Assert.Equal(2, outcome.Coverage.CompletedMessages);
        Assert.Equal(3, outcome.Coverage.CompletedFragments);
        Assert.True(outcome.Coverage.Fragments.Length > 3);
        Assert.All(outcome.Coverage.Fragments.Where(p => p.RefId == "M000001"), p => Assert.Equal(2, p.FragmentCount));
        var raw = f.Provider.Requests.SelectMany(RawItems).ToArray();
        foreach (var original in fragments)
            Assert.Equal(original.Content, string.Concat(raw.Where(p => p.GetProperty("refId").GetString() == original.RefId &&
                p.GetProperty("fragmentIndex").GetInt32() == original.FragmentIndex).Select(p => p.GetProperty("content").GetString())));
    }

    [Fact]
    public void InputMetadataBudgetAndConservativeDefaultTokenEstimatorAreExplicit()
    {
        var f = new Harness(limits: new(MaxInputBytes: 100));
        Assert.Equal("AI_BUDGET_EXCEEDED", Assert.Throws<AiWorkflowException>(() => f.Plan()).Code);
        Assert.Equal(0, f.Factory.Resolutions);
        var estimate = new AiUtf8TokenEstimator();
        Assert.Equal(System.Text.Encoding.UTF8.GetByteCount("a汉🙂"), estimate.EstimateTokens("a汉🙂"));
        Assert.True(estimate.EstimateUpperBound(4) >= estimate.EstimateTokens("a汉🙂"));
    }

    [Fact]
    public async Task HugeUntrustedUsageCannotOverflowOrTurnUnknownBillingIntoSuccessClaim()
    {
        var f = new Harness([new string('a', 3000), new string('b', 3000)], context: 5000, output: 128,
            estimator: new CharEstimator(), limits: new(MaxIntermediateRequestChars: 128));
        f.Provider.Events = (_, req) => [AiProviderEvent.Delta(Answer(req)),
            AiProviderEvent.Finish(AiProviderFinishReason.Completed, new(long.MaxValue, long.MaxValue))];
        var plan = f.Plan();
        var outcome = await f.Execute(plan, f.Workflow.Confirm(plan, true));
        Assert.True(outcome.Result.IsComplete);
        Assert.False(outcome.Coverage.UsageComplete);
        Assert.True(outcome.Coverage.InputTokensReported >= 0);
    }

    [Fact]
    public async Task ContextRpcCannotFitAnOversizedWholeTargetSoWorkflowFailsSafeInsteadOfUsingFrozenEvidenceAsLiveProof()
    {
        var clock = new Clock();
        var fragments = new[]
        {
            new AiMessageFragment("M000001", 0, 2, "Synthetic", "2026-11-29T00:00:00Z", "text", new string('a', 275_000)),
            new AiMessageFragment("M000001", 1, 2, "Synthetic", "2026-11-29T00:00:00Z", "text", new string('b', 275_000)),
        };
        var f = new Harness(scope: Snapshot(clock.GetUtcNow(), fragments), context: 40_000, output: 128,
            limits: new(MaxIntermediateRequestChars: 128));
        var plan = f.Plan();
        Assert.InRange(plan.PlannedRequests, 2, 64);
        var outcome = await f.Execute(plan, f.Workflow.Confirm(plan, true));
        Assert.False(outcome.Result.IsComplete);
        Assert.Equal("AI_CITATION_READ_FAILED", outcome.Coverage.EndReason);
        Assert.Equal(1, outcome.Coverage.CompletedMessages);
        Assert.All(outcome.Result.Paragraphs, p => Assert.False(p.IsVerified));
    }

    [Fact]
    public async Task PartialParsingCoverageIsNotTheSameAsCompleteFrozenRange()
    {
        var clock = new Clock();
        var original = Snapshot(clock.GetUtcNow(), ["合成复杂消息可见正文"]);
        var scope = new AiScopeSnapshot(original.Manifest with { Coverage = AiCoverage.Create(false, 1, ["复杂消息解析不完整"]) }, original.Fragments);
        var f = new Harness(scope: scope);
        var plan = f.Plan();
        var outcome = await f.Execute(plan, f.Workflow.Confirm(plan, true));
        Assert.False(outcome.Result.IsComplete);
        Assert.Contains(outcome.Result.Warnings, w => w.Contains("复杂消息解析不完整", StringComparison.Ordinal));
        Assert.Equal(1, outcome.Coverage.CompletedMessages);
    }
}
