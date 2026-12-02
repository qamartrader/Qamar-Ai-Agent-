@echo off
setlocal EnableExtensions
cd /d "%~dp0"

set "LOG_FILE=launch_log.txt"
echo ================================================== > "%LOG_FILE%"
echo Qamar AI agent FX Launcher - %DATE% %TIME% >> "%LOG_FILE%"
echo ================================================== >> "%LOG_FILE%"

echo.
echo ==================================================
echo   Qamar AI agent FX - XAU/USD Exness Web Terminal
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
echo [ERROR] Python not found. >> "%LOG_FILE%"
echo [ERROR] Python not found!
echo Please install Python 3.11 or 3.12 from python.org and check "Add python.exe to PATH".
pause
exit /b 1

:python_found
echo Python found: %PY_CMD% >> "%LOG_FILE%"
%PY_CMD% --version >> "%LOG_FILE%" 2>&1

if exist "setup_done.txt" goto run_agent

echo Running first-time setup...
if not exist ".venv\Scripts\python.exe" (
    echo [Step 0/3] Creating .venv environment...
    echo [Step 0/3] Creating .venv environment >> "%LOG_FILE%"
    %PY_CMD% -m venv .venv >> "%LOG_FILE%" 2>&1
    if not errorlevel 1 set "PY_CMD=.venv\Scripts\python.exe"
)
echo [Step 1/3] pip install -r requirements.txt ...
echo [Step 1/3] pip install -r requirements.txt >> "%LOG_FILE%"
%PY_CMD% -m pip install -r requirements.txt >> "%LOG_FILE%" 2>&1
if errorlevel 1 goto fail_step1

echo [Step 2/3] playwright install chromium ...
echo [Step 2/3] playwright install chromium >> "%LOG_FILE%"
%PY_CMD% -m playwright install chromium >> "%LOG_FILE%" 2>&1
if errorlevel 1 goto fail_step2

echo [Step 3/3] Checking Python module imports ...
echo [Step 3/3] Checking Python module imports >> "%LOG_FILE%"
%PY_CMD% -c "import playwright, yaml, requests, openai, faster_whisper, sounddevice, webrtcvad, numpy, av, edge_tts, ddgs, keyboard, tzdata" >> "%LOG_FILE%" 2>&1
if errorlevel 1 goto fail_step3

echo Setup complete - %DATE% %TIME% > "setup_done.txt"
echo Setup completed successfully. >> "%LOG_FILE%"
goto run_agent

:fail_step1
echo [FAIL] Step 1 failed: pip install -r requirements.txt
goto show_tail

:fail_step2
echo [FAIL] Step 2 failed: playwright install chromium
goto show_tail

:fail_step3
echo [FAIL] Step 3 failed: Python module import check
goto show_tail

:show_tail
echo.
echo Last 25 lines of launch_log.txt:
echo --------------------------------------------------
powershell -NoProfile -Command "if (Test-Path '%LOG_FILE%') { Get-Content -Path '%LOG_FILE%' -Tail 25 }"
echo --------------------------------------------------
echo Check README.md or launch_log.txt for troubleshooting.
pause
exit /b 1

:run_agent
echo.
echo To stop: Click KILL SWITCH on the panel, press Ctrl+Shift+X, or press Ctrl+C here.
echo Starting agent... >> "%LOG_FILE%"
%PY_CMD% agent.py
set "AGENT_RC=%ERRORLEVEL%"
if "%AGENT_RC%"=="0" goto normal_exit
echo [ERROR] agent.py exited with code: %AGENT_RC% >> "%LOG_FILE%"
echo.
echo Agent exited with error code %AGENT_RC%.
powershell -NoProfile -Command "if (Test-Path '%LOG_FILE%') { Get-Content -Path '%LOG_FILE%' -Tail 25 }"
pause
exit /b %AGENT_RC%

:normal_exit
echo Agent stopped. >> "%LOG_FILE%"
exit /b 0
