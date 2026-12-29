param(
    [string]$SourceDirectory,
    [string]$OutputDirectory,
    [string]$CargoPath
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/../Common.ps1"
$revision = '8bdecc4d2bdd3eb53f3c7961372f8b102ea86dd0'
$target = 'x86_64-pc-windows-msvc'
if (-not [Environment]::Is64BitProcess) { throw 'TinyASR requires a 64-bit build process.' }
if ([string]::IsNullOrWhiteSpace($SourceDirectory)) {
    $SourceDirectory = Join-Path $ProjectRoot '.tools/tinyasr/upstream'
}
if ([string]::IsNullOrWhiteSpace($OutputDirectory)) {
    $OutputDirectory = Join-Path $ProjectRoot '.tools/tinyasr/runtime'
}
$source = [IO.Path]::GetFullPath($SourceDirectory)
$output = [IO.Path]::GetFullPath($OutputDirectory)
if (Test-Path -LiteralPath $output) { throw 'OutputDirectory already exists; use a new component directory.' }
if ([string]::IsNullOrWhiteSpace($CargoPath)) {
    $localCargo = Join-Path $ProjectRoot '.tools/tinyasr/cargo/bin/cargo.exe'
    if (Test-Path -LiteralPath $localCargo) {
        $CargoPath = $localCargo
        $env:RUSTUP_HOME = Join-Path $ProjectRoot '.tools/tinyasr/rustup'
        $env:CARGO_HOME = Join-Path $ProjectRoot '.tools/tinyasr/cargo'
    } else {
        $command = Get-Command cargo -ErrorAction SilentlyContinue
        if (-not $command) { throw 'Install stable Rust for x86_64-pc-windows-msvc (edition 2024 support) and the Visual C++ build tools.' }
        $CargoPath = $command.Source
    }
}
if (-not (Test-Path -LiteralPath $source)) {
    Invoke-Checked 'git' @('clone', '--filter=blob:none', '--sparse', 'https://github.com/dkaraush/tinyasr.git', $source)
    Invoke-Checked 'git' @('-C', $source, 'sparse-checkout', 'set', 'src', 'include')
}
$sourceState = @(& git -C $source status --porcelain --untracked-files=no)
if ($LASTEXITCODE -ne 0 -or $sourceState.Count -ne 0) { throw 'The upstream source checkout has tracked modifications.' }
Invoke-Checked 'git' @('-C', $source, 'checkout', '--detach', $revision)
$actualRevision = (& git -C $source rev-parse HEAD).Trim()
if ($LASTEXITCODE -ne 0 -or $actualRevision -ne $revision) { throw 'TinyASR source revision mismatch.' }
$buildRoot = Join-Path $ProjectRoot 'artifacts/tinyasr-native-build'
# Cargo 1.101 keeps the additional cdylib under release/build/<crate>/<hash>/out;
# it does not copy that crate type into release/. A fresh target avoids stale DLLs.
$buildTarget = Join-Path $buildRoot ([Guid]::NewGuid().ToString('N'))
Invoke-Checked $CargoPath @('rustc', '--offline', '--manifest-path', (Join-Path $source 'Cargo.toml'),
    '--release', '--target', $target, '--features', 'c-api', '--lib', '--target-dir', $buildTarget,
    '--', '--crate-type', 'cdylib')
$dlls = @(Get-ChildItem -LiteralPath (Join-Path $buildTarget "$target/release") -Filter 'tinyasr*.dll' -File -Recurse)
if ($dlls.Count -ne 1) { throw 'Expected exactly one freshly compiled TinyASR DLL.' }
New-Item -ItemType Directory -Force -Path $output | Out-Null
Copy-Item -LiteralPath $dlls[0].FullName -Destination (Join-Path $output 'tinyasr.dll')
foreach ($name in @('LICENSE', 'LICENSE-EXCEPTION.md')) {
    Copy-Item -LiteralPath (Join-Path $source $name) -Destination (Join-Path $output $name)
}
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'BUILD.md') -Destination (Join-Path $output 'BUILD.md')
$cargoVersion = (& $CargoPath --version).Trim()
$python = Get-ProjectPython
Invoke-Checked $python @('-I', '-X', 'utf8', (Join-Path $PSScriptRoot 'component.py'), 'manifest',
    '--directory', $output, '--source', $source, '--cargo-version', $cargoVersion)
Invoke-Checked $python @('-I', '-X', 'utf8', (Join-Path $PSScriptRoot 'component.py'), 'validate', '--directory', $output)
Write-Output "TinyASR local component: $output"
