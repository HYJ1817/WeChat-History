using System.Collections.Immutable;
using System.Collections.ObjectModel;
using System.Globalization;
using System.Text;
using CommunityToolkit.Mvvm.ComponentModel;
using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services;
using WechatMemory.NativeApp.Services.Ai;

namespace WechatMemory.NativeApp.ViewModels;

/// <summary>Immutable live browser identity; never contains a key, model or message body.</summary>
public sealed record AiBrowserContext(string Source, string SourceSessionId, long SourceEpoch,
    Conversation? Conversation, DateRange AppliedDates, string? AppliedQuery, bool Supported, bool Available);

/// <summary>Independent editable profile. Every keystroke revokes old authorization, including unsaved edits.</summary>
public sealed class AiProfileEditor : ObservableObject
{
    private string endpoint = "", model = "", apiKey = "", contextBudget = "16000", outputBudget = "2048", customHeadersText = "", modelCatalogStatus = "";
    private bool loopback, remember, rememberCustomHeaders;
    private int apiKindIndex;
    public event Action? Edited;
    public AiProtocolKind Protocol { get; }
    public AiProfileEditor(AiProtocolKind protocol) => Protocol = protocol;
    private void Change<T>(ref T field, T value, string name)
    {
        if (SetProperty(ref field, value, name)) Edited?.Invoke();
    }
    public string Endpoint { get => endpoint; set => Change(ref endpoint, value, nameof(Endpoint)); }
    public string Model { get => model; set => Change(ref model, value, nameof(Model)); }
    public string ApiKey { get => apiKey; set => Change(ref apiKey, value, nameof(ApiKey)); }
    public string ContextBudget { get => contextBudget; set => Change(ref contextBudget, value, nameof(ContextBudget)); }
    public string OutputBudget { get => outputBudget; set => Change(ref outputBudget, value, nameof(OutputBudget)); }
    public string CustomHeadersText { get => customHeadersText; set => Change(ref customHeadersText, value, nameof(CustomHeadersText)); }
    public string ModelCatalogStatus { get => modelCatalogStatus; private set => SetProperty(ref modelCatalogStatus, value); }
    public bool AllowLoopbackHttp { get => loopback; set => Change(ref loopback, value, nameof(AllowLoopbackHttp)); }
    public bool RememberApiKey { get => remember; set => Change(ref remember, value, nameof(RememberApiKey)); }
    public bool RememberCustomHeaders { get => rememberCustomHeaders; set => Change(ref rememberCustomHeaders, value, nameof(RememberCustomHeaders)); }
    public int ApiKindIndex { get => apiKindIndex; set => Change(ref apiKindIndex, value, nameof(ApiKindIndex)); }
    public ObservableCollection<AiModelOption> Models { get; } = [];
    internal void SetModelCatalogStatus(string value) => ModelCatalogStatus = value;
    internal void Load(AiProviderSettings p)
    {
        Endpoint = p.Endpoint; Model = p.Model; ApiKey = p.ApiKey;
        AllowLoopbackHttp = p.AllowLoopbackHttp; RememberApiKey = p.RememberApiKey;
        RememberCustomHeaders = p.RememberCustomHeaders;
        ApiKindIndex = p.OpenAiApi == AiOpenAiApiKind.Responses ? 1 : 0;
        CustomHeadersText = p.CustomHeaders.IsDefaultOrEmpty ? "" : string.Join(Environment.NewLine, p.CustomHeaders.Select(h => $"{h.Name}: {h.Value}"));
        ContextBudget = p.ContextTokenLimit.ToString(CultureInfo.InvariantCulture);
        OutputBudget = p.MaxOutputTokens.ToString(CultureInfo.InvariantCulture);
        Models.Clear(); ModelCatalogStatus = "";
    }
    internal AiProviderSettings Freeze(long version, bool requireModel = false)
    {
        if (ApiKindIndex is not (0 or 1) || (Protocol == AiProtocolKind.Anthropic && ApiKindIndex != 0) ||
            !int.TryParse(ContextBudget, NumberStyles.None, CultureInfo.InvariantCulture, out int context) ||
            !int.TryParse(OutputBudget, NumberStyles.None, CultureInfo.InvariantCulture, out int output))
            throw new AiProviderException(AiProviderErrorCode.InvalidConfiguration);
        var headers = ParseCustomHeaders(CustomHeadersText);
        var p = new AiProviderSettings(Protocol, Endpoint.Trim(), Model.Trim(), ApiKey, version,
            AllowLoopbackHttp, RememberApiKey, context, output,
            Protocol == AiProtocolKind.OpenAiCompatible && ApiKindIndex == 1 ? AiOpenAiApiKind.Responses : AiOpenAiApiKind.ChatCompletions,
            headers, RememberCustomHeaders);
        AiEndpointPolicy.Validate(p, requireCredentials: false, requireModel: requireModel);
        return p;
    }
    private static ImmutableArray<AiRequestHeader> ParseCustomHeaders(string text)
    {
        if (string.IsNullOrWhiteSpace(text)) return [];
        if (text.Length > 32768) throw new AiProviderException(AiProviderErrorCode.InvalidConfiguration);
        var builder = ImmutableArray.CreateBuilder<AiRequestHeader>();
        // WinUI's multiline TextBox may expose Enter as CR, LF or CRLF; each is a row delimiter, never a header value.
        foreach (string line in text.Replace("\r\n", "\n", StringComparison.Ordinal).Replace('\r', '\n').Split('\n', StringSplitOptions.RemoveEmptyEntries))
        {
            int separator = line.IndexOf(':');
            if (separator <= 0) throw new AiProviderException(AiProviderErrorCode.InvalidConfiguration);
            builder.Add(new(line[..separator].Trim(' '), line[(separator + 1)..].Trim(' ')));
        }
        ImmutableArray<AiRequestHeader> result = builder.ToImmutable();
        AiRequestHeaderPolicy.Validate(result);
        return result;
    }
    public override string ToString() => "AiProfileEditor { [private settings] }";
}

