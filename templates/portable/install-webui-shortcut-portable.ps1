param(
    [string]$ShortcutName = 'Devin Token WebUI.lnk',
    [string]$DesktopDir = [Environment]::GetFolderPath('Desktop')
)

$ErrorActionPreference = 'Stop'

$Root = $PSScriptRoot
$ExePath = Join-Path $Root 'devin-tokens.exe'
$StartScript = Join-Path $Root 'start-webui-portable.ps1'
$IconPath = Join-Path $Root 'icon.ico'

if ([string]::IsNullOrWhiteSpace($DesktopDir)) {
    throw '无法定位当前用户的桌面目录。'
}
foreach ($requiredPath in @($ExePath, $StartScript, $IconPath)) {
    if (-not (Test-Path -LiteralPath $requiredPath -PathType Leaf)) {
        throw "快捷方式所需文件不存在：$requiredPath"
    }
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

New-Item -ItemType Directory -Force -Path $DesktopDir | Out-Null
$ShortcutPath = Join-Path $DesktopDir $ShortcutName
$ShortcutArguments = '-NoLogo -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}"' -f $StartScript

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($ShortcutPath)
$shortcut.TargetPath = $PowerShellExe
$shortcut.Arguments = $ShortcutArguments
$shortcut.WorkingDirectory = $Root
$shortcut.WindowStyle = 7
$shortcut.Description = '启动 Devin Token 用量分析 WebUI（便携后台服务）'
$shortcut.IconLocation = "$IconPath,0"
$shortcut.Save()

if (-not (Test-Path -LiteralPath $ShortcutPath -PathType Leaf)) {
    throw "快捷方式创建后仍不存在：$ShortcutPath"
}

Write-Host "已创建桌面快捷方式：$ShortcutPath"
Write-Host "目标：$PowerShellExe"
Write-Host "参数：$ShortcutArguments"
Write-Host "工作目录：$Root"
Write-Host "图标：$IconPath,0"
