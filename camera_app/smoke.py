"""Диагностический smoke-тест для собранного exe (без показа окна).

Запуск:
    IPCameraRecorder.exe --smoke-test report.json
или из исходников:
    python -m camera_app --smoke-test report.json

Проверяет: наличие ffmpeg и ресурсов, подключение к камере (OpenCV),
непрерывную запись отрывками (3 с) с ручной остановкой, корректное
завершение и сохранение всех MP4.
Результат пишется в JSON-файл; код возврата 0 — успех.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

from PySide6.QtCore import QTimer


def run_smoke_test(report_path: str) -> int:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from .app import create_app
    from .config import AppConfig, resource_path
    from .main_window import MainWindow
    from .util import mp4_duration

    report: dict = {"ok": False, "steps": [], "error": ""}
    tmp = Path(tempfile.mkdtemp(prefix="cam_smoke_"))
    cfg = AppConfig(folder=str(tmp / "video"), duration_min=1)
    started = time.monotonic()

    def step(name: str, ok: bool, detail: str = "") -> None:
        report["steps"].append({"name": name, "ok": bool(ok), "detail": detail})

    def write_report() -> None:
        report["elapsed_sec"] = round(time.monotonic() - started, 2)
        try:
            Path(report_path).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    def finish(ok: bool, error: str = "") -> None:
        report["ok"] = ok
        report["error"] = error
        write_report()
        app.exit(0 if ok else 1)

    app = create_app([])
    win = MainWindow(config=cfg, config_path=tmp / "settings.json")

    step("ffmpeg найден", bool(win.ffmpeg), str(win.ffmpeg or ""))
    for asset in ("icon.ico", "check.png", "arrow_up.png", "arrow_down.png"):
        step(f"ресурс {asset}", resource_path(f"assets/{asset}").is_file(), str(resource_path(f"assets/{asset}")))
    if not win.ffmpeg:
        finish(False, "ffmpeg.exe не найден в сборке")
        return 1

    state = {"phase": "connect", "t0": time.monotonic(), "rec_started": 0.0}
    finished_infos: list[dict] = []
    win.recorder.finished.connect(finished_infos.append)
    segment_sec = 3
    record_for = 8.0
    prefix = tmp / "video" / "smoke"

    def tick() -> None:
        now = time.monotonic()
        phase = state["phase"]
        if phase == "connect":
            win._connect_camera()
            state["phase"] = "wait_live"
            state["t0"] = now
            return
        if phase == "wait_live":
            if win._preview_state == "live" and win.video._image is not None:
                step("подключение к камере", True, win.info_label.text())
                state["phase"] = "recording"
                state["rec_started"] = now
                report["ffmpeg"] = win.ffmpeg
                report["url"] = win.url_edit.text()
                started_rec = win.recorder.start(win._current_url(), prefix, segment_sec)
                step("запуск непрерывной записи ffmpeg", started_rec, str(prefix))
                if not started_rec:
                    finish(False, "recorder.start вернул False")
            elif win._preview is None and now - state["t0"] > 1.0:
                step("подключение к камере", False, win.log_view.toPlainText()[-400:])
                finish(False, "камера недоступна или поток не открылся")
            elif now - state["t0"] > 25:
                step("подключение к камере", False, "таймаут 25 с")
                finish(False, "таймаут подключения")
            return
        if phase == "recording":
            if now - state["rec_started"] >= record_for:
                state["phase"] = "wait_stop"
                state["stop_requested"] = now
                win.recorder.stop()
                return
            if now - state["rec_started"] > 30:
                step("непрерывная запись", False, "таймаут 30 с")
                finish(False, "таймаут записи")
            return
        if phase == "wait_stop":
            if win.recorder.is_busy and now - state["stop_requested"] > 12:
                step("остановка записи", False, "таймаут 12 с")
                finish(False, "recorder не остановился")
                return
            if not win.recorder.is_busy:
                info = finished_infos[0] if finished_infos else {}
                segments = info.get("segments") or win.recorder.saved_segments
                valid = []
                for seg in segments:
                    seg_path = Path(seg["path"])
                    ok_seg = (
                        seg_path.exists()
                        and seg_path.stat().st_size > 20_000
                        and 1.5 <= float(seg.get("duration") or 0.0) <= 7.0
                        and mp4_duration(seg_path) is not None
                    )
                    valid.append(ok_seg)
                count_ok = len(segments) >= 2 and all(valid)
                step(
                    f"непрерывная запись: получено отрывков >= 2 по ~{segment_sec} с",
                    count_ok,
                    f"count={len(segments)} durations={[round(float(s.get('duration') or 0.0), 2) for s in segments]}",
                )
                report["segments"] = [
                    {"path": s["path"], "size": s["size"], "duration": round(float(s["duration"]), 2)}
                    for s in segments
                ]
                report["record_elapsed"] = round(now - state["rec_started"], 2)
                state["phase"] = "finish"
                win._disconnect_camera()
                finish(count_ok, "" if count_ok else "отрывки не созданы или имеют неверную длительность")
                return

    timer = QTimer()
    timer.setInterval(100)
    timer.timeout.connect(tick)
    timer.start()
    QTimer.singleShot(45000, lambda: finish(False, "общий таймаут smoke-теста"))
    code = app.exec()
    win.recorder.shutdown()
    try:
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)
    except Exception:
        pass
    return int(code)
