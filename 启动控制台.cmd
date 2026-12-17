@echo off
cd /d "%~dp0"
".venv\Scripts\python.exe" -X utf8 -m armischestra editor --open-control
if errorlevel 1 pause
