using System.Net;
using System.Text;
using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services.Ai;
using Xunit;

namespace NativeApp.Tests;

public sealed class AiProviderTransportTests
{
    [Theory]
    [InlineData(AiProtocolKind.OpenAiCompatible)]
    [InlineData(AiProtocolKind.Anthropic)]
    public async Task CancellationReachesPendingSdkRequestWithoutRetry(AiProtocolKind kind)
    {
        using var handler = new PendingHandler();
        using var cts = new CancellationTokenSource();
        var result = AiProviderTests.Collect(AiProviderTests.Provider(kind, handler), token: cts.Token);
        await handler.Entered.Task.WaitAsync(TimeSpan.FromSeconds(5));
        cts.Cancel();
        var items = await result.WaitAsync(TimeSpan.FromSeconds(5));
        Assert.Equal(AiProviderFinishReason.Cancelled, items[^1].FinishReason);
        Assert.True(handler.SawCancellation);
        Assert.Equal(1, handler.Calls);
    }

    [Theory]
    [InlineData(AiProtocolKind.OpenAiCompatible)]
    [InlineData(AiProtocolKind.Anthropic)]
    public async Task FakeTimeoutMapsToSafeTimeoutWithoutRetry(AiProtocolKind kind)
    {
        using var handler = new AiProviderTests.FakeHandler("") { Failure = new TaskCanceledException("private synthetic timeout") };
        var items = await AiProviderTests.Collect(AiProviderTests.Provider(kind, handler));
        Assert.Equal(AiProviderErrorCode.Timeout, items[^1].ErrorCode);
        Assert.Equal(1, handler.Calls);
        Assert.DoesNotContain("private", items[^1].SafeMessage);
    }

    [Theory]
    [InlineData(AiProtocolKind.OpenAiCompatible)]
    [InlineData(AiProtocolKind.Anthropic)]
    public async Task SingleByteTransportAndCrLfPreserveUnicodeAndTerminalMarkers(AiProtocolKind kind)
    {
        string response = (kind == AiProtocolKind.Anthropic ? AiProviderTests.Anthropic() : AiProviderTests.OpenAi()).Replace("\n", "\r\n");
        using var stream = new SegmentedStream(Encoding.UTF8.GetBytes(response), 1);
        using var handler = new StreamHandler(stream);
        var items = await AiProviderTests.Collect(AiProviderTests.Provider(kind, handler));
        Assert.True(items[^1].IsSuccess, items[^1].SafeMessage);
        Assert.Equal("合成 OK", string.Concat(items.Select(i => i.Text)));
        Assert.True(stream.Disposed);
    }

    [Fact]
    public async Task AnthropicMissingUsageDoesNotBecomeZeroAndStillRequiresRealStop()
    {
        string response = AiProviderTests.AnthropicStart().Replace(",\"usage\":{\"input_tokens\":8,\"output_tokens\":0}", "") +
            AiProviderTests.AnthropicBody() + AiProviderTests.Event("message_delta", new { delta = new { stop_reason = "end_turn", stop_sequence = (string?)null } }) +
            AiProviderTests.Event("message_stop", new { });
        using var handler = new AiProviderTests.FakeHandler(response);
        var items = await AiProviderTests.Collect(AiProviderTests.Provider(AiProtocolKind.Anthropic, handler));
        Assert.True(items[^1].IsSuccess, items[^1].SafeMessage);
        Assert.Null(items[^1].Usage);
    }

    [Fact]
    public async Task AnthropicStartCountIsNotMistakenForFinalOutputUsage()
    {
        string response = AiProviderTests.AnthropicStart() + AiProviderTests.AnthropicBody() +
            AiProviderTests.Event("message_delta", new { delta = new { stop_reason = "end_turn", stop_sequence = (string?)null } }) +
            AiProviderTests.Event("message_stop", new { });
        using var handler = new AiProviderTests.FakeHandler(response);
        var items = await AiProviderTests.Collect(AiProviderTests.Provider(AiProtocolKind.Anthropic, handler));
        Assert.True(items[^1].IsSuccess);
        Assert.Equal(new AiTokenUsage(8, null), items[^1].Usage);
    }

    [Fact]
    public async Task OpenAiMissingTokenFieldRemainsUnknown()
    {
        string response = AiProviderTests.OpenAi(usage: false).Replace("data: [DONE]\n\n", "") +
            "data: {\"choices\":[],\"usage\":{\"prompt_tokens\":8,\"total_tokens\":8}}\n\ndata: [DONE]\n\n";
        using var handler = new AiProviderTests.FakeHandler(response);
        var items = await AiProviderTests.Collect(AiProviderTests.Provider(AiProtocolKind.OpenAiCompatible, handler));
        Assert.True(items[^1].IsSuccess);
        Assert.Equal(new AiTokenUsage(8, null), items[^1].Usage);
    }

