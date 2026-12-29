param(
    [Parameter(Mandatory=$true)][string]$Executable,
    [string]$TestDirectory
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/NativeUiTest.Common.ps1"
$repository = Split-Path -Parent $PSScriptRoot
$session = New-NativeUiSession -Executable $Executable -TestDirectory $TestDirectory -RepositoryRoot $repository -ExcludeSettings
$report = [ordered]@{ schemaVersion=1; scope='Actual WinUI and production worker dispatcher; explicitly authored plaintext SQLite and SILK silence; account discovery/connect are fixtures. No real WeChat or user recordings.'; ok=$false; passed=$false; stage='launch' }
$AE = [Windows.Automation.AutomationElement]; $TS = [Windows.Automation.TreeScope]; $CT = [Windows.Automation.ControlType]
$window = $null
function Find-Id([string]$Id) {
    if ($null -eq $window) { return $null }
    $window.FindFirst($TS::Descendants, (New-Object Windows.Automation.PropertyCondition($AE::AutomationIdProperty, $Id)))
}
function Find-Name([string]$Name) {
    $window.FindFirst($TS::Descendants, (New-Object Windows.Automation.AndCondition(
        (New-Object Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $CT::Button)),
        (New-Object Windows.Automation.PropertyCondition($AE::NameProperty, $Name)))))
}
function Wait-State([scriptblock]$Read, [string]$Name) {
    $until = [DateTime]::UtcNow.AddSeconds(30)
    while ([DateTime]::UtcNow -lt $until) {
        $value = & $Read
        if ($value) { return $value }
        Start-Sleep -Milliseconds 150
    }
    throw "Timed out: $Name"
}
function Invoke-Button($Element) { $Element.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke() }
function Set-Text([string]$Id, [string]$Text) { (Find-Id $Id).GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern).SetValue($Text) }
function Select-Tab([string]$Id) { (Find-Id $Id).GetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern).Select() }
function Read-Responses {
    $file = Join-Path $session.Output 'responses.jsonl'
    if (-not (Test-Path -LiteralPath $file)) { return @() }
    return @(Get-Content -Encoding UTF8 -LiteralPath $file | ForEach-Object { $_ | ConvertFrom-Json })
}
try {
    $fixture = Join-Path $repository 'tests/NativeApp.Tests/fixtures/workspace_real_worker.py'
    $launcher = @('import runpy,sys',
        ('sys.argv = [{0}, {1}, {2}]' -f ($fixture | ConvertTo-Json -Compress), ($repository | ConvertTo-Json -Compress), ($session.Output | ConvertTo-Json -Compress)),
        ('runpy.run_path({0}, run_name="__main__")' -f ($fixture | ConvertTo-Json -Compress)))
    [IO.File]::WriteAllLines((Join-Path $session.Directory 'src/PythonWorker/worker.py'), $launcher, (New-Object Text.UTF8Encoding($false)))
    $session.App = Start-Process -FilePath $session.Executable -WorkingDirectory (Split-Path -Parent $session.Executable) -WindowStyle Hidden -PassThru
    $session.AppHandle = $session.App.Handle
    $session.AppStartTicks = $session.App.StartTime.ToUniversalTime().Ticks
    $app = $session.App
    $handle = Wait-State { $app.Refresh(); if ($app.HasExited) { throw 'App exited before UI.' }; if ($app.MainWindowHandle -ne [IntPtr]::Zero) { $app.MainWindowHandle } } 'window'
    [NativeUiEvidence]::SetForegroundWindow($handle) | Out-Null
    $window = $AE::FromHandle($handle)
    $null = Wait-State { $button = Find-Id 'ConnectWechatButton'; if ($null -ne $button -and $button.Current.IsEnabled) { $true } } 'synthetic account'
    Register-NativeUiChildren $session
    Select-Tab 'VoiceTab'
    (Find-Id 'EnableVoiceToggle').GetCurrentPattern([Windows.Automation.TogglePattern]::Pattern).Toggle()
    Invoke-Button (Find-Id 'ConnectWechatButton')
    Invoke-Button (Wait-State { Find-Name '连接（会重启微信一次）' } 'fixture connection dialog')
    $null = Wait-State { $button = Find-Id 'MessageActionsButton'; if ($null -ne $button -and $button.Current.IsEnabled -and -not $button.Current.IsOffscreen) { $true } } 'message action'
    $report.stage='annotation'
    Invoke-Button (Find-Id 'MessageActionsButton')
    $null = Wait-State { Find-Id 'MessageNote' } 'note editor'
    (Find-Id 'MessageFavorite').GetCurrentPattern([Windows.Automation.TogglePattern]::Pattern).Toggle()
    Set-Text 'MessageTags' '工作, 待办'
    Set-Text 'MessageNote' '界面合成备注'
    Save-NativeUiShot $session '01-message-note.png' { (Find-Id 'MessageNote').GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern).Current.Value -eq '界面合成备注' } 'authored message note'
    Invoke-Button (Find-Name '保存资料')
    $null = Wait-State { if ($null -eq (Find-Id 'MessageDetailsDialog')) { $true } } 'saved dialog close'
    Select-Tab 'LibraryTab'
    Invoke-Button (Wait-State { $button = Find-Id 'RefreshLibraryButton'; if ($null -ne $button -and $button.Current.IsEnabled) { $button } } 'library refresh')
    $null = Wait-State { Find-Id 'EditSavedMessageButton' } 'saved note row'
    Invoke-Button (Find-Id 'EditSavedMessageButton')
    $null = Wait-State { Find-Id 'SavedNote' } 'saved metadata editor'
    Set-Text 'SavedNote' '修改后的界面合成备注'
    Invoke-Button (Find-Name '保存资料')
    $null = Wait-State { if ($null -eq (Find-Id 'SavedAnnotationDialog')) { $true } } 'edited note dialog close'
    Save-NativeUiShot $session '02-library.png' { $null -ne (Find-Id 'OpenSavedMessageButton') } 'saved metadata list'
    $report.stage='saved-message'
    Invoke-Button (Find-Id 'OpenSavedMessageButton')
    $null = Wait-State { $button = Find-Id 'BrowseContextConversation'; if ($null -ne $button -and $button.Current.IsEnabled) { $button } } 'verified saved message'
    Save-NativeUiShot $session '03-saved-original.png' { $null -ne (Find-Id 'ContextMessageActionsButton') } 'verified saved message context'
    Invoke-Button (Find-Id 'BrowseContextConversation')
    $null = Wait-State { $button = Find-Id 'VoiceActionsButton'; if ($null -ne $button -and $button.Current.IsEnabled -and -not $button.Current.IsOffscreen) { $true } } 'voice action'
    $report.stage='voice-playback'
    Invoke-Button (Find-Id 'VoiceActionsButton')
    $null = Wait-State { Find-Id 'VoiceCorrectionText' } 'voice editor'
    Invoke-Button (Find-Id 'PlayOriginalVoice')
    # MediaPlayerElement has no stable UIA peer on some WinUI versions. The
    # replay button changes only after the private WAV opens and MediaPlayer.Play succeeds.
    $null = Wait-State { $button = Find-Name '重新播放'; if ($null -ne $button -and $button.Current.IsEnabled) { $true } } 'audio opened and play invoked'
    $responses = @(Read-Responses)
    $prepared = @($responses | Where-Object command -eq 'prepare_voice_playback')[-1].result
    if (-not (Test-Path -LiteralPath $prepared.path)) { throw 'Prepared private WAV was absent.' }
    Set-Text 'VoiceCorrectionText' '界面校正唯一关键词'
    Save-NativeUiShot $session '04-voice-correction.png' { $null -ne (Find-Id 'PlayOriginalVoice') } 'audio controls and manual correction'
    Invoke-Button (Find-Name '保存校正')
    $null = Wait-State { if ($null -eq (Find-Id 'VoiceCorrectionDialog')) { $true } } 'voice correction saved'
    $null = Wait-State { if (-not (Test-Path -LiteralPath $prepared.path)) { $true } } 'private audio released'
    Invoke-Button (Find-Id 'VoiceActionsButton')
    $null = Wait-State { $button = Find-Name '恢复模型原文'; if ($null -ne $button -and $button.Current.IsEnabled) { $button } } 'reset correction'
    Invoke-Button (Find-Name '恢复模型原文')
    $null = Wait-State { if ($null -eq (Find-Id 'VoiceCorrectionDialog')) { $true } } 'correction restored'
    $report.stage='archive-entry'
    Select-Tab 'ExportTab'
    $null = Wait-State { $button = Find-Id 'IncrementalArchiveButton'; if ($null -ne $button -and $button.Current.IsEnabled -and -not $button.Current.IsOffscreen) { $true } } 'archive action'
    Save-NativeUiShot $session '05-incremental-archive.png' { (Find-Id 'IncrementalArchiveButton').Current.IsEnabled } 'incremental archive entry and options'
    $responses = @(Read-Responses)
    $corrected = @($responses | Where-Object command -eq 'correct_voice_transcript')
    if ($corrected.Count -ne 2 -or -not $corrected[0].result.saved -or -not $corrected[1].result.restored) { throw 'Correction and restore were not observed.' }
    if (@($responses | Where-Object command -eq 'update_message_annotation').Count -ne 1) { throw 'Saved metadata edit was not observed.' }
    $report.playbackReleased=$true; $report.correctedAndRestored=$true; $report.savedMessageRevalidated=$true
    $report.passed=$true; $report.ok=$true; $report.stage='completed'
} catch {
    $report.error=$_.Exception.Message; $report.errorStack=$_.ScriptStackTrace
    try { Save-NativeUiDiagnosticShot $session (Join-Path $session.Output 'failure-window.png') $handle } catch { }
} finally {
    Complete-NativeUiSession $session $report
    Write-Output ('Message workspace UI passed=' + $report.passed + ' evidence=' + $session.Directory)
}
if (-not $report.ok) { exit 1 }
