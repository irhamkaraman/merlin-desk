"""Dual-monitor-safe desktop action executor with Smart Cursor and intervention guard."""

from __future__ import annotations

import ctypes
import io
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import psutil
import pyautogui
import pyperclip
from PIL import Image, ImageDraw

from src.vision.screen import MonitorInfo, list_monitors

# Mandatory safety rails
pyautogui.FAILSAFE = True
pyautogui.PAUSE = 0.08

USER_MOVE_THRESHOLD_PX = 40
INTERVENTION_CHECK_DELAY_SEC = 0.14

BROWSER_GENERIC_NAMES: frozenset[str] = frozenset(
    {"browser", "web browser", "peramban", "internet", "browser default"}
)
BROWSER_CANDIDATES: tuple[str, ...] = ("chrome.exe", "msedge.exe", "brave.exe", "firefox.exe")
_PROGID_TO_EXE: dict[str, str] = {
    "chromehtml": "chrome.exe",
    "msedgehtm": "msedge.exe",
    "bravehtml": "brave.exe",
    "firefoxurl": "firefox.exe",
    "operastable": "opera.exe",
    "vivaldistable": "vivaldi.exe",
}
_EXE_DISPLAY_NAME: dict[str, str] = {
    "chrome.exe": "Chrome",
    "msedge.exe": "Edge",
    "brave.exe": "Brave",
    "firefox.exe": "Firefox",
    "opera.exe": "Opera",
    "vivaldi.exe": "Vivaldi",
    "notepad.exe": "Notepad",
    "calc.exe": "Kalkulator",
    "explorer.exe": "File Explorer",
    "wt.exe": "Windows Terminal",
    "powershell.exe": "PowerShell",
    "cmd.exe": "CMD",
    "mspaint.exe": "Paint",
    "code.exe": "VS Code",
    "spotify.exe": "Spotify",
    "winword.exe": "Word",
    "excel.exe": "Excel",
    "taskmgr.exe": "Task Manager",
}
_FRIENDLY_TO_EXE: dict[str, str] = {
    "chrome": "chrome.exe",
    "google chrome": "chrome.exe",
    "edge": "msedge.exe",
    "microsoft edge": "msedge.exe",
    "brave": "brave.exe",
    "firefox": "firefox.exe",
    "mozilla firefox": "firefox.exe",
    "notepad": "notepad.exe",
    "catatan": "notepad.exe",
    "calc": "calc.exe",
    "kalkulator": "calc.exe",
    "calculator": "calc.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "terminal": "wt.exe",
    "windows terminal": "wt.exe",
    "powershell": "powershell.exe",
    "cmd": "cmd.exe",
    "paint": "mspaint.exe",
    "vscode": "code.exe",
    "vs code": "code.exe",
    "code": "code.exe",
    "spotify": "spotify.exe",
    "word": "winword.exe",
    "excel": "excel.exe",
    "task manager": "taskmgr.exe",
}

_COMMON_APP_PATHS: dict[str, tuple[str, ...]] = {
    "chrome.exe": (
        r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
        r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
        r"%LocalAppData%\Google\Chrome\Application\chrome.exe",
    ),
    "msedge.exe": (
        r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
        r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
    ),
    "brave.exe": (
        r"%ProgramFiles%\BraveSoftware\Brave-Browser\Application\brave.exe",
        r"%LocalAppData%\BraveSoftware\Brave-Browser\Application\brave.exe",
    ),
    "firefox.exe": (
        r"%ProgramFiles%\Mozilla Firefox\firefox.exe",
        r"%ProgramFiles(x86)%\Mozilla Firefox\firefox.exe",
    ),
}

_SAFE_EXE_RE = re.compile(r"^[A-Za-z0-9_.\- ]+$")
_START_MENU_CACHE: list[tuple[str, str]] | None = None
_MERLIN_TITLES: frozenset[str] = frozenset(
    {"MerlinDesk Poni", "MerlinDesk Bubble", "MerlinDesk Orb", "MerlinDesk Chat", "MerlinDesk — Audit Trail"}
)
_WINDOW_ALIASES: dict[str, tuple[str, ...]] = {
    "powershell": ("powershell.exe", "pwsh.exe", "windowsterminal.exe", "windows powershell", "powershell", "terminal"),
    "pwsh": ("pwsh.exe", "powershell.exe", "windowsterminal.exe", "powershell"),
    "terminal": ("windowsterminal.exe", "powershell.exe", "pwsh.exe", "cmd.exe", "windows powershell", "powershell", "command prompt", "terminal"),
    "windows terminal": ("windowsterminal.exe", "windows terminal", "windows powershell", "powershell.exe", "pwsh.exe"),
    "wt": ("windowsterminal.exe", "windows terminal", "windows powershell", "powershell.exe"),
    "cmd": ("cmd.exe", "command prompt", "windowsterminal.exe"),
    "command prompt": ("cmd.exe", "command prompt", "windowsterminal.exe"),
    "notepad": ("notepad", "catatan"),
    "chrome": ("chrome", "google chrome"),
    "browser": ("chrome", "msedge", "brave", "firefox"),
    "edge": ("msedge", "microsoft edge"),
    "vscode": ("code.exe", "visual studio code", "vscode"),
    "vs code": ("code.exe", "visual studio code"),
    "explorer": ("explorer.exe", "file explorer"),
}

