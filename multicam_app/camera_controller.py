"""Логика одной камеры: предпросмотр, детектор движения и запись.

Каждая камера получает собственный экземпляр контроллера со своим потоком
OpenCV, детектором и процессом ffmpeg. Контроллер не знает о виджетах: он
хранит состояние и сообщает об изменениях сигналом ``state_changed``.
"""
from __future__ import annotations

import math
import shutil
import subprocess
import time
from pathlib import Path

from PySide6.QtCore import QObject, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QImage

from .config import (
    DEFAULT_RECORD_MODE,
    MIN_DURATION_MIN,
    MAX_DURATION_MIN,
    RECORD_MODES,
    CameraConfig,
    default_video_dir,
    normalize_camera,
)
from .motion import MotionDetector, clamp_sensitivity
from .preview import PreviewWorker
from .recorder import Recorder
from .rtsp import build_xiongmai_url, mask_url
from .util import format_hms, format_size, make_segment_prefix

# Ниже этого запаса свободного места на диске запись останавливается сама.
MIN_FREE_DISK_BYTES = 150 * 1024 * 1024
SPACE_CHECK_INTERVAL_SEC = 5.0

REC_STATUS_COLORS = {
    "muted": "#7c8da6",
    "info": "#a9b8cc",
    "ok": "#34d399",
    "warn": "#fbbf24",
    "error": "#f87171",
}


