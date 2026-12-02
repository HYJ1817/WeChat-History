using System.Net;
using System.Text;
using System.Text.Json;
using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services.Ai;
using Xunit;

namespace NativeApp.Tests;

public sealed class AiResponsesProviderTests
{
    internal static AiProviderSettings Settings => AiProviderTests.Settings(AiProtocolKind.OpenAiCompatible) with { OpenAiApi = AiOpenAiApiKind.Responses };
    internal static Task<List<AiProviderEvent>> Collect(HttpMessageHandler handler, AiProviderSettings? settings = null, CancellationToken token = default) =>
        AiProviderTests.Collect(new OpenAiCompatibleProvider(handler), settings ?? Settings, token);

    [Fact]
    public async Task ExplicitResponsesDispatchUsesOfficialSdkTextInputWithoutServerHistoryOrStorage()
    {
        using var handler = new AiProviderTests.FakeHandler(Fixture());
        var events = await Collect(handler);
        Assert.True(events[^1].IsSuccess, events[^1].SafeMessage);
        Assert.Equal("合成 OK", string.Concat(events.Select(e => e.Text)));
        Assert.Equal(new AiTokenUsage(8, 2), events[^1].Usage);
        Assert.Equal(1, handler.Calls);
        Assert.Equal("https://synthetic.example/compatible/v1/responses", handler.LastUri);
        Assert.Equal("Bearer synthetic-private-key", handler.Headers["Authorization"]);
        using var json = JsonDocument.Parse(handler.Body!);
        var body = json.RootElement;
        Assert.Equal("synthetic-model", body.GetProperty("model").GetString());
        Assert.True(body.GetProperty("stream").GetBoolean());
        Assert.False(body.GetProperty("store").GetBoolean());
        Assert.Equal(128, body.GetProperty("max_output_tokens").GetInt32());
        foreach (string forbidden in new[] { "previous_response_id", "background", "conversation", "tools", "messages" })
            Assert.False(body.TryGetProperty(forbidden, out _), forbidden);
        var input = body.GetProperty("input");
        Assert.Equal(2, input.GetArrayLength());
        Assert.Equal("system", input[0].GetProperty("role").GetString());
        Assert.Equal("user", input[1].GetProperty("role").GetString());
        Assert.All(input.EnumerateArray(), m => Assert.Equal("input_text", m.GetProperty("content")[0].GetProperty("type").GetString()));
        Assert.DoesNotContain("synthetic-private-key", handler.Body!);
    }

    [Theory]
    [InlineData("absent", null, null)]
    [InlineData("partial", 8L, null)]
    [InlineData("invalid", null, null)]
    [InlineData("zero", 0L, 0L)]
    public async Task TerminalWireUsagePreservesUnknownInsteadOfSdkDefaultZero(string kind, long? input, long? output)
    {
        object? usage = kind switch
        {
            "partial" => new { input_tokens = 8 },
            "invalid" => new { input_tokens = -1, output_tokens = -1, total_tokens = -2 },
            "zero" => new { input_tokens = 0, output_tokens = 0, total_tokens = 0 },
            _ => null,
        };
        using var handler = new AiProviderTests.FakeHandler(Fixture(usage: usage, includeUsage: kind != "absent"));
        var events = await Collect(handler);
        Assert.True(events[^1].IsSuccess, events[^1].SafeMessage);
        Assert.Equal(input is null && output is null ? null : new AiTokenUsage(input, output), events[^1].Usage);
    }

    [Theory]
    [InlineData("max_output_tokens", AiProviderFinishReason.OutputLimit, AiProviderErrorCode.OutputLimit)]
    [InlineData("content_filter", AiProviderFinishReason.Refused, AiProviderErrorCode.Refused)]
    [InlineData("future_reason", AiProviderFinishReason.Error, AiProviderErrorCode.ProtocolError)]
    public async Task IncompleteNeverCompletes(string reason, AiProviderFinishReason finish, AiProviderErrorCode error)
    {
        using var handler = new AiProviderTests.FakeHandler(Fixture(status: "incomplete", reason: reason));
        var events = await Collect(handler);
        Assert.Equal(finish, events[^1].FinishReason);
        Assert.Equal(error, events[^1].ErrorCode);
        Assert.False(events[^1].IsSuccess);
        Assert.Equal(1, handler.Calls);
    }

    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public async Task RefusalPartsAreNotEmittedAsTextEvenWhenMixedWithNormalOutput(bool mixed)
    {
        using var handler = new AiProviderTests.FakeHandler(Fixture(refusal: true, mixed: mixed));
        var events = await Collect(handler);
        Assert.Equal(AiProviderFinishReason.Refused, events[^1].FinishReason);
        Assert.Equal(AiProviderErrorCode.Refused, events[^1].ErrorCode);
        Assert.DoesNotContain("private refusal", string.Concat(events.Select(e => e.Text)));
        Assert.Equal(mixed ? "合成 OK" : "", string.Concat(events.Select(e => e.Text)));
    }

