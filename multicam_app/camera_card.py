"""Компактная карточка камеры для главной страницы."""
from __future__ import annotations

from PySide6.QtCore import Qt, QSignalBlocker, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
)

from .camera_controller import CameraController, REC_STATUS_COLORS
from .theme import repolish
from .widgets import VideoWidget


class CameraCard(QFrame):
    """Превью и минимальный набор действий одной камеры."""

    settings_requested = Signal()
    fullscreen_requested = Signal()

    def __init__(self, controller: CameraController, parent=None) -> None:
        super().__init__(parent)
        self.controller = controller
        self._last_preview_state: str | None = None
        self.setObjectName("cameraCard")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.name_label = QLabel(controller.cfg.name)
        self.name_label.setObjectName("cameraName")
        self.name_label.setToolTip("Название камеры")
        self.name_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        top.addWidget(self.name_label, 1)
        self.badge = QLabel("НЕ ПОДКЛЮЧЕНО")
        self.badge.setObjectName("badge")
        self.badge.setProperty("state", "idle")
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        top.addWidget(self.badge, 0)
        layout.addLayout(top)

        self.video = VideoWidget()
        self.video.setFixedHeight(320)
        layout.addWidget(self.video, 0)

        self.info_label = QLabel("Поток не открыт")
        self.info_label.setObjectName("infoLabel")
        layout.addWidget(self.info_label)

        controls = QHBoxLayout()
        controls.setSpacing(6)
        self.connect_btn = QPushButton("Подключиться")
        self.connect_btn.setObjectName("primary")
        self.connect_btn.setProperty("connected", False)
        self.connect_btn.setMinimumHeight(34)
        self.connect_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        controls.addWidget(self.connect_btn, 2)

        self.mode_combo = QComboBox()
        self.mode_combo.addItem("Непрерывно", "continuous")
        self.mode_combo.addItem("По движению", "motion")
        self.mode_combo.setMinimumHeight(34)
        self.mode_combo.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mode_combo.setToolTip(
            "Режим записи этой камеры:\n"
            "• Непрерывно — запись по кнопке «Начать запись»;\n"
            "• По движению — автозапуск при движении в кадре и остановка после паузы."
        )
        controls.addWidget(self.mode_combo, 2)

        self.record_btn = QPushButton("●  Начать запись")
        self.record_btn.setObjectName("recordSmall")
        self.record_btn.setProperty("recording", False)
        self.record_btn.setMinimumHeight(34)
        self.record_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.record_btn.setEnabled(False)
        controls.addWidget(self.record_btn, 3)

        self.settings_btn = QPushButton("⚙")
        self.settings_btn.setObjectName("flat")
        self.settings_btn.setFixedSize(36, 34)
        self.settings_btn.setToolTip("Настройки камеры: подключение, папка, кодек, движение")
        self.settings_btn.setAccessibleName("Настройки камеры")
        self.settings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        controls.addWidget(self.settings_btn, 0)
        layout.addLayout(controls)

        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName("cameraProgress")
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        layout.addWidget(self.progress_bar)

        time_row = QHBoxLayout()
        time_row.setContentsMargins(1, 0, 1, 0)
        time_row.setSpacing(8)
        self.elapsed_label = QLabel("Прошло: 00:00")
        self.elapsed_label.setObjectName("muted")
        self.remaining_label = QLabel("Отрывки по 01:00")
        self.remaining_label.setObjectName("muted")
        self.open_folder_btn = QPushButton("Папка")
        self.open_folder_btn.setObjectName("link")
        self.open_folder_btn.setToolTip("Открыть папку с видео этой камеры")
        self.open_folder_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        time_row.addWidget(self.elapsed_label)
        time_row.addStretch(1)
        time_row.addWidget(self.remaining_label)
        time_row.addWidget(self.open_folder_btn)
        layout.addLayout(time_row)

        self.rec_status_label = QLabel("Файл ещё не создан")
        self.rec_status_label.setWordWrap(True)
        self.rec_status_label.setMinimumHeight(30)
        self.rec_status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.rec_status_label)

        self.motion_status_label = QLabel("Движение: —")
        self.motion_status_label.setObjectName("muted")
        self.motion_status_label.setWordWrap(True)
        layout.addWidget(self.motion_status_label)

        self.connect_btn.clicked.connect(controller.toggle_connection)
        self.record_btn.clicked.connect(controller.toggle_record)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        self.settings_btn.clicked.connect(lambda: self.settings_requested.emit())
        self.open_folder_btn.clicked.connect(controller.open_folder)
        self.video.double_clicked.connect(lambda: self.fullscreen_requested.emit())
        controller.frame_ready.connect(self._on_frame)
        controller.state_changed.connect(self.refresh)

        self.refresh()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        content_width = max(300, self.width() - 24)
        target = max(169, min(380, int(round(content_width * 9 / 16))))
        if self.video.height() != target:
            self.video.setFixedHeight(target)

    def _on_mode_changed(self, _index: int) -> None:
        mode = self.mode_combo.currentData()
        if mode is not None:
            self.controller.set_record_mode(str(mode))

    def _on_frame(self, image) -> None:
        self.video.set_image(image)

    def refresh(self) -> None:
        """Переносит текущее состояние контроллера в виджеты карточки."""
        controller = self.controller
        cfg = controller.cfg
        self.name_label.setText(cfg.name)
        if cfg.manual_url:
            self.name_label.setToolTip("Ручной RTSP-адрес")
        else:
            self.name_label.setToolTip(f"{cfg.host} · канал {cfg.channel} · поток {cfg.stream + 1}")

        self.badge.setText(controller.badge_text)
        self.badge.setProperty("state", controller.badge_state)
        repolish(self.badge)

        state = controller.preview_state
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
        self.video.set_placeholder(controller.placeholder_title, controller.placeholder_hint)
        recording = controller.record_button_recording
        self.video.set_recording(recording, controller.recorder.elapsed if recording else None)
        self.video.set_motion(controller.motion_active)
        self.info_label.setText(controller.info_text)

        self.connect_btn.setText(controller.connect_button_text)
        self.connect_btn.setProperty("connected", controller.connect_button_connected)
        self.connect_btn.setEnabled(controller.connect_button_enabled)
        repolish(self.connect_btn)

        self.record_btn.setText(controller.record_button_text)
        self.record_btn.setProperty("recording", controller.record_button_recording)
        self.record_btn.setEnabled(controller.record_button_enabled)
        self.record_btn.setToolTip(controller.record_button_tooltip)
        repolish(self.record_btn)

        self.mode_combo.setEnabled(controller.mode_button_enabled)
        blocker = QSignalBlocker(self.mode_combo)
        index = self.mode_combo.findData(cfg.record_mode)
        self.mode_combo.setCurrentIndex(index if index >= 0 else 0)
        del blocker

        self.settings_btn.setEnabled(controller.settings_enabled)
        self.progress_bar.setValue(controller.progress_value)
        self.elapsed_label.setText(controller.elapsed_text)
        self.remaining_label.setText(controller.remaining_text)
        self.open_folder_btn.setEnabled(controller.open_folder_enabled)

        self.rec_status_label.setText(controller.rec_status_text)
        rec_color = REC_STATUS_COLORS.get(controller.rec_status_kind, REC_STATUS_COLORS["muted"])
        self.rec_status_label.setStyleSheet(f"color: {rec_color}; font-size: 8.5pt;")
        self.motion_status_label.setText(controller.motion_status_text)
        motion_color = REC_STATUS_COLORS.get(controller.motion_status_kind, REC_STATUS_COLORS["muted"])
        self.motion_status_label.setStyleSheet(f"color: {motion_color}; font-size: 8.5pt;")
