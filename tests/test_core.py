"""Модульные тесты без камеры: python -m unittest discover -s tests -v"""
from __future__ import annotations

import json
import socket
import struct
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from camera_app.config import (  # noqa: E402
    AppConfig,
    find_ffmpeg,
    load_config,
    save_config,
)
from camera_app.rtsp import (  # noqa: E402
    build_xiongmai_legacy_url,
    build_xiongmai_url,
    candidate_urls,
    friendly_rtsp_error,
    mask_url,
    tcp_check,
)
from camera_app.util import (  # noqa: E402
    format_hms,
    format_size,
    make_output_path,
    make_segment_prefix,
    mp4_duration,
)


class RtspTests(unittest.TestCase):
    def test_xiongmai_url_for_user_camera(self) -> None:
        url = build_xiongmai_url("192.168.1.196", 554, "admin", "", 1, 0)
        self.assertEqual(
            url,
            "rtsp://192.168.1.196:554/user=admin&password=&channel=1&stream=0.sdp?real_stream",
        )

    def test_xiongmai_url_encodes_password(self) -> None:
        url = build_xiongmai_url("10.0.0.5", 554, "admin", "a&b=c", 1, 1, real_stream=False)
        self.assertEqual(url, "rtsp://10.0.0.5:554/user=admin&password=a%26b%3Dc&channel=1&stream=1.sdp")
        self.assertIn("password=a%26b%3Dc", url)

    def test_legacy_url(self) -> None:
        self.assertEqual(
            build_xiongmai_legacy_url("192.168.1.196", 554, "admin", "", 1, 0),
            "rtsp://192.168.1.196:554/user=admin_password=_channel=1_stream=0.sdp?real_stream",
        )

    def test_candidates_start_with_xiongmai(self) -> None:
        cands = candidate_urls("192.168.1.196", 554, "admin", "", 1, 0)
        self.assertGreaterEqual(len(cands), 5)
        self.assertEqual(cands[0].url, build_xiongmai_url("192.168.1.196", 554, "admin", "", 1, 0))
        self.assertEqual(cands[0].kind, "xiongmai")
        self.assertTrue(any("Streaming/Channels/101" in c.url for c in cands))
        self.assertTrue(any("cam/realmonitor" in c.url for c in cands))
        self.assertTrue(all(c.url.startswith("rtsp://") for c in cands))

    def test_mask_url(self) -> None:
        self.assertEqual(
            mask_url("rtsp://192.168.1.196:554/user=admin&password=&channel=1&stream=0.sdp?real_stream"),
            "rtsp://192.168.1.196:554/user=admin&password=&channel=1&stream=0.sdp?real_stream",
        )
        masked = mask_url("rtsp://192.168.1.196:554/user=admin&password=secret&channel=1&stream=0.sdp")
        self.assertIn("password=***", masked)
        self.assertNotIn("secret", masked)
        legacy = mask_url("rtsp://h:554/user=admin_password=secret_channel=1_stream=0.sdp?real_stream")
        self.assertEqual(legacy, "rtsp://h:554/user=admin_password=***_channel=1_stream=0.sdp?real_stream")
        auth = mask_url("rtsp://admin:secret@192.168.1.5:554/Streaming/Channels/101")
        self.assertEqual(auth, "rtsp://admin:***@192.168.1.5:554/Streaming/Channels/101")
        # пустой пароль в userinfo не превращается в «***»
        self.assertEqual(mask_url("rtsp://admin:@1.2.3.4:554/x"), "rtsp://admin:@1.2.3.4:554/x")

    def test_friendly_errors(self) -> None:
        self.assertIn("логин или пароль", friendly_rtsp_error("method DESCRIBE failed: 401 Unauthorized"))
        self.assertIn("Поток не найден", friendly_rtsp_error("404 Not Found"))
        self.assertIn("соединение отклонено", friendly_rtsp_error("Connection refused"))
        self.assertEqual(friendly_rtsp_error("some other error"), "")

    def test_tcp_check(self) -> None:
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        ok, msg = tcp_check(f"rtsp://127.0.0.1:{port}/stream", timeout=1.0)
        self.assertTrue(ok, msg)
        server.close()
        ok, msg = tcp_check(f"rtsp://127.0.0.1:{port}/stream", timeout=1.0)
        self.assertFalse(ok)
        self.assertTrue(msg)
        ok, msg = tcp_check("not a url", timeout=1.0)
        self.assertFalse(ok)