    [Theory]
    [InlineData("failed", "rate_limit_exceeded", AiProviderErrorCode.RateLimited)]
    [InlineData("failed", "server_error", AiProviderErrorCode.ServiceUnavailable)]
    [InlineData("error", "invalid_api_key", AiProviderErrorCode.Authentication)]
    [InlineData("error", "future_error", AiProviderErrorCode.ProtocolError)]
    public async Task TerminalErrorsStaySafeAndNeverRetry(string type, string code, AiProviderErrorCode expected)
    {
        var fixture = new Events();
        fixture.Start();
        fixture.Add(type == "error" ? "error" : "response.failed", type == "error" ?
            new { code, message = "private synthetic-private-key", param = (string?)null } :
            (object)new { response = Response("failed", [], error: new { code, message = "private synthetic-private-key" }) });
        using var handler = new AiProviderTests.FakeHandler(fixture.ToString());
        var events = await Collect(handler);
        Assert.Equal(expected, events[^1].ErrorCode);
        Assert.DoesNotContain("private", events[^1].SafeMessage);
        Assert.DoesNotContain("private", events[^1].ToString());
        Assert.Equal(1, handler.Calls);
    }

    [Theory]
    [InlineData(0)]
    [InlineData(1)]
    [InlineData(2)]
    [InlineData(3)]
    public async Task EofAtAnyNonterminalStageIsInterrupted(int stage)
    {
        var fixture = new Events();
        fixture.Start();
        if (stage > 0) fixture.MessageStart();
        if (stage > 1) fixture.PartStart();
        if (stage > 2) fixture.Delta("draft");
        using var handler = new AiProviderTests.FakeHandler(fixture.ToString());
        var events = await Collect(handler);
        Assert.Equal(AiProviderErrorCode.StreamInterrupted, events[^1].ErrorCode);
        Assert.Equal(1, handler.Calls);
    }

    [Theory]
    [InlineData("missing-created")]
    [InlineData("missing-item-done")]
    [InlineData("mismatched-item-id")]
    [InlineData("mismatched-content-index")]
    [InlineData("mismatched-sequence")]
    [InlineData("mismatched-snapshot")]
    [InlineData("mismatched-response-id")]
    [InlineData("mismatched-terminal-status")]
    [InlineData("mismatched-event")]
    [InlineData("missing-record-delimiter")]
    [InlineData("done-is-not-terminal")]
    [InlineData("duplicate-terminal")]
    [InlineData("late-content")]
    public async Task FramingOrderingAndSnapshotCorruptionCannotComplete(string defect)
    {
        string response = Fixture();
        response = defect switch
        {
            "missing-created" => response[(response.IndexOf("\n\n", StringComparison.Ordinal) + 2)..],
            "missing-item-done" => RemoveEvent(response, "response.output_item.done"),
            "mismatched-item-id" => response.Replace("\"item_id\":\"msg_synthetic\"", "\"item_id\":\"wrong\""),
            "mismatched-content-index" => response.Replace("\"content_index\":0", "\"content_index\":3"),
            "mismatched-sequence" => response.Replace("\"sequence_number\":3", "\"sequence_number\":0"),
            "mismatched-snapshot" => response.Replace("\"text\":\"\\u5408\\u6210 OK\"", "\"text\":\"wrong\""),
            "mismatched-response-id" => response.Replace("\"id\":\"resp_synthetic\",\"object\":\"response\",\"created_at\":0,\"status\":\"completed\"", "\"id\":\"wrong\",\"object\":\"response\",\"created_at\":0,\"status\":\"completed\""),
            "mismatched-terminal-status" => response.Replace("\"status\":\"completed\"", "\"status\":\"incomplete\""),
            "mismatched-event" => response.Replace("event: response.completed", "event: response.failed"),
            "missing-record-delimiter" => response.TrimEnd('\n'),
            "done-is-not-terminal" => RemoveEvent(response, "response.completed") + "data: [DONE]\n\n",
            "duplicate-terminal" => response + response[response.LastIndexOf("event: response.completed", StringComparison.Ordinal)..],
            "late-content" => response + "event: response.output_text.delta\ndata: {}\n\n",
            _ => throw new InvalidOperationException(),
        };
        using var handler = new AiProviderTests.FakeHandler(response);
        var events = await Collect(handler);
        Assert.False(events[^1].IsSuccess, defect);
        Assert.True(events[^1].ErrorCode is AiProviderErrorCode.ProtocolError or AiProviderErrorCode.StreamInterrupted, defect);
        Assert.Equal(1, handler.Calls);
    }

