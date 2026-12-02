$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$env:DOTNET_CLI_HOME = Join-Path $ProjectRoot '.tools/cli'
$env:DOTNET_CLI_TELEMETRY_OPTOUT = '1'
$env:DOTNET_SKIP_FIRST_TIME_EXPERIENCE = '1'
$env:DOTNET_GENERATE_ASPNET_CERTIFICATE = 'false'
$env:DOTNET_NOLOGO = '1'
$env:PYTHONUTF8 = '1'

function Get-ProjectDotnet {
    $local = Join-Path $ProjectRoot '.tools/dotnet/dotnet.exe'
    if (Test-Path -LiteralPath $local) { return $local }
    $system = Get-Command dotnet -ErrorAction SilentlyContinue
    if (-not $system) { throw 'No .NET SDK. Run scripts/Bootstrap-Dotnet.ps1 or install the documented SDK yourself.' }
    return $system.Source
}
function Get-ProjectPython {
    $python = Join-Path $ProjectRoot '.venv/Scripts/python.exe'
    if (-not (Test-Path -LiteralPath $python)) { throw 'Run scripts/Prepare-Python.ps1 first.' }
    return $python
}
function Invoke-Checked {
    param([string]$File, [string[]]$Arguments)
    $previousErrorActionPreference = $ErrorActionPreference
    try {
        # Windows PowerShell 5.1 wraps redirected native stderr in ErrorRecords.
        # Keep those diagnostics as text without hiding real PowerShell errors.
        $ErrorActionPreference = 'Continue'
        & $File @Arguments 2>&1 | ForEach-Object -ErrorAction Stop {
            if ($_ -is [System.Management.Automation.ErrorRecord]) {
                if ($_.FullyQualifiedErrorId -notin @('NativeCommandError', 'NativeCommandErrorMessage')) { throw $_ }
                $_.ToString()
            } else { $_ }
        }
        $exitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousErrorActionPreference
    }
    if ($exitCode -ne 0) { throw "Command failed (exit $exitCode): $File" }
}
