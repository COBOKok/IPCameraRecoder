"""Главное окно MultiCamRecorder: компактная сетка камер и общие окна."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from . import __version__
from .aux_windows import CameraFullscreenWindow, LogDialog
from .camera_card import CameraCard
from .camera_controller import CameraController
from .camera_dialog import CameraSettingsDialog
from .config import (
    AppConfig,
    CameraConfig,
    find_ffmpeg,
    load_config,
    make_camera,
    normalize_camera,
    normalize_ftp,
    resource_path,
    save_config,
)
from .ftp_client import make_remote_name
from .ftp_dialog import FtpSettingsDialog
from .ftp_queue import FtpUploadManager

MAX_LOG_LINES = 5000


class MainWindow(QMainWindow):
    """Оркестратор нескольких независимых камер, журнала и FTP-очереди."""

    def __init__(
        self,
        config: AppConfig | None = None,
        config_path: Path | None = None,
        ffmpeg: str | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.cfg = config or load_config(config_path)
        self.cfg.cameras = [
            normalize_camera(camera, index) for index, camera in enumerate(self.cfg.cameras, 1)
        ]
        self.cfg.ftp = normalize_ftp(self.cfg.ftp)
        self._config_path = config_path
        self.ffmpeg = ffmpeg if ffmpeg is not None else find_ffmpeg()

        self._controllers: dict[str, CameraController] = {}
        self._cards: dict[str, CameraCard] = {}
        self._camera_ids: list[str] = []
        self._log_lines: list[str] = []
        self._log_dialog: LogDialog | None = None
        self._fullscreen: CameraFullscreenWindow | None = None
        self._fullscreen_camera_id: str | None = None
        self._stretch_row: int | None = None
        self._closing = False

        self._ftp_manager = FtpUploadManager(self)

        self.setWindowTitle("Мультикамера — просмотр и запись")
        icon_path = resource_path("assets/icon.ico")
        if icon_path.is_file():
            self.setWindowIcon(QIcon(str(icon_path)))
        self.resize(1360, 900)
        self.setMinimumSize(1080, 680)

        self._build_ui()
        self._ftp_manager.log.connect(self._on_ftp_log)
        self._ftp_manager.status_changed.connect(self._on_ftp_status_changed)
        for camera in self.cfg.cameras:
            self._register_camera(camera)
        self._reflow_grid()
        self._update_summary()
        self._on_ftp_status_changed()
        self._center_on_screen()

        ffmpeg_text = (
            f"ffmpeg: {Path(self.ffmpeg).name} (готов)"
            if self.ffmpeg
            else "ffmpeg НЕ НАЙДЕН — запись и поиск потоков недоступны"
        )
        self._log(
            f"MultiCamRecorder {__version__} запущен. Камер: {len(self._camera_ids)}. {ffmpeg_text}"
        )
        if not self.ffmpeg:
            self._log("ffmpeg.exe не найден — запись и поиск потоков недоступны.")

    # =====================================================================
    # Построение интерфейса
    # =====================================================================
    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(14, 12, 14, 12)
        root_layout.setSpacing(10)

        self.header_widget = QWidget()
        header = QHBoxLayout(self.header_widget)
        header.setContentsMargins(2, 0, 2, 0)
        header.setSpacing(8)
        titles = QVBoxLayout()
        titles.setSpacing(1)
        title = QLabel("Мультикамера")
        title.setObjectName("appTitle")
        subtitle = QLabel("Несколько IP-камер: просмотр, запись и отправка по движению")
        subtitle.setObjectName("appSubtitle")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        header.addLayout(titles)
        header.addStretch(1)

        self.summary_label = QLabel("")
        self.summary_label.setObjectName("summary")
        header.addWidget(self.summary_label)

        self.ftp_btn = QPushButton("FTP")
        self.ftp_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ftp_btn.setToolTip("Настройки FTP-сервера и очередь отправки видео по движению")
        header.addWidget(self.ftp_btn)

        self.log_btn = QPushButton("Журнал")
        self.log_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.log_btn.setToolTip("Открыть журнал всех камер и FTP в отдельном окне")
        header.addWidget(self.log_btn)

        self.add_btn = QPushButton("＋ Камера")
        self.add_btn.setObjectName("primary")
        self.add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_btn.setToolTip("Добавить ещё одну камеру")
        self.add_btn.setMinimumHeight(34)
        header.addWidget(self.add_btn)
        root_layout.addWidget(self.header_widget)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.grid_host = QWidget()
        self.grid = QGridLayout(self.grid_host)
        self.grid.setContentsMargins(0, 0, 4, 0)
        self.grid.setHorizontalSpacing(12)
        self.grid.setVerticalSpacing(12)
        self.grid.setColumnStretch(0, 1)
        self.grid.setColumnStretch(1, 1)
        self.grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll.setWidget(self.grid_host)
        root_layout.addWidget(self.scroll, 1)

        self._empty_widget = self._build_empty_state()
        self.add_btn.clicked.connect(self._on_add_camera)
        self.ftp_btn.clicked.connect(self._on_ftp_settings)
        self.log_btn.clicked.connect(self._on_show_log)
        self._f11_shortcut = QShortcut(QKeySequence("F11"), self, activated=self._on_f11)

    def _build_empty_state(self) -> QFrame:
        frame = QFrame()
        frame.setObjectName("emptyState")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(24, 48, 24, 48)
        layout.setSpacing(10)
        title = QLabel("Камер пока нет")
        title.setObjectName("cardTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)
        hint = QLabel("Добавьте первую камеру: параметры подключения и записи задаются в её настройках.")
        hint.setObjectName("sectionHint")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setWordWrap(True)
        layout.addWidget(hint)
        button = QPushButton("Добавить камеру")
        button.setObjectName("primary")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(self._on_add_camera)
        layout.addWidget(button, 0, Qt.AlignmentFlag.AlignHCenter)
        return frame

    # =====================================================================
    # Камеры и сетка
    # =====================================================================
    def _register_camera(self, camera: CameraConfig) -> CameraController:
        camera = normalize_camera(camera)
        if camera.id in self._controllers:
            # Дубликат id в переданном вручную конфиге — не теряем камеру.
            from .config import new_camera_id

            camera.id = new_camera_id()
        controller = CameraController(camera, self.ffmpeg, self)
        card = CameraCard(controller, self.grid_host)
        cid = camera.id
        self._controllers[cid] = controller
        self._cards[cid] = card
        self._camera_ids.append(cid)

        controller.state_changed.connect(self._on_camera_state_changed)
        controller.config_changed.connect(lambda cid=cid: self._on_camera_config_changed(cid))
        controller.log.connect(lambda message, cid=cid: self._on_camera_log(cid, message))
        controller.segment_saved.connect(
            lambda info, motion, cid=cid: self._on_segment_saved(cid, info, motion)
        )
        card.settings_requested.connect(lambda cid=cid: self._edit_camera(cid))
        card.fullscreen_requested.connect(lambda cid=cid: self._open_fullscreen(cid))
        return controller

    def _reflow_grid(self) -> None:
        for card in self._cards.values():
            self.grid.removeWidget(card)
        self.grid.removeWidget(self._empty_widget)
        if self._stretch_row is not None:
            self.grid.setRowStretch(self._stretch_row, 0)
            self._stretch_row = None
        if not self._camera_ids:
            self.grid.addWidget(self._empty_widget, 0, 0, 1, 2)
            self._empty_widget.setVisible(True)
            self._stretch_row = 1
            self.grid.setRowStretch(1, 1)
            return
        self._empty_widget.setVisible(False)
        if len(self._camera_ids) == 1:
            self.grid.addWidget(self._cards[self._camera_ids[0]], 0, 0, 1, 2)
            self._stretch_row = 1
            self.grid.setRowStretch(1, 1)
            return
        for index, cid in enumerate(self._camera_ids):
            self.grid.addWidget(self._cards[cid], index // 2, index % 2)
        self._stretch_row = (len(self._camera_ids) + 1) // 2
        self.grid.setRowStretch(self._stretch_row, 1)

    def controller_for(self, camera_id: str) -> CameraController | None:
        return self._controllers.get(camera_id)

    def card_for(self, camera_id: str) -> CameraCard | None:
        return self._cards.get(camera_id)

    # =====================================================================
    # Сигналы камер
    # =====================================================================
    def _on_camera_state_changed(self) -> None:
        self._update_summary()

    def _on_camera_config_changed(self, cid: str) -> None:
        card = self._cards.get(cid)
        if card is not None:
            card.refresh()
        self._update_summary()
        self._save_settings()

    def _on_camera_log(self, cid: str, message: str) -> None:
        controller = self._controllers.get(cid)
        name = controller.cfg.name if controller is not None else "Камера"
        self._log(f"[{name}] {message}")

    def _update_summary(self) -> None:
        total = len(self._controllers)
        if total == 0:
            self.summary_label.setText("Камер пока нет")
            return
        live = sum(1 for c in self._controllers.values() if c.preview_state == "live")
        recording = sum(
            1
            for c in self._controllers.values()
            if c.rec_ui_state in ("starting", "recording", "reconnecting")
        )
        motion = sum(1 for c in self._controllers.values() if c.is_motion_mode)
        text = f"Камер: {total} · в эфире: {live} · запись: {recording}"
        if motion:
            text += f" · по движению: {motion}"
        self.summary_label.setText(text)

    def _on_segment_saved(self, cid: str, info: dict, motion_session: bool) -> None:
        """Ставит в FTP-очередь только отрывки автозаписи по движению."""
        if not motion_session or self._closing:
            return
        ftp = self.cfg.ftp
        if not ftp.enabled:
            return
        controller = self._controllers.get(cid)
        path = Path(str(info.get("path") or ""))
        if controller is None or not str(path):
            return
        if not ftp.host:
            self._log(f"[FTP] Не указан адрес сервера — {path.name} не отправлен.")
            return
        remote_name = make_remote_name(controller.cfg.name, path)
        self._ftp_manager.enqueue(path, remote_name, ftp)

    # =====================================================================
    # Добавление/редактирование/удаление камер
    # =====================================================================
    def _on_add_camera(self) -> None:
        names = {c.cfg.name for c in self._controllers.values()}
        index = 1
        while f"Камера {index}" in names:
            index += 1
        new_camera = make_camera(index)
        dialog = CameraSettingsDialog(
            new_camera,
            self.ffmpeg,
            allow_delete=False,
            connection_enabled=True,
            recording_enabled=True,
            parent=self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        result = dialog.result_config()
        if result is None:
            return
        self._register_camera(result)
        self._reflow_grid()
        self._update_summary()
        self._save_settings()
        self._log(f"[{result.name}] Камера добавлена.")

    def _edit_camera(self, cid: str) -> None:
        controller = self._controllers.get(cid)
        if controller is None:
            return
        if controller.rec_ui_state != "idle":
            QMessageBox.information(
                self,
                "Идёт запись",
                "Остановите запись этой камеры, чтобы изменить её настройки.",
            )
            return
        dialog = CameraSettingsDialog(
            controller.cfg,
            self.ffmpeg,
            allow_delete=True,
            connection_enabled=controller.connection_editable,
            recording_enabled=controller.recording_editable,
            parent=self,
        )
        dialog.exec()
        if dialog.delete_camera:
            self._delete_camera(cid)
            return
        result = dialog.result_config()
        if result is None:
            return
        if not controller.update_config(result):
            QMessageBox.warning(
                self,
                "Настройки не сохранены",
                "Не удалось применить настройки камеры. Подробности — в журнале.",
            )
            return
        self._save_settings()

    def _delete_camera(self, cid: str) -> None:
        controller = self._controllers.get(cid)
        if controller is None:
            return
        if controller.is_busy:
            QMessageBox.information(
                self, "Идёт запись", "Остановите запись этой камеры перед удалением."
            )
            return
        name = controller.cfg.name
        answer = QMessageBox.question(
            self,
            "Удалить камеру",
            f"Удалить камеру «{name}» из программы?\n\n"
            "Записанные видеофайлы останутся на диске.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if self._fullscreen_camera_id == cid:
            self._close_fullscreen()
        card = self._cards.pop(cid, None)
        controller = self._controllers.pop(cid, None)
        if cid in self._camera_ids:
            self._camera_ids.remove(cid)
        if controller is not None:
            controller.shutdown()
            controller.deleteLater()
        if card is not None:
            self.grid.removeWidget(card)
            card.deleteLater()
        self._reflow_grid()
        self._update_summary()
        self._save_settings()
        self._log(f"[{name}] Камера удалена.")

    # =====================================================================
    # FTP и журнал
    # =====================================================================
    def _on_ftp_log(self, message: str) -> None:
        self._log(f"[FTP] {message}")

    def _on_ftp_status_changed(self) -> None:
        pending = self._ftp_manager.pending_count
        enabled = self.cfg.ftp.enabled
        if pending:
            self.ftp_btn.setText(f"FTP · {pending}")
        elif enabled:
            self.ftp_btn.setText("FTP ●")
        else:
            self.ftp_btn.setText("FTP")
        state = "включена" if enabled else "выключена"
        self.ftp_btn.setToolTip(
            f"Настройки FTP-сервера. Отправка видео по движению: {state}.\n"
            f"Очередь: {pending} · отправлено: {self._ftp_manager.uploaded_count} · "
            f"ошибок: {self._ftp_manager.failed_count}"
        )

    def _on_ftp_settings(self) -> None:
        dialog = FtpSettingsDialog(self.cfg.ftp, self._ftp_manager, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        result = dialog.result_config()
        if result is None:
            return
        self.cfg.ftp = normalize_ftp(result)
        self._save_settings()
        state = "включена" if self.cfg.ftp.enabled else "выключена"
        self._log(
            f"Настройки FTP сохранены: отправка по движению {state}"
            + (f", сервер {self.cfg.ftp.host}:{self.cfg.ftp.port}." if self.cfg.ftp.host else ".")
        )
        self._on_ftp_status_changed()

    def _log(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{stamp}] {message}"
        self._log_lines.append(line)
        if len(self._log_lines) > MAX_LOG_LINES:
            self._log_lines = self._log_lines[-(MAX_LOG_LINES // 2):]
            if self._log_dialog is not None:
                self._log_dialog.set_lines(self._log_lines)
        elif self._log_dialog is not None:
            self._log_dialog.append_line(line)

    def _on_show_log(self) -> None:
        if self._log_dialog is None:
            dialog = LogDialog(self)
            dialog.clear_requested.connect(self._clear_log)
            self._log_dialog = dialog
        self._log_dialog.set_lines(self._log_lines)
        self._log_dialog.show()
        self._log_dialog.raise_()
        self._log_dialog.activateWindow()

    def _clear_log(self) -> None:
        self._log_lines.clear()
        if self._log_dialog is not None:
            self._log_dialog.clear_view()

    # =====================================================================
    # Полноэкранный просмотр
    # =====================================================================
    def _open_fullscreen(self, cid: str) -> None:
        controller = self._controllers.get(cid)
        if controller is None:
            return
        if self._fullscreen is not None:
            self._close_fullscreen()
        window = CameraFullscreenWindow(controller, self)
        window.closed.connect(lambda w=window: self._on_fullscreen_closed(w))
        self._fullscreen = window
        self._fullscreen_camera_id = cid
        window.showFullScreen()

    def _on_fullscreen_closed(self, window: CameraFullscreenWindow) -> None:
        if self._fullscreen is window:
            self._fullscreen = None
            self._fullscreen_camera_id = None
        window.deleteLater()

    def _close_fullscreen(self) -> None:
        window = self._fullscreen
        if window is not None:
            window.close()

    def _on_f11(self) -> None:
        if self._fullscreen is not None:
            self._close_fullscreen()
            return
        for cid in self._camera_ids:
            controller = self._controllers.get(cid)
            if controller is not None and controller.preview_state == "live":
                self._open_fullscreen(cid)
                return

    # =====================================================================
    # Настройки и закрытие
    # =====================================================================
    def _save_settings(self) -> None:
        self.cfg.cameras = [
            self._controllers[cid].cfg for cid in self._camera_ids if cid in self._controllers
        ]
        save_config(self.cfg, self._config_path)

    def _center_on_screen(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        if geo.width() > 0 and geo.height() > 0:
            target_w = max(1080, min(1440, geo.width() - 24))
            target_h = max(680, min(940, geo.height() - 12))
            self.resize(target_w, target_h)
        frame = self.frameGeometry()
        frame.moveCenter(geo.center())
        self.move(frame.topLeft())

    def closeEvent(self, event) -> None:  # noqa: N802
        busy = [
            cid
            for cid in self._camera_ids
            if cid in self._controllers
            and (self._controllers[cid].recorder.is_busy or self._controllers[cid].rec_ui_state != "idle")
        ]
        if busy:
            names = ", ".join(self._controllers[cid].cfg.name for cid in busy)
            answer = QMessageBox.question(
                self,
                "Идёт запись",
                f"Идёт запись на камерах: {names}.\nОстановить запись и выйти из программы?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self._closing = True
            for controller in self._controllers.values():
                controller.prepare_shutdown()
            for cid in busy:
                controller = self._controllers.get(cid)
                if controller is not None and controller.is_busy:
                    controller.recorder.stop_and_wait(8000)
        self._closing = True
        for controller in self._controllers.values():
            controller.prepare_shutdown()
        self._save_settings()
        if self._fullscreen is not None:
            self._close_fullscreen()
        if self._log_dialog is not None:
            self._log_dialog.close()
        for controller in list(self._controllers.values()):
            controller.shutdown()
        self._ftp_manager.shutdown()
        event.accept()
