"""Настройки приложения и поиск ffmpeg."""
from __future__ import annotations

import json
import os
import shutil
import sys
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from . import APP_NAME

DEFAULT_HOST = "192.168.1.196"
DEFAULT_PORT = 554
DEFAULT_USER = "admin"
DEFAULT_CHANNEL = 1
DEFAULT_STREAM = 0
DEFAULT_DURATION_MIN = 1
MIN_DURATION_MIN = 1
MAX_DURATION_MIN = 10

# Кодек видео при записи: copy — без перекодирования, h264 / h265 — перекодирование ffmpeg.
DEFAULT_VIDEO_CODEC = "copy"
VIDEO_CODECS = ("copy", "h264", "h265")
DEFAULT_VIDEO_QUALITY = "medium"
VIDEO_QUALITIES = ("high", "medium", "low")

# Режим записи: continuous — непрерывно, motion — запуск по детектору движения.
DEFAULT_RECORD_MODE = "continuous"
RECORD_MODES = ("continuous", "motion")
DEFAULT_MOTION_SENSITIVITY = 50
MIN_MOTION_SENSITIVITY = 1
MAX_MOTION_SENSITIVITY = 100
DEFAULT_MOTION_HOLD_SEC = 10
MIN_MOTION_HOLD_SEC = 3
MAX_MOTION_HOLD_SEC = 120


def app_data_dir() -> Path:
    base = os.environ.get("APPDATA") or os.environ.get("XDG_CONFIG_HOME")
    root = Path(base) if base else (Path.home() / ".config")
    path = root / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def settings_path() -> Path:
    return app_data_dir() / "settings.json"


def default_video_dir() -> str:
    return str(Path.home() / "Videos" / "IPCamera")


