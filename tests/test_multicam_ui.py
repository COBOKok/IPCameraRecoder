"""Тесты интерфейса и контроллеров MultiCamRecorder (без камеры).

Запуск: python -m unittest tests.test_multicam_ui -v
Окно создаётся в offscreen-режиме; сеть и ffmpeg не требуются.
"""
from __future__ import annotations

import os
import shutil
import sys
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402

from multicam_app.app import create_app  # noqa: E402
from multicam_app.camera_controller import CameraController  # noqa: E402
from multicam_app.camera_dialog import CameraSettingsDialog  # noqa: E402
from multicam_app.config import AppConfig, FtpConfig, load_config, make_camera  # noqa: E402
from multicam_app.ftp_dialog import FtpSettingsDialog  # noqa: E402
from multicam_app.main_window import MainWindow  # noqa: E402


class WorkspaceTemp:
    def __enter__(self) -> Path:
        self.path = ROOT / f"_test_multicam_ui_{uuid.uuid4().hex[:10]}"
        self.path.mkdir(parents=True, exist_ok=True)
        return self.path

    def __exit__(self, exc_type, exc, tb) -> None:
        shutil.rmtree(self.path, ignore_errors=True)


def wait_until(predicate, timeout_ms: int = 4000) -> bool:
    app = create_app([])
    loop = QEventLoop()
    timer = QTimer()
    timer.setInterval(20)
    timer.timeout.connect(lambda: loop.quit() if predicate() else None)
    timer.start()
    QTimer.singleShot(timeout_ms, loop.quit)
    if not predicate():
        loop.exec()
    timer.stop()
    app.processEvents()
    return bool(predicate())


class ControllerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = create_app([])
        self.tmpctx = WorkspaceTemp()
        self.tmp = self.tmpctx.__enter__()
        self.controllers: list[CameraController] = []

    def tearDown(self) -> None:
        for controller in self.controllers:
            controller.shutdown()
        self.app.processEvents()
        self.tmpctx.__exit__(None, None, None)

    def make(self, index: int) -> CameraController:
        camera = make_camera(index)
        camera.folder = str(self.tmp / f"cam{index}")
        controller = CameraController(camera, None, None)
        self.controllers.append(controller)
        return controller

    def test_each_camera_has_independent_mode_and_settings(self) -> None:
        first = self.make(1)
        second = self.make(2)
        self.assertTrue(first.set_record_mode("motion"))
        self.assertEqual(first.cfg.record_mode, "motion")
        self.assertEqual(second.cfg.record_mode, "continuous")
        new_cfg = make_camera(1)
        new_cfg.id = first.cfg.id
        new_cfg.name = first.cfg.name
        new_cfg.folder = first.cfg.folder
        new_cfg.motion_sensitivity = 77
        new_cfg.record_mode = "motion"
        self.assertTrue(first.update_config(new_cfg))
        self.assertEqual(first._detector.sensitivity, 77)
        self.assertEqual(second._detector.sensitivity, 50)
        self.assertEqual(second.cfg.record_mode, "continuous")

    def test_connection_fields_locked_while_preview_active(self) -> None:
        controller = self.make(1)
        controller._preview = object()
        try:
            changed_host = make_camera(1)
            changed_host.id = controller.cfg.id
            changed_host.folder = controller.cfg.folder
            changed_host.host = "10.9.9.9"
            self.assertFalse(controller.update_config(changed_host))
            changed_sensitivity = make_camera(1)
            changed_sensitivity.id = controller.cfg.id
            changed_sensitivity.folder = controller.cfg.folder
            changed_sensitivity.motion_sensitivity = 85
            self.assertTrue(controller.update_config(changed_sensitivity))
            self.assertEqual(controller.cfg.host, "192.168.1.196")
            self.assertEqual(controller.cfg.motion_sensitivity, 85)
        finally:
            controller._preview = None

    def test_motion_trigger_only_in_motion_mode_and_per_camera(self) -> None:
        first = self.make(1)
        second = self.make(2)
        first._preview_state = "live"
        second._preview_state = "live"
        first._start_recording = Mock(return_value=True)
        second._start_recording = Mock(return_value=True)
        first._motion_trigger(time.monotonic())
        second._motion_trigger(time.monotonic())
        first._start_recording.assert_not_called()
        second._start_recording.assert_not_called()
        first.set_record_mode("motion")
        first._motion_trigger(time.monotonic())
        first._start_recording.assert_called_once_with(auto=True)
        second._start_recording.assert_not_called()
        second.set_record_mode("motion")
        second._motion_trigger(time.monotonic())
        second._start_recording.assert_called_once_with(auto=True)

    def test_recording_locks_only_that_camera(self) -> None:
        first = self.make(1)
        second = self.make(2)
        first._rec_ui_state = "recording"
        self.assertFalse(first.settings_enabled)
        self.assertFalse(first.mode_button_enabled)
        self.assertFalse(first.connect_button_enabled)
        self.assertTrue(first.record_button_enabled)
        self.assertIn("Остановить", first.record_button_text)
        self.assertTrue(second.settings_enabled)
        self.assertTrue(second.mode_button_enabled)
        first._rec_ui_state = "idle"

    def test_failed_start_pauses_preview_and_retries_recording(self) -> None:
        controller = self.make(1)

        class FakePreview:
            def __init__(self) -> None:
                self.stopped = False
                self.deleted = False

            def stop(self) -> None:
                self.stopped = True

            def wait(self, _timeout_ms: int) -> bool:
                return True

            def deleteLater(self) -> None:
                self.deleted = True

        fake = FakePreview()
        logs: list[str] = []
        controller.log.connect(logs.append)
        controller._preview = fake
        controller._preview_state = "live"
        controller._rec_ui_state = "recording"
        controller._recording_logged = False
        controller.recorder._last_problem = "Камера отклонила второе подключение"

        controller._on_rec_state("reconnecting")

        self.assertEqual(controller.rec_ui_state, "reconnecting")
        self.assertEqual(controller.preview_state, "paused")
        self.assertIsNone(controller._preview)
        self.assertTrue(controller._preview_paused_for_recording)
        self.assertTrue(fake.stopped)
        self.assertTrue(fake.deleted)
        self.assertIn("приостановлен", controller.placeholder_title.lower())
        self.assertIn("предпросмотр приостановлен", controller.rec_status_text.lower())
        self.assertTrue(any("Приостанавливаю предпросмотр" in line for line in logs))

        controller.connect_camera = Mock()
        controller._on_rec_finished({"ok": False, "message": "остановлено для теста"})
        self.assertFalse(controller._preview_paused_for_recording)
        controller.connect_camera.assert_called_once()

    def test_reconnect_after_progress_does_not_pause_preview(self) -> None:
        controller = self.make(1)
        fake = Mock()
        controller._preview = fake
        controller._preview_state = "live"
        controller._rec_ui_state = "recording"
        controller._recording_logged = True
        controller._on_rec_state("reconnecting")
        self.assertEqual(controller.rec_ui_state, "reconnecting")
        self.assertEqual(controller.preview_state, "live")
        self.assertIs(controller._preview, fake)
        self.assertFalse(controller._preview_paused_for_recording)
        self.assertIn("Связь с камерой потеряна", controller.rec_status_text)
        fake.stop.assert_not_called()
        controller._preview = None

    def test_failed_start_pauses_preview_even_while_it_is_reconnecting(self) -> None:
        controller = self.make(1)
        fake = Mock()
        fake.finished = Mock()
        fake.wait.return_value = True
        controller._preview = fake
        controller._preview_state = "reconnecting"
        controller._rec_ui_state = "recording"
        controller._recording_logged = False
        controller._on_rec_state("reconnecting")
        self.assertTrue(controller._preview_paused_for_recording)
        self.assertEqual(controller.preview_state, "paused")
        self.assertIsNone(controller._preview)
        fake.stop.assert_called_once()
        fake.deleteLater.assert_called_once()

    def test_output_file_error_does_not_pause_preview(self) -> None:
        controller = self.make(1)
        fake = Mock()
        controller._preview = fake
        controller._preview_state = "live"
        controller._rec_ui_state = "recording"
        controller._recording_logged = False
        controller.recorder._last_problem = (
            "Failed to open segment 'C:/video/out_000.mp4': Permission denied"
        )
        controller.recorder._last_problem_is_output = True
        controller._on_rec_state("reconnecting")
        self.assertFalse(controller._preview_paused_for_recording)
        self.assertIs(controller._preview, fake)
        self.assertEqual(controller.preview_state, "live")
        self.assertIn("Ошибка записи файла", controller.rec_status_text)
        self.assertEqual(controller.badge_state, "error")
        fake.stop.assert_not_called()
        controller._rec_ui_state = "idle"
        controller._preview = None

    def test_motion_pause_is_not_counted_before_recording_starts(self) -> None:
        controller = self.make(1)
        controller.set_record_mode("motion")
        controller._motion_session = True
        controller._rec_ui_state = "reconnecting"
        controller._recording_logged = False
        controller._motion_deadline = time.monotonic() - 100.0
        controller._stop_recording = Mock()
        controller._on_motion_tick()
        controller._stop_recording.assert_not_called()
        controller._recording_logged = True
        controller._on_motion_tick()
        controller._stop_recording.assert_called_once_with(auto=True)


class UiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = create_app([])
        self.tmpctx = WorkspaceTemp()
        self.tmp = self.tmpctx.__enter__()
        self.windows: list[MainWindow] = []

    def tearDown(self) -> None:
        for window in self.windows:
            for controller in list(window._controllers.values()):
                if controller._rec_ui_state != "idle":
                    controller._rec_ui_state = "idle"
            window.close()
        self.app.processEvents()
        self.tmpctx.__exit__(None, None, None)

    def make_window(self, camera_count: int = 2) -> MainWindow:
        cameras = []
        for index in range(1, camera_count + 1):
            camera = make_camera(index)
            camera.folder = str(self.tmp / f"cam{index}")
            cameras.append(camera)
        cfg = AppConfig(cameras=cameras, ftp=FtpConfig())
        window = MainWindow(
            config=cfg,
            config_path=self.tmp / "settings.json",
            ffmpeg=None,
        )
        window.show()
        self.app.processEvents()
        self.windows.append(window)
        return window

    def test_cards_and_mode_switch_saved_per_camera(self) -> None:
        window = self.make_window(2)
        self.assertEqual(len(window._controllers), 2)
        self.assertEqual(len(window._cards), 2)
        self.assertIn("Камер: 2", window.summary_label.text())
        ids = list(window._controllers)
        first_card = window.card_for(ids[0])
        second_card = window.card_for(ids[1])
        self.assertEqual(first_card.mode_combo.currentData(), "continuous")
        second_card.mode_combo.setCurrentIndex(second_card.mode_combo.findData("motion"))
        self.app.processEvents()
        self.assertEqual(window.controller_for(ids[0]).cfg.record_mode, "continuous")
        self.assertEqual(window.controller_for(ids[1]).cfg.record_mode, "motion")
        saved = load_config(self.tmp / "settings.json")
        self.assertEqual([c.record_mode for c in saved.cameras], ["continuous", "motion"])
        self.assertIn("по движению: 1", window.summary_label.text())

    def test_recording_lock_is_per_card(self) -> None:
        window = self.make_window(2)
        ids = list(window._controllers)
        first = window.controller_for(ids[0])
        first_card = window.card_for(ids[0])
        second_card = window.card_for(ids[1])
        first._rec_ui_state = "recording"
        first.state_changed.emit()
        self.app.processEvents()
        self.assertFalse(first_card.settings_btn.isEnabled())
        self.assertFalse(first_card.mode_combo.isEnabled())
        self.assertFalse(first_card.connect_btn.isEnabled())
        self.assertTrue(first_card.record_btn.isEnabled())
        self.assertIn("Остановить", first_card.record_btn.text())
        self.assertTrue(second_card.settings_btn.isEnabled())
        self.assertTrue(second_card.mode_combo.isEnabled())
        first._rec_ui_state = "idle"
        first.state_changed.emit()
        self.app.processEvents()
        self.assertTrue(first_card.settings_btn.isEnabled())

    def test_empty_camera_list_is_kept(self) -> None:
        window = MainWindow(
            config=AppConfig(cameras=[], ftp=FtpConfig()),
            config_path=self.tmp / "empty.json",
            ffmpeg=None,
        )
        window.show()
        self.windows.append(window)
        self.app.processEvents()
        self.assertEqual(window._controllers, {})
        self.assertFalse(window._empty_widget.isHidden())
        window.close()
        self.assertEqual(load_config(self.tmp / "empty.json").cameras, [])

    def test_camera_dialog_locks_connection_only_when_open(self) -> None:
        camera = make_camera(1)
        camera.folder = str(self.tmp / "cam")
        dialog = CameraSettingsDialog(
            camera,
            None,
            allow_delete=True,
            connection_enabled=False,
            recording_enabled=True,
            parent=None,
        )
        self.assertFalse(dialog.host_edit.isEnabled())
        self.assertFalse(dialog.detect_btn.isEnabled())
        self.assertTrue(dialog.folder_edit.isEnabled())
        self.assertTrue(dialog.sensitivity_slider.isEnabled())
        self.assertFalse(dialog.connection_lock_label.isHidden())
        dialog.name_edit.setText("Вход")
        dialog.sensitivity_slider.setValue(80)
        dialog._on_save_clicked()
        result = dialog.result_config()
        self.assertIsNotNone(result)
        self.assertEqual(result.name, "Вход")
        self.assertEqual(result.motion_sensitivity, 80)
        self.assertEqual(result.host, camera.host)
        dialog.close()

    def test_ftp_dialog_collects_settings_and_normalizes(self) -> None:
        dialog = FtpSettingsDialog(FtpConfig(), manager=None)
        dialog.enabled_check.setChecked(True)
        dialog.host_edit.setText("ftp.example.ru")
        dialog.port_spin.setValue(2121)
        dialog.user_edit.setText("camera")
        dialog.pass_edit.setText("secret")
        dialog.remember_check.setChecked(False)
        dialog.tls_check.setChecked(True)
        dialog.passive_check.setChecked(False)
        dialog.remote_dir_edit.setText("video//cam/")
        dialog.timeout_spin.setValue(30)
        dialog._on_save_clicked()
        result = dialog.result_config()
        self.assertIsNotNone(result)
        self.assertTrue(result.enabled)
        self.assertEqual(result.host, "ftp.example.ru")
        self.assertEqual(result.port, 2121)
        self.assertEqual(result.username, "camera")
        self.assertEqual(result.password, "secret")
        self.assertFalse(result.remember_password)
        self.assertTrue(result.use_tls)
        self.assertFalse(result.passive)
        self.assertEqual(result.remote_dir, "/video/cam")
        self.assertEqual(result.timeout_sec, 30)
        dialog.close()

    def test_only_motion_segments_are_sent_to_ftp(self) -> None:
        window = self.make_window(1)
        cid = next(iter(window._controllers))
        controller = window.controller_for(cid)
        uploaded: list[tuple] = []

        def fake_upload(cfg, path, remote):
            uploaded.append((cfg.host, Path(path).name, remote))
            return "/video/" + remote

        window.cfg.ftp = FtpConfig(enabled=True, host="ftp.local", remote_dir="/video")
        window._ftp_manager._upload_func = fake_upload
        motion_file = self.tmp / "motion_001.mp4"
        motion_file.write_bytes(b"motion")
        manual_file = self.tmp / "manual_001.mp4"
        manual_file.write_bytes(b"manual")
        window._on_segment_saved(cid, {"path": str(motion_file), "index": 1}, True)
        self.assertTrue(wait_until(lambda: window._ftp_manager.uploaded_count == 1))
        window._on_segment_saved(cid, {"path": str(manual_file), "index": 1}, False)
        self.app.processEvents()
        self.assertEqual(window._ftp_manager.uploaded_count, 1)
        self.assertEqual(window._ftp_manager.pending_count, 0)
        self.assertEqual(len(uploaded), 1)
        self.assertEqual(uploaded[0][0], "ftp.local")
        self.assertEqual(uploaded[0][1], "motion_001.mp4")
        self.assertTrue(uploaded[0][2].startswith("Камера_1_"))
        self.assertIn("отправлен motion_001.mp4", "\n".join(window._log_lines))
        # Отправка выключена — файл не ставится в очередь.
        window.cfg.ftp.enabled = False
        other_file = self.tmp / "motion_002.mp4"
        other_file.write_bytes(b"motion2")
        window._on_segment_saved(cid, {"path": str(other_file), "index": 2}, True)
        self.app.processEvents()
        self.assertEqual(window._ftp_manager.uploaded_count, 1)
        self.assertEqual(controller.cfg.record_mode, "continuous")


if __name__ == "__main__":
    unittest.main()
