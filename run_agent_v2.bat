@echo off
setlocal EnableExtensions
cd /d "%~dp0"

set "LOG_FILE=launch_log.txt"
echo ================================================== > "%LOG_FILE%"
echo Qamar AI agent FX Launcher v2 - %DATE% %TIME% >> "%LOG_FILE%"
echo ================================================== >> "%LOG_FILE%"

echo.
echo ==================================================
echo   Qamar AI agent FX - Launcher v2 [LEGACY / BACKUP]
echo   NOTE: Main launcher is run_agent.bat (keeps working cleanly here too)
echo ==================================================
echo.

set "PY_CMD="
if exist ".venv\Scripts\python.exe" (
    set "PY_CMD=.venv\Scripts\python.exe"
    goto python_found
)
where py >nul 2>&1
if errorlevel 1 goto check_python
py -3.12 --version >nul 2>&1
if not errorlevel 1 (
    set "PY_CMD=py -3.12"
    goto python_found
)
py -3 --version >nul 2>&1
if errorlevel 1 goto check_py_plain
set "PY_CMD=py -3"
goto python_found

:check_py_plain
py --version >nul 2>&1
if errorlevel 1 goto check_python
set "PY_CMD=py"
goto python_found

:check_python
where python >nul 2>&1
if errorlevel 1 goto no_python
python --version >nul 2>&1
if errorlevel 1 goto no_python
set "PY_CMD=python"
goto python_found

:no_python
echo [ERROR] Python not found! >> "%LOG_FILE%"
echo [ERROR] Python not found! Please install Python 3.11 or 3.12.
pause
exit /b 1

:python_found
echo Python: %PY_CMD% >> "%LOG_FILE%"
if exist "setup_done.txt" goto start_agent

echo [Setup] Installing dependencies and Chromium...
%PY_CMD% -m pip install -r requirements.txt >> "%LOG_FILE%" 2>&1
if errorlevel 1 goto setup_error
%PY_CMD% -m playwright install chromium >> "%LOG_FILE%" 2>&1
if errorlevel 1 goto setup_error
%PY_CMD% -c "import playwright, yaml, requests" >> "%LOG_FILE%" 2>&1
if errorlevel 1 goto setup_error
echo Setup OK > "setup_done.txt"
goto start_agent

:setup_error
echo [FAIL] Setup failed. Check launch_log.txt:
powershell -NoProfile -Command "if (Test-Path '%LOG_FILE%') { Get-Content -Path '%LOG_FILE%' -Tail 25 }"
pause
exit /b 1

:start_agent
echo To stop: Click KILL SWITCH, press Ctrl+Shift+X, or press Ctrl+C.
%PY_CMD% agent.py
set "RC=%ERRORLEVEL%"
if "%RC%"=="0" goto done
echo Agent exit code %RC%
pause
exit /b %RC%

:done
exit /b 0
