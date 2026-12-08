using System.Diagnostics;
using System.Runtime.CompilerServices;
using System.Text;
using System.Text.Json;
using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services;
using WechatMemory.NativeApp.Services.Ai;
using WechatMemory.NativeApp.ViewModels;
using Xunit;

namespace NativeApp.Tests;

public sealed class AiViewModelTests
{
    [Fact]
    public async Task CompleteLocalPreviewAndExplicitConsentAreRequiredAndNeverHoldGlobalBusy()
    {
        await using var app = new TestApp();
        await app.Initialize();
        Assert.Empty(app.Provider.Requests);
        Assert.Empty(app.Vm.Ai.ConsentSummary);
        Assert.Equal("日期范围不继承关键词。", app.Vm.Ai.ScopeNotice);
        await app.Vm.Ai.PrepareAsync(AiTaskKind.Summary);
        var ai = app.Vm.Ai;
        Assert.Equal(AiRunState.AwaitingConsent, ai.State);
        Assert.False(app.Vm.IsBusy);
        Assert.True(app.Vm.CanExport);
        Assert.True(app.Vm.CanUseGlobalSearch);
        Assert.Equal(3, ai.PreviewFragments.Count);
        Assert.Contains("synthetic.invalid", ai.ConsentSummary);
        Assert.Contains("3 条消息", ai.ConsentSummary);
        Assert.Contains("UTF-8", ai.ConsentSummary);
        Assert.Empty(app.Provider.Requests);
        await ai.ConfirmAsync(false);
        Assert.Empty(app.Provider.Requests);
        await ai.ConfirmAsync(true);
        Assert.Empty(app.Provider.Requests);
        await ai.PrepareAsync(AiTaskKind.Summary);
        await ai.ConfirmAsync(true);
        Assert.Equal(AiRunState.Completed, ai.State);
        Assert.Contains("未知", ai.CoverageText);
        Assert.Single(ai.CitationButtons);
        Assert.Single(app.Provider.Requests);
        Assert.DoesNotContain("synthetic-source-1", app.Provider.Requests[0].UserPrompt);
        Assert.DoesNotContain("synthetic-row-", app.Provider.Requests[0].UserPrompt);
        Assert.DoesNotContain("synthetic-key-not-real", app.WorkerRequestsText());
    }

    [Fact]
    public async Task AppliedDatesNotUnappliedEditsAndNoKeywordPredicateInAiRange()
    {
        await using var app = new TestApp(); await app.Initialize();
        var vm = app.Vm;
        vm.StartDate = Date(10, 1); vm.EndDate = Date(10, 31); vm.SearchQuery = "needle";
        await vm.ApplyFiltersCommand.ExecuteAsync(null);
        vm.StartDate = Date(11, 20); vm.EndDate = Date(11, 28); vm.SearchQuery = "unsaved";
        vm.Ai.UseAppliedDates();
        Assert.Equal(Date(10, 1), vm.Ai.StartDate);
        Assert.Equal(Date(10, 31), vm.Ai.EndDate);
        await vm.Ai.PrepareAsync(AiTaskKind.Summary);
        var payload = Assert.Single(app.Requests("prepare_ai_scope"));
        Assert.Equal("2026-10-01", payload.GetProperty("startDate").GetString());
        Assert.Equal("2026-10-31", payload.GetProperty("endDate").GetString());
        Assert.False(payload.TryGetProperty("query", out _));
        Assert.False(payload.TryGetProperty("rowTokens", out _));
        Assert.Contains("不限搜索命中", vm.Ai.ConsentSummary);
        Assert.Empty(app.Provider.Requests);
    }

    [Fact]
    public async Task SelectionSurvivesTwentyPageEvictionAndEqualPublicIdsRemainIndependent()
    {
        await using var app = new TestApp("many"); await app.Initialize();
        var vm = app.Vm;
        var first = vm.Messages[0]; var second = vm.Messages[1];
        Assert.Equal(first.Id, second.Id);
        Assert.NotEqual(first.RowToken, second.RowToken);
        Assert.True(vm.Ai.ToggleSelection(first, true));
        Assert.True(vm.Ai.ToggleSelection(second, true));
        for (int i = 0; i < 21; ++i) await vm.NextMessageBatchCommand.ExecuteAsync(null);
        Assert.Equal(20, vm.VisibleMessagePageCount);
        Assert.DoesNotContain(vm.Messages, row => row.RowToken == first.RowToken);
        Assert.Equal(2, vm.Ai.SelectedCount);
        Assert.True(vm.Ai.IsSelected(first));
        Assert.True(vm.Ai.IsSelected(second));
        Assert.Equal($"已选 2 条 · 同会话跨页保留 · {AiBudgets.ScopeLifetime.TotalHours:0.##} 小时内有效", vm.Ai.SelectionSummary);
        vm.Ai.ScopeModeIndex = 1;
        Assert.Equal("仅分析选中消息，不混入日期条件。", vm.Ai.ScopeNotice);
        vm.Ai.StartDate = Date(11, 28); vm.Ai.EndDate = Date(11, 1); // Selection must ignore even invalid dates.
        await vm.Ai.PrepareAsync(AiTaskKind.Summary);
        Assert.Equal(AiRunState.AwaitingConsent, vm.Ai.State);
        var p = Assert.Single(app.Requests("prepare_ai_scope"));
        Assert.Equal("selection", p.GetProperty("mode").GetString());
        Assert.Equal(JsonValueKind.Null, p.GetProperty("startDate").ValueKind);
        Assert.Equal(JsonValueKind.Null, p.GetProperty("endDate").ValueKind);
        Assert.Equal(new[] { first.RowToken, second.RowToken }, p.GetProperty("rowTokens").EnumerateArray().Select(x => x.GetString()));
        Assert.Equal(2, vm.Ai.PreviewFragments.Count);
        Assert.False(vm.IsBusy);
    }