class UtilTests(unittest.TestCase):
    def test_make_output_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            when = datetime(2026, 12, 26, 14, 30, 5)
            first = make_output_path(tmp, "192.168.1.196", now=when)
            self.assertEqual(first.name, "camera_192.168.1.196_2026-12-26_14-30-05.mp4")
            first.write_bytes(b"x")
            second = make_output_path(tmp, "192.168.1.196", now=when)
            self.assertEqual(second.name, "camera_192.168.1.196_2026-12-26_14-30-05_2.mp4")
            weird = make_output_path(tmp, "my cam/1", now=when)
            self.assertNotIn("/", weird.name)
            self.assertNotIn(" ", weird.name)

    def test_make_segment_prefix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            when = datetime(2026, 12, 26, 14, 30, 5)
            first = make_segment_prefix(tmp, "192.168.1.196", now=when)
            self.assertEqual(first, Path(tmp) / "camera_192.168.1.196_2026-12-26_14-30-05")
            (Path(tmp) / f"{first.name}_001.mp4").write_bytes(b"x")
            second = make_segment_prefix(tmp, "192.168.1.196", now=when)
            self.assertEqual(second.name, "camera_192.168.1.196_2026-12-26_14-30-05_2")
            weird = make_segment_prefix(tmp, "my cam/1", now=when)
            self.assertEqual(weird.name, "camera_my_cam_1_2026-12-26_14-30-05")

    def test_format_helpers(self) -> None:
        self.assertEqual(format_hms(0), "00:00")
        self.assertEqual(format_hms(59.9), "00:59")
        self.assertEqual(format_hms(60), "01:00")
        self.assertEqual(format_hms(600), "10:00")
        self.assertEqual(format_hms(3661), "1:01:01")
        self.assertEqual(format_size(512), "512 Б")
        self.assertEqual(format_size(1024), "1,0 КБ")
        self.assertEqual(format_size(1024 * 1024), "1,0 МБ")
        self.assertIn("ГБ", format_size(5 * 1024**3))

    def test_find_ffmpeg(self) -> None:
        path = find_ffmpeg()
        self.assertIsNotNone(path)
        self.assertTrue(Path(path).is_file())

    def test_mp4_duration_parsing(self) -> None:
        def atom(name: bytes, payload: bytes) -> bytes:
            return struct.pack(">I4s", 8 + len(payload), name) + payload

        ftyp = atom(b"ftyp", b"isom" + b"\x00" * 4 + b"isomiso2")
        mdat = atom(b"mdat", b"\x00" * 2048)
        mvhd_v0 = atom(b"mvhd", b"\x00\x00\x00\x00" + b"\x00" * 8 + struct.pack(">II", 1000, 2500) + b"\x00" * 80)
        mvhd_v1 = atom(
            b"mvhd",
            b"\x01\x00\x00\x00" + b"\x00" * 16 + struct.pack(">IQ", 90000, 90000 * 90) + b"\x00" * 80,
        )
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            fast = folder / "fast.mp4"
            fast.write_bytes(ftyp + atom(b"moov", mvhd_v0) + mdat)
            self.assertAlmostEqual(mp4_duration(fast) or 0.0, 2.5, places=3)
            v1 = folder / "v1.mp4"
            v1.write_bytes(ftyp + atom(b"moov", mvhd_v1) + mdat)
            self.assertAlmostEqual(mp4_duration(v1) or 0.0, 90.0, places=3)
            # Файл ещё пишется ffmpeg: moov в конце отсутствует.
            unfinalized = folder / "open.mp4"
            unfinalized.write_bytes(ftyp + mdat)
            self.assertIsNone(mp4_duration(unfinalized))
            # Битый файл и отсутствующий файл.
            garbage = folder / "bad.mp4"
            garbage.write_bytes(b"not an mp4")
            self.assertIsNone(mp4_duration(garbage))
            self.assertIsNone(mp4_duration(folder / "missing.mp4"))