public sealed record AiCitationButton(string RefId, string Label);

/// <summary>
/// Native-only AI session. Local RPC preparation is complete before consent; no HTTP, consent wait,
/// or scope reading owns MainViewModel's OperationGate/IsBusy. Output is literal text, never HTML.
/// </summary>
public sealed class AiAssistantViewModel : ObservableObject
{
    private readonly Func<IWorkerRequestClient?> readWorker;
    private readonly Action<Action> enqueue;
    private readonly IAiSettingsStore settingsStore;
    private readonly IAiProviderFactory providers;
    private readonly AiScopeClient scopes = new();
    private readonly AiCitationService citations = new();
    private readonly AiResultExporter exporter = new();
    private readonly IAiModelCatalogClient modelCatalog;
    private readonly AiWorkflow workflow;
    private AiBrowserContext browser = new("demo", "", 0, null, new(null, null), null, false, false);
    private AiSettingsSnapshot settings = AiSettingsSnapshot.Empty;
    private AiScopeSnapshot? scope;
    private AiScopeRequest? frozenRequest;
    private IWorkerRequestClient? scopeWorker;
    private AiWorkflowPlan? plan;
    private AiTaskResult? result;
    private readonly Dictionary<string, DateTimeOffset> selected = new(StringComparer.Ordinal);
    private string? selectionConversation;
    private long selectionBytes;
    private bool selectionInvalid, loadingSettings, settingsDirty, dateEdited, disposed, stopping;
    private long generation, configRevision;
    private CancellationTokenSource? operationCancellation;
    private Task activeTask = Task.CompletedTask;
    private Task cleanupTask = Task.CompletedTask;
    private bool working, selectionMode, includeTranscripts, clearing, fetchingModels;
    private int activeProtocolIndex, scopeModeIndex;
    private DateTimeOffset? startDate, endDate;
    private string question = "", text = "", status = "选择范围后先在本机准备，确认前不会请求模型。", feedback = "";
    private AiDraftTextBuffer? activeDraft;
    private string coverage = "", markdown = "";
    private AiRunState state = AiRunState.Idle;
    private bool resultNavigationValid;
    public AiProfileEditor OpenAi { get; } = new(AiProtocolKind.OpenAiCompatible);
    public AiProfileEditor Anthropic { get; } = new(AiProtocolKind.Anthropic);
    public ObservableCollection<AiCitationButton> CitationButtons { get; } = [];

    public AiAssistantViewModel(Func<IWorkerRequestClient?> readWorker, Action<Action> enqueue,
        IAiSettingsStore settingsStore, IAiProviderFactory providers, IAiModelCatalogClient? modelCatalog = null)
    {
        this.readWorker = readWorker; this.enqueue = enqueue;
        this.settingsStore = settingsStore; this.providers = providers;
        this.modelCatalog = modelCatalog ?? new AiModelCatalogClient();
        workflow = new AiWorkflow(providers);
        OpenAi.Edited += ConfigurationEdited; Anthropic.Edited += ConfigurationEdited;
        LoadEditors(settingsStore.Current);
    }

