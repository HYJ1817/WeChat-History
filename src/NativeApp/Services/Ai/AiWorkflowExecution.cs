using System.Collections.Immutable;
using System.Text;
using WechatMemory.NativeApp.Models;

namespace WechatMemory.NativeApp.Services.Ai;

public sealed partial class AiWorkflow
{
    private sealed record NodeOutput(string Text, string[] References, bool NoHit);
    private sealed class RunData(Guid id, AiWorkflowPlan plan, ExecutionPlan execution, DateTimeOffset startedAt)
    {
        public Guid Id { get; } = id;
        public AiWorkflowPlan Plan { get; } = plan;
        public ExecutionPlan Execution { get; } = execution;
        public DateTimeOffset StartedAt { get; } = startedAt;
        public Dictionary<int, NodeOutput> Outputs { get; } = [];
        public List<AiWorkflowRequestCoverage> Records { get; } = [];
        public StringBuilder CurrentText { get; } = new();
        public string LastDraft { get; set; } = "";
        public int IntermediateChars { get; set; }
        public int Citations { get; set; }
        public int CompletedMessageCount { get; set; }
        public bool Truncated { get; set; }
    }

    private async Task<AiProviderEvent> ReadProviderAsync(IAiProvider provider, AiWorkflowPlan plan, Node node, RunData run,
        AiProviderRequest request, Action check, Action<string> onDelta, CancellationToken token)
    {
        AiProviderEvent? terminal = null;
        bool final = node.Index == run.Execution.RootIndex;
        int cap = final ? Math.Min(node.OutputChars, _limits.MaxResultChars) :
            Math.Min(node.OutputChars, _limits.MaxIntermediateChars - run.IntermediateChars);
        if (cap < 1) throw Budget();
        var iterator = provider.StreamAsync(plan.Settings, request, token).GetAsyncEnumerator(token);
        Task<bool>? moving = null;
        try
        {
        while (true)
        {
            check();
            moving = iterator.MoveNextAsync().AsTask();
            bool hasNext = await moving.WaitAsync(token).ConfigureAwait(false);
            moving = null;
            if (!hasNext) break;
            var ev = iterator.Current;
            check(); // Never append/provider-commit a late event after cancellation/config/source changes.
            if (ev is null || terminal is not null)
                throw Error("AI_PROVIDER_PROTOCOL", "模型响应结束状态无效；当前文字仅为未完成草稿。");
            if (ev.Kind == AiProviderEventKind.TextDelta)
            {
                string text = ev.Text ?? "";
                if (text.Length == 0) continue;
                int remaining = cap - run.CurrentText.Length;
                if (text.Length > remaining)
                {
                    // Explicitly bounded INCOMPLETE draft, never silently truncated success.
                    if (remaining > 0)
                    {
                        if (char.IsHighSurrogate(text[remaining - 1])) remaining--;
                        string prefix = text[..remaining];
                        run.CurrentText.Append(prefix);
                        if (!final) run.IntermediateChars += prefix.Length;
                        if (prefix.Length > 0) onDelta(prefix);
                    }
                    run.Truncated = true;
                    throw Error(AiErrorCodes.BudgetExceeded, "模型文字超过已确认的本地输出或中间预算；已停止并保留有界未完成草稿。");
                }
                run.CurrentText.Append(text);
                if (!final) run.IntermediateChars += text.Length;
                onDelta(text);
            }
            else if (ev.Kind == AiProviderEventKind.Finished)
                terminal = ev;
            else throw Error("AI_PROVIDER_PROTOCOL", "模型响应包含未知事件；结果未完成。");
        }
        check();
        return terminal ?? AiProviderEvent.Finish(AiProviderFinishReason.Interrupted,
            error: AiProviderErrorCode.StreamInterrupted);
        }
        finally
        {
            // Cancellation must finish locally even if an untrusted stream ignores its token. Never
            // dispose concurrently with MoveNext, and never let delayed cleanup publish any content.
            Task cleanup = DrainAndDisposeAsync(moving, iterator);
            try { await cleanup.WaitAsync(token).ConfigureAwait(false); }
            catch (OperationCanceledException) { /* Cleanup observes its own exceptions; transport already received ct. */ }
        }
    }

