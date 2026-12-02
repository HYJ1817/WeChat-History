using System.Collections.Immutable;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services.Ai;
using WechatMemory.NativeApp.ViewModels;
using Xunit;

namespace NativeApp.Tests;

public sealed class AiSettingsStoreTests : IDisposable
{
    private readonly string directory = Path.Combine(Path.GetTempPath(), "wechat-ai-settings-tests-" + Guid.NewGuid().ToString("N"));
    private string SettingsPath => Path.Combine(directory, "settings.json");
    public AiSettingsStoreTests() => Directory.CreateDirectory(directory);
    public void Dispose() => Directory.Delete(directory, recursive: true);
    private static AiSettingsSnapshot Profiles(bool rememberOpenAi = false, bool rememberAnthropic = false) => new(AiProtocolKind.Anthropic,
        AiProviderTests.Settings(AiProtocolKind.OpenAiCompatible) with { RememberApiKey = rememberOpenAi, ApiKey = "synthetic-openai-secret" },
        AiProviderTests.Settings(AiProtocolKind.Anthropic) with { RememberApiKey = rememberAnthropic, ApiKey = "synthetic-anthropic-secret" });

    [Fact]
    public async Task DefaultsAndNonRememberedKeysAreMemoryOnlyAndIndependent()
    {
        var protector = new FakeProtector();
        var store = new AiSettingsStore(SettingsPath, protector);
        Assert.False(File.Exists(SettingsPath));
        Assert.Empty(store.Current.ActiveProfile.ApiKey);
        Assert.Empty(store.Current.ActiveProfile.Model);
        var saved = await store.SaveAsync(Profiles());
        Assert.Equal("synthetic-openai-secret", saved.OpenAiCompatible.ApiKey);
        Assert.Equal("synthetic-anthropic-secret", saved.Anthropic.ApiKey);
        Assert.Equal(AiProtocolKind.Anthropic, saved.ActiveProtocol);
        Assert.Equal(1, saved.Version);
        Assert.Equal(saved.Version, saved.ActiveProfile.Version);
        Assert.Equal(0, protector.ProtectCalls);
        Assert.Single(Directory.GetFiles(directory));
        string json = await File.ReadAllTextAsync(SettingsPath);
        Assert.DoesNotContain("secret", json);
        Assert.DoesNotContain("apiKey", json);
        var reloaded = await new AiSettingsStore(SettingsPath, protector).LoadAsync();
        Assert.Empty(reloaded.OpenAiCompatible.ApiKey);
        Assert.Empty(reloaded.Anthropic.ApiKey);
        Assert.Equal(saved.OpenAiCompatible.Endpoint, reloaded.OpenAiCompatible.Endpoint);
        Assert.Equal(saved.Anthropic.Model, reloaded.Anthropic.Model);
        Assert.Equal(0, protector.UnprotectCalls);
    }

    [Theory]
    [InlineData(true, false)]
    [InlineData(false, true)]
    [InlineData(true, true)]
    public async Task OnlyExplicitRememberedKeysAreProtectedAndRoundTrip(bool rememberOpenAi, bool rememberAnthropic)
    {
        var protector = new FakeProtector();
        var store = new AiSettingsStore(SettingsPath, protector);
        var saved = await store.SaveAsync(Profiles(rememberOpenAi, rememberAnthropic));
        Assert.Equal(1, protector.ProtectCalls);
        Assert.Equal(2, Directory.GetFiles(directory).Length);
        foreach (string file in Directory.GetFiles(directory))
        {
            var bytes = await File.ReadAllBytesAsync(file);
            Assert.DoesNotContain("synthetic-openai-secret", Encoding.UTF8.GetString(bytes));
            Assert.DoesNotContain("synthetic-anthropic-secret", Encoding.UTF8.GetString(bytes));
        }
        var loaded = await new AiSettingsStore(SettingsPath, protector).LoadAsync();
        Assert.Equal(rememberOpenAi ? saved.OpenAiCompatible.ApiKey : "", loaded.OpenAiCompatible.ApiKey);
        Assert.Equal(rememberAnthropic ? saved.Anthropic.ApiKey : "", loaded.Anthropic.ApiKey);
        Assert.Equal(1, protector.UnprotectCalls);
    }