    public AiRunState State { get => state; private set => SetProperty(ref state, value); }
    public bool IsWorking { get => working; private set { SetProperty(ref working, value); Flags(); } }
    public bool IsStopping => stopping;
    public string Status { get => status; private set => SetProperty(ref status, value); }
    public string Feedback { get => feedback; private set => SetProperty(ref feedback, value); }
    public string ResultText { get => text; private set { SetProperty(ref text, value); OnPropertyChanged(nameof(HasResult)); } }
    public string CoverageText { get => coverage; private set => SetProperty(ref coverage, value); }
    public bool HasResult => ResultText.Length > 0;
    public bool NeedsReplacement => IsWorking || HasResult || plan is not null;
    public bool SettingsDirty => settingsDirty;
    public long ConfigurationRevision => configRevision;
    public bool CanPrepare => !disposed && !clearing && !IsWorking && browser.Available && browser.Supported && browser.Conversation is not null && !settingsDirty && CurrentWorker() is not null;
    public bool CanConfirm => !disposed && !clearing && !IsWorking && plan is not null && State == AiRunState.AwaitingConsent && !settingsDirty &&
        browser.Available && scopeWorker is { } worker && IsCurrentWorker(worker);
    public bool CanNavigateCitations => !disposed && resultNavigationValid && browser.Available && scope is not null &&
        scope.Manifest.ExpiresAt > DateTimeOffset.UtcNow && scopeWorker is { } worker && IsCurrentWorker(worker);
    public string CapabilityNotice => !browser.Available || CurrentWorker() is null ? "请连接或导入数据源。" : !browser.Supported
        ? "当前工作进程或所选来源不支持完整 AI 范围和可信行引用；不会回退分析首屏。" : "";
    public string ConfigurationSummary => settingsDirty ? "设置有未保存编辑；旧确认已撤销，请先保存设置。" :
        $"活动协议：{SettingsProtocolLabel(settings.ActiveProfile)} · 模型：{(settings.ActiveProfile.Model.Length == 0 ? "未配置" : settings.ActiveProfile.Model)}";
    public int ActiveProtocolIndex
    {
        get => activeProtocolIndex;
        set { if (SetProperty(ref activeProtocolIndex, value)) ConfigurationEdited(); }
    }
    public int ScopeModeIndex
    {
        get => scopeModeIndex;
        set { if (SetProperty(ref scopeModeIndex, value)) RangeEdited(); }
    }
    public bool SelectionMode
    {
        get => selectionMode;
        set { if (SetProperty(ref selectionMode, value)) Flags(); }
    }
    public bool IncludeTranscripts
    {
        get => includeTranscripts;
        set { if (SetProperty(ref includeTranscripts, value)) RangeEdited(); }
    }
    public DateTimeOffset? StartDate
    {
        get => startDate;
        set { if (SetProperty(ref startDate, value)) { dateEdited = true; RangeEdited(); } }
    }
    public DateTimeOffset? EndDate
    {
        get => endDate;
        set { if (SetProperty(ref endDate, value)) { dateEdited = true; RangeEdited(); } }
    }
    public string Question
    {
        get => question;
        set { if (SetProperty(ref question, value)) Revoke("问题已修改；请重新准备并确认。", releaseScope: false); }
    }
    public int SelectedCount => selected.Count;
    public string SelectionSummary => selectionInvalid ? "选择已失效或超出预算，必须清空后重新选择；不会发送部分选择。" :
        $"已选 {selected.Count:N0} 条 · 同会话跨页保留 · {AiBudgets.ScopeLifetime.TotalHours:0.##} 小时内有效";
    public string ScopeNotice => scope is not null && browser.Conversation?.Id != scope.Manifest.Conversation.Id
        ? "注意：当前正在浏览另一会话；AI 仍绑定下方显示的原冻结范围。" :
        ScopeModeIndex == 1 ? "仅分析选中消息，不混入日期条件。" : "日期范围不继承关键词。";
    public string ScopeSummary => scope is { } s ? DescribeScope(s.Manifest) :
        $"当前来源：{SourceLabel(browser.Source)} · 会话：{browser.Conversation?.Title ?? "未选择"}\nAI 日期：{DateLabel(startDate)} 至 {DateLabel(endDate)}（含首尾，UTC+08:00）；{(ScopeModeIndex == 1 ? SelectionSummary : "完整会话，不限关键词")}";
    public string ConsentSummary => plan is { } p ?
        $"接收主机：{p.ReceivingHost}\n协议：{SettingsProtocolLabel(p.Settings)}\n模型：{p.Model}\n自定义请求头：{(p.Settings.CustomHeaders.IsDefault ? 0 : p.Settings.CustomHeaders.Length)} 项（值不在预览显示）\n{DescribeScope(p.Scope.Manifest)}\n字段：发送者、UTC 时间、类型、规范正文{(p.Scope.Manifest.IncludeTranscripts ? "、既有转写" : "；不含转写")}。不上传图片、音频二进制、附件、原始 XML。正文自身可能包含私人信息，不承诺自动脱敏。\n解析覆盖：{(p.Scope.Manifest.Coverage.Complete ? "完整" : $"不完整（{p.Scope.Manifest.Coverage.PartialMessages:N0} 条）")}\n{string.Join("\n", p.Scope.Manifest.Coverage.Warnings)}\n预计 {p.ChunkCount} 段，最多 {p.PlannedRequests} 次请求；输入约 {p.EstimatedInputTokens:N0} token、输出预算约 {p.EstimatedOutputTokens:N0} token（均为本机估计，不是账单）。\n确认有效至 {p.ExpiresAt.ToLocalTime():HH:mm:ss}。已发送的数据无法撤回；取消不保证服务端停止处理或计费。\n可展开下方全部 {p.Scope.Fragments.Length:N0} 个正文分片逐条核对，不只是首屏。" : "";
    public IReadOnlyList<AiMessageFragment> PreviewFragments => scope?.Fragments ?? ImmutableArray<AiMessageFragment>.Empty;
    public AiWorkflowPlan? PendingPlan => plan;
    public AiScopeSnapshot? PreparedScope => scope;

    public void UpdateBrowser(AiBrowserContext current)
    {
        bool changedSource = browser.SourceEpoch != current.SourceEpoch || browser.SourceSessionId != current.SourceSessionId || browser.Source != current.Source;
        browser = current;
        if (changedSource) InvalidateSource();
        if (scope is null && !dateEdited) CopyAppliedDates();
        Flags();
    }

    public void UseAppliedDates()
    {
        CopyAppliedDates(); dateEdited = false;
        RangeEdited(); Feedback = "已复制中栏已应用日期；未应用的编辑值及关键词均未复制。";
    }
    private void CopyAppliedDates()
    {
        startDate = ParseDate(browser.AppliedDates.StartDate); endDate = ParseDate(browser.AppliedDates.EndDate);
        OnPropertyChanged(nameof(StartDate)); OnPropertyChanged(nameof(EndDate));
    }
    private static DateTimeOffset? ParseDate(string? date) => date is null ? null :
        new DateTimeOffset(DateOnly.ParseExact(date, "yyyy-MM-dd", CultureInfo.InvariantCulture).ToDateTime(TimeOnly.MinValue), DateRange.Offset);
    private static string DateLabel(DateTimeOffset? date) => date?.ToString("yyyy-MM-dd", CultureInfo.InvariantCulture) ?? "不限";

    public bool IsSelected(ChatMessage message) => message.RowToken is { } token && selected.ContainsKey(token);
    public bool CanSelect(ChatMessage message) => !disposed && browser.Available && browser.Supported &&
        browser.Conversation is not null && !string.IsNullOrWhiteSpace(message.RowToken);
    public bool ToggleSelection(ChatMessage message, bool add)
    {
        if (!CanSelect(message)) { Feedback = "此消息缺少可信行引用，不能用于 AI 选择；请刷新消息。"; return false; }
        string token = message.RowToken!;
        if (add)
        {
            if (selectionInvalid || selected.Values.Any(time => DateTimeOffset.UtcNow - time >= AiBudgets.ScopeLifetime))
            { selectionInvalid = true; Feedback = "选择已过期，必须整体清空并重新选择。"; Flags(); return false; }
            if (selectionConversation is not null && selectionConversation != browser.Conversation!.Id)
            { Feedback = "选择属于另一会话；请先明确清空选择，不能混合会话。"; return false; }
            if (!selected.ContainsKey(token))
            {
                long bytes = 2L * token.Length + 64;
                if (selected.Count >= AiBudgets.MaxSelectionTokens || selectionBytes + bytes > AiBudgets.MaxScopeTextBytes)
                { selectionInvalid = true; Feedback = "选择超过本机安全预算；必须整体清空重新选择。"; Flags(); return false; }
                selected.Add(token, DateTimeOffset.UtcNow); selectionBytes += bytes;
                selectionConversation = browser.Conversation!.Id;
            }
        }
        else if (selected.Remove(token)) selectionBytes -= 2L * token.Length + 64;
        if (selected.Count == 0) selectionConversation = null;
        RangeEdited(); Flags(); return true;
    }
    public void ClearSelection()
    {
        selected.Clear(); selectionBytes = 0; selectionConversation = null; selectionInvalid = false;
        RangeEdited(); Feedback = "已清空全部 AI 选择。"; Flags();
    }

