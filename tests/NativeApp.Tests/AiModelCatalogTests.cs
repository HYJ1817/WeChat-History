using System.Collections.Immutable;
using System.Net;
using System.Text;
using System.Text.Json;
using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services.Ai;
using WechatMemory.NativeApp.ViewModels;
using Xunit;

namespace NativeApp.Tests;

public sealed class AiModelCatalogTests
{
    private static AiProviderSettings Settings(AiProtocolKind protocol) => AiProviderTests.Settings(protocol) with
    { Model = "", CustomHeaders = [new("X-Synthetic", "synthetic-header-value")] };
    private static string Models(bool anthropic = false, bool more = false, params string[] ids) => JsonSerializer.Serialize(anthropic ? (object)new
    {
        data = ids.Select(id => new { id, type = "model", display_name = id, created_at = "2026-01-01T00:00:00Z" }),
        has_more = more, first_id = ids.FirstOrDefault(), last_id = ids.LastOrDefault(),
    } : new { @object = "list", data = ids.Select(id => new { id, @object = "model", created = 1767225600, owned_by = "synthetic" }) });

    [Theory]
    [InlineData(AiProtocolKind.OpenAiCompatible)]
    [InlineData(AiProtocolKind.Anthropic)]
    public async Task ExplicitFetchWithoutModelSendsOnlyMetadataGetAndHeaders(AiProtocolKind protocol)
    {
        using var handler = new JsonHandler(_ => Models(protocol == AiProtocolKind.Anthropic, false, "z-model", "a-model", "a-model"));
        var client = new AiModelCatalogClient(handler);
        var ex = await Assert.ThrowsAsync<AiProviderException>(() => client.ListAsync(Settings(protocol), false));
        Assert.Equal(AiProviderErrorCode.ConsentRequired, ex.Code); Assert.Equal(0, handler.Calls);
        var models = await client.ListAsync(Settings(protocol), true);
        Assert.Equal(new[] { "a-model", "z-model" }, models.Select(m => m.Id));
        Assert.Equal(1, handler.Calls); Assert.Equal(HttpMethod.Get, handler.Method);
        Assert.Empty(handler.Body); Assert.Equal("synthetic-header-value", handler.CustomHeader);
        Assert.Equal(new Uri(Settings(protocol).Endpoint).AbsolutePath.TrimEnd('/') + (protocol == AiProtocolKind.Anthropic ? "/v1/models" : "/models"), handler.Uri!.AbsolutePath);
        Assert.Equal(protocol == AiProtocolKind.Anthropic ? "?limit=100" : "", handler.Uri.Query);
        Assert.True(handler.AuthPresent);
    }

    [Fact]
    public async Task AnthropicPaginationIsBoundedSameHostAndDeduplicates()
    {
        using var handler = new JsonHandler(call => call == 1 ? Models(true, true, "a-model") : Models(true, false, "a-model", "b-model"));
        var models = await new AiModelCatalogClient(handler).ListAsync(Settings(AiProtocolKind.Anthropic), true);
        Assert.Equal(2, models.Length); Assert.Equal(2, handler.Calls);
        Assert.Contains("after_id=a-model", handler.Uri!.Query);
        Assert.All(handler.Uris, uri => Assert.Equal(new Uri(Settings(AiProtocolKind.Anthropic).Endpoint).Host, uri.Host));
    }

    [Fact]
    public async Task RepeatedPaginationCursorNeverReturnsPartialSuccess()
    {
        using var handler = new JsonHandler(_ => Models(true, true, "a-model"));
        var ex = await Assert.ThrowsAsync<AiProviderException>(() => new AiModelCatalogClient(handler).ListAsync(Settings(AiProtocolKind.Anthropic), true));
        Assert.Equal(AiProviderErrorCode.ProtocolError, ex.Code); Assert.Equal(2, handler.Calls);
    }

    [Theory]
    [InlineData(401, AiProviderErrorCode.Authentication)]
    [InlineData(403, AiProviderErrorCode.PermissionDenied)]
    [InlineData(429, AiProviderErrorCode.RateLimited)]
    [InlineData(500, AiProviderErrorCode.ServiceUnavailable)]
    [InlineData(302, AiProviderErrorCode.ProtocolError)]
    public async Task ErrorsAreSafeWithoutRetriesOrFollowingRedirects(int status, AiProviderErrorCode code)
    {
        using var handler = new JsonHandler(_ => "{\"error\":\"private-synthetic-secret\"}", status);
        var ex = await Assert.ThrowsAsync<AiProviderException>(() => new AiModelCatalogClient(handler).ListAsync(Settings(AiProtocolKind.OpenAiCompatible), true));
        Assert.Equal(code, ex.Code); Assert.Equal(1, handler.Calls);
        Assert.Null(ex.InnerException); Assert.DoesNotContain("private-synthetic", ex.ToString());
    }

