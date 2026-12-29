using System.Collections.ObjectModel;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services;

namespace WechatMemory.NativeApp.ViewModels;

public partial class MainViewModel
{
    public ObservableCollection<MessageAnnotation> SavedMessages { get; } = [];
    [ObservableProperty] public partial string LibraryQuery { get; set; } = "";
    [ObservableProperty] public partial bool LibraryFavoritesOnly { get; set; }
    [ObservableProperty] public partial bool ArchiveIncludeTranscripts { get; set; }
    [ObservableProperty] public partial string LibrarySummary { get; private set; } = "收藏、标签和备注保存在本机，按来源与账号隔离。";
    [ObservableProperty] public partial bool IsSavedMessageContext { get; private set; }
    private int? _libraryNextOffset;
    private string _libraryAppliedQuery = "";
    private bool _libraryAppliedFavorites;
    public bool CanUseWorkspace => CanWork && _workerCapabilities.Contains("message_workspace_v1") && SourceSessionId is not null;
    public bool CanLoadMoreSaved => CanUseWorkspace && _libraryNextOffset is not null &&
        LibraryQuery == _libraryAppliedQuery && LibraryFavoritesOnly == _libraryAppliedFavorites;
    public bool CanArchive => CanExport && _workerCapabilities.Contains("incremental_archive_v1");
    public IAsyncRelayCommand RefreshSavedMessagesCommand { get; }
    public IAsyncRelayCommand LoadMoreSavedMessagesCommand { get; }

    partial void OnLibraryQueryChanged(string value) => UpdateFlags();
    partial void OnLibraryFavoritesOnlyChanged(bool value) => UpdateFlags();

    private void ResetWorkspace()
    {
        SavedMessages.Clear(); _libraryNextOffset = null;
        LibrarySummary = "收藏、标签和备注保存在本机，按来源与账号隔离。";
        IsSavedMessageContext = false;
    }
    private bool IsVisibleMessage(ChatMessage message) =>
        Messages.Any(item => ReferenceEquals(item, message)) || ContextMessages.Any(item => ReferenceEquals(item, message));

    private void EnsureWorkspaceRequest(WorkerClient worker, string session, long epoch, ChatMessage? message = null)
    {
        if (_closing || !ReferenceEquals(worker, _worker) || session != SourceSessionId || epoch != _sourceEpoch ||
            message is not null && !IsVisibleMessage(message))
            throw new WorkerException("SOURCE_CHANGED", "来源或消息列表已变化，请重新打开消息操作。");
    }
    public async Task<MessageDetails?> GetMessageDetailsAsync(ChatMessage message)
    {
        if (!CanUseWorkspace || !IsVisibleMessage(message) || string.IsNullOrWhiteSpace(message.RowToken)) return null;
        MessageDetails? result = null;
        await RunAsync(async () =>
        {
            var worker = _worker!; string session = SourceSessionId!; long epoch = _sourceEpoch;
            var raw = await worker.RequestAsync("get_message_details", new
                { source = CurrentSource, sourceSessionId = session, rowToken = message.RowToken }, TimeSpan.FromSeconds(60));
            EnsureWorkspaceRequest(worker, session, epoch, message);
            result = WorkspaceWorkflow.Details(raw, session, message.RowToken!);
        }, "正在读取本机收藏和语音资料…");
        return result;
    }
    public async Task<bool> SaveMessageAnnotationAsync(ChatMessage message, MessageDetails details,
        bool favorite, IEnumerable<string> tags, string note)
    {
        if (!CanUseWorkspace || !IsVisibleMessage(message) || message.RowToken is null) return false;
        bool saved = false;
        await RunAsync(async () =>
        {
            var worker = _worker!; string session = SourceSessionId!; long epoch = _sourceEpoch;
            var raw = await worker.RequestAsync("save_message_annotation", new
            {
                source = CurrentSource, sourceSessionId = session, rowToken = message.RowToken,
                favorite, tags = tags.ToArray(), note, expectedRevision = details.Annotation.Revision,
            }, TimeSpan.FromSeconds(60));
            EnsureWorkspaceRequest(worker, session, epoch, message);
            var annotation = WorkspaceWorkflow.Saved(raw, session, message.RowToken);
            if (annotation.EntryId != details.Annotation.EntryId) throw new WorkerException("PROTOCOL_ERROR", "收藏的消息身份不一致。");
            await ReadSavedMessagesAsync(false);
            Status = "收藏、标签和备注已保存到本机。"; saved = true;
        }, "正在保存消息资料…");
        return saved;
    }
    public async Task<bool> UpdateSavedAnnotationAsync(MessageAnnotation entry, bool favorite, string[] tags, string note)
    {
        if (!CanUseWorkspace || !SavedMessages.Any(item => ReferenceEquals(item, entry))) return false;
        bool saved = false;
        await RunAsync(async () =>
        {
            var worker = _worker!; string session = SourceSessionId!; long epoch = _sourceEpoch;
            var raw = await worker.RequestAsync("update_message_annotation", new
            {
                source = CurrentSource, sourceSessionId = session, entryId = entry.EntryId,
                favorite, tags, note, expectedRevision = entry.Revision,
            }, TimeSpan.FromSeconds(60));
            EnsureWorkspaceRequest(worker, session, epoch);
            var result = WorkspaceWorkflow.Saved(raw, session, null);
            if (result.EntryId != entry.EntryId) throw new WorkerException("PROTOCOL_ERROR", "资料身份不一致。");
            await ReadSavedMessagesAsync(false);
            Status = "本机资料已更新。"; saved = true;
        }, "正在更新本机资料…");
        return saved;
    }
    private Task RefreshSavedMessagesAsync(bool append) => !CanUseWorkspace ? Task.CompletedTask : RunAsync(
        () => ReadSavedMessagesAsync(append), "正在读取收藏、标签和备注…");

