"""Непрерывная запись RTSP-потока в MP4-отрывки через ffmpeg.

Один процесс ffmpeg пишет поток и сам режет его на отрывки заданной длины
(-f segment). Видео либо копируется как есть (copy), либо перекодируется в
H.264 / H.265 с уменьшенным размером файла. Запись идёт, пока не вызван stop().
"""
from __future__ import annotations

import re
import time
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QTimer, Signal

from .config import (
    DEFAULT_VIDEO_CODEC,
    DEFAULT_VIDEO_QUALITY,
    VIDEO_CODECS,
    VIDEO_QUALITIES,
)
from .rtsp import friendly_rtsp_error, mask_url
from .util import format_hms, format_size, mp4_duration

_PREFIX_RE = re.compile(r"^\[[^\]]*@\s*0x[0-9a-fA-F]+\]\s*")
_RETRY_DELAY_MS = 1500
_SCAN_INTERVAL_MS = 350
_KILL_TIMEOUT_MS = 8000
_OUTPUT_ERROR_MARKERS = (
    "failed to open segment",
    "could not write header",
    "error opening output",
    "failed to open output",
    "error opening output files",
)

# CRF для перекодирования: чем больше число, тем сильнее сжатие и меньше файл.
# Для 1280×720 / 12 кадр/с: H.264 — ~3,9 / 2,4 / 1,3 МБ/мин, H.265 — ~2,9 / 1,7 / 1,0 МБ/мин
# (без перекодирования — ~6,7 МБ/мин).
_CRF = {
    "h264": {"high": 25, "medium": 28, "low": 31},
    "h265": {"high": 27, "medium": 30, "low": 33},
}


def normalize_codec(codec: str | None) -> str:
    text = str(codec or "").strip().lower()
    return text if text in VIDEO_CODECS else DEFAULT_VIDEO_CODEC


def normalize_quality(quality: str | None) -> str:
    text = str(quality or "").strip().lower()
    return text if text in VIDEO_QUALITIES else DEFAULT_VIDEO_QUALITY


def video_encoder_args(codec: str, quality: str, segment_sec: float) -> list[str]:
    """Параметры кодирования видео для ffmpeg.

    * copy — видео копируется из потока без перекодирования;
    * h264 — libx264, очень быстрый пресет, CRF по качеству, yuv420p для совместимости;
    * h265 — libx265 (HEVC), тег hvc1 для плееров Windows/Apple.
    При перекодировании ключевые кадры принудительно ставятся раз в segment_sec секунд:
    по ним ffmpeg режет отрывки нужной длины (иначе разрез попадёт на случайный keyframe).
    """
    codec = normalize_codec(codec)
    quality = normalize_quality(quality)
    if codec == "copy":
        return ["-c:v", "copy"]
    crf = _CRF[codec][quality]
    key_interval = max(1, int(round(float(segment_sec))))
    key_frames = ["-force_key_frames", f"expr:gte(t,n_forced*{key_interval})"]
    if codec == "h264":
        return [
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-crf", str(crf),
            "-pix_fmt", "yuv420p",
            "-sc_threshold", "0",
            *key_frames,
        ]
    return [
        "-c:v", "libx265",
        "-preset", "veryfast",
        "-crf", str(crf),
        "-pix_fmt", "yuv420p",
        "-tag:v", "hvc1",
        "-x265-params", "log-level=error:scenecut=0",
        *key_frames,
    ]


