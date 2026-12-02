using System.Net;
using System.Text;
using System.Text.Json;
using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services.Ai;
using Xunit;

namespace NativeApp.Tests;

public sealed class AiProviderTests
{
    internal static AiProviderSettings Settings(AiProtocolKind protocol) => new(protocol,
        protocol == AiProtocolKind.Anthropic ? "https://synthetic.example/native" : "https://synthetic.example/compatible/v1",
        "synthetic-model", "synthetic-private-key");
    private static readonly AiProviderRequest Request = new("Synthetic system instruction.", "Synthetic user text.", 128);
    internal static IAiProvider Provider(AiProtocolKind kind, HttpMessageHandler handler) => kind == AiProtocolKind.Anthropic
        ? new AnthropicProvider(handler) : new OpenAiCompatibleProvider(handler);
    internal static async Task<List<AiProviderEvent>> Collect(IAiProvider provider, AiProviderSettings? settings = null,
        CancellationToken token = default)
    {
        var result = new List<AiProviderEvent>();
        await foreach (var item in provider.StreamAsync(settings ?? Settings(provider.Protocol), Request, token)) result.Add(item);
        Assert.Single(result, e => e.Kind == AiProviderEventKind.Finished);
        Assert.Equal(AiProviderEventKind.Finished, result[^1].Kind);
        return result;
    }

    [Theory]
    [InlineData(AiProtocolKind.OpenAiCompatible)]
    [InlineData(AiProtocolKind.Anthropic)]
    public async Task NativeSdkBuildsExplicitTextRequestAndStreams(AiProtocolKind kind)
    {
        using var handler = new FakeHandler(kind == AiProtocolKind.Anthropic ? Anthropic() : OpenAi());
        var items = await Collect(Provider(kind, handler));
        Assert.Equal("合成 OK", string.Concat(items.Where(x => x.Kind == AiProviderEventKind.TextDelta).Select(x => x.Text)));
        Assert.True(items[^1].IsSuccess, items[^1].SafeMessage);
        Assert.Equal(new AiTokenUsage(8, 2), items[^1].Usage);
        Assert.Equal(1, handler.Calls);
        Assert.Equal(kind == AiProtocolKind.Anthropic ? "https://synthetic.example/native/v1/messages" : "https://synthetic.example/compatible/v1/chat/completions", handler.LastUri);
        Assert.Equal("Bearer synthetic-private-key", handler.Headers["Authorization"]);
        using var body = JsonDocument.Parse(handler.Body!);
        Assert.Equal("synthetic-model", body.RootElement.GetProperty("model").GetString());
        Assert.True(body.RootElement.GetProperty("stream").GetBoolean());
        var messages = body.RootElement.GetProperty("messages");
        Assert.Equal(kind == AiProtocolKind.Anthropic ? 1 : 2, messages.GetArrayLength());
        Assert.DoesNotContain("tools", handler.Body!);
        Assert.DoesNotContain("fallback", handler.Body!);
        Assert.DoesNotContain("synthetic-private-key", handler.Body!);
        if (kind == AiProtocolKind.Anthropic)
        {
            Assert.Equal(128, body.RootElement.GetProperty("max_tokens").GetInt32());
            Assert.True(handler.Headers.ContainsKey("anthropic-version"));
        }
        else
        {
            Assert.Equal(128, body.RootElement.GetProperty("max_completion_tokens").GetInt32());
            Assert.True(body.RootElement.TryGetProperty("store", out var store));
            Assert.False(store.GetBoolean());
        }
    }

    [Fact]
    public async Task OpenAiEmptyChoicesUsageTailAndEmptyDeltaAreValid()
    {
        using var handler = new FakeHandler(OpenAiChunk(new { role = "assistant" }) + OpenAiChunk(new { }) + OpenAi());
        var items = await Collect(Provider(AiProtocolKind.OpenAiCompatible, handler));
        Assert.True(items[^1].IsSuccess);
        Assert.Equal(new AiTokenUsage(8, 2), items[^1].Usage);
    }

    [Fact]
    public async Task OpenAiMissingUsageIsUnknownNotZero()
    {
        using var handler = new FakeHandler(OpenAi(usage: false));
        var items = await Collect(Provider(AiProtocolKind.OpenAiCompatible, handler));
        Assert.True(items[^1].IsSuccess);
        Assert.Null(items[^1].Usage);
    }