_TERMINAL_HINTS: tuple[str, ...] = (
    "windowsterminal", "windows powershell", "powershell", "pwsh", "command prompt", "cmd.exe", "terminal",
)


def _is_terminal_window(title: str, process_name: str = "") -> bool:
    comb = f"{process_name} {title}".lower()
    return any(h in comb for h in _TERMINAL_HINTS)


@dataclass(frozen=True)
class VisibleWindow:
    hwnd: int
    title: str
    process_name: str
    pid: int
    left: int
    top: int
    right: int
    bottom: int


def list_visible_windows() -> list[VisibleWindow]:
    """Enumerate visible top-level windows across all monitors (excludes MerlinDesk overlays)."""
    if sys.platform != "win32":
        return []
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    results: list[VisibleWindow] = []

    EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def _callback(hwnd, lparam) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title or title in _MERLIN_TITLES:
            return True

        pid_val = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
        pid = int(pid_val.value)
        proc_name = ""
        if pid > 0:
            try:
                proc_name = psutil.Process(pid).name()
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                proc_name = ""

        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        results.append(
            VisibleWindow(
                hwnd=int(hwnd),
                title=title,
                process_name=proc_name,
                pid=pid,
                left=int(rect.left),
                top=int(rect.top),
                right=int(rect.right),
                bottom=int(rect.bottom),
            )
        )
        return True

    user32.EnumWindows(EnumWindowsProc(_callback), 0)
    return results


def _bring_hwnd_to_front(hwnd: int, rect: tuple[int, int, int, int] | None = None) -> bool:
    """Restore if minimized and focus a Windows HWND cleanly with AttachThreadInput + click fallback."""
    if sys.platform != "win32" or not hwnd:
        return False

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    SW_RESTORE = 9

    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
        time.sleep(0.08)
    user32.BringWindowToTop(hwnd)
    user32.SetForegroundWindow(hwnd)
    if int(user32.GetForegroundWindow()) == int(hwnd):
        return True

    # Fallback 1: AttachThreadInput so Windows allows foreground switch after clicking Bubble/Poni
    fg_hwnd = user32.GetForegroundWindow()
    cur_tid = kernel32.GetCurrentThreadId()
    fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
    target_tid = user32.GetWindowThreadProcessId(hwnd, None)

    attached_fg = False
    attached_tgt = False
    try:
        if fg_tid and fg_tid != cur_tid:
            attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        if target_tid and target_tid != cur_tid:
            attached_tgt = bool(user32.AttachThreadInput(cur_tid, target_tid, True))
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        user32.SetFocus(hwnd)
    finally:
        if attached_fg:
            user32.AttachThreadInput(cur_tid, fg_tid, False)
        if attached_tgt:
            user32.AttachThreadInput(cur_tid, target_tid, False)

    if int(user32.GetForegroundWindow()) == int(hwnd):
        return True

    # Fallback 2: Safe center click inside target window rect (supports negative Y on Monitor 2)
    if rect is not None:
        left, top, right, bottom = rect
        if right - left > 40 and bottom - top > 40:
            cx = (left + right) // 2
            cy = (top + bottom) // 2
            try:
                orig = pyautogui.position()
                pyautogui.click(x=cx, y=cy, button="left")
                time.sleep(0.08)
                pyautogui.moveTo(orig.x, orig.y, duration=0.02)
            except Exception:
                pass

    return int(user32.GetForegroundWindow()) == int(hwnd)


def _display_name_for_exe(exe_or_name: str) -> str:
    base = os.path.basename(exe_or_name).lower()
    if base in _EXE_DISPLAY_NAME:
        return _EXE_DISPLAY_NAME[base]
    stem = os.path.splitext(base)[0]
    return stem.title() or exe_or_name


def detect_default_browser_exe(*, reg_module: Any = None) -> str | None:
    """Detect Windows default HTTPS browser executable via UserChoice ProgId."""
    if reg_module is None:
        if sys.platform != "win32":
            return None
        import winreg as reg_module  # type: ignore[no-redef]

    key_path = r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice"
    try:
        with reg_module.OpenKey(reg_module.HKEY_CURRENT_USER, key_path, 0, reg_module.KEY_READ) as key:
            prog_id, _ = reg_module.QueryValueEx(key, "ProgId")
            pid_lower = str(prog_id).strip().lower()
            for prefix, exe in _PROGID_TO_EXE.items():
                if pid_lower.startswith(prefix):
                    return exe
    except OSError:
        pass
    return None