    private static async Task DrainAndDisposeAsync(Task<bool>? pending, IAsyncEnumerator<AiProviderEvent> iterator)
    {
        try { if (pending is not null) await pending.ConfigureAwait(false); }
        catch { /* Observe late stream failure without leaking response/private text. */ }
        try { await iterator.DisposeAsync().ConfigureAwait(false); }
        catch { /* Never expose a raw transport/disposal exception. */ }
    }

    private ImmutableArray<AiValidatedParagraph> ValidateText(AiScopeSnapshot scope, string[] allowed, string text)
    {
        var parsed = ParseParagraphs(text);
        var facts = parsed.Where(p => !IsHeading(p.Text)).ToArray();
        var validated = _citations.ValidateParagraphs(scope, allowed, facts);
        int index = 0;
        return parsed.Select(p => IsHeading(p.Text) ? new AiValidatedParagraph(p.Text, [], true, null) : validated[index++]).ToImmutableArray();
    }

    private static ImmutableArray<AiAnswerParagraph> ParseParagraphs(string text)
    {
        var paragraphs = ImmutableArray.CreateBuilder<AiAnswerParagraph>();
        // A separate physical line is conservatively a separate factual paragraph: a citation on
        // another line cannot make an unrelated uncited claim look sourced.
        foreach (string line in text.Split('\n'))
        {
            string value = line.Trim();
            if (value.Length == 0) continue;
            var refs = CitationPattern.Matches(value).Select(m =>
            {
                string candidate = m.Value;
                if (candidate.Length == 9 && candidate[0] == '[' && candidate[^1] == ']' && RefPattern.IsMatch(candidate[1..^1]))
                    return candidate[1..^1];
                return "INVALID_CITATION"; // Includes unknown shape/casing/unclosed pseudo-citations.
            }).Distinct(StringComparer.Ordinal).ToImmutableArray();
            paragraphs.Add(new AiAnswerParagraph(value, refs));
            if (paragraphs.Count > AiBudgets.MaxResultParagraphs) throw Budget();
        }
        return paragraphs.ToImmutable();
    }

    private static bool IsHeading(string text)
    {
        string clean = text.Trim().TrimStart('#').Trim().Trim('*').Trim().TrimEnd('：', ':').Trim();
        return SummarySections.Contains(clean, StringComparer.Ordinal) || ExtractionSections.Contains(clean, StringComparer.Ordinal) ||
            clean is "回答" or "原文明说" or "推断" or "矛盾" or "未找到";
    }

    private static bool HasRequiredSections(AiTaskKind task, string text)
    {
        string[] sections = task == AiTaskKind.Summary ? SummarySections : task == AiTaskKind.Extraction ? ExtractionSections : [];
        if (sections.Length == 0) return true;
        var populated = new HashSet<string>(StringComparer.Ordinal);
        string? current = null;
        foreach (string line in text.Split('\n'))
        {
            string clean = line.Trim().TrimStart('#', '-', ' ').Trim().Trim('*').Trim();
            bool label = false;
            foreach (string section in sections)
            {
                string normalized = clean.Replace("**", "", StringComparison.Ordinal);
                if (normalized == section || normalized.StartsWith(section + "：", StringComparison.Ordinal) ||
                    normalized.StartsWith(section + ":", StringComparison.Ordinal))
                {
                    current = section;
                    label = true;
                    string remainder = normalized.Length > section.Length ? normalized[(section.Length + 1)..] : "";
                    if (HasContent(remainder)) populated.Add(section);
                    break;
                }
            }
            if (!label && current is not null && !IsHeading(line) && HasContent(clean)) populated.Add(current);
        }
        return sections.All(populated.Contains);

        static bool HasContent(string value) => CitationPattern.Replace(value, "").Trim(' ', '\t', '\r', '*', ':', '：').Length > 0;
    }

