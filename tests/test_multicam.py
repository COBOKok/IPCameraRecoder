"""Модульные тесты MultiCamRecorder (без камеры).

Запуск: python -m unittest tests.test_multicam -v
Все временные файлы создаются в корне проекта (_test_multicam_*) и удаляются.
"""
from __future__ import annotations

import ftplib
import json
import os
import shutil
import sys
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from multicam_app.config import (  # noqa: E402
    AppConfig,
    CameraConfig,
    FtpConfig,
    app_data_dir,
    load_config,
    make_camera,
    normalize_remote_dir,
    save_config,
    settings_path,
)
from multicam_app.ftp_client import (  # noqa: E402
    connect_ftp,
    ensure_remote_dir,
    friendly_ftp_error,
    make_remote_name,
    upload_file,
)
from multicam_app.ftp_queue import FtpUploadManager  # noqa: E402
from multicam_app.recorder import Recorder  # noqa: E402


class WorkspaceTemp:
    """Временный каталог в корне проекта (в песочнице tempfile может быть закрыт)."""

    def __enter__(self) -> Path:
        self.path = ROOT / f"_test_multicam_{uuid.uuid4().hex[:10]}"
        self.path.mkdir(parents=True, exist_ok=True)
        return self.path

    def __exit__(self, exc_type, exc, tb) -> None:
        shutil.rmtree(self.path, ignore_errors=True)


def get_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def wait_until(predicate, timeout_ms: int = 4000) -> bool:
    app = get_app()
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


