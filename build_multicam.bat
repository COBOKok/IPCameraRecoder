@echo off
rem Сборка автономной версии MultiCamRecorder (папка dist\MultiCamRecorder).
rem Требуется: Python 3.12, pip install -r requirements-build.txt
cd /d "%~dp0"
if not exist "ffmpeg\ffmpeg.exe" (
    echo [ОШИБКА] Не найден ffmpeg\ffmpeg.exe
    echo Запустите: python tools\prepare_ffmpeg.py
    exit /b 1
)
if not exist "assets\icon.ico" (
    python tools\make_icon.py
)
python -m PyInstaller --noconfirm --clean multicam_recorder.spec
if errorlevel 1 (
    echo [ОШИБКА] Сборка не удалась
    exit /b 1
)
echo.
echo Готово: dist\MultiCamRecorder\MultiCamRecorder.exe
