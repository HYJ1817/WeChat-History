using System.Diagnostics;
using System.Text.Json;
using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services;
using WechatMemory.NativeApp.ViewModels;
using Xunit;

namespace NativeApp.Tests;

public sealed class VoiceBackendTests
{
    [Theory]
    [InlineData("{\"total\":1,\"transcribed\":0}")]
    [InlineData("{\"total\":1,\"transcribed\":0,\"voiceTotal\":\"wrong\"}")]
    [InlineData("{\"total\":1,\"transcribed\":0,\"voiceTotal\":1,\"cached\":0,\"succeeded\":0,\"failed\":1,\"empty\":0,\"unavailable\":0,\"unprocessed\":0,\"cancelled\":false,\"modelId\":\"whisper-small\",\"retryToken\":\"opaque\",\"failures\":[null],\"failureDetailsTruncated\":false}")]
    public void InvalidDetailedBatchNeverBecomesACompletedBatch(string json)
    {
        using var document = JsonDocument.Parse(json);
        var error = Assert.Throws<WorkerException>(() => TranscribeResult.Parse(document.RootElement, true, "whisper-small"));
        Assert.Equal("PROTOCOL_ERROR", error.Code);
    }
    [Fact]
    public async Task PartialBatchShowsFailuresAndRetryCannotReplaceItsModelOrRange()
    {
        await using var app = new VoiceApp("batch");
        await app.Vm.InitializeAsync();
        app.Vm.EnableVoice = true;
        await app.Vm.ConnectWechatCommand.ExecuteAsync(null);
        await app.Vm.TranscribeCommand.ExecuteAsync(null);
        Assert.Equal("", app.Vm.Error);
        Assert.Contains("失败 1", app.Vm.VoiceBatchSummary);
        Assert.Contains("未处理 1", app.Vm.VoiceBatchSummary);
        Assert.Contains("第 2 条", app.Vm.VoiceFailureDetails);
        Assert.True(app.Vm.CanRetryVoice);
        app.Vm.SearchQuery = "new edited filter";
        await app.Vm.RetryVoiceCommand.ExecuteAsync(null);
        var retry = Assert.Single(app.Requests("retry_voice_transcription"));
        Assert.Equal(new[] { "retryToken" }, retry.EnumerateObject().Select(property => property.Name));
        Assert.Equal("", app.Vm.Error);
        Assert.False(app.Vm.CanRetryVoice);
        Assert.Contains("新成功 2", app.Vm.VoiceBatchSummary);
    }

    [Fact]
    public async Task CancelWaitsForBatchResponseWithoutDisconnectingWorker()
    {
        await using var app = new VoiceApp("cancel");
        await app.Vm.InitializeAsync();
        app.Vm.EnableVoice = true;
        await app.Vm.ConnectWechatCommand.ExecuteAsync(null);
        var request = app.Vm.TranscribeCommand.ExecuteAsync(null);
        for (int i = 0; i < 300 && !app.Vm.CanCancelVoice; i++) await Task.Delay(10);
        Assert.True(app.Vm.CanCancelVoice);
        app.Vm.CancelVoiceCommand.Execute(null);
        await request.WaitAsync(TimeSpan.FromSeconds(8));
        Assert.Equal("", app.Vm.Error);
        Assert.True(app.Vm.IsConnected);
        Assert.Contains("已停止", app.Vm.VoiceBatchSummary);
        Assert.True(app.Vm.CanRetryVoice);
        Assert.False(app.Vm.CanCancelVoice);
        app.Vm.SelectedVoiceModel = app.Vm.VoiceModels.Single(model => model.Id == "tinyasr-zh");
        Assert.False(app.Vm.CanRetryVoice);
    }

    [Fact]
    public async Task OlderWorkerCannotSilentlyUseWhisperForTinyAsrSelection()
    {
        await using var app = new VoiceApp("legacy");
        await app.Vm.InitializeAsync();
        Assert.Equal("", app.Vm.Error);
        app.Vm.SelectedVoiceModel = app.Vm.VoiceModels.Single(model => model.Id == "tinyasr-zh");
        await app.Vm.RefreshVoiceCommand.ExecuteAsync(null);
        Assert.Contains("更新", app.Vm.VoiceStatusText);
        await app.Vm.PrepareVoiceModelAsync();
        Assert.Contains("更新", app.Vm.Error);
        Assert.Empty(app.Requests("prepare_voice_model"));
        Assert.DoesNotContain(app.Requests("voice_status"), item => item.GetProperty("model").GetString() == "tinyasr-zh");
    }

