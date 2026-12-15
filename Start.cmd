@echo off
setlocal
set "APP_PYTHON=%~dp0.venv\Scripts\python.exe"
if not exist "%APP_PYTHON%" (
    echo Die Python-Umgebung fehlt. Bitte zuerst die Einrichtung in README.md ausfuehren.
    pause
    exit /b 1
)
"%APP_PYTHON%" "%~dp0node_control.py"
if errorlevel 1 (
    pause
    exit /b 1
)
