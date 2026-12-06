# Build the portable devin-tokens.exe binary with PyInstaller.
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-binary.ps1
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
    uv sync
    uv run pyinstaller --noconfirm --clean devin-tokens.spec
    Write-Host "Binary written to $root\dist\devin-tokens.exe"
} finally {
    Pop-Location
}