    [Fact]
    public void PresentationClonesNeverInheritWorkerIdentityAndOptionalProjectionParsesIt()
    {
        using var json = JsonDocument.Parse("{\"rowToken\":\"opaque-row-a\",\"displayKind\":\"quote\"}");
        var original = MessageProjectionReader.Read(json.RootElement, new ChatMessage("same", "s", "2026-11-25T00:00:00Z", "same", "text"));
        Assert.Equal("opaque-row-a", original.RowToken);
        var clone = original with { IsContextFocus = true };
        Assert.Null(clone.RowToken);
        Assert.Equal("quote", clone.DisplayKind);
        var unreferenced = MessageProjectionReader.Read(JsonSerializer.SerializeToElement(new { }), new ChatMessage("same", "s", "2026-11-25T00:00:00Z", "same", "text"));
        Assert.Null(unreferenced.RowToken);
    }

    [Theory]
    [InlineData("unsupported-global")]
    [InlineData("unsupported-source")]
    [InlineData("missing-source-capabilities")]
    public async Task BothGlobalAndSelectedSourceCapabilitiesAreRequired(string scenario)
    {
        await using var app = new TestApp(scenario); await app.Initialize();
        Assert.False(app.Vm.Ai.CanPrepare);
        Assert.Contains("不支持", app.Vm.Ai.CapabilityNotice);
        await app.Vm.Ai.PrepareAsync(AiTaskKind.Summary);
        Assert.Empty(app.Requests("prepare_ai_scope")); Assert.Empty(app.Provider.Requests);
    }

    [Theory]
    [InlineData("selection-expired")]
    [InlineData("read-failed")]
    public async Task FailedScopeNeverSendsPartialSelectionOrLeaksWorkerError(string scenario)
    {
        await using var app = new TestApp(scenario); await app.Initialize();
        Assert.True(app.Vm.Ai.ToggleSelection(app.Vm.Messages[0], true));
        app.Vm.Ai.ScopeModeIndex = 1;
        await app.Vm.Ai.PrepareAsync(AiTaskKind.Summary);
        Assert.Equal(AiRunState.Failed, app.Vm.Ai.State);
        Assert.DoesNotContain("SECRET-RAW", app.Vm.Ai.Status);
        Assert.Equal(1, app.Vm.Ai.SelectedCount);
        await app.Vm.Ai.ConfirmAsync(true);
        Assert.Empty(app.Provider.Requests);
    }

    [Fact]
    public async Task EmptyScopeStopsLocallyAndDisablesConsent()
    {
        await using var app = new TestApp("empty"); await app.Initialize();
        await app.Vm.Ai.PrepareAsync(AiTaskKind.Summary);
        Assert.Equal(AiRunState.Idle, app.Vm.Ai.State);
        Assert.Contains("为空", app.Vm.Ai.Status);
        Assert.False(app.Vm.Ai.CanConfirm);
        await app.Vm.Ai.ConfirmAsync(true);
        Assert.Empty(app.Provider.Requests);
    }

    [Fact]
    public async Task UnsavedConfigurationEditsRevokeConsentAndCancelLateRunAndKeepProfilesIndependent()
    {
        await using var app = new TestApp(); await app.Initialize();
        var ai = app.Vm.Ai;
        await ai.PrepareAsync(AiTaskKind.Summary);
        ai.Anthropic.Model = "synthetic-anthropic-edit";
        Assert.True(ai.SettingsDirty); Assert.False(ai.CanConfirm);
        await ai.ConfirmAsync(true); Assert.Empty(app.Provider.Requests);
        Assert.Equal("synthetic-model", ai.OpenAi.Model);
        Assert.True(await ai.SaveSettingsAsync());
        await ai.PrepareAsync(AiTaskKind.Summary);
        app.Provider.Pause = true;
        Task run = ai.ConfirmAsync(true);
        await app.Provider.Started.Task.WaitAsync(TimeSpan.FromSeconds(5));
        Assert.False(app.Vm.IsBusy);
        Assert.True(app.Vm.CanApplyFilters);
        ai.OpenAi.ApiKey = "synthetic-new-key-not-real";
        Assert.Equal(AiRunState.Stale, ai.State);
        app.Provider.Continue.TrySetResult();
        await run;
        Assert.DoesNotContain("LATE-DELTA", ai.ResultText);
        Assert.Equal(AiRunState.Stale, ai.State);
        Assert.Empty(ai.CitationButtons);
        Assert.DoesNotContain("synthetic-new-key-not-real", app.WorkerRequestsText());
    }

    [Fact]
    public async Task LateModelNotificationAfterSuccessfulSaveStillRevokesFreshConsent()
    {
        await using var app = new TestApp(); await app.Initialize();
        var ai = app.Vm.Ai;
        Assert.True(await ai.SaveSettingsAsync());
        await ai.PrepareAsync(AiTaskKind.Summary);
        Assert.True(ai.CanConfirm);
        // The synchronous UI event does not replace the normal late-change
        // protection: a genuinely later TextChanged/Edited must still revoke.
        ai.Anthropic.Model = "synthetic-late-visible-model";
        Assert.True(ai.SettingsDirty);
        Assert.False(ai.CanPrepare);
        Assert.False(ai.CanConfirm);
        Assert.Null(ai.PendingPlan);
        await ai.ConfirmAsync(true);
        Assert.Empty(app.Provider.Requests);
    }