    [Theory]
    [InlineData("malformed")]
    [InlineData("oversized")]
    [InlineData("too-many")]
    [InlineData("unsafe-id")]
    public async Task InvalidOrOverBudgetCatalogIsRejectedWithoutPartialList(string mode)
    {
        string body = mode switch
        {
            "malformed" => "{private-synthetic-secret",
            "oversized" => new string('x', 256 * 1024 + 1),
            "too-many" => Models(false, false, Enumerable.Range(0, 1001).Select(i => "m-" + i).ToArray()),
            _ => Models(false, false, "unsafe\nmodel"),
        };
        using var handler = new JsonHandler(_ => body);
        var ex = await Assert.ThrowsAsync<AiProviderException>(() => new AiModelCatalogClient(handler).ListAsync(Settings(AiProtocolKind.OpenAiCompatible), true));
        Assert.True(ex.Code is AiProviderErrorCode.ProtocolError or AiProviderErrorCode.ResponseTooLarge);
        Assert.Equal(1, handler.Calls); Assert.DoesNotContain("private-synthetic", ex.ToString());
    }

    [Fact]
    public async Task CancellationIsExplicitAndNoRequestsAreIssued()
    {
        using var handler = new JsonHandler(_ => Models());
        using var cts = new CancellationTokenSource(); cts.Cancel();
        var ex = await Assert.ThrowsAsync<AiProviderException>(() => new AiModelCatalogClient(handler).ListAsync(Settings(AiProtocolKind.OpenAiCompatible), true, cts.Token));
        Assert.Equal(AiProviderErrorCode.Cancelled, ex.Code); Assert.Equal(0, handler.Calls);
    }

    [Theory]
    [InlineData(AiProtocolKind.OpenAiCompatible)]
    [InlineData(AiProtocolKind.Anthropic)]
    public async Task CustomAuthenticationIsExplicitAndNoPlaceholderLeavesTransport(AiProtocolKind protocol)
    {
        using var handler = new JsonHandler(_ => Models(protocol == AiProtocolKind.Anthropic, false, "synthetic-model"));
        var settings = Settings(protocol) with { ApiKey = "", CustomHeaders = [new("x-api-key", "synthetic-only-auth")] };
        Assert.Single(await new AiModelCatalogClient(handler).ListAsync(settings, true));
        Assert.True(handler.AuthPresent); Assert.False(handler.AuthPlaceholder);
    }

    private sealed class JsonHandler(Func<int, string> body, int status = 200) : HttpMessageHandler
    {
        public int Calls { get; private set; }
        public HttpMethod? Method { get; private set; }
        public Uri? Uri { get; private set; }
        public List<Uri> Uris { get; } = [];
        public string Body { get; private set; } = "";
        public string? CustomHeader { get; private set; }
        public bool AuthPresent { get; private set; }
        public bool AuthPlaceholder { get; private set; }
        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken ct)
        {
            Calls++; Method = request.Method; Uri = request.RequestUri; Uris.Add(Uri!);
            Body = request.Content is null ? "" : await request.Content.ReadAsStringAsync(ct);
            CustomHeader = request.Headers.TryGetValues("X-Synthetic", out var values) ? values.Single() : null;
            AuthPresent = request.Headers.Contains("Authorization") || request.Headers.Contains("x-api-key");
            AuthPlaceholder = request.Headers.Any(h => h.Value.Any(v => v.Contains("wechat-memory-explicit-custom-header-auth", StringComparison.Ordinal)));
            var response = new HttpResponseMessage((HttpStatusCode)status) { Content = new StringContent(body(Calls), Encoding.UTF8, "application/json") };
            if (status == 302) response.Headers.Location = new Uri("https://redirect.invalid/private");
            return response;
        }
    }
}

public sealed class AiSettingsEditorExtensionTests
{
    [Fact]
    public void EditingAndLoadingDoesNotFetchModelsOrInventSelection()
    {
        var editor = new AiProfileEditor(AiProtocolKind.OpenAiCompatible);
        editor.Load(AiProviderTests.Settings(AiProtocolKind.OpenAiCompatible) with { Model = "", OpenAiApi = AiOpenAiApiKind.Responses, CustomHeaders = [new("X-Synthetic", "synthetic-value")] });
        Assert.Empty(editor.Model); Assert.Empty(editor.Models); Assert.Equal(1, editor.ApiKindIndex);
        var frozen = editor.Freeze(1);
        Assert.Equal(AiOpenAiApiKind.Responses, frozen.OpenAiApi); Assert.Single(frozen.CustomHeaders);
        Assert.Equal("synthetic-value", frozen.CustomHeaders[0].Value);
        Assert.DoesNotContain("synthetic-value", editor.ToString());
    }

    [Fact]
    public async Task ViewModelFetchIsExplicitAndLateCatalogCannotOverwriteEditedProfile()
    {
        var catalog = new DeferredCatalog();
        var store = new MemoryStore();
        var vm = new AiAssistantViewModel(() => null, action => action(), store, new RejectProviderFactory(), catalog);
        Assert.Equal(0, catalog.Calls);
        await vm.FetchModelsAsync(vm.OpenAi, false); Assert.Equal(0, catalog.Calls);
        var fetch = vm.FetchModelsAsync(vm.OpenAi, true);
        Assert.Equal(1, catalog.Calls); Assert.True(vm.IsWorking);
        vm.OpenAi.Endpoint = "https://changed.invalid/v1";
        catalog.Response.TrySetResult([new("old-server-model", "old")]);
        await fetch;
        Assert.Empty(vm.OpenAi.Models); Assert.Equal("", vm.OpenAi.Model);
        Assert.True(vm.SettingsDirty); Assert.False(vm.IsWorking);
        await vm.ShutdownAsync();
    }

