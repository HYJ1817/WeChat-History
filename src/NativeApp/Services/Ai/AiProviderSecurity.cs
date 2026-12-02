using System.Collections.Immutable;
using System.Net;
using System.Net.Sockets;
using System.Runtime.CompilerServices;
using System.Text;
using System.Text.Json;
using System.ClientModel;
using Anthropic.Exceptions;
using WechatMemory.NativeApp.Models;

namespace WechatMemory.NativeApp.Services.Ai;

/// <summary>Secret request headers are validated as a complete immutable set before any transport mutation.</summary>
public static class AiRequestHeaderPolicy
{
    private const string CustomAuthPlaceholder = "wechat-memory-explicit-custom-header-auth";
    private static readonly HashSet<string> Forbidden = new(StringComparer.OrdinalIgnoreCase)
    {
        "Host", "Accept", "Connection", "Keep-Alive", "TE", "Trailer", "Transfer-Encoding", "Cookie", "Cookie2", "Set-Cookie",
        "Expect", "Upgrade", "Forwarded", "Via", "Max-Forwards", "User-Agent", "Range", "Origin", "Referer",
        "traceparent", "tracestate", "baggage", "b3", "uber-trace-id", "x-amzn-trace-id", "x-cloud-trace-context",
        "x-request-id", "x-correlation-id", "request-id", "idempotency-key", "x-idempotency-key",
        "anthropic-version", "anthropic-beta", "OpenAI-Beta", "x-http-method-override", "x-method-override",
        "X-Forwarded", "X-Real-IP", "True-Client-IP", "CF-Connecting-IP", "CF-Connecting-IPv6", "Fastly-Client-IP",
        "X-Client-IP", "Client-IP", "Remote-Addr", "X-Cluster-Client-IP", "X-Original-Host", "X-Original-URL", "X-Rewrite-URL",
    };

    public static void Validate(ImmutableArray<AiRequestHeader> headers)
    {
        if (headers.IsDefaultOrEmpty) return;
        if (headers.Length > 32) throw new AiProviderException(AiProviderErrorCode.InvalidConfiguration);
        int bytes = 0;
        var names = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var header in headers)
        {
            if (header is null || string.IsNullOrEmpty(header.Name) || header.Name.Length > 128 || header.Value is null ||
                header.Value.Length > 8192 || header.Name.Any(c => !(char.IsAsciiLetterOrDigit(c) || "!#$%&'*+-.^_`|~".Contains(c))) ||
                header.Value.Any(c => c < ' ' || c > '~') || !names.Add(header.Name) || IsForbidden(header.Name))
                throw new AiProviderException(AiProviderErrorCode.InvalidConfiguration);
            bytes += header.Name.Length + header.Value.Length + 4;
            if (bytes > 32 * 1024) throw new AiProviderException(AiProviderErrorCode.InvalidConfiguration);
        }
    }

    private static bool IsForbidden(string name) => Forbidden.Contains(name) ||
        new[] { "Content-", "Accept-", "Proxy-", "X-Forwarded-", "X-Stainless-", "X-MS-", "X-B3-", "X-OpenAI-Client-" }
            .Any(prefix => name.StartsWith(prefix, StringComparison.OrdinalIgnoreCase));

    public static bool HasExplicitAuthentication(ImmutableArray<AiRequestHeader> headers) => !headers.IsDefaultOrEmpty &&
        headers.Any(h => h is not null && (string.Equals(h.Name, "Authorization", StringComparison.OrdinalIgnoreCase) ||
            string.Equals(h.Name, "x-api-key", StringComparison.OrdinalIgnoreCase)) && !string.IsNullOrWhiteSpace(h.Value));

    // An explicit nonsecret placeholder suppresses SDK environment/profile lookup. It is removed at the transport boundary.
    public static string GetExplicitSdkApiKey(AiProviderSettings settings)
    {
        if (settings is null || settings.ApiKey is null) throw new AiProviderException(AiProviderErrorCode.InvalidConfiguration);
        Validate(settings.CustomHeaders);
        if (!string.IsNullOrWhiteSpace(settings.ApiKey)) return settings.ApiKey;
        if (HasExplicitAuthentication(settings.CustomHeaders)) return CustomAuthPlaceholder;
        throw new AiProviderException(AiProviderErrorCode.InvalidConfiguration);
    }

    public static void Apply(HttpRequestMessage request, ImmutableArray<AiRequestHeader> headers)
    {
        Validate(headers);
        if (headers.IsDefaultOrEmpty) return;
        if (HasExplicitAuthentication(headers))
        {
            foreach (string name in new[] { "Authorization", "x-api-key" })
                if (request.Headers.TryGetValues(name, out var values) && values.Any(v =>
                    v == CustomAuthPlaceholder || v == "Bearer " + CustomAuthPlaceholder)) request.Headers.Remove(name);
        }
        foreach (var header in headers)
        {
            request.Headers.Remove(header.Name);
            if (!request.Headers.TryAddWithoutValidation(header.Name, header.Value))
                throw new AiProviderException(AiProviderErrorCode.InvalidConfiguration);
        }
    }
}

