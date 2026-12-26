"""Точка входа приложения."""
from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from . import APP_NAME, __version__
from .config import resource_path
from .main_window import MainWindow
from .theme import apply_theme


def create_app(argv: list[str] | None = None) -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication(list(sys.argv if argv is None else argv))
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName("IP-камера — просмотр и запись")
    app.setOrganizationName(APP_NAME)
    apply_theme(app)
    icon_path = resource_path("assets/icon.ico")
    if icon_path.is_file():
        app.setWindowIcon(QIcon(str(icon_path)))
    return app


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv if argv is None else argv)
    if "--version" in args:
        print(f"IPCameraRecorder {__version__}")
        return 0
    if "--smoke-test" in args:
        index = args.index("--smoke-test")
        report = args[index + 1] if index + 1 < len(args) else str(Path.cwd() / "smoke_report.json")
        from .smoke import run_smoke_test

        return run_smoke_test(report)

    if os.name == "nt":
        try:
            # Отдельная запись в панели задач, чтобы использовалась своя иконка.
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(f"{APP_NAME}.1")
        except Exception:
            pass

    app = create_app(args)
    window = MainWindow()
    window.show()
    return app.exec()