class ConfigTests(unittest.TestCase):
    def test_defaults_and_separate_paths(self) -> None:
        cfg = AppConfig()
        self.assertEqual(len(cfg.cameras), 1)
        cam = cfg.cameras[0]
        self.assertEqual(cam.name, "Камера 1")
        self.assertEqual(cam.host, "192.168.1.196")
        self.assertEqual(cam.video_codec, "copy")
        self.assertEqual(cam.record_mode, "continuous")
        self.assertFalse(cfg.ftp.enabled)
        self.assertTrue(cam.folder.endswith("MultiCam\\Камера 1"))
        with WorkspaceTemp() as tmp:
            with patch.dict(os.environ, {"APPDATA": str(tmp)}):
                path = settings_path()
                self.assertEqual(path, tmp / "MultiCamRecorder" / "settings.json")
                self.assertEqual(app_data_dir(), tmp / "MultiCamRecorder")

    def test_roundtrip_multiple_cameras_and_ftp(self) -> None:
        with WorkspaceTemp() as tmp:
            first = make_camera(1)
            first.host = "10.0.0.5"
            first.channel = 2
            first.password = "p@ss"
            first.video_codec = "h265"
            first.video_quality = "high"
            first.record_mode = "motion"
            first.motion_sensitivity = 73
            first.motion_hold_sec = 25
            first.folder = str(tmp / "one")
            second = make_camera(2)
            second.host = "10.0.0.6"
            second.manual_url = True
            second.url = "rtsp://10.0.0.6/custom"
            second.stream = 1
            second.video_codec = "h264"
            second.record_mode = "continuous"
            second.folder = str(tmp / "two")
            ftp = FtpConfig(
                enabled=True,
                host="ftp.example.ru",
                port=2121,
                username="cam",
                password="secret",
                use_tls=True,
                passive=False,
                remote_dir="video//cam/",
                timeout_sec=45,
            )
            cfg = AppConfig(cameras=[first, second], ftp=ftp)
            file = tmp / "settings.json"
            save_config(cfg, file)
            loaded = load_config(file)
            self.assertEqual(len(loaded.cameras), 2)
            self.assertEqual(loaded, cfg)
            raw = json.loads(file.read_text(encoding="utf-8"))
            self.assertEqual(raw["version"], 2)
            self.assertEqual([c["name"] for c in raw["cameras"]], ["Камера 1", "Камера 2"])
            self.assertEqual(raw["ftp"]["remote_dir"], "/video/cam")
            self.assertEqual(raw["cameras"][0]["password"], "p@ss")
            self.assertEqual(raw["ftp"]["password"], "secret")

    def test_unwritable_appdata_does_not_crash_startup(self) -> None:
        with WorkspaceTemp() as tmp:
            with patch.dict(os.environ, {"APPDATA": str(tmp)}):
                with patch("multicam_app.config.Path.mkdir", side_effect=PermissionError("denied")):
                    path = app_data_dir()
                    self.assertEqual(path, tmp / "MultiCamRecorder")
                    self.assertEqual(load_config().cameras[0].host, "192.168.1.196")

    def test_passwords_not_saved_when_unchecked(self) -> None:
        with WorkspaceTemp() as tmp:
            file = tmp / "settings.json"
            cam = make_camera(1)
            cam.password = "cam-secret"
            cam.remember_password = False
            ftp = FtpConfig(
                enabled=True,
                host="ftp.local",
                password="ftp-secret",
                remember_password=False,
            )
            save_config(AppConfig(cameras=[cam], ftp=ftp), file)
            raw = json.loads(file.read_text(encoding="utf-8"))
            self.assertEqual(raw["cameras"][0]["password"], "")
            self.assertEqual(raw["ftp"]["password"], "")
            loaded = load_config(file)
            self.assertEqual(loaded.cameras[0].password, "")
            self.assertEqual(loaded.ftp.password, "")

    def test_invalid_values_and_legacy_migration(self) -> None:
        with WorkspaceTemp() as tmp:
            file = tmp / "settings.json"
            file.write_text(
                json.dumps(
                    {
                        "host": "10.1.2.3",
                        "rtsp_port": 0,
                        "channel": -4,
                        "stream": 7,
                        "duration_min": 99,
                        "video_codec": "vp9",
                        "video_quality": "ultra",
                        "record_mode": "always",
                        "motion_sensitivity": 500,
                        "motion_hold_sec": 0,
                        "folder": str(tmp / "old"),
                    }
                ),
                encoding="utf-8",
            )
            legacy = load_config(file)
            self.assertEqual(len(legacy.cameras), 1)
            cam = legacy.cameras[0]
            self.assertEqual(cam.name, "Камера 1")
            self.assertEqual(cam.host, "10.1.2.3")
            self.assertEqual(cam.rtsp_port, 1)
            self.assertEqual(cam.channel, 1)
            self.assertEqual(cam.stream, 1)
            self.assertEqual(cam.duration_min, 10)
            self.assertEqual(cam.video_codec, "copy")
            self.assertEqual(cam.video_quality, "medium")
            self.assertEqual(cam.record_mode, "continuous")
            self.assertEqual(cam.motion_sensitivity, 100)
            self.assertEqual(cam.motion_hold_sec, 3)
            self.assertEqual(cam.folder, str(tmp / "old"))

            file.write_text(json.dumps({"cameras": []}), encoding="utf-8")
            self.assertEqual(load_config(file).cameras, [])

            file.write_text(
                json.dumps(
                    {
                        "cameras": [
                            {"id": "same", "name": "A"},
                            {"id": "same", "name": "B"},
                            {"name": "C"},
                        ],
                        "ftp": {"port": 0, "remote_dir": "../../video//x", "timeout_sec": 999},
                    }
                ),
                encoding="utf-8",
            )
            loaded = load_config(file)
            ids = [c.id for c in loaded.cameras]
            self.assertEqual(len(set(ids)), 3)
            self.assertEqual(loaded.ftp.port, 1)
            self.assertEqual(loaded.ftp.remote_dir, "/video/x")
            self.assertEqual(loaded.ftp.timeout_sec, 120)

            broken = tmp / "broken.json"
            broken.write_text("{not json", encoding="utf-8")
            default = load_config(broken)
            self.assertEqual(len(default.cameras), 1)
            self.assertEqual(default.cameras[0].host, "192.168.1.196")
            self.assertFalse(default.ftp.enabled)

            # save_config тоже нормализует значения.
            bad = AppConfig(
                cameras=[
                    CameraConfig(
                        name="  /weird  ",
                        rtsp_port=70000,
                        channel=0,
                        stream=-2,
                        duration_min=0,
                        video_codec="???",
                        video_quality="x",
                        record_mode="y",
                        motion_sensitivity=0,
                        motion_hold_sec=999,
                    )
                ],
                ftp=FtpConfig(port=70000, timeout_sec=0, remote_dir="a\\b/../c"),
            )
            save_config(bad, file)
            raw = json.loads(file.read_text(encoding="utf-8"))
            c = raw["cameras"][0]
            self.assertEqual(c["rtsp_port"], 65535)
            self.assertEqual(c["channel"], 1)
            self.assertEqual(c["stream"], 0)
            self.assertEqual(c["duration_min"], 1)
            self.assertEqual(c["video_codec"], "copy")
            self.assertEqual(c["video_quality"], "medium")
            self.assertEqual(c["record_mode"], "continuous")
            self.assertEqual(c["motion_sensitivity"], 1)
            self.assertEqual(c["motion_hold_sec"], 120)
            self.assertIn("weird", c["folder"])
            self.assertEqual(raw["ftp"]["remote_dir"], "/a/b/c")
            self.assertEqual(raw["ftp"]["timeout_sec"], 5)

    def test_remote_dir_normalization(self) -> None:
        self.assertEqual(normalize_remote_dir(""), "/")
        self.assertEqual(normalize_remote_dir("video/cam"), "/video/cam")
        self.assertEqual(normalize_remote_dir("/a/../b//c/"), "/a/b/c")
        self.assertEqual(normalize_remote_dir("..\\.."), "/")

    def test_make_camera_folders_are_safe(self) -> None:
        with WorkspaceTemp() as tmp:
            with patch.dict(os.environ, {"APPDATA": str(tmp)}):
                cam = make_camera(2)
                self.assertEqual(cam.name, "Камера 2")
                self.assertTrue(cam.folder.endswith("Камера 2"))
                bad = CameraConfig(name='A/B:C*D?"E')
                bad.folder = ""
                from multicam_app.config import normalize_camera

                norm = normalize_camera(bad)
                folder_name = Path(norm.folder).name
                self.assertNotIn("/", folder_name)
                self.assertNotIn(":", folder_name)
                self.assertNotIn("*", folder_name)


