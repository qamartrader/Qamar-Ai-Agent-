@echo off
setlocal EnableExtensions
cd /d "%~dp0"

set "TARGET=%~dp0run_agent.bat"
set "ICON=%~dp0logo.ico"

echo Creating "Trading Agent" shortcut on Desktop...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ws = New-Object -ComObject WScript.Shell; $lnk = $ws.CreateShortcut([Environment]::GetFolderPath('Desktop') + '\Trading Agent.lnk'); $lnk.TargetPath = '%TARGET%'; $lnk.WorkingDirectory = '%~dp0'; if (Test-Path '%ICON%') { $lnk.IconLocation = '%ICON%' }; $lnk.Description = 'Qamar AI agent FX'; $lnk.Save()"
if errorlevel 1 goto icon_err
echo Shortcut created: Desktop\Trading Agent.lnk
pause
exit /b 0

:icon_err
echo Failed to create Desktop shortcut.
pause
exit /b 1
