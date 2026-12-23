"""Lightweight specialized sub-agents orchestrated in parallel by MerlinDesk."""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from src.actions.desktop import (
    ActionCancelledError,
    ActionPreview,
    DesktopExecutor,
    build_action_preview,
)
from src.config import Settings
from src.core.agent_loop import AgentLoop
from src.core.llm_client import LLMClient
from src.core.mcp_client import LazyMCPClient
from src.core.permissions import PermissionManager, PermissionTier
from src.memory.store import MemoryStore
from src.vision.screen import (
    MonitorInfo,
    capture_monitor,
    compress_image_to_base64,
    list_monitors,
)
from src.vision.ui_tree import element_center, find_best_ui_element, get_active_ui_elements

# Friendly Windows app aliases (Indonesian + English)
# NOTE: "browser" stays "browser" so DesktopExecutor detects the user's real default browser!
APP_ALIASES: dict[str, str] = {
    "web browser": "browser",
    "peramban": "browser",
    "browser": "browser",
    "chrome": "chrome",
    "google chrome": "chrome",
    "edge": "msedge",
    "microsoft edge": "msedge",
    "brave": "brave",
    "firefox": "firefox",
    "notepad": "notepad",
    "catatan": "notepad",
    "kalkulator": "calc",
    "calculator": "calc",
    "calc": "calc",
    "explorer": "explorer",
    "file explorer": "explorer",
    "terminal": "wt",
    "windows terminal": "wt",
    "powershell": "powershell",
    "cmd": "cmd",
    "paint": "mspaint",
    "vscode": "code",
    "vs code": "code",
    "code": "code",
    "spotify": "spotify",
    "word": "winword",
    "excel": "excel",
    "task manager": "taskmgr",
}


