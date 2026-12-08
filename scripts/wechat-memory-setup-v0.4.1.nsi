Unicode true
!include "MUI2.nsh"

!ifndef SOURCE_DIR
!error "SOURCE_DIR is required"
!endif
!ifndef OUTPUT_FILE
!error "OUTPUT_FILE is required"
!endif
; Generated only from the validated, exact staged application payload. A manual
; recursive uninstall is intentionally impossible in the release template.
!ifndef UNINSTALL_INCLUDE
!error "UNINSTALL_INCLUDE is required; use scripts/Package-Release.ps1"
!endif
!define APP_NAME "微信记忆"
!define APP_VERSION "0.4.1"
!define APP_PUBLISHER "HYJ1817"
!define APP_EXE "WeChat-History.exe"
!define PROJECT_URL "https://github.com/HYJ1817/WeChat-History"
!define SDK_LICENSE "${SOURCE_DIR}\LICENSES\microsoft-windows-sdk\sdk_license.rtf"
!define WINAPPSDK_LICENSE "${SOURCE_DIR}\LICENSES\native-runtime\microsoft.windowsappsdk.winui\2.7.0\license.txt"

Name "WeChat-History · ${APP_NAME}"
OutFile "${OUTPUT_FILE}"
InstallDir "$LOCALAPPDATA\Programs\WeChatMemory"
InstallDirRegKey HKCU "Software\WeChatMemory" "InstallDir"
RequestExecutionLevel user
SetCompressor /SOLID lzma

VIProductVersion "0.4.1.0"
VIAddVersionKey "ProductName" "WeChat-History"
VIAddVersionKey "FileDescription" "WeChat-History 微信记忆 Windows 原生版安装程序"
VIAddVersionKey "FileVersion" "${APP_VERSION}"
VIAddVersionKey "ProductVersion" "${APP_VERSION}"
VIAddVersionKey "LegalCopyright" "Copyright (c) 2026 HYJ1817"
VIAddVersionKey "CompanyName" "${APP_PUBLISHER}"

!define MUI_ICON "${SOURCE_DIR}\Assets\app.ico"
!define MUI_UNICON "${SOURCE_DIR}\Assets\app.ico"
!define MUI_ABORTWARNING
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_FUNCTION LaunchFromFinish
!define MUI_FINISHPAGE_RUN_TEXT "启动微信记忆"

; Read the OS command line, not $CMDLINE: NSIS removes its final /D= tail
; from $CMDLINE. Never treat a failed/short/truncated parse as normal mode.
Var DemoMode
Var DemoFile
Var RawCommandLine
Var RawLength
Var ParseIndex

Function ParseRawParameters
    StrCpy $DemoMode 0
    ClearErrors
    System::Call 'kernel32::GetCommandLineW() p.r0'
    StrCmp $0 0 parse_invalid
    System::Call 'kernel32::lstrlenW(p r0) i.r1'
    IntCmp $1 0 parse_invalid parse_invalid 0
    IntCmp $1 ${NSIS_MAX_STRLEN} parse_invalid 0 parse_invalid
    StrCpy $RawLength $1
    System::Call '*$0(&w${NSIS_MAX_STRLEN} .r1)'
    StrCpy $RawCommandLine $1
    StrLen $2 $RawCommandLine
    StrCmp $2 $RawLength 0 parse_invalid

    ; Reject every control character before recognizing any tokens. Spaces
    ; alone delimit switches; tabs/newlines are not alternate grammar.
    StrCpy $ParseIndex 0
parse_control_loop:
    StrCpy $1 $RawCommandLine 1 $ParseIndex
    StrCmp $1 "" parse_executable
    System::Call 'kernel32::GetStringTypeW(i 1, w r1, i 1, *i .r2) i.r3'
    StrCmp $3 0 parse_invalid
    IntOp $2 $2 & 0x20
    StrCmp $2 0 0 parse_invalid
    IntOp $ParseIndex $ParseIndex + 1
    Goto parse_control_loop

