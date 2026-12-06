@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "package=devin-token-analytics-pg-credentials-transfer.md"

if not exist "pg-cred-migrate.exe" (
    echo ERROR: pg-cred-migrate.exe was not found next to this script.
    pause
    exit /b 1
)

if not exist "%package%" (
    echo ERROR: %package% was not found next to this script.
    echo Copy the encrypted transfer Markdown file here first.
    pause
    exit /b 1
)

".\pg-cred-migrate.exe" import --input "%package%" %*
set "rc=%errorlevel%"
echo.
if "%rc%"=="0" (
    echo Import finished.
) else (
    echo Import failed with exit code %rc%.
)
pause
exit /b %rc%