def find_app_path_in_registry(exe_name: str, *, reg_module: Any = None) -> str | None:
    """Lookup executable path in HKLM / HKCU App Paths registry keys."""
    if reg_module is None:
        if sys.platform != "win32":
            return None
        import winreg as reg_module  # type: ignore[no-redef]

    norm_exe = exe_name.strip()
    if not norm_exe:
        return None
    if not norm_exe.lower().endswith(".exe"):
        norm_exe = f"{norm_exe}.exe"

    subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{norm_exe}"
    for hive in (reg_module.HKEY_LOCAL_MACHINE, reg_module.HKEY_CURRENT_USER):
        try:
            with reg_module.OpenKey(hive, subkey, 0, reg_module.KEY_READ) as key:
                raw_val, _ = reg_module.QueryValueEx(key, "")
                candidate = str(raw_val).strip().strip('"')
                if candidate and os.path.exists(candidate):
                    return candidate
        except OSError:
            continue
    return None


def _default_start_menu_dirs() -> list[Path]:
    dirs: list[Path] = []
    for env_var in ("ProgramData", "APPDATA"):
        base = os.environ.get(env_var)
        if base:
            p = Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
            if p.exists():
                dirs.append(p)
    return dirs


def find_start_menu_shortcut(
    query: str,
    *,
    search_dirs: list[Path] | None = None,
    use_cache: bool = True,
) -> str | None:
    """Fuzzy search Windows Start Menu .lnk shortcuts matching query."""
    global _START_MENU_CACHE
    cleaned = query.strip().lower()
    if not cleaned:
        return None

    if search_dirs is None and use_cache and _START_MENU_CACHE is not None:
        entries = _START_MENU_CACHE
    else:
        dirs = search_dirs if search_dirs is not None else _default_start_menu_dirs()
        entries = []
        for root in dirs:
            if not root.exists():
                continue
            try:
                for path in root.rglob("*.lnk"):
                    entries.append((path.stem.lower(), str(path)))
            except OSError:
                continue
        if search_dirs is None and use_cache:
            _START_MENU_CACHE = entries

    if not entries:
        return None

    # 1. Exact stem match
    for stem, full in entries:
        if stem == cleaned:
            return full
    # 2. Starts-with match
    for stem, full in entries:
        if stem.startswith(cleaned):
            return full
    # 3. Token match / substring (skip uninstallers)
    for stem, full in entries:
        if "uninstall" in stem:
            continue
        if cleaned in stem:
            return full
    return None


@dataclass(frozen=True)
class LaunchCandidate:
    strategy: str       # "path" | "app_paths" | "common_dir" | "start_menu" | "shell_start" | "url_https"
    display_name: str
    value: str
    process_hint: str


def resolve_launch_candidates(
    target: str,
    *,
    reg_module: Any = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    start_menu_dirs: list[Path] | None = None,
    use_cache: bool = True,
) -> list[LaunchCandidate]:
    """Build ordered, deduplicated Windows app launch candidates across 5 fallback strategies."""
    raw = target.strip().strip('"')
    if not raw:
        return []

    # Direct existing file/path
    if os.path.exists(raw):
        disp = _display_name_for_exe(raw)
        hint = os.path.splitext(os.path.basename(raw))[0].lower()
        return [LaunchCandidate("direct_path", disp, raw, hint)]

    lower = raw.lower()
    is_browser_generic = lower in BROWSER_GENERIC_NAMES

    exe_candidates: list[str] = []
    if is_browser_generic:
        default_b = detect_default_browser_exe(reg_module=reg_module)
        if default_b:
            exe_candidates.append(default_b)
        for cand in BROWSER_CANDIDATES:
            if cand not in exe_candidates:
                exe_candidates.append(cand)
    elif lower in _FRIENDLY_TO_EXE:
        exe_candidates.append(_FRIENDLY_TO_EXE[lower])
    else:
        exe_candidates.append(raw if lower.endswith(".exe") else f"{raw}.exe")

    results: list[LaunchCandidate] = []
    seen: set[str] = set()

    def _add(strategy: str, display: str, value: str, hint: str) -> None:
        key = f"{strategy}:{value.lower()}"
        if key not in seen:
            seen.add(key)
            results.append(LaunchCandidate(strategy, display, value, hint))

    # Strategy 2: PATH (shutil.which)
    for exe in exe_candidates:
        found = which_fn(exe)
        if found:
            _add("path", _display_name_for_exe(exe), found, os.path.splitext(exe)[0].lower())

    # Strategy 3: Registry App Paths (HKLM / HKCU)
    for exe in exe_candidates:
        found = find_app_path_in_registry(exe, reg_module=reg_module)
        if found:
            _add("app_paths", _display_name_for_exe(exe), found, os.path.splitext(exe)[0].lower())

    # Strategy 4a: Common install directories
    for exe in exe_candidates:
        for tpl in _COMMON_APP_PATHS.get(exe.lower(), ()):
            expanded = os.path.expandvars(tpl)
            if os.path.exists(expanded):
                _add("common_dir", _display_name_for_exe(exe), expanded, os.path.splitext(exe)[0].lower())

    # Strategy 4b: Start Menu .lnk fuzzy search
    shortcut_queries = [raw]
    if is_browser_generic:
        shortcut_queries = [_display_name_for_exe(e) for e in exe_candidates]
    elif lower in _FRIENDLY_TO_EXE:
        shortcut_queries.insert(0, _display_name_for_exe(_FRIENDLY_TO_EXE[lower]))
    for q in shortcut_queries:
        lnk = find_start_menu_shortcut(q, search_dirs=start_menu_dirs, use_cache=use_cache)
        if lnk:
            stem = Path(lnk).stem
            _add("start_menu", stem, lnk, stem.lower())
            break

    # Strategy 5: Browser URL fallback or validated `cmd /c start "" <exe>`
    if is_browser_generic:
        _add("url_https", "Browser Default", "https://", "")
    for exe in exe_candidates:
        if _SAFE_EXE_RE.match(exe):
            _add("shell_start", _display_name_for_exe(exe), exe, os.path.splitext(exe)[0].lower())

    return results