public static class AiEndpointPolicy
{
    public static Uri Validate(AiProviderSettings settings, bool requireCredentials = true, bool requireModel = true)
    {
        if (settings is null) throw new AiProviderException(AiProviderErrorCode.InvalidConfiguration);
        AiRequestHeaderPolicy.Validate(settings.CustomHeaders);
        if (!Enum.IsDefined(settings.Protocol) || !Enum.IsDefined(settings.OpenAiApi) ||
            (settings.Protocol == AiProtocolKind.Anthropic && settings.OpenAiApi != AiOpenAiApiKind.ChatCompletions) ||
            string.IsNullOrWhiteSpace(settings.Endpoint) ||
            settings.Endpoint.Length > 2048 || settings.Endpoint.Any(char.IsControl) ||
            !Uri.TryCreate(settings.Endpoint, UriKind.Absolute, out var endpoint) ||
            string.IsNullOrEmpty(endpoint.Host) || !string.IsNullOrEmpty(endpoint.UserInfo) ||
            !string.IsNullOrEmpty(endpoint.Query) || !string.IsNullOrEmpty(endpoint.Fragment) ||
            settings.Endpoint.Contains('?') || settings.Endpoint.Contains('#') || settings.Endpoint.Contains('\\') ||
            (endpoint.Scheme != Uri.UriSchemeHttps &&
             !(endpoint.Scheme == Uri.UriSchemeHttp && settings.AllowLoopbackHttp && IsLoopback(endpoint))) ||
            (requireModel && (settings.Model is null || settings.Model.Length > 256 || settings.Model.Any(char.IsControl))) ||
            settings.ApiKey is null || settings.ApiKey.Length > 8192 || settings.ApiKey.Any(char.IsControl) ||
            settings.ContextTokenLimit is < 512 or > 2_000_000 || settings.MaxOutputTokens < 1 ||
            settings.MaxOutputTokens >= settings.ContextTokenLimit ||
            (requireModel && requireCredentials && string.IsNullOrWhiteSpace(settings.Model)) ||
            (requireCredentials && string.IsNullOrWhiteSpace(settings.ApiKey) && !AiRequestHeaderPolicy.HasExplicitAuthentication(settings.CustomHeaders)))
            throw new AiProviderException(AiProviderErrorCode.InvalidConfiguration);
        return new Uri(endpoint.AbsoluteUri.TrimEnd('/'));
    }

    private static bool IsLoopback(Uri uri) => uri.Host.Equals("localhost", StringComparison.OrdinalIgnoreCase) ||
        (IPAddress.TryParse(uri.Host.Trim('[', ']'), out var address) &&
         (address.AddressFamily == AddressFamily.InterNetwork || address.AddressFamily == AddressFamily.InterNetworkV6) && IPAddress.IsLoopback(address));
}

internal static class AiProviderExecution
{
    internal const int MaxTextChars = 2 * 1024 * 1024;
    internal static readonly TimeSpan RequestTimeout = TimeSpan.FromMinutes(10);

    internal static void ValidateRequest(AiProviderSettings settings, AiProviderRequest request, AiProtocolKind expected)
    {
        if (settings is null) throw new AiProviderException(AiProviderErrorCode.InvalidConfiguration);
        AiEndpointPolicy.Validate(settings);
        if (settings.Protocol != expected || request is null || request.SystemPrompt is null || request.UserPrompt is null ||
            string.IsNullOrWhiteSpace(request.UserPrompt) || request.MaxOutputTokens < 1 ||
            request.MaxOutputTokens > settings.MaxOutputTokens || request.SystemPrompt.Length + (long)request.UserPrompt.Length > 20 * 1024 * 1024)
            throw new AiProviderException(AiProviderErrorCode.InvalidConfiguration);
    }

