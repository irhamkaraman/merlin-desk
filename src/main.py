"""MerlinDesk entry point (Phase 4: Dynamic Island Poni + Speech Bubble + Orchestrator)."""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import os
import sys
import threading
from ctypes import wintypes

_LOG = logging.getLogger(__name__)

import psutil

from src.config import load_settings
from src.vision.screen import (
    capture_monitor,
    compress_image_to_base64,
    enable_dpi_awareness,
    get_active_window_info,
    list_monitors,
)

# Must run BEFORE importing pyautogui (which locks SYSTEM_DPI_AWARE on import!)
_STARTUP_DPI_MODE = enable_dpi_awareness()

from src.actions.system_control import parse_system_command
from src.core.autostart import (
    SingleInstanceGuard,
    build_launch_command,
    get_autostart_command,
    is_autostart_enabled,
    restart_app,
    set_autostart_enabled,
)
from src.core.focus_guard import FocusGuard, get_windows_idle_seconds
from src.core.llm_client import LLMClient
from src.core.mcp_client import LazyMCPClient
from src.core.orchestrator import Orchestrator, OrchestratorResult, detect_target_monitor
from src.core.permissions import PermissionManager
from src.core.proactive_companion import ProactiveCompanion, ProactiveMessage, ProactiveSignal
from src.core.selection_assistant import (
    build_rewrite_prompt,
    build_understand_prompt,
    capture_selected_text,
    replace_selected_text,
)
from src.core.sub_agents import SubAgentContext
from src.memory.clipboard_watcher import ClipboardWatcher
from src.memory.insights import (
    build_context_resume,
    count_recent_window_switches,
    get_due_reminders,
    mark_reminder_done,
    save_daily_worklog,
    snooze_reminder,
)
from src.memory.store import MemoryStore
from src.memory.watcher import ActivityWatcher

# Win32 hotkey constants for zero-dependency Global Kill-Switch
_WM_HOTKEY = 0x0312
_MOD_ALT = 0x0001
_MOD_CONTROL = 0x0002
_MOD_SHIFT = 0x0004
_MOD_WIN = 0x0008
_MOD_NOREPEAT = 0x4000
_KILL_SWITCH_ID = 9001
_RESTART_HOTKEY_ID = 9002
_UNDERSTAND_HOTKEY_ID = 9003
_REWRITE_HOTKEY_ID = 9004


def _get_ram_mb() -> float:
    return psutil.Process(os.getpid()).memory_info().rss / (1024.0 * 1024.0)


def _parse_hotkey(hotkey_str: str) -> tuple[int, int]:
    parts = [p.strip().lower() for p in hotkey_str.split("+") if p.strip()]
    mods = _MOD_NOREPEAT
    vk = 0x1B
    vk_map = {
        "esc": 0x1B,
        "escape": 0x1B,
        "space": 0x20,
        "pause": 0x13,
        "break": 0x03,
        "f12": 0x7B,
        "f11": 0x7A,
        "f10": 0x79,
    }
    for part in parts:
        if part in {"ctrl", "control"}:
            mods |= _MOD_CONTROL
        elif part == "alt":
            mods |= _MOD_ALT
        elif part == "shift":
            mods |= _MOD_SHIFT
        elif part in {"win", "meta", "super"}:
            mods |= _MOD_WIN
        elif part in vk_map:
            vk = vk_map[part]
        elif len(part) == 1:
            vk = ord(part.upper())
    return mods, vk


