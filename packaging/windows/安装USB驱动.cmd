@echo off
chcp 65001 >nul
call "%~dp0apple-usb-driver\安装USB驱动.cmd"
exit /b %errorlevel%
