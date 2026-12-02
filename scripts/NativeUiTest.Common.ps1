# Shared safety/evidence helpers for the interactive --demo UI acceptance scripts.
# This is test infrastructure, not an application switch or a synthetic worker.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes,System.Drawing,System.Windows.Forms
if (-not ('NativeUiEvidence' -as [type])) {
    Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class NativeUiEvidence {
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hwnd, out RECT rect);
    [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr hwnd, IntPtr hdc, uint flags);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hwnd);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern IntPtr GetWindow(IntPtr hwnd, uint command);
    [DllImport("user32.dll")] public static extern bool IsWindow(IntPtr hwnd);
    [DllImport("user32.dll")] public static extern uint GetDpiForWindow(IntPtr hwnd);
    [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr hwnd, IntPtr after, int x, int y, int cx, int cy, uint flags);
    [DllImport("user32.dll")] public static extern bool RedrawWindow(IntPtr hwnd, IntPtr rect, IntPtr region, uint flags);
    [DllImport("dwmapi.dll")] public static extern int DwmFlush();
    [DllImport("kernel32.dll", SetLastError = true)] public static extern uint WaitForSingleObject(IntPtr handle, uint milliseconds);
    [DllImport("kernel32.dll", SetLastError = true)] public static extern bool GetExitCodeProcess(IntPtr handle, out uint exitCode);
}
'@
}

