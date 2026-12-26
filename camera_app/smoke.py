"""Диагностический smoke-тест для собранного exe (без показа окна).

Запуск:
    IPCameraRecorder.exe --smoke-test report.json
или из исходников:
    python -m camera_app --smoke-test report.json

Проверяет: наличие ffmpeg и ресурсов, подключение к камере (OpenCV),
непрерывную запись отрывками (3 с) без перекодирования с ручной остановкой,
затем запись с перекодированием в H.264 (3 с) — файлы должны быть заметно
меньше, корректное завершение и сохранение всех MP4.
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

    state = {"phase": "connect", "t0": time.monotonic(), "rec_started": 0.0, "plan_index": 0, "waiting": []}
    finished_infos: list[dict] = []
    win.recorder.finished.connect(finished_infos.append)
    segment_sec = 3
    # (кодек, качество, сколько писать секунд, минимальный размер отрывка, ждём отрывков)
    plans = [
        ("copy", "medium", 7.5, 20_000, 2),
        ("h264", "medium", 7.5, 12_000, 2),
    ]
    results: dict[str, dict] = {}

    def rates(segments: list[dict]) -> float:
        size = sum(int(s.get("size") or 0) for s in segments)
        dur = sum(float(s.get("duration") or 0.0) for s in segments)
        return size / 1048576.0 * 60.0 / dur if dur > 0 else 0.0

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
                codec, quality, _record_for, _min_size, _min_count = plans[0]
                prefix = tmp / "video" / f"smoke_{codec}"
                started_rec = win.recorder.start(
                    win._current_url(), prefix, segment_sec, codec=codec, quality=quality
                )
                step(f"запуск непрерывной записи ffmpeg ({codec})", started_rec, str(prefix))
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
            codec, _quality, record_for, _min_size, _min_count = plans[state["plan_index"]]
            if now - state["rec_started"] >= record_for:
                state["phase"] = "wait_stop"
                state["stop_requested"] = now
                state["waiting"] = []
                win.recorder.stop()
                return
            if now - state["rec_started"] > 30:
                step(f"непрерывная запись ({codec})", False, "таймаут 30 с")
                finish(False, "таймаут записи")
            return
        if phase == "wait_stop":
            codec, _quality, _record_for, min_size, min_count = plans[state["plan_index"]]
            if win.recorder.is_busy and now - state["stop_requested"] > 12:
                step(f"остановка записи ({codec})", False, "таймаут 12 с")
                finish(False, "recorder не остановился")
                return
            if not win.recorder.is_busy:
                info = finished_infos[state["plan_index"]] if len(finished_infos) > state["plan_index"] else {}
                segments = info.get("segments") or []
                valid = []
                for i, seg in enumerate(segments):
                    seg_path = Path(seg["path"])
                    dur = float(seg.get("duration") or 0.0)
                    size = seg_path.stat().st_size if seg_path.exists() else 0
                    last = i == len(segments) - 1
                    ok_seg = (
                        seg_path.exists()
                        and size > (3_000 if last else min_size)
                        and (0.3 <= dur <= 7.0 if last else 1.5 <= dur <= 7.0)
                        and mp4_duration(seg_path) is not None
                    )
                    valid.append(ok_seg)
                total_dur = sum(float(s.get("duration") or 0.0) for s in segments)
                count_ok = len(segments) >= min_count and all(valid) and total_dur >= 4.5
                label = "без перекодирования" if codec == "copy" else "H.264 (перекодирование)"
                step(
                    f"запись {label}: получено отрывков >= {min_count} по ~{segment_sec} с",
                    count_ok,
                    f"count={len(segments)} durations={[round(float(s.get('duration') or 0.0), 2) for s in segments]} "
                    f"sizes={[int(s.get('size') or 0) for s in segments]}",
                )
                if codec == "h264" and segments:
                    has_avc1 = all(b"avc1" in Path(s["path"]).read_bytes()[:200_000] for s in segments if Path(s["path"]).exists())
                    step("запись H.264: в MP4 видеодорожка avc1", has_avc1 and info.get("codec") == "h264", str(info.get("codec")))
                    if not has_avc1:
                        count_ok = False
                results[codec] = {
                    "segments": [
                        {"path": s["path"], "size": s["size"], "duration": round(float(s["duration"]), 2)}
                        for s in segments
                    ],
                    "elapsed": round(now - state["rec_started"], 2),
                    "rate_mb_min": round(rates(segments), 2),
                }
                report.setdefault("runs", {})[codec] = results[codec]
                if not count_ok:
                    win._disconnect_camera()
                    finish(False, f"запись {codec}: отрывки не созданы или имеют неверную длительность")
                    return
                state["plan_index"] += 1
                if state["plan_index"] >= len(plans):
                    copy_rate = results.get("copy", {}).get("rate_mb_min", 0.0)
                    h264_rate = results.get("h264", {}).get("rate_mb_min", 0.0)
                    smaller = bool(copy_rate and h264_rate and h264_rate < copy_rate * 0.8)
                    step(
                        "запись H.264: файлы меньше, чем без перекодирования",
                        smaller,
                        f"copy={copy_rate} МБ/мин, H.264={h264_rate} МБ/мин",
                    )
                    state["phase"] = "finish"
                    win._disconnect_camera()
                    finish(smaller, "" if smaller else "H.264 не уменьшил размер файлов")
                    return
                # Следующий режим: запись с перекодированием в H.264.
                codec, quality, _record_for, _min_size, _min_count = plans[state["plan_index"]]
                prefix = tmp / "video" / f"smoke_{codec}"
                started_rec = win.recorder.start(
                    win._current_url(), prefix, segment_sec, codec=codec, quality=quality
                )
                step(f"запуск записи ffmpeg ({codec})", started_rec, str(prefix))
                if not started_rec:
                    finish(False, "recorder.start вернул False")
                    return
                state["phase"] = "recording"
                state["rec_started"] = now
                return

    timer = QTimer()
    timer.setInterval(100)
    timer.timeout.connect(tick)
    timer.start()
    QTimer.singleShot(60000, lambda: finish(False, "общий таймаут smoke-теста"))
    code = app.exec()
    win.recorder.shutdown()
    try:
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)
    except Exception:
        pass
    return int(code)