    // Do not let raw SDK exceptions (which may contain request/response text and credentials) leave this boundary.
    internal static async IAsyncEnumerable<AiProviderEvent> Run(Func<IAsyncEnumerable<AiProviderEvent>> core,
        [EnumeratorCancellation] CancellationToken cancellationToken)
    {
        IAsyncEnumerator<AiProviderEvent>? iterator = null;
        AiProviderEvent? failure = null;
        try { cancellationToken.ThrowIfCancellationRequested(); iterator = core().GetAsyncEnumerator(cancellationToken); }
        catch (Exception ex) { failure = Map(ex, cancellationToken); }
        bool terminal = false;
        try
        {
            while (failure is null && iterator is not null && !terminal)
            {
                AiProviderEvent? item = null;
                try
                {
                    if (!await iterator.MoveNextAsync().ConfigureAwait(false)) break;
                    cancellationToken.ThrowIfCancellationRequested();
                    item = iterator.Current;
                }
                catch (Exception ex) { failure = Map(ex, cancellationToken); }
                if (item is not null)
                {
                    terminal = item.Kind == AiProviderEventKind.Finished;
                    yield return item;
                }
            }
            if (!terminal) yield return failure ?? AiProviderEvent.Finish(AiProviderFinishReason.Interrupted, error: AiProviderErrorCode.StreamInterrupted);
        }
        finally
        {
            if (iterator is not null)
            {
                try { await iterator.DisposeAsync().ConfigureAwait(false); }
                catch { /* Never leak an SDK disposal exception or overwrite the safe terminal state. */ }
            }
        }
    }

    internal static AiProviderEvent Map(Exception ex, CancellationToken ct)
    {
        AiProviderErrorCode code;
        if (ct.IsCancellationRequested) code = AiProviderErrorCode.Cancelled;
        else if (Find<AiProviderException>(ex) is { } safe) code = safe.Code;
        else if (Find<OperationCanceledException>(ex) is not null || Find<TimeoutException>(ex) is not null) code = AiProviderErrorCode.Timeout;
        else if (ex is ClientResultException openAi) code = openAi.Status == 0 ? AiProviderErrorCode.Network : Status(openAi.Status);
        else if (ex is AnthropicIOException) code = AiProviderErrorCode.Network;
        else if (ex is AnthropicApiException anthropic) code = Status((int)anthropic.StatusCode);
        else if (ex is OperationCanceledException or TimeoutException) code = AiProviderErrorCode.Timeout;
        else if (ex is HttpRequestException or IOException) code = AiProviderErrorCode.Network;
        else code = AiProviderErrorCode.ProtocolError;
        return AiProviderEvent.Finish(code switch
        {
            AiProviderErrorCode.Cancelled => AiProviderFinishReason.Cancelled,
            AiProviderErrorCode.StreamInterrupted => AiProviderFinishReason.Interrupted,
            AiProviderErrorCode.Refused => AiProviderFinishReason.Refused,
            AiProviderErrorCode.OutputLimit => AiProviderFinishReason.OutputLimit,
            AiProviderErrorCode.UnsupportedContent => AiProviderFinishReason.UnsupportedContent,
            _ => AiProviderFinishReason.Error,
        }, error: code);
    }

    private static T? Find<T>(Exception ex) where T : Exception
    {
        Exception? current = ex;
        for (int i = 0; i < 8 && current is not null; i++, current = current.InnerException)
            if (current is T match) return match;
        return null;
    }

    internal static AiProviderErrorCode Status(int status) => status switch
    {
        401 => AiProviderErrorCode.Authentication,
        403 => AiProviderErrorCode.PermissionDenied,
        408 or 504 => AiProviderErrorCode.Timeout,
        429 => AiProviderErrorCode.RateLimited,
        >= 500 => AiProviderErrorCode.ServiceUnavailable,
        >= 400 and < 500 => AiProviderErrorCode.InvalidRequest,
        _ => AiProviderErrorCode.ProtocolError,
    };
}

