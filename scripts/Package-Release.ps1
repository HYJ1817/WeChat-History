<#
.SYNOPSIS
Construct a supported version's portable ZIP, real NSIS installer and checksums explicitly.
.DESCRIPTION
This is packaging, not product acceptance. Supply the exact app directory chosen
by the caller after their separate acceptance workflow. No acceptance is inferred.
Requires fresh OutputRoot, BUILD-INFO, unmodified build payload and the exact
FFmpeg source ZIP. The source ZIP is copied unchanged as a separate checksummed
release asset, never inside the portable application or installer. Never runs the
app, worker or installer. All license bytes are copied unchanged. NSIS must be an
explicit absolute makensis.exe path (no download or PATH fallback).

Clean committed build example (run only when ready to package):
  .\scripts\Package-Release.ps1 -AcceptedAppDirectory 'C:\build\微信记忆App' `
    -OutputRoot 'C:\packages\v0.4.0-final-01' `
    -MakensisPath 'C:\tools\NSIS\makensis.exe' -Version '0.4.0' `
    -FfmpegSourceArchivePath 'C:\sources\ffmpeg-source.zip'

An uncommitted build additionally requires -AllowDirtyCandidate. Its artifact
names include '-candidate' and its source identity never claims to be committed.
Distribute only files listed in RELEASE-MANIFEST.json/distributionFiles, not the
retained packaging-evidence directory. A failure preserves partial evidence and
is not a completed release. This command does not sign or publish anything.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$AcceptedAppDirectory,
    [Parameter(Mandatory = $true)][string]$OutputRoot,
    [Parameter(Mandatory = $true)][string]$MakensisPath,
    [Parameter(Mandatory = $true)][string]$FfmpegSourceArchivePath,
    [Parameter(Mandatory = $true)][ValidateSet('0.4.0','0.4.1','0.5.0')][string]$Version,
    [switch]$AllowDirtyCandidate
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/Common.ps1"
$python = Get-ProjectPython
$arguments = @('-I', '-B', '-X', 'utf8', (Join-Path $PSScriptRoot 'release_tooling.py'), 'package',
    '--project-root', $ProjectRoot,
    '--accepted-app-directory', $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($AcceptedAppDirectory),
    '--output-root', $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputRoot),
    '--makensis-path', $MakensisPath, '--version', $Version,
    '--ffmpeg-source-archive-path', $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($FfmpegSourceArchivePath))
if ($AllowDirtyCandidate) { $arguments += '--allow-dirty-candidate' }
Invoke-Checked $python $arguments