    [Theory]
    [InlineData("length", AiProviderFinishReason.OutputLimit)]
    [InlineData("content_filter", AiProviderFinishReason.Refused)]
    [InlineData("tool_calls", AiProviderFinishReason.UnsupportedContent)]
    [InlineData("future_stop", AiProviderFinishReason.Error)]
    public async Task OpenAiNonSuccessFinishIsNeverCompleted(string finish, AiProviderFinishReason expected)
    {
        using var handler = new FakeHandler(OpenAi(finish));
        var items = await Collect(Provider(AiProtocolKind.OpenAiCompatible, handler));
        Assert.Equal(expected, items[^1].FinishReason);
        Assert.False(items[^1].IsSuccess);
    }

    [Fact]
    public async Task OpenAiRefusalEvenWithStopIsRefused()
    {
        using var handler = new FakeHandler(OpenAiChunk(new { refusal = "Synthetic refusal" }) + OpenAi());
        var items = await Collect(Provider(AiProtocolKind.OpenAiCompatible, handler));
        Assert.Equal(AiProviderFinishReason.Refused, items[^1].FinishReason);
    }

    [Theory]
    [InlineData(false, false)]
    [InlineData(true, false)]
    [InlineData(false, true)]
    public async Task OpenAiNeedsBothLegalFinishAndDone(bool finish, bool done)
    {
        string stream = OpenAiChunk(new { content = "draft" }) + (finish ? OpenAiChunk(new { }, "stop") : "") + (done ? "data: [DONE]\n\n" : "");
        using var handler = new FakeHandler(stream);
        var items = await Collect(Provider(AiProtocolKind.OpenAiCompatible, handler));
        Assert.Equal(AiProviderFinishReason.Interrupted, items[^1].FinishReason);
    }

    [Fact]
    public async Task OpenAiOnlyEmptyChoicesCannotComplete()
    {
        using var handler = new FakeHandler("data: {\"choices\":[],\"usage\":{\"prompt_tokens\":8,\"completion_tokens\":2,\"total_tokens\":10}}\n\ndata: [DONE]\n\n");
        var items = await Collect(Provider(AiProtocolKind.OpenAiCompatible, handler));
        Assert.False(items[^1].IsSuccess);
    }

    [Theory]
    [InlineData("audio")]
    [InlineData("tool_calls")]
    [InlineData("function_call")]
    [InlineData("future_content")]
    public async Task OpenAiNonTextAndUnknownDeltaCannotBecomeTextSuccess(string field)
    {
        using var handler = new FakeHandler(OpenAiChunk(new Dictionary<string, object> { [field] = new { value = "private" } }) + OpenAi());
        var items = await Collect(Provider(AiProtocolKind.OpenAiCompatible, handler));
        Assert.Equal(AiProviderFinishReason.UnsupportedContent, items[^1].FinishReason);
    }

    [Theory]
    [InlineData("max_tokens", AiProviderFinishReason.OutputLimit)]
    [InlineData("refusal", AiProviderFinishReason.Refused)]
    [InlineData("tool_use", AiProviderFinishReason.UnsupportedContent)]
    [InlineData("pause_turn", AiProviderFinishReason.UnsupportedContent)]
    [InlineData("future_stop", AiProviderFinishReason.UnsupportedContent)]
    public async Task AnthropicStopReasonMustBeSupported(string finish, AiProviderFinishReason expected)
    {
        using var handler = new FakeHandler(Anthropic(finish));
        var items = await Collect(Provider(AiProtocolKind.Anthropic, handler));
        Assert.Equal(expected, items[^1].FinishReason);
    }

    [Fact]
    public async Task AnthropicPingAndThinkingAreNotExposedAsText()
    {
        string thinking = Event("content_block_start", new { index = 0, content_block = new { type = "thinking", thinking = "", signature = "" } }) +
            Event("content_block_delta", new { index = 0, delta = new { type = "thinking_delta", thinking = "private reasoning" } }) +
            Event("content_block_delta", new { index = 0, delta = new { type = "signature_delta", signature = "synthetic" } }) +
            Event("content_block_stop", new { index = 0 });
        using var handler = new FakeHandler(AnthropicStart() + Event("ping", new { }) + thinking + AnthropicBody(index: 1) + AnthropicEnd());
        var items = await Collect(Provider(AiProtocolKind.Anthropic, handler));
        Assert.True(items[^1].IsSuccess, items[^1].SafeMessage);
        Assert.DoesNotContain("private reasoning", string.Concat(items.Select(i => i.Text)));
    }

