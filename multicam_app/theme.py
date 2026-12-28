"""Тёмная тема оформления приложения."""
from __future__ import annotations

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QWidget

from .config import resource_path

QSS = """
* {
    font-family: "Segoe UI";
    font-size: 10pt;
    color: #e5e7eb;
}
QMainWindow, QWidget#root, QDialog, QWidget#dialogRoot {
    background: #0b1220;
}
QFrame#card, QFrame#cameraCard {
    background: #111a2b;
    border: 1px solid #1f2c44;
    border-radius: 12px;
}
QFrame#cameraCard {
    background: #101928;
}
QFrame#emptyState {
    background: #111a2b;
    border: 1px dashed #2b3d5c;
    border-radius: 12px;
}
QLabel#cameraName {
    font-size: 11pt;
    font-weight: 700;
    color: #f1f5f9;
}
QLabel#summary {
    font-size: 8.5pt;
    color: #7c8da6;
}
QLabel#sectionHint {
    font-size: 8.5pt;
    color: #8fa1ba;
}
QLabel#errorText {
    color: #f87171;
    font-size: 8.5pt;
}
QLabel#okText {
    color: #34d399;
    font-size: 8.5pt;
}
QTabWidget::pane {
    border: 1px solid #1f2c44;
    border-radius: 8px;
    background: #0f1727;
    top: -1px;
}
QTabBar::tab {
    background: #111a2b;
    color: #8fa1ba;
    border: 1px solid #1f2c44;
    border-bottom: none;
    border-top-left-radius: 7px;
    border-top-right-radius: 7px;
    padding: 7px 16px;
    margin-right: 3px;
}
QTabBar::tab:selected {
    background: #1b2942;
    color: #f1f5f9;
}
QTabBar::tab:hover {
    color: #e5e7eb;
}
QLabel#appTitle {
    font-size: 19pt;
    font-weight: 700;
    color: #f8fafc;
}
QLabel#appSubtitle {
    font-size: 9.5pt;
    color: #8fa1ba;
}
QLabel#cardTitle {
    font-size: 10.5pt;
    font-weight: 600;
    color: #f1f5f9;
}
QLabel#fieldLabel {
    font-size: 8.5pt;
    color: #8fa1ba;
}
QLabel#muted {
    font-size: 8.5pt;
    color: #7c8da6;
}
QLabel#infoLabel {
    font-size: 9.5pt;
    color: #a9b8cc;
}
QLabel#badge {
    border-radius: 12px;
    padding: 5px 13px;
    font-size: 8.5pt;
    font-weight: 700;
    letter-spacing: 0.5px;
}
QLabel#badge[state="idle"] {
    background: #1b2638;
    color: #94a3b8;
}
QLabel#badge[state="connecting"] {
    background: #3f2d0b;
    color: #fbbf24;
}
QLabel#badge[state="live"] {
    background: #063d2b;
    color: #34d399;
}
QLabel#badge[state="recording"] {
    background: #4c1010;
    color: #f87171;
}
QLabel#badge[state="motion"] {
    background: #78350f;
    color: #fde68a;
}
QLabel#badge[state="error"] {
    background: #4c1010;
    color: #fca5a5;
}

QLineEdit, QSpinBox, QComboBox, QPlainTextEdit {
    background: #0b1322;
    border: 1px solid #263550;
    border-radius: 7px;
    padding: 6px 8px;
    color: #e5e7eb;
    selection-background-color: #2563eb;
    selection-color: #ffffff;
}
QLineEdit:hover, QSpinBox:hover, QComboBox:hover {
    border-color: #33486b;
}
QLineEdit:focus, QSpinBox:focus, QComboBox:focus {
    border: 1px solid #3b82f6;
}
QLineEdit:disabled, QSpinBox:disabled, QComboBox:disabled {
    color: #64748b;
    background: #0d1626;
    border-color: #1c2940;
}
QLineEdit#urlEdit {
    font-family: "Consolas";
    font-size: 8.5pt;
    padding: 5px 7px;
}
QComboBox QAbstractItemView {
    background: #111a2b;
    border: 1px solid #2b3d5c;
    selection-background-color: #1d4ed8;
    selection-color: #ffffff;
    outline: none;
    padding: 2px;
}
QSpinBox {
    padding-right: 24px;
}
QSpinBox::up-button {
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 22px;
    border-left: 1px solid #263550;
    border-top-right-radius: 7px;
    background: #16233a;
}
QSpinBox::down-button {
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 22px;
    border-left: 1px solid #263550;
    border-bottom-right-radius: 7px;
    background: #16233a;
}
QSpinBox::up-button:hover, QSpinBox::down-button:hover {
    background: #243655;
}
QSpinBox::up-button:pressed, QSpinBox::down-button:pressed {
    background: #0f1a2c;
}
QSpinBox::up-button:disabled, QSpinBox::down-button:disabled {
    background: #101a2b;
}
QSpinBox::up-arrow {
    image: url(__ARROW_UP__);
    width: 9px;
    height: 9px;
}
QSpinBox::down-arrow {
    image: url(__ARROW_DOWN__);
    width: 9px;
    height: 9px;
}
QSpinBox::up-arrow:disabled, QSpinBox::up-arrow:off {
    image: url(__ARROW_UP__);
}
QSpinBox::down-arrow:disabled, QSpinBox::down-arrow:off {
    image: url(__ARROW_DOWN__);
}

QSlider::groove:horizontal {
    height: 5px;
    background: #0b1322;
    border: 1px solid #263550;
    border-radius: 3px;
}
QSlider::sub-page:horizontal {
    background: #2563eb;
    border: 1px solid #2563eb;
    border-radius: 3px;
}
QSlider::add-page:horizontal {
    background: #0b1322;
    border: 1px solid #263550;
    border-radius: 3px;
}
QSlider::handle:horizontal {
    background: #e5e7eb;
    border: 1px solid #93c5fd;
    width: 12px;
    height: 12px;
    margin: -6px 0;
    border-radius: 8px;
}
QSlider::handle:horizontal:hover {
    background: #ffffff;
    border-color: #60a5fa;
}
QSlider::handle:horizontal:disabled {
    background: #64748b;
    border-color: #334155;
}
QSlider::sub-page:horizontal:disabled {
    background: #1e3a5f;
    border-color: #1e3a5f;
}

QCheckBox {
    spacing: 7px;
    color: #a9b8cc;
    font-size: 9pt;
}
QCheckBox::indicator {
    width: 15px;
    height: 15px;
    border: 1px solid #3b4d6b;
    border-radius: 4px;
    background: #0b1322;
}
QCheckBox::indicator:hover {
    border-color: #3b82f6;
}
QCheckBox::indicator:checked {
    background: #2563eb;
    border-color: #2563eb;
    image: url(__CHECK_ICON__);
}
QCheckBox:disabled {
    color: #5b6b82;
}

QPushButton {
    background: #1b2942;
    border: 1px solid #2b3d5c;
    border-radius: 8px;
    padding: 7px 12px;
    color: #e5e7eb;
    font-weight: 600;
}
QPushButton:hover {
    background: #243655;
    border-color: #3a5075;
}
QPushButton:pressed {
    background: #16233a;
}
QPushButton:disabled {
    color: #5f7089;
    background: #131c2e;
    border-color: #1c2940;
}
QPushButton#primary {
    background: #2563eb;
    border-color: #2563eb;
    color: #ffffff;
}
QPushButton#primary:hover {
    background: #1d4ed8;
    border-color: #1d4ed8;
}
QPushButton#primary:pressed {
    background: #1e40af;
}
QPushButton#primary[connected="true"] {
    background: #3b1d24;
    border-color: #7f1d1d;
    color: #fca5a5;
}
QPushButton#primary[connected="true"]:hover {
    background: #4c1d24;
    border-color: #b91c1c;
}
QPushButton#primary:disabled {
    background: #16233a;
    border-color: #1c2940;
    color: #5f7089;
}
QPushButton#record {
    background: #dc2626;
    border-color: #dc2626;
    color: #ffffff;
    font-size: 11pt;
    font-weight: 700;
    padding: 11px 12px;
}
QPushButton#record:hover {
    background: #b91c1c;
    border-color: #b91c1c;
}
QPushButton#record:pressed {
    background: #991b1b;
}
QPushButton#record[recording="true"] {
    background: #7f1d1d;
    border-color: #ef4444;
    color: #fecaca;
}
QPushButton#record[recording="true"]:hover {
    background: #991b1b;
}
QPushButton#record:disabled {
    background: #2a1a20;
    border-color: #3a2028;
    color: #9a6670;
}
QPushButton#recordSmall {
    background: #dc2626;
    border-color: #dc2626;
    color: #ffffff;
    font-size: 9.5pt;
    font-weight: 700;
    padding: 7px 10px;
}
QPushButton#recordSmall:hover {
    background: #b91c1c;
    border-color: #b91c1c;
}
QPushButton#recordSmall:pressed {
    background: #991b1b;
}
QPushButton#recordSmall[recording="true"] {
    background: #7f1d1d;
    border-color: #ef4444;
    color: #fecaca;
}
QPushButton#recordSmall[recording="true"]:hover {
    background: #991b1b;
}
QPushButton#recordSmall:disabled {
    background: #2a1a20;
    border-color: #3a2028;
    color: #9a6670;
}
QPushButton#danger {
    background: #3b1d24;
    border-color: #7f1d1d;
    color: #fca5a5;
}
QPushButton#danger:hover {
    background: #4c1d24;
    border-color: #b91c1c;
}
QPushButton#link {
    background: transparent;
    border: none;
    color: #7dd3fc;
    font-weight: 600;
    padding: 2px 4px;
}
QPushButton#link:hover {
    color: #bae6fd;
    background: transparent;
}
QPushButton#link:disabled {
    color: #4b5c73;
    background: transparent;
}
QPushButton#flat {
    background: transparent;
    border: none;
    color: #8fa1ba;
    font-weight: 500;
    padding: 4px 8px;
}
QPushButton#flat:hover {
    color: #e5e7eb;
    background: #1b2942;
}

QProgressBar {
    background: #0b1322;
    border: 1px solid #263550;
    border-radius: 5px;
    min-height: 8px;
    max-height: 8px;
    text-align: center;
}
QProgressBar::chunk {
    background: #ef4444;
    border-radius: 4px;
}
QProgressBar#cameraProgress {
    min-height: 6px;
    max-height: 6px;
}

QPlainTextEdit#log {
    background: #0a101c;
    color: #9fb0c7;
    font-family: "Consolas";
    font-size: 8.5pt;
    border: 1px solid #1c2940;
    border-radius: 8px;
    padding: 4px 6px;
}

QScrollArea {
    background: transparent;
    border: none;
}
QScrollArea > QWidget > QWidget {
    background: transparent;
}
QScrollBar:vertical {
    background: transparent;
    width: 8px;
    margin: 2px;
}
QScrollBar::handle:vertical {
    background: #2b3d5c;
    border-radius: 4px;
    min-height: 24px;
}
QScrollBar::handle:vertical:hover {
    background: #3a5075;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent;
}
QScrollBar:horizontal {
    background: transparent;
    height: 8px;
}
QScrollBar::handle:horizontal {
    background: #2b3d5c;
    border-radius: 4px;
    min-width: 24px;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0px;
}
QToolTip {
    background: #1b2942;
    color: #e5e7eb;
    border: 1px solid #33486b;
    padding: 4px 6px;
}
QMessageBox {
    background: #111a2b;
}
"""


