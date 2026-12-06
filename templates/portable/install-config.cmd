@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "source=%CD%\config.json"
if "%APPDATA%"=="" (
    echo ERROR: APPDATA is not set.
    pause
    exit /b 1
)
set "targetDir=%APPDATA%\devin-token-analytics"
set "target=%targetDir%\config.json"
set "overwrite=0"
if /i "%~1"=="--overwrite" set "overwrite=1"

if not exist "%source%" (
    echo ERROR: config.json was not found next to this script.
    pause
    exit /b 1
)

if exist "%target%" if not "%overwrite%"=="1" (
    echo Config already exists: %target%
    echo It was not replaced. To replace it, run:
    echo.
    echo install-config.cmd --overwrite
    echo.
    pause
    exit /b 2
)

if not exist "%targetDir%" mkdir "%targetDir%"
copy /y "%source%" "%target%" >nul
if errorlevel 1 (
    echo ERROR: failed to copy config.json to %target%
    pause
    exit /b 1
)

echo Config installed to:
echo %target%
pause
exit /b 0