    [Theory]
    [InlineData(AiProtocolKind.OpenAiCompatible)]
    [InlineData(AiProtocolKind.Anthropic)]
    public async Task OversizedSseRecordStopsSafely(AiProtocolKind kind)
    {
        using var handler = new AiProviderTests.FakeHandler("data: " + new string('x', 512 * 1024 + 1) + "\n\n");
        var items = await AiProviderTests.Collect(AiProviderTests.Provider(kind, handler));
        Assert.Equal(AiProviderErrorCode.ResponseTooLarge, items[^1].ErrorCode);
        Assert.Equal(1, handler.Calls);
    }

    [Theory]
    [InlineData(AiProtocolKind.OpenAiCompatible)]
    [InlineData(AiProtocolKind.Anthropic)]
    public async Task OversizedErrorBodyIsBoundedBeforeSdkBuffersIt(AiProtocolKind kind)
    {
        using var handler = new AiProviderTests.FakeHandler(new string('x', 256 * 1024 + 1), 500);
        var items = await AiProviderTests.Collect(AiProviderTests.Provider(kind, handler));
        Assert.False(items[^1].IsSuccess);
        Assert.Equal(AiProviderErrorCode.ResponseTooLarge, items[^1].ErrorCode);
        Assert.Equal(1, handler.Calls);
    }

    [Fact]
    public async Task AnthropicUnknownEventCannotBeSilentlyIgnoredIntoSuccess()
    {
        using var handler = new AiProviderTests.FakeHandler(AiProviderTests.AnthropicStart() +
            AiProviderTests.Event("future_nontext", new { value = "private" }) + AiProviderTests.AnthropicBody() + AiProviderTests.AnthropicEnd());
        var items = await AiProviderTests.Collect(AiProviderTests.Provider(AiProtocolKind.Anthropic, handler));
        Assert.Equal(AiProviderFinishReason.UnsupportedContent, items[^1].FinishReason);
    }

    [Fact]
    public async Task AnthropicOutOfOrderBlockIndexCannotComplete()
    {
        using var handler = new AiProviderTests.FakeHandler(AiProviderTests.AnthropicStart() + AiProviderTests.AnthropicBody(index: 3) + AiProviderTests.AnthropicEnd());
        var items = await AiProviderTests.Collect(AiProviderTests.Provider(AiProtocolKind.Anthropic, handler));
        Assert.Equal(AiProviderErrorCode.ProtocolError, items[^1].ErrorCode);
    }

    [Theory]
    [InlineData(AiProtocolKind.OpenAiCompatible)]
    [InlineData(AiProtocolKind.Anthropic)]
    public async Task DisposingConsumerEarlyClosesSdkResponseWithoutCompletion(AiProtocolKind kind)
    {
        using var stream = new SegmentedStream(Encoding.UTF8.GetBytes(kind == AiProtocolKind.Anthropic ? AiProviderTests.Anthropic() : AiProviderTests.OpenAi()), 32);
        using var handler = new StreamHandler(stream);
        await foreach (var item in AiProviderTests.Provider(kind, handler).StreamAsync(AiProviderTests.Settings(kind), new("synthetic", "synthetic", 128)))
        {
            Assert.Equal(AiProviderEventKind.TextDelta, item.Kind);
            break;
        }
        Assert.True(stream.Disposed);
        Assert.Equal(1, handler.Calls);
    }

    [Theory]
    [InlineData(AiProtocolKind.OpenAiCompatible)]
    [InlineData(AiProtocolKind.Anthropic)]
    public async Task PartialSseRecordCannotComplete(AiProtocolKind kind)
    {
        string response = kind == AiProtocolKind.Anthropic ? AiProviderTests.Anthropic().TrimEnd('\n') : AiProviderTests.OpenAi().TrimEnd('\n');
        using var handler = new AiProviderTests.FakeHandler(response);
        var items = await AiProviderTests.Collect(AiProviderTests.Provider(kind, handler));
        Assert.False(items[^1].IsSuccess);
        Assert.Equal(AiProviderErrorCode.StreamInterrupted, items[^1].ErrorCode);
    }

    [Theory]
    [InlineData(AiProtocolKind.OpenAiCompatible)]
    [InlineData(AiProtocolKind.Anthropic)]
    public async Task AllowedLoopbackIsStillExplicitAndOnlyHitsFakeTransport(AiProtocolKind kind)
    {
        using var handler = new AiProviderTests.FakeHandler(kind == AiProtocolKind.Anthropic ? AiProviderTests.Anthropic() : AiProviderTests.OpenAi());
        var settings = AiProviderTests.Settings(kind) with { Endpoint = "http://127.0.0.1:1234/base/", AllowLoopbackHttp = true };
        var items = await AiProviderTests.Collect(AiProviderTests.Provider(kind, handler), settings);
        Assert.True(items[^1].IsSuccess, items[^1].SafeMessage);
        Assert.Equal(kind == AiProtocolKind.Anthropic ? "http://127.0.0.1:1234/base/v1/messages" : "http://127.0.0.1:1234/base/chat/completions", handler.LastUri);
        Assert.Equal(1, handler.Calls);
    }

