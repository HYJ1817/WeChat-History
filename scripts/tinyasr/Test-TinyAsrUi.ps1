param(
    [Parameter(Mandatory = $true)][string]$Executable,
    [string]$PreparedModelRoot,
    [string]$TestDirectory
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/../NativeUiTest.Common.ps1"
$repository = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$session = New-NativeUiSession -Executable $Executable -TestDirectory $TestDirectory -RepositoryRoot $repository -PackagedWorker -ExcludeSettings
$report = [ordered]@{ schemaVersion = 1; scope = 'Synthetic demo; model picker and cancel-only download dialogs; real packaged worker.'; ok = $false; passed = $false; checks = @(); stage = 'launch' }
$AE = [Windows.Automation.AutomationElement]
$TS = [Windows.Automation.TreeScope]
$CT = [Windows.Automation.ControlType]
$window = $null
function Find-Id([string]$Id) {
    if ($null -eq $window) { return $null }
    $window.FindFirst($TS::Descendants, (New-Object Windows.Automation.PropertyCondition($AE::AutomationIdProperty, $Id)))
}
function Wait-State([scriptblock]$Read, [string]$Name) {
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    while ([DateTime]::UtcNow -lt $deadline) {
        $value = & $Read
        if ($value) { return $value }
        Start-Sleep -Milliseconds 200
    }
    throw "Timed out: $Name"
}
function Invoke-Button($Element) { $Element.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke() }
function Current-Selection {
    $picker = Find-Id 'VoiceModelPicker'
    if ($null -eq $picker) { return '' }
    return @($picker.GetCurrentPattern([Windows.Automation.SelectionPattern]::Pattern).Current.GetSelection() | ForEach-Object { $_.Current.Name }) -join ''
}
try {
    if ($PreparedModelRoot) {
        $modelTarget = Join-Path $env:LOCALAPPDATA 'WechatMemoryNative/models'
        New-Item -ItemType Directory -Force -Path $modelTarget | Out-Null
        Copy-Item -LiteralPath (Join-Path ([IO.Path]::GetFullPath($PreparedModelRoot)) 'tinyasr') -Destination $modelTarget -Recurse
    }
    $app = Start-NativeUiApp $session (Join-Path $repository 'demo/conversations.json')
    $handle = Wait-State { $app.Refresh(); if ($app.HasExited) { throw 'Application exited before showing UI.' }; if ($app.MainWindowHandle -ne [IntPtr]::Zero) { $app.MainWindowHandle } } 'window'
    [NativeUiEvidence]::SetForegroundWindow($handle) | Out-Null
    $window = $AE::FromHandle($handle)
    $null = Wait-State { $list = Find-Id 'ConversationList'; if ($null -ne $list -and $list.FindAll($TS::Descendants, (New-Object Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $CT::ListItem))).Count -ge 3) { $true } } 'synthetic conversations'
    Register-NativeUiChildren $session
    $report.stage = 'voice-tab'
    $tab = Find-Id 'VoiceTab'
    $tab.GetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern).Select()
    $null = Wait-State { $picker = Find-Id 'VoiceModelPicker'; if ($null -ne $picker -and -not $picker.Current.IsOffscreen) { $true } } 'voice model picker'
    if ((Current-Selection) -notlike '*Whisper small*') { throw 'Whisper must remain the default model.' }
    Save-NativeUiShot $session '01-whisper-default.png' { (Current-Selection) -like '*Whisper small*' } 'default Whisper model'

    foreach ($item in @(@{ Name = 'TinyASR 普通话（简体）'; Size = '39'; File = '02-tinyasr-zh.png' },
                        @{ Name = 'TinyASR 粤语'; Size = '42'; File = '03-tinyasr-yue.png' })) {
        $report.stage = $item.Name
        $picker = Wait-State { $p = Find-Id 'VoiceModelPicker'; if ($null -ne $p -and $p.Current.IsEnabled) { $p } } 'interactive model picker'
        $picker.GetCurrentPattern([Windows.Automation.ExpandCollapsePattern]::Pattern).Expand()
        $option = Wait-State {
            $all = $window.FindAll($TS::Descendants, (New-Object Windows.Automation.PropertyCondition($AE::NameProperty, $item.Name)))
            # WinUI exposes popup items twice through the main-window tree;
            # duplicate references share a UIA RuntimeId, not separate choices.
            $visible = @($all | Where-Object { -not $_.Current.IsOffscreen -and $_.Current.ControlType -eq $CT::ListItem } |
                Group-Object { $_.GetRuntimeId() -join ',' } | ForEach-Object { $_.Group[0] })
            if ($visible.Count -eq 1) { $visible[0] }
        } 'model option'
        $option.GetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern).Select()
        $null = Wait-State { if ((Current-Selection) -eq $item.Name -and (Find-Id 'VoiceStatusText').Current.Name -like ($item.Name + '*已就绪*')) { $true } } 'prepared model status'
        $description = (Find-Id 'VoiceModelDescription').Current.Name
        if ($description -notlike ('*' + $item.Size + ' MB*')) { throw 'Model download size did not change with selection.' }
        Save-NativeUiShot $session $item.File { (Current-Selection) -eq $item.Name } 'selected TinyASR model'
        Invoke-Button (Find-Id 'PrepareVoiceButton')
        $dialogText = Wait-State {
            $texts = @($window.FindAll($TS::Descendants, (New-Object Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $CT::Text))) | ForEach-Object { $_.Current.Name }) -join "`n"
            if ($texts -like '*GPL-3.0-or-later*' -and $texts -like ('*' + $item.Size + ' MB*')) { $texts }
        } 'model-specific download consent'
        $report.checks += [ordered]@{ model = $item.Name; downloadMb = $item.Size; status = (Find-Id 'VoiceStatusText').Current.Name; consentContainsGpl = $true; action = 'cancel-only' }
        Save-NativeUiShot $session ('consent-' + $item.File) { $true } 'model-specific consent dialog'
        $cancel = $window.FindFirst($TS::Descendants, (New-Object Windows.Automation.AndCondition(
            (New-Object Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $CT::Button)),
            (New-Object Windows.Automation.PropertyCondition($AE::NameProperty, '取消')))))
        if ($null -eq $cancel) { throw 'Consent cancel button is unavailable.' }
        Invoke-Button $cancel
        $null = Wait-State { $p = Find-Id 'VoiceModelPicker'; if ($null -ne $p -and $p.Current.IsEnabled) { $true } } 'cancelled dialog removal'
    }
    $report.passed = $true
    $report.ok = $true
    $report.stage = 'completed'
} catch {
    $report.error = $_.Exception.Message
    $report.errorStack = $_.ScriptStackTrace
} finally {
    Complete-NativeUiSession $session $report
    Write-Output ('TinyASR UI passed=' + $report.passed + ' evidence=' + $session.Directory)
}
if (-not $report.ok) { exit 1 }
