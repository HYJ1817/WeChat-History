using System.Collections.Immutable;
using System.Net;
using System.Text;
using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services.Ai;
using Xunit;

namespace NativeApp.Tests;

public sealed class AiCustomHeaderTests
{
    [Theory]
    [InlineData(AiProtocolKind.OpenAiCompatible, AiOpenAiApiKind.ChatCompletions)]
    [InlineData(AiProtocolKind.OpenAiCompatible, AiOpenAiApiKind.Responses)]
    [InlineData(AiProtocolKind.Anthropic, AiOpenAiApiKind.ChatCompletions)]
    public async Task CustomAuthAndGatewayHeadersOverrideSdkValuesExactlyOnce(AiProtocolKind protocol, AiOpenAiApiKind api)
    {
        using var handler = new AiProviderTests.FakeHandler(Response(protocol, api));
        var settings = AiProviderTests.Settings(protocol) with
        {
            OpenAiApi = api,
            CustomHeaders = [new("aUtHoRiZaTiOn", "Bearer synthetic-header-secret"), new("X-API-Key", "synthetic-other-secret"), new("X-Gateway-Route", "synthetic")],
        };
        var events = await AiProviderTests.Collect(AiProviderTests.Provider(protocol, handler), settings);
        Assert.True(events[^1].IsSuccess, events[^1].SafeMessage);
        Assert.Equal("Bearer synthetic-header-secret", handler.Headers["Authorization"]);
        Assert.Equal("synthetic-other-secret", handler.Headers["x-api-key"]);
        Assert.Equal("synthetic", handler.Headers["X-Gateway-Route"]);
        Assert.DoesNotContain("synthetic-private-key", string.Join(";", handler.Headers.Values));
        Assert.DoesNotContain("synthetic-header-secret", handler.Body!);
        Assert.DoesNotContain("synthetic-header-secret", settings.ToString());
        Assert.DoesNotContain("synthetic-other-secret", settings.CustomHeaders[1].ToString());
        Assert.Equal(1, handler.Calls);
    }

    [Theory]
    [InlineData(AiProtocolKind.OpenAiCompatible, AiOpenAiApiKind.ChatCompletions, "Authorization")]
    [InlineData(AiProtocolKind.OpenAiCompatible, AiOpenAiApiKind.Responses, "Authorization")]
    [InlineData(AiProtocolKind.Anthropic, AiOpenAiApiKind.ChatCompletions, "Authorization")]
    [InlineData(AiProtocolKind.OpenAiCompatible, AiOpenAiApiKind.ChatCompletions, "x-api-key")]
    [InlineData(AiProtocolKind.OpenAiCompatible, AiOpenAiApiKind.Responses, "x-api-key")]
    [InlineData(AiProtocolKind.Anthropic, AiOpenAiApiKind.ChatCompletions, "x-api-key")]
    public async Task HeaderOnlyExplicitAuthNeedsNoApiKeyAndNeverSendsSdkPlaceholder(AiProtocolKind protocol, AiOpenAiApiKind api, string header)
    {
        using var handler = new AiProviderTests.FakeHandler(Response(protocol, api));
        var settings = AiProviderTests.Settings(protocol) with { OpenAiApi = api, ApiKey = "", CustomHeaders = [new(header, "synthetic-header-secret")] };
        var events = await AiProviderTests.Collect(AiProviderTests.Provider(protocol, handler), settings);
        Assert.True(events[^1].IsSuccess, events[^1].SafeMessage);
        Assert.Equal("synthetic-header-secret", handler.Headers[header]);
        Assert.False(handler.Headers.ContainsKey(header == "Authorization" ? "x-api-key" : "Authorization"));
        Assert.DoesNotContain("wechat-memory-explicit", string.Join(";", handler.Headers.Values));
        Assert.Equal(1, handler.Calls);
    }

