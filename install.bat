@echo off
setlocal EnableExtensions
cd /d "%~dp0"

set "LOG_FILE=launch_log.txt"
echo ================================================== > "%LOG_FILE%"
echo Qamar AI agent FX - Installer - %DATE% %TIME% >> "%LOG_FILE%"
echo ================================================== >> "%LOG_FILE%"

echo.
echo ==================================================
echo   Qamar AI agent FX - Complete Setup Installer
echo ==================================================
echo.

set "SYS_PY="
where py >nul 2>&1
if errorlevel 1 goto check_python
py -3.12 --version >nul 2>&1
if not errorlevel 1 (
    set "SYS_PY=py -3.12"
    goto py_ok
)
py -3 --version >nul 2>&1
if not errorlevel 1 (
    set "SYS_PY=py -3"
    goto py_ok
)

:check_python
where python >nul 2>&1
if errorlevel 1 goto no_python
python --version >nul 2>&1
if errorlevel 1 goto no_python
set "SYS_PY=python"
goto py_ok

:no_python
echo [ERROR] Python 3.11 / 3.12 not found in PATH!
echo Please install Python 3.12 from https://www.python.org/downloads/
echo IMPORTANT: Check "Add python.exe to PATH" during installation.
pause
exit /b 1

:py_ok
echo [1/5] Using Python: %SYS_PY%
%SYS_PY% --version

if not exist ".venv\Scripts\python.exe" (
    echo [2/5] Creating virtual environment (.venv)...
    %SYS_PY% -m venv .venv >> "%LOG_FILE%" 2>&1
    if errorlevel 1 goto setup_err
) else (
    echo [2/5] Using existing .venv environment...
)

set "VENV_PY=.venv\Scripts\python.exe"
echo [3/5] Upgrading pip and installing dependencies...
"%VENV_PY%" -m pip install --upgrade pip >> "%LOG_FILE%" 2>&1
"%VENV_PY%" -m pip install -r requirements.txt >> "%LOG_FILE%" 2>&1
if errorlevel 1 goto setup_err

echo [4/5] Installing Chromium browser runtime for Playwright...
"%VENV_PY%" -m playwright install chromium >> "%LOG_FILE%" 2>&1
if errorlevel 1 goto setup_err

echo [5/5] Verifying installed modules and configuration...
"%VENV_PY%" -c "import playwright, yaml, requests, openai, faster_whisper, sounddevice, webrtcvad, numpy, av, edge_tts, ddgs, keyboard, tzdata; from config_loader import load_config; c = load_config('config.yaml'); print('Verified OK:', c['agent_name'])" >> "%LOG_FILE%" 2>&1
if errorlevel 1 goto setup_err

echo Setup complete - %DATE% %TIME% > "setup_done.txt"
echo.
echo ==================================================
echo   Installation Complete! Next Steps:
echo ==================================================
echo   1. Double-click qamar_browser.bat and log into Exness (XAU/USD).
echo   2. Double-click run_agent.bat to open Qamar Panel.
echo   3. Click "AI Key" on the panel to save your Qamar AI API key.
echo   4. (Optional) Double-click make_desktop_icon.bat for a Desktop shortcut.
echo.
pause
exit /b 0

:setup_err
echo.
echo [FAIL] Setup encountered an error. Last 25 lines of launch_log.txt:
echo --------------------------------------------------
powershell -NoProfile -Command "if (Test-Path '%LOG_FILE%') { Get-Content -Path '%LOG_FILE%' -Tail 25 }"
echo --------------------------------------------------
pause
exit /b 1
