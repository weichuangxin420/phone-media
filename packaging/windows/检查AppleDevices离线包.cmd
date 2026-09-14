@echo off
chcp 65001 >nul
call "%~dp0apple-devices-offline\检查离线包.cmd"
exit /b %errorlevel%