    [Theory]
    [InlineData("tool_use")]
    [InlineData("future_nontext")]
    public async Task AnthropicNonTextCannotComplete(string type)
    {
        using var handler = new FakeHandler(AnthropicStart() + Event("content_block_start", new { index = 0, content_block = new { type, id = "tool", name = "synthetic", input = new { } } }) + AnthropicEnd());
        var items = await Collect(Provider(AiProtocolKind.Anthropic, handler));
        Assert.False(items[^1].IsSuccess);
        Assert.True(items[^1].ErrorCode is AiProviderErrorCode.UnsupportedContent or AiProviderErrorCode.ProtocolError);
    }

    [Theory]
    [InlineData(0)]
    [InlineData(1)]
    [InlineData(2)]
    public async Task AnthropicConnectionOrPartialEndingIsNotSuccess(int stage)
    {
        string stream = AnthropicStart() + (stage > 0 ? AnthropicBody() : "") +
            (stage > 1 ? Event("message_delta", new { delta = new { stop_reason = "end_turn", stop_sequence = (string?)null }, usage = new { output_tokens = 2 } }) : "");
        using var handler = new FakeHandler(stream);
        var items = await Collect(Provider(AiProtocolKind.Anthropic, handler));
        Assert.Equal(AiProviderFinishReason.Interrupted, items[^1].FinishReason);
    }

    [Fact]
    public async Task AnthropicMissingBlockStopOrMessageDeltaIsProtocolFailure()
    {
        using var handler = new FakeHandler(AnthropicStart() + Event("content_block_start", new { index = 0, content_block = new { type = "text", text = "draft" } }) + AnthropicEnd());
        var items = await Collect(Provider(AiProtocolKind.Anthropic, handler));
        Assert.Equal(AiProviderErrorCode.ProtocolError, items[^1].ErrorCode);
    }

    [Theory]
    [InlineData(AiProtocolKind.OpenAiCompatible)]
    [InlineData(AiProtocolKind.Anthropic)]
    public async Task InBandErrorIsSafeAndNeverRetried(AiProtocolKind kind)
    {
        string error = Event("error", new { error = new { type = "rate_limit_error", message = "private-body synthetic-private-key" } });
        using var handler = new FakeHandler((kind == AiProtocolKind.Anthropic ? AnthropicStart() : OpenAiChunk(new { content = "draft" })) + error);
        var items = await Collect(Provider(kind, handler));
        Assert.Equal(AiProviderErrorCode.RateLimited, items[^1].ErrorCode);
        Assert.DoesNotContain("private", items[^1].SafeMessage);
        Assert.DoesNotContain("private", items[^1].ToString());
        Assert.Equal(1, handler.Calls);
    }

    [Theory]
    [InlineData(AiProtocolKind.OpenAiCompatible, 401, AiProviderErrorCode.Authentication)]
    [InlineData(AiProtocolKind.Anthropic, 401, AiProviderErrorCode.Authentication)]
    [InlineData(AiProtocolKind.OpenAiCompatible, 403, AiProviderErrorCode.PermissionDenied)]
    [InlineData(AiProtocolKind.Anthropic, 403, AiProviderErrorCode.PermissionDenied)]
    [InlineData(AiProtocolKind.OpenAiCompatible, 400, AiProviderErrorCode.InvalidRequest)]
    [InlineData(AiProtocolKind.Anthropic, 400, AiProviderErrorCode.InvalidRequest)]
    [InlineData(AiProtocolKind.OpenAiCompatible, 408, AiProviderErrorCode.Timeout)]
    [InlineData(AiProtocolKind.Anthropic, 408, AiProviderErrorCode.Timeout)]
    [InlineData(AiProtocolKind.OpenAiCompatible, 409, AiProviderErrorCode.InvalidRequest)]
    [InlineData(AiProtocolKind.Anthropic, 409, AiProviderErrorCode.InvalidRequest)]
    [InlineData(AiProtocolKind.OpenAiCompatible, 429, AiProviderErrorCode.RateLimited)]
    [InlineData(AiProtocolKind.Anthropic, 429, AiProviderErrorCode.RateLimited)]
    [InlineData(AiProtocolKind.OpenAiCompatible, 503, AiProviderErrorCode.ServiceUnavailable)]
    [InlineData(AiProtocolKind.Anthropic, 503, AiProviderErrorCode.ServiceUnavailable)]
    public async Task HttpErrorsUseSafeFixedMappingWithZeroSdkRetries(AiProtocolKind kind, int status, AiProviderErrorCode expected)
    {
        using var handler = new FakeHandler("{\"error\":{\"type\":\"api_error\",\"message\":\"private-body synthetic-private-key\"}}", status);
        var items = await Collect(Provider(kind, handler));
        Assert.Equal(expected, items[^1].ErrorCode);
        Assert.Equal(1, handler.Calls);
        Assert.DoesNotContain("private", items[^1].SafeMessage);
        Assert.DoesNotContain("private", items[^1].ToString());
    }

