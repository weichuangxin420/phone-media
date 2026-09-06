@echo off
cd /d "%~dp0"
start "" "%~dp0runtime\pythonw.exe" -X utf8 "%~dp0app.py"
