"""Вспомогательные функции: имена файлов, форматирование, размеры."""
from __future__ import annotations

import re
import struct
from datetime import datetime
from pathlib import Path


def _safe_host(host: str) -> str:
    return re.sub(r"[^0-9A-Za-z.\-]+", "_", (host or "").strip()).strip("._") or "camera"


def make_output_path(folder: str | Path, host: str, now: datetime | None = None) -> Path:
    """Уникальное имя одиночного MP4-файла: camera_<ip>_<дата>_<время>.mp4."""
    folder = Path(folder)
    stamp = (now or datetime.now()).strftime("%Y-%m-%d_%H-%M-%S")
    base = f"camera_{_safe_host(host)}_{stamp}"
    path = folder / f"{base}.mp4"
    counter = 2
    while path.exists():
        path = folder / f"{base}_{counter}.mp4"
        counter += 1
    return path


def make_segment_prefix(folder: str | Path, host: str, now: datetime | None = None) -> Path:
    """Уникальный префикс серии отрывков: <папка>/camera_<ip>_<дата>_<время>.

    Сами файлы будут называться <префикс>_001.mp4, <префикс>_002.mp4 и т. д.
    """
    folder = Path(folder)
    stamp = (now or datetime.now()).strftime("%Y-%m-%d_%H-%M-%S")
    base = f"camera_{_safe_host(host)}_{stamp}"
    candidate = base
    counter = 2
    while any(folder.glob(f"{candidate}_[0-9][0-9][0-9].mp4")):
        candidate = f"{base}_{counter}"
        counter += 1
    return folder / candidate


def mp4_duration(path: str | Path) -> float | None:
    """Длительность MP4 в секундах по атому mvhd (без запуска ffprobe).

    Возвращает None, если файл ещё не дописан (нет moov/mvhd) или повреждён.
    """
    path = Path(path)
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            pos = 0
            while pos + 8 <= size:
                fh.seek(pos)
                header = fh.read(8)
                if len(header) < 8:
                    return None
                atom_size, atom_type = struct.unpack(">I4s", header)
                header_len = 8
                if atom_size == 1:
                    ext = fh.read(8)
                    if len(ext) < 8:
                        return None
                    atom_size = struct.unpack(">Q", ext)[0]
                    header_len = 16
                elif atom_size == 0:
                    atom_size = size - pos
                if atom_size < header_len:
                    return None
                if atom_type == b"moov":
                    return _mvhd_duration(fh, pos + header_len, pos + atom_size)
                pos += atom_size
    except OSError:
        return None
    return None


def _mvhd_duration(fh, start: int, end: int) -> float | None:
    pos = start
    while pos + 8 <= end:
        fh.seek(pos)
        header = fh.read(8)
        if len(header) < 8:
            return None
        atom_size, atom_type = struct.unpack(">I4s", header)
        if atom_size < 8:
            return None
        if atom_type == b"mvhd":
            body = fh.read(min(atom_size - 8, 32))
            if len(body) < 20:
                return None
            if body[0] == 1:
                if len(body) < 32:
                    return None
                timescale, duration = struct.unpack(">IQ", body[20:32])
            else:
                timescale, duration = struct.unpack(">II", body[12:20])
            if timescale <= 0 or duration in (0, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF):
                return None
            return duration / timescale
        pos += atom_size
    return None


def format_size(num_bytes: float) -> str:
    value = float(max(0, num_bytes))
    for unit in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if value < 1024 or unit == "ТБ":
            if unit == "Б":
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}".replace(".", ",")
        value /= 1024.0
    return f"{value:.1f} ТБ"


def format_hms(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"