def resolve_app_target(raw_task: str) -> tuple[str, str]:
    """Return (friendly_display_name, executable_target) from a natural task string."""
    cleaned = raw_task.strip().lower()
    for prefix in ("buka kan", "bukakan", "buka", "open", "launch", "jalankan", "nyalakan", "segera"):
        cleaned = re.sub(rf"\b{prefix}\b", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .!?,")

    # Exact or substring alias lookup (prefer longer alias first)
    for alias in sorted(APP_ALIASES.keys(), key=len, reverse=True):
        if alias in cleaned:
            return alias.title(), APP_ALIASES[alias]

    # Fallback to first token if user named an exe/app directly
    token = cleaned.split()[0] if cleaned else ""
    return token.title() or "Aplikasi", token


@dataclass(frozen=True)
class SubAgentTask:
    agent: str  # "app" | "vision" | "memory" | "gui" | "mcp"
    task: str
    monitor: int | None = 1
    args: dict[str, Any] = field(default_factory=dict)
    depends_on: tuple[int, ...] = ()


_TYPE_INTO_APP_RE = re.compile(
    r"^\s*(?:tolong\s+|merlin\s+)?(?:ketikkan|ketik|tuliskan|tulis|type|write)\s+"
    r"(?:kata\s+|teks\s+|perintah\s+)?(.+?)\s+(?:di|ke|pada|in|into)\s+"
    r"([a-zA-Z0-9 ._-]{2,28}?)"
    r"(?:\s+(?:lalu|terus|dan|,)\s*(?:tekan\s+)?enter|\s+dan\s+jalankan)?\s*[.!?]*$",
    re.I,
)
_ENTER_TAIL_RE = re.compile(r"(?:lalu|terus|dan|,)\s*(?:tekan\s+)?enter|\bdan\s+jalankan\b", re.I)
_CLICK_ELEMENT_RE = re.compile(
    r"^\s*(?:tolong\s+|merlin\s+)?(?:klik|click|tekan|pencet)\s+(?:tombol\s+|button\s+|tab\s+|menu\s+|link\s+)?(.{2,45}?)\s*[.!?]*$",
    re.I,
)


def parse_click_element_query(raw_task: str) -> str | None:
    """Extract a named UI element label for UIA-tree-first lookup."""
    raw = (raw_task or "").strip()
    if not raw:
        return None
    m = _CLICK_ELEMENT_RE.match(raw)
    if not m:
        return None
    label = m.group(1).strip().strip('"\'“”`')
    if not label or re.search(r"\b(?:di|pada|koordinat)\b", label, re.I):
        return None
    return label


def parse_type_into_app_command(raw_task: str) -> tuple[str, str, bool] | None:
    """Parse 'ketikkan hello di PowerShell (lalu enter)' -> (app_name, text_to_type, press_enter)."""
    raw = (raw_task or "").strip()
    if not raw:
        return None
    press_enter = bool(_ENTER_TAIL_RE.search(raw))
    m = _TYPE_INTO_APP_RE.match(raw)
    if not m:
        return None
    text_part = m.group(1).strip().strip('"\'“”`')
    app_part = m.group(2).strip()
    if not text_part or not app_part:
        return None
    return app_part, text_part, press_enter


@dataclass(frozen=True)
class SubAgentResult:
    agent: str
    task: str
    ok: bool
    summary: str
    elapsed_sec: float = 0.0
    cancelled: bool = False


class SubAgentContext:
    """Shared dependencies & locks passed to all sub-agents."""

    def __init__(
        self,
        *,
        settings: Settings,
        llm_client: LLMClient,
        memory: MemoryStore,
        permissions: PermissionManager,
        executor: DesktopExecutor | None = None,
        mcp_client: LazyMCPClient | None = None,
        monitors_provider: Callable[[], list[MonitorInfo]] | None = None,
        capture_fn: Callable[[int], tuple[Any, MonitorInfo]] | None = None,
        confirm_callback: Callable[[ActionPreview], bool] | None = None,
        status_callback: Callable[[str, str], None] | None = None,
        on_progress: Callable[[str], None] | None = None,
        gui_lock: threading.Lock | None = None,
    ) -> None:
        self.settings = settings
        self.llm_client = llm_client
        self.memory = memory
        self.permissions = permissions
        self.monitors_provider = monitors_provider or (lambda: list_monitors(include_virtual=True))
        self.executor = executor or DesktopExecutor(monitors_provider=self.monitors_provider)
        self.mcp_client = mcp_client
        self.capture_fn = capture_fn or capture_monitor
        self.confirm_callback = confirm_callback
        self.status_callback = status_callback
        self.on_progress = on_progress
        # Single shared lock guarantees parallel sub-agents NEVER fight over mouse/keyboard!
        self.gui_lock = gui_lock or threading.Lock()

    def emit_progress(self, text: str) -> None:
        if self.on_progress and text.strip():
            self.on_progress(text.strip())


class AppSubAgent:
    """Opens local Windows applications safely via permissions + optional confirmation."""

    name = "app"

    def __init__(self, ctx: SubAgentContext) -> None:
        self.ctx = ctx

    def run(self, spec: SubAgentTask, cancel_event: threading.Event) -> SubAgentResult:
        t0 = time.perf_counter()
        if cancel_event.is_set():
            return SubAgentResult(self.name, spec.task, False, "Dibatalkan.", 0.0, cancelled=True)

        explicit = str(spec.args.get("target", "")).strip()
        if explicit:
            from src.actions.desktop import _display_name_for_exe

            exe_key = explicit if "." in explicit else f"{explicit}.exe"
            friendly_from_task, _ = resolve_app_target(spec.task)
            display = _display_name_for_exe(exe_key)
            if display.lower() == explicit.lower() and friendly_from_task and friendly_from_task != "Aplikasi":
                display = friendly_from_task
            target = explicit
        else:
            display, target = resolve_app_target(spec.task)

        if not target:
            return SubAgentResult(
                self.name, spec.task, False, "Nama aplikasi tidak jelas.", time.perf_counter() - t0
            )

        decision = self.ctx.permissions.evaluate("open_app", {"target": target})
        if decision.tier == PermissionTier.BLOCKED or not decision.allowed:
            self.ctx.memory.record_audit("app", "open_app", target, "BLOCKED", "DENIED", decision.reason)
            return SubAgentResult(
                self.name, spec.task, False, f"Diblokir: {decision.reason}", time.perf_counter() - t0
            )

        if decision.needs_confirmation:
            preview = build_action_preview(
                "open_app", {"target": target}, monitors_provider=self.ctx.monitors_provider
            )
            if self.ctx.confirm_callback is None or not self.ctx.confirm_callback(preview):
                self.ctx.memory.record_audit("app", "open_app", target, "DENIED", "CANCELLED", "Ditolak user.")
                return SubAgentResult(
                    self.name,
                    spec.task,
                    False,
                    f"Membuka {display} dibatalkan Bos.",
                    time.perf_counter() - t0,
                    cancelled=cancel_event.is_set(),
                )
            audit_decision = "CONFIRMED"
        else:
            audit_decision = "ALLOWED"

        if cancel_event.is_set():
            return SubAgentResult(self.name, spec.task, False, "Dibatalkan.", time.perf_counter() - t0, cancelled=True)

        try:
            self.ctx.emit_progress(f"Membuka {display}...")
            self.ctx.permissions.run_before_hooks("open_app", {"target": target})
            out = self.ctx.executor.open_app(target, cancel_event=cancel_event)
            self.ctx.permissions.run_after_hooks("open_app", {"target": target}, out)
            self.ctx.memory.record_audit("app", "open_app", target, audit_decision, "OK", out)
            self.ctx.memory.update_session_state(
                last_opened_app=display,
                last_focused_window=display,
                last_monitor=spec.monitor,
                last_action_result=out,
            )
            return SubAgentResult(
                self.name, spec.task, True, out, time.perf_counter() - t0
            )
        except ActionCancelledError:
            return SubAgentResult(self.name, spec.task, False, "Dibatalkan.", time.perf_counter() - t0, cancelled=True)
        except Exception as exc:
            self.ctx.memory.record_audit("app", "open_app", target, audit_decision, "ERROR", str(exc))
            return SubAgentResult(
                self.name,
                spec.task,
                False,
                f"Gagal membuka {display}: {type(exc).__name__}: {exc}",
                time.perf_counter() - t0,
            )


class VisionSubAgent:
    """Captures target monitor (1, 2, or 0) and analyzes it with the vision LLM."""

    name = "vision"

    def __init__(self, ctx: SubAgentContext) -> None:
        self.ctx = ctx

    def run(self, spec: SubAgentTask, cancel_event: threading.Event) -> SubAgentResult:
        t0 = time.perf_counter()
        if cancel_event.is_set():
            return SubAgentResult(self.name, spec.task, False, "Dibatalkan.", 0.0, cancelled=True)

        mon_idx = spec.monitor if spec.monitor is not None else 1
        try:
            img, mon_info = self.ctx.capture_fn(mon_idx)
            if cancel_event.is_set():
                return SubAgentResult(self.name, spec.task, False, "Dibatalkan.", time.perf_counter() - t0, cancelled=True)

            encoded = compress_image_to_base64(
                img,
                max_width=self.ctx.settings.max_image_width,
                quality=self.ctx.settings.image_quality,
                image_format=self.ctx.settings.image_format,
            )
            prompt = (
                f"{spec.task}\n"
                f"(Layar: Monitor {mon_info.index}, {mon_info.width}x{mon_info.height}. "
                f"Jawab ringkas 1-2 kalimat dalam Bahasa Indonesia.)"
            )
            res = self.ctx.llm_client.chat(
                prompt,
                encoded_image=encoded,
                system_prompt=self.ctx.memory.build_system_prompt(max_memory_chars=500),
                max_tokens=1536,
            )
            if cancel_event.is_set():
                return SubAgentResult(self.name, spec.task, False, "Dibatalkan.", time.perf_counter() - t0, cancelled=True)
            return SubAgentResult(
                self.name, spec.task, True, res.content or "Tidak ada teks balasan.", time.perf_counter() - t0
            )
        except Exception as exc:
            return SubAgentResult(
                self.name, spec.task, False, f"Gagal melihat layar: {type(exc).__name__}: {exc}", time.perf_counter() - t0
            )


class MemorySubAgent:
    """Queries SQLite FTS5 activity/history or saves facts to MEMORY.md."""

    name = "memory"

    def __init__(self, ctx: SubAgentContext) -> None:
        self.ctx = ctx

    def run(self, spec: SubAgentTask, cancel_event: threading.Event) -> SubAgentResult:
        t0 = time.perf_counter()
        if cancel_event.is_set():
            return SubAgentResult(self.name, spec.task, False, "Dibatalkan.", 0.0, cancelled=True)

        lower = spec.task.lower()
        # Check if task asks to save a fact into MEMORY.md
        if any(kw in lower for kw in ("ingat", "simpan", "catat", "remember", "save")):
            fact = str(spec.args.get("fact") or spec.task).strip()
            decision = self.ctx.permissions.evaluate("memory_save", {"fact": fact})
            if decision.tier == PermissionTier.BLOCKED or not decision.allowed:
                self.ctx.memory.record_audit("memory", "memory_save", "MEMORY.md", "BLOCKED", "DENIED", decision.reason)
                return SubAgentResult(
                    self.name, spec.task, False, f"Diblokir: {decision.reason}", time.perf_counter() - t0
                )
            if decision.needs_confirmation:
                preview = build_action_preview(
                    "memory_save", {"fact": fact}, monitors_provider=self.ctx.monitors_provider
                )
                if self.ctx.confirm_callback is None or not self.ctx.confirm_callback(preview):
                    self.ctx.memory.record_audit("memory", "memory_save", "MEMORY.md", "DENIED", "CANCELLED", fact)
                    return SubAgentResult(
                        self.name, spec.task, False, "Penyimpanan ke memori dibatalkan Bos.", time.perf_counter() - t0
                    )
                mem_dec = "CONFIRMED"
            else:
                mem_dec = "ALLOWED"
            saved = self.ctx.memory.memory_save(fact)
            msg = "Fakta tersimpan di MEMORY.md." if saved else "Fakta sudah ada di MEMORY.md."
            self.ctx.memory.record_audit("memory", "memory_save", "MEMORY.md", mem_dec, "OK", fact)
            return SubAgentResult(self.name, spec.task, True, msg, time.perf_counter() - t0)

        # Otherwise recall recent activity + FTS5 matches
        mon_filter = spec.args.get("monitor_index")
        if mon_filter is None:
            if "monitor 2" in lower or "layar 2" in lower:
                mon_filter = 2
            elif "monitor 1" in lower or "layar 1" in lower:
                mon_filter = 1

        acts = self.ctx.memory.get_recent_activity(limit=8, monitor_index=mon_filter)
        hits = self.ctx.memory.search(spec.task, limit=4)
        parts: list[str] = []
        if acts:
            act_lines = [
                f"[{e.created_at[11:16]}] M{e.monitor_index} {e.app_name}: {e.window_title}"
                for e in acts[:6]
            ]
            parts.append("Aktivitas terbaru:\n" + "\n".join(act_lines))
        if hits:
            hit_lines = [f"[{h.role}] {h.content[:100]}" for h in hits[:3]]
            parts.append("Riwayat cocok:\n" + "\n".join(hit_lines))
        if not parts:
            parts.append("Belum ada catatan aktivitas atau memori yang cocok.")
        return SubAgentResult(self.name, spec.task, True, "\n".join(parts), time.perf_counter() - t0)


class GuiSubAgent:
    """Runs bounded AgentLoop serialized by shared gui_lock to prevent cursor collisions."""

    name = "gui"

    def __init__(self, ctx: SubAgentContext) -> None:
        self.ctx = ctx

    def run(self, spec: SubAgentTask, cancel_event: threading.Event) -> SubAgentResult:
        t0 = time.perf_counter()
        if cancel_event.is_set():
            return SubAgentResult(self.name, spec.task, False, "Dibatalkan.", 0.0, cancelled=True)

        acquired = False
        while not acquired:
            if cancel_event.is_set():
                return SubAgentResult(self.name, spec.task, False, "Dibatalkan.", time.perf_counter() - t0, cancelled=True)
            acquired = self.ctx.gui_lock.acquire(timeout=0.05)

        try:
            # Direct action path for "ketikkan X di App" -> real focus_window + type_into_active!
            typed_cmd = None
            if spec.args.get("app") and spec.args.get("text"):
                typed_cmd = (
                    str(spec.args["app"]),
                    str(spec.args["text"]),
                    bool(spec.args.get("press_enter", False)),
                )
            else:
                typed_cmd = parse_type_into_app_command(spec.task)

            if typed_cmd is not None:
                app_name, text_to_type, press_enter = typed_cmd
                display_app, exe_target = resolve_app_target(app_name)
                if not display_app or display_app.lower() == "aplikasi":
                    display_app = app_name.title()

                decision = self.ctx.permissions.evaluate(
                    "type_into_active",
                    {"app": display_app, "text": text_to_type, "press_enter": press_enter},
                )
                if decision.tier == PermissionTier.BLOCKED or not decision.allowed:
                    self.ctx.memory.record_audit("gui", "type_into_active", display_app, "BLOCKED", "DENIED", decision.reason)
                    return SubAgentResult(
                        self.name, spec.task, False, f"Diblokir: {decision.reason}", time.perf_counter() - t0
                    )
                if decision.needs_confirmation:
                    preview = build_action_preview(
                        "type_into_active",
                        {"app": display_app, "text": text_to_type, "press_enter": press_enter},
                        monitors_provider=self.ctx.monitors_provider,
                    )
                    if self.ctx.confirm_callback is None or not self.ctx.confirm_callback(preview):
                        self.ctx.memory.record_audit("gui", "type_into_active", display_app, "DENIED", "CANCELLED", text_to_type)
                        return SubAgentResult(
                            self.name,
                            spec.task,
                            False,
                            f"Pengetikan di {display_app} dibatalkan.",
                            time.perf_counter() - t0,
                            cancelled=cancel_event.is_set(),
                        )
                    gui_dec = "CONFIRMED"
                else:
                    gui_dec = "ALLOWED"

                # Step 1: Real focus_window (+ 1x retry + auto-open app if not open yet)
                self.ctx.emit_progress(f"Fokus ke {display_app}...")
                focused, focus_msg = self.ctx.executor.focus_window(
                    app_name, cancel_event=cancel_event
                )
                if not focused and exe_target:
                    self.ctx.emit_progress(f"Membuka {display_app}...")
                    self.ctx.executor.open_app(exe_target, cancel_event=cancel_event)
                    time.sleep(0.55)
                    self.ctx.emit_progress(f"Fokus ke {display_app}...")
                    focused, focus_msg = self.ctx.executor.focus_window(
                        app_name, cancel_event=cancel_event
                    )
                if not focused:
                    # 1x final focus retry before failing
                    self.ctx.emit_progress(f"Ulang fokus ke {display_app}...")
                    time.sleep(0.18)
                    focused, focus_msg = self.ctx.executor.focus_window(
                        app_name, cancel_event=cancel_event
                    )
                if not focused:
                    self.ctx.memory.record_audit(
                        "gui", "focus_window", display_app, gui_dec, "ERROR", focus_msg
                    )
                    return SubAgentResult(
                        self.name,
                        spec.task,
                        False,
                        f"Tidak bisa fokus ke {display_app} ({focus_msg}).",
                        time.perf_counter() - t0,
                    )

                # Step 2: Real type_into_active with strict target_hwnd check & 1x refocus fallback
                self.ctx.emit_progress(f"Mengetik di {display_app}...")
                self.ctx.permissions.run_before_hooks("type_into_active", {"app": display_app, "text": text_to_type})
                raw_hwnd = getattr(self.ctx.executor, "last_focused_hwnd", None)
                target_hwnd = raw_hwnd if isinstance(raw_hwnd, int) else None
                try:
                    out = self.ctx.executor.type_into_active(
                        text_to_type,
                        press_enter=press_enter,
                        target_hwnd=target_hwnd,
                        refocus_fn=lambda: bool(self.ctx.executor.focus_window(app_name, cancel_event=cancel_event)[0]),
                        cancel_event=cancel_event,
                    )
                except TypeError:
                    # Backwards compatibility for simple mock executors in unit tests
                    out = self.ctx.executor.type_into_active(
                        text_to_type,
                        press_enter=press_enter,
                        cancel_event=cancel_event,
                    )
                except Exception as exc:
                    err_msg = f"Gagal mengetik di {display_app}: {exc}"
                    self.ctx.memory.record_audit("gui", "type_into_active", display_app, gui_dec, "ERROR", str(exc))
                    return SubAgentResult(
                        self.name,
                        spec.task,
                        False,
                        err_msg,
                        time.perf_counter() - t0,
                    )
                self.ctx.permissions.run_after_hooks("type_into_active", {"app": display_app, "text": text_to_type}, out)
                self.ctx.memory.record_audit("gui", "type_into_active", display_app, gui_dec, "OK", text_to_type)
                self.ctx.memory.update_session_state(
                    last_focused_window=focus_msg or display_app,
                    last_opened_app=display_app,
                    last_monitor=spec.monitor,
                    last_action_result=out,
                )
                enter_note = " dan ditekan Enter" if press_enter else ""
                return SubAgentResult(
                    self.name,
                    spec.task,
                    True,
                    f"Beress Bos, sudah Merlin ketik di {display_app}{enter_note}.",
                    time.perf_counter() - t0,
                )

            # Accessibility-Tree-First: try UIA lookup before expensive vision screenshot fallback!
            element_query = str(spec.args.get("element") or "").strip() or parse_click_element_query(spec.task)
            if element_query:
                self.ctx.emit_progress(f"Mencari '{element_query}' di UI tree...")
                ui_elements = get_active_ui_elements(max_nodes=120, timeout_sec=0.40)
                hit = find_best_ui_element(ui_elements, element_query)
                if hit is not None:
                    ax, ay = element_center(hit)
                    decision = self.ctx.permissions.evaluate(
                        "click_at", {"element": hit.name, "abs_x": ax, "abs_y": ay}
                    )
                    if decision.tier == PermissionTier.BLOCKED or not decision.allowed:
                        self.ctx.memory.record_audit("gui", "uia_click", hit.name, "BLOCKED", "DENIED", decision.reason)
                        return SubAgentResult(
                            self.name, spec.task, False, f"Diblokir: {decision.reason}", time.perf_counter() - t0
                        )
                    if decision.needs_confirmation:
                        preview = build_action_preview(
                            "click_at",
                            {"monitor_index": spec.monitor or 1, "x_norm": 500, "y_norm": 500},
                            monitors_provider=self.ctx.monitors_provider,
                        )
                        if self.ctx.confirm_callback is None or not self.ctx.confirm_callback(preview):
                            self.ctx.memory.record_audit("gui", "uia_click", hit.name, "DENIED", "CANCELLED", f"({ax},{ay})")
                            return SubAgentResult(
                                self.name, spec.task, False, f"Klik '{hit.name}' dibatalkan.", time.perf_counter() - t0
                            )
                        uia_dec = "CONFIRMED"
                    else:
                        uia_dec = "ALLOWED"
                    self.ctx.emit_progress(f"Mengklik '{hit.name}'...")
                    self.ctx.executor.click_absolute(ax, ay, cancel_event=cancel_event)
                    self.ctx.memory.record_audit("gui", "uia_click", hit.name, uia_dec, "OK", f"UIA ({ax},{ay})")
                    return SubAgentResult(
                        self.name,
                        spec.task,
                        True,
                        f"Sudah diklik: '{hit.name}' (UIA).",
                        time.perf_counter() - t0,
                    )

            loop = AgentLoop(
                settings=self.ctx.settings,
                llm_client=self.ctx.llm_client,
                memory=self.ctx.memory,
                permissions=self.ctx.permissions,
                executor=self.ctx.executor,
                mcp_client=self.ctx.mcp_client,
                monitors_provider=self.ctx.monitors_provider,
                capture_fn=self.ctx.capture_fn,
                confirm_callback=self.ctx.confirm_callback,
                status_callback=lambda st, txt: (
                    self.ctx.emit_progress(txt),
                    self.ctx.status_callback(st, txt) if self.ctx.status_callback else None,
                ),
                cancel_event=cancel_event,
            )
            res = loop.run(spec.task, monitor_index=spec.monitor)
            return SubAgentResult(
                self.name,
                spec.task,
                not res.cancelled,
                res.final_text,
                time.perf_counter() - t0,
                cancelled=res.cancelled,
            )
        except ActionCancelledError:
            return SubAgentResult(self.name, spec.task, False, "Dibatalkan.", time.perf_counter() - t0, cancelled=True)
        except Exception as exc:
            self.ctx.memory.record_audit("gui", "gui_task", spec.task, "ALLOWED", "ERROR", f"{type(exc).__name__}: {exc}")
            return SubAgentResult(
                self.name, spec.task, False, f"Gagal aksi GUI: {type(exc).__name__}: {exc}", time.perf_counter() - t0
            )
        finally:
            self.ctx.gui_lock.release()


class McpSubAgent:
    """Invokes an enabled MCP server tool guarded by PermissionManager."""

    name = "mcp"

    def __init__(self, ctx: SubAgentContext) -> None:
        self.ctx = ctx

    def run(self, spec: SubAgentTask, cancel_event: threading.Event) -> SubAgentResult:
        t0 = time.perf_counter()
        if cancel_event.is_set():
            return SubAgentResult(self.name, spec.task, False, "Dibatalkan.", 0.0, cancelled=True)
        if not self.ctx.mcp_client or not self.ctx.mcp_client.has_enabled_servers:
            return SubAgentResult(
                self.name, spec.task, False, "Tidak ada server MCP aktif di mcp_servers.json.", time.perf_counter() - t0
            )
        try:
            if not self.ctx.mcp_client.is_connected:
                self.ctx.mcp_client.discover_tools(self.ctx.permissions)
            tool_name = str(spec.args.get("tool", "")).strip()
            tool_args = spec.args.get("arguments", {})
            if not tool_name or not self.ctx.mcp_client.has_tool(tool_name):
                return SubAgentResult(
                    self.name, spec.task, False, f"MCP tool '{tool_name}' tidak ditemukan.", time.perf_counter() - t0
                )
            decision = self.ctx.permissions.evaluate(tool_name, tool_args)
            if decision.tier == PermissionTier.BLOCKED or not decision.allowed:
                self.ctx.memory.record_audit("mcp", tool_name, "mcp", "BLOCKED", "DENIED", decision.reason)
                return SubAgentResult(
                    self.name, spec.task, False, f"Diblokir: {decision.reason}", time.perf_counter() - t0
                )
            if decision.needs_confirmation:
                preview = build_action_preview(tool_name, tool_args, monitors_provider=self.ctx.monitors_provider)
                if self.ctx.confirm_callback is None or not self.ctx.confirm_callback(preview):
                    self.ctx.memory.record_audit("mcp", tool_name, "mcp", "DENIED", "CANCELLED", "Ditolak user.")
                    return SubAgentResult(
                        self.name, spec.task, False, "Aksi MCP dibatalkan Bos.", time.perf_counter() - t0
                    )
                mcp_dec = "CONFIRMED"
            else:
                mcp_dec = "ALLOWED"
            out = self.ctx.mcp_client.call_tool(tool_name, tool_args)
            self.ctx.memory.record_audit("mcp", tool_name, "mcp", mcp_dec, "OK", out[:200])
            return SubAgentResult(self.name, spec.task, True, out, time.perf_counter() - t0)
        except Exception as exc:
            return SubAgentResult(
                self.name, spec.task, False, f"MCP error: {type(exc).__name__}: {exc}", time.perf_counter() - t0
            )


def create_sub_agent(agent_type: str, ctx: SubAgentContext):
    registry = {
        "app": AppSubAgent,
        "vision": VisionSubAgent,
        "memory": MemorySubAgent,
        "gui": GuiSubAgent,
        "mcp": McpSubAgent,
    }
    cls = registry.get(agent_type.strip().lower())
    if cls is None:
        return VisionSubAgent(ctx)
    return cls(ctx)
