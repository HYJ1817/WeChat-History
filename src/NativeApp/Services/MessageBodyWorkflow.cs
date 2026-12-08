using System.Text;
using System.Text.Json;
using WechatMemory.NativeApp.Models;

namespace WechatMemory.NativeApp.Services;

public sealed record MessageBodyChunk(string Text, int Offset, int TotalCharacters, int? NextOffset)
{
    public string PositionLabel => $"第 {Offset + 1:N0}–{Offset + Text.EnumerateRunes().Count():N0} 字符 / 共 {TotalCharacters:N0} 字符";
}

/// <summary>One bounded Unicode-scalar slice; never concatenates the full body in the UI.</summary>
public sealed class MessageBodyWorkflow
{
    public const int ChunkCharacters = 8192;

    public async Task<MessageBodyChunk> ReadAsync(IWorkerRequestClient worker, string source, string sourceSessionId,
        ChatMessage message, string field, int offset)
    {
        string? hash = field == "content" ? message.ContentHash : field == "transcript" ? message.TranscriptHash : null;
        int? total = field == "content" ? message.ContentLength : field == "transcript" ? message.TranscriptLength : null;
        if (source is not ("demo" or "offline" or "wechat4") || string.IsNullOrWhiteSpace(sourceSessionId) ||
            string.IsNullOrWhiteSpace(message.RowToken) || total is null or <= 0 || hash is null || offset < 0 || offset >= total)
            throw Invalid();
        MessageProjectionReader.Validate(message);
        var result = await worker.RequestAsync("get_message_body", new
        {
            source, sourceSessionId, rowToken = message.RowToken, field, bodyHash = hash, offset, limit = ChunkCharacters,
        }, TimeSpan.FromSeconds(60)).ConfigureAwait(false);
        try
        {
            if (result.ValueKind != JsonValueKind.Object || Encoding.UTF8.GetByteCount(result.GetRawText()) > 64 * 1024 ||
                result.EnumerateObject().Select(p => p.Name).Distinct(StringComparer.Ordinal).Count() != result.EnumerateObject().Count() ||
                result.GetProperty("sourceSessionId").GetString() != sourceSessionId ||
                result.GetProperty("rowToken").GetString() != message.RowToken || result.GetProperty("field").GetString() != field ||
                result.GetProperty("bodyHash").GetString() != hash || result.GetProperty("offset").GetInt32() != offset ||
                result.GetProperty("totalCharacters").GetInt32() != total)
                throw Invalid();
            string text = result.GetProperty("text").GetString() ?? throw Invalid();
            int count = text.EnumerateRunes().Count();
            int expected = Math.Min(ChunkCharacters, total.Value - offset);
            if (count != expected || text.Any(char.IsSurrogate) && !IsValidUnicode(text)) throw Invalid();
            int end = offset + count;
            int? next = result.GetProperty("nextOffset").ValueKind == JsonValueKind.Null
                ? null : result.GetProperty("nextOffset").GetInt32();
            if (next != (end < total ? end : (int?)null)) throw Invalid();
            return new MessageBodyChunk(text, offset, total.Value, next);
        }
        catch (Exception error) when (error is JsonException or KeyNotFoundException or InvalidOperationException or FormatException or OverflowException)
        {
            throw new WorkerException("PROTOCOL_ERROR", "正文分段响应格式不正确。", error);
        }
    }

    private static bool IsValidUnicode(string text)
    {
        try { _ = new UTF8Encoding(false, true).GetByteCount(text); return true; }
        catch (EncoderFallbackException) { return false; }
    }
    private static WorkerException Invalid() => new("PROTOCOL_ERROR", "正文分段身份、位置或长度不一致，请刷新消息列表。");
}
