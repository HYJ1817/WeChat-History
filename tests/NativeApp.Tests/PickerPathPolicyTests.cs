using System.Diagnostics;
using WechatMemory.NativeApp.Services;
using Xunit;

namespace NativeApp.Tests;

public sealed class PickerPathPolicyTests : IDisposable
{
    private readonly string _root = Path.Combine(Path.GetTempPath(), "wechat-picker-policy-" + Guid.NewGuid().ToString("N"));
    private readonly List<string> _junctions = [];
    private readonly string _fixture;
    private string Outside => _root + "-outside";

    public PickerPathPolicyTests()
    {
        Directory.CreateDirectory(_root);
        Directory.CreateDirectory(Outside);
        _fixture = Path.Combine(_root, "fixture.synthetic.json");
        File.WriteAllText(_fixture, "{\"version\":1,\"conversations\":[]}");
    }

    private PickerPathPolicy Demo() => PickerPathPolicy.Create(true, _fixture);
    private static void Rejected(Action action) => Assert.IsAssignableFrom<IOException>(Record.Exception(action));

    [Theory]
    [InlineData(null)]
    [InlineData("")]
    [InlineData(" ")]
    [InlineData("relative.synthetic.json")]
    [InlineData("C:relative.synthetic.json")]
    [InlineData(@"\\server\share\fixture.synthetic.json")]
    [InlineData(@"\\?\C:\fixture.synthetic.json")]
    [InlineData(@"\\.\C:\fixture.synthetic.json")]
    [InlineData(@"C:\fixture.synthetic.json:stream")]
    public void InvalidDemoFixtureIsRejectedBeforeAPickerCanBeCreated(string? path) =>
        Rejected(() => PickerPathPolicy.Create(true, path));

    [Fact]
    public void MissingFixtureAndDirectoryInsteadOfFixtureAreRejected()
    {
        Rejected(() => PickerPathPolicy.Create(true, Path.Combine(_root, "missing.json")));
        Rejected(() => PickerPathPolicy.Create(true, _root));
    }

    [Fact]
    public void ValidRootIsTheCanonicalFixtureParentNotTheFixtureFile()
    {
        var paths = PickerPathPolicy.Create(true, Path.Combine(_root, ".", "fixture.synthetic.json"));
        Assert.Equal(_root, paths.SuggestedFolder);
        Assert.Equal(_fixture, paths.ValidateOpenFile(_fixture));
        Assert.Equal(_root, paths.ValidateFolder(_root));
        Assert.Equal(Path.Combine(_root, "new.md"), paths.ValidateSaveFile(Path.Combine(_root, "new.md")));
        Assert.Equal(_fixture, paths.ValidateSaveFile(_fixture)); // overwrite policy is unchanged
    }

    [Fact]
    public void FileIdentityComparisonRequiresTheBoundDirectoryIdentity()
    {
        var root = new PickerPathPolicy.FileIdentity(7, 11, 13);
        var same = new PickerPathPolicy.FileIdentity(7, 11, 13);
        var caseVariantSibling = new PickerPathPolicy.FileIdentity(7, 17, 19);
        Assert.True(PickerPathPolicy.ContainsFileIdentity([root, same], root));
        Assert.False(PickerPathPolicy.ContainsFileIdentity([caseVariantSibling], root));
    }

    [Fact]
    public void VolumeRootIsAcceptedOnlyAsAnExistingDirectorySelection()
    {
        PickerPathPolicy.RequireVolumeRootDirectory(isDirectorySelection: true, allowMissingLeaf: false);
        Rejected(() => PickerPathPolicy.RequireVolumeRootDirectory(isDirectorySelection: false, allowMissingLeaf: false));
        Rejected(() => PickerPathPolicy.RequireVolumeRootDirectory(isDirectorySelection: false, allowMissingLeaf: true));
        Rejected(() => PickerPathPolicy.RequireVolumeRootDirectory(isDirectorySelection: true, allowMissingLeaf: true));
    }

    [Fact]
    public void PathPolicyUsesKnownHandlePathsWithoutDirectoryEnumeration()
    {
        string source = File.ReadAllText(FindPickerPolicySource());
        Assert.Contains("CreateFileW", source);
        Assert.Contains("GetFileIdInfo", source);
        Assert.DoesNotContain("EnumerateFileSystemEntries", source);
        Assert.DoesNotContain("GetFileSystemEntries", source);
        Assert.DoesNotContain("Directory.Enumerate", source);
    }

