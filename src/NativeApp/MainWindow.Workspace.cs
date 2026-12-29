using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;
using Microsoft.Windows.Storage.Pickers;
using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services;
using Windows.Media.Core;
using Windows.Media.Playback;
using Windows.Storage;

namespace WechatMemory.NativeApp;

public sealed partial class MainWindow
{
    private static void WorkspaceId(DependencyObject control, string id) => AutomationProperties.SetAutomationId(control, id);
    private async void VoiceActions_Click(object sender, RoutedEventArgs e)
    {
        if (!Vm.CanUseWorkspace || sender is not FrameworkElement { DataContext: ChatMessage message }) return;
        var details = await Vm.GetMessageDetailsAsync(message);
        if (details is not null) await ShowVoiceEditorAsync(message, details);
    }
    private async void MessageActions_Click(object sender, RoutedEventArgs e)
    {
        if (sender is not FrameworkElement { DataContext: ChatMessage message }) return;
        if (!Vm.CanUseWorkspace) { Vm.ShowError("当前来源或工作进程不支持消息资料，请更新完整应用后重试。", "CAPABILITY_UNAVAILABLE"); return; }
        var details = await Vm.GetMessageDetailsAsync(message);
        if (details is null) return;
        var favorite = new CheckBox { Content = "收藏这条消息", IsChecked = details.Annotation.Favorite };
        var tags = new TextBox { Header = "标签（用逗号分隔，最多 20 个，每个 40 字）", Text = string.Join(", ", details.Annotation.Tags), MaxLength = 850 };
        var note = new TextBox { Header = "本机备注", Text = details.Annotation.Note, AcceptsReturn = true,
            TextWrapping = TextWrapping.Wrap, MaxLength = 4000, MinHeight = 100, MaxHeight = 220 };
        var error = new TextBlock { TextWrapping = TextWrapping.Wrap };
        WorkspaceId(favorite, "MessageFavorite"); WorkspaceId(tags, "MessageTags"); WorkspaceId(note, "MessageNote");
        var content = new StackPanel { Spacing = 10, MinWidth = 320, MaxWidth = 560 };
        content.Children.Add(new TextBlock { Text = $"{details.Conversation.Title} · {message.Sender}\n{message.TimeLabel}", TextWrapping = TextWrapping.Wrap });
        content.Children.Add(favorite); content.Children.Add(tags); content.Children.Add(note);
        content.Children.Add(new TextBlock { Text = "资料保存在本机，按来源和账号隔离。清空收藏、标签和备注后保存即可移除该记录。", TextWrapping = TextWrapping.Wrap, FontSize = 12 });
        content.Children.Add(error);
        var dialog = new ContentDialog
        {
            XamlRoot = Root.XamlRoot, Title = "收藏 / 标签 / 备注", Content = content,
            PrimaryButtonText = "保存资料", SecondaryButtonText = details.CanPlay || details.CanCorrect ? "原音播放 / 转写校正…" : "",
            CloseButtonText = "关闭", DefaultButton = ContentDialogButton.Close,
        };
        WorkspaceId(dialog, "MessageDetailsDialog");
        dialog.PrimaryButtonClick += async (_, args) =>
        {
            args.Cancel = true; var deferral = args.GetDeferral();
            dialog.IsPrimaryButtonEnabled = dialog.IsSecondaryButtonEnabled = false;
            try
            {
                var labels = tags.Text.Split([',', '，'], StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
                bool saved = await Vm.SaveMessageAnnotationAsync(message, details, favorite.IsChecked == true, labels, note.Text);
                if (saved) args.Cancel = false;
                else error.Text = Vm.Error.Length > 0 ? Vm.Error : "消息列表已变化，请关闭后重新打开。";
            }
            finally { dialog.IsPrimaryButtonEnabled = dialog.IsSecondaryButtonEnabled = true; deferral.Complete(); }
        };
        if (await dialog.ShowAsync() == ContentDialogResult.Secondary)
            await ShowVoiceEditorAsync(message, details);
    }

    private async Task ShowVoiceEditorAsync(ChatMessage message, MessageDetails details)
    {
        var editor = new TextBox { Header = details.IsCorrected ? "当前转写（已人工校正）" : "当前转写",
            Text = details.Transcript, AcceptsReturn = true, TextWrapping = TextWrapping.Wrap, MaxLength = 16000,
            MinHeight = 110, MaxHeight = 210, IsReadOnly = !details.CanCorrect };
        var error = new TextBlock { TextWrapping = TextWrapping.Wrap };
        var play = new Button { Content = "播放原音", IsEnabled = details.CanPlay, HorizontalAlignment = HorizontalAlignment.Left };
        var player = new MediaPlayerElement { AreTransportControlsEnabled = true, AutoPlay = false,
            Visibility = Visibility.Collapsed, Height = 96, MinWidth = 320 };
        var media = new MediaPlayer { AutoPlay = false };
        media.CommandManager.IsEnabled = false;
        media.MediaFailed += (_, _) => DispatcherQueue.TryEnqueue(() => error.Text = "此音频无法播放，请检查来源后重试。");
        player.SetMediaPlayer(media);
        VoicePlayback? playback = null;
        bool closed = false, preparing = false;
        WorkspaceId(editor, "VoiceCorrectionText"); WorkspaceId(play, "PlayOriginalVoice"); WorkspaceId(player, "OriginalVoicePlayer");
        var content = new StackPanel { Spacing = 10, MinWidth = 340, MaxWidth = 620 };
        content.Children.Add(play); content.Children.Add(player); content.Children.Add(editor);
        content.Children.Add(new Expander { Header = "模型原始转写（最多显示 16000 字）", HorizontalAlignment = HorizontalAlignment.Stretch,
            Content = new ScrollViewer { MaxHeight = 120, Content = new TextBlock { Text = details.OriginalTranscript,
                TextWrapping = TextWrapping.Wrap, IsTextSelectionEnabled = true } } });
        content.Children.Add(new TextBlock { Text = "校正单独保存在本机，模型原文保留。保存后需重新搜索或准备 AI 范围。", TextWrapping = TextWrapping.Wrap, FontSize = 12 });
        content.Children.Add(error);
        var dialog = new ContentDialog
        {
            XamlRoot = Root.XamlRoot, Title = "原音播放 / 转写校正", Content = content,
            PrimaryButtonText = details.CanCorrect ? "保存校正" : "",
            SecondaryButtonText = details.CanCorrect && details.IsCorrected ? "恢复模型原文" : "",
            CloseButtonText = "关闭", DefaultButton = ContentDialogButton.Close,
        };
        WorkspaceId(dialog, "VoiceCorrectionDialog");
        dialog.Closing += (_, args) =>
        {
            if (preparing) { args.Cancel = true; error.Text = "正在准备音频，完成后即可关闭。"; }
        };
        play.Click += async (_, _) =>
        {
            if (preparing || closed) return;
            preparing = true; play.IsEnabled = false;
            try
            {
                if (playback is null)
                {
                    playback = await Vm.PrepareVoicePlaybackAsync(message);
                    if (playback is null) { error.Text = Vm.Error; return; }
                    if (closed) return;
                    media.Source = MediaSource.CreateFromStorageFile(await StorageFile.GetFileFromPathAsync(playback.Path));
                    if (closed) return;
                    player.Visibility = Visibility.Visible;
                }
                media.Position = TimeSpan.Zero; media.Play(); play.Content = "重新播放";
            }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or System.Runtime.InteropServices.COMException)
            { error.Text = "临时音频无法打开，请关闭后重试。"; }
            finally { preparing = false; if (!closed) play.IsEnabled = true; }
        };
        async Task SaveAsync(ContentDialogButtonClickEventArgs args, string? text)
        {
            args.Cancel = true; var deferral = args.GetDeferral();
            dialog.IsPrimaryButtonEnabled = dialog.IsSecondaryButtonEnabled = false;
            try
            {
                if (await Vm.CorrectVoiceTranscriptAsync(message, details, text)) args.Cancel = false;
                else error.Text = Vm.Error.Length > 0 ? Vm.Error : "消息列表已变化，请关闭后重新打开。";
            }
            finally { dialog.IsPrimaryButtonEnabled = dialog.IsSecondaryButtonEnabled = true; deferral.Complete(); }
        }
        dialog.PrimaryButtonClick += async (_, args) => await SaveAsync(args, editor.Text);
        dialog.SecondaryButtonClick += async (_, args) => await SaveAsync(args, null);
        try { await dialog.ShowAsync(); }
        finally
        {
            closed = true; media.Pause(); media.Source = null; player.SetMediaPlayer(null); media.Dispose();
            if (playback is not null) await Vm.ReleaseVoicePlaybackAsync(playback);
        }
    }

