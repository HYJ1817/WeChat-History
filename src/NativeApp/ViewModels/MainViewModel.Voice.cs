using System.Text.Json;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services;

namespace WechatMemory.NativeApp.ViewModels;

public partial class MainViewModel
{
    private long _voiceStatusRevision;
    private string? _voiceRetryToken;
    private string? _voiceRetrySession;
    private WorkerClient? _voiceRetryWorker;
    [ObservableProperty] public partial string VoiceBatchSummary { get; set; } = "";
    [ObservableProperty] public partial string VoiceFailureDetails { get; set; } = "";
    [ObservableProperty] public partial bool IsVoiceTranscribing { get; set; }
    [ObservableProperty] public partial bool IsVoiceStopping { get; set; }
    public bool CanRetryVoice => CanWork && _voiceRetryToken is not null && ReferenceEquals(_voiceRetryWorker, _worker)
        && _voiceRetrySession == SourceSessionId && IsWechatMode && !IsContextMode && !IsGlobalSearchMode;
    public bool CanCancelVoice => IsVoiceTranscribing && !IsVoiceStopping && _worker?.IsAvailable == true && _worker.IsTranscribing
        && _workerCapabilities.Contains("voice_cancel_v1");
    public IAsyncRelayCommand RetryVoiceCommand { get; }
    public IRelayCommand CancelVoiceCommand { get; }
    public IReadOnlyList<VoiceModelOption> VoiceModels => VoiceModelOption.All;

    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(VoiceModelDescription))]
    [NotifyPropertyChangedFor(nameof(VoiceDownloadConsentText))]
    public partial VoiceModelOption? SelectedVoiceModel { get; set; } = VoiceModelOption.All[0];

    private VoiceModelOption VoiceModel => SelectedVoiceModel ?? VoiceModelOption.All[0];
    public string VoiceModelDescription => VoiceModel.Description;
    public string VoiceDownloadConsentText => VoiceModel.DownloadConsent;

    private void RequireVoiceModelSupport(VoiceModelOption model)
    {
        if (model.Id != "whisper-small" && !_workerCapabilities.Contains("voice_model_selection"))
            throw new WorkerException("CAPABILITY_UNAVAILABLE", "工作进程不支持选择语音模型，请更新完整应用后重试。");
    }

    partial void OnSelectedVoiceModelChanged(VoiceModelOption? value)
    {
        ResetVoiceBatch();
        VoiceStatusText = "正在检查所选语音模型…";
        _ = RefreshVoiceStatusCoreAsync(_worker);
    }

    private Task RefreshVoiceStatusAsync() => RunAsync(async () =>
    {
        await RefreshVoiceStatusCoreAsync(_worker);
        Status = "已刷新语音状态。";
    }, "正在检查语音组件…");

    private async Task RefreshVoiceStatusCoreAsync(WorkerClient? worker)
    {
        long revision = Interlocked.Increment(ref _voiceStatusRevision);
        if (worker?.IsAvailable != true) return;
        var selected = VoiceModel;
        try
        {
            RequireVoiceModelSupport(selected);
            var status = (await worker.RequestAsync("voice_status", new { model = selected.Id }, TimeSpan.FromSeconds(60)))
                .Deserialize<VoiceStatus>(Protocol.Json);
            if (revision != _voiceStatusRevision || worker != _worker || selected.Id != VoiceModel.Id) return;
            if (status is not null)
                VoiceStatusText = selected.Name + " · " + (status.ComponentAvailable ? status.Summary :
                    selected.Id.StartsWith("tinyasr-", StringComparison.Ordinal) ? "当前构建缺少 TinyASR 组件" : "缺少语音组件");
        }
        catch (WorkerException error)
        {
            if (revision == _voiceStatusRevision && worker == _worker && selected.Id == VoiceModel.Id)
                VoiceStatusText = selected.Name + " · " + (error.Code == "CAPABILITY_UNAVAILABLE" ? error.Message : "语音状态不可用");
        }
    }

    public async Task PrepareVoiceModelAsync()
    {
        if (_worker?.IsAvailable != true) { Error = "工作进程未连接。"; return; }
        var selected = VoiceModel;
        await RunAsync(async () =>
        {
            RequireVoiceModelSupport(selected);
            await _worker.RequestAsync("prepare_voice_model", new { consent = true, model = selected.Id }, TimeSpan.FromMinutes(30));
            await RefreshVoiceStatusCoreAsync(_worker);
            Status = selected.Name + "已准备好，可以转写当前会话的语音。";
            Log("voice_model_ready");
        }, "正在下载或加载语音模型（首次可能需要较长时间）…");
    }

    private void ResetVoiceBatch()
    {
        _voiceRetryToken = null; _voiceRetrySession = null; _voiceRetryWorker = null;
        VoiceBatchSummary = ""; VoiceFailureDetails = "";
        UpdateFlags();
    }

    private void CancelVoice()
    {
        if (!CanCancelVoice) return;
        if (_worker!.TryCancelTranscription())
        {
            IsVoiceStopping = true;
            VoiceBatchSummary = "已请求停止，当前一条语音处理完成后停止；已保存的转写会保留。";
        }
        else Error = "未能发出停止请求，当前转写仍可能继续。";
        UpdateFlags();
    }

    private Task TranscribeAsync() => RunVoiceBatchAsync(false);

    private Task RunVoiceBatchAsync(bool retry) => RunAsync(async () =>
    {
        if (IsGlobalSearchMode || IsContextMode)
            throw new WorkerException("INVALID_ARGUMENT", "全局搜索和上下文模式不能执行单会话语音转写。");
        if (SelectedConversation is null) throw new WorkerException("INVALID_ARGUMENT", "请先选择会话。");
        var selected = VoiceModel;
        RequireVoiceModelSupport(selected);
        var query = string.IsNullOrWhiteSpace(SearchQuery) ? null : SearchQuery.Trim();
        string? token = null;
        // RunAsync has occupied the operation gate; CanWork is now false. Bind
        // retry to its original worker/session directly instead of that UI flag.
        if (retry)
        {
            if (_voiceRetryToken is null || !ReferenceEquals(_voiceRetryWorker, _worker) || _voiceRetrySession != SourceSessionId)
                throw new WorkerException("VOICE_RETRY_EXPIRED", "语音重试范围已失效，请重新转写。");
            token = _voiceRetryToken;
        }
        ResetVoiceBatch();
        BeginAiSourceChange();
        ClearGlobalResults();
        IsVoiceStopping = false;
        var worker = _worker!;
        try
        {
            Task<JsonElement> pending = retry
                ? worker.RequestAsync("retry_voice_transcription", new { retryToken = token }, TimeSpan.FromMinutes(30))
                : worker.RequestAsync("transcribe_messages", new
                {
                    source = CurrentSource, conversationId = SelectedConversation.Id,
                    startDate = _applied.StartDate, endDate = _applied.EndDate, query, model = selected.Id,
                }, TimeSpan.FromMinutes(30));
            IsVoiceTranscribing = true;
            UpdateFlags();
            var result = TranscribeResult.Parse(await pending, _workerCapabilities.Contains("voice_batch_v2"), selected.Id);
            if (worker != _worker) return;
            _voiceRetryToken = result.RetryToken; _voiceRetryWorker = worker; _voiceRetrySession = SourceSessionId;
            VoiceBatchSummary = result.VoiceTotal is int total
                ? $"{selected.Name} · {(result.Cancelled ? "已停止" : "处理完成")}：语音 {total} 条，缓存 {result.Cached}，新成功 {result.Succeeded}，失败 {result.Failed}，未识别 {result.Empty}，不可读 {result.Unavailable}，未处理 {result.Unprocessed}。"
                : $"{selected.Name} 转写完成：{result.Transcribed} / {result.Total} 条消息有转写。";
            VoiceFailureDetails = string.Join(Environment.NewLine, (result.Failures ?? []).Select(item => item.Summary))
                + (result.FailureDetailsTruncated ? Environment.NewLine + "仅显示前 50 条失败；重试会包含全部失败项。" : "");
            await FetchAsync(false);
            Status = VoiceBatchSummary;
            Log("voice_transcribed");
        }
        finally { IsVoiceTranscribing = false; IsVoiceStopping = false; UpdateFlags(); }
    }, "正在本地转写语音…");
}
