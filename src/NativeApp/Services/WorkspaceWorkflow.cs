using System.Text;
using System.Text.Json;
using WechatMemory.NativeApp.Models;

namespace WechatMemory.NativeApp.Services;

/// <summary>Validates the worker boundary before local metadata or audio reaches the UI.</summary>
public static class WorkspaceWorkflow
{
    private static readonly UTF8Encoding StrictUtf8 = new(false, true);
    private static bool Digest(string? value, int length = 64) => value?.Length == length &&
        value.All(c => c is >= '0' and <= '9' or >= 'a' and <= 'f');
    private static bool Text(string? value, int max, bool empty = true) => value is not null && value.Length <= max &&
        (empty || !string.IsNullOrWhiteSpace(value)) && !value.Contains('\0') && ValidUnicode(value);
    private static bool ValidUnicode(string value)
    {
        try { _ = StrictUtf8.GetByteCount(value); return true; }
        catch (EncoderFallbackException) { return false; }
    }
    private static WorkerException Invalid() => new("PROTOCOL_ERROR", "消息资料响应的身份、字段或长度不一致，请刷新后重试。");
    private static T Parse<T>(Func<T> read)
    {
        try { return read(); }
        catch (Exception e) when (e is JsonException or KeyNotFoundException or InvalidOperationException or
            FormatException or OverflowException or ArgumentException or IOException)
        { throw new WorkerException("PROTOCOL_ERROR", "消息资料响应格式不正确。", e); }
    }
    public static void ValidateEnvelope(JsonElement value, string session, string? token = null)
    {
        if (value.ValueKind != JsonValueKind.Object || Encoding.UTF8.GetByteCount(value.GetRawText()) > 1024 * 1024 ||
            value.EnumerateObject().Select(p => p.Name).Distinct(StringComparer.Ordinal).Count() != value.EnumerateObject().Count() ||
            !value.TryGetProperty("sourceSessionId", out var source) || source.GetString() != session ||
            token is not null && (!value.TryGetProperty("rowToken", out var row) || row.GetString() != token)) throw Invalid();
    }
    private static MessageAnnotation Annotation(JsonElement element, bool stored)
    {
        var result = element.Deserialize<MessageAnnotation>(Protocol.Json) ?? throw Invalid();
        _ = element.GetProperty("favorite").GetBoolean();
        _ = element.GetProperty("revision");
        if (!Digest(result.EntryId) || result.Tags is null || result.Tags.Count > 20 ||
            result.Tags.Any(tag => !Text(tag, 40, false) || tag.Any(char.IsControl)) ||
            result.Tags.Distinct(StringComparer.Ordinal).Count() != result.Tags.Count || !Text(result.Note, 4000) ||
            result.Revision is not null && !Digest(result.Revision, 32)) throw Invalid();
        if (stored && (result.Revision is null || result.Conversation is null || result.Message is null)) throw Invalid();
        if (result.Conversation is { } c && (!Text(c.Id, 512, false) || !Text(c.Title, 256, false) ||
            c.Kind is not ("direct" or "group"))) throw Invalid();
        if (result.Message is { } m && (!Text(m.Id, 512, false) || !Text(m.Sender, 256, false) ||
            !Text(m.Content, 256) || !DateTimeOffset.TryParse(m.Timestamp, out _) ||
            m.Kind is not ("text" or "image" or "file" or "voice" or "system"))) throw Invalid();
        return result;
    }
    public static MessageDetails Details(JsonElement value, string session, string token) => Parse(() =>
    {
        ValidateEnvelope(value, session, token);
        var annotation = Annotation(value.GetProperty("annotation"), false);
        var conversation = value.GetProperty("conversation").Deserialize<Conversation>(Protocol.Json) ?? throw Invalid();
        bool correct = value.GetProperty("canCorrect").GetBoolean(), play = value.GetProperty("canPlay").GetBoolean();
        string transcript = value.GetProperty("transcript").GetString() ?? throw Invalid();
        string original = value.GetProperty("originalTranscript").GetString() ?? throw Invalid();
        string revision = value.GetProperty("transcriptRevision").GetString() ?? throw Invalid();
        if (!Text(conversation.Id, 512, false) || !Text(conversation.Title, 512, false) ||
            !Text(transcript, 16000) || !Text(original, 16000) || !Text(revision, 256)) throw Invalid();
        return new MessageDetails(annotation, conversation, correct, play, transcript, original,
            value.GetProperty("isCorrected").GetBoolean(), revision);
    });
    public static MessageAnnotation Saved(JsonElement value, string session, string? token) => Parse(() =>
    {
        ValidateEnvelope(value, session, token);
        return Annotation(value.GetProperty("annotation"), true);
    });
    public static AnnotationPage Page(JsonElement value, string session, int offset) => Parse(() =>
    {
        ValidateEnvelope(value, session);
        var array = value.GetProperty("items");
        if (array.ValueKind != JsonValueKind.Array || array.GetArrayLength() > 50) throw Invalid();
        var items = array.EnumerateArray().Select(item => Annotation(item, true)).ToList();
        int total = value.GetProperty("total").GetInt32();
        int? next = value.GetProperty("nextOffset").ValueKind == JsonValueKind.Null ? null : value.GetProperty("nextOffset").GetInt32();
        if (total < 0 || total < offset + items.Count || items.Select(item => item.EntryId).Distinct().Count() != items.Count ||
            next != (offset + items.Count < total ? offset + items.Count : (int?)null) ||
            next is not null && items.Count == 0) throw Invalid();
        return new AnnotationPage(items, total, next);
    });
    public static SavedMessageLocation Opened(JsonElement value, string session, MessageAnnotation entry) => Parse(() =>
    {
        ValidateEnvelope(value, session);
        if (value.GetProperty("entryId").GetString() != entry.EntryId) throw Invalid();
        var conversation = value.GetProperty("conversation").Deserialize<Conversation>(Protocol.Json) ?? throw Invalid();
        var raw = value.GetProperty("message");
        var message = raw.Deserialize<ChatMessage>(Protocol.Json) ?? throw Invalid();
        message = MessageProjectionReader.Read(raw, message);
        if (conversation.Id != entry.Conversation?.Id || message.Id != entry.Message?.Id ||
            string.IsNullOrWhiteSpace(message.RowToken) || !DateTimeOffset.TryParse(message.Timestamp, out _) ||
            !Text(message.Content, 128 * 1024) || !Text(message.Sender, 4096, false)) throw Invalid();
        return new SavedMessageLocation(conversation, message);
    });
    public static VoicePlayback Playback(JsonElement value, string session, string rowToken, string? workerRoot) => Parse(() =>
    {
        ValidateEnvelope(value, session, rowToken);
        string id = value.GetProperty("playbackId").GetString() ?? throw Invalid();
        string path = value.GetProperty("path").GetString() ?? throw Invalid();
        if (!Digest(id, 32) || workerRoot is null || !Path.IsPathFullyQualified(path) ||
            !string.Equals(Path.GetFullPath(path), Path.Combine(Path.GetFullPath(workerRoot), "playback", id + ".wav"),
                StringComparison.OrdinalIgnoreCase) || !File.Exists(path) ||
            (File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0 || new FileInfo(path).Length > 64 * 1024 * 1024) throw Invalid();
        return new VoicePlayback(id, path, session);
    });
    public static IncrementalArchiveResult Archive(JsonElement value, string session, string expectedPath) => Parse(() =>
    {
        ValidateEnvelope(value, session);
        var result = value.Deserialize<IncrementalArchiveResult>(Protocol.Json) ?? throw Invalid();
        if (!string.Equals(result.Path, expectedPath, StringComparison.OrdinalIgnoreCase) ||
            result.Added < 0 || result.Updated < 0 || result.Unchanged < 0 || result.Total < 0 || result.Total > 200000 ||
            (long)result.Added + result.Updated + result.Unchanged > result.Total || result.Bytes is < 1 or > 64 * 1024 * 1024)
            throw Invalid();
        return result;
    });
}