parse_executable:
    StrCpy $ParseIndex 0
    StrCpy $1 $RawCommandLine 1
    StrCmp $1 '$\"' parse_quoted_executable
    StrCmp $1 " " parse_invalid
parse_unquoted_executable:
    StrCpy $1 $RawCommandLine 1 $ParseIndex
    StrCmp $1 "" parse_ok
    StrCmp $1 '$\"' parse_invalid
    StrCmp $1 " " parse_spaces
    IntOp $ParseIndex $ParseIndex + 1
    Goto parse_unquoted_executable
parse_quoted_executable:
    StrCpy $ParseIndex 1
parse_quoted_loop:
    StrCpy $1 $RawCommandLine 1 $ParseIndex
    StrCmp $1 "" parse_invalid
    StrCmp $1 '$\"' parse_quoted_end
    IntOp $ParseIndex $ParseIndex + 1
    Goto parse_quoted_loop
parse_quoted_end:
    ; An empty executable token is not a valid command line.
    StrCmp $ParseIndex 1 parse_invalid
    IntOp $ParseIndex $ParseIndex + 1
    StrCpy $1 $RawCommandLine 1 $ParseIndex
    StrCmp $1 "" parse_ok
    StrCmp $1 " " 0 parse_invalid
parse_spaces:
    StrCpy $1 $RawCommandLine 1 $ParseIndex
    StrCmp $1 "" parse_ok
    StrCmp $1 " " 0 parse_first_switch
    IntOp $ParseIndex $ParseIndex + 1
    Goto parse_spaces
parse_first_switch:
    StrCpy $1 $RawCommandLine 5 $ParseIndex
    StrCmpS $1 "/DEMO" 0 parse_directory_switch
    StrCpy $DemoMode 1
    IntOp $ParseIndex $ParseIndex + 5
    StrCpy $1 $RawCommandLine 1 $ParseIndex
    StrCmp $1 "" parse_ok
    StrCmp $1 " " 0 parse_invalid
parse_after_demo_spaces:
    IntOp $ParseIndex $ParseIndex + 1
    StrCpy $1 $RawCommandLine 1 $ParseIndex
    StrCmp $1 "" parse_ok
    StrCmp $1 " " parse_after_demo_spaces
parse_directory_switch:
    StrCpy $1 $RawCommandLine 3 $ParseIndex
    StrCmpS $1 "/D=" 0 parse_invalid
    IntOp $ParseIndex $ParseIndex + 3
    StrCpy $0 $RawCommandLine "" $ParseIndex
    Call ValidateLocalPath
    IfErrors parse_invalid
    ; /D= owns the rest of the raw line. Forbid a standalone dash-prefixed
    ; token as well as all slashes/quotes, so swallowed switches cannot hide.
    StrCpy $1 3
    StrCpy $2 ""
parse_directory_tokens:
    StrCpy $3 $0 1 $1
    StrCmp $3 "" parse_directory_ok
    StrCmp $2 " " 0 parse_directory_next
    StrCmp $3 "-" parse_invalid
parse_directory_next:
    StrCpy $2 $3
    IntOp $1 $1 + 1
    Goto parse_directory_tokens
parse_directory_ok:
    StrCpy $INSTDIR $0
parse_ok:
    ClearErrors
    Return
parse_invalid:
    SetErrors
FunctionEnd

; $0 must name an absolute local drive path. No UNC/device path, ADS, quote,
; forward slash or control character is accepted. The directory may be new.
Function ValidateLocalPath
    StrLen $1 $0
    IntCmp $1 3 0 local_invalid 0
    StrCpy $1 $0 2 1
    StrCmp $1 ":\" 0 local_invalid
    StrCpy $1 $0 3
    System::Call 'kernel32::GetDriveTypeW(w r1) i.r2'
    StrCmp $2 2 local_drive_ok
    StrCmp $2 3 local_drive_ok
    StrCmp $2 6 0 local_invalid