# Keep report reads compatible with a writer's atomic rename on Windows.
# These non-UI helpers are also exercised without launching a native window.
function Read-NativeUiJsonFile([string]$Path) {
    $share = [IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete
    $file = [IO.File]::Open($Path, [IO.FileMode]::Open, [IO.FileAccess]::Read, $share)
    $reader = $null
    try {
        if ($file.Length -gt 4MB) { throw 'Synthetic JSON evidence exceeded its bound.' }
        $reader = New-Object IO.StreamReader($file, [Text.Encoding]::UTF8, $true)
        return ($reader.ReadToEnd() | ConvertFrom-Json)
    } finally { if ($null -ne $reader) { $reader.Dispose() }; $file.Dispose() }
}

# Pure identity/path contracts are kept outside UIA calls so synthetic tests can
# prove fail-closed selection without starting the app or opening a real picker.
function Select-NativeUiOwnedPicker([object[]]$Candidates, [int]$ExpectedProcessId, [long]$MainWindowHandle, [string]$TitlePattern) {
    $unique = @{}
    foreach ($candidate in $Candidates) {
        if ($null -eq $candidate) { throw 'Owned file picker candidate was null.' }
        if (($candidate.hwnd -isnot [int] -and $candidate.hwnd -isnot [long]) -or $candidate.title -isnot [string] -or $candidate.pid -isnot [int] -or ($candidate.ownerHwnd -isnot [int] -and $candidate.ownerHwnd -isnot [long])) { throw 'Owned file picker identity has unknown or wrong-type properties.' }
        $hwnd = [long]$candidate.hwnd
        if ($hwnd -eq 0) { continue }
        $title = [string]$candidate.title
        if ([string]::IsNullOrWhiteSpace($title) -or $title -notmatch $TitlePattern) { continue }
        $candidatePid = [int]$candidate.pid
        if ($candidatePid -le 0) { throw 'Owned file picker process identity is unavailable.' }
        $owner = [long]$candidate.ownerHwnd
        $proof = if ($candidatePid -eq $ExpectedProcessId) { 'process-id' } elseif ($MainWindowHandle -ne 0 -and $owner -eq $MainWindowHandle) { 'owner-window' } else { $null }
        if ($null -eq $proof) { continue }
        $runtime = @($candidate.runtimeId)
        if ($runtime.Count -eq 0 -or @($runtime | Where-Object { $_ -isnot [int] }).Count -gt 0) { throw 'Owned file picker runtime identity is unavailable.' }
        $key = $hwnd.ToString([Globalization.CultureInfo]::InvariantCulture)
        $identity = [pscustomobject]@{ hwnd = $hwnd; pid = $candidatePid; ownerHwnd = $owner; title = $title; runtimeId = [int[]]$runtime; ownerVerifiedBy = $proof; element = $candidate.element }
        if ($unique.ContainsKey($key)) {
            $prior = $unique[$key]
            if ($prior.pid -ne $identity.pid -or $prior.ownerHwnd -ne $identity.ownerHwnd -or $prior.title -cne $identity.title -or ($prior.runtimeId -join ',') -cne ($identity.runtimeId -join ',')) {
                throw 'Conflicting UIA identities share an owned file picker HWND.'
            }
            continue
        }
        $unique[$key] = $identity
    }
    $matches = @($unique.Values)
    if ($matches.Count -gt 1) { throw ('Ambiguous owned file picker (count=' + $matches.Count + ').') }
    if ($matches.Count -eq 0) { return $null }
    return $matches[0]
}

function Select-NativeUiFilenameField([object[]]$Fields) {
    # Caller supplies the complete bounded ClassName=Edit observation, not a
    # numeric-ID shortlist. Native ancestry, supported-true offscreen rejection
    # and actual dual focus are proven by the picker adapter before input.
    # Optional UIA Boolean availability never determines host identity.
    foreach ($candidate in $Fields) {
        if ($null -eq $candidate -or $candidate.className -isnot [string] -or $candidate.controlType -isnot [string]) {
            throw 'Filename host classification is unknown.'
        }
    }
    $matches = @($Fields | Where-Object { $_.className -ceq 'Edit' })
    if ($matches.Count -ne 1) { throw ('Expected exactly one filename host (count=' + $matches.Count + ').') }
    $field = $matches[0]
    if ($field.controlType -cnotin @('ControlType.Pane','ControlType.Edit') -or $field.automationId -isnot [string] -or
        ($field.nativeWindowHandle -isnot [int] -and $field.nativeWindowHandle -isnot [long]) -or $field.nativeWindowHandle -eq 0 -or
        $null -eq $field.runtimeId -or @($field.runtimeId).Count -eq 0 -or @($field.runtimeId | Where-Object { $_ -isnot [int] }).Count -gt 0) {
        throw 'Filename host identity is unknown.'
    }
    return $field
}

function Assert-NativeUiExactPickerPath($ActualPath, [string]$ExpectedPath) {
    if ($ActualPath -isnot [string] -or [string]::IsNullOrWhiteSpace($ActualPath) -or [string]::IsNullOrWhiteSpace($ExpectedPath)) { throw 'Filename readback unavailable.' }
    if ($ActualPath -notmatch '^(?:[A-Za-z]:[\\/]|\\\\)' -or $ExpectedPath -notmatch '^(?:[A-Za-z]:[\\/]|\\\\)') { throw 'Picker filename readback did not match an absolute target path.' }
    try {
        $actual = [IO.Path]::GetFullPath($ActualPath)
        $expected = [IO.Path]::GetFullPath($ExpectedPath)
    } catch { throw 'Picker filename readback was not a valid filesystem path.' }
    if (-not [StringComparer]::OrdinalIgnoreCase.Equals($actual, $expected)) { throw 'Picker filename readback did not match the exact target path.' }
    return $expected
}

function Start-NativeUiServerProcess($Process) {
    if ($null -eq $Process -or $Process.HasExited) { throw 'Synthetic server process is unavailable.' }
    if ($Process.StartInfo.UseShellExecute -or -not $Process.StartInfo.RedirectStandardInput) { throw 'Synthetic server must own a redirected stdin pipe.' }
    # .NET Framework creates its StandardInput StreamWriter lazily and eagerly
    # writes the selected encoding preamble. Prime it before exposing the pipe.
    $utf8NoBom = New-Object Text.UTF8Encoding($false)
    $previousInputEncoding = [Console]::InputEncoding
    try {
        [Console]::InputEncoding = $utf8NoBom
        if (-not $Process.Start()) { return $false }
        $null = $Process.StandardInput
        return $true
    } finally { [Console]::InputEncoding = $previousInputEncoding }
}

function Write-NativeUiServerControl($Process, [string]$Line) {
    if ($null -eq $Process -or $Process.HasExited) { throw 'Owned synthetic server exited before control acknowledgement.' }
    # The owned stdin writer was primed with UTF-8 without a preamble.
    $bytes = (New-Object Text.UTF8Encoding($false)).GetBytes($Line + "`n")
    $pipe = $Process.StandardInput.BaseStream
    $pipe.Write($bytes, 0, $bytes.Length); $pipe.Flush()
}

function New-NativeUiSession([string]$Executable, [string]$TestDirectory, [string]$RepositoryRoot, [switch]$PackagedWorker, [switch]$ExcludeSettings) {
    $source = (Resolve-Path -LiteralPath $Executable).Path
    $temp = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\') + '\'
    if (-not $TestDirectory) { $TestDirectory = Join-Path $temp ('wechat-native-ui-' + [Guid]::NewGuid().ToString('N')) }
    $directory = [IO.Path]::GetFullPath($TestDirectory)
    if (-not $directory.StartsWith($temp, [StringComparison]::OrdinalIgnoreCase)) {
        throw "The new test directory must be below $temp"
    }
    if (Test-Path -LiteralPath $directory) { throw "Refusing to reuse existing test directory: $directory" }
    New-Item -ItemType Directory -Path $directory | Out-Null
    $output = Join-Path $directory 'output'
    $runtime = Join-Path $directory 'runtime'
    foreach ($path in @($output, $runtime, (Join-Path $directory 'temp'), (Join-Path $directory 'local'), (Join-Path $directory 'roaming'))) {
        New-Item -ItemType Directory -Path $path | Out-Null
    }
    # AppLog is relative to the EXE. Run an untouched copy so logs/state cannot
    # overwrite another run. Exclude historical logs/worker bundles: the exact
    # checked-in source worker is used with the existing isolated (-I) Python.
    foreach ($item in Get-ChildItem -LiteralPath (Split-Path -Parent $source)) {
        if ($item.Name -ne 'logs' -and (-not $ExcludeSettings -or $item.Name -ne 'settings') -and ($PackagedWorker -or $item.Name -ne 'worker')) { Copy-Item -LiteralPath $item.FullName -Destination $runtime -Recurse }
    }
    if ($PackagedWorker) {
        # Opt-in only: retain the real release worker and deliberately provide no
        # src/global.json/.venv markers that could enable source fallback.
        if (-not (Test-Path -LiteralPath (Join-Path $runtime 'worker/WechatMemory.Worker.exe'))) { throw 'PackagedWorker requires the existing release worker EXE.' }
    } else {
        $workerParent = Join-Path $directory 'src'
        New-Item -ItemType Directory -Path $workerParent | Out-Null
        Copy-Item -LiteralPath (Join-Path $RepositoryRoot 'src/PythonWorker') -Destination $workerParent -Recurse
        Copy-Item -LiteralPath (Join-Path $RepositoryRoot 'global.json') -Destination $directory
        New-Item -ItemType Junction -Path (Join-Path $directory '.venv') -Target (Join-Path $RepositoryRoot '.venv') | Out-Null
    }
    $environment = @{}
    foreach ($key in @('TEMP','TMP','LOCALAPPDATA','APPDATA')) { $environment[$key] = [Environment]::GetEnvironmentVariable($key, 'Process') }
    $env:TEMP = Join-Path $directory 'temp'
    $env:TMP = $env:TEMP
    $env:LOCALAPPDATA = Join-Path $directory 'local'
    $env:APPDATA = Join-Path $directory 'roaming'
    $clipboardCaptured = $false; $clipboard = $null
    try { $clipboard = [System.Windows.Forms.Clipboard]::GetDataObject(); $clipboardCaptured = $true } catch { }
    return [pscustomobject]@{
        Directory = $directory; Output = $output; Executable = (Join-Path $runtime (Split-Path -Leaf $source))
        SourceExecutable = $source; Environment = $environment; App = $null; AppStartTicks = $null; AppHandle = $null
        ClipboardCaptured = $clipboardCaptured; Clipboard = $clipboard
        Workers = (New-Object System.Collections.ArrayList); ForcedPids = (New-Object System.Collections.ArrayList)
        Captures = (New-Object System.Collections.ArrayList)
        EnvironmentEvidence = [ordered]@{ TEMP = $env:TEMP; TMP = $env:TMP; LOCALAPPDATA = $env:LOCALAPPDATA; APPDATA = $env:APPDATA; appLogs = (Join-Path $runtime 'logs') }
    }
}

function Register-NativeUiChildren($Session) {
    if ($null -eq $Session.App) { return }
    # Follow only held, still-alive parents. This also observes a Python launcher
    # child if present, without a name-wide scan or a process-tree kill.
    $parents = New-Object System.Collections.Queue
    $parents.Enqueue($Session.App)
    foreach ($owned in $Session.Workers) { $parents.Enqueue($owned.Process) }
    $visited = @{}
    while ($parents.Count -gt 0) {
        $parent = $parents.Dequeue()
        if ($parent.HasExited -or $visited.ContainsKey($parent.Id)) { continue }
        $visited[$parent.Id] = $true
        foreach ($child in @(Get-CimInstance Win32_Process -Filter "ParentProcessId = $($parent.Id)" -ErrorAction Stop)) {
            if (@($Session.Workers | Where-Object { $_.Id -eq [int]$child.ProcessId }).Count -gt 0) { continue }
            $process = Get-Process -Id $child.ProcessId -ErrorAction SilentlyContinue
            if ($null -eq $process -or $process.StartTime.ToUniversalTime() -lt $parent.StartTime.ToUniversalTime()) { continue }
            $heldHandle = $process.Handle
            [void]$Session.Workers.Add([pscustomobject]@{
                Id = $process.Id; Name = $process.ProcessName; ParentId = $parent.Id
                StartTicks = $process.StartTime.ToUniversalTime().Ticks
                Process = $process; Handle = $heldHandle.ToInt64(); CommandLine = $child.CommandLine
            })
            $parents.Enqueue($process)
        }
    }
}

function Start-NativeUiApp($Session, [string]$DemoPath) {
    $Session.App = Start-Process -FilePath $Session.Executable -ArgumentList @('--demo', ('"{0}"' -f $DemoPath)) -WorkingDirectory (Split-Path -Parent $Session.Executable) -PassThru
    $Session.AppHandle = $Session.App.Handle
    $Session.AppStartTicks = $Session.App.StartTime.ToUniversalTime().Ticks
    if ($Session.AppHandle -eq [IntPtr]::Zero -or $Session.AppStartTicks -le 0) { throw 'Owned app held-process identity could not be established.' }
    return $Session.App
}

function Test-NativeUiOwnedAlive($Owned) {
    if ($Owned.Process.HasExited) { return $false }
    $current = Get-Process -Id $Owned.Id -ErrorAction SilentlyContinue
    return $null -ne $current -and $current.StartTime.ToUniversalTime().Ticks -eq $Owned.StartTicks
}

function Get-NativeUiWindowBitmap($Session, [IntPtr]$WindowHandle) {
    if ($WindowHandle -eq [IntPtr]::Zero -or -not [NativeUiEvidence]::IsWindow($WindowHandle)) { throw 'Diagnostic target window is no longer valid.' }
    $rect = New-Object NativeUiEvidence+RECT
    if (-not [NativeUiEvidence]::GetWindowRect($WindowHandle, [ref]$rect)) { throw 'GetWindowRect failed.' }
    $width = $rect.Right - $rect.Left; $height = $rect.Bottom - $rect.Top
    if ($width -le 0 -or $height -le 0 -or $width -gt 10000 -or $height -gt 10000) { throw 'Diagnostic target window bounds are invalid.' }
    $bitmap = New-Object Drawing.Bitmap($width,$height)
    $graphics = [Drawing.Graphics]::FromImage($bitmap)
    $dc = $graphics.GetHdc()
    try {
        if (-not [NativeUiEvidence]::PrintWindow($WindowHandle, $dc, 2)) { throw 'PrintWindow failed.' }
    } catch { $bitmap.Dispose(); throw }
    finally { $graphics.ReleaseHdc($dc); $graphics.Dispose() }
    return $bitmap
}

function Get-NativeUiBitmap($Session) {
    return Get-NativeUiWindowBitmap $Session $Session.App.MainWindowHandle
}

function Save-NativeUiDiagnosticShot($Session, [string]$Path, [IntPtr]$WindowHandle) {
    # Best-effort failure evidence: one rendered window image, explicitly not an
    # acceptance capture and never allowed to overwrite another run's evidence.
    if (Test-Path -LiteralPath $Path) { throw 'Refusing to overwrite diagnostic screenshot.' }
    $bitmap = Get-NativeUiWindowBitmap $Session $WindowHandle
    try {
        $bitmap.Save($Path, [Drawing.Imaging.ImageFormat]::Png)
        $bytes = [IO.File]::ReadAllBytes($Path)
        $sha = [Security.Cryptography.SHA256]::Create()
        try { $hash = [BitConverter]::ToString($sha.ComputeHash($bytes)).Replace('-', '') } finally { $sha.Dispose() }
        return [ordered]@{ path = $Path; diagnosticOnly = $true; bytes = $bytes.Length; sha256 = $hash; width = $bitmap.Width; height = $bitmap.Height }
    } finally { $bitmap.Dispose() }
}

function Save-NativeUiShot($Session, [string]$Name, [scriptblock]$Ready, [string]$ReadyDescription = 'current interactive state', [int]$TimeoutSeconds = 20) {
    # A changed UIA footer alone is NOT a redraw barrier. Require the intended
    # visible row/state, at least 800ms after readiness, a compositor flush, and
    # three identical rendered PNG frames. Never accept a timeout as a screenshot.
    $deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
    $readySince = $null; $lastHash = ''; $stable = 0; $sampleCount = 0
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        while ([DateTime]::UtcNow -lt $deadline) {
            if ($Ready -and -not (& $Ready)) { $readySince = $null; $stable = 0; Start-Sleep -Milliseconds 200; continue }
            if ($null -eq $readySince) { $readySince = [DateTime]::UtcNow }
            [void][NativeUiEvidence]::RedrawWindow($Session.App.MainWindowHandle, [IntPtr]::Zero, [IntPtr]::Zero, 0x185)
            $flush = [NativeUiEvidence]::DwmFlush()
            if ($flush -ne 0) { throw "DwmFlush failed: $flush" }
            $bitmap = Get-NativeUiBitmap $Session
            $stream = New-Object IO.MemoryStream
            try {
                $bitmap.Save($stream, [Drawing.Imaging.ImageFormat]::Png)
                $hash = [BitConverter]::ToString($sha.ComputeHash($stream.ToArray())).Replace('-', '')
                $sampleCount++
                if ($hash -eq $lastHash) { $stable++ } else { $stable = 1; $lastHash = $hash }
                if ($stable -ge 3 -and ([DateTime]::UtcNow - $readySince).TotalMilliseconds -ge 800) {
                    $path = Join-Path $Session.Output $Name
                    $bitmap.Save($path, [Drawing.Imaging.ImageFormat]::Png)
                    [void]$Session.Captures.Add([ordered]@{
                        path = $path; utc = [DateTime]::UtcNow.ToString('o'); ready = $ReadyDescription
                        stableFrames = $stable; samples = $sampleCount; readyMilliseconds = [int]([DateTime]::UtcNow-$readySince).TotalMilliseconds
                        sha256 = $hash; width = $bitmap.Width; height = $bitmap.Height; dwmFlushExitCode = $flush
                    })
                    return
                }
            } finally { $stream.Dispose(); $bitmap.Dispose() }
            Start-Sleep -Milliseconds 200
        }
        throw "Timed out waiting for rendered evidence: $ReadyDescription"
    } finally { $sha.Dispose() }
}

