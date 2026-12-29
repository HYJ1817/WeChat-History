using System.Runtime.InteropServices;
using System.Text;
using Microsoft.Win32.SafeHandles;

namespace WechatMemory.NativeApp.Services;

public enum PickerOperation { ImportJson, Export, TargetFolder, ObsidianVault, AiMarkdown, Archive }

/// <summary>Separate shell history per operation; demo history is also unique to this process.</summary>
public static class PickerSettingsIdentifiers
{
    // Created only for demo use. 30 random hexadecimal characters + 2 operation
    // characters = exactly 32 ASCII characters, stable for this demo process.
    private static readonly Lazy<string> DemoSession = new(() => Guid.NewGuid().ToString("N")[..30]);

    public static string For(PickerOperation operation, bool demoMode)
    {
        if (!Enum.IsDefined(operation)) throw new ArgumentOutOfRangeException(nameof(operation));
        return demoMode ? DemoSession.Value + ((int)operation).ToString("x2") : "WechatMemory." + operation + ".v1";
    }
}

/// <summary>
/// SuggestedFolder is only a UI hint, never an access boundary. In demo mode,
/// validate the explicit fixture before constructing a picker and validate the
/// returned path again immediately before handing it to the view model.
/// Production selections are not restricted to the demo directory.
/// </summary>
public sealed class PickerPathPolicy
{
    public const string FailureMessage = "演示文件选择需要显式合成 JSON 文件及其普通本地目录；路径无效或不受支持。";
    private readonly string? _fixturePath;
    private readonly FileIdentity? _rootIdentity;
    private readonly FileIdentity? _fixtureIdentity;
    private readonly char? _rootDrive;
    public string? SuggestedFolder { get; }

    private PickerPathPolicy(string? fixturePath, string? root, FileIdentity? rootIdentity, FileIdentity? fixtureIdentity, char? rootDrive) =>
        (_fixturePath, SuggestedFolder, _rootIdentity, _fixtureIdentity, _rootDrive) =
        (fixturePath, root, rootIdentity, fixtureIdentity, rootDrive);

    public static PickerPathPolicy Create(bool demoMode, string? demoPath)
    {
        if (!demoMode) return new(null, null, null, null, null);
        string fixture = CanonicalLocalPath(demoPath);
        string root = Path.GetDirectoryName(fixture) ?? throw InvalidPath();
        char drive = char.ToUpperInvariant(fixture[0]);

        using var session = new PathValidationSession();
        PathValidationResult rootResult = session.ValidatePath(root, PathKind.Directory, allowMissingLeaf: false, drive, boundary: null);
        FileIdentity rootIdentity = rootResult.FinalIdentity ?? throw InvalidPath();
        PathValidationResult fixtureResult = session.ValidatePath(fixture, PathKind.File, allowMissingLeaf: false, drive, rootIdentity);
        if (!fixtureResult.ContainsBoundary || fixtureResult.FinalIdentity is not FileIdentity fixtureIdentity) throw InvalidPath();
        return new(fixture, root, rootIdentity, fixtureIdentity, drive);
    }

    public string ValidateOpenFile(string? path)
    {
        if (_fixturePath is null) return RequireKnownPath(path);
        using var session = new PathValidationSession();
        RevalidateFixture(session);
        string full = CanonicalLocalPath(path);
        PathValidationResult result = session.ValidatePath(full, PathKind.File, allowMissingLeaf: false, _rootDrive!.Value, _rootIdentity);
        if (!result.ContainsBoundary || result.FinalIdentity is null) throw InvalidPath();
        return full;
    }

    public string ValidateSaveFile(string? path)
    {
        if (_fixturePath is null) return RequireKnownPath(path);
        using var session = new PathValidationSession();
        RevalidateFixture(session);
        string full = CanonicalLocalPath(path);
        PathValidationResult result = session.ValidatePath(full, PathKind.File, allowMissingLeaf: true, _rootDrive!.Value, _rootIdentity);
        if (!result.ContainsBoundary) throw InvalidPath();
        return full;
    }

    public string ValidateFolder(string? path)
    {
        if (_fixturePath is null) return RequireKnownPath(path);
        using var session = new PathValidationSession();
        RevalidateFixture(session);
        string full = CanonicalLocalPath(path);
        PathValidationResult result = session.ValidatePath(full, PathKind.Directory, allowMissingLeaf: false, _rootDrive!.Value, _rootIdentity);
        if (!result.ContainsBoundary) throw InvalidPath();
        return full;
    }

    private void RevalidateFixture(PathValidationSession session)
    {
        PathValidationResult fixture = session.ValidatePath(_fixturePath!, PathKind.File, allowMissingLeaf: false, _rootDrive!.Value, _rootIdentity);
        if (!fixture.ContainsBoundary || fixture.FinalIdentity != _fixtureIdentity) throw InvalidPath();
    }

    private static string RequireKnownPath(string? path) =>
        string.IsNullOrWhiteSpace(path) ? throw new IOException("文件选择器未返回可用的文件系统路径。") : path;