    [Theory]
    [InlineData("function_call")]
    [InlineData("web_search_call")]
    [InlineData("file_search_call")]
    [InlineData("mcp_call")]
    [InlineData("future_output")]
    public async Task NonmessageOutputsIncludingToolsFailClosed(string type)
    {
        var fixture = new Events(); fixture.Start();
        fixture.Add("response.output_item.added", new { output_index = 0, item = new { id = "tool", type, call_id = "call", name = "private tool", arguments = "{}" } });
        using var handler = new AiProviderTests.FakeHandler(fixture.ToString());
        var events = await Collect(handler);
        Assert.Equal(AiProviderErrorCode.UnsupportedContent, events[^1].ErrorCode);
        Assert.Equal(1, handler.Calls);
    }

    [Theory]
    [InlineData("response.function_call_arguments.delta")]
    [InlineData("response.output_audio.delta")]
    [InlineData("response.unknown")]
    public async Task UnknownOrToolEventsCannotBeIgnoredBySdkIntoSuccess(string type)
    {
        var fixture = new Events(); fixture.Start();
        fixture.Add(type, new { output_index = 0, item_id = "tool", delta = "private" });
        using var handler = new AiProviderTests.FakeHandler(fixture.ToString() + Fixture());
        var events = await Collect(handler);
        Assert.Equal(AiProviderErrorCode.UnsupportedContent, events[^1].ErrorCode);
    }

    [Theory]
    [InlineData("summary-and-raw")]
    [InlineData("empty")]
    [InlineData("explicit-status")]
    public async Task HiddenReasoningLifecycleNeverBecomesFinalText(string mode)
    {
        string response = Fixture(reasoning: true);
        if (mode == "empty")
        {
            foreach (string type in new[] { "response.reasoning_summary_part.added", "response.reasoning_summary_text.delta", "response.reasoning_summary_text.done", "response.reasoning_summary_part.done", "response.reasoning_text.delta", "response.reasoning_text.done" })
                response = RemoveEvent(response, type);
            response = response.Replace("\"summary\":[{\"type\":\"summary_text\",\"text\":\"private summary\"}]", "\"summary\":[]");
        }
        if (mode == "explicit-status") response = response.Replace("\"type\":\"reasoning\",\"summary\":[]", "\"type\":\"reasoning\",\"status\":\"in_progress\",\"summary\":[]")
            .Replace("\"type\":\"reasoning\",\"summary\":[{", "\"type\":\"reasoning\",\"status\":\"completed\",\"summary\":[{");
        using var handler = new AiProviderTests.FakeHandler(response);
        var events = await Collect(handler);
        Assert.True(events[^1].IsSuccess, events[^1].SafeMessage);
        Assert.Equal("合成 OK", string.Concat(events.Select(e => e.Text)));
        Assert.DoesNotContain("private", string.Concat(events.Select(e => e.Text)));
        Assert.Equal(1, handler.Calls);
    }