/// <summary>Transport guard only: requests/stream objects are still constructed and parsed by the official SDKs.</summary>
internal sealed class AiHttpSecurityHandler : DelegatingHandler
{
    private readonly Uri expected;
    private readonly AiSseObserver? observer;
    private readonly ImmutableArray<AiRequestHeader> customHeaders;
    private readonly HttpMethod method;
    internal AiHttpSecurityHandler(Uri expected, AiSseObserver? observer, HttpMessageHandler? testHandler,
        ImmutableArray<AiRequestHeader> customHeaders = default, HttpMethod? method = null)
    {
        AiRequestHeaderPolicy.Validate(customHeaders);
        this.expected = expected;
        this.observer = observer;
        this.customHeaders = customHeaders;
        this.method = method ?? HttpMethod.Post;
        // Never follow redirects, use cookies, ambient proxy/integrated credentials or trace propagation.
        InnerHandler = testHandler is null
            ? new SocketsHttpHandler { AllowAutoRedirect = false, UseCookies = false, UseProxy = false, Credentials = null, ActivityHeadersPropagator = null }
            : new BorrowedHandler(testHandler);
    }

    protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken ct)
    {
        if (request.Method != method || request.RequestUri?.AbsoluteUri != expected.AbsoluteUri)
            throw new AiProviderException(AiProviderErrorCode.InvalidConfiguration);
        ct.ThrowIfCancellationRequested();
        AiRequestHeaderPolicy.Apply(request, customHeaders);
        var response = await base.SendAsync(request, ct).ConfigureAwait(false);
        if ((int)response.StatusCode is >= 300 and < 400)
        {
            response.Dispose();
            throw new AiProviderException(AiProviderErrorCode.ProtocolError);
        }
        if (response.IsSuccessStatusCode)
        {
            if ((observer is null && method != HttpMethod.Get) ||
                !string.Equals(response.Content.Headers.ContentType?.MediaType, observer is null ? "application/json" : "text/event-stream", StringComparison.OrdinalIgnoreCase))
            {
                response.Dispose();
                throw new AiProviderException(AiProviderErrorCode.ProtocolError);
            }
            response.Content = new ObservedContent(response.Content, observer, ct);
        }
        else response.Content = new ObservedContent(response.Content, null, ct); // bound SDK error-body buffering too
        return response;
    }

    // A supplied test handler belongs to its caller and can be reused across requests.
    private sealed class BorrowedHandler(HttpMessageHandler handler) : HttpMessageHandler
    {
        private readonly HttpMessageInvoker invoker = new(handler, disposeHandler: false);
        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken ct) => invoker.SendAsync(request, ct);
        protected override void Dispose(bool disposing) { if (disposing) invoker.Dispose(); base.Dispose(disposing); }
    }

    private sealed class ObservedContent : HttpContent
    {
        private readonly HttpContent original;
        private readonly AiSseObserver? observer;
        private readonly CancellationToken requestToken;
        internal ObservedContent(HttpContent original, AiSseObserver? observer, CancellationToken requestToken)
        {
            this.original = original; this.observer = observer; this.requestToken = requestToken;
            foreach (var header in original.Headers) Headers.TryAddWithoutValidation(header.Key, header.Value);
        }
        protected override Task<Stream> CreateContentReadStreamAsync() => CreateContentReadStreamAsync(requestToken);
        protected override async Task<Stream> CreateContentReadStreamAsync(CancellationToken ct) =>
            new ObservedStream(await original.ReadAsStreamAsync(ct).ConfigureAwait(false), observer, requestToken);
        protected override async Task SerializeToStreamAsync(Stream stream, TransportContext? context)
        {
            using var observed = await CreateContentReadStreamAsync(requestToken).ConfigureAwait(false);
            await observed.CopyToAsync(stream, requestToken).ConfigureAwait(false);
        }
        protected override bool TryComputeLength(out long length) { length = 0; return false; }
        protected override void Dispose(bool disposing) { if (disposing) original.Dispose(); base.Dispose(disposing); }
    }

    private sealed class ObservedStream(Stream inner, AiSseObserver? observer, CancellationToken requestToken) : Stream
    {
        private long errorBytes;
        private void Observe(ReadOnlySpan<byte> bytes, bool eof)
        {
            if (observer is not null) observer.Observe(bytes, eof);
            else
            {
                errorBytes += bytes.Length;
                if (errorBytes > 256 * 1024) throw new AiProviderException(AiProviderErrorCode.ResponseTooLarge);
            }
        }
        public override bool CanRead => inner.CanRead;
        public override bool CanSeek => false;
        public override bool CanWrite => false;
        public override long Length => throw new NotSupportedException();
        public override long Position { get => throw new NotSupportedException(); set => throw new NotSupportedException(); }
        public override int Read(byte[] buffer, int offset, int count)
        {
            requestToken.ThrowIfCancellationRequested();
            int n = inner.Read(buffer, offset, count);
            Observe(buffer.AsSpan(offset, n), n == 0); return n;
        }
        public override async ValueTask<int> ReadAsync(Memory<byte> buffer, CancellationToken ct = default)
        {
            using var linked = CancellationTokenSource.CreateLinkedTokenSource(ct, requestToken);
            int n = await inner.ReadAsync(buffer, linked.Token).ConfigureAwait(false);
            Observe(buffer.Span[..n], n == 0); return n;
        }
        public override Task<int> ReadAsync(byte[] buffer, int offset, int count, CancellationToken ct) => ReadAsync(buffer.AsMemory(offset, count), ct).AsTask();
        protected override void Dispose(bool disposing) { if (disposing) inner.Dispose(); base.Dispose(disposing); }
        public override ValueTask DisposeAsync() => inner.DisposeAsync();
        public override void Flush() => throw new NotSupportedException();
        public override long Seek(long offset, SeekOrigin origin) => throw new NotSupportedException();
        public override void SetLength(long value) => throw new NotSupportedException();
        public override void Write(byte[] buffer, int offset, int count) => throw new NotSupportedException();
    }
}

