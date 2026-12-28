"""RTSP-адреса камер, маскирование паролей и проверка потока через ffmpeg."""
from __future__ import annotations

import os
import re
import socket
import subprocess
from dataclasses import dataclass
from urllib.parse import quote, urlsplit


def _q(value: str) -> str:
    return quote(value or "", safe="")


def build_xiongmai_url(
    host: str,
    port: int,
    user: str,
    password: str,
    channel: int,
    stream: int,
    real_stream: bool = True,
) -> str:
    """Основной формат RTSP для камер Xiongmai / NETIP (H264DVR, XMeye)."""
    suffix = "?real_stream" if real_stream else ""
    return (
        f"rtsp://{host.strip()}:{int(port)}/user={_q(user)}&password={_q(password)}"
        f"&channel={int(channel)}&stream={int(stream)}.sdp{suffix}"
    )


def build_xiongmai_legacy_url(
    host: str, port: int, user: str, password: str, channel: int, stream: int
) -> str:
    """Старый формат Xiongmai: user=.._password=.._channel=.._stream=...sdp."""
    return (
        f"rtsp://{host.strip()}:{int(port)}/user={_q(user)}_password={_q(password)}"
        f"_channel={int(channel)}_stream={int(stream)}.sdp?real_stream"
    )


@dataclass(frozen=True)
class Candidate:
    name: str
    url: str
    kind: str = "other"  # "xiongmai" | "other"


def candidate_urls(
    host: str, port: int, user: str, password: str, channel: int, stream: int
) -> list[Candidate]:
    """Список RTSP-адресов для автоопределения потока (сначала Xiongmai/NETIP)."""
    h = host.strip()
    p = int(port)
    ch = int(channel)
    st = int(stream)
    auth = f"{_q(user)}:{_q(password)}@"
    return [
        Candidate(
            "Xiongmai / NETIP RTSP",
            build_xiongmai_url(h, p, user, password, ch, st, real_stream=True),
            "xiongmai",
        ),
        Candidate(
            "Xiongmai / NETIP RTSP (без ?real_stream)",
            build_xiongmai_url(h, p, user, password, ch, st, real_stream=False),
            "xiongmai",
        ),
        Candidate(
            "Xiongmai RTSP (старая прошивка)",
            build_xiongmai_legacy_url(h, p, user, password, ch, st),
            "xiongmai",
        ),
        Candidate(
            "Hikvision RTSP",
            f"rtsp://{auth}{h}:{p}/Streaming/Channels/{ch}0{st + 1}",
        ),
        Candidate(
            "Dahua RTSP",
            f"rtsp://{auth}{h}:{p}/cam/realmonitor?channel={ch}&subtype={st}",
        ),
        Candidate("ONVIF RTSP", f"rtsp://{auth}{h}:{p}/onvif{st + 1}"),
        Candidate("Универсальный RTSP", f"rtsp://{auth}{h}:{p}/live/ch0{st}"),
    ]


def mask_url(url: str) -> str:
    """Скрывает пароль в RTSP-адресе для показа в журнале и интерфейсе."""
    text = url or ""
    text = re.sub(
        r"(_password=)(.*?)(?=_channel=)",
        lambda m: m.group(1) + ("***" if m.group(2) else ""),
        text,
    )
    text = re.sub(
        r"(?<![A-Za-z_])password=([^&?/\s]*)",
        lambda m: "password=" + ("***" if m.group(1) else ""),
        text,
    )
    text = re.sub(
        r"(rtsp://[^:/@\s]+:)([^@\s]+)(@)",
        lambda m: m.group(1) + "***" + m.group(3),
        text,
    )
    return text


def tcp_check(url: str, timeout: float = 2.0) -> tuple[bool, str]:
    """Быстрая проверка доступности хоста и порта до запуска OpenCV/ffmpeg."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port or 554
    except ValueError:
        return False, "Некорректный RTSP-адрес"
    if not host:
        return False, "В RTSP-адресе не указан хост"
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, ""
    except socket.gaierror:
        return False, f"Не удалось найти хост {host}"
    except ConnectionRefusedError:
        return False, f"Камера {host}:{port} отклонила соединение (порт закрыт)"
    except (socket.timeout, TimeoutError):
        return False, f"Камера {host}:{port} не отвечает (таймаут)"
    except OSError as exc:
        return False, f"Камера {host}:{port} недоступна ({exc})"


def friendly_rtsp_error(text: str) -> str:
    """Превращает типичные ошибки ffmpeg/RTSP в понятное сообщение на русском."""
    low = (text or "").lower()
    if "401" in low or "unauthorized" in low:
        return "Неверный логин или пароль (RTSP 401)"
    if "404" in low or "not found" in low:
        return "Поток не найден (RTSP 404). Проверьте канал и номер потока"
    if "refused" in low or "-138" in low or "10061" in low:
        return "Камера не отвечает: соединение отклонено"
    if "timed out" in low or "timeout" in low:
        return "Камера не отвечает: превышено время ожидания"
    if "invalid data" in low:
        return "Камера отклонила запрос: неверный RTSP-адрес или авторизация"
    if "no route" in low or "unreachable" in low or "-138" in low:
        return "Камера недоступна по сети"
    return ""


def probe_url(ffmpeg: str, url: str, timeout: float = 9.0) -> tuple[bool, str]:
    """Проверяет, открывается ли RTSP-поток, коротким запуском ffmpeg."""
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "error",
        "-rtsp_transport",
        "tcp",
        "-timeout",
        "5000000",
        "-i",
        url,
        "-t",
        "0.3",
        "-an",
        "-f",
        "null",
        "-",
    ]
    kwargs: dict = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=timeout,
            **kwargs,
        )
    except subprocess.TimeoutExpired:
        return False, "таймаут"
    except OSError as exc:
        return False, str(exc)
    if proc.returncode == 0:
        return True, ""
    text = proc.stderr.decode("utf-8", "replace")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    detail = lines[-1] if lines else f"код {proc.returncode}"
    return False, friendly_rtsp_error(text) or detail
