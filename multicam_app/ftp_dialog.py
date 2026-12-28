"""Отдельная страница настроек FTP-сервера для отправки видео по движению."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .camera_controller import REC_STATUS_COLORS
from .config import (
    DEFAULT_FTP_PORT,
    DEFAULT_FTP_TIMEOUT_SEC,
    MAX_FTP_TIMEOUT_SEC,
    MIN_FTP_TIMEOUT_SEC,
    FtpConfig,
    normalize_ftp,
    normalize_remote_dir,
)
from .ftp_queue import FtpTestWorker, FtpUploadManager


def _field(label_text: str, widget: QWidget) -> QWidget:
    box = QWidget()
    layout = QVBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(2)
    label = QLabel(label_text)
    label.setObjectName("fieldLabel")
    layout.addWidget(label)
    layout.addWidget(widget)
    return box


class FtpSettingsDialog(QDialog):
    """Редактирует FTP-сервер и показывает состояние очереди загрузок."""

    def __init__(self, config: FtpConfig, manager: FtpUploadManager | None = None, parent=None) -> None:
        super().__init__(parent)
        self.config = normalize_ftp(config)
        self.manager = manager
        self._result: FtpConfig | None = None
        self._test_worker: FtpTestWorker | None = None

        self.setWindowTitle("Настройки FTP")
        self.resize(660, 610)
        self.setMinimumSize(600, 560)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        title = QLabel("Отправка видео на FTP")
        title.setObjectName("cardTitle")
        root.addWidget(title)
        hint = QLabel(
            "На FTP отправляются только отрывки, записанные автоматически по датчику движения. "
            "Ручная и непрерывная запись остаются в локальной папке. Файлы уходят в фоне, "
            "по одному, в порядке появления; при ошибке сети загрузка пропускается с записью в журнал."
        )
        hint.setObjectName("sectionHint")
        hint.setWordWrap(True)
        root.addWidget(hint)

        self.enabled_check = QCheckBox("Включить отправку видео по движению на FTP")
        self.enabled_check.setToolTip("Пока галочка снята, новые отрывки на FTP не отправляются")
        root.addWidget(self.enabled_check)

        self.host_edit = QLineEdit()
        self.host_edit.setPlaceholderText("ftp.example.ru или 192.168.1.50")
        self.port_spin = QSpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(DEFAULT_FTP_PORT)
        self.port_spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.user_edit = QLineEdit()
        self.user_edit.setPlaceholderText("Логин FTP")
        self.pass_edit = QLineEdit()
        self.pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.pass_edit.setPlaceholderText("Пароль FTP")
        self.remote_dir_edit = QLineEdit()
        self.remember_check = QCheckBox("Запомнить пароль FTP")
        self.remember_check.setToolTip("Если снять галочку, пароль не будет сохраняться в файле настроек")

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        grid.addWidget(_field("Адрес FTP-сервера", self.host_edit), 0, 0, 1, 3)
        grid.addWidget(_field("Порт", self.port_spin), 1, 0)
        grid.addWidget(_field("Логин", self.user_edit), 1, 1, 1, 2)
        grid.addWidget(_field("Пароль", self.pass_edit), 2, 0, 1, 2)
        grid.addWidget(_field("Удалённая папка", self.remote_dir_edit), 2, 2)
        self.remote_dir_edit.setPlaceholderText("/video")
        self.remote_dir_edit.setToolTip("Каталог на FTP; недостающие папки создаются при загрузке")
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(2, 1)
        root.addLayout(grid)

        options = QHBoxLayout()
        options.setSpacing(14)
        options.addWidget(self.remember_check)
        self.tls_check = QCheckBox("FTPS (TLS)")
        self.tls_check.setToolTip("Защищённое соединение FTP over explicit TLS")
        options.addWidget(self.tls_check)
        self.passive_check = QCheckBox("Пассивный режим")
        self.passive_check.setToolTip("Обычно включён; снимите, если FTP-сервер требует активный режим")
        options.addWidget(self.passive_check)
        options.addStretch(1)
        root.addLayout(options)

        timeout_row = QHBoxLayout()
        self.timeout_spin = QSpinBox()
        self.timeout_spin.setRange(MIN_FTP_TIMEOUT_SEC, MAX_FTP_TIMEOUT_SEC)
        self.timeout_spin.setValue(DEFAULT_FTP_TIMEOUT_SEC)
        self.timeout_spin.setSuffix(" с")
        self.timeout_spin.setFixedWidth(120)
        self.timeout_spin.setToolTip("Таймаут подключения и операций FTP")
        timeout_row.addWidget(_field("Таймаут", self.timeout_spin))
        timeout_row.addStretch(1)
        root.addLayout(timeout_row)

        test_row = QHBoxLayout()
        test_row.setSpacing(8)
        self.test_btn = QPushButton("Проверить подключение")
        self.test_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        test_row.addWidget(self.test_btn)
        test_row.addStretch(1)
        root.addLayout(test_row)
        self.test_status_label = QLabel("")
        self.test_status_label.setWordWrap(True)
        self.test_status_label.setMinimumHeight(38)
        root.addWidget(self.test_status_label)

        queue_box = QHBoxLayout()
        queue_title = QLabel("Очередь отправки:")
        queue_title.setObjectName("fieldLabel")
        queue_box.addWidget(queue_title)
        self.queue_label = QLabel("")
        self.queue_label.setObjectName("muted")
        self.queue_label.setWordWrap(True)
        queue_box.addWidget(self.queue_label, 1)
        root.addLayout(queue_box)
        root.addStretch(1)

        bottom = QHBoxLayout()
        bottom.addStretch(1)
        self.cancel_btn = QPushButton("Отмена")
        self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        bottom.addWidget(self.cancel_btn)
        self.save_btn = QPushButton("Сохранить")
        self.save_btn.setObjectName("primary")
        self.save_btn.setDefault(True)
        self.save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        bottom.addWidget(self.save_btn)
        root.addLayout(bottom)

        self.cancel_btn.clicked.connect(self.reject)
        self.save_btn.clicked.connect(self._on_save_clicked)
        self.test_btn.clicked.connect(self._on_test_clicked)
        if self.manager is not None:
            self.manager.status_changed.connect(self._update_queue_label)
        self._load_from(self.config)
        self._update_queue_label()

    def _load_from(self, cfg: FtpConfig) -> None:
        self.enabled_check.setChecked(cfg.enabled)
        self.host_edit.setText(cfg.host)
        self.port_spin.setValue(int(cfg.port))
        self.user_edit.setText(cfg.username)
        self.pass_edit.setText(cfg.password)
        self.remember_check.setChecked(cfg.remember_password)
        self.tls_check.setChecked(cfg.use_tls)
        self.passive_check.setChecked(cfg.passive)
        self.remote_dir_edit.setText(cfg.remote_dir)
        self.timeout_spin.setValue(int(cfg.timeout_sec))

    def _collect(self) -> FtpConfig:
        remember = bool(self.remember_check.isChecked())
        return normalize_ftp(
            FtpConfig(
                enabled=bool(self.enabled_check.isChecked()),
                host=self.host_edit.text().strip(),
                port=int(self.port_spin.value()),
                username=self.user_edit.text().strip(),
                # Пароль остаётся в памяти до конца сеанса, даже если его не сохранять на диск.
                password=self.pass_edit.text(),
                remember_password=remember,
                use_tls=bool(self.tls_check.isChecked()),
                passive=bool(self.passive_check.isChecked()),
                remote_dir=normalize_remote_dir(self.remote_dir_edit.text()),
                timeout_sec=int(self.timeout_spin.value()),
            )
        )

    def result_config(self) -> FtpConfig | None:
        return self._result

    def _set_test_status(self, text: str, kind: str = "muted") -> None:
        color = REC_STATUS_COLORS.get(kind, REC_STATUS_COLORS["muted"])
        self.test_status_label.setText(text)
        self.test_status_label.setStyleSheet(f"color: {color}; font-size: 8.5pt;")

    def _update_queue_label(self) -> None:
        if self.manager is None:
            self.queue_label.setText("Очередь: 0 · отправлено: 0 · ошибок: 0")
        else:
            self.queue_label.setText(self.manager.status_text)

    def _on_test_clicked(self) -> None:
        if self._test_worker is not None:
            return
        cfg = self._collect()
        if not cfg.host:
            self._set_test_status("Укажите адрес FTP-сервера", "error")
            self.host_edit.setFocus()
            return
        self._set_test_status("Проверка подключения…", "info")
        self.test_btn.setEnabled(False)
        self.test_btn.setText("Проверка…")
        worker = FtpTestWorker(cfg, parent=self)
        worker.result.connect(self._on_test_result)
        worker.finished.connect(self._on_test_finished)
        self._test_worker = worker
        worker.start()

    def _on_test_result(self, ok: bool, message: str) -> None:
        if self.sender() is not self._test_worker:
            return
        self._set_test_status(message, "ok" if ok else "error")

    def _on_test_finished(self) -> None:
        worker = self.sender()
        if worker is self._test_worker:
            self._test_worker = None
            worker.deleteLater()
            self.test_btn.setEnabled(True)
            self.test_btn.setText("Проверить подключение")

    def _stop_test(self) -> None:
        worker = self._test_worker
        self._test_worker = None
        if worker is not None:
            if not worker.wait(1500):
                worker.terminate()
                worker.wait(1000)
            worker.deleteLater()
        self.test_btn.setEnabled(True)
        self.test_btn.setText("Проверить подключение")

    def _on_save_clicked(self) -> None:
        cfg = self._collect()
        if cfg.enabled and not cfg.host:
            QMessageBox.warning(
                self,
                "Проверьте FTP",
                "Укажите адрес FTP-сервера или снимите галочку отправки.",
            )
            self.host_edit.setFocus()
            return
        self._result = cfg
        self.accept()

    def done(self, result: int) -> None:  # noqa: D401
        self._stop_test()
        if self.manager is not None:
            try:
                self.manager.status_changed.disconnect(self._update_queue_label)
            except (TypeError, RuntimeError):
                pass
        super().done(result)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._stop_test()
        super().closeEvent(event)
