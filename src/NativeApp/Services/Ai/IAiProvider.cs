using WechatMemory.NativeApp.Models;

namespace WechatMemory.NativeApp.Services.Ai;

public interface IAiProvider
{
    AiProtocolKind Protocol { get; }
    IAsyncEnumerable<AiProviderEvent> StreamAsync(AiProviderSettings settings, AiProviderRequest request, CancellationToken cancellationToken = default);
}

public interface IAiProviderFactory
{
    IAiProvider GetProvider(AiProtocolKind protocol);
}

public sealed class AiProviderFactory : IAiProviderFactory
{
    public IAiProvider GetProvider(AiProtocolKind protocol) => protocol switch
    {
        AiProtocolKind.OpenAiCompatible => new OpenAiCompatibleProvider(),
        AiProtocolKind.Anthropic => new AnthropicProvider(),
        _ => throw new AiProviderException(AiProviderErrorCode.InvalidConfiguration),
    };
}

/// <summary>No constructor/startup networking. Only this explicit operation sends fixed synthetic text.</summary>
public sealed class AiConnectionTester(IAiProviderFactory providers)
{
    public const string SyntheticSystemPrompt = "This is a synthetic connection test. Reply with OK only.";
    public const string SyntheticUserPrompt = "Synthetic connection test: 2 + 2 = 4. Reply OK.";

    public async Task<AiProviderEvent> TestAsync(AiProviderSettings settings, bool userConfirmed, CancellationToken cancellationToken = default)
    {
        if (!userConfirmed) return AiProviderEvent.Finish(AiProviderFinishReason.Error, error: AiProviderErrorCode.ConsentRequired);
        AiProviderEvent? terminal = null;
        await foreach (var item in providers.GetProvider(settings.Protocol).StreamAsync(settings,
            new(SyntheticSystemPrompt, SyntheticUserPrompt, Math.Min(128, settings.MaxOutputTokens)), cancellationToken).ConfigureAwait(false))
        {
            if (item.Kind == AiProviderEventKind.Finished) terminal = item;
        }
        return terminal ?? AiProviderEvent.Finish(AiProviderFinishReason.Interrupted, error: AiProviderErrorCode.StreamInterrupted);
    }
}

public interface IAiSecretProtector
{
    byte[] Protect(byte[] plaintext);
    byte[] Unprotect(byte[] ciphertext);
}

public interface IAiSettingsStore
{
    AiSettingsSnapshot Current { get; }
    Task<AiSettingsSnapshot> LoadAsync(CancellationToken cancellationToken = default);
    /// <summary>Changes receive new versions. Keys remain memory-only unless RememberApiKey is true.</summary>
    Task<AiSettingsSnapshot> SaveAsync(AiSettingsSnapshot settings, CancellationToken cancellationToken = default);
}
