using System.Text.Json;
using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services.Ai;

namespace WechatMemory.NativeApp.ViewModels;

public partial class MainViewModel
{
    public AiAssistantViewModel Ai { get; private set; } = null!;
    private HashSet<string>? _aiSupportedSources;
    private long _aiSourceEpoch;
    private bool _aiSourceChanging;
    private AiBrowseReturn? _aiBrowseReturn;
    public bool IsAiCitationContext => _aiBrowseReturn is not null && IsContextMode;
    public bool CanReturnFromAiCitation => IsAiCitationContext && CanWork;
    public double AiReturnScrollOffset { get; private set; }
    public bool AiReturnWasGlobal { get; private set; }

    private void InitializeAi(IAiSettingsStore? store, IAiProviderFactory? providers)
    {
        Ai = new AiAssistantViewModel(() => _worker is { IsAvailable: true } worker ? worker : null, _enqueue,
            store ?? new AiSettingsStore(Path.Combine(AppContext.BaseDirectory, "settings", "ai-settings.json")),
            providers ?? new AiProviderFactory());
        RefreshAiContext();
    }
    private void ReadAiCapabilities(JsonElement hello)
    {
        _aiSupportedSources = null;
        if (!hello.TryGetProperty("sourceCapabilities", out var sources)) return;
        var supported = new HashSet<string>(StringComparer.Ordinal);
        if (sources.ValueKind == JsonValueKind.Object)
            foreach (var source in sources.EnumerateObject())
            {
                if (source.Value.ValueKind != JsonValueKind.Array) continue;
                var caps = source.Value.EnumerateArray().Where(x => x.ValueKind == JsonValueKind.String).Select(x => x.GetString()).ToHashSet(StringComparer.Ordinal);
                if (caps.Contains("ai_scope_v1") && caps.Contains("message_row_refs_v1")) supported.Add(source.Name);
            }
        _aiSupportedSources = supported;
    }
    private void RefreshAiContext()
    {
        if (Ai is null) return;
        bool capable = _workerCapabilities.Contains("ai_scope_v1") && _workerCapabilities.Contains("message_row_refs_v1") &&
            _aiSupportedSources?.Contains(CurrentSource) == true;
        Ai.UpdateBrowser(new AiBrowserContext(CurrentSource, SourceSessionId ?? "", _aiSourceEpoch,
            SelectedConversation, _applied, _aiAppliedQuery, capable,
            !_closing && !_aiSourceChanging && IsConnected && _worker?.IsAvailable == true && !string.IsNullOrWhiteSpace(SourceSessionId)));
        OnPropertyChanged(nameof(IsAiCitationContext)); OnPropertyChanged(nameof(CanReturnFromAiCitation));
    }
    private string? _aiAppliedQuery;

    // Synchronous revocation happens BEFORE an import/reconnect/disconnect starts changing worker data.
    // Failed import may keep the ordinary browser intact, but it never resurrects an old AI ticket.
    private void BeginAiSourceChange()
    {
        ResetWorkspace();
        _aiSourceChanging = true; ++_aiSourceEpoch;
        _aiBrowseReturn = null;
        Ai?.InvalidateSource();
        RefreshAiContext();
    }
    private void AiSourceCommitted()
    {
        ++_aiSourceEpoch; _aiSourceChanging = false; _aiBrowseReturn = null; _aiAppliedQuery = null;
        Ai?.InvalidateSource();
    }

    /// <summary>Only an AI-service re-read can populate this context. Public IDs are never lookup keys.</summary>
    public async Task<bool> OpenAiCitationAsync(string refId, double returnScrollOffset = 0)
    {
        if (!CanWork || !Ai.CanNavigateCitations) return false;
        bool opened = false;
        await RunAsync(async () =>
        {
            long epoch = _aiSourceEpoch;
            var context = await Ai.ResolveCitationAsync(refId);
            if (context is null || epoch != _aiSourceEpoch || !IsConnected || _closing) return;
            if (_aiBrowseReturn is null)
            {
                _aiBrowseReturn = new AiBrowseReturn(IsGlobalSearchMode, IsContextMode, ContextMessages.ToArray(),
                    ContextConversation, ContextSummary, ContextCoverageNotice,
                    double.IsFinite(returnScrollOffset) ? Math.Max(0, returnScrollOffset) : 0);
            }
            // Leave conversation selection, original page window, search snapshot,
            // filters, cursors and collections untouched; only swap the context viewport.
            ContextMessages.Clear();
            for (int i = 0; i < context.Items.Length; ++i)
            {
                var item = context.Items[i];
                ContextMessages.Add(new ChatMessage(item.Id, item.Sender, item.Timestamp, item.Content, item.Kind,
                    Transcript: item.Transcript, IsContextFocus: i == context.FocusIndex) { ContextFocusName = "AI 引用目标" });
            }
            ContextConversation = new Conversation(context.Conversation.Id, context.Conversation.Title, 0,
                context.Conversation.Kind, CountKnown: false);
            ContextSummary = $"AI 原文核验 · 目标 {context.FocusIndex + 1}/{context.Items.Length}";
            ContextCoverageNotice = "目标已重新读取并核验；邻近消息只在本机展示，不自动加入 AI 外发范围。";
            IsContextMode = true;
            OnPropertyChanged(nameof(ContextConversation));
            Status = "已打开经重新核验的 AI 原文；可返回此前浏览位置。";
            UpdateFlags(); opened = true;
        }, "正在重新核验 AI 引用原文…");
        return opened;
    }
    public bool ReturnFromAiCitation()
    {
        if (!CanReturnFromAiCitation || _aiBrowseReturn is not { } previous) return false;
        ContextMessages.Clear();
        foreach (var item in previous.Context) ContextMessages.Add(item);
        ContextConversation = previous.ContextConversation;
        ContextSummary = previous.Summary; ContextCoverageNotice = previous.Notice;
        IsGlobalSearchMode = previous.Global; IsContextMode = previous.InContext;
        AiReturnScrollOffset = previous.ScrollOffset; AiReturnWasGlobal = previous.Global && !previous.InContext;
        _aiBrowseReturn = null;
        OnPropertyChanged(nameof(ContextConversation));
        Status = "已返回 AI 引用打开前的浏览／搜索位置。";
        UpdateFlags(); return true;
    }
    private sealed record AiBrowseReturn(bool Global, bool InContext, ChatMessage[] Context,
        Conversation? ContextConversation, string Summary, string Notice, double ScrollOffset);
}
