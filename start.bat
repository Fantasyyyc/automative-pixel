@echo off
setlocal EnableDelayedExpansion

echo.
echo   ==========================================
echo     AUTOMATIVE PIXEL -- AUTO LAUNCHER
echo   ==========================================
echo.

:: 1. Check adb
where adb >nul 2>&1
if errorlevel 1 (
    echo   [ERROR] adb not found in PATH.
    echo           Install Android Platform Tools and add to PATH.
    pause & exit /b 1
)

:: 2. Select connection mode
echo   Connection mode:
echo     [1] USB
echo     [2] Wi-Fi (mDNS auto-discovery)
echo.
set "CONN_MODE=1"
set /p CONN_MODE=   Select [1/2] (default 1): 

if "%CONN_MODE%"=="2" goto MODE_WIFI
if "%CONN_MODE%"=="1" goto MODE_USB
echo   [ERROR] Invalid choice: %CONN_MODE%
pause & exit /b 1

:MODE_USB
echo.
echo   [1/2] Checking USB Android device...
adb devices | findstr /r /c:"[0-9A-Za-z][0-9A-Za-z]*	device$" | findstr /v ":" >nul 2>&1
if errorlevel 1 (
    echo   [WARNING] No authorized USB device detected yet.
    echo             Make sure USB Debugging is ON and phone is unlocked.
    echo.
    adb devices
    echo.
) else (
    echo   [OK] USB device connected.
    echo.
)

:: Set AGENT_CONNECTION_TYPE=usb in .env
set "PY_CMD=python"
if exist "%~dp0.venv\Scripts\python.exe" set "PY_CMD=%~dp0.venv\Scripts\python.exe"
"%PY_CMD%" -c "import re; from pathlib import Path; p=Path(r'%~dp0.env'); t=p.read_text(encoding='utf-8') if p.exists() else ''; t=re.sub(r'^AGENT_CONNECTION_TYPE=.*$', 'AGENT_CONNECTION_TYPE=\"usb\"', t, flags=re.M) if re.search(r'^AGENT_CONNECTION_TYPE=', t, re.M) else t.rstrip()+'\nAGENT_CONNECTION_TYPE=\"usb\"\n'; p.write_text(t, encoding='utf-8')"
set "AGENT_CONNECTION_TYPE=usb"
goto SELECT_RUN

:MODE_WIFI
echo.
echo   [1/3] Searching for Android device via mDNS...
echo         Make sure Wireless Debugging is ON on your phone.
echo.

set "TARGET="
set ATTEMPTS=0

:SCAN_LOOP
if !ATTEMPTS! geq 8 goto NOT_FOUND

set "TARGET="
for /f "tokens=*" %%L in ('adb mdns services 2^>nul ^| findstr "_adb-tls-connect._tcp"') do (
    for %%W in (%%L) do set "LAST=%%W"
    set "TARGET=!LAST!"
)

if defined TARGET (
    echo !TARGET! | findstr /r "[0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*:[0-9][0-9]*" >nul 2>&1
    if not errorlevel 1 goto FOUND
    set "TARGET="
)

set /a ATTEMPTS+=1
echo   Attempt !ATTEMPTS!/8 - waiting 2 sec...
timeout /t 2 /nobreak >nul
goto SCAN_LOOP

:NOT_FOUND
echo.
echo   [ERROR] Android device not found via mDNS after 16 seconds.
echo   [TIP]   Settings - Developer Options - Wireless Debugging - Enable
echo.
pause & exit /b 1

:FOUND
echo   [OK]  Found device at %TARGET%
echo.

echo   [2/3] Writing to .env...
set "ADB_KEYS=C:/Users/%USERNAME%/.android"
set "PY_CMD=python"
if exist "%~dp0.venv\Scripts\python.exe" set "PY_CMD=%~dp0.venv\Scripts\python.exe"
"%PY_CMD%" "%~dp0update_env.py" "%TARGET%" "%~dp0.env" "%ADB_KEYS%"
if errorlevel 1 (
    echo   [ERROR] Failed to update .env
    pause & exit /b 1
)
set "AGENT_CONNECTION_TYPE=wifi"
set "AGENT_WIFI_TARGET=%TARGET%"

echo   [3/3] Connecting Windows ADB to phone...
for /f "tokens=*" %%O in ('adb connect %TARGET% 2^>^&1') do set "CONNECT_OUT=%%O"
echo   %CONNECT_OUT%

echo %CONNECT_OUT% | findstr /i /c:"connected to" /c:"already connected" >nul 2>&1
if not errorlevel 1 goto CONNECTED

:: Pairing flow
echo.
echo   [PAIR] Connection failed - this PC needs to be paired with the phone.
echo.
echo   Do this on your phone RIGHT NOW:
echo     1. Settings - Developer Options - Wireless Debugging
echo     2. Tap "Pair device with pairing code"
echo     3. A screen with a 6-digit code will appear
echo.
pause
echo.

set "PAIRADDR="
for /f "tokens=*" %%L in ('adb mdns services 2^>nul ^| findstr "_adb-tls-pairing._tcp"') do (
    for %%W in (%%L) do set "PLAST=%%W"
    set "PAIRADDR=!PLAST!"
)

if not defined PAIRADDR (
    echo   Could not auto-detect pairing port.
    echo   Make sure the pairing screen is still open on the phone.
    set /p PAIRADDR=   Enter IP:PORT from phone pairing screen: 
)
echo   Pairing address: %PAIRADDR%
echo.
set /p PAIRCODE=   Enter 6-digit code from phone screen: 
echo.
echo   Pairing...
echo %PAIRCODE%| adb pair %PAIRADDR%
if errorlevel 1 (
    echo   [ERROR] Pairing failed. Make sure the code is correct and try again.
    pause & exit /b 1
)
echo.
echo   [OK] Paired. Connecting...
adb connect %TARGET%
echo.

:CONNECTED
echo   [OK] Phone is connected via ADB (Wi-Fi).
echo.

:SELECT_RUN
echo   Run mode:
echo     [1] CLI (main.py)
echo     [2] Telegram Bot (bot.py)
echo     [3] Docker Compose (coming soon - DB/personalization)
echo.
set "RUN_MODE=1"
set /p RUN_MODE=   Select [1/2/3] (default 1): 

if "%RUN_MODE%"=="1" goto RUN_CLI
if "%RUN_MODE%"=="2" goto RUN_BOT
if "%RUN_MODE%"=="3" goto RUN_DOCKER
echo   [ERROR] Invalid choice: %RUN_MODE%
pause & exit /b 1

:RUN_CLI
echo.
"%PY_CMD%" "%~dp0main.py"
pause & exit /b %errorlevel%

:RUN_BOT
echo.
"%PY_CMD%" "%~dp0bot.py"
pause & exit /b %errorlevel%

:RUN_DOCKER
echo.
echo   [INFO] Docker mode is currently disabled.
echo          Database & personalization are planned for a future release.
echo          Please use [1] CLI or [2] Telegram Bot for now.
echo.
pause & exit /b 0
