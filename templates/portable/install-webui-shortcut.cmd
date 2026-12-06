@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

if not exist "install-webui-shortcut-portable.ps1" (
    echo ERROR: install-webui-shortcut-portable.ps1 was not found next to this script.
    pause
    exit /b 1
)
if not exist "devin-tokens.exe" (
    echo ERROR: devin-tokens.exe was not found next to this script.
    pause
    exit /b 1
)
if not exist "config.json" (
    echo ERROR: config.json was not found next to this script.
    pause
    exit /b 1
)
if "%APPDATA%"=="" (
    echo ERROR: APPDATA is not set.
    pause
    exit /b 1
)

set "configTargetDir=%APPDATA%\devin-token-analytics"
set "configTarget=%configTargetDir%\config.json"
if exist "%configTarget%" (
    echo Existing config found: %configTarget%
    echo It will be left unchanged.
) else (
    if not exist "%configTargetDir%" mkdir "%configTargetDir%"
    copy /y "config.json" "%configTarget%" >nul
    if errorlevel 1 (
        echo ERROR: failed to install config.json to %configTarget%
        pause
        exit /b 1
    )
    echo Config installed to: %configTarget%
)

echo.
echo Running initial analysis: devin-tokens.exe all
echo This can take a while on the first run. PostgreSQL sync may be deferred if credentials are not imported yet.
echo.
".\devin-tokens.exe" all
set "allrc=%errorlevel%"
if not "%allrc%"=="0" (
    echo.
    echo ERROR: devin-tokens.exe all failed with exit code %allrc%.
    echo The shortcut was not created.
    pause
    exit /b %allrc%
)
if not exist "data\devin_tokens.sqlite" (
    echo.
    echo ERROR: data\devin_tokens.sqlite was not created.
    echo The shortcut was not created.
    pause
    exit /b 1
)

echo.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-webui-shortcut-portable.ps1" %*
set "rc=%errorlevel%"
echo.
if "%rc%"=="0" (
    echo Shortcut installation finished.
) else (
    echo Shortcut installation failed with exit code %rc%.
)
pause
exit /b %rc%