local_drive_ok:
    StrCpy $4 3
local_char_loop:
    StrCpy $1 $0 1 $4
    StrCmp $1 "" local_ok
    StrCmp $1 "/" local_invalid
    StrCmp $1 ":" local_invalid
    StrCmp $1 '$\"' local_invalid
    System::Call 'kernel32::GetStringTypeW(i 1, w r1, i 1, *i .r2) i.r3'
    StrCmp $3 0 local_invalid
    IntOp $2 $2 & 0x20
    StrCmp $2 0 0 local_invalid
    IntOp $4 $4 + 1
    Goto local_char_loop
local_ok:
    ClearErrors
    Return
local_invalid:
    SetErrors
FunctionEnd

; Check the fixed external sidecar itself and every ancestor. Recheck just
; before Exec as well. A later race is still --demo, never a real-source retry.
Function ValidateDemoFile
    StrCpy $0 $DemoFile
    Call ValidateLocalPath
    IfErrors demo_file_invalid
    ; Walk root-to-leaf, so no descendant is inspected through a known
    ; reparse ancestor. The file itself must be regular and non-reparse.
    StrCpy $3 $DemoFile 3
    StrCpy $4 3
 demo_directory:
    System::Call 'kernel32::GetFileAttributesW(w r3) i.r1'
    StrCmp $1 -1 demo_file_invalid
    IntOp $2 $1 & 0x400
    StrCmp $2 0 0 demo_file_invalid
    IntOp $2 $1 & 0x10
    StrCmp $2 0 demo_file_invalid
 demo_path_scan:
    StrCpy $5 $DemoFile 1 $4
    StrCmp $5 "" demo_leaf
    StrCmp $5 "\" demo_next_directory
    IntOp $4 $4 + 1
    Goto demo_path_scan
 demo_next_directory:
    StrCpy $3 $DemoFile $4
    IntOp $4 $4 + 1
    Goto demo_directory
 demo_leaf:
    System::Call 'kernel32::GetFileAttributesW(w r0) i.r1'
    StrCmp $1 -1 demo_file_invalid
    IntOp $2 $1 & 0x410
    StrCmp $2 0 0 demo_file_invalid
    ClearErrors
    Return
 demo_file_invalid:
    SetErrors
FunctionEnd


; MUI calls this only when the user actually checks Finish > Run. No command
; shell, argument persistence, shortcut mutation or fallback is involved.
Function LaunchFromFinish
    StrCmp $DemoMode 1 finish_demo
    ClearErrors
    Exec '"$INSTDIR\${APP_EXE}"'
    IfErrors finish_launch_failed
    Return
finish_demo:
    Call ValidateDemoFile
    IfErrors finish_demo_invalid
    ClearErrors
    Exec '"$INSTDIR\${APP_EXE}" --demo "$DemoFile"'
    IfErrors finish_launch_failed
    Return
finish_demo_invalid:
    MessageBox MB_OK|MB_ICONSTOP "合成验收文件缺失、不是普通文件或路径不安全；不会启动真实数据源。"
    SetErrorLevel 2
    Return
finish_launch_failed:
    MessageBox MB_OK|MB_ICONSTOP "无法启动微信记忆。"
    SetErrorLevel 3
FunctionEnd

; Silent installs cannot show or collect affirmative license acceptance.
Function .onInit
    IfSilent silent_install
    Call ParseRawParameters
    IfErrors invalid_arguments
    StrCmp $DemoMode 1 0 on_init_done
    StrCpy $DemoFile "$EXEDIR\release-acceptance\conversations.json"
    Call ValidateDemoFile
    IfErrors invalid_demo_file
on_init_done:
    Return
invalid_arguments:
    MessageBox MB_OK|MB_ICONSTOP "启动参数无效。只允许 /DEMO 和最后的 /D=本地绝对目录。"
    SetErrorLevel 1
    Abort