    public async Task LoadSettingsAsync()
    {
        long revision = configRevision;
        try
        {
            var loaded = await settingsStore.LoadAsync();
            if (!disposed && revision == configRevision && !settingsDirty)
            {
                if (loaded != settings)
                {
                    ++configRevision;
                    Revoke("已加载新的模型配置；旧确认已撤销。", releaseScope: false);
                    resultNavigationValid = false; CitationButtons.Clear();
                }
                LoadEditors(loaded);
            }
        }
        catch (AiProviderException e) { Feedback = AiProviderErrors.Message(e.Code); }
        catch { Feedback = "无法读取 AI 设置，请重新配置。"; }
    }
    private void LoadEditors(AiSettingsSnapshot snapshot)
    {
        loadingSettings = true;
        try { settings = snapshot; OpenAi.Load(snapshot.OpenAiCompatible); Anthropic.Load(snapshot.Anthropic); ActiveProtocolIndex = snapshot.ActiveProtocol == AiProtocolKind.Anthropic ? 1 : 0; }
        finally { loadingSettings = false; }
        settingsDirty = false; Flags();
    }
    private void ConfigurationEdited()
    {
        if (loadingSettings) return;
        ++configRevision; settingsDirty = true;
        OpenAi.SetModelCatalogStatus("配置已更改；列表可能已过期，可重新主动获取。");
        Anthropic.SetModelCatalogStatus("配置已更改；列表可能已过期，可重新主动获取。");
        Revoke("模型配置已编辑，旧确认与任务已撤销；请保存后重新预览。", releaseScope: false);
        resultNavigationValid = false; CitationButtons.Clear(); Flags();
    }
    public async Task<bool> SaveSettingsAsync()
    {
        if (disposed) return false;
        ++configRevision;
        Revoke("模型设置保存会生成新版本；旧确认已撤销，请重新准备并确认。", releaseScope: false);
        resultNavigationValid = false; CitationButtons.Clear();
        settingsDirty = true; Flags();
        long revision = configRevision;
        try
        {
            if (ActiveProtocolIndex is not (0 or 1)) throw new AiProviderException(AiProviderErrorCode.InvalidConfiguration);
            var draft = new AiSettingsSnapshot(ActiveProtocolIndex == 1 ? AiProtocolKind.Anthropic : AiProtocolKind.OpenAiCompatible,
                OpenAi.Freeze(settings.OpenAiCompatible.Version), Anthropic.Freeze(settings.Anthropic.Version), settings.Version);
            var saved = await settingsStore.SaveAsync(draft);
            if (revision != configRevision || disposed) { Feedback = "保存期间设置再次编辑；请重新保存，旧确认仍无效。"; return false; }
            LoadEditors(saved); Feedback = "AI 设置已保存；未勾选保存的密钥仅在内存中。";
            return true;
        }
        catch (AiProviderException e) { Feedback = AiProviderErrors.Message(e.Code); return false; }
        catch { Feedback = "无法保存 AI 设置；请检查本机写入权限。"; return false; }
    }
    public string ConnectionTestSummary
    {
        get
        {
            try
            {
                var p = ActiveProtocolIndex == 1 ? Anthropic.Freeze(settings.Version) : OpenAi.Freeze(settings.Version);
                var uri = AiEndpointPolicy.Validate(p);
                return $"接收主机：{uri.Authority}\n协议：{SettingsProtocolLabel(p)}\n模型：{p.Model}\n自定义请求头：{(p.CustomHeaders.IsDefault ? 0 : p.CustomHeaders.Length)} 项（值不显示）\n仅发送固定合成文本：{AiConnectionTester.SyntheticUserPrompt}\n不发送任何聊天、范围或旧结果。测试可能产生服务费用。";
            }
            catch { return "配置无效；请先检查地址、协议、模型、密钥和预算。"; }
        }
    }
    public Task TestConnectionAsync(bool userConfirmed)
    {
        if (!userConfirmed || disposed || clearing || IsWorking) return Task.CompletedTask;
        activeTask = TestConnectionCoreAsync();
        return activeTask;
    }
    private async Task TestConnectionCoreAsync()
    {
        long revision = configRevision;
        using var cts = new CancellationTokenSource();
        var previous = operationCancellation; operationCancellation = cts;
        IsWorking = true;
        try
        {
            var profile = ActiveProtocolIndex == 1 ? Anthropic.Freeze(settings.Version) : OpenAi.Freeze(settings.Version);
            var terminal = await new AiConnectionTester(providers).TestAsync(profile, true, cts.Token);
            if (revision == configRevision && !disposed) Feedback = terminal.IsSuccess ? "合成连接测试已完整结束；没有发送聊天。" : terminal.SafeMessage;
        }
        catch (AiProviderException e) { if (revision == configRevision) Feedback = AiProviderErrors.Message(e.Code); }
        catch { if (revision == configRevision) Feedback = "合成连接测试未完成；未发送聊天。"; }
        finally { if (ReferenceEquals(operationCancellation, cts)) operationCancellation = previous; IsWorking = false; Flags(); }
    }

