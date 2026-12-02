using System.Runtime.CompilerServices;
using Anthropic;
using Anthropic.Core;
using Anthropic.Models.Messages;
using WechatMemory.NativeApp.Models;

namespace WechatMemory.NativeApp.Services.Ai;

/// <summary>Official Anthropic .NET SDK native Messages streaming; never routes through an OpenAI shim.</summary>
public sealed class AnthropicProvider : IAiProvider
{
    private readonly HttpMessageHandler? testHandler;
    public AnthropicProvider() { }
    // Linked-source synthetic tests can inject transport; production callers cannot enable redirecting handlers.
    internal AnthropicProvider(HttpMessageHandler testHandler) => this.testHandler = testHandler;
    public AiProtocolKind Protocol => AiProtocolKind.Anthropic;

    public IAsyncEnumerable<AiProviderEvent> StreamAsync(AiProviderSettings settings, AiProviderRequest request, CancellationToken cancellationToken = default)
        => AiProviderExecution.Run(() => StreamCore(settings, request, cancellationToken), cancellationToken);

    private async IAsyncEnumerable<AiProviderEvent> StreamCore(AiProviderSettings settings, AiProviderRequest request,
        [EnumeratorCancellation] CancellationToken cancellationToken)
    {
        AiProviderExecution.ValidateRequest(settings, request, Protocol);
        var endpoint = AiEndpointPolicy.Validate(settings);
        var observer = new AiSseObserver(Protocol);
        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
        timeout.CancelAfter(AiProviderExecution.RequestTimeout);
        using var http = new HttpClient(new AiHttpSecurityHandler(new Uri(endpoint.AbsoluteUri.TrimEnd('/') + "/v1/messages"), observer, testHandler, settings.CustomHeaders))
        { Timeout = Timeout.InfiniteTimeSpan };
        using var client = new AnthropicClient(new ClientOptions
        {
            // Explicit options suppress environment/profile/WIF authentication and endpoint discovery.
            ApiKey = AiRequestHeaderPolicy.GetExplicitSdkApiKey(settings),
            BaseUrl = endpoint.AbsoluteUri.TrimEnd('/'),
            HttpClient = http,
            MaxRetries = 0,
            Timeout = AiProviderExecution.RequestTimeout,
            OpenTelemetry = false,
            // Event/block/finish grammar is checked below; optional usage absence must remain unknown.
            ResponseValidation = false,
        });
        var parameters = new MessageCreateParams
        {
            Model = settings.Model,
            MaxTokens = request.MaxOutputTokens,
            System = request.SystemPrompt,
            Messages = [new UserMessageParam { Content = request.UserPrompt }],
        };
        bool started = false, stopped = false, deltaSeen = false;
        string? stopReason = null;
        int characters = 0;
        var activeBlocks = new Dictionary<long, bool>(); // true=text; false=thinking (never exposed)
        var seenBlocks = new HashSet<long>();

        await foreach (var item in client.Messages.CreateStreaming(parameters, timeout.Token).ConfigureAwait(false))
        {
            timeout.Token.ThrowIfCancellationRequested();
            if (stopped) throw new AiProviderException(AiProviderErrorCode.ProtocolError);
            if (item.TryPickStart(out var start))
            {
                if (started || start.Message.Content.Count != 0) throw new AiProviderException(AiProviderErrorCode.ProtocolError);
                started = true;
            }
            else if (!started) throw new AiProviderException(AiProviderErrorCode.ProtocolError);
            else if (item.TryPickContentBlockStart(out var blockStart))
            {
                if (deltaSeen || activeBlocks.Count != 0 || blockStart.Index != seenBlocks.Count || !seenBlocks.Add(blockStart.Index))
                    throw new AiProviderException(AiProviderErrorCode.ProtocolError);
                if (blockStart.ContentBlock.Value is TextBlock text)
                {
                    activeBlocks.Add(blockStart.Index, true);
                    if (!string.IsNullOrEmpty(text.Text))
                    {
                        characters = checked(characters + text.Text.Length);
                        if (characters > AiProviderExecution.MaxTextChars) throw new AiProviderException(AiProviderErrorCode.ResponseTooLarge);
                        yield return AiProviderEvent.Delta(text.Text);
                    }
                }
                else if (blockStart.ContentBlock.Value is ThinkingBlock or RedactedThinkingBlock)
                    activeBlocks.Add(blockStart.Index, false);
                else throw new AiProviderException(AiProviderErrorCode.UnsupportedContent);
            }
            else if (item.TryPickContentBlockDelta(out var blockDelta))
            {
                if (!activeBlocks.TryGetValue(blockDelta.Index, out bool isText) || deltaSeen)
                    throw new AiProviderException(AiProviderErrorCode.ProtocolError);
                if (blockDelta.Delta.TryPickText(out var text))
                {
                    if (!isText) throw new AiProviderException(AiProviderErrorCode.ProtocolError);
                    if (string.IsNullOrEmpty(text.Text)) continue;
                    characters = checked(characters + text.Text.Length);
                    if (characters > AiProviderExecution.MaxTextChars) throw new AiProviderException(AiProviderErrorCode.ResponseTooLarge);
                    yield return AiProviderEvent.Delta(text.Text);
                }
                else if (isText || blockDelta.Delta.Value is not (ThinkingDelta or SignatureDelta))
                    throw new AiProviderException(AiProviderErrorCode.UnsupportedContent);
            }
            else if (item.TryPickContentBlockStop(out var blockStop))
            {
                if (!activeBlocks.Remove(blockStop.Index)) throw new AiProviderException(AiProviderErrorCode.ProtocolError);
            }
            else if (item.TryPickDelta(out var delta))
            {
                if (activeBlocks.Count != 0 || deltaSeen) throw new AiProviderException(AiProviderErrorCode.ProtocolError);
                deltaSeen = true;
                stopReason = delta.Delta.StopReason?.Raw();
            }
            else if (item.TryPickStop(out _))
            {
                if (!deltaSeen || activeBlocks.Count != 0) throw new AiProviderException(AiProviderErrorCode.ProtocolError);
                stopped = true;
            }
            else throw new AiProviderException(AiProviderErrorCode.UnsupportedContent);
        }
        var usage = observer.Usage;
        if (!observer.Complete || !started || !stopped || stopReason is null) throw new AiProviderException(AiProviderErrorCode.StreamInterrupted);
        if (stopReason == "refusal") yield return AiProviderEvent.Finish(AiProviderFinishReason.Refused, usage, AiProviderErrorCode.Refused);
        else if (stopReason == "max_tokens") yield return AiProviderEvent.Finish(AiProviderFinishReason.OutputLimit, usage, AiProviderErrorCode.OutputLimit);
        else if (stopReason is not ("end_turn" or "stop_sequence"))
            yield return AiProviderEvent.Finish(AiProviderFinishReason.UnsupportedContent, usage, AiProviderErrorCode.UnsupportedContent);
        else if (characters == 0) throw new AiProviderException(AiProviderErrorCode.StreamInterrupted);
        else yield return AiProviderEvent.Finish(AiProviderFinishReason.Completed, usage);
    }
}
