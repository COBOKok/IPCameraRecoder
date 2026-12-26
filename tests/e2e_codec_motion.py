"""Сквозной тест новых возможностей: выбор видеокодека (H.264 / H.265) и запись по движению.

Проверяет:
  * элементы управления кодеком/качеством, режимом записи, чувствительностью и паузой;
  * реальный поток с камеры: детектор движения не срабатывает на статичной картинке;
  * автозапуск записи по сигналу движения, продление, автоостановку после паузы;
  * ручную остановку и паузу перед повторным автозапуском;
  * сохранение и загрузку новых настроек;
  * Recorder напрямую: copy vs H.264 vs H.265 — размер, длительности отрывков, кодеки в MP4.

Запуск (нужен доступ к камере 192.168.1.196):
    python tests/e2e_codec_motion.py [папка_для_скриншотов]
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QEventLoop, Qt, QTimer  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from camera_app.app import create_app  # noqa: E402
from camera_app.config import AppConfig, find_ffmpeg  # noqa: E402
from camera_app.main_window import MainWindow  # noqa: E402
from camera_app.motion import area_threshold_percent  # noqa: E402
from camera_app.recorder import Recorder  # noqa: E402
from camera_app.util import mp4_duration  # noqa: E402


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    shot_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT
    shot_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg = find_ffmpeg()
    checks: list[tuple[str, bool, str]] = []

    def check(name: str, cond: bool, detail: str = "") -> None:
        checks.append((name, bool(cond), detail))
        print(("PASS" if cond else "FAIL"), "-", name, ("| " + detail if detail else ""))

    def wait_ms(ms: int) -> None:
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()

    def wait_until(pred, timeout: float, desc: str = "") -> bool:
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            if pred():
                return True
            wait_ms(50)
        return False

    def probe(path: Path) -> tuple[float, str]:
        info = subprocess.run(
            [ffmpeg, "-hide_banner", "-i", str(path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        ).stderr
        match = re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)", info)
        duration = (
            int(match.group(1)) * 3600 + int(match.group(2)) * 60 + float(match.group(3))
            if match
            else -1.0
        )
        return duration, info

    def mb_per_min(segments: list[dict]) -> float:
        total_size = sum(int(s["size"]) for s in segments)
        total_dur = sum(float(s["duration"]) for s in segments)
        return total_size / 1048576.0 * 60.0 / total_dur if total_dur > 0 else 0.0

    tmp = Path(tempfile.mkdtemp(prefix="cam_codec_motion_"))
    out_dir = tmp / "video"
    settings_file = tmp / "settings.json"
    app = create_app([])
    win = MainWindow(config=AppConfig(folder=str(out_dir), duration_min=1), config_path=settings_file)
    win.resize(1240, 860)
    win.show()
    QTest.qWait(400)
    auto_url = "rtsp://192.168.1.196:554/user=admin&password=&channel=1&stream=0.sdp?real_stream"

    # ------------------------------------------------------------------ 1. UI
    codec_values = [win.codec_combo.itemData(i) for i in range(win.codec_combo.count())]
    quality_values = [win.quality_combo.itemData(i) for i in range(win.quality_combo.count())]
    mode_values = [win.mode_combo.itemData(i) for i in range(win.mode_combo.count())]
    check("кодеки в списке: copy / h264 / h265", codec_values == ["copy", "h264", "h265"], str(codec_values))
    check("качество: high / medium / low", quality_values == ["high", "medium", "low"], str(quality_values))
    check("режимы записи: continuous / motion", mode_values == ["continuous", "motion"], str(mode_values))
    check(
        "по умолчанию: без перекодирования, непрерывно",
        win._codec_value() == "copy" and win._mode_value() == "continuous"
        and win.quality_combo.isEnabled() is False and win.hold_spin.isEnabled() is False,
        f"codec={win._codec_value()} mode={win._mode_value()} q_en={win.quality_combo.isEnabled()} hold_en={win.hold_spin.isEnabled()}",
    )
    win.codec_combo.setCurrentIndex(win.codec_combo.findData("h264"))
    win.quality_combo.setCurrentIndex(win.quality_combo.findData("medium"))
    QTest.qWait(80)
    check("H.264 выбран — качество доступно", win._codec_value() == "h264" and win.quality_combo.isEnabled() and win._quality_value() == "medium")
    win.mode_combo.setCurrentIndex(win.mode_combo.findData("motion"))
    win.hold_spin.setValue(3)
    win.sensitivity_slider.setValue(65)
    QTest.qWait(120)
    check(
        "режим «По движению»: пауза 3 с и чувствительность 65 доступны",
        win._is_motion_mode() and win.hold_spin.isEnabled() and win.hold_spin.value() == 3
        and win.sensitivity_slider.value() == 65 and win.sensitivity_value_label.text() == "65"
        and win._detector.sensitivity == 65,
        f"hold={win.hold_spin.value()} sens={win.sensitivity_slider.value()}/{win._detector.sensitivity}",
    )
    check(
        "порог детектора соответствует чувствительности 65",
        abs(win._detector.threshold() - area_threshold_percent(65) / 100.0) < 1e-9,
        f"порог={win._detector.threshold() * 100:.3f}% кадра",
    )
    check("подсказка слайдера показывает порог", "% кадра" in win.sensitivity_slider.toolTip(), win.sensitivity_slider.toolTip().replace("\n", " | "))
    log = win.log_view.toPlainText()
    check("журнал: выбор кодека и режима", "Видеокодек: H.264" in log and "Режим записи: по движению" in log, log[-260:].replace("\n", " | "))

    # ------------------------------------------------------------------ 2. Подключение
    QTest.mouseClick(win.connect_btn, Qt.MouseButton.LeftButton)
    live = wait_until(lambda: win._preview_state == "live" and win.video._image is not None, 20, "подключение")
    check("подключение и появление видео", live, win.info_label.text())
    if not live:
        _cleanup(win, tmp)
        return _summary(checks)
    wait_ms(3200)  # статичная сцена: реальный детектор не должен давать ложных срабатываний
    log = win.log_view.toPlainText()
    check(
        "реальный детектор на статичной сцене: движения нет",
        win._motion_active is False and "Движение обнаружено" not in log,
        f"active={win._motion_active} fraction={win._motion_fraction:.4f}",
    )
    check(
        "ожидание движения: бейдж и строка состояния",
        win.badge.text() == "ОЖИДАНИЕ ДВИЖЕНИЯ" and win.badge.property("state") == "live"
        and win.motion_status_label.text() == "Движение: нет · ожидание движения"
        and win.record_btn.isEnabled() and "автоматически" in win.record_btn.toolTip(),
        f"badge={win.badge.text()!r} status={win.motion_status_label.text()!r}",
    )
    win.grab().save(str(shot_dir / "_shot_motion_waiting.png"))

    # Имитируем движение сигналом воркера предпросмотра (реальный детектор на время теста отключаем,
    # чтобы его фоновые «нет движения» не перемешивались с имитацией).
    preview = win._preview
    preview._detector = None

    # ------------------------------------------------------------------ 3. Автозапуск по движению
    preview.motion.emit(True, 0.05)
    started = wait_until(lambda: win._rec_ui_state == "recording", 12, "автозапуск записи по движению")
    check(
        "движение: автоматический запуск записи",
        started and win._motion_session is True and win.record_btn.text().endswith("Остановить запись"),
        f"state={win._rec_ui_state} motion_session={win._motion_session} | {win.rec_status_label.text()}",
    )
    check(
        "во время записи по движению настройки заблокированы",
        not win.codec_combo.isEnabled() and not win.quality_combo.isEnabled() and not win.mode_combo.isEnabled()
        and not win.hold_spin.isEnabled() and not win.sensitivity_slider.isEnabled() and not win.duration_spin.isEnabled(),
    )
    check(
        "запись по движению: статус, бейдж и счётчик до остановки",
        win.rec_status_label.text().startswith("Запись по движению")
        and win.badge.text().startswith("● ЗАПИСЬ")
        and "до остановки" in win.motion_status_label.text()
        and "ОБНАРУЖЕНО" in win.motion_status_label.text(),
        f"{win.rec_status_label.text()} | {win.motion_status_label.text()} | {win.badge.text()}",
    )
    log = win.log_view.toPlainText()
    check("журнал: автозапуск с параметрами кодека", "автоматический запуск записи" in log and "H.264" in log and "качество «среднее»" in log, log[-300:].replace("\n", " | "))
    win.grab().save(str(shot_dir / "_shot_motion_recording.png"))

    # Движение продолжается дольше паузы (3 с): запись не должна останавливаться.
    t_cont = time.monotonic()
    continued = True
    shot_taken = False
    while time.monotonic() - t_cont < 4.8:
        preview.motion.emit(True, 0.04)
        wait_ms(280)
        if win._rec_ui_state != "recording" or not win._motion_session:
            continued = False
            break
        if not shot_taken and win.recorder.elapsed >= 4.0:
            shot_taken = True
            win.grab().save(str(shot_dir / "_shot_motion_recording_long.png"))
    check(
        "движение продолжается — запись продлевается (>= 4,5 с)",
        continued and win.recorder.elapsed >= 4.5,
        f"elapsed={win.recorder.elapsed:.2f}s state={win._rec_ui_state}",
    )

    # Движение прекратилось: запись должна остановиться сама через ~3 с.
    t_last_motion = time.monotonic()
    preview.motion.emit(False, 0.0)
    stopped = wait_until(lambda: win._rec_ui_state == "idle", 12, "автоостановка записи по движению")
    dt_stop = time.monotonic() - t_last_motion
    wait_ms(250)
    check("движение прекратилось — запись остановлена автоматически", stopped, f"через {dt_stop:.2f} с, статус: {win.rec_status_label.text()}")
    check("пауза после движения соблюдена (2,5–6 с)", 2.5 <= dt_stop <= 6.0, f"{dt_stop:.2f} с (пауза 3 с)")
    segments = list(win._saved_segments)
    ok_file = bool(segments) and Path(segments[-1]["path"]).exists()
    check("после автоостановки отрывок сохранён", ok_file and len(segments) >= 1, f"отрывков={len(segments)}")
    check(
        "итог автоостановки в статусе и журнале",
        win.rec_status_label.text().startswith(f"Сохранено отрывков: {len(segments)}")
        and "движение прекратилось — запись остановлена" in win.rec_status_label.text()
        and "Движение прекратилось." in win.log_view.toPlainText(),
        win.rec_status_label.text(),
    )
    check(
        "после автоостановки — снова ожидание движения, поля разблокированы",
        win.badge.text() == "ОЖИДАНИЕ ДВИЖЕНИЯ" and win.motion_status_label.text() == "Движение: нет · ожидание движения"
        and win.record_btn.isEnabled() and win.record_btn.text().endswith("Начать запись")
        and win.codec_combo.isEnabled() and win.quality_combo.isEnabled() and win.mode_combo.isEnabled()
        and win.hold_spin.isEnabled() and win.sensitivity_slider.isEnabled() and win.duration_spin.isEnabled(),
        f"badge={win.badge.text()} status={win.motion_status_label.text()}",
    )
    if ok_file:
        clip = Path(segments[-1]["path"])
        dur, info = probe(clip)
        size = clip.stat().st_size
        rate = size / 1048576.0 * 60.0 / dur if dur > 0 else 0.0
        check("клип по движению: H.264 (High) + AAC", "Video: h264 (High)" in info and "Audio: aac" in info, _streams(info))
        check("клип по движению: длительность 4,5–12 с", 4.5 <= dur <= 12.0, f"{dur:.2f} с")
        check("клип по движению: H.264 medium заметно меньше copy (1–4 МБ/мин)", 1.0 <= rate <= 4.0, f"{rate:.2f} МБ/мин, {size} Б, {dur:.2f} с")
        shutil.copy2(clip, shot_dir / "_feature_motion_h264.mp4")
    win.grab().save(str(shot_dir / "_shot_motion_done.png"))

    # ------------------------------------------------------------------ 4. Ручная остановка и пауза перед повтором
    preview.motion.emit(True, 0.05)
    restarted = wait_until(lambda: win._rec_ui_state == "recording" and win._motion_session, 12, "повторный автозапуск")
    wait_ms(1200)
    QTest.mouseClick(win.record_btn, Qt.MouseButton.LeftButton)
    manual_stopped = wait_until(lambda: win._rec_ui_state == "idle", 15, "ручная остановка")
    t_manual_stop = time.monotonic()
    check("ручная остановка записи по движению", restarted and manual_stopped, win.rec_status_label.text())
    check(
        "после ручной остановки статус без пометки автоостановки",
        "движение прекратилось" not in win.rec_status_label.text() and "Сохранено отрывков: 1" in win.rec_status_label.text(),
        win.rec_status_label.text(),
    )
    # Сразу после ручной остановки движение не должно мгновенно перезапускать запись (пауза 5 с).
    early_restart = False
    while time.monotonic() - t_manual_stop < 1.6:
        preview.motion.emit(True, 0.05)
        wait_ms(300)
        if win._rec_ui_state != "idle":
            early_restart = True
            break
    check("после ручной остановки автозапуск не срабатывает мгновенно (пауза)", not early_restart, f"state={win._rec_ui_state}")
    preview.motion.emit(False, 0.0)
    wait_until(lambda: time.monotonic() - t_manual_stop >= 5.3, 6, "ожидание конца паузы")
    preview.motion.emit(True, 0.05)
    rearmed = wait_until(lambda: win._rec_ui_state == "recording" and win._motion_session, 12, "автозапуск после паузы")
    check("после паузы автозапуск снова работает", rearmed, f"state={win._rec_ui_state} через {time.monotonic() - t_manual_stop:.2f} с")
    preview.motion.emit(False, 0.0)
    rearmed_stopped = wait_until(lambda: win._rec_ui_state == "idle", 12, "автоостановка после повтора")
    check("повторная запись по движению также остановилась сама", rearmed_stopped, win.rec_status_label.text())

    # ------------------------------------------------------------------ 5. Отключение
    QTest.mouseClick(win.connect_btn, Qt.MouseButton.LeftButton)
    disconnected = wait_until(
        lambda: win._preview_state == "idle" and win._preview is None and win.connect_btn.text() == "Подключиться",
        10,
        "отключение",
    )
    check(
        "отключение: индикация движения сброшена",
        disconnected and win.motion_status_label.text() == "Движение: —" and win.video._motion is False
        and win.badge.text() == "НЕ ПОДКЛЮЧЕНО",
        f"{win.badge.text()} | {win.motion_status_label.text()}",
    )

    # ------------------------------------------------------------------ 6. Сохранение настроек
    win.sensitivity_slider.setValue(65)
    win.close()
    QTest.qWait(300)
    win2 = MainWindow(config=None, config_path=settings_file)
    win2.show()
    QTest.qWait(150)
    check(
        "настройки сохранены и загружены (кодек, качество, режим, чувствительность, пауза)",
        win2._codec_value() == "h264" and win2._quality_value() == "medium" and win2._mode_value() == "motion"
        and win2.sensitivity_slider.value() == 65 and win2.hold_spin.value() == 3
        and win2._detector.sensitivity == 65 and win2.quality_combo.isEnabled() and win2.hold_spin.isEnabled(),
        f"codec={win2._codec_value()} quality={win2._quality_value()} mode={win2._mode_value()} "
        f"sens={win2.sensitivity_slider.value()} hold={win2.hold_spin.value()}",
    )
    check(
        "после загрузки настроек поля не заблокированы и нет лишних записей в журнале",
        win2.codec_combo.isEnabled() and win2.mode_combo.isEnabled() and "Режим записи:" not in win2.log_view.toPlainText(),
        win2.log_view.toPlainText().replace("\n", " | "),
    )
    win2.close()
    QTest.qWait(150)

    # ------------------------------------------------------------------ 7. Recorder: copy / H.264 / H.265
    results: dict[str, dict] = {}
    plans = [
        ("copy", "medium", 8.5, False),
        ("h264", "medium", 12.0, False),
        ("h265", "medium", 8.0, False),
    ]
    for codec, quality, record_for, _ in plans:
        rec = Recorder(ffmpeg)
        fin: list[dict] = []
        rec.finished.connect(fin.append)
        prefix = tmp / f"rec_{codec}" / codec
        t0 = time.monotonic()
        started = rec.start(auto_url, prefix, 5, codec=codec, quality=quality)
        wait_ms(int(record_for * 1000))
        rec.stop()
        ok_stop = wait_until(lambda: not rec.is_busy, 12, f"остановка {codec}")
        info = fin[0] if fin else {}
        segs = info.get("segments") or []
        results[codec] = {"started": started, "stopped": ok_stop, "info": info, "segments": segs, "wall": time.monotonic() - t0}
        durs = [round(float(s["duration"]), 2) for s in segs]
        check(
            f"Recorder {codec}: сессия записана отрывками по 5 с",
            started and ok_stop and info.get("ok") is True and len(segs) >= 2
            and [s["index"] for s in segs] == list(range(1, len(segs) + 1)),
            f"count={len(segs)} durs={durs} err={info.get('error')!r}",
        )
        check(
            f"Recorder {codec}: полные отрывки ~5 с, последний — частичный",
            len(durs) >= 2 and all(2.5 <= d <= 7.5 for d in durs[:-1]) and 0.3 <= durs[-1] <= 7.5,
            str(durs),
        )
        check(
            f"Recorder {codec}: все файлы читаются как MP4",
            all(Path(s["path"]).exists() and mp4_duration(Path(s["path"])) is not None for s in segs) and bool(segs),
            ", ".join(Path(s["path"]).name for s in segs),
        )
        codec_in_mp4 = all(
            ("Video: h264" in probe(Path(s["path"]))[1] and "Audio: aac" in probe(Path(s["path"]))[1])
            if codec in ("copy", "h264")
            else ("Video: hevc" in probe(Path(s["path"]))[1] and "Audio: aac" in probe(Path(s["path"]))[1])
            for s in segs
        )
        check(f"Recorder {codec}: потоки в MP4 соответствуют кодеку", codec_in_mp4 and bool(segs), _streams(probe(Path(segs[0]["path"]))[1]) if segs else "")
        if codec == "h264":
            high = all("Video: h264 (High)" in probe(Path(s["path"]))[1] for s in segs)
            check("Recorder h264: профиль High (перекодировано, а не copy Baseline)", high and bool(segs), _streams(probe(Path(segs[0]["path"]))[1]) if segs else "")
        if codec == "h265":
            hevc = all("Video: hevc (Main)" in probe(Path(s["path"]))[1] and "hvc1" in probe(Path(s["path"]))[1] for s in segs)
            check("Recorder h265: HEVC Main с тегом hvc1", hevc and bool(segs), _streams(probe(Path(segs[0]["path"]))[1]) if segs else "")
        rates = {k: mb_per_min(v["segments"]) for k, v in results.items() if v["segments"]}
        print("  скорость записи, МБ/мин:", {k: round(v, 2) for k, v in rates.items()})

    rates = {k: mb_per_min(v["segments"]) for k, v in results.items() if v["segments"]}
    if len(rates) == 3:
        check("copy: ~6–7,5 МБ/мин (как раньше)", 5.5 <= rates["copy"] <= 7.5, f"{rates['copy']:.2f} МБ/мин")
        check("H.264 medium: файлы меньше copy в 2+ раза", rates["h264"] <= rates["copy"] / 2.0 and rates["h264"] >= 1.2, f"{rates['h264']:.2f} против {rates['copy']:.2f} МБ/мин")
        check("H.265 medium: меньше H.264 и в 3+ раза меньше copy", rates["h265"] <= rates["h264"] and rates["h265"] <= rates["copy"] / 3.0, f"{rates['h265']:.2f} против {rates['h264']:.2f} / {rates['copy']:.2f} МБ/мин")

    _cleanup(win, tmp)
    return _summary(checks)


def _streams(info: str) -> str:
    lines = [line.strip() for line in info.splitlines() if "Stream #" in line or "Duration:" in line]
    return " ; ".join(lines)[:260]


def _cleanup(win: MainWindow, tmp: Path) -> None:
    try:
        if win.recorder.is_busy:
            win.recorder.stop_and_wait(8000)
        win.close()
    except Exception:
        pass
    QTest.qWait(200)
    shutil.rmtree(tmp, ignore_errors=True)


def _summary(checks: list[tuple[str, bool, str]]) -> int:
    passed = sum(1 for _, ok, _ in checks if ok)
    print(f"\nИТОГО: {passed}/{len(checks)} проверок пройдено")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
