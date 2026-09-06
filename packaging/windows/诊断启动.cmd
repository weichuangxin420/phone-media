@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "%~dp0launch_windows.ps1" -Diagnostic -NoErrorDialog
set "launch_result=%errorlevel%"
echo.
echo 应用已退出，按任意键关闭此窗口。
pause >nul
exit /b %launch_result%
