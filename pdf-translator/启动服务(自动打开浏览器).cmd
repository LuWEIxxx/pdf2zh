@echo off
chcp 65001 >nul
title PDF 翻译服务
echo.
echo ==========================================
echo   PDF 翻译工具
echo ==========================================
echo.
echo   启动后将自动打开浏览器
echo   按 Ctrl+C 停止服务
echo ==========================================
echo.

cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo 未检测到环境，请先运行 "一键配置环境.cmd"
    pause
    exit /b 1
)

start http://127.0.0.1:8890

call ".venv\Scripts\activate.bat"
python translate.py --serve
pause

pause
