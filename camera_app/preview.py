"""Фоновое чтение RTSP-потока через OpenCV (FFmpeg) для предпросмотра."""
from __future__ import annotations

import os
import threading
import time

# До импорта cv2: RTSP поверх TCP (надёжнее через Wi-Fi/роутеры) и таймаут чтения 5 с.
os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp|rw_timeout;5000000"

import cv2  # noqa: E402
from PySide6.QtCore import QThread, Signal  # noqa: E402
from PySide6.QtGui import QImage  # noqa: E402

from .motion import MotionDetector  # noqa: E402
from .rtsp import tcp_check  # noqa: E402

MAX_OPEN_ATTEMPTS = 3  # сколько раз пробуем открыть поток до первого успеха


class PreviewWorker(QThread):
    """Читает кадры и отдаёт их в GUI-поток. При обрыве переподключается сам."""

    frame_ready = Signal(QImage)
    opened = Signal(int, int)          # ширина, высота
    info = Signal(int, int, float)     # ширина, высота, кадров/с
    motion = Signal(bool, float)       # движение обнаружено, доля изменившихся пикселей (0..1)
    problem = Signal(str)              # текст проблемы для журнала
    state_changed = Signal(str)        # connecting | live | reconnecting | failed | stopped

    def __init__(self, url: str, parent=None, detector: MotionDetector | None = None) -> None:
        super().__init__(parent)
        self.url = url
        self._detector = detector
        self._stop_evt = threading.Event()
        self._cap: cv2.VideoCapture | None = None

    def stop(self) -> None:
        self._stop_evt.set()

    def _wait(self, seconds: float) -> None:
        self._stop_evt.wait(seconds)

    def run(self) -> None:  # noqa: C901 — линейный цикл чтения, так проще читать
        ever_opened = False
        attempt = 0
        while not self._stop_evt.is_set():
            self.state_changed.emit("reconnecting" if ever_opened else "connecting")

            ok, msg = tcp_check(self.url, timeout=2.0)
            if not ok:
                attempt += 1
                self.problem.emit(msg)
                if not ever_opened and attempt >= MAX_OPEN_ATTEMPTS:
                    self.state_changed.emit("failed")
                    return
                self._wait(2.0)
                continue

            cap = cv2.VideoCapture(self.url, cv2.CAP_FFMPEG)
            if not cap.isOpened():
                cap.release()
                attempt += 1
                self.problem.emit(
                    "Не удалось открыть поток. Проверьте RTSP-адрес, логин и пароль."
                )
                if not ever_opened and attempt >= MAX_OPEN_ATTEMPTS:
                    self.state_changed.emit("failed")
                    return
                self._wait(2.0)
                continue

            try:
                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            except Exception:
                pass
            self._cap = cap

            ok, frame = cap.read()
            if not ok or frame is None:
                cap.release()
                self._cap = None
                attempt += 1
                self.problem.emit("Поток открыт, но кадры не поступают")
                if not ever_opened and attempt >= MAX_OPEN_ATTEMPTS:
                    self.state_changed.emit("failed")
                    return
                self._wait(2.0)
                continue

            # Поток открылся: дальше при обрывах переподключаемся бесконечно.
            if not ever_opened:
                ever_opened = True
                attempt = 0
            if self._detector is not None:
                # Новое подключение: первый кадр — только образец для сравнения, без тревоги.
                self._detector.reset()
            height, width = frame.shape[:2]
            self.opened.emit(width, height)
            self.state_changed.emit("live")

            frames = 0
            t_fps = time.monotonic()
            fps_warmup = True  # после открытия камера отдаёт накопленный буфер пачкой
            fail_count = 0
            pending = frame

            while not self._stop_evt.is_set():
                if pending is not None:
                    frame = pending
                    pending = None
                else:
                    ok, frame = cap.read()
                if not ok or frame is None:
                    fail_count += 1
                    if fail_count >= 5:
                        break
                    self._wait(0.05)
                    continue
                fail_count = 0
                now = time.monotonic()
                if fps_warmup:
                    if now - t_fps >= 0.9:
                        fps_warmup = False
                        frames = 0
                        t_fps = now
                elif now - t_fps >= 1.0:
                    fps = frames / (now - t_fps)
                    frames = 0
                    t_fps = now
                    self.info.emit(width, height, fps)
                else:
                    frames += 1

                if self._detector is not None:
                    moving, fraction = self._detector.process(frame)
                    self.motion.emit(moving, fraction)

                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                image = QImage(
                    rgb.data,
                    width,
                    height,
                    rgb.strides[0],
                    QImage.Format.Format_RGB888,
                ).copy()
                self.frame_ready.emit(image)

            self._cap = None
            cap.release()
            if self._stop_evt.is_set():
                break
            self.problem.emit("Поток прерван. Переподключение…")
            self._wait(1.5)

        if self._detector is not None:
            self._detector.reset()
            self.motion.emit(False, 0.0)
        self.state_changed.emit("stopped")