invalid_demo_file:
    MessageBox MB_OK|MB_ICONSTOP "合成验收文件缺失、不是普通文件或路径不安全；不会启动真实数据源。"
    SetErrorLevel 2
    Abort
silent_install:
    SetErrorLevel 2
    Abort
FunctionEnd

; The app redistributes these Microsoft SDK components. Require affirmative
; acceptance of both unmodified Microsoft agreements before installation.
!insertmacro MUI_PAGE_LICENSE "${SDK_LICENSE}"
!insertmacro MUI_PAGE_LICENSE "${WINAPPSDK_LICENSE}"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_LANGUAGE "SimpChinese"

Section "安装" SEC_MAIN
    SectionIn RO
    SetShellVarContext current
    SetOutPath "$INSTDIR"
    File /r "${SOURCE_DIR}\*.*"

    WriteUninstaller "$INSTDIR\Uninstall.exe"
    CreateDirectory "$SMPROGRAMS\${APP_NAME}"
    CreateShortCut "$SMPROGRAMS\${APP_NAME}\${APP_NAME}.lnk" "$INSTDIR\${APP_EXE}"
    CreateShortCut "$DESKTOP\${APP_NAME}.lnk" "$INSTDIR\${APP_EXE}"

    WriteRegStr HKCU "Software\WeChatMemory" "InstallDir" "$INSTDIR"
    WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WeChatMemory" "DisplayName" "WeChat-History · ${APP_NAME}"
    WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WeChatMemory" "DisplayVersion" "${APP_VERSION}"
    WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WeChatMemory" "Publisher" "${APP_PUBLISHER}"
    WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WeChatMemory" "DisplayIcon" "$INSTDIR\${APP_EXE}"
    WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WeChatMemory" "UninstallString" '"$INSTDIR\Uninstall.exe"'
    WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WeChatMemory" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
    WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WeChatMemory" "URLInfoAbout" "${PROJECT_URL}"
    WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WeChatMemory" "NoModify" 1
    WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WeChatMemory" "NoRepair" 1
SectionEnd

Section "Uninstall"
    SetShellVarContext current
    ; Verify this exact installation owns the shared registration BEFORE any
    ; payload deletion; a stale uninstaller must not remove a newer version.
    ReadRegStr $0 HKCU "Software\WeChatMemory" "InstallDir"
    StrCmp $0 "$INSTDIR" 0 uninstall_done
    ReadRegStr $0 HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WeChatMemory" "UninstallString"
    StrCmp $0 '$\"$INSTDIR\Uninstall.exe$\"' 0 uninstall_done

    ; Never recursively remove an arbitrary directory chosen on the Directory
    ; page. The include deletes only shipped relative files + our uninstaller,
    ; then removes directories only when empty. Unrelated files survive.
    !include "${UNINSTALL_INCLUDE}"

    ; Delete only values this installer writes, not whole keys that may contain
    ; unrelated values or subkeys.
    Delete "$SMPROGRAMS\${APP_NAME}\${APP_NAME}.lnk"
    RMDir "$SMPROGRAMS\${APP_NAME}"
    Delete "$DESKTOP\${APP_NAME}.lnk"
    DeleteRegValue HKCU "Software\WeChatMemory" "InstallDir"
    DeleteRegKey /ifempty HKCU "Software\WeChatMemory"
    DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WeChatMemory" "DisplayName"
    DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WeChatMemory" "DisplayVersion"
    DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WeChatMemory" "Publisher"
    DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WeChatMemory" "DisplayIcon"
    DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WeChatMemory" "UninstallString"
    DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WeChatMemory" "QuietUninstallString"
    DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WeChatMemory" "URLInfoAbout"
    DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WeChatMemory" "NoModify"
    DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WeChatMemory" "NoRepair"
    DeleteRegKey /ifempty HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WeChatMemory"
    uninstall_done:
SectionEnd
