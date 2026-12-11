Unicode true
RequestExecutionLevel user
SetCompressor zlib
CRCCheck force

!include "MUI2.nsh"
!include "FileFunc.nsh"
!include "LogicLib.nsh"
!include "WinVer.nsh"
!include "x64.nsh"

!define APP_NAME "魔之谷客服助手"
!define APP_EXE "魔之谷客服.exe"
!define APP_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\VoMSupport"
!define APP_HOME "$LOCALAPPDATA\Programs\VoMSupport"
!define APP_UNINSTALL "$LOCALAPPDATA\VoMSupport\installer\Uninstall.exe"

Name "${APP_NAME} ${VERSION}"
OutFile "${OUTPUT}"
InstallDir "${APP_HOME}"
VIProductVersion "${VERSION}.0"
VIAddVersionKey "ProductName" "${APP_NAME}"
VIAddVersionKey "FileDescription" "${APP_NAME}安装程序"
VIAddVersionKey "CompanyName" "VoMSupport"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "LegalCopyright" "Copyright (c) 2026 leovyy"

!define MUI_ABORTWARNING
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_FUNCTION OpenAssistant
!define MUI_FINISHPAGE_RUN_TEXT "打开魔之谷客服助手"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"

Var Staging
Var Previous

Function .onInit
    SetShellVarContext current
    StrCpy $INSTDIR "${APP_HOME}"
    ${IfNot} ${AtLeastWin10}
    ${OrIfNot} ${RunningX64}
        MessageBox MB_ICONSTOP "请在 Windows 10 或 Windows 11 的 64 位系统上运行这个安装程序。" /SD IDOK
        SetErrorLevel 1
        Abort
    ${EndIf}
    SetRegView 64
    ; 固定使用独立的程序目录。遇到用户自建的目录或链接时不覆盖原有文件。
    System::Call 'kernel32::GetFileAttributesW(w "$INSTDIR") i.r0'
    ${If} $0 != -1
        IntOp $1 $0 & 0x400
        ReadRegStr $2 HKCU "${APP_KEY}" "InstallLocation"
        ${If} $1 != 0
        ${OrIf} $2 != "$INSTDIR"
            MessageBox MB_ICONSTOP "默认程序目录已有其他文件。请保留或移走原目录后重新运行安装程序。" /SD IDOK
            SetErrorLevel 1
            Abort
        ${EndIf}
        Call IsRunning
        Pop $0
        ${If} $0 != 0
            MessageBox MB_ICONINFORMATION "客服助手还在运行。请退出悬浮球后重新运行安装程序。" /SD IDOK
            SetErrorLevel 1
            Abort
        ${EndIf}
    ${EndIf}
FunctionEnd

Function IsRunning
    System::Call 'kernel32::OpenMutexW(i 0x00100000, i 0, w "Local\VoM.Support.Agent") p.r0'
    ${If} $0 != 0
        System::Call 'kernel32::CloseHandle(p r0)'
    ${EndIf}
    Push $0
FunctionEnd

Function OpenAssistant
    Call IsRunning
    Pop $0
    ${If} $0 != 0
        MessageBox MB_ICONINFORMATION "客服助手已经在运行，可以继续使用现有的悬浮球。"
        Return
    ${EndIf}
    SetOutPath "$INSTDIR"
    ClearErrors
    Exec '"$INSTDIR\${APP_EXE}"'
    ${If} ${Errors}
        MessageBox MB_ICONSTOP "安装已完成。Windows 未能打开客服助手，请从开始菜单再次打开，并记录系统提示。"
    ${EndIf}
FunctionEnd

Section "${APP_NAME}" SEC_APP
    ; 先在临时目录展开并检查依赖，失败时保留原有版本。
    System::Call 'kernel32::GetCurrentProcessId() i.r0'
    StrCpy $Staging "$INSTDIR.setup-$0"
    StrCpy $Previous "$INSTDIR.setup-previous-$0"
    IfFileExists "$Staging" install_error
    IfFileExists "$Previous" install_error
    InitPluginsDir
    SetOutPath "$PLUGINSDIR"
    ; 安装器内嵌发布时校验过的完整 ZIP，安装过程无需联网或让用户手动解压。
    SetCompress off
    File /oname=package.zip "${PACKAGE}"
    SetCompress auto
    IfErrors stage_error
    CreateDirectory "$Staging"
    DetailPrint "正在展开程序文件…"
    IfFileExists "$WINDIR\Sysnative\tar.exe" 0 zip_powershell
    nsExec::ExecToStack /TIMEOUT=180000 '"$WINDIR\Sysnative\tar.exe" -xf "$PLUGINSDIR\package.zip" -C "$Staging"'
    Pop $0
    Pop $1
    ${If} $0 == 0
        Goto expanded
    ${EndIf}
    DetailPrint "$1"
    Goto stage_error
zip_powershell:
    ; 较早的 Windows 10 没有系统 tar 时，改用系统提供的 .NET ZIP 解压。
    System::Call 'kernel32::SetEnvironmentVariableW(w "VOM_SETUP_ARCHIVE", w "$PLUGINSDIR\package.zip") i'
    System::Call 'kernel32::SetEnvironmentVariableW(w "VOM_SETUP_TARGET", w "$Staging") i'
    nsExec::ExecToStack /TIMEOUT=180000 `"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -Command "Add-Type -AssemblyName System.IO.Compression.FileSystem; [IO.Compression.ZipFile]::ExtractToDirectory([Environment]::GetEnvironmentVariable('VOM_SETUP_ARCHIVE'),[Environment]::GetEnvironmentVariable('VOM_SETUP_TARGET'))"`
    Pop $0
    Pop $1
    ${If} $0 != 0
        DetailPrint "$1"
        Goto stage_error
    ${EndIf}
