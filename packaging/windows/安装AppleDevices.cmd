@echo off
chcp 65001 >nul
call "%~dp0apple-devices-offline\安装AppleDevices.cmd"
exit /b %errorlevel%
