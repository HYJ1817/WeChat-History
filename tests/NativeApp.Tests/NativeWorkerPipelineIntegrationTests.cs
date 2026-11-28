using System.Collections.Specialized;
using System.Diagnostics;
using System.Text.Json;
using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services;
using WechatMemory.NativeApp.ViewModels;
using Xunit;

namespace NativeApp.Tests;

public sealed class NativeWorkerPipelineIntegrationTests
{
    [Fact]
    public async Task ProductionOfflineWorkerTraversesStdioViewModelSearchContextAndSourceSwitch()
    {
        await using var app = new ProductionOfflineApp();
        var vm = app.Vm;
        await vm.InitializeAsync();

        Assert.Equal("", vm.Error);
        Assert.True(vm.HasMessageCursorPaginationCapability);
        Assert.True(vm.CanUseGlobalSearch);
        string demoSession = Assert.IsType<string>(vm.SourceSessionId);

        await vm.ImportJsonAsync(app.OfflinePath);

        Assert.Equal("", vm.Error);
        Assert.NotEqual(demoSession, vm.SourceSessionId);
        Assert.True(vm.IsOfflineMode);
        Assert.True(vm.HasMessageCursorPaginationCapability);
        Assert.True(vm.HasMessageKeywordPaginationCapability);
        Assert.True(vm.CanUseGlobalSearch);
        string offlineSession = Assert.IsType<string>(vm.SourceSessionId);

        vm.SwitchToGlobalSearchCommand.Execute(null);
        vm.GlobalSearchQuery = "needle";
        await vm.ApplyFiltersCommand.ExecuteAsync(null);

        Assert.Equal("", vm.Error);
        Assert.Equal(offlineSession, vm.SourceSessionId);
        Assert.Equal(50, vm.GlobalSearchHits.Count);
        Assert.Equal("m-64", vm.GlobalSearchHits[0].MessageId);
        Assert.True(vm.CanLoadMoreGlobal);
        await vm.LoadMoreGlobalCommand.ExecuteAsync(null);
        Assert.Equal("", vm.Error);
        Assert.Equal(65, vm.GlobalSearchHits.Count);
        Assert.False(vm.CanLoadMoreGlobal);

        var hit = vm.GlobalSearchHits[0];
        Assert.True(await vm.OpenGlobalHitAsync(hit), vm.Error);
        Assert.True(vm.IsContextMode);
        Assert.Equal(hit.MessageId, vm.ContextMessages[vm.ContextFocusIndex].Id);
        Assert.Single(vm.ContextMessages, message => message.IsContextFocus);
        Assert.All(vm.ContextMessages, message => Assert.Null(message.AttachmentPath));
        await vm.ReturnToSearchCommand.ExecuteAsync(null);
        Assert.True(vm.IsGlobalSearchMode);
        Assert.False(vm.IsContextMode);

        await vm.ImportJsonAsync(app.OfflinePath);
        Assert.Equal("", vm.Error);
        Assert.NotEqual(offlineSession, vm.SourceSessionId);
        Assert.Empty(vm.GlobalSearchHits);
        Assert.Empty(vm.ContextMessages);
        Assert.False(vm.IsGlobalSearchMode);
        Assert.False(vm.IsContextMode);
        Assert.True(vm.CanUseGlobalSearch);
    }