    [Fact]
    public async Task UncheckingRememberDeletesOldCiphertextAndInvalidatesVersion()
    {
        var protector = new FakeProtector();
        var store = new AiSettingsStore(SettingsPath, protector);
        var first = await store.SaveAsync(Profiles(true, true));
        string oldCiphertext = Assert.Single(Directory.GetFiles(directory, "*.bin"));
        var second = await store.SaveAsync(first with
        {
            ActiveProtocol = AiProtocolKind.OpenAiCompatible,
            OpenAiCompatible = first.OpenAiCompatible with { RememberApiKey = false },
            Anthropic = first.Anthropic with { RememberApiKey = false },
        });
        Assert.True(second.Version > first.Version);
        Assert.Equal(second.Version, second.OpenAiCompatible.Version);
        Assert.Equal(second.Version, second.Anthropic.Version);
        Assert.False(File.Exists(oldCiphertext));
        Assert.Single(Directory.GetFiles(directory));
        Assert.Equal("synthetic-openai-secret", second.ActiveProfile.ApiKey);
        var loaded = await new AiSettingsStore(SettingsPath, protector).LoadAsync();
        Assert.Empty(loaded.OpenAiCompatible.ApiKey);
        Assert.Empty(loaded.Anthropic.ApiKey);
    }

    [Fact]
    public async Task ProtectorFailureNeverLeaksAndDoesNotCommitSettings()
    {
        var protector = new FakeProtector { Fail = true };
        var store = new AiSettingsStore(SettingsPath, protector);
        var ex = await Assert.ThrowsAsync<AiProviderException>(() => store.SaveAsync(Profiles(true)));
        Assert.Equal(AiProviderErrorCode.KeyProtectionFailed, ex.Code);
        Assert.Null(ex.InnerException);
        Assert.DoesNotContain("synthetic-secret", ex.ToString());
        Assert.Equal(0, store.Current.Version);
        Assert.Empty(Directory.GetFiles(directory));
    }

    [Fact]
    public async Task MetadataWriteFailureDoesNotReplaceMemoryOrLeaveNewBlob()
    {
        var protector = new FakeProtector();
        string blocked = Path.Combine(directory, "occupied");
        Directory.CreateDirectory(blocked);
        var store = new AiSettingsStore(blocked, protector);
        var ex = await Assert.ThrowsAsync<AiProviderException>(() => store.SaveAsync(Profiles(true)));
        Assert.Equal(AiProviderErrorCode.SettingsWriteFailed, ex.Code);
        Assert.Equal(0, store.Current.Version);
        Assert.Empty(Directory.GetFiles(directory));
    }

    [Fact]
    public async Task UnprotectFailureIsSafeAndRequiresReentry()
    {
        var protector = new FakeProtector();
        await new AiSettingsStore(SettingsPath, protector).SaveAsync(Profiles(true));
        protector.Fail = true;
        var store = new AiSettingsStore(SettingsPath, protector);
        var ex = await Assert.ThrowsAsync<AiProviderException>(() => store.LoadAsync());
        Assert.Equal(AiProviderErrorCode.KeyProtectionFailed, ex.Code);
        Assert.DoesNotContain("synthetic-secret", ex.ToString());
        Assert.Null(ex.InnerException);
        Assert.Empty(store.Current.ActiveProfile.ApiKey);
    }

    [Fact]
    public async Task MalformedOrOversizedSettingsDoNotLeakRawContent()
    {
        await File.WriteAllTextAsync(SettingsPath, "{private synthetic-secret not json}");
        var ex = await Assert.ThrowsAsync<AiProviderException>(() => new AiSettingsStore(SettingsPath).LoadAsync());
        Assert.Equal(AiProviderErrorCode.SettingsReadFailed, ex.Code);
        Assert.DoesNotContain("private", ex.ToString());
        await File.WriteAllBytesAsync(SettingsPath, new byte[256 * 1024 + 1]);
        var large = await Assert.ThrowsAsync<AiProviderException>(() => new AiSettingsStore(SettingsPath).LoadAsync());
        Assert.Equal(AiProviderErrorCode.SettingsReadFailed, large.Code);
    }

