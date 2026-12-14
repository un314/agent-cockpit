param(
    [string]$BindHost = "127.0.0.1",
    [int]$Port = 18790,
    [string]$CompanyHome = "",
    [string]$MemoryDb = "",
    [switch]$Background,
    [switch]$OpenApp
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$OutputEncoding = New-Object System.Text.UTF8Encoding($false)

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$BaseUrl = "http://${BindHost}:${Port}"
$HealthUrl = "${BaseUrl}/api/health"

function Test-ServerReady {
    param([string]$Url)
    try {
        $resp = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 2
        return ($resp.StatusCode -eq 200)
    } catch {
        return $false
    }
}

function Find-AppBrowser {
    $cmdCandidates = @("msedge.exe", "chrome.exe")
    foreach ($name in $cmdCandidates) {
        $found = Get-Command $name -ErrorAction SilentlyContinue
        if ($found -and (Test-Path $found.Source)) {
            return $found.Source
        }
    }
    $roots = @(
        [Environment]::GetFolderPath("ProgramFilesX86"),
        [Environment]::GetFolderPath("ProgramFiles"),
        $env:LOCALAPPDATA
    ) | Where-Object { -not [string]::IsNullOrWhiteSpace($_) }
    $relPaths = @(
        "Microsoft\Edge\Application\msedge.exe",
        "Google\Chrome\Application\chrome.exe"
    )
    foreach ($r in $roots) {
        foreach ($rel in $relPaths) {
            $p = Join-Path $r $rel
            if (Test-Path $p) { return $p }
        }
    }
    return $null
}

$pyArgs = @("-m", "server.app", "--host", $BindHost, "--port", [string]$Port)
if (-not [string]::IsNullOrWhiteSpace($CompanyHome)) {
    $pyArgs += @("--company-home", $CompanyHome)
}
if (-not [string]::IsNullOrWhiteSpace($MemoryDb)) {
    $pyArgs += @("--memory-db", $MemoryDb)
}

if ($Background -or $OpenApp) {
    if (-not (Test-ServerReady -Url $HealthUrl)) {
        Write-Host "[启动] Agent Cockpit（智能体总控台）后台服务 ($BaseUrl)..."
        Start-Process -FilePath "py" -ArgumentList $pyArgs -WorkingDirectory $RepoRoot -WindowStyle Hidden | Out-Null
        $ready = $false
        for ($i = 0; $i -lt 25; $i++) {
            Start-Sleep -Milliseconds 200
            if (Test-ServerReady -Url $HealthUrl) {
                $ready = $true
                break
            }
        }
        if (-not $ready) {
            Write-Warning "服务启动超时，请检查端口 ${Port} 或直接运行 py -m server.app 查看日志。"
        } else {
            Write-Host "[就绪] Agent Cockpit（智能体总控台）已上线：$BaseUrl"
        }
    } else {
        Write-Host "[就绪] Agent Cockpit（智能体总控台）已在运行：$BaseUrl"
    }

    if ($OpenApp) {
        $browser = Find-AppBrowser
        if ($browser) {
            Start-Process -FilePath $browser -ArgumentList @("--app=$BaseUrl", "--window-size=1380,860") | Out-Null
        } else {
            Start-Process $BaseUrl | Out-Null
        }
    }
    exit 0
}

Push-Location $RepoRoot
try {
    & py @pyArgs
} finally {
    Pop-Location
}
