@echo off
chcp 65001 >nul
title PDF 翻译服务
echo ==========================================
echo   PDF 翻译 Web 服务
echo   正在启动...
echo ==========================================
echo.
echo 启动后打开浏览器访问: http://127.0.0.1:8890
echo.
echo 按 Ctrl+C 停止服务
echo ==========================================
echo.

cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo 未检测到环境，请先运行 "一键配置环境.cmd"
    pause
    exit /b 1
)

call ".venv\Scripts\activate.bat"
python translate.py --serve
pause

pause
