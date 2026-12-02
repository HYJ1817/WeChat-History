using System.Collections.Immutable;
using System.Globalization;
using System.Security.Cryptography;
using System.Text;

namespace WechatMemory.NativeApp.Models;

public enum AiScopeMode { Conversation, Selection }
public enum AiTaskKind { Summary, Extraction, Question }
public enum AiRunState { Idle, Preparing, AwaitingConsent, Running, Verifying, Completed, Cancelled, Failed, Stale }

/// <summary>Conservative Native-side ceilings shared by scope, workflow, citation and export code.</summary>
public static class AiBudgets
{
    public const int MaxCandidates = 200_000;
    public const long MaxScopeTextBytes = 16L * 1024 * 1024;
    public const long MaxWorkerLedgerBytes = 32L * 1024 * 1024;
    public const int MaxWorkerScopes = 2;
    public const int MaxRpcPageBytes = 512 * 1024;
    public const int MaxRpcPageItems = 100;
    public const int MaxTotalFragments = 400_000;
    public const int MaxSelectionTokens = MaxCandidates;
    public const int MaxConsentQuestionChars = 10_000;
    public const int MaxResultChars = 1_000_000;
    public const int MaxResultParagraphs = 20_000;
    public const int MaxCitationsPerParagraph = 100;
    public const int MaxResultCitations = 20_000;
    public const int MaxExportBytes = 2 * 1024 * 1024;
    public const int MaxProviderRequests = 64;
    public static readonly TimeSpan ScopeLifetime = TimeSpan.FromHours(2);
    public static readonly TimeSpan ConsentLifetime = TimeSpan.FromMinutes(10);
    public static readonly TimeSpan RunLifetime = TimeSpan.FromMinutes(30);
    public static readonly TimeSpan LocalRpcTimeout = TimeSpan.FromSeconds(60);
}

public static class AiErrorCodes
{
    public const string ScopeExpired = "AI_SCOPE_EXPIRED";
    public const string ScopeStale = "AI_SCOPE_STALE";
    public const string SelectionExpired = "AI_SELECTION_EXPIRED";
    public const string InvalidReference = "AI_INVALID_REFERENCE";
    public const string BudgetExceeded = "AI_BUDGET_EXCEEDED";
    public const string ScopeProtocolError = "AI_SCOPE_PROTOCOL_ERROR";
    public const string ScopeUnsupported = "AI_SCOPE_UNSUPPORTED";
    public const string ScopeReadFailed = "AI_SCOPE_READ_FAILED";
}

public sealed record AiConversationIdentity(string Id, string Title, string Kind);

public sealed record AiCoverage(bool Complete, int PartialMessages, ImmutableArray<string> Warnings)
{
    public static AiCoverage Create(bool complete, int partialMessages, IEnumerable<string>? warnings = null) =>
        new(complete, partialMessages, (warnings ?? []).ToImmutableArray());
}

public sealed record AiScopeManifest(
    string ScopeId,
    string SourceSessionId,
    string Source,
    AiConversationIdentity Conversation,
    AiScopeMode Mode,
    string? StartDate,
    string? EndDate,
    int TotalMessages,
    int TotalFragments,
    long TextBytes,
    string ScopeHash,
    bool RangeComplete,
    AiCoverage Coverage,
    DateTimeOffset CreatedAt,
    DateTimeOffset ExpiresAt,
    bool IncludeTranscripts);

/// <summary>A wire-v1 text fragment. Fragments with the same RefId form one message identity.</summary>
public sealed record AiMessageFragment(
    string RefId,
    int FragmentIndex,
    int FragmentCount,
    string Sender,
    string Timestamp,
    string Kind,
    string Content,
    string? Transcript = null);

/// <summary>Frozen, fully fetched Native-side scope; construction copies the supplied fragment list.</summary>
public sealed class AiScopeSnapshot
{
    private readonly ImmutableArray<string> _refIds;
    public AiScopeManifest Manifest { get; }
    public ImmutableArray<AiMessageFragment> Fragments { get; }
    public ImmutableArray<string> RefIds => _refIds;

    internal AiScopeSnapshot(AiScopeManifest manifest, IEnumerable<AiMessageFragment> fragments)
    {
        Manifest = manifest ?? throw new ArgumentNullException(nameof(manifest));
        Fragments = (fragments ?? throw new ArgumentNullException(nameof(fragments))).ToImmutableArray();
        var refs = ImmutableArray.CreateBuilder<string>();
        string? last = null;
        foreach (var fragment in Fragments)
        {
            if (!string.Equals(last, fragment.RefId, StringComparison.Ordinal))
            {
                if (last is not null && string.CompareOrdinal(last, fragment.RefId) >= 0)
                    throw new ArgumentException("Frozen fragments must be grouped in chronological reference order.", nameof(fragments));
                refs.Add(fragment.RefId);
                last = fragment.RefId;
            }
        }
        _refIds = refs.ToImmutable();
    }

