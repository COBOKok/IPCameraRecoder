"""Настройки MultiCamRecorder: список камер, FTP и поиск ffmpeg.

Файл настроек хранится отдельно от IPCameraRecorder:
``%APPDATA%\\MultiCamRecorder\\settings.json``.
Старый одиночный формат (``host``, ``folder`` и т. п. в корне JSON) тоже
читается и превращается в одну камеру.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import uuid
from dataclasses import asdict, dataclass, field, fields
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

# FTP: по умолчанию выключен; отправляются только отрывки автозаписи по движению.
DEFAULT_FTP_PORT = 21
MIN_FTP_TIMEOUT_SEC = 5
MAX_FTP_TIMEOUT_SEC = 120
DEFAULT_FTP_TIMEOUT_SEC = 20
SETTINGS_VERSION = 2

_LEGACY_CAMERA_KEYS = (
    "host",
    "rtsp_port",
    "channel",
    "stream",
    "username",
    "url",
    "folder",
    "duration_min",
    "video_codec",
    "record_mode",
)
_RESERVED_WINDOWS_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def new_camera_id() -> str:
    """Короткий стабильный идентификатор камеры."""
    return uuid.uuid4().hex[:12]


def app_data_dir() -> Path:
    base = os.environ.get("APPDATA") or os.environ.get("XDG_CONFIG_HOME")
    root = Path(base) if base else (Path.home() / ".config")
    path = root / APP_NAME
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        # Каталог профиля может быть недоступен для записи (ограниченная среда,
        # чужой профиль). Программа всё равно должна запуститься: настройки
        # тогда просто не сохранятся, а load_config вернёт значения по умолчанию.
        pass
    return path


def settings_path() -> Path:
    return app_data_dir() / "settings.json"


def default_video_dir() -> str:
    return str(Path.home() / "Videos" / "MultiCam")


def safe_folder_name(name: str) -> str:
    """Имя подпапки для камеры без запрещённых в Windows символов."""
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(name or "")).strip(" ._")
    if not text:
        text = "camera"
    if text.upper() in _RESERVED_WINDOWS_NAMES:
        text += "_"
    return text[:80]


def default_camera_folder(name: str) -> str:
    return str(Path(default_video_dir()) / safe_folder_name(name))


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


def normalize_remote_dir(value) -> str:
    """Нормализует удалённый каталог FTP: всегда начинается с '/', без '..'."""
    text = str(value or "").strip().replace("\\", "/")
    parts: list[str] = []
    for part in text.split("/"):
        part = part.strip()
        if not part or part in (".", ".."):
            continue
        parts.append(part)
    return "/" + "/".join(parts)


@dataclass
class CameraConfig:
    id: str = field(default_factory=new_camera_id)
    name: str = "Камера"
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
            self.folder = default_camera_folder(self.name)


@dataclass
class FtpConfig:
    enabled: bool = False
    host: str = ""
    port: int = DEFAULT_FTP_PORT
    username: str = ""
    password: str = ""
    remember_password: bool = True
    use_tls: bool = False
    passive: bool = True
    remote_dir: str = "/"
    timeout_sec: int = DEFAULT_FTP_TIMEOUT_SEC

    def __post_init__(self) -> None:
        self.remote_dir = normalize_remote_dir(self.remote_dir)


@dataclass
class AppConfig:
    cameras: list[CameraConfig] = field(default_factory=lambda: [make_camera(1)])
    ftp: FtpConfig = field(default_factory=FtpConfig)


def make_camera(index: int = 1) -> CameraConfig:
    """Новая камера с именем по номеру и своей папкой для видео."""
    name = f"Камера {int(index)}"
    return CameraConfig(name=name, folder=default_camera_folder(name))


def _coerce_bool(value, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on", "да"):
            return True
        if text in ("0", "false", "no", "off", "нет"):
            return False
        return default
    if value is None:
        return default
    return bool(value)


def _coerce_int(value, default: int, lo: int, hi: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, number))


def _coerce_choice(value, allowed: tuple[str, ...], default: str) -> str:
    text = str(value or "").strip().lower()
    return text if text in allowed else default


def normalize_camera(cfg: CameraConfig | None, index: int = 1) -> CameraConfig:
    """Возвращает копию камеры с проверенными значениями."""
    if not isinstance(cfg, CameraConfig):
        cfg = make_camera(index)
    name = str(cfg.name or "").strip() or f"Камера {index}"
    return CameraConfig(
        id=str(cfg.id or "").strip() or new_camera_id(),
        name=name,
        host=str(cfg.host or DEFAULT_HOST).strip() or DEFAULT_HOST,
        rtsp_port=_coerce_int(cfg.rtsp_port, DEFAULT_PORT, 1, 65535),
        channel=_coerce_int(cfg.channel, DEFAULT_CHANNEL, 1, 64),
        stream=_coerce_int(cfg.stream, DEFAULT_STREAM, 0, 1),
        username=str(cfg.username or ""),
        password=str(cfg.password or ""),
        remember_password=_coerce_bool(cfg.remember_password, True),
        manual_url=_coerce_bool(cfg.manual_url, False),
        url=str(cfg.url or "").strip(),
        folder=str(cfg.folder or "").strip() or default_camera_folder(name),
        duration_min=_coerce_int(
            cfg.duration_min, DEFAULT_DURATION_MIN, MIN_DURATION_MIN, MAX_DURATION_MIN
        ),
        video_codec=_coerce_choice(cfg.video_codec, VIDEO_CODECS, DEFAULT_VIDEO_CODEC),
        video_quality=_coerce_choice(cfg.video_quality, VIDEO_QUALITIES, DEFAULT_VIDEO_QUALITY),
        record_mode=_coerce_choice(cfg.record_mode, RECORD_MODES, DEFAULT_RECORD_MODE),
        motion_sensitivity=_coerce_int(
            cfg.motion_sensitivity,
            DEFAULT_MOTION_SENSITIVITY,
            MIN_MOTION_SENSITIVITY,
            MAX_MOTION_SENSITIVITY,
        ),
        motion_hold_sec=_coerce_int(
            cfg.motion_hold_sec,
            DEFAULT_MOTION_HOLD_SEC,
            MIN_MOTION_HOLD_SEC,
            MAX_MOTION_HOLD_SEC,
        ),
    )


def normalize_ftp(cfg: FtpConfig | None) -> FtpConfig:
    """Возвращает копию FTP-настроек с проверенными значениями."""
    if not isinstance(cfg, FtpConfig):
        cfg = FtpConfig()
    return FtpConfig(
        enabled=_coerce_bool(cfg.enabled, False),
        host=str(cfg.host or "").strip(),
        port=_coerce_int(cfg.port, DEFAULT_FTP_PORT, 1, 65535),
        username=str(cfg.username or ""),
        password=str(cfg.password or ""),
        remember_password=_coerce_bool(cfg.remember_password, True),
        use_tls=_coerce_bool(cfg.use_tls, False),
        passive=_coerce_bool(cfg.passive, True),
        remote_dir=normalize_remote_dir(cfg.remote_dir),
        timeout_sec=_coerce_int(
            cfg.timeout_sec, DEFAULT_FTP_TIMEOUT_SEC, MIN_FTP_TIMEOUT_SEC, MAX_FTP_TIMEOUT_SEC
        ),
    )


def _camera_from_dict(raw: dict, index: int) -> CameraConfig:
    defaults = make_camera(index)
    name = str(raw.get("name") or defaults.name).strip() or defaults.name
    folder = str(raw.get("folder") or "").strip() or default_camera_folder(name)
    cfg = CameraConfig(
        id=str(raw.get("id") or "").strip() or new_camera_id(),
        name=name,
        host=str(raw.get("host") or DEFAULT_HOST).strip() or DEFAULT_HOST,
        rtsp_port=raw.get("rtsp_port", DEFAULT_PORT),
        channel=raw.get("channel", DEFAULT_CHANNEL),
        stream=raw.get("stream", DEFAULT_STREAM),
        username=str(raw.get("username", DEFAULT_USER)),
        password=str(raw.get("password", "")),
        remember_password=raw.get("remember_password", True),
        manual_url=raw.get("manual_url", False),
        url=str(raw.get("url") or "").strip(),
        folder=folder,
        duration_min=raw.get("duration_min", DEFAULT_DURATION_MIN),
        video_codec=raw.get("video_codec", DEFAULT_VIDEO_CODEC),
        video_quality=raw.get("video_quality", DEFAULT_VIDEO_QUALITY),
        record_mode=raw.get("record_mode", DEFAULT_RECORD_MODE),
        motion_sensitivity=raw.get("motion_sensitivity", DEFAULT_MOTION_SENSITIVITY),
        motion_hold_sec=raw.get("motion_hold_sec", DEFAULT_MOTION_HOLD_SEC),
    )
    cfg = normalize_camera(cfg, index)
    if not _coerce_bool(raw.get("remember_password", True), True):
        cfg.password = ""
    return cfg


def _ftp_from_dict(raw: dict) -> FtpConfig:
    cfg = FtpConfig(
        enabled=raw.get("enabled", False),
        host=str(raw.get("host") or "").strip(),
        port=raw.get("port", DEFAULT_FTP_PORT),
        username=str(raw.get("username") or ""),
        password=str(raw.get("password") or ""),
        remember_password=raw.get("remember_password", True),
        use_tls=raw.get("use_tls", False),
        passive=raw.get("passive", True),
        remote_dir=raw.get("remote_dir", "/"),
        timeout_sec=raw.get("timeout_sec", DEFAULT_FTP_TIMEOUT_SEC),
    )
    cfg = normalize_ftp(cfg)
    if not cfg.remember_password:
        cfg.password = ""
    return cfg


def load_config(path: Path | None = None) -> AppConfig:
    """Читает настройки; повреждённый файл даёт одну камеру по умолчанию."""
    file = path or settings_path()
    try:
        raw = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return AppConfig()
    if not isinstance(raw, dict):
        return AppConfig()

    raw_cameras = raw.get("cameras")
    if isinstance(raw_cameras, list):
        cameras: list[CameraConfig] = []
        seen: set[str] = set()
        for index, item in enumerate(raw_cameras, 1):
            if not isinstance(item, dict):
                continue
            camera = _camera_from_dict(item, index)
            if camera.id in seen:
                camera.id = new_camera_id()
            seen.add(camera.id)
            cameras.append(camera)
        if raw_cameras and not cameras:
            cameras = [make_camera(1)]
    elif any(key in raw for key in _LEGACY_CAMERA_KEYS):
        # Настройки старого одиночного формата: переносим в одну камеру.
        cameras = [_camera_from_dict(raw, 1)]
    else:
        cameras = [make_camera(1)]

    raw_ftp = raw.get("ftp")
    ftp = _ftp_from_dict(raw_ftp) if isinstance(raw_ftp, dict) else FtpConfig()
    return AppConfig(cameras=cameras, ftp=ftp)


def save_config(cfg: AppConfig, path: Path | None = None) -> None:
    """Атомарно сохраняет нормализованные настройки."""
    file = path or settings_path()
    cameras = [normalize_camera(cam, index) for index, cam in enumerate(cfg.cameras, 1)]
    ftp = normalize_ftp(cfg.ftp)
    camera_data: list[dict] = []
    for camera in cameras:
        item = asdict(camera)
        if not camera.remember_password:
            item["password"] = ""
        camera_data.append(item)
    ftp_data = asdict(ftp)
    if not ftp.remember_password:
        ftp_data["password"] = ""
    data = {"version": SETTINGS_VERSION, "cameras": camera_data, "ftp": ftp_data}
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        tmp = file.with_suffix(file.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, file)
    except OSError:
        pass  # настройки — не критично, если папка профиля недоступна для записи
