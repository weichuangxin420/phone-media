!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "FileFunc.nsh"
!include "nsDialogs.nsh"

; 所有路径和版本由 macOS 上的 package_windows_app.sh 通过 /D 传入。
!ifndef APP_VERSION
  !define APP_VERSION "0.1.0"
!endif
!ifndef PRODUCT_NAME
  !define PRODUCT_NAME "Phone Media"
!endif
!ifndef STAGING_DIR
  !error "STAGING_DIR is required"
!endif
!ifndef OUT_FILE
  !error "OUT_FILE is required"
!endif
!ifndef ICON_FILE
  !error "ICON_FILE is required"
!endif
; 卸载前结束安装目录内残留进程的脚本。由 package_windows_app.sh 传入绝对路径；
; 直接跑 makensis 时回退到与本脚本同目录的文件。
!ifndef RESIDENT_PS
  !define RESIDENT_PS "${__FILEDIR__}pmd-stop-resident.ps1"
!endif

; 安装归属标记：文件名固定、内容为 INI，卸载前同时校验 Marker 值，
; 不能只凭“目录里有 Uninstall.exe”判断归属（卸载器自身也叫这个名字）。
!define OWNER_MARKER ".phone-media-install"
!define OWNER_TOKEN "PhoneMediaDesktopInstaller"

Unicode true
SetCompressor /SOLID lzma
RequestExecutionLevel user

Name "${PRODUCT_NAME}"
OutFile "${OUT_FILE}"
; 默认安装到当前用户的 Programs 目录；用户可在目录选择页改成其它可写位置。
; 升级时 .onInit 会读取 HKCU 中上一次的 InstallDir 作为默认值（显式 /D=... 优先），
; 让旧版自定义目录的用户不用每次手动重选。
InstallDir "$LOCALAPPDATA\Programs\Phone Media"
BrandingText "Phone Media"
ShowInstDetails show
ShowUninstDetails show

VIProductVersion "${APP_VERSION}.0"
VIAddVersionKey "ProductName" "${PRODUCT_NAME}"
VIAddVersionKey "FileDescription" "${PRODUCT_NAME} 安装程序"
VIAddVersionKey "FileVersion" "${APP_VERSION}"
VIAddVersionKey "ProductVersion" "${APP_VERSION}"
VIAddVersionKey "LegalCopyright" "Phone Media"

!define MUI_ABORTWARNING
!define MUI_ICON "${ICON_FILE}"
!define MUI_UNICON "${ICON_FILE}"
!define MUI_FINISHPAGE_RUN "$INSTDIR\Phone Media.exe"
!define MUI_FINISHPAGE_RUN_TEXT "启动 ${PRODUCT_NAME}"
!define MUI_FINISHPAGE_RUN_NOTCHECKED

; 目录页只改安装位置，不改变下面的归属检查：目标目录非空且无法确认属于
; Phone Media 时安装仍会中止，卸载也只删本应用文件。
!define MUI_DIRECTORYPAGE_TEXT_TOP "选择 ${PRODUCT_NAME} 的安装位置。应用文件写入当前用户可写的目录，不需要管理员权限；附加任务页的 iPhone USB 替代驱动栈为可选项，需要管理员权限。$\r$\n如果选择已有目录，安装器会先确认它属于 ${PRODUCT_NAME}，不会覆盖无关文件。"
!define MUI_DIRECTORYPAGE_TEXT_DESTINATION "安装位置"

Var DesktopShortcutCheckbox
Var DesktopShortcutState
Var IosUsbStackCheckbox
Var IosUsbStackState
Var PowerShellExe

; 32 位 NSIS 在 64 位 Windows 上调用 64 位 PowerShell（Sysnative 虚拟目录），
; 避免 WOW64 文件系统重定向和 32 位 PnpDevice/NetTCPIP 模块差异；32 位系统回退原路径。
!macro InitPowerShellExe
  StrCpy $PowerShellExe "$SYSDIR\WindowsPowerShell\v1.0\powershell.exe"
  IfFileExists "$WINDIR\Sysnative\WindowsPowerShell\v1.0\powershell.exe" 0 +2
    StrCpy $PowerShellExe "$WINDIR\Sysnative\WindowsPowerShell\v1.0\powershell.exe"
!macroend

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
; 附加任务页：桌面快捷方式默认勾选，取消后仍保留开始菜单快捷方式。
Page custom OptionsPage OptionsPageLeave
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"

