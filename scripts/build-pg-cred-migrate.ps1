# Build the standalone PostgreSQL credential migration binary.
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-pg-cred-migrate.ps1
param(
    [string]$Output = "dist\pg-cred-migrate.exe"
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$toolDir = Join-Path $root 'tools\pg-cred-migrate'
if ([System.IO.Path]::IsPathRooted($Output)) {
    $outputPath = $Output
} else {
    $outputPath = Join-Path $root $Output
}
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $outputPath) | Out-Null
Push-Location $toolDir
try {
    go test ./...
    go build -buildvcs=false -trimpath -ldflags '-s -w' -o $outputPath .
    Write-Host "Binary written to $outputPath"
} finally {
    Pop-Location
}