    [Theory]
    [InlineData(3u, @"\Device\HarddiskVolume3", true)]
    [InlineData(3u, @"\??\C:\mapped", false)]
    [InlineData(3u, @"\Device\Mup\server\share", false)]
    [InlineData(3u, @"\Device\HarddiskVolume", false)]
    [InlineData(4u, @"\Device\Mup\server\share", false)]
    [InlineData(0u, null, false)]
    public void DemoVolumeGateAcceptsOnlyProvenFixedLocalDiskTargets(uint driveType, string? deviceTarget, bool expected) =>
        Assert.Equal(expected, PickerPathPolicy.IsProvenLocalFixedVolume(driveType, deviceTarget));

    [Theory]
    [InlineData("open")]
    [InlineData("save")]
    [InlineData("folder")]
    public void OutsideSiblingPrefixAndCanonicalTraversalAreRejected(string operation)
    {
        string outsideFile = Path.Combine(Outside, "other.json");
        File.WriteAllText(outsideFile, "{}");
        var paths = Demo();
        Action<string?> validate = operation switch
        {
            "open" => p => paths.ValidateOpenFile(p),
            "save" => p => paths.ValidateSaveFile(p),
            _ => p => paths.ValidateFolder(p),
        };
        Rejected(() => validate(operation == "folder" ? Outside : outsideFile));
        Rejected(() => validate(Path.Combine(_root, "..", Path.GetFileName(Outside), operation == "folder" ? "" : "other.json")));
    }

    [Theory]
    [InlineData(null)]
    [InlineData("")]
    [InlineData(" ")]
    [InlineData("relative")]
    [InlineData(@"\\server\share\target")]
    [InlineData(@"\\?\C:\target")]
    [InlineData(@"\\.\C:\target")]
    [InlineData(@"C:\target:stream")]
    [InlineData(@"C:\target.\file")]
    [InlineData(@"C:\NUL\file")]
    public void UnknownOrNonLocalSelectionsAreRejectedForEveryDemoOperation(string? path)
    {
        var paths = Demo();
        Rejected(() => paths.ValidateOpenFile(path));
        Rejected(() => paths.ValidateSaveFile(path));
        Rejected(() => paths.ValidateFolder(path));
    }

    [Fact]
    public void CaseInsensitiveCanonicalPathsAndNestedOrdinaryTargetsAreAccepted()
    {
        string nested = Path.Combine(_root, "nested");
        Directory.CreateDirectory(nested);
        string file = Path.Combine(nested, "selected.json");
        File.WriteAllText(file, "{}");
        var paths = Demo();
        Assert.Equal(file.ToUpperInvariant(), paths.ValidateOpenFile(file.ToUpperInvariant()));
        Assert.Equal(nested, paths.ValidateFolder(nested + Path.DirectorySeparatorChar));
        Assert.Equal(file, paths.ValidateSaveFile(file));
    }

    [Fact]
    public void NonexistentFilesAndParentsAndWrongKindsAreRejected()
    {
        var paths = Demo();
        Rejected(() => paths.ValidateOpenFile(Path.Combine(_root, "missing.json")));
        Rejected(() => paths.ValidateOpenFile(_root));
        Rejected(() => paths.ValidateFolder(_fixture));
        Rejected(() => paths.ValidateFolder(Path.Combine(_root, "missing")));
        Rejected(() => paths.ValidateSaveFile(Path.Combine(_root, "missing", "result.md")));
        string nested = Path.Combine(_root, "directory.md");
        Directory.CreateDirectory(nested);
        Rejected(() => paths.ValidateSaveFile(nested));
    }

    [Fact]
    public void FixtureIsRevalidatedAfterTheDialogReturns()
    {
        var paths = Demo();
        File.Delete(_fixture);
        Rejected(() => paths.ValidateOpenFile(Path.Combine(_root, "missing.json")));
        Rejected(() => paths.ValidateSaveFile(Path.Combine(_root, "result.md")));
        Rejected(() => paths.ValidateFolder(_root));
    }

    [Fact]
    public void FixtureBelowAReparseAncestorIsRejectedBeforePickerCreation()
    {
        string alias = Path.Combine(_root, "alias");
        Junction(alias, Outside);
        string fixture = Path.Combine(Outside, "fixture.synthetic.json");
        File.WriteAllText(fixture, "{}");
        Rejected(() => PickerPathPolicy.Create(true, Path.Combine(alias, Path.GetFileName(fixture))));
    }

