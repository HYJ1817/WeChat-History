@echo off
setlocal DisableDelayedExpansion
rem Only direct cmd /c (including Explorer) is verifiable. Interactive/CALL
rem invocations are refused, even with no args; use cmd /d /s /c instead.
rem Never expand batch arguments: even an IF comparison can inject commands.
set "RELEASE_ENTRY_SELF=%~f0"
set "RELEASE_ENTRY_ACTION=Parse"
set "DEMO_MODE="
set "F="
call :RunEntryValidator
if errorlevel 11 goto InvalidArguments
if errorlevel 10 goto DemoArguments
if errorlevel 1 goto InvalidArguments
if not errorlevel 0 goto InvalidArguments
goto ArgumentsReady
:DemoArguments
set "DEMO_MODE=1"
set "F=%~dp0release-acceptance\conversations.json"
call :CheckDemoFile
if errorlevel 1 exit /b 2
:ArgumentsReady
set "APPDIR="
set "APP_CANDIDATE_DIR="
set "APP_CANDIDATE="
set "APP_CANDIDATE_ATTR="
set "MULTIPLE_APPDIR="
for /D %%D in ("%~dp0*") do if exist "%%~fD\WeChat-History.exe" (
  set "APP_CANDIDATE_DIR=%%~fD"
  set "APP_CANDIDATE=%%~fD\WeChat-History.exe"
  call :ConsiderCandidate
)
if defined MULTIPLE_APPDIR (
  echo Multiple portable applications found. Extract one release ZIP at a time.
  exit /b 2
)
if not defined APPDIR (
  echo Cannot find the complete portable application. Extract the entire ZIP first.
  exit /b 2
)
set "APP=%APPDIR%\WeChat-History.exe"
set "SDK_LICENSE=%APPDIR%\LICENSES\microsoft-windows-sdk\sdk_license.rtf"
set "APP_SDK_LICENSE=%APPDIR%\LICENSES\native-runtime\microsoft.windowsappsdk.winui\2.7.0\license.txt"
if not exist "%SDK_LICENSE%" (
  echo Cannot find the Microsoft Windows SDK license terms.
  exit /b 2
)
set "CHECK_PATH=%SDK_LICENSE%"
call :ReadPathAttributes
if "%CHECK_PATH_ATTR:~0,1%"=="d" (
  echo The Microsoft Windows SDK license path is not a file.
  exit /b 2
)
if not exist "%APP_SDK_LICENSE%" (
  echo Cannot find the Microsoft Windows App SDK license terms.
  exit /b 2
)
set "CHECK_PATH=%APP_SDK_LICENSE%"
call :ReadPathAttributes
if "%CHECK_PATH_ATTR:~0,1%"=="d" (
  echo The Microsoft Windows App SDK license path is not a file.
  exit /b 2
)
echo Opening the two Microsoft license agreements. Review both before continuing.
start "" "%SDK_LICENSE%"
if errorlevel 1 (
  echo Cannot open the Microsoft Windows SDK license terms.
  exit /b 2
)
start "" "%APP_SDK_LICENSE%"
if errorlevel 1 (
  echo Cannot open the Microsoft Windows App SDK license terms.
  exit /b 2
)
echo.
choice /C YN /N /M "After reviewing both agreements, do you agree to them and continue? [Y/N] "
if errorlevel 2 exit /b 1
if errorlevel 1 goto LaunchApplication
echo No affirmative license choice was received. Refusing to continue.
exit /b 1

:LaunchApplication
if defined DEMO_MODE goto LaunchDemo
start "" "%APP%"
if errorlevel 1 exit /b 3
exit /b 0

:LaunchDemo
call :CheckDemoFile
if errorlevel 1 exit /b 2
start "" "%APP%" --demo "%F%"
if errorlevel 1 exit /b 3
exit /b 0

:InvalidArguments
echo Invalid or unverifiable arguments. Use direct cmd /c with no arguments or exactly --demo.
exit /b 1

:CheckDemoFile
set "RELEASE_ENTRY_ACTION=CheckDemoFile"
call :RunEntryValidator
if not errorlevel 1 exit /b 0
echo Synthetic fixture is missing, not a regular local file, or has an unsafe path.
exit /b 2