    [Theory]
    [InlineData("missing-summary-close")]
    [InlineData("missing-summary-text-done")]
    [InlineData("missing-raw-done")]
    [InlineData("wrong-id")]
    [InlineData("wrong-index")]
    [InlineData("wrong-snapshot")]
    [InlineData("tool-summary-part")]
    [InlineData("unknown-delta-field")]
    public async Task MalformedReasoningCannotCompleteOrLeakPrivateText(string defect)
    {
        string response = Fixture(reasoning: true);
        response = defect switch
        {
            "missing-summary-close" => RemoveEvent(response, "response.reasoning_summary_part.done"),
            "missing-summary-text-done" => RemoveEvent(response, "response.reasoning_summary_text.done"),
            "missing-raw-done" => RemoveEvent(response, "response.reasoning_text.done"),
            "wrong-id" => response.Replace("\"item_id\":\"rs_synthetic\"", "\"item_id\":\"wrong\""),
            "wrong-index" => response.Replace("\"summary_index\":0", "\"summary_index\":9"),
            "wrong-snapshot" => response.Replace("\"text\":\"private summary\"", "\"text\":\"mismatched\""),
            "tool-summary-part" => response.Replace("\"type\":\"summary_text\"", "\"type\":\"function_call\""),
            "unknown-delta-field" => response.Replace("\"delta\":\"private summary\"", "\"delta\":\"private summary\",\"tool_calls\":[]"),
            _ => throw new InvalidOperationException(),
        };
        using var handler = new AiProviderTests.FakeHandler(response);
        var events = await Collect(handler);
        Assert.False(events[^1].IsSuccess);
        Assert.True(events[^1].ErrorCode is AiProviderErrorCode.ProtocolError or AiProviderErrorCode.UnsupportedContent);
        Assert.DoesNotContain("private", string.Concat(events.Select(e => e.Text)));
    }

    [Fact]
    public async Task ReasoningAloneIsNotCompletedTextAndHiddenTextAlsoHasAnOutputBudget()
    {
        object item = new { id = "rs", type = "reasoning", summary = Array.Empty<object>() };
        var fixture = new Events(); fixture.Start();
        fixture.Add("response.output_item.added", new { output_index = 0, item });
        fixture.Add("response.output_item.done", new { output_index = 0, item });
        fixture.Add("response.completed", new { response = Response("completed", [item]) });
        using var handler = new AiProviderTests.FakeHandler(fixture.ToString());
        var events = await Collect(handler);
        Assert.Equal(AiProviderErrorCode.StreamInterrupted, events[^1].ErrorCode);
        Assert.DoesNotContain(events, e => e.Kind == AiProviderEventKind.TextDelta);

        var huge = new Events(); huge.Start(); huge.Add("response.output_item.added", new { output_index = 0, item });
        huge.Add("response.reasoning_summary_part.added", new { item_id = "rs", output_index = 0, summary_index = 0, part = new { type = "summary_text", text = "" } });
        for (int i = 0; i < 17; i++) huge.Add("response.reasoning_summary_text.delta", new { item_id = "rs", output_index = 0, summary_index = 0, delta = new string('x', 128 * 1024) });
        using var budgetHandler = new AiProviderTests.FakeHandler(huge.ToString());
        var budgetEvents = await Collect(budgetHandler);
        Assert.Equal(AiProviderErrorCode.ResponseTooLarge, budgetEvents[^1].ErrorCode);
        Assert.DoesNotContain(budgetEvents, e => e.Kind == AiProviderEventKind.TextDelta);
    }

    [Fact]
    public async Task SingleByteCrLfTransportPreservesUnicodeAndDisposesSdkResponse()
    {
        using var stream = new TestStream(Encoding.UTF8.GetBytes(Fixture().Replace("\n", "\r\n")), maxChunk: 1);
        using var handler = new StreamHandler(stream);
        var events = await Collect(handler);
        Assert.True(events[^1].IsSuccess, events[^1].SafeMessage);
        Assert.Equal("合成 OK", string.Concat(events.Select(e => e.Text)));
        Assert.True(stream.Disposed);
    }

    [Fact]
    public async Task CancellationDuringPendingSendReachesTransportWithoutRetry()
    {
        using var handler = new PendingHandler();
        using var cts = new CancellationTokenSource();
        var pending = Collect(handler, token: cts.Token);
        await handler.Entered.Task.WaitAsync(TimeSpan.FromSeconds(5));
        cts.Cancel();
        var events = await pending.WaitAsync(TimeSpan.FromSeconds(5));
        Assert.Equal(AiProviderErrorCode.Cancelled, events[^1].ErrorCode);
        Assert.True(handler.SawCancellation);
        Assert.Equal(1, handler.Calls);
    }

