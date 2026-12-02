using System.Collections.Immutable;
using System.Text;
using System.Text.RegularExpressions;
using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services;

namespace WechatMemory.NativeApp.Services.Ai;

/// <summary>
/// UI-independent, single-run orchestration. Planning/consent are local; only ExecuteAsync can call providers.
/// No SDK types, global OperationGate, worker timeout changes, retries, history or implicit source rebinds.
/// </summary>
public sealed partial class AiWorkflow
{
    private readonly object _gate = new();
    private readonly Guid _owner = Guid.NewGuid();
    private readonly IAiProviderFactory _providers;
    private readonly AiScopeClient _scopes;
    private readonly AiCitationService _citations;
    private readonly TimeProvider _clock;
    private readonly IAiTokenEstimator _tokens;
    private readonly AiWorkflowLimits _limits;
    private AiWorkflowPlan? _currentPlan;
    private AiWorkflowConsent? _consent;
    private CancellationTokenSource? _runCancellation;
    private Guid _currentRun;
    private long _generation;
    private bool _running;
    private bool _cancelRequested;
    private CancellationToken _activeToken;
    private DateTimeOffset _runStartedAt;
    private static readonly Regex RefPattern = new("\\AM[0-9]{6}\\z", RegexOptions.CultureInvariant);
    private static readonly Regex CitationPattern = new(@"\[[mM][^\]\s]{0,128}\]?", RegexOptions.CultureInvariant);
    private static readonly string[] SummarySections = ["主题", "结论", "分歧与未决事项"];
    private static readonly string[] ExtractionSections = ["待办", "负责人", "时间", "地点", "地址", "文件"];

    public AiWorkflow(IAiProviderFactory providers, AiScopeClient? scopeClient = null,
        AiCitationService? citations = null, TimeProvider? clock = null,
        IAiTokenEstimator? tokenEstimator = null, AiWorkflowLimits? limits = null)
    {
        _providers = providers ?? throw new ArgumentNullException(nameof(providers));
        _scopes = scopeClient ?? new AiScopeClient();
        _citations = citations ?? new AiCitationService(_scopes);
        _clock = clock ?? TimeProvider.System;
        _tokens = tokenEstimator ?? new AiUtf8TokenEstimator();
        _limits = limits ?? new AiWorkflowLimits();
    }

    public AiWorkflowConsent Confirm(AiWorkflowPlan plan, bool userConfirmed)
    {
        ArgumentNullException.ThrowIfNull(plan);
        lock (_gate)
        {
            ValidatePlan(plan);
            if (!userConfirmed) throw Error("AI_CONSENT_REQUIRED", "本次任务尚未明确确认；未发送数据。");
            var now = _clock.GetUtcNow();
            var binding = AiConsentBinding.Create(plan.Scope.Manifest, plan.Task, plan.ConfigurationBinding, now);
            binding = binding with { ExpiresAt = Min(binding.ExpiresAt, plan.ExpiresAt) };
            return _consent = new AiWorkflowConsent(plan, binding);
        }
    }

    public void Cancel()
    {
        lock (_gate)
        {
            _consent = null;
            _cancelRequested = true;
            _runCancellation?.Cancel();
        }
    }

    public void Invalidate()
    {
        lock (_gate)
        {
            _generation++;
            _consent = null;
            _currentPlan = null;
            _cancelRequested = true;
            _runCancellation?.Cancel();
        }
    }

    /// <summary>Final outcome identity guard; call with the CURRENT source and CURRENT full profile.</summary>
    public bool IsCurrent(Guid runId, AiWorkflowGuard current)
    {
        lock (_gate)
            return runId != Guid.Empty && _currentRun == runId && _currentPlan is not null &&
                _currentPlan.Generation == _generation && GuardMatches(_currentPlan, current);
    }

    /// <summary>Additionally rejects queued draft/progress callbacks after cancellation or final completion.</summary>
    public bool CanApplyUpdate(AiWorkflowUpdate update, AiWorkflowGuard current)
    {
        lock (_gate)
            return _running && !_cancelRequested && !_activeToken.IsCancellationRequested &&
                _clock.GetUtcNow() - _runStartedAt < AiBudgets.RunLifetime && IsCurrent(update.RunId, current);
    }