    [Fact]
    public async Task ModelSelectionControlsStatusPreparationAndTranscription()
    {
        await using var app = new VoiceApp();
        await app.Vm.InitializeAsync();
        Assert.Equal("", app.Vm.Error);
        app.Vm.EnableVoice = true;
        await app.Vm.ConnectWechatCommand.ExecuteAsync(null);
        Assert.Equal("whisper-small", app.Vm.SelectedVoiceModel?.Id);
        Assert.Contains("460", app.Vm.VoiceDownloadConsentText);

        app.Vm.SelectedVoiceModel = app.Vm.VoiceModels.Single(model => model.Id == "tinyasr-zh");
        await app.Vm.RefreshVoiceCommand.ExecuteAsync(null);
        Assert.Contains("39", app.Vm.VoiceDownloadConsentText);
        Assert.Contains("GPL", app.Vm.VoiceDownloadConsentText);
        Assert.Contains("不上传", app.Vm.VoiceModelDescription);
        await app.Vm.PrepareVoiceModelAsync();
        await app.Vm.TranscribeCommand.ExecuteAsync(null);
        Assert.Equal("", app.Vm.Error);
        foreach (string command in new[] { "prepare_voice_model", "transcribe_messages" })
        {
            var request = Assert.Single(app.Requests(command));
            Assert.Equal("tinyasr-zh", request.GetProperty("model").GetString());
        }
        Assert.True(Assert.Single(app.Requests("prepare_voice_model")).GetProperty("consent").GetBoolean());
        Assert.Equal("tinyasr-zh", app.Requests("voice_status").Last().GetProperty("model").GetString());

        app.Vm.SelectedVoiceModel = app.Vm.VoiceModels.Single(model => model.Id == "tinyasr-yue");
        Assert.Contains("42", app.Vm.VoiceDownloadConsentText);
        await app.Vm.RefreshVoiceCommand.ExecuteAsync(null);
        Assert.Equal("tinyasr-yue", app.Requests("voice_status").Last().GetProperty("model").GetString());
    }

    [Theory]
    [InlineData("normal")]
    [InlineData("delayed")]
    public async Task AToBToASelectionDoesNotApplyAnOldStatus(string scenario)
    {
        await using var app = new VoiceApp(scenario);
        await app.Vm.InitializeAsync();
        Assert.Equal("", app.Vm.Error);
        app.Vm.SelectedVoiceModel = app.Vm.VoiceModels.Single(model => model.Id == "tinyasr-zh");
        app.Vm.SelectedVoiceModel = app.Vm.VoiceModels.Single(model => model.Id == "tinyasr-yue");
        app.Vm.SelectedVoiceModel = app.Vm.VoiceModels.Single(model => model.Id == "tinyasr-zh");
        await app.Vm.RefreshVoiceCommand.ExecuteAsync(null);
        Assert.Contains("TinyASR 普通话", app.Vm.VoiceStatusText);
        Assert.DoesNotContain("粤语", app.Vm.VoiceStatusText);
        Assert.Equal("", app.Vm.Error);
    }

    private sealed class VoiceApp : IAsyncDisposable
    {
        private readonly string _root = Path.Combine(Path.GetTempPath(), "wechat-voice-test-" + Guid.NewGuid().ToString("N"));
        public MainViewModel Vm { get; }

        public VoiceApp(string scenario = "normal")
        {
            Directory.CreateDirectory(_root);
            Vm = new MainViewModel(action => action(), () =>
            {
                string? project = AppContext.BaseDirectory;
                while (project is not null && !File.Exists(Path.Combine(project, "global.json")))
                    project = Directory.GetParent(project)?.FullName;
                Assert.NotNull(project);
                var info = new ProcessStartInfo(Path.Combine(project!, ".venv", "Scripts", "python.exe")) { WorkingDirectory = _root };
                foreach (string arg in new[] { "-I", "-X", "utf8", "-u", Path.Combine(AppContext.BaseDirectory,
                    "fixtures", "voice_vm_worker.py"), scenario, _root }) info.ArgumentList.Add(arg);
                return WorkerClient.Start(info);
            }, false, (_, _) => { });
        }

        public List<JsonElement> Requests(string command)
        {
            using var file = new FileStream(Path.Combine(_root, "requests.jsonl"), FileMode.Open, FileAccess.Read, FileShare.ReadWrite);
            using var reader = new StreamReader(file);
            var result = new List<JsonElement>();
            while (reader.ReadLine() is { } line)
            {
                using var doc = JsonDocument.Parse(line);
                if (doc.RootElement.GetProperty("command").GetString() == command)
                    result.Add(doc.RootElement.GetProperty("payload").Clone());
            }
            return result;
        }

        public async ValueTask DisposeAsync()
        {
            await Vm.DisposeAsync();
            Directory.Delete(_root, recursive: true);
        }
    }
}