    /// <summary>The explicit button authorizes only a metadata GET with this draft profile, never a chat request.</summary>
    public Task FetchModelsAsync(AiProfileEditor profile, bool userInitiated)
    {
        if (!userInitiated || disposed || clearing || IsWorking || (profile != OpenAi && profile != Anthropic)) return Task.CompletedTask;
        activeTask = FetchModelsCoreAsync(profile);
        return activeTask;
    }
    private async Task FetchModelsCoreAsync(AiProfileEditor profile)
    {
        long revision = configRevision;
        using var cts = new CancellationTokenSource();
        var previous = operationCancellation; operationCancellation = cts;
        fetchingModels = true; IsWorking = true;
        profile.Models.Clear();
        profile.SetModelCatalogStatus("正在主动获取此服务的模型列表；不发送聊天或生成请求…");
        try
        {
            var frozen = profile.Freeze(settings.Version);
            var options = await modelCatalog.ListAsync(frozen, userInitiated: true, cts.Token);
            if (disposed || revision != configRevision || cts.IsCancellationRequested) return;
            foreach (var option in options) profile.Models.Add(option);
            profile.SetModelCatalogStatus(options.Length == 0 ? "此服务未返回模型；可手动填写模型 ID。" : $"已获取 {options.Length} 个模型；请选择或手动填写，不会自动切换。列表不保证模型支持当前 API。");
        }
        catch (AiProviderException e)
        {
            if (!disposed && revision == configRevision) profile.SetModelCatalogStatus("模型列表获取未完成：" + AiProviderErrors.Message(e.Code) + " 可继续手动填写模型 ID。");
        }
        catch
        {
            if (!disposed && revision == configRevision) profile.SetModelCatalogStatus("模型列表获取未完成；可继续手动填写模型 ID。");
        }
        finally
        {
            if (ReferenceEquals(operationCancellation, cts)) operationCancellation = previous;
            fetchingModels = false; IsWorking = false; Flags();
        }
    }
    public void CancelModelFetch() { if (fetchingModels) operationCancellation?.Cancel(); }
    private static string SettingsProtocolLabel(AiProviderSettings p) => p.Protocol == AiProtocolKind.Anthropic ? "Anthropic 原生 Messages" :
        p.OpenAiApi == AiOpenAiApiKind.Responses ? "OpenAI 兼容 Responses" : "OpenAI 兼容 Chat Completions";

    private void RangeEdited() => Revoke("范围条件已修改；请重新本地准备并确认。", releaseScope: false);
    public Task PrepareAsync(AiTaskKind task, bool replacementConfirmed = false)
    {
        if (disposed || clearing || (NeedsReplacement && !replacementConfirmed))
        { Feedback = "已有任务或结果；请先明确确认替换。"; return Task.CompletedTask; }
        activeTask = PrepareCoreAsync(task);
        return activeTask;
    }
    private async Task PrepareCoreAsync(AiTaskKind taskKind)
    {
        // Replacement waits for the previous local RPC to drain, never shortens its timeout.
        if (IsWorking) { Cancel(); await activeTask; }
        if (!CanPrepare) { Feedback = settingsDirty ? "请先保存 AI 设置。" : CapabilityNotice; return; }
        var identity = browser;
        var worker = CurrentWorker();
        if (worker is null) { Feedback = "本地工作进程不可用。"; return; }
        var task = new AiTaskRequest(taskKind, taskKind == AiTaskKind.Question ? Question : null);
        long currentGeneration = ++generation, revision = configRevision;
        workflow.Invalidate(); plan = null; result = null; markdown = ""; ResultText = ""; CitationButtons.Clear(); CoverageText = "";
        using var cts = new CancellationTokenSource(); operationCancellation = cts;
        IsWorking = true; stopping = false; State = AiRunState.Preparing; Status = "正在本机完整准备范围；尚未请求模型。"; Feedback = "";
        try
        {
            AiScopeRequest request;
            if (ScopeModeIndex == 1)
            {
                if (selectionInvalid || selected.Count == 0 || selectionConversation != identity.Conversation!.Id ||
                    selected.Values.Any(time => DateTimeOffset.UtcNow - time >= AiBudgets.ScopeLifetime))
                    throw new WorkerException(AiErrorCodes.SelectionExpired, "选择已失效。");
                request = AiScopeRequest.ForSelection(identity.Source, identity.SourceSessionId, identity.Conversation.Id, selected.Keys, IncludeTranscripts);
            }
            else
            {
                var range = DateRange.Create(StartDate, EndDate);
                request = AiScopeRequest.ForConversation(identity.Source, identity.SourceSessionId, identity.Conversation!.Id,
                    range.StartDate, range.EndDate, IncludeTranscripts);
            }
            if (scope is null || !ReferenceEquals(scopeWorker, worker) || !SameRequest(request, frozenRequest) || scope.Manifest.ExpiresAt <= DateTimeOffset.UtcNow)
            {
                await DropScopeAsync();
                cts.Token.ThrowIfCancellationRequested();
                var prepared = await scopes.PrepareScopeAsync(worker, request, cts.Token);
                if (!Current(currentGeneration, identity.SourceEpoch, revision, worker))
                { await ReleaseAsync(worker, prepared); return; }
                scope = prepared; scopeWorker = worker; frozenRequest = request;
            }
            cts.Token.ThrowIfCancellationRequested();
            if (!Current(currentGeneration, identity.SourceEpoch, revision, worker)) return;
            if (scope.Manifest.TotalMessages == 0)
            {
                State = AiRunState.Idle; Status = "所选范围为空；没有请求模型。"; await DropScopeAsync(); return;
            }
            plan = workflow.Plan(scope, task, settings.ActiveProfile);
            State = AiRunState.AwaitingConsent; Status = "本地完整性已核对。请检查全部预览和接收方后明确确认；尚未请求模型。";
        }
        catch (OperationCanceledException)
        { if (currentGeneration == generation) { State = AiRunState.Cancelled; Status = "本地准备已结束；没有请求模型。"; } }
        catch (Exception e)
        {
            if (Current(currentGeneration, identity.SourceEpoch, revision, worker))
            {
                if (e is WorkerException { Code: AiErrorCodes.SelectionExpired }) selectionInvalid = true;
                Fail(e);
            }
        }
        finally
        {
            if (SameOperation(currentGeneration, identity.SourceEpoch, revision) && !IsCurrentWorker(worker)) InvalidateSource();
            if (ReferenceEquals(operationCancellation, cts)) operationCancellation = null;
            IsWorking = false; stopping = false; Flags();
        }
    }

