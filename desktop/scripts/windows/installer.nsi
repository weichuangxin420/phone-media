!include "MUI2.nsh"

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

; 安装归属标记：文件名固定、内容为 INI，卸载前同时校验 Marker 值，
; 不能只凭“目录里有 Uninstall.exe”判断归属（卸载器自身也叫这个名字）。
!define OWNER_MARKER ".phone-media-install"
!define OWNER_TOKEN "PhoneMediaDesktopInstaller"

Unicode true
SetCompressor /SOLID lzma
RequestExecutionLevel user

Name "${PRODUCT_NAME}"
OutFile "${OUT_FILE}"
; 默认固定安装到当前用户的 Programs 目录。这里不再读取注册表中的旧安装路径，
; 否则它会覆盖默认目录，违背固定目录的目标；标准 NSIS 的 /D=... 参数仍保留，
; 供构建自检临时指定目录，不改 package_windows_app.sh。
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

!insertmacro MUI_PAGE_WELCOME
; 不提供目录选择页：安装目录由 InstallDir 固定，避免用户把应用装进
; 已有目录后，卸载时误删该目录中的非应用文件。
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"

Section "安装" SecInstall
  SetShellVarContext current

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
    StrCpy $0 ""
    StrCpy $1 ""
    FindFirst $0 $1 "$INSTDIR\*.*"
    StrCmp $1 "" install_dir_empty
    FindClose $0
    MessageBox MB_ICONSTOP|MB_OK "安装目录：$\r$\n$INSTDIR$\r$\n$\r$\n该目录不是 Phone Media 的安装目录：既没有归属标记，也没有可确认的旧版安装。为保护目录中的现有文件，安装已中止。$\r$\n$\r$\n请先手动清理该目录后重试。" /SD IDOK
    Abort

  install_dir_empty:
    FindClose $0

  install_dir_ok:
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
    CreateShortCut "$DESKTOP\${PRODUCT_NAME}.lnk" "$INSTDIR\Phone Media.exe" "" "$INSTDIR\installer.ico" 0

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
    Goto install_done

  install_marker_failed:
    MessageBox MB_ICONSTOP|MB_OK "无法写入安装归属标记，安装已中止：$\r$\n$INSTDIR$\r$\n$\r$\n请确认该目录可写后重试。" /SD IDOK
    Abort

  install_done:
SectionEnd

Section "Uninstall"
  SetShellVarContext current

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
    ; 快捷方式和注册表无论是否确认目录归属都要清掉；目录内容则必须
    ; 等到下面确认归属后才删除。
    Delete "$DESKTOP\${PRODUCT_NAME}.lnk"
    Delete "$SMPROGRAMS\${PRODUCT_NAME}\${PRODUCT_NAME}.lnk"
    RMDir "$SMPROGRAMS\${PRODUCT_NAME}"

    DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\PhoneMediaDesktop"
    DeleteRegKey HKCU "Software\Phone Media"

    StrCmp $R0 "1" uninstall_delete_files
    ; 没有归属证据：只删快捷方式/注册表，保留目录中的全部文件。
    Goto uninstall_done

  uninstall_delete_files:
    ; 为什么不能对整个 $INSTDIR 做递归删除：$INSTDIR 可能来自 /D 或历史
    ; 安装，指向用户已有目录；无条件递归删除会连同无关文件一起删掉。这里只
    ; 删除应用根文件、resources 与 locales 两个应用子目录，最后用非递归
    ; RMDir 删除空根目录；无法删除的未知子目录会让根目录保留。
    Delete "$INSTDIR\*.*"
    RMDir /r "$INSTDIR\resources"
    RMDir /r "$INSTDIR\locales"
    Delete "$INSTDIR\${OWNER_MARKER}"
    Delete "$INSTDIR\Uninstall.exe"
    RMDir "$INSTDIR"

  uninstall_done:
SectionEnd