    [Fact]
    public async Task CancellationAfterDraftAndEarlyConsumerDisposalCloseResponse()
    {
        using var handler = new AiProviderTests.FakeHandler(Fixture());
        using var cts = new CancellationTokenSource();
        var events = new List<AiProviderEvent>();
        await foreach (var item in new OpenAiCompatibleProvider(handler).StreamAsync(Settings, new("synthetic", "synthetic", 128), cts.Token))
        {
            events.Add(item);
            if (item.Kind == AiProviderEventKind.TextDelta) cts.Cancel();
        }
        Assert.Equal(AiProviderErrorCode.Cancelled, events[^1].ErrorCode);
        Assert.Single(events, e => e.Kind == AiProviderEventKind.Finished);
        Assert.True(handler.ResponseStream!.Disposed);
        using var early = new AiProviderTests.FakeHandler(Fixture());
        await foreach (var item in new OpenAiCompatibleProvider(early).StreamAsync(Settings, new("synthetic", "synthetic", 128)))
        {
            Assert.Equal(AiProviderEventKind.TextDelta, item.Kind);
            break;
        }
        Assert.True(early.ResponseStream!.Disposed);
        Assert.Equal(1, early.Calls);
    }

    [Fact]
    public async Task BrokenTransportPreservesOnlyDraftAndMapsSafeNetworkError()
    {
        var fixture = new Events(); fixture.Start(); fixture.MessageStart(); fixture.PartStart(); fixture.Delta("draft");
        using var stream = new TestStream(Encoding.UTF8.GetBytes(fixture.ToString()), breakAtEnd: true);
        using var handler = new StreamHandler(stream);
        var events = await Collect(handler);
        Assert.Contains(events, e => e.Kind == AiProviderEventKind.TextDelta);
        Assert.Equal(AiProviderErrorCode.Network, events[^1].ErrorCode);
        Assert.DoesNotContain("private", events[^1].SafeMessage);
        Assert.Equal(1, handler.Calls);
        Assert.True(stream.Disposed);
    }

    [Theory]
    [InlineData(307, AiProviderErrorCode.ProtocolError)]
    [InlineData(401, AiProviderErrorCode.Authentication)]
    [InlineData(403, AiProviderErrorCode.PermissionDenied)]
    [InlineData(408, AiProviderErrorCode.Timeout)]
    [InlineData(429, AiProviderErrorCode.RateLimited)]
    [InlineData(503, AiProviderErrorCode.ServiceUnavailable)]
    public async Task RedirectsAndHttpErrorsNeverRetryOrLeak(int status, AiProviderErrorCode expected)
    {
        using var handler = new AiProviderTests.FakeHandler("{\"error\":{\"message\":\"private synthetic-private-key\"}}", status);
        var events = await Collect(handler);
        Assert.Equal(expected, events[^1].ErrorCode);
        Assert.Equal(1, handler.Calls);
        Assert.DoesNotContain("private", events[^1].SafeMessage);
    }

    [Fact]
    public async Task ResponseAndRecordBudgetsAreEnforcedWithoutSilentSuccess()
    {
        var fixture = new Events(); fixture.Start(); fixture.MessageStart(); fixture.PartStart();
        for (int i = 0; i < 17; i++) fixture.Delta(new string('x', 128 * 1024));
        using var outputHandler = new AiProviderTests.FakeHandler(fixture.ToString());
        var events = await Collect(outputHandler);
        Assert.Equal(AiProviderErrorCode.ResponseTooLarge, events[^1].ErrorCode);
        Assert.True(events.Sum(e => e.Text.Length) <= 2 * 1024 * 1024);
        using var recordHandler = new AiProviderTests.FakeHandler("data: " + new string('x', 512 * 1024 + 1) + "\n\n");
        Assert.Equal(AiProviderErrorCode.ResponseTooLarge, (await Collect(recordHandler))[^1].ErrorCode);
        using var errorHandler = new AiProviderTests.FakeHandler(new string('x', 256 * 1024 + 1), 500);
        Assert.Equal(AiProviderErrorCode.ResponseTooLarge, (await Collect(errorHandler))[^1].ErrorCode);
    }

    [Fact]
    public async Task PreCancellationAndMissingExplicitCredentialsSendNothing()
    {
        using var handler = new AiProviderTests.FakeHandler("");
        using var cts = new CancellationTokenSource(); cts.Cancel();
        Assert.Equal(AiProviderErrorCode.Cancelled, (await Collect(handler, token: cts.Token))[^1].ErrorCode);
        Assert.Equal(AiProviderErrorCode.InvalidConfiguration, (await Collect(handler, Settings with { ApiKey = "" }))[^1].ErrorCode);
        Assert.Equal(0, handler.Calls);
    }

