; Build with absolute APPDIR, MANIFEST, OUTFILE and a numeric three-part VERSION.
; The generated manifest lists only packaged files and non-recursive RMDir commands.
!if /FileExists "${NSISDIR}/Stubs/lzma_solid-amd64-unicode"
    Target amd64-unicode
!else
    Unicode true
!endif
!include MUI2.nsh
!include Sections.nsh
!include FileFunc.nsh
!include WinVer.nsh
!include x64.nsh

Name "TokenLens"
BrandingText "TokenLens ${VERSION}"
OutFile "${OUTFILE}"
RequestExecutionLevel user
ManifestDPIAware true
ManifestSupportedOS Win10
SetCompressor /SOLID lzma
SetCompressorDictSize 16
VIProductVersion "${VERSION}.0"
VIAddVersionKey "ProductName" "TokenLens"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "FileDescription" "TokenLens for Windows x64"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "LegalCopyright" "Copyright (c) 2026 sauucee"

!define PRODUCT_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\TokenLens"
!define MENU "$SMPROGRAMS\TokenLens"
!define STARTUP "$SMSTARTUP\TokenLens Tray.lnk"
!define MUI_ICON "${APPDIR}/TokenLens.ico"
!define MUI_UNICON "${APPDIR}/TokenLens.ico"
!define MUI_PAGE_HEADER_TEXT "Install TokenLens"
!define MUI_PAGE_HEADER_SUBTEXT "Open the dashboard and tray from your Start menu."
!define MUI_COMPONENTSPAGE_TEXT_TOP "TokenLens installs for your account only. You can open the tray manually or let it start each time you sign in."
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\TokenLens.exe"
!define MUI_FINISHPAGE_RUN_TEXT "Open the dashboard"
!insertmacro MUI_PAGE_FINISH
!define MUI_UNCONFIRMPAGE_TEXT_TOP "Remove TokenLens and its shortcuts? Your local usage history and appearance settings will be kept."
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

; The app and the usage cache never share a directory. Ignore any /D override.
!macro UserPaths
    SetShellVarContext current
    SetRegView 64
    StrCpy $INSTDIR "$LOCALAPPDATA\Programs\TokenLens"
!macroend

; Do not force-close a scan or overwrite in-use binaries. The launchers can
; exit before Python, so check the loaded runtime as well as both launchers.
!macro CheckClosed
    retry:
    StrCpy $1 ""
    !insertmacro CheckFile "$INSTDIR\TokenLens.exe"
    !insertmacro CheckFile "$INSTDIR\tokenlens-cli.exe"
    FindFirst $1 $2 "$INSTDIR\runtime\bin\libpython*.dll"
    ${While} $2 != ""
        !insertmacro CheckFile "$INSTDIR\runtime\bin\$2"
        FindNext $1 $2
    ${EndWhile}
    FindClose $1
    ClearErrors
    Goto ready
    busy:
    ${If} $1 != ""
        FindClose $1
    ${EndIf}
    MessageBox MB_ICONEXCLAMATION|MB_RETRYCANCEL "Close the TokenLens dashboard, quit the tray and let any scan finish, then try again." /SD IDCANCEL IDRETRY retry
    SetErrorLevel 32
    Abort
    ready:
!macroend

!macro CheckFile path
    ${If} ${FileExists} "${path}"
        System::Call 'kernel32::CreateFileW(w "${path}", i 0x40000000, i 0, p 0, i 3, i 0, p 0) p.r0'
        StrCmp $0 -1 busy
        System::Call 'kernel32::CloseHandle(p r0)'
    ${EndIf}
!macroend

Section "TokenLens" App
    SectionIn RO
    !insertmacro CheckClosed
    ; The old installer knows which runtime files became obsolete. Wait for
    ; it to finish before installing this version. Never recursively delete.
    ReadRegStr $0 HKCU "${PRODUCT_KEY}" "InstallLocation"
    ${If} $0 == $INSTDIR
    ${AndIf} ${FileExists} "$INSTDIR\Uninstall.exe"
        ClearErrors
        ExecWait '"$INSTDIR\Uninstall.exe" /S _?=$INSTDIR' $0
        ${If} ${Errors}
        ${OrIf} $0 != 0
            MessageBox MB_ICONSTOP|MB_OK "Could not remove the previous version of TokenLens." /SD IDOK
            SetErrorLevel 1
            Abort
        ${EndIf}
    ${EndIf}
    SetOutPath "$INSTDIR"
    File /r "${APPDIR}/*"
    WriteUninstaller "$INSTDIR\Uninstall.exe"
    CreateDirectory "${MENU}"
    CreateShortcut "${MENU}\TokenLens.lnk" "$INSTDIR\TokenLens.exe"
    CreateShortcut "${MENU}\TokenLens Tray.lnk" "$INSTDIR\TokenLens.exe" "tray"
    WriteRegStr HKCU "${PRODUCT_KEY}" "DisplayName" "TokenLens"
    WriteRegStr HKCU "${PRODUCT_KEY}" "DisplayVersion" "${VERSION}"
    WriteRegStr HKCU "${PRODUCT_KEY}" "DisplayIcon" "$INSTDIR\TokenLens.exe"
    WriteRegStr HKCU "${PRODUCT_KEY}" "InstallLocation" "$INSTDIR"
    WriteRegStr HKCU "${PRODUCT_KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
    WriteRegStr HKCU "${PRODUCT_KEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
    WriteRegDWORD HKCU "${PRODUCT_KEY}" "NoModify" 1
    WriteRegDWORD HKCU "${PRODUCT_KEY}" "NoRepair" 1
    SectionGetSize ${App} $0
    WriteRegDWORD HKCU "${PRODUCT_KEY}" "EstimatedSize" $0
SectionEnd

Section /o "Start tray at sign-in" Tray
    CreateShortcut "${STARTUP}" "$INSTDIR\TokenLens.exe" "tray"
SectionEnd

!insertmacro MUI_FUNCTION_DESCRIPTION_BEGIN
    !insertmacro MUI_DESCRIPTION_TEXT ${App} "Read local agent usage and view your daily totals, models and sessions."
    !insertmacro MUI_DESCRIPTION_TEXT ${Tray} "Run a scan every three minutes while the tray is open. You can quit from its menu at any time."
!insertmacro MUI_FUNCTION_DESCRIPTION_END

Function .onInit
    ${IfNot} ${RunningX64}
    ${OrIfNot} ${AtLeastWin10}
        MessageBox MB_ICONSTOP|MB_OK "TokenLens requires 64-bit Windows 10 or later." /SD IDOK
        SetErrorLevel 1
        Abort
    ${EndIf}
    !insertmacro UserPaths
    ${GetParameters} $0
    ClearErrors
    ${GetOptions} $0 "/TRAYSTARTUP" $1
    ${IfNot} ${Errors}
    ${OrIf} ${FileExists} "${STARTUP}"
        !insertmacro SelectSection ${Tray}
    ${EndIf}
FunctionEnd

Function un.onInit
    !insertmacro UserPaths
FunctionEnd

Section "Uninstall"
    !insertmacro CheckClosed
    SetOutPath "$TEMP"
    !include /CHARSET=UTF8 "${MANIFEST}"
    Delete "${STARTUP}"
    Delete "${MENU}\TokenLens.lnk"
    Delete "${MENU}\TokenLens Tray.lnk"
    RMDir "${MENU}"
    Delete "$INSTDIR\Uninstall.exe"
    RMDir "$INSTDIR"
    DeleteRegKey HKCU "${PRODUCT_KEY}"
SectionEnd
