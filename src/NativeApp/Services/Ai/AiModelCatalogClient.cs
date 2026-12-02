using System.Collections.Immutable;
using System.ClientModel;
using System.ClientModel.Primitives;
using System.Net;
using Anthropic;
using Anthropic.Core;
using Anthropic.Models.Models;
using OpenAI;
using OpenAI.Models;
using WechatMemory.NativeApp.Models;

namespace WechatMemory.NativeApp.Services.Ai;

public interface IAiModelCatalogClient
{
    Task<ImmutableArray<AiModelOption>> ListAsync(AiProviderSettings settings, bool userInitiated, CancellationToken cancellationToken = default);
}

/// <summary>Explicit metadata-only SDK operation. Never sends prompts, chats or prior results; never chooses a model.</summary>
public sealed class AiModelCatalogClient : IAiModelCatalogClient
{
    internal const int MaximumModels = 1000;
    internal const int MaximumPages = 16;
    private readonly HttpMessageHandler? testHandler;
    public AiModelCatalogClient() { }
    internal AiModelCatalogClient(HttpMessageHandler testHandler) => this.testHandler = testHandler;

    public async Task<ImmutableArray<AiModelOption>> ListAsync(AiProviderSettings settings, bool userInitiated, CancellationToken cancellationToken = default)
    {
        if (!userInitiated) throw new AiProviderException(AiProviderErrorCode.ConsentRequired);
        try
        {
            cancellationToken.ThrowIfCancellationRequested();
            var endpoint = AiEndpointPolicy.Validate(settings, requireModel: false);
            using var timeout = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
            timeout.CancelAfter(TimeSpan.FromSeconds(30));
            var models = new Dictionary<string, AiModelOption>(StringComparer.Ordinal);
            int seen = 0;
            void Add(string id, string? label)
            {
                if (++seen > MaximumModels) throw new AiProviderException(AiProviderErrorCode.ResponseTooLarge);
                if (string.IsNullOrWhiteSpace(id) || id.Length > 256 || id.Trim() != id || id.Any(char.IsControl) ||
                    label is { Length: > 512 } || (label?.Any(char.IsControl) ?? false))
                    throw new AiProviderException(AiProviderErrorCode.ProtocolError);
                models.TryAdd(id, new(id, string.IsNullOrWhiteSpace(label) ? id : label));
            }
            if (settings.Protocol == AiProtocolKind.OpenAiCompatible)
            {
                using var http = new HttpClient(new AiHttpSecurityHandler(new Uri(endpoint.AbsoluteUri.TrimEnd('/') + "/models"),
                    null, testHandler, settings.CustomHeaders, HttpMethod.Get)) { Timeout = Timeout.InfiniteTimeSpan };
                var client = new OpenAIModelClient(new ApiKeyCredential(AiRequestHeaderPolicy.GetExplicitSdkApiKey(settings)), new OpenAIClientOptions
                {
                    Endpoint = endpoint,
                    Transport = new HttpClientPipelineTransport(http),
                    RetryPolicy = new ClientRetryPolicy(maxRetries: 0),
                    EnableDistributedTracing = false,
                    ClientLoggingOptions = new ClientLoggingOptions { EnableLogging = false, EnableMessageLogging = false, EnableMessageContentLogging = false },
                });
                var response = await client.GetModelsAsync(timeout.Token).ConfigureAwait(false);
                foreach (var model in response.Value) Add(model.Id, model.Id);
            }
            else
            {
                string? after = null;
                var cursors = new HashSet<string>(StringComparer.Ordinal);
                bool complete = false;
                for (int number = 0; number < MaximumPages; number++)
                {
                    timeout.Token.ThrowIfCancellationRequested();
                    // The SDK owns the GET and deserialization. This handler only binds its internally built query to this page.
                    using var http = new HttpClient(new ModelPageHandler(new Uri(endpoint.AbsoluteUri.TrimEnd('/') + "/v1/models"),
                        after, settings.CustomHeaders, testHandler)) { Timeout = Timeout.InfiniteTimeSpan };
                    using var client = new AnthropicClient(new ClientOptions
                    {
                        ApiKey = AiRequestHeaderPolicy.GetExplicitSdkApiKey(settings),
                        BaseUrl = endpoint.AbsoluteUri.TrimEnd('/'), HttpClient = http,
                        MaxRetries = 0, Timeout = TimeSpan.FromSeconds(30), OpenTelemetry = false, ResponseValidation = false,
                    });
                    var page = await client.Models.List(new ModelListParams { AfterID = after, Limit = 100 }, timeout.Token).ConfigureAwait(false);
                    foreach (var model in page.Items) Add(model.ID, model.DisplayName);
                    if (!page.HasNext()) { complete = true; break; }
                    after = page.Items.LastOrDefault()?.ID;
                    if (string.IsNullOrEmpty(after) || !cursors.Add(after)) throw new AiProviderException(AiProviderErrorCode.ProtocolError);
                }
                if (!complete) throw new AiProviderException(AiProviderErrorCode.ResponseTooLarge);
            }
            cancellationToken.ThrowIfCancellationRequested();
            return models.Values.OrderBy(m => m.Id, StringComparer.Ordinal).ToImmutableArray();
        }
        catch (Exception ex)
        {
            // All SDK errors may contain credentials or response text. Export only fixed application codes.
            throw new AiProviderException(AiProviderExecution.Map(ex, cancellationToken).ErrorCode);
        }
    }

    private sealed class ModelPageHandler(Uri path, string? after, ImmutableArray<AiRequestHeader> headers, HttpMessageHandler? testHandler) : HttpMessageHandler
    {
        private HttpMessageInvoker? transport;
        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
        {
            var uri = request.RequestUri;
            if (request.Method != HttpMethod.Get || uri is null || uri.GetLeftPart(UriPartial.Path) != path.AbsoluteUri ||
                !string.IsNullOrEmpty(uri.UserInfo) || !string.IsNullOrEmpty(uri.Fragment))
                throw new AiProviderException(AiProviderErrorCode.InvalidConfiguration);
            var query = new Dictionary<string, string>(StringComparer.Ordinal);
            foreach (string pair in uri.Query.TrimStart('?').Split('&', StringSplitOptions.RemoveEmptyEntries))
            {
                string[] parts = pair.Split('=', 2);
                if (parts.Length != 2 || !query.TryAdd(WebUtility.UrlDecode(parts[0]), WebUtility.UrlDecode(parts[1])))
                    throw new AiProviderException(AiProviderErrorCode.InvalidConfiguration);
            }
            if (query.Count != (after is null ? 1 : 2) || !query.TryGetValue("limit", out var limit) || limit != "100" ||
                (after is not null && (!query.TryGetValue("after_id", out var cursor) || cursor != after)))
                throw new AiProviderException(AiProviderErrorCode.InvalidConfiguration);
            if (transport is not null) throw new AiProviderException(AiProviderErrorCode.ProtocolError);
            transport = new HttpMessageInvoker(new AiHttpSecurityHandler(uri, null, testHandler, headers, HttpMethod.Get));
            return await transport.SendAsync(request, cancellationToken).ConfigureAwait(false);
        }
        protected override void Dispose(bool disposing) { if (disposing) transport?.Dispose(); base.Dispose(disposing); }
    }
}