    private static int CountCitations(string text) => CitationPattern.Matches(text).Count;

    private static ImmutableArray<string> BaseWarnings(AiWorkflowPlan plan)
    {
        var warnings = plan.Scope.Manifest.Coverage.Warnings.ToBuilder();
        if (!plan.Scope.Manifest.Coverage.Complete) warnings.Add("原范围存在解析不完整或媒体缺失，不能标记完整成功。");
        warnings.Add("引用有效只证明原文定位及摘录存在，不保证模型推论正确。");
        return warnings.ToImmutable();
    }

    private AiTaskResult IncompleteResult(RunData run, AiRunState state, string message)
    {
        string draft = run.CurrentText.Length > 0 ? run.CurrentText.ToString() : run.LastDraft;
        bool truncated = run.Truncated;
        if (draft.Length > _limits.MaxResultChars)
        {
            int count = _limits.MaxResultChars;
            if (count > 0 && char.IsHighSurrogate(draft[count - 1])) count--;
            draft = draft[..count];
            truncated = true;
        }
        // A failed/cancelled/intermediate draft must not expose any citation navigation as verified.
        var paragraphs = draft.Length == 0 ? ImmutableArray<AiValidatedParagraph>.Empty :
            ImmutableArray.Create(new AiValidatedParagraph(draft, [], false, "未完成草稿；引用尚未完成核验。"));
        return new AiTaskResult(state, run.Plan.Task.Task, paragraphs, false, truncated,
            BaseWarnings(run.Plan).Add(message), _clock.GetUtcNow());
    }

    private static int CompletedMessages(RunData run)
    {
        var completed = run.Records.Where(r => r.Completed && r.Stage == AiWorkflowStage.Analyze).Select(r => r.RequestIndex).ToHashSet();
        return run.Execution.Nodes.Where(n => n.Stage == AiWorkflowStage.Analyze)
            .SelectMany(n => n.Pieces.Select(p => (p.Original.RefId, n.Index)))
            .GroupBy(p => p.RefId).Count(group => group.All(p => completed.Contains(p.Index)));
    }

    private static AiWorkflowCoverageLedger BuildLedger(RunData run, string endReason)
    {
        var complete = run.Records.Where(r => r.Completed && r.Stage == AiWorkflowStage.Analyze).Select(r => r.RequestIndex).ToHashSet();
        var fragments = run.Execution.Nodes.Where(n => n.Stage == AiWorkflowStage.Analyze).SelectMany(n => n.Pieces.Select(p =>
            new AiWorkflowFragmentCoverage(p.Original.RefId, p.Original.FragmentIndex, p.Original.FragmentCount,
                p.PartIndex, p.PartCount, n.Index, complete.Contains(n.Index)))).ToImmutableArray();
        int fullFragments = fragments.GroupBy(f => (f.RefId, f.FragmentIndex)).Count(g => g.All(f => f.Completed));
        bool usageComplete = run.Records.Count > 0;
        long input = 0, output = 0;
        foreach (var request in run.Records)
        {
            if (request.Usage?.InputTokens is not >= 0 || request.Usage.OutputTokens is not >= 0)
            { usageComplete = false; continue; }
            long reportedInput = request.Usage.InputTokens.Value, reportedOutput = request.Usage.OutputTokens.Value;
            if (reportedInput > long.MaxValue - input || reportedOutput > long.MaxValue - output)
            { usageComplete = false; continue; } // Retain only representable reported subtotals; UI must show unknown.
            input += reportedInput; output += reportedOutput;
        }
        return new AiWorkflowCoverageLedger(run.Plan.PlannedRequests, run.Records.Count, run.Records.Count(r => r.Completed),
            run.Plan.Scope.Manifest.TotalMessages, CompletedMessages(run), run.Plan.Scope.Manifest.TotalFragments, fullFragments,
            fragments, run.Records.ToImmutableArray(), endReason, input, output, usageComplete);
    }
}
