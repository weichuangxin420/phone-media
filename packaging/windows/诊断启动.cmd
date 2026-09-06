@echo off
chcp 65001 >nul
cd /d "%~dp0"
"%~dp0runtime\python.exe" -X utf8 "%~dp0app.py"
echo.
echo 应用已退出，按任意键关闭此窗口。
pause >nul
