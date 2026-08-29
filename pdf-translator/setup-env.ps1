$ErrorActionPreference = "Stop"
$utf8 = New-Object System.Text.UTF8Encoding($false)
[Console]::InputEncoding = $utf8
[Console]::OutputEncoding = $utf8
$OutputEncoding = $utf8

Set-Location -LiteralPath $PSScriptRoot
$env:PYTHONUNBUFFERED = "1"
$env:PIP_DISABLE_PIP_VERSION_CHECK = "1"
$mirrorIndex = "https://pypi.tuna.tsinghua.edu.cn/simple"
$officialIndex = "https://pypi.org/simple"
$hfMirror = "https://hf-mirror.com"
$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
$requirements = Join-Path $PSScriptRoot "requirements.txt"

function Wait-BeforeExit {
    if ($env:PDF_TRANSLATOR_NONINTERACTIVE -ne "1") {
        [void](Read-Host "按回车键关闭窗口")
    }
}

function Stop-Setup([string]$Message) {
    Write-Host ""
    Write-Host "  >> $Message" -ForegroundColor Red
    Write-Host ""
    Wait-BeforeExit
    exit 1
}

function Test-SupportedPython([string]$PythonPath) {
    if (-not $PythonPath -or -not (Test-Path -LiteralPath $PythonPath)) {
        return $false
    }
    & $PythonPath -c "import sys; raise SystemExit(0 if (3, 10) <= sys.version_info[:2] < (3, 14) else 1)" 2>$null
    return $LASTEXITCODE -eq 0
}

function Find-SupportedPython {
    $commonPaths = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python311\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python310\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\python.exe")
    )
    foreach ($candidate in $commonPaths) {
        if (Test-SupportedPython $candidate) {
            return $candidate
        }
    }

    $launcher = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($launcher) {
        foreach ($version in @("3.12", "3.11", "3.10", "3.13")) {
            $previousPreference = $ErrorActionPreference
            $ErrorActionPreference = "SilentlyContinue"
            try {
                $candidate = (& $launcher.Source "-$version" -c "import sys; print(sys.executable)" 2>$null | Select-Object -First 1)
                $launcherExitCode = $LASTEXITCODE
            } finally {
                $ErrorActionPreference = $previousPreference
            }
            if ($launcherExitCode -eq 0 -and (Test-SupportedPython $candidate)) {
                return $candidate.Trim()
            }
        }
    }

    $python = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($python -and (Test-SupportedPython $python.Source)) {
        return $python.Source
    }
    return $null
}

function Invoke-Pip([string[]]$Arguments, [string]$IndexUrl) {
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $venvPython -m pip @Arguments -i $IndexUrl 2>&1 | Out-Host
        $succeeded = $LASTEXITCODE -eq 0
    } finally {
        $ErrorActionPreference = $previousPreference
    }
    return $succeeded
}

function Invoke-AssetWarmup([string]$Endpoint) {
    if ($Endpoint) {
        $env:HF_ENDPOINT = $Endpoint
    } else {
        Remove-Item Env:HF_ENDPOINT -ErrorAction SilentlyContinue
    }
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $venvPython -c "from babeldoc.assets.assets import warmup; warmup()" 2>&1 | Out-Host
        $succeeded = $LASTEXITCODE -eq 0
    } finally {
        $ErrorActionPreference = $previousPreference
    }
    return $succeeded
}

Write-Host ""
Write-Host "=========================================="
Write-Host "  PDF 翻译工具 - 一键环境配置"
Write-Host "=========================================="
Write-Host ""