    private static string CanonicalLocalPath(string? path)
    {
        // Accept drive-qualified DOS paths only. This rejects relative, UNC,
        // extended/device namespaces and alternate data streams before any IO.
        if (string.IsNullOrWhiteSpace(path) || path.Length < 3 || !char.IsAsciiLetter(path[0]) ||
            path[1] != ':' || (path[2] != '\\' && path[2] != '/') || path.AsSpan(2).Contains(':')) throw InvalidPath();
        foreach (string segment in path[3..].Replace('/', '\\').Split('\\'))
        {
            if (segment.Length == 0 || segment is "." or "..") continue;
            if (segment.EndsWith(' ') || segment.EndsWith('.') || segment.Any(ch => ch < 32 || "<>\"|?*".Contains(ch))) throw InvalidPath();
            string stem = segment.Split('.')[0];
            if (stem.Equals("CON", StringComparison.OrdinalIgnoreCase) || stem.Equals("PRN", StringComparison.OrdinalIgnoreCase) ||
                stem.Equals("AUX", StringComparison.OrdinalIgnoreCase) || stem.Equals("NUL", StringComparison.OrdinalIgnoreCase) ||
                ((stem.StartsWith("COM", StringComparison.OrdinalIgnoreCase) || stem.StartsWith("LPT", StringComparison.OrdinalIgnoreCase)) &&
                 stem.Length == 4 && "123456789¹²³".Contains(stem[3]))) throw InvalidPath();
        }
        try { return Path.TrimEndingDirectorySeparator(Path.GetFullPath(path).Replace('/', '\\')); }
        catch (Exception ex) when (ex is ArgumentException or NotSupportedException or IOException) { throw InvalidPath(); }
    }

    internal readonly record struct FileIdentity(ulong VolumeSerialNumber, ulong FileIdLow, ulong FileIdHigh);

    internal static bool ContainsFileIdentity(IEnumerable<FileIdentity> identities, FileIdentity expected) => identities.Contains(expected);

    internal static void RequireVolumeRootDirectory(bool isDirectorySelection, bool allowMissingLeaf)
    {
        if (!isDirectorySelection || allowMissingLeaf) throw InvalidPath();
    }

    internal static bool IsProvenLocalFixedVolume(uint driveType, string? deviceTarget)
    {
        const uint DriveFixed = 3;
        const string LocalDiskPrefix = @"\Device\HarddiskVolume";
        if (driveType != DriveFixed || deviceTarget is null ||
            !deviceTarget.StartsWith(LocalDiskPrefix, StringComparison.OrdinalIgnoreCase)) return false;
        ReadOnlySpan<char> number = deviceTarget.AsSpan(LocalDiskPrefix.Length);
        return !number.IsEmpty && number.ToString().All(ch => ch is >= '0' and <= '9');
    }

    private static void RequireLocalFixedVolume(string path)
    {
        string root = Path.GetPathRoot(path) ?? throw InvalidPath();
        if (!OperatingSystem.IsWindows() || root.Length < 3) throw InvalidPath();
        try
        {
            var target = new StringBuilder(32768);
            uint driveType = GetDriveTypeW(root);
            uint targetLength = QueryDosDeviceW(root[..2], target, target.Capacity);
            if (targetLength == 0 || !IsProvenLocalFixedVolume(driveType, target.ToString())) throw InvalidPath();
        }
        catch (Exception ex) when (ex is DllNotFoundException or EntryPointNotFoundException or MarshalDirectiveException)
        {
            throw InvalidPath();
        }
    }

    private enum PathKind { File, Directory }

    private readonly record struct PathValidationResult(FileIdentity? FinalIdentity, bool ContainsBoundary);

    private sealed class PathValidationSession : IDisposable
    {
        private const uint FileReadAttributes = 0x00000080;
        private const uint ShareRead = 0x00000001;
        private const uint ShareWrite = 0x00000002;
        private const uint OpenExisting = 3;
        private const uint FileFlagOpenReparsePoint = 0x00200000;
        private const uint FileFlagBackupSemantics = 0x02000000;
        private const int ErrorFileNotFound = 2;
        private const uint FileAttributeTagInfoClass = 9;
        private const uint FileIdInfoClass = 18;

        private readonly Dictionary<string, OpenedPath> _opened = new(StringComparer.Ordinal);
        private readonly List<SafeFileHandle> _handles = [];