    private async Task ReadSavedMessagesAsync(bool append)
    {
        var worker = _worker!; string session = SourceSessionId!; long epoch = _sourceEpoch;
        int offset = append ? _libraryNextOffset ?? 0 : 0;
        string query = append ? _libraryAppliedQuery : LibraryQuery;
        bool favorites = append ? _libraryAppliedFavorites : LibraryFavoritesOnly;
        var raw = await worker.RequestAsync("list_message_annotations", new
            { source = CurrentSource, sourceSessionId = session, query, favoritesOnly = favorites, offset, limit = 50 }, TimeSpan.FromSeconds(60));
        EnsureWorkspaceRequest(worker, session, epoch);
        var page = WorkspaceWorkflow.Page(raw, session, offset);
        if (!append) SavedMessages.Clear();
        if (append && page.Items.Any(item => SavedMessages.Any(old => old.EntryId == item.EntryId)))
            throw new WorkerException("LIBRARY_CHANGED", "收藏顺序已变化，请刷新首屏。此前条目仍保留。");
        foreach (var item in page.Items)
        {
            SavedMessages.Add(item);
        }
        _libraryAppliedQuery = query; _libraryAppliedFavorites = favorites; _libraryNextOffset = page.NextOffset;
        LibrarySummary = $"共 {page.Total:N0} 条收藏或备注，已显示 {SavedMessages.Count:N0} 条。";
        UpdateFlags();
    }
    public Task OpenSavedMessageAsync(MessageAnnotation entry) => !CanUseWorkspace ? Task.CompletedTask : RunAsync(async () =>
    {
        var worker = _worker!; string session = SourceSessionId!; long epoch = _sourceEpoch;
        var raw = await worker.RequestAsync("open_message_annotation", new
            { source = CurrentSource, sourceSessionId = session, entryId = entry.EntryId }, TimeSpan.FromSeconds(60));
        EnsureWorkspaceRequest(worker, session, epoch);
        var location = WorkspaceWorkflow.Opened(raw, session, entry);
        ClearGlobalResults();
        ContextMessages.Add(location.Message with { IsContextFocus = true, ContextFocusName = "收藏原消息", RowToken = location.Message.RowToken });
        ContextConversation = location.Conversation;
        ContextSummary = "已核对的收藏原消息";
        ContextCoverageNotice = "仅显示这条已验证的原消息；可在此会话中继续浏览。";
        IsSavedMessageContext = true; IsContextMode = true;
        OnPropertyChanged(nameof(ContextConversation));
        Status = "原消息已验证，收藏和备注仍保存在本机。";
        UpdateFlags();
    }, "正在验证收藏的原消息…");

