"""Проверка возможностей GUI: длительность, ручной URL, поиск потока,
ручная остановка записи и обработка ошибки подключения.

Запуск: python tests/e2e_features.py [папка_для_скриншотов]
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
from camera_app.recorder import Recorder  # noqa: E402
from camera_app.util import mp4_duration  # noqa: E402


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    shot_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT
    shot_dir.mkdir(parents=True, exist_ok=True)
    checks: list[tuple[str, bool, str]] = []

    def check(name: str, cond: bool, detail: str = "") -> None:
        checks.append((name, bool(cond), detail))
        print(("PASS" if cond else "FAIL"), "-", name, ("| " + detail if detail else ""))

    def wait_ms(ms: int) -> None:
        """Ожидание в реальном цикле событий (QTest.qWait в цикле голодает фоновый поток)."""
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()

    def wait_until(pred, timeout: float, desc: str) -> bool:
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            if pred():
                return True
            wait_ms(50)
        return False

    tmp = Path(tempfile.mkdtemp(prefix="cam_feat_"))
    out_dir = tmp / "video"
    app = create_app([])
    win = MainWindow(config=AppConfig(folder=str(out_dir), duration_min=1), config_path=tmp / "settings.json")
    win.resize(1240, 860)
    win.show()
    QTest.qWait(400)

    # 1. Диапазон длительности 1–10 минут
    check("длительность: минимум 1", win.duration_spin.minimum() == 1)
    check("длительность: максимум 10", win.duration_spin.maximum() == 10)
    win.duration_spin.setValue(10)
    QTest.qWait(100)
    check("длительность 10 мин -> «Отрывки по 10:00»", win.remaining_label.text() == "Отрывки по 10:00", win.remaining_label.text())
    win.duration_spin.setValue(3)
    QTest.qWait(100)
    check("длительность 3 мин -> «Отрывки по 03:00»", win.remaining_label.text() == "Отрывки по 03:00", win.remaining_label.text())
    win.duration_spin.setValue(1)
    QTest.qWait(100)
    check("длительность 1 мин -> «Отрывки по 01:00»", win.remaining_label.text() == "Отрывки по 01:00", win.remaining_label.text())

    # 2. Автоадрес и ручной режим
    auto_url = "rtsp://192.168.1.196:554/user=admin&password=&channel=1&stream=0.sdp?real_stream"
    check("автоадрес сформирован", win.url_edit.text() == auto_url, win.url_edit.text())
    check("автоадрес: поле заблокировано", not win.url_edit.isEnabled())
    win.pass_edit.setText("secret")
    QTest.qWait(50)
    check("пароль скрыт в автоадресе", "password=***" in win.url_edit.text() and "secret" not in win.url_edit.text(), win.url_edit.text())
    win.manual_check.setChecked(True)
    QTest.qWait(50)
    check("ручной режим: поле активно и пароль виден", win.url_edit.isEnabled() and "password=secret" in win.url_edit.text(), win.url_edit.text())
    win.manual_check.setChecked(False)
    win.pass_edit.setText("")
    QTest.qWait(50)
    check("возврат к автоадресу", win.url_edit.text() == auto_url and not win.url_edit.isEnabled())

    # 3. Поиск потока
    QTest.mouseClick(win.detect_btn, Qt.MouseButton.LeftButton)
    found = wait_until(lambda: win._detect is None, 30, "поиск потока")
    log = win.log_view.toPlainText()
    check("поиск потока завершён", found)
    check("поиск нашёл Xiongmai/NETIP RTSP", "Поток найден: Xiongmai / NETIP RTSP" in log, log[-300:])
    check("после поиска адрес остался автоматическим", not win.manual_check.isChecked() and win.url_edit.text() == auto_url)
    check("кнопка поиска снова активна", win.detect_btn.isEnabled() and win.detect_btn.text() == "Найти поток")
    win.grab().save(str(shot_dir / "_shot_detect.png"))

    # 4. Подключение и ручная остановка записи
    QTest.mouseClick(win.connect_btn, Qt.MouseButton.LeftButton)
    live = wait_until(lambda: win._preview_state == "live" and win.video._image is not None, 20, "подключение")
    check("подключение и появление видео", live, win.info_label.text())
    wait_ms(3200)  # даём потоку прогреться и посчитать FPS
    check("FPS после прогрева правдоподобен (5–20)", 5 <= _fps_from_label(win.info_label.text()) <= 20, win.info_label.text())
    QTest.mouseClick(win.record_btn, Qt.MouseButton.LeftButton)
    check("запись стартовала", wait_until(lambda: win._rec_ui_state == "recording", 10, "старт записи"))
    wait_until(lambda: win.recorder.elapsed >= 2.0, 10, "2 секунды записи")
    check(
        "во время записи: прогресс отрывка и общий таймер",
        win.remaining_label.text().startswith("Отрывок 1 · осталось ")
        and win.elapsed_label.text().startswith("Прошло: ")
        and win.record_btn.text().endswith("Остановить запись")
        and win.badge.text().startswith("● ЗАПИСЬ "),
        f"{win.elapsed_label.text()} | {win.remaining_label.text()} | {win.badge.text()}",
    )
    check(
        "во время записи параметры заблокированы",
        not win.folder_edit.isEnabled() and not win.duration_spin.isEnabled() and not win.connect_btn.isEnabled(),
    )
    wait_until(lambda: win.recorder.elapsed >= 5.0, 12, "5 секунд записи")
    QTest.mouseClick(win.record_btn, Qt.MouseButton.LeftButton)
    stopped = wait_until(lambda: win._rec_ui_state == "idle", 15, "остановка записи")
    QTest.qWait(300)
    win.grab().save(str(shot_dir / "_shot_stopped.png"))
    check("ручная остановка записи", stopped, win.rec_status_label.text())
    path = win._last_saved_path
    ok_file = bool(path and Path(path).exists())
    check("файл после ручной остановки существует", ok_file, str(path))
    if ok_file:
        size = Path(path).stat().st_size
        info = subprocess.run([find_ffmpeg(), "-hide_banner", "-i", str(path)], capture_output=True, text=True).stderr
        m = re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)", info)
        dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else -1
        check("файл содержит h264+aac", "Video: h264" in info and "Audio: aac" in info)
        check("длительность ручной записи 4–8 с", 4.0 <= dur <= 8.0, f"duration={dur} size={size}")
        saved_clip = shot_dir / "_feature_manual_stop.mp4"
        shutil.copy2(path, saved_clip)
    check("после остановки запись снова доступна", win.record_btn.isEnabled() and win.record_btn.text().endswith("Начать запись"), win.record_btn.text())
    check("статус сохранения показан", win.rec_status_label.text().startswith("Сохранено отрывков: 1"), win.rec_status_label.text())
    check("метка «Отрывков: 1»", win.remaining_label.text() == "Отрывков: 1", win.remaining_label.text())
    log = win.log_view.toPlainText()
    check("в журнале есть сохранение отрывка 1", "Отрывок 1 сохранён" in log)
    check("кнопка «Открыть папку» активна", win.open_folder_btn.isEnabled())
    check("имя файла содержит номер отрывка _001", bool(path and path.name.endswith("_001.mp4")), str(path))

    # 5. Отключение и проверка непрерывной сегментации на коротких отрывках (5 с)
    QTest.mouseClick(win.connect_btn, Qt.MouseButton.LeftButton)
    disc = wait_until(lambda: win._preview_state == "idle" and win.connect_btn.text() == "Подключиться", 8, "отключение")
    check("отключение от камеры", disc, win.badge.text())

    rec = Recorder(find_ffmpeg())
    seg_events: list[dict] = []
    fin_events: list[dict] = []
    rec.segment_saved.connect(seg_events.append)
    rec.finished.connect(fin_events.append)
    prefix = tmp / "segments" / "sess"
    t_seg = time.monotonic()
    check("Recorder: сессия запущена (отрывки по 5 с)", rec.start(auto_url, prefix, 5))
    two_saved = wait_until(lambda: len(rec.saved_segments) >= 2 and rec.current_index >= 3, 30, "два отрывка по 5 с")
    wait_until(lambda: rec.elapsed >= 11.5, 10, "середина третьего отрывка")
    check("Recorder: во время записи сессия активна, состояние recording", rec.state == "recording" and rec.is_busy, f"state={rec.state} idx={rec.current_index} elapsed={rec.elapsed:.1f}")
    elapsed_at_stop = rec.elapsed
    rec.stop()
    rec_stopped = wait_until(lambda: not rec.is_busy, 12, "остановка сессии")
    wall_seg = time.monotonic() - t_seg
    info = fin_events[0] if fin_events else {}
    segs = info.get("segments") or []
    durs = [round(float(s["duration"]), 2) for s in segs]
    check("Recorder: остановка сессии", rec_stopped and rec.state == "idle", rec.state)
    check(
        "Recorder: запись сама создала >= 3 отрывка подряд (2 закрытых + текущий)",
        two_saved and info.get("ok") is True and info.get("count", 0) >= 3,
        f"count={info.get('count')} durations={durs} indices={[s['index'] for s in segs]}",
    )
    check(
        "Recorder: нумерация отрывков 1..N и все события сохранения получены",
        [s["index"] for s in segs] == list(range(1, len(segs) + 1))
        and [e["index"] for e in seg_events] == [s["index"] for s in segs],
        str([s["index"] for s in segs]),
    )
    check(
        "Recorder: полные отрывки ~5 с, последний — частичный",
        len(durs) >= 3 and all(2.5 <= d <= 7.5 for d in durs[:2]) and 0.3 <= durs[-1] <= 7.5,
        str(durs),
    )
    check(
        "Recorder: все файлы на диске и читаются как MP4",
        len(segs) >= 3 and all(Path(s["path"]).exists() and mp4_duration(Path(s["path"])) is not None for s in segs),
        ", ".join(Path(s["path"]).name for s in segs),
    )
    total_dur = sum(float(s["duration"]) for s in segs)
    check(
        "Recorder: сумма длительностей отрывков = учтённому времени записи (без разрывов)",
        abs(total_dur - elapsed_at_stop) <= 2.5 and -0.5 <= wall_seg - total_dur <= 4.0,
        f"wall={wall_seg:.2f}s elapsed_at_stop={elapsed_at_stop:.2f}s sum_durations={total_dur:.2f}s",
    )
    check("Recorder: итоговое сообщение с числом отрывков", str(info.get("message", "")).startswith(f"Запись остановлена. Отрывков: {len(segs)}"), str(info.get("message", "")))

    # 6. Ошибка подключения (закрытый порт)
    win.port_spin.setValue(555)
    QTest.qWait(50)
    QTest.mouseClick(win.connect_btn, Qt.MouseButton.LeftButton)
    failed = wait_until(lambda: win._preview_state == "idle" and win._preview is None and win.connect_btn.text() == "Подключиться", 20, "ошибка подключения")
    QTest.qWait(300)
    win.grab().save(str(shot_dir / "_shot_error.png"))
    log = win.log_view.toPlainText()
    check("недоступный порт: подключение корректно завершилось ошибкой", failed, win.badge.text())
    check("бейдж «ОШИБКА»", win.badge.property("state") == "error" and win.badge.text() == "ОШИБКА", win.badge.text())
    check("поля снова доступны для редактирования", win.port_spin.isEnabled() and win.host_edit.isEnabled())
    check("кнопка записи заблокирована", not win.record_btn.isEnabled())
    check(
        "в журнале есть причина",
        ("не отвечает" in log or "отклонила соединение" in log or "недоступна" in log)
        and "Не удалось подключиться" in log,
        log[-260:].replace("\n", " | "),
    )
    check("видео-заглушка показывает ошибку", "Не удалось открыть поток" in win.video._title, win.video._title)
    win.port_spin.setValue(554)
    QTest.qWait(50)

    win.close()
    QTest.qWait(200)
    try:
        shutil.rmtree(tmp, ignore_errors=True)
    except Exception:
        pass
    passed = sum(1 for _, ok, _ in checks if ok)
    print(f"\nИТОГО: {passed}/{len(checks)} проверок пройдено")
    return 0 if passed == len(checks) else 1


def _fps_from_label(text: str) -> float:
    m = re.search(r"(\d+)\s*кадр/с", text)
    return float(m.group(1)) if m else -1.0


if __name__ == "__main__":
    raise SystemExit(main())
