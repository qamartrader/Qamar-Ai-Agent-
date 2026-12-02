@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo ==================================================
echo   Qamar browser - Exness Login Helper
echo ==================================================
echo.

set "PY_CMD="
if exist ".venv\Scripts\python.exe" (
    set "PY_CMD=.venv\Scripts\python.exe"
    goto launch_browser
)
where py >nul 2>&1
if errorlevel 1 goto check_python
py -3 --version >nul 2>&1
if errorlevel 1 goto check_py_plain
set "PY_CMD=py -3"
goto launch_browser

:check_py_plain
py --version >nul 2>&1
if errorlevel 1 goto check_python
set "PY_CMD=py"
goto launch_browser

:check_python
where python >nul 2>&1
if errorlevel 1 goto no_python
python --version >nul 2>&1
if errorlevel 1 goto no_python
set "PY_CMD=python"
goto launch_browser

:no_python
echo [ERROR] Python not found. Run install.bat first or install Python 3.11 / 3.12.
pause
exit /b 1

:launch_browser
%PY_CMD% qamar_browser.py
set "QB_RC=%ERRORLEVEL%"
if "%QB_RC%"=="0" goto end_ok
echo.
echo Failed to open Qamar browser - exit code %QB_RC%.
pause
exit /b %QB_RC%

:end_ok
exit /b 0