    private async void OpenSavedMessage_Click(object sender, RoutedEventArgs e)
    {
        if (sender is FrameworkElement { DataContext: MessageAnnotation entry })
            await Vm.OpenSavedMessageAsync(entry);
    }
    private async void EditSavedMessage_Click(object sender, RoutedEventArgs e)
    {
        if (!Vm.CanUseWorkspace || sender is not FrameworkElement { DataContext: MessageAnnotation entry }) return;
        var favorite = new CheckBox { Content = "收藏这条消息", IsChecked = entry.Favorite };
        var tags = new TextBox { Header = "标签（逗号分隔，最多 20 个，每个 40 字）", Text = string.Join(", ", entry.Tags), MaxLength = 850 };
        var note = new TextBox { Header = "备注", Text = entry.Note, MaxLength = 4000,
            AcceptsReturn = true, TextWrapping = TextWrapping.Wrap, MinHeight = 100, MaxHeight = 220 };
        WorkspaceId(favorite, "SavedFavorite"); WorkspaceId(tags, "SavedTags"); WorkspaceId(note, "SavedNote");
        var error = new TextBlock { TextWrapping = TextWrapping.Wrap };
        var content = new StackPanel { Spacing = 10, MinWidth = 320, MaxWidth = 560 };
        content.Children.Add(new TextBlock { Text = entry.Heading, TextWrapping = TextWrapping.Wrap });
        content.Children.Add(favorite); content.Children.Add(tags); content.Children.Add(note);
        content.Children.Add(new TextBlock { Text = "可直接编辑保存的资料；清空全部字段后保存即可移除，无需原消息仍可读取。", TextWrapping = TextWrapping.Wrap, FontSize = 12 });
        content.Children.Add(error);
        var dialog = new ContentDialog { XamlRoot = Root.XamlRoot, Title = "编辑本机资料", Content = content,
            PrimaryButtonText = "保存资料", CloseButtonText = "取消", DefaultButton = ContentDialogButton.Close };
        WorkspaceId(dialog, "SavedAnnotationDialog");
        dialog.PrimaryButtonClick += async (_, args) =>
        {
            args.Cancel = true; var deferral = args.GetDeferral(); dialog.IsPrimaryButtonEnabled = false;
            try
            {
                var labels = tags.Text.Split([',', '，'], StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
                if (await Vm.UpdateSavedAnnotationAsync(entry, favorite.IsChecked == true, labels, note.Text)) args.Cancel = false;
                else error.Text = Vm.Error.Length > 0 ? Vm.Error : "来源已变化，请关闭后重新刷新资料。";
            }
            finally { dialog.IsPrimaryButtonEnabled = true; deferral.Complete(); }
        };
        await dialog.ShowAsync();
    }
    private async void ArchiveConversation_Click(object sender, RoutedEventArgs e)
    {
        if (!Vm.CanArchive) return;
        try
        {
            var paths = PickerPathPolicy.Create(StartupOptions.DemoMode, StartupOptions.DemoPath);
            var picker = new FileSavePicker(AppWindow.Id)
            {
                SettingsIdentifier = PickerSettingsIdentifiers.For(PickerOperation.Archive, StartupOptions.DemoMode),
            };
            if (paths.SuggestedFolder is { } folder) picker.SuggestedFolder = folder;
            else picker.SuggestedStartFolder = Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments);
            picker.FileTypeChoices.Add("增量 JSON 归档", new List<string> { ".json" });
            string name = Vm.SelectedConversation?.Title ?? "wechat";
            foreach (char ch in Path.GetInvalidFileNameChars()) name = name.Replace(ch, '_');
            picker.SuggestedFileName = name + "-归档";
            var selected = await picker.PickSaveFileAsync();
            if (selected is not null) await Vm.ArchiveConversationAsync(paths.ValidateSaveFile(selected.Path), Vm.ArchiveIncludeTranscripts);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or ArgumentException or System.Runtime.InteropServices.COMException)
        { Vm.ShowError("无法选择增量归档位置，请选择可写的本地 JSON 文件。", "ARCHIVE_PICKER_FAILED"); }
    }
}
