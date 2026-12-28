"""Автоопределение RTSP-потока: последовательная проверка адресов через ffmpeg."""
from __future__ import annotations

from PySide6.QtCore import QThread, Signal

from .rtsp import Candidate, probe_url


class DetectWorker(QThread):
    trying = Signal(int, int, str)
    found = Signal(object)        # Candidate
    done = Signal(bool)           # найден ли поток

    def __init__(self, ffmpeg: str | None, candidates: list[Candidate], parent=None) -> None:
        super().__init__(parent)
        self.ffmpeg = ffmpeg
        self.candidates = candidates
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        if not self.ffmpeg:
            self.done.emit(False)
            return
        found_any = False
        total = len(self.candidates)
        for index, candidate in enumerate(self.candidates, 1):
            if self._cancel:
                break
            self.trying.emit(index, total, candidate.name)
            ok, _error = probe_url(self.ffmpeg, candidate.url, timeout=8.0)
            if self._cancel:
                break
            if ok:
                found_any = True
                self.found.emit(candidate)
                break
        self.done.emit(found_any)
