using System.Collections.Immutable;
using System.Text.Json.Serialization;

namespace WechatMemory.NativeApp.Models;

public enum AiProtocolKind { OpenAiCompatible, Anthropic }
public enum AiOpenAiApiKind { ChatCompletions, Responses }

/// <summary>Explicit header values are credentials: never include them in diagnostics or ordinary JSON.</summary>
public sealed record AiRequestHeader(string Name, [property: JsonIgnore] string Value)
{
    public override string ToString() => "AiRequestHeader { [private header] }";
}

public sealed record AiModelOption(string Id, string DisplayName)
{
    public override string ToString() => Id;
}

/// <summary>Explicit, immutable application profile. Never serialize/log credentials or use SDK defaults.</summary>
public sealed record AiProviderSettings(
    AiProtocolKind Protocol,
    string Endpoint,
    string Model,
    [property: JsonIgnore] string ApiKey,
    long Version = 0,
    bool AllowLoopbackHttp = false,
    bool RememberApiKey = false,
    int ContextTokenLimit = 16000,
    int MaxOutputTokens = 2048,
    AiOpenAiApiKind OpenAiApi = AiOpenAiApiKind.ChatCompletions,
    [property: JsonIgnore] ImmutableArray<AiRequestHeader> CustomHeaders = default,
    bool RememberCustomHeaders = false)
{
    public override string ToString() => $"AiProviderSettings {{ Protocol = {Protocol}, Version = {Version} }}";
}

public sealed record AiSettingsSnapshot(
    AiProtocolKind ActiveProtocol,
    AiProviderSettings OpenAiCompatible,
    AiProviderSettings Anthropic,
    long Version = 0)
{
    [JsonIgnore] public AiProviderSettings ActiveProfile => ActiveProtocol == AiProtocolKind.Anthropic ? Anthropic : OpenAiCompatible;
    public static AiSettingsSnapshot Empty => new(AiProtocolKind.OpenAiCompatible,
        new(AiProtocolKind.OpenAiCompatible, "https://api.openai.com/v1", "", ""),
        new(AiProtocolKind.Anthropic, "https://api.anthropic.com", "", ""));
    public override string ToString() => $"AiSettingsSnapshot {{ ActiveProtocol = {ActiveProtocol}, Version = {Version} }}";
}

/// <summary>One independent, already-authorized text request; no tools, old history, media or remote counting.</summary>
public sealed record AiProviderRequest(string SystemPrompt, string UserPrompt, int MaxOutputTokens = 2048)
{
    public override string ToString() => "AiProviderRequest { [private text] }";
}

public sealed record AiTokenUsage(long? InputTokens, long? OutputTokens);
public enum AiProviderEventKind { TextDelta, Finished }
public enum AiProviderFinishReason { Completed, OutputLimit, Refused, UnsupportedContent, Interrupted, Cancelled, Error }
public enum AiProviderErrorCode
{
    None, InvalidConfiguration, ConsentRequired, Authentication, PermissionDenied, RateLimited,
    InvalidRequest, ServiceUnavailable, Network, Timeout, ProtocolError, StreamInterrupted,
    UnsupportedContent, Refused, OutputLimit, Cancelled, ResponseTooLarge, SettingsReadFailed,
    SettingsWriteFailed, KeyProtectionFailed,
}

/// <summary>Exactly one Finished event on normal enumeration, including safe failure/cancellation. Deltas are drafts.</summary>
public sealed record AiProviderEvent(
    AiProviderEventKind Kind,
    string Text = "",
    AiProviderFinishReason? FinishReason = null,
    AiTokenUsage? Usage = null,
    AiProviderErrorCode ErrorCode = AiProviderErrorCode.None)
{
    public bool IsSuccess => Kind == AiProviderEventKind.Finished && FinishReason == AiProviderFinishReason.Completed && ErrorCode == AiProviderErrorCode.None;
    public string SafeMessage => AiProviderErrors.Message(ErrorCode);
    public override string ToString() => $"AiProviderEvent {{ Kind = {Kind}, FinishReason = {FinishReason}, ErrorCode = {ErrorCode} }}";
    public static AiProviderEvent Delta(string text) => new(AiProviderEventKind.TextDelta, text);
    public static AiProviderEvent Finish(AiProviderFinishReason reason, AiTokenUsage? usage = null, AiProviderErrorCode error = AiProviderErrorCode.None)
        => new(AiProviderEventKind.Finished, FinishReason: reason, Usage: usage, ErrorCode: error);
}

public static class AiProviderErrors
{
    public static string Message(AiProviderErrorCode code) => code switch
    {
        AiProviderErrorCode.None => "",
        AiProviderErrorCode.InvalidConfiguration => "请检查协议、服务地址、模型、密钥及预算设置。",
        AiProviderErrorCode.ConsentRequired => "请先明确确认此次连接测试。",
        AiProviderErrorCode.Authentication => "服务认证失败，请检查密钥。",
        AiProviderErrorCode.PermissionDenied => "服务拒绝访问，请检查权限。",
        AiProviderErrorCode.RateLimited => "服务限流；未自动重试，请稍后手动重试。",
        AiProviderErrorCode.InvalidRequest => "服务不接受此次请求或参数，请检查模型与兼容性。",
        AiProviderErrorCode.ServiceUnavailable => "服务暂不可用；未自动重试。",
        AiProviderErrorCode.Network => "模型连接失败，请检查网络与服务地址。",
        AiProviderErrorCode.Timeout => "模型请求超时；未自动重试。",
        AiProviderErrorCode.ProtocolError => "服务响应不符合受支持的文本流协议。",
        AiProviderErrorCode.StreamInterrupted => "响应未完整结束；现有文字仅为未完成草稿。",
        AiProviderErrorCode.UnsupportedContent => "服务返回了不支持的非文本内容；结果未完成。",
        AiProviderErrorCode.Refused => "模型拒绝了此次请求；未自动切换模型或服务。",
        AiProviderErrorCode.OutputLimit => "输出达到长度上限；结果未完成。",
        AiProviderErrorCode.Cancelled => "已停止接收；已发送的数据无法撤回，服务端仍可能处理或计费。",
        AiProviderErrorCode.ResponseTooLarge => "模型响应超出本地预算；结果未完成。",
        AiProviderErrorCode.SettingsReadFailed => "无法读取 AI 设置，请重新配置。",
        AiProviderErrorCode.SettingsWriteFailed => "无法保存 AI 设置；未更新当前配置。",
        AiProviderErrorCode.KeyProtectionFailed => "无法保护或解密密钥，请重新输入或仅在内存中使用。",
        _ => "AI 操作失败。",
    };
}

/// <summary>Only fixed safe code/message; never attach an SDK exception as InnerException.</summary>
public sealed class AiProviderException(AiProviderErrorCode code) : Exception(AiProviderErrors.Message(code))
{
    public AiProviderErrorCode Code { get; } = code;
}