    [Theory]
    [InlineData(false, AiProviderErrorCode.Timeout)]
    [InlineData(true, AiProviderErrorCode.Network)]
    public async Task SdkTransportFailuresNeverRetryOrLeak(bool network, AiProviderErrorCode expected)
    {
        using var handler = new AiProviderTests.FakeHandler("") { Failure = network ? new HttpRequestException("private synthetic failure") : new TaskCanceledException("private synthetic timeout") };
        var events = await Collect(handler);
        Assert.Equal(expected, events[^1].ErrorCode);
        Assert.DoesNotContain("private", events[^1].SafeMessage);
        Assert.Equal(1, handler.Calls);
    }

    [Fact]
    public async Task EmptyCompletedOutputAndWrongMediaTypeCannotSucceed()
    {
        var fixture = new Events(); fixture.Start(); fixture.Add("response.completed", new { response = Response("completed", []) });
        using var empty = new AiProviderTests.FakeHandler(fixture.ToString());
        Assert.Equal(AiProviderErrorCode.StreamInterrupted, (await Collect(empty))[^1].ErrorCode);
        using var html = new AiProviderTests.FakeHandler("private") { MediaType = "text/html" };
        Assert.Equal(AiProviderErrorCode.ProtocolError, (await Collect(html))[^1].ErrorCode);
    }