    [Fact]
    public async Task OrdinaryConversationSwitchKeepsFrozenScopeAndHttpDoesNotOwnOperationGate()
    {
        await using var app = new TestApp(); await app.Initialize();
        var vm = app.Vm;
        await vm.Ai.PrepareAsync(AiTaskKind.Summary);
        app.Provider.Pause = true;
        Task run = vm.Ai.ConfirmAsync(true);
        await app.Provider.Started.Task.WaitAsync(TimeSpan.FromSeconds(5));
        Assert.False(vm.IsBusy);
        vm.SelectedConversation = vm.Conversations[1];
        await vm.ApplyFiltersCommand.ExecutionTask!;
        Assert.False(vm.IsBusy);
        Assert.Equal("conv-1", vm.Ai.PreparedScope!.Manifest.Conversation.Id);
        Assert.Contains("另一会话", vm.Ai.ScopeNotice);
        Assert.Contains("合成会话一", vm.Ai.ScopeSummary);
        app.Provider.Continue.TrySetResult(); await run;
        Assert.Equal(AiRunState.Completed, vm.Ai.State);
        Assert.Equal("conv-2", vm.SelectedConversation!.Id);
    }

    [Fact]
    public async Task SourceInvalidationStartsBeforeImportRpcAndLateDeltaCannotCommit()
    {
        await using var app = new TestApp("pause-import"); await app.Initialize();
        var vm = app.Vm;
        await vm.Ai.PrepareAsync(AiTaskKind.Summary);
        app.Provider.Pause = true;
        Task run = vm.Ai.ConfirmAsync(true);
        await app.Provider.Started.Task.WaitAsync(TimeSpan.FromSeconds(5));
        Task import = vm.ImportJsonAsync(app.PathFor("synthetic.json"));
        await app.LocalPaused.Task.WaitAsync(TimeSpan.FromSeconds(5));
        Assert.Equal(AiRunState.Stale, vm.Ai.State);
        Assert.False(vm.Ai.CanNavigateCitations);
        Assert.Null(vm.Ai.PendingPlan);
        Assert.Equal("synthetic-source-1", vm.SourceSessionId); // Worker has not committed replacement yet.
        app.Provider.Continue.TrySetResult(); await run;
        Assert.DoesNotContain("LATE-DELTA", vm.Ai.ResultText);
        app.ReleaseLocal(); await import;
        Assert.Equal("synthetic-offline-2", vm.SourceSessionId);
        Assert.False(vm.Ai.CanNavigateCitations);
    }

    [Fact]
    public async Task CitationFocusUsesVerifiedIndexNotDuplicateIdAndReturnRestoresExactWindowAndScroll()
    {
        await using var app = new TestApp(); await app.Initialize();
        var vm = app.Vm;
        var messages = vm.Messages.ToArray();
        await vm.Ai.PrepareAsync(AiTaskKind.Summary); await vm.Ai.ConfirmAsync(true);
        Assert.True(await vm.OpenAiCitationAsync("M000001", 123.75));
        Assert.True(vm.IsAiCitationContext); Assert.True(vm.IsContextMode);
        Assert.Equal(1, vm.ContextFocusIndex);
        Assert.Equal("duplicate-public-id", vm.ContextMessages[0].Id);
        Assert.Equal("duplicate-public-id", vm.ContextMessages[1].Id);
        Assert.Equal("合成正文 row-0", vm.ContextMessages[1].Content);
        Assert.Single(vm.ContextMessages, x => x.IsContextFocus);
        Assert.All(vm.ContextMessages, x => Assert.Null(x.RowToken));
        Assert.All(vm.ContextMessages, x => Assert.Null(x.AttachmentPath));
        Assert.Empty(app.Requests("get_message_context")); // No forged global-search locator.
        Assert.False(vm.CanExport);
        Assert.True(vm.ReturnFromAiCitation());
        Assert.False(vm.IsContextMode); Assert.Equal(messages, vm.Messages);
        Assert.Equal(123.75, vm.AiReturnScrollOffset);
        Assert.True(vm.CanExport);
    }

    [Fact]
    public async Task CancelDrainsLocalRpcBeforeReleaseAndDoesNotKillSharedWorker()
    {
        await using var app = new TestApp("pause-prepare"); await app.Initialize();
        Task prepare = app.Vm.Ai.PrepareAsync(AiTaskKind.Summary);
        await app.LocalPaused.Task.WaitAsync(TimeSpan.FromSeconds(5));
        app.Vm.Ai.Cancel();
        Assert.True(app.Vm.Ai.IsStopping);
        Assert.False(app.Vm.IsBusy);
        app.ReleaseLocal(); await prepare;
        Assert.False(app.Vm.Ai.IsWorking);
        Assert.Equal(AiRunState.Cancelled, app.Vm.Ai.State);
        Assert.Empty(app.Provider.Requests);
        Assert.NotEmpty(app.Requests("release_ai_scope"));
        Assert.True(app.Vm.IsConnected);
        await app.Vm.RefreshMessagesCommand.ExecuteAsync(null);
        Assert.Equal("", app.Vm.Error);
    }

    [Fact]
    public async Task ClearRequiresExplicitReplacementAndSaveHasRealSuccessAndFailureFeedback()
    {
        await using var app = new TestApp(); await app.Initialize();
        var ai = app.Vm.Ai;
        await ai.PrepareAsync(AiTaskKind.Summary); await ai.ConfirmAsync(true);
        Assert.False(await ai.ClearResultAsync(false)); Assert.True(ai.HasResult);
        Assert.True(await ai.SaveResultAsync(app.PathFor("safe.md"), false));
        string saved = await File.ReadAllTextAsync(app.PathFor("safe.md"));
        Assert.Contains("原文摘录", saved); Assert.DoesNotContain("synthetic-row-", saved);
        Assert.DoesNotContain("synthetic-key-not-real", saved);
        Assert.False(await ai.SaveResultAsync(app.PathFor("missing/invalid.md"), false));
        Assert.Contains("无法安全保存", ai.Feedback);
        Assert.True(await ai.ClearResultAsync(true));
        Assert.False(ai.HasResult); Assert.Null(ai.PreparedScope);
        Assert.Contains("已清空", ai.Feedback); Assert.Empty(ai.CitationButtons);
    }

