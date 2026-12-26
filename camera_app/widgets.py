"""Виджет видеопревью с оверлеями LIVE / REC / ПЕРЕПОДКЛЮЧЕНИЕ."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import QSizePolicy, QWidget

from .util import format_hms


class VideoWidget(QWidget):
    double_clicked = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._image: QImage | None = None
        self._live = False
        self._overlay = ""          # "" | "connecting" | "reconnecting"
        self._recording = False
        self._rec_elapsed = 0.0
        self._motion = False
        self._title = "Поток не открыт"
        self._hint = "Нажмите «Подключиться»"
        self.setMinimumSize(480, 270)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setCursor(Qt.CursorShape.ArrowCursor)

    # --- API -----------------------------------------------------------------
    def set_image(self, image: QImage | None) -> None:
        self._image = image
        self.update()

    def set_live(self, live: bool) -> None:
        if self._live != live:
            self._live = live
            self.update()

    def set_overlay(self, overlay: str) -> None:
        if self._overlay != overlay:
            self._overlay = overlay
            self.update()

    def set_recording(self, recording: bool, elapsed: float | None = None) -> None:
        changed = self._recording != recording
        self._recording = recording
        if elapsed is not None and elapsed != self._rec_elapsed:
            self._rec_elapsed = elapsed
            changed = True
        if changed:
            self.update()

    def set_motion(self, motion: bool) -> None:
        if self._motion != motion:
            self._motion = motion
            self.update()

    def set_placeholder(self, title: str, hint: str = "") -> None:
        self._title = title
        self._hint = hint
        self.update()

    # --- отрисовка -----------------------------------------------------------
    def _draw_pill(
        self,
        painter: QPainter,
        text: str,
        bg: str,
        fg: str,
        x: float,
        y: float,
        align_right: bool = False,
    ) -> None:
        font = QFont("Segoe UI", 9)
        font.setBold(True)
        metrics = QFontMetrics(font)
        height = 26.0
        width = metrics.horizontalAdvance(text) + 26.0
        if align_right:
            x = self.width() - width - 12.0
        rect = QRectF(x, y, width, height)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(bg))
        painter.drawRoundedRect(rect, 13.0, 13.0)
        painter.setFont(font)
        painter.setPen(QColor(fg))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)

    def _draw_placeholder(self, painter: QPainter, rect: QRectF) -> None:
        cx = rect.center().x()
        cy = rect.center().y()
        # Значок камеры
        body_w, body_h = 74.0, 50.0
        body = QRectF(cx - body_w / 2, cy - 74.0, body_w, body_h)
        painter.setPen(QPen(QColor("#334155"), 3.0))
        painter.setBrush(QColor("#0f1a2b"))
        painter.drawRoundedRect(body, 10.0, 10.0)
        lens = QPointF(body.center().x(), body.center().y())
        painter.drawEllipse(lens, 14.0, 14.0)
        painter.setBrush(QColor("#1e3a5f"))
        painter.drawEllipse(lens, 7.0, 7.0)
        # Текст
        title_font = QFont("Segoe UI", 13)
        title_font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(title_font)
        painter.setPen(QColor("#cbd5e1"))
        title_rect = QRectF(rect.left() + 24, body.bottom() + 20, rect.width() - 48, 30)
        painter.drawText(title_rect, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop, self._title)
        if self._hint:
            hint_font = QFont("Segoe UI", 10)
            painter.setFont(hint_font)
            painter.setPen(QColor("#7c8da6"))
            hint_rect = QRectF(rect.left() + 24, title_rect.bottom() + 4, rect.width() - 48, 24)
            painter.drawText(hint_rect, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop, self._hint)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        rect = QRectF(self.rect())
        path = QPainterPath()
        path.addRoundedRect(rect, 10.0, 10.0)
        painter.fillPath(path, QColor("#05090f"))
        painter.setClipPath(path)

        image = self._image
        if image is not None and not image.isNull():
            iw, ih = image.width(), image.height()
            if iw > 0 and ih > 0:
                scale = min(rect.width() / iw, rect.height() / ih)
                w = iw * scale
                h = ih * scale
                target = QRectF((rect.width() - w) / 2.0, (rect.height() - h) / 2.0, w, h)
                painter.drawImage(target, image)
        else:
            self._draw_placeholder(painter, rect)

        # Индикаторы поверх видео
        has_top_left = True
        if self._overlay == "reconnecting":
            self._draw_pill(painter, "ПЕРЕПОДКЛЮЧЕНИЕ", "#78350f", "#fde68a", 12.0, 12.0)
        elif self._overlay == "connecting":
            self._draw_pill(painter, "ПОДКЛЮЧЕНИЕ…", "#78350f", "#fde68a", 12.0, 12.0)
        elif self._live:
            self._draw_pill(painter, "● LIVE", "#064e3b", "#6ee7b7", 12.0, 12.0)
        else:
            has_top_left = False

        if self._motion:
            self._draw_pill(
                painter,
                "ДВИЖЕНИЕ",
                "#78350f",
                "#fde68a",
                12.0,
                44.0 if has_top_left else 12.0,
            )

        if self._recording:
            self._draw_pill(
                painter,
                f"● REC  {format_hms(self._rec_elapsed)}",
                "#7f1d1d",
                "#fecaca",
                12.0,
                12.0,
                align_right=True,
            )
        painter.end()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit()
        super().mouseDoubleClickEvent(event)
