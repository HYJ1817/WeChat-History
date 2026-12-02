using System.Collections.Immutable;
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.RegularExpressions;
using WechatMemory.NativeApp.Models;

namespace WechatMemory.NativeApp.Services.Ai;

/// <summary>Only the explicit remember choice calls this Windows-specific implementation.</summary>
public sealed class WindowsDpapiSecretProtector : IAiSecretProtector
{
    private static readonly byte[] Entropy = "WeChat-History/AI/provider-keys/v1"u8.ToArray();
    public byte[] Protect(byte[] plaintext)
    {
        if (!OperatingSystem.IsWindows()) throw new AiProviderException(AiProviderErrorCode.KeyProtectionFailed);
        try { return ProtectedData.Protect(plaintext, Entropy, DataProtectionScope.CurrentUser); }
        catch { throw new AiProviderException(AiProviderErrorCode.KeyProtectionFailed); }
    }
    public byte[] Unprotect(byte[] ciphertext)
    {
        if (!OperatingSystem.IsWindows()) throw new AiProviderException(AiProviderErrorCode.KeyProtectionFailed);
        try { return ProtectedData.Unprotect(ciphertext, Entropy, DataProtectionScope.CurrentUser); }
        catch { throw new AiProviderException(AiProviderErrorCode.KeyProtectionFailed); }
    }
}

/// <summary>
/// No network or environment-based credentials. Non-secret JSON and DPAPI bytes are separate.
/// A generation-named key blob is written first, then an atomic metadata rename commits the pair.
/// A failed write never replaces Current; disabling remember unlinks and removes the old key blob.
/// </summary>
public sealed class AiSettingsStore : IAiSettingsStore
{
    private const int Schema = 2;
    private const int MaxFileBytes = 256 * 1024;
    private readonly string settingsPath;
    private readonly IAiSecretProtector protector;
    private readonly SemaphoreSlim gate = new(1, 1);
    private static readonly JsonSerializerOptions Json = new() { PropertyNamingPolicy = JsonNamingPolicy.CamelCase };
    private string? committedKeyFile;
    public AiSettingsSnapshot Current { get; private set; } = AiSettingsSnapshot.Empty;

    public AiSettingsStore(string settingsPath, IAiSecretProtector? protector = null)
    {
        try { this.settingsPath = Path.GetFullPath(settingsPath); }
        catch { throw new AiProviderException(AiProviderErrorCode.SettingsReadFailed); }
        this.protector = protector ?? new WindowsDpapiSecretProtector();
    }

    public async Task<AiSettingsSnapshot> LoadAsync(CancellationToken cancellationToken = default)
    {
        await gate.WaitAsync(cancellationToken).ConfigureAwait(false);
        try
        {
            if (!File.Exists(settingsPath)) return Current;
            var envelope = JsonSerializer.Deserialize<SettingsEnvelope>(await ReadBounded(settingsPath, cancellationToken).ConfigureAwait(false), Json);
            if (envelope is null || envelope.Schema is not (1 or Schema) || envelope.Version < 0 ||
                !Enum.IsDefined(envelope.ActiveProtocol) || envelope.OpenAiCompatible is null || envelope.Anthropic is null)
                throw new AiProviderException(AiProviderErrorCode.SettingsReadFailed);
            SecretProfiles? secrets = null;
            if (envelope.KeyFile is not null)
            {
                byte[]? plaintext = null;
                try
                {
                    var encrypted = await ReadBounded(KeyPath(envelope.KeyFile), cancellationToken).ConfigureAwait(false);
                    plaintext = protector.Unprotect(encrypted);
                    if (plaintext.Length > MaxFileBytes) throw new AiProviderException(AiProviderErrorCode.KeyProtectionFailed);
                    secrets = JsonSerializer.Deserialize<SecretProfiles>(plaintext, Json) ?? throw new AiProviderException(AiProviderErrorCode.KeyProtectionFailed);
                }
                catch (OperationCanceledException) { throw; }
                catch { throw new AiProviderException(AiProviderErrorCode.KeyProtectionFailed); }
                finally { if (plaintext is not null) CryptographicOperations.ZeroMemory(plaintext); }
            }
            var openAi = envelope.OpenAiCompatible.ToSettings(AiProtocolKind.OpenAiCompatible,
                envelope.OpenAiCompatible.RememberApiKey ? secrets?.OpenAiCompatible ?? "" : "",
                envelope.OpenAiCompatible.RememberCustomHeaders ? secrets?.OpenAiHeaders?.Select(h => h.ToHeader()).ToImmutableArray() ?? [] : []);
            var anthropic = envelope.Anthropic.ToSettings(AiProtocolKind.Anthropic,
                envelope.Anthropic.RememberApiKey ? secrets?.Anthropic ?? "" : "",
                envelope.Anthropic.RememberCustomHeaders ? secrets?.AnthropicHeaders?.Select(h => h.ToHeader()).ToImmutableArray() ?? [] : []);
            AiEndpointPolicy.Validate(openAi, requireCredentials: false);
            AiEndpointPolicy.Validate(anthropic, requireCredentials: false);
            if (openAi.Version < 0 || anthropic.Version < 0 || openAi.Version > envelope.Version || anthropic.Version > envelope.Version ||
                (openAi.RememberApiKey && string.IsNullOrEmpty(openAi.ApiKey)) ||
                (anthropic.RememberApiKey && string.IsNullOrEmpty(anthropic.ApiKey)) ||
                (openAi.RememberCustomHeaders && secrets?.OpenAiHeaders is null) ||
                (anthropic.RememberCustomHeaders && secrets?.AnthropicHeaders is null))
                throw new AiProviderException(AiProviderErrorCode.SettingsReadFailed);
            Current = new(envelope.ActiveProtocol, openAi, anthropic, envelope.Version);
            committedKeyFile = envelope.KeyFile;
            return Current;
        }
        catch (OperationCanceledException) { throw; }
        catch (AiProviderException ex) when (ex.Code is AiProviderErrorCode.KeyProtectionFailed or AiProviderErrorCode.SettingsReadFailed) { throw; }
        catch { throw new AiProviderException(AiProviderErrorCode.SettingsReadFailed); }
        finally { gate.Release(); }
    }

