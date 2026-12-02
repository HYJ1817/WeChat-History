using System.Collections.Immutable;

namespace WechatMemory.NativeApp.Models;

/// <summary>Explicit local ceilings; no remote token-counting or automatic budget expansion.</summary>
public sealed record AiWorkflowLimits(
    int MaxRequests = 64,
    int MaxResultChars = 160_000,
    int MaxIntermediateChars = 1_000_000,
    int MaxIntermediateRequestChars = 2_048,
    int MaxCitationOccurrences = 8_000,
    int PromptSafetyTokens = 512,
    int MaxInputBytes = 32 * 1024 * 1024);

public enum AiWorkflowStage { Analyze, EvidenceReview, Synthesize }

public sealed record AiWorkflowRequestPlan(
    int RequestIndex, AiWorkflowStage Stage, int Level,
    ImmutableArray<int> Dependencies, int EstimatedInputTokens, int OutputCharLimit);

/// <summary>Only AiWorkflow can issue plans. This object retains the frozen local preview, not SDK objects.</summary>
public sealed class AiWorkflowPlan
{
    internal AiWorkflowPlan(Guid owner, long generation, AiScopeSnapshot scope, AiTaskRequest task,
        AiProviderSettings settings, string configurationBinding, string receivingHost,
        ImmutableArray<AiWorkflowRequestPlan> requests, int chunkCount,
        long estimatedInputTokens, long estimatedOutputTokens, DateTimeOffset createdAt,
        DateTimeOffset expiresAt, AiWorkflowLimits limits, object executionPlan)
    {
        Owner = owner; Generation = generation; Scope = scope; Task = task; Settings = settings;
        ConfigurationBinding = configurationBinding; ReceivingHost = receivingHost; Requests = requests;
        ChunkCount = chunkCount; EstimatedInputTokens = estimatedInputTokens;
        EstimatedOutputTokens = estimatedOutputTokens; CreatedAt = createdAt; ExpiresAt = expiresAt;
        Limits = limits; ExecutionPlan = executionPlan;
    }
    internal Guid Owner { get; }
    internal long Generation { get; }
    internal AiProviderSettings Settings { get; }
    internal object ExecutionPlan { get; }
    public AiScopeSnapshot Scope { get; }
    public AiTaskRequest Task { get; }
    public string ConfigurationBinding { get; }
    public string ReceivingHost { get; }
    public AiProtocolKind Protocol => Settings.Protocol;
    public string Model => Settings.Model;
    public ImmutableArray<AiWorkflowRequestPlan> Requests { get; }
    public int ChunkCount { get; }
    /// <summary>Worst-case bounded plan, including all hierarchy and QA raw-evidence review requests.</summary>
    public int PlannedRequests => Requests.Length;
    public long EstimatedInputTokens { get; }
    public long EstimatedOutputTokens { get; }
    public DateTimeOffset CreatedAt { get; }
    public DateTimeOffset ExpiresAt { get; }
    public TimeSpan MaximumDuration => AiBudgets.RunLifetime;
    public AiWorkflowLimits Limits { get; }
    public override string ToString() => $"AiWorkflowPlan {{ Chunks = {ChunkCount}, Requests = {PlannedRequests} }}";
}

/// <summary>Opaque, single-use, workflow-issued authorization. A forged AiConsentBinding is insufficient.</summary>
public sealed class AiWorkflowConsent
{
    internal AiWorkflowConsent(AiWorkflowPlan plan, AiConsentBinding binding) { Plan = plan; Binding = binding; }
    internal AiWorkflowPlan Plan { get; }
    public AiConsentBinding Binding { get; }
}

/// <summary>Read from current application state, never reconstructed from the old plan.</summary>
public sealed record AiWorkflowGuard(string Source, string SourceSessionId, AiProviderSettings Settings,
    bool WorkerAvailable = true);

/// <summary>Consumers must check IsCurrent before applying a queued UI callback.</summary>
public sealed record AiWorkflowUpdate(Guid RunId, string SourceSessionId, string ConfigurationBinding,
    AiRunProgress Progress, string TextDelta = "", bool IsIntermediate = false);

public sealed record AiWorkflowFragmentCoverage(string RefId, int FragmentIndex, int FragmentCount,
    int PartIndex, int PartCount, int RequestIndex, bool Completed);

public sealed record AiWorkflowRequestCoverage(int RequestIndex, AiWorkflowStage Stage, int Level,
    ImmutableArray<string> RawEvidenceRefIds, ImmutableArray<string> InheritedVerifiedRefIds,
    ImmutableArray<string> ValidatedOutputRefIds, bool Completed, bool NoHit,
    AiProviderFinishReason? FinishReason, AiTokenUsage? Usage, string? EndReason);

public sealed record AiWorkflowCoverageLedger(int PlannedRequests, int StartedRequests, int CompletedRequests,
    int PlannedMessages, int CompletedMessages, int PlannedFragments, int CompletedFragments,
    ImmutableArray<AiWorkflowFragmentCoverage> Fragments,
    ImmutableArray<AiWorkflowRequestCoverage> Requests, string EndReason,
    long InputTokensReported, long OutputTokensReported, bool UsageComplete);

public sealed record AiWorkflowOutcome(Guid RunId, AiTaskResult Result, AiWorkflowCoverageLedger Coverage);

/// <summary>Only fixed safe messages are surfaced; never wrap a raw exception.</summary>
public sealed class AiWorkflowException(string code, string message) : Exception(message)
{
    public string Code { get; } = code;
}