    [Theory]
    [InlineData("")]
    [InlineData(" ")]
    public async Task BlankCustomAuthOrUnrelatedHeaderCannotEnableAmbientAuthentication(string value)
    {
        foreach (var protocol in Enum.GetValues<AiProtocolKind>())
        {
            using var handler = new AiProviderTests.FakeHandler("");
            var settings = AiProviderTests.Settings(protocol) with { ApiKey = "", CustomHeaders = [new("Authorization", value), new("X-Gateway", "synthetic")] };
            var events = await AiProviderTests.Collect(AiProviderTests.Provider(protocol, handler), settings);
            Assert.Equal(AiProviderErrorCode.InvalidConfiguration, events[^1].ErrorCode);
            Assert.Equal(0, handler.Calls);
        }
    }

    public static IEnumerable<object[]> InvalidHeaders()
    {
        foreach (string name in new[] { "", "bad name", "bad:name", "nonasciié", "bad\r\nname", "Host", "Content-Type", "content-length", "Accept", "Accept-Encoding", "Connection", "TE", "Transfer-Encoding", "Trailer", "Cookie", "Set-Cookie", "Proxy-Authorization", "proxy-connection", "Forwarded", "X-Forwarded-Host", "Via", "Expect", "Upgrade", "traceparent", "tracestate", "baggage", "X-Stainless-Retry-Count", "x-ms-client-request-id", "User-Agent", "anthropic-version", "OpenAI-Beta", "x-http-method-override", "X-Real-IP", "X-Forwarded", "CF-Connecting-IP", "X-Original-URL" })
            yield return [ImmutableArray.Create(new AiRequestHeader(name, "synthetic-private-header-value"))];
        foreach (string value in new[] { "line\r\nInjected: private", "line\rInjected: private", "line\nInjected: private", "tab\tprivate", "null\0private", "del\u007fprivate", "nonasciié", new string('x', 8193) })
            yield return [ImmutableArray.Create(new AiRequestHeader("X-Synthetic", value))];
        yield return [ImmutableArray.Create(new AiRequestHeader(new string('x', 129), "value"))];
        yield return [ImmutableArray.Create(new AiRequestHeader("X-Duplicate", "first"), new AiRequestHeader("x-duplicate", "second"))];
        yield return [Enumerable.Range(0, 33).Select(i => new AiRequestHeader("X-" + i, "value")).ToImmutableArray()];
        yield return [Enumerable.Range(0, 4).Select(i => new AiRequestHeader("X-" + i, new string('x', 8192))).ToImmutableArray()];
        yield return [ImmutableArray.Create((AiRequestHeader)null!)];
        yield return [ImmutableArray.Create(new AiRequestHeader("X-Null", null!))];
    }

    [Theory]
    [MemberData(nameof(InvalidHeaders))]
    public async Task InvalidHeaderSetsFailBeforeAnySdkTransportSend(ImmutableArray<AiRequestHeader> headers)
    {
        foreach (var (protocol, api) in new[] { (AiProtocolKind.OpenAiCompatible, AiOpenAiApiKind.ChatCompletions), (AiProtocolKind.OpenAiCompatible, AiOpenAiApiKind.Responses), (AiProtocolKind.Anthropic, AiOpenAiApiKind.ChatCompletions) })
        {
            using var handler = new AiProviderTests.FakeHandler("");
            var events = await AiProviderTests.Collect(AiProviderTests.Provider(protocol, handler), AiProviderTests.Settings(protocol) with { OpenAiApi = api, CustomHeaders = headers });
            Assert.Equal(AiProviderErrorCode.InvalidConfiguration, events[^1].ErrorCode);
            Assert.DoesNotContain("private", events[^1].SafeMessage);
            Assert.Equal(0, handler.Calls);
        }
    }