; 初始化：桌面快捷方式默认创建（与旧版行为一致）；没有显式 /D=... 时把
; 上次安装目录作为默认值，方便升级。静默安装不会显示附加任务页，因此这里
; 的默认值同时决定静默安装是否创建桌面快捷方式。
;
; D7：用户的选择记录在 HKCU\Software\Phone Media\DesktopShortcut（1/0）。
; 升级时读回上一次的结果，用户删掉桌面快捷方式后不会被重新创建；更早的
; 版本没有这个值，就按“桌面上是否还有快捷方式”推断；首次安装默认 1。
Function .onInit
  SetShellVarContext current
  !insertmacro InitPowerShellExe
  StrCpy $DesktopShortcutState ${BST_CHECKED}
  ; 可选的 iPhone USB 替代驱动栈：默认关闭；静默安装可用 /EnableIosUsbStack 打开。
  StrCpy $IosUsbStackState "0"
  ${GetOptions} $CMDLINE "/EnableIosUsbStack" $0
  ${IfNot} ${Errors}
    StrCpy $IosUsbStackState "1"
  ${EndIf}

  ${GetOptions} $CMDLINE "/D=" $0
  ${If} ${Errors}
    ReadRegStr $1 HKCU "Software\Phone Media" "InstallDir"
    ${If} $1 != ""
      StrCpy $INSTDIR $1
    ${EndIf}
  ${EndIf}

  ReadRegStr $R6 HKCU "Software\Phone Media" "DesktopShortcut"
  ${If} $R6 == "0"
    StrCpy $DesktopShortcutState ${BST_UNCHECKED}
  ${ElseIf} $R6 == "1"
    ; 记录为“创建”但用户后来自己删了快捷方式：升级时不要再复活它。
    IfFileExists "$DESKTOP\${PRODUCT_NAME}.lnk" 0 pmd_shortcut_deleted
  ${Else}
    ; 没有记录：先看是不是旧版覆盖安装（有 InstallDir），是就按桌面现状推断。
    ReadRegStr $R7 HKCU "Software\Phone Media" "InstallDir"
    ${If} $R7 != ""
      IfFileExists "$DESKTOP\${PRODUCT_NAME}.lnk" 0 pmd_shortcut_deleted
    ${EndIf}
  ${EndIf}
  Goto pmd_shortcut_init_done

  pmd_shortcut_deleted:
    StrCpy $DesktopShortcutState ${BST_UNCHECKED}

  pmd_shortcut_init_done:
FunctionEnd

; ---- 运行中检测（B P3-3） ----
; 应用运行时会锁住 Phone Media.exe 与 resources 里的文件，安装/卸载会写
; 失败或留下新旧混合的一套文件。这里用 Windows 自带的 tasklist + find 判断，
; nsExec 是 NSIS 自带插件（不是新依赖），执行时不弹控制台窗口；命令不可
; 用、超时或任何异常一律按“未运行”处理，不阻塞安装（找不到就跳过）。
; 结果放进 $R9："1" = 正在运行，"0" = 未运行或无法判断。
Function IsAppRunning
  StrCpy $R9 "0"
  ClearErrors
  nsExec::ExecToStack 'cmd /C tasklist /FI "IMAGENAME eq Phone Media.exe" /NH /FO CSV | find /I "Phone Media.exe"'
  Pop $0
  Pop $1
  ${If} $0 == "0"
    StrCpy $R9 "1"
  ${EndIf}
FunctionEnd

; 等待应用退出：交互模式让用户关掉应用后点“重试”，点“取消”则中止；
; 静默模式不弹任何窗口，最多等 6 秒（给 updater 退出后的收尾留时间）后
; 放弃，绝不卡住。结果放进 $R9："1" = 仍在运行，调用方负责中止。
Function WaitForAppExit
  StrCpy $R8 "0"
  pmd_wait_loop:
    Call IsAppRunning
    StrCmp $R9 "0" pmd_wait_ok
    ${If} ${Silent}
      IntCmp $R8 6 pmd_wait_give_up
      Sleep 1000
      IntOp $R8 $R8 + 1
      Goto pmd_wait_loop
    ${Else}
      MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "Phone Media 正在运行。$\r$\n$\r$\n安装/卸载需要替换程序文件和 resources 目录，请先完全退出应用（关闭窗口并确认后台进程已结束），然后点「重试」。$\r$\n$\r$\n点「取消」中止本次操作。" IDRETRY pmd_wait_loop
      Goto pmd_wait_give_up
    ${EndIf}
  pmd_wait_ok:
    StrCpy $R9 "0"
    Return
  pmd_wait_give_up:
    StrCpy $R9 "1"
