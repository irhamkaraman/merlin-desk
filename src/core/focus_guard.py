"""Gentle Focus & Eye-Care Nudge using Win32 GetLastInputInfo (0% CPU polling)."""

from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes
from typing import Callable


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def get_windows_idle_seconds() -> float:
    """Return seconds elapsed since the last keyboard/mouse input on Windows."""
    if sys.platform != "win32":
        return 0.0
    try:
        info = _LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(_LASTINPUTINFO)
        if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
            tick = ctypes.windll.kernel32.GetTickCount()
            elapsed_ms = (tick - info.dwTime) & 0xFFFFFFFF
            return elapsed_ms / 1000.0
    except (AttributeError, OSError):
        pass
    return 0.0


class FocusGuard:
    """Tracks continuous active session & rapid window switching with polite cooldown."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        break_minutes: int = 60,
        idle_reset_minutes: int = 3,
        cooldown_minutes: int = 20,
        switch_threshold_5m: int = 24,
        idle_provider: Callable[[], float] | None = None,
        clock_fn: Callable[[], float] | None = None,
    ) -> None:
        self._enabled = bool(enabled)
        self.break_seconds = max(60, int(break_minutes) * 60)
        self.idle_reset_seconds = max(30, int(idle_reset_minutes) * 60)
        self.cooldown_seconds = max(60, int(cooldown_minutes) * 60)
        self.switch_threshold_5m = max(8, int(switch_threshold_5m))
        self._idle_provider = idle_provider or get_windows_idle_seconds
        self._clock = clock_fn or time.monotonic

        now = self._clock()
        self._session_start = now
        self._last_nudge_at: float | None = None

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        if enabled:
            self._session_start = self._clock()

    def reset_session(self) -> None:
        self._session_start = self._clock()

    def check(self, *, recent_switches_5m: int = 0) -> str | None:
        """Evaluate once; returns a gentle Indonesian nudge string or None."""
        if not self._enabled:
            return None

        now = self._clock()
        idle_sec = self._idle_provider()

        # Reset continuous focus timer after a real break
        if idle_sec >= self.idle_reset_seconds:
            self._session_start = now
            return None

        # Respect cooldown after last nudge
        if self._last_nudge_at is not None and (now - self._last_nudge_at) < self.cooldown_seconds:
            return None

        active_sec = now - self._session_start
        if active_sec >= self.break_seconds:
            mins = max(1, int(round(active_sec / 60.0)))
            self._last_nudge_at = now
            return f"Sudah {mins} menit aktif terus nih Bos, istirahatkan mata 20 detik yuk."

        if recent_switches_5m >= self.switch_threshold_5m:
            self._last_nudge_at = now
            return f"Lumayan sering pindah jendela ({recent_switches_5m}x/5 mnt), mau fokus satu dulu Bos?"

        return None
