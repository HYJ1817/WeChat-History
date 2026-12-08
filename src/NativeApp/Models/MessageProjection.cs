using System.Text.Json.Serialization;

namespace WechatMemory.NativeApp.Models;

/// <summary>
/// Optional, row-bound presentation supplied by the worker, never parsed from Content
/// or looked up by a public message ID. Missing fields keep the plain-text UI intact.
/// Names mirror the parser projection in the camelCase stdio protocol.
/// </summary>
public record MessageProjection
{
    [JsonPropertyName("displayKind")] public string? DisplayKind { get; init; }
    [JsonPropertyName("replyTo")] public string? ReplyTo { get; init; }
    [JsonPropertyName("quoteSummary")] public string? QuoteSummary { get; init; }
    [JsonPropertyName("quoteSender")] public string? QuoteSender { get; init; }
    [JsonPropertyName("forwardItems")] public IReadOnlyList<ForwardMessageItem>? ForwardItems { get; init; }
    [JsonPropertyName("parseStatus")] public string? ParseStatus { get; init; }
    [JsonPropertyName("truncated")] public bool? Truncated { get; init; }
    [JsonPropertyName("omittedCount")] public int? OmittedCount { get; init; }
    [JsonPropertyName("rowToken")] public string? RowToken { get; init; }
    [JsonPropertyName("contentLength")] public int? ContentLength { get; init; }
    [JsonPropertyName("contentHash")] public string? ContentHash { get; init; }
    [JsonPropertyName("transcriptLength")] public int? TranscriptLength { get; init; }
    [JsonPropertyName("transcriptHash")] public string? TranscriptHash { get; init; }
    [JsonIgnore] public bool HasContentPreview => ContentLength is > 0 && RowToken is not null;
    [JsonIgnore] public bool HasTranscriptPreview => TranscriptLength is > 0 && RowToken is not null;

    public MessageProjection() { }

    // A presentation clone is not the worker-issued physical row identity. Only
    // parsing a normal preview may explicitly attach its opaque token again.
    protected MessageProjection(MessageProjection other)
    {
        DisplayKind = other.DisplayKind; ReplyTo = other.ReplyTo;
        QuoteSummary = other.QuoteSummary; QuoteSender = other.QuoteSender;
        ForwardItems = other.ForwardItems; ParseStatus = other.ParseStatus;
        Truncated = other.Truncated; OmittedCount = other.OmittedCount;
        ContentLength = other.ContentLength; ContentHash = other.ContentHash;
        TranscriptLength = other.TranscriptLength; TranscriptHash = other.TranscriptHash;
    }

    public static string KindLabelFor(string? displayKind, string kind) => displayKind switch
    {
        "quote" => "引用", "forward" => "合并转发", "link" => "链接", "file" => "文件",
        "unknown" => "卡片", _ => kind switch
        {
            "image" => "图片", "file" => "文件", "voice" => "语音", "system" => "系统", _ => "文本",
        },
    };
}

public sealed record ForwardMessageItem(
    [property: JsonPropertyName("sender")] string? Sender = null,
    [property: JsonPropertyName("timestamp")] string? Timestamp = null,
    [property: JsonPropertyName("content")] string Content = "",
    [property: JsonPropertyName("displayKind")] string? DisplayKind = null,
    [property: JsonPropertyName("forwardItems")] IReadOnlyList<ForwardMessageItem>? ForwardItems = null);
