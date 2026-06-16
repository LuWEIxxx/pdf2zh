@echo off
chcp 65001 >nul
title PDF 翻译工具 - 环境配置
cd /d "%~dp0"

echo.
echo ==========================================
echo   PDF 翻译工具 - 一键环境配置
echo ==========================================
echo.

REM ============================================
REM  1. 检查 & 安装 Python
REM ============================================
echo [1/3] 检查 Python...
where python >nul 2>nul
if %errorlevel%==0 (
    python --version 2>nul
    echo   ^> Python 已安装
    goto :check_venv
)

if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" (
    set "PATH=%LOCALAPPDATA%\Programs\Python\Python312;%LOCALAPPDATA%\Programs\Python\Python312\Scripts;%PATH%"
    echo   ^> 找到本地 Python
    goto :check_venv
)

if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" (
    set "PATH=%LOCALAPPDATA%\Programs\Python\Python313;%LOCALAPPDATA%\Programs\Python\Python313\Scripts;%PATH%"
    echo   ^> 找到本地 Python
    goto :check_venv
)

echo.
echo   Python 未安装，正在通过 winget 自动安装...
echo   请稍候，可能需要几分钟...
echo.
winget install Python.Python.3.12 --accept-source-agreements --accept-package-agreements --silent 2>nul

if %errorlevel% neq 0 (
    echo.
    echo   ^>^> 自动安装失败！
    echo   ^>^> 请手动安装 Python 3.12+：
    echo   ^>^> https://www.python.org/downloads/
    echo   ^>^> 安装时务必勾选 "Add Python to PATH"
    echo.
    pause
    exit /b 1
)

set "PATH=%LOCALAPPDATA%\Programs\Python\Python312;%LOCALAPPDATA%\Programs\Python\Python312\Scripts;%PATH%"
echo   ^> Python 安装完成

:check_venv
echo.
REM ============================================
REM  2. 创建虚拟环境 & 安装依赖
REM ============================================
echo [2/3] 配置虚拟环境...

if exist ".venv\Scripts\python.exe" (
    echo   ^> 虚拟环境已存在
    set "SKIP_INSTALL=1"
)

if not defined SKIP_INSTALL (
    python -m venv .venv
    if %errorlevel% neq 0 (
        echo   ^>^> 创建虚拟环境失败！
        pause
        exit /b 1
    )
    echo   ^> 虚拟环境已创建
)

call ".venv\Scripts\activate.bat"

if not defined SKIP_INSTALL (
    echo.
    echo [3/3] 安装依赖包（首次约需 2-5 分钟）...
    echo.
    pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
    if %errorlevel% neq 0 (
        echo.
        echo   ^>^> 依赖安装失败！请检查网络连接
        pause
        exit /b 1
    )
) else (
    echo.
    echo [3/3] 依赖已安装，跳过
)

REM ============================================
REM  完成
REM ============================================
echo.
echo ==========================================
echo   环境配置完成！
echo.
echo   双击 "启动服务.cmd" 即可使用
echo   或直接执行: python translate.py --serve
echo ==========================================
echo.
pause
