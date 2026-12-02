using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services;
using WechatMemory.NativeApp.Services.Ai;
using WechatMemory.NativeApp.ViewModels;
using Xunit;

namespace NativeApp.Tests;

public sealed class AiSettingsUiSynchronizationTests
{
    [Fact]
    public void SettingsTextInputsUseSynchronousChangeEventsSourceContract()
    {
        // The linked-source VM tests cannot host WinUI. Check the event wiring
        // here; packaged UI acceptance separately exercises actual SetValue/Save.
        string? root = AppContext.BaseDirectory;
        while (root is not null && !File.Exists(Path.Combine(root, "global.json")))
            root = Directory.GetParent(root)?.FullName;
        Assert.NotNull(root);
        string source = File.ReadAllText(Path.Combine(root!, "src", "NativeApp", "MainWindow.xaml.cs"));
        int start = source.IndexOf("private StackPanel AiProfileForm(", StringComparison.Ordinal);
        int end = source.IndexOf("private async void AiSettings_Click(", start, StringComparison.Ordinal);
        Assert.True(start >= 0 && end > start);
        string form = source[start..end];
        Assert.Contains("box.TextChanging +=", form);
        Assert.Contains("headers.TextChanging +=", form);
        // Keep the async fallback too: a genuinely later visible edit must
        // still flow through Edited/revision invalidation, never be discarded.
        Assert.Contains("box.TextChanged +=", form);
        Assert.Contains("headers.TextChanged +=", form);
        Assert.True(form.IndexOf("headers.Text = profile.CustomHeadersText;", StringComparison.Ordinal) <
                    form.IndexOf("headers.TextChanging +=", StringComparison.Ordinal));
    }

    [Fact]
    public async Task RestoredVisibleEditsSaveBothProfilesAndNotifyActualPreparationState()
    {
        var store = new SyntheticStore();
        var vm = Create(store);
        var states = new List<bool>();
        vm.PropertyChanged += (_, e) => { if (e.PropertyName == nameof(vm.CanPrepare)) states.Add(vm.CanPrepare); };
        try
        {
            string openAi = vm.OpenAi.Model, anthropic = vm.Anthropic.Model;
            vm.OpenAi.Model = "synthetic-unsaved-openai";
            vm.Anthropic.Model = "synthetic-unsaved-anthropic";
            Assert.True(vm.SettingsDirty);
            Assert.False(vm.CanPrepare);
            // Synchronous TextChanging must have propagated BOTH visible values
            // before Save can freeze the draft, including the last edited field.
            vm.OpenAi.Model = openAi;
            vm.Anthropic.Model = anthropic;
            Assert.True(await vm.SaveSettingsAsync());
            Assert.Equal(openAi, store.Current.OpenAiCompatible.Model);
            Assert.Equal(anthropic, store.Current.Anthropic.Model);
            Assert.Equal(openAi, vm.OpenAi.Model);
            Assert.Equal(anthropic, vm.Anthropic.Model);
            // The queued TextChanged callback of the same visible values is
            // idempotent; only a genuinely different late value dirties settings.
            vm.OpenAi.Model = openAi;
            vm.Anthropic.Model = anthropic;
            Assert.False(vm.SettingsDirty);
            Assert.True(vm.CanPrepare);
            Assert.False(vm.CanConfirm);
            Assert.Contains(false, states);
            Assert.True(states[^1]);
            Assert.Contains("已保存", vm.Feedback);
            Assert.DoesNotContain("未保存", vm.ConfigurationSummary);
        }
        finally { await vm.ShutdownAsync(); }
    }

    [Fact]
    public async Task GenuineEditWhileSaveIsPendingStillRevokesPreparationAndRejectsTheOldSave()
    {
        var store = new SyntheticStore { DeferSave = true };
        var vm = Create(store);
        try
        {
            vm.OpenAi.Model = "synthetic-saved-version";
            Task<bool> saving = vm.SaveSettingsAsync();
            await store.SaveStarted.Task.WaitAsync(TimeSpan.FromSeconds(5));
            vm.Anthropic.Model = "synthetic-late-user-edit";
            store.ContinueSave.TrySetResult();
            Assert.False(await saving);
            Assert.True(vm.SettingsDirty);
            Assert.False(vm.CanPrepare);
            Assert.False(vm.CanConfirm);
            Assert.Equal("synthetic-late-user-edit", vm.Anthropic.Model);
            Assert.NotEqual(vm.Anthropic.Model, store.Current.Anthropic.Model);
            Assert.Contains("再次编辑", vm.Feedback);
        }
        finally { store.ContinueSave.TrySetResult(); await vm.ShutdownAsync(); }
    }

    private static AiAssistantViewModel Create(IAiSettingsStore store)
    {
        var worker = new NoRequestsWorker();
        var vm = new AiAssistantViewModel(() => worker, action => action(), store, new NoProvider());
        vm.UpdateBrowser(new("offline", "synthetic-session", 1,
            new Conversation("synthetic-conversation", "合成会话", 2, "direct"), new(null, null), null, true, true));
        Assert.True(vm.CanPrepare);
        return vm;
    }

    private sealed class NoRequestsWorker : IWorkerRequestClient
    {
        public Task<System.Text.Json.JsonElement> RequestAsync(string command, object payload, TimeSpan? timeout = null)
            => throw new InvalidOperationException("Settings must not read a worker scope.");
    }
    private sealed class NoProvider : IAiProviderFactory
    {
        public IAiProvider GetProvider(AiProtocolKind protocol)
            => throw new InvalidOperationException("Settings must not generate HTTP.");
    }
    private sealed class SyntheticStore : IAiSettingsStore
    {
        public bool DeferSave { get; init; }
        public TaskCompletionSource SaveStarted { get; } = new(TaskCreationOptions.RunContinuationsAsynchronously);
        public TaskCompletionSource ContinueSave { get; } = new(TaskCreationOptions.RunContinuationsAsynchronously);
        public AiSettingsSnapshot Current { get; private set; } = new(AiProtocolKind.OpenAiCompatible,
            new(AiProtocolKind.OpenAiCompatible, "https://synthetic.invalid/v1", "synthetic-openai", "synthetic-only", Version: 1),
            new(AiProtocolKind.Anthropic, "https://synthetic.invalid", "synthetic-anthropic", "synthetic-only", Version: 1), 1);
        public Task<AiSettingsSnapshot> LoadAsync(CancellationToken cancellationToken = default) => Task.FromResult(Current);
        public async Task<AiSettingsSnapshot> SaveAsync(AiSettingsSnapshot draft, CancellationToken cancellationToken = default)
        {
            SaveStarted.TrySetResult();
            if (DeferSave) await ContinueSave.Task.WaitAsync(cancellationToken);
            long next = Current.Version + 1;
            return Current = draft with { Version = next,
                OpenAiCompatible = draft.OpenAiCompatible with { Version = next }, Anthropic = draft.Anthropic with { Version = next } };
        }
    }
}