    [Fact]
    public async Task ViewModelCatalogDoesNotAutomaticallySelectModelOrSaveProfile()
    {
        var catalog = new DeferredCatalog();
        var store = new MemoryStore();
        var vm = new AiAssistantViewModel(() => null, action => action(), store, new RejectProviderFactory(), catalog);
        var fetch = vm.FetchModelsAsync(vm.OpenAi, true);
        catalog.Response.TrySetResult([new("synthetic-id", "synthetic")]); await fetch;
        Assert.Single(vm.OpenAi.Models); Assert.Empty(vm.OpenAi.Model);
        Assert.Equal(0, store.Saves); Assert.False(vm.SettingsDirty);
        await vm.ShutdownAsync();
    }

    private sealed class DeferredCatalog : IAiModelCatalogClient
    {
        public int Calls { get; private set; }
        public TaskCompletionSource<ImmutableArray<AiModelOption>> Response { get; } = new(TaskCreationOptions.RunContinuationsAsynchronously);
        public Task<ImmutableArray<AiModelOption>> ListAsync(AiProviderSettings settings, bool userInitiated, CancellationToken cancellationToken = default) { Calls++; return Response.Task; }
    }
    private sealed class MemoryStore : IAiSettingsStore
    {
        public int Saves { get; private set; }
        public AiSettingsSnapshot Current => AiSettingsSnapshot.Empty;
        public Task<AiSettingsSnapshot> LoadAsync(CancellationToken cancellationToken = default) => Task.FromResult(Current);
        public Task<AiSettingsSnapshot> SaveAsync(AiSettingsSnapshot settings, CancellationToken cancellationToken = default) { Saves++; return Task.FromResult(settings); }
    }
    private sealed class RejectProviderFactory : IAiProviderFactory
    {
        public IAiProvider GetProvider(AiProtocolKind protocol) => throw new InvalidOperationException("model listing must not generate");
    }

    [Theory]
    [InlineData(AiProtocolKind.OpenAiCompatible, "\r")]
    [InlineData(AiProtocolKind.OpenAiCompatible, "\n")]
    [InlineData(AiProtocolKind.OpenAiCompatible, "\r\n")]
    [InlineData(AiProtocolKind.Anthropic, "\r")]
    [InlineData(AiProtocolKind.Anthropic, "\n")]
    [InlineData(AiProtocolKind.Anthropic, "\r\n")]
    public void WinUiNewlinesSeparateHeadersAndRoundTripThroughEditor(AiProtocolKind protocol, string newline)
    {
        var editor = new AiProfileEditor(protocol);
        editor.Load(AiProviderTests.Settings(protocol));
        editor.CustomHeadersText = "X-Test: value" + newline + "Injected: value";
        var frozen = editor.Freeze(1);
        Assert.Equal(new[] { new AiRequestHeader("X-Test", "value"), new AiRequestHeader("Injected", "value") }, frozen.CustomHeaders.ToArray());
        Assert.All(frozen.CustomHeaders, header => Assert.DoesNotContain(header.Value, character => character is '\r' or '\n'));
        editor.Load(frozen);
        Assert.Equal(frozen.CustomHeaders.ToArray(), editor.Freeze(2).CustomHeaders.ToArray());
    }

    [Fact]
    public void MixedWinUiNewlinesAreDelimitersButDoNotBypassHeaderValidation()
    {
        var editor = new AiProfileEditor(AiProtocolKind.OpenAiCompatible);
        editor.Load(AiProviderTests.Settings(AiProtocolKind.OpenAiCompatible));
        editor.CustomHeadersText = "\r\nX-First: one\rX-Second: two\nX-Third: three\r\n";
        Assert.Equal(new[] { "one", "two", "three" }, editor.Freeze(1).CustomHeaders.Select(header => header.Value));
        editor.CustomHeadersText = "X-Test: value\rHost: other.invalid";
        Assert.Throws<AiProviderException>(() => editor.Freeze(1));
        editor.CustomHeadersText = "X-Test: value\rX-Test: duplicate";
        Assert.Throws<AiProviderException>(() => editor.Freeze(1));
    }

    [Theory]
    [InlineData("X-Test: value\nX-Test: duplicate")]
    [InlineData("bad-line")]
    [InlineData("Host: other.invalid")]
    [InlineData("X-Test: value\rmalformed-continuation")]
    [InlineData("X-Test: value\t")]
    public void MalformedOrUnsafeHeaderEditorDoesNotSave(string value)
    {
        var editor = new AiProfileEditor(AiProtocolKind.OpenAiCompatible);
        editor.Load(AiProviderTests.Settings(AiProtocolKind.OpenAiCompatible));
        editor.CustomHeadersText = value;
        Assert.Throws<AiProviderException>(() => editor.Freeze(1));
    }
}