    public Task ConfirmAsync(bool userConfirmed)
    {
        if (!userConfirmed) { Revoke("已取消发送确认；没有请求模型。", releaseScope: false); return Task.CompletedTask; }
        if (plan is not null && scopeWorker is { } oldWorker && !IsCurrentWorker(oldWorker))
        { InvalidateSource(); return Task.CompletedTask; }
        if (!CanConfirm || plan is not { } ready || scopeWorker is null) return Task.CompletedTask;
        activeTask = ExecuteCoreAsync(ready, scopeWorker);
        return activeTask;
    }
    private async Task ExecuteCoreAsync(AiWorkflowPlan ready, IWorkerRequestClient worker)
    {
        long currentGeneration = generation, epoch = browser.SourceEpoch, revision = configRevision;
        AiWorkflowGuard ReadCurrent() => ReadGuard(worker);
        using var cts = new CancellationTokenSource(); operationCancellation = cts;
        AiWorkflowUpdate? latestUpdate = null;
        using var draft = new AiDraftTextBuffer(AiBudgets.MaxResultChars, enqueue, value => ResultText = value,
            () => Current(currentGeneration, epoch, revision, worker) && !stopping && !cts.IsCancellationRequested &&
                latestUpdate is { } update && workflow.CanApplyUpdate(update, ReadCurrent()));
        activeDraft = draft;
        IsWorking = true; stopping = false; State = AiRunState.Running; Status = "正在分析；当前显示的是未完成草稿。";
        try
        {
            var consent = workflow.Confirm(ready, true); plan = null; Flags();
            var progress = new InlineProgress<AiWorkflowUpdate>(update => enqueue(() =>
            {
                if (!Current(currentGeneration, epoch, revision, worker) || stopping || cts.IsCancellationRequested || !workflow.CanApplyUpdate(update, ReadCurrent())) return;
                State = update.Progress.State; Status = update.Progress.Message;
                if (!update.IsIntermediate && update.TextDelta.Length > 0)
                {
                    latestUpdate = update;
                    if (!draft.TryAppend(update.TextDelta)) { Cancel(); return; }
                }
                CoverageText = $"请求 {update.Progress.ProcessedRequests}/{update.Progress.PlannedRequests}；消息 {update.Progress.ProcessedMessages}/{update.Progress.TotalMessages}。临时草稿尚未验证；用量未知。";
            }));
            var outcome = await workflow.ExecuteAsync(ready, consent, ReadCurrent, worker, progress, cts.Token);
            if (SameOperation(currentGeneration, epoch, revision) && !IsCurrentWorker(worker))
            { InvalidateSource(); return; }
            if (!Current(currentGeneration, epoch, revision, worker) || !workflow.IsCurrent(outcome.RunId, ReadCurrent())) return;
            draft.Dispose(); // Invalidate timer callbacks before committing the verified final text.
            if (ReferenceEquals(activeDraft, draft)) activeDraft = null;
            result = outcome.Result; ResultText = outcome.Result.PlainText;
            var ledger = outcome.Coverage;
            bool complete = result.IsComplete && result.State == AiRunState.Completed && !result.OutputTruncated &&
                ready.Scope.Manifest.Coverage.Complete && result.Paragraphs.All(p => p.IsVerified) &&
                ledger.CompletedRequests == ledger.PlannedRequests && ledger.CompletedMessages == ledger.PlannedMessages &&
                ledger.CompletedFragments == ledger.PlannedFragments;
            State = complete ? AiRunState.Completed : result.State == AiRunState.Completed ? AiRunState.Failed : result.State;
            Status = State == AiRunState.Completed ? "完成：流程、覆盖与引用检查均通过；仍需自行核对模型结论。" : "未完成结果／草稿，不能视为全范围成功分析。";
            CoverageText = $"完成请求 {ledger.CompletedRequests}/{ledger.PlannedRequests} · 消息 {ledger.CompletedMessages}/{ledger.PlannedMessages} · 分片 {ledger.CompletedFragments}/{ledger.PlannedFragments}\n" +
                (ledger.UsageComplete ? $"报告用量：输入 {ledger.InputTokensReported:N0}、输出 {ledger.OutputTokensReported:N0} token（非费用）" : "用量未知或仅部分请求报告；不以 0 代替。") +
                "\n" + string.Join("\n", result.Warnings);
            resultNavigationValid = true; CitationButtons.Clear();
            foreach (var id in result.Paragraphs.Where(p => p.IsVerified).SelectMany(p => p.RefIds).Distinct(StringComparer.Ordinal))
                CitationButtons.Add(new(id, "核对来源 " + id));
            CacheMarkdown();
            if (ledger.EndReason is AiErrorCodes.ScopeStale or AiErrorCodes.ScopeExpired)
                InvalidateScope(ready.Scope, worker, "AI 范围已失效或过期；已撤销本地缓存，请重新准备并确认。已有文字仅为未完成草稿。");
        }
        catch (OperationCanceledException) { if (currentGeneration == generation) { State = AiRunState.Cancelled; Status = "已取消；已有文字仅为未完成草稿。"; } }
        catch (Exception e)
        {
            if (SameOperation(currentGeneration, epoch, revision) && !IsCurrentWorker(worker)) InvalidateSource();
            else if (Current(currentGeneration, epoch, revision, worker)) Fail(e);
        }
        finally
        {
            if (ReferenceEquals(activeDraft, draft))
            {
                activeDraft = null;
                draft.FlushAccepted();
            }
            if (ReferenceEquals(operationCancellation, cts)) operationCancellation = null;
            IsWorking = false; stopping = false; Flags();
        }
    }

