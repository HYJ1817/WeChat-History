using System.Text.Json;
using CommunityToolkit.Mvvm.ComponentModel;
using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services;

namespace WechatMemory.NativeApp.ViewModels;

public partial class MainViewModel
{
    private long _voiceStatusRevision;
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

    private Task TranscribeAsync() => RunAsync(async () =>
    {
        if (IsGlobalSearchMode || IsContextMode)
            throw new WorkerException("INVALID_ARGUMENT", "全局搜索和上下文模式不能执行单会话语音转写。");
        if (SelectedConversation is null) throw new WorkerException("INVALID_ARGUMENT", "请先选择会话。");
        var selected = VoiceModel;
        RequireVoiceModelSupport(selected);
        var query = string.IsNullOrWhiteSpace(SearchQuery) ? null : SearchQuery.Trim();
        var result = (await _worker!.RequestAsync("transcribe_messages", new
        {
            source = CurrentSource, conversationId = SelectedConversation.Id,
            startDate = _applied.StartDate, endDate = _applied.EndDate, query, model = selected.Id,
        }, TimeSpan.FromMinutes(30))).Deserialize<TranscribeResult>(Protocol.Json);
        await FetchAsync(false);
        Status = result is null ? "语音转写完成。" : $"{selected.Name} 转写完成：{result.Transcribed} / {result.Total} 条消息有转写。";
        Log("voice_transcribed");
    }, "正在本地转写语音…");
}
