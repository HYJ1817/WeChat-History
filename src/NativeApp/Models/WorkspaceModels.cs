namespace WechatMemory.NativeApp.Models;

public sealed record AnnotationMessage(string Id, string Sender, string Timestamp, string Content, string Kind);
public sealed record MessageAnnotation(string EntryId, bool Favorite, List<string> Tags, string Note,
    string? Revision, Conversation? Conversation = null, AnnotationMessage? Message = null, string? UpdatedAt = null)
{
    public string Heading => $"{(Favorite ? "★ " : "")}{Conversation?.Title} · {Message?.Sender}";
    public string Preview => Message?.Content ?? "";
    public string Details => string.Join(" · ", Tags.Select(tag => "#" + tag)) +
        (Note.Length == 0 ? "" : (Tags.Count > 0 ? "\n" : "") + Note);
}
public sealed record MessageDetails(MessageAnnotation Annotation, Conversation Conversation,
    bool CanCorrect, bool CanPlay, string Transcript, string OriginalTranscript, bool IsCorrected, string TranscriptRevision);
public sealed record AnnotationPage(List<MessageAnnotation> Items, int Total, int? NextOffset);
public sealed record SavedMessageLocation(Conversation Conversation, ChatMessage Message);
public sealed record VoicePlayback(string PlaybackId, string Path, string SourceSessionId);
public sealed record IncrementalArchiveResult(string Path, int Added, int Updated, int Unchanged, int Total, long Bytes);
