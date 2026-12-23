"""Fast-path 0-token system controls: volume, media, brightness, timer/Pomodoro, battery & RAM."""

from __future__ import annotations

import ctypes
import re
import subprocess
import sys
from typing import Any

import psutil

# Win32 Virtual-Key codes for media & volume
_VK_VOLUME_MUTE = 0xAD
_VK_VOLUME_DOWN = 0xAE
_VK_VOLUME_UP = 0xAF
_VK_MEDIA_NEXT = 0xB0
_VK_MEDIA_PREV = 0xB1
_VK_MEDIA_PLAY_PAUSE = 0xB3
_KEYEVENTF_KEYUP = 0x0002


def _tap_vk(vk: int, times: int = 1) -> None:
    if sys.platform != "win32":
        return
    user32 = ctypes.windll.user32
    for _ in range(max(1, int(times))):
        user32.keybd_event(vk, 0, 0, 0)
        user32.keybd_event(vk, 0, _KEYEVENTF_KEYUP, 0)


def adjust_volume(action: str, steps: int = 3) -> str:
    act = action.lower()
    if act == "up":
        _tap_vk(_VK_VOLUME_UP, steps)
        return f"Volume dinaikkan (+{steps * 2}%)."
    if act == "down":
        _tap_vk(_VK_VOLUME_DOWN, steps)
        return f"Volume diturunkan (-{steps * 2}%)."
    if act in {"mute", "unmute"}:
        _tap_vk(_VK_VOLUME_MUTE, 1)
        return "Status mute volume diubah."
    return "Perintah volume tidak dikenal."


def media_control(action: str) -> str:
    act = action.lower()
    if act in {"play", "pause", "toggle"}:
        _tap_vk(_VK_MEDIA_PLAY_PAUSE, 1)
        return "Media play/pause dikirim."
    if act == "next":
        _tap_vk(_VK_MEDIA_NEXT, 1)
        return "Pindah ke lagu berikutnya."
    if act == "prev":
        _tap_vk(_VK_MEDIA_PREV, 1)
        return "Kembali ke lagu sebelumnya."
    return "Perintah media tidak dikenal."


def set_brightness(percent: int) -> str:
    level = min(max(int(percent), 5), 100)
    if sys.platform != "win32":
        return "Brightness WMI hanya tersedia di Windows."
    try:
        cmd = f"(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods).WmiSetBrightness(1,{level})"
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", cmd],
            capture_output=True,
            text=True,
            timeout=6.0,
            shell=False,
        )
        if proc.returncode == 0 and not proc.stderr.strip():
            return f"Kecerahan layar diset ke {level}%."
        return "Gagal mengubah kecerahan (monitor eksternal mungkin belum mendukung DDC/CI)."
    except Exception:
        return "Gagal mengubah kecerahan lewat WMI."


def get_system_status_summary() -> str:
    vm = psutil.virtual_memory()
    used_gb = vm.used / (1024.0 ** 3)
    total_gb = vm.total / (1024.0 ** 3)
    parts = [f"RAM {used_gb:.1f}/{total_gb:.1f} GB ({vm.percent:.0f}%)"]

    cpu = psutil.cpu_percent(interval=0.1)
    parts.append(f"CPU {cpu:.0f}%")

    batt = psutil.sensors_battery()
    if batt is not None:
        plug = "charging" if batt.power_plugged else "baterai"
        parts.append(f"Baterai {batt.percent:.0f}% ({plug})")
    return " · ".join(parts)


_TIMER_RE = re.compile(
    r"(?:timer|pomodoro|hitung mundur)(?:\s+fokus)?\s+(\d+)\s*(detik|dtk|menit|mnt|jam|sec|min|hr)",
    re.I,
)
_TIMER_STOP_RE = re.compile(r"\b(batalkan|batal|hentikan|stop|matikan)\s+timer\b", re.I)
_VOL_UP_RE = re.compile(r"\b(naikkan|besarkan|kerasin|volume\s+up|vol\s*\+)\b.*volume|\bvolume\s+(naik|up|\+)\b", re.I)
_VOL_DOWN_RE = re.compile(r"\b(turunkan|kecilkan|pelanin|volume\s+down|vol\s*-)\b.*volume|\bvolume\s+(turun|down|-)\b", re.I)
_VOL_MUTE_RE = re.compile(r"^\s*(mute|unmute|bisukan|senyapkan)(?:\s+volume|\s+suara)?\s*[.!?]*$", re.I)
_BRIGHT_RE = re.compile(r"(?:kecerahan|brightness)\s*(?:ke\s*)?(\d{1,3})\s*%?", re.I)
_STATUS_RE = re.compile(r"\b(cek|status|info)\b.*\b(baterai|battery|ram|memori|cpu|laptop)\b", re.I)
_MEDIA_PLAY_RE = re.compile(r"^\s*(play|pause|jeda|putar|lanjutkan)(?:\s+musik|\s+lagu|\s+media)?\s*[.!?]*$", re.I)
_MEDIA_NEXT_RE = re.compile(r"^\s*(next|lagu\s+berikutnya|skip)(?:\s+lagu|\s+track)?\s*[.!?]*$", re.I)
_MEDIA_PREV_RE = re.compile(r"^\s*(prev|previous|lagu\s+sebelumnya)(?:\s+lagu|\s+track)?\s*[.!?]*$", re.I)


def parse_system_command(prompt: str) -> tuple[str, dict[str, Any]] | None:
    """Parse 0-token fast-path system commands (returns (action_type, args) or None)."""
    raw = (prompt or "").strip()
    if not raw:
        return None

    if _TIMER_STOP_RE.search(raw):
        return ("timer_stop", {})

    m = _TIMER_RE.search(raw)
    if m:
        val = int(m.group(1))
        unit = m.group(2).lower()
        mult = 3600 if unit in {"jam", "hr"} else (60 if unit in {"menit", "mnt", "min"} else 1)
        seconds = max(5, min(val * mult, 12 * 3600))
        return ("timer_start", {"seconds": seconds, "label": f"{val} {unit}"})

    if _VOL_MUTE_RE.match(raw):
        return ("volume", {"action": "mute"})
    if _VOL_UP_RE.search(raw):
        return ("volume", {"action": "up", "steps": 5})
    if _VOL_DOWN_RE.search(raw):
        return ("volume", {"action": "down", "steps": 5})

    if _MEDIA_PLAY_RE.match(raw):
        return ("media", {"action": "toggle"})
    if _MEDIA_NEXT_RE.match(raw):
        return ("media", {"action": "next"})
    if _MEDIA_PREV_RE.match(raw):
        return ("media", {"action": "prev"})

    mb = _BRIGHT_RE.search(raw)
    if mb:
        return ("brightness", {"percent": int(mb.group(1))})

    if _STATUS_RE.search(raw):
        return ("system_status", {})

    return None
