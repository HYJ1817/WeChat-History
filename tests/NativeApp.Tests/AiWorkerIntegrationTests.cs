using System.Diagnostics;
using System.Text.Json;
using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services;
using WechatMemory.NativeApp.Services.Ai;
using Xunit;

namespace NativeApp.Tests;

/// <summary>Cross-language wire verification through the production stdio dispatcher. Synthetic data only.</summary>
public sealed class AiWorkerIntegrationTests
{
    [Theory]
    [InlineData("demo", 1151)]
    [InlineData("offline", 1151)]
    [InlineData("wechat4", 1203)]
    public async Task RealWorkerAndNativeAgreeOnCompleteScopesEvidenceContextsAndSourceInvalidation(string source, int count)
    {
        await using var peer = new SyntheticPeer(source == "wechat4");
        var worker = peer.Start();
        var hello = await worker.RequestAsync("hello", new { });
        AiScopeClient.EnsureCapabilities(
            hello.GetProperty("capabilities").EnumerateArray().Select(x => x.GetString()!),
            hello.GetProperty("sourceCapabilities").GetProperty(source).EnumerateArray().Select(x => x.GetString()!));
        string session = hello.GetProperty("sourceSessionId").GetString()!;
        if (source == "offline")
        {
            var imported = await worker.RequestAsync("import_json", new { path = peer.DataPath });
            session = imported.GetProperty("sourceSessionId").GetString()!;
        }

        var paging = new MessagePagingWorkflow();
        var window = await paging.FirstPageAsync(worker, source, session, "c", new(null, null));
        var selected = window.Items.Take(2).ToArray();
        Assert.All(selected, message => Assert.False(string.IsNullOrWhiteSpace(message.RowToken)));
        Assert.NotEqual(selected[0].RowToken, selected[1].RowToken);
        if (source == "wechat4") Assert.Equal(selected[0].Id, selected[1].Id);
        for (int page = 0; page < 21; page++) window = await paging.NavigateAsync(worker, source, window, false);
        Assert.Equal(20, window.Pages.Count);
        Assert.DoesNotContain(window.Items, message => message.RowToken == selected[0].RowToken);

        var client = new AiScopeClient();
        var scope = await client.PrepareScopeAsync(worker,
            AiScopeRequest.ForConversation(source, session, "c", null, null));
        Assert.Equal(count, scope.Manifest.TotalMessages);
        Assert.True(scope.Manifest.RangeComplete);
        Assert.Equal(count, scope.RefIds.Length);
        Assert.Equal(count, scope.Fragments.Length);

        // A deliberately reversed >100-member set exercises the Native ref batching and
        // worker evidence-cursor modes, while requiring chronological exact frozen output.
        var refs = scope.RefIds.Take(101).Reverse().ToArray();
        var evidence = await client.GetEvidenceAsync(worker, scope, refs);
        Assert.Equal(scope.Fragments.Take(101), evidence);
        var context = await client.GetMessageContextAsync(worker, scope, scope.RefIds[17], 2, 3);
        Assert.Equal(2, context.FocusIndex);
        Assert.Equal(scope.GetMessageText(scope.RefIds[17]), context.Focus.Content);
        Assert.Equal(scope.Fragments[17].Sender, context.Focus.Sender);
        Assert.Equal(scope.Fragments[17].Timestamp, context.Focus.Timestamp);
        Assert.Equal(scope.Fragments[17].Kind, context.Focus.Kind);
        var citations = await new AiCitationService(client).VerifyContextsAsync(worker, scope, [scope.RefIds[17]],
            [AiAnswerParagraph.Create("synthetic claim", [scope.RefIds[17]])]);
        Assert.True(Assert.Single(citations).IsVerified);
        await client.ReleaseScopeAsync(worker, source, session, scope.Manifest.ScopeId);
        await client.ReleaseScopeAsync(worker, source, session, scope.Manifest.ScopeId);

        // Selections remain usable after the preview window which issued the tokens was evicted.
        var selection = await client.PrepareScopeAsync(worker,
            AiScopeRequest.ForSelection(source, session, "c", selected.Select(message => message.RowToken!)));
        Assert.Equal(2, selection.Manifest.TotalMessages);
        Assert.Equal(selected.Select(message => message.Content).OrderBy(x => x, StringComparer.Ordinal),
            selection.Fragments.Select(fragment => fragment.Content).OrderBy(x => x, StringComparer.Ordinal));

        // Re-import creates a new source epoch. Old references cannot resolve or be rebound.
        var changed = await worker.RequestAsync("import_json", new { path = peer.DataPath });
        Assert.NotEqual(session, changed.GetProperty("sourceSessionId").GetString());
        await Assert.ThrowsAsync<WorkerException>(() => client.GetMessageContextAsync(worker, selection, "M000001"));
        await client.ReleaseScopeAsync(worker, source, session, selection.Manifest.ScopeId);
        Assert.True(worker.IsAvailable);
    }