    public async Task<bool> CorrectVoiceTranscriptAsync(ChatMessage message, MessageDetails details, string? text)
    {
        if (!CanUseWorkspace || !IsVisibleMessage(message) || !details.CanCorrect || message.RowToken is null) return false;
        bool saved = false;
        await RunAsync(async () =>
        {
            var worker = _worker!; string session = SourceSessionId!; long epoch = _sourceEpoch;
            // Revoke any previously confirmed outbound AI scope before the edit.
            Ai.InvalidateSource(); ++_aiSourceEpoch;
            var raw = await worker.RequestAsync("correct_voice_transcript", new
            {
                source = CurrentSource, sourceSessionId = session, rowToken = message.RowToken,
                text, expectedRevision = details.TranscriptRevision,
            }, TimeSpan.FromSeconds(60));
            EnsureWorkspaceRequest(worker, session, epoch, message);
            WorkspaceWorkflow.ValidateEnvelope(raw, session, message.RowToken);
            if (!raw.GetProperty("saved").GetBoolean() || raw.GetProperty("restored").GetBoolean() != (text is null))
                throw new WorkerException("PROTOCOL_ERROR", "校正保存状态不一致。");
            ClearGlobalResults(); IsGlobalSearchMode = false; ResetVoiceBatch();
            var target = Conversations.FirstOrDefault(item => item.Id == details.Conversation.Id) ?? details.Conversation;
            await FetchAsync(false, target);
            Status = text is null ? "已恢复模型原始转写。" : "转写已校正，搜索和 AI 范围需重新准备。";
            saved = true;
        }, "正在保存语音校正…");
        return saved;
    }
    public async Task<VoicePlayback?> PrepareVoicePlaybackAsync(ChatMessage message)
    {
        if (!CanUseWorkspace || !IsVisibleMessage(message) || message.RowToken is null) return null;
        VoicePlayback? result = null;
        await RunAsync(async () =>
        {
            var worker = _worker!; string session = SourceSessionId!; long epoch = _sourceEpoch;
            var raw = await worker.RequestAsync("prepare_voice_playback", new
                { source = CurrentSource, sourceSessionId = session, rowToken = message.RowToken }, TimeSpan.FromSeconds(60));
            EnsureWorkspaceRequest(worker, session, epoch, message);
            result = WorkspaceWorkflow.Playback(raw, session, message.RowToken, worker.TempRootPath);
            Status = "原音已就绪，可在应用内播放。";
        }, "正在准备原始语音播放…");
        return result;
    }
    public async Task ReleaseVoicePlaybackAsync(VoicePlayback playback)
    {
        if (_worker is not { IsAvailable: true } worker || SourceSessionId != playback.SourceSessionId) return;
        try
        {
            await worker.RequestAsync("release_voice_playback", new
                { source = CurrentSource, sourceSessionId = playback.SourceSessionId, playbackId = playback.PlaybackId }, TimeSpan.FromSeconds(10));
        }
        catch (WorkerException e) { ShowError("播放已停止，临时音频将在工作进程退出时清理。", e.Code); }
    }
    public Task ArchiveConversationAsync(string path, bool includeTranscripts) => !CanArchive ? Task.CompletedTask : RunAsync(async () =>
    {
        var worker = _worker!; string session = SourceSessionId!; long epoch = _sourceEpoch;
        var raw = await worker.RequestAsync("archive_conversation", new
        {
            source = CurrentSource, sourceSessionId = session, conversationId = SelectedConversation!.Id,
            startDate = _applied.StartDate, endDate = _applied.EndDate,
            query = string.IsNullOrWhiteSpace(SearchQuery) ? null : SearchQuery.Trim(), includeTranscripts, outputPath = path,
        }, TimeSpan.FromMinutes(3));
        EnsureWorkspaceRequest(worker, session, epoch);
        var result = WorkspaceWorkflow.Archive(raw, session, path);
        ResultPath = result.Path;
        ResultSummary = $"增量归档：新增 {result.Added:N0}，更新 {result.Updated:N0}，未变 {result.Unchanged:N0}，累计 {result.Total:N0} 条。";
        Status = ResultSummary;
    }, "正在核对完整范围并更新增量归档…");
}