    [Theory]
    [InlineData(AiProtocolKind.OpenAiCompatible)]
    [InlineData(AiProtocolKind.Anthropic)]
    public async Task NetworkFailureDoesNotLeakOrRetry(AiProtocolKind kind)
    {
        using var handler = new FakeHandler("") { Failure = new HttpRequestException("private-body synthetic-private-key") };
        var items = await Collect(Provider(kind, handler));
        Assert.Equal(AiProviderErrorCode.Network, items[^1].ErrorCode);
        Assert.Equal(1, handler.Calls);
        Assert.DoesNotContain("private", items[^1].SafeMessage);
    }

    [Theory]
    [InlineData(AiProtocolKind.OpenAiCompatible)]
    [InlineData(AiProtocolKind.Anthropic)]
    public async Task RedirectCannotCarryAuthenticationToAnotherEndpoint(AiProtocolKind kind)
    {
        using var handler = new FakeHandler("", 307);
        var items = await Collect(Provider(kind, handler));
        Assert.Equal(AiProviderErrorCode.ProtocolError, items[^1].ErrorCode);
        Assert.Equal(1, handler.Calls);
        Assert.StartsWith("https://synthetic.example/", handler.LastUri);
    }

    [Theory]
    [InlineData(AiProtocolKind.OpenAiCompatible)]
    [InlineData(AiProtocolKind.Anthropic)]
    public async Task PreCancellationAndMissingExplicitKeySendNothing(AiProtocolKind kind)
    {
        using var handler = new FakeHandler("");
        using var cts = new CancellationTokenSource(); cts.Cancel();
        var cancelled = await Collect(Provider(kind, handler), token: cts.Token);
        Assert.Equal(AiProviderFinishReason.Cancelled, cancelled[^1].FinishReason);
        var missing = await Collect(Provider(kind, handler), Settings(kind) with { ApiKey = "" });
        Assert.Equal(AiProviderErrorCode.InvalidConfiguration, missing[^1].ErrorCode);
        Assert.Equal(0, handler.Calls);
    }

    [Theory]
    [InlineData(AiProtocolKind.OpenAiCompatible)]
    [InlineData(AiProtocolKind.Anthropic)]
    public async Task CancelAfterFirstDeltaEmitsOnlyDraftThenCancelledAndDisposesStream(AiProtocolKind kind)
    {
        using var handler = new FakeHandler(kind == AiProtocolKind.Anthropic ? Anthropic() : OpenAi());
        using var cts = new CancellationTokenSource();
        var events = new List<AiProviderEvent>();
        await foreach (var item in Provider(kind, handler).StreamAsync(Settings(kind), Request, cts.Token))
        {
            events.Add(item);
            if (item.Kind == AiProviderEventKind.TextDelta) cts.Cancel();
        }
        Assert.Single(events, x => x.Kind == AiProviderEventKind.TextDelta);
        Assert.Single(events, x => x.Kind == AiProviderEventKind.Finished);
        Assert.Equal(AiProviderFinishReason.Cancelled, events[^1].FinishReason);
        Assert.True(handler.ResponseStream!.Disposed);
        Assert.Equal(1, handler.Calls);
    }

    [Theory]
    [InlineData(AiProtocolKind.OpenAiCompatible)]
    [InlineData(AiProtocolKind.Anthropic)]
    public async Task NoConstructionOrUnconfirmedConnectionTraffic_ConfirmedUsesOnlyFixedSyntheticText(AiProtocolKind kind)
    {
        using var handler = new FakeHandler(kind == AiProtocolKind.Anthropic ? Anthropic() : OpenAi());
        var provider = Provider(kind, handler);
        var tester = new AiConnectionTester(new SingleProviderFactory(provider));
        Assert.Equal(0, handler.Calls);
        var denied = await tester.TestAsync(Settings(kind), userConfirmed: false);
        Assert.Equal(AiProviderErrorCode.ConsentRequired, denied.ErrorCode);
        Assert.Equal(0, handler.Calls);
        var result = await tester.TestAsync(Settings(kind), userConfirmed: true);
        Assert.True(result.IsSuccess, result.SafeMessage);
        Assert.Equal(1, handler.Calls);
        Assert.Contains(AiConnectionTester.SyntheticUserPrompt, handler.Body!);
        Assert.DoesNotContain(Request.UserPrompt, handler.Body!);
    }

