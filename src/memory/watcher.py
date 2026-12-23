"""Lightweight passive foreground-window activity watcher (metadata only, zero screenshots)."""

from __future__ import annotations

import logging
import threading
from typing import Callable

import psutil

_LOG = logging.getLogger(__name__)

from src.memory.store import MemoryStore
from src.ui.floating_orb import find_monitor_for_point
from src.vision.screen import ActiveWindowInfo, MonitorInfo, get_active_window_info, list_monitors

_IGNORED_TITLES: frozenset[str] = frozenset(
    {
        "MerlinDesk Orb",
        "MerlinDesk Chat",
        "MerlinDesk Poni",
        "MerlinDesk Bubble",
        "MerlinDesk — Audit Trail",
    }
)


def _resolve_app_name(pid: int, fallback: str = "") -> str:
    if pid > 0:
        try:
            name = psutil.Process(pid).name()
            if name:
                return name
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            pass
    return fallback or "unknown"


class ActivityWatcher:
    """Polls active window metadata and records changes into SQLite activity_log."""

    def __init__(
        self,
        memory: MemoryStore,
        *,
        poll_seconds: float = 10.0,
        enabled: bool = True,
        retention_days: int = 14,
        window_provider: Callable[[], ActiveWindowInfo | None] | None = None,
        monitors_provider: Callable[[], list[MonitorInfo]] | None = None,
        app_name_resolver: Callable[[int, str], str] | None = None,
    ) -> None:
        self.memory = memory
        self.poll_seconds = max(1.0, float(poll_seconds))
        self.retention_days = max(1, int(retention_days))
        self._enabled = bool(enabled)
        self._window_provider = window_provider or get_active_window_info
        self._monitors_provider = monitors_provider or (lambda: list_monitors(include_virtual=True))
        self._app_name_resolver = app_name_resolver or _resolve_app_name

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_signature: tuple[str, str, int] | None = None
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def set_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._enabled = bool(enabled)
        if enabled:
            self.start()

    def poll_once(self) -> bool:
        """Inspect active window once; returns True if a new activity row was logged."""
        if not self._enabled:
            return False

        win = self._window_provider()
        if win is None:
            return False

        title = win.title.strip()
        if not title or title in _IGNORED_TITLES:
            return False

        cx = (win.left + win.right) // 2
        cy = (win.top + win.bottom) // 2
        monitors = self._monitors_provider()
        mon = find_monitor_for_point(cx, cy, monitors)
        monitor_index = mon.index if mon is not None else 1

        app_name = self._app_name_resolver(win.pid, win.class_name)
        signature = (app_name, title, monitor_index)

        with self._lock:
            if signature == self._last_signature:
                return False
            self._last_signature = signature

        self.memory.record_activity(app_name, title, monitor_index)
        return True

    def start(self) -> None:
        """Start daemon watcher thread (prunes old logs once on start)."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()

        if self.retention_days > 0:
            try:
                self.memory.prune_old_activity(self.retention_days)
            except Exception as exc:
                _LOG.warning("ActivityWatcher prune_old_activity failed: %s", exc)

        self._thread = threading.Thread(
            target=self._run_loop,
            name="MerlinActivityWatcher",
            daemon=True,
        )
        self._thread.start()

    def _run_loop(self) -> None:
        # Capture initial active window immediately if enabled
        try:
            self.poll_once()
        except Exception as exc:
            _LOG.warning("ActivityWatcher initial poll failed: %s", exc)

        while not self._stop_event.wait(timeout=self.poll_seconds):
            if not self._enabled:
                continue
            try:
                self.poll_once()
            except Exception as exc:
                _LOG.warning("ActivityWatcher poll failed: %s", exc)

    def stop(self, timeout: float = 2.0) -> None:
        """Stop watcher thread cleanly."""
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        self._thread = None
