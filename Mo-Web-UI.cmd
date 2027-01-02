@echo off
chcp 65001 >nul
powershell -ExecutionPolicy Bypass -File "%~dp0start_web_ui.ps1"
if errorlevel 1 pause
