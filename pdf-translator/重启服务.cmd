@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0service-control.ps1" restart -OpenBrowser
set "SERVICE_EXIT=%ERRORLEVEL%"
if not "%SERVICE_EXIT%"=="0" pause
exit /b %SERVICE_EXIT%