    private sealed class SyntheticPeer : IAsyncDisposable
    {
        public string Root { get; } = Path.Combine(Path.GetTempPath(), "wechat-ai-wire-" + Guid.NewGuid().ToString("N"));
        public string DataPath => Path.Combine(Root, "synthetic.json");
        private readonly bool _sqliteSource;
        private WorkerClient? _worker;
        private string? _nativeTempRoot;

        public SyntheticPeer(bool sqliteSource)
        {
            _sqliteSource = sqliteSource;
            Directory.CreateDirectory(Root);
            File.WriteAllText(DataPath, JsonSerializer.Serialize(new
            {
                version = 1,
                conversations = new[] { new
                {
                    id = "c", name = "合成完整范围", kind = "direct",
                    messages = Enumerable.Range(0, 1151).Select(i => new
                    {
                        id = "synthetic-" + i, sender = "合成成员", type = "text", content = "synthetic-row-" + i,
                        timestamp = new DateTimeOffset(2026, 11, 25, 12, 0, 0, DateRange.Offset).AddSeconds(i).ToString("O"),
                    }),
                } },
            }));
        }

        public WorkerClient Start()
        {
            string? project = AppContext.BaseDirectory;
            while (project is not null && !File.Exists(Path.Combine(project, "global.json")))
                project = Directory.GetParent(project)?.FullName;
            Assert.NotNull(project);
            var start = new ProcessStartInfo(Path.Combine(project!, ".venv", "Scripts", "python.exe")) { WorkingDirectory = Root };
            foreach (string argument in new[] { "-I", "-X", "utf8", "-u" }) start.ArgumentList.Add(argument);
            if (_sqliteSource)
            {
                start.ArgumentList.Add(Path.Combine(AppContext.BaseDirectory, "fixtures", "message_paging_real_worker.py"));
                start.ArgumentList.Add(project!);
                start.ArgumentList.Add(Root);
            }
            else
            {
                foreach (string argument in new[] { Path.Combine(project!, "src", "PythonWorker", "worker.py"), "--demo", DataPath,
                    "--jobs-dir", Path.Combine(Root, "jobs"), "--scenes-file", Path.Combine(Root, "scenes.json"),
                    "--model-root", Path.Combine(Root, "models") }) start.ArgumentList.Add(argument);
            }
            start.Environment["LOCALAPPDATA"] = Path.Combine(Root, "local");
            start.Environment["APPDATA"] = Path.Combine(Root, "roaming");
            start.Environment["TEMP"] = start.Environment["TMP"] = Root;
            _worker = WorkerClient.Start(start);
            _nativeTempRoot = _worker.TempRootPath;
            return _worker;
        }

        public async ValueTask DisposeAsync()
        {
            if (_worker is not null) await _worker.DisposeAsync();
            if (_nativeTempRoot is not null) Assert.False(Directory.Exists(_nativeTempRoot));
            Directory.Delete(Root, recursive: true);
        }
    }
}
