// Responses is marked experimental by the pinned SDK; no preview API is used outside this provider.
#pragma warning disable OPENAI001
using System.ClientModel;
using System.ClientModel.Primitives;
using System.Runtime.CompilerServices;
using System.Text;
using System.Text.Json;
using OpenAI.Responses;
using WechatMemory.NativeApp.Models;

namespace WechatMemory.NativeApp.Services.Ai;

/// <summary>Independent text-only Responses streaming through the official SDK; never stores or resumes responses.</summary>
public sealed class OpenAiResponsesProvider : IAiProvider
{
    private readonly HttpMessageHandler? testHandler;
    public OpenAiResponsesProvider() { }
    internal OpenAiResponsesProvider(HttpMessageHandler testHandler) => this.testHandler = testHandler;
    public AiProtocolKind Protocol => AiProtocolKind.OpenAiCompatible;

    public IAsyncEnumerable<AiProviderEvent> StreamAsync(AiProviderSettings settings, AiProviderRequest request, CancellationToken cancellationToken = default)
        => AiProviderExecution.Run(() => StreamCore(settings, request, cancellationToken), cancellationToken);

    private async IAsyncEnumerable<AiProviderEvent> StreamCore(AiProviderSettings settings, AiProviderRequest request,
        [EnumeratorCancellation] CancellationToken cancellationToken)
    {
        AiProviderExecution.ValidateRequest(settings, request, Protocol);
        if (settings.OpenAiApi != AiOpenAiApiKind.Responses) throw new AiProviderException(AiProviderErrorCode.InvalidConfiguration);
        var endpoint = AiEndpointPolicy.Validate(settings);
        var observer = new AiSseObserver(Protocol, AiOpenAiApiKind.Responses);
        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
        timeout.CancelAfter(AiProviderExecution.RequestTimeout);
        using var http = new HttpClient(new AiHttpSecurityHandler(new Uri(endpoint.AbsoluteUri.TrimEnd('/') + "/responses"), observer, testHandler, settings.CustomHeaders))
        { Timeout = Timeout.InfiniteTimeSpan };
        var client = new ResponsesClient(new ApiKeyCredential(AiRequestHeaderPolicy.GetExplicitSdkApiKey(settings)), new ResponsesClientOptions
        {
            Endpoint = endpoint,
            Transport = new HttpClientPipelineTransport(http),
            RetryPolicy = new ClientRetryPolicy(maxRetries: 0),
            EnableDistributedTracing = false,
            ClientLoggingOptions = new ClientLoggingOptions { EnableLogging = false, EnableMessageLogging = false, EnableMessageContentLogging = false },
        });
        var options = new CreateResponseOptions
        {
            Model = settings.Model,
            StoredOutputEnabled = false,
            StreamingEnabled = true,
            MaxOutputTokenCount = request.MaxOutputTokens,
            // No background, previous response, conversation, tools or history. SDK owns all request serialization.
            InputItems = { ResponseItem.CreateSystemMessageItem(request.SystemPrompt), ResponseItem.CreateUserMessageItem(request.UserPrompt) },
        };
        bool created = false, terminal = false, refused = false;
        int characters = 0;
        AiProviderFinishReason finish = AiProviderFinishReason.Completed;
        AiProviderErrorCode error = AiProviderErrorCode.None;
        await using var stream = await client.CreateResponseStreamingAsync(options, timeout.Token).ConfigureAwait(false);
        await foreach (var update in stream.WithCancellation(timeout.Token).ConfigureAwait(false))
        {
            timeout.Token.ThrowIfCancellationRequested();
            if (terminal) throw new AiProviderException(AiProviderErrorCode.ProtocolError);
            if (update is StreamingResponseCreatedUpdate)
            {
                if (created) throw new AiProviderException(AiProviderErrorCode.ProtocolError);
                created = true;
                continue;
            }
            if (!created) throw new AiProviderException(AiProviderErrorCode.ProtocolError);
            // The wire guard additionally checks item/part identity, ordering, final snapshots and unknown events.
            switch (update)
            {
                case StreamingResponseOutputTextDeltaUpdate text:
                    if (string.IsNullOrEmpty(text.Delta)) break;
                    characters = checked(characters + text.Delta.Length);
                    if (characters > AiProviderExecution.MaxTextChars) throw new AiProviderException(AiProviderErrorCode.ResponseTooLarge);
                    yield return AiProviderEvent.Delta(text.Delta);
                    break;
                case StreamingResponseRefusalDeltaUpdate or StreamingResponseRefusalDoneUpdate:
                    refused = true;
                    break;
                case StreamingResponseContentPartAddedUpdate part when part.Part.Kind == ResponseContentPartKind.Refusal:
                    refused = true;
                    break;
                case StreamingResponseCompletedUpdate:
                    terminal = true;
                    break;
                case StreamingResponseIncompleteUpdate:
                    terminal = true;
                    error = observer.Responses!.TerminalError;
                    finish = error == AiProviderErrorCode.Refused ? AiProviderFinishReason.Refused : AiProviderFinishReason.OutputLimit;
                    break;
                case StreamingResponseFailedUpdate:
                    throw new AiProviderException(observer.Responses!.TerminalError);
                case StreamingResponseErrorUpdate:
                    throw new AiProviderException(AiProviderErrorCode.ProtocolError);
                case StreamingResponseInProgressUpdate or StreamingResponseOutputItemAddedUpdate or StreamingResponseOutputItemDoneUpdate or
                    StreamingResponseContentPartAddedUpdate or StreamingResponseContentPartDoneUpdate or StreamingResponseOutputTextDoneUpdate or
                    StreamingResponseReasoningSummaryPartAddedUpdate or StreamingResponseReasoningSummaryPartDoneUpdate or
                    StreamingResponseReasoningSummaryTextDeltaUpdate or StreamingResponseReasoningSummaryTextDoneUpdate or
                    StreamingResponseReasoningTextDeltaUpdate or StreamingResponseReasoningTextDoneUpdate:
                    break;
                default:
                    throw new AiProviderException(AiProviderErrorCode.UnsupportedContent);
            }
        }
        if (!observer.Complete || !created || !terminal) throw new AiProviderException(AiProviderErrorCode.StreamInterrupted);
        if (refused) { finish = AiProviderFinishReason.Refused; error = AiProviderErrorCode.Refused; }
        if (finish == AiProviderFinishReason.Completed && characters == 0) throw new AiProviderException(AiProviderErrorCode.StreamInterrupted);
        yield return AiProviderEvent.Finish(finish, observer.Usage, error);
    }
}

