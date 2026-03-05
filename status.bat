@echo off
cd /d "%~dp0"

echo ===== Polymarket Bot Status =====

if not exist "logs\bot.pid" (
    echo Status: NOT RUNNING
    echo.
    goto show_log
)

set /p BOT_PID=<logs\bot.pid
tasklist /FI "PID eq %BOT_PID%" /NH 2>nul | findstr /I "%BOT_PID%" >nul
if errorlevel 1 (
    echo Status: NOT RUNNING (stale PID=%BOT_PID%)
) else (
    echo Status: RUNNING  (PID=%BOT_PID%)
)

:show_log
echo.
echo ===== Last 20 lines of bot.log =====
if exist "logs\bot.log" (
    powershell -Command "Get-Content logs\bot.log -Tail 20"
) else (
    echo No log file found.
)
echo.
pause