    [Fact]
    public void HeaderLimitsUseAsciiWireBytesAndAllowAllRfcTokenCharactersAndSpaces()
    {
        string token = "X-!#$%&'*+-.^_`|~09Az";
        AiRequestHeaderPolicy.Validate([new(token, "  printable ASCII ~!  "), new(new string('a', 128), "")]);
        AiRequestHeaderPolicy.Validate(Enumerable.Range(0, 32).Select(i => new AiRequestHeader("X-" + i, "")).ToImmutableArray());
        // Four 8192-byte lines, including name + colon/space + CRLF, are precisely 32KiB.
        var exact = Enumerable.Range(0, 4).Select(i => new AiRequestHeader("X-" + i, new string('v', 8185))).ToImmutableArray();
        AiRequestHeaderPolicy.Validate(exact);
        Assert.Throws<AiProviderException>(() => AiRequestHeaderPolicy.Validate(exact.SetItem(0, exact[0] with { Value = exact[0].Value + "v" })));
        AiRequestHeaderPolicy.Validate(default);
        AiRequestHeaderPolicy.Validate([]);
    }

    [Fact]
    public void ApplyValidatesWholeSetBeforeMutationAndPreservesUnrelatedSdkHeaders()
    {
        using var request = new HttpRequestMessage(HttpMethod.Post, "https://synthetic.example/v1/responses");
        request.Headers.TryAddWithoutValidation("Authorization", "Bearer sdk");
        request.Headers.TryAddWithoutValidation("X-Sdk-Keep", "keep");
        Assert.Throws<AiProviderException>(() => AiRequestHeaderPolicy.Apply(request, [new("Authorization", "replacement"), new("Host", "private")]));
        Assert.Equal("Bearer sdk", Assert.Single(request.Headers.GetValues("Authorization")));
        AiRequestHeaderPolicy.Apply(request, [new("authorization", "replacement"), new("X-Gateway", "value")]);
        Assert.Equal("replacement", Assert.Single(request.Headers.GetValues("Authorization")));
        Assert.Equal("keep", Assert.Single(request.Headers.GetValues("X-Sdk-Keep")));
        Assert.Equal("value", Assert.Single(request.Headers.GetValues("X-Gateway")));
    }

    [Fact]
    public void EndpointPolicyValidatesApiEnumAndHeadersAndCanOmitOnlyModelForCatalog()
    {
        var settings = AiResponsesProviderTests.Settings;
        Assert.Throws<AiProviderException>(() => AiEndpointPolicy.Validate(settings with { OpenAiApi = (AiOpenAiApiKind)900 }));
        Assert.Throws<AiProviderException>(() => AiEndpointPolicy.Validate(AiProviderTests.Settings(AiProtocolKind.Anthropic) with { OpenAiApi = AiOpenAiApiKind.Responses }));
        Assert.Throws<AiProviderException>(() => AiEndpointPolicy.Validate(settings with { Model = "" }));
        Assert.Equal(new Uri(settings.Endpoint), AiEndpointPolicy.Validate(settings with { Model = "" }, requireModel: false));
        Assert.Equal(new Uri(settings.Endpoint), AiEndpointPolicy.Validate(settings with { Model = null! }, requireModel: false));
        Assert.Throws<AiProviderException>(() => AiEndpointPolicy.Validate(settings with { Model = "", ApiKey = "" }, requireModel: false));
        AiEndpointPolicy.Validate(settings with { Model = "", ApiKey = "", CustomHeaders = [new("Authorization", "synthetic")] }, requireModel: false);
        Assert.Throws<AiProviderException>(() => AiEndpointPolicy.Validate(settings with { CustomHeaders = [new("Host", "private")] }, requireCredentials: false, requireModel: false));
    }

    [Fact]
    public async Task JsonCatalogSeamUsesExactGetAndCustomHeadersAndAcceptsCharset()
    {
        var expected = new Uri("https://synthetic.example/v1/models?after_id=synthetic");
        using var fake = new CatalogHandler("{\"data\":[]}");
        using var http = new HttpClient(new AiHttpSecurityHandler(expected, null, fake, [new("Authorization", "synthetic-secret"), new("X-Gateway", "route")], HttpMethod.Get));
        using var response = await http.GetAsync(expected);
        Assert.Equal("{\"data\":[]}", await response.Content.ReadAsStringAsync());
        Assert.Equal("synthetic-secret", fake.Headers["Authorization"]);
        Assert.Equal("route", fake.Headers["X-Gateway"]);
        Assert.Equal(1, fake.Calls);
    }