function Get-NativeUiOwnedExit($Owned) {
    # The handle was opened while this exact PID/start-time identity was alive.
    # Never reopen by PID after exit, and never turn missing/failed evidence into 0.
    $result = [ordered]@{ exitObserved = $false; exitCodeKnown = $false; exitCode = $null; evidenceError = $null }
    if ($null -eq $Owned.Handle -or [long]$Owned.Handle -eq 0) { $result.evidenceError = 'Missing held process handle.'; return [pscustomobject]$result }
    $handle = [IntPtr]([long]$Owned.Handle)
    $wait = [NativeUiEvidence]::WaitForSingleObject($handle, 0)
    if ($wait -eq 258) { return [pscustomobject]$result }
    if ($wait -ne 0) { $result.evidenceError = 'Held process wait failed.'; return [pscustomobject]$result }
    $result.exitObserved = $true
    [uint32]$code = 0
    if (-not [NativeUiEvidence]::GetExitCodeProcess($handle, [ref]$code)) { $result.evidenceError = 'Held process exit-code read failed.'; return [pscustomobject]$result }
    $result.exitCodeKnown = $true
    $result.exitCode = $(if ([long]$code -gt [int]::MaxValue) { [long]$code - 4294967296 } else { [long]$code })
    return [pscustomobject]$result
}

