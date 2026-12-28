"""Диагностический smoke-тест MultiCamRecorder (без показа окна).

Запуск:
    MultiCamRecorder.exe --smoke-test report.json
    python -m multicam_app --smoke-test report.json

Проверяет ffmpeg/ресурсы, подключение первой камеры, запись отрывками по 3 с
без перекодирования и в H.264. Результат пишется в JSON; код возврата 0 — успех.
Для запуска в ограниченном окружении можно задать MULTICAM_SMOKE_DIR — каталог
для временных файлов (по умолчанию используется системный %TEMP%).
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
import uuid
from pathlib import Path

from PySide6.QtCore import QTimer


def _make_smoke_dir() -> Path:
    base = os.environ.get("MULTICAM_SMOKE_DIR")
    if base:
        path = Path(base) / f"_cam_smoke_{uuid.uuid4().hex[:8]}"
        path.mkdir(parents=True, exist_ok=True)
        return path
    return Path(tempfile.mkdtemp(prefix="cam_smoke_"))


def run_smoke_test(report_path: str) -> int:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from .app import create_app
    from .config import AppConfig, FtpConfig, make_camera, resource_path
    from .main_window import MainWindow
    from .rtsp import mask_url
    from .util import mp4_duration

    report: dict = {"ok": False, "steps": [], "error": ""}
    tmp = _make_smoke_dir()
    camera = make_camera(1)
    camera.name = "Smoke"
    camera.folder = str(tmp / "video")
    cfg = AppConfig(cameras=[camera], ftp=FtpConfig(enabled=False))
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
        try:
            if controller.recorder.is_busy:
                controller.recorder.stop_and_wait(1500)
            win.close()
        except Exception:
            pass
        app.exit(0 if ok else 1)

    app = create_app([])
    win = MainWindow(config=cfg, config_path=tmp / "settings.json")
    controller = win.controller_for(camera.id)
    assert controller is not None
    card = win.card_for(camera.id)

    step("ffmpeg найден", bool(win.ffmpeg), str(win.ffmpeg or ""))
    for asset in ("icon.ico", "check.png", "arrow_up.png", "arrow_down.png"):
        step(
            f"ресурс {asset}",
            resource_path(f"assets/{asset}").is_file(),
            str(resource_path(f"assets/{asset}")),
        )
    if not win.ffmpeg:
        finish(False, "ffmpeg.exe не найден в сборке")
        return 1

    state = {
        "phase": "connect",
        "t0": time.monotonic(),
        "rec_started": 0.0,
        "plan_index": 0,
        "stop_requested": 0.0,
    }
    finished_infos: list[dict] = []
    controller.recorder.finished.connect(finished_infos.append)
    segment_sec = 3
    # (кодек, качество, сколько писать секунд, минимальный размер не последнего отрывка, ждём отрывков)
    plans = [
        ("copy", "medium", 7.5, 20_000, 2),
        ("h264", "medium", 7.5, 12_000, 2),
    ]
    results: dict[str, dict] = {}

    def rates(segments: list[dict]) -> float:
        size = sum(int(s.get("size") or 0) for s in segments)
        dur = sum(float(s.get("duration") or 0.0) for s in segments)
        return size / 1048576.0 * 60.0 / dur if dur > 0 else 0.0

    def start_plan(codec: str, quality: str) -> bool:
        prefix = tmp / "video" / f"smoke_{codec}"
        started_rec = controller.recorder.start(
            controller.current_url(), prefix, segment_sec, codec=codec, quality=quality
        )
        step(f"запуск записи ffmpeg ({codec})", started_rec, str(prefix))
        return started_rec

    def tick() -> None:
        now = time.monotonic()
        phase = state["phase"]
        if phase == "connect":
            controller.connect_camera()
            state["phase"] = "wait_live"
            state["t0"] = now
            return
        if phase == "wait_live":
            if controller.preview_state == "live" and card.video._image is not None:
                step("подключение к камере", True, controller.info_text)
                state["phase"] = "recording"
                state["rec_started"] = now
                report["ffmpeg"] = win.ffmpeg
                report["url"] = mask_url(controller.current_url())
                codec, quality, _record_for, _min_size, _min_count = plans[0]
                if not start_plan(codec, quality):
                    finish(False, "recorder.start вернул False")
                return
            if controller.preview_state == "idle" and not controller.preview_active and now - state["t0"] > 1.0:
                step("подключение к камере", False, "\n".join(win._log_lines[-12:]))
                finish(False, "камера недоступна или поток не открылся")
            elif now - state["t0"] > 25:
                step("подключение к камере", False, "таймаут 25 с")
                finish(False, "таймаут подключения")
            return
        if phase == "recording":
            _codec, _quality, record_for, _min_size, _min_count = plans[state["plan_index"]]
            if now - state["rec_started"] >= record_for:
                state["phase"] = "wait_stop"
                state["stop_requested"] = now
                controller.recorder.stop()
                return
            if now - state["rec_started"] > 30:
                step(f"непрерывная запись ({_codec})", False, "таймаут 30 с")
                finish(False, "таймаут записи")
            return
        if phase == "wait_stop":
            codec, _quality, _record_for, min_size, min_count = plans[state["plan_index"]]
            if controller.recorder.is_busy and now - state["stop_requested"] > 12:
                step(f"остановка записи ({codec})", False, "таймаут 12 с")
                finish(False, "recorder не остановился")
                return
            if not controller.recorder.is_busy:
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
                    f"count={len(segments)} "
                    f"durations={[round(float(s.get('duration') or 0.0), 2) for s in segments]} "
                    f"sizes={[int(s.get('size') or 0) for s in segments]}",
                )
                if codec == "h264" and segments:
                    has_avc1 = all(
                        b"avc1" in Path(s["path"]).read_bytes()[:200_000]
                        for s in segments
                        if Path(s["path"]).exists()
                    )
                    step(
                        "запись H.264: в MP4 видеодорожка avc1",
                        has_avc1 and info.get("codec") == "h264",
                        str(info.get("codec")),
                    )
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
                    finish(smaller, "" if smaller else "H.264 не уменьшил размер файлов")
                    return
                codec, quality, _record_for, _min_size, _min_count = plans[state["plan_index"]]
                if not start_plan(codec, quality):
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
    timer.stop()
    try:
        shutil.rmtree(tmp, ignore_errors=True)
    except Exception:
        pass
    return int(code)