    internal static string Fixture(string status = "completed", string reason = "max_output_tokens", bool refusal = false,
        bool mixed = false, object? usage = null, bool includeUsage = true, bool reasoning = false)
    {
        var fixture = new Events(); fixture.Start(); fixture.Add("response.in_progress", new { response = Response("in_progress", []) });
        object? hiddenItem = null;
        if (reasoning)
        {
            fixture.Add("response.output_item.added", new { output_index = 0, item = new { id = "rs_synthetic", type = "reasoning", summary = Array.Empty<object>() } });
            fixture.Add("response.reasoning_summary_part.added", new { item_id = "rs_synthetic", output_index = 0, summary_index = 0, part = new { type = "summary_text", text = "" } });
            fixture.Add("response.reasoning_summary_text.delta", new { item_id = "rs_synthetic", output_index = 0, summary_index = 0, delta = "private summary" });
            fixture.Add("response.reasoning_summary_text.done", new { item_id = "rs_synthetic", output_index = 0, summary_index = 0, text = "private summary" });
            fixture.Add("response.reasoning_summary_part.done", new { item_id = "rs_synthetic", output_index = 0, summary_index = 0, part = new { type = "summary_text", text = "private summary" } });
            fixture.Add("response.reasoning_text.delta", new { item_id = "rs_synthetic", output_index = 0, content_index = 0, delta = "private reasoning" });
            fixture.Add("response.reasoning_text.done", new { item_id = "rs_synthetic", output_index = 0, content_index = 0, text = "private reasoning" });
            hiddenItem = new { id = "rs_synthetic", type = "reasoning", summary = new[] { new { type = "summary_text", text = "private summary" } }, encrypted_content = "private encrypted" };
            fixture.Add("response.output_item.done", new { output_index = 0, item = hiddenItem });
            fixture.MessageIndex = 1;
        }
        fixture.MessageStart();
        var parts = new List<object>();
        if (!refusal || mixed)
        {
            fixture.PartStart(); fixture.Delta("合成 OK"); fixture.PartEnd("合成 OK");
            parts.Add(TextPart("合成 OK"));
        }
        if (refusal)
        {
            int index = mixed ? 1 : 0;
            var part = new { type = "refusal", refusal = "private refusal" };
            fixture.Add("response.content_part.added", new { item_id = "msg_synthetic", output_index = fixture.MessageIndex, content_index = index, part = new { type = "refusal", refusal = "" } });
            fixture.Add("response.refusal.delta", new { item_id = "msg_synthetic", output_index = fixture.MessageIndex, content_index = index, delta = "private refusal" });
            fixture.Add("response.refusal.done", new { item_id = "msg_synthetic", output_index = fixture.MessageIndex, content_index = index, refusal = "private refusal" });
            fixture.Add("response.content_part.done", new { item_id = "msg_synthetic", output_index = fixture.MessageIndex, content_index = index, part });
            parts.Add(part);
        }
        object item = Message(parts.ToArray(), status == "incomplete" ? "incomplete" : "completed");
        fixture.Add("response.output_item.done", new { output_index = fixture.MessageIndex, item });
        var response = Response(status, hiddenItem is null ? [item] : [hiddenItem, item], reason: status == "incomplete" ? reason : null);
        if (includeUsage) response["usage"] = usage ?? new { input_tokens = 8, output_tokens = 2, total_tokens = 10 };
        fixture.Add("response." + status, new { response });
        return fixture.ToString();
    }
    private static string RemoveEvent(string response, string type) => string.Join("\n\n", response.Split("\n\n").Where(r => !r.StartsWith("event: " + type + "\n", StringComparison.Ordinal)));
    private static object TextPart(string text) => new { type = "output_text", text, annotations = Array.Empty<object>() };
    private static object Message(object[] parts, string status) => new { id = "msg_synthetic", type = "message", role = "assistant", status, content = parts };
    private static Dictionary<string, object?> Response(string status, object[] output, string? reason = null, object? error = null) => new()
    {
        ["id"] = "resp_synthetic", ["object"] = "response", ["created_at"] = 0, ["status"] = status, ["model"] = "synthetic-model", ["output"] = output,
        ["error"] = error, ["incomplete_details"] = reason is null ? null : new { reason }, ["parallel_tool_calls"] = false, ["tool_choice"] = "auto", ["tools"] = Array.Empty<object>(),
    };
    private sealed class Events
    {
        private readonly StringBuilder buffer = new();
        private int sequence;
        internal int MessageIndex;
        internal void Add(string type, object fields)
        {
            var dict = JsonSerializer.SerializeToElement(fields).EnumerateObject().ToDictionary(p => p.Name, p => p.Value);
            dict["type"] = JsonSerializer.SerializeToElement(type);
            dict["sequence_number"] = JsonSerializer.SerializeToElement(sequence++);
            buffer.Append("event: ").Append(type).Append("\ndata: ").Append(JsonSerializer.Serialize(dict)).Append("\n\n");
        }
        internal void Start() => Add("response.created", new { response = Response("in_progress", []) });
        internal void MessageStart() => Add("response.output_item.added", new { output_index = MessageIndex, item = Message([], "in_progress") });
        internal void PartStart() => Add("response.content_part.added", new { item_id = "msg_synthetic", output_index = MessageIndex, content_index = 0, part = TextPart("") });
        internal void Delta(string text) => Add("response.output_text.delta", new { item_id = "msg_synthetic", output_index = MessageIndex, content_index = 0, delta = text });
        internal void PartEnd(string text)
        {
            Add("response.output_text.done", new { item_id = "msg_synthetic", output_index = MessageIndex, content_index = 0, text });
            Add("response.content_part.done", new { item_id = "msg_synthetic", output_index = MessageIndex, content_index = 0, part = TextPart(text) });
        }
        public override string ToString() => buffer.ToString();
    }
    private sealed class TestStream(byte[] bytes, int maxChunk = int.MaxValue, bool breakAtEnd = false) : MemoryStream(bytes)
    {
        public bool Disposed { get; private set; }
        public override ValueTask<int> ReadAsync(Memory<byte> buffer, CancellationToken ct = default)
        {
            if (breakAtEnd && Position >= Length) throw new IOException("private synthetic transport failure");
            return base.ReadAsync(buffer[..Math.Min(buffer.Length, maxChunk)], ct);
        }
        public override Task<int> ReadAsync(byte[] buffer, int offset, int count, CancellationToken ct) => ReadAsync(buffer.AsMemory(offset, count), ct).AsTask();
        protected override void Dispose(bool disposing) { Disposed = true; base.Dispose(disposing); }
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
    private sealed class PendingHandler : HttpMessageHandler
    {
        public TaskCompletionSource Entered { get; } = new(TaskCreationOptions.RunContinuationsAsynchronously);
        public int Calls { get; private set; }
        public bool SawCancellation { get; private set; }
        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken ct)
        {
            Calls++; Entered.TrySetResult();
            try { await Task.Delay(Timeout.Infinite, ct); }
            catch (OperationCanceledException) { SawCancellation = ct.IsCancellationRequested; throw; }
            throw new InvalidOperationException("unreachable");
        }
    }
}
