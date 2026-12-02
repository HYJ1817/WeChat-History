using System.ClientModel;
using System.ClientModel.Primitives;
using System.Runtime.CompilerServices;
using OpenAI;
using OpenAI.Chat;
using WechatMemory.NativeApp.Models;

namespace WechatMemory.NativeApp.Services.Ai;

/// <summary>Official OpenAI .NET SDK, text-only Chat Completions or explicitly selected Responses. No fallback.</summary>
public sealed class OpenAiCompatibleProvider : IAiProvider
{
    private readonly HttpMessageHandler? testHandler;
    public OpenAiCompatibleProvider() { }
    // Linked-source synthetic tests can inject transport; production callers cannot enable redirecting handlers.
    internal OpenAiCompatibleProvider(HttpMessageHandler testHandler) => this.testHandler = testHandler;
    public AiProtocolKind Protocol => AiProtocolKind.OpenAiCompatible;

    public IAsyncEnumerable<AiProviderEvent> StreamAsync(AiProviderSettings settings, AiProviderRequest request, CancellationToken cancellationToken = default)
        => settings?.OpenAiApi == AiOpenAiApiKind.Responses
            ? (testHandler is null ? new OpenAiResponsesProvider() : new OpenAiResponsesProvider(testHandler)).StreamAsync(settings, request, cancellationToken)
            : AiProviderExecution.Run(() => StreamCore(settings!, request, cancellationToken), cancellationToken);

    private async IAsyncEnumerable<AiProviderEvent> StreamCore(AiProviderSettings settings, AiProviderRequest request,
        [EnumeratorCancellation] CancellationToken cancellationToken)
    {
        AiProviderExecution.ValidateRequest(settings, request, Protocol);
        var endpoint = AiEndpointPolicy.Validate(settings);
        var observer = new AiSseObserver(Protocol);
        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
        timeout.CancelAfter(AiProviderExecution.RequestTimeout);
        using var http = new HttpClient(new AiHttpSecurityHandler(new Uri(endpoint.AbsoluteUri.TrimEnd('/') + "/chat/completions"), observer, testHandler, settings.CustomHeaders))
        { Timeout = Timeout.InfiniteTimeSpan };
        var client = new ChatClient(settings.Model, new ApiKeyCredential(AiRequestHeaderPolicy.GetExplicitSdkApiKey(settings)), new OpenAIClientOptions
        {
            Endpoint = endpoint,
            Transport = new HttpClientPipelineTransport(http),
            RetryPolicy = new ClientRetryPolicy(maxRetries: 0),
            EnableDistributedTracing = false,
            ClientLoggingOptions = new ClientLoggingOptions { EnableLogging = false, EnableMessageLogging = false, EnableMessageContentLogging = false },
        });
        var options = new ChatCompletionOptions { MaxOutputTokenCount = request.MaxOutputTokens, StoredOutputEnabled = false };
        ChatFinishReason? finish = null;
        bool refused = false;
        int characters = 0;
        await foreach (var update in client.CompleteChatStreamingAsync(
            [new SystemChatMessage(request.SystemPrompt), new UserChatMessage(request.UserPrompt)], options, timeout.Token).ConfigureAwait(false))
        {
            timeout.Token.ThrowIfCancellationRequested();
            if (!string.IsNullOrEmpty(update.RefusalUpdate)) refused = true;
            // The framing guard also rejects audio/unknown delta fields, without depending on preview audio SDK APIs.
            if (update.ToolCallUpdates.Count > 0)
                throw new AiProviderException(AiProviderErrorCode.UnsupportedContent);
            foreach (var part in update.ContentUpdate)
            {
                if (part.Kind != ChatMessageContentPartKind.Text) throw new AiProviderException(AiProviderErrorCode.UnsupportedContent);
                if (string.IsNullOrEmpty(part.Text)) continue;
                if (finish is not null) throw new AiProviderException(AiProviderErrorCode.ProtocolError);
                characters = checked(characters + part.Text.Length);
                if (characters > AiProviderExecution.MaxTextChars) throw new AiProviderException(AiProviderErrorCode.ResponseTooLarge);
                yield return AiProviderEvent.Delta(part.Text);
            }
            if (update.FinishReason is { } reason)
            {
                if (finish is not null) throw new AiProviderException(AiProviderErrorCode.ProtocolError);
                finish = reason;
            }
        }
        var usage = observer.Usage;
        if (!observer.Complete || finish is null) throw new AiProviderException(AiProviderErrorCode.StreamInterrupted);
        if (refused || finish == ChatFinishReason.ContentFilter)
            yield return AiProviderEvent.Finish(AiProviderFinishReason.Refused, usage, AiProviderErrorCode.Refused);
        else if (finish == ChatFinishReason.Length)
            yield return AiProviderEvent.Finish(AiProviderFinishReason.OutputLimit, usage, AiProviderErrorCode.OutputLimit);
        else if (finish != ChatFinishReason.Stop)
            yield return AiProviderEvent.Finish(AiProviderFinishReason.UnsupportedContent, usage, AiProviderErrorCode.UnsupportedContent);
        else if (characters == 0) throw new AiProviderException(AiProviderErrorCode.StreamInterrupted);
        else yield return AiProviderEvent.Finish(AiProviderFinishReason.Completed, usage);
    }
}
