@echo off
cd /d "%~dp0"

if not exist "logs\bot.pid" (
    echo [INFO] bot.pid not found. Bot may not be running.
    if exist "logs\bot.stop" del "logs\bot.stop"
    exit /b 0
)

set /p BOT_PID=<logs\bot.pid
tasklist /FI "PID eq %BOT_PID%" /NH 2>nul | findstr /I "%BOT_PID%" >nul
if errorlevel 1 (
    echo [INFO] Bot process not found. Cleaning up stale PID file.
    del "logs\bot.pid"
    exit /b 0
)

echo Sending graceful stop signal to Bot (PID=%BOT_PID%)...
echo. > logs\bot.stop

echo Waiting for Bot to stop (up to 30 seconds)...
for /l %%i in (1,1,30) do (
    timeout /t 1 /nobreak >nul
    if not exist "logs\bot.pid" (
        echo Bot stopped gracefully.
        exit /b 0
    )
)

echo [WARN] Bot did not stop in 30s. Force killing...
taskkill /PID %BOT_PID% /F >nul 2>&1
if exist "logs\bot.pid" del "logs\bot.pid"
if exist "logs\bot.stop" del "logs\bot.stop"
echo Bot force-killed.
