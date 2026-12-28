"""Диалог настроек одной камеры: подключение и параметры записи."""
from __future__ import annotations

import shutil
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSlider,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .camera_controller import REC_STATUS_COLORS
from .config import (
    DEFAULT_RECORD_MODE,
    DEFAULT_VIDEO_CODEC,
    DEFAULT_VIDEO_QUALITY,
    MAX_DURATION_MIN,
    MAX_MOTION_HOLD_SEC,
    MAX_MOTION_SENSITIVITY,
    MIN_DURATION_MIN,
    MIN_MOTION_HOLD_SEC,
    MIN_MOTION_SENSITIVITY,
    CameraConfig,
    default_video_dir,
    normalize_camera,
)
from .detector import DetectWorker
from .motion import area_threshold_percent, clamp_sensitivity
from .rtsp import Candidate, build_xiongmai_url, candidate_urls, mask_url
from .util import format_size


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


class CameraSettingsDialog(QDialog):
    """Редактирует одну камеру; удаление подтверждает главное окно."""

    def __init__(
        self,
        camera: CameraConfig,
        ffmpeg: str | None,
        *,
        allow_delete: bool = True,
        connection_enabled: bool = True,
        recording_enabled: bool = True,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.camera = normalize_camera(camera)
        self.ffmpeg = ffmpeg
        self.connection_enabled = bool(connection_enabled)
        self.recording_enabled = bool(recording_enabled)
        self.delete_camera = False
        self._detect: DetectWorker | None = None
        self._result: CameraConfig | None = None
        self._loading = True

        self.setWindowTitle("Настройки камеры")
        self.resize(760, 650)
        self.setMinimumSize(680, 580)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        title = QLabel("Настройки камеры")
        title.setObjectName("cardTitle")
        root.addWidget(title)
        hint = QLabel(
            "Подключение и папка сохраняются отдельно для каждой камеры. "
            "Режим «По движению» включает автозапись этой камеры."
        )
        hint.setObjectName("sectionHint")
        hint.setWordWrap(True)
        root.addWidget(hint)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_connection_tab(), "Подключение")
        self.tabs.addTab(self._build_recording_tab(), "Запись и движение")
        root.addWidget(self.tabs, 1)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self.delete_btn = QPushButton("Удалить камеру")
        self.delete_btn.setObjectName("danger")
        self.delete_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.delete_btn.setVisible(bool(allow_delete))
        bottom.addWidget(self.delete_btn)
        bottom.addStretch(1)
        self.cancel_btn = QPushButton("Отмена")
        self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        bottom.addWidget(self.cancel_btn)
        self.save_btn = QPushButton("Сохранить")
        self.save_btn.setObjectName("primary")
        self.save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_btn.setDefault(True)
        bottom.addWidget(self.save_btn)
        root.addLayout(bottom)

        self.delete_btn.clicked.connect(self._on_delete_clicked)
        self.cancel_btn.clicked.connect(self.reject)
        self.save_btn.clicked.connect(self._on_save_clicked)

        self._load_from(self.camera)
        self._loading = False
        self._set_connection_enabled(self.connection_enabled)
        self._update_recording_enabled()
        self._update_detect_button()

    # =====================================================================
    # Построение вкладок
    # =====================================================================
    def _build_connection_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(9)

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Например, «Вход» или «Двор»")
        self.name_edit.setMaxLength(80)
        layout.addWidget(_field("Название камеры", self.name_edit))

        self.connection_lock_label = QLabel(
            "Камера открыта: параметры подключения можно изменить после нажатия «Отключиться»."
        )
        self.connection_lock_label.setObjectName("sectionHint")
        self.connection_lock_label.setWordWrap(True)
        self.connection_lock_label.setStyleSheet("color: #fbbf24; font-size: 8.5pt;")
        layout.addWidget(self.connection_lock_label)

        self.host_edit = QLineEdit()
        self.host_edit.setPlaceholderText("192.168.1.196")
        self.port_spin = QSpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.channel_spin = QSpinBox()
        self.channel_spin.setRange(1, 64)
        self.channel_spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.stream_combo = QComboBox()
        self.stream_combo.addItem("Основной (HD)", 0)
        self.stream_combo.addItem("Дополнительный", 1)
        self.user_edit = QLineEdit()
        self.pass_edit = QLineEdit()
        self.pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.pass_edit.setPlaceholderText("пусто")

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        grid.addWidget(_field("IP-адрес", self.host_edit), 0, 0)
        grid.addWidget(_field("Порт RTSP", self.port_spin), 0, 1)
        grid.addWidget(_field("Канал", self.channel_spin), 1, 0)
        grid.addWidget(_field("Поток", self.stream_combo), 1, 1)
        grid.addWidget(_field("Логин", self.user_edit), 2, 0)
        grid.addWidget(_field("Пароль", self.pass_edit), 2, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)

        self.remember_check = QCheckBox("Запомнить пароль")
        self.remember_check.setToolTip("Если снять галочку, пароль не будет сохраняться в файле настроек")
        layout.addWidget(self.remember_check)

        self.manual_check = QCheckBox("Указать RTSP-адрес вручную")
        self.manual_check.setToolTip("Для типовых камер адрес формируется автоматически (Xiongmai / NETIP RTSP)")
        layout.addWidget(self.manual_check)

        self.url_edit = QLineEdit()
        self.url_edit.setObjectName("urlEdit")
        self.url_edit.setMaxLength(1024)
        layout.addWidget(self.url_edit)

        detect_row = QHBoxLayout()
        detect_row.setSpacing(8)
        self.detect_btn = QPushButton("Найти поток")
        self.detect_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.detect_btn.setToolTip(
            "Проверить типовые RTSP-адреса (Xiongmai/NETIP, Hikvision, Dahua, ONVIF). "
            "Поиск идёт в фоне и проверяет адреса по очереди."
        )
        detect_row.addWidget(self.detect_btn)
        detect_row.addStretch(1)
        layout.addLayout(detect_row)

        self.detect_status_label = QLabel("")
        self.detect_status_label.setObjectName("muted")
        self.detect_status_label.setWordWrap(True)
        self.detect_status_label.setMinimumHeight(24)
        layout.addWidget(self.detect_status_label)
        layout.addStretch(1)

        self.name_edit.textChanged.connect(self._on_name_changed)
        for widget in (self.host_edit, self.user_edit, self.pass_edit):
            widget.textChanged.connect(self._on_fields_changed)
        self.port_spin.valueChanged.connect(self._on_fields_changed)
        self.channel_spin.valueChanged.connect(self._on_fields_changed)
        self.stream_combo.currentIndexChanged.connect(self._on_fields_changed)
        self.manual_check.toggled.connect(self._on_manual_toggled)
        self.detect_btn.clicked.connect(self._on_detect_clicked)
        return tab

    def _build_recording_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(9)

        self.recording_lock_label = QLabel(
            "Идёт запись: папка, кодек и параметры движения заблокированы до её остановки."
        )
        self.recording_lock_label.setObjectName("sectionHint")
        self.recording_lock_label.setWordWrap(True)
        self.recording_lock_label.setStyleSheet("color: #fbbf24; font-size: 8.5pt;")
        layout.addWidget(self.recording_lock_label)

        self.folder_edit = QLineEdit()
        self.folder_edit.setPlaceholderText("Папка для сохранения видео этой камеры")
        self.browse_btn = QPushButton("Обзор…")
        self.browse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        folder_row = QHBoxLayout()
        folder_row.setSpacing(6)
        folder_row.addWidget(self.folder_edit, 1)
        folder_row.addWidget(self.browse_btn)
        folder_box = QWidget()
        folder_box_layout = QVBoxLayout(folder_box)
        folder_box_layout.setContentsMargins(0, 0, 0, 0)
        folder_box_layout.setSpacing(2)
        folder_label = QLabel("Папка для сохранения")
        folder_label.setObjectName("fieldLabel")
        folder_box_layout.addWidget(folder_label)
        folder_box_layout.addLayout(folder_row)
        layout.addWidget(folder_box)

        self.free_space_label = QLabel("Свободно: —")
        self.free_space_label.setObjectName("muted")
        self.free_space_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        layout.addWidget(self.free_space_label)

        self.duration_spin = QSpinBox()
        self.duration_spin.setRange(MIN_DURATION_MIN, MAX_DURATION_MIN)
        self.duration_spin.setSuffix(" мин")
        self.duration_spin.setFixedWidth(120)
        self.duration_spin.setToolTip(
            "Длина одного отрывка: от 1 до 10 минут.\n"
            "Запись идёт отрывками друг за другом, пока вы её не остановите."
        )
        layout.addWidget(_field("Длительность отрывка", self.duration_spin))

        self.codec_combo = QComboBox()
        self.codec_combo.addItem("Без перекодирования", "copy")
        self.codec_combo.addItem("H.264", "h264")
        self.codec_combo.addItem("H.265 (HEVC)", "h265")
        self.codec_combo.setToolTip(
            "Видеокодек для записи:\n"
            "• Без перекодирования — видео как отдаёт камера, без нагрузки на процессор;\n"
            "• H.264 — файлы меньше, открываются в любом плеере;\n"
            "• H.265 (HEVC) — минимальный размер, нужен HEVC-кодек в Windows."
        )
        self.quality_combo = QComboBox()
        self.quality_combo.addItem("Высокое", "high")
        self.quality_combo.addItem("Среднее", "medium")
        self.quality_combo.addItem("Низкое", "low")
        self.quality_combo.setToolTip(
            "Качество перекодированного видео: чем ниже, тем меньше файл.\n"
            "Для «Без перекодирования» не используется."
        )
        codec_row = QHBoxLayout()
        codec_row.setSpacing(8)
        codec_row.addWidget(_field("Видеокодек", self.codec_combo), 3)
        codec_row.addWidget(_field("Качество", self.quality_combo), 2)
        layout.addLayout(codec_row)

        self.mode_combo = QComboBox()
        self.mode_combo.addItem("Непрерывно", "continuous")
        self.mode_combo.addItem("По движению", "motion")
        self.mode_combo.setToolTip(
            "Режим записи камеры:\n"
            "• Непрерывно — запись идёт по кнопке «Начать запись» до остановки;\n"
            "• По движению — программа сама начинает запись при движении в кадре\n"
            "и останавливает её после заданной паузы."
        )
        self.hold_spin = QSpinBox()
        self.hold_spin.setRange(MIN_MOTION_HOLD_SEC, MAX_MOTION_HOLD_SEC)
        self.hold_spin.setSuffix(" с")
        self.hold_spin.setFixedWidth(112)
        self.hold_spin.setToolTip(
            "Сколько секунд продолжать запись после последнего движения.\n"
            "Если движение возобновится, запись продлится ещё на это время."
        )
        mode_row = QHBoxLayout()
        mode_row.setSpacing(8)
        mode_row.addWidget(_field("Режим записи", self.mode_combo), 3)
        mode_row.addWidget(_field("После движения", self.hold_spin), 2)
        layout.addLayout(mode_row)

        self.sensitivity_slider = QSlider(Qt.Orientation.Horizontal)
        self.sensitivity_slider.setRange(MIN_MOTION_SENSITIVITY, MAX_MOTION_SENSITIVITY)
        self.sensitivity_slider.setSingleStep(1)
        self.sensitivity_slider.setPageStep(10)
        self.sensitivity_slider.setToolTip("Чувствительность детектора движения")
        self.sensitivity_value_label = QLabel("50")
        self.sensitivity_value_label.setObjectName("muted")
        self.sensitivity_value_label.setFixedWidth(30)
        self.sensitivity_value_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        sens_title = QLabel("Чувствительность детектора движения")
        sens_title.setObjectName("fieldLabel")
        sens_head = QHBoxLayout()
        sens_head.setContentsMargins(0, 0, 0, 0)
        sens_head.addWidget(sens_title)
        sens_head.addStretch(1)
        sens_head.addWidget(self.sensitivity_value_label)
        sens_box = QWidget()
        sens_layout = QVBoxLayout(sens_box)
        sens_layout.setContentsMargins(0, 0, 0, 0)
        sens_layout.setSpacing(2)
        sens_layout.addLayout(sens_head)
        sens_layout.addWidget(self.sensitivity_slider)
        layout.addWidget(sens_box)

        hint = QLabel(
            "Автозапись по движению работает только у выбранной камеры. "
            "Детектор включён, пока открыт её предпросмотр."
        )
        hint.setObjectName("sectionHint")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addStretch(1)

        self.folder_edit.textChanged.connect(self._update_free_space)
        self.browse_btn.clicked.connect(self._on_browse_clicked)
        self.codec_combo.currentIndexChanged.connect(self._update_recording_enabled)
        self.mode_combo.currentIndexChanged.connect(self._update_recording_enabled)
        self.sensitivity_slider.valueChanged.connect(self._on_sensitivity_changed)
        return tab

    # =====================================================================
    # Загрузка/сбор настроек
    # =====================================================================
    def _load_from(self, cfg: CameraConfig) -> None:
        self.name_edit.setText(cfg.name)
        self.host_edit.setText(cfg.host)
        self.port_spin.setValue(int(cfg.rtsp_port))
        self.channel_spin.setValue(int(cfg.channel))
        self.stream_combo.setCurrentIndex(0 if cfg.stream == 0 else 1)
        self.user_edit.setText(cfg.username)
        self.pass_edit.setText(cfg.password)
        self.remember_check.setChecked(cfg.remember_password)
        if cfg.manual_url and cfg.url:
            self.manual_check.setChecked(True)
            self.url_edit.setText(cfg.url)
            self.url_edit.setCursorPosition(0)
        else:
            self.manual_check.setChecked(False)
            self._refresh_url_display()
        self.folder_edit.setText(cfg.folder)
        self.folder_edit.setCursorPosition(0)
        self.duration_spin.setValue(int(cfg.duration_min))
        self._set_combo_value(self.codec_combo, cfg.video_codec)
        self._set_combo_value(self.quality_combo, cfg.video_quality)
        self._set_combo_value(self.mode_combo, cfg.record_mode)
        self.hold_spin.setValue(int(cfg.motion_hold_sec))
        self.sensitivity_slider.setValue(clamp_sensitivity(cfg.motion_sensitivity))
        self._on_sensitivity_changed(self.sensitivity_slider.value())
        self._update_free_space()

    @staticmethod
    def _set_combo_value(combo: QComboBox, value: str) -> None:
        index = combo.findData(value)
        combo.setCurrentIndex(index if index >= 0 else 0)

    @staticmethod
    def _combo_value(combo: QComboBox, default: str) -> str:
        data = combo.currentData()
        return str(data) if data is not None else default

    def _codec_value(self) -> str:
        return self._combo_value(self.codec_combo, DEFAULT_VIDEO_CODEC)

    def _quality_value(self) -> str:
        return self._combo_value(self.quality_combo, DEFAULT_VIDEO_QUALITY)

    def _mode_value(self) -> str:
        return self._combo_value(self.mode_combo, DEFAULT_RECORD_MODE)

    def _result_config(self) -> CameraConfig:
        original = self.camera
        if self.connection_enabled:
            host = self.host_edit.text().strip() or original.host
            port = int(self.port_spin.value())
            channel = int(self.channel_spin.value())
            stream = self.stream_combo.currentData()
            stream = int(stream) if stream is not None else 0
            username = self.user_edit.text().strip()
            remember = bool(self.remember_check.isChecked())
            # Пароль остаётся в памяти до конца сеанса, даже если его не сохранять на диск.
            password = self.pass_edit.text()
            manual = bool(self.manual_check.isChecked())
            url = self.url_edit.text().strip() if manual else ""
        else:
            host = original.host
            port = original.rtsp_port
            channel = original.channel
            stream = original.stream
            username = original.username
            remember = original.remember_password
            password = original.password
            manual = original.manual_url
            url = original.url
        if self.recording_enabled:
            folder = self.folder_edit.text().strip() or original.folder
            duration_min = int(self.duration_spin.value())
            codec = self._codec_value()
            quality = self._quality_value()
            mode = self._mode_value()
            sensitivity = int(self.sensitivity_slider.value())
            hold = int(self.hold_spin.value())
        else:
            folder = original.folder
            duration_min = original.duration_min
            codec = original.video_codec
            quality = original.video_quality
            mode = original.record_mode
            sensitivity = original.motion_sensitivity
            hold = original.motion_hold_sec
        name = self.name_edit.text().strip() or original.name
        return normalize_camera(
            CameraConfig(
                id=original.id,
                name=name,
                host=host,
                rtsp_port=port,
                channel=channel,
                stream=stream,
                username=username,
                password=password,
                remember_password=remember,
                manual_url=manual,
                url=url,
                folder=folder,
                duration_min=duration_min,
                video_codec=codec,
                video_quality=quality,
                record_mode=mode,
                motion_sensitivity=sensitivity,
                motion_hold_sec=hold,
            )
        )

    def result_config(self) -> CameraConfig | None:
        return self._result

    # =====================================================================
    # URL и доступность полей
    # =====================================================================
    def _current_auto_url(self) -> str:
        host = self.host_edit.text().strip() or "IP-адрес"
        return build_xiongmai_url(
            host,
            self.port_spin.value(),
            self.user_edit.text().strip(),
            self.pass_edit.text(),
            self.channel_spin.value(),
            int(self.stream_combo.currentData() or 0),
            real_stream=True,
        )

    def _current_url(self) -> str:
        if self.manual_check.isChecked():
            return self.url_edit.text().strip()
        return self._current_auto_url()

    def _refresh_url_display(self) -> None:
        if self.manual_check.isChecked():
            return
        masked = mask_url(self._current_auto_url())
        self.url_edit.setText(masked)
        self.url_edit.setCursorPosition(0)
        self.url_edit.setToolTip(
            "RTSP-адрес формируется автоматически (Xiongmai / NETIP). "
            "Пароль скрыт. Чтобы изменить адрес, отметьте «Указать RTSP-адрес вручную»."
        )

    def _on_fields_changed(self, *_args) -> None:
        if not self._loading and not self.manual_check.isChecked():
            self._refresh_url_display()

    def _on_name_changed(self, text: str) -> None:
        self.setWindowTitle(f"Настройки камеры — {text.strip() or 'без названия'}")

    def _on_manual_toggled(self, checked: bool) -> None:
        if checked:
            self.url_edit.setEnabled(self.connection_enabled)
            self.url_edit.setText(self._current_auto_url())
            self.url_edit.setCursorPosition(0)
            self.url_edit.setToolTip("Полный RTSP-адрес потока")
            if self.connection_enabled:
                self.url_edit.setFocus()
        else:
            self.url_edit.setEnabled(False)
            self._refresh_url_display()

    def _set_connection_enabled(self, enabled: bool) -> None:
        self.connection_enabled = bool(enabled)
        self.connection_lock_label.setVisible(not self.connection_enabled)
        for widget in (
            self.host_edit,
            self.port_spin,
            self.channel_spin,
            self.stream_combo,
            self.user_edit,
            self.pass_edit,
            self.remember_check,
            self.manual_check,
        ):
            widget.setEnabled(self.connection_enabled)
        self.url_edit.setEnabled(self.connection_enabled and self.manual_check.isChecked())
        self._update_detect_button()

    def _update_recording_enabled(self, *_args) -> None:
        enabled = self.recording_enabled
        self.recording_lock_label.setVisible(not enabled)
        self.folder_edit.setEnabled(enabled)
        self.browse_btn.setEnabled(enabled)
        self.duration_spin.setEnabled(enabled)
        self.codec_combo.setEnabled(enabled)
        self.quality_combo.setEnabled(enabled and self._codec_value() != "copy")
        self.mode_combo.setEnabled(enabled)
        self.hold_spin.setEnabled(enabled and self._mode_value() == "motion")
        self.sensitivity_slider.setEnabled(enabled)

    def _update_detect_button(self) -> None:
        if self._detect is not None:
            self.detect_btn.setEnabled(False)
            return
        self.detect_btn.setEnabled(self.connection_enabled and bool(self.ffmpeg))
        if not self.ffmpeg:
            self.detect_btn.setToolTip("Поиск невозможен: ffmpeg.exe не найден")

    def _update_free_space(self, *_args) -> None:
        folder_text = self.folder_edit.text().strip()
        if not folder_text:
            self.free_space_label.setText("Свободно: —")
            return
        probe = Path(folder_text)
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        try:
            if probe.is_dir():
                free = shutil.disk_usage(str(probe)).free
                self.free_space_label.setText(f"Свободно: {format_size(free)}")
            else:
                self.free_space_label.setText("Свободно: —")
        except OSError:
            self.free_space_label.setText("Свободно: —")

    def _on_browse_clicked(self) -> None:
        start = self.folder_edit.text().strip() or default_video_dir()
        probe = Path(start)
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        if not probe.is_dir():
            probe = Path.home()
        chosen = QFileDialog.getExistingDirectory(self, "Выберите папку для записи видео", str(probe))
        if chosen:
            self.folder_edit.setText(str(Path(chosen)))
            self.folder_edit.setCursorPosition(0)
            self._update_free_space()

    def _on_sensitivity_changed(self, value: int) -> None:
        value = clamp_sensitivity(value)
        if self.sensitivity_value_label.text() != str(value):
            self.sensitivity_value_label.setText(str(value))
        percent = area_threshold_percent(value)
        self.sensitivity_slider.setToolTip(
            f"Чувствительность детектора движения: {value} из 100.\n"
            f"Срабатывание, когда между соседними кадрами меняется не менее {percent:.2f}% кадра.\n"
            "Чем выше чувствительность, тем меньшие изменения замечает детектор."
        )

    # =====================================================================
    # Поиск потока
    # =====================================================================
    def _set_detect_status(self, text: str, kind: str = "muted") -> None:
        self.detect_status_label.setText(text)
        color = REC_STATUS_COLORS.get(kind, REC_STATUS_COLORS["muted"])
        self.detect_status_label.setStyleSheet(f"color: {color}; font-size: 8.5pt;")

    def _on_detect_clicked(self) -> None:
        if self._detect is not None or not self.connection_enabled or not self.ffmpeg:
            return
        manual = self.manual_check.isChecked()
        if manual:
            url = self.url_edit.text().strip()
            if not url:
                self._set_detect_status("Укажите RTSP-адрес для проверки", "error")
                return
            candidates = [Candidate("Указанный RTSP-адрес", url, "manual")]
        else:
            if not self.host_edit.text().strip():
                self._set_detect_status("Укажите IP-адрес камеры", "error")
                return
            candidates = candidate_urls(
                self.host_edit.text().strip(),
                self.port_spin.value(),
                self.user_edit.text().strip(),
                self.pass_edit.text(),
                self.channel_spin.value(),
                int(self.stream_combo.currentData() or 0),
            )
        self._set_detect_status("Поиск RTSP-потока…", "info")
        self.detect_btn.setEnabled(False)
        self.detect_btn.setText("Поиск…")
        worker = DetectWorker(self.ffmpeg, candidates, self)
        worker.trying.connect(self._on_detect_trying)
        worker.found.connect(self._on_detect_found)
        worker.done.connect(self._on_detect_done)
        worker.finished.connect(self._on_detect_thread_finished)
        self._detect = worker
        worker.start()

    def _on_detect_trying(self, index: int, total: int, name: str) -> None:
        if self.sender() is not self._detect:
            return
        self._set_detect_status(f"Проверка {index}/{total}: {name}…", "info")

    def _on_detect_found(self, candidate: Candidate) -> None:
        if self.sender() is not self._detect:
            return
        auto_url = self._current_auto_url()
        if candidate.url != auto_url or candidate.kind == "manual":
            if not self.manual_check.isChecked():
                self.manual_check.setChecked(True)
            self.url_edit.setText(candidate.url)
            self.url_edit.setCursorPosition(0)
        else:
            self._refresh_url_display()
        self._set_detect_status(
            f"Поток найден: {candidate.name} — {mask_url(candidate.url)}. Сохраните настройки и подключитесь.",
            "ok",
        )

    def _on_detect_done(self, found: bool) -> None:
        if self.sender() is not self._detect:
            return
        self.detect_btn.setText("Найти поток")
        if not found:
            self._set_detect_status(
                "Поток не найден. Проверьте IP-адрес, порт, логин и пароль.", "error"
            )

    def _on_detect_thread_finished(self) -> None:
        worker = self.sender()
        if worker is self._detect:
            self._detect = None
            worker.deleteLater()
            self.detect_btn.setText("Найти поток")
            self._update_detect_button()

    def _stop_detect(self) -> None:
        worker = self._detect
        self._detect = None
        if worker is not None:
            worker.cancel()
            if not worker.wait(1000):
                worker.terminate()
                worker.wait(1000)
            worker.deleteLater()
            self.detect_btn.setText("Найти поток")

    # =====================================================================
    # Сохранение/удаление
    # =====================================================================
    def _on_save_clicked(self) -> None:
        name = self.name_edit.text().strip()
        if not name:
            QMessageBox.warning(self, "Проверьте название", "Укажите название камеры.")
            self.name_edit.setFocus()
            return
        if self.connection_enabled:
            if self.manual_check.isChecked():
                url = self.url_edit.text().strip()
                if not url:
                    QMessageBox.warning(self, "Проверьте подключение", "Укажите RTSP-адрес потока.")
                    self.url_edit.setFocus()
                    return
                if not url.lower().startswith("rtsp://"):
                    QMessageBox.warning(
                        self, "Проверьте подключение", "RTSP-адрес должен начинаться с rtsp://"
                    )
                    self.url_edit.setFocus()
                    return
            elif not self.host_edit.text().strip():
                QMessageBox.warning(self, "Проверьте подключение", "Укажите IP-адрес камеры.")
                self.host_edit.setFocus()
                return
        if self.recording_enabled and not self.folder_edit.text().strip():
            QMessageBox.warning(
                self, "Проверьте папку", "Укажите папку для сохранения видео этой камеры."
            )
            self.folder_edit.setFocus()
            return
        self._result = self._result_config()
        self.accept()

    def _on_delete_clicked(self) -> None:
        self.delete_camera = True
        self.accept()

    def done(self, result: int) -> None:  # noqa: D401
        self._stop_detect()
        super().done(result)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._stop_detect()
        super().closeEvent(event)
