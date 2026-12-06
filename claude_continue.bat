@echo off
cd /d "%~dp0"
where claude >nul 2>&1
if errorlevel 1 (
    echo [ERROR] claude not found in PATH
    pause
    exit /b 1
)
claude --continue %*
if errorlevel 1 (
    echo.
    echo [INFO] No session to continue - starting a new one...
    claude %*
)
