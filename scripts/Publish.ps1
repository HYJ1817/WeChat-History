param(
    [switch]$SkipSmokeTest,
    [string]$OutputRoot,
    [switch]$SkipDependencyInstall,
    # Explicit accepted external input; no prebuilt FFmpeg is stored in Git.
    [string]$FfmpegPath,
    # Dirty worktrees are candidate-only and require an explicit opt-in.
    [switch]$AllowDirtySource,
    # Optional, explicitly local evaluation; never inferred from the dev tools.
    [string]$TinyAsrEvaluationDirectory
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/Common.ps1"
Push-Location $ProjectRoot
try {
    $dotnet = Get-ProjectDotnet
    $python = Get-ProjectPython
    $isolatedOutput = -not [string]::IsNullOrWhiteSpace($OutputRoot)
    if ($isolatedOutput) {
        $publishRoot = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputRoot)
        if (Test-Path -LiteralPath $publishRoot) { throw 'OutputRoot already exists; choose a new directory.' }
        $publishDir = Join-Path $publishRoot '微信记忆App'
    } else {
        $publishRoot = Join-Path $ProjectRoot 'artifacts/publish'
        $publishDir = Join-Path $ProjectRoot '微信记忆App'
    }
    $workerDist = Join-Path $publishRoot 'worker-dist'
    $workerWork = Join-Path $publishRoot 'worker-build'
    $workerSpec = Join-Path $publishRoot 'worker-spec'
    $project = Join-Path $ProjectRoot 'src/NativeApp/WeChat-History.csproj'
    $provenanceTool = Join-Path $PSScriptRoot 'release_tooling.py'
    $sourceState = Join-Path $publishRoot 'build-source-state.json'
    $buildEnvironment = Join-Path $publishRoot 'build-environment.json'
    if ([string]::IsNullOrWhiteSpace($FfmpegPath)) {
        throw 'FfmpegPath is required: pass the separately built, exact approved FFmpeg PE; no ambient package fallback is permitted.'
    }
    $ffmpegInput = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($FfmpegPath)
    # Validate the external input BEFORE output cleanup, directory creation, pip
    # or dotnet/PyInstaller. This check never executes FFmpeg.
    Invoke-Checked $python @('-I', '-B', '-X', 'utf8', $provenanceTool, 'check-ffmpeg', '--ffmpeg-path', $ffmpegInput)

    $tinyAsrComponent = $null
    if (-not [string]::IsNullOrWhiteSpace($TinyAsrEvaluationDirectory)) {
        if (-not $isolatedOutput) { throw 'TinyASR evaluation requires a fresh explicit OutputRoot.' }
        $tinyAsrComponent = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($TinyAsrEvaluationDirectory)
        Invoke-Checked $python @('-I', '-B', '-X', 'utf8', (Join-Path $PSScriptRoot 'tinyasr/component.py'),
            'validate', '--directory', $tinyAsrComponent)
    }

    $sourceArguments = @('-I', '-B', '-X', 'utf8', $provenanceTool, 'begin',
        '--project-root', $ProjectRoot, '--state-file', $sourceState)
    if ($AllowDirtySource) { $sourceArguments += '--allow-dirty-source' }
    # Refuse an unapproved dirty candidate BEFORE legacy output cleanup.
    Invoke-Checked $python ($sourceArguments + @('--check-only'))

    if (-not $isolatedOutput) {
        foreach ($dir in @($publishDir, $workerDist, $workerWork, $workerSpec)) {
            if (Test-Path -LiteralPath $dir) { Remove-Item -LiteralPath $dir -Recurse -Force }
        }
        # Preserve the legacy reusable default output behavior, but never reuse
        # provenance/completion markers from the preceding build.
        foreach ($file in @($sourceState, $buildEnvironment)) {
            if (Test-Path -LiteralPath $file) { Remove-Item -LiteralPath $file -Force }
        }
    }
    New-Item -ItemType Directory -Force -Path $publishDir, $workerDist, $workerWork, $workerSpec | Out-Null
    Invoke-Checked $python $sourceArguments

    $buildRequirements = Join-Path $ProjectRoot 'src/PythonWorker/requirements-build.txt'
    if (-not (Test-Path -LiteralPath $buildRequirements)) { throw 'src/PythonWorker/requirements-build.txt is missing.' }
    if ($SkipDependencyInstall) {
        Invoke-Checked $python @('-I','-m','pip','check')
    } else {
        Invoke-Checked $python @('-I','-m','pip','install','--disable-pip-version-check','-r',$buildRequirements)
    }

    # Dependency installation is intentionally before the environment snapshot.
    # Source is already captured; later source/index or dependency changes fail.
    Invoke-Checked $python @('-I', '-B', '-X', 'utf8', $provenanceTool, 'environment',
        '--project-root', $ProjectRoot, '--state-file', $sourceState,
        '--environment-file', $buildEnvironment, '--dotnet', $dotnet)

    Write-Output 'Publishing native app (self-contained win-x64)...'
    Invoke-Checked $dotnet @(
        'publish', $project, '-c', 'Release', '-r', 'win-x64',
        '--self-contained', 'true', '-p:Platform=x64', '-o', $publishDir, '--nologo'
    )

    $appExe = Join-Path $publishDir 'WeChat-History.exe'
    if (-not (Test-Path -LiteralPath $appExe)) { throw 'dotnet publish did not produce WeChat-History.exe.' }

    Write-Output 'Building the standalone worker with PyInstaller (onedir)...'
    # Invoke PyInstaller through the project interpreter; this is more reliable
    # than the generated pyinstaller.exe launcher in restricted Windows setups.
    # onedir avoids a 200+ MiB one-file extraction on every launch and is much
    # friendlier to antivirus software once frida and the speech stack are included.
    Invoke-Checked $python @(
        '-I', '-m', 'PyInstaller',
        '--noconfirm', '--clean', '--onedir', '--log-level', 'WARN',
        '--name', 'WechatMemory.Worker',
        '--distpath', $workerDist,
        '--workpath', $workerWork,
        '--specpath', $workerSpec,
        '--paths', (Join-Path $ProjectRoot 'src/PythonWorker/vendor'),
        '--hidden-import', 'frida',
        '--hidden-import', 'pysilk',
        '--hidden-import', 'faster_whisper',
        '--exclude-module', 'imageio_ffmpeg',
        '--hidden-import', 'pywinauto',
        '--hidden-import', 'comtypes',
        '--hidden-import', 'reportlab.pdfbase._fontdata',
        '--collect-submodules', 'wechat_memory',
        '--collect-submodules', 'wechat_context_exporter',
        '--collect-submodules', 'faster_whisper',
        '--collect-submodules', 'ctranslate2',
        '--collect-binaries', 'ctranslate2',
        '--collect-submodules', 'pywinauto',
        '--collect-submodules', 'comtypes',
        '--collect-all', 'pysilk',
        '--collect-data', 'reportlab',
        '--exclude-module', 'tkinter',
        '--exclude-module', 'matplotlib',
        '--exclude-module', 'IPython',
        '--exclude-module', 'pytest',
        (Join-Path $ProjectRoot 'src/PythonWorker/worker.py')
    )
    $builtWorker = Join-Path $workerDist 'WechatMemory.Worker/WechatMemory.Worker.exe'
    if (-not (Test-Path -LiteralPath $builtWorker)) { throw 'PyInstaller did not produce WechatMemory.Worker.exe.' }
    $workerTarget = Join-Path $publishDir 'worker'
    if (Test-Path -LiteralPath $workerTarget) { Remove-Item -LiteralPath $workerTarget -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $workerTarget | Out-Null
    Copy-Item -Path (Join-Path $workerDist 'WechatMemory.Worker/*') -Destination $workerTarget -Recurse -Force
    $ffmpegTargetDir = Join-Path $workerTarget 'ffmpeg'
    New-Item -ItemType Directory -Force -Path $ffmpegTargetDir | Out-Null
    $ffmpegTarget = Join-Path $ffmpegTargetDir 'ffmpeg.exe'
    if (Test-Path -LiteralPath $ffmpegTarget) { throw 'Worker already contains ffmpeg/ffmpeg.exe; refusing an ambient overwrite.' }
    Copy-Item -LiteralPath $ffmpegInput -Destination $ffmpegTarget
    # Recheck exact copied bytes; final provenance also screens the entire worker
    # tree for ambient imageio_ffmpeg or any extra FFmpeg executable/source ZIP.
    Invoke-Checked $python @('-I', '-B', '-X', 'utf8', $provenanceTool, 'check-ffmpeg', '--ffmpeg-path', $ffmpegTarget)
    Invoke-Checked $python @('-I', '-B', '-X', 'utf8', $provenanceTool, 'check-worker-ffmpeg', '--app-directory', $publishDir)

    $workerExe = Join-Path $publishDir 'worker/WechatMemory.Worker.exe'
    if (-not (Test-Path -LiteralPath $workerExe)) { throw 'Published worker is missing.' }
    # A stale copy here silently ships old worker code; fail loudly instead.
    $builtHash = (Get-FileHash -LiteralPath $builtWorker -Algorithm SHA256).Hash
    $publishedHash = (Get-FileHash -LiteralPath $workerExe -Algorithm SHA256).Hash
    if ($builtHash -ne $publishedHash) { throw 'Published worker does not match the freshly built worker.' }

    # Demo JSON is a test fixture, not part of the product; the worker is
    # smoke-tested from the project fixture without shipping it.
    $demoFile = Join-Path $ProjectRoot 'demo/conversations.json'

    foreach ($name in @('LICENSE', 'THIRD_PARTY_NOTICES.md', 'README.md', '使用说明.md')) {
        $source = Join-Path $ProjectRoot $name
        if (Test-Path -LiteralPath $source) { Copy-Item -LiteralPath $source -Destination $publishDir -Force }
    }
    $licenseSource = Join-Path $ProjectRoot 'LICENSES'
    if (Test-Path -LiteralPath $licenseSource) {
        Copy-Item -LiteralPath $licenseSource -Destination $publishDir -Recurse -Force
    }
    # Preserve the license texts that ship inside Python package metadata and the
    # CPython/PyInstaller notices used by the bundled worker.
    $pythonLicenseTarget = Join-Path $publishDir 'LICENSES/python-runtime'
    New-Item -ItemType Directory -Force -Path $pythonLicenseTarget | Out-Null
    $basePrefix = (& $python -I -c "import sys; print(sys.base_prefix)").Trim()
    if (Test-Path -LiteralPath (Join-Path $basePrefix 'LICENSE.txt')) {
        Copy-Item -LiteralPath (Join-Path $basePrefix 'LICENSE.txt') -Destination $pythonLicenseTarget -Force
    }
    $sitePackages = Join-Path $ProjectRoot '.venv/Lib/site-packages'
    # Stale ambient distributions can remain after requirements removal. Never
    # ship their metadata/notices; this denylist does not weaken payload checks.
    # Strip the wheel version, then apply Python distribution-name normalization.
    $forbiddenPythonDistributions = @('imageio-ffmpeg')
    # Preflight every selected metadata tree before creating any of its output.
    # Inspect directory entries before descending; -Recurse can follow junctions.
    $pythonLicenseCopies = New-Object 'System.Collections.Generic.List[object]'
    foreach ($info in @(Get-ChildItem -LiteralPath $sitePackages -Directory -Filter '*.dist-info' -ErrorAction SilentlyContinue)) {
        if (($info.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'Python license metadata contains a reparse-point directory.' }
        $distributionName = $info.Name -replace '\.dist-info$', '' -replace '-[0-9].*$', ''
        $normalizedDistribution = ($distributionName -replace '[-_.]+', '-').ToLowerInvariant()
        if ($normalizedDistribution -in $forbiddenPythonDistributions) {
            Write-Output ('Skipping forbidden/stale Python distribution license metadata: ' + $info.Name)
            continue
        }
        $metadataEntries = @(Get-ChildItem -LiteralPath $info.FullName -Force)
        foreach ($entry in $metadataEntries) {
            if (($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'Python license metadata contains a reparse-point entry.' }
        }
        $licenses = Join-Path $info.FullName 'licenses'
        $target = Join-Path $pythonLicenseTarget $info.BaseName
        if (Test-Path -LiteralPath $licenses -PathType Container) {
            $licenseRoot = [IO.Path]::GetFullPath($licenses) + [IO.Path]::DirectorySeparatorChar
            $pendingDirectories = New-Object 'System.Collections.Generic.Stack[string]'
            $pendingDirectories.Push($licenses)
            while ($pendingDirectories.Count -gt 0) {
                $directory = $pendingDirectories.Pop()
                foreach ($licenseFile in @(Get-ChildItem -LiteralPath $directory -Force)) {
                    if (($licenseFile.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'Python license tree contains a reparse-point entry.' }
                    if ($licenseFile.PSIsContainer) { $pendingDirectories.Push($licenseFile.FullName); continue }
                    $relativeLicensePath = $licenseFile.FullName.Substring($licenseRoot.Length)
                    $components = $relativeLicensePath -split '[\\/]'
                    if ($components -contains '__pycache__' -or $licenseFile.Extension -in @('.pyc','.pyo')) { continue }
                    $pythonLicenseCopies.Add([pscustomobject]@{ Source = $licenseFile.FullName; Destination = (Join-Path $target $relativeLicensePath) })
                }
            }
        }
        foreach ($notice in @($metadataEntries | Where-Object { -not $_.PSIsContainer -and $_.Name -match '^(LICENSE|COPYING|NOTICE|AUTHORS)' })) {
            if ($notice.Extension -in @('.pyc','.pyo')) { continue }
            $pythonLicenseCopies.Add([pscustomobject]@{ Source = $notice.FullName; Destination = (Join-Path $target $notice.Name) })
        }
    }
    foreach ($licenseCopy in $pythonLicenseCopies) {
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $licenseCopy.Destination) | Out-Null
        Copy-Item -LiteralPath $licenseCopy.Source -Destination $licenseCopy.Destination -Force
    }
    # Resolve exact versions from THIS restore + published deps, not every cache
    # version or a fixed package-name whitelist. Includes conservative build/download
    # evidence and runtime packs; collection is not a legal audit or full SBOM.
    $nativeLicenseTarget = Join-Path $publishDir 'LICENSES/native-runtime'
    $assetsPath = Join-Path (Split-Path -Parent $project) 'obj/project.assets.json'
    $depsPath = Join-Path $publishDir 'WeChat-History.deps.json'
    $assets = Get-Content -LiteralPath $assetsPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $deps = Get-Content -LiteralPath $depsPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $resolvedPackages = @{}
    function Add-ResolvedLicensePackage([string]$Key, [string]$Evidence) {
        $keyLower = $Key.ToLowerInvariant()
        if ($keyLower -notmatch '^[a-z0-9_.-]+/[a-z0-9_.+-]+$') { throw 'Invalid resolved package identity.' }
        if (-not $resolvedPackages.ContainsKey($keyLower)) {
            $resolvedPackages[$keyLower] = [ordered]@{ package = $keyLower; evidence = @(); published = $false }
        }
        $resolvedPackages[$keyLower].evidence += $Evidence
        if ($Evidence -eq 'published-deps') { $resolvedPackages[$keyLower].published = $true }
    }
    foreach ($entry in $assets.libraries.PSObject.Properties) {
        if ($entry.Value.type -eq 'package') { Add-ResolvedLicensePackage $entry.Name 'project-assets' }
    }
    foreach ($framework in $assets.project.frameworks.PSObject.Properties) {
        foreach ($download in @($framework.Value.downloadDependencies)) {
            if ($null -eq $download) { continue }
            $versions = @($download.version.Trim('[',']').Split(',') | ForEach-Object { $_.Trim() } | Select-Object -Unique)
            if ($versions.Count -ne 1) { throw 'Runtime download dependency version must be exact.' }
            Add-ResolvedLicensePackage ($download.name + '/' + $versions[0]) 'assets-exact-download'
        }
    }
    foreach ($entry in $deps.libraries.PSObject.Properties) {
        if ($entry.Value.type -eq 'package') { Add-ResolvedLicensePackage $entry.Name 'published-deps' }
        elseif ($entry.Value.type -eq 'runtimepack') { Add-ResolvedLicensePackage ($entry.Name -replace '^runtimepack\.', '') 'published-deps' }
    }
    $packageFolders = @($assets.packageFolders.PSObject.Properties | ForEach-Object { $_.Name })
    $licenseReport = [ordered]@{
        schemaVersion = 1; scope = 'Exact resolved packages plus conservative restore/download evidence; not a legal audit or full SBOM.'
        assetsSha256 = (Get-FileHash -LiteralPath $assetsPath -Algorithm SHA256).Hash.ToLowerInvariant()
        depsSha256 = (Get-FileHash -LiteralPath $depsPath -Algorithm SHA256).Hash.ToLowerInvariant()
        packages = @(); missingLicenseTexts = @()
    }
    foreach ($key in @($resolvedPackages.Keys | Sort-Object)) {
        $packageRoot = $null
        foreach ($folder in $packageFolders) {
            $candidate = Join-Path $folder $key
            if (Test-Path -LiteralPath $candidate -PathType Container) { $packageRoot = $candidate; break }
        }
        if (-not $packageRoot) { throw "Resolved package is absent from restore cache: $key" }
        $target = Join-Path $nativeLicenseTarget $key
        New-Item -ItemType Directory -Force -Path $target | Out-Null
        $materials = @{}
        $cacheMaterials = @(Get-ChildItem -LiteralPath $packageRoot -File -Recurse | Where-Object {
            $_.Name -match '(^|[-_])(LICENSE|NOTICE|THIRD[-_]?PARTY|COPYING|COPYRIGHT|AUTHORS)' -or $_.Extension -eq '.nuspec'
        })
        foreach ($notice in $cacheMaterials) {
            $relative = $notice.FullName.Substring($packageRoot.TrimEnd('\','/').Length + 1)
            $destination = Join-Path $target $relative
            New-Item -ItemType Directory -Force -Path (Split-Path -Parent $destination) | Out-Null
            Copy-Item -LiteralPath $notice.FullName -Destination $destination -Force
            $hash = (Get-FileHash -LiteralPath $notice.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($hash -ne (Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash.ToLowerInvariant()) { throw 'License copy hash mismatch.' }
            $materials[$relative.ToLowerInvariant()] = [ordered]@{ file = $relative.Replace('\','/'); source = 'resolved-package-cache'; sha256 = $hash; bytes = $notice.Length }
        }
        # Upstream full texts/NOTICE, tied to the exact component/version and a
        # provenance/hash index. No network downloads are performed by Publish.
        $supplement = Join-Path $licenseSource ('nuget/' + $key)
        if (Test-Path -LiteralPath $supplement -PathType Container) {
            $sourceIndex = Join-Path $supplement 'SOURCES.json'
            if (-not (Test-Path -LiteralPath $sourceIndex)) { throw "Supplemental license provenance is missing: $key" }
            $provenance = Get-Content -LiteralPath $sourceIndex -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($provenance.package.ToLowerInvariant() -ne $key) { throw 'Supplemental license identity mismatch.' }
            foreach ($material in $provenance.files) {
                $file = Join-Path $ProjectRoot $material.file
                $full = [IO.Path]::GetFullPath($file)
                $prefix = [IO.Path]::GetFullPath($supplement).TrimEnd('\') + '\'
                if (-not $full.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) { throw 'License provenance path escapes component.' }
                $hash = (Get-FileHash -LiteralPath $full -Algorithm SHA256).Hash.ToLowerInvariant()
                if ($hash -ne $material.sha256 -or (Get-Item -LiteralPath $full).Length -ne $material.bytes) { throw 'Supplemental license hash/length mismatch.' }
                $relative = $full.Substring($prefix.Length)
                $destination = Join-Path $target $relative
                if ((Test-Path -LiteralPath $destination) -and $hash -ne (Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash.ToLowerInvariant()) { throw 'License cache/provenance content mismatch.' }
                New-Item -ItemType Directory -Force -Path (Split-Path -Parent $destination) | Out-Null
                Copy-Item -LiteralPath $full -Destination $destination -Force
                $materials[$relative.ToLowerInvariant()] = [ordered]@{ file = $relative.Replace('\','/'); source = $material.source; sha256 = $hash; bytes = $material.bytes }
            }
            Copy-Item -LiteralPath $sourceIndex -Destination $target -Force
        }
        $licenseTexts = @($materials.Values | Where-Object { [IO.Path]::GetFileName($_.file) -match '(^|[-_])(LICENSE|COPYING)' })
        if ($licenseTexts.Count -eq 0) { $licenseReport.missingLicenseTexts += $key }
        $entry = $resolvedPackages[$key]
        $licenseReport.packages += [ordered]@{ package = $key; evidence = @($entry.evidence | Select-Object -Unique); published = $entry.published; licenseTextPresent = $licenseTexts.Count -gt 0; files = @($materials.Values | Sort-Object { $_.file }) }
    }
    $licenseReport | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath (Join-Path $nativeLicenseTarget 'collection-report.json') -Encoding UTF8
    $licenseReport | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath (Join-Path $publishRoot 'native-license-report.json') -Encoding UTF8
    if ($licenseReport.missingLicenseTexts.Count -gt 0) {
        Write-Warning ('License full-text gaps (metadata retained; not compliance approval): ' + ($licenseReport.missingLicenseTexts -join ', '))
    }
    $pyInstallerCopying = Join-Path $sitePackages 'pyinstaller-6.22.3.dist-info/licenses/COPYING.txt'
    if (Test-Path -LiteralPath $pyInstallerCopying) {
        Copy-Item -LiteralPath $pyInstallerCopying -Destination $pythonLicenseTarget -Force
    }
    $docsSource = Join-Path $ProjectRoot 'docs'
    if (Test-Path -LiteralPath $docsSource) {
        Copy-Item -LiteralPath $docsSource -Destination $publishDir -Recurse -Force
    }

    if ($null -ne $tinyAsrComponent) {
        $componentTarget = Join-Path $workerTarget 'tinyasr'
        New-Item -ItemType Directory -Path $componentTarget | Out-Null
        foreach ($name in @('tinyasr.dll', 'runtime.json', 'tinyasr-source.tar.gz', 'LICENSE', 'LICENSE-EXCEPTION.md', 'BUILD.md')) {
            Copy-Item -LiteralPath (Join-Path $tinyAsrComponent $name) -Destination (Join-Path $componentTarget $name)
        }
        Invoke-Checked $python @('-I', '-B', '-X', 'utf8', (Join-Path $PSScriptRoot 'tinyasr/component.py'),
            'validate', '--directory', $componentTarget)
        Invoke-Checked $python @('-I', '-B', '-X', 'utf8', (Join-Path $PSScriptRoot 'tinyasr/component.py'),
            'evaluation-source', '--directory', $publishDir, '--source-state', $sourceState)
    }

    if (-not $SkipSmokeTest) {
        Write-Output 'Smoke-testing the packaged worker over its real stdio protocol...'
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = $workerExe
        $psi.Arguments = '--demo "' + $demoFile + '"'
        $psi.WorkingDirectory = $publishDir
        $psi.UseShellExecute = $false
        $psi.CreateNoWindow = $true
        $psi.RedirectStandardInput = $true
        $psi.RedirectStandardOutput = $true
        $psi.RedirectStandardError = $true
        $psi.StandardOutputEncoding = [System.Text.Encoding]::UTF8
        $psi.StandardErrorEncoding = [System.Text.Encoding]::UTF8
        # Never let a release smoke test inspect or sweep the user's app data
        # or shared temporary directories. All test state belongs to this build.
        $smokeRoot = Join-Path $publishRoot 'smoke-data'
        $smokeLocal = Join-Path $smokeRoot 'local'
        $smokeTemp = Join-Path $smokeRoot 'temp'
        New-Item -ItemType Directory -Force -Path $smokeLocal, $smokeTemp | Out-Null
        $psi.EnvironmentVariables['LOCALAPPDATA'] = $smokeLocal
        $psi.EnvironmentVariables['TEMP'] = $smokeTemp
        $psi.EnvironmentVariables['TMP'] = $smokeTemp
        $psi.EnvironmentVariables['WECHAT_MEMORY_TEMP_ROOT'] = Join-Path $smokeLocal 'WechatMemoryNative/worker-temp/worker-publish-smoke'
        $process = [System.Diagnostics.Process]::Start($psi)

        function Send-Request([string]$line) {
            $process.StandardInput.WriteLine($line)
            $process.StandardInput.Flush()
        }
        function Read-ResponseLine([int]$seconds = 30) {
            $task = $process.StandardOutput.ReadLineAsync()
            if (-not $task.Wait([TimeSpan]::FromSeconds($seconds))) { throw 'Timed out waiting for a worker response.' }
            return $task.Result
        }

        try {
            $report = [ordered]@{ worker = $workerExe; demo = $demoFile }

            Send-Request '{"protocolVersion":1,"requestId":"smoke-hello","type":"request","command":"hello","payload":{}}'
            $hello = (Read-ResponseLine) | ConvertFrom-Json
            if (-not $hello.ok -or $hello.result.protocolVersion -ne 1) { throw 'Packaged worker hello failed.' }
            # Source-session IDs are ephemeral authorizations, not portable evidence.
            $report.hello = [ordered]@{ protocolVersion = $hello.result.protocolVersion; capabilities = @($hello.result.capabilities); sourceCapabilities = $hello.result.sourceCapabilities }

            Send-Request '{"protocolVersion":1,"requestId":"smoke-list","type":"request","command":"list_conversations","payload":{"source":"demo"}}'
            $list = (Read-ResponseLine) | ConvertFrom-Json
            if (-not $list.ok -or $list.result.items.Count -lt 3) { throw 'Packaged worker list_conversations failed.' }
            $report.conversationCount = $list.result.items.Count

            Send-Request '{"protocolVersion":1,"requestId":"smoke-messages","type":"request","command":"get_messages","payload":{"conversationId":"demo-chat-001","startDate":"2026-11-24","endDate":"2026-11-24","offset":0,"limit":50}}'
            $messages = (Read-ResponseLine) | ConvertFrom-Json
            if (-not $messages.ok -or $messages.result.total -ne 4) { throw 'Packaged worker date filter returned an unexpected total.' }
            $report.filteredMessages = $messages.result.total

            # The UI previews newest-first; this also catches a stale worker copy.
            Send-Request '{"protocolVersion":1,"requestId":"smoke-desc","type":"request","command":"get_messages","payload":{"conversationId":"demo-chat-001","order":"desc","offset":0,"limit":50}}'
            $desc = (Read-ResponseLine) | ConvertFrom-Json
            Send-Request '{"protocolVersion":1,"requestId":"smoke-asc","type":"request","command":"get_messages","payload":{"conversationId":"demo-chat-001","offset":0,"limit":50}}'
            $asc = (Read-ResponseLine) | ConvertFrom-Json
            if (-not $desc.ok -or -not $asc.ok -or $desc.result.total -ne $asc.result.total) { throw 'Packaged worker message ordering failed.' }
            if ($desc.result.items[0].id -eq $asc.result.items[0].id) { throw 'Packaged worker ignored the desc order parameter.' }
            if ([datetime]$desc.result.items[0].timestamp -lt [datetime]$desc.result.items[-1].timestamp) { throw 'Packaged worker desc order is not newest-first.' }
            $report.orderCheck = $true

            Send-Request '{"protocolVersion":1,"requestId":"smoke-shutdown","type":"request","command":"shutdown","payload":{}}'
            $shutdown = (Read-ResponseLine) | ConvertFrom-Json
            if (-not $shutdown.ok -or -not $shutdown.result.shutdown) { throw 'Packaged worker shutdown failed.' }

            $process.StandardInput.Close()
            if (-not $process.WaitForExit(15000)) { throw 'Packaged worker did not exit after shutdown.' }
            if ($process.ExitCode -ne 0) { throw "Packaged worker exited with code $($process.ExitCode)." }
            $report.exitCode = $process.ExitCode
            $stderrText = $process.StandardError.ReadToEnd()
            $report.stderrLineCount = @($stderrText -split "`r?`n" | Where-Object { $_.Trim().Length -gt 0 }).Count

            $report | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $publishRoot 'publish-report.json') -Encoding UTF8
            $report | ConvertTo-Json -Depth 6
        } finally {
            try { if (-not $process.HasExited) { $process.Kill(); $process.WaitForExit() } } catch { }
        }
        Write-Output 'Smoke-testing AI scope capabilities using only the just-packaged worker...'
        Invoke-Checked $python @(
            '-I', '-X', 'utf8', (Join-Path $PSScriptRoot 'Test-AiPackagedWorker.py'),
            '--publish-directory', $publishDir,
            '--test-directory', (Join-Path $publishRoot 'ai-worker-smoke')
        )
    }

    # BUILD-INFO is the last completion marker. It binds this exact source
    # snapshot, toolchain/dependency metadata, resolved assets/deps and payload.
    # A dirty candidate explicitly remains uncommitted; packaging is separate
    # and this record makes no product-acceptance claim.
    $smokeStatus = if ($SkipSmokeTest) { 'skipped' } else { 'completed' }
    Invoke-Checked $python @('-I', '-B', '-X', 'utf8', $provenanceTool, 'finalize',
        '--project-root', $ProjectRoot, '--state-file', $sourceState,
        '--environment-file', $buildEnvironment, '--dotnet', $dotnet,
        '--app-directory', $publishDir, '--assets', $assetsPath, '--ffmpeg-input', $ffmpegInput, '--smoke-test', $smokeStatus)

    $files = @(Get-ChildItem -LiteralPath $publishDir -Recurse -File)
    $size = ($files | Measure-Object -Property Length -Sum).Sum
    Write-Output ("Published to: " + $publishDir)
    Write-Output ("Files: " + $files.Count + ", Bytes: " + $size)
} finally { Pop-Location }