FunctionEnd

; 卸载器是独立的小程序，只能调用 un. 前缀的函数，所以上面两个检测函数
; 在卸载器里各有一份等价实现（同样的 tasklist 判断、同样的静默等待上限）。
Function un.IsAppRunning
  StrCpy $R9 "0"
  ClearErrors
  nsExec::ExecToStack 'cmd /C tasklist /FI "IMAGENAME eq Phone Media.exe" /NH /FO CSV | find /I "Phone Media.exe"'
  Pop $0
  Pop $1
  ${If} $0 == "0"
    StrCpy $R9 "1"
  ${EndIf}
FunctionEnd

Function un.WaitForAppExit
  StrCpy $R8 "0"
  un_pmd_wait_loop:
    Call un.IsAppRunning
    StrCmp $R9 "0" un_pmd_wait_ok
    ${If} ${Silent}
      IntCmp $R8 6 un_pmd_wait_give_up
      Sleep 1000
      IntOp $R8 $R8 + 1
      Goto un_pmd_wait_loop
    ${Else}
      MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "Phone Media 正在运行。$\r$\n$\r$\n卸载需要删除程序文件和 resources 目录，请先完全退出应用（关闭窗口并确认后台进程已结束），然后点「重试」。$\r$\n$\r$\n点「取消」中止本次操作。" IDRETRY un_pmd_wait_loop
      Goto un_pmd_wait_give_up
    ${EndIf}
  un_pmd_wait_ok:
    StrCpy $R9 "0"
    Return
  un_pmd_wait_give_up:
    StrCpy $R9 "1"
FunctionEnd

Function OptionsPage
  nsDialogs::Create 1018
  Pop $0
  ${If} $0 == error
    Abort
  ${EndIf}

  ${NSD_CreateCheckbox} 0 0 100% 12u "在桌面创建 ${PRODUCT_NAME} 快捷方式（推荐）"
  Pop $DesktopShortcutCheckbox
  ${NSD_SetState} $DesktopShortcutCheckbox $DesktopShortcutState

  ${NSD_CreateLabel} 0 15u 100% 16u "快捷方式创建在当前用户桌面；不勾选时仍会创建开始菜单快捷方式。"
  Pop $0

  ${NSD_CreateCheckbox} 0 34u 100% 12u "安装 iPhone USB 替代驱动栈（实验，需要管理员权限）"
  Pop $IosUsbStackCheckbox
  ${NSD_SetState} $IosUsbStackCheckbox $IosUsbStackState

  ${NSD_CreateLabel} 0 50u 100% 34u "仅在 Apple 设备的 iPhone USB 通道不可用时勾选。会请求管理员权限，停用 Apple 设备进程并把 USB 驱动绑定替换为 libusb-win32，安装 usbmuxd 与 27015→37015 端口转发；之后 Apple 设备/iTunes 的 USB 功能可能不可用。不会改动 PDD 安全组件。详见 resources\app\native\ios-usb-stack\README.txt；手机需连接并解锁，且已信任此电脑。"
  Pop $0

  nsDialogs::Show
FunctionEnd

Function OptionsPageLeave
  ${NSD_GetState} $DesktopShortcutCheckbox $DesktopShortcutState
  ${NSD_GetState} $IosUsbStackCheckbox $IosUsbStackState
FunctionEnd