    [Fact]
    public async Task QuestionEditInvalidatesConsentAndEachNewQuestionHasNoPreviousAssistantHistory()
    {
        await using var app = new TestApp(); await app.Initialize();
        var ai = app.Vm.Ai;
        ai.Question = "第一个合成问题";
        await ai.PrepareAsync(AiTaskKind.Question);
        ai.Question = "修改后的合成问题";
        await ai.ConfirmAsync(true); Assert.Empty(app.Provider.Requests);
        await ai.PrepareAsync(AiTaskKind.Question); await ai.ConfirmAsync(true);
        int before = app.Requests("prepare_ai_scope").Count;
        ai.Question = "第二个独立合成问题";
        await ai.PrepareAsync(AiTaskKind.Question, true); await ai.ConfirmAsync(true);
        Assert.Equal(before, app.Requests("prepare_ai_scope").Count); // Valid local range is reusable.
        Assert.Equal(2, app.Provider.Requests.Count);
        Assert.Contains("第二个独立合成问题", app.Provider.Requests[1].UserPrompt);
        Assert.DoesNotContain("修改后的合成问题", app.Provider.Requests[1].UserPrompt);
        Assert.DoesNotContain("合成回答", app.Provider.Requests[1].UserPrompt);
    }

    [Fact]
    public async Task QueuedProgressAfterOutcomeCannotOverwriteVerifiedResult()
    {
        await using var app = new TestApp(); await app.Initialize();
        app.HoldUiUpdates = true;
        await app.Vm.Ai.PrepareAsync(AiTaskKind.Summary); await app.Vm.Ai.ConfirmAsync(true);
        Assert.Equal(AiRunState.Completed, app.Vm.Ai.State);
        string final = app.Vm.Ai.ResultText;
        while (app.UiQueue.TryDequeue(out var update)) update();
        Assert.Equal(final, app.Vm.Ai.ResultText);
        Assert.Equal(AiRunState.Completed, app.Vm.Ai.State);
    }

    [Fact]
    public async Task ExplicitConnectionTestOnlySendsFixedSyntheticTextAndNeverCurrentChat()
    {
        await using var app = new TestApp(); await app.Initialize();
        await app.Vm.Ai.PrepareAsync(AiTaskKind.Summary);
        await app.Vm.Ai.TestConnectionAsync(false); Assert.Empty(app.Provider.Requests);
        Assert.Contains("synthetic.invalid", app.Vm.Ai.ConnectionTestSummary);
        Assert.Contains("synthetic-model", app.Vm.Ai.ConnectionTestSummary);
        await app.Vm.Ai.TestConnectionAsync(true);
        var request = Assert.Single(app.Provider.Requests);
        Assert.Equal(AiConnectionTester.SyntheticUserPrompt, request.UserPrompt);
        Assert.Equal(AiConnectionTester.SyntheticSystemPrompt, request.SystemPrompt);
        Assert.DoesNotContain("合成正文", request.UserPrompt);
    }

    [Fact]
    public async Task ShutdownCancelsProviderRejectsLateTextAndReleasesScopeWithoutGlobalBusy()
    {
        await using var app = new TestApp(); await app.Initialize();
        await app.Vm.Ai.PrepareAsync(AiTaskKind.Summary);
        app.Provider.Pause = true;
        Task run = app.Vm.Ai.ConfirmAsync(true);
        await app.Provider.Started.Task.WaitAsync(TimeSpan.FromSeconds(5));
        await app.Vm.Ai.ShutdownAsync(TimeSpan.FromMilliseconds(100));
        Assert.True(app.Provider.ObservedCancellation);
        Assert.False(app.Vm.Ai.CanConfirm); Assert.False(app.Vm.Ai.CanNavigateCitations);
        app.Provider.Continue.TrySetResult(); await run;
        Assert.DoesNotContain("LATE-DELTA", app.Vm.Ai.ResultText);
        Assert.NotEmpty(app.Requests("release_ai_scope"));
        Assert.False(app.Vm.IsBusy);
    }

    [Fact]
    public async Task WorkerExitRevokesConfirmationBeforeQueuedDisconnectCallbackRuns()
    {
        await using var app = new TestApp(); await app.Initialize();
        await app.Vm.Ai.PrepareAsync(AiTaskKind.Summary);
        app.HoldUiUpdates = true;
        await app.ExitWorkerAsync();
        Assert.True(app.Vm.IsConnected); // Dispatcher deliberately has not processed the disconnect.
        Assert.NotEmpty(app.UiQueue);
        Assert.False(app.Vm.Ai.CanConfirm);
        await app.Vm.Ai.ConfirmAsync(true);
        Assert.Empty(app.Provider.Requests);
        Assert.False(app.Vm.Ai.CanNavigateCitations);
    }

    [Fact]
    public async Task WorkerExitDuringFirstChunkPreventsEverySubsequentProviderRequest()
    {
        await using var app = new TestApp("many"); await app.Initialize();
        await app.Vm.Ai.PrepareAsync(AiTaskKind.Summary);
        Assert.True(app.Vm.Ai.PendingPlan!.ChunkCount > 1);
        app.HoldUiUpdates = true; app.Provider.Pause = true;
        Task run = app.Vm.Ai.ConfirmAsync(true);
        await app.Provider.Started.Task.WaitAsync(TimeSpan.FromSeconds(5));
        await app.ExitWorkerAsync();
        Assert.Single(app.Provider.Requests);
        app.Provider.Continue.TrySetResult();
        await run.WaitAsync(TimeSpan.FromSeconds(10));
        Assert.Single(app.Provider.Requests);
        Assert.Equal(AiRunState.Stale, app.Vm.Ai.State);
        Assert.False(app.Vm.Ai.CanConfirm); Assert.False(app.Vm.Ai.CanNavigateCitations);
        app.DrainUiUpdates();
        Assert.DoesNotContain("LATE-DELTA", app.Vm.Ai.ResultText);
        Assert.False(app.Vm.Ai.IsWorking);
    }