    [Theory]
    [InlineData(AiProtocolKind.OpenAiCompatible)]
    [InlineData(AiProtocolKind.Anthropic)]
    public async Task OutputTextBudgetIsCumulativeAndNeverSilentlyTruncatesIntoSuccess(AiProtocolKind kind)
    {
        string text = new('x', 128 * 1024);
        string response;
        if (kind == AiProtocolKind.Anthropic)
        {
            response = AiProviderTests.AnthropicStart() + AiProviderTests.Event("content_block_start", new { index = 0, content_block = new { type = "text", text = "" } });
            for (int i = 0; i < 17; i++) response += AiProviderTests.Event("content_block_delta", new { index = 0, delta = new { type = "text_delta", text } });
            response += AiProviderTests.Event("content_block_stop", new { index = 0 }) + AiProviderTests.AnthropicEnd();
        }
        else
        {
            response = string.Concat(Enumerable.Repeat(AiProviderTests.OpenAiChunk(new { content = text }), 17)) + AiProviderTests.OpenAi();
        }
        using var handler = new AiProviderTests.FakeHandler(response);
        var items = await AiProviderTests.Collect(AiProviderTests.Provider(kind, handler));
        Assert.Equal(AiProviderErrorCode.ResponseTooLarge, items[^1].ErrorCode);
        Assert.False(items[^1].IsSuccess);
        Assert.True(items.Where(x => x.Kind == AiProviderEventKind.TextDelta).Sum(x => x.Text.Length) <= 2 * 1024 * 1024);
        Assert.Equal(1, handler.Calls);
    }

    [Theory]
    [InlineData(AiProtocolKind.OpenAiCompatible)]
    [InlineData(AiProtocolKind.Anthropic)]
    public async Task TransportReadErrorAfterTextPreservesDraftButNeverCompletesOrRetries(AiProtocolKind kind)
    {
        string prefix = kind == AiProtocolKind.Anthropic ? AiProviderTests.AnthropicStart() + AiProviderTests.AnthropicBody() : AiProviderTests.OpenAiChunk(new { content = "draft" });
        using var stream = new BreakingStream(Encoding.UTF8.GetBytes(prefix));
        using var handler = new StreamHandler(stream);
        var items = await AiProviderTests.Collect(AiProviderTests.Provider(kind, handler));
        Assert.Contains(items, x => x.Kind == AiProviderEventKind.TextDelta);
        Assert.False(items[^1].IsSuccess);
        Assert.Equal(AiProviderErrorCode.Network, items[^1].ErrorCode);
        Assert.DoesNotContain("private", items[^1].SafeMessage);
        Assert.Equal(1, handler.Calls);
        Assert.True(stream.Disposed);
    }

    private sealed class BreakingStream(byte[] bytes) : MemoryStream(bytes)
    {
        public bool Disposed { get; private set; }
        public override ValueTask<int> ReadAsync(Memory<byte> buffer, CancellationToken ct = default)
        {
            if (Position >= Length) throw new IOException("private synthetic stream failure");
            return base.ReadAsync(buffer, ct);
        }
        public override Task<int> ReadAsync(byte[] buffer, int offset, int count, CancellationToken ct)
        {
            if (Position >= Length) throw new IOException("private synthetic stream failure");
            return base.ReadAsync(buffer, offset, count, ct);
        }
        protected override void Dispose(bool disposing) { Disposed = true; base.Dispose(disposing); }
    }

    private sealed class PendingHandler : HttpMessageHandler
    {
        public TaskCompletionSource Entered { get; } = new(TaskCreationOptions.RunContinuationsAsynchronously);
        public bool SawCancellation { get; private set; }
        public int Calls { get; private set; }
        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken ct)
        {
            Calls++; Entered.TrySetResult();
            try { await Task.Delay(Timeout.Infinite, ct); }
            catch (OperationCanceledException) { SawCancellation = ct.IsCancellationRequested; throw; }
            throw new InvalidOperationException("unreachable");
        }
    }
    private sealed class StreamHandler(Stream stream) : HttpMessageHandler
    {
        public int Calls { get; private set; }
        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken ct)
        {
            Calls++;
            var response = new HttpResponseMessage(HttpStatusCode.OK) { Content = new StreamContent(stream) };
            response.Content.Headers.ContentType = new("text/event-stream");
            return Task.FromResult(response);
        }
    }
    private sealed class SegmentedStream(byte[] bytes, int maxChunk) : MemoryStream(bytes)
    {
        public bool Disposed { get; private set; }
        public override ValueTask<int> ReadAsync(Memory<byte> buffer, CancellationToken ct = default) => base.ReadAsync(buffer[..Math.Min(buffer.Length, maxChunk)], ct);
        public override Task<int> ReadAsync(byte[] buffer, int offset, int count, CancellationToken ct) => base.ReadAsync(buffer, offset, Math.Min(count, maxChunk), ct);
        public override int Read(byte[] buffer, int offset, int count) => base.Read(buffer, offset, Math.Min(count, maxChunk));
        protected override void Dispose(bool disposing) { Disposed = true; base.Dispose(disposing); }
    }
}