Write-Host "[1/5] 检查 Python..."
$pythonExe = Find-SupportedPython
if (-not $pythonExe) {
    Write-Host "  > 未找到 Python 3.10 - 3.13，正在安装 Python 3.12..."
    $winget = Get-Command winget.exe -ErrorAction SilentlyContinue
    if (-not $winget) {
        Stop-Setup "系统没有 winget。请手动安装 Python 3.12，并勾选 Add Python to PATH。"
    }
    & $winget.Source install Python.Python.3.12 --accept-source-agreements --accept-package-agreements --silent
    $pythonExe = Find-SupportedPython
    if (-not $pythonExe) {
        Stop-Setup "Python 自动安装失败，请手动安装 Python 3.12。"
    }
}
if (-not (Test-SupportedPython $pythonExe)) {
    Stop-Setup "没有找到可用的 Python 3.10 - 3.13。"
}
$pythonVersion = & $pythonExe --version 2>&1
Write-Host "  > $pythonVersion"

Write-Host ""
Write-Host "[2/5] 配置虚拟环境..."
$rebuildVenv = -not (Test-SupportedPython $venvPython)
if ($rebuildVenv) {
    Write-Host "  > 正在创建兼容的虚拟环境..."
    & $pythonExe -m venv --clear (Join-Path $PSScriptRoot ".venv")
    if ($LASTEXITCODE -ne 0) {
        Stop-Setup "创建虚拟环境失败。"
    }
} else {
    Write-Host "  > 现有虚拟环境版本兼容，将检查并同步依赖"
}

Write-Host ""
Write-Host "[3/5] 安装并同步依赖（首次可能需要数分钟）..."
$baseArgs = @("install", "--upgrade", "pip", "setuptools", "wheel")
if (-not (Invoke-Pip $baseArgs $mirrorIndex)) {
    Write-Host "  > 镜像站升级基础工具失败，改用官方源重试..."
    if (-not (Invoke-Pip $baseArgs $officialIndex)) {
        Stop-Setup "pip 基础工具升级失败，请检查网络、代理或证书设置。"
    }
}

$dependencyArgs = @("install", "--upgrade", "-r", $requirements)
if (-not (Invoke-Pip $dependencyArgs $mirrorIndex)) {
    Write-Host "  > 镜像站安装失败，改用官方 PyPI 重试..."
    if (-not (Invoke-Pip $dependencyArgs $officialIndex)) {
        Stop-Setup "依赖安装失败。请保留上方完整错误信息以便排查。"
    }
}

Write-Host ""
Write-Host "[4/5] 检查环境完整性..."
& $venvPython -c "import fastapi, flask, tomlkit, waitress"
if ($LASTEXITCODE -ne 0) {
    Stop-Setup "Web 依赖不完整，请重新运行本脚本。"
}
Write-Host "  > Web 依赖正常"
& $venvPython -m pip check
if ($LASTEXITCODE -ne 0) {
    Stop-Setup "检测到依赖冲突，请保留上方完整错误信息。"
}
& (Join-Path $PSScriptRoot ".venv\Scripts\pdf2zh_next.exe") --version
if ($LASTEXITCODE -ne 0) {
    Stop-Setup "pdf2zh_next 未正确安装。"
}

Write-Host ""
Write-Host "[5/5] 初始化字体和模型资源（首次可能需要几分钟）..."
$warmupOk = $false
foreach ($attempt in 1..2) {
    Write-Host "  > 镜像站第 $attempt 次尝试..."
    if (Invoke-AssetWarmup $hfMirror) {
        $warmupOk = $true
        break
    }
    Start-Sleep -Seconds 3
}
if (-not $warmupOk) {
    Write-Host "  > 镜像站不可用，改用 HuggingFace 官方地址重试..."
    $warmupOk = Invoke-AssetWarmup $null
}
if (-not $warmupOk) {
    Stop-Setup "翻译资源初始化失败。请切换稳定网络或代理后重试，也可以使用上游 with-assets 离线资源包。"
}

Write-Host ""
Write-Host "==========================================" -ForegroundColor Green
Write-Host "  环境配置完成！" -ForegroundColor Green
Write-Host "  双击 启动服务(自动打开浏览器).cmd 即可使用"
Write-Host "==========================================" -ForegroundColor Green
Write-Host ""
Wait-BeforeExit
exit 0
