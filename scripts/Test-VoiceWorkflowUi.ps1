param(
    [Parameter(Mandatory = $true)][string]$Executable,
    [string]$TestDirectory
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/NativeUiTest.Common.ps1"
$repository = Split-Path -Parent $PSScriptRoot
$session = New-NativeUiSession -Executable $Executable -TestDirectory $TestDirectory -RepositoryRoot $repository -ExcludeSettings
$report = [ordered]@{ schemaVersion = 1; scope = 'Actual WinUI with explicit synthetic RPC fixture; no WeChat or ASR execution.'; ok = $false; passed = $false; stage = 'launch' }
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
function Summary { $element = Find-Id 'VoiceBatchSummary'; if ($null -eq $element) { return '' }; return $element.Current.Name }
try {
    # Only this isolated session's source peer is replaced. No product seam,
    # user profile, real worker, or existing application directory is changed.
    $fixture = Join-Path $session.Directory 'voice-ui-worker.py'
    Copy-Item -LiteralPath (Join-Path $repository 'tests/NativeApp.Tests/fixtures/voice_vm_worker.py') -Destination $fixture
    $launcher = @('import runpy,sys',
        ('sys.argv = [{0}, "ui", {1}]' -f ($fixture | ConvertTo-Json -Compress), ($session.Output | ConvertTo-Json -Compress)),
        ('runpy.run_path({0}, run_name="__main__")' -f ($fixture | ConvertTo-Json -Compress)))
    [IO.File]::WriteAllLines((Join-Path $session.Directory 'src/PythonWorker/worker.py'), $launcher, (New-Object Text.UTF8Encoding($false)))
    $session.App = Start-Process -FilePath $session.Executable -WorkingDirectory (Split-Path -Parent $session.Executable) -WindowStyle Hidden -PassThru
    $session.AppHandle = $session.App.Handle
    $session.AppStartTicks = $session.App.StartTime.ToUniversalTime().Ticks
    $app = $session.App
    $handle = Wait-State { $app.Refresh(); if ($app.HasExited) { throw 'App exited before UI.' }; if ($app.MainWindowHandle -ne [IntPtr]::Zero) { $app.MainWindowHandle } } 'app window'
    [NativeUiEvidence]::SetForegroundWindow($handle) | Out-Null
    $window = $AE::FromHandle($handle)
    $null = Wait-State { $button = Find-Id 'ConnectWechatButton'; if ($null -ne $button -and $button.Current.IsEnabled) { $button } } 'synthetic account'
    Register-NativeUiChildren $session
    (Find-Id 'VoiceTab').GetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern).Select()
    $toggle = Wait-State { Find-Id 'EnableVoiceToggle' } 'voice toggle'
    $toggle.GetCurrentPattern([Windows.Automation.TogglePattern]::Pattern).Toggle()
    Invoke-Button (Find-Id 'ConnectWechatButton')
    $confirm = Wait-State { Find-Name '连接（会重启微信一次）' } 'synthetic-only connection confirmation'
    Invoke-Button $confirm
    $null = Wait-State { $button = Find-Id 'TranscribeButton'; if ($null -ne $button -and $button.Current.IsEnabled) { $true } } 'transcribe enabled'
    $report.stage = 'partial-batch'
    Invoke-Button (Find-Id 'TranscribeButton')
    $null = Wait-State { if ((Summary) -like '*失败 1*' -and (Find-Id 'RetryVoiceButton').Current.IsEnabled) { $true } } 'partial result and retry'
    if ((Find-Id 'VoiceFailureDetails').Current.Name -notlike '*第 2 条*') { throw 'Per-item failure details were missing.' }
    Save-NativeUiShot $session '01-partial-batch.png' { (Summary) -like '*失败 1*' } 'batch failure details'
    $report.stage = 'retry'
    Invoke-Button (Find-Id 'RetryVoiceButton')
    $null = Wait-State { if ((Summary) -like '*新成功 2*' -and -not (Find-Id 'RetryVoiceButton').Current.IsEnabled) { $true } } 'successful original-scope retry'
    Save-NativeUiShot $session '02-retried.png' { (Summary) -like '*新成功 2*' } 'retry completed'
    $report.stage = 'cancel'
    Invoke-Button (Find-Id 'TranscribeButton')
    $null = Wait-State { $button = Find-Id 'CancelVoiceButton'; if ($null -ne $button -and $button.Current.IsEnabled) { $true } } 'cancel enabled'
    Invoke-Button (Find-Id 'CancelVoiceButton')
    $null = Wait-State { if ((Summary) -like '*已停止*未处理 2*' -and (Find-Id 'RetryVoiceButton').Current.IsEnabled) { $true } } 'cancelled batch result'
    Save-NativeUiShot $session '03-cancelled.png' { (Summary) -like '*已停止*未处理 2*' } 'cancelled batch retained'
    $report.stage = 'search-opt-in'
    Invoke-Button (Find-Name '全局搜索')
    $check = Wait-State { $element = Find-Id 'GlobalIncludeTranscripts'; if ($null -ne $element -and -not $element.Current.IsOffscreen) { $element } } 'transcript checkbox'
    if ($check.GetCurrentPattern([Windows.Automation.TogglePattern]::Pattern).Current.ToggleState -ne [Windows.Automation.ToggleState]::Off) { throw 'Transcript search must default off.' }
    $check.GetCurrentPattern([Windows.Automation.TogglePattern]::Pattern).Toggle()
    (Find-Id 'GlobalMessageSearch').GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern).SetValue('合成关键词')
    $null = Wait-State { $button = Find-Id 'GlobalSearchButton'; if ($null -ne $button -and $button.Current.IsEnabled) { $true } } 'search enabled'
    Invoke-Button (Find-Id 'GlobalSearchButton')
    $null = Wait-State { $requests = @(Get-Content -LiteralPath (Join-Path $session.Output 'requests.jsonl') -Encoding UTF8 | ForEach-Object { $_ | ConvertFrom-Json }); if (@($requests | Where-Object { $_.command -eq 'search_messages' }).Count -eq 1) { $true } } 'search request'
    $requests = @(Get-Content -LiteralPath (Join-Path $session.Output 'requests.jsonl') -Encoding UTF8 | ForEach-Object { $_ | ConvertFrom-Json })
    $search = @($requests | Where-Object { $_.command -eq 'search_messages' })[0]
    if ($search.payload.includeTranscripts -ne $true) { throw 'Checkbox selection did not reach request.' }
    $retry = @($requests | Where-Object { $_.command -eq 'retry_voice_transcription' })[0]
    if (@($retry.payload.psobject.Properties).Count -ne 1 -or -not $retry.payload.retryToken) { throw 'Retry replaced its bound scope.' }
    Save-NativeUiShot $session '04-search-opt-in.png' { (Find-Id 'GlobalIncludeTranscripts').GetCurrentPattern([Windows.Automation.TogglePattern]::Pattern).Current.ToggleState -eq [Windows.Automation.ToggleState]::On } 'transcript search enabled'
    $report.ok = $true; $report.passed = $true; $report.stage = 'completed'
} catch {
    $report.error = $_.Exception.Message; $report.errorStack = $_.ScriptStackTrace
} finally {
    Complete-NativeUiSession $session $report
    Write-Output ('Voice workflow UI passed=' + $report.passed + ' evidence=' + $session.Directory)
}
if (-not $report.ok) { exit 1 }
