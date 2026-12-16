@echo off
setlocal
set "APP_DIR=%~dp0.app"
set "APP_PYTHONW=%APP_DIR%\.venv\Scripts\pythonw.exe"

powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%APP_DIR%\InstallDependencies.ps1"
if errorlevel 1 (
    echo Die Einrichtung ist fehlgeschlagen. Details stehen oberhalb dieser Meldung.
    pause
    exit /b 1
)

start "" "%APP_PYTHONW%" "%APP_DIR%\node_control.py"
if errorlevel 1 (
    echo Die Windows-Oberflaeche konnte nicht gestartet werden.
    pause
    exit /b 1
)
exit /b 0