class FakeFTP:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.dirs = {"/"}
        self.cwd_path = "/"
        self.files: dict[str, bytes] = {}

    def cwd(self, path: str) -> None:
        self.calls.append(("cwd", path))
        if path not in self.dirs:
            raise ftplib.error_perm("550 no such dir")
        self.cwd_path = path

    def mkd(self, path: str) -> None:
        self.calls.append(("mkd", path))
        self.dirs.add(path)

    def storbinary(self, cmd: str, handle, blocksize: int = 8192) -> None:
        data = handle.read()
        self.calls.append(("stor", cmd, blocksize, len(data)))
        self.files[self.cwd_path.rstrip("/") + "/" + cmd.split(" ", 1)[1]] = data

    def pwd(self) -> str:
        return self.cwd_path

    def quit(self) -> None:
        self.calls.append(("quit",))

    def close(self) -> None:
        self.calls.append(("close",))


class FakeConnectFTP:
    instances: list["FakeConnectFTP"] = []

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.encoding = ""
        FakeConnectFTP.instances.append(self)

    def connect(self, host: str, port: int, timeout=None) -> None:
        self.calls.append(("connect", host, port, timeout))

    def login(self, user: str, password: str) -> None:
        self.calls.append(("login", user, password))

    def set_pasv(self, passive: bool) -> None:
        self.calls.append(("pasv", passive))

    def close(self) -> None:
        self.calls.append(("close",))

    def quit(self) -> None:
        self.calls.append(("quit",))

    def pwd(self) -> str:
        return "/"


class FakeConnectFTPTLS(FakeConnectFTP):
    def auth(self) -> None:
        self.calls.append(("auth",))

    def prot_p(self) -> None:
        self.calls.append(("prot_p",))


