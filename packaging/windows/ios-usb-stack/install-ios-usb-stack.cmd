@echo off
setlocal
set "SCRIPT_DIR=%~dp0"
for %%I in ("%SCRIPT_DIR%..\..\..\..") do set "INSTALL_DIR=%%~fI"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT_DIR%install-ios-usb-stack.ps1" -InstallDir "%INSTALL_DIR%"
set "RC=%ERRORLEVEL%"
echo iPhone USB stack installer exit code: %RC%
exit /b %RC%
