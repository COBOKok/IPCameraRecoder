"""Главное окно приложения «IP-камера — просмотр и запись»."""
from __future__ import annotations

import math
import os
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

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
    AppConfig,
    default_video_dir,
    find_ffmpeg,
    load_config,
    resource_path,
    save_config,
)
from .detector import DetectWorker
from .motion import MotionDetector, area_threshold_percent, clamp_sensitivity
from .preview import PreviewWorker
from .recorder import Recorder
from .rtsp import Candidate, build_xiongmai_url, candidate_urls, mask_url
from .theme import repolish
from .util import format_hms, format_size, make_segment_prefix
from .widgets import VideoWidget

# Ниже этого запаса свободного места на диске непрерывная запись останавливается сама.
MIN_FREE_DISK_BYTES = 150 * 1024 * 1024
SPACE_CHECK_INTERVAL_SEC = 5.0

REC_STATUS_COLORS = {
    "muted": "#7c8da6",
    "info": "#a9b8cc",
    "ok": "#34d399",
    "warn": "#fbbf24",
    "error": "#f87171",
}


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


class MainWindow(QMainWindow):
    def __init__(
        self,
        config: AppConfig | None = None,
        config_path: Path | None = None,
        ffmpeg: str | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.cfg = config or load_config(config_path)
        self._config_path = config_path
        self.ffmpeg = ffmpeg if ffmpeg is not None else find_ffmpeg()

        self._preview: PreviewWorker | None = None
        self._preview_state = "idle"  # idle | connecting | live | reconnecting
        self._detect: DetectWorker | None = None
        self._zombies: list[QThread] = []
        self._last_problem = ""
        self._rec_ui_state = "idle"   # idle | starting | recording | reconnecting | stopping
        self._recording_path: Path | None = None
        self._saved_segments: list[dict] = []
        self._recording_logged = False
        self._record_folder: Path | None = None
        self._auto_stop_reason = ""
        self._last_space_check = 0.0
        self._last_saved_path: Path | None = None
        self._duration_sec = self.cfg.duration_min * 60
        self._fullscreen = False
        self._was_maximized = False

        # Детектор движения и автозапись по движению.
        self._detector = MotionDetector(self.cfg.motion_sensitivity)
        self._motion_active = False
        self._motion_fraction = 0.0
        self._motion_session = False      # текущая запись запущена автоматически по движению
        self._motion_deadline = 0.0       # когда остановить запись по движению (time.monotonic)
        self._motion_retry_after = 0.0    # пауза перед следующей попыткой автозапуска
        self._motion_status_text = ""
        self._loading_config = False

        self.recorder = Recorder(self.ffmpeg, self)

        # Следит за паузой после последнего движения и останавливает запись по движению.
        self._motion_timer = QTimer(self)
        self._motion_timer.setInterval(200)
        self._motion_timer.timeout.connect(self._on_motion_tick)
        self._motion_timer.start()

        self.setWindowTitle("IP-камера — просмотр и запись")
        icon_path = resource_path("assets/icon.ico")
        if icon_path.is_file():
            self.setWindowIcon(QIcon(str(icon_path)))
        self.resize(1240, 860)
        self.setMinimumSize(1000, 660)

        self._build_ui()
        self._wire_signals()
        self._load_config_into_ui()
        self._apply_preview_idle()
        self._center_on_screen()

        ffmpeg_text = f"ffmpeg: {Path(self.ffmpeg).name} (готов)" if self.ffmpeg else "ffmpeg НЕ НАЙДЕН — запись недоступна"
        self._log(f"Программа запущена. {ffmpeg_text}")
        if not self.ffmpeg:
            self._set_rec_status("ffmpeg.exe не найден — запись недоступна", "error")

    # =====================================================================
    # Построение интерфейса
    # =====================================================================
    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        self.root_layout = QVBoxLayout(root)
        self.root_layout.setContentsMargins(16, 14, 16, 14)
        self.root_layout.setSpacing(12)

        # --- Заголовок -----------------------------------------------------
        self.header_widget = QWidget()
        header = QHBoxLayout(self.header_widget)
        header.setContentsMargins(2, 0, 2, 0)
        header.setSpacing(12)
        titles = QVBoxLayout()
        titles.setSpacing(1)
        title = QLabel("IP-камера")
        title.setObjectName("appTitle")
        subtitle = QLabel("Просмотр RTSP-потока и запись видео в MP4")
        subtitle.setObjectName("appSubtitle")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        header.addLayout(titles)
        header.addStretch(1)
        self.badge = QLabel("НЕ ПОДКЛЮЧЕНО")
        self.badge.setObjectName("badge")
        self.badge.setProperty("state", "idle")
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge.setMinimumWidth(168)
        self.badge.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        header.addWidget(self.badge)
        self.root_layout.addWidget(self.header_widget)

        # --- Тело: видео слева, панель управления справа --------------------
        body = QHBoxLayout()
        body.setSpacing(12)
        self.root_layout.addLayout(body, 1)

        self.video_card = QFrame()
        self.video_card.setObjectName("card")
        video_layout = QVBoxLayout(self.video_card)
        video_layout.setContentsMargins(8, 8, 8, 8)
        video_layout.setSpacing(6)
        self.video = VideoWidget()
        video_layout.addWidget(self.video, 1)

        self.video_footer = QWidget()
        footer = QHBoxLayout(self.video_footer)
        footer.setContentsMargins(2, 0, 2, 0)
        footer.setSpacing(6)
        self.info_label = QLabel("Поток не открыт")
        self.info_label.setObjectName("infoLabel")
        footer.addWidget(self.info_label)
        footer.addStretch(1)
        self.fullscreen_btn = QPushButton("Во весь экран")
        self.fullscreen_btn.setObjectName("flat")
        self.fullscreen_btn.setToolTip("Двойной щелчок по видео тоже разворачивает его на весь экран (выход — Esc)")
        self.fullscreen_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        footer.addWidget(self.fullscreen_btn)
        video_layout.addWidget(self.video_footer)
        body.addWidget(self.video_card, 1)

        self.right_scroll = QScrollArea()
        self.right_scroll.setWidgetResizable(True)
        self.right_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.right_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.right_scroll.setFixedWidth(392)
        panel = QWidget()
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(0, 0, 6, 0)
        panel_layout.setSpacing(12)
        panel_layout.addWidget(self._build_connection_card())
        panel_layout.addWidget(self._build_recording_card())
        panel_layout.addWidget(self._build_log_card())
        panel_layout.addStretch(1)
        self.right_scroll.setWidget(panel)
        body.addWidget(self.right_scroll)

    def _build_connection_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 14)
        layout.setSpacing(8)

        title = QLabel("Подключение")
        title.setObjectName("cardTitle")
        layout.addWidget(title)

        self.host_edit = QLineEdit()
        self.host_edit.setPlaceholderText("192.168.1.196")
        self.host_edit.setClearButtonEnabled(False)
        self.port_spin = QSpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.port_spin.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.channel_spin = QSpinBox()
        self.channel_spin.setRange(1, 64)
        self.channel_spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.channel_spin.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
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
        self.manual_check.setToolTip("Для вашей камеры адрес формируется автоматически (Xiongmai / NETIP RTSP)")
        layout.addWidget(self.manual_check)

        self.url_edit = QLineEdit()
        self.url_edit.setObjectName("urlEdit")
        self.url_edit.setMaxLength(1024)
        layout.addWidget(self.url_edit)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.connect_btn = QPushButton("Подключиться")
        self.connect_btn.setObjectName("primary")
        self.connect_btn.setProperty("connected", False)
        self.connect_btn.setMinimumHeight(36)
        self.connect_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.detect_btn = QPushButton("Найти поток")
        self.detect_btn.setMinimumHeight(36)
        self.detect_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.detect_btn.setToolTip("Проверить типовые RTSP-адреса камер (Xiongmai/NETIP, Hikvision, Dahua, ONVIF)")
        buttons.addWidget(self.connect_btn, 3)
        buttons.addWidget(self.detect_btn, 2)
        layout.addLayout(buttons)
        return card

    def _build_recording_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 14)
        layout.setSpacing(8)

        title = QLabel("Запись")
        title.setObjectName("cardTitle")
        layout.addWidget(title)

        self.folder_edit = QLineEdit()
        self.folder_edit.setPlaceholderText("Папка для сохранения видео")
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

        self.duration_spin = QSpinBox()
        self.duration_spin.setRange(MIN_DURATION_MIN, MAX_DURATION_MIN)
        self.duration_spin.setSuffix(" мин")
        self.duration_spin.setFixedWidth(112)
        self.duration_spin.setToolTip(
            "Длина одного отрывка: от 1 до 10 минут.\n"
            "Запись идёт непрерывно отрывками друг за другом, пока вы её не остановите."
        )
        self.free_space_label = QLabel("Свободно: —")
        self.free_space_label.setObjectName("muted")
        self.free_space_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom)
        dur_row = QHBoxLayout()
        dur_row.setSpacing(8)
        dur_row.addWidget(_field("Длительность отрывка", self.duration_spin))
        dur_row.addStretch(1)
        free_box = QVBoxLayout()
        free_box.setContentsMargins(0, 0, 0, 0)
        free_box.addStretch(1)
        free_box.addWidget(self.free_space_label)
        free_box.addSpacing(7)
        dur_row.addLayout(free_box)
        layout.addLayout(dur_row)

        # --- Видеокодек и качество перекодирования -------------------------
        self.codec_combo = QComboBox()
        self.codec_combo.addItem("Без перекодирования", "copy")
        self.codec_combo.addItem("H.264", "h264")
        self.codec_combo.addItem("H.265 (HEVC)", "h265")
        self.codec_combo.setToolTip(
            "Видеокодек для записи:\n"
            "• Без перекодирования — видео как отдаёт камера (~6,7 МБ/мин), без нагрузки на процессор;\n"
            "• H.264 — перекодирование: файлы меньше в 2–3 раза, открываются в любом плеере;\n"
            "• H.265 (HEVC) — минимальный размер (в 3–4 раза меньше), нужен HEVC-кодек в Windows."
        )
        self.quality_combo = QComboBox()
        self.quality_combo.addItem("Высокое", "high")
        self.quality_combo.addItem("Среднее", "medium")
        self.quality_combo.addItem("Низкое", "low")
        self.quality_combo.setToolTip(
            "Качество перекодированного видео: чем ниже, тем меньше файл.\n"
            "Ориентировочно для 1280×720 (Высокое / Среднее / Низкое):\n"
            "• H.264 — 3,9 / 2,4 / 1,3 МБ/мин;\n"
            "• H.265 — 2,9 / 1,7 / 1,0 МБ/мин.\n"
            "Для «Без перекодирования» не используется."
        )
        codec_row = QHBoxLayout()
        codec_row.setSpacing(8)
        codec_row.addWidget(_field("Видеокодек", self.codec_combo), 3)
        codec_row.addWidget(_field("Качество", self.quality_combo), 2)
        layout.addLayout(codec_row)

        # --- Режим записи и детектор движения ------------------------------
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("Непрерывно", "continuous")
        self.mode_combo.addItem("По движению", "motion")
        self.mode_combo.setToolTip(
            "Режим записи:\n"
            "• Непрерывно — запись идёт от кнопки «Начать запись» до остановки;\n"
            "• По движению — программа сама начинает запись при движении в кадре\n"
            "и останавливает её, когда движение прекратилось."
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

        self.motion_status_label = QLabel("Движение: —")
        self.motion_status_label.setObjectName("muted")
        self.motion_status_label.setWordWrap(True)
        layout.addWidget(self.motion_status_label)

        self.record_btn = QPushButton("●  Начать запись")
        self.record_btn.setObjectName("record")
        self.record_btn.setProperty("recording", False)
        self.record_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.record_btn.setEnabled(False)
        self.record_btn.setToolTip("Сначала подключитесь к камере")
        layout.addWidget(self.record_btn)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        layout.addWidget(self.progress_bar)

        self.elapsed_label = QLabel("Прошло: 00:00")
        self.elapsed_label.setObjectName("muted")
        self.elapsed_label.setToolTip("Сколько всего записано с момента нажатия «Начать запись»")
        self.remaining_label = QLabel("Отрывки по 01:00")
        self.remaining_label.setObjectName("muted")
        self.remaining_label.setToolTip("До конца текущего отрывка; затем запись продолжится в следующем файле")
        time_row = QHBoxLayout()
        time_row.setContentsMargins(1, 0, 1, 0)
        time_row.addWidget(self.elapsed_label)
        time_row.addStretch(1)
        time_row.addWidget(self.remaining_label)
        layout.addLayout(time_row)

        self.rec_status_label = QLabel("Файл ещё не создан")
        self.rec_status_label.setWordWrap(True)
        self.rec_status_label.setMinimumHeight(30)
        self.rec_status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.rec_status_label)

        self.open_folder_btn = QPushButton("Открыть папку с видео")
        self.open_folder_btn.setObjectName("link")
        self.open_folder_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_folder_btn.setEnabled(False)
        self.open_folder_btn.setToolTip("Показать последний сохранённый файл в Проводнике")
        open_row = QHBoxLayout()
        open_row.setContentsMargins(0, 0, 0, 0)
        open_row.addWidget(self.open_folder_btn)
        open_row.addStretch(1)
        layout.addLayout(open_row)

        self._set_rec_status("Файл ещё не создан", "muted")
        return card

    def _build_log_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 10, 14, 12)
        layout.setSpacing(6)
        head = QHBoxLayout()
        title = QLabel("Журнал")
        title.setObjectName("cardTitle")
        head.addWidget(title)
        head.addStretch(1)
        self.clear_log_btn = QPushButton("Очистить")
        self.clear_log_btn.setObjectName("link")
        self.clear_log_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        head.addWidget(self.clear_log_btn)
        layout.addLayout(head)
        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("log")
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumHeight(112)
        self.log_view.setMinimumHeight(76)
        self.log_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.log_view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        layout.addWidget(self.log_view)
        return card

    # =====================================================================
    # Сигналы
    # =====================================================================
    def _wire_signals(self) -> None:
        self.connect_btn.clicked.connect(self._on_connect_clicked)
        self.detect_btn.clicked.connect(self._on_detect_clicked)
        self.record_btn.clicked.connect(self._on_record_clicked)
        self.browse_btn.clicked.connect(self._on_browse_clicked)
        self.open_folder_btn.clicked.connect(self._on_open_folder_clicked)
        self.clear_log_btn.clicked.connect(self.log_view.clear)
        self.fullscreen_btn.clicked.connect(self._toggle_fullscreen)
        self.video.double_clicked.connect(self._toggle_fullscreen)

        for widget, signal_name in (
            (self.host_edit, "textChanged"),
            (self.user_edit, "textChanged"),
            (self.pass_edit, "textChanged"),
        ):
            getattr(widget, signal_name).connect(self._on_fields_changed)
        self.port_spin.valueChanged.connect(self._on_fields_changed)
        self.channel_spin.valueChanged.connect(self._on_fields_changed)
        self.stream_combo.currentIndexChanged.connect(self._on_fields_changed)
        self.manual_check.toggled.connect(self._on_manual_toggled)
        self.duration_spin.valueChanged.connect(self._on_duration_changed)
        self.folder_edit.textChanged.connect(self._update_free_space)
        self.codec_combo.currentIndexChanged.connect(self._on_codec_changed)
        self.quality_combo.currentIndexChanged.connect(self._on_quality_changed)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        self.hold_spin.valueChanged.connect(self._on_hold_changed)
        self.sensitivity_slider.valueChanged.connect(self._on_sensitivity_changed)

        self.recorder.process_started.connect(self._on_rec_process_started)
        self.recorder.progress.connect(self._on_rec_progress)
        self.recorder.segment_saved.connect(self._on_rec_segment_saved)
        self.recorder.state_changed.connect(self._on_rec_state)
        self.recorder.log.connect(self._log)
        self.recorder.finished.connect(self._on_rec_finished)

        QShortcut(QKeySequence("F11"), self, activated=self._toggle_fullscreen)

    # =====================================================================
    # Настройки
    # =====================================================================
    def _load_config_into_ui(self) -> None:
        cfg = self.cfg
        self.host_edit.setText(cfg.host)
        self.port_spin.setValue(cfg.rtsp_port)
        self.channel_spin.setValue(cfg.channel)
        self.stream_combo.setCurrentIndex(0 if cfg.stream == 0 else 1)
        self.user_edit.setText(cfg.username)
        self.pass_edit.setText(cfg.password)
        self.remember_check.setChecked(cfg.remember_password)
        self.folder_edit.setText(cfg.folder)
        self.folder_edit.setCursorPosition(0)
        self.duration_spin.setValue(cfg.duration_min)
        if cfg.manual_url and cfg.url:
            self.manual_check.setChecked(True)
            self.url_edit.setText(cfg.url)
            self.url_edit.setCursorPosition(0)
        else:
            self.manual_check.setChecked(False)
            self._refresh_url_display()

        self._loading_config = True
        try:
            self._set_combo_value(self.codec_combo, cfg.video_codec)
            self._set_combo_value(self.quality_combo, cfg.video_quality)
            self._set_combo_value(self.mode_combo, cfg.record_mode)
            self.hold_spin.setValue(int(cfg.motion_hold_sec))
            self.sensitivity_slider.setValue(clamp_sensitivity(cfg.motion_sensitivity))
        finally:
            self._loading_config = False
        self._on_sensitivity_changed(self.sensitivity_slider.value())
        self._update_record_settings_enabled()
        self._update_motion_status()
        self._update_free_space()
        self._on_duration_changed(self.duration_spin.value())

    def _save_settings(self) -> None:
        cfg = self.cfg
        cfg.host = self.host_edit.text().strip() or cfg.host
        cfg.rtsp_port = int(self.port_spin.value())
        cfg.channel = int(self.channel_spin.value())
        cfg.stream = self._stream_value()
        cfg.username = self.user_edit.text().strip()
        cfg.remember_password = bool(self.remember_check.isChecked())
        cfg.password = self.pass_edit.text() if cfg.remember_password else ""
        cfg.manual_url = bool(self.manual_check.isChecked())
        cfg.url = self.url_edit.text().strip() if cfg.manual_url else ""
        cfg.folder = self.folder_edit.text().strip() or default_video_dir()
        cfg.duration_min = int(self.duration_spin.value())
        cfg.video_codec = self._codec_value()
        cfg.video_quality = self._quality_value()
        cfg.record_mode = self._mode_value()
        cfg.motion_sensitivity = int(self.sensitivity_slider.value())
        cfg.motion_hold_sec = int(self.hold_spin.value())
        save_config(cfg, self._config_path)

    @staticmethod
    def _combo_value(combo: QComboBox, default: str) -> str:
        data = combo.currentData()
        return str(data) if data is not None else default

    @staticmethod
    def _set_combo_value(combo: QComboBox, value: str) -> None:
        index = combo.findData(value)
        combo.setCurrentIndex(index if index >= 0 else 0)

    def _codec_value(self) -> str:
        return self._combo_value(self.codec_combo, DEFAULT_VIDEO_CODEC)

    def _quality_value(self) -> str:
        return self._combo_value(self.quality_combo, DEFAULT_VIDEO_QUALITY)

    def _mode_value(self) -> str:
        return self._combo_value(self.mode_combo, DEFAULT_RECORD_MODE)

    def _is_motion_mode(self) -> bool:
        return self._mode_value() == "motion"

    # =====================================================================
    # Поля подключения и URL
    # =====================================================================
    def _host(self) -> str:
        return self.host_edit.text().strip()

    def _stream_value(self) -> int:
        data = self.stream_combo.currentData()
        return int(data) if data is not None else 0

    def _current_auto_url(self) -> str:
        host = self._host() or "IP-адрес"
        return build_xiongmai_url(
            host,
            self.port_spin.value(),
            self.user_edit.text().strip(),
            self.pass_edit.text(),
            self.channel_spin.value(),
            self._stream_value(),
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
        if not self.manual_check.isChecked():
            self._refresh_url_display()

    def _on_manual_toggled(self, checked: bool) -> None:
        if checked:
            self.url_edit.setEnabled(True)
            self.url_edit.setText(self._current_auto_url())
            self.url_edit.setCursorPosition(0)
            self.url_edit.setToolTip("Полный RTSP-адрес потока")
            self.url_edit.setFocus()
        else:
            self.url_edit.setEnabled(False)
            self._refresh_url_display()

    def _set_connection_fields_enabled(self, enabled: bool) -> None:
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
            widget.setEnabled(enabled)
        self.url_edit.setEnabled(enabled and self.manual_check.isChecked())

    # =====================================================================
    # Вспомогательные обновления UI
    # =====================================================================
    def _log(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.log_view.appendPlainText(f"[{stamp}] {message}")
        scrollbar = self.log_view.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def _set_badge(self, state: str, text: str) -> None:
        self.badge.setProperty("state", state)
        self.badge.setText(text)
        repolish(self.badge)

    def _set_rec_status(self, text: str, kind: str = "muted") -> None:
        color = REC_STATUS_COLORS.get(kind, REC_STATUS_COLORS["muted"])
        self.rec_status_label.setText(text)
        self.rec_status_label.setStyleSheet(f"color: {color}; font-size: 8.5pt;")

    def _set_record_button(self, recording: bool, text: str, enabled: bool, tooltip: str = "") -> None:
        self.record_btn.setText(text)
        self.record_btn.setProperty("recording", recording)
        repolish(self.record_btn)
        self.record_btn.setEnabled(enabled)
        self.record_btn.setToolTip(tooltip)

    def _update_free_space(self, *_args) -> None:
        folder_text = self.folder_edit.text().strip()
        if not folder_text:
            self.free_space_label.setText("Свободно: —")
            return
        path = Path(folder_text)
        probe = path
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

    def showEvent(self, event) -> None:  # noqa: ANN001
        super().showEvent(event)
        if not getattr(self, "_first_show_done", False):
            self._first_show_done = True
            # При первом показе поле папки получает фокус и прокручивает текст к концу —
            # возвращаем курсор в начало, чтобы путь был виден с начала строки.
            QTimer.singleShot(0, lambda: self.folder_edit.setCursorPosition(0))

    def _center_on_screen(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        if geo.width() > 0 and geo.height() > 0:
            # Подстраиваем стартовый размер под экран (Win10 часто 1366×768 или масштаб 125%).
            target_w = max(1000, min(1280, geo.width() - 24))
            target_h = max(660, min(900, geo.height() - 12))
            self.resize(target_w, target_h)
        frame = self.frameGeometry()
        frame.moveCenter(geo.center())
        self.move(frame.topLeft())

    # =====================================================================
    # Подключение / предпросмотр
    # =====================================================================
    def _apply_preview_idle(self, error: bool = False) -> None:
        self._preview_state = "idle"
        self._last_problem = ""
        recording = self._rec_ui_state != "idle"
        self.video.set_image(None)
        self.video.set_live(False)
        self.video.set_overlay("")
        self._reset_motion_state()
        self.video.set_recording(recording, self.recorder.elapsed if recording else None)
        if error:
            if recording:
                self.video.set_placeholder(
                    "Предпросмотр потерян",
                    "Запись продолжается — подробности в журнале",
                )
            else:
                self.video.set_placeholder(
                    "Не удалось открыть поток",
                    "Проверьте IP-адрес, порт, логин и пароль (подробности в журнале)",
                )
                self._set_badge("error", "ОШИБКА")
        else:
            self.video.set_placeholder("Поток не открыт", "Нажмите «Подключиться»")
            if not recording:
                self._set_badge("idle", "НЕ ПОДКЛЮЧЕНО")
        self.info_label.setText("Поток не открыт")
        self.connect_btn.setText("Подключиться")
        self.connect_btn.setProperty("connected", False)
        repolish(self.connect_btn)
        self.connect_btn.setEnabled(not recording)
        self.connect_btn.setToolTip("")
        self._set_connection_fields_enabled(not recording)
        self.detect_btn.setEnabled(bool(self.ffmpeg) and self._detect is None and not recording)
        if not recording:
            self._set_record_button(False, "●  Начать запись", False, "Сначала подключитесь к камере")

    def _apply_connecting_ui(self) -> None:
        self._preview_state = "connecting"
        self.video.set_image(None)
        self.video.set_live(False)
        self.video.set_overlay("connecting")
        self.video.set_placeholder("Подключение к камере…", "Ожидание потока")
        self.info_label.setText("Подключение…")
        self.connect_btn.setText("Отключиться")
        self.connect_btn.setProperty("connected", True)
        repolish(self.connect_btn)
        self.connect_btn.setEnabled(True)
        self._set_connection_fields_enabled(False)
        self.detect_btn.setEnabled(False)
        if self._rec_ui_state == "idle":
            self._set_record_button(False, "●  Начать запись", False, "Сначала дождитесь появления видео")
        self._set_badge("connecting", "ПОДКЛЮЧЕНИЕ…")

    def _validation_error(self, message: str) -> None:
        self._log(f"Ошибка: {message}")
        self.video.set_placeholder("Проверьте параметры подключения", message)
        self._set_badge("error", "ОШИБКА")

    def _on_connect_clicked(self) -> None:
        if self._rec_ui_state != "idle":
            return
        if self._preview is not None or self._preview_state != "idle":
            self._disconnect_camera()
        else:
            self._connect_camera()

    def _connect_camera(self) -> None:
        if self._detect is not None:
            return
        manual = self.manual_check.isChecked()
        if manual:
            url = self.url_edit.text().strip()
            if not url:
                self._validation_error("Укажите RTSP-адрес потока")
                return
            if not url.lower().startswith("rtsp://"):
                self._validation_error("RTSP-адрес должен начинаться с rtsp://")
                return
        else:
            if not self._host():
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

    def _disconnect_camera(self) -> None:
        if self.recorder.is_busy:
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

    def _on_frame(self, image) -> None:
        if self.sender() is not self._preview:
            return
        if self._preview_state in ("live", "reconnecting"):
            self.video.set_image(image)

    def _on_preview_opened(self, width: int, height: int) -> None:
        if self.sender() is not self._preview:
            return
        self._preview_state = "live"
        self._last_problem = ""
        self.video.set_live(True)
        self.video.set_overlay("")
        self.info_label.setText(f"{width} × {height}")
        self._log(f"Поток открыт: {width}×{height}")
        if self._rec_ui_state == "idle":
            self._set_record_button(False, "●  Начать запись", True, self._idle_record_tooltip())
            self._refresh_live_badge()
        self._update_motion_status()

    def _on_preview_info(self, width: int, height: int, fps: float) -> None:
        if self.sender() is not self._preview or self._preview_state != "live":
            return
        if fps >= 0.5:
            self.info_label.setText(f"{width} × {height} · {fps:.0f} кадр/с")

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
            self.video.set_live(False)
            self.video.set_overlay("reconnecting")
            self.info_label.setText("Переподключение…")
            if self._rec_ui_state == "idle":
                self._set_record_button(False, "●  Начать запись", False, "Нет связи с камерой")
                self._set_badge("error", "НЕТ СВЯЗИ")
            elif self._rec_ui_state == "reconnecting":
                self._set_badge("recording", "● ЗАПИСЬ · ПЕРЕПОДКЛЮЧЕНИЕ")
            else:
                self._set_badge("recording", f"● ЗАПИСЬ {format_hms(self.recorder.elapsed)}")
        elif state == "failed":
            self._on_preview_failed()
        # "connecting" и "stopped" обрабатываются через _apply_connecting_ui/_disconnect_camera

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
    # Автоопределение потока
    # =====================================================================
    def _on_detect_clicked(self) -> None:
        if self._detect is not None or self._preview is not None:
            return
        if not self.ffmpeg:
            self._log("Поиск невозможен: ffmpeg.exe не найден.")
            return
        manual = self.manual_check.isChecked()
        if manual:
            url = self.url_edit.text().strip()
            if not url:
                self._validation_error("Укажите RTSP-адрес для проверки")
                return
            candidates = [Candidate("Указанный RTSP-адрес", url, "manual")]
        else:
            if not self._host():
                self._validation_error("Укажите IP-адрес камеры")
                return
            candidates = candidate_urls(
                self._host(),
                self.port_spin.value(),
                self.user_edit.text().strip(),
                self.pass_edit.text(),
                self.channel_spin.value(),
                self._stream_value(),
            )
        self._log("Поиск RTSP-потока…")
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
        self._log(f"Проверка {index}/{total}: {name}…")

    def _on_detect_found(self, candidate: Candidate) -> None:
        if self.sender() is not self._detect:
            return
        auto_url = self._current_auto_url()
        if candidate.url != auto_url or candidate.kind == "manual":
            # Найден нестандартный для текущих полей адрес — показываем его как ручной.
            if not self.manual_check.isChecked():
                self.manual_check.setChecked(True)
            self.url_edit.setText(candidate.url)
            self.url_edit.setCursorPosition(0)
        else:
            self._refresh_url_display()
        self._log(f"Поток найден: {candidate.name}")
        self._log(f"Адрес: {mask_url(candidate.url)}")
        self._set_badge("idle", "ПОТОК НАЙДЕН")
        self.video.set_placeholder("Поток найден", "Нажмите «Подключиться», чтобы открыть видео")

    def _on_detect_done(self, found: bool) -> None:
        if self.sender() is not self._detect:
            return
        self.detect_btn.setText("Найти поток")
        if not found:
            self._log("Поток не найден. Проверьте IP-адрес, порт, логин и пароль.")
            self._set_badge("error", "ПОТОК НЕ НАЙДЕН")
            self.video.set_placeholder("Поток не найден", "Проверьте IP-адрес, порт, логин и пароль")

    def _on_detect_thread_finished(self) -> None:
        worker = self.sender()
        if worker is self._detect:
            self._detect = None
            worker.deleteLater()
            self.detect_btn.setText("Найти поток")
            self.detect_btn.setEnabled(bool(self.ffmpeg) and self._preview is None and self._rec_ui_state == "idle")

    # =====================================================================
    # Запись
    # =====================================================================
    def _on_record_clicked(self) -> None:
        if self._rec_ui_state in ("starting", "recording", "reconnecting"):
            self._stop_recording()
        elif self._rec_ui_state == "idle":
            self._start_recording()

    def _start_recording(self, auto: bool = False) -> bool:
        """Запустить сессию записи. auto=True — автозапуск детектором движения.

        Возвращает False, если запись не запущена из-за настроек/папки/диска,
        и True, если сессия Recorder была запущена (даже если ffmpeg не стартовал —
        тогда Recorder сам пришлёт finished с ошибкой).
        """
        if self._rec_ui_state != "idle" or self._preview_state != "live":
            return False
        folder_text = self.folder_edit.text().strip()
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

        duration_min = int(self.duration_spin.value())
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

        codec = self._codec_value()
        quality = self._quality_value()
        hold_sec = float(self.hold_spin.value())
        if codec == "copy":
            codec_text = "без перекодирования (видео как с камеры)"
        else:
            name = "H.264" if codec == "h264" else "H.265 (HEVC)"
            codec_text = f"{name}, качество «{self.quality_combo.currentText().lower()}»"

        prefix = make_segment_prefix(folder, self._host() or "camera")
        first_path = Path(f"{prefix}_001.mp4")
        url = self._current_url()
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

        # Блокируем изменение параметров на время записи
        self._update_record_settings_enabled(False)
        self._set_connection_fields_enabled(False)
        self.connect_btn.setEnabled(False)
        self.detect_btn.setEnabled(False)
        self.open_folder_btn.setEnabled(False)
        self._set_record_button(
            True,
            "■  Остановить запись",
            True,
            "Остановить запись (текущий отрывок будет сохранён)",
        )
        self.progress_bar.setValue(0)
        self.elapsed_label.setText("Прошло: 00:00")
        self.remaining_label.setText(f"Отрывок 1 · осталось {format_hms(duration_sec)}")
        self.video.set_recording(True, 0.0)
        self._set_badge("recording", "● ЗАПИСЬ")
        self._set_rec_status(f"Запуск записи: {first_path.name}", "info")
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
            # Recorder уже отправил сигнал finished с ошибкой — UI вернётся в исходное состояние.
            self._log("Не удалось запустить запись.")
        self._update_motion_status()
        return True

    def _stop_recording(self, auto: bool = False) -> None:
        if self._rec_ui_state not in ("starting", "recording", "reconnecting"):
            return
        if not auto:
            # Ручная остановка: не даём автозапуску по движению сразу начать новую запись.
            self._motion_retry_after = time.monotonic() + max(float(self.hold_spin.value()), 5.0)
        self._log("Остановка записи…")
        self._rec_ui_state = "stopping"
        self._set_record_button(True, "Остановка…", False, "")
        self._set_rec_status("Остановка записи и сохранение текущего отрывка…", "info")
        self.recorder.stop()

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
            self._set_rec_status("Связь с камерой потеряна — переподключение записи…", "warn")
            self._set_badge("recording", "● ЗАПИСЬ · ПЕРЕПОДКЛЮЧЕНИЕ")

    def _on_rec_progress(self, elapsed_total: float, segment_sec: float, index: int, segment_elapsed: float) -> None:
        if self._rec_ui_state not in ("starting", "recording", "reconnecting"):
            return
        if self._rec_ui_state in ("starting", "reconnecting"):
            self._rec_ui_state = "recording"
            if self._motion_session:
                # Пауза после движения отсчитывается от реального начала записи,
                # а не от запуска ffmpeg: подключение к камере занимает 2–3 с.
                self._motion_deadline = max(
                    self._motion_deadline, time.monotonic() + float(self.hold_spin.value())
                )
            name = Path(self.recorder.current_path).name if self.recorder.current_path else "…"
            self._set_rec_status(self._recording_status_text(name), "info")
            if not self._recording_logged:
                self._recording_logged = True
                self._log("Идёт запись по движению." if self._motion_session else "Идёт запись видео.")
        ratio = max(0.0, min(1.0, segment_elapsed / segment_sec)) if segment_sec > 0 else 0.0
        self.progress_bar.setValue(int(ratio * 1000))
        remaining = max(0, int(round(segment_sec - segment_elapsed)))
        self.elapsed_label.setText("Прошло: " + format_hms(elapsed_total))
        self.remaining_label.setText(f"Отрывок {index} · осталось {format_hms(remaining)}")
        self.video.set_recording(True, elapsed_total)
        self._set_badge("recording", f"● ЗАПИСЬ {format_hms(elapsed_total)}")
        self._check_free_space()

    def _check_free_space(self) -> None:
        """Во время непрерывной записи следим, чтобы не заполнить диск целиком."""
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
        self._saved_segments.append(info)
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

    def _on_rec_finished(self, info: dict) -> None:
        self._rec_ui_state = "idle"
        self._recording_path = None
        self._record_folder = None
        self._motion_session = False
        self._motion_deadline = 0.0
        if not info.get("ok"):
            # Не запускаем автозапись по движению повторно каждые полсекунды после ошибки.
            self._motion_retry_after = time.monotonic() + 5.0

        self._update_record_settings_enabled(True)
        self.video.set_recording(False)

        preview_active = self._preview is not None
        if preview_active:
            self._set_connection_fields_enabled(False)
            self.connect_btn.setEnabled(True)
            self.detect_btn.setEnabled(False)
            live = self._preview_state == "live"
            self._set_record_button(
                False,
                "●  Начать запись",
                live,
                self._idle_record_tooltip("" if live else "Нет связи с камерой"),
            )
            if live:
                self._refresh_live_badge()
            else:
                self._set_badge("error", "НЕТ СВЯЗИ")
        else:
            self._set_connection_fields_enabled(True)
            self.connect_btn.setEnabled(True)
            self.detect_btn.setEnabled(bool(self.ffmpeg) and self._detect is None)
            self._set_record_button(False, "●  Начать запись", False, "Сначала подключитесь к камере")
            self._set_badge("idle", "НЕ ПОДКЛЮЧЕНО")

        segments = info.get("segments") or []
        count = int(info.get("count", len(segments)))
        total_size = float(info.get("total_size") or 0.0)
        total_duration = float(info.get("total_duration") or 0.0)
        self.progress_bar.setValue(0)
        if info.get("ok") and count > 0:
            self.elapsed_label.setText("Прошло: " + format_hms(total_duration))
            self.remaining_label.setText(f"Отрывков: {count}")
            last_path = Path(info["path"]) if info.get("path") else None
            if last_path is not None:
                self._last_saved_path = last_path
            self.open_folder_btn.setEnabled(bool(self._last_saved_path and self._last_saved_path.exists()))
            status = f"Сохранено отрывков: {count} ({format_size(total_size)}, {format_hms(total_duration)})"
            kind = "ok"
            if self._auto_stop_reason:
                status += f" · {self._auto_stop_reason}"
                kind = "warn"
            self._set_rec_status(status, kind)
            self._log(
                f"Запись остановлена. Отрывков: {count}, всего {format_size(total_size)}, "
                f"{format_hms(total_duration)}"
            )
            if last_path is not None:
                self._log(f"Последний отрывок: {last_path}")
        else:
            self.elapsed_label.setText("Прошло: 00:00")
            self.remaining_label.setText("Отрывки по " + format_hms(self._duration_sec))
            message = str(info.get("message") or "Ошибка записи")
            self._set_rec_status(message, "error")
            self._log(message)
            self.open_folder_btn.setEnabled(bool(self._last_saved_path and self._last_saved_path.exists()))
        self._auto_stop_reason = ""
        self._update_motion_status()

    def _on_duration_changed(self, value: int) -> None:
        self._duration_sec = int(value) * 60
        if self._rec_ui_state == "idle":
            self.progress_bar.setValue(0)
            self.elapsed_label.setText("Прошло: 00:00")
            self.remaining_label.setText("Отрывки по " + format_hms(self._duration_sec))

    # =====================================================================
    # Кодек, режим записи и детектор движения
    # =====================================================================
    def _update_record_settings_enabled(self, enabled: bool | None = None) -> None:
        """Поля настроек записи активны только вне записи; качество — только при перекодировании."""
        if enabled is None:
            enabled = self._rec_ui_state == "idle"
        self.folder_edit.setEnabled(enabled)
        self.browse_btn.setEnabled(enabled)
        self.duration_spin.setEnabled(enabled)
        self.codec_combo.setEnabled(enabled)
        self.quality_combo.setEnabled(enabled and self._codec_value() != "copy")
        self.mode_combo.setEnabled(enabled)
        self.hold_spin.setEnabled(enabled and self._is_motion_mode())
        self.sensitivity_slider.setEnabled(enabled)

    def _idle_record_tooltip(self, disabled_reason: str = "") -> str:
        if disabled_reason:
            return disabled_reason
        if self._is_motion_mode():
            return (
                "Запись начнётся автоматически при движении в кадре.\n"
                "Нажмите, чтобы начать запись вручную (она пойдёт до нажатия «Остановить запись»)."
            )
        return ""

    def _on_codec_changed(self, *_args) -> None:
        self._update_record_settings_enabled()
        if self._loading_config:
            return
        codec = self._codec_value()
        if codec == "copy":
            self._log("Видеокодек: без перекодирования (видео как с камеры).")
        else:
            name = "H.264" if codec == "h264" else "H.265 (HEVC)"
            self._log(
                f"Видеокодек: {name}, качество «{self.quality_combo.currentText().lower()}» "
                "(запись с перекодированием)."
            )

    def _on_quality_changed(self, *_args) -> None:
        if self._loading_config:
            return
        codec = self._codec_value()
        if codec == "copy":
            return
        name = "H.264" if codec == "h264" else "H.265 (HEVC)"
        self._log(f"Качество перекодирования: {name}, «{self.quality_combo.currentText().lower()}».")

    def _on_mode_changed(self, *_args) -> None:
        self._update_record_settings_enabled()
        if self._loading_config:
            return
        motion = self._is_motion_mode()
        if motion:
            self._log(
                f"Режим записи: по движению (пауза после движения {self.hold_spin.value()} с, "
                f"чувствительность {self.sensitivity_slider.value()})."
            )
        else:
            self._log("Режим записи: непрерывный.")
        if self._rec_ui_state == "idle" and self._preview is not None and self._preview_state == "live":
            self.record_btn.setToolTip(self._idle_record_tooltip())
        self._refresh_live_badge()
        self._update_motion_status()
        if motion and self._motion_active and self._preview_state == "live" and self._rec_ui_state == "idle":
            self._motion_trigger(time.monotonic())

    def _on_hold_changed(self, value: int) -> None:
        if not self._loading_config and self._is_motion_mode():
            self._log(f"Пауза после движения: {int(value)} с.")
        self._update_motion_status()

    def _on_sensitivity_changed(self, value: int) -> None:
        value = clamp_sensitivity(value)
        self._detector.set_sensitivity(value)
        if self.sensitivity_value_label.text() != str(value):
            self.sensitivity_value_label.setText(str(value))
        percent = area_threshold_percent(value)
        self.sensitivity_slider.setToolTip(
            f"Чувствительность детектора движения: {value} из 100.\n"
            f"Срабатывание, когда между соседними кадрами меняется не менее {percent:.2f}% кадра.\n"
            "Чем выше чувствительность, тем меньшие изменения замечает детектор."
        )
        self._update_motion_status()

    # --- детектор движения --------------------------------------------------
    def _refresh_live_badge(self) -> None:
        """Бейдж в шапке, когда поток идёт, а запись не активна."""
        if self._rec_ui_state != "idle" or self._preview_state != "live":
            return
        if self._is_motion_mode():
            if self._motion_active:
                self._set_badge("motion", "● ДВИЖЕНИЕ")
            else:
                self._set_badge("live", "ОЖИДАНИЕ ДВИЖЕНИЯ")
        else:
            self._set_badge("live", "В ЭФИРЕ")

    def _set_motion_status(self, text: str, kind: str = "muted") -> None:
        if text == self._motion_status_text:
            return
        self._motion_status_text = text
        color = REC_STATUS_COLORS.get(kind, REC_STATUS_COLORS["muted"])
        self.motion_status_label.setText(text)
        self.motion_status_label.setStyleSheet(f"color: {color}; font-size: 8.5pt;")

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
        elif self._is_motion_mode() and self._rec_ui_state == "idle" and self._preview_state == "live":
            text += " · ожидание движения"
        self._set_motion_status(text, kind)

    def _reset_motion_state(self) -> None:
        """Сбросить индикацию движения (при отключении, обрыве потока, смене потока)."""
        self._motion_active = False
        self._motion_fraction = 0.0
        self._detector.reset()
        self.video.set_motion(False)
        self._update_motion_status()

    def _on_motion(self, active: bool, fraction: float) -> None:
        if self.sender() is not self._preview:
            return
        now = time.monotonic()
        self._motion_fraction = float(fraction)
        changed = active != self._motion_active
        if active:
            self._motion_active = True
            if self._is_motion_mode():
                self._motion_trigger(now)
        elif changed:
            self._motion_active = False
        if changed:
            self.video.set_motion(active)
            if active:
                self._log(
                    f"Движение обнаружено (изменилось {self._motion_fraction * 100:.1f}% кадра)."
                )
            else:
                self._log("Движение прекратилось.")
            self._refresh_live_badge()
            self._update_motion_status()
        elif active and self._motion_session:
            self._update_motion_status()

    def _motion_trigger(self, now: float) -> None:
        """Реакция на движение в режиме «По движению»: запуск или продление записи."""
        if not self._is_motion_mode():
            return
        hold = float(self.hold_spin.value())
        if self._rec_ui_state == "idle":
            if self._preview_state != "live" or now < self._motion_retry_after:
                return
            if not self._start_recording(auto=True):
                # Настройки/папка/диск не дали начать запись — не повторяем попытку каждые полкадра.
                self._motion_retry_after = now + 5.0
            return
        if self._motion_session and self._rec_ui_state in ("starting", "recording", "reconnecting"):
            self._motion_deadline = now + hold

    def _on_motion_tick(self) -> None:
        if self._motion_session and self._rec_ui_state == "starting":
            # ffmpeg ещё подключается к камере — запись фактически не началась,
            # поэтому паузу после движения пока не отсчитываем.
            self._update_motion_status(float(self.hold_spin.value()))
        elif self._motion_session and self._rec_ui_state in ("recording", "reconnecting"):
            remaining = self._motion_deadline - time.monotonic()
            if remaining <= 0:
                self._auto_stop_reason = "движение прекратилось — запись остановлена"
                self._log("Запись остановлена автоматически: " + self._auto_stop_reason)
                self._stop_recording(auto=True)
            else:
                self._update_motion_status(remaining)
        elif self._rec_ui_state == "idle":
            self._update_motion_status()

    # =====================================================================
    # Папка и проводник
    # =====================================================================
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

    def _on_open_folder_clicked(self) -> None:
        path = self._last_saved_path
        if path is not None and path.exists():
            try:
                subprocess.Popen(["explorer", "/select,", str(path)])
                return
            except OSError:
                pass
        folder_text = self.folder_edit.text().strip() or default_video_dir()
        folder = Path(folder_text)
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    # =====================================================================
    # Полноэкранный режим
    # =====================================================================
    def _toggle_fullscreen(self) -> None:
        if self._fullscreen:
            self._exit_fullscreen()
        else:
            self._enter_fullscreen()

    def _enter_fullscreen(self) -> None:
        self._was_maximized = self.isMaximized()
        self.header_widget.setVisible(False)
        self.right_scroll.setVisible(False)
        self.video_footer.setVisible(False)
        self.root_layout.setContentsMargins(0, 0, 0, 0)
        self.root_layout.setSpacing(0)
        self.video_card.layout().setContentsMargins(0, 0, 0, 0)
        self.video_card.layout().setSpacing(0)
        self.video_card.setStyleSheet("QFrame#card { border: none; border-radius: 0; background: #05090f; }")
        self._fullscreen = True
        self.showFullScreen()

    def _exit_fullscreen(self) -> None:
        self.header_widget.setVisible(True)
        self.right_scroll.setVisible(True)
        self.video_footer.setVisible(True)
        self.root_layout.setContentsMargins(16, 14, 16, 14)
        self.root_layout.setSpacing(12)
        self.video_card.layout().setContentsMargins(8, 8, 8, 8)
        self.video_card.layout().setSpacing(6)
        self.video_card.setStyleSheet("")
        self._fullscreen = False
        if self._was_maximized:
            self.showMaximized()
        else:
            self.showNormal()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape and self._fullscreen:
            self._exit_fullscreen()
            event.accept()
            return
        super().keyPressEvent(event)

    # =====================================================================
    # Закрытие
    # =====================================================================
    def _shutdown_workers(self) -> None:
        if self._detect is not None:
            worker = self._detect
            self._detect = None
            worker.cancel()
            if not worker.wait(1200):
                worker.terminate()
                worker.wait(1000)
        worker = self._preview
        self._preview = None
        if worker is not None:
            worker.stop()
            if not worker.wait(2000):
                worker.terminate()
                worker.wait(1000)
        for zombie in list(self._zombies):
            zombie.stop() if hasattr(zombie, "stop") else None
            if zombie.isRunning():
                zombie.terminate()
                zombie.wait(1000)
        self._zombies.clear()

    def closeEvent(self, event) -> None:  # noqa: N802
        if self.recorder.is_busy:
            answer = QMessageBox.question(
                self,
                "Идёт запись",
                "Идёт запись видео. Остановить запись и выйти из программы?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.recorder.stop_and_wait(8000)
        self._save_settings()
        self._shutdown_workers()
        self.recorder.shutdown()
        event.accept()