class FtpClientTests(unittest.TestCase):
    def test_upload_creates_dirs_and_stores_file(self) -> None:
        with WorkspaceTemp() as tmp:
            local = tmp / "camera_192.168.1.196_2026-12-28_10-00-00_001.mp4"
            local.write_bytes(b"video-bytes")
            fake = FakeFTP()
            cfg = FtpConfig(
                enabled=True,
                host="ftp.local",
                username="u",
                password="p",
                remote_dir="/video/cam",
            )
            remote = upload_file(cfg, local, make_remote_name("Вход 1", local), ftp_factory=lambda _cfg: fake)
            self.assertEqual(remote, "/video/cam/Вход_1_camera_192.168.1.196_2026-12-28_10-00-00_001.mp4")
            self.assertIn(("mkd", "/video"), fake.calls)
            self.assertIn(("mkd", "/video/cam"), fake.calls)
            self.assertIn(
                ("stor", "STOR Вход_1_camera_192.168.1.196_2026-12-28_10-00-00_001.mp4", 65536, 11),
                fake.calls,
            )
            self.assertIn(("quit",), fake.calls)
            self.assertIn(b"video-bytes", fake.files.values())
            stored = next(iter(fake.files))
            self.assertTrue(stored.endswith("_001.mp4"))
            self.assertIn("/video/cam/", stored)

    def test_upload_missing_file_and_no_host(self) -> None:
        cfg = FtpConfig(enabled=True, host="ftp.local")
        with self.assertRaises(FileNotFoundError):
            upload_file(cfg, ROOT / "_definitely_missing_file_.mp4", "x.mp4")
        with WorkspaceTemp() as tmp:
            local = tmp / "x.mp4"
            local.write_bytes(b"x")
            with self.assertRaises(ValueError):
                upload_file(FtpConfig(enabled=True, host=""), local, "x.mp4")

    def test_remote_name_is_safe(self) -> None:
        name = make_remote_name('Камера "1"/тест', 'C:\\tmp\\bad:name?.mp4')
        self.assertNotIn("/", name)
        self.assertNotIn("\\", name)
        self.assertNotIn(":", name)
        self.assertNotIn("?", name)
        self.assertTrue(name.endswith(".mp4"))

    def test_connect_plain_and_tls(self) -> None:
        FakeConnectFTP.instances.clear()
        with patch("multicam_app.ftp_client.ftplib.FTP", FakeConnectFTP):
            ftp = connect_ftp(
                FtpConfig(enabled=True, host="ftp.local", port=21, username="u", password="p", passive=False, timeout_sec=7)
            )
        self.assertIs(ftp, FakeConnectFTP.instances[0])
        self.assertEqual(ftp.encoding, "utf-8")
        self.assertEqual(
            ftp.calls,
            [
                ("connect", "ftp.local", 21, 7.0),
                ("login", "u", "p"),
                ("pasv", False),
            ],
        )

        FakeConnectFTPTLS.instances.clear()
        with patch("multicam_app.ftp_client.ftplib.FTP_TLS", FakeConnectFTPTLS):
            tls = connect_ftp(
                FtpConfig(enabled=True, host="ftp.local", use_tls=True, passive=True, timeout_sec=9)
            )
        self.assertEqual(
            tls.calls,
            [
                ("connect", "ftp.local", 21, 9.0),
                ("auth",),
                ("login", "", ""),
                ("prot_p",),
                ("pasv", True),
            ],
        )

    def test_connect_error_closes(self) -> None:
        class Broken(FakeConnectFTP):
            def login(self, user: str, password: str) -> None:
                self.calls.append(("login", user, password))
                raise ftplib.error_perm("530 Login incorrect")

        Broken.instances.clear()
        with patch("multicam_app.ftp_client.ftplib.FTP", Broken):
            with self.assertRaises(ftplib.error_perm):
                connect_ftp(FtpConfig(enabled=True, host="ftp.local", timeout_sec=5))
        self.assertIn(("close",), Broken.instances[0].calls)

    def test_friendly_errors(self) -> None:
        self.assertIn("логин или пароль", friendly_ftp_error(ftplib.error_perm("530 Login incorrect")))
        self.assertIn("нет доступа", friendly_ftp_error(ftplib.error_perm("550 Permission denied")))
        self.assertIn("файл", friendly_ftp_error(FileNotFoundError("x")))
        self.assertIn("время ожидания", friendly_ftp_error(TimeoutError()))
        self.assertIn("подключение", friendly_ftp_error(ConnectionRefusedError()))

    def test_ensure_remote_dir_existing(self) -> None:
        fake = FakeFTP()
        fake.dirs.add("/video")
        self.assertEqual(ensure_remote_dir(fake, "/video"), "/video")
        self.assertEqual(fake.calls, [("cwd", "/video")])

    def test_ensure_remote_dir_relative_only_server(self) -> None:
        class RelativeFake:
            def __init__(self) -> None:
                self.cwd_path = "/home/user"
                self.dirs = {"/home/user"}

            def cwd(self, path: str) -> None:
                if path.startswith("/"):
                    raise ftplib.error_perm("550 absolute path not allowed")
                new = self.cwd_path.rstrip("/") + "/" + path
                if new not in self.dirs:
                    raise ftplib.error_perm("550 no such dir")
                self.cwd_path = new

            def mkd(self, path: str) -> None:
                if path.startswith("/"):
                    raise ftplib.error_perm("550 absolute path not allowed")
                self.dirs.add(self.cwd_path.rstrip("/") + "/" + path)

            def pwd(self) -> str:
                return self.cwd_path

        fake = RelativeFake()
        self.assertEqual(ensure_remote_dir(fake, "/video/cam"), "/video/cam")
        self.assertEqual(fake.cwd_path, "/home/user/video/cam")
        self.assertIn("/home/user/video", fake.dirs)