    public async Task<AiSettingsSnapshot> SaveAsync(AiSettingsSnapshot settings, CancellationToken cancellationToken = default)
    {
        await gate.WaitAsync(cancellationToken).ConfigureAwait(false);
        string? newKeyFile = null, temp = null;
        bool committed = false;
        try
        {
            if (settings is null || !Enum.IsDefined(settings.ActiveProtocol) ||
                settings.OpenAiCompatible?.Protocol != AiProtocolKind.OpenAiCompatible || settings.Anthropic?.Protocol != AiProtocolKind.Anthropic)
                throw new AiProviderException(AiProviderErrorCode.InvalidConfiguration);
            AiEndpointPolicy.Validate(settings.OpenAiCompatible, requireCredentials: false);
            AiEndpointPolicy.Validate(settings.Anthropic, requireCredentials: false);
            AiRequestHeaderPolicy.Validate(settings.OpenAiCompatible.CustomHeaders);
            AiRequestHeaderPolicy.Validate(settings.Anthropic.CustomHeaders);
            if ((settings.OpenAiCompatible.RememberApiKey && string.IsNullOrWhiteSpace(settings.OpenAiCompatible.ApiKey)) ||
                (settings.Anthropic.RememberApiKey && string.IsNullOrWhiteSpace(settings.Anthropic.ApiKey)))
                throw new AiProviderException(AiProviderErrorCode.InvalidConfiguration);
            // Save is also safe when the caller is re-entering a key after a DPAPI load failure,
            // or did not call Load: inspect only our metadata, never decrypt the previous secret.
            long previousVersion = Current.Version;
            if (File.Exists(settingsPath))
            {
                var previous = JsonSerializer.Deserialize<SettingsEnvelope>(await ReadBounded(settingsPath, cancellationToken).ConfigureAwait(false), Json);
                if (previous is null || previous.Schema is not (1 or Schema) || previous.Version < 0)
                    throw new AiProviderException(AiProviderErrorCode.SettingsReadFailed);
                if (previous.KeyFile is not null) _ = KeyPath(previous.KeyFile);
                committedKeyFile = previous.KeyFile;
                previousVersion = Math.Max(previousVersion, previous.Version);
            }
            long version = checked(previousVersion + 1);
            // Conservative: every explicit save invalidates existing confirmation, even if only the active protocol changed.
            var next = new AiSettingsSnapshot(settings.ActiveProtocol,
                settings.OpenAiCompatible with { Version = version }, settings.Anthropic with { Version = version }, version);
            Directory.CreateDirectory(Path.GetDirectoryName(settingsPath)!);
            if (next.OpenAiCompatible.RememberApiKey || next.Anthropic.RememberApiKey ||
                next.OpenAiCompatible.RememberCustomHeaders || next.Anthropic.RememberCustomHeaders)
            {
                byte[] plaintext = JsonSerializer.SerializeToUtf8Bytes(new SecretProfiles(
                    next.OpenAiCompatible.RememberApiKey ? next.OpenAiCompatible.ApiKey : null,
                    next.Anthropic.RememberApiKey ? next.Anthropic.ApiKey : null,
                    next.OpenAiCompatible.RememberCustomHeaders ? StoredHeader.From(next.OpenAiCompatible.CustomHeaders) : null,
                    next.Anthropic.RememberCustomHeaders ? StoredHeader.From(next.Anthropic.CustomHeaders) : null), Json);
                byte[] encrypted;
                try { encrypted = protector.Protect(plaintext); }
                catch { throw new AiProviderException(AiProviderErrorCode.KeyProtectionFailed); }
                finally { CryptographicOperations.ZeroMemory(plaintext); }
                if (encrypted.Length > MaxFileBytes) throw new AiProviderException(AiProviderErrorCode.KeyProtectionFailed);
                newKeyFile = $"ai-keys-{Guid.NewGuid():N}.bin";
                await WriteNew(KeyPath(newKeyFile), encrypted, cancellationToken).ConfigureAwait(false);
            }
            var envelope = new SettingsEnvelope(Schema, next.Version, next.ActiveProtocol,
                PlainProfile.From(next.OpenAiCompatible), PlainProfile.From(next.Anthropic), newKeyFile);
            byte[] metadata = JsonSerializer.SerializeToUtf8Bytes(envelope, Json);
            temp = settingsPath + $".{Guid.NewGuid():N}.tmp";
            await WriteNew(temp, metadata, cancellationToken).ConfigureAwait(false);
            cancellationToken.ThrowIfCancellationRequested();
            File.Move(temp, settingsPath, overwrite: true);
            committed = true;
            var oldKeyFile = committedKeyFile;
            Current = next;
            committedKeyFile = newKeyFile;
            if (oldKeyFile is not null && oldKeyFile != newKeyFile) DeleteOwnedFile(KeyPath(oldKeyFile));
            return Current;
        }
        catch (OperationCanceledException) { throw; }
        catch (AiProviderException) { throw; }
        catch { throw new AiProviderException(AiProviderErrorCode.SettingsWriteFailed); }
        finally
        {
            if (temp is not null) DeleteOwnedFile(temp);
            if (!committed && newKeyFile is not null) DeleteOwnedFile(KeyPath(newKeyFile));
            gate.Release();
        }
    }