/// <summary>
/// Additional wire-level safety checks, not a replacement for SDK parsing. In particular the SDK can ignore unknown
/// event/item discriminators, and its integer defaults cannot distinguish absent usage. Retains only bounded draft text.
/// </summary>
internal sealed class AiResponsesStreamState
{
    private sealed class Part(string type)
    {
        internal readonly string Type = type;
        internal readonly StringBuilder Text = new();
        internal bool Done, Closed;
    }
    private sealed class OutputItem(string id, string type)
    {
        internal readonly string Id = id;
        internal readonly string Type = type;
        internal readonly List<Part> Parts = []; // Output content for items; hidden summary parts for reasoning.
        internal readonly List<Part> ReasoningText = [];
        internal bool Closed;
        internal string Status = "in_progress";
    }
    private readonly List<OutputItem> items = [];
    private string? responseId;
    private int sequence = -1, characters;
    internal AiProviderErrorCode TerminalError { get; private set; }
    internal long? InputTokens { get; private set; }
    internal long? OutputTokens { get; private set; }

    internal bool Observe(JsonElement root, string eventName)
    {
        string type = String(root, "type");
        KnownEventFields(root, type);
        int next = -1;
        if (eventName != type || !root.TryGetProperty("sequence_number", out var seq) || !seq.TryGetInt32(out next) || next < 0 || next <= sequence)
            Fail();
        sequence = next;
        if (type == "error") throw new AiProviderException(ErrorCode(OptionalString(root, "code")));
        if (type == "response.created")
        {
            if (responseId is not null) Fail();
            var response = Object(root, "response");
            responseId = Identifier(response, "id");
            if (String(response, "object") != "response" || String(response, "status") != "in_progress" || Array(response, "output").GetArrayLength() != 0) Fail();
            return false;
        }
        if (responseId is null) Fail();
        switch (type)
        {
            case "response.in_progress":
                var progress = Response(root);
                if (items.Count != 0 || String(progress, "status") != "in_progress" || Array(progress, "output").GetArrayLength() != 0) Fail();
                break;
            case "response.output_item.added":
                if (Index(root, "output_index") != items.Count || items.Count >= 1024 || (items.Count > 0 && !items[^1].Closed)) Fail();
                var item = Object(root, "item");
                string itemType = ItemType(item);
                string id = Identifier(item, "id");
                if (items.Any(m => m.Id == id) || ItemStatus(item, itemType, "in_progress") != "in_progress" ||
                    Array(item, itemType == "reasoning" ? "summary" : "content").GetArrayLength() != 0) Fail();
                items.Add(new(id, itemType));
                break;
            case "response.content_part.added":
                var message = ActiveItem(root, "message");
                if (Index(root, "content_index") != message.Parts.Count || message.Parts.Count >= 1024 || (message.Parts.Count > 0 && !message.Parts[^1].Closed)) Fail();
                var content = Object(root, "part");
                string partType = PartType(content);
                if (String(content, partType == "refusal" ? "refusal" : "text").Length != 0) Fail();
                message.Parts.Add(new(partType));
                break;
            case "response.output_text.delta":
            case "response.refusal.delta":
                var deltaPart = ActivePart(root, type == "response.refusal.delta" ? "refusal" : "output_text");
                Append(deltaPart, String(root, "delta"));
                break;
            case "response.output_text.done":
            case "response.refusal.done":
                bool refusal = type == "response.refusal.done";
                var donePart = ActivePart(root, refusal ? "refusal" : "output_text");
                TextDone(donePart, String(root, refusal ? "refusal" : "text"));
                break;
            case "response.content_part.done":
                var active = ActivePart(root);
                if (!active.Done) Fail();
                PartSnapshot(Object(root, "part"), active);
                active.Closed = true;
                break;
            case "response.reasoning_summary_part.added":
                var reasoning = ActiveItem(root, "reasoning");
                if (Index(root, "summary_index") != reasoning.Parts.Count || reasoning.Parts.Count >= 1024 || (reasoning.Parts.Count > 0 && !reasoning.Parts[^1].Closed)) Fail();
                var summary = Object(root, "part");
                if (PartType(summary, reasoning: true) != "summary_text" || String(summary, "text").Length != 0) Fail();
                reasoning.Parts.Add(new("summary_text"));
                break;
            case "response.reasoning_summary_text.delta":
                Append(ActiveSummary(root), String(root, "delta"));
                break;
            case "response.reasoning_summary_text.done":
                TextDone(ActiveSummary(root), String(root, "text"));
                break;
            case "response.reasoning_summary_part.done":
                var summaryPart = ActiveSummary(root);
                if (!summaryPart.Done) Fail();
                PartSnapshot(Object(root, "part"), summaryPart);
                summaryPart.Closed = true;
                break;
            case "response.reasoning_text.delta":
                Append(ActiveReasoningText(root), String(root, "delta"));
                break;
            case "response.reasoning_text.done":
                var rawReasoning = ActiveReasoningText(root);
                TextDone(rawReasoning, String(root, "text"));
                rawReasoning.Closed = true;
                break;
            case "response.output_item.done":
                int index = Index(root, "output_index");
                if (index >= items.Count || items[index].Closed || (items[index].Type == "message" && items[index].Parts.Count == 0) ||
                    items[index].Parts.Any(p => !p.Closed) || items[index].ReasoningText.Any(p => !p.Closed)) Fail();
                var completedItem = Object(root, "item");
                ItemSnapshot(completedItem, items[index]);
                string status = ItemStatus(completedItem, items[index].Type, "completed");
                if (status is not ("completed" or "incomplete")) Fail();
                items[index].Status = status;
                items[index].Closed = true;
                break;
            case "response.completed":
            case "response.incomplete":
            case "response.failed":
                var final = Response(root);
                string expected = type["response.".Length..];
                if (String(final, "status") != expected) Fail();
                if (final.TryGetProperty("usage", out var usage))
                {
                    InputTokens = Token(usage, "input_tokens");
                    OutputTokens = Token(usage, "output_tokens");
                }
                if (type == "response.failed")
                {
                    var failure = Object(final, "error");
                    TerminalError = ErrorCode(OptionalString(failure, "code"));
                    return true; // Failed streams need not close active draft parts.
                }
                if (items.Any(m => !m.Closed) || (type == "response.completed" && items.Any(m => m.Status != "completed"))) Fail();
                if (final.TryGetProperty("error", out var unexpectedError) && unexpectedError.ValueKind != JsonValueKind.Null) Fail();
                var output = Array(final, "output");
                if (output.GetArrayLength() != items.Count) Fail();
                for (int i = 0; i < items.Count; i++)
                {
                    ItemSnapshot(output[i], items[i]);
                    if (ItemStatus(output[i], items[i].Type, "completed") != items[i].Status) Fail();
                }
                if (type == "response.incomplete")
                {
                    string reason = String(Object(final, "incomplete_details"), "reason");
                    TerminalError = reason switch
                    {
                        "max_output_tokens" => AiProviderErrorCode.OutputLimit,
                        "content_filter" => AiProviderErrorCode.Refused,
                        _ => throw new AiProviderException(AiProviderErrorCode.ProtocolError),
                    };
                }
                else if (final.TryGetProperty("incomplete_details", out var details) && details.ValueKind != JsonValueKind.Null) Fail();
                return true;
            default:
                throw new AiProviderException(AiProviderErrorCode.UnsupportedContent);
        }
        return false;
    }

