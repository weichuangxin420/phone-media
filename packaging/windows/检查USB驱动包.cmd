@echo off
chcp 65001 >nul
call "%~dp0apple-usb-driver\检查USB驱动包.cmd"
exit /b %errorlevel%
