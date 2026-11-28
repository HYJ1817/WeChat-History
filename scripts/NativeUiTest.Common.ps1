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
    [DllImport("user32.dll")] public static extern uint GetDpiForWindow(IntPtr hwnd);
    [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr hwnd, IntPtr after, int x, int y, int cx, int cy, uint flags);
    [DllImport("user32.dll")] public static extern bool RedrawWindow(IntPtr hwnd, IntPtr rect, IntPtr region, uint flags);
    [DllImport("dwmapi.dll")] public static extern int DwmFlush();
}
'@
}

function New-NativeUiSession([string]$Executable, [string]$TestDirectory, [string]$RepositoryRoot) {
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
        if ($item.Name -notin @('logs', 'worker')) { Copy-Item -LiteralPath $item.FullName -Destination $runtime -Recurse }
    }
    $workerParent = Join-Path $directory 'src'
    New-Item -ItemType Directory -Path $workerParent | Out-Null
    Copy-Item -LiteralPath (Join-Path $RepositoryRoot 'src/PythonWorker') -Destination $workerParent -Recurse
    Copy-Item -LiteralPath (Join-Path $RepositoryRoot 'global.json') -Destination $directory
    New-Item -ItemType Junction -Path (Join-Path $directory '.venv') -Target (Join-Path $RepositoryRoot '.venv') | Out-Null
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
        SourceExecutable = $source; Environment = $environment; App = $null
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
    $heldHandle = $Session.App.Handle
    return $Session.App
}

function Test-NativeUiOwnedAlive($Owned) {
    if ($Owned.Process.HasExited) { return $false }
    $current = Get-Process -Id $Owned.Id -ErrorAction SilentlyContinue
    return $null -ne $current -and $current.StartTime.ToUniversalTime().Ticks -eq $Owned.StartTicks
}

function Get-NativeUiBitmap($Session) {
    $rect = New-Object NativeUiEvidence+RECT
    if (-not [NativeUiEvidence]::GetWindowRect($Session.App.MainWindowHandle, [ref]$rect)) { throw 'GetWindowRect failed.' }
    $bitmap = New-Object Drawing.Bitmap(($rect.Right-$rect.Left),($rect.Bottom-$rect.Top))
    $graphics = [Drawing.Graphics]::FromImage($bitmap)
    $dc = $graphics.GetHdc()
    try {
        if (-not [NativeUiEvidence]::PrintWindow($Session.App.MainWindowHandle, $dc, 2)) { throw 'PrintWindow failed.' }
    } catch { $bitmap.Dispose(); throw }
    finally { $graphics.ReleaseHdc($dc); $graphics.Dispose() }
    return $bitmap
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

function Complete-NativeUiSession($Session, $Report) {
    $cleanupErrors = New-Object System.Collections.ArrayList
    if ($null -ne $Session.App) {
        try { Register-NativeUiChildren $Session } catch { [void]$cleanupErrors.Add($_.Exception.Message) }
        try {
            if (-not $Session.App.HasExited) {
                if (-not $Session.App.CloseMainWindow() -or -not $Session.App.WaitForExit(15000)) {
                    [void]$Session.ForcedPids.Add($Session.App.Id)
                    $Session.App.Kill(); [void]$Session.App.WaitForExit(5000)
                }
            }
            $Report.appExitCode = $Session.App.ExitCode
        } catch { [void]$cleanupErrors.Add($_.Exception.Message) }
    }
    # Observe natural reaping before any fallback kill; forced cleanup must not
    # turn a failed lifecycle check into workerReaped=true.
    $until = [DateTime]::UtcNow.AddSeconds(10)
    while (@($Session.Workers | Where-Object { Test-NativeUiOwnedAlive $_ }).Count -gt 0 -and [DateTime]::UtcNow -lt $until) { Start-Sleep -Milliseconds 200 }
    $Report.workerReaped = $Session.Workers.Count -gt 0 -and @($Session.Workers | Where-Object { Test-NativeUiOwnedAlive $_ }).Count -eq 0
    foreach ($owned in $Session.Workers) {
        try {
            if (Test-NativeUiOwnedAlive $owned) {
                [void]$Session.ForcedPids.Add($owned.Id)
                $owned.Process.Kill(); [void]$owned.Process.WaitForExit(5000)
            }
        } catch { [void]$cleanupErrors.Add($_.Exception.Message) }
    }
    $Report.clipboardRestored = $false
    if ($Session.ClipboardCaptured) {
        try {
            if ($null -eq $Session.Clipboard) { [System.Windows.Forms.Clipboard]::Clear() }
            else { [System.Windows.Forms.Clipboard]::SetDataObject($Session.Clipboard, $true) }
            $Report.clipboardRestored = $true
        } catch { [void]$cleanupErrors.Add('Could not restore the pre-test clipboard.') }
    }
    $Report.workerProcessIds = @($Session.Workers | ForEach-Object { $_.Id })
    $Report.workerProcesses = @($Session.Workers | ForEach-Object { [ordered]@{ pid = $_.Id; parentPid = $_.ParentId; name = $_.Name; startTicks = $_.StartTicks; commandLine = $_.CommandLine } })
    $Report.forcedTerminationPids = @($Session.ForcedPids)
    $Report.remainingOwnedPids = @($Session.Workers | Where-Object { Test-NativeUiOwnedAlive $_ } | ForEach-Object { $_.Id })
    if ($null -ne $Session.App -and -not $Session.App.HasExited) { $Report.remainingOwnedPids += $Session.App.Id }
    $Report.noResidualOwnedProcesses = $Report.remainingOwnedPids.Count -eq 0
    $Report.cleanupErrors = @($cleanupErrors)
    $Report.captures = @($Session.Captures)
    $Report.isolatedEnvironment = $Session.EnvironmentEvidence
    $Report.testDirectory = $Session.Directory
    $Report.runtimeExecutable = $Session.Executable
    $Report.lifecyclePassed = $Report.appExitCode -eq 0 -and $Report.workerReaped -and $Session.ForcedPids.Count -eq 0 -and $Report.noResidualOwnedProcesses -and $cleanupErrors.Count -eq 0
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
