param(
    [switch]$NoBrowser,
    [int]$Port = 8765
)

$ErrorActionPreference = 'Stop'

$Root = $PSScriptRoot
$ExePath = Join-Path $Root 'devin-tokens.exe'
$DatabasePath = Join-Path $Root 'data\devin_tokens.sqlite'
$BaseUrl = "http://127.0.0.1:$Port/"
$ServerInfoUrl = "$BaseUrl/api/server-info"
$ExpectedService = 'devin-token-analytics-webui'

function Show-LauncherError {
    param(
        [Parameter(Mandatory=$true)][string]$Message
    )

    Write-Host $Message
    if ($env:DEVIN_TOKEN_WEBUI_NO_MESSAGEBOX -eq '1') {
        return
    }
    try {
        Add-Type -AssemblyName System.Windows.Forms -ErrorAction Stop
        [void][System.Windows.Forms.MessageBox]::Show(
            $Message,
            'Devin Token WebUI',
            [System.Windows.Forms.MessageBoxButtons]::OK,
            [System.Windows.Forms.MessageBoxIcon]::Error
        )
    } catch {
    }
}

function Test-WebUIResponding {
    try {
        $response = Invoke-RestMethod -Uri $ServerInfoUrl -TimeoutSec 2 -UseBasicParsing -ErrorAction Stop
        return ($response.service -eq $ExpectedService)
    } catch {
        return $false
    }
}

if (-not (Test-Path -LiteralPath $ExePath -PathType Leaf)) {
    Show-LauncherError "未找到主程序：$ExePath`n请确认 devin-tokens.exe 与本脚本在同一目录。"
    exit 1
}

if (Test-WebUIResponding) {
    if (-not $NoBrowser) {
        Start-Process $BaseUrl | Out-Null
    }
    exit 0
}

if (-not (Test-Path -LiteralPath $DatabasePath -PathType Leaf)) {
    Show-LauncherError "尚未生成分析数据库：$DatabasePath`n请先在本目录运行：devin-tokens.exe all`n然后再启动 WebUI。"
    exit 2
}

try {
    $process = Start-Process -FilePath $ExePath -ArgumentList @('serve','--port',"$Port") -WorkingDirectory $Root -WindowStyle Hidden -PassThru -ErrorAction Stop
} catch {
    Show-LauncherError "无法启动 WebUI：$($_.Exception.Message)"
    exit 3
}

$deadline = (Get-Date).AddSeconds(15)
$started = $false
while ((Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 500
    if (Test-WebUIResponding) {
        $started = $true
        break
    }
    if ($process.HasExited) {
        Show-LauncherError "devin-tokens.exe serve 已退出，退出码 $($process.ExitCode)。`n请在本目录手动运行 devin-tokens.exe serve 查看详细错误。"
        exit 4
    }
}

if (-not $started) {
    try {
        if (-not $process.HasExited) {
            $process.Kill()
        }
    } catch {
    }
    Show-LauncherError "WebUI 启动等待超时。`n请在本目录手动运行 devin-tokens.exe serve 查看详细错误。"
    exit 5
}

if (-not $NoBrowser) {
    Start-Process $BaseUrl | Out-Null
}
exit 0
