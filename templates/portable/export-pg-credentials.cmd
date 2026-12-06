@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

if not exist "pg-cred-migrate.exe" (
    echo ERROR: pg-cred-migrate.exe was not found next to this script.
    pause
    exit /b 1
)

".\pg-cred-migrate.exe" export %*
set "rc=%errorlevel%"
echo.
if "%rc%"=="0" (
    echo Export finished.
) else (
    echo Export failed with exit code %rc%.
)
pause
exit /b %rc%