def cmd_list_monitors(as_json: bool = False) -> int:
    dpi_mode = _STARTUP_DPI_MODE
    monitors = list_monitors(include_virtual=True)
    active = get_active_window_info()

    if as_json:
        print(
            json.dumps(
                {
                    "dpi_awareness": dpi_mode,
                    "monitors": [m.to_dict() for m in monitors],
                    "active_window": active.to_dict() if active else None,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    print(f"DPI Awareness: {dpi_mode}")
    print(f"Detected entries: {len(monitors)} ({max(0, len(monitors) - 1)} physical monitor(s))")
    for m in monitors:
        label = "ALL (Virtual)" if m.is_virtual else ("PRIMARY" if m.is_primary else "SECONDARY")
        dpi_str = f" | DPI: {m.dpi_x}x{m.dpi_y} ({m.scale_percent}%)" if m.dpi_x else ""
        print(
            f"  [{m.index}] {label}: {m.width}x{m.height} "
            f"@ offset ({m.left}, {m.top}) -> ({m.right}, {m.bottom}){dpi_str}"
        )
    if active:
        print(
            f"Active Window: '{active.title}' (class={active.class_name}, pid={active.pid}, "
            f"rect=({active.left}, {active.top}, {active.right}, {active.bottom}))"
        )
    return 0


def cmd_test_api(monitor_index: int = 1) -> int:
    dpi_mode = _STARTUP_DPI_MODE
    instance_guard = SingleInstanceGuard()
    if not instance_guard.acquire():
        print("MerlinDesk sudah berjalan di background (Single-Instance Mutex aktif).")
        return 0

    settings = load_settings()

    print("=== MerlinDesk API & Vision Check ===")
    print(f"DPI Awareness    : {dpi_mode}")
    print(f"LLM_BASE_URL     : {settings.llm_base_url}")
    print(f"LLM_MODEL        : {settings.llm_model}")
    print(f"REASONING_EFFORT : {settings.reasoning_effort or '(default)'}")
    print(f"LLM_API_KEY      : {settings.masked_api_key()}")

    if not settings.is_api_key_configured:
        print("\n[ERROR] LLM_API_KEY belum diisi di file .env.")
        return 2

    client = LLMClient(settings)
    print("\n[1/3] Mengecek /v1/models ...")
    try:
        models = client.list_models()
        print(f"  OK — {len(models)} model tersedia: {', '.join(models)}")
    except Exception as exc:
        print(f"  SKIP/FAIL: {type(exc).__name__}: {exc}")

    print("\n[2/3] Menguji teks ...")
    try:
        res = client.chat("Balas singkat: 'Koneksi MerlinDesk OK.'", max_tokens=1024)
        print(f"  OK ({res.summary_stats}) -> {res.content!r}")
    except Exception as exc:
        print(f"  FAIL: {type(exc).__name__}: {exc}")
        return 1

    print(f"\n[3/3] Menguji vision (monitor [{monitor_index}]) ...")
    try:
        img, info = capture_monitor(monitor_index)
        encoded = compress_image_to_base64(
            img,
            max_width=min(settings.max_image_width, 640),
            quality=settings.image_quality,
            image_format=settings.image_format,
        )
        res = client.chat(
            "Sebutkan singkat 1 kalimat: layar dominan gelap atau terang, dan konten utamanya?",
            encoded_image=encoded,
            max_tokens=1536,
        )
        print(f"  OK ({res.summary_stats}) -> {res.content!r}")
    except Exception as exc:
        print(f"  FAIL: {type(exc).__name__}: {exc}")
        return 1
    return 0


def cmd_test_tool_calling() -> int:
    settings = load_settings()
    if not settings.is_api_key_configured:
        print("[ERROR] LLM_API_KEY belum diisi di .env.")
        return 2

    from src.core.agent_loop import BUILTIN_TOOL_SCHEMAS

    client = LLMClient(settings)
    read_only_tools = [t for t in BUILTIN_TOOL_SCHEMAS if t["function"]["name"] == "list_monitors"]
    res = client.chat(
        "Panggil tool list_monitors untuk melihat daftar monitor.",
        tools=read_only_tools,
        tool_choice="auto",
        max_tokens=1024,
    )
    print(f"Model: {res.model} | {res.summary_stats}")
    print(f"Tool calls count: {len(res.tool_calls)}")
    for tc in res.tool_calls:
        print(f"  -> {tc.name}({tc.arguments})")
    return 0


def _measure_exclude_widget(app, widget, label: str) -> tuple[bool, float, float, int | None]:
    import time

    from PIL import ImageChops

    from src.ui.floating_orb import (
        WDA_EXCLUDEFROMCAPTURE,
        WDA_NONE,
        get_window_display_affinity,
        set_window_display_affinity,
    )

    def _mean_diff(diff_img) -> float:
        hist = diff_img.histogram()
        total_px = diff_img.width * diff_img.height * 3
        weighted = sum((i % 256) * count for i, count in enumerate(hist))
        return weighted / max(1, total_px)

    def _grab_patch():
        img, _ = capture_monitor(1)
        x, y, w, h = widget.x(), widget.y(), widget.width(), widget.height()
        return img.crop((max(0, x), max(0, y), min(img.width, x + w), min(img.height, y + h)))

    for _ in range(10):
        app.processEvents()
        time.sleep(0.03)

    hwnd = int(widget.winId())
    aff = get_window_display_affinity(hwnd)
    p_excl = _grab_patch()

    set_window_display_affinity(hwnd, WDA_NONE)
    for _ in range(8):
        app.processEvents()
        time.sleep(0.03)
    p_vis = _grab_patch()

    set_window_display_affinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
    widget.hide()
    for _ in range(8):
        app.processEvents()
        time.sleep(0.03)
    p_hide = _grab_patch()

    d_excl = _mean_diff(ImageChops.difference(p_excl, p_hide))
    d_vis = _mean_diff(ImageChops.difference(p_vis, p_hide))
    ok = (aff == WDA_EXCLUDEFROMCAPTURE) and (d_excl < 3.0) and (d_vis > 5.0)
    print(f"[{label}] HWND={hwnd} aff={aff} | diff_excl={d_excl:.3f} | diff_vis={d_vis:.3f} | OK={ok}")
    return ok, d_excl, d_vis, aff


def cmd_verify_notch_exclude_and_ram() -> int:
    """Verify WDA_EXCLUDEFROMCAPTURE on BOTH Poni and SpeechBubble, plus RAM footprint."""
    import time

    from PySide6.QtWidgets import QApplication

    from src.ui.bubble import SpeechBubble
    from src.ui.notch_ui import DynamicNotch

    settings = load_settings()
    memory = MemoryStore(settings.memory_db_path, settings.memory_md_path)
    watcher = ActivityWatcher(
        memory,
        poll_seconds=settings.activity_poll_seconds,
        enabled=settings.enable_activity_watcher,
        retention_days=settings.activity_retention_days,
    )
    watcher.start()

    app = QApplication.instance() or QApplication(sys.argv)
    notch = DynamicNotch(host_monitor_index=1, watcher_enabled=watcher.enabled)
    bubble = SpeechBubble()

    notch.show()
    for _ in range(10):
        app.processEvents()
        time.sleep(0.03)
    ram_idle = _get_ram_mb()

    notch.expand()
    for _ in range(12):
        app.processEvents()
        time.sleep(0.025)
    ram_expanded = _get_ram_mb()

    bubble.show_ack("Baik Boss, Merlin sedang cek layar & memori!", monitor_index=1, notch_height=notch.height())
    bubble.update_agent_status(0, "vision", "running", "cek layar")
    bubble.update_agent_status(1, "memory", "running", "cek riwayat")
    for _ in range(10):
        app.processEvents()
        time.sleep(0.03)
    ram_bubble = _get_ram_mb()

    print(f"=== Phase 5 Poni & Bubble WDA/RAM Report (DPI={_STARTUP_DPI_MODE}) ===")
    bubble._enter_group.stop()
    bubble.setWindowOpacity(1.0)
    bubble.reposition(1, notch.height())
    for _ in range(10):
        app.processEvents()
        time.sleep(0.025)
    ok_bubble, _, _, _ = _measure_exclude_widget(app, bubble, "SpeechBubble")
    notch.collapse()
    notch._size_anim.stop()
    notch.resize(notch.COLLAPSED_IDLE_SIZE)
    notch._recenter_on_host_monitor()
    for _ in range(12):
        app.processEvents()
        time.sleep(0.025)
    ok_notch, _, _, _ = _measure_exclude_widget(app, notch, "DynamicNotch")

    img, _ = capture_monitor(1)
    enc = compress_image_to_base64(
        img,
        max_width=settings.max_image_width,
        quality=settings.image_quality,
        image_format=settings.image_format,
    )
    ram_after_shot = _get_ram_mb()

    print(f"Activity Watcher         : {'ON' if watcher.enabled else 'OFF'} (running={watcher.is_running})")
    print(f"RAM Idle (Poni collapsed): {ram_idle:.1f} MB")
    print(f"RAM Poni expanded        : {ram_expanded:.1f} MB")
    print(f"RAM Poni + Bubble aktif  : {ram_bubble:.1f} MB")
    print(f"RAM After capture        : {ram_after_shot:.1f} MB ({enc.byte_length/1024:.1f} KB {enc.image_format})")
    print(f"ALL EXCLUDE VERIFIED     : {'YES' if (ok_notch and ok_bubble) else 'CHECK'}")

    watcher.stop()
    bubble.close()
    notch.close()
    return 0 if (ok_notch and ok_bubble) else 1


def cmd_test_open_app(target: str) -> int:
    """Dry-run app launcher resolver showing all discovered fallback strategies."""
    from src.actions.desktop import detect_default_browser_exe, resolve_launch_candidates

    print(f"=== MerlinDesk App Launcher Resolver: {target!r} ===")
    print(f"Default HTTPS browser: {detect_default_browser_exe() or '(tidak terdeteksi)'}")
    cands = resolve_launch_candidates(target, use_cache=False)
    if not cands:
        print("  (tidak ada kandidat ditemukan)")
        return 1
    for i, c in enumerate(cands, 1):
        print(f"  [{i}] strategy={c.strategy:<11} | display={c.display_name:<15} | value={c.value}")
    return 0


def cmd_autostart_status() -> int:
    enabled = is_autostart_enabled()
    current_cmd = get_autostart_command()
    proposed_cmd = build_launch_command()
    print("=== MerlinDesk Auto-Start Status (read-only) ===")
    print(f"HKCU Run registered : {enabled}")
    print(f"Current value       : {current_cmd or '(tidak terdaftar)'}")
    print(f"Proposed command    : {proposed_cmd}")
    print(r"Install script      : .\scripts\install_autostart.ps1  (atau -UseTaskScheduler)")
    print(r"Uninstall script    : .\scripts\uninstall_autostart.ps1")
    return 0


def _create_tray_icon():
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap, QRadialGradient

    pm = QPixmap(32, 32)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    grad = QRadialGradient(16, 16, 15)
    grad.setColorAt(0.0, QColor(255, 255, 255))
    grad.setColorAt(0.35, QColor(108, 240, 255))
    grad.setColorAt(0.72, QColor(43, 127, 255))
    grad.setColorAt(1.0, QColor(5, 6, 10))
    p.setPen(QColor(108, 240, 255, 190))
    p.setBrush(grad)
    p.drawEllipse(3, 3, 26, 26)
    p.end()
    return QIcon(pm)


def run_gui() -> int:
    """Launch MerlinDesk Dynamic Island Poni + Speech Bubble + Parallel Orchestrator."""
    from PySide6.QtCore import QAbstractNativeEventFilter, QObject, QThread, Signal
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

    from src.ui.bubble import SpeechBubble
    from src.ui.notch_ui import DynamicNotch

    class _GlobalHotkeys(QAbstractNativeEventFilter, QObject):
        kill_triggered = Signal()
        restart_triggered = Signal()
        understand_triggered = Signal()
        rewrite_triggered = Signal()

        def __init__(self, kill_hotkey_str: str, restart_hotkey_str: str = "Ctrl+Alt+R") -> None:
            QAbstractNativeEventFilter.__init__(self)
            QObject.__init__(self)
            self._kill_registered = False
            self._restart_registered = False
            self._understand_registered = False
            self._rewrite_registered = False
            self._kill_hotkey_str = kill_hotkey_str
            self._restart_hotkey_str = restart_hotkey_str

        def register(self) -> tuple[bool, bool]:
            if sys.platform != "win32":
                return False, False
            user32 = ctypes.windll.user32
            user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
            user32.RegisterHotKey.restype = wintypes.BOOL
            km, kv = _parse_hotkey(self._kill_hotkey_str)
            self._kill_registered = bool(user32.RegisterHotKey(None, _KILL_SWITCH_ID, km, kv))
            rm, rv = _parse_hotkey(self._restart_hotkey_str)
            self._restart_registered = bool(user32.RegisterHotKey(None, _RESTART_HOTKEY_ID, rm, rv))
            xm, xv = _parse_hotkey("Ctrl+Alt+X")
            self._understand_registered = bool(user32.RegisterHotKey(None, _UNDERSTAND_HOTKEY_ID, xm, xv))
            wm, wv = _parse_hotkey("Ctrl+Alt+W")
            self._rewrite_registered = bool(user32.RegisterHotKey(None, _REWRITE_HOTKEY_ID, wm, wv))
            return self._kill_registered, self._restart_registered

        def unregister(self) -> None:
            if sys.platform != "win32":
                return
            user32 = ctypes.windll.user32
            for flag, hid in (
                (self._kill_registered, _KILL_SWITCH_ID),
                (self._restart_registered, _RESTART_HOTKEY_ID),
                (self._understand_registered, _UNDERSTAND_HOTKEY_ID),
                (self._rewrite_registered, _REWRITE_HOTKEY_ID),
            ):
                if flag:
                    user32.UnregisterHotKey(None, hid)
            self._kill_registered = False
            self._restart_registered = False
            self._understand_registered = False
            self._rewrite_registered = False

        def nativeEventFilter(self, event_type, message):  # noqa: N802
            if sys.platform == "win32" and event_type in (b"windows_generic_MSG", "windows_generic_MSG"):
                try:
                    msg = wintypes.MSG.from_address(int(message))
                    if msg.message == _WM_HOTKEY:
                        if msg.wParam == _KILL_SWITCH_ID:
                            self.kill_triggered.emit()
                            return True, 0
                        if msg.wParam == _RESTART_HOTKEY_ID:
                            self.restart_triggered.emit()
                            return True, 0
                        if msg.wParam == _UNDERSTAND_HOTKEY_ID:
                            self.understand_triggered.emit()
                            return True, 0
                        if msg.wParam == _REWRITE_HOTKEY_ID:
                            self.rewrite_triggered.emit()
                            return True, 0
                except (ValueError, TypeError, OSError):
                    pass
            return False, 0

    class _SelectionWorker(QThread):
        finished_text = Signal(str, str)  # (mode: "understand"|"rewrite", result_text)
        failed = Signal(str)

        def __init__(self, *, mode: str, text: str, llm_client: LLMClient, soul_text: str = "") -> None:
            super().__init__()
            self.mode = mode
            self.text = text
            self.llm_client = llm_client
            self.soul_text = soul_text

        def run(self) -> None:
            try:
                if self.mode == "rewrite":
                    sys_p, usr_p = build_rewrite_prompt(self.text)
                else:
                    sys_p, usr_p = build_understand_prompt(self.text, soul_text=self.soul_text)
                resp = self.llm_client.chat(usr_p, system_prompt=sys_p, max_tokens=768, temperature=0.2)
                if resp.content:
                    self.finished_text.emit(self.mode, resp.content.strip())
            except Exception as exc:
                self.failed.emit(f"{type(exc).__name__}: {exc}")

    class _ProactiveWorker(QThread):
        message_ready = Signal(object)  # ProactiveMessage

        def __init__(
            self,
            *,
            companion: ProactiveCompanion,
            signal: ProactiveSignal,
            llm_client: LLMClient,
            memory: MemoryStore,
        ) -> None:
            super().__init__()
            self.companion = companion
            self.signal = signal
            self.llm_client = llm_client
            self.memory = memory

        def run(self) -> None:
            try:
                msg = self.companion.generate_message(
                    self.signal,
                    llm_client=self.llm_client,
                    memory=self.memory,
                    capture_fn=capture_monitor if self.companion.allow_vision else None,
                )
                self.message_ready.emit(msg)
            except Exception as exc:
                _LOG.warning("ProactiveWorker failed: %s", exc)

    class _OrchestratorWorker(QThread):
        ack_ready = Signal(str)
        progress_ready = Signal(str)
        plan_ready = Signal(int)
        agent_status = Signal(int, str, str, str)
        confirm_requested = Signal(object)
        finished_ok = Signal(object)
        failed = Signal(str)

        def __init__(
            self,
            *,
            prompt: str,
            monitor_index: int | None,
            agent_mode: bool,
            settings,
            llm_client: LLMClient,
            memory: MemoryStore,
            permissions: PermissionManager,
            mcp_client: LazyMCPClient,
            cancel_event: threading.Event,
            attached_files: list[str] | None = None,
        ) -> None:
            super().__init__()
            self.prompt = prompt
            self.monitor_index = monitor_index
            self.agent_mode = agent_mode
            self.settings = settings
            self.llm_client = llm_client
            self.memory = memory
            self.permissions = permissions
            self.mcp_client = mcp_client
            self.cancel_event = cancel_event
            self.attached_files = list(attached_files) if attached_files else []
            self._confirm_lock = threading.Lock()
            self._confirm_event = threading.Event()
            self._confirm_result = False

        def resolve_confirmation(self, approved: bool) -> None:
            self._confirm_result = bool(approved)
            self._confirm_event.set()

        def _ask_confirmation(self, preview) -> bool:
            # Serialize confirmation cards cleanly if parallel sub-agents both need approval
            with self._confirm_lock:
                if self.cancel_event.is_set():
                    return False
                self._confirm_event.clear()
                self._confirm_result = False
                self.confirm_requested.emit(preview)
                while not self._confirm_event.is_set():
                    if self.cancel_event.is_set():
                        return False
                    self._confirm_event.wait(timeout=0.05)
                return self._confirm_result and (not self.cancel_event.is_set())

        def run(self) -> None:
            try:
                ctx = SubAgentContext(
                    settings=self.settings,
                    llm_client=self.llm_client,
                    memory=self.memory,
                    permissions=self.permissions,
                    mcp_client=self.mcp_client,
                    confirm_callback=self._ask_confirmation,
                    on_progress=lambda text: self.progress_ready.emit(text),
                )
                orch = Orchestrator(
                    ctx,
                    max_workers=3,
                    cancel_event=self.cancel_event,
                    on_ack=lambda ack: self.ack_ready.emit(ack),
                    on_plan=lambda tasks: self.plan_ready.emit(len(tasks)),
                    on_agent_status=lambda i, ag, st, note: self.agent_status.emit(i, ag, st, note),
                )
                res = orch.run(
                    self.prompt,
                    monitor_index=self.monitor_index,
                    agent_mode=self.agent_mode,
                    attached_files=self.attached_files,
                )
                self.finished_ok.emit(res)
            except Exception as exc:
                self.failed.emit(f"{type(exc).__name__}: {exc}")

    dpi_mode = _STARTUP_DPI_MODE
    instance_guard = SingleInstanceGuard()
    if not instance_guard.acquire():
        print("MerlinDesk sudah berjalan di background (Single-Instance Mutex aktif).")
        return 0

    settings = load_settings()
    memory = MemoryStore(settings.memory_db_path, settings.memory_md_path)
    auto_allow_enabled = bool(memory.get_state("auto_allow_actions", settings.auto_allow_actions))
    permissions = PermissionManager(
        enable_gui_actions=settings.enable_gui_actions,
        require_action_confirm=settings.require_action_confirm,
        auto_allow_actions=auto_allow_enabled,
    )
    mcp_client = LazyMCPClient(settings.mcp_config_path, audit_store=memory)
    llm_client = LLMClient(settings, audit_store=memory)

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    hotkeys = _GlobalHotkeys(settings.kill_switch_hotkey, "Ctrl+Alt+R")
    ks_ok, restart_ok = hotkeys.register()
    if ks_ok or restart_ok:
        app.installNativeEventFilter(hotkeys)

    host_mon = int(memory.get_state("notch_monitor_index", 1) or 1)
    watcher_enabled = bool(memory.get_state("activity_watcher_enabled", settings.enable_activity_watcher))
    watcher = ActivityWatcher(
        memory,
        poll_seconds=settings.activity_poll_seconds,
        enabled=watcher_enabled,
        retention_days=settings.activity_retention_days,
    )
    if watcher_enabled:
        watcher.start()

    clipboard_enabled = bool(memory.get_state("clipboard_watcher_enabled", True))
    clipboard_watcher = ClipboardWatcher(enabled=clipboard_enabled)
    clipboard_watcher.start()

    focus_guard_enabled = bool(memory.get_state("focus_guard_enabled", True))
    focus_guard = FocusGuard(
        enabled=focus_guard_enabled,
        break_minutes=settings.focus_break_minutes,
        idle_reset_minutes=settings.focus_idle_reset_minutes,
        cooldown_minutes=settings.focus_cooldown_minutes,
    )

    proactive_enabled = bool(memory.get_state("proactive_enabled", settings.enable_proactive_companion))
    companion = ProactiveCompanion(
        enabled=proactive_enabled,
        cooldown_minutes=settings.proactive_cooldown_minutes,
        allow_vision=settings.proactive_allow_vision,
    )

    autostart_enabled = is_autostart_enabled()
    notch = DynamicNotch(
        host_monitor_index=host_mon,
        watcher_enabled=watcher_enabled,
        clipboard_enabled=clipboard_enabled,
        focus_guard_enabled=focus_guard_enabled,
        proactive_enabled=proactive_enabled,
        autostart_enabled=autostart_enabled,
    )
    from src.ui.audit_viewer import AuditTrailViewer

    bubble = SpeechBubble()
    audit_viewer = AuditTrailViewer(memory)
    # Lazy-loaded SettingsWindow: only instantiated when user opens it!
    settings_win_holder: dict[str, object | None] = {"win": None}

    cancel_event = threading.Event()
    active_worker: dict[str, _OrchestratorWorker | None] = {"w": None}
    sel_worker: dict[str, _SelectionWorker | None] = {"w": None}
    proactive_worker: dict[str, _ProactiveWorker | None] = {"w": None}
    running_agents: set[int] = set()
    pending_clip_error: dict[str, str | None] = {"summary": None, "full": None}
    pending_nudge: dict[str, str | None] = {"text": None}
    pending_rewrite: dict[str, str] = {"text": ""}
    pending_reminder_id: dict[str, int | None] = {"id": None}
    pending_suggested_prompt: dict[str, str] = {"text": ""}
    pomodoro_state: dict[str, int] = {"total": 0, "remaining": 0}
    tray_icon: QSystemTrayIcon | None = None
    tray_watcher_act: QAction | None = None
    tray_clipboard_act: QAction | None = None
    tray_focus_act: QAction | None = None
    tray_proactive_act: QAction | None = None
    tray_autostart_act: QAction | None = None
    shutdown_done = False

    from PySide6.QtCore import QTimer

    pomodoro_timer = QTimer(app)
    pomodoro_timer.setInterval(1000)

    def _on_pomodoro_tick() -> None:
        pomodoro_state["remaining"] = max(0, pomodoro_state["remaining"] - 1)
        total = max(1, pomodoro_state["total"])
        rem = pomodoro_state["remaining"]
        if rem <= 0:
            pomodoro_timer.stop()
            notch.set_timer_progress(None)
            try:
                import winsound

                winsound.MessageBeep(winsound.MB_ICONASTERISK)
            except Exception:
                pass
            bubble.show_final("Timer selesai, Bos.")
        else:
            notch.set_timer_progress(rem / float(total))

    pomodoro_timer.timeout.connect(_on_pomodoro_tick)

    def _on_submit(prompt: str) -> None:
        if active_worker["w"] is not None and active_worker["w"].isRunning():
            return

        # Fast-path UI timer / Pomodoro commands (0 tokens, instant rim arc)
        sys_cmd = parse_system_command(prompt)
        if sys_cmd is not None:
            s_act, s_args = sys_cmd
            if s_act == "timer_start":
                secs = int(s_args["seconds"])
                pomodoro_state["total"] = secs
                pomodoro_state["remaining"] = secs
                notch.set_timer_progress(1.0)
                pomodoro_timer.start()
                bubble.show_final(f"Timer {s_args['label']} dimulai.")
                return
            if s_act == "timer_stop":
                pomodoro_timer.stop()
                notch.set_timer_progress(None)
                bubble.show_final("Timer dihentikan.")
                return

        if not settings.is_api_key_configured:
            bubble.show_final("Waduh Bos, LLM_API_KEY belum diisi di .env!", is_error=True)
            notch.set_state("error")
            return

        # Clear any stale proactive offer once user submits
        pending_clip_error["summary"] = None
        pending_clip_error["full"] = None
        companion.note_user_prompt()

        # Auto-detect target monitor from prompt, active window, or cursor (no manual dropdown!)
        from PySide6.QtGui import QCursor

        cur = QCursor.pos()
        mon_idx = detect_target_monitor(prompt, cursor_pos=(cur.x(), cur.y()))
        cancel_event.clear()
        running_agents.clear()
        notch.set_busy(True, active_tasks=0)

        worker = _OrchestratorWorker(
            prompt=prompt,
            monitor_index=mon_idx,
            agent_mode=True,
            settings=settings,
            llm_client=llm_client,
            memory=memory,
            permissions=permissions,
            mcp_client=mcp_client,
            cancel_event=cancel_event,
            attached_files=notch.attached_files,
        )

        def _on_ack(ack_text: str) -> None:
            if ack_text and ack_text.strip():
                bubble.show_ack(ack_text.strip(), monitor_index=notch.host_monitor_index, notch_height=notch.height())

        def _on_plan(count: int) -> None:
            notch.set_active_task_count(count)

        def _on_agent_status(idx: int, ag: str, st: str, note: str) -> None:
            if st == "running":
                running_agents.add(idx)
            else:
                running_agents.discard(idx)
            notch.set_active_task_count(len(running_agents))
            if bubble.isVisible():
                bubble.update_agent_status(idx, ag, st, note)

        def _on_done(res: OrchestratorResult) -> None:
            running_agents.clear()
            notch.set_busy(False, active_tasks=0)
            if res.cancelled:
                notch.set_state("error", auto_reset_error_ms=2200)
            final_msg = (res.final_text or "").strip() or "Maaf Bos, belum ada respons dari Merlin — coba ulangi ya."
            bubble.show_final(final_msg, elapsed_sec=res.elapsed_sec, is_error=res.cancelled or not res.final_text.strip())

        def _on_fail(err: str) -> None:
            running_agents.clear()
            notch.set_busy(False, active_tasks=0)
            notch.set_state("error", auto_reset_error_ms=3000)
            bubble.show_final(f"Waduh Bos, ada error: {err}", is_error=True)

        def _on_finished() -> None:
            w = active_worker["w"]
            active_worker["w"] = None
            if w is not None:
                w.deleteLater()

        def _on_progress(text: str) -> None:
            if text and text.strip():
                bubble.show_progress(
                    text.strip(),
                    monitor_index=notch.host_monitor_index,
                    notch_height=notch.height(),
                )

        worker.ack_ready.connect(_on_ack)
        worker.progress_ready.connect(_on_progress)
        worker.plan_ready.connect(_on_plan)
        worker.agent_status.connect(_on_agent_status)
        worker.confirm_requested.connect(bubble.show_confirmation)
        worker.finished_ok.connect(_on_done)
        worker.failed.connect(_on_fail)
        worker.finished.connect(_on_finished)

        active_worker["w"] = worker
        worker.start()

    def _on_confirm_resolved(approved: bool) -> None:
        w = active_worker["w"]
        if w is not None:
            w.resolve_confirmation(approved)

    def _stop_all(reason: str = "Tugas dihentikan Bos.") -> None:
        cancel_event.set()
        bubble.hide_confirmation()
        w = active_worker["w"]
        if w is not None:
            w.resolve_confirmation(False)
            if w.isRunning():
                notch.set_state("error", auto_reset_error_ms=2200)
                bubble.show_final(reason, is_error=True)

    def _on_watcher_toggled(enabled: bool) -> None:
        watcher.set_enabled(enabled)
        memory.set_state("activity_watcher_enabled", bool(enabled))
        notch.set_watcher_enabled(bool(enabled))
        if tray_watcher_act is not None:
            tray_watcher_act.blockSignals(True)
            tray_watcher_act.setChecked(bool(enabled))
            tray_watcher_act.blockSignals(False)

    def _on_clipboard_toggled(enabled: bool) -> None:
        clipboard_watcher.set_enabled(enabled)
        memory.set_state("clipboard_watcher_enabled", bool(enabled))
        notch.set_clipboard_enabled(bool(enabled))
        if tray_clipboard_act is not None:
            tray_clipboard_act.blockSignals(True)
            tray_clipboard_act.setChecked(bool(enabled))
            tray_clipboard_act.blockSignals(False)
        if not enabled:
            pending_clip_error["summary"] = None
            pending_clip_error["full"] = None

    def _on_clipboard_error(summary: str, full_text: str) -> None:
        # Polite proactive pulse only — NEVER auto-popup or auto-send clipboard to LLM!
        pending_clip_error["summary"] = summary
        pending_clip_error["full"] = full_text
        if active_worker["w"] is None:
            notch.set_state("proactive")

    def _on_notch_hovered() -> None:
        summary = pending_clip_error.get("summary")
        if summary and active_worker["w"] is None and not bubble.isVisible():
            bubble.show_proactive_offer(
                summary,
                monitor_index=notch.host_monitor_index,
                notch_height=notch.height(),
            )
            return
        nudge = pending_nudge.get("text")
        if nudge and active_worker["w"] is None and not bubble.isVisible():
            pending_nudge["text"] = None
            bubble.show_final(nudge)

    def _on_focus_guard_toggled(enabled: bool) -> None:
        focus_guard.set_enabled(enabled)
        memory.set_state("focus_guard_enabled", bool(enabled))
        notch.set_focus_guard_enabled(bool(enabled))
        if tray_focus_act is not None:
            tray_focus_act.blockSignals(True)
            tray_focus_act.setChecked(bool(enabled))
            tray_focus_act.blockSignals(False)
        if not enabled:
            pending_nudge["text"] = None

    def _run_selection_action(mode: str) -> None:
        if sel_worker["w"] is not None and sel_worker["w"].isRunning():
            return
        if not settings.is_api_key_configured:
            return
        text, blocked = capture_selected_text()
        if blocked:
            notch.set_state("error", auto_reset_error_ms=2000)
            bubble.show_final("Teks berisi kredensial/secret — tidak dikirim ke API.", is_error=True)
            return
        if not text:
            # Silent ignore when nothing is selected
            return

        notch.set_busy(True, active_tasks=1)
        w = _SelectionWorker(
            mode=mode,
            text=text,
            llm_client=llm_client,
            soul_text=memory.load_soul(max_chars=500),
        )

        def _on_sel_ok(res_mode: str, result: str) -> None:
            notch.set_busy(False, active_tasks=0)
            if res_mode == "rewrite":
                pending_rewrite["text"] = result
                bubble.show_action_message(
                    result,
                    [("Salin", "rewrite_copy", True), ("Ganti", "rewrite_replace", False)],
                    monitor_index=notch.host_monitor_index,
                    notch_height=notch.height(),
                    auto_hide=False,
                )
            else:
                bubble.show_final(result)

        def _on_sel_fail(err: str) -> None:
            notch.set_busy(False, active_tasks=0)
            notch.set_state("error", auto_reset_error_ms=2200)
            bubble.show_final(f"Gagal memproses teks: {err}", is_error=True)

        def _on_sel_done() -> None:
            old = sel_worker["w"]
            sel_worker["w"] = None
            if old is not None:
                old.deleteLater()

        w.finished_text.connect(_on_sel_ok)
        w.failed.connect(_on_sel_fail)
        w.finished.connect(_on_sel_done)
        sel_worker["w"] = w
        w.start()

    def _on_quick_action(key: str) -> None:
        if key == "rewrite_copy" and pending_rewrite["text"]:
            try:
                import pyperclip

                pyperclip.copy(pending_rewrite["text"])
                bubble.show_final("Disalin ke clipboard.")
            except Exception:
                pass
            pending_rewrite["text"] = ""
        elif key == "rewrite_replace" and pending_rewrite["text"]:
            txt = pending_rewrite["text"]
            pending_rewrite["text"] = ""
            bubble.dismiss()
            QTimer.singleShot(80, lambda: replace_selected_text(txt))
        elif key == "rem_done" and pending_reminder_id["id"] is not None:
            mark_reminder_done(memory, pending_reminder_id["id"])
            pending_reminder_id["id"] = None
            bubble.show_final("Pengingat ditandai selesai.")
        elif key == "rem_snooze" and pending_reminder_id["id"] is not None:
            snooze_reminder(memory, pending_reminder_id["id"], minutes=15)
            pending_reminder_id["id"] = None
            bubble.show_final("Pengingat ditunda 15 menit.")
        elif key == "worklog_save":
            p = save_daily_worklog(memory)
            bubble.show_final(f"Worklog disimpan: {p.name}")
        elif key == "proactive_help" and pending_suggested_prompt["text"]:
            sug = pending_suggested_prompt["text"]
            pending_suggested_prompt["text"] = ""
            _on_submit(sug)

    def _on_proactive_toggled(enabled: bool) -> None:
        companion.set_enabled(enabled)
        memory.set_state("proactive_enabled", bool(enabled))
        notch.set_proactive_enabled(bool(enabled))
        if tray_proactive_act is not None:
            tray_proactive_act.blockSignals(True)
            tray_proactive_act.setChecked(bool(enabled))
            tray_proactive_act.blockSignals(False)

    def _trigger_proactive_check(*, force: bool = False) -> None:
        if not settings.is_api_key_configured:
            return
        if active_worker["w"] is not None or sel_worker["w"] is not None or proactive_worker["w"] is not None:
            return
        if not force and (not companion.enabled or bubble.isVisible()):
            return

        win = get_active_window_info()
        if win is None:
            return
        title = win.title.strip()
        if not title or title in {"MerlinDesk Poni", "MerlinDesk Bubble"}:
            return
        app_name = win.class_name
        if win.pid > 0:
            try:
                app_name = psutil.Process(win.pid).name() or app_name
            except Exception:
                pass
        idle_sec = get_windows_idle_seconds()
        recent = memory.get_recent_activity(limit=10)
        sig = companion.evaluate_tier1(
            app_name=app_name,
            window_title=title,
            idle_seconds=idle_sec,
            recent_activity=recent,
            force=force,
        )
        if sig is None:
            if force:
                bubble.show_final("Jendela ini lagi mode tenang/sensitif, Bos — Merlin diam dulu.", auto_hide_ms=5000)
            return

        pw = _ProactiveWorker(
            companion=companion,
            signal=sig,
            llm_client=llm_client,
            memory=memory,
        )

        def _on_pm_ready(msg: ProactiveMessage) -> None:
            if not msg.should_speak or not msg.message:
                if force:
                    bubble.show_final("Belum ada yang perlu disapa dari jendela ini, Bos.", auto_hide_ms=5000)
                return
            if active_worker["w"] is None:
                notch.set_state("proactive")
            if msg.suggested_prompt:
                pending_suggested_prompt["text"] = msg.suggested_prompt
                bubble.show_action_message(
                    msg.message,
                    [("Bantu", "proactive_help", True)],
                    monitor_index=notch.host_monitor_index,
                    notch_height=notch.height(),
                    auto_hide=True,
                    auto_hide_ms=10000,
                )
            else:
                bubble.show_final(msg.message, auto_hide_ms=10000)

        def _on_pm_done() -> None:
            old = proactive_worker["w"]
            proactive_worker["w"] = None
            if old is not None:
                old.deleteLater()

        pw.message_ready.connect(_on_pm_ready)
        pw.finished.connect(_on_pm_done)
        proactive_worker["w"] = pw
        pw.start()

    proactive_timer = QTimer(app)
    proactive_timer.setInterval(max(15000, settings.proactive_check_interval_sec * 1000))
    proactive_timer.timeout.connect(lambda: _trigger_proactive_check(force=False))
    proactive_timer.start()

    # Periodic lightweight 30s checks: FocusGuard & Smart Reminders (0% CPU)
    bg_check_timer = QTimer(app)
    bg_check_timer.setInterval(30000)

    def _on_bg_check() -> None:
        # 1. Check due reminders
        if pending_reminder_id["id"] is None:
            due = get_due_reminders(memory)
            if due:
                r = due[0]
                pending_reminder_id["id"] = r.id
                if active_worker["w"] is None:
                    notch.set_state("proactive")
                bubble.show_action_message(
                    f"Pengingat: {r.text}",
                    [("Selesai", "rem_done", True), ("Tunda 15m", "rem_snooze", False)],
                    monitor_index=notch.host_monitor_index,
                    notch_height=notch.height(),
                    auto_hide=False,
                )
                return

        # 2. Check polite Focus & Eye-Care nudge
        if focus_guard.enabled and pending_nudge["text"] is None:
            switches = count_recent_window_switches(memory, minutes=5)
            nudge = focus_guard.check(recent_switches_5m=switches)
            if nudge:
                pending_nudge["text"] = nudge
                if active_worker["w"] is None:
                    notch.set_state("proactive")

    bg_check_timer.timeout.connect(_on_bg_check)
    bg_check_timer.start()

    def _on_proactive_accepted() -> None:
        full_err = pending_clip_error.get("full") or ""
        pending_clip_error["summary"] = None
        pending_clip_error["full"] = None
        if full_err:
            _on_submit(f"Jelaskan penyebab dan solusi singkat error ini:\n{full_err}")

    def _on_proactive_dismissed() -> None:
        pending_clip_error["summary"] = None
        pending_clip_error["full"] = None
        if active_worker["w"] is None:
            notch.set_state("listening" if notch.expanded else "idle")

    def _on_files_dropped(paths: list[str]) -> None:
        names = ", ".join(os.path.basename(p) for p in paths[:3])
        memory.add_interaction("system", f"[ATTACH] {names}", model="local")

    def _on_autostart_toggled(enabled: bool) -> None:
        ok, msg = set_autostart_enabled(enabled)
        actual = is_autostart_enabled() if ok else (not enabled)
        notch.set_autostart_enabled(actual)
        if tray_autostart_act is not None:
            tray_autostart_act.blockSignals(True)
            tray_autostart_act.setChecked(actual)
            tray_autostart_act.blockSignals(False)
        bubble.show_final(msg, is_error=not ok)

    def _on_notch_monitor_changed(mon_idx: int) -> None:
        memory.set_state("notch_monitor_index", int(mon_idx))
        if bubble.isVisible():
            bubble.reposition(mon_idx, notch.height())

    def _on_open_memory() -> None:
        if not settings.memory_md_path.exists():
            memory.append_memory_note("MerlinDesk initialized.", section="Environment Notes")
        try:
            os.startfile(str(settings.memory_md_path))
        except OSError:
            pass

    def _on_open_soul() -> None:
        if not memory.soul_path.exists():
            memory.soul_path.write_text("# MerlinDesk SOUL\n\nPanggil user 'Bos'. Jawab ringkas 1-2 kalimat.\n", encoding="utf-8")
        try:
            os.startfile(str(memory.soul_path))
        except OSError:
            pass

    def _on_open_audit() -> None:
        audit_viewer.show()
        audit_viewer.raise_()
        audit_viewer.activateWindow()
        audit_viewer.refresh()

    def _on_auto_allow_toggled(enabled: bool) -> None:
        permissions.set_auto_allow(enabled)
        memory.set_state("auto_allow_actions", bool(enabled))

    def _on_api_saved(updates: dict[str, str]) -> None:
        nonlocal settings, llm_client
        settings = load_settings()
        llm_client = LLMClient(settings, audit_store=memory)

    def _on_security_saved(updates: dict[str, str]) -> None:
        nonlocal settings
        settings = load_settings()
        permissions.enable_gui_actions = settings.enable_gui_actions
        companion.allow_vision = settings.proactive_allow_vision

    def _get_settings_state() -> dict[str, object]:
        return {
            "host_monitor_index": notch.host_monitor_index,
            "auto_allow_actions": permissions.auto_allow_actions,
            "autostart_enabled": is_autostart_enabled(),
            "enable_startup_brief": settings.enable_startup_brief,
            "watcher_enabled": watcher.enabled,
            "clipboard_enabled": clipboard_watcher.enabled,
            "focus_guard_enabled": focus_guard.enabled,
            "proactive_enabled": companion.enabled,
            "activity_poll_seconds": settings.activity_poll_seconds,
            "focus_break_minutes": settings.focus_break_minutes,
            "proactive_check_interval_sec": settings.proactive_check_interval_sec,
            "proactive_cooldown_minutes": settings.proactive_cooldown_minutes,
            "llm_base_url": settings.llm_base_url,
            "llm_model": settings.llm_model,
            "llm_api_key": settings.llm_api_key,
            "reasoning_effort": settings.reasoning_effort,
            "max_agent_steps": settings.max_agent_steps,
            "enable_gui_actions": permissions.enable_gui_actions,
            "proactive_allow_vision": companion.allow_vision,
        }

    def _on_open_settings() -> None:
        win = settings_win_holder["win"]
        if win is None:
            from src.ui.settings_window import SettingsWindow

            win = SettingsWindow(
                settings=settings,
                memory=memory,
                on_toggle_monitor=notch.move_to_monitor,
                on_toggle_auto_allow=_on_auto_allow_toggled,
                on_toggle_autostart=_on_autostart_toggled,
                on_toggle_watcher=_on_watcher_toggled,
                on_toggle_clipboard=_on_clipboard_toggled,
                on_toggle_focus_guard=_on_focus_guard_toggled,
                on_toggle_proactive=_on_proactive_toggled,
                on_api_saved=_on_api_saved,
                on_security_saved=_on_security_saved,
                state_getter=_get_settings_state,
            )
            settings_win_holder["win"] = win
        win.show()
        win.raise_()
        win.activateWindow()

    def _on_open_history() -> None:
        recent = memory.get_recent_activity(limit=6)
        if not recent:
            bubble.show_final("Belum ada log aktivitas tercatat.", is_error=False)
            return
        lines = [f"• [{e.created_at[11:16]}] M{e.monitor_index} {e.app_name}: {e.window_title[:42]}" for e in recent]
        bubble.show_final("\n".join(lines), is_error=False)

    def _graceful_shutdown() -> None:
        nonlocal shutdown_done
        if shutdown_done:
            return
        shutdown_done = True
        _stop_all("Menutup MerlinDesk...")
        w = active_worker["w"]
        if w is not None and w.isRunning():
            w.wait(1500)
        for aux_holder in (sel_worker, proactive_worker):
            aw = aux_holder["w"]
            if aw is not None and aw.isRunning():
                aw.wait(1200)
        proactive_timer.stop()
        bg_check_timer.stop()
        pomodoro_timer.stop()
        clipboard_watcher.stop()
        watcher.stop(timeout=2.0)
        hotkeys.unregister()
        if tray_icon is not None:
            tray_icon.hide()
        if settings_win_holder["win"] is not None:
            settings_win_holder["win"].hide()
        audit_viewer.close()
        bubble.close()
        notch.close()
        instance_guard.release()

    def _request_quit() -> None:
        _graceful_shutdown()
        app.quit()

    def _request_restart() -> None:
        restart_app(
            shutdown_fn=_graceful_shutdown,
            release_mutex_fn=instance_guard.release,
            quit_fn=app.quit,
        )

    if QSystemTrayIcon.isSystemTrayAvailable():
        tray_icon = QSystemTrayIcon(_create_tray_icon(), app)
        tray_icon.setToolTip("MerlinDesk Poni")
        tray_menu = QMenu()
        settings_act = tray_menu.addAction("Pengaturan...")
        settings_act.triggered.connect(_on_open_settings)
        show_act = tray_menu.addAction("Buka / Tutup Poni")
        show_act.triggered.connect(lambda: notch.collapse() if notch.expanded else notch.expand())
        tray_watcher_act = QAction("Activity Watcher", tray_menu)
        tray_watcher_act.setCheckable(True)
        tray_watcher_act.setChecked(watcher_enabled)
        tray_watcher_act.toggled.connect(_on_watcher_toggled)
        tray_menu.addAction(tray_watcher_act)
        tray_clipboard_act = QAction("Clipboard Watcher", tray_menu)
        tray_clipboard_act.setCheckable(True)
        tray_clipboard_act.setChecked(clipboard_enabled)
        tray_clipboard_act.toggled.connect(_on_clipboard_toggled)
        tray_menu.addAction(tray_clipboard_act)
        tray_focus_act = QAction("Focus Guard", tray_menu)
        tray_focus_act.setCheckable(True)
        tray_focus_act.setChecked(focus_guard_enabled)
        tray_focus_act.toggled.connect(_on_focus_guard_toggled)
        tray_menu.addAction(tray_focus_act)
        tray_proactive_act = QAction("Proactive Companion", tray_menu)
        tray_proactive_act.setCheckable(True)
        tray_proactive_act.setChecked(proactive_enabled)
        tray_proactive_act.toggled.connect(_on_proactive_toggled)
        tray_menu.addAction(tray_proactive_act)
        tray_test_proact = tray_menu.addAction("Tes Sapaan Proaktif Sekarang")
        tray_test_proact.triggered.connect(lambda: _trigger_proactive_check(force=True))
        tray_autostart_act = QAction("Auto-Start Windows", tray_menu)
        tray_autostart_act.setCheckable(True)
        tray_autostart_act.setChecked(autostart_enabled)
        tray_autostart_act.toggled.connect(_on_autostart_toggled)
        tray_menu.addAction(tray_autostart_act)
        mem_act = tray_menu.addAction("Buka MEMORY.md")
        mem_act.triggered.connect(_on_open_memory)
        soul_act = tray_menu.addAction("Buka SOUL.md")
        soul_act.triggered.connect(_on_open_soul)
        audit_act = tray_menu.addAction("Audit Trail")
        audit_act.triggered.connect(_on_open_audit)
        hist_act = tray_menu.addAction("Buka Log / History")
        hist_act.triggered.connect(_on_open_history)
        tray_menu.addSeparator()
        restart_act = tray_menu.addAction("Restart MerlinDesk  (Ctrl+Alt+R)")
        restart_act.triggered.connect(_request_restart)
        quit_act = tray_menu.addAction("Keluar")
        quit_act.triggered.connect(_request_quit)
        tray_icon.setContextMenu(tray_menu)
        tray_icon.activated.connect(
            lambda reason: _on_open_settings()
            if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick)
            else None
        )
        tray_icon.show()

    app.aboutToQuit.connect(_graceful_shutdown)
    hotkeys.kill_triggered.connect(lambda: _stop_all(f"Kill-Switch {settings.kill_switch_hotkey} ditekan!"))
    hotkeys.restart_triggered.connect(_request_restart)
    hotkeys.understand_triggered.connect(lambda: _run_selection_action("understand"))
    hotkeys.rewrite_triggered.connect(lambda: _run_selection_action("rewrite"))
    bubble.confirmation_resolved.connect(_on_confirm_resolved)
    bubble.proactive_accepted.connect(_on_proactive_accepted)
    bubble.proactive_dismissed.connect(_on_proactive_dismissed)
    bubble.quick_action_clicked.connect(_on_quick_action)
    clipboard_watcher.error_detected.connect(_on_clipboard_error)

    notch.prompt_submitted.connect(_on_submit)
    notch.stop_requested.connect(lambda: _stop_all("Dihentikan lewat tombol Stop."))
    notch.notch_monitor_changed.connect(_on_notch_monitor_changed)
    notch.watcher_toggled.connect(_on_watcher_toggled)
    notch.clipboard_toggled.connect(_on_clipboard_toggled)
    notch.focus_guard_toggled.connect(_on_focus_guard_toggled)
    notch.proactive_toggled.connect(_on_proactive_toggled)
    notch.test_proactive_requested.connect(lambda: _trigger_proactive_check(force=True))
    notch.autostart_toggled.connect(_on_autostart_toggled)
    notch.files_dropped.connect(_on_files_dropped)
    notch.hovered.connect(_on_notch_hovered)
    notch.open_memory_requested.connect(_on_open_memory)
    notch.open_soul_requested.connect(_on_open_soul)
    notch.open_audit_requested.connect(_on_open_audit)
    notch.open_settings_requested.connect(_on_open_settings)
    notch.open_history_requested.connect(_on_open_history)
    notch.restart_requested.connect(_request_restart)
    notch.quit_requested.connect(_request_quit)
    notch.geometry_updated.connect(
        lambda mon_idx, h: bubble.reposition(mon_idx, h) if bubble.isVisible() else None
    )

    notch.show()
    if settings.enable_startup_brief:
        brief = build_context_resume(memory, max_items=2)
        if brief:
            QTimer.singleShot(900, lambda: bubble.show_final(brief))
    print(
        f"MerlinDesk Poni berjalan | DPI={dpi_mode} | "
        f"Monitor={host_mon} | "
        f"WDA={'ON' if notch.capture_excluded else 'OFF'} | "
        f"Watcher={'ON' if watcher_enabled else 'OFF'}({settings.activity_poll_seconds}s) | "
        f"KillSwitch={settings.kill_switch_hotkey}({'ON' if ks_ok else 'BUSY'}) | "
        f"Tray={'ON' if tray_icon else 'OFF'} | "
        f"RAM={_get_ram_mb():.1f} MB"
    )
    return app.exec()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="MerlinDesk Windows Desktop Assistant")
    parser.add_argument("--list-monitors", action="store_true", help="Daftar monitor, resolusi, offset, DPI.")
    parser.add_argument("--json", action="store_true", help="Output JSON (bersama --list-monitors).")
    parser.add_argument("--test-api", action="store_true", help="Uji koneksi /v1/models, teks, dan vision.")
    parser.add_argument("--test-tool-calling", action="store_true", help="Uji dukungan tool calling model aktif.")
    parser.add_argument("--verify-notch-exclude", action="store_true", help="Verifikasi WDA_EXCLUDEFROMCAPTURE pada Poni & Bubble + ukur RAM.")
    parser.add_argument("--verify-ram", action="store_true", help="Alias untuk --verify-notch-exclude.")
    parser.add_argument("--autostart-status", action="store_true", help="Cek status Auto-Start Windows (read-only).")
    parser.add_argument("--test-open-app", type=str, default=None, help="Dry-run resolver aplikasi multi-strategi (contoh: 'browser').")
    parser.add_argument("--monitor", type=int, default=1, help="Index monitor default (default: 1).")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.list_monitors:
        return cmd_list_monitors(as_json=args.json)
    if args.test_api:
        return cmd_test_api(monitor_index=args.monitor)
    if args.test_tool_calling:
        return cmd_test_tool_calling()
    if args.autostart_status:
        return cmd_autostart_status()
    if args.test_open_app:
        return cmd_test_open_app(args.test_open_app)
    if args.verify_notch_exclude or args.verify_ram:
        return cmd_verify_notch_exclude_and_ram()

    return run_gui()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