Section "安装" SecInstall
  SetShellVarContext current

  ; ---- 安装前运行中检查 ----
  ; 应用没退出时替换 exe/resources 会失败，或留下新旧混合的文件。
  Call WaitForAppExit
  ${If} $R9 == "1"
    ${If} ${Silent}
      DetailPrint "检测到 Phone Media 仍在运行，静默安装已中止（请先退出应用后重试）。"
      SetErrorLevel 2
      Quit
    ${EndIf}
    ; 交互模式：用户已经在提示框里点了「取消」。
    DetailPrint "应用仍在运行，安装已取消。"
    Abort
  ${EndIf}

  ; ---- 安装前归属检查（绝不覆盖未知目录） ----
  ; 归属成立的两种情况：
  ;   1) 目录中存在本安装器写入且内容正确的归属标记；
  ;   2) 旧版安装：注册表 InstallDir 指向当前目录，且旧版
  ;      Uninstall.exe 与 Phone Media.exe 都存在。
  ; 只检查 Uninstall.exe 不够：任意目录都可能被放入同名文件，且新版
  ; 卸载器自身也叫 Uninstall.exe。
  StrCpy $R0 "0"
  IfFileExists "$INSTDIR\${OWNER_MARKER}" 0 install_check_legacy
  StrCpy $1 ""
  ReadINIStr $1 "$INSTDIR\${OWNER_MARKER}" "PhoneMedia" "Marker"
  StrCmp $1 "${OWNER_TOKEN}" 0 install_check_legacy
  StrCpy $R0 "1"
  Goto install_ownership_done

  install_check_legacy:
    ReadRegStr $2 HKCU "Software\Phone Media" "InstallDir"
    StrCmp $2 "$INSTDIR" 0 install_ownership_done
    IfFileExists "$INSTDIR\Uninstall.exe" 0 install_ownership_done
    IfFileExists "$INSTDIR\Phone Media.exe" 0 install_ownership_done
    StrCpy $R0 "1"

  install_ownership_done:
    StrCmp $R0 "1" install_dir_ok
    ; 目录不存在、为空或已确认归属时继续；否则必须是空目录。
    ; FindFirst 可能返回 "." / ".."，必须跳过，否则卸载后留下的空目录
    ; 会被误判为“有现有文件”，导致再次安装直接中止。
    StrCpy $0 ""
    StrCpy $1 ""
    FindFirst $0 $1 "$INSTDIR\*.*"
  install_scan_entry:
    StrCmp $1 "" install_dir_empty
    StrCmp $1 "." install_scan_next
    StrCmp $1 ".." install_scan_next
    Goto install_dir_not_empty
  install_scan_next:
    FindNext $0 $1
    Goto install_scan_entry
  install_dir_not_empty:
    FindClose $0
    MessageBox MB_ICONSTOP|MB_OK "安装目录：$\r$\n$INSTDIR$\r$\n$\r$\n该目录不是 Phone Media 的安装目录：既没有归属标记，也没有可确认的旧版安装。为保护目录中的现有文件，安装已中止。$\r$\n$\r$\n请先手动清理该目录后重试。" /SD IDOK
    Abort

  install_dir_empty:
    FindClose $0

  install_dir_ok:
    ; 覆盖升级已有安装时，先结束残留在 $INSTDIR 下的辅助守护进程（如后台剪贴板
    ; 同步拉起的 adb.exe server、hdc.exe），避免它们锁住 platform-tools / hdc 文件导致
    ; File /r 覆盖失败。仅在确认目录归属（$R0 == "1"）时执行，不碰首次安装的目录。
    ${If} $R0 == "1"
      DetailPrint "结束安装目录内的残留辅助进程：$INSTDIR"
      InitPluginsDir
      SetOutPath "$PLUGINSDIR"
      File /oname=pmd-stop-resident.ps1 "${RESIDENT_PS}"
      nsExec::ExecToLog '"$PowerShellExe" -NoProfile -ExecutionPolicy Bypass -File "$PLUGINSDIR\pmd-stop-resident.ps1" "$INSTDIR"'
      Pop $0
      Sleep 800
    ${EndIf}
    SetOutPath "$INSTDIR"
    ; 先写标记再复制文件：即使复制中途失败，下一次安装仍能识别这是本应用
    ; 创建的目录；标记内容同时记录版本，便于人工审计。
    ClearErrors
    WriteINIStr "$INSTDIR\${OWNER_MARKER}" "PhoneMedia" "Marker" "${OWNER_TOKEN}"
    IfErrors install_marker_failed
    WriteINIStr "$INSTDIR\${OWNER_MARKER}" "PhoneMedia" "Version" "${APP_VERSION}"
    IfErrors install_marker_failed

    File /r "${STAGING_DIR}\*.*"
    WriteUninstaller "$INSTDIR\Uninstall.exe"

    CreateDirectory "$SMPROGRAMS\${PRODUCT_NAME}"
    CreateShortCut "$SMPROGRAMS\${PRODUCT_NAME}\${PRODUCT_NAME}.lnk" "$INSTDIR\Phone Media.exe" "" "$INSTDIR\installer.ico" 0
    ; D7：记录用户是否要桌面快捷方式；静默升级时 .onInit 按这条记录决定
    ; 是否重建，用户手动删掉快捷方式后不会被静默升级复活。
    ${If} $DesktopShortcutState == ${BST_CHECKED}
      CreateShortCut "$DESKTOP\${PRODUCT_NAME}.lnk" "$INSTDIR\Phone Media.exe" "" "$INSTDIR\installer.ico" 0
      WriteRegStr HKCU "Software\Phone Media" "DesktopShortcut" "1"
    ${Else}
      WriteRegStr HKCU "Software\Phone Media" "DesktopShortcut" "0"
    ${EndIf}

    WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\PhoneMediaDesktop" "DisplayName" "${PRODUCT_NAME}"
    WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\PhoneMediaDesktop" "DisplayVersion" "${APP_VERSION}"
    WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\PhoneMediaDesktop" "Publisher" "Phone Media"
    WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\PhoneMediaDesktop" "InstallLocation" "$INSTDIR"
    ; 路径含空格（%LOCALAPPDATA%\Programs\Phone Media），注册表值必须带双引号，
    ; 否则 Windows“设置 → 应用”按命令行解析时会把它拆成两段而找不到卸载器。
    WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\PhoneMediaDesktop" "DisplayIcon" "$\"$INSTDIR\installer.ico$\""
    WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\PhoneMediaDesktop" "UninstallString" "$\"$INSTDIR\Uninstall.exe$\""
    WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\PhoneMediaDesktop" "NoModify" 1
    WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\PhoneMediaDesktop" "NoRepair" 1
    WriteRegStr HKCU "Software\Phone Media" "InstallDir" "$INSTDIR"

    ; ---- .apk「打开方式」（只登记为可选程序，不抢系统默认） ----
    ; 用户可在资源管理器「打开方式」里选择 Phone Media；双击仍走系统默认程序。
    WriteRegStr HKCU "Software\Classes\.apk\OpenWithProgids" "PhoneMedia.Apk" ""
    WriteRegStr HKCU "Software\Classes\PhoneMedia.Apk" "" "Phone Media APK 安装包"
    WriteRegStr HKCU "Software\Classes\PhoneMedia.Apk" "FriendlyTypeName" "Phone Media APK 安装包"
    WriteRegStr HKCU "Software\Classes\PhoneMedia.Apk\DefaultIcon" "" "$\"$INSTDIR\installer.ico$\""
    WriteRegStr HKCU "Software\Classes\PhoneMedia.Apk\shell\open" "" "用 Phone Media 安装到 Android"
    WriteRegStr HKCU "Software\Classes\PhoneMedia.Apk\shell\open\command" "" "$\"$INSTDIR\Phone Media.exe$\" $\"%1$\""
    WriteRegStr HKCU "Software\Classes\Applications\Phone Media.exe\SupportedTypes" ".apk" ""
    WriteRegStr HKCU "Software\Classes\Applications\Phone Media.exe\FriendlyAppName" "" "Phone Media"
    WriteRegStr HKCU "Software\Classes\Applications\Phone Media.exe\shell\open\command" "" "$\"$INSTDIR\Phone Media.exe$\" $\"%1$\""
    System::Call 'shell32::SHChangeNotify(i 0x08000000, i 0, i 0, i 0)'
    ; ---- 可选的 iPhone USB 替代驱动栈（需要管理员） ----
    ${If} $IosUsbStackState == ${BST_CHECKED}
      DetailPrint "安装 iPhone USB 替代驱动栈（交互安装会请求管理员权限；静默安装要求当前已是管理员）..."
      ${If} ${Silent}
        nsExec::ExecToLog '"$PowerShellExe" -NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\resources\app\native\ios-usb-stack\install-ios-usb-stack.ps1" -InstallDir "$INSTDIR" -NoElevate'
      ${Else}
        nsExec::ExecToLog '"$PowerShellExe" -NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\resources\app\native\ios-usb-stack\install-ios-usb-stack.ps1" -InstallDir "$INSTDIR"'
      ${EndIf}
      Pop $0
      ${If} $0 == "0"
        DetailPrint "iPhone USB 替代驱动栈已安装。"
      ${Else}
        DetailPrint "iPhone USB 替代驱动栈未安装成功（退出代码 $0）；Phone Media 本身已安装，安装器以非 0 退出。"
        ${IfNot} ${Silent}
          ReadEnvStr $R3 "ProgramData"
          MessageBox MB_ICONEXCLAMATION|MB_OK "iPhone USB 替代驱动栈没有安装成功（退出代码 $0）。$\r$\n$\r$\nPhone Media 已安装，但 iPhone 的 USB 投屏可能仍不可用。交互安装请确认 iPhone 已连接并解锁、在 UAC 提示中允许；静默安装需以管理员身份运行安装器。修正后重新运行安装器并再次勾选该项；已做的部分栈改动也可通过卸载 Phone Media 让卸载器清理。$\r$\n$\r$\n日志：$R3\Phone Media\ios-usb-stack\logs"
        ${EndIf}
        SetErrorLevel $0
      ${EndIf}
    ${EndIf}
    Goto install_done

  install_marker_failed:
    MessageBox MB_ICONSTOP|MB_OK "无法写入安装归属标记，安装已中止：$\r$\n$INSTDIR$\r$\n$\r$\n请确认该目录可写后重试。" /SD IDOK
    Abort

  install_done:
SectionEnd

Section "Uninstall"
  SetShellVarContext current
  !insertmacro InitPowerShellExe

  ; ---- 卸载前运行中检查 ----
  ; 应用运行时会锁住 Phone Media.exe 与 resources 下的文件，静默卸载最多
  ; 等 6 秒后放弃（不弹窗口、不卡住）。
  Call un.WaitForAppExit
  ${If} $R9 == "1"
    ${If} ${Silent}
      DetailPrint "检测到 Phone Media 仍在运行，静默卸载已中止（请先退出应用后重试）。"
      SetErrorLevel 2
      Quit
    ${EndIf}
    DetailPrint "应用仍在运行，卸载已取消。"
    Abort
  ${EndIf}

  ; ---- 卸载前归属检查 ----
  ; 新版安装看标记；旧版安装没有标记，必须同时满足：注册表 InstallDir
  ; 指向当前目录、旧版 Uninstall.exe 存在、Phone Media.exe 存在。
  ; 不能仅凭 Uninstall.exe 判断归属：卸载器自身就运行在这个名字上。
  StrCpy $R0 "0"
  IfFileExists "$INSTDIR\${OWNER_MARKER}" 0 uninstall_check_legacy
  StrCpy $1 ""
  ReadINIStr $1 "$INSTDIR\${OWNER_MARKER}" "PhoneMedia" "Marker"
  StrCmp $1 "${OWNER_TOKEN}" 0 uninstall_check_legacy
  StrCpy $R0 "1"
  Goto uninstall_ownership_done

  uninstall_check_legacy:
    ReadRegStr $2 HKCU "Software\Phone Media" "InstallDir"
    StrCmp $2 "$INSTDIR" 0 uninstall_ownership_done
    IfFileExists "$INSTDIR\Uninstall.exe" 0 uninstall_ownership_done
    IfFileExists "$INSTDIR\Phone Media.exe" 0 uninstall_ownership_done
    StrCpy $R0 "1"

  uninstall_ownership_done:
    ; B P3-2：只有确认目录归属后才动快捷方式和注册表。卸载器可能被复制
    ; 到别处运行（或注册表已被清理），此时无法确认 $INSTDIR 属于本应用，
    ; 就什么都不删：不删快捷方式、不删注册表、不碰目录里的文件。
    StrCmp $R0 "1" uninstall_owned

    DetailPrint "未确认 $INSTDIR 属于 ${PRODUCT_NAME}，已跳过删除：$INSTDIR"
    ${IfNot} ${Silent}
      MessageBox MB_ICONEXCLAMATION|MB_OK "无法确认该目录属于 ${PRODUCT_NAME}：$\r$\n$INSTDIR$\r$\n$\r$\n为避免误删，卸载没有删除任何快捷方式、注册表项或文件。$\r$\n$\r$\n如果这是从其它位置复制过来的安装目录，请在确认内容后手动删除。"
    ${EndIf}
    Goto uninstall_done

  uninstall_owned:
    Delete "$DESKTOP\${PRODUCT_NAME}.lnk"
    Delete "$SMPROGRAMS\${PRODUCT_NAME}\${PRODUCT_NAME}.lnk"
    RMDir "$SMPROGRAMS\${PRODUCT_NAME}"

    DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\PhoneMediaDesktop"
    DeleteRegKey HKCU "Software\Phone Media"
    ; 只删除本应用登记的 .apk「打开方式」值和 ProgID，不碰 .apk 默认处理程序。
    ; 如果用户曾在「打开方式」里勾选始终使用并写入 UserChoice，Windows 不允许
    ; 卸载程序清理该键；卸载后双击 .apk 会提示重新选择程序，需用户在系统里改回。
    DeleteRegValue HKCU "Software\Classes\.apk\OpenWithProgids" "PhoneMedia.Apk"
    DeleteRegKey HKCU "Software\Classes\PhoneMedia.Apk"
    DeleteRegKey HKCU "Software\Classes\Applications\Phone Media.exe"
    System::Call 'shell32::SHChangeNotify(i 0x08000000, i 0, i 0, i 0)'
    ; ---- 移除可选的 iPhone USB 替代驱动栈（若安装过） ----
    ReadEnvStr $R1 "ProgramData"
    IfFileExists "$R1\Phone Media\ios-usb-stack\installed.json" 0 uninstall_ios_stack_done
    IfFileExists "$INSTDIR\resources\app\native\ios-usb-stack\uninstall-ios-usb-stack.ps1" 0 uninstall_ios_stack_missing
    ${If} ${Silent}
      DetailPrint "移除 iPhone USB 替代驱动栈（静默卸载要求管理员上下文，不弹 UAC）..."
      nsExec::ExecToLog '"$PowerShellExe" -NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\resources\app\native\ios-usb-stack\uninstall-ios-usb-stack.ps1" -NoElevate'
    ${Else}
      DetailPrint "移除 iPhone USB 替代驱动栈（将请求管理员权限）..."
      nsExec::ExecToLog '"$PowerShellExe" -NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\resources\app\native\ios-usb-stack\uninstall-ios-usb-stack.ps1"'
    ${EndIf}
    Pop $0
    ${If} $0 == "0"
      DetailPrint "iPhone USB 替代驱动栈已移除，Apple USB 驱动绑定已确认恢复或未使用替代栈。"
    ${ElseIf} $0 == "7"
      DetailPrint "iPhone USB 替代驱动栈清理未完成或 Apple 驱动恢复未确认（退出代码 7）。"
      ${IfNot} ${Silent}
        MessageBox MB_ICONEXCLAMATION|MB_OK "iPhone USB 替代驱动栈未完全移除或 Apple USB 驱动绑定尚未恢复（退出代码 7）。$\r$\n$\r$\n请查看 $R1\Phone Media\ios-usb-stack\logs；连接并解锁 iPhone 后，用管理员 PowerShell 重新运行：$\r$\n$R1\Phone Media\ios-usb-stack\remove-stack.ps1$\r$\n$\r$\n完成后重新打开 Apple 设备。"
      ${EndIf}
      SetErrorLevel 7
    ${ElseIf} $0 == "12"
      DetailPrint "iPhone USB 替代驱动栈清理需要管理员权限（退出代码 12）；Phone Media 应用文件仍会移除。"
      ${IfNot} ${Silent}
        MessageBox MB_ICONEXCLAMATION|MB_OK "未获得管理员权限（退出代码 12），iPhone USB 替代驱动栈未清理。$\r$\n$\r$\n请用管理员身份重新运行卸载器，或在管理员 PowerShell 中运行 $R1\Phone Media\ios-usb-stack\remove-stack.ps1。"
      ${EndIf}
      SetErrorLevel 12
    ${Else}
      DetailPrint "移除 iPhone USB 替代驱动栈未完成（退出代码 $0）。"
      ${IfNot} ${Silent}
        MessageBox MB_ICONEXCLAMATION|MB_OK "移除 iPhone USB 替代驱动栈没有完成（退出代码 $0）。$\r$\n$\r$\n请查看 $R1\Phone Media\ios-usb-stack\logs，或用管理员 PowerShell 运行 $R1\Phone Media\ios-usb-stack\remove-stack.ps1。"
      ${EndIf}
      SetErrorLevel $0
    ${EndIf}
    Goto uninstall_ios_stack_done
  uninstall_ios_stack_missing:
    IfFileExists "$R1\Phone Media\ios-usb-stack\remove-stack.ps1" 0 uninstall_ios_stack_missing_done
    DetailPrint "安装目录缺少卸载脚本，尝试使用 ProgramData 中的 remove-stack.ps1。"
    ${If} ${Silent}
      nsExec::ExecToLog '"$PowerShellExe" -NoProfile -ExecutionPolicy Bypass -File "$R1\Phone Media\ios-usb-stack\remove-stack.ps1" -NoElevate'
    ${Else}
      nsExec::ExecToLog '"$PowerShellExe" -NoProfile -ExecutionPolicy Bypass -File "$R1\Phone Media\ios-usb-stack\remove-stack.ps1"'
    ${EndIf}
    Pop $0
    DetailPrint "ProgramData 卸载脚本退出代码：$0"
    ${If} $0 != "0"
      SetErrorLevel $0
    ${EndIf}
    Goto uninstall_ios_stack_done
  uninstall_ios_stack_missing_done:
    DetailPrint "安装目录与 ProgramData 都缺少 iPhone USB 替代驱动栈卸载脚本，跳过清理。"
    SetErrorLevel 7
  uninstall_ios_stack_done:
    Goto uninstall_delete_files

  uninstall_delete_files:
    ; 卸载前结束残留在安装目录里的辅助进程（hdc 守护进程、adb server 等）。
    ; 它们不是 Phone Media.exe 的子进程，un.WaitForAppExit 看不到，却会锁住
    ; resources 下的文件，导致 RMDir /r 失败并留下整棵 resources 目录。
    ; 只结束可执行文件路径位于 $INSTDIR 下的进程，避免误伤同名系统/第三方进程。
    ;
    ; 2026-11-11 VM 实测：tasklist / Win32_Process 对这类子进程返回的是 8.3 短路径
    ; （...\PHONEM~1\RESOUR~1\hdc\hdc.exe），只和长路径比较会一个都匹配不到。
    ; 这里同时取安装目录的长/短两种写法（Scripting.FileSystemObject），任一命中即结束；
    ; 日志写到 %LOCALAPPDATA%\pmd-uninstall-resident.log 便于离线排查。
    DetailPrint "结束安装目录内的残留进程：$INSTDIR"
    ; 脚本以文件形式编译进安装器（scripts/windows/pmd-stop-resident.ps1），
    ; 不再用 FileWrite 逐行生成——那层 $ / 引号转义会让脚本内容与调试版本
    ; 出现差异（VM 实测脚本能跑完却没有杀掉进程）。
    InitPluginsDir
    SetOutPath "$PLUGINSDIR"
    File /oname=pmd-stop-resident.ps1 "${RESIDENT_PS}"
    nsExec::ExecToLog '"$PowerShellExe" -NoProfile -ExecutionPolicy Bypass -File "$PLUGINSDIR\pmd-stop-resident.ps1" "$INSTDIR"'
    Pop $0
    Sleep 1500

    ; D6：不再 Delete "$INSTDIR\*.*"。$INSTDIR 可能指向用户已有目录（/D 或
    ; 历史安装），通配符会把用户后来放进去的文件一起删掉。这里逐个删除
    ; 安装器明确写入的根文件（清单与 staging 根目录一致）和 resources /
    ; locales 两个应用子目录，最后用非递归 RMDir 删空根目录；未知文件或
    ; 未知子目录会让根目录保留，不会被误删。
    Delete "$INSTDIR\${OWNER_MARKER}"
    Delete "$INSTDIR\Uninstall.exe"
    Delete "$INSTDIR\Phone Media.exe"
    Delete "$INSTDIR\installer.ico"
    Delete "$INSTDIR\LICENSE"
    Delete "$INSTDIR\LICENSES.chromium.html"
    Delete "$INSTDIR\chrome_100_percent.pak"
    Delete "$INSTDIR\chrome_200_percent.pak"
    Delete "$INSTDIR\d3dcompiler_47.dll"
    Delete "$INSTDIR\dxcompiler.dll"
    Delete "$INSTDIR\electron_wer.dll"
    Delete "$INSTDIR\ffmpeg.dll"
    Delete "$INSTDIR\icudtl.dat"
    Delete "$INSTDIR\resources.pak"
    Delete "$INSTDIR\snapshot_blob.bin"
    Delete "$INSTDIR\v8_context_snapshot.bin"
    Delete "$INSTDIR\version"
    Delete "$INSTDIR\vk_swiftshader.dll"
    Delete "$INSTDIR\vk_swiftshader_icd.json"
    Delete "$INSTDIR\vulkan-1.dll"
    RMDir /r "$INSTDIR\resources"
    ; 极少数情况下仍有进程短暂占用文件：再等一会儿重试一次，避免整棵
    ; resources（数百 MB）留在用户磁盘上；仍在占用时登记为重启后删除，
    ; 至少不会永久残留。
    IfFileExists "$INSTDIR\resources\*.*" 0 uninstall_resources_gone
      Sleep 2000
      RMDir /r "$INSTDIR\resources"
      IfFileExists "$INSTDIR\resources\*.*" 0 uninstall_resources_gone
        RMDir /r /REBOOTOK "$INSTDIR\resources"
  uninstall_resources_gone:
    RMDir /r "$INSTDIR\locales"
    RMDir "$INSTDIR"
    ; 卸载器自身仍在 $INSTDIR 中运行，非递归 RMDir 可能删不掉；
    ; 登记重启后删除，避免留下空目录让下一次安装误判。
    RMDir /REBOOTOK "$INSTDIR"

  uninstall_done:
SectionEnd