    // The worker's terminal state is synchronized by WorkerClient, not by Dispatcher delivery.
    // Bind each run to its captured instance as well as the source/session/profile wire identity.
    private IWorkerRequestClient? CurrentWorker()
    {
        try { return readWorker(); }
        catch { return null; } // Availability failures revoke authorization, never authorize cached data.
    }
    private bool IsCurrentWorker(IWorkerRequestClient worker) => ReferenceEquals(CurrentWorker(), worker);
    private AiWorkflowGuard ReadGuard(IWorkerRequestClient worker)
    {
        var current = browser;
        return new(current.Source, current.SourceSessionId, settings.ActiveProfile,
            !disposed && current.Available && IsCurrentWorker(worker));
    }
    private bool SameOperation(long run, long epoch, long revision) => !disposed && run == generation &&
        epoch == browser.SourceEpoch && revision == configRevision;
    private bool Current(long run, long epoch, long revision, IWorkerRequestClient worker) =>
        SameOperation(run, epoch, revision) && browser.Available && IsCurrentWorker(worker);
    private void StopDraft()
    {
        var previous = activeDraft; activeDraft = null;
        previous?.FlushAccepted(); previous?.Dispose();
    }
    public void Cancel()
    {
        StopDraft();
        ++generation; plan = null; workflow.Cancel(); operationCancellation?.Cancel();
        stopping = IsWorking; State = AiRunState.Cancelled;
        Status = IsWorking ? "正在结束当前本地读取／停止接收；已有文字仅为草稿。已发送的数据无法撤回。" : "已取消；已有文字仅为未完成草稿。";
        CacheMarkdown(); Flags();
    }
    private void Revoke(string reason, bool releaseScope)
    {
        StopDraft();
        ++generation; plan = null; workflow.Invalidate(); operationCancellation?.Cancel(); stopping = IsWorking;
        if (State != AiRunState.Idle || IsWorking || HasResult) { State = AiRunState.Stale; Status = reason; }
        if (releaseScope) QueueDropScope();
        Flags();
    }
    public void InvalidateSource()
    {
        CacheMarkdown();
        Revoke("来源已失效：已取消任务并禁用引用；保留的文字仅供复制，不能继续分析旧来源。", releaseScope: true);
        resultNavigationValid = false; CitationButtons.Clear();
        selected.Clear(); selectionBytes = 0; selectionConversation = null; selectionInvalid = false; dateEdited = false;
        Flags();
    }
    private void QueueDropScope()
    {
        var oldScope = scope; var oldWorker = scopeWorker;
        scope = null; scopeWorker = null; frozenRequest = null;
        if (oldScope is not null && oldWorker is not null)
            cleanupTask = Task.WhenAll(cleanupTask, ReleaseAsync(oldWorker, oldScope));
    }
    private async Task DropScopeAsync()
    {
        var oldScope = scope; var oldWorker = scopeWorker;
        scope = null; scopeWorker = null; frozenRequest = null;
        if (oldScope is not null && oldWorker is not null) await ReleaseAsync(oldWorker, oldScope);
    }
    private async Task ReleaseAsync(IWorkerRequestClient worker, AiScopeSnapshot old)
    {
        try { await scopes.ReleaseScopeAsync(worker, old.Manifest.Source, old.Manifest.SourceSessionId, old.Manifest.ScopeId); }
        catch { /* Fixed UI state only; a replaced/exited worker may have already released it. */ }
    }
    private void InvalidateScope(AiScopeSnapshot invalid, IWorkerRequestClient worker, string reason)
    {
        // A delayed failure from an earlier scope must not release or overwrite its replacement.
        if (!ReferenceEquals(scope, invalid) || !ReferenceEquals(scopeWorker, worker)) return;
        State = AiRunState.Stale;
        CacheMarkdown(); // Retain safe text/source/excerpts before dropping the sensitive scope cache.
        Revoke(reason, releaseScope: true);
        Feedback = reason; resultNavigationValid = false; CitationButtons.Clear(); Flags();
    }
    public async Task<AiCitationContext?> ResolveCitationAsync(string refId)
    {
        if (scope is { } expired && expired.Manifest.ExpiresAt <= DateTimeOffset.UtcNow && scopeWorker is { } expiredWorker)
        {
            InvalidateScope(expired, expiredWorker, "AI 引用所属范围已过期；保留文字但不能跳转，请重新准备。");
            return null;
        }
        if (!CanNavigateCitations || scope is not { } snapshot || scopeWorker is not { } worker || !CitationButtons.Any(item => item.RefId == refId)) return null;
        long run = generation, epoch = browser.SourceEpoch, revision = configRevision;
        try
        {
            var context = await citations.ResolveContextAsync(worker, snapshot, refId);
            return Current(run, epoch, revision, worker) && CanNavigateCitations ? context : null;
        }
        catch (Exception e)
        {
            if (e is WorkerException { Code: AiErrorCodes.ScopeStale or AiErrorCodes.ScopeExpired })
                InvalidateScope(snapshot, worker, SafeFailure(e) + " 请重新本地准备；保留文字仅为失效草稿。");
            else if (Current(run, epoch, revision, worker) && ReferenceEquals(scope, snapshot))
            { Feedback = SafeFailure(e); resultNavigationValid = false; CitationButtons.Clear(); Flags(); }
            return null;
        }
    }
    public async Task<bool> ClearResultAsync(bool replacementConfirmed)
    {
        if (disposed || clearing) return false;
        if (NeedsReplacement && !replacementConfirmed) { Feedback = "清空将取消当前任务并丢弃结果，请先确认。"; return false; }
        clearing = true;
        try
        {
            Cancel();
            var previous = activeTask;
            await previous;
            await DropScopeAsync();
            result = null; markdown = ""; ResultText = ""; CoverageText = ""; CitationButtons.Clear(); resultNavigationValid = false;
            State = AiRunState.Idle; Status = "结果与本地冻结范围已清空。"; Feedback = "已清空 AI 结果。"; return true;
        }
        finally { clearing = false; Flags(); }
    }
    public string CopyText()
    {
        activeDraft?.FlushAccepted();
        return HasResult ? (State == AiRunState.Completed ? "" : "【未完成／失效草稿】\n") + ResultText : "";
    }
    public void ReportCopy(bool success) => Feedback = success ? "已复制 AI 结果。" : "复制未完成，请重试。";
    public void ReportSaveCancelled() => Feedback = "已取消保存；没有写入文件。";
    public void ReportSaveFailure() => Feedback = "无法安全保存 Markdown，请检查目标位置与写入权限。";
    public async Task<bool> SaveResultAsync(string path, bool overwriteConfirmed)
    {
        activeDraft?.FlushAccepted();
        if (!HasResult) { Feedback = "没有可保存的结果。"; return false; }
        CacheMarkdown();
        if (markdown.Length == 0) { Feedback = "没有可安全导出的结果。"; return false; }
        string savedText = State == AiRunState.Completed ? markdown : "> 来源或任务未完成／已失效；引文为冻结摘录，不保证仍可本机定位。\n\n" + markdown;
        try { long bytes = await exporter.SaveAtomicallyAsync(path, savedText, overwriteConfirmed); Feedback = $"Markdown 已安全保存：{bytes:N0} 字节。"; return true; }
        catch { ReportSaveFailure(); return false; }
    }
    private void CacheMarkdown()
    {
        activeDraft?.FlushAccepted();
        if (!HasResult || scope is null) return;
        try
        {
            var currentResult = result ?? new AiTaskResult(AiRunState.Cancelled, AiTaskKind.Question,
                [new AiValidatedParagraph(ResultText, [], false, "生成尚未完成／未核实。")], false, false, [], DateTimeOffset.UtcNow);
            markdown = exporter.BuildMarkdown(scope, State == AiRunState.Completed ? currentResult : currentResult with { State = State, IsComplete = false });
        }
        catch { markdown = ""; }
    }
    public async Task ShutdownAsync(TimeSpan? timeout = null)
    {
        if (disposed) return;
        CacheMarkdown(); Cancel(); disposed = true; workflow.Invalidate();
        QueueDropScope();
        selected.Clear(); selectionBytes = 0; CitationButtons.Clear(); resultNavigationValid = false;
        try { await Task.WhenAll(activeTask, cleanupTask).WaitAsync(timeout ?? TimeSpan.FromSeconds(3)); }
        catch { /* MainViewModel still executes the existing owned-worker shutdown fallback. */ }
        Flags();
    }
    private void Fail(Exception e) { State = AiRunState.Failed; Status = SafeFailure(e); Feedback = Status; CacheMarkdown(); }
    private static string SafeFailure(Exception e) => e switch
    {
        AiProviderException safe => AiProviderErrors.Message(safe.Code),
        WorkerException { Code: "AI_SCOPE_READ_FAILED" } => "本地 AI 范围读取失败；没有将部分范围当成完整结果。请重新准备。",
        WorkerException { Code: AiErrorCodes.SelectionExpired } => "选中消息已过期或被淘汰；请整体清空并重新选择。",
        WorkerException { Code: AiErrorCodes.ScopeExpired } => "AI 范围已过期，请重新准备。",
        WorkerException { Code: AiErrorCodes.ScopeStale } => "来源已变化，AI 范围已失效。",
        WorkerException { Code: AiErrorCodes.BudgetExceeded } => "AI 范围超过安全预算，未发送部分范围。",
        WorkerException { Code: AiErrorCodes.InvalidReference } => "AI 原文引用已失效，不能跳到近似记录。",
        WorkerException { Code: "INVALID_ARGUMENT" } => "AI 日期或选择条件无效，请检查开始和结束日期。",
        AiWorkflowException => "AI 工作流未完成；请检查范围、配置、预算及确认有效期。没有自动重试或换服务。",
        _ => "AI 操作未完成；请重新准备范围或检查配置。",
    };
    private void Flags()
    {
        foreach (string name in new[] { nameof(CanPrepare), nameof(CanConfirm), nameof(CanNavigateCitations), nameof(CapabilityNotice),
            nameof(ConfigurationSummary), nameof(SettingsDirty), nameof(SelectionSummary), nameof(SelectedCount), nameof(ScopeSummary),
            nameof(ScopeNotice), nameof(ConsentSummary), nameof(PreviewFragments), nameof(NeedsReplacement), nameof(IsStopping), nameof(PendingPlan) }) OnPropertyChanged(name);
    }
    private static bool SameRequest(AiScopeRequest a, AiScopeRequest? b) => b is not null &&
        a.Source == b.Source && a.SourceSessionId == b.SourceSessionId && a.ConversationId == b.ConversationId && a.Mode == b.Mode &&
        a.StartDate == b.StartDate && a.EndDate == b.EndDate && a.IncludeTranscripts == b.IncludeTranscripts && a.RowTokens.SequenceEqual(b.RowTokens);
    public static string ProtocolLabel(AiProtocolKind p) => p == AiProtocolKind.Anthropic ? "Anthropic 原生 Messages" : "OpenAI 兼容 Chat Completions";
    private static string SourceLabel(string source) => source switch { "offline" => "离线 JSON", "demo" => "合成演示数据", _ => "当前微信只读来源" };
    private static string DescribeScope(AiScopeManifest m) => $"来源：{SourceLabel(m.Source)}\n会话：{m.Conversation.Title}\n范围：{(m.Mode == AiScopeMode.Selection ? "明确选中消息（不混入日期）" : $"{m.StartDate ?? "不限"} 至 {m.EndDate ?? "不限"}，含首尾、UTC+08:00，不限搜索命中")}\n共 {m.TotalMessages:N0} 条消息、{m.TotalFragments:N0} 个分片、{m.TextBytes:N0} UTF-8 正文字节；完整读取已核对。";
    private sealed class InlineProgress<T>(Action<T> report) : IProgress<T> { public void Report(T value) => report(value); }
}
