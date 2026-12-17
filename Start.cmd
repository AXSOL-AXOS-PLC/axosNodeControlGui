@echo off
setlocal
set "APP_DIR=%~dp0.app"
set "APP_PYTHONW=%APP_DIR%\.venv\Scripts\pythonw.exe"

if not exist "%APP_DIR%\InstallDependencies.ps1" goto incomplete_package
if not exist "%APP_DIR%\node_control.py" goto incomplete_package
if not exist "%APP_DIR%\mqtt_response.py" goto incomplete_package
if not exist "%APP_DIR%\requirements.txt" goto incomplete_package
if not exist "%APP_DIR%\validCommands" goto incomplete_package

powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%APP_DIR%\InstallDependencies.ps1"
if not "%errorlevel%"=="0" goto setup_failed
if not exist "%APP_PYTHONW%" goto setup_failed

start "" "%APP_PYTHONW%" "%APP_DIR%\node_control.py"
if not "%errorlevel%"=="0" goto launch_failed
exit /b 0

:incomplete_package
echo Der Programmordner .app fehlt oder ist unvollstaendig.
echo Bitte beim ZIP im Explorer "Alle extrahieren" waehlen.
echo Danach Start.cmd aus dem entpackten Ordner ausfuehren.
pause
exit /b 1

:setup_failed
echo Die Einrichtung ist fehlgeschlagen. Details stehen oberhalb dieser Meldung.
pause
exit /b 1

:launch_failed
echo Die Windows-Oberflaeche konnte nicht gestartet werden.
pause
exit /b 1