class Recorder(QObject):
    """
    Сессия непрерывной записи отрывками.

    * Видео либо копируется как есть (-c:v copy, без потери качества и нагрузки на CPU),
      либо перекодируется в H.264 (libx264) или H.265 (libx265) с выбранным качеством —
      файлы получаются в 2–4 раза меньше.
    * Звук G.711 (pcm_alaw) перекодируется в AAC — иначе MP4 его не примет.
    * Отрывки: ffmpeg -f segment -segment_time N ... <префикс>_%03d.mp4. Разрез идёт
      по ключевому кадру, поэтому отрывок может быть на доли секунды длиннее N.
    * Остановка: в stdin ffmpeg пишется 'q', он дописывает текущий отрывок и закрывает MP4.
    * Обрыв потока (ffmpeg завершился сам, пока идёт сессия): сессия не заканчивается,
      через 1.5 с ffmpeg перезапускается со следующим номером отрывка.
    * Закрытые отрывки определяются по появлению файла со следующим номером;
      по каждому выдаётся сигнал segment_saved.
    """

    process_started = Signal(str)               # путь к текущему файлу (процесс запущен)
    progress = Signal(float, float, int, float)  # всего прошло, длина отрывка, № отрывка, прошло в отрывке
    segment_saved = Signal(dict)                # index, path, size, duration
    finished = Signal(dict)                     # итог сессии (см. _build_info)
    log = Signal(str)                           # сообщения для журнала
    state_changed = Signal(str)                 # idle | starting | recording | reconnecting | stopping

    def __init__(self, ffmpeg: str | None, parent=None) -> None:
        super().__init__(parent)
        self.ffmpeg = ffmpeg
        self._proc = QProcess(self)
        self._proc.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        self._proc.readyReadStandardOutput.connect(self._read_stdout)
        self._proc.readyReadStandardError.connect(self._read_stderr)
        self._proc.finished.connect(self._on_finished)
        self._proc.errorOccurred.connect(self._on_error)
        self._proc.started.connect(self._on_started)

        self._stdout_buf = ""
        self._stderr_buf = ""
        self._stderr_tail: list[str] = []
        self._prefix: Path | None = None
        self._url = ""
        self._segment_sec = 0.0
        self._codec = DEFAULT_VIDEO_CODEC
        self._quality = DEFAULT_VIDEO_QUALITY
        self._elapsed = 0.0          # всего записано в сессии (сумма по процессам)
        self._base_elapsed = 0.0     # записано предыдущими процессами сессии
        self._proc_elapsed = 0.0     # out_time текущего процесса ffmpeg
        self._start_index = 1        # номер первого отрывка текущего процесса
        self._current_index = 1      # номер отрывка, который пишется сейчас
        self._highest_used = 0       # наибольший номер, для которого ffmpeg создавал файл
        self._saved: dict[int, dict] = {}
        self._bad: set[int] = set()
        self._state = "idle"
        self._stopping = False
        self._session_active = False
        self._finalized = True
        self._failure = ""
        self._last_error = ""
        self._last_problem = ""
        self._last_problem_is_output = False
        self._restart_delay_ms = _RETRY_DELAY_MS

        self._kill_timer = QTimer(self)
        self._kill_timer.setSingleShot(True)
        self._kill_timer.timeout.connect(self._force_kill)

        self._restart_timer = QTimer(self)
        self._restart_timer.setSingleShot(True)
        self._restart_timer.timeout.connect(self._restart_after_failure)

        self._scan_timer = QTimer(self)
        self._scan_timer.setInterval(_SCAN_INTERVAL_MS)
        self._scan_timer.timeout.connect(self._on_scan_tick)

    # --- состояние ---------------------------------------------------------
    @property
    def state(self) -> str:
        return self._state

    @property
    def is_busy(self) -> bool:
        return self._state in ("starting", "recording", "reconnecting", "stopping")

    @property
    def elapsed(self) -> float:
        """Сколько всего записано в текущей сессии, секунд."""
        return self._elapsed

    @property
    def current_index(self) -> int:
        return self._current_index

    @property
    def current_path(self) -> str:
        if self._prefix is None:
            return ""
        return str(self._path_for(self._current_index))

    @property
    def last_problem(self) -> str:
        """Причина последнего обрыва/ошибки записи для журнала и диагностики."""
        return self._last_problem

    def set_reconnect_delay(self, delay_ms: int) -> None:
        """Задаёт паузу перед следующим перезапуском ffmpeg в текущей сессии."""
        self._restart_delay_ms = max(500, int(delay_ms))

    @property
    def last_problem_is_output(self) -> bool:
        """Последняя ошибка связана с открытием/записью выходного файла."""
        return self._last_problem_is_output

    @property
    def saved_segments(self) -> list[dict]:
        return [self._saved[k] for k in sorted(self._saved)]

    def _set_state(self, state: str) -> None:
        if self._state != state:
            self._state = state
            self.state_changed.emit(state)

    def _path_for(self, index: int) -> Path:
        assert self._prefix is not None
        return Path(f"{self._prefix}_{index:03d}.mp4")

    # --- запуск / остановка ------------------------------------------------
    def start(
        self,
        url: str,
        prefix: str | Path,
        segment_sec: float,
        codec: str = DEFAULT_VIDEO_CODEC,
        quality: str = DEFAULT_VIDEO_QUALITY,
    ) -> bool:
        """Начать сессию записи отрывками по segment_sec секунд.

        prefix — путь без суффикса: файлы будут <prefix>_001.mp4, <prefix>_002.mp4, ...
        codec — "copy" (без перекодирования), "h264" или "h265"; quality — "high" | "medium" | "low".
        """
        if self.is_busy:
            return False
        prefix = Path(prefix)
        segment_sec = float(segment_sec)
        if segment_sec < 1:
            self._fail_immediately("слишком маленькая длина отрывка")
            return False
        if not self.ffmpeg or not Path(self.ffmpeg).is_file():
            self._fail_immediately("ffmpeg.exe не найден")
            return False
        try:
            prefix.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._fail_immediately(f"не удалось создать папку: {exc}")
            return False
        # Проверяем запись в папку до запуска ffmpeg: иначе при закрытой на запись
        # папке процесс стартует, не может открыть выходной файл и бесконечно
        # перезапускается с неинформативным «Nothing was written into output file».
        probe = prefix.parent / f".multicam_write_test_{time.time_ns()}.tmp"
        try:
            with probe.open("wb") as handle:
                handle.write(b"test")
        except OSError as exc:
            self._fail_immediately(f"нет прав на запись в папку {prefix.parent}: {exc}")
            return False
        finally:
            try:
                probe.unlink()
            except OSError:
                pass
        # Убираем старые файлы с тем же префиксом, чтобы не перепутать их с новыми.
        for old in prefix.parent.glob(f"{prefix.name}_[0-9][0-9][0-9].mp4"):
            try:
                old.unlink()
            except OSError as exc:
                self._fail_immediately(f"не удалось перезаписать файл {old.name}: {exc}")
                return False

        self._url = url
        self._prefix = prefix
        self._segment_sec = segment_sec
        self._codec = normalize_codec(codec)
        self._quality = normalize_quality(quality)
        self._elapsed = 0.0
        self._base_elapsed = 0.0
        self._proc_elapsed = 0.0
        self._start_index = 1
        self._current_index = 1
        self._highest_used = 0
        self._saved = {}
        self._bad = set()
        self._stopping = False
        self._session_active = True
        self._finalized = False
        self._failure = ""
        self._last_error = ""
        self._last_problem = ""
        self._last_problem_is_output = False
        self._restart_delay_ms = _RETRY_DELAY_MS
        self._set_state("starting")
        self._scan_timer.start()
        return self._launch_process(1)

    def _launch_process(self, start_index: int) -> bool:
        assert self._prefix is not None
        self._start_index = start_index
        self._current_index = start_index
        self._proc_elapsed = 0.0
        self._stdout_buf = ""
        self._stderr_buf = ""
        self._stderr_tail = []
        self._failure = ""
        args = self._build_args(start_index)
        self._proc.start(self.ffmpeg or "", args)
        return True

    def _build_args(self, start_index: int) -> list[str]:
        """Аргументы командной строки ffmpeg для запуска записи с номера start_index."""
        assert self._prefix is not None
        args = [
            "-hide_banner",
            "-loglevel", "warning",
            "-y",
            "-rtsp_transport", "tcp",
            "-timeout", "10000000",
            "-i", self._url,
            "-map", "0:v:0",
            "-map", "0:a:0?",
        ]
        args += video_encoder_args(self._codec, self._quality, self._segment_sec)
        args += [
            "-c:a", "aac",
            "-b:a", "32k",
            "-f", "segment",
            "-segment_time", str(int(round(self._segment_sec))),
        ]
        if self._codec != "copy":
            # При перекодировании keyframe стоит ровно на границе отрывка (с точностью до кадра);
            # delta в 1 с позволяет разрезу сработать на этом keyframe, а не на следующем.
            args += ["-segment_time_delta", "1.0"]
        args += [
            "-segment_start_number", str(start_index),
            "-reset_timestamps", "1",
            "-segment_format", "mp4",
            "-segment_format_options", "movflags=+faststart",
            "-progress", "pipe:1",
            "-nostats",
            f"{self._prefix}_%03d.mp4",
        ]
        return args

    def stop(self) -> None:
        """Остановить сессию: текущий отрывок дописывается и сохраняется."""
        if self._state not in ("starting", "recording", "reconnecting"):
            return
        self._stopping = True
        self._restart_timer.stop()
        self._set_state("stopping")
        if self._proc.state() != QProcess.ProcessState.NotRunning:
            # 'q' — штатная команда ffmpeg на завершение: текущий отрывок закрывается корректно.
            self._proc.write(b"q\n")
            self._proc.waitForBytesWritten(500)
            self._kill_timer.start(_KILL_TIMEOUT_MS)
        else:
            # Процесс уже упал и ждёт перезапуска — завершаем сессию сразу.
            self._finish_session(self._proc.exitCode() if self._proc.exitCode() else -1)

    def stop_and_wait(self, timeout_ms: int = 8000) -> None:
        """Синхронная остановка (используется при закрытии окна)."""
        if not self.is_busy:
            return
        self.stop()
        if self._proc.state() != QProcess.ProcessState.NotRunning:
            self._proc.waitForFinished(timeout_ms)
        if self._proc.state() != QProcess.ProcessState.NotRunning:
            self._proc.kill()
            self._proc.waitForFinished(1500)
        if not self._finalized:
            # На случай, если сигнал finished не был доставлен во время ожидания.
            self._on_finished(self._proc.exitCode(), self._proc.exitStatus())

    def shutdown(self) -> None:
        """Аварийное завершение процесса при выходе из программы."""
        self._kill_timer.stop()
        self._restart_timer.stop()
        self._scan_timer.stop()
        self._session_active = False
        if self._proc.state() != QProcess.ProcessState.NotRunning:
            self._proc.kill()
            self._proc.waitForFinished(2000)

    def _force_kill(self) -> None:
        if self._proc.state() != QProcess.ProcessState.NotRunning:
            self._failure = "ffmpeg не завершился по команде остановки"
            self._proc.kill()

    # --- чтение вывода ffmpeg ---------------------------------------------
    def _read_stdout(self) -> None:
        raw = bytes(self._proc.readAllStandardOutput())
        if raw:
            self._stdout_buf += raw.decode("utf-8", "replace")
        while "\n" in self._stdout_buf:
            line, self._stdout_buf = self._stdout_buf.split("\n", 1)
            line = line.strip()
            if not line or "=" not in line:
                continue
            key, value = line.split("=", 1)
            if key in ("out_time_us", "out_time_ms"):
                try:
                    micros = int(value)
                except ValueError:
                    continue
                if micros < 0:
                    continue
                proc_elapsed = micros / 1_000_000.0
                if proc_elapsed <= self._proc_elapsed:
                    continue
                self._proc_elapsed = proc_elapsed
                elapsed = self._base_elapsed + proc_elapsed
                if elapsed > self._elapsed:
                    self._elapsed = elapsed
                if self._state in ("starting", "reconnecting") and proc_elapsed > 0:
                    self._set_state("recording")
                seg_elapsed = proc_elapsed - (self._current_index - self._start_index) * self._segment_sec
                seg_elapsed = max(0.0, min(self._segment_sec, seg_elapsed))
                self.progress.emit(self._elapsed, self._segment_sec, self._current_index, seg_elapsed)

    def _read_stderr(self) -> None:
        raw = bytes(self._proc.readAllStandardError())
        if not raw:
            return
        self._stderr_buf += raw.decode("utf-8", "replace")
        while "\n" in self._stderr_buf:
            line, self._stderr_buf = self._stderr_buf.split("\n", 1)
            line = line.strip()
            if line:
                self._stderr_tail.append(line)
                if len(self._stderr_tail) > 40:
                    del self._stderr_tail[:-40]

    def _last_error_detail(self) -> str:
        if not self._stderr_tail:
            return ""
        # Отбрасываем безвредные предупреждения, чтобы в журнал попала настоящая причина.
        meaningful = [
            line
            for line in self._stderr_tail
            if "Timestamps are unset in a packet" not in line
            and "Guessed Channel Layout" not in line
            and "deprecated and will stop working" not in line
            and "deprecated pixel format" not in line
        ]
        if not meaningful:
            return ""
        error_words = (
            "failed",
            "could not",
            "cannot",
            "can't",
            "error",
            "no such file",
            "permission denied",
            "access is denied",
            "no space",
            "read-only",
            "invalid argument",
            "unknown encoder",
            "unable to",
            "not found",
        )
        priority = [
            line
            for line in meaningful
            if any(word in line.lower() for word in error_words)
        ]
        selected = priority[:3] if priority else meaningful[-3:]
        raw = "\n".join(selected)
        friendly = friendly_rtsp_error(raw)
        if friendly:
            return friendly
        cleaned = "\n".join(_PREFIX_RE.sub("", line).strip() for line in selected)
        return mask_url(cleaned)[:500]

    # --- отрывки -----------------------------------------------------------
    def _list_segment_files(self) -> dict[int, Path]:
        if self._prefix is None:
            return {}
        pattern = re.compile(r"^" + re.escape(self._prefix.name) + r"_(\d{3,})\.mp4$")
        result: dict[int, Path] = {}
        try:
            entries = list(self._prefix.parent.iterdir())
        except OSError:
            return result
        for path in entries:
            match = pattern.match(path.name)
            if match and path.is_file():
                result[int(match.group(1))] = path
        return result

    def _on_scan_tick(self) -> None:
        self._scan_segments(final=False)

    def _scan_segments(self, final: bool) -> None:
        """Найти закрытые отрывки и выдать по ним segment_saved.

        Пока запись идёт, закрытым считается отрывок, после которого ffmpeg уже
        создал файл со следующим номером. При final=True закрытыми считаются все.
        """
        files = self._list_segment_files()
        if not files:
            return
        max_index = max(files)
        if max_index > self._highest_used:
            self._highest_used = max_index
        if not final:
            if max_index > self._current_index:
                self._current_index = max_index
            indices = [idx for idx in sorted(files) if idx < max_index]
        else:
            indices = sorted(files)
        for idx in indices:
            if idx in self._saved or idx in self._bad:
                continue
            self._finalize_segment(idx, files[idx], final=final)

    def _finalize_segment(self, index: int, path: Path, final: bool) -> None:
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        duration = mp4_duration(path) if size > 0 else None
        if duration is None or size < 1024:
            if not final:
                # Файл ещё не закрыт ffmpeg — проверим на следующем тике.
                return
            try:
                path.unlink()
            except OSError:
                pass
            self._bad.add(index)
            self.log.emit(f"Отрывок {index} повреждён и удалён: {path.name}")
            if not self._last_error:
                self._last_error = "последний отрывок повреждён и удалён"
            return
        info = {"index": index, "path": str(path), "size": size, "duration": duration}
        self._saved[index] = info
        self.segment_saved.emit(dict(info))

    # --- сигналы QProcess --------------------------------------------------
    def _on_started(self) -> None:
        path = self.current_path
        if path:
            self.process_started.emit(path)

    def _on_error(self, error: QProcess.ProcessError) -> None:
        if error != QProcess.ProcessError.FailedToStart:
            return
        reason = "не удалось запустить ffmpeg.exe" + (
            f" ({self._proc.errorString()})" if self._proc.errorString() else ""
        )
        if self._session_active and not self._finalized:
            self._abort_with_error(reason)
        else:
            self._fail_immediately(reason)

    def _on_finished(self, exit_code: int, exit_status: QProcess.ExitStatus) -> None:
        if self._finalized:
            return
        # Дочитываем остатки вывода, чтобы не потерять последние значения прогресса.
        self._read_stdout()
        self._read_stderr()
        self._kill_timer.stop()
        self._scan_timer.stop()
        self._base_elapsed += self._proc_elapsed
        if self._base_elapsed > self._elapsed:
            self._elapsed = self._base_elapsed
        # Закрываем последний отрывок этого процесса (или удаляем, если он битый).
        self._scan_segments(final=True)

        if self._stopping or not self._session_active:
            self._finish_session(exit_code)
            return

        # Процесс завершился сам, хотя пользователь не останавливал запись:
        # переподключаемся и продолжаем сессию со следующим номером отрывка.
        detail = self._failure or self._last_error_detail() or f"ffmpeg завершился с кодом {exit_code}"
        stderr_text = "\n".join(self._stderr_tail).lower()
        self._last_problem_is_output = any(marker in stderr_text for marker in _OUTPUT_ERROR_MARKERS)
        self._last_problem = detail
        self._set_state("reconnecting")
        delay_text = f"{self._restart_delay_ms / 1000:.1f}".replace(".", ",").rstrip("0").rstrip(",")
        self.log.emit(f"Запись прервалась ({detail}). Переподключение через {delay_text} с…")
        self._restart_timer.start(self._restart_delay_ms)

    def _restart_after_failure(self) -> None:
        if not self._session_active or self._stopping or self._finalized:
            return
        if not self.ffmpeg or not Path(self.ffmpeg).is_file():
            self._abort_with_error("ffmpeg.exe не найден")
            return
        next_index = max(self._highest_used, max(self._saved, default=0)) + 1
        self._scan_timer.start()
        if not self._launch_process(next_index):
            self._abort_with_error("не удалось перезапустить ffmpeg.exe")

    def _abort_with_error(self, reason: str) -> None:
        """Критическая ошибка во время сессии: закрываем сессию с тем, что успели записать."""
        if self._finalized:
            return
        self._last_problem = reason
        self._restart_timer.stop()
        self._scan_timer.stop()
        self._kill_timer.stop()
        if self._proc.state() != QProcess.ProcessState.NotRunning:
            self._proc.kill()
            self._proc.waitForFinished(1500)
        self._base_elapsed += self._proc_elapsed
        if self._base_elapsed > self._elapsed:
            self._elapsed = self._base_elapsed
        self._scan_segments(final=True)
        self._finish_session(-1, error_detail=reason)

    def _fail_immediately(self, reason: str) -> None:
        """Ошибка до запуска процесса (нет ffmpeg, нет доступа к папке и т. п.)."""
        self._last_problem = reason
        self._kill_timer.stop()
        self._restart_timer.stop()
        self._scan_timer.stop()
        self._session_active = False
        self._stopping = False
        self._finalized = True
        self._set_state("idle")
        self.finished.emit(self._build_info(-1, was_stopping=False, error_detail=reason))

    def _finish_session(self, exit_code: int, error_detail: str = "") -> None:
        if self._finalized:
            return
        self._kill_timer.stop()
        self._restart_timer.stop()
        self._scan_timer.stop()
        self._finalized = True
        self._session_active = False
        was_stopping = self._stopping
        self._stopping = False
        detail = error_detail
        if not detail and exit_code != 0:
            detail = self._failure or self._last_error_detail() or f"ffmpeg завершился с кодом {exit_code}"
        elif not detail and self._failure:
            detail = self._failure
        info = self._build_info(exit_code, was_stopping=was_stopping, error_detail=detail)
        self._set_state("idle")
        self.finished.emit(info)

    def _build_info(self, exit_code: int, was_stopping: bool, error_detail: str) -> dict:
        segments = self.saved_segments
        count = len(segments)
        total_size = sum(int(s["size"]) for s in segments)
        total_duration = sum(float(s["duration"]) for s in segments)
        last = segments[-1] if segments else None
        note = error_detail or (self._last_error if not segments else "")
        if count == 0:
            ok = False
            detail = note or "не удалось записать ни одного отрывка"
            message = f"Ошибка записи: {detail}"
        else:
            ok = True
            message = f"Запись остановлена. Отрывков: {count} ({format_size(total_size)}, {format_hms(total_duration)})"
            if error_detail:
                message += f". Замечание: {error_detail}"
        return {
            "ok": ok,
            "path": str(last["path"]) if last else "",
            "size": int(last["size"]) if last else 0,
            "duration": float(last["duration"]) if last else 0.0,
            "requested": self._segment_sec,
            "message": message,
            "stopping": was_stopping,
            "exit_code": exit_code,
            "segments": segments,
            "count": count,
            "total_size": total_size,
            "total_duration": total_duration,
            "codec": self._codec,
            "quality": self._quality,
            "error": error_detail,
        }