    [Theory]
    [InlineData("POST", "https://synthetic.example/v1/models")]
    [InlineData("GET", "https://other.example/v1/models")]
    [InlineData("GET", "https://synthetic.example/v1/models?extra=1")]
    [InlineData("GET", "https://synthetic.example/v1/models#fragment")]
    [InlineData("GET", "https://synthetic.example/v1/Models")]
    public async Task CatalogSeamRejectsMethodOrUriDriftBeforeSend(string method, string target)
    {
        using var fake = new CatalogHandler("{}");
        using var http = new HttpClient(new AiHttpSecurityHandler(new("https://synthetic.example/v1/models"), null, fake, method: HttpMethod.Get));
        var error = await Assert.ThrowsAsync<AiProviderException>(() => http.SendAsync(new HttpRequestMessage(new(method), target)));
        Assert.Equal(AiProviderErrorCode.InvalidConfiguration, error.Code);
        Assert.Equal(0, fake.Calls);
    }

    [Theory]
    [InlineData(200)]
    [InlineData(401)]
    [InlineData(500)]
    public async Task JsonCatalogSuccessAndErrorBodiesAreBoundedTo256KiB(int status)
    {
        var uri = new Uri("https://synthetic.example/v1/models");
        using var fake = new CatalogHandler(new string('x', 256 * 1024 + 1), status);
        using var http = new HttpClient(new AiHttpSecurityHandler(uri, null, fake, method: HttpMethod.Get));
        var error = await Assert.ThrowsAsync<AiProviderException>(() => http.GetAsync(uri));
        Assert.Equal(AiProviderErrorCode.ResponseTooLarge, error.Code);
        Assert.Equal(1, fake.Calls);
    }

    [Theory]
    [InlineData(307, "application/json")]
    [InlineData(200, "text/html")]
    [InlineData(200, "text/event-stream")]
    public async Task JsonCatalogSeamRejectsRedirectsAndUnexpectedSuccessMediaTypes(int status, string mediaType)
    {
        var uri = new Uri("https://synthetic.example/v1/models");
        using var fake = new CatalogHandler("{}", status, mediaType);
        using var http = new HttpClient(new AiHttpSecurityHandler(uri, null, fake, method: HttpMethod.Get));
        Assert.Equal(AiProviderErrorCode.ProtocolError, (await Assert.ThrowsAsync<AiProviderException>(() => http.GetAsync(uri))).Code);
        Assert.Equal(1, fake.Calls);
    }

    private static string Response(AiProtocolKind protocol, AiOpenAiApiKind api) => protocol == AiProtocolKind.Anthropic ? AiProviderTests.Anthropic() :
        api == AiOpenAiApiKind.Responses ? AiResponsesProviderTests.Fixture() : AiProviderTests.OpenAi();
    private sealed class CatalogHandler(string body, int status = 200, string mediaType = "application/json") : HttpMessageHandler
    {
        public int Calls { get; private set; }
        public Dictionary<string, string> Headers { get; } = new(StringComparer.OrdinalIgnoreCase);
        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken ct)
        {
            Calls++;
            foreach (var header in request.Headers) Headers[header.Key] = string.Join(",", header.Value);
            var response = new HttpResponseMessage((HttpStatusCode)status) { Content = new ByteArrayContent(Encoding.UTF8.GetBytes(body)) };
            response.Content.Headers.ContentType = new(mediaType) { CharSet = "utf-8" };
            if (status is >= 300 and < 400) response.Headers.Location = new("https://other.example/steal");
            return Task.FromResult(response);
        }
    }
}
