"""Dual-monitor-aware Windows window arranger (move, snap, tile two windows)."""

from __future__ import annotations

import ctypes
import re
import sys
from ctypes import wintypes
from typing import Any, Callable

from src.actions.desktop import (
    _WINDOW_ALIASES,
    VisibleWindow,
    list_visible_windows,
)
from src.vision.screen import MonitorInfo, list_monitors

_MONITOR_DEFAULTTONEAREST = 2
_SW_RESTORE = 9
_SW_MAXIMIZE = 3
_SWP_NOZORDER = 0x0004
_SWP_SHOWWINDOW = 0x0040


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def get_work_area(monitor: MonitorInfo) -> tuple[int, int, int, int]:
    """Return usable work area (left, top, right, bottom) excluding taskbar."""
    if sys.platform == "win32":
        try:
            cx = monitor.left + monitor.width // 2
            cy = monitor.top + monitor.height // 2
            pt = wintypes.POINT(cx, cy)
            user32 = ctypes.windll.user32
            hmon = user32.MonitorFromPoint(pt, _MONITOR_DEFAULTTONEAREST)
            if hmon:
                info = _MONITORINFO()
                info.cbSize = ctypes.sizeof(_MONITORINFO)
                if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
                    w = info.rcWork
                    return int(w.left), int(w.top), int(w.right), int(w.bottom)
        except (AttributeError, OSError):
            pass
    return monitor.left, monitor.top, monitor.right, monitor.bottom


def compute_snap_rect(
    position: str,
    work_area: tuple[int, int, int, int],
) -> tuple[int, int, int, int]:
    """Compute (x, y, width, height) for a snap position within work_area (supports negative Y)."""
    left, top, right, bottom = work_area
    w = max(1, right - left)
    h = max(1, bottom - top)
    pos = position.strip().lower()

    if pos in {"left", "kiri"}:
        return left, top, w // 2, h
    if pos in {"right", "kanan"}:
        return left + w // 2, top, w - w // 2, h
    if pos in {"top", "atas"}:
        return left, top, w, h // 2
    if pos in {"bottom", "bawah"}:
        return left, top + h // 2, w, h - h // 2
    if pos in {"center", "tengah"}:
        cw = int(w * 0.72)
        ch = int(h * 0.78)
        return left + (w - cw) // 2, top + (h - ch) // 2, cw, ch
    # maximize / full
    return left, top, w, h


def compute_tile_rects(
    work_area: tuple[int, int, int, int],
) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int]]:
    """Split work_area cleanly into left and right halves."""
    return compute_snap_rect("left", work_area), compute_snap_rect("right", work_area)


def _find_best_window(
    app_or_title: str,
    windows: list[VisibleWindow],
) -> VisibleWindow | None:
    query = (app_or_title or "").strip().lower()
    if not query:
        return None
    tokens = list(_WINDOW_ALIASES.get(query, (query,)))
    if query not in tokens:
        tokens.insert(0, query)

    best: VisibleWindow | None = None
    best_score = 0
    for w in windows:
        tl = w.title.lower()
        pl = w.process_name.lower()
        for idx, tok in enumerate(tokens):
            score = 0
            if tok == pl or f"{tok}.exe" == pl:
                score = 100 - idx
            elif tok in pl:
                score = 80 - idx
            elif tok in tl:
                score = 70 - idx
            if score > best_score:
                best_score = score
                best = w
    return best


def _get_monitor(monitor_index: int, monitors_provider: Callable[[], list[MonitorInfo]] | None = None) -> MonitorInfo:
    mons = (monitors_provider or (lambda: list_monitors(include_virtual=True)))()
    for m in mons:
        if m.index == monitor_index and not m.is_virtual:
            return m
    physical = [m for m in mons if not m.is_virtual]
    if physical:
        return physical[0]
    raise IndexError(f"Monitor {monitor_index} tidak ditemukan.")


def _apply_window_rect(hwnd: int, rect: tuple[int, int, int, int], *, maximize: bool = False) -> None:
    if sys.platform != "win32":
        return
    user32 = ctypes.windll.user32
    x, y, w, h = rect
    user32.ShowWindow(hwnd, _SW_RESTORE)
    user32.SetWindowPos(hwnd, 0, int(x), int(y), int(w), int(h), _SWP_NOZORDER | _SWP_SHOWWINDOW)
    if maximize:
        user32.ShowWindow(hwnd, _SW_MAXIMIZE)


def move_window_to_monitor(
    app_or_title: str,
    monitor_index: int,
    *,
    windows_provider: Callable[[], list[VisibleWindow]] | None = None,
    monitors_provider: Callable[[], list[MonitorInfo]] | None = None,
) -> tuple[bool, str]:
    windows = (windows_provider or list_visible_windows)()
    win = _find_best_window(app_or_title, windows)
    if win is None:
        return False, f"Jendela '{app_or_title}' tidak ditemukan."
    mon = _get_monitor(monitor_index, monitors_provider)
    wa = get_work_area(mon)
    rect = compute_snap_rect("center", wa)
    _apply_window_rect(win.hwnd, rect, maximize=False)
    return True, f"{win.title[:36]} dipindahkan ke Monitor {mon.index}."