    [Fact]
    public async Task DifferentWorkerInstanceCannotInheritConsentOrCachedScopeEvenWithSameSourceSession()
    {
        await using var app = new TestApp(); await app.Initialize();
        IWorkerRequestClient current = app.Worker;
        var ai = new AiAssistantViewModel(() => current, a => a(), new SyntheticSettingsStore(), app.Provider);
        ai.UpdateBrowser(new("demo", "synthetic-source-1", 1,
            new Conversation("conv-1", "合成会话一", 3, "direct"), new(null, null), null, true, true));
        try
        {
            await ai.PrepareAsync(AiTaskKind.Summary);
            string oldScope = ai.PreparedScope!.Manifest.ScopeId;
            current = new ForwardingWorker(app.Worker); // Same wire identity, different live client instance.
            Assert.False(ai.CanConfirm);
            await ai.ConfirmAsync(true); Assert.Empty(app.Provider.Requests);
            await ai.PrepareAsync(AiTaskKind.Summary, true);
            Assert.Equal(2, app.Requests("prepare_ai_scope").Count);
            Assert.NotEqual(oldScope, ai.PreparedScope!.Manifest.ScopeId);
            Assert.Empty(app.Provider.Requests);
            await ai.ConfirmAsync(true);
            Assert.Equal(AiRunState.Completed, ai.State);
        }
        finally { await ai.ShutdownAsync(); }
    }

    [Theory]
    [InlineData(AiErrorCodes.ScopeStale)]
    [InlineData(AiErrorCodes.ScopeExpired)]
    public async Task KnownInvalidCitationDropsCachedScopeAndFreshPreparationRecovers(string code)
    {
        await using var app = new TestApp(); await app.Initialize();
        var ai = app.Vm.Ai;
        await ai.PrepareAsync(AiTaskKind.Summary); await ai.ConfirmAsync(true);
        Assert.Equal(AiRunState.Completed, ai.State);
        string oldScope = ai.PreparedScope!.Manifest.ScopeId, oldText = ai.ResultText;
        File.WriteAllText(app.PathFor("context-error"), code);
        Assert.Null(await ai.ResolveCitationAsync("M000001"));
        Assert.Null(ai.PreparedScope); Assert.Null(ai.PendingPlan);
        Assert.Equal(AiRunState.Stale, ai.State);
        Assert.False(ai.CanNavigateCitations); Assert.Empty(ai.CitationButtons);
        Assert.Equal(oldText, ai.ResultText);
        Assert.Contains("失效", ai.CopyText());
        Assert.True(await ai.SaveResultAsync(app.PathFor("stale.md"), false));
        string saved = await File.ReadAllTextAsync(app.PathFor("stale.md"));
        Assert.Contains("未完成", saved); Assert.Contains("原文摘录", saved);
        File.Delete(app.PathFor("context-error"));
        int requests = app.Provider.Requests.Count;
        await ai.PrepareAsync(AiTaskKind.Summary, true);
        Assert.Equal(2, app.Requests("prepare_ai_scope").Count);
        Assert.NotEqual(oldScope, ai.PreparedScope!.Manifest.ScopeId);
        Assert.Equal(requests, app.Provider.Requests.Count);
        await ai.ConfirmAsync(true);
        Assert.Equal(AiRunState.Completed, ai.State);
    }

    [Theory]
    [InlineData(AiErrorCodes.ScopeStale)]
    [InlineData(AiErrorCodes.ScopeExpired)]
    [InlineData(AiErrorCodes.InvalidReference)]
    public async Task LateCitationFailureCannotInvalidateReplacementScopeOrResult(string code)
    {
        await using var app = new TestApp(); await app.Initialize();
        var worker = new ForwardingWorker(app.Worker);
        var ai = new AiAssistantViewModel(() => worker, a => a(), new SyntheticSettingsStore(), app.Provider);
        ai.UpdateBrowser(new("demo", "synthetic-source-1", 1,
            new Conversation("conv-1", "合成会话一", 3, "direct"), new(null, null), null, true, true));
        try
        {
            await ai.PrepareAsync(AiTaskKind.Summary); await ai.ConfirmAsync(true);
            worker.CitationResponse = new(TaskCreationOptions.RunContinuationsAsynchronously);
            Task<AiCitationContext?> oldRead = ai.ResolveCitationAsync("M000001");
            await worker.CitationStarted.Task.WaitAsync(TimeSpan.FromSeconds(5));
            Assert.True(await ai.ClearResultAsync(true));
            await ai.PrepareAsync(AiTaskKind.Summary); await ai.ConfirmAsync(true);
            var replacement = ai.PreparedScope;
            worker.CitationResponse.TrySetException(new WorkerException(code, "SYNTHETIC-PRIVATE-ERROR"));
            Assert.Null(await oldRead);
            Assert.Same(replacement, ai.PreparedScope);
            Assert.Equal(AiRunState.Completed, ai.State);
            Assert.True(ai.CanNavigateCitations); Assert.NotEmpty(ai.CitationButtons);
            Assert.DoesNotContain("SYNTHETIC-PRIVATE-ERROR", ai.Feedback);
        }
        finally { await ai.ShutdownAsync(); }
    }