    [Fact]
    public async Task KeyFileCannotReadArbitraryPaths()
    {
        var protector = new FakeProtector();
        await new AiSettingsStore(SettingsPath, protector).SaveAsync(Profiles(true));
        var node = System.Text.Json.Nodes.JsonNode.Parse(await File.ReadAllTextAsync(SettingsPath))!;
        node["keyFile"] = "../arbitrary-private-file";
        await File.WriteAllTextAsync(SettingsPath, node.ToJsonString());
        var ex = await Assert.ThrowsAsync<AiProviderException>(() => new AiSettingsStore(SettingsPath, protector).LoadAsync());
        Assert.True(ex.Code is AiProviderErrorCode.SettingsReadFailed or AiProviderErrorCode.KeyProtectionFailed);
        Assert.Equal(0, protector.UnprotectCalls);
    }

    [Fact]
    public async Task SwappedProfilesAndUnsafeUrlsCannotBeSaved()
    {
        var store = new AiSettingsStore(SettingsPath, new FakeProtector());
        var profile = Profiles();
        var wrong = await Assert.ThrowsAsync<AiProviderException>(() => store.SaveAsync(profile with { OpenAiCompatible = profile.Anthropic }));
        Assert.Equal(AiProviderErrorCode.InvalidConfiguration, wrong.Code);
        var unsafeUrl = await Assert.ThrowsAsync<AiProviderException>(() => store.SaveAsync(profile with { Anthropic = profile.Anthropic with { Endpoint = "https://key:password@example.com?api_key=secret" } }));
        Assert.Equal(AiProviderErrorCode.InvalidConfiguration, unsafeUrl.Code);
        Assert.Empty(Directory.GetFiles(directory));
    }

    [Fact]
    public async Task FreshStoreSaveWithoutLoadPreservesVersionAndRemovesPreviousRememberedBlob()
    {
        var protector = new FakeProtector();
        var original = new AiSettingsStore(SettingsPath, protector);
        await original.SaveAsync(Profiles(true));
        var previous = await original.SaveAsync(Profiles(true));
        string oldBlob = Assert.Single(Directory.GetFiles(directory, "*.bin"));
        var fresh = new AiSettingsStore(SettingsPath, protector);
        var saved = await fresh.SaveAsync(Profiles());
        Assert.True(saved.Version > previous.Version);
        Assert.False(File.Exists(oldBlob));
        Assert.Single(Directory.GetFiles(directory));
        Assert.Equal(0, protector.UnprotectCalls);
    }

    [Fact]
    public async Task ReenteringNewKeyAfterUnprotectFailureCanCommitWithoutDecryptingOldKey()
    {
        var protector = new FakeProtector();
        var first = await new AiSettingsStore(SettingsPath, protector).SaveAsync(Profiles(true));
        string oldBlob = Assert.Single(Directory.GetFiles(directory, "*.bin"));
        protector.Fail = true;
        var replacement = new AiSettingsStore(SettingsPath, protector);
        await Assert.ThrowsAsync<AiProviderException>(() => replacement.LoadAsync());
        var saved = await replacement.SaveAsync(Profiles()); // memory-only needs no DPAPI call
        Assert.True(saved.Version > first.Version);
        Assert.Equal("synthetic-openai-secret", saved.OpenAiCompatible.ApiKey);
        Assert.False(File.Exists(oldBlob));
    }

    [Fact]
    public void ToStringAndProfileSerializationNeverExposePrivateValues()
    {
        var profile = Profiles();
        string output = profile.ToString() + profile.OpenAiCompatible + profile.Anthropic + new AiProviderRequest("private-system", "private-body");
        Assert.DoesNotContain("synthetic-", output);
        Assert.DoesNotContain("private-", output);
        string json = JsonSerializer.Serialize(profile);
        Assert.DoesNotContain("synthetic-openai-secret", json);
        Assert.DoesNotContain("synthetic-anthropic-secret", json);
        Assert.DoesNotContain("\"ApiKey\":", json);
    }