def snap_window(
    app_or_title: str,
    position: str,
    *,
    monitor_index: int | None = None,
    windows_provider: Callable[[], list[VisibleWindow]] | None = None,
    monitors_provider: Callable[[], list[MonitorInfo]] | None = None,
) -> tuple[bool, str]:
    windows = (windows_provider or list_visible_windows)()
    win = _find_best_window(app_or_title, windows)
    if win is None:
        return False, f"Jendela '{app_or_title}' tidak ditemukan."

    mons = (monitors_provider or (lambda: list_monitors(include_virtual=True)))()
    if monitor_index is not None:
        mon = _get_monitor(monitor_index, lambda: mons)
    else:
        from src.ui.floating_orb import find_monitor_for_point

        cx = (win.left + win.right) // 2
        cy = (win.top + win.bottom) // 2
        mon = find_monitor_for_point(cx, cy, mons) or _get_monitor(1, lambda: mons)

    wa = get_work_area(mon)
    rect = compute_snap_rect(position, wa)
    _apply_window_rect(win.hwnd, rect, maximize=(position.strip().lower() in {"maximize", "full"}))
    return True, f"{win.title[:32]} di-snap ke {position} (Monitor {mon.index})."


def tile_two_windows(
    app_a: str,
    app_b: str,
    monitor_index: int = 1,
    *,
    windows_provider: Callable[[], list[VisibleWindow]] | None = None,
    monitors_provider: Callable[[], list[MonitorInfo]] | None = None,
) -> tuple[bool, str]:
    windows = (windows_provider or list_visible_windows)()
    win_a = _find_best_window(app_a, windows)
    win_b = _find_best_window(app_b, windows)
    if win_a is None or win_b is None:
        missing = app_a if win_a is None else app_b
        return False, f"Jendela '{missing}' belum terbuka untuk split."
    mon = _get_monitor(monitor_index, monitors_provider)
    wa = get_work_area(mon)
    rect_l, rect_r = compute_tile_rects(wa)
    _apply_window_rect(win_a.hwnd, rect_l)
    _apply_window_rect(win_b.hwnd, rect_r)
    return True, f"Split {app_a} (kiri) & {app_b} (kanan) di Monitor {mon.index}."


_SPLIT_RE = re.compile(
    r"^\s*(?:tolong\s+)?(?:split|bagi dua|tile)\s+([a-zA-Z0-9 ._-]+?)\s+(?:kiri|left)?\s*(?:dan|&|and)\s+([a-zA-Z0-9 ._-]+?)\s*(?:kanan|right)?(?:\s+(?:di|ke)\s+(monitor\s*[12]|layar\s*atas|layar\s*bawah))?\s*[.!?]*$",
    re.I,
)
_MOVE_MON_RE = re.compile(
    r"^\s*(?:tolong\s+)?(?:pindah(?:kan)?|move)\s+([a-zA-Z0-9 ._-]+?)\s+(?:ke|to)\s+(monitor\s*[12]|layar\s*atas|layar\s*bawah)\s*[.!?]*$",
    re.I,
)
_SNAP_RE = re.compile(
    r"^\s*(?:tolong\s+)?(?:snap|tempel|posisikan|maximize|penuhkan)\s+([a-zA-Z0-9 ._-]+?)(?:\s+(?:ke|di|to)\s+(kiri|kanan|atas|bawah|tengah|left|right|top|bottom|center|maximize|full))?(?:\s+(?:di|ke)\s+(monitor\s*[12]|layar\s*atas|layar\s*bawah))?\s*[.!?]*$",
    re.I,
)


def _parse_mon_token(token: str | None) -> int | None:
    if not token:
        return None
    low = token.lower()
    if "2" in low or "atas" in low:
        return 2
    if "1" in low or "bawah" in low:
        return 1
    return None


def parse_window_command(prompt: str) -> tuple[str, dict[str, Any]] | None:
    """Parse fast-path 0-token window arrangement commands."""
    raw = (prompt or "").strip()
    if not raw:
        return None

    m = _SPLIT_RE.match(raw)
    if m:
        mon = _parse_mon_token(m.group(3)) or 1
        return ("tile_two_windows", {"app_a": m.group(1).strip(), "app_b": m.group(2).strip(), "monitor_index": mon})

    m = _MOVE_MON_RE.match(raw)
    if m:
        mon = _parse_mon_token(m.group(2)) or 1
        return ("move_window_to_monitor", {"app_or_title": m.group(1).strip(), "monitor_index": mon})

    m = _SNAP_RE.match(raw)
    if m:
        low = raw.lower()
        raw_pos = (m.group(2) or ("maximize" if ("maximize" in low or "penuhkan" in low) else "")).lower()
        pos_map = {
            "kiri": "left",
            "kanan": "right",
            "atas": "top",
            "bawah": "bottom",
            "tengah": "center",
            "full": "maximize",
        }
        pos = pos_map.get(raw_pos, raw_pos)
        if pos:
            return (
                "snap_window",
                {
                    "app_or_title": m.group(1).strip(),
                    "position": pos,
                    "monitor_index": _parse_mon_token(m.group(3)),
                },
            )
    return None
