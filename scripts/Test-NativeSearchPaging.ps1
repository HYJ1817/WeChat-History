param(
    [string]$Executable,
    [string]$TestDirectory
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/NativeUiTest.Common.ps1"
$root = Split-Path -Parent $PSScriptRoot
if (-not $Executable) { $Executable = Join-Path $root 'src/NativeApp/bin/x64/Debug/net10.0-windows10.0.19041.0/win-x64/WeChat-History.exe' }
$session = New-NativeUiSession $Executable $TestDirectory $root
$TestDirectory = $session.Directory
$outputDirectory = $session.Output

$fixturePath = Join-Path $outputDirectory 'synthetic-offline.json'
$title = 'Synthetic UI Pagination Fixture / ' + (-join ([string[]]@('长标题：仅合成数据 — 键盘与布局验收；') * 10))
$longBody = 'LONG_BODY_BEGIN ' + ((1..36 | ForEach-Object { "长正文行 $_ — synthetic offline text 中文 English 😀，不包含真实聊天或资源路径。" }) -join "`n") + "`nLONG_BODY_END"
$messages = for ($index = 0; $index -lt 1100; $index++) {
    $timestamp = [DateTimeOffset]::new(2026, 11, 20, 8, 0, 0, [TimeSpan]::FromHours(8)).AddMinutes($index)
    $content = 'Synthetic offline page item {0:D3}' -f $index
    if ($index -eq 73) { $content = 'SYNTHETIC_SEARCH_TARGET_073' }
    if ($index -eq 1098) { $content = $longBody }
    $message = [ordered]@{
        id = ('ui-msg-{0:D3}' -f $index)
        sender = if ($index % 2 -eq 0) { 'Synthetic Alice' } else { 'Synthetic Bob' }
        timestamp = $timestamp.ToString('yyyy-MM-ddTHH:mm:sszzz', [Globalization.CultureInfo]::InvariantCulture)
        type = 'text'
        content = $content
        is_outgoing = $false
    }
    if ($index -eq 1099) { $message.reply_to = 'ui-msg-1098' }
    $message
}
$fixture = [ordered]@{
    version = 1
    conversations = @([ordered]@{
        id = 'ui-synthetic-pagination'
        name = $title
        kind = 'group'
        messages = @($messages)
    })
}
$fixture | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $fixturePath -Encoding UTF8

$AE = [System.Windows.Automation.AutomationElement]
$TS = [System.Windows.Automation.TreeScope]
$CT = [System.Windows.Automation.ControlType]
$report = [ordered]@{
    executable = (Resolve-Path -LiteralPath $Executable).Path
    testDirectory = $TestDirectory
    fixturePath = $fixturePath
    fixtureMessageCount = $messages.Count
    utc = [DateTime]::UtcNow.ToString('o')
    stage = 'init'
    scope = 'automated-demo-offline-ui-only'
    releaseAcceptanceComplete = $false
    command = [ordered]@{ script = $PSCommandPath; executable = $session.SourceExecutable; testDirectory = $TestDirectory }
    checks = (New-Object System.Collections.ArrayList)
    unverified = @(
        [ordered]@{ id = 'real-chinese-ime-enter'; status = 'unverified'; reason = 'UIA ValuePattern/paste and ordinary Enter do not exercise an actual Chinese IME composition/candidate commit. No IME or system setting was changed; unit tests are not substituted.' },
        [ordered]@{ id = 'quote-forward-expand-collapse'; status = 'unverified'; reason = 'Demo/offline input is a message model, not live appmsg XML. Its importer does not restore quoteSummary/forwardItems/displayKind. Existing reply_to relation can be exercised, but neither expander interaction nor live cards can be proved through this fixture. No production debug injection was added.' },
        [ordered]@{ id = 'narrator'; status = 'unverified'; reason = 'Narrator speech, announcement ordering and human assistive-technology usability were not tested. Exposed UIA controls are not equivalent; no Narrator setting was changed.' },
        [ordered]@{ id = 'manual-visual-accessibility-matrix'; status = 'unverified'; reason = 'Automated bounds, keyboard events and screenshots cover only the observed desktop configuration, not human focus visibility, contrast ratios or all display sizes/themes.' }
    )
}
$app = $null
$window = $null

function Get-ById([System.Windows.Automation.AutomationElement]$parent, [string]$id) {
    if ($null -eq $parent) { return $null }
    $condition = New-Object System.Windows.Automation.PropertyCondition($AE::AutomationIdProperty, $id)
    return $parent.FindFirst($TS::Descendants, $condition)
}
function Find-All([System.Windows.Automation.AutomationElement]$parent, $controlType) {
    if ($null -eq $parent) { return @() }
    $condition = New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $controlType)
    return $parent.FindAll($TS::Descendants, $condition)
}
function Get-Name([System.Windows.Automation.AutomationElement]$element) {
    if ($null -eq $element) { return '' }
    return $element.Current.Name
}
function Wait-Until {
    param([scriptblock]$Condition, [int]$TimeoutSeconds = 30, [string]$Description = 'condition')
    $deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
    while ([DateTime]::UtcNow -lt $deadline) {
        $value = & $Condition
        if ($value) { return $value }
        Start-Sleep -Milliseconds 250
    }
    throw "Timed out waiting for $Description"
}
function Invoke-Element([System.Windows.Automation.AutomationElement]$element) {
    if ($null -eq $element) { throw 'Cannot invoke a missing UI element.' }
    $pattern = $element.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
    $pattern.Invoke()
}
function Set-ElementText([System.Windows.Automation.AutomationElement]$element, [string]$text) {
    try {
        $pattern = $element.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
        $pattern.SetValue($text)
    } catch {
        $element.SetFocus()
        [System.Windows.Forms.SendKeys]::SendWait('^a')
        [System.Windows.Forms.Clipboard]::SetText($text)
        [System.Windows.Forms.SendKeys]::SendWait('^v')
    }
}
function Save-Shot([string]$name, [scriptblock]$ready, [string]$description = 'current interactive state') {
    if ($null -ne $window) { Save-NativeUiShot $session $name $ready $description }
}
function Add-Check([string]$id, [string]$status, $evidence) {
    [void]$report.checks.Add([ordered]@{ id = $id; status = $status; evidence = $evidence })
}
function Get-VisibleText([string]$listId) {
    $list = Get-ById $window $listId
    if ($null -eq $list) { return @() }
    return @(Find-All $list $CT::Text | Where-Object { -not $_.Current.IsOffscreen -and $_.Current.BoundingRectangle.Height -gt 0 } | ForEach-Object { Get-Name $_ })
}
function Assert-Foreground {
    if ([NativeUiEvidence]::GetForegroundWindow() -ne $app.MainWindowHandle) { throw 'Refusing to send keys: this run no longer owns the foreground window.' }
}
function Get-GlobalSnapshot {
    $list = Get-ById $window 'GlobalSearchResults'
    $value = (Get-ById $window 'GlobalMessageSearch').GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value
    $scroll = $null
    try {
        $pattern = $list.GetCurrentPattern([System.Windows.Automation.ScrollPattern]::Pattern)
        $scroll = $pattern.Current.VerticalScrollPercent
    } catch { }
    $orderBox = @(Find-All $window $CT::ComboBox | Where-Object { $_.Current.Name -match '顺序' })
    if ($orderBox.Count -ne 1) { throw 'Global search order selector was not uniquely exposed.' }
    $orderSelection = @($orderBox[0].GetCurrentPattern([System.Windows.Automation.SelectionPattern]::Pattern).Current.GetSelection() | ForEach-Object { Get-Name $_ })
    if ($orderSelection.Count -ne 1) { throw 'Global search selected sort order was not exposed.' }
    return [ordered]@{
        query = $value
        resultNames = @(Find-All $list $CT::Text | ForEach-Object { Get-Name $_ })
        hitButtons = @(Find-All $list $CT::Button | ForEach-Object { Get-Name $_ })
        verticalScrollPercent = $scroll
        startDate = Get-Name (Get-ById (Get-ById $window 'GlobalStartDate') 'DateText')
        endDate = Get-Name (Get-ById (Get-ById $window 'GlobalEndDate') 'DateText')
        order = $orderSelection[0]
    }
}

