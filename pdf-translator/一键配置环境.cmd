@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup-env.ps1"
set "SETUP_EXIT=%ERRORLEVEL%"
exit /b %SETUP_EXIT%