    private string KeyPath(string name)
    {
        if (!Regex.IsMatch(name, "\\Aai-keys-[a-f0-9]{32}\\.bin\\z", RegexOptions.CultureInvariant))
            throw new AiProviderException(AiProviderErrorCode.SettingsReadFailed);
        return Path.Combine(Path.GetDirectoryName(settingsPath)!, name);
    }
    private static void DeleteOwnedFile(string path) { try { File.Delete(path); } catch { /* no raw filesystem error in logs */ } }
    private static async Task<byte[]> ReadBounded(string path, CancellationToken ct)
    {
        await using var file = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read, 4096, useAsync: true);
        if (file.Length > MaxFileBytes) throw new AiProviderException(AiProviderErrorCode.SettingsReadFailed);
        byte[] bytes = new byte[checked((int)file.Length)];
        await file.ReadExactlyAsync(bytes, ct).ConfigureAwait(false);
        if (file.ReadByte() != -1) throw new AiProviderException(AiProviderErrorCode.SettingsReadFailed);
        return bytes;
    }
    private static async Task WriteNew(string path, byte[] bytes, CancellationToken ct)
    {
        if (bytes.Length > MaxFileBytes) throw new AiProviderException(AiProviderErrorCode.SettingsWriteFailed);
        await using var file = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.None, 4096, useAsync: true);
        await file.WriteAsync(bytes, ct).ConfigureAwait(false);
        await file.FlushAsync(ct).ConfigureAwait(false);
    }

    private sealed record SecretProfiles(string? OpenAiCompatible, string? Anthropic, StoredHeader[]? OpenAiHeaders = null, StoredHeader[]? AnthropicHeaders = null);
    private sealed record StoredHeader(string Name, string Value)
    {
        public AiRequestHeader ToHeader() => new(Name, Value);
        public static StoredHeader[] From(ImmutableArray<AiRequestHeader> headers) =>
            headers.IsDefault ? [] : headers.Select(h => new StoredHeader(h.Name, h.Value)).ToArray();
    }
    private sealed record SettingsEnvelope(int Schema, long Version, AiProtocolKind ActiveProtocol, PlainProfile OpenAiCompatible, PlainProfile Anthropic, string? KeyFile);
    private sealed record PlainProfile(string Endpoint, string Model, long Version, bool AllowLoopbackHttp, bool RememberApiKey, int ContextTokenLimit, int MaxOutputTokens,
        AiOpenAiApiKind OpenAiApi = AiOpenAiApiKind.ChatCompletions, bool RememberCustomHeaders = false)
    {
        public static PlainProfile From(AiProviderSettings p) => new(p.Endpoint, p.Model, p.Version, p.AllowLoopbackHttp, p.RememberApiKey,
            p.ContextTokenLimit, p.MaxOutputTokens, p.OpenAiApi, p.RememberCustomHeaders);
        public AiProviderSettings ToSettings(AiProtocolKind protocol, string key, ImmutableArray<AiRequestHeader> headers) =>
            new(protocol, Endpoint, Model, key, Version, AllowLoopbackHttp, RememberApiKey, ContextTokenLimit, MaxOutputTokens,
                OpenAiApi, headers, RememberCustomHeaders);
    }
}
