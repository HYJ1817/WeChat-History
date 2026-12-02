using System.Collections.Immutable;
using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services;

namespace WechatMemory.NativeApp.Services.Ai;

/// <summary>Checks citation membership against both the frozen scope and each request's supplied evidence.</summary>
public sealed class AiCitationService(AiScopeClient? scopeClient = null)
{
    private readonly AiScopeClient _scopeClient = scopeClient ?? new AiScopeClient();

    public ImmutableArray<AiValidatedParagraph> ValidateParagraphs(
        AiScopeSnapshot scope,
        IReadOnlyCollection<string> requestEvidenceRefIds,
        IEnumerable<AiAnswerParagraph> paragraphs)
    {
        ArgumentNullException.ThrowIfNull(scope);
        ArgumentNullException.ThrowIfNull(requestEvidenceRefIds);
        ArgumentNullException.ThrowIfNull(paragraphs);
        var evidence = BuildEvidence(scope, requestEvidenceRefIds);
        var scopeMembers = scope.RefIds.ToHashSet(StringComparer.Ordinal);
        var answer = paragraphs.ToArray();
        if (answer.Length > AiBudgets.MaxResultParagraphs)
            throw new WorkerException(AiErrorCodes.BudgetExceeded, "模型结果段落数超过安全上限，结果未标记为完成。");
        long totalChars = 0;
        long totalCitations = 0;
        var validated = ImmutableArray.CreateBuilder<AiValidatedParagraph>(answer.Length);
        foreach (var paragraph in answer)
        {
            if (paragraph is null || paragraph.Text is null)
                throw new WorkerException(AiErrorCodes.ScopeProtocolError, "模型结果段落格式不正确。");
            totalChars += paragraph.Text.Length;
            if (totalChars > AiBudgets.MaxResultChars)
                throw new WorkerException(AiErrorCodes.BudgetExceeded, "模型结果超过安全长度上限，结果未标记为完成。");
            if (paragraph.RefIds.IsDefault || paragraph.RefIds.Length > AiBudgets.MaxCitationsPerParagraph)
                throw new WorkerException(AiErrorCodes.BudgetExceeded, "单段引用数量超过安全上限。");
            totalCitations += paragraph.RefIds.Length;
            if (totalCitations > AiBudgets.MaxResultCitations)
                throw new WorkerException(AiErrorCodes.BudgetExceeded, "模型结果累计引用数量超过安全上限，结果未标记为完成。");

            bool sawInvalid = false;
            var accepted = ImmutableArray.CreateBuilder<string>();
            var seen = new HashSet<string>(StringComparer.Ordinal);
            foreach (string? refId in paragraph.RefIds)
            {
                if (string.IsNullOrWhiteSpace(refId) || !seen.Add(refId) ||
                    !scopeMembers.Contains(refId) || !evidence.Contains(refId))
                {
                    sawInvalid = true;
                    continue;
                }
                accepted.Add(refId);
            }

            bool verified = accepted.Count > 0 && !sawInvalid;
            string? notice = verified ? null : sawInvalid
                ? "此段含有不属于当前范围或本次请求证据的引用；该段未核实。"
                : "此段没有本次请求证据范围内的有效引用；该段未核实。";
            validated.Add(new AiValidatedParagraph(paragraph.Text, accepted.ToImmutable(), verified, notice));
        }
        return validated.MoveToImmutable();
    }

    /// <summary>
    /// Re-reads each cited target through the scope-authorized worker command. Any invalid or
    /// mismatching citation is removed from navigation and its paragraph remains explicitly unverified.
    /// </summary>
    public async Task<ImmutableArray<AiValidatedParagraph>> VerifyContextsAsync(
        IWorkerRequestClient worker,
        AiScopeSnapshot scope,
        IReadOnlyCollection<string> requestEvidenceRefIds,
        IEnumerable<AiAnswerParagraph> paragraphs,
        CancellationToken cancellationToken = default)
    {
        ArgumentNullException.ThrowIfNull(worker);
        var initial = ValidateParagraphs(scope, requestEvidenceRefIds, paragraphs);
        var verifiedRefs = new HashSet<string>(StringComparer.Ordinal);
        var invalidRefs = new HashSet<string>(StringComparer.Ordinal);
        foreach (string refId in initial.SelectMany(item => item.RefIds).Distinct(StringComparer.Ordinal))
        {
            cancellationToken.ThrowIfCancellationRequested();
            try
            {
                _ = await _scopeClient.GetMessageContextAsync(worker, scope, refId,
                    before: 0, after: 0, cancellationToken: cancellationToken).ConfigureAwait(false);
                verifiedRefs.Add(refId);
            }
            catch (OperationCanceledException) { throw; }
            catch (WorkerException e) when (e.Code == AiErrorCodes.InvalidReference)
            {
                invalidRefs.Add(refId);
            }
        }

        var result = ImmutableArray.CreateBuilder<AiValidatedParagraph>(initial.Length);
        foreach (var paragraph in initial)
        {
            var retained = paragraph.RefIds.Where(verifiedRefs.Contains).ToImmutableArray();
            bool allContextsVerified = paragraph.IsVerified && retained.Length == paragraph.RefIds.Length && retained.Length > 0;
            string? notice = allContextsVerified ? null : invalidRefs.Overlaps(paragraph.RefIds)
                ? "引用原文已变化或失效；该段未核实且不能跳转到近似记录。"
                : paragraph.VerificationNotice ?? "引用原文尚未完成核验；该段未核实。";
            result.Add(paragraph with { RefIds = retained, IsVerified = allContextsVerified, VerificationNotice = notice });
        }
        return result.MoveToImmutable();
    }

    /// <summary>Resolves a displayed citation only after worker-side locator and content revalidation.</summary>
    public Task<AiCitationContext> ResolveContextAsync(
        IWorkerRequestClient worker,
        AiScopeSnapshot scope,
        string refId,
        CancellationToken cancellationToken = default) =>
        _scopeClient.GetMessageContextAsync(worker, scope, refId, cancellationToken: cancellationToken);

    private static HashSet<string> BuildEvidence(AiScopeSnapshot scope, IReadOnlyCollection<string> requestEvidenceRefIds)
    {
        if (requestEvidenceRefIds.Count > AiBudgets.MaxCandidates)
            throw new WorkerException(AiErrorCodes.BudgetExceeded, "本次请求证据集合超过安全上限。");
        var members = scope.RefIds.ToHashSet(StringComparer.Ordinal);
        var evidence = new HashSet<string>(StringComparer.Ordinal);
        foreach (string? refId in requestEvidenceRefIds)
        {
            if (string.IsNullOrWhiteSpace(refId) || !members.Contains(refId) || !evidence.Add(refId))
                throw new WorkerException(AiErrorCodes.InvalidReference, "本次请求的证据集合为空、重复或不属于当前冻结范围。");
        }
        return evidence;
    }
}
