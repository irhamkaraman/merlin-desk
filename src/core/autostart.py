"""Windows Auto-Start (HKCU Run Registry) and Single-Instance Mutex utilities."""

from __future__ import annotations

import ctypes
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path
from typing import Any, Callable

APP_NAME = "MerlinDesk"
RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
DEFAULT_MUTEX_NAME = r"Local\MerlinDeskSingleInstance"
ERROR_ALREADY_EXISTS = 183


def get_project_root() -> Path:
    return Path(__file__).resolve().parent.parent.parent


def build_launch_command(
    project_root: Path | None = None,
    *,
    use_vbs: bool = True,
) -> str:
    """Build a silent Windows startup command preserving the exact working directory."""
    root = Path(project_root) if project_root else get_project_root()
    vbs_path = root / "scripts" / "launch_merlin.vbs"
    pythonw = root / ".venv" / "Scripts" / "pythonw.exe"

    if use_vbs and vbs_path.exists():
        return f'wscript.exe "{vbs_path}"'
    return f'"{pythonw}" -m src.main'


def is_autostart_enabled(
    *,
    app_name: str = APP_NAME,
    reg_module: Any = None,
) -> bool:
    """Read-only check whether MerlinDesk is registered in HKCU Run."""
    if reg_module is None:
        if sys.platform != "win32":
            return False
        import winreg as reg_module  # type: ignore[no-redef]

    try:
        with reg_module.OpenKey(reg_module.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, reg_module.KEY_READ) as key:
            value, _ = reg_module.QueryValueEx(key, app_name)
            return bool(str(value).strip())
    except FileNotFoundError:
        return False
    except OSError:
        return False


def get_autostart_command(
    *,
    app_name: str = APP_NAME,
    reg_module: Any = None,
) -> str | None:
    """Return the registered HKCU Run command string, or None if not set."""
    if reg_module is None:
        if sys.platform != "win32":
            return None
        import winreg as reg_module  # type: ignore[no-redef]

    try:
        with reg_module.OpenKey(reg_module.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, reg_module.KEY_READ) as key:
            value, _ = reg_module.QueryValueEx(key, app_name)
            return str(value)
    except OSError:
        return None


def set_autostart_enabled(
    enabled: bool,
    *,
    app_name: str = APP_NAME,
    project_root: Path | None = None,
    use_vbs: bool = True,
    reg_module: Any = None,
    dry_run: bool = False,
) -> tuple[bool, str]:
    """Enable or disable HKCU Run startup entry (supports dry_run and mocked winreg)."""
    cmd = build_launch_command(project_root, use_vbs=use_vbs)
    if dry_run:
        action = f"SET {app_name}={cmd}" if enabled else f"DELETE {app_name}"
        return True, f"[DRY-RUN] HKCU\\{RUN_KEY_PATH} -> {action}"

    if reg_module is None:
        if sys.platform != "win32":
            return False, "Auto-start registry hanya tersedia di Windows."
        import winreg as reg_module  # type: ignore[no-redef]

    try:
        with reg_module.OpenKey(
            reg_module.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, reg_module.KEY_SET_VALUE
        ) as key:
            if enabled:
                reg_module.SetValueEx(key, app_name, 0, reg_module.REG_SZ, cmd)
                return True, f"Auto-Start aktif: {cmd}"
            try:
                reg_module.DeleteValue(key, app_name)
            except FileNotFoundError:
                pass
            return True, "Auto-Start dinonaktifkan."
    except OSError as exc:
        return False, f"Gagal mengubah registry Auto-Start: {exc}"


class SingleInstanceGuard:
    """Win32 Named Mutex guard preventing duplicate MerlinDesk processes."""

    def __init__(self, name: str = DEFAULT_MUTEX_NAME) -> None:
        self.name = name
        self._handle: int | None = None
        self._already_running = False

    @property
    def already_running(self) -> bool:
        return self._already_running

    def acquire(self) -> bool:
        """Attempt to acquire the single-instance mutex. Returns False if already running."""
        if sys.platform != "win32":
            return True
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
            kernel32.CreateMutexW.restype = wintypes.HANDLE
            handle = kernel32.CreateMutexW(None, False, self.name)
            last_err = ctypes.get_last_error()
            if not handle:
                return True  # fail-open only if OS cannot create mutex handle
            self._handle = int(handle)
            if last_err == ERROR_ALREADY_EXISTS:
                self._already_running = True
                return False
            self._already_running = False
            return True
        except (AttributeError, OSError):
            return True

    def release(self) -> None:
        if sys.platform != "win32" or not self._handle:
            return
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            kernel32.CloseHandle(wintypes.HANDLE(self._handle))
        except (AttributeError, OSError):
            pass
        finally:
            self._handle = None


def restart_app(
    shutdown_fn: Callable[[], None],
    release_mutex_fn: Callable[[], None],
    *,
    popen_fn: Callable[..., Any] = subprocess.Popen,
    quit_fn: Callable[[], None] | None = None,
    root_dir: Path | None = None,
    dry_run: bool = False,
) -> list[str]:
    """Perform a clean self-restart: shutdown -> release mutex -> spawn -> quit."""
    target_cwd = str(Path(root_dir) if root_dir else get_project_root())
    cmd = [sys.executable, "-m", "src.main"]
    if dry_run:
        return cmd

    shutdown_fn()
    release_mutex_fn()
    popen_fn(cmd, cwd=target_cwd)
    if quit_fn is not None:
        quit_fn()
    return cmd