    [Fact]
    public void WindowsDpapiCurrentUserRealRoundTripDoesNotStorePlaintext()
    {
        if (!OperatingSystem.IsWindows()) return; // platform integration only; pure settings tests use the interface
        var protector = new WindowsDpapiSecretProtector();
        byte[] plaintext = Encoding.UTF8.GetBytes("synthetic-dpapi-only-secret");
        byte[] encrypted = protector.Protect(plaintext);
        Assert.NotEqual(plaintext, encrypted);
        Assert.DoesNotContain("synthetic-dpapi-only-secret", Encoding.UTF8.GetString(encrypted));
        Assert.Equal(plaintext, protector.Unprotect(encrypted));
        encrypted[^1] ^= 0x55;
        var ex = Assert.Throws<AiProviderException>(() => protector.Unprotect(encrypted));
        Assert.Equal(AiProviderErrorCode.KeyProtectionFailed, ex.Code);
        Assert.Null(ex.InnerException);
        CryptographicOperations.ZeroMemory(plaintext);
    }

    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public async Task CustomHeadersAreMemoryOnlyUnlessExplicitlyProtected(bool remember)
    {
        var protector = new FakeProtector();
        var profiles = Profiles() with
        {
            OpenAiCompatible = Profiles().OpenAiCompatible with
            {
                OpenAiApi = AiOpenAiApiKind.Responses,
                CustomHeaders = [new("X-Synthetic-Gateway", "synthetic-private-value"), new("Authorization", "Bearer synthetic-header-secret")],
                RememberCustomHeaders = remember,
            },
        };
        var store = new AiSettingsStore(SettingsPath, protector);
        var saved = await store.SaveAsync(profiles);
        Assert.Equal(2, saved.OpenAiCompatible.CustomHeaders.Length);
        foreach (string file in Directory.GetFiles(directory))
        {
            string text = Encoding.UTF8.GetString(await File.ReadAllBytesAsync(file));
            Assert.DoesNotContain("synthetic-private-value", text);
            Assert.DoesNotContain("synthetic-header-secret", text);
            Assert.DoesNotContain("X-Synthetic-Gateway", text);
        }
        var loaded = await new AiSettingsStore(SettingsPath, protector).LoadAsync();
        Assert.Equal(AiOpenAiApiKind.Responses, loaded.OpenAiCompatible.OpenAiApi);
        Assert.Equal(remember ? 2 : 0, loaded.OpenAiCompatible.CustomHeaders.Length);
        if (remember) Assert.Equal(saved.OpenAiCompatible.CustomHeaders.ToArray(), loaded.OpenAiCompatible.CustomHeaders.ToArray());
        Assert.Empty(loaded.OpenAiCompatible.ApiKey);
        Assert.Equal(remember ? 1 : 0, protector.ProtectCalls);
        Assert.DoesNotContain("synthetic-private-value", JsonSerializer.Serialize(saved));
        Assert.DoesNotContain("synthetic-private-value", saved.OpenAiCompatible.ToString());
        Assert.DoesNotContain("synthetic-private-value", saved.OpenAiCompatible.CustomHeaders[0].ToString());
    }

    [Fact]
    public async Task UncheckingHeaderRememberRemovesBlobAndRetainsCurrentMemory()
    {
        var store = new AiSettingsStore(SettingsPath, new FakeProtector());
        var profiles = Profiles() with { Anthropic = Profiles().Anthropic with { RememberCustomHeaders = true, CustomHeaders = [new("X-Test", "synthetic-value")] } };
        var first = await store.SaveAsync(profiles);
        string blob = Assert.Single(Directory.GetFiles(directory, "*.bin"));
        var next = await store.SaveAsync(first with { Anthropic = first.Anthropic with { RememberCustomHeaders = false } });
        Assert.False(File.Exists(blob));
        Assert.Single(next.Anthropic.CustomHeaders);
        var loaded = await new AiSettingsStore(SettingsPath, new FakeProtector()).LoadAsync();
        Assert.Empty(loaded.Anthropic.CustomHeaders);
    }

    [Fact]
    public async Task VersionOneMetadataAndSecretsMigrateWithoutLosingExistingKey()
    {
        var protector = new FakeProtector();
        await new AiSettingsStore(SettingsPath, protector).SaveAsync(Profiles(true));
        var node = System.Text.Json.Nodes.JsonNode.Parse(await File.ReadAllTextAsync(SettingsPath))!;
        node["schema"] = 1;
        foreach (string name in new[] { "openAiCompatible", "anthropic" })
        {
            node[name]!.AsObject().Remove("openAiApi");
            node[name]!.AsObject().Remove("rememberCustomHeaders");
        }
        await File.WriteAllTextAsync(SettingsPath, node.ToJsonString());
        var store = new AiSettingsStore(SettingsPath, protector);
        var old = await store.LoadAsync();
        Assert.Equal("synthetic-openai-secret", old.OpenAiCompatible.ApiKey);
        Assert.Equal(AiOpenAiApiKind.ChatCompletions, old.OpenAiCompatible.OpenAiApi);
        Assert.Empty(old.OpenAiCompatible.CustomHeaders);
        await store.SaveAsync(old);
        Assert.Equal(2, System.Text.Json.Nodes.JsonNode.Parse(await File.ReadAllTextAsync(SettingsPath))!["schema"]!.GetValue<int>());
    }