    [Fact]
    public async Task ProductionOfflineWorkerTtlErrorsReachNativeAndKeepLastCommittedPagesAndSearchHits()
    {
        await using var app = new ProductionOfflineApp(expireSessions: true);
        var vm = app.Vm;
        await vm.InitializeAsync();
        await vm.ImportJsonAsync(app.OfflinePath);
        Assert.Equal("", vm.Error);

        var originalMessages = vm.Messages.ToArray();
        await vm.NextMessageBatchCommand.ExecuteAsync(null);
        Assert.Contains(app.WorkerErrors, code => code == "PAGE_EXPIRED");
        Assert.Equal(originalMessages, vm.Messages);
        Assert.False(vm.CanLoadNextMessageBatch);
        Assert.True(vm.CanRefreshMessages);

        await vm.RefreshMessagesCommand.ExecuteAsync(null);
        Assert.Equal("", vm.Error);
        vm.SwitchToGlobalSearchCommand.Execute(null);
        vm.GlobalSearchQuery = "needle";
        await vm.ApplyFiltersCommand.ExecuteAsync(null);
        var originalHits = vm.GlobalSearchHits.ToArray();
        Assert.Equal(50, originalHits.Length);
        Assert.True(vm.CanLoadMoreGlobal);

        await vm.LoadMoreGlobalCommand.ExecuteAsync(null);
        Assert.Contains(app.WorkerErrors, code => code == "SEARCH_EXPIRED");
        Assert.Equal(originalHits, vm.GlobalSearchHits);
        Assert.False(vm.CanLoadMoreGlobal);
        Assert.False(vm.CanNavigateGlobalHits);
        Assert.NotEmpty(vm.GlobalSearchStatus);
    }

    [Fact]
    public async Task LegacyWorkerWithoutAnyNewCapabilityFallsBackToOffsetPagingAndNoGlobalEntry()
    {
        await using var app = new AdversarialPipeApp("legacy");
        await app.InitializeAsync();
        var vm = app.Vm;

        Assert.False(vm.HasMessageCursorPaginationCapability);
        Assert.False(vm.HasMessageKeywordPaginationCapability);
        Assert.False(vm.CanUseGlobalSearch);
        Assert.Null(vm.SourceSessionId);
        Assert.True(vm.ShowLegacyMessageNavigation);
        Assert.True(vm.CanLoadMore);
        Assert.Empty(app.Requests("get_messages_page"));

        await vm.LoadMoreCommand.ExecuteAsync(null);

        Assert.Equal(100, vm.Messages.Count);
        Assert.Equal(50, app.Requests("get_messages")[^1].GetProperty("offset").GetInt32());
        Assert.Empty(app.Requests("search_messages"));
    }

    [Fact]
    public async Task FlatCapabilityListWithoutSourceCapabilitiesRemainsCompatible()
    {
        await using var app = new AdversarialPipeApp("flat-capabilities");
        await app.InitializeAsync();
        var vm = app.Vm;

        Assert.True(vm.HasMessageCursorPaginationCapability);
        Assert.True(vm.HasMessageKeywordPaginationCapability);
        Assert.True(vm.CanUseGlobalSearch);
        Assert.True(vm.ShowCursorMessageNavigation);
        vm.SwitchToGlobalSearchCommand.Execute(null);
        vm.GlobalSearchQuery = "needle";
        await vm.ApplyFiltersCommand.ExecuteAsync(null);

        Assert.Equal("", vm.Error);
        Assert.Single(vm.GlobalSearchHits);
        Assert.Single(app.Requests("search_messages"));
    }

    [Fact]
    public async Task RealJsonLinesSizeRejectionShrinksOnlyThePageLimit()
    {
        await using var app = new AdversarialPipeApp("too-large-first");
        await app.InitializeAsync();

        Assert.Equal(new[] { 50, 25, 12 }, app.Requests("get_messages_page")
            .Select(request => request.GetProperty("limit").GetInt32()));
        Assert.Equal(12, app.Vm.Messages.Count);
        Assert.True(app.Vm.CanLoadNextMessageBatch);
        Assert.Empty(app.Requests("get_messages"));
    }

