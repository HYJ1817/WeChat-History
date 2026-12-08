using System.Text.Json;
using System.Text.Json.Nodes;
using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services;
using Xunit;

namespace NativeApp.Tests;

public sealed class MessageBodyWorkflowTests
{
    private static ChatMessage Message => new("same", "Synthetic", "2026-01-01T00:00:00Z", new string('x', 1024), "text")
    {
        RowToken = "physical-row", ContentLength = 9000, ContentHash = new string('a', 64),
    };

    [Theory]
    [InlineData("sourceSessionId")]
    [InlineData("rowToken")]
    [InlineData("bodyHash")]
    [InlineData("field")]
    [InlineData("offset")]
    [InlineData("totalCharacters")]
    [InlineData("nextOffset")]
    [InlineData("text")]
    public async Task InvalidChunkCannotChangeIdentityOrSkipText(string mutate)
    {
        var peer = new Peer((command, payload) =>
        {
            Assert.Equal("get_message_body", command);
            var node = Reply();
            node[mutate] = mutate switch
            {
                "offset" => JsonValue.Create(1), "nextOffset" => JsonValue.Create(8193),
                "totalCharacters" => JsonValue.Create(9999), "text" => JsonValue.Create("short"),
                _ => JsonValue.Create("changed"),
            };
            return JsonSerializer.SerializeToElement(node);
        });
        var error = await Assert.ThrowsAsync<WorkerException>(() => new MessageBodyWorkflow()
            .ReadAsync(peer, "offline", "source-instance", Message, "content", 0));
        Assert.Equal("PROTOCOL_ERROR", error.Code);
    }

    [Fact]
    public async Task ChunkCountsUnicodeScalarsAndAllowsExactFinalBoundary()
    {
        var peer = new Peer((_, payload) =>
        {
            Assert.Equal(8192, payload.GetProperty("offset").GetInt32());
            var node = Reply();
            node["offset"] = 8192;
            node["text"] = string.Concat(Enumerable.Repeat("🙂", 808));
            node["nextOffset"] = null;
            return JsonSerializer.SerializeToElement(node);
        });
        var part = await new MessageBodyWorkflow().ReadAsync(peer, "offline", "source-instance", Message, "content", 8192);
        Assert.Null(part.NextOffset);
        Assert.Equal(1616, part.Text.Length);
        Assert.Equal(9000, part.TotalCharacters);
    }

    [Fact]
    public void PresentationCloneHasNoBodyReadCapability()
    {
        var cloned = Message with { Content = "display only" };
        Assert.Null(cloned.RowToken);
        Assert.False(cloned.HasContentPreview);
    }

    private static JsonObject Reply() => new()
    {
        ["sourceSessionId"] = "source-instance", ["rowToken"] = "physical-row", ["field"] = "content",
        ["bodyHash"] = new string('a', 64), ["offset"] = 0, ["totalCharacters"] = 9000,
        ["text"] = new string('x', 8192), ["nextOffset"] = 8192,
    };

    private sealed class Peer(Func<string, JsonElement, JsonElement> respond) : IWorkerRequestClient
    {
        public Task<JsonElement> RequestAsync(string command, object payload, TimeSpan? timeout = null) =>
            Task.FromResult(respond(command, JsonSerializer.SerializeToElement(payload, Protocol.Json)));
    }
}
