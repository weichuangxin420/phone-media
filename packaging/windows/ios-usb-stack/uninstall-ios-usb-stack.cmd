@echo off
setlocal
set "SCRIPT_DIR=%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT_DIR%uninstall-ios-usb-stack.ps1"
set "RC=%ERRORLEVEL%"
echo iPhone USB stack uninstaller exit code: %RC%
exit /b %RC%