class ConfigTests(unittest.TestCase):
    def test_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "settings.json"
            cfg = AppConfig(
                host="10.0.0.7",
                rtsp_port=8554,
                channel=2,
                stream=1,
                username="user",
                password="p@ss",
                remember_password=True,
                manual_url=True,
                url="rtsp://10.0.0.7:8554/custom",
                folder=str(Path(tmp) / "video"),
                duration_min=7,
            )
            save_config(cfg, file)
            loaded = load_config(file)
            self.assertEqual(loaded, cfg)

    def test_password_not_saved_when_unchecked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "settings.json"
            cfg = AppConfig(password="secret", remember_password=False)
            save_config(cfg, file)
            raw = json.loads(file.read_text(encoding="utf-8"))
            self.assertEqual(raw["password"], "")
            self.assertEqual(load_config(file).password, "")

    def test_invalid_values_clamped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "settings.json"
            file.write_text(
                json.dumps({"duration_min": 99, "rtsp_port": 0, "stream": 7, "channel": -4}),
                encoding="utf-8",
            )
            loaded = load_config(file)
            self.assertEqual(loaded.duration_min, 10)
            self.assertEqual(loaded.rtsp_port, 1)
            self.assertEqual(loaded.stream, 1)
            self.assertEqual(loaded.channel, 1)

    def test_broken_json_gives_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "settings.json"
            file.write_text("{not json", encoding="utf-8")
            loaded = load_config(file)
            self.assertEqual(loaded.host, "192.168.1.196")
            self.assertEqual(loaded.rtsp_port, 554)
            self.assertEqual(loaded.duration_min, 1)
            self.assertTrue(loaded.folder)


class RecorderFailureTests(unittest.TestCase):
    def test_missing_ffmpeg_reports_error(self) -> None:
        from PySide6.QtCore import QCoreApplication

        from camera_app.recorder import Recorder

        app = QCoreApplication.instance() or QCoreApplication([])
        recorder = Recorder(None)
        events: list[dict] = []
        recorder.finished.connect(events.append)
        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp) / "out"
            started = recorder.start("rtsp://127.0.0.1:1/x", prefix, 60)
            self.assertFalse(started)
            self.assertEqual(len(events), 1)
            self.assertFalse(events[0]["ok"])
            self.assertIn("ffmpeg", events[0]["message"])
            self.assertEqual(events[0]["count"], 0)
            self.assertEqual(events[0]["segments"], [])
            self.assertEqual(list(Path(tmp).glob("*.mp4")), [])
            self.assertEqual(recorder.state, "idle")
            self.assertFalse(recorder.is_busy)
        self.assertIsNotNone(app)

    def test_too_short_segment_rejected(self) -> None:
        from PySide6.QtCore import QCoreApplication

        from camera_app.recorder import Recorder

        app = QCoreApplication.instance() or QCoreApplication([])
        recorder = Recorder(None)
        events: list[dict] = []
        recorder.finished.connect(events.append)
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(recorder.start("rtsp://127.0.0.1:1/x", Path(tmp) / "out", 0.5))
            self.assertEqual(len(events), 1)
            self.assertFalse(events[0]["ok"])
            self.assertIn("длина отрывка", events[0]["message"])
        self.assertIsNotNone(app)


if __name__ == "__main__":
    unittest.main()
