"""Вспомогательные окна: журнал всех камер и полноэкранный просмотр."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from .camera_controller import CameraController
from .widgets import VideoWidget


class LogDialog(QDialog):
    """Отдельное окно журнала, чтобы не перегружать главную страницу."""

    clear_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Журнал MultiCamRecorder")
        self.resize(800, 520)
        self.setMinimumSize(560, 360)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)
        head = QHBoxLayout()
        title = QLabel("Журнал")
        title.setObjectName("cardTitle")
        head.addWidget(title)
        head.addStretch(1)
        self.clear_btn = QPushButton("Очистить")
        self.clear_btn.setObjectName("link")
        self.clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        head.addWidget(self.clear_btn)
        layout.addLayout(head)
        hint = QLabel("События всех камер и FTP с указанием имени камеры.")
        hint.setObjectName("sectionHint")
        layout.addWidget(hint)
        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("log")
        self.log_view.setReadOnly(True)
        self.log_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.log_view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        layout.addWidget(self.log_view, 1)
        self.clear_btn.clicked.connect(lambda: self.clear_requested.emit())

    def set_lines(self, lines: list[str]) -> None:
        self.log_view.setPlainText("\n".join(lines))
        scrollbar = self.log_view.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def append_line(self, line: str) -> None:
        self.log_view.appendPlainText(line)
        scrollbar = self.log_view.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def clear_view(self) -> None:
        self.log_view.clear()


class CameraFullscreenWindow(QDialog):
    """Полноэкранный просмотр одной камеры; выход — Esc или двойной щелчок."""

    closed = Signal()

    def __init__(self, controller: CameraController, parent=None) -> None:
        super().__init__(parent)
        self.controller = controller
        self._last_preview_state: str | None = None
        self.setWindowTitle(f"{controller.cfg.name} — во весь экран")
        self.setStyleSheet("QDialog { background: #000000; }")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.video = VideoWidget()
        layout.addWidget(self.video, 1)
        footer = QHBoxLayout()
        footer.setContentsMargins(12, 6, 12, 8)
        self.name_label = QLabel(controller.cfg.name)
        self.name_label.setObjectName("cameraName")
        footer.addWidget(self.name_label)
        footer.addStretch(1)
        hint = QLabel("Esc или двойной щелчок — выйти")
        hint.setObjectName("muted")
        footer.addWidget(hint)
        layout.addLayout(footer)

        self.video.double_clicked.connect(self.close)
        self._f11_shortcut = QShortcut(QKeySequence("F11"), self, activated=self.close)
        controller.frame_ready.connect(self._on_frame)
        controller.state_changed.connect(self.refresh)
        self.refresh()

    def _on_frame(self, image) -> None:
        self.video.set_image(image)

    def refresh(self) -> None:
        c = self.controller
        self.setWindowTitle(f"{c.cfg.name} — во весь экран")
        self.name_label.setText(c.cfg.name)
        state = c.preview_state
        if state in ("idle", "paused") and self._last_preview_state != state:
            self.video.set_image(None)
        self._last_preview_state = state
        self.video.set_live(state == "live")
        if state == "connecting":
            self.video.set_overlay("connecting")
        elif state == "reconnecting":
            self.video.set_overlay("reconnecting")
        else:
            self.video.set_overlay("")
        self.video.set_placeholder(c.placeholder_title, c.placeholder_hint)
        recording = c.record_button_recording
        self.video.set_recording(recording, c.recorder.elapsed if recording else None)
        self.video.set_motion(c.motion_active)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            event.accept()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802
        self.closed.emit()
        super().closeEvent(event)