    private JsonElement Response(JsonElement root)
    {
        var response = Object(root, "response");
        if (String(response, "object") != "response" || Identifier(response, "id") != responseId) Fail();
        return response;
    }
    private OutputItem ActiveItem(JsonElement root, string type)
    {
        int index = Index(root, "output_index");
        if (index >= items.Count || items[index].Closed || Identifier(root, "item_id") != items[index].Id || items[index].Type != type) Fail();
        return items[index];
    }
    private Part ActivePart(JsonElement root, string? type = null)
    {
        var message = ActiveItem(root, "message");
        int index = Index(root, "content_index");
        if (index >= message.Parts.Count || message.Parts[index].Closed || (type is not null && message.Parts[index].Type != type)) Fail();
        return message.Parts[index];
    }
    private Part ActiveSummary(JsonElement root)
    {
        var item = ActiveItem(root, "reasoning");
        int index = Index(root, "summary_index");
        if (index >= item.Parts.Count || item.Parts[index].Closed) Fail();
        return item.Parts[index];
    }
    private Part ActiveReasoningText(JsonElement root)
    {
        var item = ActiveItem(root, "reasoning");
        int index = Index(root, "content_index");
        if (index == item.ReasoningText.Count && index < 1024 && (index == 0 || item.ReasoningText[^1].Closed)) item.ReasoningText.Add(new("reasoning_text"));
        if (index >= item.ReasoningText.Count || item.ReasoningText[index].Closed) Fail();
        return item.ReasoningText[index];
    }
    private void Append(Part part, string text)
    {
        if (part.Done) Fail();
        characters = checked(characters + text.Length);
        if (characters > AiProviderExecution.MaxTextChars) throw new AiProviderException(AiProviderErrorCode.ResponseTooLarge);
        part.Text.Append(text);
    }
    private static void TextDone(Part part, string text)
    {
        if (part.Done || text != part.Text.ToString()) Fail();
        part.Done = true;
    }
    private static void ItemSnapshot(JsonElement item, OutputItem state)
    {
        if (ItemType(item) != state.Type || Identifier(item, "id") != state.Id) Fail();
        var parts = Array(item, state.Type == "reasoning" ? "summary" : "content");
        if (parts.GetArrayLength() != state.Parts.Count) Fail();
        for (int i = 0; i < state.Parts.Count; i++) PartSnapshot(parts[i], state.Parts[i]);
    }
    private static string ItemStatus(JsonElement item, string type, string absentReasoningStatus) =>
        type == "reasoning" && (!item.TryGetProperty("status", out var status) || status.ValueKind == JsonValueKind.Null) ? absentReasoningStatus : String(item, "status");
    private static string ItemType(JsonElement item)
    {
        string type = String(item, "type");
        if (type is not ("message" or "reasoning")) throw new AiProviderException(AiProviderErrorCode.UnsupportedContent);
        if (type == "message")
        {
            KnownFields(item, "id", "type", "role", "status", "content");
            if (String(item, "role") != "assistant") Fail();
        }
        else
        {
            KnownFields(item, "id", "type", "status", "summary", "encrypted_content");
            if (item.TryGetProperty("encrypted_content", out var encrypted) && encrypted.ValueKind is not (JsonValueKind.Null or JsonValueKind.String)) Fail();
        }
        return type;
    }
    private static string PartType(JsonElement part, bool reasoning = false)
    {
        string type = String(part, "type");
        if (reasoning ? type != "summary_text" : type is not ("output_text" or "refusal")) throw new AiProviderException(AiProviderErrorCode.UnsupportedContent);
        KnownFields(part, "type", type == "refusal" ? "refusal" : "text", "annotations", "logprobs");
        if (part.TryGetProperty("annotations", out var annotations) && (annotations.ValueKind != JsonValueKind.Array || annotations.GetArrayLength() != 0))
            throw new AiProviderException(AiProviderErrorCode.UnsupportedContent);
        return type;
    }
    private static void PartSnapshot(JsonElement part, Part state)
    {
        if (PartType(part, state.Type == "summary_text") != state.Type || String(part, state.Type == "refusal" ? "refusal" : "text") != state.Text.ToString()) Fail();
    }
    private static void KnownEventFields(JsonElement root, string type)
    {
        string[] fields = type switch
        {
            "response.created" or "response.in_progress" or "response.completed" or "response.incomplete" or "response.failed" => ["response"],
            "response.output_item.added" or "response.output_item.done" => ["output_index", "item"],
            "response.content_part.added" or "response.content_part.done" => ["item_id", "output_index", "content_index", "part"],
            "response.output_text.delta" => ["item_id", "output_index", "content_index", "delta", "logprobs"],
            "response.output_text.done" => ["item_id", "output_index", "content_index", "text", "logprobs"],
            "response.refusal.delta" or "response.reasoning_text.delta" => ["item_id", "output_index", "content_index", "delta"],
            "response.refusal.done" => ["item_id", "output_index", "content_index", "refusal"],
            "response.reasoning_text.done" => ["item_id", "output_index", "content_index", "text"],
            "response.reasoning_summary_part.added" or "response.reasoning_summary_part.done" => ["item_id", "output_index", "summary_index", "part"],
            "response.reasoning_summary_text.delta" => ["item_id", "output_index", "summary_index", "delta"],
            "response.reasoning_summary_text.done" => ["item_id", "output_index", "summary_index", "text"],
            "error" => ["code", "message", "param"],
            _ => throw new AiProviderException(AiProviderErrorCode.UnsupportedContent),
        };
        KnownFields(root, ["type", "sequence_number", "obfuscation", .. fields]);
    }
    private static void KnownFields(JsonElement element, params string[] names)
    {
        var seen = new HashSet<string>(StringComparer.Ordinal);
        foreach (var field in element.EnumerateObject())
        {
            if (!seen.Add(field.Name)) Fail();
            if (!names.Contains(field.Name, StringComparer.Ordinal)) throw new AiProviderException(AiProviderErrorCode.UnsupportedContent);
        }
    }
    private static string Identifier(JsonElement parent, string name)
    {
        string value = String(parent, name);
        if (value.Length is 0 or > 512 || value.Any(char.IsControl)) Fail();
        return value;
    }
    private static int Index(JsonElement parent, string name)
    {
        if (!parent.TryGetProperty(name, out var value) || !value.TryGetInt32(out int index) || index < 0) throw new AiProviderException(AiProviderErrorCode.ProtocolError);
        return index;
    }
    private static JsonElement Object(JsonElement parent, string name) => Element(parent, name, JsonValueKind.Object);
    private static JsonElement Array(JsonElement parent, string name) => Element(parent, name, JsonValueKind.Array);
    private static JsonElement Element(JsonElement parent, string name, JsonValueKind kind)
    {
        if (!parent.TryGetProperty(name, out var value) || value.ValueKind != kind) throw new AiProviderException(AiProviderErrorCode.ProtocolError);
        return value;
    }
    private static string String(JsonElement parent, string name) => Element(parent, name, JsonValueKind.String).GetString()!;
    private static string? OptionalString(JsonElement parent, string name) => parent.TryGetProperty(name, out var value) && value.ValueKind == JsonValueKind.String ? value.GetString() : null;
    private static long? Token(JsonElement usage, string name) => usage.ValueKind == JsonValueKind.Object && usage.TryGetProperty(name, out var value) &&
        value.ValueKind == JsonValueKind.Number && value.TryGetInt64(out long number) && number >= 0 ? number : null;
    private static void Fail() => throw new AiProviderException(AiProviderErrorCode.ProtocolError);
    internal static AiProviderErrorCode ErrorCode(string? code) => code switch
    {
        "invalid_api_key" or "authentication_error" => AiProviderErrorCode.Authentication,
        "permission_denied" or "permission_error" => AiProviderErrorCode.PermissionDenied,
        "rate_limit_exceeded" or "rate_limit_error" or "insufficient_quota" => AiProviderErrorCode.RateLimited,
        "server_error" or "overloaded_error" or "api_error" => AiProviderErrorCode.ServiceUnavailable,
        "invalid_request_error" => AiProviderErrorCode.InvalidRequest,
        _ => AiProviderErrorCode.ProtocolError,
    };
}
#pragma warning restore OPENAI001