    public ImmutableArray<AiMessageFragment> GetFragments(string refId)
    {
        int low = 0, high = Fragments.Length - 1, found = -1;
        while (low <= high)
        {
            int middle = low + ((high - low) / 2);
            int comparison = string.CompareOrdinal(Fragments[middle].RefId, refId);
            if (comparison < 0) low = middle + 1;
            else if (comparison > 0) high = middle - 1;
            else { found = middle; break; }
        }
        if (found < 0) return [];
        int first = found, end = found + 1;
        while (first > 0 && string.Equals(Fragments[first - 1].RefId, refId, StringComparison.Ordinal)) first--;
        while (end < Fragments.Length && string.Equals(Fragments[end].RefId, refId, StringComparison.Ordinal)) end++;
        return Fragments[first..end];
    }

    public string GetMessageText(string refId, bool transcript = false) => string.Concat(
        GetFragments(refId).Select(fragment => transcript ? fragment.Transcript ?? "" : fragment.Content));
}

/// <summary>Caller-facing range request; row tokens are ephemeral input and never enter the frozen manifest.</summary>
public sealed record AiScopeRequest(
    string Source,
    string SourceSessionId,
    string ConversationId,
    AiScopeMode Mode,
    string? StartDate,
    string? EndDate,
    ImmutableArray<string> RowTokens,
    bool IncludeTranscripts)
{
    public static AiScopeRequest ForConversation(
        string source, string sourceSessionId, string conversationId,
        string? startDate, string? endDate, bool includeTranscripts = false) =>
        new(source, sourceSessionId, conversationId, AiScopeMode.Conversation, startDate, endDate, [], includeTranscripts);

    public static AiScopeRequest ForSelection(
        string source, string sourceSessionId, string conversationId,
        IEnumerable<string> rowTokens, bool includeTranscripts = false) =>
        new(source, sourceSessionId, conversationId, AiScopeMode.Selection, null, null,
            (rowTokens ?? throw new ArgumentNullException(nameof(rowTokens))).ToImmutableArray(), includeTranscripts);
}

public sealed record AiTaskRequest(AiTaskKind Task, string? Question = null)
{
    public string ConsentQuestion => Task == AiTaskKind.Question ? Question ?? "" : "";
}

/// <summary>Short-lived, immutable authorization binding; it contains no provider secret or row token.</summary>
public sealed record AiConsentBinding(
    string ScopeHash,
    AiTaskKind Task,
    string Question,
    string ProfileVersion,
    string BindingHash,
    DateTimeOffset CreatedAt,
    DateTimeOffset ExpiresAt)
{
    public static AiConsentBinding Create(
        AiScopeManifest scope, AiTaskRequest task, string profileVersion, DateTimeOffset now)
    {
        ArgumentNullException.ThrowIfNull(scope);
        ArgumentNullException.ThrowIfNull(task);
        ValidateTask(task);
        if (string.IsNullOrWhiteSpace(profileVersion))
            throw new ArgumentException("需要明确的模型配置版本。", nameof(profileVersion));
        string question = task.ConsentQuestion;
        return new(scope.ScopeHash, task.Task, question, profileVersion,
            ComputeBindingHash(scope.ScopeHash, task.Task, question, profileVersion), now,
            now + AiBudgets.ConsentLifetime);
    }

    public bool Matches(AiScopeManifest scope, AiTaskRequest task, string profileVersion, DateTimeOffset now)
    {
        if (scope is null || task is null || string.IsNullOrWhiteSpace(profileVersion) || now >= ExpiresAt || now < CreatedAt)
            return false;
        try { ValidateTask(task); }
        catch (ArgumentException) { return false; }
        string question = task.ConsentQuestion;
        return string.Equals(ScopeHash, scope.ScopeHash, StringComparison.Ordinal) &&
            Task == task.Task && string.Equals(Question, question, StringComparison.Ordinal) &&
            string.Equals(ProfileVersion, profileVersion, StringComparison.Ordinal) &&
            string.Equals(BindingHash, ComputeBindingHash(scope.ScopeHash, task.Task, question, profileVersion), StringComparison.Ordinal);
    }

    private static string ComputeBindingHash(string scopeHash, AiTaskKind task, string question, string profileVersion)
    {
        using var hash = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
        foreach (string value in new[] { "ai-consent-v1", scopeHash, task.ToString(), question, profileVersion })
        {
            byte[] bytes = new UTF8Encoding(false, true).GetBytes(value);
            hash.AppendData(Encoding.ASCII.GetBytes(bytes.Length.ToString(CultureInfo.InvariantCulture) + ":"));
            hash.AppendData(bytes);
        }
        return Convert.ToHexStringLower(hash.GetHashAndReset());
    }

    internal static void ValidateTask(AiTaskRequest task)
    {
        if (!Enum.IsDefined(task.Task)) throw new ArgumentException("AI 任务类型无效。", nameof(task));
        if (task.Task == AiTaskKind.Question)
        {
            if (string.IsNullOrWhiteSpace(task.Question) || task.Question.Length > AiBudgets.MaxConsentQuestionChars)
                throw new ArgumentException("问题不能为空且不能超过允许长度。", nameof(task));
        }
        else if (!string.IsNullOrEmpty(task.Question))
            throw new ArgumentException("总结和提取任务不能夹带问题文本。", nameof(task));
    }
}