    [Theory]
    [InlineData("\r", false)]
    [InlineData("\r", true)]
    [InlineData("\n", false)]
    [InlineData("\n", true)]
    [InlineData("\r\n", false)]
    [InlineData("\r\n", true)]
    public async Task MultilineProfileSaveAndReloadKeepsProtocolsAndRememberChoicesIndependent(string newline, bool rememberOpenAiHeaders)
    {
        var protector = new FakeProtector();
        var store = new AiSettingsStore(SettingsPath, protector);
        var network = new RejectNetwork();
        var vm = new AiAssistantViewModel(() => null, action => action(), store, network, network);
        var profiles = Profiles(rememberOpenAi: false, rememberAnthropic: true);
        vm.OpenAi.Load(profiles.OpenAiCompatible);
        vm.Anthropic.Load(profiles.Anthropic);
        vm.ActiveProtocolIndex = 1;
        vm.OpenAi.ApiKindIndex = 1;
        vm.OpenAi.CustomHeadersText = "Authorization: Bearer synthetic-openai-header" + newline + "X-Synthetic-Route: openai";
        vm.Anthropic.CustomHeadersText = "x-api-key: synthetic-anthropic-header" + newline + "X-Synthetic-Route: anthropic";
        vm.OpenAi.RememberCustomHeaders = rememberOpenAiHeaders;
        vm.Anthropic.RememberCustomHeaders = !rememberOpenAiHeaders;

        Assert.True(await vm.SaveSettingsAsync(), vm.Feedback);
        Assert.False(vm.SettingsDirty);
        var saved = store.Current;
        Assert.Equal(AiProtocolKind.Anthropic, saved.ActiveProtocol);
        Assert.Equal(AiOpenAiApiKind.Responses, saved.OpenAiCompatible.OpenAiApi);
        Assert.Equal(AiOpenAiApiKind.ChatCompletions, saved.Anthropic.OpenAiApi);
        Assert.Equal(profiles.OpenAiCompatible.ApiKey, saved.OpenAiCompatible.ApiKey);
        Assert.Equal(profiles.Anthropic.ApiKey, saved.Anthropic.ApiKey);
        Assert.Equal(new[] { "Bearer synthetic-openai-header", "openai" }, saved.OpenAiCompatible.CustomHeaders.Select(header => header.Value));
        Assert.Equal(new[] { "synthetic-anthropic-header", "anthropic" }, saved.Anthropic.CustomHeaders.Select(header => header.Value));
        Assert.Equal(saved.OpenAiCompatible.CustomHeaders.ToArray(), vm.OpenAi.Freeze(saved.Version).CustomHeaders.ToArray());
        Assert.Equal(saved.Anthropic.CustomHeaders.ToArray(), vm.Anthropic.Freeze(saved.Version).CustomHeaders.ToArray());
        Assert.Equal(1, protector.ProtectCalls);
        string metadata = await File.ReadAllTextAsync(SettingsPath);
        Assert.DoesNotContain("synthetic-openai-header", metadata);
        Assert.DoesNotContain("synthetic-anthropic-header", metadata);
        Assert.DoesNotContain("X-Synthetic-Route", metadata);

        var reloadedStore = new AiSettingsStore(SettingsPath, protector);
        var reloadedVm = new AiAssistantViewModel(() => null, action => action(), reloadedStore, network, network);
        await reloadedVm.LoadSettingsAsync();
        Assert.Equal(1, reloadedVm.ActiveProtocolIndex);
        Assert.Equal(1, reloadedVm.OpenAi.ApiKindIndex);
        Assert.Equal(0, reloadedVm.Anthropic.ApiKindIndex);
        Assert.Empty(reloadedVm.OpenAi.ApiKey);
        Assert.Equal(profiles.Anthropic.ApiKey, reloadedVm.Anthropic.ApiKey);
        Assert.Equal(rememberOpenAiHeaders, reloadedVm.OpenAi.RememberCustomHeaders);
        Assert.Equal(!rememberOpenAiHeaders, reloadedVm.Anthropic.RememberCustomHeaders);
        Assert.Equal(rememberOpenAiHeaders ? saved.OpenAiCompatible.CustomHeaders.ToArray() : [], reloadedVm.OpenAi.Freeze(saved.Version).CustomHeaders.ToArray());
        Assert.Equal(rememberOpenAiHeaders ? [] : saved.Anthropic.CustomHeaders.ToArray(), reloadedVm.Anthropic.Freeze(saved.Version).CustomHeaders.ToArray());
        Assert.Empty(reloadedVm.OpenAi.Models);
        Assert.Empty(reloadedVm.Anthropic.Models);
        Assert.Equal(0, network.Calls);
        await reloadedVm.ShutdownAsync();
        await vm.ShutdownAsync();
    }

