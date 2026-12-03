@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo ==================================================
echo   Qamar AI agent FX - System Diagnosis
echo ==================================================
echo.

set "PY_CMD="
if exist ".venv\Scripts\python.exe" (
    set "PY_CMD=.venv\Scripts\python.exe"
    goto run_diag
)
where py >nul 2>&1
if errorlevel 1 goto try_python
py -3.12 --version >nul 2>&1
if not errorlevel 1 (
    set "PY_CMD=py -3.12"
    goto run_diag
)
set "PY_CMD=py"
goto run_diag

:try_python
where python >nul 2>&1
if errorlevel 1 goto missing_python
set "PY_CMD=python"
goto run_diag

:missing_python
echo [FAIL] Python not found!
pause
exit /b 1

:run_diag
echo [1] Python version:
%PY_CMD% --version
echo.
echo [2] Packages check:
%PY_CMD% -c "import playwright, yaml, requests, openai, faster_whisper, sounddevice, webrtcvad, numpy, av, edge_tts, ddgs, keyboard, tzdata; print('OK - all packages installed')"
echo.
echo [3] Config check:
%PY_CMD% -c "from config_loader import load_config; c = load_config('config.yaml'); print('OK - Agent:', c['agent_name'], '| Symbol:', c['terminal']['symbol'])"
echo.
echo [4] Google Chrome check:
%PY_CMD% -c "from qamar_browser import find_chrome_executable; print('Chrome:', find_chrome_executable() or 'NOT FOUND')"
echo.
echo [5] Profile and Lock check:
if exist "qamar-browser" echo qamar-browser profile: EXISTS
if not exist "qamar-browser" echo qamar-browser profile: NOT CREATED YET
if exist "agent.lock" echo agent.lock: ACTIVE
if not exist "agent.lock" echo agent.lock: CLEAR
echo.
echo [6] Docs vs Config check:
%PY_CMD% check_docs_vs_config.py
echo.
echo [7] Logic tests:
%PY_CMD% tests/test_logic.py
echo.
pause
exit /b 0