        public PathValidationResult ValidatePath(string path, PathKind kind, bool allowMissingLeaf, char requiredDrive, FileIdentity? boundary)
        {
            string full = CanonicalLocalPath(path);
            RequireLocalFixedVolume(full); // Must precede every path-based filesystem operation.
            string volumeRoot = Path.GetPathRoot(full) ?? throw InvalidPath();
            if (volumeRoot.Length < 3 || char.ToUpperInvariant(volumeRoot[0]) != requiredDrive) throw InvalidPath();

            var ancestors = new List<FileIdentity>();
            string current = volumeRoot;
            OpenedPath root = OpenRequired(current);
            RequireDirectory(root);
            ancestors.Add(root.Identity);

            string[] segments = full[volumeRoot.Length..].Split('\\', StringSplitOptions.RemoveEmptyEntries);
            if (segments.Length == 0)
            {
                RequireVolumeRootDirectory(kind == PathKind.Directory, allowMissingLeaf);
                return new(root.Identity, boundary is FileIdentity rootBoundary && ContainsFileIdentity(ancestors, rootBoundary));
            }

            for (int i = 0; i < segments.Length; i++)
            {
                bool isLeaf = i == segments.Length - 1;
                current = Path.Combine(current, segments[i]);
                OpenedPath? item = isLeaf && allowMissingLeaf ? OpenOptionalLeaf(current) : OpenRequired(current);
                if (item is null)
                    return new(null, boundary is FileIdentity missingBoundary && ContainsFileIdentity(ancestors, missingBoundary));

                if (!isLeaf || kind == PathKind.Directory) RequireDirectory(item);
                else RequireOrdinaryFileAttributes(item.Attributes);
                ancestors.Add(item.Identity);
            }

            return new(ancestors[^1], boundary is FileIdentity expected && ContainsFileIdentity(ancestors, expected));
        }

        private OpenedPath OpenRequired(string path) => Open(path, allowMissingLeaf: false) ?? throw InvalidPath();

        private OpenedPath? OpenOptionalLeaf(string path) => Open(path, allowMissingLeaf: true);

        private OpenedPath? Open(string path, bool allowMissingLeaf)
        {
            if (_opened.TryGetValue(path, out OpenedPath? cached)) return cached;
            SafeFileHandle handle = CreateFileW(path, FileReadAttributes, ShareRead | ShareWrite, IntPtr.Zero,
                OpenExisting, FileFlagBackupSemantics | FileFlagOpenReparsePoint, IntPtr.Zero);
            if (handle.IsInvalid)
            {
                int error = Marshal.GetLastWin32Error();
                handle.Dispose();
                if (allowMissingLeaf && error == ErrorFileNotFound) return null;
                throw InvalidPath();
            }

            try
            {
                if (!GetFileAttributeTagInfo(handle, FileAttributeTagInfoClass, out FileAttributeTagInfo attributes,
                        (uint)Marshal.SizeOf<FileAttributeTagInfo>()) ||
                    !GetFileIdInfo(handle, FileIdInfoClass, out FileIdInfo fileId, (uint)Marshal.SizeOf<FileIdInfo>()) ||
                    fileId.VolumeSerialNumber == 0 || (fileId.FileIdLow == 0 && fileId.FileIdHigh == 0)) throw InvalidPath();

                var opened = new OpenedPath(handle,
                    new FileIdentity(fileId.VolumeSerialNumber, fileId.FileIdLow, fileId.FileIdHigh),
                    (FileAttributes)attributes.FileAttributes);
                _handles.Add(handle);
                _opened.Add(path, opened);
                return opened;
            }
            catch
            {
                handle.Dispose();
                throw;
            }
        }

        private static void RequireDirectory(OpenedPath item)
        {
            if ((item.Attributes & FileAttributes.Directory) == 0 ||
                (item.Attributes & (FileAttributes.ReparsePoint | FileAttributes.Device)) != 0) throw InvalidPath();
        }

        public void Dispose()
        {
            for (int i = _handles.Count - 1; i >= 0; i--) _handles[i].Dispose();
            _handles.Clear();
            _opened.Clear();
        }

        private sealed record OpenedPath(SafeFileHandle Handle, FileIdentity Identity, FileAttributes Attributes);

        [StructLayout(LayoutKind.Sequential)]
        private struct FileAttributeTagInfo
        {
            public uint FileAttributes;
            public uint ReparseTag;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct FileIdInfo
        {
            public ulong VolumeSerialNumber;
            public ulong FileIdLow;
            public ulong FileIdHigh;
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true, EntryPoint = "CreateFileW")]
        private static extern SafeFileHandle CreateFileW(string fileName, uint desiredAccess, uint shareMode,
            IntPtr securityAttributes, uint creationDisposition, uint flagsAndAttributes, IntPtr templateFile);

        [DllImport("kernel32.dll", SetLastError = true, EntryPoint = "GetFileInformationByHandleEx")]
        [return: MarshalAs(UnmanagedType.Bool)]
        private static extern bool GetFileAttributeTagInfo(SafeFileHandle file, uint informationClass,
            out FileAttributeTagInfo information, uint bufferSize);

        [DllImport("kernel32.dll", SetLastError = true, EntryPoint = "GetFileInformationByHandleEx")]
        [return: MarshalAs(UnmanagedType.Bool)]
        private static extern bool GetFileIdInfo(SafeFileHandle file, uint informationClass,
            out FileIdInfo information, uint bufferSize);
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, EntryPoint = "GetDriveTypeW")]
    private static extern uint GetDriveTypeW(string rootPathName);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true, EntryPoint = "QueryDosDeviceW")]
    private static extern uint QueryDosDeviceW(string deviceName, StringBuilder targetPath, int maxChars);

    internal static void RequireOrdinaryFileAttributes(FileAttributes attributes)
    {
        if ((attributes & (FileAttributes.Directory | FileAttributes.ReparsePoint | FileAttributes.Device)) != 0) throw InvalidPath();
    }

    private static IOException InvalidPath() => new(FailureMessage);
}
