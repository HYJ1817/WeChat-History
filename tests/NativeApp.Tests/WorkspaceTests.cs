using System.Diagnostics;
using System.Text.Json;
using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services;
using WechatMemory.NativeApp.ViewModels;
using Xunit;

namespace NativeApp.Tests;

public sealed class WorkspaceTests
{
    [Fact]
    public async Task RealWorkerNotesCorrectionPlaybackAndIncrementalArchiveTraverseTheNativeViewModel()
    {
        await using var app = new WorkspaceApp();
        var vm = app.Vm;
        await vm.InitializeAsync();
        vm.EnableVoice = true;
        await vm.ConnectWechatCommand.ExecuteAsync(null);
        Assert.Equal("", vm.Error);
        Assert.True(vm.CanUseWorkspace);
        Assert.Equal(2, vm.Messages.Count);
        var first = vm.Messages[0]; var second = vm.Messages[1];
        Assert.Equal(first.Id, second.Id);
        var details = Assert.IsType<MessageDetails>(await vm.GetMessageDetailsAsync(second));
        Assert.True(details.CanCorrect); Assert.True(details.CanPlay);
        Assert.True(await vm.SaveMessageAnnotationAsync(second, details, true, ["工作"], "合成备注"), vm.Error);
        var saved = Assert.Single(vm.SavedMessages);
        Assert.Equal("合成备注", saved.Note);
        var other = Assert.IsType<MessageDetails>(await vm.GetMessageDetailsAsync(first));
        Assert.False(other.Annotation.Favorite);
        Assert.NotEqual(saved.EntryId, other.Annotation.EntryId);

        var playback = Assert.IsType<VoicePlayback>(await vm.PrepareVoicePlaybackAsync(second));
        Assert.True(File.Exists(playback.Path));
        using (var wave = File.OpenRead(playback.Path))
        {
            byte[] riff = new byte[4]; Assert.Equal(4, wave.Read(riff));
            Assert.Equal("RIFF", System.Text.Encoding.ASCII.GetString(riff));
        }
        await vm.ReleaseVoicePlaybackAsync(playback);
        Assert.False(File.Exists(playback.Path));

        string archive = Path.Combine(app.Root, "archive.json");
        await vm.ArchiveConversationAsync(archive, true);
        Assert.Equal("", vm.Error);
        Assert.Contains("新增 2", vm.ResultSummary);
        await vm.ArchiveConversationAsync(archive, true);
        Assert.Contains("新增 0", vm.ResultSummary);

        Assert.True(await vm.CorrectVoiceTranscriptAsync(second, details, "人工校正唯一关键词"), vm.Error);
        Assert.Contains(vm.Messages, item => item.Transcript == "人工校正唯一关键词");
        await vm.ArchiveConversationAsync(archive, true);
        Assert.Contains("更新 1", vm.ResultSummary);
        vm.SwitchToGlobalSearchCommand.Execute(null);
        vm.GlobalSearchQuery = "人工校正唯一关键词"; vm.GlobalIncludeTranscripts = true;
        await vm.ApplyFiltersCommand.ExecuteAsync(null);
        Assert.Equal("", vm.Error); Assert.Single(vm.GlobalSearchHits);

        await vm.RefreshSavedMessagesCommand.ExecuteAsync(null);
        saved = Assert.Single(vm.SavedMessages);
        await vm.OpenSavedMessageAsync(saved);
        Assert.Equal("", vm.Error);
        Assert.True(vm.IsSavedMessageContext);
        Assert.Single(vm.ContextMessages);
        Assert.True(vm.CanBrowseContextConversation);
        await vm.BrowseContextConversationCommand.ExecuteAsync(null);
        Assert.False(vm.IsContextMode); Assert.False(vm.IsSavedMessageContext);
        Assert.True(await vm.UpdateSavedAnnotationAsync(saved, false, [], ""), vm.Error);
        Assert.Empty(vm.SavedMessages);
    }

    [Theory]
    [InlineData("wrong-session", "row")]
    [InlineData("session", "wrong-row")]
    public void DetailsRejectsDifferentSourceOrMessageBeforeDisplayingAnything(string session, string row)
    {
        var value = JsonSerializer.SerializeToElement(new { sourceSessionId = session, rowToken = row });
        Assert.Throws<WorkerException>(() => WorkspaceWorkflow.Details(value, "session", "row"));
    }

    [Fact]
    public void PlaybackCannotOpenAnArbitraryWorkerProvidedPath()
    {
        string root = Path.GetTempPath();
        var value = JsonSerializer.SerializeToElement(new
        {
            sourceSessionId = "s", rowToken = "r", playbackId = new string('a', 32),
            path = Path.Combine(root, "private.wav"),
        });
        Assert.Throws<WorkerException>(() => WorkspaceWorkflow.Playback(value, "s", "r", root));
    }

    [Fact]
    public void ArchiveRejectsImpossibleCountsAndLibraryRejectsMissingRequiredFields()
    {
        var value = JsonSerializer.SerializeToElement(new { sourceSessionId = "s", path = "a.json", added = 2, updated = 0,
            unchanged = 0, total = 1, bytes = 10 });
        Assert.Throws<WorkerException>(() => WorkspaceWorkflow.Archive(value, "s", "a.json"));
        var missing = JsonSerializer.SerializeToElement(new { sourceSessionId = "s", rowToken = "r",
            annotation = new { entryId = new string('a', 64), tags = Array.Empty<string>(), note = "", revision = (string?)null } });
        Assert.Throws<WorkerException>(() => WorkspaceWorkflow.Saved(missing, "s", "r"));
    }

    private sealed class WorkspaceApp : IAsyncDisposable
    {
        public string Root { get; } = Path.Combine(Path.GetTempPath(), "wechat-native-workspace-" + Guid.NewGuid().ToString("N"));
        public MainViewModel Vm { get; }
        public WorkspaceApp()
        {
            Directory.CreateDirectory(Root);
            Vm = new MainViewModel(action => action(), () =>
            {
                string? project = AppContext.BaseDirectory;
                while (project is not null && !File.Exists(Path.Combine(project, "global.json"))) project = Directory.GetParent(project)?.FullName;
                Assert.NotNull(project);
                var info = new ProcessStartInfo(Path.Combine(project!, ".venv/Scripts/python.exe")) { WorkingDirectory = Root };
                foreach (string arg in new[] { "-I", "-X", "utf8", "-u", Path.Combine(AppContext.BaseDirectory,
                    "fixtures/workspace_real_worker.py"), project!, Root }) info.ArgumentList.Add(arg);
                info.Environment["LOCALAPPDATA"] = Path.Combine(Root, "local");
                return WorkerClient.Start(info);
            }, false, (_, _) => { });
        }
        public async ValueTask DisposeAsync()
        {
            await Vm.DisposeAsync(); Directory.Delete(Root, recursive: true);
        }
    }
}