    [Theory]
    [InlineData(AiProtocolKind.OpenAiCompatible)]
    [InlineData(AiProtocolKind.Anthropic)]
    public async Task NonSseSuccessBodyAndMalformedJsonAreSafeFailures(AiProtocolKind kind)
    {
        using var htmlHandler = new FakeHandler("private response") { MediaType = "text/html" };
        var html = await Collect(Provider(kind, htmlHandler));
        Assert.Equal(AiProviderErrorCode.ProtocolError, html[^1].ErrorCode);
        using var jsonHandler = new FakeHandler("data: {not-json private-body}\n\n");
        var malformed = await Collect(Provider(kind, jsonHandler));
        Assert.Equal(AiProviderErrorCode.ProtocolError, malformed[^1].ErrorCode);
        Assert.DoesNotContain("private", malformed[^1].SafeMessage);
    }

    internal static string OpenAi(string finish = "stop", bool usage = true) =>
        OpenAiChunk(new { content = "合成 OK" }) + OpenAiChunk(new { }, finish) +
        (usage ? "data: {\"id\":\"m\",\"object\":\"chat.completion.chunk\",\"created\":0,\"model\":\"synthetic\",\"choices\":[],\"usage\":{\"prompt_tokens\":8,\"completion_tokens\":2,\"total_tokens\":10}}\n\n" : "") + "data: [DONE]\n\n";
    internal static string OpenAiChunk(object delta, string? finish = null) => "data: " + JsonSerializer.Serialize(new
    { id = "m", @object = "chat.completion.chunk", created = 0, model = "synthetic", choices = new[] { new { index = 0, delta, finish_reason = finish } } }) + "\n\n";
    internal static string Event(string type, object fields)
    {
        var data = JsonSerializer.SerializeToElement(fields);
        var dict = data.EnumerateObject().ToDictionary(x => x.Name, x => x.Value);
        dict["type"] = JsonSerializer.SerializeToElement(type);
        return "event: " + type + "\ndata: " + JsonSerializer.Serialize(dict) + "\n\n";
    }
    internal static string AnthropicStart() => Event("message_start", new
    {
        message = new { id = "m", type = "message", role = "assistant", model = "synthetic", content = Array.Empty<object>(), stop_reason = (string?)null, stop_sequence = (string?)null, usage = new { input_tokens = 8, output_tokens = 0 } }
    });
    internal static string AnthropicBody(int index = 0) => Event("content_block_start", new { index, content_block = new { type = "text", text = "" } }) +
        Event("content_block_delta", new { index, delta = new { type = "text_delta", text = "合成 OK" } }) + Event("content_block_stop", new { index });
    internal static string AnthropicEnd(string finish = "end_turn") => Event("message_delta", new { delta = new { stop_reason = finish, stop_sequence = (string?)null }, usage = new { output_tokens = 2 } }) + Event("message_stop", new { });
    internal static string Anthropic(string finish = "end_turn") => AnthropicStart() + AnthropicBody() + AnthropicEnd(finish);

    internal sealed class SingleProviderFactory(IAiProvider provider) : IAiProviderFactory
    { public IAiProvider GetProvider(AiProtocolKind protocol) => provider; }

    internal sealed class FakeHandler(string response, int status = 200) : HttpMessageHandler
    {
        public int Calls { get; private set; }
        public string? LastUri { get; private set; }
        public string? Body { get; private set; }
        public Dictionary<string, string> Headers { get; } = new(StringComparer.OrdinalIgnoreCase);
        public string MediaType { get; init; } = "text/event-stream";
        public Exception? Failure { get; init; }
        public TrackingStream? ResponseStream { get; private set; }
        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken ct)
        {
            Calls++; LastUri = request.RequestUri!.AbsoluteUri;
            foreach (var h in request.Headers) Headers[h.Key] = string.Join(",", h.Value);
            Body = await request.Content!.ReadAsStringAsync(ct);
            if (Failure is not null) throw Failure;
            ResponseStream = new TrackingStream(Encoding.UTF8.GetBytes(response));
            var result = new HttpResponseMessage((HttpStatusCode)status) { Content = new StreamContent(ResponseStream) };
            result.Content.Headers.ContentType = new(MediaType);
            if (status is >= 300 and < 400) result.Headers.Location = new Uri("https://other.example/steal");
            result.Headers.TryAddWithoutValidation("retry-after", "0");
            result.Headers.TryAddWithoutValidation("x-should-retry", "true");
            return result;
        }
    }
    internal sealed class TrackingStream(byte[] bytes) : MemoryStream(bytes)
    {
        public bool Disposed { get; private set; }
        protected override void Dispose(bool disposing) { Disposed = true; base.Dispose(disposing); }
    }
}
