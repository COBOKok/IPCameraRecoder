"""FTP-отправка файлов: настройки соединения и загрузка одного отрывка.

Модуль не зависит от интерфейса, поэтому его легко тестировать и заменять
(например, на SFTP/облако) без изменения логики камер.
"""
from __future__ import annotations

import ftplib
import posixpath
import re
import socket
import ssl
from pathlib import Path

from .config import FtpConfig, normalize_ftp, normalize_remote_dir


def _safe_remote_part(text: str, fallback: str = "camera") -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(text or "")).strip(" ._")
    cleaned = re.sub(r"\s+", "_", cleaned)
    return cleaned[:64] or fallback


def make_remote_name(camera_name: str, local_path: str | Path) -> str:
    """Имя файла на FTP: безопасный префикс камеры + исходное имя отрывка."""
    file_name = _safe_remote_part(Path(local_path).name, "video.mp4")
    prefix = _safe_remote_part(camera_name, "camera")
    return f"{prefix}_{file_name}"


def friendly_ftp_error(exc: BaseException) -> str:
    """Понятное сообщение об ошибке FTP без раскрытия пароля."""
    if isinstance(exc, FileNotFoundError):
        return "файл для отправки не найден"
    if isinstance(exc, ValueError):
        return str(exc)
    if isinstance(exc, ftplib.error_perm):
        text = str(exc)
        if text.startswith("530"):
            return "FTP: неверный логин или пароль"
        if text.startswith("550"):
            return "FTP: нет доступа к файлу или каталогу"
        return f"FTP: сервер отклонил операцию ({text})"
    if isinstance(exc, ftplib.error_temp):
        return f"FTP: временная ошибка сервера ({exc})"
    if isinstance(exc, ssl.SSLError):
        return "FTP: ошибка защищённого соединения (TLS)"
    if isinstance(exc, socket.gaierror):
        return "FTP: не удалось найти сервер"
    if isinstance(exc, ConnectionRefusedError):
        return "FTP: сервер отклонил подключение"
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return "FTP: превышено время ожидания"
    if isinstance(exc, OSError):
        return f"FTP: сетевая ошибка ({exc})"
    return f"FTP: ошибка ({exc})"


def connect_ftp(cfg: FtpConfig) -> ftplib.FTP:
    """Открывает соединение и выполняет вход. Возвращает готовый FTP-клиент."""
    cfg = normalize_ftp(cfg)
    if not cfg.host:
        raise ValueError("не указан адрес FTP-сервера")
    ftp: ftplib.FTP
    if cfg.use_tls:
        tls = ftplib.FTP_TLS()
        ftp = tls
    else:
        ftp = ftplib.FTP()
    ftp.encoding = "utf-8"
    try:
        ftp.connect(cfg.host, cfg.port, timeout=float(cfg.timeout_sec))
        if cfg.use_tls:
            tls = ftp if isinstance(ftp, ftplib.FTP_TLS) else None
            if tls is not None:
                tls.auth()
        ftp.login(cfg.username, cfg.password)
        if cfg.use_tls and isinstance(ftp, ftplib.FTP_TLS):
            ftp.prot_p()
        ftp.set_pasv(cfg.passive)
        return ftp
    except BaseException:
        try:
            ftp.close()
        except Exception:
            pass
        raise


def ensure_remote_dir(ftp: ftplib.FTP, remote_dir: str) -> str:
    """Переходит в удалённый каталог, создавая недостающие папки; возвращает путь."""
    path = normalize_remote_dir(remote_dir)
    if path == "/":
        try:
            ftp.cwd("/")
        except ftplib.error_perm:
            pass
        return "/"
    try:
        ftp.cwd(path)
        return path
    except ftplib.error_perm:
        pass
    # Создаём по частям от корня. Если сервер не пускает в '/', пробуем от текущего.
    try:
        ftp.cwd("/")
    except ftplib.error_perm:
        pass
    current = "/"
    for part in path.strip("/").split("/"):
        current = posixpath.join(current, part)
        try:
            ftp.cwd(current)
        except ftplib.error_perm:
            try:
                ftp.mkd(current)
                ftp.cwd(current)
            except ftplib.error_perm:
                # Некоторые серверы не принимают абсолютные пути: пробуем
                # создать и открыть каталог относительно текущего.
                try:
                    ftp.mkd(part)
                except ftplib.error_perm:
                    pass  # каталог уже существует
                ftp.cwd(part)
                current = ftp.pwd().rstrip("/") or "/"
    return path


def upload_file(
    cfg: FtpConfig,
    local_path: str | Path,
    remote_name: str,
    *,
    ftp_factory=None,
) -> str:
    """Загружает один файл на FTP и возвращает полный удалённый путь.

    ``ftp_factory`` нужен для модульных тестов; по умолчанию используется
    :func:`connect_ftp` (FTP или FTPS в зависимости от настроек).
    """
    path = Path(local_path)
    if not path.is_file():
        raise FileNotFoundError(str(path))
    cfg = normalize_ftp(cfg)
    if not cfg.host:
        raise ValueError("не указан адрес FTP-сервера")
    name = _safe_remote_part(remote_name, path.name)
    rem_dir = normalize_remote_dir(cfg.remote_dir)
    ftp = ftp_factory(cfg) if ftp_factory is not None else connect_ftp(cfg)
    try:
        base = ensure_remote_dir(ftp, rem_dir)
        remote_path = posixpath.join(base, name)
        with path.open("rb") as handle:
            ftp.storbinary(f"STOR {name}", handle, blocksize=64 * 1024)
        return remote_path
    finally:
        try:
            ftp.quit()
        except Exception:
            try:
                ftp.close()
            except Exception:
                pass


def test_connection(cfg: FtpConfig) -> str:
    """Проверяет подключение и вход; возвращает текущий каталог сервера."""
    ftp = connect_ftp(cfg)
    try:
        return str(ftp.pwd())
    finally:
        try:
            ftp.quit()
        except Exception:
            try:
                ftp.close()
            except Exception:
                pass
