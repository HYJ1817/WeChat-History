param([Parameter(Mandatory=$true)][string]$Scripts,[Parameter(Mandatory=$true)][string]$Scratch)
$Mode='Logic';$RunTag='maintained';[Console]::OutputEncoding=New-Object Text.UTF8Encoding($false)
$ErrorActionPreference='Stop'
# A Windows PowerShell child can inherit only PowerShell 7 module paths on CI.
# Import its own built-in utility module rather than depending on ambient paths.
Import-Module (Join-Path $PSHOME 'Modules/Microsoft.PowerShell.Utility/Microsoft.PowerShell.Utility.psd1') -ErrorAction Stop
$repo=Split-Path -Parent $Scripts;$evidence=$Scratch
if(Test-Path -LiteralPath $Scratch){throw 'Readiness scratch must be new'};[void][IO.Directory]::CreateDirectory($Scratch)
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$AE=[System.Windows.Automation.AutomationElement];$TS=[System.Windows.Automation.TreeScope];$CT=[System.Windows.Automation.ControlType]
$asts=@{};$parse=@()
foreach($name in @('Test-NativeAiAssistant.ps1','NativeUiTest.Common.ps1')) {
    $tokens=$null;$errors=$null;$path=Join-Path $repo ('scripts\'+$name)
    $ast=[Management.Automation.Language.Parser]::ParseFile($path,[ref]$tokens,[ref]$errors)
    $parse+=@([ordered]@{file=$name;errorCount=@($errors).Count;errors=@($errors|ForEach-Object {$_.Message});sha256=(Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash})
    if(@($errors).Count){throw 'Source parse failed'}
    $asts[$name]=$ast
}
$functions=@{}
foreach($ast in $asts.Values){foreach($node in $ast.FindAll({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst]},$true)){$functions[$node.Name]=$node.Extent.Text}}
# Load function definitions only. Never dot-source the acceptance script or its
# session/server/process preparation. Tests have no live-app/native input path.
if($Mode -eq 'Compile') {
    . ([scriptblock]::Create($functions['Initialize-PickerKeyboard']))
    Initialize-PickerKeyboard
    $result=[ordered]@{mode=$Mode;psVersion=$PSVersionTable.PSVersion.ToString();parse=$parse;nativeInteropCompiled=$true;sendInputSize=[NativeUiPickerKeyboard]::InputSize();nativeCalls=0;applicationLaunches=0;networkCalls=0}
    if($result.sendInputSize -ne 40){throw 'Unexpected x64 SendInput structure layout'}
    $result.passed=$true
} else {
    Add-Type @'
using System;
using System.Collections;
using System.Collections.Generic;
public class FakePickerElement {
    public static List<string> Reads=new List<string>(); public Hashtable Props=new Hashtable(); public string ThrowProperty; public Exception FaultException; public object Runtime; public bool RuntimeDrift,ClassDrift,QueryNull,QueryThrows; public int RuntimeReads,ClassReads,Queries,QueryDelayMs; public static object AllowedCondition; public FakePickerElement Parent; public FakePickerElement[] Children=new FakePickerElement[0];
    public object GetCurrentPropertyValue(object p,bool noDefault) { string k=(string)p.GetType().GetProperty("ProgrammaticName").GetValue(p,null); if(!noDefault)throw new Exception("UIA default values prohibited"); Reads.Add((Runtime is int[] && ((int[])Runtime).Length>1?((int[])Runtime)[1].ToString():"unknown")+":"+k); if(k.EndsWith(".ClassNameProperty") && ClassDrift && ++ClassReads>1)return "Changed"; if(k==ThrowProperty)throw (FaultException??new Exception("Synthetic UIA read failure")); return Props[k]; }
    public object GetRuntimeId() { RuntimeReads++;return RuntimeDrift && RuntimeReads>1 ? new int[] {42,999} : Runtime; }
    public FakePickerElement[] FindAll(object scope,object condition) { Queries++;if(scope.ToString()!="Descendants" || !Object.ReferenceEquals(condition,AllowedCondition))throw new Exception("Only complete TrueCondition descendants snapshots are permitted");if(QueryDelayMs>0)System.Threading.Thread.Sleep(QueryDelayMs);if(QueryThrows)throw new Exception("SYNTHETIC query failure");return QueryNull?null:Children; }
}
public static class NativeUiEvidence {
    public static long Foreground=100; public static bool SetForegroundAllowed=true; public static Dictionary<long,long> Owners=new Dictionary<long,long>();
    public static bool IsWindow(IntPtr h) { return NativeUiPickerKeyboard.Classes.ContainsKey(h.ToInt64()); }
    public static IntPtr GetWindow(IntPtr h,uint c) { return new IntPtr(Owners.ContainsKey(h.ToInt64())?Owners[h.ToInt64()]:0); }
    public static IntPtr GetForegroundWindow() { return new IntPtr(Foreground); }
    public static bool SetForegroundWindow(IntPtr h) { if(SetForegroundAllowed)Foreground=h.ToInt64(); return SetForegroundAllowed; }
}
public static class NativeUiPickerKeyboard {
    public class ThreadInfo { public uint threadId=555,processId=321; }
    public class FocusInfo { public bool attachAttempted=true,attached=true,snapshotSucceeded=true,detached=true; public long hwndFocus=110; }
    public class InputInfo { public int requested,inserted; }
    public class MessageInfo { public bool apiSucceeded=true; public long result=0; public int win32Error=0; }
    public static Dictionary<long,string> Classes=new Dictionary<long,string>(); public static Dictionary<long,long> Parents=new Dictionary<long,long>(); public static Dictionary<long,int> ControlIds=new Dictionary<long,int>();
    public static List<string> Events=new List<string>(); public static long FocusHwnd=110; public static bool Visible=true,EscapeHides=true,EnterHides=true,AttachOk=true,SnapshotOk=true,DetachOk=true,DriftOnCharacter=false,PartialCharacter=false; public static long WrongPidHwnd=0;
    public static ThreadInfo Thread(long h) { return new ThreadInfo {processId=(uint)(h==WrongPidHwnd?999:321)}; }
    public static string Class(long h) { return Classes[h]; }
    public static long Parent(long h) { return Parents.ContainsKey(h)?Parents[h]:0; }
    public static bool IsChild(IntPtr p,IntPtr c) { long n=c.ToInt64();for(int i=0;i<16;i++){n=Parent(n);if(n==p.ToInt64())return true;if(n==0)return false;}return false; }
    public static int GetDlgCtrlID(IntPtr h) { return ControlIds.ContainsKey(h.ToInt64())?ControlIds[h.ToInt64()]:0; }
    public static bool IsWindowVisible(IntPtr h) { return h.ToInt64()==100?Visible:Classes.ContainsKey(h.ToInt64()); }
    public static bool IsWindowEnabled(IntPtr h) { return true; }
    public static bool IsHungAppWindow(IntPtr h) { return false; }
    public static FocusInfo Focus(uint t) { return new FocusInfo {attached=AttachOk,snapshotSucceeded=SnapshotOk,detached=DetachOk,hwndFocus=FocusHwnd}; }
    public static long QuickFocus(uint t) { return FocusHwnd; }
    static InputInfo Input(string s,int n) { Events.Add(s); return new InputInfo {requested=n,inserted=n}; }
    public static InputInfo SelectAll() { return Input("CtrlA",4); }
    public static InputInfo Character(char c) { var r=Input("char:"+c,2); if(DriftOnCharacter)FocusHwnd=888; if(PartialCharacter)r.inserted=1; return r; }
    public static InputInfo Enter() { var r=Input("Enter",2); if(EnterHides){Visible=false;NativeUiEvidence.Foreground=900;} return r; }
    public static InputInfo Escape() { var r=Input("Escape",2); if(EscapeHides){Visible=false;NativeUiEvidence.Foreground=900;} return r; }
    public static MessageInfo ProbeResponse(long h) { return new MessageInfo(); }
    public static MessageInfo CancelClick(long h) { Events.Add("CancelBmClick");Visible=false;NativeUiEvidence.Foreground=900;return new MessageInfo(); }
}
'@
    $names=@('Assert','Test-ClickStaleException','Set-UiIdentityFailure','Get-UiTypedProperty','Get-UiCurrentProperty','Get-UiRuntimeId','Get-UiRequiredIdentity',
        'Select-NativeUiOwnedPicker','Select-NativeUiFilenameField','Initialize-PickerKeyboard','Assert-PickerNativeOwner','Assert-PickerContinuity','Picker-Identity','Get-PickerReadinessRoot',
        'Get-PickerDiagnosticLiveRoot','Get-PickerDiagnosticOwnerHwnd','Get-PickerDiagnosticRootSnapshot','Get-PickerReadinessDiagnostic','Get-PickerDiagnosticTypedProperty','Get-PickerHostMetadata','Get-PickerHostBooleanMetadata','Get-PickerFilenameAncestry','Assert-PickerHostNative','Wait-PickerFilenameField',
        'Get-PickerRawParent','Get-PickerFocusedElement','Get-PickerElementFromHandle','Get-PickerFocusObservation','Test-PickerDualFocus','Assert-PickerInputFocus','Assert-PickerInputCount',
        'Test-PickerDeparture','Get-PickerWindowState','Get-PickerUnexpectedModal','Assert-PickerCancelButton','Get-PickerResponseMetadata','Cancel-OwnedPicker',
        'Assert-PickerTargetPath','Get-PickerSemanticCompletion','Wait-PickerKeyboardCompletion','Picker-Path')
    foreach($name in $names){if($functions.ContainsKey($name)){. ([scriptblock]::Create($functions[$name]))}elseif($name -cne 'Get-PickerHostBooleanMetadata'){throw 'Missing actual helper'}}
    function Get-OwnedPickerCandidates { return $script:picker }
    function Get-PickerRawParent($element) { return $element.Parent }
    function Get-PickerFocusedElement {
        $script:focusReads++
        if($script:focusDrift -and $script:focusReads -ge 2){return $script:search}
        return $script:focusedElement
    }
    function Get-PickerElementFromHandle([long]$hwnd) { return $script:elements[[int]$hwnd] }
    function Get-PickerImportEventCount { return $script:importEvents }
    function All { return @($script:conversationItems) }
    function ById { return $null }
    function Text { return '1,104' }
    $sourceSemantic=${function:Get-PickerSemanticCompletion}.ToString()
    function New-FakeElement([long]$h,[string]$id,[string]$class,$type) {
        $e=New-Object FakePickerElement;$e.Runtime=[int[]]@(42,[int]$h)
        foreach($pair in @(@('AutomationElementIdentifiers.ControlTypeProperty',$type),@('AutomationElementIdentifiers.AutomationIdProperty',$id),@('AutomationElementIdentifiers.ClassNameProperty',$class),@('AutomationElementIdentifiers.NativeWindowHandleProperty',[int]$h),@('AutomationElementIdentifiers.ProcessIdProperty',[int]321),@('AutomationElementIdentifiers.IsEnabledProperty',$false),@('AutomationElementIdentifiers.IsOffscreenProperty',$false),@('AutomationElementIdentifiers.IsKeyboardFocusableProperty',$false))) {$e.Props[$pair[0]]=$pair[1]}
        return $e
    }
    function Reset-Case([string]$id='4444',[switch]$SaveTopology) {
        [FakePickerElement]::AllowedCondition=[System.Windows.Automation.Condition]::TrueCondition;[FakePickerElement]::Reads.Clear();[NativeUiPickerKeyboard]::Classes.Clear();[NativeUiPickerKeyboard]::Parents.Clear();[NativeUiPickerKeyboard]::ControlIds.Clear();[NativeUiEvidence]::Owners.Clear();[NativeUiPickerKeyboard]::Events.Clear()
        [NativeUiEvidence]::Foreground=100;[NativeUiEvidence]::SetForegroundAllowed=$true
        [NativeUiPickerKeyboard]::Visible=$true;[NativeUiPickerKeyboard]::EscapeHides=$true;[NativeUiPickerKeyboard]::EnterHides=$true
        [NativeUiPickerKeyboard]::AttachOk=$true;[NativeUiPickerKeyboard]::SnapshotOk=$true;[NativeUiPickerKeyboard]::DetachOk=$true;[NativeUiPickerKeyboard]::FocusHwnd=110
        [NativeUiPickerKeyboard]::DriftOnCharacter=$false;[NativeUiPickerKeyboard]::PartialCharacter=$false;[NativeUiPickerKeyboard]::WrongPidHwnd=0
        foreach($p in @(@(100,'#32770'),@(110,'Edit'),@(120,'ComboBox'),@(130,'Button'),@(140,'SearchEditBox'),@(900,'Main'))) {[NativeUiPickerKeyboard]::Classes[[long]$p[0]]=[string]$p[1]}
        [NativeUiPickerKeyboard]::Parents[110]=120;[NativeUiPickerKeyboard]::Parents[120]=100;[NativeUiPickerKeyboard]::Parents[130]=100;[NativeUiPickerKeyboard]::Parents[140]=100;[NativeUiEvidence]::Owners[100]=900;[NativeUiPickerKeyboard]::ControlIds[130]=2
        $script:rootElement=New-FakeElement 100 '' '#32770' $CT::Window
        $script:edit=New-FakeElement 110 $id 'Edit' $CT::Pane
        $script:combo=if($SaveTopology){New-FakeElement 120 'FileNameControlHost' 'AppControlHost' $CT::Pane}else{New-FakeElement 120 $id 'ComboBox' $CT::Pane}
        $script:cancel=New-FakeElement 130 '2' 'Button' $CT::Button;$script:search=New-FakeElement 140 'SearchEditBox' 'SearchEditBox' $CT::Edit
        $edit.Parent=$combo;$combo.Parent=$rootElement;$cancel.Parent=$rootElement;$search.Parent=$rootElement
        $rootElement.Children=[FakePickerElement[]]@($edit,$combo,$cancel,$search)
        $script:elements=@{100=$rootElement;110=$edit;120=$combo;130=$cancel;140=$search}
        $script:picker=[pscustomobject]@{hwnd=[long]100;pid=[int]321;ownerHwnd=[long]900;runtimeId=[int[]]@(42,100);title='Open';ownerVerifiedBy='process-id';element=$rootElement;titlePattern='Open';cancelButton=$null;filenameHost=$null}
        $start=[DateTime]::Parse('2026-12-01T00:00:00Z').ToUniversalTime()
        $script:session=[pscustomobject]@{App=[pscustomobject]@{Id=[int]321;HasExited=$false;StartTime=$start;MainWindowHandle=[IntPtr]900};AppStartTicks=$start.Ticks;Executable=(Join-Path $evidence 'scratch\app.exe')}
        $script:report=[ordered]@{pickerEvidence=(New-Object Collections.ArrayList)};$script:pickerCancelCache=@{};$script:focusReads=0;$script:focusDrift=$false;$script:focusedElement=$edit
        $script:pickerRoot=Join-Path $evidence ('scratch-'+$RunTag);$script:fixture=[pscustomobject]@{conversations=@(1,2)};$script:importEvents=1;$script:conversationItems=@(1,2)
        Set-Item -Path Function:Get-PickerSemanticCompletion -Value ([scriptblock]::Create($script:sourceSemantic))
    }
    function Resolve-CaseHost { $entry=[ordered]@{filenameReadiness=$null;fieldIdentity=$null};$field=Wait-PickerFilenameField $picker $entry ([DateTime]::UtcNow.AddSeconds(20));return [pscustomobject]@{field=$field;evidence=$entry} }
    function Must-Reject([scriptblock]$body) { $rejected=$false;try{& $body | Out-Null}catch{$rejected=$true};if(-not $rejected){throw 'Expected fail-closed rejection'} }
    $checks=New-Object Collections.ArrayList
    function Case([string]$caseName,[scriptblock]$body) {
        try{& $body;[void]$checks.Add([ordered]@{name=$caseName;passed=$true})}catch{[void]$checks.Add([ordered]@{name=$caseName;passed=$false;error=$_.Exception.Message;location=$_.InvocationInfo.PositionMessage;stack=$_.ScriptStackTrace})}
    }
    # Scratch is new, ordinary, and kept under this new evidence root only.
    if(Test-Path -LiteralPath (Join-Path $evidence ('scratch-'+$RunTag))){throw 'Refusing to reuse test scratch directory'}
    [void][IO.Directory]::CreateDirectory((Join-Path $evidence ('scratch-'+$RunTag)))
    foreach($id in @('1148','1001','4444')) { Case ('dynamic-open-host-'+$id) { Reset-Case $id;$r=Resolve-CaseHost;Assert ($r.field.automationId -ceq $id -and $r.evidence.filenameReadiness.ancestry.nativeComboRole) 'Arbitrary host ID not resolved' } }
    Case 'dynamic-save-filename-role-AppControlHost' { Reset-Case '8765' -SaveTopology;$r=Resolve-CaseHost;Assert ($r.evidence.filenameReadiness.ancestry.uiaFilenameRole) 'Save role not proven' }
    Case 'Pane-focusable-false-enabled-false-actual-focus-proves-ready' {Reset-Case;$r=Resolve-CaseHost;$p=Test-PickerDualFocus $picker $r.field;Assert ($p.verified -and -not $r.field.isKeyboardFocusable -and -not $r.field.isEnabled) 'Natural focus incorrectly gated on metadata'}
    Case 'zero-host-rejected' {Reset-Case;$rootElement.Children=[FakePickerElement[]]@($combo,$cancel,$search);Must-Reject {Resolve-CaseHost}}
    Case 'ambiguous-host-rejected' {Reset-Case;$rootElement.Children+=$edit;Must-Reject {Resolve-CaseHost}}
    Case 'unknown-classification-rejected-with-status' {Reset-Case;$search.Props['AutomationElementIdentifiers.ClassNameProperty']=$AE::NotSupported;Must-Reject {Resolve-CaseHost}}
    Case 'unknown-required-host-id-rejected' {Reset-Case;$edit.Props['AutomationElementIdentifiers.AutomationIdProperty']=$AE::NotSupported;Must-Reject {Resolve-CaseHost}}
    Case 'null-required-host-process-rejected' {Reset-Case;$edit.Props['AutomationElementIdentifiers.ProcessIdProperty']=$null;Must-Reject {Resolve-CaseHost}}
    Case 'wrong-type-required-host-process-rejected' {Reset-Case;$edit.Props['AutomationElementIdentifiers.ProcessIdProperty']='321';Must-Reject {Resolve-CaseHost}}
    Case 'UIA-property-throw-rejected' {Reset-Case;$edit.ThrowProperty='AutomationElementIdentifiers.ClassNameProperty';Must-Reject {Resolve-CaseHost}}
    Case 'truncated-snapshot-rejected' {Reset-Case;$rootElement.Children=[FakePickerElement[]](@($edit,$combo,$cancel)+(@($search)*254));Must-Reject {Resolve-CaseHost}}
    Case 'native-host-wrong-pid-rejected' {Reset-Case;[NativeUiPickerKeyboard]::WrongPidHwnd=110;Must-Reject {Resolve-CaseHost}}
    Case 'native-host-not-picker-child-rejected' {Reset-Case;[NativeUiPickerKeyboard]::Parents[120]=900;Must-Reject {Resolve-CaseHost}}
    Case 'native-host-not-Edit-rejected' {Reset-Case;[NativeUiPickerKeyboard]::Classes[110]='Other';Must-Reject {Resolve-CaseHost}}
    Case 'missing-UIA-filename-role-rejected' {Reset-Case;$combo.Props['AutomationElementIdentifiers.ClassNameProperty']='Other';Must-Reject {Resolve-CaseHost}}
    Case 'missing-native-combo-role-rejected' {Reset-Case;[NativeUiPickerKeyboard]::Classes[120]='Other';Must-Reject {Resolve-CaseHost}}
    Case 'UIA-ancestor-cycle-rejected' {Reset-Case;$combo.Parent=$combo;Must-Reject {Resolve-CaseHost}}
    Case 'picker-owner-drift-rejected' {Reset-Case;[NativeUiEvidence]::Owners[100]=901;Must-Reject {Resolve-CaseHost}}
    Case 'picker-start-time-drift-rejected' {Reset-Case;$session.AppStartTicks++;Must-Reject {Resolve-CaseHost}}
    Case 'picker-runtime-drift-rejected' {Reset-Case;$rootElement.Runtime=[int[]]@(42,999);Must-Reject {Resolve-CaseHost}}
    foreach($kind in @('native-focus','attach','snapshot','detach','uia-drift','foreground')) {Case ('dual-focus-fails-closed-'+$kind) {
        Reset-Case;$r=Resolve-CaseHost
        switch($kind){'native-focus'{[NativeUiPickerKeyboard]::FocusHwnd=140};'attach'{[NativeUiPickerKeyboard]::AttachOk=$false};'snapshot'{[NativeUiPickerKeyboard]::SnapshotOk=$false};'detach'{[NativeUiPickerKeyboard]::DetachOk=$false};'uia-drift'{$script:focusDrift=$true};'foreground'{[NativeUiEvidence]::Foreground=900}}
        Assert (-not (Test-PickerDualFocus $picker $r.field).verified -and [NativeUiPickerKeyboard]::Events.Count -eq 0) 'Unproven focus permitted input'
    }}
    Case 'UIA-focused-native-combo-ancestor-without-numeric-ID' {Reset-Case;$r=Resolve-CaseHost;$script:focusedElement=$combo;Assert ((Test-PickerDualFocus $picker $r.field).verified) 'Combo ancestor focus not related'}
    Case 'UIA-focused-descendant-related-to-host' {Reset-Case;$r=Resolve-CaseHost;$child=New-FakeElement 150 'child' 'Child' $CT::Pane;$child.Parent=$edit;$script:focusedElement=$child;Assert ((Test-PickerDualFocus $picker $r.field).verified) 'Bounded descendant relation not proven'}
    foreach($pair in @(@($true,$false,$true),@($false,$false,$true),@($true,$true,$false))) {Case ('departure-'+($pair -join '-')) {Assert ((Test-PickerDeparture $pair[0] $pair[1]) -eq $pair[2]) 'Wrong departure predicate'}}
    Case 'departure-unknown-not-default-false' {Must-Reject {Test-PickerDeparture $true $null}}
    Case 'open-stale-task-status-and-count-not-completion' {Reset-Case;$script:importEvents=1;Assert ($null -eq (Get-PickerSemanticCompletion Open (Join-Path $pickerRoot 'ai-ui.synthetic.json') 1)) 'Old import accepted'}
    Case 'open-new-event-and-exact-conversation-count' {Reset-Case;$script:importEvents=2;Assert ($null -ne (Get-PickerSemanticCompletion Open (Join-Path $pickerRoot 'ai-ui.synthetic.json') 1)) 'New import rejected';$script:conversationItems=@(1);Assert ($null -eq (Get-PickerSemanticCompletion Open '' 1)) 'Wrong conversation count accepted'}
    Case 'save-exact-nonempty-file-bytes-and-hash' {Reset-Case;$path=Join-Path $pickerRoot 'saved.md';[IO.File]::WriteAllText($path,'SYNTHETIC');$r=Get-PickerSemanticCompletion Save $path -1;Assert ($r.bytes -eq 9 -and $r.sha256 -eq (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash) 'Output bytes/hash not proven'}
    Case 'save-empty-or-missing-is-not-completion' {Reset-Case;$path=Join-Path $pickerRoot 'empty.md';[IO.File]::WriteAllBytes($path,[byte[]]@());Assert ($null -eq (Get-PickerSemanticCompletion Save $path -1) -and $null -eq (Get-PickerSemanticCompletion Save (Join-Path $pickerRoot 'missing.md') -1)) 'Missing/empty output accepted'}
    Case 'wrong-output-directory-rejected' {Reset-Case;Must-Reject {Get-PickerSemanticCompletion Save (Join-Path $evidence 'outside.md') -1}}
    Case 'keyboard-exact-one-CtrlA-basename-Enter-hidden-live-HWND' {
        Reset-Case;function Get-PickerSemanticCompletion {return [ordered]@{operation='Save';bytes=9;sha256='synthetic-stub-only'}}
        $path=Join-Path $pickerRoot 'new.md';Picker-Path $picker $path
        $events=@([NativeUiPickerKeyboard]::Events);$typed=($events|Where-Object {$_ -like 'char:*'}|ForEach-Object {$_.Substring(5)}) -join ''
        Assert ($typed -ceq 'new.md' -and @($events|Where-Object {$_ -eq 'CtrlA'}).Count -eq 1 -and @($events|Where-Object {$_ -eq 'Enter'}).Count -eq 1) 'Keyboard route not exact once/basename'
        Assert ($report.pickerEvidence[0].closed -and $report.pickerEvidence[0].completion.lastWindow.exists -and -not $report.pickerEvidence[0].completion.lastWindow.visible) 'Retained hidden HWND not accepted with semantic proof'
    }
    Case 'initial-focus-failure-withholds-CtrlA-characters-Enter' {Reset-Case;[NativeUiPickerKeyboard]::AttachOk=$false;Must-Reject {Picker-Path $picker (Join-Path $pickerRoot 'withheld.md')};Assert (@([NativeUiPickerKeyboard]::Events|Where-Object {$_ -eq 'CtrlA' -or $_ -eq 'Enter' -or $_ -like 'char:*'}).Count -eq 0) 'Input sent without proof'}
    Case 'typing-focus-drift-withholds-remaining-characters-and-Enter' {Reset-Case;[NativeUiPickerKeyboard]::DriftOnCharacter=$true;Must-Reject {Picker-Path $picker (Join-Path $pickerRoot 'drift.md')};Assert (@([NativeUiPickerKeyboard]::Events|Where-Object {$_ -like 'char:*'}).Count -eq 1 -and -not [NativeUiPickerKeyboard]::Events.Contains('Enter')) 'Typing continued after drift'}
    Case 'partial-SendInput-character-not-retried' {Reset-Case;[NativeUiPickerKeyboard]::PartialCharacter=$true;Must-Reject {Picker-Path $picker (Join-Path $pickerRoot 'partial.md')};Assert (@([NativeUiPickerKeyboard]::Events|Where-Object {$_ -like 'char:*'}).Count -eq 1 -and -not [NativeUiPickerKeyboard]::Events.Contains('Enter')) 'Partial input retried/submitted'}
    Case 'preexisting-save-refused-before-input' {Reset-Case;$path=Join-Path $pickerRoot 'existing.md';[IO.File]::WriteAllText($path,'SYNTHETIC');Must-Reject {Picker-Path $picker $path};Assert (-not [NativeUiPickerKeyboard]::Events.Contains('CtrlA')) 'Existing output overwritten'}
    Case 'hidden-without-completion-not-pass-shared-deadline' {Reset-Case;[NativeUiPickerKeyboard]::Visible=$false;[NativeUiEvidence]::Foreground=900;$entry=[ordered]@{completion=$null;closed=$false};$clock=[pscustomobject]@{ElapsedMilliseconds=0};function Get-PickerSemanticCompletion {$clock.ElapsedMilliseconds=12001;return $null};Must-Reject {Wait-PickerKeyboardCompletion $picker $entry $clock ([DateTime]::UtcNow.AddSeconds(20)) Save (Join-Path $pickerRoot 'absent.md') -1};Assert (-not $entry.closed -and $entry.completion.observations -eq 1 -and $null -ne $entry.completion.departureAtMilliseconds) 'Hidden-only completion accepted'}
    Case 'unexpected-owned-modal-stops-observation-without-input' {Reset-Case;$modal=New-FakeElement 200 'modal' '#32770' $CT::Window;$script:elements[200]=$modal;[NativeUiPickerKeyboard]::Classes[200]='#32770';[NativeUiEvidence]::Owners[200]=100;[NativeUiEvidence]::Foreground=200;$entry=[ordered]@{completion=$null;closed=$false};$clock=[pscustomobject]@{ElapsedMilliseconds=0};Must-Reject {Wait-PickerKeyboardCompletion $picker $entry $clock ([DateTime]::UtcNow.AddSeconds(20)) Save '' -1};Assert ($entry.completion.unexpectedModal.hwnd -eq 200 -and [NativeUiPickerKeyboard]::Events.Count -eq 0) 'Owned modal not rejected'}
    Case 'owned-modal-cancellation-is-one-cached-Escape' {Reset-Case;$null=Resolve-CaseHost;$modal=New-FakeElement 200 'modal' '#32770' $CT::Window;$script:elements[200]=$modal;[NativeUiPickerKeyboard]::Classes[200]='#32770';[NativeUiEvidence]::Owners[200]=100;[NativeUiEvidence]::Foreground=200;$a=Cancel-OwnedPicker $picker;$b=Cancel-OwnedPicker $picker;Assert ($a.closed -and $a.unexpectedModal.hwnd -eq 200 -and @([NativeUiPickerKeyboard]::Events|Where-Object {$_ -eq 'Escape'}).Count -eq 1) 'Owned modal cancellation wrong'}
    Case 'semantic-completion-with-visible-picker-does-not-pass' {Reset-Case;$entry=[ordered]@{completion=$null;closed=$false};$clock=[pscustomobject]@{ElapsedMilliseconds=0};function Get-PickerSemanticCompletion {$clock.ElapsedMilliseconds=12001;return [ordered]@{bytes=9}};Must-Reject {Wait-PickerKeyboardCompletion $picker $entry $clock ([DateTime]::UtcNow.AddSeconds(20)) Save 'stub-only' -1};Assert (-not $entry.closed) 'Visible picker accepted'}
    Case 'expired-outer-deadline-cannot-reset-shared-budget' {Reset-Case;$entry=[ordered]@{completion=$null;closed=$false};$clock=[pscustomobject]@{ElapsedMilliseconds=0};Must-Reject {Wait-PickerKeyboardCompletion $picker $entry $clock ([DateTime]::UtcNow.AddMilliseconds(-1)) Save '' -1};Assert ($entry.completion.observations -eq 0) 'Expired deadline polled as fresh budget'}
    Case 'Escape-one-and-primary-cleanup-cache' {Reset-Case;$null=Resolve-CaseHost;$a=Cancel-OwnedPicker $picker;$b=Cancel-OwnedPicker $picker;Assert ($a.closed -and [object]::ReferenceEquals($a,$b) -and @([NativeUiPickerKeyboard]::Events|Where-Object {$_ -eq 'Escape'}).Count -eq 1) 'Cancel cache repeated Escape'}
    Case 'Escape-eight-second-timeout-then-owned-cancel-BM_CLICK-only' {Reset-Case;$null=Resolve-CaseHost;[NativeUiPickerKeyboard]::EscapeHides=$false;$a=Cancel-OwnedPicker $picker;$b=Cancel-OwnedPicker $picker;Assert ($a.closed -and $a.cancelBmClickAttempted -and $a.elapsedMilliseconds -ge 8000 -and @([NativeUiPickerKeyboard]::Events|Where-Object {$_ -eq 'Escape'}).Count -eq 1 -and @([NativeUiPickerKeyboard]::Events|Where-Object {$_ -eq 'CancelBmClick'}).Count -eq 1) 'Cancellation fallback/cache incorrect'}
    Case 'wrong-cancel-control-id-withholds-BM_CLICK' {Reset-Case;$null=Resolve-CaseHost;[NativeUiPickerKeyboard]::ControlIds[130]=1;Must-Reject {Assert-PickerCancelButton $picker $picker.cancelButton};Assert (-not [NativeUiPickerKeyboard]::Events.Contains('CancelBmClick')) 'Unproven cancel target clicked'}
    function Boolean-Reads {return @([FakePickerElement]::Reads|Where-Object {$_ -match ':AutomationElementIdentifiers.Is(Enabled|Offscreen|KeyboardFocusable)Property$'})}
    function Set-BooleanFault($element,[string]$name,[string]$kind) {
        $key='AutomationElementIdentifiers.'+$name+'Property'
        switch($kind){
            'not-supported'{$element.Props[$key]=$AE::NotSupported}
            'null'{$element.Props[$key]=$null}
            'wrong-type'{$element.Props[$key]=if($name -in @('AutomationId','ClassName')){$false}else{'False'}}
            'throw'{$element.ThrowProperty=$key;$element.FaultException=New-Object InvalidOperationException('SYNTHETIC metadata error')}
            'stale'{$element.ThrowProperty=$key;$element.FaultException=New-Object System.Windows.Automation.ElementNotAvailableException('SYNTHETIC stale metadata')}
        }
    }
    function Use-Measured54Snapshot {
        # Self-contained shape of the retained real 54-row evidence, not a read
        # of artifacts or real user data. Pane/1148/Edit and Pane/2/Button matter.
        Reset-Case '1148';$children=New-Object Collections.ArrayList
        for($i=0;$i -lt 54;$i++){
            if($i -eq 31){$e=$edit;$e.Props['AutomationElementIdentifiers.IsEnabledProperty']=$true;Set-BooleanFault $e IsOffscreen 'not-supported';Set-BooleanFault $e IsKeyboardFocusable 'not-supported'}
            elseif($i -eq 30){$e=$combo}
            elseif($i -eq 34){$e=$cancel;$e.Props['AutomationElementIdentifiers.ControlTypeProperty']=$CT::Pane}
            else{$e=New-FakeElement (1000+$i) ('synthetic-'+$i) 'SyntheticPane' $CT::Pane;$e.Parent=$rootElement;foreach($b in @('IsEnabled','IsOffscreen','IsKeyboardFocusable')){Set-BooleanFault $e $b 'not-supported'}}
            if($i -eq 22){$e.Props['AutomationElementIdentifiers.ControlTypeProperty']=$CT::ListItem;$e.Props['AutomationElementIdentifiers.ClassNameProperty']='UIItem'}
            [void]$children.Add($e)
        }
        $rootElement.Children=[FakePickerElement[]]$children.ToArray()
    }
    Case 'measured-candidate11-54-descendants-unique-Pane-1148-Edit-unknown-offscreen-focusable' {
        Use-Measured54Snapshot
        $r=Resolve-CaseHost;$proof=Test-PickerDualFocus $picker $r.field
        Assert ($r.evidence.filenameReadiness.scannedCount -eq 54 -and $r.evidence.filenameReadiness.queryTotal -eq 54 -and $r.evidence.filenameReadiness.editClassCandidateCount -eq 1) 'Measured snapshot not completely classified'
        Assert ($null -eq $r.field.isOffscreen -and $null -eq $r.field.isKeyboardFocusable -and $r.field.booleanMetadata.isOffscreen.status -ceq 'not-supported' -and -not $r.field.booleanMetadata.isOffscreen.supported) 'UIA unsupported metadata became a Boolean'
        Assert ($proof.verified -and [NativeUiPickerKeyboard]::Events.Count -eq 0) 'Metadata either bypassed focus proof or triggered real input'
        Assert (@(Boolean-Reads).Count -eq 3 -and @(Boolean-Reads|Where-Object {$_ -notlike '110:*'}).Count -eq 0) 'Scan read Boolean metadata on unrelated nodes'
    }
    Case 'all-three-booleans-NotSupported-on-unique-host-remain-unknown' {
        Reset-Case;foreach($p in @('IsEnabled','IsOffscreen','IsKeyboardFocusable')){Set-BooleanFault $edit $p 'not-supported'}
        $r=Resolve-CaseHost
        foreach($name in @('isEnabled','isOffscreen','isKeyboardFocusable')){Assert (-not $r.field.booleanMetadata.$name.supported -and $null -eq $r.field.$name) 'Unknown host metadata coerced to usable state'}
        Assert ((Test-PickerDualFocus $picker $r.field).verified) 'Actual focus did not control readiness'
    }
    Case 'mixed-unrelated-NotSupported-and-throwing-booleans-are-not-read' {
        Reset-Case;foreach($p in @('IsEnabled','IsOffscreen','IsKeyboardFocusable')){Set-BooleanFault $search $p 'not-supported';Set-BooleanFault $combo $p 'not-supported'};$search.ThrowProperty='AutomationElementIdentifiers.IsEnabledProperty'
        $r=Resolve-CaseHost
        Assert ($r.evidence.filenameReadiness.scannedCount -eq 4 -and @(Boolean-Reads).Count -eq 3 -and @(Boolean-Reads|Where-Object {$_ -notlike '110:*'}).Count -eq 0) 'Unrelated Boolean availability interrupted or influenced the scan'
    }
    Case 'ambiguous-unknown-Edit-hosts-fail-before-any-Boolean-reads' {
        Reset-Case;$rootElement.Children+=$edit;Set-BooleanFault $edit 'IsOffscreen' 'not-supported'
        $entry=[ordered]@{filenameReadiness=$null;fieldIdentity=$null};Must-Reject {Wait-PickerFilenameField $picker $entry ([DateTime]::UtcNow.AddSeconds(20))}
        Assert ($entry.filenameReadiness.editClassCandidateCount -eq 2 -and $entry.filenameReadiness.scannedCount -eq 5 -and @(Boolean-Reads).Count -eq 0) 'Unknown metadata filtered a duplicate or interrupted classification'
    }
    Case 'zero-Edit-hosts-fail-before-any-Boolean-reads' {
        Reset-Case;$rootElement.Children=[FakePickerElement[]]@($combo,$cancel,$search);Set-BooleanFault $search 'IsOffscreen' 'not-supported'
        Must-Reject {Resolve-CaseHost};Assert (@(Boolean-Reads).Count -eq 0) 'Missing host was guessed from Boolean metadata'
    }
    foreach($name in @('isEnabled','isOffscreen','isKeyboardFocusable')){foreach($kind in @('not-supported','null','wrong-type','throw','stale')){
        Case ('optional-host-'+$name+'-'+$kind+'-is-explicit-unknown') {
            Reset-Case;$property=$name.Substring(0,1).ToUpperInvariant()+$name.Substring(1);Set-BooleanFault $edit $property $kind
            $r=Resolve-CaseHost;$observation=$r.field.booleanMetadata.$name
            Assert (-not $observation.supported -and $observation.status -ceq $kind -and $null -eq $observation.value -and $null -eq $r.field.$name) 'Optional metadata read did not retain exact unknown category'
            Assert ((Test-PickerDualFocus $picker $r.field).verified) 'Optional state availability substituted for actual focus'
        }
    }}
    Case 'explicit-supported-offscreen-true-rejected-after-complete-scan' {
        Reset-Case;$edit.Props['AutomationElementIdentifiers.IsOffscreenProperty']=$true
        $entry=[ordered]@{filenameReadiness=$null;fieldIdentity=$null};Must-Reject {Wait-PickerFilenameField $picker $entry ([DateTime]::UtcNow.AddSeconds(20))}
        Assert ($entry.filenameReadiness.scannedCount -eq 4 -and $entry.fieldIdentity.booleanMetadata.isOffscreen.supported -and $entry.fieldIdentity.booleanMetadata.isOffscreen.value -and $entry.filenameReadiness.error -ceq 'Filename host is explicitly offscreen.' -and [NativeUiPickerKeyboard]::Events.Count -eq 0) 'Explicit offscreen contradiction was ignored or evidence lost'
    }
    Case 'supported-offscreen-false-is-distinct-from-unknown' {
        Reset-Case;$r=Resolve-CaseHost;Assert ($r.field.booleanMetadata.isOffscreen.supported -and $r.field.isOffscreen -is [bool] -and -not $r.field.isOffscreen) 'Supported false metadata became unknown'
    }
    Case 'enabled-false-with-failed-focus-is-correlated-in-same-proof-without-input' {
        Reset-Case;[NativeUiPickerKeyboard]::AttachOk=$false
        Must-Reject {Picker-Path $picker (Join-Path $pickerRoot 'disabled-focus-failed.md')}
        $entry=$report.pickerEvidence[0];$proof=$entry.focusBefore
        Assert (-not $proof.verified -and $proof.hostObservation.nativeWindowHandle -eq $entry.fieldIdentity.nativeWindowHandle -and $proof.hostObservation.booleanMetadata.isEnabled.supported -and -not $proof.hostObservation.booleanMetadata.isEnabled.value -and $proof.hostObservation.booleanMetadata.anomalies -contains 'uia-isEnabled-supported-false') 'Enabled anomaly and failed focus not linked to exact host'
        Assert (@([NativeUiPickerKeyboard]::Events|Where-Object {$_ -eq 'CtrlA' -or $_ -eq 'Enter' -or $_ -like 'char:*'}).Count -eq 0) 'Failed focus plus metadata anomaly permitted input'
    }
    Case 'unknown-booleans-with-failed-focus-never-permit-input' {
        Reset-Case;foreach($p in @('IsEnabled','IsOffscreen','IsKeyboardFocusable')){Set-BooleanFault $edit $p 'not-supported'};[NativeUiPickerKeyboard]::FocusHwnd=140
        Must-Reject {Picker-Path $picker (Join-Path $pickerRoot 'unknown-focus-failed.md')}
        $proof=$report.pickerEvidence[0].focusBefore
        Assert (-not $proof.verified -and $proof.hostObservation.booleanMetadata.isOffscreen.status -ceq 'not-supported' -and @([NativeUiPickerKeyboard]::Events|Where-Object {$_ -eq 'CtrlA' -or $_ -eq 'Enter' -or $_ -like 'char:*'}).Count -eq 0) 'Unknown state was treated as affirmative readiness'
    }
    Case 'unknown-booleans-still-require-both-focus-proofs-and-full-keyboard-fidelity' {
        Reset-Case;foreach($p in @('IsEnabled','IsOffscreen','IsKeyboardFocusable')){Set-BooleanFault $edit $p 'not-supported'}
        function Get-PickerSemanticCompletion {return [ordered]@{operation='Save';bytes=9;sha256='synthetic-stub-only'}}
        Picker-Path $picker (Join-Path $pickerRoot 'unknown-ready.md')
        $entry=$report.pickerEvidence[0];$events=@([NativeUiPickerKeyboard]::Events)
        Assert ($entry.focusBefore.verified -and $entry.focusAfter.verified -and $entry.closed -and @($events|Where-Object {$_ -ceq 'CtrlA'}).Count -eq 1 -and @($events|Where-Object {$_ -ceq 'Enter'}).Count -eq 1) 'Unknown metadata changed dual proof or keyboard event count'
        Assert ((($events|Where-Object {$_ -like 'char:*'}|ForEach-Object {$_.Substring(5)}) -join '') -ceq 'unknown-ready.md') 'Pure basename was altered'
    }
    foreach($property in @('ControlType','AutomationId','ClassName','NativeWindowHandle','ProcessId')){
        Case ('unique-host-required-'+$property+'-NotSupported-fails-closed') {
            Reset-Case;$edit.Props['AutomationElementIdentifiers.'+$property+'Property']=$AE::NotSupported
            Must-Reject {Resolve-CaseHost};Assert ([NativeUiPickerKeyboard]::Events.Count -eq 0 -and @(Boolean-Reads).Count -eq 0) 'Required identity was downgraded like optional metadata'
        }
    }
    Case 'unique-host-null-RuntimeId-fails-closed' {Reset-Case;$edit.Runtime=$null;Must-Reject {Resolve-CaseHost};Assert ([NativeUiPickerKeyboard]::Events.Count -eq 0) 'Missing runtime accepted'}
    foreach($property in @('ControlType','ProcessId')){
        Case ('unique-host-ancestor-required-'+$property+'-NotSupported-fails-closed') {
            Reset-Case;$combo.Props['AutomationElementIdentifiers.'+$property+'Property']=$AE::NotSupported
            Must-Reject {Resolve-CaseHost};Assert ([NativeUiPickerKeyboard]::Events.Count -eq 0) 'Required ancestor evidence became optional'
        }
    }
    Case 'unique-host-ancestor-NativeWindowHandle-NotSupported-accepted-as-windowless-metadata' {
        # DirectUI parents of a real save-picker filename host (PreviewBackground/
        # Element) are windowless: NativeWindowHandle is NotSupported. The ancestor
        # handle is recorded metadata with an explicit status; only the picker root
        # requires a handle equal to picker.hwnd (legacy root-hwnd-* cases).
        Reset-Case;$combo.Props['AutomationElementIdentifiers.NativeWindowHandleProperty']=$AE::NotSupported
        $r=Resolve-CaseHost
        $ancestor=$r.evidence.filenameReadiness.ancestry.uiaAncestors[0]
        Assert ($ancestor.nativeWindowHandleStatus -ceq 'not-supported' -and $null -eq $ancestor.nativeWindowHandle) 'Windowless ancestor handle was not recorded as explicit metadata'
        Assert ($r.evidence.filenameReadiness.ancestry.uiaRootReached -and $r.evidence.filenameReadiness.ancestry.nativeRootReached) 'Windowless ancestor blocked the proven root chain'
    }
    foreach($fault in @('null','wrong-type','stale','throw')){
        Case ('unique-host-ancestor-NativeWindowHandle-'+$fault+'-fails-closed') {
            Reset-Case;Set-BooleanFault $combo 'NativeWindowHandle' $fault
            Must-Reject {Resolve-CaseHost};Assert ([NativeUiPickerKeyboard]::Events.Count -eq 0) 'Unknown ancestor handle evidence was silently dropped'
        }
    }
    Case 'unique-host-missing-filename-role-NotSupported-never-guessed' {Reset-Case;$combo.Props['AutomationElementIdentifiers.ClassNameProperty']=$AE::NotSupported;Must-Reject {Resolve-CaseHost};Assert ([NativeUiPickerKeyboard]::Events.Count -eq 0) 'Unknown filename ancestry accepted'}
    foreach($cancelType in @($CT::Pane,$CT::Button)){
        Case ('cancel-UIA-'+$cancelType.ProgrammaticName+'-requires-native-Button-anchor') {
            Reset-Case;$cancel.Props['AutomationElementIdentifiers.ControlTypeProperty']=$cancelType;$null=Resolve-CaseHost
            Assert ($picker.cancelButton.controlType -ceq $cancelType.ProgrammaticName -and $picker.cancelButton.nativeWindowHandle -eq 130) 'Cancel peer type was incorrectly decisive'
            Assert-PickerCancelButton $picker $picker.cancelButton
        }
    }
    foreach($fault in @('native-pid','native-class','native-control-id','native-parent','zero-hwnd','uia-pid','null-runtime')){
        Case ('Pane-cancel-'+$fault+'-rejected-without-input') {
            Reset-Case;$cancel.Props['AutomationElementIdentifiers.ControlTypeProperty']=$CT::Pane
            switch($fault){
                'native-pid'{[NativeUiPickerKeyboard]::WrongPidHwnd=130}
                'native-class'{[NativeUiPickerKeyboard]::Classes[130]='Edit'}
                'native-control-id'{[NativeUiPickerKeyboard]::ControlIds[130]=1}
                'native-parent'{[NativeUiPickerKeyboard]::Parents[130]=900}
                'zero-hwnd'{$cancel.Props['AutomationElementIdentifiers.NativeWindowHandleProperty']=[int]0}
                'uia-pid'{$cancel.Props['AutomationElementIdentifiers.ProcessIdProperty']=[int]999}
                'null-runtime'{$cancel.Runtime=$null}
            }
            Must-Reject {Resolve-CaseHost};Assert ([NativeUiPickerKeyboard]::Events.Count -eq 0) 'Unproven cancel identity permitted any input'
        }
    }
    Case 'two-Pane-cancel-peers-rejected-as-ambiguous' {Reset-Case;$cancel.Props['AutomationElementIdentifiers.ControlTypeProperty']=$CT::Pane;$rootElement.Children+=$cancel;Must-Reject {Resolve-CaseHost};Assert ([NativeUiPickerKeyboard]::Events.Count -eq 0) 'Multiple cancel peers were guessed'}
    Case 'no-Pane-or-Button-cancel-peer-rejected' {Reset-Case;$cancel.Props['AutomationElementIdentifiers.ControlTypeProperty']=$CT::Custom;Must-Reject {Resolve-CaseHost};Assert ([NativeUiPickerKeyboard]::Events.Count -eq 0) 'Wrong cancel UIA type accepted'}
    Case 'Pane-cancel-eight-second-Escape-then-owned-native-BM_CLICK-only' {
        Reset-Case;$cancel.Props['AutomationElementIdentifiers.ControlTypeProperty']=$CT::Pane;$null=Resolve-CaseHost;[NativeUiPickerKeyboard]::EscapeHides=$false
        $a=Cancel-OwnedPicker $picker;$b=Cancel-OwnedPicker $picker
        Assert ($a.closed -and $a.cancelBmClickAttempted -and $a.elapsedMilliseconds -ge 8000 -and [object]::ReferenceEquals($a,$b) -and @([NativeUiPickerKeyboard]::Events|Where-Object {$_ -eq 'CancelBmClick'}).Count -eq 1) 'Pane native cancel proof or cache changed fallback semantics'
    }
    Case 'Pane-cancel-runtime-drift-withholds-native-BM_CLICK' {
        Reset-Case;$cancel.Props['AutomationElementIdentifiers.ControlTypeProperty']=$CT::Pane;$null=Resolve-CaseHost;$cancel.Runtime=[int[]]@(42,999);[NativeUiPickerKeyboard]::EscapeHides=$false
        $a=Cancel-OwnedPicker $picker
        Assert (-not $a.closed -and -not $a.cancelBmClickAttempted -and $a.error -ceq 'Cancel Button runtime changed' -and -not [NativeUiPickerKeyboard]::Events.Contains('CancelBmClick')) 'Cancel peer runtime drift still permitted native click'
    }
    Case 'all-reads-remain-explicit-no-defaults-no-Name-Value-Text-Current' {
        Use-Measured54Snapshot;$null=Resolve-CaseHost
        Assert (@([FakePickerElement]::Reads|Where-Object {$_ -match '(NameProperty|ValueProperty|TextPattern)' -and $_ -notmatch 'ClassNameProperty'}).Count -eq 0) 'Sensitive text property read'
    }
$cases=@('immediate','later-poll','missing','irrelevant-edits','late-field','expired-budget','deadline-budget','diagnostic-root-replaced',
    'diagnostic-query-null','diagnostic-query-throws','diagnostic-read-errors','duplicate-then-ready',
    'same-runtime-duplicate','query-null','query-throws','null-peer','disabled-then-ready','offscreen-then-ready','wrong-field-type','wrong-field-pid',
    'field-runtime-change','field-class-change','missing-root-chain','parent-cycle','parent-depth-limit','many-edits-last-match','late-unknown-edit',
    'identity-hwnd','identity-pid','identity-runtime','identity-owner','identity-title','identity-proof','identity-missing','identity-duplicate',
    'root-runtime','root-type','root-pid','root-hwnd','post-scan-identity-runtime','post-scan-root-runtime')
foreach($scope in @('field','other','root')) {
    $names=if($scope -ceq 'root'){@('type','pid','hwnd','runtime')}elseif($scope -ceq 'other'){@('id','class')}else{@('id','class','enabled','offscreen','runtime')}
    foreach($name in $names) {foreach($fault in @('null','not-supported','wrong-type','stale','throw')) {
        if($name -ceq 'runtime' -and $fault -in @('stale','throw')){continue}
        $cases+=@("$scope-$name-$fault")
    }}
}
$cases+=@('field-runtime-empty','root-runtime-empty')

    $legacyRows=New-Object Collections.ArrayList
    function Get-OwnedPickerCandidates {
        $script:continuityReads++
        $fresh=[pscustomobject]@{hwnd=$picker.hwnd;pid=$picker.pid;ownerHwnd=$picker.ownerHwnd;title=$picker.title;runtimeId=@($picker.runtimeId);ownerVerifiedBy=$picker.ownerVerifiedBy;element=$picker.element}
        if($script:legacyMode -like 'identity-*' -or ($script:legacyMode -like 'post-scan-*' -and $script:continuityReads -ge 2)){
            switch($script:legacyMode){
                'identity-hwnd'{$fresh.hwnd=[long]101}
                'identity-pid'{$fresh.pid=[int]999}
                'identity-runtime'{$fresh.runtimeId=[int[]]@(42,999)}
                'identity-owner'{$fresh.ownerHwnd=[long]901}
                'identity-title'{$fresh.title='Open changed'}
                'identity-proof'{$fresh.pid=[int]999;$fresh.ownerVerifiedBy='owner-window'}
                'identity-missing'{return @()}
                'identity-duplicate'{$other=[pscustomobject]@{hwnd=[long]101;pid=321;ownerHwnd=[long]900;title='Open';runtimeId=[int[]]@(42,101);element=$rootElement};return @($fresh,$other)}
                'post-scan-identity-runtime'{$fresh.runtimeId=[int[]]@(42,999)}
                'post-scan-root-runtime'{$rootElement.Runtime=[int[]]@(42,999);$fresh.runtimeId=[int[]]@(42,999)}
            }
        }
        return $fresh
    }
    foreach($legacyCase in $cases){
        Case ('legacy-contract-'+$legacyCase) {
            Reset-Case '1148';$script:legacyMode=$legacyCase;$script:continuityReads=0
            $expectedReady=$legacyCase -in @('immediate','many-edits-last-match','disabled-then-ready') -or $legacyCase -match '^(field-(enabled|offscreen)|other-id)-'
            if($legacyCase -in @('missing','later-poll','irrelevant-edits','deadline-budget','diagnostic-root-replaced','diagnostic-query-null','diagnostic-query-throws')){$rootElement.Children=[FakePickerElement[]]@($combo,$cancel,$search)}
            if($legacyCase -eq 'late-field'){$rootElement.QueryDelayMs=550}
            if($legacyCase -eq 'query-null'){$rootElement.QueryNull=$true}
            if($legacyCase -eq 'query-throws'){$rootElement.QueryThrows=$true}
            if($legacyCase -eq 'null-peer'){$rootElement.Children=[FakePickerElement[]]@($null)}
            if($legacyCase -in @('duplicate-then-ready','same-runtime-duplicate')){$rootElement.Children+=$edit}
            if($legacyCase -eq 'disabled-then-ready'){$edit.Props['AutomationElementIdentifiers.IsEnabledProperty']=$false}
            if($legacyCase -eq 'offscreen-then-ready'){$edit.Props['AutomationElementIdentifiers.IsOffscreenProperty']=$true}
            if($legacyCase -eq 'wrong-field-type'){$edit.Props['AutomationElementIdentifiers.ControlTypeProperty']=$CT::Custom}
            if($legacyCase -eq 'wrong-field-pid'){$edit.Props['AutomationElementIdentifiers.ProcessIdProperty']=[int]999}
            if($legacyCase -eq 'field-runtime-change'){$edit.RuntimeDrift=$true}
            if($legacyCase -eq 'field-class-change'){$edit.ClassDrift=$true}
            if($legacyCase -eq 'missing-root-chain'){$edit.Parent=$null}
            if($legacyCase -eq 'parent-cycle'){$edit.Parent=$edit}
            if($legacyCase -eq 'parent-depth-limit'){$node=$edit;for($i=1;$i -le 17;$i++){$parent=New-FakeElement (2000+$i) 'synthetic-ancestor' 'SyntheticPane' $CT::Pane;$node.Parent=$parent;$node=$parent};$node.Parent=$rootElement}
            if($legacyCase -eq 'many-edits-last-match'){$rootElement.Children=[FakePickerElement[]](@($search)*20+@($combo,$cancel,$edit))}
            if($legacyCase -in @('late-unknown-edit','diagnostic-read-errors')){$search.Props['AutomationElementIdentifiers.ClassNameProperty']=$AE::NotSupported}
            if($legacyCase -in @('root-runtime','root-type','root-pid','root-hwnd')){
                switch($legacyCase){'root-runtime'{$rootElement.Runtime=[int[]]@(42,999)};'root-type'{$rootElement.Props['AutomationElementIdentifiers.ControlTypeProperty']=$CT::Pane};'root-pid'{$rootElement.Props['AutomationElementIdentifiers.ProcessIdProperty']=[int]999};'root-hwnd'{$rootElement.Props['AutomationElementIdentifiers.NativeWindowHandleProperty']=[int]999}}
            }
            if($legacyCase -match '^(field|other|root)-(id|class|enabled|offscreen|type|pid|hwnd|runtime)-(null|not-supported|wrong-type|stale|throw|empty)$'){
                $scope,$propertyName,$fault=$Matches[1],$Matches[2],$Matches[3];$peer=if($scope -eq 'field'){$edit}elseif($scope -eq 'other'){$search}else{$rootElement}
                if($propertyName -eq 'runtime'){
                    switch($fault){'null'{$peer.Runtime=$null};'not-supported'{$peer.Runtime=$AE::NotSupported};'wrong-type'{$peer.Runtime=[object[]]@(42,'bad')};'empty'{$peer.Runtime=[int[]]@()}}
                }else{
                    $property=@{id='AutomationId';class='ClassName';enabled='IsEnabled';offscreen='IsOffscreen';type='ControlType';pid='ProcessId';hwnd='NativeWindowHandle'}[$propertyName]
                    Set-BooleanFault $peer $property $fault
                }
            }
            $entry=[ordered]@{filenameReadiness=$null;fieldIdentity=$null};$failure=$null;$returned=$false
            $deadline=if($legacyCase -eq 'expired-budget'){[DateTime]::UtcNow.AddMilliseconds(-1)}else{[DateTime]::UtcNow.AddSeconds(20)}
            try{$field=Wait-PickerFilenameField $picker $entry $deadline -TimeoutMilliseconds 500;$returned=$null -ne $field}catch{$failure=$_.Exception.Message}
            [void]$legacyRows.Add([ordered]@{case=$legacyCase;returned=$returned;expectedReady=$expectedReady;error=$failure;queries=$rootElement.Queries;entry=$entry})
            Assert ($returned -eq $expectedReady) ('Legacy scenario modern-contract mismatch: '+$legacyCase)
            Assert ($rootElement.Queries -le 1 -and [NativeUiPickerKeyboard]::Events.Count -eq 0) 'Discovery retried or acted'
            if($returned -and $legacyCase -match '^field-(enabled|offscreen)-(.+)$'){$name=if($Matches[1] -eq 'enabled'){'isEnabled'}else{'isOffscreen'};Assert ($field.booleanMetadata.$name.status -ceq $Matches[2] -and $null -eq $field.booleanMetadata.$name.value) 'Optional fault did not retain explicit unknown'}
        }
    }
    $script:legacyMode=$null
    function Assert-ModernContract([string]$pathText,[string]$selectorText){
        Assert ($pathText -notmatch 'Assert-NativeUiExactPickerPath|ValuePattern|\.SetValue\(') 'Value/readback route regression'
        Assert ($selectorText -notmatch '\b1001\b|\b1148\b|controlType\s+-cne\s+''ControlType.Edit''') 'Fixed numeric ID or Edit-only regression'
        Assert ([regex]::Matches($pathText,'::SelectAll\(').Count -eq 1 -and [regex]::Matches($pathText,'::Enter\(').Count -eq 1 -and [regex]::Matches($pathText,'Test-PickerDualFocus').Count -eq 2) 'Keyboard/focus contract regression'
    }
    $pathText=$functions['Picker-Path'];$selectorText=$functions['Select-NativeUiFilenameField']
    Case 'modern-route-static-contract-zero-readback-two-focus-one-CtrlA-one-Enter' {Assert-ModernContract $pathText $selectorText;Assert ($functions['Test-PickerDeparture'].Contains('-not $exists -or -not $visible')) 'Visibility departure predicate regressed'}
    Case 'negative-mutant-Value-readback-is-rejected' {Must-Reject {Assert-ModernContract ($pathText+"`nAssert-NativeUiExactPickerPath 'synthetic' 'synthetic'") $selectorText}}
    Case 'negative-mutant-fixed-1001-and-Edit-only-is-rejected' {Must-Reject {Assert-ModernContract $pathText ($selectorText+"`nif(`$field.automationId -eq '1001' -and `$field.controlType -eq 'ControlType.Edit'){return `$field}")}}

Add-Type -ReferencedAssemblies @($AE.Assembly.Location,[System.Windows.Automation.ElementNotAvailableException].Assembly.Location) -TypeDefinition @'
using System;
using System.Windows.Automation;
public class PickerReadinessPeer {
    public string Id = "1001", ClassName = "Edit";
    public int Pid = 4321, Hwnd = 8001;
    public ControlType Type = ControlType.Edit;
    public bool Enabled = true, Offscreen;
    public object Runtime = new int[] {42, 2};
    public object Parent;
    public AutomationProperty FaultProperty;
    public string FaultMode;
    public int PropertyReads, CurrentReads, NameReads, RuntimeReads, ClassReads;
    public static int TotalCurrentReads, TotalNameReads, TotalValueReads, TotalActionCalls, UnexpectedPropertyReads;
    public bool ChangeRuntimeOnSecondRead, ChangeClassOnSecondRead;
    public object Current { get { CurrentReads++; TotalCurrentReads++; throw new InvalidOperationException("Unexpected Current read"); } }
    public string Name { get { NameReads++; TotalNameReads++; throw new InvalidOperationException("SENSITIVE-NAME-CANARY"); } }
    public string Value { get { TotalValueReads++; throw new InvalidOperationException("SENSITIVE-VALUE-CANARY"); } }
    public void SetFocus() { TotalActionCalls++; throw new InvalidOperationException("Unexpected action"); }
    public void SetValue(string value) { TotalActionCalls++; throw new InvalidOperationException("Unexpected action"); }
    public object GetCurrentPattern(AutomationPattern pattern) { TotalActionCalls++; throw new InvalidOperationException("Unexpected pattern read"); }
    public void Invoke() { TotalActionCalls++; throw new InvalidOperationException("Unexpected invocation"); }
    public void Select() { TotalActionCalls++; throw new InvalidOperationException("Unexpected selection"); }
    public object GetCurrentPropertyValue(AutomationProperty p, bool ignoreDefault) {
        PropertyReads++;
        if (p == AutomationElement.NameProperty) { TotalNameReads++; throw new InvalidOperationException("SENSITIVE-NAME-CANARY"); }
        if (p == ValuePattern.ValueProperty) { TotalValueReads++; throw new InvalidOperationException("SENSITIVE-VALUE-CANARY"); }
        if (!ignoreDefault) throw new InvalidOperationException("Defaults forbidden");
        if (p == FaultProperty) {
            if (FaultMode == "null") return null;
            if (FaultMode == "not-supported") return AutomationElement.NotSupported;
            if (FaultMode == "wrong-type") return p == AutomationElement.AutomationIdProperty || p == AutomationElement.ClassNameProperty ? (object)false : (object)"invalid";
            if (FaultMode == "stale") throw new ElementNotAvailableException("Synthetic stale metadata");
            if (FaultMode == "throw") throw new InvalidOperationException("Synthetic metadata failure");
        }
        if (p == AutomationElement.AutomationIdProperty) return Id;
        if (p == AutomationElement.ClassNameProperty) { ClassReads++; return ChangeClassOnSecondRead && ClassReads > 1 ? "Changed" : ClassName; }
        if (p == AutomationElement.ProcessIdProperty) return Pid;
        if (p == AutomationElement.ControlTypeProperty) return Type;
        if (p == AutomationElement.IsEnabledProperty) return Enabled;
        if (p == AutomationElement.IsOffscreenProperty) return Offscreen;
        if (p == AutomationElement.NativeWindowHandleProperty) return Hwnd;
        UnexpectedPropertyReads++;
        throw new InvalidOperationException("Unexpected property");
    }
    public object GetRuntimeId() { RuntimeReads++; return ChangeRuntimeOnSecondRead && RuntimeReads > 1 ? new int[] {42, 99} : Runtime; }
}
'@

$script:diagnosticOwnerHwnd=[long]7001
$script:diagnosticLiveRoot=$null;$script:diagnosticRootReads=0;$script:diagnosticQueries=0;$script:diagnosticItems=@()
function Get-PickerDiagnosticLiveRoot($picker) {
    $script:diagnosticRootReads++
    if($script:mode -ceq 'diagnostic-root-replaced' -and $script:diagnosticRootReads -gt 1){return $script:replacementRoot}
    if($script:mode -like 'root-before-*' -or ($script:mode -like 'root-after-*' -and $script:diagnosticRootReads -gt 1)) {
        switch(($script:mode -split '-')[-1]) {
            'hwnd'{$script:diagnosticLiveRoot.Hwnd=8002}
            'pid'{$script:diagnosticLiveRoot.Pid=9999}
            'runtime'{$script:diagnosticLiveRoot.Runtime=[int[]]@(42,99)}
            'type'{$script:diagnosticLiveRoot.Type=$CT::Pane}
            'owner'{$script:diagnosticOwnerHwnd=[long]7999}
        }
    }
    return $script:diagnosticLiveRoot
}
function Get-PickerDiagnosticOwnerHwnd([long]$hwnd){if($hwnd -ne 8001){throw 'Unexpected diagnostic HWND'};return $script:diagnosticOwnerHwnd}

$diagnosticCases=New-Object Collections.ArrayList
$script:root=New-Object PickerReadinessPeer;$script:root.Id='PickerRoot';$script:root.Type=$CT::Window;$script:root.Runtime=[int[]]@(42,1)
$script:diagnosticLiveRoot=$script:root;$script:diagnosticRootReads=0;$script:diagnosticQueries=0;$script:mode='diagnostic'
$picker=[pscustomobject]@{hwnd=[long]8001;pid=4321;ownerHwnd=[long]7001;title='Open';runtimeId=[int[]]@(42,1);ownerVerifiedBy='process-id';element=$script:root;titlePattern='^Open$'}
$script:root|Add-Member ScriptMethod FindAll {
    param($scope,$condition)
    if($scope -ne $TS::Descendants -or -not [object]::ReferenceEquals($condition,[System.Windows.Automation.Condition]::TrueCondition)){throw 'Unexpected diagnostic query'}
    $script:diagnosticQueries++;$result=@($script:diagnosticItems)
    if($script:mode -ceq 'diagnostic-root-replaced'){$script:diagnosticLiveRoot=$script:replacementRoot}
    return ,([object[]]$result)
}
$script:diagEditA=New-Object PickerReadinessPeer;$script:diagEditB=New-Object PickerReadinessPeer;$script:diagEditB.Id='2002';$script:diagEditB.ClassName='Other'
$script:diagEditC=New-Object PickerReadinessPeer;$script:diagEditC.Id='2002';$script:diagEditC.ClassName='Other'
$script:diagComboA=New-Object PickerReadinessPeer;$script:diagComboA.Type=$CT::ComboBox;$script:diagComboA.Id='combo-a';$script:diagComboA.ClassName='ComboBox'
$script:diagCustomA=New-Object PickerReadinessPeer;$script:diagCustomA.Type=$CT::Custom;$script:diagCustomA.Id='custom-a';$script:diagCustomA.ClassName='Custom'
$script:nonCandidate=New-Object PickerReadinessPeer;$script:nonCandidate.Type=$CT::DataItem;$script:nonCandidate.Id='SENSITIVE-NONCANDIDATE-ID-CANARY';$script:nonCandidate.ClassName='SENSITIVE-NONCANDIDATE-CLASS-CANARY'
$script:diagnosticItems=@($script:diagEditA,$script:diagEditB,$script:diagEditC,$script:diagComboA,$script:diagCustomA,$script:nonCandidate)
$aggregate=Get-PickerReadinessDiagnostic $picker
[void]$diagnosticCases.Add([ordered]@{case='aggregate';summary=$aggregate;nonCandidatePropertyReads=$script:nonCandidate.PropertyReads})
$script:unknownId=New-Object PickerReadinessPeer;$script:unknownId.FaultProperty=$AE::AutomationIdProperty;$script:unknownId.FaultMode='null'
$script:errorClass=New-Object PickerReadinessPeer;$script:errorClass.FaultProperty=$AE::ClassNameProperty;$script:errorClass.FaultMode='throw'
$script:unknownType=New-Object PickerReadinessPeer;$script:unknownType.FaultProperty=$AE::ControlTypeProperty;$script:unknownType.FaultMode='wrong-type'
$script:diagnosticItems=@($script:unknownId,$script:errorClass,$script:unknownType)
$unknownSummary=Get-PickerReadinessDiagnostic $picker
[void]$diagnosticCases.Add([ordered]@{case='unknown-errors';summary=$unknownSummary})
foreach($propertyName in @('type','id','class')) {
    foreach($fault in @('null','not-supported','wrong-type','stale','throw')) {
        $peer=New-Object PickerReadinessPeer
        $peer.FaultProperty=@{type=$AE::ControlTypeProperty;id=$AE::AutomationIdProperty;class=$AE::ClassNameProperty}[$propertyName]
        $peer.FaultMode=$fault;$script:diagnosticItems=@($peer)
        $faultSummary=Get-PickerReadinessDiagnostic $picker
        [void]$diagnosticCases.Add([ordered]@{case=('typed-'+$propertyName+'-'+$fault);summary=$faultSummary;peerPropertyReads=$peer.PropertyReads})
    }
}
$script:diagnosticItems=@(1..40|ForEach-Object {$script:unknownType})
[void]$diagnosticCases.Add([ordered]@{case='type-error-record-cap';summary=(Get-PickerReadinessDiagnostic $picker)})
$script:diagnosticItems=@($null)
[void]$diagnosticCases.Add([ordered]@{case='null-peer';summary=(Get-PickerReadinessDiagnostic $picker)})
$script:diagnosticItems=@()
[void]$diagnosticCases.Add([ordered]@{case='empty';summary=(Get-PickerReadinessDiagnostic $picker)})
$limitPeers=New-Object Collections.ArrayList
for($i=0;$i -lt 300;$i++) {
    $peer=New-Object PickerReadinessPeer
    if($i -eq 0){$peer.Id=('i'*110);$peer.ClassName=('c'*110)}else{$peer.Id=('id-{0:D3}' -f $i);$peer.ClassName=('class-{0:D3}' -f $i)}
    [void]$limitPeers.Add($peer)
}
$script:diagnosticItems=$limitPeers.ToArray()
$limitSummary=Get-PickerReadinessDiagnostic $picker
[void]$diagnosticCases.Add([ordered]@{case='limits';summary=$limitSummary;
    scannedPeerPropertyReads=($limitPeers[0].PropertyReads+$limitPeers[255].PropertyReads);
    afterCapPropertyReads=(@($limitPeers.ToArray()[256..299]|ForEach-Object {$_.PropertyReads}|Measure-Object -Sum)[0].Sum)})
$script:diagnosticLiveRoot=$script:root;$script:diagnosticRootReads=0;$script:replacementRoot=New-Object PickerReadinessPeer
$script:replacementRoot.Type=$CT::Window;$script:replacementRoot.Runtime=[int[]]@(42,99);$script:replacementRoot.Hwnd=8001
$script:diagnosticItems=@($script:diagEditA);$script:mode='diagnostic-root-replaced'
$rootReplacementRejected=$false;$rootReplacementError=$null
try {$null=Get-PickerReadinessDiagnostic $picker}catch{$rootReplacementRejected=$true;$rootReplacementError=$_.Exception.Message}
[void]$diagnosticCases.Add([ordered]@{case='root-replaced';rejected=$rootReplacementRejected;error=$rootReplacementError})
foreach($phase in @('before','after')) {
    foreach($propertyName in @('hwnd','pid','runtime','type','owner')) {
        $script:mode=('root-'+$phase+'-'+$propertyName);$script:diagnosticOwnerHwnd=[long]7001;$script:diagnosticRootReads=0;$script:diagnosticQueries=0
        $script:root=New-Object PickerReadinessPeer;$script:root.Type=$CT::Window;$script:root.Runtime=[int[]]@(42,1)
        $script:diagnosticLiveRoot=$script:root
        $script:root|Add-Member ScriptMethod FindAll {
            param($scope,$condition)
            if($scope -ne $TS::Descendants -or -not [object]::ReferenceEquals($condition,[System.Windows.Automation.Condition]::TrueCondition)){throw 'Unexpected root fault query'}
            $script:diagnosticQueries++;return ,([object[]]@($script:diagEditA))
        }
        $rejected=$false
        try {$null=Get-PickerReadinessDiagnostic $picker}catch{$rejected=$true}
        [void]$diagnosticCases.Add([ordered]@{case=$script:mode;rejected=$rejected;diagnosticQueries=$script:diagnosticQueries})
    }
}

    $result=[ordered]@{mode=$Mode;psVersion=$PSVersionTable.PSVersion.ToString();parse=$parse;sourceFunctionDefinitionsLoadedOnly=$true;actualUser32Calls=0;applicationLaunches=0;networkCalls=0;checks=@($checks);total=$checks.Count;failed=@($checks|Where-Object {-not $_.passed}).Count}
    $result.passed=$result.failed -eq 0
}
$result.legacyCases=$legacyRows.ToArray();$result.diagnosticCases=$diagnosticCases.ToArray()
$result.exactReadbacks=@($asts['Test-NativeAiAssistant.ps1'].FindAll({param($n) $n -is [Management.Automation.Language.CommandAst] -and $n.GetCommandName() -ceq 'Assert-NativeUiExactPickerPath' -and $n.Extent.StartLineNumber -ge 0},$true)|Where-Object {$_.Extent.StartOffset -ge $asts['Test-NativeAiAssistant.ps1'].FindAll({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -ceq 'Picker-Path'},$true)[0].Extent.StartOffset -and $_.Extent.EndOffset -le $asts['Test-NativeAiAssistant.ps1'].FindAll({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -ceq 'Picker-Path'},$true)[0].Extent.EndOffset}).Count
$result.visibilityDeparture=$functions['Test-PickerDeparture'].Contains('-not $exists -or -not $visible')
$result.totalCurrentReads=[PickerReadinessPeer]::TotalCurrentReads;$result.totalNameReads=[PickerReadinessPeer]::TotalNameReads;$result.totalValueReads=[PickerReadinessPeer]::TotalValueReads;$result.totalActionCalls=[PickerReadinessPeer]::TotalActionCalls;$result.unexpectedPropertyReads=[PickerReadinessPeer]::UnexpectedPropertyReads
$result.runTag=$RunTag
$path=Join-Path $evidence ('offline-'+$Mode.ToLowerInvariant()+'-'+$RunTag+'-result.json')
if(Test-Path -LiteralPath $path){throw 'Refusing to overwrite offline evidence result'}
[IO.File]::WriteAllText($path,($result|ConvertTo-Json -Depth 12),(New-Object Text.UTF8Encoding($false)))
$result|ConvertTo-Json -Depth 32 -Compress
if(-not $result.passed){exit 1}
