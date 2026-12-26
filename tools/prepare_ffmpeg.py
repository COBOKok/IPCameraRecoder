"""Копирует ffmpeg.exe из пакета imageio-ffmpeg в папку ffmpeg проекта.

Нужен только для сборки из исходников, если папка ffmpeg\\ ещё не создана:
    pip install imageio-ffmpeg
    python tools\\prepare_ffmpeg.py
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "ffmpeg" / "ffmpeg.exe"


def main() -> int:
    if TARGET.is_file():
        print("ffmpeg уже на месте:", TARGET, f"({TARGET.stat().st_size // (1024 * 1024)} МБ)")
        return 0
    try:
        import imageio_ffmpeg  # type: ignore

        source = Path(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception as exc:  # pragma: no cover
        print("Не удалось найти ffmpeg. Установите: pip install imageio-ffmpeg")
        print("Ошибка:", exc)
        return 1
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, TARGET)
    print("Скопировано:", source, "->", TARGET)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