def apply_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor("#0b1220"))
    palette.setColor(QPalette.ColorRole.WindowText, QColor("#e5e7eb"))
    palette.setColor(QPalette.ColorRole.Base, QColor("#0b1322"))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor("#111a2b"))
    palette.setColor(QPalette.ColorRole.Text, QColor("#e5e7eb"))
    palette.setColor(QPalette.ColorRole.Button, QColor("#1b2942"))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor("#e5e7eb"))
    palette.setColor(QPalette.ColorRole.Highlight, QColor("#2563eb"))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor("#1b2942"))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor("#e5e7eb"))
    app.setPalette(palette)
    check_icon = resource_path("assets/check.png")
    arrow_up = resource_path("assets/arrow_up.png")
    arrow_down = resource_path("assets/arrow_down.png")
    qss = QSS.replace("__CHECK_ICON__", check_icon.as_posix() if check_icon.is_file() else "")
    qss = qss.replace("__ARROW_UP__", arrow_up.as_posix() if arrow_up.is_file() else "")
    qss = qss.replace("__ARROW_DOWN__", arrow_down.as_posix() if arrow_down.is_file() else "")
    app.setStyleSheet(qss)


def repolish(widget: QWidget) -> None:
    """Переприменить QSS после изменения динамического свойства."""
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()