class FtpQueueTests(unittest.TestCase):
    def setUp(self) -> None:
        get_app()

    def test_queue_sequential_and_failure_isolation(self) -> None:
        calls: list[tuple] = []

        def fake_upload(cfg, path, remote):
            calls.append((Path(path).name, cfg.host, remote))
            if "bad" in Path(path).name:
                raise RuntimeError("boom")
            return "/remote/" + remote

        with WorkspaceTemp() as tmp:
            files = []
            for name in ("good1.mp4", "bad.mp4", "good2.mp4"):
                path = tmp / name
                path.write_bytes(b"x" * 10)
                files.append(path)
            manager = FtpUploadManager(upload_func=fake_upload)
            results: list[tuple[str, bool]] = []
            logs: list[str] = []
            manager.upload_finished.connect(lambda path, ok: results.append((path, ok)))
            manager.log.connect(logs.append)
            cfg = FtpConfig(enabled=True, host="ftp.local", remote_dir="/video")
            try:
                self.assertFalse(manager.enqueue(files[0], "x.mp4", FtpConfig(enabled=False, host="ftp.local")))
                self.assertFalse(manager.enqueue(tmp / "missing.mp4", "x.mp4", cfg))
                self.assertTrue(manager.enqueue(files[0], "good1.mp4", cfg))
                self.assertTrue(manager.enqueue(files[1], "bad.mp4", cfg))
                self.assertTrue(manager.enqueue(files[2], "good2.mp4", cfg))
                self.assertFalse(manager.enqueue(files[2], "good2.mp4", cfg))
                self.assertTrue(
                    wait_until(lambda: manager.pending_count == 0 and len(results) == 3, 5000)
                )
            finally:
                manager.shutdown()
            self.assertEqual([Path(c[0]).name for c in calls], ["good1.mp4", "bad.mp4", "good2.mp4"])
            self.assertEqual(manager.uploaded_count, 2)
            self.assertEqual(manager.failed_count, 1)
            self.assertEqual(manager.last_error, "FTP: ошибка (boom)")
            self.assertEqual(results, [(str(files[0]), True), (str(files[1]), False), (str(files[2]), True)])
            self.assertIn("отправлен good2.mp4", "\n".join(logs))

    def test_status_text(self) -> None:
        manager = FtpUploadManager(upload_func=lambda cfg, path, remote: remote)
        try:
            self.assertIn("Очередь: 0", manager.status_text)
            self.assertIn("отправлено: 0", manager.status_text)
            self.assertIn("ошибок: 0", manager.status_text)
        finally:
            manager.shutdown()


class RecorderDiagnosticsTests(unittest.TestCase):
    def setUp(self) -> None:
        get_app()

    def test_real_output_error_is_not_masked_by_nothing_written(self) -> None:
        recorder = Recorder(None)
        recorder._stderr_tail = [
            "[segment @ 0x1] Failed to open segment 'C:/video/out_000.mp4': No such file or directory",
            "[out#0/segment @ 0x2] Could not write header (incorrect codec parameters ?): No such file or directory",
            "[out#0/segment @ 0x3] Nothing was written into output file, because at least one of its streams received no packets.",
        ]
        detail = recorder._last_error_detail()
        self.assertIn("Failed to open segment", detail)
        self.assertNotIn("Nothing was written", detail)

    def test_rtsp_error_is_still_recognized(self) -> None:
        recorder = Recorder(None)
        recorder._stderr_tail = [
            "[rtsp @ 0x1] method DESCRIBE failed: 401 Unauthorized",
            "[out#0/segment @ 0x2] Nothing was written into output file, because at least one of its streams received no packets.",
        ]
        self.assertIn("логин или пароль", recorder._last_error_detail())
if __name__ == "__main__":
    unittest.main()
