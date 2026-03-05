@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

if exist "logs\bot.pid" (
    set EXISTING_PID=
    for /f "usebackq" %%i in ("logs\bot.pid") do set EXISTING_PID=%%i
    if not "!EXISTING_PID!"=="" (
        tasklist /FI "PID eq !EXISTING_PID!" /NH 2>nul | findstr /I "!EXISTING_PID!" >nul
        if not errorlevel 1 (
            echo [ERROR] Bot is already running. PID=!EXISTING_PID!
            echo        Stop it with: stop.bat
            pause
            exit /b 1
        )
    )
    del "logs\bot.pid"
)

if exist "logs\bot.stop" del "logs\bot.stop"

echo Starting Bot in background...
powershell -Command "Start-Process -FilePath python -ArgumentList 'main.py' -WorkingDirectory '%CD%' -WindowStyle Hidden"

timeout /t 8 /nobreak >nul

set NEW_PID=
for /f "usebackq" %%i in ("logs\bot.pid") do set NEW_PID=%%i

if not "!NEW_PID!"=="" (
    echo Bot started successfully. PID=!NEW_PID!
    echo Check logs\bot.log for status.
) else (
    echo [WARN] bot.pid not found. Check logs\bot.log for errors.
)
endlocal