    public async Task<AiWorkflowOutcome> ExecuteAsync(AiWorkflowPlan plan, AiWorkflowConsent consent,
        Func<AiWorkflowGuard> readCurrent, IWorkerRequestClient worker,
        IProgress<AiWorkflowUpdate>? progress = null, CancellationToken cancellationToken = default)
    {
        ArgumentNullException.ThrowIfNull(plan);
        ArgumentNullException.ThrowIfNull(consent);
        ArgumentNullException.ThrowIfNull(readCurrent);
        ArgumentNullException.ThrowIfNull(worker);
        cancellationToken.ThrowIfCancellationRequested();
        var current = SafeReadCurrent(readCurrent);
        Guid runId;
        CancellationTokenSource stop;
        lock (_gate)
        {
            ValidatePlan(plan);
            if (!ReferenceEquals(_consent, consent) || !ReferenceEquals(consent.Plan, plan) ||
                !consent.Binding.Matches(plan.Scope.Manifest, plan.Task, ConfigurationBinding(plan.Settings), _clock.GetUtcNow()))
                throw Error("AI_CONSENT_REQUIRED", "确认票据无效、已使用或已过期；请重新确认，未发送数据。");
            if (!GuardMatches(plan, current)) throw Stale();
            if (plan.Scope.Manifest.ExpiresAt - _clock.GetUtcNow() < AiBudgets.RunLifetime)
                throw Error("AI_SCOPE_LIFETIME", "范围剩余有效期不足三十分钟，请重新准备后确认；未发送数据。");
            _consent = null; // Single use, including failure/cancellation.
            _cancelRequested = false;
            _running = true;
            _currentRun = runId = Guid.NewGuid();
            stop = new CancellationTokenSource();
            _runCancellation = stop;
        }
        using (stop)
        using (var deadline = new CancellationTokenSource(AiBudgets.RunLifetime, _clock))
        using (var linked = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken, stop.Token, deadline.Token))
        {
            var execution = (ExecutionPlan)plan.ExecutionPlan;
            var run = new RunData(runId, plan, execution, _clock.GetUtcNow());
            var token = linked.Token;
            lock (_gate) { _activeToken = token; _runStartedAt = run.StartedAt; }
            void Check()
            {
                lock (_gate)
                    if (_generation != plan.Generation || _currentRun != runId || !ReferenceEquals(_currentPlan, plan)) throw Stale();
                if (!GuardMatches(plan, SafeReadCurrent(readCurrent))) throw Stale();
                if (_clock.GetUtcNow() >= plan.Scope.Manifest.ExpiresAt) throw Error(AiErrorCodes.ScopeExpired, "分析范围已过期；当前文字仅为未完成草稿。");
                if (deadline.IsCancellationRequested || _clock.GetUtcNow() - run.StartedAt >= AiBudgets.RunLifetime)
                    throw Error("AI_RUN_TIMEOUT", "AI 任务超过三十分钟总限时；当前文字仅为未完成草稿。");
                token.ThrowIfCancellationRequested();
            }
            void Report(AiRunState state, string message, Node? node = null, string delta = "")
            {
                Check();
                // The UI must also use CanApplyUpdate because Progress<T> can enqueue callbacks.
                progress?.Report(new AiWorkflowUpdate(runId, plan.Scope.Manifest.SourceSessionId, plan.ConfigurationBinding,
                    new AiRunProgress(state, message, run.CompletedMessageCount, plan.Scope.Manifest.TotalMessages,
                        run.Records.Count(r => r.Completed), plan.PlannedRequests), delta,
                    node is not null && node.Index != execution.RootIndex));
            }
            AiTaskResult? result = null;
            string endReason = "AI_COMPLETED";
            try
            {
                Check();
                var provider = _providers.GetProvider(plan.Settings.Protocol);
                if (provider.Protocol != plan.Settings.Protocol) throw Error("AI_PROVIDER_PROTOCOL", "模型协议不匹配；未切换协议或服务。");
                foreach (var node in execution.Nodes)
                {
                    Check();
                    string[] rawRefs = node.Pieces.Select(p => p.Original.RefId).Distinct(StringComparer.Ordinal).ToArray();
                    string[] inherited = node.Dependencies.SelectMany(i => run.Outputs[i].References).Distinct(StringComparer.Ordinal).ToArray();
                    if (node.Stage == AiWorkflowStage.EvidenceReview)
                    {
                        Report(AiRunState.Running, "正在重新读取支持及矛盾原文", node);
                        // Re-read ALL candidates, including no-hit blocks, not only the model's selected positives.
                        foreach (var batch in rawRefs.Chunk(AiBudgets.MaxRpcPageItems))
                        {
                            Check();
                            try { _ = await _scopes.GetEvidenceAsync(worker, plan.Scope, batch, token).ConfigureAwait(false); }
                            catch (OperationCanceledException) { throw; }
                            catch (WorkerException e) when (e.Code is AiErrorCodes.ScopeStale or AiErrorCodes.ScopeExpired)
                            { throw Error(e.Code, "分析范围已失效或过期；请重新本地准备，未继续汇总。当前文字仅为未完成草稿。"); }
                            catch { throw Error("AI_EVIDENCE_READ_FAILED", "必要原文重读失败；当前文字仅为未完成草稿，未继续汇总。"); }
                            Check();
                        }
                    }
                    string user = node.Stage == AiWorkflowStage.Synthesize
                        ? SynthesisPrompt(plan.Task, node.Dependencies.Select(i => run.Outputs[i].Text))
                        : RawPrompt(plan.Task, node.Pieces, node.Stage,
                            node.Dependencies.IsEmpty ? "" : run.Outputs[node.Dependencies[0]].Text);
                    string system = SystemPrompt(plan.Task, node.Stage, node.OutputChars);
                    if (CountTokens(system, user) > node.InputTokens || CountTokens(system, user) + plan.Settings.MaxOutputTokens +
                        Math.Max(_limits.PromptSafetyTokens, plan.Settings.ContextTokenLimit / 10) > plan.Settings.ContextTokenLimit)
                        throw Budget(); // Never crop the prompt to make a changed estimate fit.
                    string[] allowed = node.Stage == AiWorkflowStage.Synthesize ? inherited : rawRefs;
                    run.Records.Add(new AiWorkflowRequestCoverage(node.Index, node.Stage, node.Level,
                        rawRefs.ToImmutableArray(), node.Stage == AiWorkflowStage.Synthesize ? inherited.ToImmutableArray() : [],
                        [], false, false, null, null, null));
                    run.CurrentText.Clear();
                    Report(AiRunState.Running, node.Stage == AiWorkflowStage.Synthesize ? "正在有界分层汇总" :
                        node.Stage == AiWorkflowStage.EvidenceReview ? "正在核对原文支持与矛盾" : "正在逐段分析", node);
                    var terminal = await ReadProviderAsync(provider, plan, node, run,
                        new AiProviderRequest(system, user, plan.Settings.MaxOutputTokens), Check,
                        delta => Report(AiRunState.Running, "正在接收未核实草稿", node, delta), token).ConfigureAwait(false);
                    Check();
                    run.Records[^1] = run.Records[^1] with { FinishReason = terminal.FinishReason, Usage = terminal.Usage };
                    if (!terminal.IsSuccess || terminal.ErrorCode != AiProviderErrorCode.None)
                    {
                        if (terminal.FinishReason == AiProviderFinishReason.OutputLimit) run.Truncated = true;
                        if (terminal.FinishReason == AiProviderFinishReason.Cancelled) throw new OperationCanceledException(token);
                        throw Error("AI_PROVIDER_" + (terminal.FinishReason?.ToString().ToUpperInvariant() ?? "INTERRUPTED"),
                            SafeProviderMessage(terminal));
                    }
                    string text = run.CurrentText.ToString();
                    bool noHit = plan.Task.Task == AiTaskKind.Question && text.Trim() == NoHit &&
                        (node.Stage != AiWorkflowStage.Synthesize || node.Dependencies.All(i => run.Outputs[i].NoHit));
                    var paragraphs = noHit ? ImmutableArray<AiValidatedParagraph>.Empty : ValidateText(plan.Scope, allowed, text);
                    run.Citations += CountCitations(text);
                    if (run.Citations > _limits.MaxCitationOccurrences) throw Budget();
                    if ((!noHit && (paragraphs.IsEmpty || !paragraphs.Any(p => !IsHeading(p.Text)) || paragraphs.Any(p => !p.IsVerified))) || text.Contains("【未完成】", StringComparison.Ordinal))
                        throw Error("AI_UNVERIFIED_OUTPUT", "模型结果存在未核实引用、无出处事实段或不完整说明；仅保留未完成草稿。");
                    string[] verified = paragraphs.SelectMany(p => p.RefIds).Distinct(StringComparer.Ordinal).ToArray();
                    run.Outputs.Add(node.Index, new NodeOutput(text, verified, noHit));
                    run.Records[^1] = run.Records[^1] with
                    {
                        ValidatedOutputRefIds = verified.ToImmutableArray(), Completed = true, NoHit = noHit, EndReason = "AI_COMPLETED",
                    };
                    if (node.Stage == AiWorkflowStage.Analyze) run.CompletedMessageCount = CompletedMessages(run);
                    run.LastDraft = text;
                    if (node.Index == execution.RootIndex)
                    {
                        Report(AiRunState.Verifying, "正在核验最终引用原文");
                        ImmutableArray<AiValidatedParagraph> final;
                        if (noHit)
                            final = [new("在本次已完整检查的所选范围内未找到与当前问题相关的明确证据；这不证明现实中不存在。", [], true,
                                "这是本次范围内的无命中检查状态，不是对现实的事实证明。")];
                        else
                        {
                            var parsed = ParseParagraphs(text);
                            var factual = parsed.Where(p => !IsHeading(p.Text)).ToArray();
                            ImmutableArray<AiValidatedParagraph> contexts;
                            try { contexts = await _citations.VerifyContextsAsync(worker, plan.Scope, allowed, factual, token).ConfigureAwait(false); }
                            catch (OperationCanceledException) { throw; }
                            catch (WorkerException e) when (e.Code is AiErrorCodes.ScopeStale or AiErrorCodes.ScopeExpired)
                            { throw Error(e.Code, "分析范围已失效或过期；请重新本地准备，当前文字仅为未完成草稿，不能继续引用导航。"); }
                            catch { throw Error("AI_CITATION_READ_FAILED", "引用原文重读失败；结果未完成，不能将冻结摘录冒充已核验原文。"); }
                            Check();
                            int index = 0;
                            final = parsed.Select(p => IsHeading(p.Text) ? new AiValidatedParagraph(p.Text, [], true, null) : contexts[index++]).ToImmutableArray();
                        }
                        bool sections = noHit || HasRequiredSections(plan.Task.Task, text);
                        bool complete = final.All(p => p.IsVerified) && sections && plan.Scope.Manifest.Coverage.Complete &&
                            run.Records.All(r => r.Completed) && run.Records.Count == plan.PlannedRequests;
                        var warnings = BaseWarnings(plan).ToBuilder();
                        if (!sections) warnings.Add("输出没有覆盖任务要求的全部栏目，结果未完成。");
                        if (final.Any(p => !p.IsVerified)) warnings.Add("引用原文未核实或失效，结果未完成。");
                        result = new AiTaskResult(complete ? AiRunState.Completed : AiRunState.Failed, plan.Task.Task, final,
                            complete, false, warnings.ToImmutable(), _clock.GetUtcNow());
                        if (!complete) endReason = "AI_INCOMPLETE";
                    }
                }
                Check();
                if (result is null) throw Error("AI_EMPTY_OUTPUT", "模型没有返回可核验结果；任务未完成。");
            }
            catch (Exception ex)
            {
                AiRunState state;
                string message;
                if (ex is AiWorkflowException safe)
                {
                    endReason = safe.Code; message = safe.Message;
                    state = safe.Code is "AI_RUN_STALE" or AiErrorCodes.ScopeStale or AiErrorCodes.ScopeExpired ? AiRunState.Stale : AiRunState.Failed;
                }
                else if (ex is OperationCanceledException)
                {
                    bool stale;
                    lock (_gate) stale = _generation != plan.Generation || !ReferenceEquals(_currentPlan, plan);
                    bool timeout = deadline.IsCancellationRequested || _clock.GetUtcNow() - run.StartedAt >= AiBudgets.RunLifetime;
                    state = stale ? AiRunState.Stale : timeout ? AiRunState.Failed : AiRunState.Cancelled;
                    endReason = stale ? "AI_RUN_STALE" : timeout ? "AI_RUN_TIMEOUT" : "AI_CANCELLED";
                    message = stale ? "来源或模型配置已失效；当前文字仅为未完成草稿。" : timeout ?
                        "AI 任务超过三十分钟总限时；当前文字仅为未完成草稿。" :
                        "已停止接收；现有文字仅为未完成草稿。已发送数据无法撤回，服务端仍可能处理或计费。";
                }
                else if (ex is AiProviderException provider)
                {
                    state = AiRunState.Failed; endReason = "AI_PROVIDER_FAILED"; message = AiProviderErrors.Message(provider.Code);
                }
                else
                {
                    state = AiRunState.Failed; endReason = "AI_WORKFLOW_FAILED";
                    message = "AI 分析未完整完成；当前文字仅为未完成草稿，未自动重试或切换服务。";
                }
                if (run.Records.Count > 0 && !run.Records[^1].Completed)
                    run.Records[^1] = run.Records[^1] with { EndReason = endReason };
                result = IncompleteResult(run, state, message);
            }
            finally
            {
                lock (_gate)
                {
                    if (_currentRun == runId) { _running = false; _runCancellation = null; }
                }
            }
            return new AiWorkflowOutcome(runId, result!, BuildLedger(run, endReason));
        }
    }

    private void ValidatePlan(AiWorkflowPlan plan)
    {
        if (_running) throw Error("AI_ALREADY_RUNNING", "已有 AI 任务运行，请先取消并等待结束。");
        var now = _clock.GetUtcNow();
        if (plan.Owner != _owner || plan.Generation != _generation || !ReferenceEquals(_currentPlan, plan) ||
            now < plan.CreatedAt || now >= plan.ExpiresAt)
            throw Error("AI_CONSENT_REQUIRED", "计划无效或已过期；请重新规划确认，未发送数据。");
    }

    private static bool GuardMatches(AiWorkflowPlan plan, AiWorkflowGuard? current) => current is not null && current.WorkerAvailable && current.Settings is not null &&
        string.Equals(current.Source, plan.Scope.Manifest.Source, StringComparison.Ordinal) &&
        string.Equals(current.SourceSessionId, plan.Scope.Manifest.SourceSessionId, StringComparison.Ordinal) &&
        (ReferenceEquals(current.Settings, plan.Settings) ||
         string.Equals(ConfigurationBinding(current.Settings), plan.ConfigurationBinding, StringComparison.Ordinal));

    private static AiWorkflowGuard? SafeReadCurrent(Func<AiWorkflowGuard> readCurrent)
    {
        try { return readCurrent(); }
        catch { return null; }
    }

    private static AiWorkflowException Stale() => Error("AI_RUN_STALE", "来源或模型配置已变化，授权已失效；当前文字仅为未完成草稿。");
    private static string SafeProviderMessage(AiProviderEvent terminal) => terminal.ErrorCode != AiProviderErrorCode.None
        ? AiProviderErrors.Message(terminal.ErrorCode) : terminal.FinishReason switch
        {
            AiProviderFinishReason.OutputLimit => "输出达到长度上限；结果未完成。",
            AiProviderFinishReason.Refused => "模型拒绝此次请求；结果未完成。",
            AiProviderFinishReason.UnsupportedContent => "模型返回不支持的内容；结果未完成。",
            _ => "响应未完整结束；当前文字仅为未完成草稿。",
        };
}
