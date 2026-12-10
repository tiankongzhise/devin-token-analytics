param(
    [string]$ShortcutName = 'Devin Token WebUI.lnk'
)

$ErrorActionPreference = 'Stop'

$Root = Split-Path -Parent $PSScriptRoot
$StartScript = Join-Path $PSScriptRoot 'start-webui.ps1'
$DesktopDir = [Environment]::GetFolderPath('Desktop')

if ([string]::IsNullOrWhiteSpace($DesktopDir)) {
    throw '无法定位当前用户的桌面目录。'
}
if (-not (Test-Path -LiteralPath $StartScript -PathType Leaf)) {
    throw "启动脚本不存在：$StartScript"
}

$PowerShellExe = Join-Path $PSHOME 'powershell.exe'
if (-not (Test-Path -LiteralPath $PowerShellExe -PathType Leaf)) {
    $PowerShellExe = Join-Path $PSHOME 'pwsh.exe'
    # Microsoft Store 版 PowerShell 的 $PSHOME 位于带版本号的 WindowsApps 目录，升级后旧路径被删除；优先改用稳定的应用执行别名作为快捷方式目标。
    if ($PSHOME -like '*\WindowsApps\*') {
        $AliasPath = $null
        if (-not [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
            $AliasPath = Join-Path $env:LOCALAPPDATA 'Microsoft\WindowsApps\pwsh.exe'
        }
        if ($AliasPath -and (Test-Path -LiteralPath $AliasPath -PathType Leaf)) {
            $PowerShellExe = $AliasPath
        } elseif (Test-Path -LiteralPath $PowerShellExe -PathType Leaf) {
            Write-Warning "未找到 pwsh 应用执行别名，快捷方式目标将随 PowerShell 升级而失效：$PowerShellExe"
        }
    }
}
if (-not (Test-Path -LiteralPath $PowerShellExe -PathType Leaf)) {
    throw "无法定位 PowerShell 可执行文件；PSHOME=$PSHOME"
}

$ShortcutPath = Join-Path $DesktopDir $ShortcutName
$ShortcutArguments = '-NoLogo -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}"' -f $StartScript

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($ShortcutPath)
$shortcut.TargetPath = $PowerShellExe
$shortcut.Arguments = $ShortcutArguments
$shortcut.WorkingDirectory = $Root
$shortcut.WindowStyle = 7
$shortcut.Description = '启动 Devin Token 用量分析 WebUI（后台静默服务）'
$IconPath = Join-Path $Root 'assets\icon.ico'
if (Test-Path -LiteralPath $IconPath -PathType Leaf) {
    $IconLocation = "$IconPath,0"
} else {
    Write-Warning "图标文件不存在，回退到 PowerShell 默认图标：$IconPath"
    $IconLocation = "$PowerShellExe,0"
}
$shortcut.IconLocation = $IconLocation
$shortcut.Save()

if (-not (Test-Path -LiteralPath $ShortcutPath -PathType Leaf)) {
    throw "快捷方式创建后仍不存在：$ShortcutPath"
}

Write-Host "已创建桌面快捷方式：$ShortcutPath"
Write-Host "目标：$PowerShellExe"
Write-Host "参数：$ShortcutArguments"
Write-Host "工作目录：$Root"
Write-Host "图标：$IconLocation"