class CameraController(QObject):
    """Независимая камера: состояния, потоки и публичные действия для карточки."""

    frame_ready = Signal(QImage)
    state_changed = Signal()
    log = Signal(str)
    config_changed = Signal()
    segment_saved = Signal(dict, bool)  # информация об отрывке, запись по движению ли это

    def __init__(self, config: CameraConfig, ffmpeg: str | None, parent=None) -> None:
        super().__init__(parent)
        self.cfg = normalize_camera(config)
        self.ffmpeg = ffmpeg

        self._preview: PreviewWorker | None = None
        self._preview_state = "idle"  # idle | connecting | live | reconnecting
        self._zombies: list[QThread] = []
        self._last_problem = ""

        self._rec_ui_state = "idle"  # idle | starting | recording | reconnecting | stopping
        self._recording_path: Path | None = None
        self._saved_segments: list[dict] = []
        self._recording_logged = False
        self._record_folder: Path | None = None
        self._auto_stop_reason = ""
        self._last_space_check = 0.0
        self._last_saved_path: Path | None = None

        self._detector = MotionDetector(self.cfg.motion_sensitivity)
        self._motion_active = False
        self._motion_fraction = 0.0
        self._motion_session = False
        self._motion_deadline = 0.0
        self._motion_retry_after = 0.0
        self._preview_paused_for_recording = False
        self._shutting_down = False
        self._pause_fallback_logged = False

        self._badge_state = "idle"
        self._badge_text = "НЕ ПОДКЛЮЧЕНО"
        self._rec_status_text = "Файл ещё не создан"
        self._rec_status_kind = "muted"
        self._motion_status_text = "Движение: —"
        self._motion_status_kind = "muted"
        self._info_text = "Поток не открыт"
        self._placeholder_title = "Поток не открыт"
        self._placeholder_hint = "Нажмите «Подключиться»"
        self._progress_value = 0
        self._elapsed_text = "Прошло: 00:00"
        self._remaining_text = "Отрывки по " + format_hms(self.cfg.duration_min * 60)

        self.recorder = Recorder(self.ffmpeg, self)
        self.recorder.process_started.connect(self._on_rec_process_started)
        self.recorder.progress.connect(self._on_rec_progress)
        self.recorder.segment_saved.connect(self._on_rec_segment_saved)
        self.recorder.state_changed.connect(self._on_rec_state)
        self.recorder.log.connect(self._on_recorder_log)
        self.recorder.finished.connect(self._on_rec_finished)

        self._motion_timer = QTimer(self)
        self._motion_timer.setInterval(200)
        self._motion_timer.timeout.connect(self._on_motion_tick)
        self._motion_timer.start()

    # =====================================================================
    # Состояние для карточки и диалогов
    # =====================================================================
    @property
    def preview_state(self) -> str:
        return self._preview_state

    @property
    def preview_active(self) -> bool:
        return self._preview is not None

    @property
    def rec_ui_state(self) -> str:
        return self._rec_ui_state

    @property
    def is_busy(self) -> bool:
        return self._rec_ui_state != "idle" or self.recorder.is_busy

    @property
    def badge_state(self) -> str:
        return self._badge_state

    @property
    def badge_text(self) -> str:
        return self._badge_text

    @property
    def info_text(self) -> str:
        return self._info_text

    @property
    def placeholder_title(self) -> str:
        return self._placeholder_title

    @property
    def placeholder_hint(self) -> str:
        return self._placeholder_hint

    @property
    def rec_status_text(self) -> str:
        return self._rec_status_text

    @property
    def rec_status_kind(self) -> str:
        return self._rec_status_kind

    @property
    def motion_status_text(self) -> str:
        return self._motion_status_text

    @property
    def motion_status_kind(self) -> str:
        return self._motion_status_kind

    @property
    def motion_active(self) -> bool:
        return self._motion_active

    @property
    def motion_fraction(self) -> float:
        return self._motion_fraction

    @property
    def progress_value(self) -> int:
        return self._progress_value

    @property
    def elapsed_text(self) -> str:
        return self._elapsed_text

    @property
    def remaining_text(self) -> str:
        return self._remaining_text

    @property
    def last_saved_path(self) -> Path | None:
        return self._last_saved_path

    @property
    def saved_segments(self) -> list[dict]:
        return list(self._saved_segments)

    @property
    def folder(self) -> str:
        return self.cfg.folder or default_video_dir()

    @property
    def connect_button_text(self) -> str:
        if self._preview is not None or self._preview_state in (
            "connecting",
            "live",
            "reconnecting",
            "paused",
        ):
            return "Отключиться"
        return "Подключиться"

    @property
    def connect_button_connected(self) -> bool:
        return self._preview is not None and self._preview_state != "idle"

    @property
    def connect_button_enabled(self) -> bool:
        return self._rec_ui_state == "idle"

    @property
    def record_button_text(self) -> str:
        if self._rec_ui_state == "idle":
            return "●  Начать запись"
        if self._rec_ui_state == "stopping":
            return "Остановка…"
        return "■  Остановить запись"

    @property
    def record_button_recording(self) -> bool:
        return self._rec_ui_state != "idle"

    @property
    def record_button_enabled(self) -> bool:
        if self._rec_ui_state in ("starting", "recording", "reconnecting"):
            return True
        if self._rec_ui_state == "stopping":
            return False
        return self._preview_state == "live"

    @property
    def record_button_tooltip(self) -> str:
        if self._rec_ui_state in ("starting", "recording", "reconnecting"):
            return "Остановить запись (текущий отрывок будет сохранён)"
        if self._rec_ui_state == "stopping":
            return ""
        if self._preview_state == "live":
            return self._idle_record_tooltip()
        if self._preview_state == "connecting":
            return "Сначала дождитесь появления видео"
        if self._preview_state == "reconnecting":
            return "Нет связи с камерой"
        return "Сначала подключитесь к камере"

    @property
    def mode_button_enabled(self) -> bool:
        return self._rec_ui_state == "idle"

    @property
    def settings_enabled(self) -> bool:
        return self._rec_ui_state == "idle"

    @property
    def connection_editable(self) -> bool:
        return self._preview is None and self._rec_ui_state == "idle"

    @property
    def recording_editable(self) -> bool:
        return self._rec_ui_state == "idle"

    @property
    def open_folder_enabled(self) -> bool:
        return bool(self._last_saved_path is not None and self._last_saved_path.exists())

    @property
    def is_motion_mode(self) -> bool:
        return self.cfg.record_mode == "motion"

    def _emit_state(self) -> None:
        self.state_changed.emit()

    def _set_badge(self, state: str, text: str) -> None:
        if self._badge_state == state and self._badge_text == text:
            return
        self._badge_state = state
        self._badge_text = text
        self._emit_state()

    def _set_rec_status(self, text: str, kind: str = "muted") -> None:
        if self._rec_status_text == text and self._rec_status_kind == kind:
            return
        self._rec_status_text = text
        self._rec_status_kind = kind
        self._emit_state()

    def _set_motion_status(self, text: str, kind: str = "muted") -> None:
        if self._motion_status_text == text and self._motion_status_kind == kind:
            return
        self._motion_status_text = text
        self._motion_status_kind = kind
        self._emit_state()

    def _set_info(self, text: str) -> None:
        if self._info_text == text:
            return
        self._info_text = text
        self._emit_state()

    def _set_placeholder(self, title: str, hint: str = "") -> None:
        if self._placeholder_title == title and self._placeholder_hint == hint:
            return
        self._placeholder_title = title
        self._placeholder_hint = hint
        self._emit_state()

    def _set_progress(self, value: int, elapsed_text: str, remaining_text: str) -> None:
        value = max(0, min(1000, int(value)))
        if (
            self._progress_value == value
            and self._elapsed_text == elapsed_text
            and self._remaining_text == remaining_text
        ):
            return
        self._progress_value = value
        self._elapsed_text = elapsed_text
        self._remaining_text = remaining_text
        self._emit_state()

    def _log(self, message: str) -> None:
        self.log.emit(message)

    def _on_recorder_log(self, message: str) -> None:
        self.log.emit(message)

    # =====================================================================
    # Настройки камеры
    # =====================================================================
    @staticmethod
    def _connection_signature(cfg: CameraConfig) -> tuple:
        return (
            cfg.host,
            cfg.rtsp_port,
            cfg.channel,
            cfg.stream,
            cfg.username,
            cfg.password,
            cfg.manual_url,
            cfg.url,
        )

    def update_config(self, new_config: CameraConfig) -> bool:
        """Применяет новые настройки камеры (во время записи менять нельзя)."""
        if self._rec_ui_state != "idle" or self.recorder.is_busy:
            self._log("Настройки не изменены: идёт запись.")
            return False
        new_cfg = normalize_camera(new_config)
        new_cfg.id = self.cfg.id
        if self._preview is not None and self._connection_signature(new_cfg) != self._connection_signature(self.cfg):
            self._log("Нельзя изменить параметры подключения, пока камера открыта. Сначала отключитесь.")
            return False
        if not (MIN_DURATION_MIN <= new_cfg.duration_min <= MAX_DURATION_MIN):
            new_cfg.duration_min = self.cfg.duration_min
        old = self.cfg
        self.cfg = new_cfg
        self._detector.set_sensitivity(clamp_sensitivity(self.cfg.motion_sensitivity))
        if self._rec_ui_state == "idle":
            self._set_progress(
                0,
                "Прошло: 00:00",
                "Отрывки по " + format_hms(self.cfg.duration_min * 60),
            )
        self._refresh_live_badge()
        self._update_motion_status()
        self._log("Настройки камеры обновлены.")
        self.config_changed.emit()
        if (
            self.is_motion_mode
            and self._motion_active
            and self._preview_state == "live"
            and self._rec_ui_state == "idle"
            and old.record_mode != "motion"
        ):
            self._motion_trigger(time.monotonic())
        return True

    def set_record_mode(self, mode: str) -> bool:
        """Переключает режим конкретной камеры: continuously или по движению."""
        if mode not in RECORD_MODES:
            mode = DEFAULT_RECORD_MODE
        if self._rec_ui_state != "idle":
            self._log("Режим записи нельзя менять во время записи.")
            return False
        if self.cfg.record_mode == mode:
            return True
        self.cfg.record_mode = mode
        if mode == "motion":
            self._log(
                f"Режим записи: по движению (пауза после движения {self.cfg.motion_hold_sec} с, "
                f"чувствительность {self.cfg.motion_sensitivity})."
            )
        else:
            self._log("Режим записи: непрерывный.")
        self.config_changed.emit()
        self._refresh_live_badge()
        self._update_motion_status()
        if mode == "motion" and self._motion_active and self._preview_state == "live" and self._rec_ui_state == "idle":
            self._motion_trigger(time.monotonic())
        self._emit_state()
        return True

    # =====================================================================
    # Подключение / предпросмотр
    # =====================================================================
    def _current_auto_url(self) -> str:
        host = self.cfg.host or "IP-адрес"
        return build_xiongmai_url(
            host,
            self.cfg.rtsp_port,
            self.cfg.username,
            self.cfg.password,
            self.cfg.channel,
            self.cfg.stream,
            real_stream=True,
        )

    def current_url(self) -> str:
        if self.cfg.manual_url:
            return self.cfg.url.strip()
        return self._current_auto_url()

    def _validation_error(self, message: str) -> None:
        self._log(f"Ошибка: {message}")
        self._set_placeholder("Проверьте параметры подключения", message)
        self._set_badge("error", "ОШИБКА")

    def toggle_connection(self) -> None:
        if self._rec_ui_state != "idle":
            return
        if self._preview is not None or self._preview_state != "idle":
            self.disconnect_camera()
        else:
            self.connect_camera()

    def connect_camera(self) -> None:
        if self._preview is not None or self._rec_ui_state != "idle":
            return
        if self.cfg.manual_url:
            url = self.cfg.url.strip()
            if not url:
                self._validation_error("Укажите RTSP-адрес потока")
                return
            if not url.lower().startswith("rtsp://"):
                self._validation_error("RTSP-адрес должен начинаться с rtsp://")
                return
        else:
            if not self.cfg.host.strip():
                self._validation_error("Укажите IP-адрес камеры")
                return
            url = self._current_auto_url()

        self._log(f"Подключение: {mask_url(url)}")
        self._apply_connecting_ui()
        self._detector.reset()
        worker = PreviewWorker(url, self, detector=self._detector)
        worker.frame_ready.connect(self._on_frame)
        worker.opened.connect(self._on_preview_opened)
        worker.info.connect(self._on_preview_info)
        worker.motion.connect(self._on_motion)
        worker.problem.connect(self._on_preview_problem)
        worker.state_changed.connect(self._on_preview_state)
        self._preview = worker
        worker.start()

    def disconnect_camera(self) -> None:
        if self.recorder.is_busy or self._rec_ui_state != "idle":
            return
        worker = self._preview
        self._preview = None
        if worker is not None:
            worker.stop()
            if worker.wait(3000):
                worker.deleteLater()
            else:
                self._zombies.append(worker)
                worker.finished.connect(lambda w=worker: self._cleanup_zombie(w))
        self._apply_preview_idle()
        self._log("Отключено от камеры")

    def _cleanup_zombie(self, worker: QThread) -> None:
        try:
            self._zombies.remove(worker)
        except ValueError:
            pass
        worker.deleteLater()

    def _apply_preview_idle(self, error: bool = False) -> None:
        self._preview_state = "idle"
        self._last_problem = ""
        recording = self._rec_ui_state != "idle"
        self._reset_motion_state()
        if error:
            if recording:
                self._set_placeholder(
                    "Предпросмотр потерян",
                    "Запись продолжается — подробности в журнале",
                )
            else:
                self._set_placeholder(
                    "Не удалось открыть поток",
                    "Проверьте IP-адрес, порт, логин и пароль (подробности в журнале)",
                )
                self._set_badge("error", "ОШИБКА")
        else:
            self._set_placeholder("Поток не открыт", "Нажмите «Подключиться»")
            if not recording:
                self._set_badge("idle", "НЕ ПОДКЛЮЧЕНО")
        self._set_info("Поток не открыт")
        self._emit_state()

    def _apply_connecting_ui(self) -> None:
        self._preview_state = "connecting"
        self._set_placeholder("Подключение к камере…", "Ожидание потока")
        self._set_info("Подключение…")
        self._set_badge("connecting", "ПОДКЛЮЧЕНИЕ…")
        self._emit_state()

    def _on_frame(self, image: QImage) -> None:
        if self.sender() is not self._preview:
            return
        if self._preview_state in ("live", "reconnecting"):
            self.frame_ready.emit(image)

    def _on_preview_opened(self, width: int, height: int) -> None:
        if self.sender() is not self._preview:
            return
        self._preview_state = "live"
        self._last_problem = ""
        self._set_info(f"{width} × {height}")
        self._set_placeholder("", "")
        self._log(f"Поток открыт: {width}×{height}")
        if self._rec_ui_state == "idle":
            self._refresh_live_badge()
        self._update_motion_status()
        self._emit_state()

    def _on_preview_info(self, width: int, height: int, fps: float) -> None:
        if self.sender() is not self._preview or self._preview_state != "live":
            return
        if fps >= 0.5:
            self._set_info(f"{width} × {height} · {fps:.0f} кадр/с")

    def _on_preview_problem(self, message: str) -> None:
        if self.sender() is not self._preview:
            return
        if message != self._last_problem:
            self._last_problem = message
            self._log(message)

    def _on_preview_state(self, state: str) -> None:
        if self.sender() is not self._preview:
            return
        if state == "reconnecting":
            self._preview_state = "reconnecting"
            self._reset_motion_state()
            self._set_info("Переподключение…")
            if self._rec_ui_state == "idle":
                self._set_badge("error", "НЕТ СВЯЗИ")
            elif self._rec_ui_state == "reconnecting":
                self._set_badge("recording", "● ЗАПИСЬ · ПЕРЕПОДКЛЮЧЕНИЕ")
            else:
                self._set_badge("recording", f"● ЗАПИСЬ {format_hms(self.recorder.elapsed)}")
            self._emit_state()
        elif state == "failed":
            self._on_preview_failed()

    def _on_preview_failed(self) -> None:
        worker = self._preview
        self._preview = None
        if worker is not None:
            worker.stop()
            if worker.wait(1500):
                worker.deleteLater()
            else:
                self._zombies.append(worker)
                worker.finished.connect(lambda w=worker: self._cleanup_zombie(w))
        self._log("Не удалось подключиться к камере.")
        self._apply_preview_idle(error=True)

    # =====================================================================
    # Запись
    # =====================================================================
    def toggle_record(self) -> None:
        if self._rec_ui_state in ("starting", "recording", "reconnecting"):
            self._stop_recording()
        elif self._rec_ui_state == "idle":
            self._start_recording()

    def _idle_record_tooltip(self, disabled_reason: str = "") -> str:
        if disabled_reason:
            return disabled_reason
        if self.is_motion_mode:
            return (
                "Запись начнётся автоматически при движении в кадре.\n"
                "Нажмите, чтобы начать запись вручную (она пойдёт до нажатия «Остановить запись»)."
            )
        return ""

    def _start_recording(self, auto: bool = False) -> bool:
        if self._rec_ui_state != "idle" or self._preview_state != "live":
            return False
        folder_text = self.cfg.folder.strip()
        if not folder_text:
            self._set_rec_status("Укажите папку для сохранения видео", "error")
            self._log("Запись не запущена: не указана папка для сохранения.")
            return False
        folder = Path(folder_text)
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._set_rec_status(f"Не удалось создать папку: {exc}", "error")
            self._log(f"Запись не запущена: не удалось создать папку {folder} ({exc}).")
            return False
        if not folder.is_dir():
            self._set_rec_status("Указанный путь не является папкой", "error")
            return False

        duration_min = int(self.cfg.duration_min)
        duration_sec = duration_min * 60
        try:
            free = shutil.disk_usage(str(folder)).free
        except OSError:
            free = None
        needed = (50 + duration_min * 10) * 1024 * 1024
        if free is not None and free < needed:
            self._set_rec_status(
                f"Недостаточно места на диске: свободно {format_size(free)}, нужно около {format_size(needed)}",
                "error",
            )
            self._log("Запись не запущена: недостаточно свободного места на диске.")
            return False

        codec = self.cfg.video_codec
        quality = self.cfg.video_quality
        hold_sec = float(self.cfg.motion_hold_sec)
        if codec == "copy":
            codec_text = "без перекодирования (видео как с камеры)"
        else:
            name = "H.264" if codec == "h264" else "H.265 (HEVC)"
            quality_name = {"high": "высокое", "medium": "среднее", "low": "низкое"}.get(quality, quality)
            codec_text = f"{name}, качество «{quality_name}»"

        prefix = make_segment_prefix(folder, self.cfg.host or "camera")
        first_path = Path(f"{prefix}_001.mp4")
        url = self.current_url()
        self._rec_ui_state = "starting"
        self._recording_path = first_path
        self._saved_segments = []
        self._recording_logged = False
        self._record_folder = folder
        self._auto_stop_reason = ""
        self._last_space_check = time.monotonic()
        self._last_problem = ""
        self._motion_session = bool(auto)
        self._motion_deadline = time.monotonic() + hold_sec if auto else 0.0
        self._pause_fallback_logged = False
        self._set_rec_status(f"Запуск записи: {first_path.name}", "info")
        self._set_progress(
            0,
            "Прошло: 00:00",
            f"Отрывок 1 · осталось {format_hms(duration_sec)}",
        )
        self._set_badge("recording", "● ЗАПИСЬ")
        if auto:
            self._log(
                f"Движение обнаружено — автоматический запуск записи: отрывки по {duration_min} мин, "
                f"{codec_text}, пауза после движения {int(hold_sec)} с, папка {folder}."
            )
        else:
            self._log(
                f"Запуск записи: отрывки по {duration_min} мин, {codec_text}, папка {folder}. "
                "Запись идёт до нажатия «Остановить запись»."
            )

        started = self.recorder.start(url, prefix, duration_sec, codec=codec, quality=quality)
        if not started:
            self._log("Не удалось запустить запись.")
        self._update_motion_status()
        self._emit_state()
        return True

    def _stop_recording(self, auto: bool = False) -> None:
        if self._rec_ui_state not in ("starting", "recording", "reconnecting"):
            return
        if not auto:
            self._motion_retry_after = time.monotonic() + max(float(self.cfg.motion_hold_sec), 5.0)
        self._log("Остановка записи…")
        self._rec_ui_state = "stopping"
        self._set_rec_status("Остановка записи и сохранение текущего отрывка…", "info")
        self.recorder.stop()
        self._emit_state()

    def _recording_status_text(self, name: str) -> str:
        count = len(self._saved_segments)
        if self._motion_session:
            return (
                f"Сохранено отрывков: {count} · запись по движению: {name}"
                if count
                else f"Запись по движению: {name}"
            )
        return (
            f"Сохранено отрывков: {count} · идёт запись: {name}"
            if count
            else f"Идёт запись: {name}"
        )

    def _on_rec_process_started(self, path: str) -> None:
        if self._rec_ui_state not in ("starting", "recording", "reconnecting"):
            return
        self._log(f"Процесс записи запущен: {Path(path).name}")

    def _on_rec_state(self, state: str) -> None:
        if state == "reconnecting" and self._rec_ui_state in ("starting", "recording"):
            self._rec_ui_state = "reconnecting"
            detail = self.recorder.last_problem or "причина не указана"
            if not self._recording_logged and self.recorder.last_problem_is_output:
                # ffmpeg не смог открыть выходной файл. Предпросмотр тут не виноват:
                # не трогаем его, а останавливаем бесконечные перезапуски и
                # показываем настоящую причину вместо «Nothing was written…».
                self._log(
                    f"Запись не может открыть файл в папке «{self.folder}»: {detail}"
                )
                self._set_rec_status(
                    f"Ошибка записи файла: {detail}. Выберите другую папку в настройках камеры.",
                    "error",
                )
                self._set_badge("error", "ОШИБКА ЗАПИСИ")
                QTimer.singleShot(0, lambda: self._stop_recording(auto=True))
                self._emit_state()
                return
            if (
                not self._recording_logged
                and not self._preview_paused_for_recording
                and self._preview is not None
            ):
                # Камера могла не принять второе подключение: открытый
                # предпросмотр занимает клиентский слот. Освобождаем его и
                # даём ffmpeg переподключиться; после записи просмотр вернётся.
                self._log(
                    f"Запись не смогла подключиться к потоку ({detail}). "
                    "Приостанавливаю предпросмотр этой камеры, чтобы освободить подключение, "
                    "и повторяю запись…"
                )
                self._pause_preview_for_recording()
                # Даём камере время освободить сессию предпросмотра.
                self.recorder.set_reconnect_delay(3000)
                self._set_rec_status(
                    "Запись не смогла подключиться — предпросмотр приостановлен, "
                    "освобождаю подключение и повторяю…",
                    "warn",
                )
                self._set_badge("recording", "● ЗАПИСЬ · ПОДГОТОВКА")
            else:
                if (
                    not self._recording_logged
                    and self._preview_paused_for_recording
                    and self.recorder.last_problem
                    and not self._pause_fallback_logged
                ):
                    self._pause_fallback_logged = True
                    self._log(
                        "Запись не запускается даже без предпросмотра: "
                        f"{self.recorder.last_problem}. "
                        "Проверьте, не открыта ли эта камера в другом окне, телефоне или веб-интерфейсе; "
                        "при возможности выберите дополнительный поток."
                    )
                self._set_rec_status("Связь с камерой потеряна — переподключение записи…", "warn")
                self._set_badge("recording", "● ЗАПИСЬ · ПЕРЕПОДКЛЮЧЕНИЕ")
            self._emit_state()

    def _pause_preview_for_recording(self) -> bool:
        """Освобождает подключение предпросмотра, если камера не даёт второе."""
        worker = self._preview
        if worker is None:
            return False
        self._preview_paused_for_recording = True
        self._preview = None
        worker.stop()
        if worker.wait(1500):
            worker.deleteLater()
        else:
            self._zombies.append(worker)
            worker.finished.connect(lambda w=worker: self._cleanup_zombie(w))
        self._preview_state = "paused"
        self._last_problem = ""
        self._reset_motion_state()
        self._set_info("Предпросмотр приостановлен")
        self._set_placeholder(
            "Предпросмотр приостановлен на время записи",
            "Подключение камеры освобождено для записи; после её остановки просмотр возобновится автоматически.",
        )
        self._log("Предпросмотр приостановлен, чтобы освободить подключение камеры для записи.")
        self._emit_state()
        return True

    def _resume_preview_after_recording(self) -> None:
        """Возвращает предпросмотр после записи, если его пришлось приостановить."""
        if not self._preview_paused_for_recording:
            return
        self._preview_paused_for_recording = False
        self._preview_state = "idle"
        if self._shutting_down or self._rec_ui_state != "idle":
            return
        self._log("Запись остановлена — возобновляю предпросмотр камеры.")
        self.connect_camera()

    def _on_rec_progress(
        self, elapsed_total: float, segment_sec: float, index: int, segment_elapsed: float
    ) -> None:
        if self._rec_ui_state not in ("starting", "recording", "reconnecting"):
            return
        if self._rec_ui_state in ("starting", "reconnecting"):
            self._rec_ui_state = "recording"
            if self._motion_session:
                self._motion_deadline = max(
                    self._motion_deadline,
                    time.monotonic() + float(self.cfg.motion_hold_sec),
                )
            name = Path(self.recorder.current_path).name if self.recorder.current_path else "…"
            self._set_rec_status(self._recording_status_text(name), "info")
            if not self._recording_logged:
                self._recording_logged = True
                self._log("Идёт запись по движению." if self._motion_session else "Идёт запись видео.")
        ratio = max(0.0, min(1.0, segment_elapsed / segment_sec)) if segment_sec > 0 else 0.0
        remaining = max(0, int(round(segment_sec - segment_elapsed)))
        self._set_progress(
            int(ratio * 1000),
            "Прошло: " + format_hms(elapsed_total),
            f"Отрывок {index} · осталось {format_hms(remaining)}",
        )
        self._set_badge("recording", f"● ЗАПИСЬ {format_hms(elapsed_total)}")
        self._check_free_space()
        self._emit_state()

    def _check_free_space(self) -> None:
        if self._rec_ui_state not in ("starting", "recording") or self._record_folder is None:
            return
        now = time.monotonic()
        if now - self._last_space_check < SPACE_CHECK_INTERVAL_SEC:
            return
        self._last_space_check = now
        try:
            free = shutil.disk_usage(str(self._record_folder)).free
        except OSError:
            return
        if free < MIN_FREE_DISK_BYTES:
            self._auto_stop_reason = f"мало места на диске (свободно {format_size(free)}) — запись остановлена"
            self._log("Запись остановлена автоматически: " + self._auto_stop_reason)
            self._stop_recording(auto=True)

    def _on_rec_segment_saved(self, info: dict) -> None:
        path = Path(str(info.get("path") or ""))
        self._saved_segments.append(dict(info))
        if str(path):
            self._last_saved_path = path
        self._log(
            f"Отрывок {info.get('index')} сохранён: {path} — "
            f"{format_size(float(info.get('size') or 0))}, {format_hms(float(info.get('duration') or 0))}"
        )
        if self._rec_ui_state in ("starting", "recording", "reconnecting"):
            current = self.recorder.current_path
            name = Path(current).name if current else "…"
            self._set_rec_status(self._recording_status_text(name), "info")
        self.segment_saved.emit(dict(info), bool(self._motion_session))
        self._emit_state()

    def _on_rec_finished(self, info: dict) -> None:
        self._rec_ui_state = "idle"
        self._recording_path = None
        self._record_folder = None
        self._motion_session = False
        self._motion_deadline = 0.0
        if not info.get("ok"):
            self._motion_retry_after = time.monotonic() + 5.0

        segments = info.get("segments") or []
        count = int(info.get("count", len(segments)))
        total_size = float(info.get("total_size") or 0.0)
        total_duration = float(info.get("total_duration") or 0.0)
        if info.get("ok") and count > 0:
            last_path = Path(info["path"]) if info.get("path") else None
            if last_path is not None:
                self._last_saved_path = last_path
            status = f"Сохранено отрывков: {count} ({format_size(total_size)}, {format_hms(total_duration)})"
            kind = "ok"
            if self._auto_stop_reason:
                status += f" · {self._auto_stop_reason}"
                kind = "warn"
            self._set_rec_status(status, kind)
            self._set_progress(
                0,
                "Прошло: " + format_hms(total_duration),
                f"Отрывков: {count}",
            )
            self._log(
                f"Запись остановлена. Отрывков: {count}, всего {format_size(total_size)}, "
                f"{format_hms(total_duration)}"
            )
            if last_path is not None:
                self._log(f"Последний отрывок: {last_path}")
        else:
            self._set_progress(
                0,
                "Прошло: 00:00",
                "Отрывки по " + format_hms(self.cfg.duration_min * 60),
            )
            message = str(info.get("message") or "Ошибка записи")
            self._set_rec_status(message, "error")
            self._log(message)

        if self._preview is not None:
            if self._preview_state == "live":
                self._refresh_live_badge()
            else:
                self._set_badge("error", "НЕТ СВЯЗИ")
        else:
            self._set_badge("idle", "НЕ ПОДКЛЮЧЕНО")
        self._auto_stop_reason = ""
        self._update_motion_status()
        self._emit_state()
        self._resume_preview_after_recording()

    # =====================================================================
    # Детектор движения
    # =====================================================================
    def _refresh_live_badge(self) -> None:
        if self._rec_ui_state != "idle" or self._preview_state != "live":
            return
        if self.is_motion_mode:
            if self._motion_active:
                self._set_badge("motion", "● ДВИЖЕНИЕ")
            else:
                self._set_badge("live", "ОЖИДАНИЕ ДВИЖЕНИЯ")
        else:
            self._set_badge("live", "В ЭФИРЕ")

    def _update_motion_status(self, remaining: float | None = None) -> None:
        if self._preview_state != "live" and self._rec_ui_state == "idle":
            self._set_motion_status("Движение: —")
            return
        if self._motion_active:
            text = f"Движение: ОБНАРУЖЕНО ({self._motion_fraction * 100:.1f}% кадра)"
            kind = "warn"
        else:
            text = "Движение: нет"
            kind = "muted"
        if self._motion_session and self._rec_ui_state in ("starting", "recording", "reconnecting"):
            if remaining is None:
                remaining = max(0.0, self._motion_deadline - time.monotonic())
            text += f" · до остановки {int(math.ceil(remaining))} с"
            kind = "warn"
        elif self.is_motion_mode and self._rec_ui_state == "idle" and self._preview_state == "live":
            text += " · ожидание движения"
        self._set_motion_status(text, kind)

    def _reset_motion_state(self) -> None:
        self._motion_active = False
        self._motion_fraction = 0.0
        self._detector.reset()
        self._update_motion_status()

    def _on_motion(self, active: bool, fraction: float) -> None:
        if self.sender() is not self._preview:
            return
        now = time.monotonic()
        self._motion_fraction = float(fraction)
        changed = active != self._motion_active
        if active:
            self._motion_active = True
            if self.is_motion_mode:
                self._motion_trigger(now)
        elif changed:
            self._motion_active = False
        if changed:
            if active:
                self._log(
                    f"Движение обнаружено (изменилось {self._motion_fraction * 100:.1f}% кадра)."
                )
            else:
                self._log("Движение прекратилось.")
            self._refresh_live_badge()
            self._update_motion_status()
            self._emit_state()
        elif active and self._motion_session:
            self._update_motion_status()

    def _motion_trigger(self, now: float) -> None:
        if not self.is_motion_mode:
            return
        hold = float(self.cfg.motion_hold_sec)
        if self._rec_ui_state == "idle":
            if self._preview_state != "live" or now < self._motion_retry_after:
                return
            if not self._start_recording(auto=True):
                self._motion_retry_after = now + 5.0
            return
        if self._motion_session and self._rec_ui_state in ("starting", "recording", "reconnecting"):
            self._motion_deadline = now + hold

    def _on_motion_tick(self) -> None:
        if self._motion_session and self._rec_ui_state == "starting":
            self._update_motion_status(float(self.cfg.motion_hold_sec))
        elif (
            self._motion_session
            and self._rec_ui_state in ("recording", "reconnecting")
            and self._recording_logged
        ):
            remaining = self._motion_deadline - time.monotonic()
            if remaining <= 0:
                self._auto_stop_reason = "движение прекратилось — запись остановлена"
                self._log("Запись остановлена автоматически: " + self._auto_stop_reason)
                self._stop_recording(auto=True)
            else:
                self._update_motion_status(remaining)
        elif self._motion_session and self._rec_ui_state in ("starting", "reconnecting"):
            # Запись ещё ни разу не получила кадры (например, освобождаем
            # подключение камеры) — пауза после движения пока не отсчитывается.
            self._update_motion_status(float(self.cfg.motion_hold_sec))
        elif self._rec_ui_state == "idle":
            self._update_motion_status()

    # =====================================================================
    # Папка и завершение
    # =====================================================================
    def open_folder(self) -> None:
        path = self._last_saved_path
        if path is not None and path.exists():
            try:
                subprocess.Popen(["explorer", "/select,", str(path)])
                return
            except OSError:
                pass
        folder = Path(self.folder)
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def prepare_shutdown(self) -> None:
        """Запрещает автозапуск предпросмотра при штатном закрытии программы."""
        self._shutting_down = True

    def shutdown(self) -> None:
        """Останавливает фоновые потоки и ffmpeg при закрытии программы."""
        self._shutting_down = True
        self._motion_timer.stop()
        worker = self._preview
        self._preview = None
        if worker is not None:
            worker.stop()
            if not worker.wait(2000):
                worker.terminate()
                worker.wait(1000)
            worker.deleteLater()
        for zombie in list(self._zombies):
            if hasattr(zombie, "stop"):
                zombie.stop()
            if zombie.isRunning():
                zombie.terminate()
                zombie.wait(1000)
        self._zombies.clear()
        self.recorder.shutdown()