:RunEntryValidator
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -NonInteractive -Command "$s=[IO.File]::ReadAllText($env:RELEASE_ENTRY_SELF); $i=$s.LastIndexOf('# RELEASE_ENTRY_VALIDATOR_BEGIN',[StringComparison]::Ordinal); if($i -lt 0){exit 1}; & ([ScriptBlock]::Create($s.Substring($i)))"
rem Use IF ERRORLEVEL, not a shadowable inherited ERRORLEVEL environment value.
if errorlevel 11 exit /b 1
if errorlevel 10 exit /b 10
if errorlevel 1 exit /b 1
if not errorlevel 0 exit /b 1
exit /b 0

:ConsiderCandidate
for %%F in ("%APP_CANDIDATE%") do set "APP_CANDIDATE_ATTR=%%~aF"
if "%APP_CANDIDATE_ATTR:~0,1%"=="d" exit /b 0
if defined APPDIR (
  set "MULTIPLE_APPDIR=1"
) else (
  set "APPDIR=%APP_CANDIDATE_DIR%"
)
exit /b 0

:ReadPathAttributes
set "CHECK_PATH_ATTR="
for %%F in ("%CHECK_PATH%") do set "CHECK_PATH_ATTR=%%~aF"
exit /b 0

# RELEASE_ENTRY_VALIDATOR_BEGIN
$ErrorActionPreference = 'Stop'
$timer = [Diagnostics.Stopwatch]::StartNew()
try {
    $self = [IO.Path]::GetFullPath($env:RELEASE_ENTRY_SELF)
    if ($env:RELEASE_ENTRY_ACTION -ceq 'CheckDemoFile') {
        $fixture = [IO.Path]::Combine([IO.Path]::GetDirectoryName($self), 'release-acceptance\conversations.json')
        if ($fixture -notmatch '\A[A-Za-z]:\\' -or $fixture.Substring(2).Contains(':') -or $fixture.Contains('/')) { exit 2 }
        $drive = New-Object IO.DriveInfo ([IO.Path]::GetPathRoot($fixture))
        if ([int]$drive.DriveType -notin @(2, 3, 6)) { exit 2 }
        $parents = New-Object 'System.Collections.Generic.List[IO.DirectoryInfo]'
        $parent = [IO.Directory]::GetParent($fixture)
        while ($null -ne $parent) {
            $parents.Add($parent)
            $parent = $parent.Parent
        }
        # Root first: do not inspect a descendant through a known reparse point.
        for ($index = $parents.Count - 1; $index -ge 0; $index--) {
            $attributes = [IO.File]::GetAttributes($parents[$index].FullName)
            if (($attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0 -or
                ($attributes -band [IO.FileAttributes]::Directory) -eq 0) { exit 2 }
        }
        $attributes = [IO.File]::GetAttributes($fixture)
        if (($attributes -band ([IO.FileAttributes]::Directory -bor [IO.FileAttributes]::ReparsePoint)) -ne 0) { exit 2 }
        if ($timer.Elapsed.TotalSeconds -gt 10) { exit 2 }
        exit 0
    }
    if ($env:RELEASE_ENTRY_ACTION -cne 'Parse') { exit 1 }
    # Never interpolate batch arguments into command text. The only environment
    # input is this script's own path; get the untouched caller line from NT.
    Add-Type -TypeDefinition @'
using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
public static class PortableEntryRawCommandLine {
    [DllImport("ntdll.dll")]
    static extern int NtQueryInformationProcess(IntPtr process, int infoClass,
        IntPtr buffer, int length, out int required);
    [DllImport("kernel32.dll")]
    static extern IntPtr GetCurrentProcess();
    [DllImport("kernel32.dll", SetLastError=true)]
    static extern IntPtr OpenProcess(uint access, bool inherit, int processId);
    [DllImport("kernel32.dll")]
    static extern bool CloseHandle(IntPtr handle);
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
    static extern bool QueryFullProcessImageName(IntPtr process, int flags,
        StringBuilder fileName, ref int size);
    public static string Read() {
        IntPtr basic = Marshal.AllocHGlobal(6 * IntPtr.Size);
        int parentId;
        try {
            int required;
            if (NtQueryInformationProcess(GetCurrentProcess(), 0, basic,
                    6 * IntPtr.Size, out required) != 0)
                throw new InvalidOperationException("Cannot identify caller.");
            parentId = checked((int)Marshal.ReadIntPtr(basic, 5 * IntPtr.Size).ToInt64());
        } finally { Marshal.FreeHGlobal(basic); }
        IntPtr parent = OpenProcess(0x1000, false, parentId);
        if (parent == IntPtr.Zero) throw new InvalidOperationException("Cannot inspect caller.");
        try {
            var image = new StringBuilder(32768);
            int imageSize = image.Capacity;
            if (!QueryFullProcessImageName(parent, 0, image, ref imageSize) ||
                !String.Equals(Path.GetFileName(image.ToString()), "cmd.exe", StringComparison.OrdinalIgnoreCase))
                throw new InvalidOperationException("Caller is not cmd.exe.");
            int required;
            NtQueryInformationProcess(parent, 60, IntPtr.Zero, 0, out required);
            if (required < 2 * IntPtr.Size || required > 131072)
                throw new InvalidOperationException("Invalid caller line length.");
            IntPtr buffer = Marshal.AllocHGlobal(required);
            try {
                int returned;
                if (NtQueryInformationProcess(parent, 60, buffer, required, out returned) != 0 ||
                    returned > required)
                    throw new InvalidOperationException("Cannot read caller line.");
                int length = (ushort)Marshal.ReadInt16(buffer);
                int maximum = (ushort)Marshal.ReadInt16(buffer, 2);
                IntPtr text = Marshal.ReadIntPtr(buffer, IntPtr.Size == 8 ? 8 : 4);
                long offset = text.ToInt64() - buffer.ToInt64();
                if (length == 0 || (length & 1) != 0 || maximum < length + 2 ||
                    offset < 2 * IntPtr.Size || offset + length + 2 > required ||
                    Marshal.ReadInt16(text, length) != 0)
                    throw new InvalidOperationException("Incomplete caller line.");
                string raw = Marshal.PtrToStringUni(text, length / 2);
                if (raw.Length >= 32767 || raw.IndexOf('\0') >= 0)
                    throw new InvalidOperationException("Invalid caller line.");
                return raw;
            } finally { Marshal.FreeHGlobal(buffer); }
        } finally { CloseHandle(parent); }
    }
}
'@
    $raw = [PortableEntryRawCommandLine]::Read()
    foreach ($character in $raw.ToCharArray()) {
        if ([char]::IsControl($character)) { exit 1 }
    }
    # A parent interactive session or CALL indirection does not expose this
    # invocation's arguments. Reject it, including when it might be no-args.
    $match = [regex]::Match($raw, '\A(?:"[^"\r\n]+"|[^ "\r\n]+) +(?:(?:/[dqsau]|/v:off|/e:on|/f:off) +)*/c +(?<body>.+)\z',
        [Text.RegularExpressions.RegexOptions]::IgnoreCase, [TimeSpan]::FromSeconds(2))
    if (-not $match.Success -or $timer.Elapsed.TotalSeconds -gt 10) { exit 1 }
    $self = [IO.Path]::GetFullPath($env:RELEASE_ENTRY_SELF)
    $body = $match.Groups['body'].Value
    $bodies = @($body)
    if ($body.Length -ge 2 -and $body[0] -eq '"' -and $body[$body.Length - 1] -eq '"') {
        $bodies += $body.Substring(1, $body.Length - 2)
    }
    foreach ($candidate in $bodies) {
        if ($candidate.Length -eq 0) { continue }
        if ($candidate[0] -eq '"') {
            $end = $candidate.IndexOf('"', 1)
            if ($end -le 1) { continue }
            $path = $candidate.Substring(1, $end - 1)
            $tail = $candidate.Substring($end + 1)
        } else {
            $end = $candidate.IndexOf(' ')
            if ($end -lt 0) { $end = $candidate.Length }
            $path = $candidate.Substring(0, $end)
            $tail = $candidate.Substring($end)
            if ($path -match '["&|<>()^]') { continue }
        }
        # The cwd is unchanged and inherited from this direct caller. Resolve
        # a literal relative script name, never environment or shell syntax.
        try { $resolved = [IO.Path]::GetFullPath($path) } catch { continue }
        if (-not $resolved.Equals($self, [StringComparison]::OrdinalIgnoreCase)) { continue }
        if ($tail -eq '' -or $tail -cmatch '\A +\z') { exit 0 }
        if ($tail -cmatch '\A +--demo *\z') { exit 10 }
    }
    exit 1
} catch {
    # Do not print or execute untrusted caller text, and do not fall back.
    if ($env:RELEASE_ENTRY_ACTION -ceq 'CheckDemoFile') { exit 2 }
    exit 1
}
