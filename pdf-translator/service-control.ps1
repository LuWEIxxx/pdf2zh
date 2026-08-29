param(
    [Parameter(Position = 0)]
    [ValidateSet("start", "stop", "restart", "status")]
    [string]$Action = "status",
    [switch]$OpenBrowser,
    [ValidateRange(1, 65535)]
    [int]$Port = 8890
)

$ErrorActionPreference = "Stop"
$utf8 = New-Object System.Text.UTF8Encoding($false)
[Console]::InputEncoding = $utf8
[Console]::OutputEncoding = $utf8
$OutputEncoding = $utf8

Set-Location -LiteralPath $PSScriptRoot
$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
$translateScript = Join-Path $PSScriptRoot "translate.py"
$stateSuffix = if ($Port -eq 8890) { "" } else { "-$Port" }
$statePath = Join-Path $PSScriptRoot ".pdf-translator-service$stateSuffix.json"
$logDir = Join-Path $PSScriptRoot "logs"
$stdoutLog = Join-Path $logDir "service$stateSuffix.log"
$stderrLog = Join-Path $logDir "service$stateSuffix-error.log"
$serviceUrl = "http://127.0.0.1:$Port"

function Get-Health {
    try {
        return Invoke-RestMethod -Uri "$serviceUrl/health" -TimeoutSec 2
    } catch {
        return $null
    }
}

function Get-ListeningProcessId {
    $connection = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($connection) {
        return [int]$connection.OwningProcess
    }
    return $null
}

function Get-ProcessCommandLine([int]$ProcessId) {
    $process = Get-CimInstance Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction SilentlyContinue
    if ($process) {
        return [string]$process.CommandLine
    }
    return ""
}

function Test-ManagedProcess([int]$ProcessId, $State, $Health) {
    $commandLine = Get-ProcessCommandLine $ProcessId
    if (-not $commandLine -or $commandLine -notmatch "(?i)translate\.py" -or $commandLine -notmatch "--serve") {
        return $false
    }

    if ($State -and [int]$State.pid -eq $ProcessId) {
        if ($Health -and $Health.instance_id) {
            return [string]$State.instance_id -eq [string]$Health.instance_id
        }
        return [string]$State.script -eq $translateScript
    }

    # Compatibility path for a service started by the previous foreground
    # scripts, which did not create a state file.
    if ($Health -and $Health.engine) {
        $enginePath = [IO.Path]::GetFullPath([string]$Health.engine)
        return $enginePath.StartsWith(
            $PSScriptRoot + [IO.Path]::DirectorySeparatorChar,
            [StringComparison]::OrdinalIgnoreCase
        )
    }
    return $false
}

function Get-ServiceTarget {
    $state = $null
    if (Test-Path -LiteralPath $statePath) {
        try {
            $state = Get-Content -Raw -LiteralPath $statePath | ConvertFrom-Json
        } catch {
            $state = $null
        }
    }

    $health = Get-Health
    if ($state -and $state.pid) {
        $statePid = [int]$state.pid
        if (Test-ManagedProcess $statePid $state $health) {
            return [pscustomobject]@{ ProcessId = $statePid; State = $state; Health = $health }
        }
    }

    $listeningPid = Get-ListeningProcessId
    if ($listeningPid -and (Test-ManagedProcess $listeningPid $null $health)) {
        return [pscustomobject]@{ ProcessId = $listeningPid; State = $null; Health = $health }
    }
    return $null
}

function Remove-StaleState {
    if (Test-Path -LiteralPath $statePath) {
        Remove-Item -LiteralPath $statePath -Force -ErrorAction SilentlyContinue
    }
}

function Stop-PdfService {
    $target = Get-ServiceTarget
    if (-not $target) {
        $listeningPid = Get-ListeningProcessId
        if ($listeningPid) {
            throw "端口 $Port 被其他程序占用，出于安全考虑未终止该进程。"
        }
        Remove-StaleState
        Write-Host "PDF 翻译服务未运行。"
        return
    }

    Write-Host "正在关闭 PDF 翻译服务 (PID $($target.ProcessId))..."
    & taskkill.exe /PID $target.ProcessId /T /F | Out-Host
    if ($LASTEXITCODE -ne 0) {
        throw "服务进程终止失败。"
    }
    for ($i = 0; $i -lt 30; $i++) {
        if (-not (Get-Process -Id $target.ProcessId -ErrorAction SilentlyContinue)) {
            break
        }
        Start-Sleep -Milliseconds 200
    }
    Remove-StaleState
    Write-Host "PDF 翻译服务已关闭。" -ForegroundColor Green
}

function Start-PdfService {
    if (Get-ServiceTarget) {
        Write-Host "PDF 翻译服务已经运行：$serviceUrl" -ForegroundColor Green
        if ($OpenBrowser) {
            Start-Process $serviceUrl
        }
        return
    }
    $listeningPid = Get-ListeningProcessId
    if ($listeningPid) {
        throw "端口 $Port 已被其他程序占用 (PID $listeningPid)。"
    }
    if (-not (Test-Path -LiteralPath $venvPython)) {
        throw "未检测到虚拟环境，请先运行 一键配置环境.cmd。"
    }

    New-Item -ItemType Directory -Path $logDir -Force | Out-Null
    Remove-StaleState
    $env:PYTHONUNBUFFERED = "1"
    $arguments = @(
        ('"{0}"' -f $translateScript),
        "--serve", "--host", "127.0.0.1", "--port", [string]$Port
    ) -join " "
    Write-Host "正在启动 PDF 翻译服务..."
    $process = Start-Process -FilePath $venvPython -ArgumentList $arguments `
        -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput $stdoutLog -RedirectStandardError $stderrLog

    $health = $null
    for ($i = 0; $i -lt 60; $i++) {
        Start-Sleep -Milliseconds 500
        if ($process.HasExited) {
            $errorTail = if (Test-Path -LiteralPath $stderrLog) {
                (Get-Content -Tail 20 -LiteralPath $stderrLog) -join "`n"
            } else { "" }
            throw "服务启动失败，退出码 $($process.ExitCode)。`n$errorTail"
        }
        $health = Get-Health
        if ($health -and $health.ok) {
            break
        }
    }
    if (-not $health -or -not $health.ok) {
        & taskkill.exe /PID $process.Id /T /F | Out-Null
        throw "服务启动超时，请查看日志：$stderrLog"
    }

    Write-Host "PDF 翻译服务已启动：$serviceUrl (PID $($health.pid))" -ForegroundColor Green
    Write-Host "日志目录：$logDir"
    if ($OpenBrowser) {
        Start-Process $serviceUrl
    }
}

try {
    switch ($Action) {
        "start" { Start-PdfService }
        "stop" { Stop-PdfService }
        "restart" {
            Stop-PdfService
            Start-Sleep -Milliseconds 500
            Start-PdfService
        }
        "status" {
            $target = Get-ServiceTarget
            if ($target) {
                Write-Host "PDF 翻译服务正在运行：$serviceUrl (PID $($target.ProcessId))" -ForegroundColor Green
            } else {
                Write-Host "PDF 翻译服务未运行。"
            }
        }
    }
    exit 0
} catch {
    Write-Host "服务操作失败：$($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
