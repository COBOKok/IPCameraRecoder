@echo off
rem Запуск из исходников без окна консоли (нужен установленный Python 3.10+).
cd /d "%~dp0"
where pythonw >nul 2>nul
if errorlevel 1 (
    python run.py
) else (
    start "" pythonw run.py
)