function Complete-NativeUiSession($Session, $Report, [object[]]$ExpectedWorkerExits = @()) {
    $cleanupErrors = New-Object System.Collections.ArrayList
    # Fault exceptions must name one held PID + creation identity and exact exit
    # code/force expectation. No suite-wide or "any nonzero is fine" exemption.
    $expectations = @{}
    foreach ($expected in $ExpectedWorkerExits) {
        try {
            $key = '{0}:{1}' -f [int]$expected.pid, [long]$expected.startTicks
            if ($null -eq $expected.exitCode -or $expected.harnessForced -isnot [bool] -or [string]::IsNullOrWhiteSpace($expected.reason) -or $expectations.ContainsKey($key)) { throw 'Invalid or duplicate exact worker exit expectation.' }
            if ([long]$expected.exitCode -lt [int]::MinValue -or [long]$expected.exitCode -gt [int]::MaxValue) { throw 'Expected worker exit code is outside the signed process-code range.' }
            if (@($Session.Workers | Where-Object { $_.Id -eq $expected.pid -and $_.StartTicks -eq $expected.startTicks }).Count -ne 1) { throw 'Worker exit expectation did not match one owned process identity.' }
            $expectations[$key] = $expected
        } catch { [void]$cleanupErrors.Add('Invalid exact worker exit expectation.') }
    }
    if ($null -ne $Session.App) {
        $appClose=[ordered]@{
            pid=[int]$Session.App.Id;startTicks=$Session.AppStartTicks;heldProcessHandleCaptured=($null -ne $Session.AppHandle -and $Session.AppHandle -ne [IntPtr]::Zero)
            evidenceSource='held-process-object';initiallyExited=$null;closeMainWindowAttempted=$false;closeMainWindowResult=$null;closeMainWindowElapsedMilliseconds=$null
            waitForExitAttempted=$false;waitForExitTimeoutMilliseconds=15000;waitForExitResult=$null;waitForExitElapsedMilliseconds=$null
            fallbackReason=$null;forceAttempted=$false;forceElapsedMilliseconds=$null;forceWaitTimeoutMilliseconds=5000;forceWaitResult=$null
            exitCode=$null;exceptionType=$null;exceptionMessage=$null;exceptionStack=$null
        }
        try { Register-NativeUiChildren $Session } catch { [void]$cleanupErrors.Add($_.Exception.Message) }
        try {
            $appClose.initiallyExited=[bool]$Session.App.HasExited
            if (-not $appClose.initiallyExited) {
                $timer=[Diagnostics.Stopwatch]::StartNew();$appClose.closeMainWindowAttempted=$true
                try {$appClose.closeMainWindowResult=[bool]$Session.App.CloseMainWindow()}
                finally {$timer.Stop();$appClose.closeMainWindowElapsedMilliseconds=$timer.ElapsedMilliseconds}
                if (-not $appClose.closeMainWindowResult) { $appClose.fallbackReason='close-main-window-returned-false' }
                else {
                    $timer=[Diagnostics.Stopwatch]::StartNew();$appClose.waitForExitAttempted=$true
                    try {$appClose.waitForExitResult=[bool]$Session.App.WaitForExit(15000)}
                    finally {$timer.Stop();$appClose.waitForExitElapsedMilliseconds=$timer.ElapsedMilliseconds}
                    if (-not $appClose.waitForExitResult) { $appClose.fallbackReason='close-main-window-wait-timeout' }
                }
                if ($null -ne $appClose.fallbackReason -and -not $Session.App.HasExited) {
                    [void]$Session.ForcedPids.Add($Session.App.Id);$appClose.forceAttempted=$true
                    $timer=[Diagnostics.Stopwatch]::StartNew()
                    try {$Session.App.Kill();$appClose.forceWaitResult=[bool]$Session.App.WaitForExit(5000)}
                    finally {$timer.Stop();$appClose.forceElapsedMilliseconds=$timer.ElapsedMilliseconds}
                    if (-not $appClose.forceWaitResult) { [void]$cleanupErrors.Add('Owned app did not exit within the existing force-cleanup bound.') }
                } elseif ($null -ne $appClose.fallbackReason) { $appClose.fallbackReason+='; process-exited-before-fallback' }
            }
            $Report.appExitCode = $Session.App.ExitCode;$appClose.exitCode=$Report.appExitCode
        } catch {
            $appClose.exceptionType=$_.Exception.GetType().FullName;$appClose.exceptionMessage=$_.Exception.Message;$appClose.exceptionStack=$_.ScriptStackTrace
            [void]$cleanupErrors.Add($_.Exception.Message)
        }
        $Report.appCloseEvidence=$appClose
    }
    # Observe natural reaping before any fallback kill; forced cleanup must not
    # turn a failed lifecycle check into workerReaped=true.
    $until = [DateTime]::UtcNow.AddSeconds(10)
    while (@($Session.Workers | Where-Object { $observed = Get-NativeUiOwnedExit $_; -not $observed.exitObserved -and -not $observed.evidenceError }).Count -gt 0 -and [DateTime]::UtcNow -lt $until) { Start-Sleep -Milliseconds 200 }
    $workerResults = New-Object System.Collections.ArrayList
    foreach ($owned in $Session.Workers) {
        $beforeCleanup = Get-NativeUiOwnedExit $owned
        try {
            if (Test-NativeUiOwnedAlive $owned) {
                [void]$Session.ForcedPids.Add($owned.Id)
                $owned.Process.Kill(); [void]$owned.Process.WaitForExit(5000)
            }
        } catch { [void]$cleanupErrors.Add($_.Exception.Message) }
        $exit = Get-NativeUiOwnedExit $owned
        if ($exit.evidenceError) { [void]$cleanupErrors.Add($exit.evidenceError) }
        $forced = @($Session.ForcedPids | Where-Object { $_ -eq $owned.Id }).Count -gt 0
        $key = '{0}:{1}' -f $owned.Id, $owned.StartTicks
        $expected = $expectations[$key]
        $expectedCode = 0; $expectedForced = $false; $reason = 'normal-close'
        if ($null -ne $expected) { $expectedCode = [long]$expected.exitCode; $expectedForced = [bool]$expected.harnessForced; $reason = $expected.reason }
        $matches = $exit.exitObserved -and $exit.exitCodeKnown -and $exit.exitCode -eq $expectedCode -and $forced -eq $expectedForced -and ($beforeCleanup.exitObserved -or $expectedForced)
        [void]$workerResults.Add([ordered]@{
            pid = $owned.Id; parentPid = $owned.ParentId; name = $owned.Name; startTicks = $owned.StartTicks; commandLine = $owned.CommandLine
            exitObserved = $exit.exitObserved; exitCodeKnown = $exit.exitCodeKnown; exitCode = $exit.exitCode; exitEvidenceSource = 'held-process-handle'
            exitedBeforeCleanup = $beforeCleanup.exitObserved; forced = $forced; harnessForced = $forced
            naturalExit = $beforeCleanup.exitObserved -and $exit.exitCodeKnown -and $exit.exitCode -eq 0 -and -not $forced
            expectedExitCode = $expectedCode; expectedHarnessForced = $expectedForced; expectationReason = $reason; exitMatchesExpectation = $matches
            evidenceError = $exit.evidenceError
        })
    }
    $Report.workerReaped = $Session.Workers.Count -gt 0 -and @($workerResults | Where-Object { -not $_.exitedBeforeCleanup }).Count -eq 0
    $Report.workerExitChecksPassed = $Session.Workers.Count -gt 0 -and @($workerResults | Where-Object { -not $_.exitMatchesExpectation }).Count -eq 0
    $Report.clipboardRestored = $false
    if ($Session.ClipboardCaptured) {
        try {
            if ($null -eq $Session.Clipboard) { [System.Windows.Forms.Clipboard]::Clear() }
            else { [System.Windows.Forms.Clipboard]::SetDataObject($Session.Clipboard, $true) }
            $Report.clipboardRestored = $true
        } catch { [void]$cleanupErrors.Add('Could not restore the pre-test clipboard.') }
    }
    $Report.workerProcessIds = @($Session.Workers | ForEach-Object { $_.Id })
    $Report.workerProcesses = @($workerResults)
    $Report.workerExitExpectations = @($ExpectedWorkerExits)
    $Report.forcedTerminationPids = @($Session.ForcedPids)
    $Report.remainingOwnedPids = @($Session.Workers | Where-Object { Test-NativeUiOwnedAlive $_ } | ForEach-Object { $_.Id })
    if ($null -ne $Session.App -and -not $Session.App.HasExited) { $Report.remainingOwnedPids += $Session.App.Id }
    $Report.noResidualOwnedProcesses = $Report.remainingOwnedPids.Count -eq 0
    $Report.cleanupErrors = @($cleanupErrors)
    $Report.captures = @($Session.Captures)
    $Report.isolatedEnvironment = $Session.EnvironmentEvidence
    $Report.testDirectory = $Session.Directory
    $Report.runtimeExecutable = $Session.Executable
    $Report.unexpectedForcedTerminationPids = @($Session.ForcedPids | Where-Object {
        $forcedId = $_
        @($workerResults | Where-Object { $_.pid -eq $forcedId -and $_.expectedHarnessForced -and $_.exitMatchesExpectation }).Count -ne 1
    })
    $Report.lifecyclePassed = $Report.appExitCode -eq 0 -and $Report.workerExitChecksPassed -and $Report.unexpectedForcedTerminationPids.Count -eq 0 -and $Report.noResidualOwnedProcesses -and $cleanupErrors.Count -eq 0
    if (-not $Report.lifecyclePassed) { $Report.ok = $false }
    $Report.completedUtc = [DateTime]::UtcNow.ToString('o')
    $Report.scriptExitCode = $(if ($Report.ok) { 0 } else { 1 })
    if ($Report.ok) { $Report.stage = 'done' }
    $Report.buildArtifacts = @(foreach ($name in @('WeChat-History.exe','WeChat-History.dll','MainWindow.xbf','MessageCardView.xbf')) {
        $path = Join-Path (Split-Path -Parent $Session.Executable) $name
        if (Test-Path -LiteralPath $path) { [ordered]@{ path = $path; sha256 = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash } }
    })
    foreach ($key in $Session.Environment.Keys) { [Environment]::SetEnvironmentVariable($key, $Session.Environment[$key], 'Process') }
    $Report | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath (Join-Path $Session.Output 'report.json') -Encoding UTF8
}