def _snapshot_process_names() -> dict[int, str]:
    out: dict[int, str] = {}
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            name = (proc.info.get("name") or "").lower()
            pid = int(proc.info.get("pid") or 0)
            if pid and name:
                out[pid] = name
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return out


def verify_app_running(
    process_hint: str,
    *,
    baseline_pids: set[int] | None = None,
    timeout_sec: float = 1.25,
    poll_sec: float = 0.25,
    cancel_event: threading.Event | None = None,
) -> bool:
    """Lightly poll process list to confirm an app spawned or is active."""
    hint = (process_hint or "").strip().lower()
    if not hint:
        return True  # generic URL launch
    deadline = time.monotonic() + max(0.0, timeout_sec)
    while True:
        if cancel_event and cancel_event.is_set():
            return False
        current = _snapshot_process_names()
        for pid, name in current.items():
            if hint in name:
                if baseline_pids is None or pid not in baseline_pids:
                    return True
        if time.monotonic() >= deadline:
            # Also accept already-running single-instance apps (e.g. Chrome/Edge tab reuse)
            return any(hint in name for name in current.values())
        time.sleep(max(0.05, poll_sec))


class UserInterventionError(RuntimeError):
    """Raised when the user moves the mouse significantly while an action is starting."""


class ActionCancelledError(RuntimeError):
    """Raised when the cancel event / global kill-switch is triggered."""


@dataclass(frozen=True)
class ActionPreview:
    """Human-readable action details shown in confirmation cards."""

    tool_name: str
    monitor_index: int | None
    monitor_label: str
    abs_x: int | None
    abs_y: int | None
    summary: str
    preview_png: bytes | None = None