try {
    $report.stage = 'launch-demo-worker'
    $demoPath = Join-Path $root 'demo/conversations.json'
    $app = Start-NativeUiApp $session $demoPath
    $report.appProcessId = $app.Id
    $report.appArguments = @('--demo', $demoPath)
    $handle = Wait-Until { $app.Refresh(); if ($app.HasExited) { throw "App exited early: $($app.ExitCode)" }; if ($app.MainWindowHandle -ne [IntPtr]::Zero) { $app.MainWindowHandle } } 30 'native window'
    [NativeUiEvidence]::SetForegroundWindow($handle) | Out-Null
    Register-NativeUiChildren $session
    $report.observedDpi = [NativeUiEvidence]::GetDpiForWindow($handle)
    $report.highContrastActive = [System.Windows.Forms.SystemInformation]::HighContrast
    $report.unverified += [ordered]@{ id = 'high-dpi-matrix'; status = 'unverified'; reason = "Only current window DPI $($report.observedDpi) was exercised. No monitor/DPI system setting was changed; additional DPI/scaling configurations were not tested." }
    if (-not $report.highContrastActive) { $report.unverified += [ordered]@{ id = 'high-contrast'; status = 'unverified'; reason = 'The current desktop is not in High Contrast. No persistent or session-wide accessibility setting was changed.' } }
    Start-Sleep -Seconds 2
    $window = $AE::FromHandle($app.MainWindowHandle)
    Wait-Until { $list = Get-ById $window 'ConversationList'; if ($null -ne $list -and (Find-All $list $CT::ListItem).Count -ge 3) { $list } } 35 'demo conversations'

    $report.stage = 'create-offline-fixture'
    if (-not (Test-Path -LiteralPath $fixturePath)) { throw 'Synthetic offline JSON fixture was not created.' }
    $importButton = Get-ById $window 'ImportJsonButton'
    Invoke-Element $importButton

    $report.stage = 'select-offline-fixture'
    $picker = Wait-Until {
        $condition = New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $CT::Window)
        $candidates = @($window.FindAll($TS::Descendants, $condition)) + @($AE::RootElement.FindAll($TS::Children, $condition))
        $openDialogName = -join [char[]](0x6253, 0x5F00)
        $dialogCandidates = @($candidates | Where-Object { ($_.Current.Name.Contains($openDialogName) -or $_.Current.Name -match 'Open') -and $_.Current.NativeWindowHandle -ne 0 })
        $report.pickerCandidates = @($dialogCandidates | ForEach-Object { [ordered]@{ name = $_.Current.Name; pid = $_.Current.ProcessId; handle = $_.Current.NativeWindowHandle; owner = [NativeUiEvidence]::GetWindow([IntPtr]$_.Current.NativeWindowHandle, 4).ToInt64() } })
        $found = @($dialogCandidates | Where-Object { $_.Current.ProcessId -eq $app.Id -or [NativeUiEvidence]::GetWindow([IntPtr]$_.Current.NativeWindowHandle, 4) -eq $app.MainWindowHandle })
        if ($found.Count -gt 0) { $found[0] }
    } 20 'offline JSON open dialog'
    [NativeUiEvidence]::SetForegroundWindow([IntPtr]$picker.Current.NativeWindowHandle) | Out-Null
    Start-Sleep -Milliseconds 500
    [System.Windows.Forms.SendKeys]::SendWait('%n')
    Start-Sleep -Milliseconds 250
    [System.Windows.Forms.SendKeys]::SendWait('^a')
    [System.Windows.Forms.Clipboard]::SetText($fixturePath)
    [System.Windows.Forms.SendKeys]::SendWait('^v')
    Start-Sleep -Milliseconds 300
    [System.Windows.Forms.SendKeys]::SendWait('{ENTER}')
    $status = Wait-Until { $name = Get-Name (Get-ById $window 'TaskStatus'); if ($name -match '1100') { $name } } 45 'synthetic JSON import status'
    $report.importStatus = $status
    Add-Check 'offline-picker-import' 'passed' $status
    $conversationList = Get-ById $window 'ConversationList'
    $conversationItem = Wait-Until {
        $list = Get-ById $window 'ConversationList'
        $rows = @(Find-All $list $CT::ListItem)
        if ($rows.Count -eq 1) { $rows[0] }
    } 15 'synthetic conversation row'
    Wait-Until { (Get-Name (Get-ById $window 'SelectedTitle')) -eq $title } 15 'synthetic conversation selected'

    $report.stage = 'cursor-next-previous'
    $conversationItem.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
    $summary = Get-ById $window 'MessageSummary'
    $firstBatch = Wait-Until { $name = Get-Name $summary; if ($name -match '50\s*/\s*1,?100') { $name } } 30 'first cursor page'
    $report.firstBatch = $firstBatch
    Save-Shot '01-first-batch.png' { (Get-VisibleText 'MessageList') -contains 'Synthetic offline page item 1099' } 'First B2 batch footer + visible index 1099'
    $replyText = '引用消息 ID：ui-msg-1098（仅显示关系，不跳转）'
    if (-not ((Get-VisibleText 'MessageList') -contains $replyText)) { throw 'Offline reply_to relationship was not displayed.' }
    Add-Check 'offline-reply-relation' 'passed' $replyText
    $report.fixtureBoundaries = [ordered]@{ structuredQuoteRestored = $false; structuredForwardRestored = $false; replyToRestored = $true; explanation = 'Only the existing offline v1 model was imported. reply_to is not quote-summary/forward expansion.' }

    $lastBatch = $firstBatch
    for ($step = 1; $step -le 20; $step++) {
        $nextButton = Get-ById $window 'NextMessageBatchButton'
        if ($null -eq $nextButton -or -not $nextButton.Current.IsEnabled) {
            throw "Next cursor batch was not enabled at navigation step $step."
        }
        Invoke-Element $nextButton
        $lastBatch = Wait-Until { $name = Get-Name (Get-ById $window 'MessageSummary'); if ($name -and $name -ne $lastBatch) { $name } } 30 "next cursor batch $step"
    }
    $report.nextBatch = $lastBatch
    $report.nextBatchSteps = 20
    $previousButton = Wait-Until {
        $button = Get-ById $window 'PreviousMessageBatchButton'
        if ($null -ne $button -and $button.Current.IsEnabled) { $button }
    } 15 'previous cursor batch enabled after window eviction'
    Invoke-Element $previousButton
    $returnedBatch = Wait-Until { $name = Get-Name (Get-ById $window 'MessageSummary'); if ($name -and $name -ne $lastBatch) { $name } } 30 'previous cursor batch'
    $report.previousBatch = $returnedBatch
    # In this descending fixture, 20 next requests evict the first page. Previous
    # must prepend that exact page and scroll to index 1099, not merely update a footer.
    Save-Shot '02-after-previous-batch.png' {
        (Get-Name (Get-ById $window 'MessageSummary')) -eq $returnedBatch -and
        (Get-VisibleText 'MessageList') -contains 'Synthetic offline page item 1099'
    } 'B2 previous completed: expected footer, visible prepended row 1099, stable compositor frames'
    Add-Check 'b2-eviction-previous-rendered' 'passed' ([ordered]@{ nextRequests = 20; nextFooter = $lastBatch; previousFooter = $returnedBatch; expectedVisibleRow = 'Synthetic offline page item 1099'; capture = '02-after-previous-batch.png' })

    $report.stage = 'global-search-context-return'
    $globalSearchLabel = -join [char[]](0x5168, 0x5C40, 0x641C, 0x7D22)
    $globalModeButton = Wait-Until {
        $matches = @(Find-All $window $CT::Button | Where-Object { $_.Current.Name -eq $globalSearchLabel -and $_.Current.IsEnabled })
        if ($matches.Count -gt 0) { $matches[0] }
    } 15 'switch to global search button'
    Invoke-Element $globalModeButton
    $globalQuery = Wait-Until { $q = Get-ById $window 'GlobalMessageSearch'; if ($q -and -not $q.Current.IsOffscreen) { $q } } 10 'global search field'
    Set-ElementText $globalQuery 'SYNTHETIC_SEARCH_TARGET_073'
    $searchButton = Get-ById $window 'GlobalSearchButton'
    Wait-Until { $searchButton.Current.IsEnabled } 10 'global search enabled'
    # Send actual keyboard events with focus/foreground guards. This is ordinary
    # Enter, not a simulated Chinese composition and not a duplicate-request proof.
    $globalQuery.SetFocus()
    Assert-Foreground
    [System.Windows.Forms.SendKeys]::SendWait('{TAB}')
    $tabFocus = $AE::FocusedElement
    $report.keyboardTabFocus = [ordered]@{ name = $tabFocus.Current.Name; automationId = $tabFocus.Current.AutomationId; processId = $tabFocus.Current.ProcessId }
    if ($tabFocus.Current.ProcessId -ne $app.Id -or $tabFocus.Current.ControlType -ne $CT::Button) { throw 'Tab from global query did not focus an app button.' }
    [System.Windows.Forms.SendKeys]::SendWait('+{TAB}')
    Wait-Until { $AE::FocusedElement.Current.AutomationId -eq 'GlobalMessageSearch' } 5 'Shift+Tab back to global query'
    Add-Check 'keyboard-tab-shift-tab-focus' 'passed' $report.keyboardTabFocus
    Assert-Foreground
    [System.Windows.Forms.SendKeys]::SendWait('{ENTER}')

    $results = Get-ById $window 'GlobalSearchResults'
    $results = Wait-Until { $list = Get-ById $window 'GlobalSearchResults'; if ($null -ne $list -and (Find-All $list $CT::ListItem).Count -eq 1) { $list } } 35 'unique global search hit'
    $openHit = Wait-Until {
        $hitText = @(Find-All $results $CT::Text | Where-Object { $_.Current.Name -eq 'SYNTHETIC_SEARCH_TARGET_073' })
        $button = Get-ById $results 'OpenGlobalHitButton'
        if ($null -eq $button) {
            $buttons = @(Find-All $results $CT::Button)
            if ($buttons.Count -eq 1) { $button = $buttons[0] }
        }
        if ($hitText.Count -eq 1 -and $null -ne $button) { $button }
    } 15 'exact global search hit'
    $report.globalHitName = Get-Name $openHit
    if ([string]::IsNullOrWhiteSpace($report.globalHitName)) { throw 'Global hit locator button has no accessible name.' }
    Add-Check 'global-hit-uia-accessible-name' 'passed' $report.globalHitName
    Add-Check 'ordinary-enter-global-query' 'passed' 'Actual Enter in focused global TextBox returned exactly the requested unique fixture hit; request count/IME composition not measured.'
    $report.searchBeforeContext = Get-GlobalSnapshot
    Save-Shot '03-global-results-before-context.png' { (Get-VisibleText 'GlobalSearchResults') -contains 'SYNTHETIC_SEARCH_TARGET_073' } 'Original global query and exact hit before context navigation'
    $openHit.SetFocus(); Assert-Foreground
    [System.Windows.Forms.SendKeys]::SendWait('{ENTER}')

    $context = Get-ById $window 'MessageContext'
    $context = Wait-Until { $list = Get-ById $window 'MessageContext'; if ($null -ne $list -and -not $list.Current.IsOffscreen) { $list } } 25 'exact message context view'
    $contextNames = @((Find-All $context $CT::Text | ForEach-Object { Get-Name $_ }))
    $focusLabel = -join [char[]](0x641C, 0x7D22, 0x547D, 0x4E2D)
    if (-not ($contextNames -contains 'SYNTHETIC_SEARCH_TARGET_073') -or -not ($contextNames -contains $focusLabel)) {
        throw "Context did not expose the exact focused result; text nodes were: $($contextNames -join ' | ')"
    }
    $report.contextIncludesExactHit = $true
    $report.contextFocusLabel = $focusLabel
    Save-Shot '04-exact-hit-context.png' { (Get-VisibleText 'MessageContext') -contains 'SYNTHETIC_SEARCH_TARGET_073' } 'Visible exact hit in its message context'

    $returnButton = Get-ById $window 'ReturnToGlobalSearch'
    $returnButton.SetFocus(); Assert-Foreground
    [System.Windows.Forms.SendKeys]::SendWait(' ')
    Wait-Until {
        $list = Get-ById $window 'GlobalSearchResults'
        $button = $null
        if ($null -ne $list) {
            $texts = @(Find-All $list $CT::Text | Where-Object { $_.Current.Name -eq 'SYNTHETIC_SEARCH_TARGET_073' })
            $button = Get-ById $list 'OpenGlobalHitButton'
            if ($null -eq $button) {
                $buttons = @(Find-All $list $CT::Button)
                if ($buttons.Count -eq 1) { $button = $buttons[0] }
            }
        }
        if ($null -ne $list -and -not $list.Current.IsOffscreen -and $texts.Count -eq 1 -and $null -ne $button) { $button }
    } 25 'return to original global search result'
    $report.returnedToExactGlobalHit = $true
    Save-Shot '05-global-results-returned.png' { (Get-VisibleText 'GlobalSearchResults') -contains 'SYNTHETIC_SEARCH_TARGET_073' } 'Original global result restored after context'
    $report.searchAfterContext = Get-GlobalSnapshot
    if (($report.searchBeforeContext | ConvertTo-Json -Compress -Depth 5) -ne ($report.searchAfterContext | ConvertTo-Json -Compress -Depth 5)) { throw 'Global query/result/filter/scroll snapshot changed after returning from context.' }
    Add-Check 'global-hit-context-return-consistency' 'passed' $report.searchAfterContext
    Add-Check 'keyboard-hit-enter-return-space' 'passed' 'Enter on the focused locator opened context; Space on its focused return button restored the original results.'

    $report.stage = 'ordinary-enter-release'
    # A second, different Enter search demonstrates release of the actual routed
    # key latch; it still does not exercise an IME candidate commit.
    $globalQuery = Get-ById $window 'GlobalMessageSearch'
    Set-ElementText $globalQuery 'Synthetic offline page item 1000'
    $globalQuery.SetFocus(); Assert-Foreground
    [System.Windows.Forms.SendKeys]::SendWait('{ENTER}')
    Wait-Until { (Get-VisibleText 'GlobalSearchResults') -contains 'Synthetic offline page item 1000' } 25 'second ordinary Enter with a changed query'
    Add-Check 'ordinary-enter-keyup-release' 'passed' 'A subsequent Enter with a different query returned its new exact hit.'

    $report.stage = 'minimum-window-long-title-body'
    $conversationMode = @(Find-All $window $CT::Button | Where-Object { $_.Current.Name -eq '当前会话' -and $_.Current.IsEnabled })[0]
    Invoke-Element $conversationMode
    $query = Wait-Until { $q = Get-ById $window 'MessageSearch'; if ($q -and -not $q.Current.IsOffscreen) { $q } } 10 'conversation query field'
    Set-ElementText $query 'LONG_BODY_BEGIN'
    $query.SetFocus(); Assert-Foreground
    [System.Windows.Forms.SendKeys]::SendWait('{ENTER}')
    Wait-Until { (Get-Name (Get-ById $window 'MessageSummary')) -match '1\s*/\s*1' } 25 'long body single-conversation Enter search'
    $scale = $report.observedDpi / 96.0
    if (-not [NativeUiEvidence]::SetWindowPos($app.MainWindowHandle, [IntPtr]::Zero, 0, 0, [int](940*$scale), [int](640*$scale), 0x14)) { throw 'Minimum window resize failed.' }
    Save-Shot '06-minimum-long-title-body.png' { (Get-VisibleText 'MessageList') -contains $longBody } 'Minimum 940x640 logical window with long title and wrapped long body'
    $listBounds = (Get-ById $window 'MessageList').Current.BoundingRectangle
    $report.minimumLayout = [ordered]@{ dpi = $report.observedDpi; messageListHeight = $listBounds.Height; messageListWidth = $listBounds.Width; titleLength = $title.Length; bodyLength = $longBody.Length; controls = @() }
    $windowBounds = $window.Current.BoundingRectangle
    foreach ($id in @('SelectedTitle','MessageSearch','SearchMessagesButton','StartDate','EndDate','ApplyFilterButton','ClearFilterButton','MessageSummary','RefreshMessagesButton','PreviousMessageBatchButton','NextMessageBatchButton','ConversationList','ImportJsonButton','DetailTabs')) {
        $element = Get-ById $window $id
        $bounds = $element.Current.BoundingRectangle
        $report.minimumLayout.controls += [ordered]@{ id = $id; offscreen = $element.Current.IsOffscreen; x = $bounds.X; y = $bounds.Y; width = $bounds.Width; height = $bounds.Height }
        if ($element.Current.IsOffscreen -or $bounds.Width -le 0 -or $bounds.Height -le 0 -or
            $bounds.Left -lt $windowBounds.Left-1 -or $bounds.Right -gt $windowBounds.Right+1 -or
            $bounds.Top -lt $windowBounds.Top-1 -or $bounds.Bottom -gt $windowBounds.Bottom+1) { throw "Minimum layout control is clipped/hidden: $id" }
        if ($id -eq 'SelectedTitle' -and $bounds.Height -gt 32*$scale) { throw 'Long title wrapped and consumed additional layout rows.' }
    }
    if ($listBounds.Height -lt 70*$scale) { throw "Minimum window leaves insufficient visible message viewport: $($listBounds.Height) pixels." }
    $messageList = Get-ById $window 'MessageList'
    $scrollPattern = $messageList.GetCurrentPattern([System.Windows.Automation.ScrollPattern]::Pattern)
    if (-not $scrollPattern.Current.VerticallyScrollable) { throw 'Long message did not expose an interactive vertical scroll viewport.' }
    $scrollPattern.SetScrollPercent([System.Windows.Automation.ScrollPattern]::NoScroll, 100)
    Save-Shot '07-minimum-long-body-scrolled.png' { $scrollPattern.Current.VerticalScrollPercent -ge 99 } 'Long body viewport scrolled to bottom through UIA ScrollPattern'
    $report.minimumLayout.scrolledToBottom = $scrollPattern.Current.VerticalScrollPercent
    Add-Check 'minimum-window-long-title-body' 'passed' $report.minimumLayout
    Add-Check 'ordinary-enter-conversation-query' 'passed' 'Enter applied the LONG_BODY_BEGIN filter and showed its one matching body.'

    $report.stage = 'close'
    $report.ok = $true
} catch {
    $report.ok = $false
    $report.error = $_.Exception.Message
    $report.errorLocation = $_.InvocationInfo.PositionMessage
    $report.errorStack = $_.ScriptStackTrace
    try { Save-Shot '99-failure.png' } catch { }
    Add-Check $report.stage 'failed' $report.error
    throw
} finally {
    Complete-NativeUiSession $session $report
    $report | ConvertTo-Json -Depth 12
}
if (-not $report.ok) { throw "Native UI acceptance failed; see $(Join-Path $outputDirectory 'report.json')" }