    [Theory]
    [InlineData(AiErrorCodes.ScopeStale, false)]
    [InlineData(AiErrorCodes.ScopeExpired, false)]
    [InlineData(AiErrorCodes.ScopeStale, true)]
    [InlineData(AiErrorCodes.ScopeExpired, true)]
    public async Task WorkflowKnownInvalidScopeIsNotHiddenByEvidenceOrCitationErrorMapping(string code, bool evidence)
    {
        await using var app = new TestApp(evidence ? "medium" : "normal"); await app.Initialize();
        var ai = app.Vm.Ai;
        var kind = evidence ? AiTaskKind.Question : AiTaskKind.Summary;
        ai.Question = "这次合成范围有哪些明确结论？";
        await ai.PrepareAsync(kind);
        Assert.True(ai.PreparedScope is not null && ai.PendingPlan is not null,
            ai.Status + " | " + ai.Feedback + " | worker=" + app.Worker.IsAvailable + "/" + app.WorkerFailure + " | browser=" + app.Vm.Error);
        string oldScope = ai.PreparedScope!.Manifest.ScopeId;
        int chunks = ai.PendingPlan!.ChunkCount;
        if (evidence) Assert.Contains(ai.PendingPlan.Requests, p => p.Stage == AiWorkflowStage.EvidenceReview);
        File.WriteAllText(app.PathFor(evidence ? "evidence-error" : "context-error"), code);
        await ai.ConfirmAsync(true);
        Assert.Null(ai.PreparedScope);
        Assert.Equal(AiRunState.Stale, ai.State);
        Assert.True(ai.HasResult); Assert.False(ai.CanNavigateCitations); Assert.Empty(ai.CitationButtons);
        Assert.Contains(evidence ? "get_ai_scope_page" : "get_ai_message_context", app.WorkerRequestsText());
        if (evidence) Assert.Equal(chunks, app.Provider.Requests.Count); // No review/synthesis after failed re-read.
        File.Delete(app.PathFor(evidence ? "evidence-error" : "context-error"));
        int requests = app.Provider.Requests.Count;
        await ai.PrepareAsync(AiTaskKind.Summary, true);
        Assert.True(ai.PreparedScope is not null && ai.PendingPlan is not null,
            ai.Status + " | " + ai.Feedback + " | worker=" + app.Worker.IsAvailable + "/" + app.WorkerFailure + " | browser=" + app.Vm.Error);
        Assert.Equal(2, app.Requests("prepare_ai_scope").Count);
        Assert.NotEqual(oldScope, ai.PreparedScope!.Manifest.ScopeId);
        Assert.Equal(AiRunState.AwaitingConsent, ai.State);
        Assert.Equal(requests, app.Provider.Requests.Count);
    }

    [Theory]
    [InlineData("api")]
    [InlineData("headers")]
    [InlineData("remember-headers")]
    public async Task NewSettingsEditsRevokeConsentAndRejectLateStreamingText(string field)
    {
        await using var app = new TestApp(); await app.Initialize();
        var ai = app.Vm.Ai;
        await ai.PrepareAsync(AiTaskKind.Summary);
        Assert.True(ai.CanConfirm);
        void Edit()
        {
            if (field == "api") ai.OpenAi.ApiKindIndex = 1 - ai.OpenAi.ApiKindIndex;
            else if (field == "headers") ai.OpenAi.CustomHeadersText += "\nX-Next: synthetic";
            else ai.OpenAi.RememberCustomHeaders = !ai.OpenAi.RememberCustomHeaders;
        }
        Edit(); Assert.False(ai.CanConfirm);
        await ai.ConfirmAsync(true); Assert.Empty(app.Provider.Requests);
        Assert.True(await ai.SaveSettingsAsync());
        await ai.PrepareAsync(AiTaskKind.Summary, true); Assert.True(ai.CanConfirm);
        app.Provider.Pause = true;
        var running = ai.ConfirmAsync(true);
        await app.Provider.Started.Task.WaitAsync(TimeSpan.FromSeconds(5));
        Edit(); app.Provider.Continue.TrySetResult(); await running;
        Assert.DoesNotContain("LATE-DELTA", ai.ResultText);
        Assert.NotEqual(AiRunState.Completed, ai.State); Assert.True(app.Provider.ObservedCancellation);
    }

    [Fact]
    public void ActualDpapiCurrentUserRoundTripsOnlySyntheticKey()
    {
        if (!OperatingSystem.IsWindows()) return;
        var protector = new WindowsDpapiSecretProtector();
        var plain = Encoding.UTF8.GetBytes("synthetic-dpapi-key-never-a-real-credential");
        byte[] protectedBytes = protector.Protect(plain);
        Assert.NotEqual(plain, protectedBytes);
        Assert.Equal(plain, protector.Unprotect(protectedBytes));
    }

    [Fact]
    public async Task StreamingDeltasAccumulateExactlyOnceAndFinalTextUsesVerifiedParagraphs()
    {
        await using var app = new TestApp(); await app.Initialize();
        var ai = app.Vm.Ai;
        // Small deltas remain below the confirmed 8192-character output budget.
        var deltas = Enumerable.Range(0, 100).Select(i => $"第{i:D3}段合成回答 [M000001]\n").ToList();
        app.Provider.CustomDeltas = deltas;
        ai.Question = "合成范围有哪些回答？";
        await ai.PrepareAsync(AiTaskKind.Question);
        await ai.ConfirmAsync(true);
        Assert.Equal(AiRunState.Completed, ai.State);
        // Successful output normalizes paragraphs; the UI must use the verified result.
        Assert.Equal(string.Join("\n\n", deltas.Select(d => d.Trim())), ai.ResultText);
    }

