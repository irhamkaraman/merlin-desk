"""Bounded agent loop: observe -> think -> permission check -> act -> verify -> remember."""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field, replace
from typing import Any, Callable

from src.actions.desktop import (
    ActionCancelledError,
    ActionPreview,
    DesktopExecutor,
    UserInterventionError,
    build_action_preview,
    render_click_preview,
)
from src.config import Settings
from src.core.llm_client import LLMClient, LLMResponse, ToolCallRequest
from src.core.mcp_client import LazyMCPClient
from src.core.permissions import PermissionManager, PermissionTier
from src.memory.store import MemoryStore
from src.vision.screen import (
    EncodedImage,
    MonitorInfo,
    capture_monitor,
    compress_image_to_base64,
    get_active_window_info,
    list_monitors,
)

# OpenAI function-calling schemas using normalized 0..1000 coordinates per monitor
BUILTIN_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "list_monitors",
            "description": "Daftar semua monitor yang terhubung beserta resolusi dan offset (read-only).",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_active_window",
            "description": "Baca judul dan posisi jendela Windows yang sedang aktif (read-only).",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "memory_search",
            "description": "Cari riwayat chat atau konteks layar sebelumnya di SQLite FTS5 (read-only).",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Kata kunci pencarian."},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_recent_activity",
            "description": "Baca riwayat aktivitas jendela aktif terbaru dari activity_log (read-only).",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "default": 15, "description": "Jumlah entri maksimal."},
                    "monitor_index": {"type": "integer", "description": "Filter monitor (1 atau 2), opsional."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "memory_save",
            "description": "Simpan fakta penting atau preferensi user jangka panjang ke MEMORY.md (memerlukan konfirmasi).",
            "parameters": {
                "type": "object",
                "properties": {
                    "fact": {"type": "string", "description": "Fakta ringkas 1 kalimat untuk diingat lintas sesi."},
                },
                "required": ["fact"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "capture_screen",
            "description": "Ambil screenshot terbaru dari monitor tertentu (read-only).",
            "parameters": {
                "type": "object",
                "properties": {
                    "monitor_index": {"type": "integer", "description": "Index monitor (1, 2, atau 0 untuk semua)."},
                },
                "required": ["monitor_index"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "click_at",
            "description": "Klik kiri pada posisi relatif (0..1000) di gambar monitor target.",
            "parameters": {
                "type": "object",
                "properties": {
                    "monitor_index": {"type": "integer", "description": "Index monitor yang dilihat (1 atau 2)."},
                    "x_norm": {"type": "number", "description": "Koordinat X relatif 0..1000 (kiri=0, kanan=1000)."},
                    "y_norm": {"type": "number", "description": "Koordinat Y relatif 0..1000 (atas=0, bawah=1000)."},
                },
                "required": ["monitor_index", "x_norm", "y_norm"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "double_click_at",
            "description": "Klik ganda pada posisi relatif (0..1000) di gambar monitor target.",
            "parameters": {
                "type": "object",
                "properties": {
                    "monitor_index": {"type": "integer"},
                    "x_norm": {"type": "number"},
                    "y_norm": {"type": "number"},
                },
                "required": ["monitor_index", "x_norm", "y_norm"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "right_click_at",
            "description": "Klik kanan pada posisi relatif (0..1000) di gambar monitor target.",
            "parameters": {
                "type": "object",
                "properties": {
                    "monitor_index": {"type": "integer"},
                    "x_norm": {"type": "number"},
                    "y_norm": {"type": "number"},
                },
                "required": ["monitor_index", "x_norm", "y_norm"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "scroll_at",
            "description": "Scroll vertikal di posisi relatif (0..1000). Positif=atas, negatif=bawah.",
            "parameters": {
                "type": "object",
                "properties": {
                    "monitor_index": {"type": "integer"},
                    "x_norm": {"type": "number"},
                    "y_norm": {"type": "number"},
                    "amount": {"type": "integer", "description": "Jumlah scroll (contoh: -3 turun, 3 naik)."},
                },
                "required": ["monitor_index", "x_norm", "y_norm", "amount"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "type_text",
            "description": "Ketik teks pada fokus keyboard saat ini. Jangan pernah mengetik password/API key.",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "press_enter": {"type": "boolean", "default": False},
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "press_hotkey",
            "description": "Tekan kombinasi hotkey (contoh: ['ctrl', 'c'] atau ['alt', 'tab']).",
            "parameters": {
                "type": "object",
                "properties": {
                    "keys": {
                        "type": "array",
                        "items": {"type": "string"},
                    }
                },
                "required": ["keys"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_app",
            "description": "Buka aplikasi atau file Windows (contoh: 'notepad', 'browser', 'powershell').",
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {"type": "string"},
                },
                "required": ["target"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "focus_window",
            "description": "Bawa jendela aplikasi (PowerShell, Terminal, Chrome, Notepad, VS Code) ke depan.",
            "parameters": {
                "type": "object",
                "properties": {
                    "app_or_title": {"type": "string"},
                },
                "required": ["app_or_title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "type_into_active",
            "description": "Ketik teks ke jendela aktif (pastikan bukan MerlinDesk). Gunakan setelah focus_window.",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "press_enter": {"type": "boolean", "default": False},
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_shell_command",
            "description": "Jalankan perintah PowerShell non-interaktif (memerlukan konfirmasi user).",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string"},
                },
                "required": ["command"],
            },
        },
    },
]

_JSON_BLOCK_RE = re.compile(r"\{[\s\S]*\}")
_GUI_ACTION_TOOLS: frozenset[str] = frozenset(
    {"click_at", "double_click_at", "right_click_at", "scroll_at", "type_text", "press_hotkey", "open_app"}
)


def _fallback_parse_json_tool_call(text: str) -> ToolCallRequest | None:
    """Parse optional JSON action fallback if model replies with raw JSON instead of tool_calls."""
    stripped = text.strip()
    if not stripped or "{" not in stripped:
        return None
    if not any(k in stripped for k in ('"action"', '"tool"')):
        return None
    match = _JSON_BLOCK_RE.search(stripped)
    if not match:
        return None
    try:
        obj = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict):
        return None
    name = obj.get("action") or obj.get("tool")
    args = obj.get("arguments") or obj.get("args") or {}
    if isinstance(name, str) and name.strip() and isinstance(args, dict):
        return ToolCallRequest(id="json_fallback_0", name=name.strip(), arguments=args)
    return None


@dataclass
class AgentResult:
    final_text: str
    steps_taken: int
    total_tokens: int
    elapsed_sec: float
    cancelled: bool = False
    actions_log: list[str] = field(default_factory=list)


class AgentLoop:
    """Controlled multi-step desktop agent loop with permission tiers & kill-switch."""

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
        action_log_callback: Callable[[str], None] | None = None,
        cancel_event: threading.Event | None = None,
        verify_delay_sec: float = 0.35,
    ) -> None:
        self.settings = settings
        self.llm_client = llm_client
        self.memory = memory
        self.permissions = permissions
        self._monitors_provider = monitors_provider or (lambda: list_monitors(include_virtual=True))
        self.executor = executor or DesktopExecutor(monitors_provider=self._monitors_provider)
        self.mcp_client = mcp_client
        self._capture_fn = capture_fn or capture_monitor
        self._confirm_callback = confirm_callback
        self._status_callback = status_callback
        self._action_log_callback = action_log_callback
        self.cancel_event = cancel_event or threading.Event()
        self.verify_delay_sec = verify_delay_sec

    def _emit_status(self, orb_state: str, text: str) -> None:
        if self._status_callback:
            self._status_callback(orb_state, text)

    def _emit_log(self, text: str) -> None:
        if self._action_log_callback:
            self._action_log_callback(text)

    def _check_cancelled(self) -> None:
        if self.cancel_event.is_set():
            raise ActionCancelledError("Task dihentikan oleh Kill-Switch / tombol Stop.")

    def _sleep_interruptible(self, seconds: float) -> None:
        end = time.monotonic() + max(0.0, seconds)
        while time.monotonic() < end:
            self._check_cancelled()
            time.sleep(min(0.05, max(0.005, end - time.monotonic())))

    def _build_tools(self) -> list[dict[str, Any]]:
        tools = list(BUILTIN_TOOL_SCHEMAS)
        if self.mcp_client and self.mcp_client.has_enabled_servers:
            if not self.mcp_client.is_connected:
                self.mcp_client.discover_tools(self.permissions)
            tools.extend(self.mcp_client.get_openai_tool_schemas())
        return tools

    def _build_system_prompt(self, monitor_index: int | None) -> str:
        mem_prompt = self.memory.build_system_prompt(max_memory_chars=700)
        mon_hint = (
            f"Monitor aktif saat ini: Monitor {monitor_index}."
            if monitor_index is not None
            else "Tidak ada screenshot otomatis."
        )
        return (
            f"{mem_prompt}\n\n"
            f"[Mode Aksi Agent]\n"
            f"{mon_hint}\n"
            f"- Gunakan koordinat relatif 0..1000 terhadap gambar monitor yang sedang dilihat "
            f"(x=0 kiri, x=1000 kanan, y=0 atas, y=1000 bawah). JANGAN hitung offset Y negatif sendiri.\n"
            f"- Panggil maksimal 1 tool aksi GUI per langkah agar user dapat mengonfirmasi dan memverifikasi.\n"
            f"- Jika tugas sudah selesai atau tidak butuh aksi GUI lagi, jawab langsung dengan ringkas dalam Bahasa Indonesia."
        )

    def _observe(self, monitor_index: int | None) -> tuple[EncodedImage | None, str, Any, MonitorInfo | None]:
        self._check_cancelled()
        if monitor_index is None:
            return None, "", None, None
        self._emit_status("seeing", f"Mengamati Monitor {monitor_index}...")
        img, info = self._capture_fn(monitor_index)
        encoded = compress_image_to_base64(
            img,
            max_width=self.settings.max_image_width,
            quality=self.settings.image_quality,
            image_format=self.settings.image_format,
        )
        win = get_active_window_info()
        win_title = win.title if win else ""
        label = f"Monitor {info.index} ({info.width}x{info.height})"
        meta = f"{label} | jendela aktif: {win_title}" if win_title else label
        return encoded, meta, img, info

    def _execute_tool(
        self,
        tool_name: str,
        args: dict[str, Any],
        default_monitor_index: int | None,
    ) -> tuple[str, int | None]:
        """Execute a permitted tool and return (result_text, maybe_new_monitor_index)."""
        if tool_name == "list_monitors":
            mons = self._monitors_provider()
            lines = [
                f"[{m.index}] {'VIRTUAL' if m.is_virtual else ('PRIMARY' if m.is_primary else 'SECONDARY')} "
                f"{m.width}x{m.height} @ ({m.left},{m.top})"
                for m in mons
            ]
            return "\n".join(lines), None

        if tool_name == "get_active_window":
            win = get_active_window_info()
            if not win:
                return "Tidak ada jendela aktif terdeteksi.", None
            return f"Title: '{win.title}', rect=({win.left},{win.top},{win.right},{win.bottom})", None

        if tool_name == "memory_search":
            hits = self.memory.search(str(args.get("query", "")), limit=5)
            if not hits:
                return "Tidak ditemukan di memori lokal.", None
            return "\n".join(f"- [{h.role}] {h.content[:140]}" for h in hits), None

        if tool_name == "get_recent_activity":
            limit = int(args.get("limit", 15))
            mon_filter = args.get("monitor_index")
            mon_idx = int(mon_filter) if mon_filter is not None else None
            entries = self.memory.get_recent_activity(limit=limit, monitor_index=mon_idx)
            if not entries:
                return "Belum ada log aktivitas jendela.", None
            lines = [
                f"- [{e.created_at}] M{e.monitor_index} {e.app_name}: {e.window_title}"
                for e in entries
            ]
            return "\n".join(lines), None

        if tool_name == "memory_save":
            fact = str(args.get("fact", "")).strip()
            saved = self.memory.memory_save(fact)
            if saved:
                return f"Tersimpan di MEMORY.md: {fact}", None
            return f"Fakta sudah ada atau kosong (tidak diduplikasi): {fact}", None

        if tool_name == "capture_screen":
            new_mon = int(args.get("monitor_index", default_monitor_index or 1))
            return f"Akan mengambil screenshot Monitor {new_mon} di langkah berikutnya.", new_mon

        if tool_name == "click_at":
            return (
                self.executor.click_at(
                    int(args.get("monitor_index", default_monitor_index or 1)),
                    float(args.get("x_norm", 500)),
                    float(args.get("y_norm", 500)),
                    cancel_event=self.cancel_event,
                ),
                None,
            )

        if tool_name == "double_click_at":
            return (
                self.executor.double_click_at(
                    int(args.get("monitor_index", default_monitor_index or 1)),
                    float(args.get("x_norm", 500)),
                    float(args.get("y_norm", 500)),
                    cancel_event=self.cancel_event,
                ),
                None,
            )

        if tool_name == "right_click_at":
            return (
                self.executor.right_click_at(
                    int(args.get("monitor_index", default_monitor_index or 1)),
                    float(args.get("x_norm", 500)),
                    float(args.get("y_norm", 500)),
                    cancel_event=self.cancel_event,
                ),
                None,
            )

        if tool_name == "scroll_at":
            return (
                self.executor.scroll_at(
                    int(args.get("monitor_index", default_monitor_index or 1)),
                    float(args.get("x_norm", 500)),
                    float(args.get("y_norm", 500)),
                    int(args.get("amount", -3)),
                    cancel_event=self.cancel_event,
                ),
                None,
            )

        if tool_name == "type_text":
            return (
                self.executor.type_text(
                    str(args.get("text", "")),
                    press_enter=bool(args.get("press_enter", False)),
                    cancel_event=self.cancel_event,
                ),
                None,
            )

        if tool_name == "press_hotkey":
            keys = args.get("keys", [])
            if isinstance(keys, str):
                keys = [k.strip() for k in keys.split("+") if k.strip()]
            return self.executor.press_hotkey(list(keys), cancel_event=self.cancel_event), None

        if tool_name == "open_app":
            return (
                self.executor.open_app(str(args.get("target", "")), cancel_event=self.cancel_event),
                None,
            )

        if tool_name == "focus_window":
            ok, msg = self.executor.focus_window(
                str(args.get("app_or_title", "")), cancel_event=self.cancel_event
            )
            return (f"Fokus ke: {msg}" if ok else msg), None

        if tool_name == "type_into_active":
            return (
                self.executor.type_into_active(
                    str(args.get("text", "")),
                    press_enter=bool(args.get("press_enter", False)),
                    cancel_event=self.cancel_event,
                ),
                None,
            )

        if tool_name == "run_shell_command":
            return (
                self.executor.run_shell_command(
                    str(args.get("command", "")), cancel_event=self.cancel_event
                ),
                None,
            )

        if self.mcp_client and self.mcp_client.has_tool(tool_name):
            return self.mcp_client.call_tool(tool_name, args), None

        raise KeyError(f"Tool '{tool_name}' tidak dikenal.")

    def run(self, user_goal: str, *, monitor_index: int | None = 1) -> AgentResult:
        """Execute up to settings.max_agent_steps cycles for the user's goal."""
        t0 = time.perf_counter()
        total_tokens = 0
        actions_log: list[str] = []
        scratch_history: list[dict[str, Any]] = []
        current_monitor = monitor_index
        last_observation_note = ""
        steps_taken = 0

        tools = self._build_tools()
        system_prompt = self._build_system_prompt(current_monitor)

        self.memory.add_interaction(
            "user",
            f"[AGENT] {user_goal}",
            monitor_label=f"Monitor {current_monitor}" if current_monitor is not None else "Teks saja",
            model=self.settings.llm_model,
        )

        try:
            for step in range(1, self.settings.max_agent_steps + 1):
                self._check_cancelled()
                steps_taken = step

                # 1. OBSERVE
                encoded_img, obs_meta, raw_img, raw_mon = self._observe(current_monitor)
                step_prompt = (
                    f"Tujuan user: {user_goal}\n"
                    f"Langkah: {step}/{self.settings.max_agent_steps}\n"
                    f"Konteks layar: {obs_meta or 'tanpa gambar'}\n"
                    + (f"Hasil aksi sebelumnya: {last_observation_note}\n" if last_observation_note else "")
                    + "Pilih 1 aksi berikutnya atau jawab langsung jika tujuan sudah tercapai."
                )

                # 2. THINK
                self._emit_status("thinking", f"Langkah {step}/{self.settings.max_agent_steps}: berpikir...")
                resp: LLMResponse = self.llm_client.chat(
                    step_prompt,
                    encoded_image=encoded_img,
                    system_prompt=system_prompt,
                    history=scratch_history[-6:],
                    tools=tools,
                    tool_choice="auto",
                )
                if resp.total_tokens:
                    total_tokens += resp.total_tokens

                self._check_cancelled()

                # Determine tool call (native or JSON fallback)
                call: ToolCallRequest | None = resp.tool_calls[0] if resp.tool_calls else None
                if call is None:
                    call = _fallback_parse_json_tool_call(resp.content)

                # No tool requested -> final answer reached!
                if call is None:
                    final_text = resp.content or "(Agent selesai tanpa pesan tambahan.)"
                    elapsed = time.perf_counter() - t0
                    self.memory.add_interaction(
                        "assistant",
                        final_text,
                        monitor_label=f"Monitor {current_monitor}" if current_monitor is not None else "Teks saja",
                        screen_summary=final_text[:240] if encoded_img else "",
                        model=resp.model,
                        elapsed_sec=elapsed,
                        total_tokens=total_tokens or None,
                    )
                    self._emit_status("idle", f"Selesai ({steps_taken} langkah · {elapsed:.2f}s)")
                    return AgentResult(
                        final_text=final_text,
                        steps_taken=steps_taken,
                        total_tokens=total_tokens,
                        elapsed_sec=elapsed,
                        actions_log=actions_log,
                    )

                # 3. PERMISSION CHECK
                args = dict(call.arguments)
                if call.name in {"click_at", "double_click_at", "right_click_at", "scroll_at"}:
                    args.setdefault("monitor_index", current_monitor if current_monitor is not None else 1)

                decision = self.permissions.evaluate(call.name, args)
                if decision.tier == PermissionTier.BLOCKED or not decision.allowed:
                    msg = f"BLOCKED [{call.name}]: {decision.reason}"
                    actions_log.append(msg)
                    self._emit_log(msg)
                    last_observation_note = msg
                    scratch_history.append({"role": "assistant", "content": f"Mencoba {call.name}({args})"})
                    scratch_history.append({"role": "user", "content": f"SISTEM: {msg}. Jangan ulangi aksi berbahaya itu."})
                    continue

                if decision.needs_confirmation:
                    preview = build_action_preview(
                        call.name, args, monitors_provider=self._monitors_provider
                    )
                    if (
                        call.name in {"click_at", "double_click_at", "right_click_at"}
                        and raw_img is not None
                        and raw_mon is not None
                        and preview.abs_x is not None
                        and preview.abs_y is not None
                        and preview.monitor_index == raw_mon.index
                    ):
                        try:
                            png_bytes = render_click_preview(
                                raw_img, preview.abs_x, preview.abs_y, raw_mon
                            )
                            preview = replace(preview, preview_png=png_bytes)
                        except Exception as exc:
                            self._emit_log(f"Preview thumbnail skipped: {type(exc).__name__}: {exc}")
                    self._emit_status("acting", f"Menunggu izin: {preview.summary}")
                    approved = False
                    if self._confirm_callback is not None:
                        approved = bool(self._confirm_callback(preview))
                    self._check_cancelled()
                    if not approved:
                        msg = f"DITOLAK user: {preview.summary}"
                        actions_log.append(msg)
                        self._emit_log(msg)
                        elapsed = time.perf_counter() - t0
                        final_text = f"Aksi dibatalkan oleh Bos: {preview.summary}"
                        self.memory.add_interaction(
                            "assistant",
                            final_text,
                            model=resp.model,
                            elapsed_sec=elapsed,
                            total_tokens=total_tokens or None,
                        )
                        self._emit_status("idle", "Aksi ditolak user.")
                        return AgentResult(
                            final_text=final_text,
                            steps_taken=steps_taken,
                            total_tokens=total_tokens,
                            elapsed_sec=elapsed,
                            actions_log=actions_log,
                        )

                # 4. ACT (+ OpenHarness-style before/after hooks)
                self._emit_status("acting", f"Menjalankan {call.name}...")
                self.permissions.run_before_hooks(call.name, args)
                try:
                    exec_out, maybe_new_mon = self._execute_tool(call.name, args, current_monitor)
                    if maybe_new_mon is not None:
                        current_monitor = maybe_new_mon
                except UserInterventionError as exc:
                    msg = f"DIJEDA: {exc}"
                    actions_log.append(msg)
                    self._emit_log(msg)
                    elapsed = time.perf_counter() - t0
                    self._emit_status("error", msg)
                    return AgentResult(
                        final_text=msg,
                        steps_taken=steps_taken,
                        total_tokens=total_tokens,
                        elapsed_sec=elapsed,
                        actions_log=actions_log,
                    )
                except Exception as exc:
                    exec_out = f"ERROR menjalankan {call.name}: {type(exc).__name__}: {exc}"

                self.permissions.run_after_hooks(call.name, args, exec_out)
                log_line = f"Step {step} [{call.name}]: {exec_out}"
                actions_log.append(log_line)
                self._emit_log(log_line)
                last_observation_note = exec_out

                # 5. REMEMBER (compact log in SQLite)
                self.memory.add_interaction(
                    "assistant",
                    log_line,
                    monitor_label=f"Monitor {current_monitor}" if current_monitor is not None else "Teks saja",
                    model=resp.model,
                )

                scratch_history.append({"role": "assistant", "content": f"Tool {call.name}({args})"})
                scratch_history.append({"role": "user", "content": f"Hasil tool: {exec_out}"})

                # 6. VERIFY settle pause after GUI actions
                if call.name in _GUI_ACTION_TOOLS and self.verify_delay_sec > 0:
                    self._sleep_interruptible(self.verify_delay_sec)

            # Max steps reached
            elapsed = time.perf_counter() - t0
            final_text = (
                f"Batas maksimal {self.settings.max_agent_steps} langkah tercapai. "
                f"Aksi terakhir: {last_observation_note or '-'}"
            )
            self._emit_status("idle", final_text)
            return AgentResult(
                final_text=final_text,
                steps_taken=steps_taken,
                total_tokens=total_tokens,
                elapsed_sec=elapsed,
                actions_log=actions_log,
            )

        except ActionCancelledError as exc:
            elapsed = time.perf_counter() - t0
            msg = str(exc) or "Task dihentikan."
            actions_log.append(msg)
            self._emit_status("error", msg)
            return AgentResult(
                final_text=msg,
                steps_taken=steps_taken,
                total_tokens=total_tokens,
                elapsed_sec=elapsed,
                cancelled=True,
                actions_log=actions_log,
            )
