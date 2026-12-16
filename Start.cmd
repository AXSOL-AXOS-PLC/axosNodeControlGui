@echo off
setlocal
set "APP_PYTHON=%~dp0.venv\Scripts\python.exe"
set "APP_PYTHONW=%~dp0.venv\Scripts\pythonw.exe"
if not exist "%APP_PYTHON%" goto missing_python
if not exist "%APP_PYTHONW%" goto missing_python

"%APP_PYTHON%" -c "import tkinter, paramiko, dotenv, paho.mqtt.client"
if errorlevel 1 (
    echo Abhaengigkeiten fehlen. Bitte die Einrichtung in README.md ausfuehren.
    pause
    exit /b 1
)

start "" "%APP_PYTHONW%" "%~dp0node_control.py"
if errorlevel 1 (
    echo Die Windows-Oberflaeche konnte nicht gestartet werden.
    pause
    exit /b 1
)
exit /b 0

:missing_python
echo Die Python-Umgebung fehlt. Bitte zuerst die Einrichtung in README.md ausfuehren.
pause
exit /b 1