    [Fact]
    public async Task FirstDeltaPaintsBeforeCompletionAndShortTailAppearsWhileProviderIsIdle()
    {
        await using var app = new TestApp(); await app.Initialize();
        var ai = app.Vm.Ai;
        string first = "首段立即可见 ", tail = "不足4096字符的尾部 [M000001]";
        app.Provider.CustomDeltas = [first, tail]; app.Provider.Pause = true;
        var painted = new List<string>();
        var tailVisible = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        ai.PropertyChanged += (_, e) =>
        {
            if (e.PropertyName != nameof(AiAssistantViewModel.ResultText)) return;
            painted.Add(ai.ResultText);
            if (ai.ResultText == first + tail) tailVisible.TrySetResult();
        };
        ai.Question = "本次合成问题";
        await ai.PrepareAsync(AiTaskKind.Question);
        Task run = ai.ConfirmAsync(true);
        await app.Provider.Started.Task.WaitAsync(TimeSpan.FromSeconds(5));
        Assert.Equal(first, painted.First(p => p.Length > 0));
        Assert.False(run.IsCompleted);
        await tailVisible.Task.WaitAsync(TimeSpan.FromSeconds(5));
        Assert.False(run.IsCompleted);
        app.Provider.Continue.TrySetResult(); await run;
        Assert.Equal(AiRunState.Completed, ai.State);
        Assert.Equal(first + tail, ai.ResultText);
    }

    [Theory]
    [InlineData("cancel")]
    [InlineData("source")]
    [InlineData("settings")]
    [InlineData("shutdown")]
    public async Task StoppingPreservesAcceptedTailAndLateTextCannotReturnAfterClear(string stop)
    {
        await using var app = new TestApp(); await app.Initialize();
        var ai = app.Vm.Ai;
        string first = "已接受的首段 ", tail = "取消时必须保留的尾部 [M000001]";
        app.Provider.CustomDeltas = [first, tail]; app.Provider.Pause = true;
        ai.Question = "合成停止场景";
        await ai.PrepareAsync(AiTaskKind.Question);
        Task run = ai.ConfirmAsync(true);
        await app.Provider.Started.Task.WaitAsync(TimeSpan.FromSeconds(5));
        if (stop == "cancel") ai.Cancel();
        else if (stop == "source") ai.InvalidateSource();
        else if (stop == "settings") ai.OpenAi.Model = "changed-synthetic-model";
        else await ai.ShutdownAsync();
        Assert.Equal(first + tail, ai.ResultText);
        Assert.Contains(first + tail, ai.CopyText());
        Assert.NotEqual(AiRunState.Completed, ai.State);
        app.Provider.Continue.TrySetResult(); await run;
        Assert.DoesNotContain("LATE-DELTA", ai.ResultText);
        if (stop == "shutdown") return;
        Assert.True(await ai.ClearResultAsync(true));
        app.DrainUiUpdates();
        Assert.Empty(ai.ResultText);
    }

    [Fact]
    public async Task CopyAndSaveWhileStreamingIncludeTheAcceptedTail()
    {
        await using var app = new TestApp(); await app.Initialize();
        var ai = app.Vm.Ai;
        app.Provider.CustomDeltas = ["首段 ", "复制保存也要保留尾部 [M000001]"]; app.Provider.Pause = true;
        ai.Question = "合成保存场景";
        await ai.PrepareAsync(AiTaskKind.Question);
        Task run = ai.ConfirmAsync(true);
        await app.Provider.Started.Task.WaitAsync(TimeSpan.FromSeconds(5));
        Assert.Contains(string.Concat(app.Provider.CustomDeltas), ai.CopyText());
        Assert.True(await ai.SaveResultAsync(app.PathFor("streaming.md"), false));
        Assert.Contains("复制保存也要保留尾部", await File.ReadAllTextAsync(app.PathFor("streaming.md")));
        app.Provider.Continue.TrySetResult(); await run;
    }

    private static DateTimeOffset Date(int month, int day) => new(2026, month, day, 0, 0, 0, DateRange.Offset);