    [Theory]
    [InlineData("page-budget", "PAGE_BUDGET_EXCEEDED")]
    [InlineData("page-expired", "PAGE_EXPIRED")]
    [InlineData("page-generation", "PAGE_SOURCE_CHANGED")]
    [InlineData("source-session-changed", "SOURCE_SESSION_CHANGED")]
    public async Task ActualPipePageErrorsMapWithoutPublishingOrOffsetFallback(string scenario, string code)
    {
        await using var app = new AdversarialPipeApp(scenario);
        await app.InitializeAsync();
        var original = app.Vm.Messages.ToArray();
        int requests = app.Requests("get_messages_page").Count;

        await app.Vm.NextMessageBatchCommand.ExecuteAsync(null);

        Assert.Contains(app.WorkerErrors, logged => logged == code);
        Assert.Equal(requests + 1, app.Requests("get_messages_page").Count);
        Assert.Empty(app.Requests("get_messages"));
        if (code == "SOURCE_SESSION_CHANGED")
        {
            Assert.False(app.Vm.IsConnected);
            Assert.Null(app.Vm.SourceSessionId);
            Assert.Empty(app.Vm.Messages);
        }
        else
        {
            Assert.Equal(original, app.Vm.Messages);
            Assert.False(app.Vm.CanLoadNextMessageBatch);
            Assert.True(app.Vm.CanRefreshMessages);
            Assert.Contains("刷新首屏", app.Vm.MessagePagingStatus);
        }
    }

    [Theory]
    [InlineData("search-expired", "SEARCH_EXPIRED")]
    [InlineData("search-generation", "SEARCH_SOURCE_CHANGED")]
    public async Task ActualPipeGlobalSearchErrorsInvalidateLocatorsButPreserveCommittedHits(string scenario, string code)
    {
        await using var app = new AdversarialPipeApp(scenario);
        await app.InitializeAsync();
        await app.SearchAsync("needle");
        var original = app.Vm.GlobalSearchHits.ToArray();
        Assert.True(app.Vm.CanLoadMoreGlobal);

        await app.Vm.LoadMoreGlobalCommand.ExecuteAsync(null);

        Assert.Contains(app.WorkerErrors, logged => logged == code);
        Assert.Equal(original, app.Vm.GlobalSearchHits);
        Assert.False(app.Vm.CanLoadMoreGlobal);
        Assert.False(app.Vm.CanNavigateGlobalHits);
        Assert.NotEmpty(app.Vm.GlobalSearchStatus);
    }

    [Theory]
    [InlineData("pause-success", false)]
    [InlineData("pause-error", true)]
    public async Task LateGlobalJsonLinesSuccessOrErrorCannotReplaceTheAppliedSnapshot(string query, bool errorResponse)
    {
        await using var app = new AdversarialPipeApp("normal");
        await app.InitializeAsync();
        await app.SearchAsync("needle");
        var original = app.Vm.GlobalSearchHits.ToArray();
        string applied = app.Vm.GlobalAppliedFiltersLabel;

        app.Vm.GlobalSearchQuery = query;
        Task operation = app.Vm.ApplyFiltersCommand.ExecuteAsync(null);
        await app.Paused.Task.WaitAsync(TimeSpan.FromSeconds(5));
        app.Vm.GlobalSearchQuery = "newer-criteria";
        app.Release();
        await operation;

        Assert.Equal(original, app.Vm.GlobalSearchHits);
        Assert.Equal(applied, app.Vm.GlobalAppliedFiltersLabel);
        Assert.True(app.Vm.GlobalSearchDirty);
        Assert.False(app.Vm.CanNavigateGlobalHits);
        if (errorResponse)
            Assert.Contains(app.WorkerErrors, code => code == "SEARCH_BUDGET_EXCEEDED");
        else
            Assert.Contains("迟到", app.Vm.Error);
    }

    [Theory]
    [InlineData("pause-page-success", false)]
    [InlineData("pause-page-error", true)]
    public async Task LatePageJsonLinesSuccessOrErrorCannotReplaceTheAppliedMessageWindow(string scenario, bool errorResponse)
    {
        await using var app = new AdversarialPipeApp(scenario);
        await app.InitializeAsync();
        var original = app.Vm.Messages.ToArray();
        long version = app.Vm.MessageWindowVersion;

        Task operation = app.Vm.NextMessageBatchCommand.ExecuteAsync(null);
        await app.Paused.Task.WaitAsync(TimeSpan.FromSeconds(5));
        app.Vm.SearchQuery = "edited-during-page";
        app.Release();
        await operation;

        Assert.Equal(original, app.Vm.Messages);
        Assert.Equal(version, app.Vm.MessageWindowVersion);
        Assert.True(app.Vm.FiltersDirty);
        Assert.False(app.Vm.CanLoadNextMessageBatch);
        Assert.Empty(app.Requests("get_messages"));
        if (errorResponse)
            Assert.Contains(app.WorkerErrors, code => code == "PAGE_BUDGET_EXCEEDED");
        else
            Assert.Contains("筛选条件已变化", app.Vm.Error);
    }