/// <summary>
/// Bounded SSE framing observer. The SDKs can silently accept EOF without their terminal marker;
/// this does not replace SDK model parsing, but prevents a truncated transport from becoming success.
/// No response body is retained after a record or exposed in exceptions.
/// </summary>
internal sealed class AiSseObserver(AiProtocolKind protocol, AiOpenAiApiKind openAiApi = AiOpenAiApiKind.ChatCompletions)
{
    internal AiResponsesStreamState? Responses { get; } = protocol == AiProtocolKind.OpenAiCompatible && openAiApi == AiOpenAiApiKind.Responses ? new() : null;
    private readonly MemoryStream line = new();
    private readonly StringBuilder data = new();
    private string eventName = "";
    private long totalBytes;
    private static readonly UTF8Encoding StrictUtf8 = new(false, true);
    internal bool Complete { get; private set; }
    private long? inputTokens, outputTokens;
    // Some SDK integer properties collapse absent values into zero. Preserve wire-level absence instead.
    internal AiTokenUsage? Usage => inputTokens is null && outputTokens is null ? null : new(inputTokens, outputTokens);

    internal void Observe(ReadOnlySpan<byte> bytes, bool eof)
    {
        totalBytes += bytes.Length;
        if (totalBytes > 16 * 1024 * 1024) throw new AiProviderException(AiProviderErrorCode.ResponseTooLarge);
        foreach (byte b in bytes)
        {
            if (b == '\n')
            {
                string text = StrictUtf8.GetString(line.GetBuffer(), 0, (int)line.Length).TrimEnd('\r');
                line.SetLength(0);
                if (text.Length == 0) { Record(); continue; }
                if (text.StartsWith(':')) continue;
                if (text.StartsWith("event:", StringComparison.Ordinal)) eventName = text[6..].Trim();
                if (text.StartsWith("data:", StringComparison.Ordinal))
                {
                    if (data.Length > 0) data.Append('\n');
                    data.Append(text[5..].TrimStart(' '));
                    if (data.Length > 512 * 1024) throw new AiProviderException(AiProviderErrorCode.ResponseTooLarge);
                }
            }
            else
            {
                if (line.Length >= 512 * 1024) throw new AiProviderException(AiProviderErrorCode.ResponseTooLarge);
                line.WriteByte(b);
            }
        }
        if (eof && (line.Length != 0 || data.Length != 0)) throw new AiProviderException(AiProviderErrorCode.StreamInterrupted);
    }

