"""Детектор движения по кадрам RTSP-потока (OpenCV).

Кадр уменьшается до 160×90, переводится в серый и слегка размывается.
Разница с предыдущим кадром бинаризуется, мелкий шум убирается морфологией;
доля изменившихся пикселей сравнивается с порогом, зависящим от чувствительности.

Чувствительность 1..100 задаёт порог срабатывания (долю кадра):
  * 1   — ~5 % кадра (только крупное движение рядом с камерой);
  * 50  — ~0,5 % кадра (человек на среднем плане);
  * 100 — ~0,05 % кадра (малейшее движение, максимальная чувствительность).
Шкала логарифмическая, поэтому середина шкалы — разумный компромисс.
"""
from __future__ import annotations

import cv2
import numpy as np

ANALYSIS_WIDTH = 160
ANALYSIS_HEIGHT = 90
PIXEL_THRESHOLD = 25          # разница яркости пикселя (0..255), считающаяся изменением
MAX_AREA_PERCENT = 5.0        # порог при чувствительности 1
MIN_AREA_PERCENT = 0.05       # порог при чувствительности 100
DEACTIVATE_RATIO = 0.6        # гистерезис: пока движение идёт, выключаемся при 60 % порога
SENSITIVITY_MIN = 1
SENSITIVITY_MAX = 100


def clamp_sensitivity(value) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = 50
    return max(SENSITIVITY_MIN, min(SENSITIVITY_MAX, number))


def area_threshold_percent(sensitivity: int) -> float:
    """Порог срабатывания в процентах изменившихся пикселей кадра."""
    s = clamp_sensitivity(sensitivity)
    t = (s - SENSITIVITY_MIN) / float(SENSITIVITY_MAX - SENSITIVITY_MIN)  # 0..1
    return MAX_AREA_PERCENT * (MIN_AREA_PERCENT / MAX_AREA_PERCENT) ** t


class MotionDetector:
    """Сравнивает каждый кадр с предыдущим и выдаёт «есть движение / нет»."""

    def __init__(self, sensitivity: int = 50) -> None:
        self._sensitivity = clamp_sensitivity(sensitivity)
        self._prev: np.ndarray | None = None
        self._active = False
        self._kernel = np.ones((2, 2), np.uint8)

    @property
    def sensitivity(self) -> int:
        return self._sensitivity

    @property
    def active(self) -> bool:
        return self._active

    def set_sensitivity(self, value: int) -> None:
        """Меняет чувствительность (можно вызывать из другого потока)."""
        self._sensitivity = clamp_sensitivity(value)

    def threshold(self) -> float:
        """Порог срабатывания как доля кадра (0..1)."""
        return area_threshold_percent(self._sensitivity) / 100.0

    def reset(self) -> None:
        """Сбросить состояние (после переподключения первый кадр не считается движением)."""
        self._prev = None
        self._active = False

    def update(self, frame_bgr: np.ndarray | None) -> float:
        """Возвращает долю изменившихся пикселей (0..1) относительно предыдущего кадра."""
        if frame_bgr is None or getattr(frame_bgr, "size", 0) == 0:
            return 0.0
        small = cv2.resize(
            frame_bgr, (ANALYSIS_WIDTH, ANALYSIS_HEIGHT), interpolation=cv2.INTER_AREA
        )
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        gray = cv2.GaussianBlur(gray, (5, 5), 0)
        prev = self._prev
        self._prev = gray
        if prev is None:
            return 0.0
        diff = cv2.absdiff(gray, prev)
        mask = cv2.threshold(diff, PIXEL_THRESHOLD, 255, cv2.THRESH_BINARY)[1]
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, self._kernel)
        return float(cv2.countNonZero(mask)) / float(ANALYSIS_WIDTH * ANALYSIS_HEIGHT)

    def process(self, frame_bgr: np.ndarray | None) -> tuple[bool, float]:
        """Обновляет детектор кадром и возвращает (движение обнаружено, доля изменений)."""
        fraction = self.update(frame_bgr)
        threshold = self.threshold()
        if self._active:
            # Гистерезис: не даём индикатору мигать, когда движение идёт на грани порога.
            self._active = fraction >= threshold * DEACTIVATE_RATIO
        else:
            self._active = fraction >= threshold
        return self._active, fraction
