@echo off
rem Запуск MultiCamRecorder из исходников без окна консоли (нужен Python 3.12).
cd /d "%~dp0"
where pythonw >nul 2>nul
if errorlevel 1 (
    python run_multicam.py
) else (
    start "" pythonw run_multicam.py
)
