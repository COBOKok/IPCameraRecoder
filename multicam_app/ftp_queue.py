"""Фоновая очередь отправки видео на FTP.

Одновременно выполняется одна загрузка, остальные ждут в очереди — так проще
не перегружать FTP-сервер и канал. Сигналы приходят в главный поток Qt.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal

from .config import FtpConfig, normalize_ftp, normalize_remote_dir
from .ftp_client import (
    friendly_ftp_error,
    make_remote_name as _make_remote_name,
    test_connection,
    upload_file,
)


@dataclass(frozen=True)
class UploadJob:
    path: str
    remote_name: str
    config: FtpConfig


class FtpUploadWorker(QThread):
    """Загружает один файл; результат читается менеджером после finished."""

    def __init__(self, job: UploadJob, upload_func=None, parent=None) -> None:
        super().__init__(parent)
        self.job = job
        self._upload_func = upload_func
        self.ok = False
        self.remote = ""
        self.error = ""

    def run(self) -> None:
        try:
            func = self._upload_func or upload_file
            self.remote = func(self.job.config, self.job.path, self.job.remote_name)
            self.ok = True
        except Exception as exc:  # noqa: BLE001 — любые ошибки сети/файла показываем в журнале
            self.error = friendly_ftp_error(exc)
            self.ok = False


class FtpTestWorker(QThread):
    """Проверка подключения к FTP без блокировки интерфейса."""

    result = Signal(bool, str)

    def __init__(self, config: FtpConfig, test_func=None, parent=None) -> None:
        super().__init__(parent)
        self.config = normalize_ftp(config)
        self._test_func = test_func

    def run(self) -> None:
        try:
            func = self._test_func or test_connection
            pwd = func(self.config)
            self.result.emit(True, f"Подключение успешно. Текущий каталог: {pwd}")
        except Exception as exc:  # noqa: BLE001
            self.result.emit(False, friendly_ftp_error(exc))


class FtpUploadManager(QObject):
    """Последовательная очередь FTP-загрузок с журналом и счётчиками."""

    log = Signal(str)
    status_changed = Signal()
    upload_finished = Signal(str, bool)  # локальный путь, успех

    def __init__(self, parent=None, upload_func=None) -> None:
        super().__init__(parent)
        self._upload_func = upload_func
        self._jobs: deque[UploadJob] = deque()
        self._worker: FtpUploadWorker | None = None
        self._active_job: UploadJob | None = None
        self._closed = False
        self.uploaded_count = 0
        self.failed_count = 0
        self.last_error = ""
        self.last_remote = ""

    @property
    def pending_count(self) -> int:
        return len(self._jobs) + (1 if self._worker is not None else 0)

    @property
    def active_file(self) -> str:
        return self._active_job.path if self._active_job is not None else ""

    @property
    def status_text(self) -> str:
        text = f"Очередь: {self.pending_count} · отправлено: {self.uploaded_count} · ошибок: {self.failed_count}"
        if self.last_error:
            text += f"\nПоследняя ошибка: {self.last_error}"
        return text

    def enqueue(self, path: str | Path, remote_name: str, config: FtpConfig) -> bool:
        """Добавляет файл в очередь. Возвращает False, если загрузка не начата."""
        if self._closed:
            return False
        cfg = normalize_ftp(config)
        if not cfg.enabled or not cfg.host:
            return False
        file = Path(path)
        if not file.is_file():
            self.last_error = f"файл не найден: {file}"
            self.log.emit(f"файл не найден — {file}")
            self.status_changed.emit()
            return False
        if self._active_job is not None and self._active_job.path == str(file):
            return False
        if any(job.path == str(file) for job in self._jobs):
            return False
        job = UploadJob(path=str(file), remote_name=remote_name, config=cfg)
        self._jobs.append(job)
        self.log.emit(
            f"в очередь поставлен {file.name} → "
            f"{cfg.host}:{cfg.port}{normalize_remote_dir(cfg.remote_dir)}/{remote_name}"
        )
        self.status_changed.emit()
        self._start_next()
        return True

    def _start_next(self) -> None:
        if self._closed or self._worker is not None or not self._jobs:
            return
        job = self._jobs.popleft()
        self._active_job = job
        worker = FtpUploadWorker(job, self._upload_func, self)
        worker.finished.connect(self._on_worker_finished)
        self._worker = worker
        self.log.emit(f"отправка {Path(job.path).name}…")
        self.status_changed.emit()
        worker.start()

    def _on_worker_finished(self) -> None:
        worker = self.sender()
        if worker is not self._worker or not isinstance(worker, FtpUploadWorker):
            return
        self._worker = None
        job = self._active_job
        self._active_job = None
        if job is not None:
            if worker.ok:
                self.uploaded_count += 1
                self.last_remote = worker.remote
                self.log.emit(f"отправлен {Path(job.path).name} → {worker.remote}")
                self.upload_finished.emit(job.path, True)
            else:
                self.failed_count += 1
                self.last_error = worker.error or "неизвестная ошибка"
                self.log.emit(f"не удалось отправить {Path(job.path).name} — {self.last_error}")
                self.upload_finished.emit(job.path, False)
        worker.deleteLater()
        self.status_changed.emit()
        self._start_next()

    def shutdown(self) -> None:
        """Останавливает очередь при выходе из программы."""
        self._closed = True
        self._jobs.clear()
        worker = self._worker
        self._worker = None
        self._active_job = None
        if worker is not None:
            if not worker.wait(1800):
                worker.terminate()
                worker.wait(1000)
            worker.deleteLater()
        self.status_changed.emit()


def remote_name_for(camera_name: str, path: str | Path) -> str:
    """Удобная обёртка для формирования имени файла на FTP."""
    return _make_remote_name(camera_name, path)
