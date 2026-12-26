@echo off
rem Сборка автономной версии для Windows 10/11 (папка dist\IPCameraRecorder).
rem Требуется: Python 3.10+, pip install -r requirements-build.txt
cd /d "%~dp0"
if not exist "ffmpeg\ffmpeg.exe" (
    echo [ОШИБКА] Не найден ffmpeg\ffmpeg.exe
    echo Запустите: python tools\prepare_ffmpeg.py
    exit /b 1
)
if not exist "assets\icon.ico" (
    python tools\make_icon.py
)
python -m PyInstaller --noconfirm --clean camera_recorder.spec
if errorlevel 1 (
    echo [ОШИБКА] Сборка не удалась
    exit /b 1
)
echo.
echo Готово: dist\IPCameraRecorder\IPCameraRecorder.exe