expanded:
    Delete "$PLUGINSDIR\package.zip"
    IfFileExists "$Staging\${APP_EXE}" 0 stage_error
    SetOutPath "$Staging\ui\python"
    ; Visual Studio 可再发行 x64 CRT 随应用部署，新电脑无需手工装运行库。
    File "${CRT}\msvcp140.dll"
    File "${CRT}\msvcp140_1.dll"
    File "${CRT}\vcruntime140.dll"
    File "${CRT}\vcruntime140_1.dll"
    IfErrors stage_error
    DetailPrint "正在检查桌面、截图识别和 Excel 运行组件…"
    nsExec::ExecToStack /TIMEOUT=45000 '"$Staging\ui\python\python.exe" -E -s -B -c "import tkinter, cv2, onnxruntime, openpyxl; from PIL import ImageTk"'
    Pop $0
    Pop $1
    ${If} $0 != 0
        DetailPrint "$1"
        SetOutPath "$LOCALAPPDATA\Programs"
        RMDir /r "$Staging"
        MessageBox MB_ICONSTOP "此电脑上的运行组件检查失败。安装未完成。请在安装窗口点击显示详细信息，保存错误内容。" /SD IDOK
        SetErrorLevel 1
        Abort
    ${EndIf}
    SetOutPath "$LOCALAPPDATA\Programs"
    IfFileExists "$INSTDIR\*.*" 0 place_new
    ClearErrors
    Rename "$INSTDIR" "$Previous"
    IfErrors stage_error
place_new:
    ClearErrors
    Rename "$Staging" "$INSTDIR"
    IfErrors restore_previous
    ; 卸载项在用户数据目录下独立存放，应用内更新替换程序目录时仍可卸载。
    CreateDirectory "$LOCALAPPDATA\VoMSupport\installer"
    ClearErrors
    WriteUninstaller "${APP_UNINSTALL}"
    IfErrors registration_error
    WriteRegStr HKCU "${APP_KEY}" "DisplayName" "${APP_NAME}"
    WriteRegStr HKCU "${APP_KEY}" "DisplayVersion" "${VERSION}"
    WriteRegStr HKCU "${APP_KEY}" "Publisher" "VoMSupport"
    WriteRegStr HKCU "${APP_KEY}" "InstallLocation" "$INSTDIR"
    WriteRegStr HKCU "${APP_KEY}" "UninstallString" '"${APP_UNINSTALL}"'
    WriteRegStr HKCU "${APP_KEY}" "DisplayIcon" "$INSTDIR\${APP_EXE}"
    WriteRegDWORD HKCU "${APP_KEY}" "NoModify" 1
    WriteRegDWORD HKCU "${APP_KEY}" "NoRepair" 1
    SetOutPath "$INSTDIR"
    CreateShortcut "$SMPROGRAMS\${APP_NAME}.lnk" "$INSTDIR\${APP_EXE}"
    IfFileExists "$Previous\*.*" 0 installed
    RMDir /r "$Previous"
    Goto installed
registration_error:
    SetOutPath "$LOCALAPPDATA\Programs"
    Rename "$INSTDIR" "$Staging"
restore_previous:
    IfFileExists "$Previous\*.*" 0 stage_error
    Rename "$Previous" "$INSTDIR"
stage_error:
    SetOutPath "$LOCALAPPDATA\Programs"
    RMDir /r "$Staging"
install_error:
    MessageBox MB_ICONSTOP "程序文件安装失败，请检查目标目录权限和可用空间后重试。原有客服记录保留。" /SD IDOK
    SetErrorLevel 1
    Abort
installed:
SectionEnd

Function un.onInit
    SetShellVarContext current
    SetRegView 64
    StrCpy $INSTDIR "${APP_HOME}"
    ReadRegStr $0 HKCU "${APP_KEY}" "InstallLocation"
    System::Call 'kernel32::GetFileAttributesW(w "$INSTDIR") i.r1'
    StrCpy $2 0
    ${If} $1 != -1
        IntOp $2 $1 & 0x400
    ${EndIf}
    ${If} $0 != "$INSTDIR"
    ${OrIf} $2 != 0
        MessageBox MB_ICONSTOP "没有找到安全的客服助手程序目录。" /SD IDOK
        SetErrorLevel 1
        Abort
    ${EndIf}
    System::Call 'kernel32::OpenMutexW(i 0x00100000, i 0, w "Local\VoM.Support.Agent") p.r0'
    ${If} $0 != 0
        System::Call 'kernel32::CloseHandle(p r0)'
        MessageBox MB_ICONINFORMATION "请先退出客服悬浮球，再卸载程序。" /SD IDOK
        SetErrorLevel 1
        Abort
    ${EndIf}
FunctionEnd

Section "Uninstall"
    ; 卸载只删除固定程序目录、快捷方式及卸载信息，保留用户设置和归档。
    SetOutPath "$LOCALAPPDATA\Programs"
    ClearErrors
    RMDir /r "$INSTDIR"
    IfErrors uninstall_error
    Delete "$SMPROGRAMS\${APP_NAME}.lnk"
    DeleteRegKey HKCU "${APP_KEY}"
    Delete /REBOOTOK "${APP_UNINSTALL}"
    RMDir /REBOOTOK "$LOCALAPPDATA\VoMSupport\installer"
    Goto uninstalled
uninstall_error:
    MessageBox MB_ICONSTOP "部分程序文件正在使用。请退出客服助手后重试卸载。" /SD IDOK
    SetErrorLevel 1
    Abort
uninstalled:
SectionEnd