    private void Record()
    {
        if (data.Length == 0) { eventName = ""; return; }
        string record = data.ToString(); data.Clear();
        if (Complete) throw new AiProviderException(AiProviderErrorCode.ProtocolError);
        if (protocol == AiProtocolKind.OpenAiCompatible && record == "[DONE]")
        {
            if (Responses is not null) throw new AiProviderException(AiProviderErrorCode.ProtocolError);
            Complete = true; eventName = ""; return;
        }
        using var doc = JsonDocument.Parse(record);
        var root = doc.RootElement;
        if (root.ValueKind != JsonValueKind.Object) throw new AiProviderException(AiProviderErrorCode.ProtocolError);
        if (Responses is not null)
        {
            Complete = Responses.Observe(root, eventName);
            inputTokens = Responses.InputTokens;
            outputTokens = Responses.OutputTokens;
            eventName = "";
            return;
        }
        if (eventName == "error" || root.TryGetProperty("error", out _))
        {
            string? type = root.TryGetProperty("error", out var error) && error.ValueKind == JsonValueKind.Object &&
                error.TryGetProperty("type", out var typeValue) && typeValue.ValueKind == JsonValueKind.String ? typeValue.GetString() : null;
            throw new AiProviderException(type switch
            {
                "authentication_error" => AiProviderErrorCode.Authentication,
                "permission_error" => AiProviderErrorCode.PermissionDenied,
                "rate_limit_error" => AiProviderErrorCode.RateLimited,
                "overloaded_error" or "api_error" => AiProviderErrorCode.ServiceUnavailable,
                _ => AiProviderErrorCode.ProtocolError,
            });
        }
        if (protocol == AiProtocolKind.OpenAiCompatible)
        {
            InspectOpenAiEnvelope(root);
            if (root.TryGetProperty("usage", out var usage) && usage.ValueKind == JsonValueKind.Object)
            {
                inputTokens = Token(usage, "prompt_tokens");
                outputTokens = Token(usage, "completion_tokens");
            }
        }
        else
        {
            string? type = root.TryGetProperty("type", out var kind) && kind.ValueKind == JsonValueKind.String ? kind.GetString() : null;
            if (type is not ("message_start" or "content_block_start" or "content_block_delta" or "content_block_stop" or "message_delta" or "message_stop" or "ping"))
                throw new AiProviderException(AiProviderErrorCode.UnsupportedContent);
            if (eventName.Length != 0 && eventName != type) throw new AiProviderException(AiProviderErrorCode.ProtocolError);
            if (type == "message_start" && root.TryGetProperty("message", out var message) && message.TryGetProperty("usage", out var startUsage))
                inputTokens = Token(startUsage, "input_tokens");
            // message_start.output_tokens is only a partial count, not final usage.
            if (type == "message_delta") outputTokens = root.TryGetProperty("usage", out var finalUsage) ? Token(finalUsage, "output_tokens") : null;
            if (type == "message_stop") Complete = true;
        }
        eventName = "";
    }

    private static long? Token(JsonElement usage, string name) => usage.ValueKind == JsonValueKind.Object &&
        usage.TryGetProperty(name, out var value) && value.ValueKind == JsonValueKind.Number && value.TryGetInt64(out long number) && number >= 0 ? number : null;

    private static void InspectOpenAiEnvelope(JsonElement root)
    {
        if (!root.TryGetProperty("choices", out var choices) || choices.ValueKind != JsonValueKind.Array || choices.GetArrayLength() > 1)
            throw new AiProviderException(AiProviderErrorCode.ProtocolError);
        foreach (var choice in choices.EnumerateArray())
        {
            if (choice.TryGetProperty("index", out var index) && index.GetInt32() != 0)
                throw new AiProviderException(AiProviderErrorCode.ProtocolError);
            if (!choice.TryGetProperty("delta", out var delta) || delta.ValueKind is JsonValueKind.Null) continue;
            foreach (var field in delta.EnumerateObject())
            {
                if (field.Value.ValueKind is JsonValueKind.Null) continue;
                if (field.Name is not ("role" or "content" or "refusal"))
                    throw new AiProviderException(AiProviderErrorCode.UnsupportedContent);
                if (field.Name == "content" && field.Value.ValueKind is not JsonValueKind.String)
                    throw new AiProviderException(AiProviderErrorCode.UnsupportedContent);
            }
        }
    }
}