    private sealed class AdversarialPipeApp : IAsyncDisposable
    {
        private readonly string _root = Path.Combine(Path.GetTempPath(), "wechat-native-adversarial-" + Guid.NewGuid().ToString("N"));
        private WorkerClient? _worker;
        private string? _workerTempRoot;
        public MainViewModel Vm { get; }
        public TaskCompletionSource Paused { get; } = new(TaskCreationOptions.RunContinuationsAsynchronously);
        public List<string> WorkerErrors { get; } = [];

        public AdversarialPipeApp(string scenario)
        {
            Directory.CreateDirectory(_root);
            File.WriteAllText(Path.Combine(_root, "offline.json"), "{\"version\":1,\"conversations\":[]}");
            Vm = new MainViewModel(action => action(), StartWorker, true, (_, code) => WorkerErrors.Add(code));
            Vm.Conversations.CollectionChanged += (_, change) =>
            {
                if (change.Action == NotifyCollectionChangedAction.Reset) Vm.SelectedConversation = null;
            };
            _scenario = scenario;
        }

        private readonly string _scenario;

        public async Task InitializeAsync()
        {
            await Vm.InitializeAsync();
            Assert.Equal("", Vm.Error);
        }

        public async Task SearchAsync(string query)
        {
            Vm.SwitchToGlobalSearchCommand.Execute(null);
            Vm.GlobalSearchQuery = query;
            await Vm.ApplyFiltersCommand.ExecuteAsync(null);
            Assert.Equal("", Vm.Error);
        }

        private WorkerClient StartWorker()
        {
            string project = FindProjectRoot();
            var info = new ProcessStartInfo(Path.Combine(project, ".venv", "Scripts", "python.exe"))
            {
                WorkingDirectory = _root,
            };
            foreach (string argument in new[]
                     {
                         "-I", "-X", "utf8", "-u",
                         Path.Combine(AppContext.BaseDirectory, "fixtures", "native_pipeline_adversarial_worker.py"),
                         _scenario, _root,
                     })
                info.ArgumentList.Add(argument);
            IsolateWorkerEnvironment(info, _root);
            _worker = WorkerClient.Start(info);
            _workerTempRoot = _worker.TempRootPath;
            _worker.ProgressReceived += progress =>
            {
                if (progress.Label == "fixture_paused") Paused.TrySetResult();
            };
            return _worker;
        }

        public string PathFor(string name) => Path.Combine(_root, name);
        public void Release() => File.WriteAllText(PathFor("release"), "");

        public List<JsonElement> Requests(string command)
        {
            string path = PathFor("requests.jsonl");
            if (!File.Exists(path)) return [];
            using var file = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite);
            using var reader = new StreamReader(file);
            var requests = new List<JsonElement>();
            while (reader.ReadLine() is { } line)
            {
                using var document = JsonDocument.Parse(line);
                if (document.RootElement.GetProperty("command").GetString() == command)
                    requests.Add(document.RootElement.GetProperty("payload").Clone());
            }
            return requests;
        }