def resource_path(relative: str) -> Path:
    """Путь к ресурсу (assets/...) как в исходниках, так и в собранном exe."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        base = Path(sys._MEIPASS)
    else:
        base = Path(__file__).resolve().parent.parent
    return base / relative


def find_ffmpeg() -> str | None:
    """Ищет ffmpeg.exe: рядом с программой, затем в PATH, затем imageio-ffmpeg."""
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        meipass = Path(getattr(sys, "_MEIPASS", exe_dir / "_internal"))
        candidates += [
            meipass / "ffmpeg" / "ffmpeg.exe",
            exe_dir / "ffmpeg" / "ffmpeg.exe",
            exe_dir / "_internal" / "ffmpeg" / "ffmpeg.exe",
        ]
    else:
        candidates.append(Path(__file__).resolve().parent.parent / "ffmpeg" / "ffmpeg.exe")

    which = shutil.which("ffmpeg")
    if which:
        candidates.append(Path(which))

    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)

    try:  # необязательный запасной вариант для запуска из исходников
        import imageio_ffmpeg  # type: ignore

        path = Path(imageio_ffmpeg.get_ffmpeg_exe())
        if path.is_file():
            return str(path)
    except Exception:
        pass
    return None


@dataclass
class AppConfig:
    host: str = DEFAULT_HOST
    rtsp_port: int = DEFAULT_PORT
    channel: int = DEFAULT_CHANNEL
    stream: int = DEFAULT_STREAM
    username: str = DEFAULT_USER
    password: str = ""
    remember_password: bool = True
    manual_url: bool = False
    url: str = ""
    folder: str = ""
    duration_min: int = DEFAULT_DURATION_MIN
    video_codec: str = DEFAULT_VIDEO_CODEC
    video_quality: str = DEFAULT_VIDEO_QUALITY
    record_mode: str = DEFAULT_RECORD_MODE
    motion_sensitivity: int = DEFAULT_MOTION_SENSITIVITY
    motion_hold_sec: int = DEFAULT_MOTION_HOLD_SEC

    def __post_init__(self) -> None:
        if not self.folder:
            self.folder = default_video_dir()


def _coerce_int(value, default: int, lo: int, hi: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, number))


def _coerce_choice(value, allowed: tuple[str, ...], default: str) -> str:
    text = str(value or "").strip().lower()
    return text if text in allowed else default


def load_config(path: Path | None = None) -> AppConfig:
    cfg = AppConfig()
    file = path or settings_path()
    try:
        raw = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return cfg
    if not isinstance(raw, dict):
        return cfg
    known = {f.name for f in fields(AppConfig)}
    data = {k: v for k, v in raw.items() if k in known}

    cfg.host = str(data.get("host") or DEFAULT_HOST).strip()
    cfg.rtsp_port = _coerce_int(data.get("rtsp_port"), DEFAULT_PORT, 1, 65535)
    cfg.channel = _coerce_int(data.get("channel"), DEFAULT_CHANNEL, 1, 64)
    cfg.stream = _coerce_int(data.get("stream"), DEFAULT_STREAM, 0, 1)
    cfg.username = str(data.get("username", DEFAULT_USER))
    cfg.remember_password = bool(data.get("remember_password", True))
    cfg.password = str(data.get("password", "")) if cfg.remember_password else ""
    cfg.manual_url = bool(data.get("manual_url", False))
    cfg.url = str(data.get("url") or "").strip()
    folder = str(data.get("folder") or "").strip()
    cfg.folder = folder or default_video_dir()
    cfg.duration_min = _coerce_int(
        data.get("duration_min"), DEFAULT_DURATION_MIN, MIN_DURATION_MIN, MAX_DURATION_MIN
    )
    cfg.video_codec = _coerce_choice(data.get("video_codec"), VIDEO_CODECS, DEFAULT_VIDEO_CODEC)
    cfg.video_quality = _coerce_choice(
        data.get("video_quality"), VIDEO_QUALITIES, DEFAULT_VIDEO_QUALITY
    )
    cfg.record_mode = _coerce_choice(data.get("record_mode"), RECORD_MODES, DEFAULT_RECORD_MODE)
    cfg.motion_sensitivity = _coerce_int(
        data.get("motion_sensitivity"),
        DEFAULT_MOTION_SENSITIVITY,
        MIN_MOTION_SENSITIVITY,
        MAX_MOTION_SENSITIVITY,
    )
    cfg.motion_hold_sec = _coerce_int(
        data.get("motion_hold_sec"),
        DEFAULT_MOTION_HOLD_SEC,
        MIN_MOTION_HOLD_SEC,
        MAX_MOTION_HOLD_SEC,
    )
    return cfg


def save_config(cfg: AppConfig, path: Path | None = None) -> None:
    file = path or settings_path()
    data = asdict(cfg)
    if not cfg.remember_password:
        data["password"] = ""
    data["duration_min"] = max(MIN_DURATION_MIN, min(MAX_DURATION_MIN, int(cfg.duration_min)))
    data["rtsp_port"] = max(1, min(65535, int(cfg.rtsp_port)))
    data["video_codec"] = _coerce_choice(cfg.video_codec, VIDEO_CODECS, DEFAULT_VIDEO_CODEC)
    data["video_quality"] = _coerce_choice(cfg.video_quality, VIDEO_QUALITIES, DEFAULT_VIDEO_QUALITY)
    data["record_mode"] = _coerce_choice(cfg.record_mode, RECORD_MODES, DEFAULT_RECORD_MODE)
    data["motion_sensitivity"] = max(
        MIN_MOTION_SENSITIVITY, min(MAX_MOTION_SENSITIVITY, int(cfg.motion_sensitivity))
    )
    data["motion_hold_sec"] = max(
        MIN_MOTION_HOLD_SEC, min(MAX_MOTION_HOLD_SEC, int(cfg.motion_hold_sec))
    )
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        tmp = file.with_suffix(file.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, file)
    except OSError:
        pass  # настройки — не критично, если папка профиля недоступна для записи
