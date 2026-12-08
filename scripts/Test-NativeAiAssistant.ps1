param(
    [string]$Executable,
    [string]$TestDirectory,
    [ValidateSet('Core','Edges','Selection','Guards','Settings','SettingsRestart')][string]$Suite = 'Core',
    [switch]$PackagedWorker
)
# Real WinUI + real SDKs + production worker. Synthetic-only, no hidden app seam.
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/NativeUiTest.Common.ps1"
$root = Split-Path -Parent $PSScriptRoot
if($Suite -eq 'SettingsRestart' -and -not $PackagedWorker){throw 'SettingsRestart requires the packaged worker acceptance path'}
if (-not $Executable) { $Executable = Join-Path $root 'src/NativeApp/bin/x64/Debug/net10.0-windows10.0.19041.0/win-x64/WeChat-History.exe' }
$session = New-NativeUiSession $Executable $TestDirectory $root -PackagedWorker:$PackagedWorker -ExcludeSettings
$AE = [System.Windows.Automation.AutomationElement]; $TS = [System.Windows.Automation.TreeScope]; $CT = [System.Windows.Automation.ControlType]
$window = $null; $server = $null; $serverOut = $null; $serverErr = $null; $ready = $null
$serverActual = $null; $serverOwned = $false
$serverReport = Join-Path $session.Output 'server-report.json'
$readyFile = Join-Path $session.Output 'server-ready.json'
# Only picker-owned synthetic files live here, outside the repository and apart
# from logs/settings/server evidence. Each session directory is created once.
$pickerRoot = Join-Path $session.Directory 'picker-root'
$fixturePath = Join-Path $pickerRoot 'ai-ui.synthetic.json'
# These are the synthetic fixture's date contract: the generated messages start
# on 2026-11-20 and the inclusive boundary is 2026-11-21. Keep the harness
# inputs tied to that contract instead of deriving them from the host calendar.
$script:FixtureContractStartDate = [DateTime]::new(2026,11,20)
$script:FixtureContractEndDate = [DateTime]::new(2026,11,21)
$environmentSecrets = @{}
$report = [ordered]@{
    schemaVersion=1; syntheticOnly=$true; utc=[DateTime]::UtcNow.ToString('o'); stage='init'; ok=$false
    suite=$Suite; workerMode=$(if($PackagedWorker){'packaged-worker-no-source-fallback'}else{'debug-source-worker'})
    command=[ordered]@{script=$PSCommandPath; executable=$session.SourceExecutable; testDirectory=$session.Directory; suite=$Suite; packagedWorker=[bool]$PackagedWorker}
    checks=(New-Object System.Collections.ArrayList); cells=(New-Object System.Collections.ArrayList)
    dialogButtonEvidence=(New-Object System.Collections.ArrayList)
    clickActionEvidence=(New-Object System.Collections.ArrayList)
    preparationEvidence=(New-Object System.Collections.ArrayList)
    dateSelectionEvidence=(New-Object System.Collections.ArrayList)
    pickerEvidence=(New-Object System.Collections.ArrayList); saveResultEvidence=(New-Object System.Collections.ArrayList)
    appProcesses=(New-Object System.Collections.ArrayList); restartEvidence=(New-Object System.Collections.ArrayList)
    restartPersistence='unverified'
    unverified=@(
        'Real Chinese IME candidate composition/commit and Narrator speech were not exercised.',
        'Human accessibility, other DPI/themes and real provider/WeChat compatibility are not claimed.',
        'Duplicate public IDs are rejected by offline import; no production bypass was added. UI duplicate-ID case unverified.',
        'Scope hash is not exposed by UIA; fixture/content hashes and UI count/bytes plus server safe body hashes are recorded, not an invented UI hash.'
    )
}
$script:settingsRestartAppOwners=New-Object System.Collections.ArrayList
$script:observationAbsorbedFaults=0
$script:observationFaultLog=New-Object System.Collections.ArrayList
function Wait-Until([scriptblock]$Condition,[int]$TimeoutSeconds=30,[string]$Description='condition') {
    $deadline=[DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
    while([DateTime]::UtcNow -lt $deadline) { $value=& $Condition; if($value){return $value}; Start-Sleep -Milliseconds 150 }
    throw "Timed out waiting for $Description"
}
function Wait-Observation([scriptblock]$Condition,[int]$TimeoutSeconds=30,[string]$Description='observation') {
    # Poll a pure observation predicate. A transient UIA element-availability
    # fault inside one frame is a non-observation within the same shared budget,
    # never affirmative evidence and never a default state: only an affirmative
    # read can satisfy the condition. Every absorbed frame is counted and logged.
    # Any other exception (asserts, throws, server/file/control errors) propagates.
    $deadline=[DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
    while([DateTime]::UtcNow -lt $deadline) {
        try { $value=& $Condition; if($value){return $value} }
        catch [System.Windows.Automation.ElementNotAvailableException] {
            $script:observationAbsorbedFaults++
            if($script:observationFaultLog.Count -lt 40){[void]$script:observationFaultLog.Add([ordered]@{utc=[DateTime]::UtcNow.ToString('o');description=$Description;type=$_.Exception.GetType().FullName})}
        }
        Start-Sleep -Milliseconds 150
    }
    throw "Timed out waiting for $Description"
}
function ById($parent,[string]$id) {
    if($null -eq $parent){return $null}
    return $parent.FindFirst($TS::Descendants,(New-Object System.Windows.Automation.PropertyCondition($AE::AutomationIdProperty,$id)))
}
function All($parent,$kind) {
    if($null -eq $parent){return @()}
    return $parent.FindAll($TS::Descendants,(New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty,$kind)))
}
function Name($element) { if($null -eq $element){return ''}; return $element.Current.Name }
function Text([string]$id) { return (Name (ById $window $id)) }
function Assert([bool]$condition,[string]$message) { if(-not $condition){throw $message} }
function Check([string]$id,[string]$status,$evidence) { [void]$report.checks.Add([ordered]@{id=$id;status=$status;evidence=$evidence}) }
function Invoke-Element($element) {
    if($null -eq $element){throw 'Missing actionable UI element'}
    Assert $element.Current.IsEnabled ('Disabled control: '+$element.Current.AutomationId)
    $element.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
}
function Show-Element($element) {
    if($null -eq $element){throw 'Missing element to reveal'}
    if(-not $element.Current.IsOffscreen){return}
    try {$element.GetCurrentPattern([System.Windows.Automation.ScrollItemPattern]::Pattern).ScrollIntoView(); Start-Sleep -Milliseconds 100}catch{}
    if(-not $element.Current.IsOffscreen){return}
    try {$element.SetFocus(); Start-Sleep -Milliseconds 100}catch{}
    if(-not $element.Current.IsOffscreen){return}
    $walker=[System.Windows.Automation.TreeWalker]::ControlViewWalker; $ancestor=$walker.GetParent($element); $scroll=$null
    while($ancestor) {
        $candidate=$null
        if($ancestor.TryGetCurrentPattern([System.Windows.Automation.ScrollPattern]::Pattern,[ref]$candidate) -and $candidate.Current.VerticallyScrollable){$scroll=$candidate;break}
        $ancestor=$walker.GetParent($ancestor)
    }
    if($null -eq $scroll){throw ('No scroll ancestor for '+$element.Current.AutomationId)}
    $scroll.SetScrollPercent(-1,0)
    for($i=0;$i -lt 40 -and $element.Current.IsOffscreen;$i++) {
        $scroll.Scroll([System.Windows.Automation.ScrollAmount]::NoAmount,[System.Windows.Automation.ScrollAmount]::LargeIncrement)
        Start-Sleep -Milliseconds 80
    }
    Assert (-not $element.Current.IsOffscreen) ('Could not reveal '+$element.Current.AutomationId)
}
function Test-ClickStaleException($exception) {
    while($null -ne $exception) {
        if($exception -is [System.Windows.Automation.ElementNotAvailableException]){return $true}
        $exception=$exception.InnerException
    }
    return $false
}
function Set-UiIdentityFailure($state,[string]$stage,[int]$depth,[string]$field,[string]$category) {
    if($null -ne $state){$state.failure=[pscustomobject]@{stage=$stage;candidateIndex=$state.readCandidateIndex;parentDepth=$depth;field=$field;category=$category}}
}
function Get-UiTypedProperty($element,$property,[type]$ExpectedType,$state,[string]$stage,[int]$depth,[string]$field,[switch]$Metadata) {
    # Two-argument API, never Current.* or UIA defaults. Only the explicit UIA
    # sentinel is permitted for ancestor metadata; null/type/error is unknown.
    try {$value=$element.GetCurrentPropertyValue($property,$true)}
    catch {
        $category=if(Test-ClickStaleException $_.Exception){'stale'}else{'throw'}
        Set-UiIdentityFailure $state $stage $depth $field $category;throw
    }
    if([object]::ReferenceEquals($value,$AE::NotSupported)) {
        if($Metadata){return [pscustomobject]@{supported=$false;status='not-supported';value=$null}}
        Set-UiIdentityFailure $state $stage $depth $field 'not-supported';throw 'Required UIA field unavailable'
    }
    if($null -eq $value -or -not $ExpectedType.IsInstanceOfType($value)) {
        $category=if($null -eq $value){'null'}else{'wrong-type'}
        Set-UiIdentityFailure $state $stage $depth $field $category;throw 'Typed UIA field unavailable'
    }
    return [pscustomobject]@{supported=$true;status='supported';value=$value}
}
function Get-UiCurrentProperty($element,$property,[type]$ExpectedType) {
    return (Get-UiTypedProperty $element $property $ExpectedType $null 'required' 0 'property').value
}
function New-UiButtonObservation([string]$id) {
    return [pscustomobject]@{
        identityModel='rooted-controlview-v2';automationId=$id;expectedProcessId=[int]$session.App.Id;scope='main-window descendants'
        attempts=0;candidateCount=0;rawCandidateCount=0;identityClassCount=$null;exists=$false;propertiesRead=$false;identityValid=$false
        distinctRuntimeIdCount=0;distinctRuntimeIds=@();distinctRuntimeIdsComplete=$false;identityEquivalent=$null
        identityEquivalenceOutcome='not-evaluated';staleReads=0;candidate=$null;candidateIdentities=@();rootProof=$null
        readCandidateIndex=-1;failure=$null;outcome='querying'
    }
}
function Get-UiButtonObservation([string]$id,$state) {
    # One pure observation shared by actions and consent guards. No candidate is
    # removed, retried, or selected until the entire bounded class is proven.
    $state.candidateCount=0;$state.rawCandidateCount=0;$state.identityClassCount=$null;$state.exists=$false
    $state.propertiesRead=$false;$state.identityValid=$false;$state.candidate=$null;$state.candidateIdentities=@()
    $state.distinctRuntimeIdCount=0;$state.distinctRuntimeIds=@();$state.distinctRuntimeIdsComplete=$false
    $state.identityEquivalent=$null;$state.identityEquivalenceOutcome='not-evaluated';$state.rootProof=$null
    $state.readCandidateIndex=-1;$state.failure=$null;$state.outcome='querying'
    try {
        $found=$window.FindAll($TS::Descendants,(New-Object System.Windows.Automation.PropertyCondition($AE::AutomationIdProperty,$id)))
        $elements=@(if($null -ne $found){$found})
        $state.candidateCount=$elements.Count;$state.rawCandidateCount=$elements.Count;$state.exists=($elements.Count -gt 0)
        if($elements.Count -eq 0){$state.identityClassCount=0;$state.outcome='missing';return $null}
        if($elements.Count -gt 16){$state.identityEquivalent=$false;$state.identityEquivalenceOutcome='candidate-limit';$state.outcome='duplicate-rejected';return $null}
        $rootIdentity=Get-UiRequiredIdentity $window $state 'root-required' 0
        $state.rootProof=[pscustomobject]@{source='current-main-window';walker='ControlViewWalker';required=$rootIdentity}
        if($rootIdentity.controlType -cne 'ControlType.Window') {
            Set-UiIdentityFailure $state 'root-required' 0 'ControlType' 'root-type-mismatch';throw 'Main window identity rejected'
        }
        $identities=New-Object System.Collections.ArrayList
        for($index=0;$index -lt $elements.Count;$index++) {
            $state.readCandidateIndex=$index
            $identity=Get-UiElementIdentity $elements[$index] $rootIdentity $state
            [void]$identities.Add($identity)
        }
        $state.propertiesRead=$true
        $runtimeKeys=@{};$classes=New-Object System.Collections.ArrayList;$mismatch=$null
        foreach($identity in $identities) {
            $runtimeKeys[($identity.runtimeId -join ',')]=$true
            $equivalent=$false
            foreach($representative in $classes) {
                $comparison=Compare-UiElementIdentity $representative $identity
                if($comparison -ceq 'equivalent'){$equivalent=$true;break}
                if($null -eq $mismatch){$mismatch=$comparison}
            }
            if(-not $equivalent){[void]$classes.Add($identity)}
        }
        $state.distinctRuntimeIds=@($runtimeKeys.Keys|Sort-Object);$state.distinctRuntimeIdCount=$runtimeKeys.Count
        $state.distinctRuntimeIdsComplete=$true;$state.identityClassCount=$classes.Count
        $state.identityEquivalent=($classes.Count -eq 1)
        $state.identityEquivalenceOutcome=if($classes.Count -gt 1){$mismatch}elseif($identities.Count -gt 1){'equivalent'}else{'single'}
        if($classes.Count -ne 1){$state.outcome='duplicate-rejected';return $null}
        foreach($identity in $identities) {
            if($identity.automationId -cne $id -or $identity.controlType -cne 'ControlType.Button' -or $identity.processId -ne $state.expectedProcessId) {
                $state.identityEquivalent=$false;$state.identityEquivalenceOutcome='target-property-mismatch';$state.outcome='identity-mismatch';return $null
            }
        }
        $identity=$identities[0]
        $state.candidate=[pscustomobject]@{automationIdMatches=$true;controlType=$identity.controlType;processId=$identity.processId;
            runtimeId=@($identity.runtimeId);isEnabled=$identity.isEnabled;isOffscreen=$identity.isOffscreen;
            parentChainDepth=@($identity.parentChain).Count;parentChainComplete=$identity.parentChainComplete;rootReached=$identity.rootReached}
        $state.identityValid=$true;$state.outcome='resolved'
        # The handle represents a fully proven class, not the semantics of its
        # enumeration position. Every candidate has passed the same root proof.
        return [pscustomobject]@{Element=$elements[0];RuntimeId=@($identity.runtimeId);Identity=$identity;Evidence=$state}
    } catch {
        $stale=(Test-ClickStaleException $_.Exception)
        if($stale){$state.staleReads++}
        if($null -eq $state.failure){Set-UiIdentityFailure $state 'query-required' 0 'FindAll' $(if($stale){'stale'}else{'throw'})}
        $state.identityEquivalent=$false;$state.identityEquivalenceOutcome=if($stale){'stale'}else{'read-error'}
        $state.outcome=if($stale -and $state.rawCandidateCount -eq 1){'stale'}elseif($stale -and $state.rawCandidateCount -gt 1){'duplicate-stale'}else{'identity-read-error'}
        return $null
    }
}
function Get-UiButtonState([string]$id) {
    $state=New-UiButtonObservation $id;$state.attempts=1
    $null=Get-UiButtonObservation $id $state
    return $state
}
function Test-UiButtonState($state,[bool]$ExpectedEnabled) {
    return ($null -ne $state -and $state.rawCandidateCount -ge 1 -and $state.identityClassCount -eq 1 -and $state.exists -and
        $state.propertiesRead -and $state.identityValid -and $state.outcome -ceq 'resolved' -and $state.candidate.rootReached -and
        $state.candidate.isEnabled -is [bool] -and $state.candidate.isOffscreen -is [bool] -and $state.candidate.isEnabled -eq $ExpectedEnabled)
}
function Get-ConsentControlState {
    return [pscustomobject]@{confirm=(Get-UiButtonState 'AiConfirmButton');summary=(Get-UiButtonState 'AiSummaryButton')}
}
function Test-ConsentControlState($state,[bool]$SummaryEnabled) {
    return ($null -ne $state -and (Test-UiButtonState $state.confirm $false) -and (Test-UiButtonState $state.summary $SummaryEnabled))
}
function Assert-ConsentControlState($state,[bool]$SummaryEnabled) {
    Assert (Test-UiButtonState $state.confirm $false) 'Consent guard requires one proven rooted app-owned disabled confirm Button identity'
    Assert (Test-UiButtonState $state.summary $SummaryEnabled) 'Consent guard summary Button state or rooted identity mismatch'
}
function Resolve-ClickTarget([string]$id,[ValidateRange(1,3)][int]$TimeoutSeconds=2,$ActionEvidence=$null,[ValidateSet('initial','afterShow')][string]$EvidenceStage='afterShow') {
    $state=New-UiButtonObservation $id
    if($null -ne $ActionEvidence){$ActionEvidence.$EvidenceStage=$state}
    $description='rooted enabled app-owned Button '+$id
    try {
        return Wait-Until {
            $state.attempts++
            $resolution=Get-UiButtonObservation $id $state
            if($null -eq $resolution) {
                # Only no candidate or a single stale candidate permits a bounded
                # observation retry. Partial duplicates and query errors never do.
                if($state.outcome -ceq 'missing' -or ($state.outcome -ceq 'stale' -and $state.rawCandidateCount -eq 1)){return $null}
                throw ('Click target rejected: '+($state|ConvertTo-Json -Depth 16 -Compress))
            }
            if(-not $state.candidate.isEnabled){$state.outcome='disabled';throw ('Click target rejected: '+($state|ConvertTo-Json -Depth 16 -Compress))}
            return $resolution
        } $TimeoutSeconds $description
    } catch {
        if($_.Exception.Message -ceq ('Timed out waiting for '+$description)) {
            $state.outcome='timeout';throw ('Click target timeout: '+($state|ConvertTo-Json -Depth 16 -Compress))
        }
        throw
    }
}
function Click([string]$id) {
    $evidence=[pscustomobject]@{automationId=$id;initial=$null;afterShow=$null;sameRuntimeId=$false;sameRootedIdentity=$false;
        continuityOutcome='not-evaluated';invocationAttempted=$false;invoked=$false;outcome='before-show'}
    [void]$report.clickActionEvidence.Add($evidence)
    $initial=Resolve-ClickTarget $id -ActionEvidence $evidence -EvidenceStage initial
    try {
        # Show once, then re-query all peers and their complete root chains.
        # The old handle is never invoked and no action failure is retried.
        Show-Element $initial.Element
        $resolved=Resolve-ClickTarget $id -ActionEvidence $evidence
        $evidence.sameRuntimeId=(($initial.RuntimeId -join ',') -ceq ($resolved.RuntimeId -join ','))
        $evidence.continuityOutcome=Compare-UiElementIdentity $initial.Identity $resolved.Identity -AcrossShow
        $evidence.sameRootedIdentity=($evidence.continuityOutcome -ceq 'equivalent')
        if(-not $evidence.sameRootedIdentity){$evidence.outcome='identity-changed';throw 'Click rooted identity changed'}
        if($resolved.Evidence.candidate.isOffscreen){$evidence.outcome='still-offscreen';throw 'Click target not visible'}
        $evidence.outcome='invoke';$evidence.invocationAttempted=$true
        Invoke-Element $resolved.Element
        $evidence.invoked=$true;$evidence.outcome='invoked'
    } catch {
        if($evidence.outcome -eq 'before-show'){$evidence.outcome='show-or-reacquire-failed'}
        throw ('Click action failed: '+($evidence|ConvertTo-Json -Depth 18 -Compress))
    }
}
function Set-Text($element,[string]$value) {
    $pattern=$null
    if($element.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern,[ref]$pattern)) {
        try {$pattern.SetValue($value);return}catch{}
    }
    Show-Element $element; $element.SetFocus()
    Assert ($AE::FocusedElement.Current.ProcessId -eq $session.App.Id) 'Text input focus is not owned by this app'
    [System.Windows.Forms.SendKeys]::SendWait('^a')
    if($value.Length -gt 0){[System.Windows.Forms.Clipboard]::SetText($value);[System.Windows.Forms.SendKeys]::SendWait('^v')}
    else{[System.Windows.Forms.SendKeys]::SendWait('{BACKSPACE}')}
}
function Toggle-On($element) {
    $p=$element.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern)
    if($p.Current.ToggleState -ne [System.Windows.Automation.ToggleState]::On){$p.Toggle()}
}
function Toggle-Off($element) {
    $p=$element.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern)
    if($p.Current.ToggleState -ne [System.Windows.Automation.ToggleState]::Off){Show-Element $element;$p.Toggle()}
}
function Toggle-IsOn($element) {
    Assert ($null -ne $element) 'Missing toggle setting'
    try {$state=$element.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern).Current.ToggleState}
    catch {throw 'Toggle setting state unavailable'}
    Assert ($state -is [System.Windows.Automation.ToggleState] -and $state -in @([System.Windows.Automation.ToggleState]::On,[System.Windows.Automation.ToggleState]::Off)) 'Toggle setting state is not a supported binary value'
    return $state -eq [System.Windows.Automation.ToggleState]::On
}
function Select-Combo($element,[int]$index) {
    Show-Element $element; $element.SetFocus()
    Assert ($AE::FocusedElement.Current.ProcessId -eq $session.App.Id) 'Combo focus is not owned'
    [System.Windows.Forms.SendKeys]::SendWait('{HOME}'); for($i=0;$i -lt $index;$i++){[System.Windows.Forms.SendKeys]::SendWait('{DOWN}')}
    [System.Windows.Forms.SendKeys]::SendWait('{ENTER}'); Start-Sleep -Milliseconds 150
}
function Select-Tab([string]$id) {
    $element=ById $window $id
    $p=$null
    if($element.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern,[ref]$p)){$p.Select()}else{Invoke-Element $element}
    Start-Sleep -Milliseconds 150
}
function Get-UiRuntimeId($element,$state=$null,[string]$stage='required',[int]$depth=0) {
    try {$runtime=$element.GetRuntimeId()}
    catch {
        $category=if(Test-ClickStaleException $_.Exception){'stale'}else{'throw'}
        Set-UiIdentityFailure $state $stage $depth 'RuntimeId' $category;throw
    }
    if($null -eq $runtime -or $runtime -isnot [int[]] -or $runtime.Length -eq 0) {
        $category=if($null -eq $runtime){'null'}elseif([object]::ReferenceEquals($runtime,$AE::NotSupported)){'not-supported'}elseif($runtime -isnot [int[]]){'wrong-type'}else{'empty'}
        Set-UiIdentityFailure $state $stage $depth 'RuntimeId' $category;throw 'Strict UIA RuntimeId unavailable'
    }
    return $runtime
}
function Get-UiParent($element) {
    $walker=[System.Windows.Automation.TreeWalker]::ControlViewWalker
    return $walker.GetParent($element)
}
function Get-UiRequiredIdentity($element,$state,[string]$stage,[int]$depth) {
    $runtime=@(Get-UiRuntimeId $element $state $stage $depth)
    $control=(Get-UiTypedProperty $element $AE::ControlTypeProperty ([System.Windows.Automation.ControlType]) $state $stage $depth 'ControlType').value
    $owner=(Get-UiTypedProperty $element $AE::ProcessIdProperty ([int]) $state $stage $depth 'ProcessId').value
    if($owner -ne $state.expectedProcessId){Set-UiIdentityFailure $state $stage $depth 'ProcessId' 'foreign-process';throw 'UIA identity not app-owned'}
    return [pscustomobject]@{runtimeId=$runtime;controlType=$control.ProgrammaticName;processId=$owner}
}
function Get-UiElementIdentity($element,$RootIdentity,$state) {
    $required=Get-UiRequiredIdentity $element $state 'target-required' 0
    $identity=[pscustomobject]@{
        automationId=(Get-UiTypedProperty $element $AE::AutomationIdProperty ([string]) $state 'target-required' 0 'AutomationId').value
        controlType=$required.controlType;processId=$required.processId;runtimeId=@($required.runtimeId)
        isEnabled=(Get-UiTypedProperty $element $AE::IsEnabledProperty ([bool]) $state 'target-required' 0 'IsEnabled').value
        isOffscreen=(Get-UiTypedProperty $element $AE::IsOffscreenProperty ([bool]) $state 'target-required' 0 'IsOffscreen').value
        parentChain=@();parentChainComplete=$false;rootReached=$false;rootSource='current-main-window';rootRequired=$RootIdentity
    }
    $state.candidateIdentities+=@($identity)
    $parents=New-Object System.Collections.ArrayList;$cursor=$element;$seen=@{($identity.runtimeId -join ',')=$true}
    for($depth=1;$depth -le 16;$depth++) {
        try {$parent=Get-UiParent $cursor}
        catch {
            $category=if(Test-ClickStaleException $_.Exception){'stale'}else{'throw'}
            Set-UiIdentityFailure $state 'parent-walk-required' $depth 'GetParent' $category;throw
        }
        if($null -eq $parent){Set-UiIdentityFailure $state 'parent-walk-required' $depth 'GetParent' 'null-before-root';throw 'UIA chain did not reach main window'}
        $node=Get-UiRequiredIdentity $parent $state 'ancestor-required' $depth
        $key=$node.runtimeId -join ','
        if($seen.ContainsKey($key)){Set-UiIdentityFailure $state 'parent-walk-required' $depth 'RuntimeId' 'cycle';throw 'Cyclic UIA chain'}
        $seen[$key]=$true
        $metadata=[pscustomobject]@{
            automationId=(Get-UiTypedProperty $parent $AE::AutomationIdProperty ([string]) $state 'ancestor-metadata' $depth 'AutomationId' -Metadata)
            isEnabled=(Get-UiTypedProperty $parent $AE::IsEnabledProperty ([bool]) $state 'ancestor-metadata' $depth 'IsEnabled' -Metadata)
            isOffscreen=(Get-UiTypedProperty $parent $AE::IsOffscreenProperty ([bool]) $state 'ancestor-metadata' $depth 'IsOffscreen' -Metadata)
        }
        $parentIdentity=[pscustomobject]@{runtimeId=@($node.runtimeId);controlType=$node.controlType;processId=$node.processId;metadata=$metadata}
        [void]$parents.Add($parentIdentity);$identity.parentChain=$parents.ToArray()
        if($metadata.isEnabled.supported -and -not $metadata.isEnabled.value) {
            Set-UiIdentityFailure $state 'ancestor-metadata' $depth 'IsEnabled' 'disabled';throw 'Known disabled ancestor'
        }
        if($key -ceq ($RootIdentity.runtimeId -join ',')) {
            if($node.controlType -cne $RootIdentity.controlType -or $node.processId -ne $RootIdentity.processId) {
                Set-UiIdentityFailure $state 'root-required' $depth 'ControlType/ProcessId' 'root-mismatch';throw 'Main window root mismatch'
            }
            $identity.parentChainComplete=$true;$identity.rootReached=$true
            return $identity
        }
        $cursor=$parent
    }
    Set-UiIdentityFailure $state 'parent-walk-required' 16 'GetParent' 'depth-limit';throw 'UIA root chain truncated'
}
function Compare-UiElementIdentity($left,$right,[switch]$AcrossShow) {
    # NotSupported metadata is not positive identity evidence. Complete ordered
    # app-owned required chains to the current main root supply that proof.
    if(-not $left.rootReached -or -not $right.rootReached -or -not $left.parentChainComplete -or -not $right.parentChainComplete){return 'root-not-proven'}
    if(($left.runtimeId -join ',') -cne ($right.runtimeId -join ',')){return 'runtime-id-mismatch'}
    $targetFields=@('automationId','controlType','processId','isEnabled')
    if(-not $AcrossShow){$targetFields+=@('isOffscreen')}
    foreach($field in $targetFields){if($left.$field -cne $right.$field){return 'property-mismatch'}}
    foreach($field in @('controlType','processId')){if($left.rootRequired.$field -cne $right.rootRequired.$field){return 'root-identity-mismatch'}}
    if(($left.rootRequired.runtimeId -join ',') -cne ($right.rootRequired.runtimeId -join ',')){return 'root-identity-mismatch'}
    $leftParents=@($left.parentChain);$rightParents=@($right.parentChain)
    if($leftParents.Count -eq 0 -or $leftParents.Count -ne $rightParents.Count){return 'parent-identity-mismatch'}
    for($index=0;$index -lt $leftParents.Count;$index++) {
        $a=$leftParents[$index];$b=$rightParents[$index]
        if(($a.runtimeId -join ',') -cne ($b.runtimeId -join ',') -or $a.controlType -cne $b.controlType -or $a.processId -ne $b.processId){return 'parent-identity-mismatch'}
        # Ancestor metadata is part of the rooted identity across Show too;
        # only the target's own IsOffscreen value may change when it is revealed.
        $metadataFields=@('automationId','isEnabled','isOffscreen')
        foreach($field in $metadataFields) {
            $am=$a.metadata.$field;$bm=$b.metadata.$field
            if($am.supported -ne $bm.supported -or $am.status -cne $bm.status){return 'parent-metadata-mismatch'}
            if($am.supported -and $am.value -cne $bm.value){return 'parent-metadata-mismatch'}
        }
    }
    return 'equivalent'
}
function Get-UniqueUiElements($elements) {
    $seen=@{};$unique=New-Object System.Collections.ArrayList
    foreach($element in @($elements)) {
        $runtime=Get-UiRuntimeId $element
        if($runtime.Count -eq 0){throw 'UI Automation element RuntimeId unavailable'}
        $key=$runtime -join ','
        if(-not $seen.ContainsKey($key)){$seen[$key]=$true;[void]$unique.Add($element)}
    }
    return $unique.ToArray()
}
function Get-SettingsDialogCandidates {
    if($null -eq $window){return @()}
    $condition=New-Object System.Windows.Automation.PropertyCondition($AE::AutomationIdProperty,'AiSettingsDialog')
    $elements=@($window.FindAll($TS::Descendants,$condition))
    $elements=@(Get-UniqueUiElements $elements)
    $records=New-Object System.Collections.ArrayList
    foreach($element in $elements) {
        $current=$element.Current
        [void]$records.Add([pscustomobject]@{
            AutomationId=[string]$current.AutomationId;Name=[string]$current.Name
            ProcessId=[int]$current.ProcessId;ControlType=[string]$current.ControlType.ProgrammaticName
            RuntimeId=(Get-UiRuntimeId $element);Element=$element
        })
    }
    return $records.ToArray()
}
function Get-UniqueSettingsDialogRoot([switch]$RequireProfileForm) {
    $roots=@(Get-SettingsDialogCandidates)
    if($roots.Count -eq 0){return $null}
    if($roots.Count -ne 1){throw ('Settings dialog root duplicate: AiSettingsDialog (count='+$roots.Count+')')}
    $root=$roots[0]
    if($root.AutomationId -cne 'AiSettingsDialog'){throw 'Settings dialog root AutomationId mismatch'}
    if($root.Name -cne 'AI 模型设置'){throw 'Settings dialog root title mismatch: expected AI 模型设置'}
    if([int]$root.ProcessId -ne [int]$session.App.Id){throw 'Settings dialog root is not owned by this app process'}
    if(@($root.RuntimeId).Count -eq 0){throw 'Settings dialog root RuntimeId unavailable'}
    if($RequireProfileForm -and $null -eq (ById $root.Element 'AiActiveProtocol')){return $null}
    return $root.Element
}
function Get-SettingsButtonCandidates($dialogRecord) {
    $elements=@(All $dialogRecord.Element $CT::Button)
    $elements=@(Get-UniqueUiElements $elements)
    $records=New-Object System.Collections.ArrayList
    foreach($element in $elements) {
        $current=$element.Current
        [void]$records.Add([pscustomobject]@{
            AutomationId=[string]$current.AutomationId;Name=[string]$current.Name
            ProcessId=[int]$current.ProcessId;ControlType=[string]$current.ControlType.ProgrammaticName
            RuntimeId=(Get-UiRuntimeId $element);Element=$element
        })
    }
    return $records.ToArray()
}
function Resolve-SettingsCloseTarget([object[]]$roots,[int]$ownerProcessId,[scriptblock]$buttonProvider) {
    $rootArray=@($roots)
    $evidence=[pscustomobject]@{
        requestedDialogId='AiSettingsDialog';expectedTitle='AI 模型设置';requestedButtonName='关闭'
        rootScope='main-window descendants';rootCount=$rootArray.Count;rootCandidates=@()
        buttonScope='selected settings root Button descendants';nameMatchedButtonCount=0;nameMatchedButtons=@()
        targetIdentity='AutomationId CloseButton + exact Name 关闭';targetButtonCount=0;targetButtons=@()
        selectedRootRuntimeId=@();selectedButtonRuntimeId=@();rootReacquiredBeforeAction=$false
        sameRootAsInitial=$null;sameButtonAsInitial=$null;invocationAttempted=$false;invoked=$false;outcome='pending'
    }
    $evidence.rootCandidates=@($rootArray|ForEach-Object {
        [pscustomobject]@{
            automationId=$(if($_.AutomationId -ceq 'AiSettingsDialog'){'AiSettingsDialog'}else{'<redacted>'})
            automationIdMatches=($_.AutomationId -ceq 'AiSettingsDialog')
            title=$(if($_.Name -ceq 'AI 模型设置'){'AI 模型设置'}else{'<redacted>'})
            titleMatches=($_.Name -ceq 'AI 模型设置')
            processId=[int]$_.ProcessId;ownedByApplication=([int]$_.ProcessId -eq $ownerProcessId)
            controlType=[string]$_.ControlType;runtimeId=@($_.RuntimeId|ForEach-Object {[int]$_})
        }
    })
    if($rootArray.Count -eq 0){
        $evidence.outcome='root-missing'
        return [pscustomobject]@{Success=$false;Error='Settings dialog root missing: AiSettingsDialog (count=0)';Root=$null;Button=$null;Evidence=$evidence}
    }
    if($rootArray.Count -ne 1){
        $evidence.outcome='root-duplicate'
        return [pscustomobject]@{Success=$false;Error=('Settings dialog root duplicate: AiSettingsDialog (count='+$rootArray.Count+')');Root=$null;Button=$null;Evidence=$evidence}
    }
    $root=$rootArray[0]
    $rootValid=($root.AutomationId -ceq 'AiSettingsDialog' -and $root.Name -ceq 'AI 模型设置' -and [int]$root.ProcessId -eq $ownerProcessId -and $root.ControlType -ceq 'ControlType.Window' -and @($root.RuntimeId).Count -gt 0)
    if(-not $rootValid){
        $evidence.outcome='root-identity-mismatch'
        return [pscustomobject]@{Success=$false;Error='Settings dialog root identity mismatch: expected app-owned AiSettingsDialog Window / AI 模型设置';Root=$root;Button=$null;Evidence=$evidence}
    }
    $evidence.selectedRootRuntimeId=@($root.RuntimeId|ForEach-Object {[int]$_})
    $allButtons=@(& $buttonProvider $root)
    $nameMatches=@($allButtons|Where-Object {$_.Name -ceq '关闭'})
    $evidence.nameMatchedButtonCount=$nameMatches.Count
    $evidence.nameMatchedButtons=@($nameMatches|ForEach-Object {
        [pscustomobject]@{
            name='关闭';automationId=$(if($_.AutomationId -ceq 'CloseButton'){'CloseButton'}else{'<redacted>'})
            automationIdMatchesCloseButton=($_.AutomationId -ceq 'CloseButton')
            controlType=[string]$_.ControlType;processId=[int]$_.ProcessId
            ownedByApplication=([int]$_.ProcessId -eq $ownerProcessId)
            runtimeId=@($_.RuntimeId|ForEach-Object {[int]$_})
            ownerRootRuntimeId=@($root.RuntimeId|ForEach-Object {[int]$_})
            scope='selected AiSettingsDialog descendant Button'
        }
    })
    $targets=@($nameMatches|Where-Object {$_.AutomationId -ceq 'CloseButton'})
    $evidence.targetButtonCount=$targets.Count
    $evidence.targetButtons=@($targets|ForEach-Object {
        [pscustomobject]@{
            name='关闭';automationId='CloseButton';controlType=[string]$_.ControlType
            processId=[int]$_.ProcessId;ownedByApplication=([int]$_.ProcessId -eq $ownerProcessId)
            runtimeId=@($_.RuntimeId|ForEach-Object {[int]$_})
            ownerRootRuntimeId=@($root.RuntimeId|ForEach-Object {[int]$_})
            scope='selected AiSettingsDialog descendant Button'
        }
    })
    if($targets.Count -eq 0){
        $evidence.outcome='button-missing'
        return [pscustomobject]@{Success=$false;Error='Settings dialog semantic close target missing: expected app-owned Button CloseButton named 关闭';Root=$root;Button=$null;Evidence=$evidence}
    }
    if($targets.Count -ne 1){
        $evidence.outcome='button-duplicate'
        return [pscustomobject]@{Success=$false;Error=('Settings dialog semantic close target duplicate: CloseButton + 关闭 (count='+$targets.Count+')');Root=$root;Button=$null;Evidence=$evidence}
    }
    $button=$targets[0]
    if($button.ControlType -cne 'ControlType.Button' -or [int]$button.ProcessId -ne $ownerProcessId -or @($button.RuntimeId).Count -eq 0){
        $evidence.outcome='button-identity-mismatch'
        return [pscustomobject]@{Success=$false;Error='Settings dialog button identity mismatch: expected app-owned Button CloseButton named 关闭';Root=$root;Button=$null;Evidence=$evidence}
    }
    $evidence.selectedButtonRuntimeId=@($button.RuntimeId|ForEach-Object {[int]$_})
    $evidence.outcome='selected'
    return [pscustomobject]@{Success=$true;Error=$null;Root=$root;Button=$button;Evidence=$evidence}
}
function Invoke-ResolvedDialogButton($resolution,[scriptblock]$invokeButton) {
    if(-not $resolution.Success){throw $resolution.Error}
    if($null -eq $resolution.Button){throw 'Resolved dialog target is missing'}
    & $invokeButton $resolution.Button
}
function Dialog-Button([string]$dialogId,[string]$buttonName) {
    if($dialogId -ceq 'AiSettingsDialog' -and $buttonName -ceq '关闭') {
        try { Wait-Observation { @(Get-SettingsDialogCandidates).Count -gt 0 } 10 $dialogId | Out-Null }
        catch { if($_.Exception.Message -cne ('Timed out waiting for '+$dialogId)){throw} }
        $buttonProvider={param($rootRecord) Get-SettingsButtonCandidates $rootRecord}
        $roots=@(Get-SettingsDialogCandidates)
        $initial=Resolve-SettingsCloseTarget $roots $session.App.Id $buttonProvider
        if(-not $initial.Success){[void]$report.dialogButtonEvidence.Add($initial.Evidence);throw $initial.Error}
        $reacquiredRoots=@(Get-SettingsDialogCandidates)
        $resolved=Resolve-SettingsCloseTarget $reacquiredRoots $session.App.Id $buttonProvider
        $sameRoot=(($initial.Evidence.selectedRootRuntimeId -join ',') -ceq ($resolved.Evidence.selectedRootRuntimeId -join ','))
        $sameButton=(($initial.Evidence.selectedButtonRuntimeId -join ',') -ceq ($resolved.Evidence.selectedButtonRuntimeId -join ','))
        $resolved.Evidence.rootReacquiredBeforeAction=$true
        $resolved.Evidence.sameRootAsInitial=$sameRoot
        $resolved.Evidence.sameButtonAsInitial=$sameButton
        if($resolved.Success -and (-not $sameRoot -or -not $sameButton)){
            $resolved.Success=$false;$resolved.Error='Settings dialog target changed before action: unique root/button RuntimeId did not remain stable'
            $resolved.Evidence.outcome='target-changed-before-action'
        }
        [void]$report.dialogButtonEvidence.Add($resolved.Evidence)
        if(-not $resolved.Success){throw $resolved.Error}
        $resolved.Evidence.invocationAttempted=$true
        Invoke-ResolvedDialogButton $resolved {param($target) Invoke-Element $target.Element}
        $resolved.Evidence.invoked=$true
        $rootRuntimeKey=$resolved.Evidence.selectedRootRuntimeId -join ','
        Wait-Observation { @((Get-SettingsDialogCandidates)|Where-Object {($_.RuntimeId -join ',') -ceq $rootRuntimeKey}).Count -eq 0 } 15 ('close '+$dialogId+' instance') | Out-Null
        return
    }
    $dialog=Wait-Observation {ById $window $dialogId} 10 $dialogId
    $buttons=@(All $dialog $CT::Button | Where-Object { $_.Current.Name -ceq $buttonName })
    if($buttons.Count -eq 0){throw ('Dialog button missing: '+$buttonName+' (count=0)')}
    if($buttons.Count -ne 1){throw ('Dialog button duplicate: '+$buttonName+' (count='+$buttons.Count+')')}
    Invoke-Element $buttons[0]
    Wait-Observation { -not (ById $window $dialogId) } 15 ('close '+$dialogId) | Out-Null
}
function Server-State {
    $deadline=[DateTime]::UtcNow.AddSeconds(3);$last=$null
    while([DateTime]::UtcNow -lt $deadline){
        try{return (Read-NativeUiJsonFile $serverReport)}
        catch [IO.IOException]{$last=$_;Start-Sleep -Milliseconds 25}
    }
    if($last){throw $last};throw 'Server report not readable'
}
function Requests { return [int](Server-State).requestCount }
function Send-ServerControl([string]$line) { Write-NativeUiServerControl $server $line }
function Server-Mode([string]$mode) {
    $before=[int](Server-State).configurationCount
    Send-ServerControl ('{"command":"mode","mode":"'+$mode+'"}')
    Wait-Until {
        Assert (-not $server.HasExited) 'Owned synthetic server exited before mode acknowledgement'
        $state=Server-State
        $state.mode -eq $mode -and [int]$state.configurationCount -eq $before+1
    } 5 'acknowledged server mode (including repeated same-mode controls)' | Out-Null
}
function Shot([string]$file,[scriptblock]$readyCondition,[string]$description) {
    Save-NativeUiShot $session $file $readyCondition $description
}
function Convert-UiDateText([string]$Text) {
    if([string]::IsNullOrWhiteSpace($Text)){return $null}
    # WinUI date/calendar controls intersperse invisible format characters
    # (U+200E LEFT-TO-RIGHT MARK etc.) inside otherwise numeric labels, e.g.
    # the header "2026年12月" with a mark before each CJK unit. Regex \s never
    # matches those, so every culture-numeric parse fails unless the format
    # characters are removed first. Evidence: calendar-uia-research
    # calendar-0-initial.json HeaderButton name.
    $value=([regex]::Replace($Text,'\p{Cf}','')).Trim()
    $numericPatterns=@(
        '(?<!\d)(?<year>20\d{2})\s*(?:年|[-/.])\s*(?<month>\d{1,2})\s*(?:月|[-/.])\s*(?<day>\d{1,2})\s*日?(?!\d)',
        '(?<!\d)(?<month>\d{1,2})\s*[/.-]\s*(?<day>\d{1,2})\s*[/.-]\s*(?<year>20\d{2})(?!\d)',
        '(?<!\d)(?<day>\d{1,2})\s*[/.-]\s*(?<month>\d{1,2})\s*[/.-]\s*(?<year>20\d{2})(?!\d)',
        '(?<!\d)(?<month>\d{1,2})\s*月\s*(?<day>\d{1,2})\s*日?\s*(?<year>20\d{2})\s*年?(?!\d)'
    )
    foreach($pattern in $numericPatterns){
        $match=[regex]::Match($value,$pattern)
        if(-not $match.Success){continue}
        try {
            return [DateTime]::new([int]$match.Groups['year'].Value,[int]$match.Groups['month'].Value,[int]$match.Groups['day'].Value)
        } catch { return $null }
    }
    if($value -notmatch '(?<!\d)20\d{2}(?!\d)'){return $null}
    foreach($culture in @([Globalization.CultureInfo]::CurrentCulture,[Globalization.CultureInfo]::GetCultureInfo('en-US'),[Globalization.CultureInfo]::GetCultureInfo('zh-CN'))){
        $parsed=[DateTime]::MinValue
        if([DateTime]::TryParse($value,$culture,[Globalization.DateTimeStyles]::AllowWhiteSpaces,[ref]$parsed) -and $parsed.Year -ge 2000 -and $parsed.Year -le 2100){return $parsed.Date}
    }
    return $null
}
function Get-DatePickerReadback([string]$id) {
    $picker=ById $window $id
    if($null -eq $picker){throw ('Date picker missing for UIA readback: '+$id)}
    $elements=@($picker)+@(All $picker $CT::Edit)+@(All $picker $CT::Text)
    $observed=New-Object Collections.ArrayList
    $parsed=New-Object Collections.ArrayList
    foreach($element in $elements){
        $values=New-Object Collections.ArrayList
        try {[void]$values.Add([string]$element.Current.Name)}catch{}
        $valuePattern=$null
        try {
            if($element.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern,[ref]$valuePattern)){
                [void]$values.Add([string]$valuePattern.Current.Value)
            }
        } catch {}
        foreach($value in @($values|Where-Object {-not [string]::IsNullOrWhiteSpace($_)})){
            [void]$observed.Add($value)
            $date=Convert-UiDateText $value
            if($null -ne $date){[void]$parsed.Add([pscustomobject]@{date=$date.Date;rawValue=$value})}
        }
    }
    $unique=@{}
    foreach($candidate in $parsed){$unique[$candidate.date.ToString('yyyy-MM-dd')]=$candidate}
    if($unique.Count -eq 0){throw ('UIA date readback unavailable for '+$id+'; observed='+(@($observed|Select-Object -Unique)-join ' | '))}
    if($unique.Count -ne 1){throw ('UIA date readback was ambiguous for '+$id+'; dates='+($unique.Keys -join ', '))}
    $candidate=@($unique.Values)[0]
    return [pscustomobject]@{id=$id;date=$candidate.date;isoDate=$candidate.date.ToString('yyyy-MM-dd');rawValue=$candidate.rawValue;source='UIA ValuePattern/Name'}
}
function Assert-DatePickerReadback([string]$id,[DateTime]$Target,[int]$TimeoutSeconds=8) {
    $expected=$Target.Date
    try {
        $actual=Wait-Observation {
            try {
                $readback=Get-DatePickerReadback $id
                if($readback.date -eq $expected){$readback}
            } catch {}
        } $TimeoutSeconds ('exact date readback '+$id+' '+$expected.ToString('yyyy-MM-dd'))
    } catch {throw ('UIA exact date readback failed for '+$id+': expected '+$expected.ToString('yyyy-MM-dd')+'; '+$_.Exception.Message)}
    Assert ($actual.date -eq $expected) ('Date picker readback mismatch for '+$id+': expected '+$expected.ToString('yyyy-MM-dd')+', actual '+$actual.isoDate)
    return $actual
}
function Get-DatePickerValueTargets($picker) {
    $targets=New-Object Collections.ArrayList
    foreach($element in @($picker)+@(All $picker $CT::Edit)){
        $pattern=$null
        try {
            if($element.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern,[ref]$pattern)){
                [void]$targets.Add([pscustomobject]@{element=$element;pattern=$pattern;kind=$element.Current.ControlType.ProgrammaticName;automationId=$element.Current.AutomationId})
            }
        } catch {}
    }
    return @($targets)
}
function Try-SetDateProgrammatically([string]$id,[DateTime]$Target) {
    $picker=ById $window $id
    if($null -eq $picker){throw ('Date picker missing: '+$id)}
    $attempts=New-Object Collections.ArrayList;$accepted=$false
    foreach($valueTarget in @(Get-DatePickerValueTargets $picker)){
        foreach($format in @('yyyy/MM/dd','yyyy-MM-dd','MM/dd/yyyy')){
            $text=$Target.ToString($format,[Globalization.CultureInfo]::InvariantCulture)
            try {
                $valueTarget.pattern.SetValue($text);$accepted=$true
                $readback=Assert-DatePickerReadback $id $Target 1
                return [pscustomobject]@{success=$true;accepted=$true;route='ValuePattern.SetValue';format=$format;targetKind=$valueTarget.kind;targetAutomationId=$valueTarget.automationId;readback=$readback;attempts=@($attempts)}
            } catch {
                [void]$attempts.Add([pscustomobject]@{format=$format;targetKind=$valueTarget.kind;targetAutomationId=$valueTarget.automationId;error=$_.Exception.Message})
            }
        }
    }
    return [pscustomobject]@{success=$false;accepted=$accepted;route=$(if($accepted){'ValuePattern.SetValue.ReadbackMismatch'}else{'ValuePattern.UnsupportedOrRejected'});format=$null;targetKind=$null;targetAutomationId=$null;readback=$null;attempts=@($attempts)}
}
function Convert-UiMonthText([string]$Text) {
    if([string]::IsNullOrWhiteSpace($Text)){return $null}
    # Same invisible-format-character removal as Convert-UiDateText: the
    # CalendarView header reads like "2026年12月" with U+200E marks interspersed.
    $value=([regex]::Replace($Text,'\p{Cf}','')).Trim()
    foreach($pattern in @(
        '(?<!\d)(?<year>20\d{2})\s*(?:年|[-/.])\s*(?<month>\d{1,2})\s*月?(?!\d)',
        '(?<!\d)(?<month>\d{1,2})\s*月\s*(?<year>20\d{2})\s*年?(?!\d)'
    )){
        $match=[regex]::Match($value,$pattern)
        if($match.Success){try{return [DateTime]::new([int]$match.Groups['year'].Value,[int]$match.Groups['month'].Value,1)}catch{return $null}}
    }
    $months='January|February|March|April|May|June|July|August|September|October|November|December'
    $match=[regex]::Match($value,'(?i)\b(?<month>'+ $months +')\s+(?<year>20\d{2})\b')
    if(-not $match.Success){$match=[regex]::Match($value,'(?i)\b(?<year>20\d{2})\s+(?<month>'+ $months +')\b')}
    if($match.Success){
        $parsed=[DateTime]::MinValue
        if([DateTime]::TryParseExact(('1 '+$match.Groups['month'].Value+' '+$match.Groups['year'].Value),'d MMMM yyyy',[Globalization.CultureInfo]::InvariantCulture,[Globalization.DateTimeStyles]::AllowWhiteSpaces,[ref]$parsed)){return $parsed.Date}
    }
    return $null
}
function Get-CalendarMonthReadback($calendar) {
    $elements=@($calendar)+@(All $calendar $CT::Button)+@(All $calendar $CT::Text)
    $months=@{}
    foreach($element in $elements){
        $name=''
        try{$name=[string]$element.Current.Name}catch{}
        $month=Convert-UiMonthText $name
        if($null -ne $month){$months[$month.ToString('yyyy-MM')]=$month.Date}
    }
    if($months.Count -eq 0){throw 'Calendar month readback unavailable; refusing day-only selection'}
    if($months.Count -ne 1){throw ('Calendar month readback ambiguous: '+($months.Keys -join ', '))}
    $key=@($months.Keys)[0]
    return [pscustomobject]@{month=$months[$key];isoMonth=$key;source='CalendarView UIA month header'}
}
function Get-CalendarNavigationButton($calendar,[bool]$Next) {
    $buttons=@(All $calendar $CT::Button)
    $idPattern=if($Next){'(?i)^(NextButton|NextMonth|CalendarNextButton)$'}else{'(?i)^(PreviousButton|PreviousMonth|CalendarPreviousButton)$'}
    $named=@($buttons|Where-Object {$_.Current.AutomationId -match $idPattern})
    if($named.Count -eq 1){return $named[0]}
    # Verified zh-CN names are exactly "下一个"/"上一个" (calendar-uia-research
    # calendar-0-initial.json); AutomationId NextButton/PreviousButton above is
    # the primary route, these names are only the fallback.
    $namePattern=if($Next){'(?i)(next\s*month|下一个月|下一月|下个月|下月|^下一个$)'}else{'(?i)(previous\s*month|上一月|上一个月|上个月|上月|^上一个$)'}
    $named=@($buttons|Where-Object {$_.Current.Name -match $namePattern})
    if($named.Count -ne 1){throw ('Calendar '+$(if($Next){'next'}else{'previous'})+' month navigation button is not unique: '+$named.Count)}
    return $named[0]
}
function Get-CalendarMonthCellMap($calendar,[DateTime]$Month) {
    # WinUI CalendarView pads the month grid with trailing days of the adjacent
    # months, so bare day digits repeat (e.g. "29" appears as a trailing
    # November day and again as a December day). Selecting by name alone is
    # therefore not a correct mechanism. Verified evidence
    # (calendar-uia-research calendar-0-initial.json): every visible day cell
    # is a ControlType.DataItem/CalendarViewDayItem carrying
    # GridItemPattern row/column in a 7-column grid, its UIA Name is the bare
    # day-of-month digits with only an optional suffix starting at a comma or
    # whitespace (e.g. "1，今天"), and the current-month cells form the unique
    # contiguous ascending run 1..DaysInMonth in linear grid order.
    $monthStart=[DateTime]::new($Month.Year,$Month.Month,1)
    $dayCount=[DateTime]::DaysInMonth($Month.Year,$Month.Month)
    $items=@(All $calendar $CT::DataItem)
    Assert ($items.Count -ge 28) ('Calendar day cell count below any possible month grid: '+$items.Count)
    $cells=@{}
    $parseFailures=New-Object Collections.ArrayList
    foreach($item in $items){
        $pattern=$null
        Assert ($item.TryGetCurrentPattern([System.Windows.Automation.GridItemPattern]::Pattern,[ref]$pattern)) 'Calendar day cell lacks GridItemPattern; cannot prove month-scoped position'
        $row=$pattern.Current.Row;$column=$pattern.Current.Column
        Assert ($column -ge 0 -and $column -lt 7) ('Calendar day cell column outside 7-column week grid: '+$column)
        $position=($row*7)+$column
        Assert (-not $cells.ContainsKey($position)) ('Duplicate calendar cell at grid position '+$position)
        $name=''
        try{$name=[string]$item.Current.Name}catch{}
        $digitsMatch=[regex]::Match(([regex]::Replace($name,'\p{Cf}','')),'^\s*(?<digits>\d{1,2})(?!\d)(?:\s|，|,|$)')
        if(-not $digitsMatch.Success){[void]$parseFailures.Add([ordered]@{position=$position;name=$name});continue}
        $cells[$position]=[ordered]@{element=$item;day=[int]$digitsMatch.Groups['digits'].Value;row=$row;column=$column;name=$name}
    }
    Assert ($parseFailures.Count -eq 0) ('Unparseable calendar day cell names: '+(@($parseFailures|ForEach-Object {$_.position.ToString()+':'+$_.name}) -join '; '))
    Assert ($cells.Count -ge 35) ('Calendar grid materially incomplete for month anchoring: '+$cells.Count+' cells')
    # Locate the unique maximal contiguous run 1,2,...,k in linear grid order
    # starting at a cell whose digit is 1. The run reaching DaysInMonth is the
    # target month; adjacent-month padding runs are strictly shorter.
    $orderedPositions=@($cells.Keys|Sort-Object)
    $monthRunStart=$null
    foreach($position in $orderedPositions){
        if($cells[$position].day -ne 1){continue}
        $length=1
        while($cells.ContainsKey($position+$length) -and $cells[$position+$length].day -eq ($length+1)){$length++}
        if($length -ge $dayCount){
            Assert ($null -eq $monthRunStart) ('Multiple month-length day runs in calendar grid; month anchoring ambiguous')
            $monthRunStart=$position
        }
    }
    Assert ($null -ne $monthRunStart) ('No contiguous 1..'+$dayCount+' day run in calendar grid; month anchoring impossible')
    $map=[ordered]@{monthStart=$monthStart;dayCount=$dayCount;runStartPosition=$monthRunStart;cells=$cells;positions=@{}}
    for($day=1;$day -le $dayCount;$day++){
        $position=$monthRunStart+$day-1
        Assert ($cells.ContainsKey($position) -and $cells[$position].day -eq $day) ('Month run broken at day '+$day)
        $map.positions[$day]=$position
    }
    return [pscustomobject]$map
}
function Choose-Date([string]$id,[DateTime]$Target) {
    $targetDate=$Target.Date
    $evidence=[ordered]@{pickerId=$id;requestedDate=$targetDate.ToString('yyyy-MM-dd');route='pending';programmaticAttempts=@();navigation=$null;actualDate=$null;keyword=$null;outcome='pending'}
    [void]$report.dateSelectionEvidence.Add($evidence)
    try {
        $programmatic=Try-SetDateProgrammatically $id $targetDate
        $evidence.programmaticAttempts=$programmatic.attempts
        $evidence.programmaticRoute=$programmatic.route
        if($programmatic.success){
            $evidence.route=$programmatic.route
            $actual=Assert-DatePickerReadback $id $targetDate
            $evidence.actualDate=$actual.isoDate;$evidence.outcome='passed'
            return $actual
        }
        $picker=ById $window $id;Show-Element $picker;Invoke-Element $picker
        $calendar=Wait-Observation {ById $window 'CalendarView'} 10 'CalendarView'
        $current=Get-CalendarMonthReadback $calendar
        $targetMonth=[DateTime]::new($targetDate.Year,$targetDate.Month,1)
        $delta=(($targetMonth.Year-$current.month.Year)*12)+$targetMonth.Month-$current.month.Month
        $limit=24
        $navigation=[ordered]@{maxSteps=$limit;initialMonth=$current.isoMonth;targetMonth=$targetMonth.ToString('yyyy-MM');requestedSteps=[Math]::Abs($delta);steps=New-Object Collections.ArrayList;outcome='pending'}
        $evidence.navigation=$navigation;$evidence.route='CalendarView.BoundedMonthNavigation'
        Assert ([Math]::Abs($delta) -le $limit) ('Calendar month navigation exceeds bounded limit '+$limit+': '+[Math]::Abs($delta))
        $direction=if($delta -lt 0){$false}else{$true}
        for($step=0;$step -lt [Math]::Abs($delta);$step++){
            if($step -ge $limit){throw ('Calendar month navigation exceeded bounded limit '+$limit)}
            $before=$current.isoMonth;$button=Get-CalendarNavigationButton $calendar $direction;Invoke-Element $button
            $expectedMonth=$current.month.AddMonths($(if($direction){1}else{-1}))
            $current=Wait-Observation {
                try{$read=Get-CalendarMonthReadback $calendar;if($read.month -eq $expectedMonth.Date){$read}}catch{}
            } 5 ('calendar month '+$expectedMonth.ToString('yyyy-MM'))
            [void]$navigation.steps.Add([ordered]@{step=$step+1;direction=$(if($direction){'next'}else{'previous'});before=$before;after=$current.isoMonth})
        }
        Assert ($current.month -eq $targetMonth) ('Calendar month navigation landed on '+$current.isoMonth+', expected '+$targetMonth.ToString('yyyy-MM'))
        # Adjacent-month padding makes bare day digits repeat inside the grid;
        # select strictly inside the verified contiguous month run instead of
        # matching a bare digit anywhere in the calendar.
        $cellMap=Get-CalendarMonthCellMap $calendar $targetMonth
        $targetPosition=$cellMap.positions[$targetDate.Day]
        $targetCell=$cellMap.cells[$targetPosition]
        Assert ($targetCell.day -eq $targetDate.Day) ('Month-anchored cell day mismatch: grid day '+$targetCell.day+', target '+$targetDate.Day)
        $navigation.daySelection=[ordered]@{mechanism='contiguous-month-run grid anchoring';targetDay=$targetDate.Day;runStartPosition=$cellMap.runStartPosition;dayCount=$cellMap.dayCount;cellRow=$targetCell.row;cellColumn=$targetCell.column;cellName=$targetCell.name;nameUniquenessRejectedAsMechanism='adjacent-month padding duplicates bare day digits'}
        $targetCell.element.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select();Start-Sleep -Milliseconds 250
        $actual=Assert-DatePickerReadback $id $targetDate
        $navigation.outcome='passed';$evidence.actualDate=$actual.isoDate;$evidence.outcome='passed'
        return $actual
    } catch {
        $evidence.outcome='failed';$evidence.error=$_.Exception.Message
        throw
    }
}
# Evidence: picker-final-keyboard-20261201-c44303f531c440c29bfca0e46ddbb406/
# harness-adaptation.json. Only the validated natural-focus/basename keyboard
# route is used. No SetFocus, clipboard, text messages, or submission fallback.
$script:ownedKeyboardPickers=New-Object Collections.ArrayList
$script:pickerCancelCache=@{}
function Initialize-PickerKeyboard {
    if('NativeUiPickerKeyboard' -as [type]){return}
    Add-Type @'
using System;
using System.Text;
using System.Runtime.InteropServices;
public static class NativeUiPickerKeyboard {
    [StructLayout(LayoutKind.Sequential)] struct RECT { public int l,t,r,b; }
    [StructLayout(LayoutKind.Sequential)] struct POINT { public int x,y; }
    [StructLayout(LayoutKind.Sequential)] struct GUI { public int size; public uint flags; public IntPtr active,focus,capture,menuOwner,moveSize,caret; public RECT caretRect; }
    [StructLayout(LayoutKind.Sequential)] struct MSG { public IntPtr hwnd; public uint message; public UIntPtr wParam; public IntPtr lParam; public uint time; public POINT pt; public uint privateData; }
    [StructLayout(LayoutKind.Sequential)] struct MOUSEINPUT { public int dx,dy; public uint data,flags,time; public UIntPtr extra; }
    [StructLayout(LayoutKind.Sequential)] struct KEYBDINPUT { public ushort vk,scan; public uint flags,time; public UIntPtr extra; }
    [StructLayout(LayoutKind.Explicit)] struct UNION { [FieldOffset(0)] public MOUSEINPUT mouse; [FieldOffset(0)] public KEYBDINPUT key; }
    [StructLayout(LayoutKind.Sequential)] struct INPUT { public uint type; public UNION u; }
    public class ThreadIdentity { public uint threadId,processId; }
    public class FocusEvidence { public uint callerThreadId,targetThreadId; public bool attachAttempted,attached,snapshotSucceeded,detached; public int attachError,snapshotError,detachError; public long hwndFocus,hwndActive; }
    public class InputEvidence { public uint requested,inserted; public int win32Error; }
    public class MessageEvidence { public bool apiSucceeded; public long result; public int win32Error; }
    [DllImport("kernel32.dll")] static extern uint GetCurrentThreadId();
    [DllImport("user32.dll",SetLastError=true)] static extern bool AttachThreadInput(uint a,uint b,bool attach);
    [DllImport("user32.dll",SetLastError=true)] static extern bool GetGUIThreadInfo(uint thread,ref GUI g);
    [DllImport("user32.dll")] static extern bool PeekMessage(out MSG m,IntPtr w,uint min,uint max,uint remove);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h,out uint p);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll")] public static extern bool IsChild(IntPtr parent,IntPtr child);
    [DllImport("user32.dll")] public static extern bool IsWindowEnabled(IntPtr h);
    [DllImport("user32.dll")] public static extern bool IsHungAppWindow(IntPtr h);
    [DllImport("user32.dll")] static extern IntPtr GetParent(IntPtr h);
    [DllImport("user32.dll")] public static extern int GetDlgCtrlID(IntPtr h);
    [DllImport("user32.dll",CharSet=CharSet.Unicode)] static extern int GetClassNameW(IntPtr h,StringBuilder s,int n);
    [DllImport("user32.dll",SetLastError=true)] static extern uint SendInput(uint n,INPUT[] a,int size);
    [DllImport("user32.dll",SetLastError=true,EntryPoint="SendMessageTimeoutW")] static extern IntPtr SendNumeric(IntPtr h,uint msg,UIntPtr w,IntPtr l,uint flags,uint timeout,out UIntPtr result);
    public static ThreadIdentity Thread(long h) { uint p; uint t=GetWindowThreadProcessId(new IntPtr(h),out p); return new ThreadIdentity {threadId=t,processId=p}; }
    public static long Parent(long h) { return GetParent(new IntPtr(h)).ToInt64(); }
    public static string Class(long h) { var s=new StringBuilder(256); if(GetClassNameW(new IntPtr(h),s,256)==0)throw new Exception("Native class unavailable"); return s.ToString(); }
    public static FocusEvidence Focus(uint target) {
        var r=new FocusEvidence {callerThreadId=GetCurrentThreadId(),targetThreadId=target}; MSG m; PeekMessage(out m,IntPtr.Zero,0,0,0);
        bool joined=false;
        try {
            if(r.callerThreadId!=target) { r.attachAttempted=true; r.attached=AttachThreadInput(r.callerThreadId,target,true); joined=r.attached; if(!r.attached)r.attachError=Marshal.GetLastWin32Error(); }
            if(r.attached) { var g=new GUI {size=Marshal.SizeOf(typeof(GUI))}; r.snapshotSucceeded=GetGUIThreadInfo(target,ref g); if(r.snapshotSucceeded) {r.hwndFocus=g.focus.ToInt64(); r.hwndActive=g.active.ToInt64();} else r.snapshotError=Marshal.GetLastWin32Error(); }
        } finally { if(joined) {r.detached=AttachThreadInput(r.callerThreadId,target,false); if(!r.detached)r.detachError=Marshal.GetLastWin32Error();} }
        return r;
    }
    public static long QuickFocus(uint target) { var g=new GUI {size=Marshal.SizeOf(typeof(GUI))}; return GetGUIThreadInfo(target,ref g)?g.focus.ToInt64():-1; }
    static INPUT Key(ushort vk,ushort scan,uint flags) { return new INPUT {type=1,u=new UNION {key=new KEYBDINPUT {vk=vk,scan=scan,flags=flags}}}; }
    static InputEvidence Send(INPUT[] a) { uint n=SendInput((uint)a.Length,a,Marshal.SizeOf(typeof(INPUT))); return new InputEvidence {requested=(uint)a.Length,inserted=n,win32Error=n==a.Length?0:Marshal.GetLastWin32Error()}; }
    public static InputEvidence SelectAll() { return Send(new[]{Key(0x11,0,0),Key(0x41,0,0),Key(0x41,0,2),Key(0x11,0,2)}); }
    public static InputEvidence Character(char ch) { return Send(new[]{Key(0,ch,4),Key(0,ch,6)}); }
    public static InputEvidence Enter() { return Send(new[]{Key(0x0D,0,0),Key(0x0D,0,2)}); }
    public static InputEvidence Escape() { return Send(new[]{Key(0x1B,0,0),Key(0x1B,0,2)}); }
    static MessageEvidence Numeric(long h,uint msg,uint timeout) { UIntPtr result; var ok=SendNumeric(new IntPtr(h),msg,UIntPtr.Zero,IntPtr.Zero,3,timeout,out result); return new MessageEvidence {apiSucceeded=ok!=IntPtr.Zero,result=unchecked((long)result.ToUInt64()),win32Error=ok==IntPtr.Zero?Marshal.GetLastWin32Error():0}; }
    public static MessageEvidence ProbeResponse(long h) { return Numeric(h,0,500); }
    public static MessageEvidence CancelClick(long h) { return Numeric(h,0xF5,2000); }
    public static int InputSize() { return Marshal.SizeOf(typeof(INPUT)); }
}
'@
}
function Assert-PickerNativeOwner($picker) {
    Assert (-not $session.App.HasExited -and $session.App.StartTime.ToUniversalTime().Ticks -eq $session.AppStartTicks) 'Owned app process lifetime changed'
    $thread=[NativeUiPickerKeyboard]::Thread([long]$picker.hwnd)
    Assert ($thread.threadId -gt 0 -and $thread.processId -eq $picker.pid -and $picker.pid -eq $session.App.Id -and
        $picker.ownerHwnd -eq $session.App.MainWindowHandle.ToInt64() -and
        [NativeUiEvidence]::GetWindow([IntPtr]$picker.hwnd,4).ToInt64() -eq $picker.ownerHwnd) 'Native picker PID/owner continuity failed'
    return $thread
}
function Get-OwnedPickerCandidates([string]$type) {
    Initialize-PickerKeyboard
    $condition=New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty,$CT::Window)
    $elements=@($window.FindAll($TS::Descendants,$condition))+@($AE::RootElement.FindAll($TS::Children,$condition))
    foreach($element in $elements) {
        $hwnd=Get-UiCurrentProperty $element $AE::NativeWindowHandleProperty ([int])
        if($hwnd -eq 0 -or -not [NativeUiPickerKeyboard]::IsWindowVisible([IntPtr]$hwnd)){continue}
        $candidatePid=Get-UiCurrentProperty $element $AE::ProcessIdProperty ([int])
        $owner=[NativeUiEvidence]::GetWindow([IntPtr]$hwnd,4).ToInt64()
        if($candidatePid -ne $session.App.Id -and $owner -ne $session.App.MainWindowHandle.ToInt64()){continue}
        # Read content metadata only after the window is proven owned.
        $title=Get-UiCurrentProperty $element $AE::NameProperty ([string])
        if($title -notmatch $type){continue}
        $proof=if($candidatePid -eq $session.App.Id){'process-id'}else{'owner-window'}
        [pscustomobject]@{hwnd=[long]$hwnd;pid=[int]$candidatePid;ownerHwnd=$owner;title=$title;runtimeId=[int[]]@(Get-UiRuntimeId $element);ownerVerifiedBy=$proof;element=$element}
    }
}
function Owned-Picker([string]$type) {
    $selected=Wait-Observation {
        Select-NativeUiOwnedPicker @(Get-OwnedPickerCandidates $type) $session.App.Id $session.App.MainWindowHandle.ToInt64() $type
    } 20 'unique owned system file picker'
    $selected | Add-Member -NotePropertyName titlePattern -NotePropertyValue $type
    $selected | Add-Member -NotePropertyName cancelButton -NotePropertyValue $null
    $selected | Add-Member -NotePropertyName filenameHost -NotePropertyValue $null
    $null=Assert-PickerNativeOwner $selected
    [void]$script:ownedKeyboardPickers.Add($selected)
    return $selected
}
function Picker-Identity($picker) {
    return [ordered]@{hwnd=$picker.hwnd;pid=$picker.pid;ownerHwnd=$picker.ownerHwnd;runtimeId=@($picker.runtimeId);title=$picker.title;ownerVerifiedBy=$picker.ownerVerifiedBy}
}
function Assert-PickerContinuity($picker) {
    $null=Assert-PickerNativeOwner $picker
    $fresh=Select-NativeUiOwnedPicker @(Get-OwnedPickerCandidates $picker.titlePattern) $session.App.Id $session.App.MainWindowHandle.ToInt64() $picker.titlePattern
    Assert ($null -ne $fresh -and $fresh.hwnd -eq $picker.hwnd -and $fresh.pid -eq $picker.pid -and
        $fresh.ownerHwnd -eq $picker.ownerHwnd -and $fresh.title -ceq $picker.title -and $fresh.ownerVerifiedBy -ceq $picker.ownerVerifiedBy -and
        ($fresh.runtimeId -join ',') -ceq ($picker.runtimeId -join ',')) 'Owned file picker identity changed before submission'
    return $fresh
}
function Get-PickerReadinessRoot($fresh,$picker,$state) {
    $identity=Get-UiRequiredIdentity $fresh.element $state 'picker-root' 0
    $hwnd=(Get-UiTypedProperty $fresh.element $AE::NativeWindowHandleProperty ([int]) $state 'picker-root' 0 'NativeWindowHandle').value
    if($identity.controlType -cne 'ControlType.Window' -or $hwnd -ne $picker.hwnd -or
        ($identity.runtimeId -join ',') -cne ($picker.runtimeId -join ',')) {
        Set-UiIdentityFailure $state 'picker-root' 0 'ControlType/HWND/RuntimeId' 'identity-changed';throw 'Picker readiness root identity changed'
    }
    return $identity
}
function Get-PickerDiagnosticLiveRoot($picker) {
    # Resolve only the already-proven HWND; never query window text or names.
    return [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$picker.hwnd)
}
function Get-PickerDiagnosticOwnerHwnd([long]$hwnd) {
    return [NativeUiEvidence]::GetWindow([IntPtr]$hwnd,4).ToInt64()
}
function Get-PickerDiagnosticRootSnapshot($picker) {
    $element=Get-PickerDiagnosticLiveRoot $picker
    if($null -eq $element){throw 'Picker diagnostic root unavailable'}
    $state=[pscustomobject]@{expectedProcessId=[int]$picker.pid;readCandidateIndex=-1;candidateIdentities=@();failure=$null}
    $identity=Get-UiRequiredIdentity $element $state 'picker-diagnostic-root' 0
    $hwnd=(Get-UiTypedProperty $element $AE::NativeWindowHandleProperty ([int]) $state 'picker-diagnostic-root' 0 'NativeWindowHandle').value
    $ownerHwnd=Get-PickerDiagnosticOwnerHwnd ([long]$picker.hwnd)
    if($identity.controlType -cne 'ControlType.Window' -or $identity.processId -ne [int]$picker.pid -or
        $hwnd -ne [int]$picker.hwnd -or $ownerHwnd -ne [long]$picker.ownerHwnd -or
        ($identity.runtimeId -join ',') -cne ($picker.runtimeId -join ',')) {
        throw 'Picker diagnostic root identity changed'
    }
    $pickerIdentity=[ordered]@{hwnd=[long]$picker.hwnd;pid=[int]$picker.pid;ownerHwnd=[long]$ownerHwnd;
        runtimeId=@($identity.runtimeId);ownerVerifiedBy=[string]$picker.ownerVerifiedBy}
    return [pscustomobject]@{pickerIdentity=$pickerIdentity;rootIdentity=$identity;element=$element}
}
function Get-PickerDiagnosticTypedProperty($element,$property,[type]$ExpectedType) {
    $value=$null
    try {$value=$element.GetCurrentPropertyValue($property,$true)}
    catch {
        $status=if(Test-ClickStaleException $_.Exception){'stale'}else{'throw'}
        return [pscustomobject]@{status=$status;value=$null;valueLength=$null;valueTruncated=$false}
    }
    if([object]::ReferenceEquals($value,$AE::NotSupported)) {
        return [pscustomobject]@{status='not-supported';value=$null;valueLength=$null;valueTruncated=$false}
    }
    if($null -eq $value) {
        return [pscustomobject]@{status='null';value=$null;valueLength=$null;valueTruncated=$false}
    }
    if(-not $ExpectedType.IsInstanceOfType($value)) {
        return [pscustomobject]@{status='wrong-type';value=$null;valueLength=$null;valueTruncated=$false}
    }
    $text=if($ExpectedType -eq [System.Windows.Automation.ControlType]){[string]$value.ProgrammaticName}else{[string]$value}
    $length=$text.Length;$truncated=$length -gt 96
    if($truncated){$text=$text.Substring(0,96)}
    return [pscustomobject]@{status='supported';value=$text;valueLength=$length;valueTruncated=$truncated}
}
function Get-PickerReadinessDiagnostic($picker) {
    # One post-timeout metadata snapshot; the scan and every summary are capped.
    $controlLimit=256;$candidateRecordLimit=96;$distinctPairLimit=24
    $summary=[ordered]@{
        outcome='scanning';scope='original picker HWND descendants';query='FindAll(Descendants, TrueCondition); provider-exposed UIA tree'
        limits=[ordered]@{controls=$controlLimit;candidateRecords=$candidateRecordLimit;controlTypeReadErrorRecords=32;distinctPairsPerType=$distinctPairLimit;stringCharacters=96}
        originalPickerIdentity=[ordered]@{hwnd=[long]$picker.hwnd;pid=[int]$picker.pid;ownerHwnd=[long]$picker.ownerHwnd;runtimeId=@($picker.runtimeId)}
        before=$null;after=$null;queryTotal=$null;scannedCount=0;truncated=$false
        controlTypeCounts=[ordered]@{};controlTypeReadFailures=0;unclassifiedControlTypeReadErrors=@();unclassifiedControlTypeReadErrorsTruncated=$false;controlTypeDistributionComplete=$false
        candidateTypes=[ordered]@{};candidateRecords=@();candidateRecordsTruncated=$false
    }
    foreach($typeName in @('ControlType.Edit','ControlType.ComboBox','ControlType.Custom')) {
        $summary.candidateTypes[$typeName]=[ordered]@{elementCount=0;elementCountIsPartial=$false;metadataReadFailures=0;records=@();recordsTruncated=$false;
            distinctPairs=@();distinctPairSummaryTruncated=$false;distinctPairSummaryComplete=$false;oversizedPairCount=0;distinctPairLimit=$distinctPairLimit;
            _records=(New-Object Collections.ArrayList);_pairs=(New-Object Collections.ArrayList)}
    }
    $before=Get-PickerDiagnosticRootSnapshot $picker
    $summary.before=[ordered]@{pickerIdentity=$before.pickerIdentity;rootIdentity=$before.rootIdentity}
    $condition=[System.Windows.Automation.Condition]::TrueCondition
    $found=$before.element.FindAll($TS::Descendants,$condition)
    if($null -eq $found){throw 'Picker diagnostic descendants query returned null'}
    # Count the query result without copying/enumerating past the scan cap.
    $total=$found.Count
    if($total -isnot [int] -or $total -lt 0){throw 'Picker diagnostic descendants count was unknown'}
    $summary.queryTotal=$total
    $scanCount=[int][Math]::Min($total,$controlLimit)
    $summary.truncated=$scanCount -lt $total
    $candidateRecords=New-Object Collections.ArrayList
    for($index=0;$index -lt $scanCount;$index++) {
        $element=$found[$index];$summary.scannedCount=$summary.scannedCount+1
        if($null -eq $element) {
            $summary.controlTypeReadFailures=$summary.controlTypeReadFailures+1
            if($summary.unclassifiedControlTypeReadErrors.Count -lt 32){$summary.unclassifiedControlTypeReadErrors+=@([ordered]@{candidateIndex=$index;controlType=[ordered]@{status='null-element';value=$null}})}else{$summary.unclassifiedControlTypeReadErrorsTruncated=$true}
            continue
        }
        $typeRead=Get-PickerDiagnosticTypedProperty $element $AE::ControlTypeProperty ([System.Windows.Automation.ControlType])
        if($typeRead.status -cne 'supported') {
            $summary.controlTypeReadFailures=$summary.controlTypeReadFailures+1
            if($summary.unclassifiedControlTypeReadErrors.Count -lt 32){$summary.unclassifiedControlTypeReadErrors+=@([ordered]@{candidateIndex=$index;controlType=$typeRead})}else{$summary.unclassifiedControlTypeReadErrorsTruncated=$true}
            continue
        }
        $typeName=$typeRead.value
        if(-not $summary.controlTypeCounts.Contains($typeName)){$summary.controlTypeCounts[$typeName]=0}
        $summary.controlTypeCounts[$typeName]=$summary.controlTypeCounts[$typeName]+1
        if(-not $summary.candidateTypes.Contains($typeName)){continue}
        $bucket=$summary.candidateTypes[$typeName];$bucket.elementCount=$bucket.elementCount+1
        $id=Get-PickerDiagnosticTypedProperty $element $AE::AutomationIdProperty ([string])
        $class=Get-PickerDiagnosticTypedProperty $element $AE::ClassNameProperty ([string])
        if($id.status -cne 'supported' -or $class.status -cne 'supported'){$bucket.metadataReadFailures=$bucket.metadataReadFailures+1}
        $record=[ordered]@{candidateIndex=$index;controlType=$typeRead;automationId=$id;className=$class}
        if($candidateRecords.Count -lt $candidateRecordLimit) {
            [void]$candidateRecords.Add([pscustomobject]$record);[void]$bucket._records.Add([pscustomobject]$record)
        } else {
            $summary.candidateRecordsTruncated=$true;$bucket.recordsTruncated=$true
        }
        if($id.status -ceq 'supported' -and $class.status -ceq 'supported') {
            if($id.valueTruncated -or $class.valueTruncated) {
                $bucket.oversizedPairCount=$bucket.oversizedPairCount+1;$bucket.distinctPairSummaryTruncated=$true
            } else {
                $pair=$null
                foreach($known in @($bucket._pairs)) {
                    if($known.automationId -ceq $id.value -and $known.className -ceq $class.value){$pair=$known;break}
                }
                if($null -ne $pair){$pair.count=$pair.count+1}
                elseif($bucket._pairs.Count -lt $distinctPairLimit) {
                    [void]$bucket._pairs.Add([pscustomobject]@{automationId=$id.value;className=$class.value;count=1})
                } else {$bucket.distinctPairSummaryTruncated=$true}
            }
        }
    }
    foreach($typeName in @('ControlType.Edit','ControlType.ComboBox','ControlType.Custom')) {
        $bucket=$summary.candidateTypes[$typeName]
        $bucket.records=$bucket._records.ToArray();$bucket.distinctPairs=$bucket._pairs.ToArray()
        $bucket.Remove('_records');$bucket.Remove('_pairs')
    }
    $summary.candidateRecords=$candidateRecords.ToArray()
    $summary.controlTypeDistributionComplete=(-not $summary.truncated -and $summary.controlTypeReadFailures -eq 0)
    $readErrors=$summary.controlTypeReadFailures -gt 0
    foreach($typeName in @('ControlType.Edit','ControlType.ComboBox','ControlType.Custom')) {
        $bucket=$summary.candidateTypes[$typeName]
        $bucket.elementCountIsPartial=($summary.truncated -or $summary.controlTypeReadFailures -gt 0)
        $bucket.distinctPairSummaryComplete=(-not $bucket.elementCountIsPartial -and -not $bucket.distinctPairSummaryTruncated -and $bucket.metadataReadFailures -eq 0)
        if($bucket.metadataReadFailures -gt 0){$readErrors=$true}
    }
    $after=Get-PickerDiagnosticRootSnapshot $picker
    if($before.pickerIdentity.hwnd -ne $after.pickerIdentity.hwnd -or $before.pickerIdentity.pid -ne $after.pickerIdentity.pid -or
        $before.pickerIdentity.ownerHwnd -ne $after.pickerIdentity.ownerHwnd -or
        ($before.pickerIdentity.runtimeId -join ',') -cne ($after.pickerIdentity.runtimeId -join ',') -or
        ($before.rootIdentity.runtimeId -join ',') -cne ($after.rootIdentity.runtimeId -join ',') -or
        $before.rootIdentity.controlType -cne $after.rootIdentity.controlType -or $before.rootIdentity.processId -ne $after.rootIdentity.processId) {
        throw 'Picker diagnostic root changed during bounded scan'
    }
    $summary.after=[ordered]@{pickerIdentity=$after.pickerIdentity;rootIdentity=$after.rootIdentity}
    $summary.outcome=if($readErrors){'read-errors'}elseif($summary.truncated){'truncated'}else{'complete'}
    return $summary
}
function Get-PickerHostMetadata($element,$picker,[switch]$Ancestor) {
    $state=[pscustomobject]@{expectedProcessId=[int]$picker.pid;readCandidateIndex=-1;failure=$null}
    $required=Get-UiRequiredIdentity $element $state 'picker-host' 0
    $id=Get-UiTypedProperty $element $AE::AutomationIdProperty ([string]) $state 'picker-host' 0 'AutomationId' -Metadata:$Ancestor
    $class=Get-UiTypedProperty $element $AE::ClassNameProperty ([string]) $state 'picker-host' 0 'ClassName' -Metadata:$Ancestor
    # DirectUI parents in the save-picker chain (PreviewBackground/Element
    # ancestors of the filename host) are windowless and report
    # NativeWindowHandle as NotSupported. Evidence: picker-final-keyboard
    # save-result.json uiaAncestors. A handle is only proof for windowed
    # ancestors; the picker root itself is verified separately, so the
    # ancestor read is metadata with an explicit status.
    $handleRead=Get-UiTypedProperty $element $AE::NativeWindowHandleProperty ([int]) $state 'picker-host' 0 'NativeWindowHandle' -Metadata:$Ancestor
    return [pscustomobject]@{controlType=$required.controlType;processId=$required.processId;runtimeId=@($required.runtimeId);
        automationId=$id.value;automationIdStatus=$id.status;className=$class.value;classNameStatus=$class.status;
        nativeWindowHandle=$handleRead.value;nativeWindowHandleStatus=$handleRead.status}
}
function Get-PickerHostBooleanMetadata($element) {
    # These are observations, not identity or affirmative input-readiness proof.
    # In particular, UIA's default false must not erase a NotSupported sentinel.
    $metadata=[ordered]@{isEnabled=$null;isOffscreen=$null;isKeyboardFocusable=$null;anomalies=@()}
    foreach($spec in @(@('isEnabled',$AE::IsEnabledProperty),@('isOffscreen',$AE::IsOffscreenProperty),@('isKeyboardFocusable',$AE::IsKeyboardFocusableProperty))) {
        $state=[pscustomobject]@{readCandidateIndex=-1;failure=$null}
        try {$metadata[$spec[0]]=Get-UiTypedProperty $element $spec[1] ([bool]) $state 'picker-host-boolean-metadata' 0 $spec[0] -Metadata}
        catch {
            $status=if($null -ne $state.failure){$state.failure.category}else{'throw'}
            $metadata[$spec[0]]=[pscustomobject]@{supported=$false;status=$status;value=$null}
        }
    }
    if($metadata.isEnabled.supported -and -not $metadata.isEnabled.value){$metadata.anomalies+=@('uia-isEnabled-supported-false')}
    return [pscustomobject]$metadata
}
function Get-PickerFilenameAncestry($field,$picker) {
    $proof=[ordered]@{depthLimit=8;uiaAncestors=@();nativeAncestors=@();uiaRootReached=$false;nativeRootReached=$false;uiaFilenameRole=$false;nativeComboRole=$false}
    $node=$field.element;$seen=@{($field.runtimeId -join ',')=$true}
    for($depth=1;$depth -le 8;$depth++) {
        $node=Get-PickerRawParent $node;Assert ($null -ne $node) 'Filename UIA ancestor chain ended before picker'
        $identity=Get-PickerHostMetadata $node $picker -Ancestor;$key=$identity.runtimeId -join ','
        Assert (-not $seen.ContainsKey($key)) 'Filename UIA ancestor cycle';$seen[$key]=$true
        $proof.uiaAncestors+=@($identity)
        if($identity.classNameStatus -ceq 'supported' -and ($identity.className -cin @('ComboBox','ComboBoxEx32') -or
            ($identity.className -ceq 'AppControlHost' -and $identity.automationIdStatus -ceq 'supported' -and $identity.automationId -ceq 'FileNameControlHost'))){$proof.uiaFilenameRole=$true}
        if($key -ceq ($picker.runtimeId -join ',')) {
            Assert ($identity.nativeWindowHandle -eq $picker.hwnd -and $identity.controlType -ceq 'ControlType.Window') 'Filename UIA picker root changed'
            $proof.uiaRootReached=$true;break
        }
    }
    $parent=[NativeUiPickerKeyboard]::Parent([long]$field.nativeWindowHandle);$nativeSeen=@{}
    for($depth=1;$depth -le 8 -and $parent -ne 0;$depth++) {
        Assert (-not $nativeSeen.ContainsKey($parent)) 'Filename native ancestor cycle';$nativeSeen[$parent]=$true
        $thread=[NativeUiPickerKeyboard]::Thread($parent);Assert ($thread.threadId -gt 0 -and $thread.processId -eq $picker.pid) 'Filename native ancestor PID unknown or changed'
        $class=[NativeUiPickerKeyboard]::Class($parent)
        $proof.nativeAncestors+=@([ordered]@{hwnd=$parent;className=$class;processId=$thread.processId;threadId=$thread.threadId;controlId=[NativeUiPickerKeyboard]::GetDlgCtrlID([IntPtr]$parent)})
        if($class -cin @('ComboBox','ComboBoxEx32')){$proof.nativeComboRole=$true}
        if($parent -eq $picker.hwnd){$proof.nativeRootReached=$true;break}
        $parent=[NativeUiPickerKeyboard]::Parent($parent)
    }
    Assert ($proof.uiaRootReached -and $proof.nativeRootReached -and $proof.uiaFilenameRole -and $proof.nativeComboRole) 'Filename combo/role ancestry was not completely proven'
    return $proof
}
function Assert-PickerHostNative($field,$picker) {
    $thread=[NativeUiPickerKeyboard]::Thread([long]$field.nativeWindowHandle)
    Assert ($thread.threadId -gt 0 -and $thread.processId -eq $picker.pid -and
        [NativeUiPickerKeyboard]::IsChild([IntPtr]$picker.hwnd,[IntPtr]$field.nativeWindowHandle) -and
        [NativeUiPickerKeyboard]::Class([long]$field.nativeWindowHandle) -ceq 'Edit') 'Filename native Edit/PID/IsChild proof failed'
    if($null -ne $field.PSObject.Properties['nativeThreadId']){Assert ($thread.threadId -eq $field.nativeThreadId) 'Filename native thread changed'}
    return $thread
}
function Wait-PickerFilenameField($picker,$entry,[DateTime]$SubmissionDeadline,[ValidateRange(1,20000)][int]$TimeoutMilliseconds=5000) {
    # One bounded observation, never a numeric-ID shortlist or a retry tier. A
    # missing/ambiguous/unknown/truncated host observation fails before input.
    $watch=[Diagnostics.Stopwatch]::StartNew()
    $evidence=[ordered]@{outcome='scanning';queryCount=1;controlLimit=256;queryTotal=$null;scannedCount=0;truncated=$false;
        records=@();propertyErrors=@();classificationComplete=$true;editClassCandidateCount=0;uiItemCount=0;uiItemCountComplete=$true;
        suggestedFolderContract='--demo SuggestedFolder=pickerRoot is a hint, not containment; no item Name/Value reads';
        numericHostIdSelectorUsed=$false;sanityObservedHostIds=@('1148','1001');actualHostTriple=$null;ancestry=$null;hostBooleanMetadata=$null;
        inputReadinessGate='ownership/continuity and dual focus; unknown Boolean metadata is not usable/ready proof';elapsedMilliseconds=0;error=$null}
    $entry.filenameReadiness=$evidence
    try {
        Assert ([DateTime]::UtcNow -lt $SubmissionDeadline) 'Picker outer budget expired before host observation'
        $fresh=Assert-PickerContinuity $picker
        $state=[pscustomobject]@{expectedProcessId=[int]$picker.pid;readCandidateIndex=-1;failure=$null}
        $null=Get-PickerReadinessRoot $fresh $picker $state
        $found=$fresh.element.FindAll($TS::Descendants,[System.Windows.Automation.Condition]::TrueCondition)
        Assert ($null -ne $found -and $found.Count -is [int] -and $found.Count -ge 0) 'Picker metadata query unknown'
        $evidence.queryTotal=$found.Count;$limit=[Math]::Min(256,$found.Count);$evidence.truncated=$limit -lt $found.Count
        $hostElements=New-Object Collections.ArrayList;$cancelElements=New-Object Collections.ArrayList
        for($index=0;$index -lt $limit;$index++) {
            $element=$found[$index];Assert ($null -ne $element) 'Picker metadata element unknown'
            $row=[ordered]@{index=$index;controlType=(Get-PickerDiagnosticTypedProperty $element $AE::ControlTypeProperty ([System.Windows.Automation.ControlType]));
                automationId=(Get-PickerDiagnosticTypedProperty $element $AE::AutomationIdProperty ([string]));className=(Get-PickerDiagnosticTypedProperty $element $AE::ClassNameProperty ([string]))}
            $evidence.records+=@($row);$evidence.scannedCount++
            foreach($property in @('controlType','automationId','className')) {
                if($row[$property].status -cne 'supported' -or $row[$property].valueTruncated){$evidence.propertyErrors+=@([ordered]@{index=$index;property=$property;read=$row[$property]})}
            }
            if($row.controlType.status -cne 'supported' -or $row.className.status -cne 'supported' -or $row.controlType.valueTruncated -or $row.className.valueTruncated) {
                $evidence.classificationComplete=$false;$evidence.uiItemCountComplete=$false;continue
            }
            if($row.controlType.value -ceq 'ControlType.ListItem' -and $row.className.value -ceq 'UIItem'){$evidence.uiItemCount++}
            # Complete the triple-only snapshot and exact-one classification
            # before asking the selected host for any additional metadata.
            if($row.className.value -ceq 'Edit'){[void]$hostElements.Add($element)}
            if($row.controlType.value -cin @('ControlType.Pane','ControlType.Button') -and $row.className.value -ceq 'Button' -and $row.automationId.status -ceq 'supported' -and $row.automationId.value -ceq '2'){[void]$cancelElements.Add($element)}
        }
        $evidence.editClassCandidateCount=$hostElements.Count
        Assert (-not $evidence.truncated -and $evidence.classificationComplete) 'Picker host uniqueness unknown because metadata is incomplete'
        Assert ($cancelElements.Count -eq 1) 'Picker cancel Button not unique in observed metadata'
        $picker.cancelButton=Get-PickerHostMetadata $cancelElements[0] $picker
        Assert-PickerCancelButton $picker $picker.cancelButton
        Assert ($hostElements.Count -eq 1) ('Expected exactly one filename host (count='+$hostElements.Count+').')
        $metadata=Get-PickerHostMetadata $hostElements[0] $picker
        $metadata|Add-Member -NotePropertyName element -NotePropertyValue $hostElements[0]
        $field=Select-NativeUiFilenameField @($metadata)
        $thread=Assert-PickerHostNative $field $picker
        $field|Add-Member -NotePropertyName nativeThreadId -NotePropertyValue $thread.threadId
        $evidence.ancestry=Get-PickerFilenameAncestry $field $picker
        $evidence.actualHostTriple=[ordered]@{controlType=$field.controlType;automationId=$field.automationId;className=$field.className;
            matchesHistoricalSanityId=($field.automationId -cin $evidence.sanityObservedHostIds);nativeControlId=[NativeUiPickerKeyboard]::GetDlgCtrlID([IntPtr]$field.nativeWindowHandle)}
        # Read Booleans only for the uniquely identified, native/rooted host.
        # Unknown remains null plus explicit status, never UIA default false.
        $booleans=Get-PickerHostBooleanMetadata $field.element;$evidence.hostBooleanMetadata=$booleans
        $field|Add-Member -NotePropertyName booleanMetadata -NotePropertyValue $booleans
        foreach($name in @('isEnabled','isOffscreen','isKeyboardFocusable')){$field|Add-Member -NotePropertyName $name -NotePropertyValue $booleans.$name.value}
        $entry.fieldIdentity=[ordered]@{controlType=$field.controlType;automationId=$field.automationId;className=$field.className;runtimeId=@($field.runtimeId);
            nativeWindowHandle=$field.nativeWindowHandle;nativeThreadId=$field.nativeThreadId;processId=$field.processId;
            isEnabled=$field.isEnabled;isOffscreen=$field.isOffscreen;isKeyboardFocusable=$field.isKeyboardFocusable;booleanMetadata=$booleans}
        Assert (-not ($booleans.isOffscreen.supported -and $booleans.isOffscreen.value)) 'Filename host is explicitly offscreen.'
        # Neither unknown nor false focusability/enabled metadata permits input:
        # the unchanged dual focus and continuity checks remain mandatory.
        $null=Assert-PickerContinuity $picker
        $current=Get-PickerHostMetadata $field.element $picker
        Assert (($current.runtimeId -join ',') -ceq ($field.runtimeId -join ',') -and $current.nativeWindowHandle -eq $field.nativeWindowHandle -and
            $current.controlType -ceq $field.controlType -and $current.automationId -ceq $field.automationId -and $current.className -ceq $field.className) 'Filename host changed during observation'
        Assert ($watch.ElapsedMilliseconds -lt $TimeoutMilliseconds -and [DateTime]::UtcNow -lt $SubmissionDeadline) 'Picker host observation exceeded budget'
        $picker.filenameHost=$field;$evidence.outcome='ready';return $field
    } catch {$evidence.outcome='rejected';$evidence.error=$_.Exception.Message;throw}
    finally {$watch.Stop();$evidence.elapsedMilliseconds=$watch.ElapsedMilliseconds}
}
function Get-PickerForegroundThreadProcess([long]$hwnd) {
    # Failure-only native metadata; no process lookup, window enumeration or text.
    [uint32]$processId=0
    $threadId=[NativeUiPickerForegroundMetadata]::GetWindowThreadProcessId([IntPtr]$hwnd,[ref]$processId)
    $lastError=if($threadId -eq 0){[Runtime.InteropServices.Marshal]::GetLastWin32Error()}else{$null}
    return [pscustomobject]@{threadId=$threadId;processId=$processId;lastWin32Error=$lastError}
}
function Get-PickerForegroundNativeMetadata($hwnd) {
    $result=[ordered]@{hwnd=$hwnd;lifetime='unknown-possible-handle-reuse';
        isWindow=[ordered]@{status='unknown-hwnd';value=$null};threadProcess=[ordered]@{status='unknown-hwnd';threadId=$null;processId=$null;lastWin32Error=$null};
        ownerHwnd=[ordered]@{status='unknown-hwnd';value=$null}}
    if($null -eq $hwnd){return $result}
    # These are separate, later observations. IsWindow does not pin a handle's
    # lifetime; retain raw native results even when IsWindow returned false.
    try {$result.isWindow=[ordered]@{status='observed';value=[NativeUiEvidence]::IsWindow([IntPtr][long]$hwnd)}}
    catch {$result.isWindow=[ordered]@{status='unknown-throw';value=$null;exceptionType=$_.Exception.GetType().Name}}
    try {
        $ids=Get-PickerForegroundThreadProcess ([long]$hwnd)
        $result.threadProcess=[ordered]@{status=$(if($ids.threadId -eq 0 -or $ids.processId -eq 0){'unknown-zero-result'}else{'observed'});
            threadId=$ids.threadId;processId=$ids.processId;lastWin32Error=$ids.lastWin32Error}
    } catch {$result.threadProcess=[ordered]@{status='unknown-throw';threadId=$null;processId=$null;lastWin32Error=$null;exceptionType=$_.Exception.GetType().Name}}
    try {
        $owner=Get-PickerDiagnosticOwnerHwnd ([long]$hwnd)
        # GetWindow(GW_OWNER) returning zero cannot distinguish no owner from
        # an unavailable/destroyed window. Never label it a proven absent owner.
        $result.ownerHwnd=[ordered]@{status=$(if($owner -eq 0){'unknown-zero-owner-or-unavailable'}else{'observed'});value=$owner}
    } catch {$result.ownerHwnd=[ordered]@{status='unknown-throw';value=$null;exceptionType=$_.Exception.GetType().Name}}
    return $result
}
function Get-PickerForegroundRootMetadata($element,$expected) {
    $snapshot=[ordered]@{expected=$expected;hwnd=$null;processId=$null;controlType=$null;runtimeId=$null;
        comparison='unknown';matches=[ordered]@{hwnd=$null;processId=$null;controlType=$null;runtimeId=$null};runtimeIdLimit=64}
    $state=[pscustomobject]@{readCandidateIndex=-1;failure=$null}
    foreach($spec in @(@('hwnd',$AE::NativeWindowHandleProperty,[int]),@('processId',$AE::ProcessIdProperty,[int]),
        @('controlType',$AE::ControlTypeProperty,[System.Windows.Automation.ControlType]))) {
        $field=$spec[0];$state.failure=$null
        if($null -eq $element){$snapshot[$field]=[ordered]@{status='unknown-null-element';value=$null};continue}
        try {
            $value=(Get-UiTypedProperty $element $spec[1] $spec[2] $state 'foreground-diagnostic-root' 0 $field).value
            if($field -ceq 'controlType'){$value=$value.ProgrammaticName}
            $snapshot[$field]=[ordered]@{status='observed';value=$value}
        } catch {
            $category=if($null -ne $state.failure){$state.failure.category}elseif(Test-ClickStaleException $_.Exception){'stale'}else{'throw'}
            $snapshot[$field]=[ordered]@{status=('unknown-'+$category);value=$null;exceptionType=$_.Exception.GetType().Name}
        }
    }
    $snapshot.runtimeId=[ordered]@{status='unknown-null-element';value=$null;length=$null}
    if($null -ne $element) {
        try {
            $runtime=$element.GetRuntimeId()
            $status=if($null -eq $runtime){'unknown-null'}elseif($runtime -isnot [int[]]){'unknown-wrong-type'}elseif($runtime.Length -eq 0){'unknown-empty'}elseif($runtime.Length -gt 64){'unknown-over-limit'}else{'observed'}
            $snapshot.runtimeId=[ordered]@{status=$status;value=$null;length=$(if($runtime -is [int[]]){$runtime.Length}else{$null})}
            if($status -ceq 'observed'){$snapshot.runtimeId.value=@($runtime)}
        } catch {
            $category=if(Test-ClickStaleException $_.Exception){'stale'}else{'throw'}
            $snapshot.runtimeId=[ordered]@{status=('unknown-'+$category);value=$null;length=$null;exceptionType=$_.Exception.GetType().Name}
        }
    }
    foreach($field in @('hwnd','processId','controlType','runtimeId')) {
        if($snapshot[$field].status -cne 'observed' -or $null -eq $expected.$field){continue}
        $snapshot.matches[$field]=if($field -ceq 'runtimeId'){($snapshot[$field].value -join ',') -ceq ($expected.$field -join ',')}else{$snapshot[$field].value -ceq $expected.$field}
    }
    $matches=@($snapshot.matches.Values)
    if($matches -contains $false){$snapshot.comparison='metadata-mismatch-change-or-reuse-unknown'}
    elseif($matches -notcontains $null){$snapshot.comparison='metadata-match-not-continuity-proof'}
    return $snapshot
}
function Get-PickerForegroundFailureDiagnostic($picker,[long]$ForegroundHwnd) {
    # Fixed work: three supplied HWNDs, two roots, four typed fields per root.
    # No polling/retry/tree enumeration. UIA provider call latency is not bounded.
    # All properties below are post-assertion, non-atomic observations, NOT a
    # reconstruction of the failed foreground instant or an explanation of it.
    $watch=[Diagnostics.Stopwatch]::StartNew()
    $diagnostic=[ordered]@{sampling='post-assertion-non-atomic';startedUtc=[DateTime]::UtcNow.ToString('o');elapsedMilliseconds=$null;
        limits=[ordered]@{nativeHandles=3;uiaRoots=2;uiaFieldsPerRoot=4;runtimeIdIntegers=64};
        appMainHwnd=[ordered]@{status='unknown';value=$null};appProcessId=[ordered]@{status='unknown';value=$null};
        native=[ordered]@{};pickerRoot=$null;appMainRoot=$null;pickerRootResolutionError=$null;nativeInteropError=$null}
    # Initialize once per diagnostic attempt, never retry a failed initialization
    # for each handle. A missing interop type remains unknown in the PID/TID fields.
    try {
        if(-not ('NativeUiPickerForegroundMetadata' -as [type])) {
            Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class NativeUiPickerForegroundMetadata {
    [DllImport("user32.dll", SetLastError = true)] public static extern uint GetWindowThreadProcessId(IntPtr hwnd, out uint processId);
}
'@
        }
    } catch {$diagnostic.nativeInteropError=[ordered]@{status='unknown-throw';exceptionType=$_.Exception.GetType().Name}}
    try {$diagnostic.appMainHwnd=[ordered]@{status='observed';value=$session.App.MainWindowHandle.ToInt64()}}
    catch {$diagnostic.appMainHwnd=[ordered]@{status='unknown-throw';value=$null;exceptionType=$_.Exception.GetType().Name}}
    try {
        $appProcessId=$session.App.Id
        if($appProcessId -isnot [int] -or $appProcessId -le 0){throw 'App process metadata unavailable'}
        $diagnostic.appProcessId=[ordered]@{status='observed';value=$appProcessId}
    } catch {$diagnostic.appProcessId=[ordered]@{status='unknown-throw';value=$null;exceptionType=$_.Exception.GetType().Name}}
    $diagnostic.native.foreground=Get-PickerForegroundNativeMetadata $ForegroundHwnd
    $diagnostic.native.picker=Get-PickerForegroundNativeMetadata ([long]$picker.hwnd)
    $diagnostic.native.appMain=Get-PickerForegroundNativeMetadata $diagnostic.appMainHwnd.value
    $pickerRoot=$null
    try {$pickerRoot=Get-PickerDiagnosticLiveRoot $picker}
    catch {$diagnostic.pickerRootResolutionError=[ordered]@{status='unknown-throw';exceptionType=$_.Exception.GetType().Name}}
    $expectedPicker=[ordered]@{hwnd=[long]$picker.hwnd;processId=[int]$picker.pid;controlType='ControlType.Window';runtimeId=@($picker.runtimeId)}
    $diagnostic.pickerRoot=Get-PickerForegroundRootMetadata $pickerRoot $expectedPicker
    # The main root has no previously captured RuntimeId here; its comparison
    # stays unknown for that baseline even if HWND/PID/ControlType match.
    $expectedMain=[ordered]@{hwnd=$diagnostic.appMainHwnd.value;processId=$diagnostic.appProcessId.value;controlType='ControlType.Window';runtimeId=$null}
    $diagnostic.appMainRoot=Get-PickerForegroundRootMetadata $window $expectedMain
    $watch.Stop();$diagnostic.elapsedMilliseconds=$watch.ElapsedMilliseconds
    return $diagnostic
}
function Get-PickerRawParent($element) { return [System.Windows.Automation.TreeWalker]::RawViewWalker.GetParent($element) }
function Get-PickerFocusedElement { return $AE::FocusedElement }
function Get-PickerElementFromHandle([long]$hwnd) { return $AE::FromHandle([IntPtr]$hwnd) }
function Get-PickerFocusObservation($picker,$field) {
    $result=[ordered]@{identity=$null;relation='unknown';relationVerified=$false;ancestors=@();error=$null}
    try {
        Assert ([NativeUiEvidence]::GetForegroundWindow() -eq [IntPtr]$picker.hwnd) 'UIA focus read withheld: picker not foreground'
        $focus=Get-PickerFocusedElement;Assert ($null -ne $focus) 'FocusedElement unavailable'
        $identity=Get-PickerHostMetadata $focus $picker -Ancestor;$result.identity=$identity
        if(($identity.runtimeId -join ',') -ceq ($field.runtimeId -join ',')){$result.relation='same-runtime-id';$result.relationVerified=$true}
        elseif($identity.nativeWindowHandle -eq $field.nativeWindowHandle -and $identity.classNameStatus -ceq 'supported' -and $identity.className -ceq 'Edit'){$result.relation='same-native-edit-host';$result.relationVerified=$true}
        elseif($identity.nativeWindowHandle -ne 0 -and $identity.classNameStatus -ceq 'supported' -and
            $identity.className -cin @('ComboBox','ComboBoxEx32','AppControlHost') -and
            [NativeUiPickerKeyboard]::IsChild([IntPtr]$identity.nativeWindowHandle,[IntPtr]$field.nativeWindowHandle)) {
            $result.relation='native-combo-or-host-ancestor';$result.relationVerified=$true
        } else {
            $node=$focus;$seen=@{($identity.runtimeId -join ',')=$true}
            for($depth=1;$depth -le 8;$depth++) {
                $node=Get-PickerRawParent $node;if($null -eq $node){break}
                $parent=Get-PickerHostMetadata $node $picker -Ancestor;$key=$parent.runtimeId -join ','
                Assert (-not $seen.ContainsKey($key)) 'Focused UIA ancestor cycle';$seen[$key]=$true;$result.ancestors+=@($parent)
                if($key -ceq ($field.runtimeId -join ',') -or ($parent.nativeWindowHandle -eq $field.nativeWindowHandle -and $parent.classNameStatus -ceq 'supported' -and $parent.className -ceq 'Edit')) {
                    $result.relation='descendant-of-edit-host';$result.relationVerified=$true;break
                }
                if($key -ceq ($picker.runtimeId -join ',')){break}
            }
        }
    } catch {$result.error=$_.Exception.Message}
    return $result
}
function Test-PickerDualFocus($picker,$field) {
    $watch=[Diagnostics.Stopwatch]::StartNew()
    $proof=[ordered]@{hostObservation=[ordered]@{nativeWindowHandle=$field.nativeWindowHandle;runtimeId=@($field.runtimeId);booleanMetadata=$field.booleanMetadata};
        foregroundBefore=$null;uiaBefore=$null;native=$null;uiaAfter=$null;foregroundAfter=$null;verified=$false;reasons=@();elapsedMilliseconds=0}
    try {
        $null=Assert-PickerContinuity $picker;$thread=Assert-PickerHostNative $field $picker
        $current=Get-PickerHostMetadata $field.element $picker
        Assert (($current.runtimeId -join ',') -ceq ($field.runtimeId -join ',') -and $current.nativeWindowHandle -eq $field.nativeWindowHandle -and
            $current.controlType -ceq $field.controlType -and $current.automationId -ceq $field.automationId -and $current.className -ceq $field.className) 'Filename host UIA continuity failed'
        $proof.foregroundBefore=[NativeUiEvidence]::GetForegroundWindow().ToInt64()
        $proof.uiaBefore=Get-PickerFocusObservation $picker $field
        $proof.native=[NativeUiPickerKeyboard]::Focus($thread.threadId)
        $proof.uiaAfter=Get-PickerFocusObservation $picker $field
        $proof.foregroundAfter=[NativeUiEvidence]::GetForegroundWindow().ToInt64()
        $null=Assert-PickerContinuity $picker
        Assert ($proof.foregroundBefore -eq $picker.hwnd -and $proof.foregroundAfter -eq $picker.hwnd) 'Foreground changed during dual focus proof'
        Assert ($proof.uiaBefore.relationVerified -is [bool] -and $proof.uiaBefore.relationVerified -and
            $proof.uiaAfter.relationVerified -is [bool] -and $proof.uiaAfter.relationVerified) 'UIA focused-element relation not proven'
        Assert (($proof.uiaBefore.identity.runtimeId -join ',') -ceq ($proof.uiaAfter.identity.runtimeId -join ',') -and
            $proof.uiaBefore.identity.nativeWindowHandle -eq $proof.uiaAfter.identity.nativeWindowHandle) 'UIA focus changed between snapshots'
        Assert ($proof.native.attachAttempted -and $proof.native.attached -and $proof.native.snapshotSucceeded -and $proof.native.detached -and
            $proof.native.hwndFocus -eq $field.nativeWindowHandle) 'Attached native focus/snapshot/detach proof failed'
        $proof.verified=$true
    } catch {$proof.reasons+=@($_.Exception.Message)}
    finally {$watch.Stop();$proof.elapsedMilliseconds=$watch.ElapsedMilliseconds}
    return $proof
}
function Assert-PickerInputFocus($picker,$field) {
    $null=Assert-PickerNativeOwner $picker;$null=Assert-PickerHostNative $field $picker
    Assert ([NativeUiEvidence]::GetForegroundWindow() -eq [IntPtr]$picker.hwnd -and
        [NativeUiPickerKeyboard]::QuickFocus($field.nativeThreadId) -eq $field.nativeWindowHandle) 'Keyboard input withheld: foreground/native focus drift'
}
function Assert-PickerInputCount($inputResult,[int]$expected) {
    Assert ($null -ne $inputResult -and $inputResult.requested -eq $expected -and $inputResult.inserted -eq $expected) 'SendInput event count incomplete; no input retry allowed'
}
function Test-PickerDeparture($exists,$visible) {
    Assert ($exists -is [bool] -and $visible -is [bool]) 'Picker existence/visibility unknown'
    return (-not $exists -or -not $visible)
}
function Get-PickerWindowState($picker) {
    $exists=[NativeUiEvidence]::IsWindow([IntPtr]$picker.hwnd)
    $visible=[NativeUiPickerKeyboard]::IsWindowVisible([IntPtr]$picker.hwnd)
    if($exists){$null=Assert-PickerNativeOwner $picker}
    return [ordered]@{exists=$exists;visible=$visible;departed=(Test-PickerDeparture $exists $visible);foregroundHwnd=[NativeUiEvidence]::GetForegroundWindow().ToInt64()}
}
function Get-PickerUnexpectedModal($picker) {
    $foreground=[NativeUiEvidence]::GetForegroundWindow().ToInt64()
    if($foreground -eq $picker.hwnd -or $foreground -eq $session.App.MainWindowHandle.ToInt64()){return $null}
    Assert ($foreground -ne 0) 'Foreground window unknown while observing picker'
    $thread=[NativeUiPickerKeyboard]::Thread($foreground)
    Assert ($thread.threadId -gt 0 -and $thread.processId -gt 0) 'Foreground native PID unknown'
    $owner=[NativeUiEvidence]::GetWindow([IntPtr]$foreground,4).ToInt64()
    if($thread.processId -ne $picker.pid -or $owner -notin @($picker.hwnd,$picker.ownerHwnd)){throw 'Foreign or unproven foreground window interrupted picker'}
    $element=Get-PickerElementFromHandle $foreground;$identity=Get-PickerHostMetadata $element $picker -Ancestor
    Assert ($identity.nativeWindowHandle -eq $foreground -and $identity.controlType -ceq 'ControlType.Window') 'Unexpected owned modal identity unknown'
    return [ordered]@{hwnd=$foreground;pid=$thread.processId;ownerHwnd=$owner;runtimeId=@($identity.runtimeId);className=$identity.className}
}
function Assert-PickerCancelButton($picker,$button) {
    # Modern native Button peers can expose UIA Pane; native identity below is
    # the mandatory anchor, not UIA ControlType or the numeric ID alone.
    Assert ($null -ne $button -and $button.controlType -cin @('ControlType.Pane','ControlType.Button') -and $button.className -ceq 'Button' -and
        $button.automationId -ceq '2' -and $button.nativeWindowHandle -ne 0) 'Cancel Button UIA identity unknown'
    $thread=[NativeUiPickerKeyboard]::Thread([long]$button.nativeWindowHandle)
    Assert ($thread.threadId -gt 0 -and $thread.processId -eq $picker.pid -and
        [NativeUiPickerKeyboard]::IsChild([IntPtr]$picker.hwnd,[IntPtr]$button.nativeWindowHandle) -and
        [NativeUiPickerKeyboard]::Class([long]$button.nativeWindowHandle) -ceq 'Button' -and
        [NativeUiPickerKeyboard]::GetDlgCtrlID([IntPtr]$button.nativeWindowHandle) -eq 2) 'Cancel Button native ownership/class/control ID proof failed'
}
function Get-PickerResponseMetadata($picker) {
    $state=Get-PickerWindowState $picker
    $result=[ordered]@{state=$state;enabled=$null;hung=$null;wmNull=$null;nativeFocus=$null;error=$null}
    try {if($state.exists){
        $thread=Assert-PickerNativeOwner $picker
        $result.enabled=[NativeUiPickerKeyboard]::IsWindowEnabled([IntPtr]$picker.hwnd)
        $result.hung=[NativeUiPickerKeyboard]::IsHungAppWindow([IntPtr]$picker.hwnd)
        $result.wmNull=[NativeUiPickerKeyboard]::ProbeResponse([long]$picker.hwnd)
        $result.nativeFocus=[NativeUiPickerKeyboard]::Focus($thread.threadId)
    }} catch {$result.error=$_.Exception.Message}
    return $result
}
function Cancel-OwnedPicker($picker) {
    $key=([string]$picker.hwnd)+'/'+$picker.pid+'/'+($picker.runtimeId -join ',')
    if($script:pickerCancelCache.ContainsKey($key)){return $script:pickerCancelCache[$key]}
    $watch=[Diagnostics.Stopwatch]::StartNew()
    $result=[ordered]@{picker=(Picker-Identity $picker);escapeAttempted=$false;escape=$null;escapeWaitMilliseconds=8000;escapeClosed=$false;
        cancelBmClickAttempted=$false;cancelBmClick=$null;before=$null;afterEscape=$null;afterBmClick=$null;unexpectedModal=$null;closed=$false;error=$null;elapsedMilliseconds=0}
    # Cache before any action. Cleanup must not send a second Escape even if the
    # first attempt throws after partial SendInput or a diagnostic error.
    $script:pickerCancelCache[$key]=$result
    try {
        if((Get-PickerWindowState $picker).departed){$result.closed=$true;return $result}
        $null=Assert-PickerContinuity $picker;$result.before=Get-PickerResponseMetadata $picker
        $modal=Get-PickerUnexpectedModal $picker;$result.unexpectedModal=$modal
        $target=if($null -ne $modal){[long]$modal.hwnd}else{[long]$picker.hwnd}
        [void][NativeUiEvidence]::SetForegroundWindow([IntPtr]$target)
        Assert ([NativeUiEvidence]::GetForegroundWindow().ToInt64() -eq $target) 'Escape withheld: owned target not foreground'
        $null=Assert-PickerContinuity $picker
        if($null -ne $modal){
            $current=Get-PickerUnexpectedModal $picker
            Assert ($null -ne $current -and $current.hwnd -eq $modal.hwnd -and ($current.runtimeId -join ',') -ceq ($modal.runtimeId -join ',')) 'Escape modal continuity changed'
        }
        $result.escapeAttempted=$true;$escapeClock=[Diagnostics.Stopwatch]::StartNew()
        $result.escape=[NativeUiPickerKeyboard]::Escape();Assert-PickerInputCount $result.escape 2
        while($escapeClock.ElapsedMilliseconds -lt 8000) {
            if((Get-PickerWindowState $picker).departed){$result.closed=$true;$result.escapeClosed=$true;break}
            if($null -ne $modal -and -not [NativeUiPickerKeyboard]::IsWindowVisible([IntPtr]$target)){break}
            Start-Sleep -Milliseconds 100
        }
        $result.afterEscape=Get-PickerResponseMetadata $picker
        if(-not $result.closed) {
            $null=Assert-PickerContinuity $picker
            Assert-PickerCancelButton $picker $picker.cancelButton
            # A cached HWND alone is insufficient: verify its current UIA runtime
            # identity as well as the native control ID before cancellation only.
            $live=Get-PickerElementFromHandle ([long]$picker.cancelButton.nativeWindowHandle)
            $current=Get-PickerHostMetadata $live $picker
            Assert (($current.runtimeId -join ',') -ceq ($picker.cancelButton.runtimeId -join ',')) 'Cancel Button runtime changed'
            Assert-PickerCancelButton $picker $current
            $result.cancelBmClickAttempted=$true
            $result.cancelBmClick=[NativeUiPickerKeyboard]::CancelClick([long]$current.nativeWindowHandle)
            Assert ($result.cancelBmClick.apiSucceeded) 'Bounded cancel BM_CLICK failed'
            $closeClock=[Diagnostics.Stopwatch]::StartNew()
            while($closeClock.ElapsedMilliseconds -lt 5000) {
                if((Get-PickerWindowState $picker).departed){$result.closed=$true;break};Start-Sleep -Milliseconds 100
            }
            $result.afterBmClick=Get-PickerResponseMetadata $picker
            Assert ($result.closed) 'Owned picker cancellation did not hide/close picker'
        }
    } catch {$result.error=$_.Exception.Message}
    finally {$watch.Stop();$result.elapsedMilliseconds=$watch.ElapsedMilliseconds}
    return $result
}
function Get-PickerImportEventCount {
    $directory=Join-Path (Split-Path -Parent $session.Executable) 'logs';$count=0
    if(Test-Path -LiteralPath $directory) {
        $files=@(Get-ChildItem -LiteralPath $directory -File -Filter 'native-*.log')
        Assert ($files.Count -le 64) 'Import log observation exceeded file bound'
        foreach($file in $files) {
            Assert ($file.Length -le 4MB -and ($file.Attributes -band [IO.FileAttributes]::ReparsePoint) -eq 0) 'Import log observation not ordinary/bounded'
            foreach($line in [IO.File]::ReadAllLines($file.FullName)){if($line -match ' offline_json_imported OK$'){$count++}}
        }
    }
    return $count
}
function Assert-PickerTargetPath([string]$path) {
    $target=[IO.Path]::GetFullPath($path);$name=[IO.Path]::GetFileName($target)
    Assert ([IO.Path]::IsPathRooted($path) -and -not [string]::IsNullOrWhiteSpace($name) -and
        $name.IndexOfAny([char[]]@('\','/',':')) -lt 0 -and $name -notmatch '[\x00-\x1f]' -and
        [StringComparer]::OrdinalIgnoreCase.Equals([IO.Path]::GetDirectoryName($target),[IO.Path]::GetFullPath($pickerRoot).TrimEnd('\'))) 'Picker target is not a pure filename in exact pickerRoot'
    for($ancestor=[IO.Path]::GetDirectoryName($target);$ancestor;$ancestor=[IO.Path]::GetDirectoryName($ancestor)) {
        $attributes=[IO.File]::GetAttributes($ancestor)
        Assert (($attributes -band [IO.FileAttributes]::Directory) -ne 0 -and ($attributes -band [IO.FileAttributes]::ReparsePoint) -eq 0) 'Picker target ancestor not ordinary'
    }
    return $target
}
function Get-PickerSemanticCompletion([string]$Operation,[string]$path,[int]$ImportEventBaseline) {
    if($Operation -ceq 'Open') {
        Assert ($ImportEventBaseline -ge 0) 'Open import event baseline unavailable'
        $count=Get-PickerImportEventCount
        $conversations=(All (ById $window 'ConversationList') $CT::ListItem).Count
        $statusReady=(Text 'TaskStatus') -match '1,?104'
        if($count -gt $ImportEventBaseline -and $conversations -eq @($fixture.conversations).Count -and $statusReady) {
            return [ordered]@{operation='Open';importEventsBefore=$ImportEventBaseline;importEventsAfter=$count;conversations=$conversations;taskStatusReady=$true}
        }
        return $null
    }
    $target=Assert-PickerTargetPath $path
    if(-not (Test-Path -LiteralPath $target)){return $null}
    $file=Get-Item -LiteralPath $target -Force
    Assert (-not $file.PSIsContainer -and ($file.Attributes -band [IO.FileAttributes]::ReparsePoint) -eq 0) 'Saved target is not an ordinary file'
    $bytes=[IO.File]::ReadAllBytes($target)
    if($bytes.Length -eq 0){return $null}
    $sha=[Security.Cryptography.SHA256]::Create()
    try {$hash=[BitConverter]::ToString($sha.ComputeHash($bytes)).Replace('-','')}finally{$sha.Dispose()}
    return [ordered]@{operation='Save';path=$target;bytes=$bytes.Length;sha256=$hash;ordinaryFile=$true}
}
function Wait-PickerKeyboardCompletion($picker,$entry,$SubmissionClock,[DateTime]$OuterDeadline,[string]$Operation,[string]$path,[int]$ImportEventBaseline) {
    # Normative final probe specification: departure AND semantic completion
    # share this one monotonic 12-second Enter budget. The 20-second caller cap
    # is not a second allowance, and no mechanism/Enter is retried on timeout.
    $entry.completion=[ordered]@{sharedBudgetMilliseconds=12000;outerBudgetMilliseconds=20000;observations=0;lastWindow=$null;departureAtMilliseconds=$null;semanticAtMilliseconds=$null;semantic=$null;unexpectedModal=$null;elapsedMilliseconds=0}
    try {
        while($SubmissionClock.ElapsedMilliseconds -lt 12000 -and [DateTime]::UtcNow -lt $OuterDeadline) {
            $state=Get-PickerWindowState $picker;$entry.completion.lastWindow=$state;$entry.completion.observations++
            $modal=Get-PickerUnexpectedModal $picker;$entry.completion.unexpectedModal=$modal
            Assert ($null -eq $modal) 'Unexpected owned modal/overwrite confirmation interrupted picker submission'
            if($state.departed -and $null -eq $entry.completion.departureAtMilliseconds){$entry.completion.departureAtMilliseconds=$SubmissionClock.ElapsedMilliseconds}
            $semantic=Get-PickerSemanticCompletion $Operation $path $ImportEventBaseline
            if($null -ne $semantic -and $null -eq $entry.completion.semanticAtMilliseconds){$entry.completion.semanticAtMilliseconds=$SubmissionClock.ElapsedMilliseconds}
            if($state.departed -and $null -ne $semantic -and $SubmissionClock.ElapsedMilliseconds -lt 12000 -and [DateTime]::UtcNow -lt $OuterDeadline) {
                $entry.closed=$true;$entry.closeEvidence=if($state.exists){'original-owned-hwnd-hidden'}else{'original-owned-hwnd-destroyed'}
                $entry.completion.semantic=$semantic;$entry.phase='completed';return
            }
            Start-Sleep -Milliseconds 100
        }
        throw 'Single picker keyboard submission failed departure plus semantic completion within its shared budget; no retry'
    } finally {$entry.completion.elapsedMilliseconds=$SubmissionClock.ElapsedMilliseconds}
}
function Picker-Path($picker,[string]$path,[DateTime]$SubmissionDeadline=[DateTime]::MinValue,[ValidateSet('Open','Save')][string]$Operation='Save',[int]$ImportEventBaseline=-1) {
    if($SubmissionDeadline -eq [DateTime]::MinValue){$SubmissionDeadline=[DateTime]::UtcNow.AddSeconds(20)}
    $entry=[ordered]@{phase='picker-identity';operation=$Operation;targetPath=$path;pureFilename=$null;picker=(Picker-Identity $picker);fieldIdentity=$null;filenameReadiness=$null;foregroundFailure=$null;
        inputMechanism='SendInput Ctrl+A, Unicode basename, one Enter; natural dual-proven focus only';focusBefore=$null;focusAfter=$null;
        ctrlA=$null;characterEvents=(New-Object Collections.ArrayList);charactersSent=0;enter=$null;submissionAttempted=$false;closed=$false;closeEvidence=$null;completion=$null;cancel=$null;error=$null}
    [void]$report.pickerEvidence.Add($entry)
    try {
        Initialize-PickerKeyboard;$entry.targetPath=Assert-PickerTargetPath $path;$entry.pureFilename=[IO.Path]::GetFileName($entry.targetPath)
        if($Operation -ceq 'Open') {
            Assert ($entry.pureFilename -ceq 'ai-ui.synthetic.json' -and $ImportEventBaseline -ge 0) 'Open requires exact fixture basename and import baseline'
        } else {Assert (-not (Test-Path -LiteralPath $entry.targetPath)) 'Refusing preexisting picker save target'}
        $null=Assert-PickerContinuity $picker
        $foregroundWatch=[Diagnostics.Stopwatch]::StartNew()
        $setForegroundReturned=[NativeUiEvidence]::SetForegroundWindow([IntPtr]$picker.hwnd);Start-Sleep -Milliseconds 250
        $foregroundHwnd=[NativeUiEvidence]::GetForegroundWindow();$foregroundWatch.Stop()
        try {Assert ($foregroundHwnd -eq [IntPtr]$picker.hwnd) 'File picker is not foreground'}
        catch {
            $foregroundError=$_
            $entry.foregroundFailure=[ordered]@{foregroundHwnd=$foregroundHwnd.ToInt64();pickerHwnd=[long]$picker.hwnd;
                setForegroundReturned=$setForegroundReturned;attemptElapsedMilliseconds=$foregroundWatch.ElapsedMilliseconds;
                recordedAfterAssertionUtc=[DateTime]::UtcNow.ToString('o');diagnosticAttempted=$true;diagnostic=$null;diagnosticError=$null}
            try {$entry.foregroundFailure.diagnostic=Get-PickerForegroundFailureDiagnostic $picker $foregroundHwnd.ToInt64()}
            catch {$entry.foregroundFailure.diagnosticError=[ordered]@{status='unknown-throw';exceptionType=$_.Exception.GetType().Name}}
            throw $foregroundError
        }
        $entry.phase='filename-host';$field=Wait-PickerFilenameField $picker $entry $SubmissionDeadline
        $entry.focusBefore=Test-PickerDualFocus $picker $field
        Assert ($entry.focusBefore.verified) 'Dual filename focus proof failed; no Ctrl+A/characters/Enter sent'
        Assert ([DateTime]::UtcNow -lt $SubmissionDeadline) 'Picker outer budget expired before keyboard input'
        Assert-PickerInputFocus $picker $field
        $entry.phase='keyboard-basename';$entry.ctrlA=[NativeUiPickerKeyboard]::SelectAll();Assert-PickerInputCount $entry.ctrlA 4
        foreach($character in $entry.pureFilename.ToCharArray()) {
            Assert ([DateTime]::UtcNow -lt $SubmissionDeadline) 'Picker outer budget expired during typing'
            Assert-PickerInputFocus $picker $field
            $event=[NativeUiPickerKeyboard]::Character($character);[void]$entry.characterEvents.Add($event)
            Assert-PickerInputCount $event 2;$entry.charactersSent++
        }
        $entry.focusAfter=Test-PickerDualFocus $picker $field
        Assert ($entry.focusAfter.verified) 'Dual focus drift after typing; Enter withheld'
        Assert ([DateTime]::UtcNow -lt $SubmissionDeadline) 'Picker outer budget expired before Enter'
        Assert-PickerInputFocus $picker $field
        $entry.phase='single-submit';$entry.submissionAttempted=$true;$submissionClock=[Diagnostics.Stopwatch]::StartNew()
        $entry.enter=[NativeUiPickerKeyboard]::Enter();Assert-PickerInputCount $entry.enter 2
        Wait-PickerKeyboardCompletion $picker $entry $submissionClock $SubmissionDeadline $Operation $entry.targetPath $ImportEventBaseline
    } catch {
        $primaryError=$_;$entry.error=$primaryError.Exception.Message
        try {$entry.cancel=Cancel-OwnedPicker $picker}catch{$entry.cancel=[ordered]@{closed=$false;error=$_.Exception.Message}}
        throw $primaryError
    }
}
function Import-FixturePicker {
    $before=Get-PickerImportEventCount
    Click 'ImportJsonButton';$picker=Owned-Picker '打开|Open'
    Picker-Path $picker $fixturePath -Operation Open -ImportEventBaseline $before
}
function Get-SaveModalEvidence {
    # Diagnostics only: native owned windows plus in-app Window descendants,
    # including HWND-less WinUI dialogs. Unsupported/failed modal metadata stays
    # explicitly unknown and is never converted to a false/absent-modal claim.
    $result=[ordered]@{scope='owned-native-windows-and-in-app-window-descendants';mainWindowEnabled=$null;windows=@();errors=(New-Object Collections.ArrayList)}
    try {$result.mainWindowEnabled=Get-UiTypedProperty $window $AE::IsEnabledProperty ([bool]) $null 'save-diagnostic' 0 'IsEnabled' -Metadata}
    catch {[void]$result.errors.Add($_.Exception.Message)}
    $elements=New-Object Collections.ArrayList
    if($null -ne $window){[void]$elements.Add($window)}
    try {
        $condition=New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty,$CT::Window)
        foreach($element in $window.FindAll($TS::Descendants,$condition)){[void]$elements.Add($element)}
    }catch{[void]$result.errors.Add($_.Exception.Message)}
    try {foreach($candidate in @(Get-OwnedPickerCandidates '.*')){[void]$elements.Add($candidate.element)}}
    catch {[void]$result.errors.Add($_.Exception.Message)}
    $seen=@{}
    foreach($element in $elements) {
        $observation=$null
        try {
            $pidValue=Get-UiCurrentProperty $element $AE::ProcessIdProperty ([int])
            $hwnd=Get-UiCurrentProperty $element $AE::NativeWindowHandleProperty ([int])
            $owner=if($hwnd -ne 0){[NativeUiEvidence]::GetWindow([IntPtr]$hwnd,4).ToInt64()}else{[long]0}
            if($pidValue -ne $session.App.Id -and ($hwnd -eq 0 -or $owner -ne $session.App.MainWindowHandle.ToInt64())){continue}
            $runtime=@(Get-UiRuntimeId $element);$key=$runtime -join ','
            if($seen.ContainsKey($key)){continue};$seen[$key]=$true
            $observation=[ordered]@{hwnd=$hwnd;pid=$pidValue;ownerHwnd=$owner;runtimeId=$runtime;ownerVerifiedBy=$(if($pidValue -eq $session.App.Id){'process-id'}else{'owner-window'});title=$null;className=$null;isEnabled=$null;isModal=$null;windowInteractionState=$null;error=$null}
            $result.windows+=@($observation)
            $observation.title=Get-UiCurrentProperty $element $AE::NameProperty ([string])
            $observation.className=Get-UiCurrentProperty $element $AE::ClassNameProperty ([string])
            $observation.isEnabled=Get-UiTypedProperty $element $AE::IsEnabledProperty ([bool]) $null 'save-diagnostic' 0 'IsEnabled' -Metadata
            $observation.isModal=Get-UiTypedProperty $element ([System.Windows.Automation.WindowPattern]::IsModalProperty) ([bool]) $null 'save-diagnostic' 0 'IsModal' -Metadata
            $observation.windowInteractionState=Get-UiTypedProperty $element ([System.Windows.Automation.WindowPattern]::WindowInteractionStateProperty) ([System.Windows.Automation.WindowInteractionState]) $null 'save-diagnostic' 0 'WindowInteractionState' -Metadata
        }catch{
            if($null -ne $observation){$observation.error=$_.Exception.Message}
            [void]$result.errors.Add($_.Exception.Message)
        }
    }
    return $result
}
function Capture-SaveFailureEvidence($original,$entry,$picker) {
    # Snapshot only this run's app/owned picker; never inspect a foreign desktop
    # focus value or search a real Documents/profile directory for a guessed file.
    $entry.exceptionMessage=$original.Exception.Message;$entry.exceptionStack=$original.ScriptStackTrace
    $entry.exceptionLocation=$original.InvocationInfo.PositionMessage
    if($report.pickerEvidence.Count -gt 0) {
        $lastPickerOperation=$report.pickerEvidence[$report.pickerEvidence.Count-1]
        if([StringComparer]::OrdinalIgnoreCase.Equals($lastPickerOperation.targetPath,$entry.targetPath)){$entry.pickerOperationEvidence=$lastPickerOperation}
    }
    $entry.diagnosticErrors=New-Object System.Collections.ArrayList
    $entry.diagnostics=[ordered]@{feedback=$null;status=$null;foreground=$null;focus=$null;ownedWindows=@();modal=$null;path=$null;screenshots=@()}
    try {$entry.diagnostics.feedback=Text 'AiFeedback';$entry.diagnostics.status=Text 'AiStatus'}catch{[void]$entry.diagnosticErrors.Add($_.Exception.Message)}
    try {$entry.diagnostics.modal=Get-SaveModalEvidence}catch{[void]$entry.diagnosticErrors.Add($_.Exception.Message)}
    try {
        $fgHwnd=[NativeUiEvidence]::GetForegroundWindow();$fg=$AE::FromHandle($fgHwnd)
        $fgPid=Get-UiCurrentProperty $fg $AE::ProcessIdProperty ([int]);$fgOwner=[NativeUiEvidence]::GetWindow($fgHwnd,4).ToInt64()
        $owned=$fgPid -eq $session.App.Id -or $fgOwner -eq $session.App.MainWindowHandle.ToInt64()
        $entry.diagnostics.foreground=[ordered]@{hwnd=$fgHwnd.ToInt64();pid=$fgPid;ownerHwnd=$fgOwner;owned=$owned}
        $focus=$AE::FocusedElement;$focusPid=Get-UiCurrentProperty $focus $AE::ProcessIdProperty ([int])
        $entry.diagnostics.focus=[ordered]@{pid=$focusPid;runtimeId=@();automationId=$null;className=$null}
        if($owned -and $focusPid -eq $fgPid){$entry.diagnostics.focus.runtimeId=@(Get-UiRuntimeId $focus);$entry.diagnostics.focus.automationId=Get-UiCurrentProperty $focus $AE::AutomationIdProperty ([string]);$entry.diagnostics.focus.className=Get-UiCurrentProperty $focus $AE::ClassNameProperty ([string])}
        $entry.diagnostics.ownedWindows=@(Get-OwnedPickerCandidates '.*' | ForEach-Object {Picker-Identity $_})
    }catch{[void]$entry.diagnosticErrors.Add($_.Exception.Message)}
    try {
        $entry.diagnostics.path=[ordered]@{target=$entry.targetPath;targetExists=(Test-Path -LiteralPath $entry.targetPath);parentExists=(Test-Path -LiteralPath (Split-Path -Parent $entry.targetPath) -PathType Container);outputFileNames=@(Get-ChildItem -LiteralPath $session.Output -File | Select-Object -First 100 -ExpandProperty Name)}
    }catch{[void]$entry.diagnosticErrors.Add($_.Exception.Message)}
    $stem='save-failure-'+[Guid]::NewGuid().ToString('N')
    try {$shot=Save-NativeUiDiagnosticShot $session (Join-Path $session.Output ($stem+'-app.png')) $session.App.MainWindowHandle;$entry.diagnostics.screenshots+=@($shot)}catch{[void]$entry.diagnosticErrors.Add($_.Exception.Message)}
    if($null -ne $picker) {
        try {$null=Assert-PickerContinuity $picker;$shot=Save-NativeUiDiagnosticShot $session (Join-Path $session.Output ($stem+'-picker.png')) ([IntPtr]$picker.hwnd);$entry.diagnostics.screenshots+=@($shot)}catch{[void]$entry.diagnosticErrors.Add($_.Exception.Message)}
    }
    try {
        $entry.diagnosticPath=Join-Path $session.Output ($stem+'.json')
        [IO.File]::WriteAllText($entry.diagnosticPath,($entry|ConvertTo-Json -Depth 18),(New-Object Text.UTF8Encoding($false)))
    }catch{[void]$entry.diagnosticErrors.Add($_.Exception.Message)}
}
function Configure([int]$protocol,[bool]$allProfiles=$false,[string]$context='1000000') {
    Click 'AiSettingsButton';$dialog=Wait-Observation {Get-UniqueSettingsDialogRoot -RequireProfileForm} 10 'settings dialog with actual profile form'
    if($allProfiles){
        foreach($prefix in @('AiOpenAi','AiAnthropic')) {
            $endpoint=if($prefix -eq 'AiOpenAi'){$ready.openAiBase}else{$ready.anthropicBase}
            Set-Text (ById $dialog ($prefix+'Endpoint')) $endpoint
            Set-Text (ById $dialog ($prefix+'Model')) 'synthetic-model'
            Set-Text (ById $dialog ($prefix+'Key')) 'synthetic-only-not-a-secret'
            Toggle-On (ById $dialog ($prefix+'LoopbackHttp'))
            Set-Text (ById $dialog ($prefix+'ContextBudget')) $context
            Set-Text (ById $dialog ($prefix+'OutputBudget')) '512'
        }
    }
    Select-Combo (ById $dialog 'AiActiveProtocol') $protocol
    $save=ById $dialog 'AiSaveSettingsButton';if(-not $save){$save=@(All $dialog $CT::Button | Where-Object {$_.Current.Name -eq '保存设置'})[0]}
    Invoke-Element $save
    Wait-Observation { @(Get-SettingsDialogCandidates).Count -eq 0 } 15 'settings saved through dialog' | Out-Null
    # The dialog closes in the same logical save action, but UIA property
    # invalidation of the feedback text is a separate frame. Poll instead of a
    # single-frame snapshot read, consistent with every other feedback wait here.
    $feedback = Wait-Observation { $value = Text 'AiFeedback'; if ($value -match '已保存') { $value } else { $null } } 10 'save feedback text'
    Assert ($null -ne $feedback) ('Settings were not saved: '+(Text 'AiFeedback'))
}
function Open-SettingsDialog {
    Click 'AiSettingsButton'
    return Wait-Observation {Get-UniqueSettingsDialogRoot -RequireProfileForm} 10 'actual settings form'
}
function Save-SettingsDialog($dialog) {
    $save=ById $dialog 'AiSaveSettingsButton'
    if(-not $save){$save=@(All $dialog $CT::Button|Where-Object {$_.Current.Name -eq '保存设置'})[0]}
    Show-Element $save;Invoke-Element $save
    Wait-Observation { @(Get-SettingsDialogCandidates).Count -eq 0 } 15 'settings saved through actual dialog' | Out-Null
    $feedback = Wait-Observation { $value = Text 'AiFeedback'; if ($value -match '已保存') { $value } else { $null } } 10 'actual save feedback text'
    Assert ($null -ne $feedback) 'Actual settings save did not complete'
}
function Edit-Value($element) {
    Assert ($null -ne $element) 'Missing editable setting'
    try {$value=$element.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value}
    catch {throw 'Editable setting value unavailable'}
    Assert ($value -is [string]) 'Editable setting value is not a supported string'
    return $value
}
function Selected-ComboNames($element) {
    $pattern=$element.GetCurrentPattern([System.Windows.Automation.SelectionPattern]::Pattern)
    return @($pattern.Current.GetSelection()|ForEach-Object {Name $_})
}
function Choose-CatalogModel($dialog,[string]$prefix,[string]$expected) {
    $combo=ById $dialog ($prefix+'Models');Show-Element $combo;$combo.SetFocus()
    Assert ($AE::FocusedElement.Current.ProcessId -eq $session.App.Id) 'Model combo focus is not owned'
    $expand=$null
    if($combo.TryGetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern,[ref]$expand)){$expand.Expand()}
    else{[System.Windows.Forms.SendKeys]::SendWait('%{DOWN}')}
    $items=@(Wait-Observation {
        # WinUI exposes popup items under more than one UIA traversal branch. Count physical peers by RuntimeId, not names.
        $found=@(All $combo $CT::ListItem|Where-Object {$_.Current.ProcessId -eq $session.App.Id -and -not $_.Current.IsOffscreen -and (Name $_) -in @('synthetic-model','synthetic-model-alternate')} |
            Group-Object -Property {($_.GetRuntimeId() -join ',')} | ForEach-Object {$_.Group[0]})
        if($found.Count -ge 2){return $found}
    } 10 'synthetic fetched model choices')
    $names=@($items|ForEach-Object {Name $_})
    Assert ($names.Count -eq 2 -and @($names|Where-Object {$_ -eq 'synthetic-model'}).Count -eq 1 -and @($names|Where-Object {$_ -eq 'synthetic-model-alternate'}).Count -eq 1) ('Fetched model IDs were lost or not deduplicated: '+($names -join '|')+'; items='+$items.Count+'; names='+$names.Count)
    $choice=@($items|Where-Object {(Name $_) -eq $expected})
    Assert ($choice.Count -eq 1) 'Requested synthetic model is not a returned choice'
    $choice[0].GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
    try{if($expand -and $expand.Current.ExpandCollapseState -ne [System.Windows.Automation.ExpandCollapseState]::Collapsed){$expand.Collapse()}}catch{}
    Wait-Observation {(Edit-Value (ById $dialog ($prefix+'Model'))) -eq $expected} 10 'fetched selection copied into manual model field' | Out-Null
    return $names.Count
}
function Synthetic-Headers([string]$prefix,[bool]$extra=$false) {
    $profile=if($prefix -eq 'AiOpenAi'){'openai-synthetic-profile'}else{'anthropic-synthetic-profile'}
    $value="X-Ai-Test: synthetic-header`r`nX-Ai-Profile: $profile"
    if($extra){$value+="`r`nX-Ai-Extra: synthetic-extra"}
    return $value
}
function Normalize-HeaderRows([string]$value) { return $value.Replace("`r`n","`n").Replace("`r","`n") }
function Assert-HeaderEditor($dialog,[string]$prefix,[bool]$extra=$false) {
    $actual=Normalize-HeaderRows (Edit-Value (ById $dialog ($prefix+'Headers')))
    $expected=Normalize-HeaderRows (Synthetic-Headers $prefix $extra)
    Assert ($actual -ceq $expected) 'Multiline independent header rows were lost or changed (values withheld)'
}
function Assert-SyntheticSettingsStorage([bool]$rememberOpenAi,[bool]$rememberAnthropic,[ValidateSet('unverified','verified')][string]$restartPersistence='unverified') {
    # Read only this run's newly-created synthetic runtime. Never inspect a user
    # profile or put plaintext/decrypted values into evidence, errors or output.
    $directory=Join-Path (Split-Path -Parent $session.Executable) 'settings'
    $path=Join-Path $directory 'ai-settings.json'
    Assert (Test-Path -LiteralPath $path) 'Synthetic settings metadata was not saved'
    $metadata=[IO.File]::ReadAllText($path,[Text.Encoding]::UTF8)
    $settings=Read-NativeUiJsonFile $path
    Assert (-not $settings.openAiCompatible.rememberApiKey -and -not $settings.anthropic.rememberApiKey) 'Header opt-in also enabled API-key persistence'
    Assert ([bool]$settings.openAiCompatible.rememberCustomHeaders -eq $rememberOpenAi -and [bool]$settings.anthropic.rememberCustomHeaders -eq $rememberAnthropic) 'Independent header remember flags were not preserved'
    $canaries=@('synthetic-only-not-a-secret','synthetic-header','openai-synthetic-profile','anthropic-synthetic-profile','synthetic-extra')
    foreach($canary in $canaries){Assert (-not $metadata.Contains($canary)) 'Plain settings metadata contains a secret canary (value withheld)'}
    $encryptedFiles=@(Get-ChildItem -LiteralPath $directory -File -Filter 'ai-keys-*.bin')
    if(-not $rememberOpenAi -and -not $rememberAnthropic) {
        Assert ([string]::IsNullOrEmpty($settings.keyFile) -and $encryptedFiles.Count -eq 0) 'Memory-only headers created or retained a protected-secret file'
        return [ordered]@{memoryOnly=$true;rememberKey=$false;encryptedFiles=0;plaintextCanariesAbsent=$true;restartPersistence=$restartPersistence}
    }
    Assert ($settings.keyFile -cmatch '^ai-keys-[a-f0-9]{32}\.bin$' -and $encryptedFiles.Count -eq 1) 'Header opt-in did not produce one bounded owned secret blob'
    $encrypted=[IO.File]::ReadAllBytes((Join-Path $directory $settings.keyFile))
    Assert ($encrypted.Length -gt 0 -and $encrypted.Length -le 256KB) 'Protected header blob exceeded its bound'
    foreach($canary in $canaries){Assert (-not ([Text.Encoding]::UTF8.GetString($encrypted)).Contains($canary)) 'Protected blob contains a plaintext secret canary (value withheld)'}
    Add-Type -AssemblyName System.Security
    $plaintext=$null
    try {
        $entropy=[Text.Encoding]::UTF8.GetBytes('WeChat-History/AI/provider-keys/v1')
        $plaintext=[Security.Cryptography.ProtectedData]::Unprotect($encrypted,$entropy,[Security.Cryptography.DataProtectionScope]::CurrentUser)
        $secrets=[Text.Encoding]::UTF8.GetString($plaintext)|ConvertFrom-Json
        Assert ($null -eq $secrets.openAiCompatible -and $null -eq $secrets.anthropic) 'Remember headers persisted an API key without its independent opt-in'
        foreach($entry in @(@('AiOpenAi','openAiHeaders',$rememberOpenAi),@('AiAnthropic','anthropicHeaders',$rememberAnthropic))) {
            $headers=$secrets.($entry[1])
            if($entry[2]) {
                $actual=(@($headers|ForEach-Object {$_.name+': '+$_.value}) -join "`n")
                Assert ((Normalize-HeaderRows $actual) -ceq (Normalize-HeaderRows (Synthetic-Headers $entry[0]))) 'DPAPI roundtrip did not preserve the opted-in protocol header rows (values withheld)'
            } else { Assert ($null -eq $headers) 'Non-opted-in protocol headers were persisted' }
        }
    } finally { if($null -ne $plaintext){[Array]::Clear($plaintext,0,$plaintext.Length)};$secrets=$null;$actual=$null }
    return [ordered]@{memoryOnly=$false;rememberOpenAiHeaders=$rememberOpenAi;rememberAnthropicHeaders=$rememberAnthropic;rememberKey=$false;encryptedFiles=$encryptedFiles.Count;dpapiCurrentUserRoundtrip=$true;plaintextCanariesAbsent=$true;restartPersistence=$restartPersistence}
}
function New-SettingsRestartAppOwner($Process,[string]$Phase) {
    Assert ($null -ne $Process -and -not $Process.HasExited) 'Settings restart app process is not alive'
    $startTicks=$Process.StartTime.ToUniversalTime().Ticks
    $handle=$Process.Handle
    Assert ($null -ne $handle -and $handle.ToInt64() -ne 0) 'Settings restart app process handle is unavailable'
    $runtimeExecutable=[IO.Path]::GetFullPath($session.Executable)
    $localAppData=[IO.Path]::GetFullPath($session.EnvironmentEvidence.LOCALAPPDATA)
    Assert ([IO.Path]::GetFullPath($env:LOCALAPPDATA) -ceq $localAppData) 'Settings restart app lost its isolated LocalAppData environment'
    if($script:settingsRestartAppOwners.Count -gt 0) {
        Assert ($runtimeExecutable -ceq $script:settingsRestartAppOwners[0].RuntimeExecutable -and $localAppData -ceq $script:settingsRestartAppOwners[0].LocalAppData) 'Settings restart changed runtime or isolated LocalAppData'
    }
    $record=[ordered]@{phase=$Phase;pid=[int]$Process.Id;startTicks=[long]$startTicks;heldProcessHandle=$true;exitEvidenceSource='held-process-handle';runtimeExecutable=$runtimeExecutable;localAppData=$localAppData
        closeMainWindowReturned=$null;waitObserved=$false;exitObserved=$false;exitCodeKnown=$false;exitCode=$null
        exitEvidenceError=$null;naturalExit=$false;workerProcesses=@();failureDiagnostic=$null}
    [void]$report.appProcesses.Add($record)
    $owner=[pscustomobject]@{Id=[int]$Process.Id;StartTicks=[long]$startTicks;Process=$Process;RuntimeExecutable=$runtimeExecutable;LocalAppData=$localAppData
        Handle=[long]$handle.ToInt64();Record=$record;WorkerStartIndex=[int]$session.Workers.Count}
    [void]$script:settingsRestartAppOwners.Add($owner)
    return $owner
}
function Register-SettingsRestartChildren($Owner) {
    # This suite keeps restart generations distinct by PID + start ticks. It
    # holds each discovered process handle and never uses process names or trees
    # for a cleanup action.
    $queue=New-Object System.Collections.Queue;$queue.Enqueue($Owner.Process);$visited=@{}
    while($queue.Count -gt 0) {
        $parent=$queue.Dequeue()
        if($parent.HasExited){continue}
        $parentTicks=$parent.StartTime.ToUniversalTime().Ticks
        $parentKey='{0}:{1}' -f $parent.Id,$parentTicks
        if($visited.ContainsKey($parentKey)){continue};$visited[$parentKey]=$true
        $children=@(Get-CimInstance Win32_Process -Filter "ParentProcessId = $($parent.Id)" -ErrorAction Stop)
        foreach($child in $children) {
            $id=[int]$child.ProcessId
            $process=Get-Process -Id $id -ErrorAction SilentlyContinue
            if($null -eq $process){continue}
            $ticks=$process.StartTime.ToUniversalTime().Ticks
            if($ticks -lt $parentTicks){continue}
            $tracked=@($session.Workers|Where-Object {$_.Id -eq $id -and $_.StartTicks -eq $ticks})
            if($tracked.Count -gt 1){throw 'Settings restart child identity was registered more than once'}
            if($tracked.Count -eq 1){$process=$tracked[0].Process}
            else {
                $heldHandle=$process.Handle
                if($null -eq $heldHandle -or $heldHandle.ToInt64() -eq 0){throw 'Settings restart child process handle is unavailable'}
                [void]$session.Workers.Add([pscustomobject]@{Id=$id;Name=$process.ProcessName;ParentId=[int]$child.ParentProcessId
                    StartTicks=[long]$ticks;Process=$process;Handle=[long]$heldHandle.ToInt64();CommandLine=$child.CommandLine})
            }
            if(-not $process.HasExited){$queue.Enqueue($process)}
        }
    }
}
function Save-SettingsRestartFailureDiagnostic($Owner) {
    $path=Join-Path $session.Output ('settings-restart-close-failure-{0:D2}.json' -f $report.appProcesses.Count)
    if(Test-Path -LiteralPath $path){throw 'Refusing to overwrite restart lifecycle diagnostic'}
    $Owner.Record.failureDiagnostic=$path
    $json=$Owner.Record|ConvertTo-Json -Depth 10
    [IO.File]::WriteAllText($path,$json,(New-Object Text.UTF8Encoding($false)))
    try {
        if(-not $Owner.Process.HasExited -and $session.App.Id -eq $Owner.Id) {
            Shot ('settings-restart-close-failure-{0:D2}.png' -f $report.appProcesses.Count) {$true} 'Settings restart close failure UI diagnostic'
        }
    } catch { $Owner.Record.screenshotDiagnostic='capture-failed' }
}
function Close-SettingsRestartApp([string]$ExpectedPhase) {
    Assert ($script:settingsRestartAppOwners.Count -gt 0) 'No held settings restart app identity exists'
    $owner=$script:settingsRestartAppOwners[$script:settingsRestartAppOwners.Count-1]
    Assert ($owner.Record.phase -ceq $ExpectedPhase -and $session.App.Id -eq $owner.Id) 'Settings restart app identity changed before close'
    $registrationError=$null
    try {Register-SettingsRestartChildren $owner} catch {$registrationError=$_.Exception.GetType().Name;$owner.Record.childRegistrationFailed=$true}
    $closeReturned=$false;$waited=$false
    try {if(-not $owner.Process.HasExited){$closeReturned=[bool]$owner.Process.CloseMainWindow()}} catch {$owner.Record.closeExceptionType=$_.Exception.GetType().Name}
    try {$waited=[bool]$owner.Process.WaitForExit(15000)} catch {$owner.Record.waitExceptionType=$_.Exception.GetType().Name}
    $exit=Get-NativeUiOwnedExit $owner
    $owner.Record.closeMainWindowReturned=$closeReturned;$owner.Record.waitObserved=$waited
    $owner.Record.exitObserved=$exit.exitObserved;$owner.Record.exitCodeKnown=$exit.exitCodeKnown
    $owner.Record.exitCode=$exit.exitCode;$owner.Record.exitEvidenceError=$exit.evidenceError
    $workers=@($session.Workers|Select-Object -Skip $owner.WorkerStartIndex)
    $deadline=[DateTime]::UtcNow.AddSeconds(10)
    while([DateTime]::UtcNow -lt $deadline) {
        $pending=@($workers|Where-Object {$state=Get-NativeUiOwnedExit $_;-not $state.exitObserved -and -not $state.evidenceError})
        if($pending.Count -eq 0){break};Start-Sleep -Milliseconds 200
    }
    $workerEvidence=New-Object System.Collections.ArrayList
    foreach($worker in $workers) {
        $workerExit=Get-NativeUiOwnedExit $worker
        $forced=@($session.ForcedPids|Where-Object {$_ -eq $worker.Id}).Count -gt 0
        [void]$workerEvidence.Add([ordered]@{pid=$worker.Id;startTicks=$worker.StartTicks;parentPid=$worker.ParentId
            exitObserved=$workerExit.exitObserved;exitCodeKnown=$workerExit.exitCodeKnown;exitCode=$workerExit.exitCode
            naturalExit=($workerExit.exitObserved -and $workerExit.exitCodeKnown -and $workerExit.exitCode -eq 0 -and -not $forced)
            forced=$forced;evidenceError=$workerExit.evidenceError})
    }
    $owner.Record.workerProcesses=$workerEvidence.ToArray()
    $workersNatural=$workers.Count -gt 0 -and @($workerEvidence|Where-Object {-not $_.naturalExit}).Count -eq 0
    $owner.Record.childProcessCount=$workers.Count;$owner.Record.childRegistrationError=$registrationError
    $owner.Record.naturalExit=$null -eq $registrationError -and $closeReturned -and $waited -and $exit.exitObserved -and $exit.exitCodeKnown -and $exit.exitCode -eq 0
    $script:window=$null
    if(-not ($owner.Record.naturalExit -and $workersNatural)) {
        try {Save-SettingsRestartFailureDiagnostic $owner} catch {$owner.Record.failureDiagnosticError='diagnostic-write-failed'}
        throw 'Settings restart app or child did not exit naturally with code 0'
    }
    Check ('settings-restart-process-exit-'+$owner.Record.phase) 'passed' ([ordered]@{pid=$owner.Id;startTicks=$owner.StartTicks
        heldProcessHandle=$true;closeMainWindowReturned=$closeReturned;exitObserved=$exit.exitObserved;exitCode=$exit.exitCode
        appNaturalExit=$owner.Record.naturalExit;childrenNaturalExitZero=$workersNatural;children=$owner.Record.workerProcesses})
}
function Start-SettingsRestartApp([string]$Phase) {
    Assert ($null -ne $session.App -and $session.App.HasExited) 'Prior settings restart app has not exited'
    $app=Start-NativeUiApp $session $fixturePath
    $owner=New-SettingsRestartAppOwner $app $Phase
    $handle=Wait-Until {$app.Refresh();if($app.HasExited){throw 'Restarted app exited before window'};if($app.MainWindowHandle -ne [IntPtr]::Zero){$app.MainWindowHandle}} 30 'restarted actual WinUI window'
    [void][NativeUiEvidence]::SetForegroundWindow($handle);$script:window=$AE::FromHandle($handle)
    Wait-Observation {(All (ById $script:window 'ConversationList') $CT::ListItem).Count -eq @($fixture.conversations).Count} 40 'restarted demo conversations' | Out-Null
    Register-SettingsRestartChildren $owner
    Select-Tab 'AiTab'
    Assert ((Requests) -eq 0) 'Restarted app startup or AI tab sent synthetic HTTP'
    Check ('settings-restart-process-start-'+$Phase) 'passed' ([ordered]@{pid=$owner.Id;startTicks=$owner.StartTicks;heldProcessHandle=$true
        sameRuntime=($owner.RuntimeExecutable -ceq [IO.Path]::GetFullPath($session.Executable));runtimeExecutable=$owner.RuntimeExecutable
        isolatedLocalAppData=$owner.LocalAppData})
    return $owner
}
function Set-SettingsRestartDraft($Dialog,[ValidateSet('openai','anthropic')][string]$RememberedProvider) {
    foreach($prefix in @('AiOpenAi','AiAnthropic')) {
        $isOpenAi=$prefix -eq 'AiOpenAi'
        $endpoint=if($isOpenAi){$ready.openAiBase}else{$ready.anthropicBase}
        Set-Text (ById $Dialog ($prefix+'Endpoint')) $endpoint
        $manualModel=if($isOpenAi){'synthetic-manual-openai-restart'}else{'synthetic-manual-anthropic-restart'}
        Set-Text (ById $Dialog ($prefix+'Model')) $manualModel
        Set-Text (ById $Dialog ($prefix+'Key')) 'synthetic-only-not-a-secret'
        Set-Text (ById $Dialog ($prefix+'Headers')) (Synthetic-Headers $prefix)
        Toggle-On (ById $Dialog ($prefix+'LoopbackHttp'))
        Set-Text (ById $Dialog ($prefix+'ContextBudget')) '1000000'
        Set-Text (ById $Dialog ($prefix+'OutputBudget')) '512'
        Toggle-Off (ById $Dialog ($prefix+'RememberKey'))
        $rememberThis=($RememberedProvider -ceq $(if($isOpenAi){'openai'}else{'anthropic'}))
        if($rememberThis){Toggle-On (ById $Dialog ($prefix+'RememberHeaders'))}else{Toggle-Off (ById $Dialog ($prefix+'RememberHeaders'))}
    }
    Select-Combo (ById $Dialog 'AiActiveProtocol') $(if($RememberedProvider -ceq 'openai'){0}else{1})
}
function Assert-SettingsRestartUiProfile([ValidateSet('openai','anthropic')][string]$RememberedProvider) {
    $before=Requests;$dialog=Open-SettingsDialog
    Assert ((Requests) -eq $before) 'Opening restarted settings caused synthetic HTTP'
    $openAiRemembered=$RememberedProvider -ceq 'openai';$anthropicRemembered=$RememberedProvider -ceq 'anthropic'
    foreach($entry in @(@('AiOpenAi','openai',$openAiRemembered),@('AiAnthropic','anthropic',$anthropicRemembered))) {
        $prefix=[string]$entry[0];$remembered=[bool]$entry[2]
        $expectedModel='synthetic-manual-'+[string]$entry[1]+'-restart'
        Assert ((Edit-Value (ById $dialog ($prefix+'Model'))) -ceq $expectedModel) 'Restarted UI did not preserve the manually entered provider model ID'
        Assert (-not (Toggle-IsOn (ById $dialog ($prefix+'RememberKey')))) 'Restarted UI restored a provider API-key remember choice'
        Assert ([string]::IsNullOrEmpty([string](Edit-Value (ById $dialog ($prefix+'Key')))) ) 'Restarted UI restored a provider API key'
        Assert ((Toggle-IsOn (ById $dialog ($prefix+'RememberHeaders'))) -eq $remembered) 'Restarted UI restored the wrong provider header remember choice'
        if($remembered){Assert-HeaderEditor $dialog $prefix}
        else{Assert ([string]::IsNullOrEmpty([string](Edit-Value (ById $dialog ($prefix+'Headers'))))) 'Restarted UI restored a non-opted-in provider header'}
    }
    Dialog-Button 'AiSettingsDialog' '关闭'
    Assert ((Requests) -eq $before) 'Reading restarted settings caused synthetic HTTP'
    return [ordered]@{provider=$RememberedProvider;openAiHeadersExact=$openAiRemembered;anthropicHeadersExact=$anthropicRemembered
        openAiHeadersAbsent=(-not $openAiRemembered);anthropicHeadersAbsent=(-not $anthropicRemembered)
        openAiKeyEmpty=$true;anthropicKeyEmpty=$true;openAiRememberKeyOff=$true;anthropicRememberKeyOff=$true
        openAiRememberHeaders=$openAiRemembered;anthropicRememberHeaders=$anthropicRemembered;manualModelsExact=$true;requestCount=$before}
}
function Invoke-SettingsRestart {
    $report.restartPersistence='unverified'
    Assert ((Requests) -eq 0) 'Settings restart suite did not begin at zero HTTP'
    $dialog=Open-SettingsDialog;$before=Requests
    Set-SettingsRestartDraft $dialog 'openai';Save-SettingsDialog $dialog
    Assert ((Requests) -eq $before -and $before -eq 0) 'Saving OpenAI-only synthetic headers sent HTTP'
    $storedOpenAi=Assert-SyntheticSettingsStorage $true $false 'unverified'
    [void]$report.restartEvidence.Add([ordered]@{phase='openai-saved-before-restart';restartPersistence=[string]$storedOpenAi.restartPersistence;storage=$storedOpenAi})
    Check 'settings-restart-openai-only-storage-before-restart' 'passed' $storedOpenAi
    Close-SettingsRestartApp 'openai-only-settings-save'
    $null=Start-SettingsRestartApp 'openai-only-settings-restore-anthropic-only-write'
    $restoredOpenAi=Assert-SettingsRestartUiProfile 'openai'
    $verifiedOpenAi=Assert-SyntheticSettingsStorage $true $false 'verified'
    [void]$report.restartEvidence.Add([ordered]@{phase='openai-restored-in-new-process';restartPersistence=[string]$verifiedOpenAi.restartPersistence;ui=$restoredOpenAi;storage=$verifiedOpenAi})
    Check 'settings-restart-openai-only-real-ui-restore' 'passed' ([ordered]@{restartPersistence=[string]$verifiedOpenAi.restartPersistence;ui=$restoredOpenAi;storage=$verifiedOpenAi})
    $dialog=Open-SettingsDialog;$before=Requests
    Set-SettingsRestartDraft $dialog 'anthropic';Save-SettingsDialog $dialog
    Assert ((Requests) -eq $before -and $before -eq 0) 'Saving Anthropic-only synthetic headers sent HTTP'
    $storedAnthropic=Assert-SyntheticSettingsStorage $false $true 'unverified'
    [void]$report.restartEvidence.Add([ordered]@{phase='anthropic-saved-before-restart';restartPersistence=[string]$storedAnthropic.restartPersistence;storage=$storedAnthropic})
    Check 'settings-restart-anthropic-only-storage-before-restart' 'passed' $storedAnthropic
    Close-SettingsRestartApp 'openai-only-settings-restore-anthropic-only-write'
    $null=Start-SettingsRestartApp 'anthropic-only-settings-restore'
    $restoredAnthropic=Assert-SettingsRestartUiProfile 'anthropic'
    $verifiedAnthropic=Assert-SyntheticSettingsStorage $false $true 'verified'
    [void]$report.restartEvidence.Add([ordered]@{phase='anthropic-restored-in-new-process';restartPersistence=[string]$verifiedAnthropic.restartPersistence;ui=$restoredAnthropic;storage=$verifiedAnthropic})
    Check 'settings-restart-anthropic-only-real-ui-restore' 'passed' ([ordered]@{restartPersistence=[string]$verifiedAnthropic.restartPersistence;ui=$restoredAnthropic;storage=$verifiedAnthropic})
    Close-SettingsRestartApp 'anthropic-only-settings-restore'
    Assert ((Requests) -eq 0) 'Settings restart suite sent HTTP'
    Assert ($report.appProcesses.Count -eq 3) 'Settings restart suite did not launch exactly three application processes'
    $appIdentities=@($report.appProcesses|ForEach-Object {'{0}:{1}' -f $_.pid,$_.startTicks}|Select-Object -Unique)
    Assert ($appIdentities.Count -eq 3 -and @($report.appProcesses|Where-Object {-not $_.naturalExit -or $_.exitCode -ne 0 -or -not $_.heldProcessHandle}).Count -eq 0) 'Settings restart app identities or held-handle exit evidence did not all pass'
    $report.restartPersistence='verified'
    Check 'settings-restart-acceptance' 'passed' ([ordered]@{restartPersistence=[string]$report.restartPersistence
        separateApplicationProcessCount=$report.appProcesses.Count;newProcessUiRestoreCases=2;headersExact=$true;oppositeHeadersAbsent=$true
        bothApiKeysEmpty=$true;manualModelsExact=$true;dpapiRoundtrip=$true;httpRequests=0})
}
function Configure-SettingsCatalogs {
    $dialog=Open-SettingsDialog;$before=Requests
    Start-Sleep -Milliseconds 350
    Assert ((Requests) -eq $before -and $before -eq 0) 'Opening actual settings caused unsolicited HTTP'
    foreach($prefix in @('AiOpenAi','AiAnthropic')) {
        Assert ($null -ne (ById $dialog ($prefix+'RememberHeaders'))) 'Missing remember custom headers control'
        Assert (-not (Toggle-IsOn (ById $dialog ($prefix+'RememberHeaders'))) -and -not (Toggle-IsOn (ById $dialog ($prefix+'RememberKey')))) 'Fresh profiles did not default both secret remember choices to off'
        $endpoint=if($prefix -eq 'AiOpenAi'){$ready.openAiBase}else{$ready.anthropicBase}
        Set-Text (ById $dialog ($prefix+'Endpoint')) $endpoint
        Assert ((Edit-Value (ById $dialog ($prefix+'Model'))) -eq '') 'Fresh profile selected a model without user input'
        # A manual non-catalog model must survive discovery until an explicit
        # returned choice is made. Never send this manual sentinel for generation.
        Set-Text (ById $dialog ($prefix+'Model')) 'synthetic-manual-model'
        Set-Text (ById $dialog ($prefix+'Key')) 'synthetic-only-not-a-secret'
        Set-Text (ById $dialog ($prefix+'Headers')) (Synthetic-Headers $prefix)
        Assert-HeaderEditor $dialog $prefix
        Toggle-On (ById $dialog ($prefix+'LoopbackHttp'))
        Set-Text (ById $dialog ($prefix+'ContextBudget')) '1000000'
        Set-Text (ById $dialog ($prefix+'OutputBudget')) '512'
    }
    Assert ($null -eq (ById $dialog 'AiAnthropicApiKind')) 'Anthropic unexpectedly exposes OpenAI API selector'
    Select-Combo (ById $dialog 'AiOpenAiApiKind') 1
    Select-Combo (ById $dialog 'AiActiveProtocol') 0
    Start-Sleep -Milliseconds 500
    Assert ((Requests) -eq $before) 'Draft endpoint/key/header/API edits caused automatic model/chat HTTP'
    Check 'settings-open-and-draft-edits-zero-http' 'passed' ([ordered]@{before=$before;after=(Requests);initialModelEmpty=$true;multilineIndependentHeaders=$true;rememberKeysAndHeadersDefaultOff=$true;automaticModelOrChatRequests=$false})
    foreach($prefix in @('AiOpenAi','AiAnthropic')) {
        $protocol=if($prefix -eq 'AiOpenAi'){'openai'}else{'anthropic'}
        $expectedModel=if($protocol -eq 'openai'){'synthetic-model-alternate'}else{'synthetic-model'}
        Assert ((Edit-Value (ById $dialog ($prefix+'Model'))) -eq 'synthetic-manual-model') 'Draft edits silently changed the manual model'
        $fetchBefore=Requests;$generationBefore=[int](Server-State).modelGenerationRequestCount
        $fetch=ById $dialog ($prefix+'FetchModels');Show-Element $fetch;Invoke-Element $fetch
        Wait-Observation {(Requests) -gt $fetchBefore -and (Server-State).activeRequests -eq 0 -and (ById $dialog ($prefix+'FetchModels')).Current.IsEnabled} 25 'explicit catalog fetch finished' | Out-Null
        Assert ((Edit-Value (ById $dialog ($prefix+'Model'))) -eq 'synthetic-manual-model') 'Explicit discovery silently replaced the manually-entered model'
        $options=Choose-CatalogModel $dialog $prefix $expectedModel
        $state=Server-State;$requests=@($state.requests|Where-Object {$_.number -gt $fetchBefore})
        $expectedPages=if($protocol -eq 'anthropic'){2}else{1}
        Assert ($requests.Count -eq $expectedPages) 'Model discovery did not stay within expected bounded pages'
        Assert ([int]$state.modelGenerationRequestCount -eq $generationBefore) 'GET model discovery performed chat/model generation'
        foreach($request in $requests) {
            Assert ($request.method -eq 'GET' -and $request.api -eq 'models' -and $request.protocol -eq $protocol -and $request.path -eq '/v1/models') 'Catalog used wrong method/API/protocol'
            Assert ($request.authenticationPassed -and $request.customHeaderPresent -and $request.customHeaderMatched -and $request.profileHeaderMatched -and $request.allowlistPassed) 'Draft credentials or independent multiline headers did not reach the configured catalog host'
            Assert ($request.bodyBytes -eq 0 -and $null -eq $request.bodySha256 -and @($request.refs).Count -eq 0) 'Catalog request carried chat body/evidence'
        }
        if($protocol -eq 'anthropic'){Assert ($requests[1].modelPageContinuation) 'Anthropic did not use after_id pagination'}
        # Preserve manual entry as a genuine editable TextBox, not only a picker.
        Set-Text (ById $dialog ($prefix+'Model')) 'synthetic-model'
        Assert ((Edit-Value (ById $dialog ($prefix+'Model'))) -eq 'synthetic-model') 'Manual model field was removed/read-only'
        Set-Text (ById $dialog ($prefix+'Model')) $expectedModel
        Assert ((Name (ById $dialog ($prefix+'ModelStatus'))).Length -gt 0) 'Model discovery status was not exposed'
        Check ($protocol+'-explicit-draft-model-discovery') 'passed' ([ordered]@{requests=$requests.Count;boundedPages=$true;uniqueOptions=$options;deduplicated=$true;selectedReturnedModel=$true;manualModelEditable=$true;manualModelPreservedDuringDiscovery=$true;authenticated=$true;customHeaderMatched=$true;independentMultilineHeadersMatched=$true;bodyBytes=0;generationRequests=0})
    }
    $before=Requests;Save-SettingsDialog $dialog
    Start-Sleep -Milliseconds 300;Assert ((Requests) -eq $before) 'Saving profiles implicitly fetched models or generated chat'
    Check 'settings-default-memory-only-no-secret-file' 'passed' (Assert-SyntheticSettingsStorage $false $false)
    $dialog=Open-SettingsDialog
    Assert (((Selected-ComboNames (ById $dialog 'AiOpenAiApiKind')) -join '|') -match 'Responses') 'Saved OpenAI API kind did not reopen as Responses'
    foreach($prefix in @('AiOpenAi','AiAnthropic')) {
        Assert-HeaderEditor $dialog $prefix
        Assert (-not (Toggle-IsOn (ById $dialog ($prefix+'RememberHeaders'))) -and -not (Toggle-IsOn (ById $dialog ($prefix+'RememberKey')))) 'Saving memory-only headers changed a remember choice'
    }
    # Opt in one protocol's headers at a time without remembering either API key.
    # Actual CurrentUser DPAPI decrypt inspects only these synthetic owned blobs;
    # this is not a claim about loading secrets in another app process/user.
    Toggle-On (ById $dialog 'AiOpenAiRememberHeaders');Save-SettingsDialog $dialog
    Check 'settings-openai-headers-only-dpapi' 'passed' (Assert-SyntheticSettingsStorage $true $false)
    $dialog=Open-SettingsDialog
    foreach($prefix in @('AiOpenAi','AiAnthropic')){Assert-HeaderEditor $dialog $prefix}
    Assert ((Toggle-IsOn (ById $dialog 'AiOpenAiRememberHeaders')) -and -not (Toggle-IsOn (ById $dialog 'AiAnthropicRememberHeaders'))) 'OpenAI-only header opt-in did not reopen independently'
    Toggle-Off (ById $dialog 'AiOpenAiRememberHeaders');Toggle-On (ById $dialog 'AiAnthropicRememberHeaders');Save-SettingsDialog $dialog
    Check 'settings-anthropic-headers-only-dpapi' 'passed' (Assert-SyntheticSettingsStorage $false $true)
    $dialog=Open-SettingsDialog
    foreach($prefix in @('AiOpenAi','AiAnthropic')){Assert-HeaderEditor $dialog $prefix}
    Assert (-not (Toggle-IsOn (ById $dialog 'AiOpenAiRememberHeaders')) -and (Toggle-IsOn (ById $dialog 'AiAnthropicRememberHeaders'))) 'Anthropic-only header opt-in did not reopen independently'
    Toggle-Off (ById $dialog 'AiAnthropicRememberHeaders');Save-SettingsDialog $dialog
    Check 'settings-header-opt-out-back-to-memory-only' 'passed' (Assert-SyntheticSettingsStorage $false $false)
    $dialog=Open-SettingsDialog
    foreach($prefix in @('AiOpenAi','AiAnthropic')){Assert-HeaderEditor $dialog $prefix}
    Dialog-Button 'AiSettingsDialog' '关闭'
    Start-Sleep -Milliseconds 300;Assert ((Requests) -eq $before) 'Saving/reopening or changing remember choices sent automatic HTTP'
    Check 'settings-save-reopen-no-auto-http' 'passed' ([ordered]@{before=$before;after=(Requests);responsesReopened=$true;multilineIndependentHeadersReopened=$true;rememberKey=$false;dpapiHeaderOnlyPerProtocol=$true;diskRestartPersistence='unverified'})
}
function Assert-SettingsUnsavedClose {
    $before=Requests
    $settingsPath=Join-Path (Split-Path -Parent $session.Executable) 'settings/ai-settings.json'
    Assert (Test-Path -LiteralPath $settingsPath -PathType Leaf) 'Synthetic settings metadata is missing before close test'
    $savedHash=(Get-FileHash -LiteralPath $settingsPath -Algorithm SHA256).Hash
    $dialog=Open-SettingsDialog;$models=@{}
    foreach($prefix in @('AiOpenAi','AiAnthropic')) {
        $models[$prefix]=Edit-Value (ById $dialog ($prefix+'Model'))
        Set-Text (ById $dialog ($prefix+'Model')) ('synthetic-unsaved-close-'+$prefix)
    }
    Dialog-Button 'AiSettingsDialog' '关闭'
    Assert ((Get-FileHash -LiteralPath $settingsPath -Algorithm SHA256).Hash -ceq $savedHash) 'Closing settings wrote unsaved model edits to disk'
    $dialog=Open-SettingsDialog
    foreach($prefix in @('AiOpenAi','AiAnthropic')) {
        Assert ((Edit-Value (ById $dialog ($prefix+'Model'))) -ceq ('synthetic-unsaved-close-'+$prefix)) 'Closing settings discarded an unsaved provider model edit'
        $model=ById $dialog ($prefix+'Model');Show-Element $model
        $visibleClose=@(All $dialog $CT::Button|Where-Object {$_.Current.AutomationId -ceq 'CloseButton' -and $_.Current.Name -ceq '关闭' -and $_.Current.ProcessId -eq $session.App.Id -and -not $_.Current.IsOffscreen})
        Assert ($visibleClose.Count -eq 1) 'Short settings Close button is not uniquely visible'
        Shot ('settings-unsaved-close-'+$prefix+'.png') {(-not $model.Current.IsOffscreen) -and (-not $visibleClose[0].Current.IsOffscreen)} 'Actual provider settings retains an unsaved model after Close/reopen; inspect short Close label and field layout'
    }
    Assert ((Get-FileHash -LiteralPath $settingsPath -Algorithm SHA256).Hash -ceq $savedHash -and (Requests) -eq $before) 'Reopening unsaved settings wrote metadata or sent synthetic HTTP'
    foreach($prefix in @('AiOpenAi','AiAnthropic')) {
        Set-Text (ById $dialog ($prefix+'Model')) $models[$prefix]
        Assert ((Edit-Value (ById $dialog ($prefix+'Model'))) -ceq $models[$prefix]) 'Visible restored model did not match the intended save'
    }
    Save-SettingsDialog $dialog
    $saved=Read-NativeUiJsonFile $settingsPath
    Assert ($saved.openAiCompatible.model -ceq $models['AiOpenAi'] -and $saved.anthropic.model -ceq $models['AiAnthropic']) 'Saved snapshot did not match BOTH visible restored provider models'
    $controls=[ordered]@{summary=(Get-UiButtonState 'AiSummaryButton');extract=(Get-UiButtonState 'AiExtractionButton');question=(Get-UiButtonState 'AiQuestionButton');confirm=(Get-UiButtonState 'AiConfirmButton')}
    Assert ((Test-UiButtonState $controls.summary $true) -and (Test-UiButtonState $controls.extract $true) -and (Test-UiButtonState $controls.question $true) -and (Test-UiButtonState $controls.confirm $false)) 'Saving restored models did not leave three proven preparation buttons enabled and consent disabled'
    Assert ((Requests) -eq $before) 'Restoring original synthetic models sent HTTP'
    Check 'settings-close-retains-both-unsaved-models-without-save' 'passed' ([ordered]@{bothProfilesRestoredInUi=$true;savedMetadataUnchangedWhileClosed=$true
        originalModelsRestoredAndSaved=$true;bothSavedModelsMatchVisibleValues=$true;controls=$controls;shortCloseButtonVisible=$true;requestCountBefore=$before;requestCountAfter=(Requests);visualInspectionRequired=$true})
}
function Invoke-SettingsTask([string]$protocol,[string]$api,[string]$task,[string]$model) {
    $cell=[ordered]@{protocol=$protocol;api=$api;task=$task;status='unverified'};[void]$report.cells.Add($cell)
    $report.stage='settings-'+$protocol+'-'+$api+'-'+$task
    try {
        Server-Mode 'success';$before=Requests;$generationBefore=[int](Server-State).modelGenerationRequestCount
        Prepare $task
        Assert ((Requests) -eq $before) 'Local preparation unexpectedly invoked catalog/chat HTTP'
        $consent=Text 'AiConsentSummary'
        Assert ($consent.Contains($model) -and $consent.Contains(('127.0.0.1:'+$ready.port))) 'Consent did not identify configured synthetic model/receiver'
        [void](Confirm $true);$status=Terminal
        Assert ($status.StartsWith('完成：')) ('Settings execution did not complete: '+$status)
        Wait-Observation {(Server-State).activeRequests -eq 0} 10 'generation server completed' | Out-Null
        $state=Server-State;$requests=@($state.requests|Where-Object {$_.number -gt $before})
        Assert ($requests.Count -eq 1 -and [int]$state.modelGenerationRequestCount -eq $generationBefore+1) 'Settings execution did not use exactly one newly authorized generation'
        $request=$requests[0];$path=@{'chat-completions'='/v1/chat/completions';responses='/v1/responses';messages='/v1/messages'}[$api]
        Assert ($request.method -eq 'POST' -and $request.api -eq $api -and $request.path -eq $path -and $request.protocol -eq $protocol) 'Saved API switch routed to wrong endpoint'
        Assert ($request.authenticationPassed -and $request.allowlistPassed -and $request.terminalSent -and $request.customHeaderMatched -and $request.profileHeaderMatched -and $request.historyAbsent) 'Generation lost independent saved headers/auth, included history or lacked a complete terminal'
        if($protocol -eq 'openai'){Assert ($request.storeDisabled -and $request.allowedFields -contains 'store') 'OpenAI generation did not explicitly disable storage'}
        if($api -eq 'responses'){Assert (@($request.allowedFields|Where-Object {$_ -in @('tools','previous_response_id','background','conversation','messages')}).Count -eq 0) 'Responses used history/forbidden features'}
        $cell.requestCountBefore=$before;$cell.requestCountAfter=[int]$state.requestCount;$cell.apiMatched=$true
        $cell.customHeaderMatched=$true;$cell.independentMultilineHeadersMatched=$true;$cell.historyAbsent=$true;$cell.authenticated=$true;$cell.allowlistPassed=$true;$cell.terminalSent=$true
        Show-Element (ById $window 'AiResultText')
        $cell.screenshot=('settings-{0:D2}-{1}-{2}-{3}.png' -f $report.cells.Count,$protocol,$api,$task)
        Shot $cell.screenshot {(Text 'AiStatus').StartsWith('完成：') -and -not (ById $window 'AiResultText').Current.IsOffscreen} 'Completed explicitly authorized synthetic Settings task'
        $cell.visualInspectionRequired=$true;$cell.storeDisabled=[bool]$request.storeDisabled;$cell.status='passed'
    }catch{$cell.status='failed';$cell.error=$_.Exception.Message;Check $report.stage 'failed' $cell.error}
}
function Assert-UnsavedSettingsRevokes([int]$protocol,[string]$kind) {
    $prefix=if($protocol){'AiAnthropic'}else{'AiOpenAi'}
    $label=if($protocol){'anthropic'}else{'openai'}
    $before=Requests;Prepare 'summary';$dialog=Open-SettingsDialog
    if($kind -eq 'api'){Select-Combo (ById $dialog 'AiOpenAiApiKind') 1}
    else{Set-Text (ById $dialog ($prefix+'Headers')) (Synthetic-Headers $prefix $true);Assert-HeaderEditor $dialog $prefix $true}
    Dialog-Button 'AiSettingsDialog' '关闭'
    $revoked=Wait-Observation {$state=Get-ConsentControlState;if(Test-ConsentControlState $state $false){$state}} 10 'unsaved API/header edits revoked old consent'
    Assert-ConsentControlState $revoked $false
    Assert ((Requests) -eq $before) 'Unsaved API/header edit sent automatic network requests'
    Check ($label+'-unsaved-'+$kind+'-revokes-consent') 'passed' ([ordered]@{before=$before;after=(Requests);canConfirm=$revoked.confirm.candidate.isEnabled;canPrepare=$revoked.summary.candidate.isEnabled;controls=$revoked})
    Configure $protocol
    $saved=Wait-Observation {$state=Get-ConsentControlState;if(Test-ConsentControlState $state $true){$state}} 10 'saved configuration requires a new local preview'
    Assert-ConsentControlState $saved $true
    Assert ((Requests) -eq $before) 'Saving previously dirty settings implicitly sent HTTP'
    $dialog=Open-SettingsDialog
    if($kind -eq 'headers'){Assert-HeaderEditor $dialog $prefix $true}
    else{Assert (((Selected-ComboNames (ById $dialog 'AiOpenAiApiKind')) -join '|') -match 'Responses') 'Saved API edit did not reopen as Responses'}
    Dialog-Button 'AiSettingsDialog' '关闭'
    Assert ((Requests) -eq $before) 'Reopening saved API/header edits implicitly sent HTTP'
    Prepare 'summary';Assert ((Requests) -eq $before) 'Preparing a replacement authorization sent HTTP'
    [void](Confirm $false);Assert ((Requests) -eq $before) 'Declining new authorization still sent HTTP'
    Check ($label+'-saved-'+$kind+'-requires-new-preview-and-consent') 'passed' ([ordered]@{before=$before;after=(Requests);oldConsentRestored=$false;savedEditReopened=$true;multilineRowsReopened=($kind -eq 'headers');newPreviewPrepared=$true;newAuthorizationDeclined=$true;canConfirm=$saved.confirm.candidate.isEnabled;canPrepare=$saved.summary.candidate.isEnabled;controls=$saved})
}
function Get-PreparationStatusCategory([string]$status) {
    # Only categories from the pre-existing terminal-error allowlist; never
    # return the status itself or allow arbitrary exception/element text.
    foreach($rule in @(@('失败','failure'),@('无效','invalid'),@('安全预算','safety-budget'),
        @('未完成','incomplete'),@('超过','over-limit'),@('为空','empty'),@('过期','expired'))) {
        if($status -match $rule[0]){return $rule[1]}
    }
    return 'none'
}
function Get-PreparationState([string]$PreviousStatus) {
    $status=Text 'AiStatus'
    # Missing/failed Name reads must not become a nonterminal empty status.
    # Keep the error fixed and safe: never include arbitrary UIA status text.
    if($status -isnot [string] -or [string]::IsNullOrWhiteSpace($status)){throw 'Preparation status unavailable'}
    $controls=Get-ConsentControlState
    $category=Get-PreparationStatusCategory $status
    $state=[pscustomobject]@{branch='pending';statusCategory=$category;
        statusLength=$status.Length;statusChanged=($status -ne $PreviousStatus);controls=$controls}
    # A newly observed allowlisted terminal error always wins, even if a stale
    # confirm control remains enabled. A prior error is not ready either; it must
    # first be replaced by nonterminal status before controls can grant consent.
    if($state.statusChanged -and $category -cne 'none'){$state.branch='terminal-error'}
    elseif($category -ceq 'none' -and (Test-UiButtonState $controls.confirm $true) -and
        (Test-UiButtonState $controls.summary $true)){$state.branch='ready'}
    return $state
}
function Assert-PreparationReady($evidence) {
    Assert ($evidence.waitOutcome -ceq 'ready' -and $evidence.matched.branch -ceq 'ready' -and
        $evidence.matched.statusCategory -ceq 'none' -and
        (Test-UiButtonState $evidence.matched.controls.confirm $true) -and
        (Test-UiButtonState $evidence.matched.controls.summary $true) -and
        $evidence.final.branch -ceq 'ready' -and $evidence.final.statusCategory -ceq 'none' -and
        (Test-UiButtonState $evidence.final.controls.confirm $true) -and
        (Test-UiButtonState $evidence.final.controls.summary $true)) ('Preparation did not reach consent: '+($evidence|ConvertTo-Json -Depth 8 -Compress))
}
function Wait-PreparationReady([string]$PreviousStatus,$evidence,[int]$TimeoutSeconds=90) {
    $description='local scope preparation'
    try {
        $observed=Wait-Observation {
            $evidence.final=Get-PreparationState $PreviousStatus
            if($evidence.final.branch -in @('ready','terminal-error')){$evidence.final}
        } $TimeoutSeconds $description
        $evidence.matched=$observed;$evidence.waitOutcome=$observed.branch
    } catch {
        $evidence.waitOutcome=if($_.Exception.Message -ceq ('Timed out waiting for '+$description)){'timed-out'}else{'read-error'}
        try {
            $evidence.final=Get-PreparationState $PreviousStatus
            $evidence.finalObservationOutcome='observed'
        } catch {
            $evidence.final=$null;$evidence.finalObservationOutcome='read-error'
        }
        throw ('Preparation did not reach consent: '+($evidence|ConvertTo-Json -Depth 8 -Compress))
    }
    # Final safe observation is independent of the branch that ended the wait.
    # Neither diagnostics nor a terminal-error exit grants confirmation consent.
    try {
        $evidence.final=Get-PreparationState $PreviousStatus
        $evidence.finalObservationOutcome='observed'
    } catch {
        $evidence.final=$null;$evidence.finalObservationOutcome='read-error'
        throw ('Preparation did not reach consent: '+($evidence|ConvertTo-Json -Depth 8 -Compress))
    }
    Assert-PreparationReady $evidence
}
function Prepare([string]$task) {
    $id=@{summary='AiSummaryButton';extract='AiExtractionButton';question='AiQuestionButton'}[$task]
    if($task -eq 'question'){Set-Text (ById $window 'AiQuestionBox') 'SYNTHETIC question: what did this selected scope say?'}
    $previousStatus=Text 'AiStatus'
    $needsReplacement=(Text 'AiResultText').Length -gt 0 -or (ById $window 'AiConfirmButton').Current.IsEnabled
    Click $id
    if($needsReplacement){
        Wait-Observation {ById $window 'AiReplacementDialog'} 10 'explicit task replacement dialog' | Out-Null
        Dialog-Button 'AiReplacementDialog' '明确替换当前版本'
    }
    $evidence=[pscustomobject]@{task=$task;waitOutcome='waiting';matched=$null;final=$null;finalObservationOutcome='pending'}
    [void]$report.preparationEvidence.Add($evidence)
    Wait-PreparationReady $previousStatus $evidence
}
function Confirm([bool]$accept=$true) {
    Click 'AiConfirmButton'
    $dialog=Wait-Observation {ById $window 'AiSendConsentDialog'} 10 'send consent dialog'
    $before=Requests
    if($accept){Dialog-Button 'AiSendConsentDialog' '确认此次范围、任务与接收方并发送'}else{
        Dialog-Button 'AiSendConsentDialog' '不发送'
        Wait-Observation { -not (ById $window 'AiConfirmButton').Current.IsEnabled -and (Text 'AiStatus').Contains('已取消发送确认') } 10 'declined consent revocation committed' | Out-Null
    }
    return $before
}
function Terminal {
    Wait-Observation {
        $status=Text 'AiStatus';$button=ById $window 'AiSummaryButton'
        if($button.Current.IsEnabled -and $status -notmatch '^正在|尚未请求|本地完整性'){$status}
    } 90 'AI terminal state'
}
function Visible-Texts([string]$id) {return @(All (ById $window $id) $CT::Text | Where-Object {-not $_.Current.IsOffscreen -and $_.Current.BoundingRectangle.Height -gt 0} | ForEach-Object {Name $_})}
function Save-Result([string]$name,[bool]$incomplete=$false) {
    $path=Join-Path $pickerRoot $name;$picker=$null
    $entry=[ordered]@{targetPath=$path;phase='new-target';ok=$false;exceptionMessage=$null;exceptionStack=$null;exceptionLocation=$null;picker=$null;diagnosticPath=$null}
    [void]$report.saveResultEvidence.Add($entry)
    try {
        Assert (-not(Test-Path -LiteralPath $path)) 'Refusing to overwrite saved evidence'
        $entry.phase='invoke-save';Click 'AiSaveButton'
        $entry.phase='resolve-owned-picker';$picker=Owned-Picker '另存为|Save As';$entry.picker=Picker-Identity $picker
        # Submit/close and exact-file appearance share the original 20-second
        # file deadline; no extra timeout allowance masks an unsubmitted picker.
        $fileDeadline=[DateTime]::UtcNow.AddSeconds(20)
        $entry.phase='filename-submit-close';Picker-Path $picker $path $fileDeadline
        $entry.phase='exact-target-file'
        $remaining=[Math]::Max(0,[int][Math]::Floor(($fileDeadline-[DateTime]::UtcNow).TotalSeconds))
        Wait-Until {Test-Path -LiteralPath $path -PathType Leaf} $remaining 'AI result file' | Out-Null
        $entry.phase='safe-save-feedback';Wait-Observation {(Text 'AiFeedback') -match '安全保存'} 15 'safe save feedback' | Out-Null
        $entry.phase='strict-content-check'
        $bytes=[IO.File]::ReadAllBytes($path);$utf8=New-Object Text.UTF8Encoding($false,$true);$body=$utf8.GetString($bytes)
        Assert ($body.Contains('合成') -and $body.Contains('[M000001]')) 'Saved UTF8 result missing synthetic result/citation'
        Assert ($body.Contains('来源') -and $body.Contains('会话')) 'Saved result missing source metadata'
        if($incomplete){Assert ($body -match '未完成|失效') 'Saved draft missing unfinished marker'}else{Assert ($body.Contains('## 原文摘录') -and $body.Contains('SYNTHETIC row 0000')) 'Saved completed result missing exact source excerpt'}
        Assert ($body -notmatch 'synthetic-only-not-a-secret|rowToken|sourceSessionId|scopeId|Bearer ') 'Saved result contains credential or ephemeral identity'
        $entry.ok=$true;$entry.phase='saved'
        return [ordered]@{path=$path;sha256=(Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash;bytes=$bytes.Length;strictUtf8=$true;unfinished=$incomplete;sourceExcerptChecked=(-not $incomplete)}
    } catch {
        $original=$_;$entry.exceptionMessage=$original.Exception.Message;$entry.exceptionStack=$original.ScriptStackTrace;$entry.exceptionLocation=$original.InvocationInfo.PositionMessage
        try {Capture-SaveFailureEvidence $original $entry $picker}catch{$entry.diagnosticCaptureError=$_.Exception.Message}
        throw
    }
}
function Save-OriginalExport([string]$filename,[int]$expectedCount) {
    Select-Tab 'ExportTab';Click 'ExportButton'
    $path=Join-Path $pickerRoot $filename;Assert (-not(Test-Path -LiteralPath $path)) 'Original export target already exists'
    $picker=Owned-Picker '另存为|Save As';Picker-Path $picker $path
    Wait-Observation {(Text 'ExportPath') -eq $path -and (Test-Path -LiteralPath $path)} 30 'original export to exact new picker path' | Out-Null
    $bytes=[IO.File]::ReadAllBytes($path);$body=(New-Object Text.UTF8Encoding($false,$true)).GetString($bytes)
    $count=[regex]::Matches($body,'(?m)^\*\*.+\*\* · ').Count
    Assert ($count -eq $expectedCount) ('Original export changed count: '+$count)
    Assert ($body.Contains('SYNTHETIC row 0073 中文😀')) 'Original export lost synthetic Unicode body'
    if($expectedCount -eq 1){Assert (-not $body.Contains('SYNTHETIC row 0000')) 'Original filtered export leaked other rows'}
    Check 'original-three-column-export-semantics' 'passed' ([ordered]@{path=$path;messages=$count;expectedMessages=$expectedCount;sha256=(Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash;bytes=$bytes.Length})
    Shot '06-original-export-preserved.png' {(Text 'ExportPath') -eq $path -and -not(ById $window 'ExportPath').Current.IsOffscreen} 'Original Export tab completed exact applied-filter export through system save picker'
    Select-Tab 'AiTab'
}
try {
    # Never inherit provider credentials into either owned child. Only variable
    # names are recorded; prior values remain in memory solely for restoration.
    foreach($key in @('OPENAI_API_KEY','ANTHROPIC_API_KEY','AZURE_OPENAI_API_KEY','ANTHROPIC_AUTH_TOKEN','OPENAI_BASE_URL','ANTHROPIC_BASE_URL')) {
        $environmentSecrets[$key]=[Environment]::GetEnvironmentVariable($key,'Process');[Environment]::SetEnvironmentVariable($key,$null,'Process')
    }
    $report.clearedCredentialVariableNames=@($environmentSecrets.Keys)
    # Do not even copy a real user's settings/key blob. All profiles below are
    # entered through the actual dialog in this newly-created isolated runtime.
    $copiedSettings=Join-Path (Split-Path -Parent $session.Executable) 'settings'
    Assert (-not (Test-Path -LiteralPath $copiedSettings)) 'Isolated runtime unexpectedly contains settings'
    $report.stage='fixture-and-server'
    $repositoryPrefix=[IO.Path]::GetFullPath($root).TrimEnd('\')+'\'
    $canonicalPickerRoot=[IO.Path]::GetFullPath($pickerRoot).TrimEnd('\')
    Assert (-not $canonicalPickerRoot.StartsWith($repositoryPrefix,[StringComparison]::OrdinalIgnoreCase) -and
        -not [StringComparer]::OrdinalIgnoreCase.Equals($canonicalPickerRoot,$repositoryPrefix.TrimEnd('\'))) 'Synthetic picker root must be outside the repository'
    Assert (-not (Test-Path -LiteralPath $pickerRoot)) 'Refusing to reuse a synthetic picker root'
    New-Item -ItemType Directory -Path $pickerRoot | Out-Null
    Assert (@(Get-ChildItem -LiteralPath $pickerRoot -Force).Count -eq 0) 'Synthetic picker root is not empty'
    for($ancestor=$canonicalPickerRoot;$ancestor;$ancestor=[IO.Path]::GetDirectoryName($ancestor)) {
        $attributes=[IO.File]::GetAttributes($ancestor)
        Assert (($attributes -band [IO.FileAttributes]::Directory) -ne 0 -and ($attributes -band [IO.FileAttributes]::ReparsePoint) -eq 0) 'Synthetic picker root has a nonordinary ancestor'
    }
    $report.pickerRoot=[ordered]@{path=$canonicalPickerRoot;createdEmpty=$true;fixtureSource=$fixturePath;outsideRepository=$true;ordinaryAncestors=$true}
    $messages=@();$sourceBodies=New-Object Text.StringBuilder;$bodyBytes=0
    for($index=0;$index -lt 1100;$index++) {
        $body='SYNTHETIC row {0:D4} 中文😀' -f $index
        $stamp=[DateTimeOffset]::new(2026,11,20,0,0,0,[TimeSpan]::FromHours(8)).AddMinutes($index)
        $messages+=@{id=('synthetic-ai-{0:D4}' -f $index);sender='Synthetic Sender';timestamp=$stamp.ToString('o');type='text';content=$body}
        [void]$sourceBodies.Append($body);$bodyBytes += [Text.Encoding]::UTF8.GetByteCount($body)
    }
    $boundary='SYNTHETIC inclusive end boundary'
    $messages+=@{id='synthetic-ai-boundary';sender='Synthetic Sender';timestamp='2026-11-21T23:59:59+08:00';type='text';content=$boundary}
    [void]$sourceBodies.Append($boundary);$bodyBytes += [Text.Encoding]::UTF8.GetByteCount($boundary)
    $messages+=@{id='synthetic-ai-before';sender='Synthetic Sender';timestamp='2026-11-19T23:59:59+08:00';type='text';content='SYNTHETIC excluded before'}
    $messages+=@{id='synthetic-ai-after';sender='Synthetic Sender';timestamp='2026-11-22T00:00:00+08:00';type='text';content='SYNTHETIC excluded after'}
    $fixture=@{version=1;conversations=@(
        @{id='synthetic-ai-main';name='SYNTHETIC AI main / 合成';kind='group';messages=$messages},
        @{id='synthetic-ai-other';name='SYNTHETIC AI other / 合成';kind='direct';messages=@(@{id='synthetic-other';sender='Synthetic Other';timestamp='2026-11-20T12:00:00+08:00';type='text';content='SYNTHETIC other excluded'})}
    )}
    [IO.File]::WriteAllText($fixturePath,($fixture|ConvertTo-Json -Depth 8),(New-Object Text.UTF8Encoding($false)))
    $sha=[Security.Cryptography.SHA256]::Create();try{$contentHash=[BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($sourceBodies.ToString()))).Replace('-','')}finally{$sha.Dispose()}
    $report.fixture=[ordered]@{path=$fixturePath;sha256=(Get-FileHash -LiteralPath $fixturePath -Algorithm SHA256).Hash;total=1104;expectedDateRangeCount=1101;expectedDateRangeBodyBytes=$bodyBytes;orderedContentSha256=$contentHash}
    $psi=New-Object Diagnostics.ProcessStartInfo
    $psi.FileName=Join-Path $root '.venv/Scripts/python.exe'
    $psi.Arguments=('-I -X utf8 "{0}" --report "{1}" --ready-file "{2}" --mode success --delay-seconds 20' -f (Join-Path $root 'scripts/ai_test_server.py'),$serverReport,$readyFile)
    $psi.WorkingDirectory=$session.Directory;$psi.UseShellExecute=$false;$psi.CreateNoWindow=$true
    $psi.RedirectStandardInput=$true;$psi.RedirectStandardOutput=$true;$psi.RedirectStandardError=$true
    $server=New-Object Diagnostics.Process;$server.StartInfo=$psi;Assert (Start-NativeUiServerProcess $server) 'Server failed to start'
    $serverHandle=$server.Handle;$serverStartTicks=$server.StartTime.ToUniversalTime().Ticks
    $report.server=[ordered]@{launcherPid=$server.Id;startTicks=$serverStartTicks;report=$serverReport;forced=$false;forcedTerminationPids=@();lifecyclePassed=$false}
    $serverOut=$server.StandardOutput.ReadToEndAsync();$serverErr=$server.StandardError.ReadToEndAsync()
    Wait-Until {if($server.HasExited){throw 'Owned synthetic server exited before readiness'};Test-Path -LiteralPath $readyFile} 15 'loopback server ready file' | Out-Null
    $ready=Read-NativeUiJsonFile $readyFile
    Assert ($ready.host -eq '127.0.0.1') 'Server is not loopback'
    $serverActual=Get-Process -Id $ready.pid
    $serverActualHandle=$serverActual.Handle
    $serverParent=Get-CimInstance Win32_Process -Filter "ProcessId = $($ready.pid)"
    Assert ($ready.pid -eq $server.Id -or $serverParent.ParentProcessId -eq $server.Id) 'Server ready PID is not the owned launcher or its direct child'
    Assert ($serverActual.StartTime.ToUniversalTime().Ticks -ge $serverStartTicks) 'Server ready PID predates the owned launcher'
    $serverOwned=$true
    $report.server.pid=$ready.pid;$report.server.actualStartTicks=$serverActual.StartTime.ToUniversalTime().Ticks
    $report.server.actualParentPid=$serverParent.ParentProcessId;$report.server.host=$ready.host;$report.server.port=$ready.port
    $report.stage='launch-actual-exe'
    $app=Start-NativeUiApp $session $fixturePath;$report.appProcessId=$app.Id
    if($Suite -eq 'SettingsRestart'){$null=New-SettingsRestartAppOwner $app 'openai-only-settings-save'}
    $handle=Wait-Until {$app.Refresh();if($app.HasExited){throw 'App exited before window'};if($app.MainWindowHandle -ne [IntPtr]::Zero){$app.MainWindowHandle}} 30 'actual WinUI window'
    [void][NativeUiEvidence]::SetForegroundWindow($handle);$window=$AE::FromHandle($handle)
    Wait-Observation {(All (ById $window 'ConversationList') $CT::ListItem).Count -eq @($fixture.conversations).Count} 40 'demo conversations' | Out-Null
    Register-NativeUiChildren $session;$report.observedDpi=[NativeUiEvidence]::GetDpiForWindow($handle)
    if($PackagedWorker){
        $workerExe=Join-Path (Split-Path -Parent $session.Executable) 'worker/WechatMemory.Worker.exe'
        Assert (Test-Path -LiteralPath $workerExe) 'Release worker EXE missing'
        Assert (-not (Test-Path -LiteralPath (Join-Path $session.Directory 'src')) -and -not (Test-Path -LiteralPath (Join-Path $session.Directory '.venv'))) 'Packaged test accidentally enabled source fallback'
        Assert (@($session.Workers|Where-Object {$_.CommandLine.Contains($workerExe)}).Count -gt 0) 'Actual UI child is not retained packaged worker'
        Assert (@($session.Workers|Where-Object {$_.CommandLine -match 'PythonWorker|\.venv'}).Count -eq 0) 'Source worker used in packaged acceptance'
        $report.packagedWorker=[ordered]@{path=$workerExe;sha256=(Get-FileHash -LiteralPath $workerExe -Algorithm SHA256).Hash;sourceFallbackAbsent=$true;actualOwnedChildVerified=$true}
    }
    Assert ((Requests) -eq 0) 'Startup sent unsolicited HTTP'
    Select-Tab 'AiTab';Assert ((Requests) -eq 0) 'Opening AI tab sent HTTP'
    $report.stage='import-real-picker'
    # Adapter retains the existing TaskStatus readiness predicate and adds a
    # new successful import-event baseline plus the exact conversation count.
    Import-FixturePicker
    $rows=@(All (ById $window 'ConversationList') $CT::ListItem)
    $main=@($rows | Where-Object {(Name $_) -match 'SYNTHETIC AI main'})
    Assert ($main.Count -eq 1) 'Synthetic main conversation not unique'
    $main[0].GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
    Wait-Observation {(Text 'MessageSummary') -match '50\s*/\s*1,?103'} 30 'synthetic first message page' | Out-Null
    if($Suite -eq 'SettingsRestart'){Register-SettingsRestartChildren $script:settingsRestartAppOwners[$script:settingsRestartAppOwners.Count-1]}
    Assert ((Requests) -eq 0) 'Import/conversation switch sent HTTP'
    Check 'startup-tab-import-conversation-zero-http' 'passed' ([ordered]@{requestCount=0;firstPage=(Text 'MessageSummary')})
    $report.stage='settings-real-dialog'
    if($Suite -eq 'Settings') {
        Configure-SettingsCatalogs
        Assert-SettingsUnsavedClose
    } elseif($Suite -eq 'SettingsRestart') {
        Invoke-SettingsRestart
    } else {
        Configure 0 $true
        Assert ((Requests) -eq 0) 'Settings save sent HTTP without consent'
        Check 'real-settings-profiles-no-auto-connect' 'passed' ([ordered]@{requestCount=0;model='synthetic-model';protocols=2;loopbackExplicit=$true;rememberKey=$false})
    }
    if($Suite -ne 'SettingsRestart') {
    # Applied date range + applied keyword, followed by deliberately UNAPPLIED
    # edits. AI must copy only the applied dates, and never the keyword.
    $report.stage='applied-unapplied-range'
    $appliedStartDate=Choose-Date 'StartDate' $script:FixtureContractStartDate
    $appliedEndDate=Choose-Date 'EndDate' $script:FixtureContractEndDate
    $appliedKeyword='SYNTHETIC row 0073'
    Set-Text (ById $window 'MessageSearch') $appliedKeyword;Click 'ApplyFilterButton'
    Wait-Observation {(Text 'MessageSummary') -match '1\s*/\s*1'} 25 'applied keyword single row' | Out-Null
    $appliedRangeLabel=Text 'RangeLabel'
    Assert ($appliedRangeLabel.Contains($script:FixtureContractStartDate.ToString('yyyy-MM-dd')) -and
        $appliedRangeLabel.Contains($script:FixtureContractEndDate.ToString('yyyy-MM-dd')) -and $appliedRangeLabel.Contains($appliedKeyword)) 'Applied range label does not match the exact fixture dates and keyword'
    $appliedEvidence=[ordered]@{startDate=$appliedStartDate.isoDate;endDate=$appliedEndDate.isoDate;keyword=$appliedKeyword;summary=Text 'MessageSummary';rangeLabel=$appliedRangeLabel}
    Check 'applied-filter-date-keyword-contract' 'passed' $appliedEvidence
    $unappliedEndDate=Choose-Date 'EndDate' $script:FixtureContractStartDate
    Set-Text (ById $window 'MessageSearch') 'UNAPPLIED SYNTHETIC NOTHING'
    Select-Tab 'AiTab';Click 'AiUseAppliedDatesButton'
    $rangeSummary=Text 'AiScopeSummary'
    Assert ($rangeSummary.Contains('2026-11-20') -and $rangeSummary.Contains('2026-11-21')) 'AI copied unapplied middle date'
    Check 'applied-not-unapplied-date-copy' 'passed' $rangeSummary
    if($Suite -eq 'Core') {
        foreach($protocol in 0,1) {
            if($protocol -eq 1){Configure 1}
            foreach($task in @('summary','extract','question')) {
                $cell=[ordered]@{protocol=$(if($protocol){'anthropic'}else{'openai'});task=$task;status='unverified';requestCountBefore=(Requests)}
                [void]$report.cells.Add($cell);$report.stage=$cell.protocol+'-'+$task
                try {
                    Server-Mode 'success';$before=Requests;Prepare $task
                    $consent=Text 'AiConsentSummary';$cell.preview=$consent;$cell.requestCountBeforeConsent=Requests
                    Assert ((Requests) -eq $before) 'Local preparation sent HTTP before consent'
                    Assert ($consent -match '1,?101 条消息' -and $consent -match (([regex]::Escape($bodyBytes.ToString('N0')))+' UTF-8')) ('Preview count/bytes mismatch: '+$consent)
                    Assert ($consent -match '最多 1 次请求' -and $consent.Contains('synthetic-model') -and $consent.Contains(('127.0.0.1:'+$ready.port))) 'Preview receiver/model/request budget mismatch'
                    Assert ($consent.Contains('完整') -and $consent.Contains('发送者、UTC 时间、类型、规范正文') -and $consent.Contains('不含转写')) 'Preview fields/coverage missing'
                    if($protocol -eq 0 -and $task -eq 'summary') {
                        $b=Confirm $false;Assert ((Requests) -eq $b) 'Declined confirmation sent HTTP'
                        Check 'declined-consent-zero-http' 'passed' ([ordered]@{before=$b;after=(Requests)})
                        Prepare $task
                        Show-Element (ById $window 'AiConsentSummary')
                        Shot '01-full-scope-before-consent.png' {(ById $window 'AiConfirmButton').Current.IsEnabled -and -not (ById $window 'AiConsentSummary').Current.IsOffscreen} 'Full 1101-row local scope awaiting consent, visible receiver/count/bytes'
                    }
                    [void](Confirm $true)
                    $status=Terminal;$cell.statusText=$status;$cell.coverage=Text 'AiCoverage';$cell.requestCountAfterConsent=Requests
                    Assert ($status.StartsWith('完成：')) ('Task did not complete: '+$status+' / '+$cell.coverage)
                    Assert ((Requests) -eq $before+1) 'Actual requests exceeded one-request consent plan'
                    Assert ($cell.coverage -match '完成请求 1/1' -and $cell.coverage -match '消息 1101/1101') 'Coverage ledger missing full message count'
                    $state=Server-State;$request=@($state.requests)[-1];$cell.request=$request
                    Assert ($request.allowlistPassed -and $request.authenticationPassed -and $request.terminalSent) 'Fake server observed unsupported/unfinished request'
                    $expectedPath=if($protocol){'/v1/messages'}else{'/v1/chat/completions'}
                    Assert ($request.path -eq $expectedPath) 'Protocol routed to wrong endpoint'
                    Show-Element (ById $window 'AiResultText')
                    Shot (('02-'+$cell.protocol+'-'+$task+'.png')) {(Text 'AiStatus').StartsWith('完成：') -and -not (ById $window 'AiResultText').Current.IsOffscreen} ('Completed '+$cell.protocol+' '+$task+' result visible')
                    if($protocol -eq 0 -and $task -eq 'summary') {
                        Click 'AiCopyButton';Wait-Observation {(Text 'AiFeedback') -eq '已复制 AI 结果。'} 5 'copy feedback' | Out-Null
                        $copied=[System.Windows.Forms.Clipboard]::GetText();Assert ($copied.Contains('合成') -and $copied -notmatch 'synthetic-only-not-a-secret|rowToken|scopeId') 'Clipboard result invalid or contains private identities'
                        Check 'copy-real-clipboard' 'passed' ([ordered]@{characters=$copied.Length})
                        $cell.saved=Save-Result 'completed-result.md'
                        # Verify citation's focus label is in the same row as exact
                        # M000001, not merely present somewhere in the context.
                        $beforeBrowser=[ordered]@{title=Text 'SelectedTitle';summary=Text 'MessageSummary';visible=@(Visible-Texts 'MessageList');query=(ById $window 'MessageSearch').GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value}
                        $citation=@(All $window $CT::Button | Where-Object {$_.Current.AutomationId -eq 'AiCitationButton' -and $_.Current.Name -eq '核对来源 M000001'})
                        Assert ($citation.Count -eq 1) 'Exact verified citation missing'
                        Show-Element $citation[0];Invoke-Element $citation[0]
                        Wait-Observation {(Text 'TaskStatus') -match '已打开经重新核验'} 20 'verified citation context' | Out-Null
                        $context=ById $window 'MessageContext';$contextRows=@(All $context $CT::ListItem)
                        $focused=@($contextRows|Where-Object {$texts=@(All $_ $CT::Text|ForEach-Object {Name $_});$texts -contains 'AI 引用目标'})
                        Assert ($focused.Count -eq 1) 'Context did not expose exactly one focusIndex row'
                        $focusTexts=@(All $focused[0] $CT::Text|ForEach-Object {Name $_})
                        Assert ($focusTexts -contains 'SYNTHETIC row 0000 中文😀') 'Citation focusIndex targeted wrong original message'
                        Shot '03-exact-citation-context.png' {(Visible-Texts 'MessageContext') -contains 'SYNTHETIC row 0000 中文😀'} 'Exact M000001 row with AI citation focus label visible'
                        Click 'AiReturnToBrowseButton';Wait-Observation {(Text 'TaskStatus') -match '已返回 AI 引用'} 10 'return from citation' | Out-Null
                        $afterBrowser=[ordered]@{title=Text 'SelectedTitle';summary=Text 'MessageSummary';visible=@(Visible-Texts 'MessageList');query=(ById $window 'MessageSearch').GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value}
                        Assert (($beforeBrowser|ConvertTo-Json -Depth 4 -Compress) -eq ($afterBrowser|ConvertTo-Json -Depth 4 -Compress)) 'Citation return changed original browser/filter/visible position'
                        Check 'citation-focusIndex-exact-and-return' 'passed' ([ordered]@{refId='M000001';focusRowText=$focusTexts;browserBefore=$beforeBrowser;browserAfter=$afterBrowser;requestCount=(Requests)})
                    }
                    $cell.status='passed'
                } catch {
                    $cell.status='failed';$cell.error=$_.Exception.Message
                    Check $report.stage 'failed' $cell.error
                    try{Shot ('99-'+$cell.protocol+'-'+$task+'.png') { $true } 'Failure evidence after terminal/local state'}catch{}
                }
            }
        }
        $restoredEndDate=Choose-Date 'EndDate' $script:FixtureContractEndDate
        Set-Text (ById $window 'MessageSearch') $appliedKeyword;Click 'ApplyFilterButton'
        Wait-Observation {(Text 'MessageSummary') -match '1\s*/\s*1'} 20 'restore applied original export filter' | Out-Null
        Save-OriginalExport 'original-filtered-export.md' 1
    } elseif($Suite -eq 'Edges') {
        Click 'ClearFilterButton';Wait-Observation {(Text 'MessageSummary') -match '50\s*/\s*1,?103'} 20 'unfiltered browser for concurrent paging' | Out-Null
        $aiStartDate=Choose-Date 'AiStartDate' $script:FixtureContractStartDate
        $aiEndDate=Choose-Date 'AiEndDate' $script:FixtureContractEndDate
        foreach($protocol in 0,1) {
            if($protocol -eq 1){Configure 1}
            foreach($mode in @('disconnect','refusal','no-usage','output-limit','cancel')) {
                if($mode -eq 'no-usage'){$taskForMode='question'}else{$taskForMode='summary'}
                $cell=[ordered]@{protocol=$(if($protocol){'anthropic'}else{'openai'});task=$mode;status='unverified'};[void]$report.cells.Add($cell)
                $report.stage=$cell.protocol+'-'+$mode
                try {
                    Server-Mode $(if($mode -eq 'cancel'){'delayed'}else{$mode})
                    $before=Requests;Prepare $taskForMode;$cell.preview=Text 'AiConsentSummary';Assert ((Requests) -eq $before) 'Preparation sent HTTP'
                    [void](Confirm $true);Wait-Until {(Requests) -eq $before+1} 10 'one authorized HTTP request' | Out-Null
                    if($mode -eq 'cancel') {
                        # Real browsing and conversation switch while HTTP is open.
                        $page=Text 'MessageSummary';Click 'NextMessageBatchButton'
                        Wait-Observation {(Text 'MessageSummary') -ne $page} 15 'real next page while HTTP running' | Out-Null
                        $cell.browserPageBefore=$page;$cell.browserPageAfter=Text 'MessageSummary'
                        $other=@(All (ById $window 'ConversationList') $CT::ListItem | Where-Object {(Name $_) -match 'SYNTHETIC AI other'})[0]
                        Assert $other.Current.IsEnabled 'Conversation disabled by AI HTTP operation';$other.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
                        Wait-Observation {(Text 'SelectedTitle').Contains('SYNTHETIC AI other')} 15 'other conversation during AI' | Out-Null
                        $frozen=Text 'AiScopeSummary';Assert ($frozen.Contains('SYNTHETIC AI main')) 'Generation scope silently changed on conversation switch'
                        $notices=@(All $window $CT::Text | ForEach-Object {Name $_});Assert (($notices -join '|').Contains('当前正在浏览另一会话')) 'Frozen-scope mismatch was not labelled'
                        $cell.browsedDuringHttp=$true;$cell.frozenScope=$frozen
                        Click 'AiCancelButton'
                        Wait-Observation {(ById $window 'AiSummaryButton').Current.IsEnabled} 15 'cancellation released operation' | Out-Null
                        $firstDraft=Text 'AiResultText';$status=Text 'AiStatus'
                        Wait-Observation {(Server-State).activeRequests -eq 0} 10 'server observed cancellation/peer closure' | Out-Null
                        Start-Sleep -Milliseconds 400
                        Assert ((Text 'AiResultText') -eq $firstDraft -and (Requests) -eq $before+1) 'Late text or a subsequent request landed after cancel'
                        $cell.noLateText=$true
                        $main=@(All (ById $window 'ConversationList') $CT::ListItem|Where-Object {(Name $_) -match 'SYNTHETIC AI main'})[0];$main.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
                        Wait-Observation {(Text 'SelectedTitle').Contains('SYNTHETIC AI main')} 15 'return main conversation' | Out-Null
                    } else {$status=Terminal}
                    $cell.statusText=$status;$cell.coverage=Text 'AiCoverage';$cell.requestCountBefore=$before;$cell.requestCountAfter=Requests
                    if($mode -eq 'no-usage') {
                        Assert ($status.StartsWith('完成：')) ('Legal no-usage terminal was not completed: '+$status)
                        Assert ((Text 'AiCoverage') -match '用量未知') 'Missing token counts were not shown as unknown'
                        $cell.usage='unknown';$cell.completed=$true
                    } else { Assert (-not $status.StartsWith('完成：')) 'Interrupted/limited/cancelled task was marked completed' }
                    Assert ((Requests) -eq $before+1) 'Workflow retried without new consent'
                    if($mode -ne 'no-usage' -and (Text 'AiResultText').Length -gt 0) {$cell.saved=Save-Result ($cell.protocol+'-'+$mode+'-draft.md') $true;Show-Element (ById $window 'AiResultText')}
                    else {$cell.draftDelivered=$false}
                    $cell.request=@((Server-State).requests)[-1]
                    if($mode -eq 'no-usage'){$shotReady={ (Text 'AiStatus').StartsWith('完成：') };$shotDescription='Valid complete result with explicit unknown usage'}else{$shotReady={ -not (Text 'AiStatus').StartsWith('完成：') };$shotDescription='Visible incomplete '+$cell.protocol+' '+$mode+' state'}
                    Shot ('04-'+$cell.protocol+'-'+$mode+'.png') $shotReady $shotDescription
                    $cell.status='passed'
                }catch{$cell.status='failed';$cell.error=$_.Exception.Message;Check $report.stage 'failed' $cell.error}
            }
        }
    } elseif($Suite -eq 'Guards') {
        foreach($protocol in 0,1){
            $label=if($protocol){'anthropic'}else{'openai'}
            if($protocol -eq 1){Configure 1}
            $report.stage=$label+'-authorization-invalidation'
            $before=Requests;Prepare 'summary'
            Set-Text (ById $window 'AiQuestionBox') ('SYNTHETIC changed question '+$label)
            Wait-Observation {-not(ById $window 'AiConfirmButton').Current.IsEnabled} 10 'question revokes ready authorization' | Out-Null
            Assert ((Requests) -eq $before) 'Changing question sent HTTP'
            Check ($label+'-question-edit-revokes-consent') 'passed' ([ordered]@{before=$before;after=(Requests);status=Text 'AiStatus'})
            Prepare 'summary';Click 'AiSettingsButton'
            $dialog=Wait-Observation {Get-UniqueSettingsDialogRoot -RequireProfileForm} 10 'settings for unsaved edit'
            $prefix=if($protocol){'AiAnthropic'}else{'AiOpenAi'}
            Set-Text (ById $dialog ($prefix+'OutputBudget')) '513'
            Dialog-Button 'AiSettingsDialog' '关闭'
            Wait-Observation {-not(ById $window 'AiConfirmButton').Current.IsEnabled -and -not(ById $window 'AiSummaryButton').Current.IsEnabled} 10 'unsaved config revokes confirmation and preparation' | Out-Null
            Assert ((Requests) -eq $before) 'Unsaved settings edit sent HTTP'
            Check ($label+'-unsaved-profile-edit-revokes-consent') 'passed' ([ordered]@{before=$before;after=(Requests);status=Text 'AiStatus';canPrepare=$false;canConfirm=$false})
            Configure $protocol
            Prepare 'summary';Import-FixturePicker
            Wait-Observation {(Text 'TaskStatus') -match '1,?104' -and -not(ById $window 'AiConfirmButton').Current.IsEnabled} 45 'reimport invalidates previous source consent' | Out-Null
            Assert ((Requests) -eq $before) 'Reimport sent model HTTP'
            Check ($label+'-source-reimport-revokes-consent') 'passed' ([ordered]@{before=$before;after=(Requests);status=Text 'AiStatus';canConfirm=$false})
            # Request a genuine multi-request plan through ordinary settings UI;
            # cancel in the first map stream to prove no later planned calls run.
            Configure $protocol $true '16000'
            $aiStartDate=Choose-Date 'AiStartDate' $script:FixtureContractStartDate
            $aiEndDate=Choose-Date 'AiEndDate' $script:FixtureContractEndDate
            Server-Mode 'delayed';Prepare 'summary'
            $preview=Text 'AiConsentSummary';$match=[regex]::Match($preview,'最多 (\d+) 次请求')
            Assert ($match.Success -and [int]$match.Groups[1].Value -gt 1) 'Cancellation scope did not produce a real multi-request plan'
            $planned=[int]$match.Groups[1].Value;$requestBefore=Requests
            [void](Confirm $true);Wait-Until {(Requests) -eq $requestBefore+1} 10 'first planned map request started' | Out-Null
            Click 'AiCancelButton';Wait-Observation {(ById $window 'AiSummaryButton').Current.IsEnabled} 15 'multichunk cancellation released task' | Out-Null
            $draft=Text 'AiResultText'
            Wait-Observation {(Server-State).activeRequests -eq 0} 10 'first stream naturally observed peer closure' | Out-Null
            Start-Sleep -Milliseconds 500
            Assert ((Requests) -eq $requestBefore+1 -and (Text 'AiResultText') -eq $draft) 'Cancellation allowed later planned request or late delta'
            Assert (-not(Text 'AiStatus').StartsWith('完成：')) 'Multichunk cancelled task marked completed'
            Check ($label+'-cancel-blocks-later-planned-requests') 'passed' ([ordered]@{plannedRequests=$planned;actualRequests=1;before=$requestBefore;after=(Requests);draftCharacters=$draft.Length;noLateText=$true;serverRequest=@((Server-State).requests)[-1]})
            Show-Element (ById $window 'AiStatus')
            Shot ('07-'+$label+'-multichunk-cancelled.png') {-not(Text 'AiStatus').StartsWith('完成：') -and -not(ById $window 'AiStatus').Current.IsOffscreen} 'Cancelled first of multi-request plan; no later HTTP or late text'
            Configure $protocol $true '1000000'
        }
    } elseif($Suite -eq 'Settings') {
        foreach($task in @('summary','extract','question')) {
            Invoke-SettingsTask 'openai' 'responses' $task 'synthetic-model-alternate'
        }
        $before=Requests;Configure 1
        Assert ((Requests) -eq $before) 'Switching active protocol triggered implicit catalog/chat requests'
        Invoke-SettingsTask 'anthropic' 'messages' 'summary' 'synthetic-model'
        # Verify both saved wire APIs, not just that a ComboBox selection changed.
        $before=Requests;$dialog=Open-SettingsDialog
        Select-Combo (ById $dialog 'AiActiveProtocol') 0
        Select-Combo (ById $dialog 'AiOpenAiApiKind') 0
        Save-SettingsDialog $dialog
        Assert ((Requests) -eq $before) 'Saving Chat Completions selection sent implicit HTTP'
        Invoke-SettingsTask 'openai' 'chat-completions' 'summary' 'synthetic-model-alternate'
        # From saved Chat Completions, an UNSAVED Responses choice must revoke
        # the existing ready authorization even after the editor is dismissed.
        $report.stage='settings-unsaved-api-revokes-consent'
        Assert-UnsavedSettingsRevokes 0 'api'
        Invoke-SettingsTask 'openai' 'responses' 'question' 'synthetic-model-alternate'
        foreach($protocol in 0,1) {
            $before=Requests;Configure $protocol
            Assert ((Requests) -eq $before) 'Opening/saving profile selection sent implicit HTTP'
            $report.stage='settings-unsaved-headers-'+$protocol
            Assert-UnsavedSettingsRevokes $protocol 'headers'
        }
        $state=Server-State
        Assert ([int]$state.modelListRequestCount -eq 3) 'Models were fetched automatically after the explicit discovery phase'
        Assert ([int]$state.modelGenerationRequestCount -eq 6) 'Settings suite generated outside the six explicit consent actions'
        Check 'settings-explicit-network-ledger' 'passed' ([ordered]@{explicitCatalogRequests=3;explicitGenerationRequests=6;automaticRequests=0;allRequestsAuthenticated=(@($state.requests|Where-Object {-not $_.authenticationPassed}).Count -eq 0);allCustomHeadersMatched=(@($state.requests|Where-Object {-not $_.customHeaderMatched -or -not $_.profileHeaderMatched}).Count -eq 0);allGenerationHistoryAbsent=(@($state.requests|Where-Object {$_.api -ne 'models' -and -not $_.historyAbsent}).Count -eq 0)})
        $report.unverified += @('Settings loading across a new app process/user/machine was not exercised; this suite checks same-process multiline save/reopen, isolated actual DPAPI CurrentUser header-only blobs and synthetic transports.')
    } else {
        # Cross-window retention: reset ordinary filters, select newest row,
        # advance >20 real cursor pages so its page is evicted, select a second.
        Click 'ClearFilterButton';Wait-Observation {(Text 'MessageSummary') -match '50\s*/\s*1,?103'} 20 'unfiltered first page' | Out-Null
        Toggle-On (ById $window 'AiSelectionMode')
        $boxes=@(All (ById $window 'MessageList') $CT::CheckBox|Where-Object {$_.Current.AutomationId -eq 'AiMessageCheckBox' -and -not $_.Current.IsOffscreen})
        Assert ($boxes.Count -gt 0) 'No real selectable message checkboxes';Toggle-On $boxes[0]
        Wait-Observation {(Text 'AiSelectionSummary') -match '已选 1 条'} 5 'first row selected' | Out-Null
        $firstFooter=Text 'MessageSummary'
        for($step=1;$step -le 21;$step++) {
            $last=Text 'MessageSummary';Click 'NextMessageBatchButton'
            Wait-Observation {(Text 'MessageSummary') -ne $last} 20 ('cursor page '+$step) | Out-Null
        }
        $boxes=@(All (ById $window 'MessageList') $CT::CheckBox|Where-Object {$_.Current.AutomationId -eq 'AiMessageCheckBox' -and -not $_.Current.IsOffscreen})
        Assert ($boxes.Count -gt 0) 'No selectable message after eviction';Toggle-On $boxes[0]
        Wait-Observation {(Text 'AiSelectionSummary') -match '已选 2 条'} 5 'two retained tokens' | Out-Null
        Select-Combo (ById $window 'AiScopeMode') 1
        $before=Requests;Prepare 'summary';$preview=Text 'AiConsentSummary'
        Assert ($preview -match '共 2 条消息' -and $preview.Contains('不混入日期')) 'Selection lost evicted token or mixed in dates'
        Assert ((Requests) -eq $before) 'Selection preparation sent HTTP'
        [void](Confirm $true);$status=Terminal;Assert ($status.StartsWith('完成：')) ('Selection analysis failed: '+$status)
        Check 'selected-token-cross-21-pages' 'passed' ([ordered]@{before=$firstFooter;after=(Text 'MessageSummary');preview=$preview;beforeRequests=$before;afterRequests=(Requests);pages=21})
        Show-Element (ById $window 'AiResultText');Shot '05-selected-after-21-pages.png' {(Text 'AiStatus').StartsWith('完成：')} 'Two explicitly selected rows retained after 21 cursor pages'
        Save-OriginalExport 'original-export-not-ai-selection.md' 1103
    }
    }
    $report.stage='final-safety'
    $s=Server-State
    Assert ($s.rejectedCount -eq 0 -and $s.redirectTargetCount -eq 0 -and $s.unknownPathCount -eq 0) 'Server observed rejected/redirect/unknown requests'
    if($Suite -eq 'SettingsRestart') {
        Assert ($s.requestCount -eq 0 -and $s.modelListRequestCount -eq 0 -and $s.modelGenerationRequestCount -eq 0) 'Settings restart suite made a synthetic HTTP request'
        Assert ($report.restartPersistence -ceq 'verified' -and $report.restartPersistence -is [string]) 'Settings restart persistence did not reach its explicit verified string state'
    }
    $report.finalRequestCount=$s.requestCount
    $report.ok=@($report.cells|Where-Object {$_.status -eq 'failed'}).Count -eq 0 -and @($report.checks|Where-Object {$_.status -eq 'failed'}).Count -eq 0 -and ($Suite -ne 'SettingsRestart' -or $report.restartPersistence -ceq 'verified')
} catch {
    $report.error=$_.Exception.Message;$report.errorLocation=$_.InvocationInfo.PositionMessage;$report.errorStack=$_.ScriptStackTrace
    Check $report.stage 'failed' $report.error
    try{if($window){Shot '99-initialization-failure.png' {$true} 'Failure at current stable UI state'}}catch{}
} finally {
    # Picker cancellation is cached across primary failure and cleanup. Never
    # repeat Escape or turn a failed keyboard submission into a second attempt.
    $pickerCleanupFailed=$false;$report.pickerCancellationEvidence=@()
    try{if($window -and -not $session.App.HasExited){
        foreach($ownedPicker in $script:ownedKeyboardPickers) {
            $cancellation=Cancel-OwnedPicker $ownedPicker;$report.pickerCancellationEvidence+=@($cancellation)
            if(-not $cancellation.closed -or $null -ne $cancellation.error){$pickerCleanupFailed=$true}
        }
        $foreground=[NativeUiEvidence]::GetForegroundWindow()
        $knownPickerForeground=@($script:ownedKeyboardPickers|Where-Object {$_.hwnd -eq $foreground.ToInt64()}).Count -gt 0
        $fg=$AE::FromHandle($foreground)
        # Preserve non-picker dialog cleanup, but never use its generic SendKeys
        # fallback on a known picker or after an unproven picker cancellation.
        if(-not $pickerCleanupFailed -and -not $knownPickerForeground -and $fg.Current.ProcessId -eq $session.App.Id){[System.Windows.Forms.SendKeys]::SendWait('{ESC}');Start-Sleep -Milliseconds 200}
        if(ById $window 'AiCancelButton'){Invoke-Element (ById $window 'AiCancelButton');Start-Sleep -Milliseconds 300}
    }}catch{$pickerCleanupFailed=$true;Check 'owned-picker-cleanup' 'failed' $_.Exception.Message}
    # Edges injects HTTP/SDK failures, not worker faults. Every suite still
    # requires each held worker to exit 0 before harness fallback, with no force.
    if($Suite -eq 'SettingsRestart' -and $script:settingsRestartAppOwners.Count -gt 0) {
        $lastOwner=$script:settingsRestartAppOwners[$script:settingsRestartAppOwners.Count-1]
        if(-not $lastOwner.Record.naturalExit) {
            try {Close-SettingsRestartApp $lastOwner.Record.phase}
            catch {$report.ok=$false;Check ('settings-restart-cleanup-close-'+$lastOwner.Record.phase) 'failed' 'Graceful restart cleanup failed; see held-process diagnostics.'}
        }
        if(@($script:settingsRestartAppOwners|Where-Object {-not $_.Record.naturalExit}).Count -gt 0){$report.ok=$false}
    }
    Complete-NativeUiSession $session $report -ExpectedWorkerExits @()
    if($pickerCleanupFailed){$report.ok=$false;$report.lifecyclePassed=$false;Check 'owned-picker-cancellation-lifecycle' 'failed' 'Owned picker cancellation was not proven; see cached evidence'}
    try {
        $logDirectory=Join-Path (Split-Path -Parent $session.Executable) 'logs'
        $logFiles=@();$logBytes=0
        if(Test-Path -LiteralPath $logDirectory){$logFiles=@(Get-ChildItem -LiteralPath $logDirectory -Recurse -File)}
        foreach($file in $logFiles) {
            $bytes=[IO.File]::ReadAllBytes($file.FullName);$logBytes+=$bytes.Length
            $utf8=[Text.Encoding]::UTF8.GetString($bytes);$utf16=[Text.Encoding]::Unicode.GetString($bytes)
            foreach($canary in @('synthetic-only-not-a-secret','synthetic-header','openai-synthetic-profile','anthropic-synthetic-profile','synthetic-extra')) {
                Assert (-not $utf8.Contains($canary) -and -not $utf16.Contains($canary)) 'Application logs contain a synthetic secret canary (value withheld)'
            }
        }
        Check 'isolated-app-logs-no-secret-canaries' 'passed' ([ordered]@{files=$logFiles.Count;bytes=$logBytes;secretValuesLogged=$false})
    }catch{$report.ok=$false;Check 'isolated-app-logs-no-secret-canaries' 'failed' 'Synthetic secret-canary log verification failed (values withheld)'}
    if($null -ne $server) {
        try {
            if(-not $server.HasExited){
                try{Send-ServerControl '{"command":"shutdown"}'}finally{$server.StandardInput.BaseStream.Close()}
            }
        }catch{$report.ok=$false;$report.server.controlShutdownFailed=$true}
        try {
            $natural=$server.WaitForExit(15000);$report.server.naturalExit=$natural
            if(-not $natural){$report.server.forced=$true;$report.server.forcedTerminationPids+=@($server.Id);$server.Kill();[void]$server.WaitForExit(5000)}
            $report.server.exitCode=$server.ExitCode
            $actualNatural=$false
            if($serverOwned){
                $actualNatural=$serverActual.WaitForExit(5000)
                if(-not $actualNatural -and -not $serverActual.HasExited){
                    # This held process was verified as our launcher's child.
                    $report.server.forced=$true;$report.server.forcedTerminationPids+=@($serverActual.Id)
                    $serverActual.Kill();[void]$serverActual.WaitForExit(5000)
                }
            }
            $report.server.actualProcessNaturalExit=$actualNatural
            $report.server.remainingOwnedPids=@()
            if(-not $server.HasExited){$report.server.remainingOwnedPids+=@($server.Id)}
            if($serverOwned -and -not $serverActual.HasExited){$report.server.remainingOwnedPids+=@($serverActual.Id)}
            Assert ($serverOut.Wait(5000) -and $serverErr.Wait(5000)) 'Owned server output did not close within its cleanup bound'
            $report.server.stderrEmpty=($serverErr.Result.Length -eq 0);$report.server.stderrCharacters=$serverErr.Result.Length
            $report.server.stdoutJsonl=Join-Path $session.Output 'server-stdout.jsonl'
            [IO.File]::WriteAllText($report.server.stdoutJsonl,$serverOut.Result,(New-Object Text.UTF8Encoding($false)))
            $events=@($serverOut.Result -split "`n"|Where-Object {$_.Trim().Length -gt 0}|ForEach-Object {$_|ConvertFrom-Json})
            # Keep the historical numeric stdout-event check distinct from the
            # server report's bounded error array and unbounded total error count.
            $report.server.controlErrors=@($events|Where-Object {$_.type -notin @('ready','configured','status','stopped')}).Count
            $final=Server-State;$report.server.stopped=$final.stopped;$report.server.activeRequests=$final.activeRequests;$report.server.requestCount=$final.requestCount
            $report.server.reportControlCount=$final.controlCount
            $report.server.reportControlErrorCount=$final.controlErrorCount
            $report.server.reportControlErrors=@($final.controlErrors)
            $report.server.lifecyclePassed=$natural -and $actualNatural -and -not $report.server.forced -and $server.ExitCode -eq 0 -and $final.stopped -and $final.activeRequests -eq 0 -and $report.server.stderrEmpty -and $report.server.controlErrors -eq 0 -and $final.controlErrorCount -eq 0 -and @($final.controlErrors).Count -eq 0
        }catch{$report.ok=$false;$report.serverCleanupFailed=$true;$report.server.lifecyclePassed=$false}
        $report.lifecyclePassed=$report.lifecyclePassed -and $report.server.lifecyclePassed
        $report.forcedTerminationPids+=@($report.server.forcedTerminationPids)
        $report.remainingOwnedPids+=@($report.server.remainingOwnedPids)
        $report.noResidualOwnedProcesses=$report.remainingOwnedPids.Count -eq 0
        if(-not $report.lifecyclePassed){$report.ok=$false;if($report.stage -eq 'done'){$report.stage='server-cleanup'}}
    }
    foreach($key in $environmentSecrets.Keys){[Environment]::SetEnvironmentVariable($key,$environmentSecrets[$key],'Process')}
    $report.environmentRestored=@($session.Environment.Keys|Where-Object {-not [StringComparer]::Ordinal.Equals([Environment]::GetEnvironmentVariable($_,'Process'),$session.Environment[$_])}).Count -eq 0
    $report.credentialEnvironmentRestored=@($environmentSecrets.Keys|Where-Object {-not [StringComparer]::Ordinal.Equals([Environment]::GetEnvironmentVariable($_,'Process'),$environmentSecrets[$_])}).Count -eq 0
    $report.clipboardCaptured=[bool]$session.ClipboardCaptured
    if(-not $report.environmentRestored -or -not $report.credentialEnvironmentRestored -or -not $report.clipboardRestored){$report.ok=$false;Check 'environment-and-clipboard-restoration' 'failed' 'Synthetic run did not restore its captured process environment and clipboard'}
    else{Check 'environment-and-clipboard-restoration' 'passed' ([ordered]@{environmentRestored=$true;credentialEnvironmentRestored=$true;clipboardRestored=$true;valuesRecorded=$false})}
    if(-not $report.ok -and $report.stage -eq 'done'){$report.stage='final-safety'}
    $report.completedUtc=[DateTime]::UtcNow.ToString('o');$report.scriptExitCode=$(if($report.ok){0}else{1})
    [IO.File]::WriteAllText((Join-Path $session.Output 'report.json'),($report|ConvertTo-Json -Depth 18),(New-Object Text.UTF8Encoding($false)))
    [ordered]@{ok=$report.ok;scriptExitCode=$report.scriptExitCode;report=(Join-Path $session.Output 'report.json');stage=$report.stage;error=$report.error;cells=@($report.cells|ForEach-Object {[ordered]@{protocol=$_.protocol;task=$_.task;status=$_.status;error=$_.error}});lifecyclePassed=$report.lifecyclePassed;server=$report.server}|ConvertTo-Json -Depth 6
}
if(-not $report.ok){exit 1}