def render_click_preview(
    image: Image.Image,
    abs_x: int,
    abs_y: int,
    monitor: MonitorInfo,
    *,
    crop_w: int = 320,
    crop_h: int = 200,
) -> bytes:
    """Crop area around (abs_x, abs_y) inside monitor image and draw a red crosshair target.

    Correctly maps negative monitor offsets (e.g. Monitor 2 at Y: -1080..0).
    Returns PNG bytes suitable for displaying as a compact QPixmap thumbnail.
    """
    work = image.convert("RGB") if image.mode != "RGB" else image
    img_w, img_h = work.size

    # Handle case where passed image size differs from logical monitor size
    scale_x = img_w / float(max(1, monitor.width))
    scale_y = img_h / float(max(1, monitor.height))
    rel_x = int(round((abs_x - monitor.left) * scale_x))
    rel_y = int(round((abs_y - monitor.top) * scale_y))
    rel_x = min(max(rel_x, 0), max(0, img_w - 1))
    rel_y = min(max(rel_y, 0), max(0, img_h - 1))

    cw = min(int(crop_w), img_w)
    ch = min(int(crop_h), img_h)
    left = min(max(rel_x - cw // 2, 0), max(0, img_w - cw))
    top = min(max(rel_y - ch // 2, 0), max(0, img_h - ch))
    right = left + cw
    bottom = top + ch

    crop = work.crop((left, top, right, bottom)).copy()
    tx = rel_x - left
    ty = rel_y - top

    draw = ImageDraw.Draw(crop)
    red = (239, 68, 68)
    white = (255, 255, 255)

    # Outer white halo for contrast on dark backgrounds
    r = 12
    draw.ellipse((tx - r - 1, ty - r - 1, tx + r + 1, ty + r + 1), outline=white, width=2)
    draw.ellipse((tx - r, ty - r, tx + r, ty + r), outline=red, width=2)

    # Crosshair lines
    tick = 20
    draw.line((tx - tick, ty, tx - 5, ty), fill=red, width=2)
    draw.line((tx + 5, ty, tx + tick, ty), fill=red, width=2)
    draw.line((tx, ty - tick, tx, ty - 5), fill=red, width=2)
    draw.line((tx, ty + 5, tx, ty + tick), fill=red, width=2)
    draw.ellipse((tx - 2, ty - 2, tx + 2, ty + 2), fill=red)

    buf = io.BytesIO()
    crop.save(buf, format="PNG")
    return buf.getvalue()


def norm_to_absolute(
    x_norm: float,
    y_norm: float,
    monitor: MonitorInfo,
) -> tuple[int, int]:
    """Convert normalized (0..1000) coordinates inside a monitor image to absolute OS pixels.

    Handles negative offsets (e.g. stacked dual monitor with Monitor 2 at Y: -1080..0)
    and clamps strictly within the target monitor bounds.
    """
    xn = min(max(float(x_norm), 0.0), 1000.0)
    yn = min(max(float(y_norm), 0.0), 1000.0)

    abs_x = monitor.left + round((xn / 1000.0) * monitor.width)
    abs_y = monitor.top + round((yn / 1000.0) * monitor.height)

    min_x, max_x = monitor.left, monitor.left + max(0, monitor.width - 1)
    min_y, max_y = monitor.top, monitor.top + max(0, monitor.height - 1)
    abs_x = min(max(abs_x, min_x), max_x)
    abs_y = min(max(abs_y, min_y), max_y)
    return int(abs_x), int(abs_y)


def resolve_monitor(
    monitor_index: int,
    monitors_provider: Callable[[], list[MonitorInfo]] | None = None,
) -> MonitorInfo:
    provider = monitors_provider or (lambda: list_monitors(include_virtual=True))
    monitors = provider()
    for mon in monitors:
        if mon.index == monitor_index:
            return mon
    raise IndexError(f"Monitor index {monitor_index} tidak ditemukan.")


def build_action_preview(
    tool_name: str,
    args: dict,
    *,
    monitors_provider: Callable[[], list[MonitorInfo]] | None = None,
) -> ActionPreview:
    """Resolve coordinates and describe an action cleanly for confirmation UI."""
    mon_idx = args.get("monitor_index")
    abs_x = abs_y = None
    mon_label = "-"

    if tool_name in {"click_at", "double_click_at", "right_click_at", "scroll_at"}:
        idx = int(mon_idx if mon_idx is not None else 1)
        mon = resolve_monitor(idx, monitors_provider)
        role = "Virtual" if mon.is_virtual else ("Primary" if mon.is_primary else "Secondary")
        mon_label = f"Monitor {mon.index} ({role})"
        abs_x, abs_y = norm_to_absolute(args.get("x_norm", 500), args.get("y_norm", 500), mon)
        mon_idx = mon.index

    if tool_name == "click_at":
        summary = f"Klik kiri di ({abs_x}, {abs_y}) pada {mon_label}"
    elif tool_name == "double_click_at":
        summary = f"Klik ganda di ({abs_x}, {abs_y}) pada {mon_label}"
    elif tool_name == "right_click_at":
        summary = f"Klik kanan di ({abs_x}, {abs_y}) pada {mon_label}"
    elif tool_name == "scroll_at":
        amount = int(args.get("amount", -3))
        direction = "atas" if amount > 0 else "bawah"
        summary = f"Scroll {direction} ({amount}) di ({abs_x}, {abs_y}) pada {mon_label}"
    elif tool_name == "type_text":
        text = str(args.get("text", ""))
        preview = text if len(text) <= 60 else text[:57] + "..."
        summary = f"Ketik teks: {preview!r}"
    elif tool_name == "type_into_active":
        text = str(args.get("text", ""))
        target_app = str(args.get("app", "")).strip()
        preview = text if len(text) <= 60 else text[:57] + "..."
        where = f" di {target_app}" if target_app else " di jendela aktif"
        enter_tag = " + Enter" if args.get("press_enter") else ""
        summary = f"Ketik {preview!r}{where}{enter_tag}"
    elif tool_name == "run_shell_command":
        cmd = str(args.get("command", ""))
        preview = cmd if len(cmd) <= 72 else cmd[:69] + "..."
        summary = f"Jalankan PowerShell: {preview!r}"
    elif tool_name == "focus_window":
        summary = f"Fokus ke jendela: {args.get('app_or_title', '')}"
    elif tool_name == "press_hotkey":
        keys = args.get("keys", [])
        combo = "+".join(str(k) for k in keys) if isinstance(keys, list) else str(keys)
        summary = f"Tekan hotkey: {combo}"
    elif tool_name == "open_app":
        summary = f"Buka aplikasi/target: {args.get('target', '')}"
    elif tool_name == "close_window":
        summary = f"Tutup jendela: {args.get('app_or_title', '')}"
    elif tool_name == "memory_save":
        fact = str(args.get("fact", ""))
        preview_fact = fact if len(fact) <= 90 else fact[:87] + "..."
        summary = f"Simpan ke MEMORY.md: {preview_fact!r}"
    elif tool_name == "memory_forget":
        topic = str(args.get("topic", ""))
        preview_topic = topic if len(topic) <= 80 else topic[:77] + "..."
        summary = f"Hapus ingatan soal: {preview_topic!r} (MEMORY.md & SQLite)"
    else:
        summary = f"Jalankan {tool_name}({args})"

    return ActionPreview(
        tool_name=tool_name,
        monitor_index=mon_idx if isinstance(mon_idx, int) else None,
        monitor_label=mon_label,
        abs_x=abs_x,
        abs_y=abs_y,
        summary=summary,
    )


class DesktopExecutor:
    """Safe pyautogui wrapper with dual-monitor coordinate conversion & smart cursor."""

    def __init__(
        self,
        *,
        monitors_provider: Callable[[], list[MonitorInfo]] | None = None,
        restore_cursor: bool = True,
        move_threshold_px: int = USER_MOVE_THRESHOLD_PX,
        intervention_delay_sec: float = INTERVENTION_CHECK_DELAY_SEC,
    ) -> None:
        self._monitors_provider = monitors_provider or (lambda: list_monitors(include_virtual=True))
        self.restore_cursor = restore_cursor
        self.move_threshold_px = move_threshold_px
        self.intervention_delay_sec = intervention_delay_sec
        self.last_focused_hwnd: int | None = None

    def _guard_and_snapshot(self, cancel_event: threading.Event | None) -> tuple[int, int]:
        if cancel_event and cancel_event.is_set():
            raise ActionCancelledError("Aksi dibatalkan oleh pengguna.")
        start_pos = pyautogui.position()
        sx, sy = int(start_pos.x), int(start_pos.y)

        if self.intervention_delay_sec > 0:
            time.sleep(self.intervention_delay_sec)

        if cancel_event and cancel_event.is_set():
            raise ActionCancelledError("Aksi dibatalkan oleh pengguna.")
        cur_pos = pyautogui.position()
        dist = math.hypot(cur_pos.x - sx, cur_pos.y - sy)
        if dist > self.move_threshold_px:
            raise UserInterventionError(
                f"Mouse bergerak {dist:.0f}px oleh user — aksi dijeda demi keamanan."
            )
        return sx, sy

    def _restore(self, orig_x: int, orig_y: int) -> None:
        if self.restore_cursor:
            try:
                pyautogui.moveTo(orig_x, orig_y, duration=0.05)
            except pyautogui.FailSafeException:
                pass

    def click_at(
        self,
        monitor_index: int,
        x_norm: float,
        y_norm: float,
        *,
        button: str = "left",
        clicks: int = 1,
        cancel_event: threading.Event | None = None,
    ) -> str:
        mon = resolve_monitor(monitor_index, self._monitors_provider)
        abs_x, abs_y = norm_to_absolute(x_norm, y_norm, mon)
        orig_x, orig_y = self._guard_and_snapshot(cancel_event)
        try:
            pyautogui.click(x=abs_x, y=abs_y, clicks=clicks, button=button, interval=0.06)
        finally:
            self._restore(orig_x, orig_y)
        return f"Clicked {button} x{clicks} at ({abs_x}, {abs_y}) on Monitor {mon.index}."

    def click_absolute(
        self,
        abs_x: int,
        abs_y: int,
        *,
        button: str = "left",
        clicks: int = 1,
        cancel_event: threading.Event | None = None,
    ) -> str:
        """Click an exact virtual-screen coordinate (supports negative Y on Monitor 2)."""
        orig_x, orig_y = self._guard_and_snapshot(cancel_event)
        try:
            pyautogui.click(x=int(abs_x), y=int(abs_y), clicks=clicks, button=button, interval=0.06)
        finally:
            self._restore(orig_x, orig_y)
        return f"Clicked {button} x{clicks} at ({int(abs_x)}, {int(abs_y)})."

    def double_click_at(
        self,
        monitor_index: int,
        x_norm: float,
        y_norm: float,
        *,
        cancel_event: threading.Event | None = None,
    ) -> str:
        return self.click_at(
            monitor_index, x_norm, y_norm, button="left", clicks=2, cancel_event=cancel_event
        )

    def right_click_at(
        self,
        monitor_index: int,
        x_norm: float,
        y_norm: float,
        *,
        cancel_event: threading.Event | None = None,
    ) -> str:
        return self.click_at(
            monitor_index, x_norm, y_norm, button="right", clicks=1, cancel_event=cancel_event
        )

    def scroll_at(
        self,
        monitor_index: int,
        x_norm: float,
        y_norm: float,
        amount: int = -3,
        *,
        cancel_event: threading.Event | None = None,
    ) -> str:
        mon = resolve_monitor(monitor_index, self._monitors_provider)
        abs_x, abs_y = norm_to_absolute(x_norm, y_norm, mon)
        orig_x, orig_y = self._guard_and_snapshot(cancel_event)
        try:
            pyautogui.moveTo(abs_x, abs_y, duration=0.05)
            pyautogui.scroll(int(amount))
        finally:
            self._restore(orig_x, orig_y)
        return f"Scrolled {int(amount)} at ({abs_x}, {abs_y}) on Monitor {mon.index}."

    def type_text(
        self,
        text: str,
        *,
        press_enter: bool = False,
        cancel_event: threading.Event | None = None,
    ) -> str:
        self._guard_and_snapshot(cancel_event)
        if text.isascii() and len(text) <= 16:
            pyautogui.write(text, interval=0.015)
        else:
            prev_clip = None
            try:
                prev_clip = pyperclip.paste()
            except Exception:
                pass
            pyperclip.copy(text)
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.09)
            if prev_clip is not None:
                try:
                    pyperclip.copy(prev_clip)
                except Exception:
                    pass
        if press_enter:
            pyautogui.press("enter")
        return f"Typed {len(text)} char(s)" + (" + Enter." if press_enter else ".")

    def focus_window(
        self,
        app_or_title: str,
        *,
        windows_provider: Callable[[], list[VisibleWindow]] | None = None,
        focus_fn: Callable[..., bool] | None = None,
        foreground_hwnd_fn: Callable[[], int] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> tuple[bool, str]:
        """Find a window across both monitors by process/title and verify foreground focus."""
        if cancel_event and cancel_event.is_set():
            raise ActionCancelledError("Aksi dibatalkan oleh pengguna.")
        query = (app_or_title or "").strip().lower()
        if not query:
            return False, "Nama jendela kosong."

        tokens = list(_WINDOW_ALIASES.get(query, (query,)))
        if query not in tokens:
            tokens.insert(0, query)

        windows = (windows_provider or list_visible_windows)()
        best: VisibleWindow | None = None
        best_score = 0
        for w in windows:
            title_l = w.title.lower()
            proc_l = w.process_name.lower()
            for idx, tok in enumerate(tokens):
                score = 0
                if tok == proc_l or f"{tok}.exe" == proc_l:
                    score = 100 - idx
                elif tok in proc_l:
                    score = 80 - idx
                elif tok in title_l:
                    score = 70 - idx
                if score > best_score:
                    best_score = score
                    best = w

        if best is None:
            return False, f"Jendela '{app_or_title}' belum terbuka."

        self.last_focused_hwnd = int(best.hwnd)
        rect = (best.left, best.top, best.right, best.bottom)

        def _do_focus() -> bool:
            if focus_fn is not None:
                try:
                    ok = bool(focus_fn(best.hwnd, rect))
                except TypeError:
                    ok = bool(focus_fn(best.hwnd))
            else:
                ok = _bring_hwnd_to_front(best.hwnd, rect=rect)
            time.sleep(0.18)
            if foreground_hwnd_fn is not None:
                return int(foreground_hwnd_fn()) == int(best.hwnd)
            if focus_fn is not None:
                return ok
            if sys.platform == "win32":
                return int(ctypes.windll.user32.GetForegroundWindow()) == int(best.hwnd)
            return ok

        # Attempt 1 + 1x automatic retry if Windows initially blocks focus
        if _do_focus():
            return True, best.title
        time.sleep(0.12)
        if _do_focus():
            return True, best.title
        self.last_focused_hwnd = None
        return False, f"Gagal mengarahkan fokus ke '{best.title}' (foreground bukan target)."

    def type_into_active(
        self,
        text: str,
        *,
        press_enter: bool = False,
        prefer_paste: bool = True,
        target_hwnd: int | None = None,
        foreground_hwnd_fn: Callable[[], int] | None = None,
        refocus_fn: Callable[[], bool] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> str:
        """Type text reliably via clipboard paste with strict target_hwnd foreground verification."""
        if cancel_event and cancel_event.is_set():
            raise ActionCancelledError("Aksi dibatalkan oleh pengguna.")

        from src.vision.screen import get_active_window_info

        def _get_fg_hwnd() -> int:
            if foreground_hwnd_fn is not None:
                return int(foreground_hwnd_fn())
            if sys.platform == "win32":
                return int(ctypes.windll.user32.GetForegroundWindow())
            return 0

        def _verify_focus_or_retry() -> None:
            win_check = get_active_window_info()
            is_merlin = bool(win_check and win_check.title.strip() in _MERLIN_TITLES)
            hwnd_mismatch = target_hwnd is not None and _get_fg_hwnd() != int(target_hwnd)
            if not is_merlin and not hwnd_mismatch:
                return
            # 1x automatic refocus retry if focus slipped (mouse move / popup / bubble click)
            if refocus_fn is not None:
                refocus_fn()
                time.sleep(0.12)
            elif target_hwnd is not None and sys.platform == "win32":
                _bring_hwnd_to_front(int(target_hwnd))
                time.sleep(0.12)

            win_after = get_active_window_info()
            if win_after and win_after.title.strip() in _MERLIN_TITLES:
                raise RuntimeError("Target fokus masih jendela MerlinDesk sendiri — pengetikan dibatalkan.")
            if target_hwnd is not None and _get_fg_hwnd() != int(target_hwnd):
                raise RuntimeError(
                    f"Fokus input hilang (foreground HWND {_get_fg_hwnd()} != target HWND {target_hwnd})."
                )

        _verify_focus_or_retry()

        win = get_active_window_info()
        win_title = win.title if win else ""
        is_term = _is_terminal_window(win_title, win.class_name if win else "")

        if prefer_paste or is_term or not text.isascii() or len(text) > 16:
            prev_clip = None
            try:
                prev_clip = pyperclip.paste()
            except Exception:
                pass
            try:
                pyperclip.copy(text)
                time.sleep(0.03)
                # Final strict check right before Ctrl+V
                _verify_focus_or_retry()
                pyautogui.hotkey("ctrl", "v")
                time.sleep(0.10)
                if press_enter:
                    _verify_focus_or_retry()
                    pyautogui.press("enter")
            finally:
                if prev_clip is not None:
                    try:
                        time.sleep(0.05)
                        pyperclip.copy(prev_clip)
                    except Exception:
                        pass
        else:
            _verify_focus_or_retry()
            pyautogui.write(text, interval=0.015)
            if press_enter:
                _verify_focus_or_retry()
                pyautogui.press("enter")

        after = get_active_window_info()
        win_name = after.title[:40] if after and after.title else "jendela aktif"
        return f"Teks diketik ke {win_name}" + (" (+ Enter)." if press_enter else ".")

    def run_shell_command(
        self,
        command: str,
        *,
        timeout_sec: float = 15.0,
        cancel_event: threading.Event | None = None,
    ) -> str:
        """Run a non-interactive PowerShell command safely with timeout."""
        if cancel_event and cancel_event.is_set():
            raise ActionCancelledError("Aksi dibatalkan oleh pengguna.")
        cleaned = (command or "").strip()
        if not cleaned:
            raise ValueError("Perintah shell kosong.")
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", cleaned],
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            shell=False,
        )
        out = (proc.stdout or proc.stderr or "").strip()
        if len(out) > 260:
            out = out[:257] + "..."
        if proc.returncode != 0:
            return f"Exit {proc.returncode}: {out or '(tanpa output)'}"
        return out or "Perintah selesai (exit 0)."

    def press_hotkey(
        self,
        keys: list[str],
        *,
        cancel_event: threading.Event | None = None,
    ) -> str:
        self._guard_and_snapshot(cancel_event)
        normalized = [str(k).strip().lower() for k in keys if str(k).strip()]
        if not normalized:
            raise ValueError("Daftar hotkey kosong.")
        pyautogui.hotkey(*normalized)
        return f"Pressed hotkey {'+'.join(normalized)}."

    def open_app(
        self,
        target: str,
        *,
        cancel_event: threading.Event | None = None,
        verify: bool = True,
        candidates_override: list[LaunchCandidate] | None = None,
        popen_fn: Callable[..., Any] = subprocess.Popen,
        startfile_fn: Callable[[str], Any] | None = None,
    ) -> str:
        if cancel_event and cancel_event.is_set():
            raise ActionCancelledError("Aksi dibatalkan oleh pengguna.")
        cleaned = target.strip()
        if not cleaned:
            raise ValueError("Target aplikasi kosong.")

        candidates = (
            candidates_override
            if candidates_override is not None
            else resolve_launch_candidates(cleaned)
        )
        if not candidates:
            raise FileNotFoundError(f"Tidak menemukan executable atau shortcut untuk '{cleaned}'.")

        sf = startfile_fn or os.startfile
        errors: list[str] = []

        for cand in candidates:
            if cancel_event and cancel_event.is_set():
                raise ActionCancelledError("Aksi dibatalkan oleh pengguna.")
            baseline = set(_snapshot_process_names().keys()) if verify else None
            try:
                if cand.strategy in {"direct_path", "start_menu", "url_https"}:
                    sf(cand.value)
                elif cand.strategy in {"path", "app_paths", "common_dir"}:
                    popen_fn([cand.value], shell=False)
                elif cand.strategy == "shell_start":
                    popen_fn(["cmd", "/c", "start", "", cand.value], shell=False)
                else:
                    continue

                if verify:
                    ok = verify_app_running(
                        cand.process_hint,
                        baseline_pids=baseline,
                        timeout_sec=1.25,
                        poll_sec=0.25,
                        cancel_event=cancel_event,
                    )
                    if not ok:
                        errors.append(f"{cand.strategy}:{cand.value} (proses tidak terdeteksi)")
                        continue

                return f"{cand.display_name} sudah dibuka (via {cand.strategy})."
            except ActionCancelledError:
                raise
            except (FileNotFoundError, OSError) as exc:
                errors.append(f"{cand.strategy}:{cand.value} -> {type(exc).__name__}")
                continue

        detail = "; ".join(errors[:4])
        raise FileNotFoundError(f"Gagal membuka '{cleaned}' setelah {len(candidates)} strategi ({detail}).")