    private sealed class RejectNetwork : IAiProviderFactory, IAiModelCatalogClient
    {
        public int Calls { get; private set; }
        public IAiProvider GetProvider(AiProtocolKind protocol)
        {
            Calls++;
            throw new InvalidOperationException("Settings operations must not generate model requests.");
        }
        public Task<ImmutableArray<AiModelOption>> ListAsync(AiProviderSettings settings, bool userInitiated, CancellationToken cancellationToken = default)
        {
            Calls++;
            throw new InvalidOperationException("Settings operations must not fetch models automatically.");
        }
    }

    private sealed class FakeProtector : IAiSecretProtector
    {
        // Synthetic reversible test encoding, NEVER production storage.
        public int ProtectCalls { get; private set; }
        public int UnprotectCalls { get; private set; }
        public bool Fail { get; set; }
        public byte[] Protect(byte[] plaintext)
        {
            ProtectCalls++;
            if (Fail) throw new Exception("private-body synthetic-secret");
            return plaintext.Select(b => (byte)(b ^ 0xA5)).ToArray();
        }
        public byte[] Unprotect(byte[] ciphertext)
        {
            UnprotectCalls++;
            if (Fail) throw new Exception("private-body synthetic-secret");
            return ciphertext.Select(b => (byte)(b ^ 0xA5)).ToArray();
        }
    }
}

public sealed class AiEndpointPolicyTests
{
    [Theory]
    [InlineData("https://api.openai.com/v1", false)]
    [InlineData("https://example.com/prefix", false)]
    [InlineData("http://localhost:1234/v1", true)]
    [InlineData("http://127.0.0.1:1234/v1", true)]
    [InlineData("http://[::1]:1234/v1", true)]
    public void ExplicitSecureOrLoopbackBaseIsAccepted(string endpoint, bool loopback)
    {
        var value = AiEndpointPolicy.Validate(AiProviderTests.Settings(AiProtocolKind.OpenAiCompatible) with { Endpoint = endpoint, AllowLoopbackHttp = loopback });
        Assert.True(value.IsAbsoluteUri);
    }

    [Theory]
    [InlineData("http://localhost/v1", false)]
    [InlineData("http://127.0.0.1/v1", false)]
    [InlineData("http://192.168.0.2/v1", true)]
    [InlineData("http://0.0.0.0/v1", true)]
    [InlineData("http://localhost.example.com/v1", true)]
    [InlineData("https://user:secret@example.com/v1", false)]
    [InlineData("https://user@example.com/v1", false)]
    [InlineData("https://example.com/v1?api_key=secret", false)]
    [InlineData("https://example.com/v1?", false)]
    [InlineData("https://example.com/v1#secret", false)]
    [InlineData("https://example.com/v1#", false)]
    [InlineData("file:///C:/private", true)]
    [InlineData("relative/path", false)]
    [InlineData("https://example.com/v1\r\nAuthorization: private", false)]
    public void UnsafeEndpointIsRejectedWithoutEcho(string endpoint, bool loopback)
    {
        var ex = Assert.Throws<AiProviderException>(() => AiEndpointPolicy.Validate(AiProviderTests.Settings(AiProtocolKind.OpenAiCompatible) with { Endpoint = endpoint, AllowLoopbackHttp = loopback }));
        Assert.Equal(AiProviderErrorCode.InvalidConfiguration, ex.Code);
        Assert.DoesNotContain("secret", ex.ToString());
        Assert.DoesNotContain(endpoint, ex.Message);
    }
}