    [Fact]
    public void SelectedFolderAndSaveParentWithReparseAncestorAreRejected()
    {
        var paths = Demo();
        string alias = Path.Combine(_root, "alias");
        Junction(alias, Outside);
        File.WriteAllText(Path.Combine(Outside, "selected.json"), "{}");
        Rejected(() => paths.ValidateFolder(alias));
        Rejected(() => paths.ValidateSaveFile(Path.Combine(alias, "new.md")));
        Rejected(() => paths.ValidateOpenFile(Path.Combine(alias, "selected.json")));
    }

    [Theory]
    [InlineData(FileAttributes.ReparsePoint)]
    [InlineData(FileAttributes.ReparsePoint | FileAttributes.Archive)]
    [InlineData(FileAttributes.ReparsePoint | FileAttributes.Directory)]
    [InlineData(FileAttributes.Directory)]
    [InlineData(FileAttributes.Device)]
    public void FixtureOpenAndExistingSaveShareStrictOrdinaryFileMetadataRejection(FileAttributes attributes) =>
        Rejected(() => PickerPathPolicy.RequireOrdinaryFileAttributes(attributes));

    [Fact]
    public void OrdinaryFileMetadataIsAccepted()
    {
        PickerPathPolicy.RequireOrdinaryFileAttributes(FileAttributes.Normal);
        PickerPathPolicy.RequireOrdinaryFileAttributes(FileAttributes.Archive | FileAttributes.ReadOnly);
    }

    [Fact]
    public void NonDemoSelectionsRemainUnrestrictedByDemoRoot()
    {
        var paths = PickerPathPolicy.Create(false, "invalid-unused-fixture");
        Assert.Null(paths.SuggestedFolder);
        string file = Path.Combine(Outside, "production-selection.json");
        Assert.Equal(file, paths.ValidateOpenFile(file));
        Assert.Equal(file, paths.ValidateSaveFile(file));
        Assert.Equal(Outside, paths.ValidateFolder(Outside));
        Assert.Equal(@"\\server\share\file.json", paths.ValidateOpenFile(@"\\server\share\file.json"));
    }

    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public void EveryOperationHasAnIndependentStableBoundedSettingsIdentifier(bool demoMode)
    {
        var ids = Enum.GetValues<PickerOperation>().Select(operation => PickerSettingsIdentifiers.For(operation, demoMode)).ToArray();
        Assert.Equal(ids.Length, ids.Distinct(StringComparer.Ordinal).Count());
        foreach (var operation in Enum.GetValues<PickerOperation>())
        {
            string id = PickerSettingsIdentifiers.For(operation, demoMode);
            Assert.Equal(id, PickerSettingsIdentifiers.For(operation, demoMode));
            Assert.InRange(id.Length, 1, 32);
            Assert.NotEqual(id, PickerSettingsIdentifiers.For(operation, !demoMode));
            if (demoMode) Assert.Matches("^[0-9a-f]{32}$", id);
            else Assert.Equal("WechatMemory." + operation + ".v1", id);
        }
    }

    private static string FindPickerPolicySource()
    {
        for (DirectoryInfo? directory = new(AppContext.BaseDirectory); directory is not null; directory = directory.Parent)
        {
            string candidate = Path.Combine(directory.FullName, "src", "NativeApp", "Services", "PickerPathPolicy.cs");
            if (File.Exists(candidate)) return candidate;
        }
        throw new FileNotFoundException("PickerPathPolicy source was not found above the test output directory.");
    }

    private void Junction(string link, string target)
    {
        var info = new ProcessStartInfo("cmd.exe") { UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true };
        foreach (string arg in new[] { "/d", "/c", "mklink", "/j", link, target }) info.ArgumentList.Add(arg);
        using var process = Process.Start(info)!;
        string output = process.StandardOutput.ReadToEnd();
        string error = process.StandardError.ReadToEnd();
        Assert.True(process.WaitForExit(5000), "Synthetic junction creation timed out");
        Assert.True(process.ExitCode == 0, "Synthetic junction creation failed: " + output + error);
        _junctions.Add(link);
        Assert.NotEqual((FileAttributes)0, File.GetAttributes(link) & FileAttributes.ReparsePoint);
    }

    public void Dispose()
    {
        foreach (string link in _junctions.AsEnumerable().Reverse()) Directory.Delete(link);
        Directory.Delete(_root, recursive: true);
        Directory.Delete(Outside, recursive: true);
    }
}
