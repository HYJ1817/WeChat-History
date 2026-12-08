# Sequential packaged-app UI acceptance driver. Evidence-only: it never alters
# the product, never retries a failed suite, and records every outcome.
# Usage: powershell -File scripts/Run-PackagedUiAcceptance.ps1 -AppDirectory <publish app dir> -EvidenceRoot <fresh dir>
param(
    [Parameter(Mandatory=$true)][string]$AppDirectory,
    [Parameter(Mandatory=$true)][string]$EvidenceRoot
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$app = (Resolve-Path -LiteralPath $AppDirectory).Path
$exe = Join-Path $app 'WeChat-History.exe'
if (-not (Test-Path -LiteralPath $exe)) { throw "Packaged executable not found: $exe" }
if (Test-Path -LiteralPath $EvidenceRoot) { throw "Evidence root must not exist: $EvidenceRoot" }
New-Item -ItemType Directory -Path $EvidenceRoot -Force | Out-Null

$suites = @('Settings','Core','Edges','Guards','Selection','SettingsRestart')
$summary = [ordered]@{ schemaVersion=1; utcStart=[DateTime]::UtcNow.ToString('o'); app=$exe; suites=@{}; allPassed=$true; stoppedAfter=$null }
foreach ($suite in $suites) {
    $log = Join-Path $EvidenceRoot ($suite + '.log')
    $started = [DateTime]::UtcNow
    $proc = Start-Process -FilePath 'powershell.exe' -PassThru -Wait -NoNewWindow `
        -RedirectStandardOutput $log -RedirectStandardError (Join-Path $EvidenceRoot ($suite + '.err.log')) `
        -ArgumentList ('-NoProfile -ExecutionPolicy Bypass -File "{0}" -Executable "{1}" -Suite {2} -PackagedWorker' -f (Join-Path $PSScriptRoot 'Test-NativeAiAssistant.ps1'), $exe, $suite)
    $passed = ($proc.ExitCode -eq 0)
    $summary.suites[$suite] = [ordered]@{ exitCode=$proc.ExitCode; passed=$passed; seconds=[math]::Round(([DateTime]::UtcNow-$started).TotalSeconds,1); log=$log }
    if (-not $passed) {
        $summary.allPassed = $false
        $summary.stoppedAfter = $suite
        break
    }
}
$summary.utcEnd = [DateTime]::UtcNow.ToString('o')
$summary | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $EvidenceRoot 'acceptance-summary.json') -Encoding UTF8
Write-Output ('UI-ACCEPTANCE allPassed=' + $summary.allPassed + ' stoppedAfter=' + $summary.stoppedAfter)
exit $(if ($summary.allPassed) { 0 } else { 1 })
