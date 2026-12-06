param(
    [switch]$NoBrowser
)

$ErrorActionPreference = 'Stop'

$Root = Split-Path -Parent $PSScriptRoot
$DataDir = Join-Path $Root 'data'
$PythonW = Join-Path $Root '.venv\Scripts\pythonw.exe'
$PythonExe = Join-Path $Root '.venv\Scripts\python.exe'
$ServiceScript = Join-Path $PSScriptRoot 'webui_service.py'
$DatabasePath = Join-Path $DataDir 'devin_tokens.sqlite'
$BootstrapLog = Join-Path $DataDir 'webui-bootstrap.log'
$ServiceLog = Join-Path $DataDir 'webui-service.log'

function Show-LauncherError {
    param(
        [Parameter(Mandatory=$true)][string]$Message
    )

    Write-Host $Message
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

function Resolve-ProjectPython {
    foreach ($candidate in @($PythonW, $PythonExe)) {
        if (Test-Path -LiteralPath $candidate -PathType Leaf) {
            return $candidate
        }
    }
    return $null
}

New-Item -ItemType Directory -Force -Path $DataDir | Out-Null

$pythonPath = Resolve-ProjectPython
if (-not $pythonPath) {
    $cmdArguments = '/c uv sync > "{0}" 2>&1' -f $BootstrapLog
    Start-Process -FilePath 'cmd.exe' -ArgumentList $cmdArguments -WorkingDirectory $Root -WindowStyle Hidden -Wait | Out-Null
    $pythonPath = Resolve-ProjectPython
}

if (-not $pythonPath) {
    Show-LauncherError "未找到本项目 .venv 中的 Python。请确认已安装 uv，并能成功执行 uv sync。`n引导日志：$BootstrapLog"
    exit 1
}

if (-not (Test-Path -LiteralPath $DatabasePath -PathType Leaf)) {
    Show-LauncherError "尚未生成分析数据库：$DatabasePath`n请先在仓库根目录运行：uv run devin-tokens all"
    exit 2
}

$serviceArguments = '"{0}" start' -f $ServiceScript
if ($NoBrowser) {
    $serviceArguments += ' --no-browser'
}

try {
    $process = Start-Process -FilePath $pythonPath -ArgumentList $serviceArguments -WorkingDirectory $Root -WindowStyle Hidden -PassThru -ErrorAction Stop
    $process.WaitForExit()
} catch {
    Show-LauncherError "无法启动 WebUI 后台服务：$($_.Exception.Message)`n日志：$ServiceLog"
    exit 5
}

if ($process.ExitCode -ne 0) {
    Show-LauncherError "WebUI 后台服务启动失败，退出码 $($process.ExitCode)。`n请查看日志：$ServiceLog"
    exit $process.ExitCode
}

exit 0