public sealed record AiRunProgress(
    AiRunState State,
    string Message,
    int ProcessedMessages = 0,
    int TotalMessages = 0,
    int ProcessedRequests = 0,
    int PlannedRequests = 0);

public sealed class AiRunStateMachine
{
    private static readonly IReadOnlyDictionary<AiRunState, AiRunState[]> Allowed = new Dictionary<AiRunState, AiRunState[]>
    {
        [AiRunState.Idle] = [AiRunState.Preparing],
        [AiRunState.Preparing] = [AiRunState.AwaitingConsent, AiRunState.Cancelled, AiRunState.Failed, AiRunState.Stale],
        [AiRunState.AwaitingConsent] = [AiRunState.Running, AiRunState.Cancelled, AiRunState.Failed, AiRunState.Stale],
        [AiRunState.Running] = [AiRunState.Verifying, AiRunState.Cancelled, AiRunState.Failed, AiRunState.Stale],
        [AiRunState.Verifying] = [AiRunState.Completed, AiRunState.Cancelled, AiRunState.Failed, AiRunState.Stale],
        [AiRunState.Completed] = [AiRunState.Idle],
        [AiRunState.Cancelled] = [AiRunState.Idle],
        [AiRunState.Failed] = [AiRunState.Idle],
        [AiRunState.Stale] = [AiRunState.Idle],
    };

    public AiRunState State { get; private set; } = AiRunState.Idle;

    public void TransitionTo(AiRunState next)
    {
        if (!Allowed.TryGetValue(State, out var allowed) || !allowed.Contains(next))
            throw new InvalidOperationException($"不允许 AI 状态从 {State} 转为 {next}。");
        State = next;
    }
}

public sealed record AiAnswerParagraph(string Text, ImmutableArray<string> RefIds)
{
    public static AiAnswerParagraph Create(string text, IEnumerable<string>? refIds = null) =>
        new(text ?? throw new ArgumentNullException(nameof(text)), (refIds ?? []).ToImmutableArray());
}

/// <summary>A paragraph with only citations belonging both to the scope and its submitted evidence.</summary>
public sealed record AiValidatedParagraph(
    string Text,
    ImmutableArray<string> RefIds,
    bool IsVerified,
    string? VerificationNotice);

public sealed record AiTaskResult(
    AiRunState State,
    AiTaskKind Task,
    ImmutableArray<AiValidatedParagraph> Paragraphs,
    bool IsComplete,
    bool OutputTruncated,
    ImmutableArray<string> Warnings,
    DateTimeOffset CreatedAt)
{
    public string PlainText => string.Join("\n\n", Paragraphs.Select(paragraph => paragraph.Text));
}

public sealed record AiContextMessage(
    string Id,
    string Sender,
    string Timestamp,
    string Kind,
    string Content,
    string? Transcript);

/// <summary>Re-read, worker-verified original message and bounded adjacent display context.</summary>
public sealed record AiCitationContext(
    string ScopeId,
    string SourceSessionId,
    string RefId,
    AiConversationIdentity Conversation,
    ImmutableArray<AiContextMessage> Items,
    int FocusIndex,
    bool HasEarlier,
    bool HasLater)
{
    public AiContextMessage Focus => Items[FocusIndex];
}