    private sealed class SyntheticSettingsStore : IAiSettingsStore
    {
        public AiSettingsSnapshot Current { get; private set; } = new(AiProtocolKind.OpenAiCompatible,
            new(AiProtocolKind.OpenAiCompatible, "https://synthetic.invalid/v1", "synthetic-model", "synthetic-key-not-real", Version: 1),
            new(AiProtocolKind.Anthropic, "https://synthetic.invalid", "synthetic-native", "synthetic-key-not-real", Version: 1), 1);
        public Task<AiSettingsSnapshot> LoadAsync(CancellationToken cancellationToken = default) => Task.FromResult(Current);
        public Task<AiSettingsSnapshot> SaveAsync(AiSettingsSnapshot snapshot, CancellationToken cancellationToken = default)
        {
            Current = snapshot with { Version = Current.Version + 1,
                OpenAiCompatible = snapshot.OpenAiCompatible with { Version = Current.Version + 1 },
                Anthropic = snapshot.Anthropic with { Version = Current.Version + 1 } };
            return Task.FromResult(Current);
        }
    }
    private sealed class SyntheticProvider : IAiProvider, IAiProviderFactory
    {
        public AiProtocolKind Protocol { get; private set; }
        public List<AiProviderRequest> Requests { get; } = [];
        public bool Pause { get; set; }
        public bool ObservedCancellation { get; private set; }
        public TaskCompletionSource Started { get; } = new(TaskCreationOptions.RunContinuationsAsynchronously);
        public TaskCompletionSource Continue { get; } = new(TaskCreationOptions.RunContinuationsAsynchronously);
        public IAiProvider GetProvider(AiProtocolKind protocol) { Protocol = protocol; return this; }
        public List<string>? CustomDeltas { get; set; }
        public async IAsyncEnumerable<AiProviderEvent> StreamAsync(AiProviderSettings settings, AiProviderRequest request,
            [EnumeratorCancellation] CancellationToken cancellationToken = default)
        {
            Requests.Add(request);
            var match = System.Text.RegularExpressions.Regex.Match(request.UserPrompt, "\"refId\"\\s*:\\s*\"(M[0-9]{6})\"");
            string refId = match.Success ? match.Groups[1].Value : "M000001";
            using var registration = cancellationToken.Register(() => ObservedCancellation = true);
            if (CustomDeltas is { } custom)
            {
                foreach (string delta in custom) yield return AiProviderEvent.Delta(delta);
                Started.TrySetResult();
                if (Pause)
                {
                    await Continue.Task;
                    if (cancellationToken.IsCancellationRequested) { yield return AiProviderEvent.Delta("LATE-DELTA"); yield break; }
                }
                yield return AiProviderEvent.Finish(AiProviderFinishReason.Completed);
                yield break;
            }
            yield return AiProviderEvent.Delta($"主题：合成回答 [{refId}]\n");
            Started.TrySetResult();
            if (Pause)
            {
                await Continue.Task; // Deliberately ignores cancellation to test the UI/workflow late-event guard.
                if (cancellationToken.IsCancellationRequested) { yield return AiProviderEvent.Delta("LATE-DELTA"); yield break; }
            }
            yield return AiProviderEvent.Delta($"结论：合成回答 [{refId}]\n分歧与未决事项：未明确 [{refId}]\n待办：未明确 [{refId}]\n负责人：未明确 [{refId}]\n时间：未明确 [{refId}]\n地点：未明确 [{refId}]\n地址：未明确 [{refId}]\n文件：未明确 [{refId}]");
            yield return AiProviderEvent.Finish(AiProviderFinishReason.Completed);
        }
    }
    private sealed class ForwardingWorker(IWorkerRequestClient inner) : IWorkerRequestClient
    {
        public TaskCompletionSource<JsonElement>? CitationResponse { get; set; }
        public TaskCompletionSource CitationStarted { get; } = new(TaskCreationOptions.RunContinuationsAsynchronously);
        public Task<JsonElement> RequestAsync(string command, object payload, TimeSpan? timeout = null)
        {
            if (command == "get_ai_message_context" && CitationResponse is { } response &&
                JsonSerializer.SerializeToElement(payload, Protocol.Json).GetProperty("before").GetInt32() > 0)
            { CitationStarted.TrySetResult(); return response.Task; }
            return inner.RequestAsync(command, payload, timeout);
        }
    }
    private sealed class TestApp : IAsyncDisposable
    {
        private readonly string root = Path.Combine(Path.GetTempPath(), "wechat-native-ai-vm-" + Guid.NewGuid().ToString("N"));
        public MainViewModel Vm { get; }
        public WorkerClient Worker { get; private set; } = null!;
        public string WorkerFailure { get; private set; } = "";
        private TaskCompletionSource Disconnected { get; } = new(TaskCreationOptions.RunContinuationsAsynchronously);
        public SyntheticProvider Provider { get; } = new();
        public bool HoldUiUpdates { get; set; }
        public System.Collections.Concurrent.ConcurrentQueue<Action> UiQueue { get; } = new();
        public TaskCompletionSource LocalPaused { get; } = new(TaskCreationOptions.RunContinuationsAsynchronously);
        public TestApp(string scenario = "normal")
        {
            Directory.CreateDirectory(root);
            Vm = new MainViewModel(action => { if (HoldUiUpdates) UiQueue.Enqueue(action); else action(); }, () =>
            {
                string? project = AppContext.BaseDirectory;
                while (project is not null && !File.Exists(Path.Combine(project, "global.json"))) project = Directory.GetParent(project)?.FullName;
                Assert.NotNull(project);
                var start = new ProcessStartInfo(Path.Combine(project!, ".venv", "Scripts", "python.exe")) { WorkingDirectory = root };
                foreach (string argument in new[] { "-I", "-X", "utf8", "-u", Path.Combine(AppContext.BaseDirectory, "fixtures", "ai_vm_worker.py"), scenario, root }) start.ArgumentList.Add(argument);
                var worker = Worker = WorkerClient.Start(start);
                worker.Disconnected += failure => { WorkerFailure = failure.Code; Disconnected.TrySetResult(); };
                worker.ProgressReceived += p => { if (p.Label == "fixture_paused") LocalPaused.TrySetResult(); };
                return worker;
            }, true, (_, _) => { }, new SyntheticSettingsStore(), Provider);
        }
        public async Task Initialize() { await Vm.InitializeAsync(); Assert.Equal("", Vm.Error); }
        public string PathFor(string name) => Path.Combine(root, name);
        public async Task ExitWorkerAsync()
        {
            await Worker.RequestAsync("shutdown", new { });
            await Disconnected.Task.WaitAsync(TimeSpan.FromSeconds(5));
            Assert.False(Worker.IsAvailable);
        }
        public void DrainUiUpdates() { while (UiQueue.TryDequeue(out var update)) update(); }
        public void ReleaseLocal() => File.WriteAllText(PathFor("release"), "");
        public string WorkerRequestsText()
        {
            using var file = new FileStream(PathFor("requests.jsonl"), FileMode.Open, FileAccess.Read, FileShare.ReadWrite);
            using var reader = new StreamReader(file);
            return reader.ReadToEnd();
        }
        public List<JsonElement> Requests(string command)
        {
            using var file = new FileStream(PathFor("requests.jsonl"), FileMode.Open, FileAccess.Read, FileShare.ReadWrite);
            using var reader = new StreamReader(file);
            var requests = new List<JsonElement>();
            while (reader.ReadLine() is { } line)
            {
                using var document = JsonDocument.Parse(line);
                if (document.RootElement.GetProperty("command").GetString() == command) requests.Add(document.RootElement.GetProperty("payload").Clone());
            }
            return requests;
        }
        public async ValueTask DisposeAsync()
        {
            Provider.Continue.TrySetResult(); ReleaseLocal();
            HoldUiUpdates = false; DrainUiUpdates();
            await Vm.DisposeAsync();
            Directory.Delete(root, true);
        }
    }
}
