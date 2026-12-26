"""Сквозной тест GUI: непрерывная запись отрывками по 1 минуте до ручной остановки.

Проверяет: подключение, старт записи, автоматическое создание следующих отрывков
(минимум два полных отрывка по 1 минуте + третий в работе), ручную остановку,
сохранение всех файлов, содержимое MP4 (H.264 + AAC) и отключение.

Запуск (нужен доступ к камере 192.168.1.196):
    python tests/e2e_gui.py [минут_в_отрывке] [папка_для_скриншотов]
Длительность теста — примерно 2 × минут_в_отрывке + 10 секунд.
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


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    minutes = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    shot_dir = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT
    shot_dir.mkdir(parents=True, exist_ok=True)
    segment_sec = minutes * 60
    ffmpeg = find_ffmpeg()

    def wait_ms(ms: int) -> None:
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()

    tmp = Path(tempfile.mkdtemp(prefix="cam_e2e_"))
    out_dir = tmp / "video"
    app = create_app([])
    cfg = AppConfig(folder=str(out_dir), duration_min=minutes)
    win = MainWindow(config=cfg, config_path=tmp / "settings.json")
    win.resize(1240, 860)
    win.show()
    wait_ms(500)
    win.grab().save(str(shot_dir / "_shot_idle.png"))

    result: dict = {"ok": False, "error": ""}
    state = {
        "phase": "start",
        "t0": 0.0,
        "t_rec_click": 0.0,
        "t_stop_click": 0.0,
        "t_rec_done": 0.0,
        "shot_chunk2": False,
        "shot_chunk3": False,
    }

    def finish(ok: bool, error: str = "") -> None:
        result["ok"] = ok
        result["error"] = error
        win.close()
        app.quit()

    def probe(path: Path) -> tuple[float, str]:
        info = subprocess.run([ffmpeg, "-hide_banner", "-i", str(path)], capture_output=True, text=True).stderr
        match = re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)", info)
        duration = int(match.group(1)) * 3600 + int(match.group(2)) * 60 + float(match.group(3)) if match else -1.0
        return duration, info

    def tick() -> None:
        now = time.monotonic()
        phase = state["phase"]
        if phase == "start":
            state["phase"] = "connecting"
            state["t_connect"] = now
            print("Click: Подключиться")
            QTest.mouseClick(win.connect_btn, Qt.MouseButton.LeftButton)
            return
        if phase == "connecting":
            if win._preview_state == "live" and win.video._image is not None:
                state["phase"] = "wait_frames"
                state["t_live"] = now
                print(f"LIVE через {now - state['t_connect']:.2f} с; info: {win.info_label.text()}")
            elif win._preview is None and win.badge.property("state") == "error":
                finish(False, "Не удалось подключиться: " + win.log_view.toPlainText()[-500:])
            elif now - state["t_connect"] > 25:
                finish(False, "Таймаут подключения")
            return
        if phase == "wait_frames":
            if now - state["t_live"] >= 1.5:
                win.grab().save(str(shot_dir / "_shot_live.png"))
                print("Enabled record:", win.record_btn.isEnabled(), "| info:", win.info_label.text())
                if not win.record_btn.isEnabled():
                    finish(False, "Кнопка записи не активна после появления потока")
                    return
                state["phase"] = "recording"
                state["t_rec_click"] = now
                print("Click: Начать запись")
                QTest.mouseClick(win.record_btn, Qt.MouseButton.LeftButton)
            return
        if phase == "recording":
            saved = win._saved_segments
            if (
                len(saved) >= 1
                and not state["shot_chunk2"]
                and win._rec_ui_state == "recording"
                and win.recorder.current_index >= 2
                and win.recorder.elapsed - segment_sec * 1 >= 5.0
            ):
                state["shot_chunk2"] = True
                win.grab().save(str(shot_dir / "_shot_recording_chunk2.png"))
                print(
                    f"Идёт отрывок {win.recorder.current_index}: elapsed={win.recorder.elapsed:.1f}s "
                    f"badge={win.badge.text()!r} | {win.rec_status_label.text()}"
                )
            if len(saved) >= 2:
                if not state["shot_chunk3"]:
                    state["shot_chunk3"] = True
                    win.grab().save(str(shot_dir / "_shot_recording_chunk3.png"))
                    print(
                        f"Сохранено 2 отрывка; идёт отрывок {win.recorder.current_index}: "
                        f"elapsed={win.recorder.elapsed:.1f}s | {win.rec_status_label.text()}"
                    )
                state["phase"] = "stopping"
                state["t_stop_click"] = now
                print(f"Click: Остановить запись (через {now - state['t_rec_click']:.2f} с после старта)")
                QTest.mouseClick(win.record_btn, Qt.MouseButton.LeftButton)
                return
            if win._rec_ui_state == "idle":
                finish(False, "Запись неожиданно остановилась: " + win.rec_status_label.text())
                return
            if now - state["t_rec_click"] > 2 * segment_sec + 45:
                finish(False, "Таймаут ожидания двух отрывков")
            return
        if phase == "stopping":
            if win._rec_ui_state == "idle":
                state["t_rec_done"] = now
                state["phase"] = "done"
                wait_ms(300)
                win.grab().save(str(shot_dir / "_shot_done.png"))
                return
            if now - state["t_stop_click"] > 15:
                finish(False, "Запись не остановилась за 15 с")
            return
        if phase == "done":
            check_done()

    def check_done() -> None:
        segments = list(win.recorder.saved_segments)
        print("Статус:", win.rec_status_label.text())
        print("Метки:", win.elapsed_label.text(), "|", win.remaining_label.text())
        print("Отрывков в итоге:", len(segments))
        if win._rec_ui_state != "idle":
            finish(False, f"UI не вернулся в idle: {win._rec_ui_state}")
            return
        if len(segments) < 3:
            finish(False, f"Ожидалось минимум 3 файла (2 полных + текущий), получено {len(segments)}")
            return
        wait_wall = state["t_stop_click"] - state["t_rec_click"]
        stop_wall = state["t_rec_done"] - state["t_stop_click"]
        print(f"От клика «Начать» до клика «Остановить»: {wait_wall:.2f} с; остановка: {stop_wall:.2f} с")
        if wait_wall < 2 * segment_sec - 3:
            finish(False, f"Второй отрывок закрылся слишком рано: {wait_wall:.1f} с")
            return
        if stop_wall > 12:
            finish(False, f"Остановка заняла слишком много: {stop_wall:.1f} с")
            return
        # Первые два отрывка — полные (длина около минуты), последний — частичный.
        for i in range(2):
            seg = segments[i]
            path = Path(seg["path"])
            dur, info = probe(path)
            size = path.stat().st_size
            print(f"Отрывок {i + 1}: {path.name} — {dur:.2f} с, {size} байт")
            if abs(dur - segment_sec) > 3.0:
                finish(False, f"Длительность отрывка {i + 1} = {dur:.2f} с, ожидалось ~{segment_sec} с")
                return
            if "Video: h264" not in info or "Audio: aac" not in info:
                finish(False, f"В отрывке {i + 1} нет потоков h264+aac")
                return
            if seg["index"] != i + 1:
                finish(False, f"Неверная нумерация отрывков: {[s['index'] for s in segments]}")
                return
        last = segments[-1]
        last_path = Path(last["path"])
        last_dur, last_info = probe(last_path)
        last_size = last_path.stat().st_size
        print(f"Последний отрывок {last['index']}: {last_path.name} — {last_dur:.2f} с, {last_size} байт")
        if last_dur <= 0.3 or last_dur > segment_sec + 3.0:
            finish(False, f"Неожиданная длительность последнего отрывка: {last_dur:.2f} с")
            return
        if "Video: h264" not in last_info or "Audio: aac" not in last_info:
            finish(False, "В последнем отрывке нет потоков h264+aac")
            return
        # Все файлы на диске и не пересекаются по номерам.
        files = sorted(out_dir.glob("camera_*.mp4"))
        print("Файлы в папке:", [f.name for f in files])
        if len(files) != len(segments):
            finish(False, f"На диске {len(files)} файлов, а учтено {len(segments)}")
            return
        indices = [s["index"] for s in segments]
        if indices != sorted(set(indices)) or indices[0] != 1:
            finish(False, f"Нарушена нумерация отрывков: {indices}")
            return
        # Интерфейс после остановки.
        status = win.rec_status_label.text()
        log = win.log_view.toPlainText()
        checks = {
            "статус с итогом": status.startswith(f"Сохранено отрывков: {len(segments)}"),
            "метка «Отрывков: N»": win.remaining_label.text() == f"Отрывков: {len(segments)}",
            "кнопка снова «Начать запись»": win.record_btn.isEnabled() and win.record_btn.text().endswith("Начать запись"),
            "папка и длительность разблокированы": win.folder_edit.isEnabled() and win.duration_spin.isEnabled(),
            "в журнале сохранение 1-го отрывка": "Отрывок 1 сохранён" in log,
            "в журнале сохранение 2-го отрывка": "Отрывок 2 сохранён" in log,
            "в журнале итог": f"Запись остановлена. Отрывков: {len(segments)}" in log,
            "последний файл запомнен": bool(win._last_saved_path and win._last_saved_path.exists()),
            "кнопка «Открыть папку» активна": win.open_folder_btn.isEnabled(),
        }
        bad = [name for name, ok in checks.items() if not ok]
        if bad:
            finish(False, "Проблемы интерфейса: " + "; ".join(bad))
            return
        # Отключение.
        QTest.mouseClick(win.connect_btn, Qt.MouseButton.LeftButton)
        wait_ms(900)
        print(
            "После отключения: state=", win._preview_state, "badge=", win.badge.text(),
            "connect_btn=", win.connect_btn.text(), "record_enabled=", win.record_btn.isEnabled(),
        )
        if win._preview_state != "idle" or win.connect_btn.text() != "Подключиться" or win.record_btn.isEnabled():
            finish(False, "Некорректное состояние после отключения")
            return
        result.update(
            {
                "segments": [(s["index"], round(float(s["duration"]), 2), int(s["size"])) for s in segments],
                "total_duration": round(sum(float(s["duration"]) for s in segments), 2),
                "total_size": sum(int(s["size"]) for s in segments),
                "wait_wall": round(wait_wall, 2),
                "stop_wall": round(stop_wall, 2),
            }
        )
        finish(True)

    timer = QTimer()
    timer.setInterval(100)
    timer.timeout.connect(tick)
    timer.start()
    QTimer.singleShot((2 * segment_sec + 90) * 1000, lambda: finish(False, "Общий таймаут теста"))
    app.exec()
    print("RESULT:", result)
    try:
        shutil.rmtree(tmp, ignore_errors=True)
    except Exception:
        pass
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