        public async ValueTask DisposeAsync()
        {
            Release();
            await Vm.DisposeAsync();
            if (_workerTempRoot is not null) Assert.False(Directory.Exists(_workerTempRoot));
            Directory.Delete(_root, recursive: true);
        }
    }

    private sealed class ProductionOfflineApp : IAsyncDisposable
    {
        private readonly string _root = Path.Combine(Path.GetTempPath(), "wechat-native-offline-pipeline-" + Guid.NewGuid().ToString("N"));
        private readonly bool _expireSessions;
        private WorkerClient? _worker;
        private string? _workerTempRoot;
        public string OfflinePath => Path.Combine(_root, "synthetic-offline.json");
        public MainViewModel Vm { get; }
        public List<string> WorkerErrors { get; } = [];

        public ProductionOfflineApp(bool expireSessions = false)
        {
            _expireSessions = expireSessions;
            Directory.CreateDirectory(_root);
            string demoPath = Path.Combine(_root, "synthetic-demo.json");
            WriteSyntheticJson(demoPath);
            WriteSyntheticJson(OfflinePath);
            Vm = new MainViewModel(action => action(), StartWorker, true, (_, code) => WorkerErrors.Add(code));
            Vm.Conversations.CollectionChanged += (_, change) =>
            {
                if (change.Action == NotifyCollectionChangedAction.Reset) Vm.SelectedConversation = null;
            };
        }

        private WorkerClient StartWorker()
        {
            string project = FindProjectRoot();
            var info = new ProcessStartInfo(Path.Combine(project, ".venv", "Scripts", "python.exe"))
            {
                WorkingDirectory = _root,
            };
            foreach (string argument in new[] { "-I", "-X", "utf8", "-u" }) info.ArgumentList.Add(argument);
            if (_expireSessions)
            {
                foreach (string argument in new[]
                         {
                             Path.Combine(AppContext.BaseDirectory, "fixtures", "native_pipeline_real_worker.py"),
                             project, _root, Path.Combine(_root, "synthetic-demo.json"), "expire",
                         })
                    info.ArgumentList.Add(argument);
            }
            else
            {
                foreach (string argument in new[]
                         {
                             Path.Combine(project, "src", "PythonWorker", "worker.py"),
                             "--demo", Path.Combine(_root, "synthetic-demo.json"),
                             "--jobs-dir", Path.Combine(_root, "jobs"),
                             "--scenes-file", Path.Combine(_root, "scenes.json"),
                             "--model-root", Path.Combine(_root, "models"),
                         })
                    info.ArgumentList.Add(argument);
            }
            IsolateWorkerEnvironment(info, _root);
            _worker = WorkerClient.Start(info);
            _workerTempRoot = _worker.TempRootPath;
            return _worker;
        }

        public async ValueTask DisposeAsync()
        {
            await Vm.DisposeAsync();
            if (_workerTempRoot is not null) Assert.False(Directory.Exists(_workerTempRoot));
            Directory.Delete(_root, recursive: true);
        }

        private static void WriteSyntheticJson(string path)
        {
            static object Conversation(string id, string name, string kind, int count, bool needle) => new
            {
                id,
                name,
                kind,
                messages = Enumerable.Range(0, count).Select(index => new
                {
                    id = $"m-{index}",
                    sender = "合成成员",
                    type = "text",
                    content = needle ? $"needle offline 合成消息 {index}" : $"other synthetic message {index}",
                    timestamp = new DateTimeOffset(2026, 11, 25, 12, 0, 0, DateRange.Offset)
                        .AddSeconds(index).ToString("O"),
                    is_outgoing = false,
                }).ToArray(),
            };

            var source = new
            {
                version = 1,
                conversations = new[]
                {
                    Conversation("conv-1", "合成群聊", "group", 65, true),
                    Conversation("conv-2", "合成单聊", "direct", 2, false),
                },
            };
            File.WriteAllText(path, JsonSerializer.Serialize(source));
        }
    }

    private static string FindProjectRoot()
    {
        string? project = AppContext.BaseDirectory;
        while (project is not null && !File.Exists(Path.Combine(project, "global.json")))
            project = Directory.GetParent(project)?.FullName;
        return project ?? throw new InvalidOperationException("Could not locate the repository root.");
    }

    private static void IsolateWorkerEnvironment(ProcessStartInfo info, string root)
    {
        info.Environment["LOCALAPPDATA"] = Path.Combine(root, "local");
        info.Environment["APPDATA"] = Path.Combine(root, "roaming");
        info.Environment["TEMP"] = info.Environment["TMP"] = root;
    }
}
