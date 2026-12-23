"""MerlinDesk v2.0 Python AI Engine Sidecar — FastAPI localhost-only + Bearer auth + WebSocket.

Reuses 100% of src/ core logic (Orchestrator, SubAgents, Sentinel, MemoryStore,
MerlinService, ActivityWatcher, FocusGuard, ProactiveCompanion, SelectionAssistant).

Security:
  - Binds strictly to 127.0.0.1 (never 0.0.0.0)
  - All HTTP & WebSocket routes require session bearer token (--token or MERLIN_API_TOKEN)
  - Auto-exits cleanly on SIGTERM / /api/shutdown
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import json
import logging
import os
import secrets
import sys
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import psutil
from fastapi import Depends, FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from src.vision.screen import enable_dpi_awareness

# Must run BEFORE importing pyautogui / orchestrator!
_DPI_MODE = enable_dpi_awareness()

from src.actions.desktop import ActionPreview, build_action_preview
from src.actions.system_control import parse_system_command
from src.core.focus_guard import FocusGuard, get_windows_idle_seconds
from src.core.llm_client import LLMClient
from src.core.mcp_client import LazyMCPClient
from src.core.orchestrator import Orchestrator, OrchestratorResult, detect_target_monitor
from src.core.permissions import PermissionManager
from src.core.proactive_companion import ProactiveCompanion, ProactiveSignal
from src.core.selection_assistant import (
    build_rewrite_prompt,
    build_understand_prompt,
    capture_selected_text,
    replace_selected_text,
)
from src.core.service import MerlinService
from src.core.sub_agents import SubAgentContext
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
from src.vision.screen import capture_monitor, get_active_window_info, list_monitors

_LOG = logging.getLogger(__name__)


class PromptPayload(BaseModel):
    prompt: str
    monitor_index: int | None = None
    agent_mode: bool = True
    attached_files: list[str] = []


class ConfirmPayload(BaseModel):
    approved: bool


class SelectionPayload(BaseModel):
    mode: str  # "understand" | "rewrite"


class QuickActionPayload(BaseModel):
    key: str
    text: str = ""
    reminder_id: int | None = None


class MerlinEngine:
    """Stateful sidecar engine coordinating background watchers, orchestrator, and WS broadcast."""

    def __init__(self, *, token: str, service: MerlinService | None = None) -> None:
        self.token = token
        self.service = service or MerlinService()
        self.settings = self.service.settings
        self.memory: MemoryStore = self.service.memory

        auto_allow = bool(self.memory.get_state("auto_allow_actions", self.settings.auto_allow_actions))
        self.permissions = PermissionManager(
            enable_gui_actions=self.settings.enable_gui_actions,
            require_action_confirm=self.settings.require_action_confirm,
            auto_allow_actions=auto_allow,
        )
        self.mcp_client = LazyMCPClient(self.settings.mcp_config_path, audit_store=self.memory)
        self.llm_client = LLMClient(self.settings, audit_store=self.memory)

        self.watcher_enabled = bool(
            self.memory.get_state("activity_watcher_enabled", self.settings.enable_activity_watcher)
        )
        self.watcher = ActivityWatcher(
            self.memory,
            poll_seconds=self.settings.activity_poll_seconds,
            enabled=self.watcher_enabled,
            retention_days=self.settings.activity_retention_days,
        )
        self.focus_guard = FocusGuard(
            enabled=bool(self.memory.get_state("focus_guard_enabled", True)),
            break_minutes=self.settings.focus_break_minutes,
            idle_reset_minutes=self.settings.focus_idle_reset_minutes,
            cooldown_minutes=self.settings.focus_cooldown_minutes,
        )
        self.companion = ProactiveCompanion(
            enabled=bool(self.memory.get_state("proactive_enabled", self.settings.enable_proactive_companion)),
            cooldown_minutes=self.settings.proactive_cooldown_minutes,
            allow_vision=self.settings.proactive_allow_vision,
        )

        self._loop: asyncio.AbstractEventLoop | None = None
        self._clients: set[WebSocket] = set()
        self._clients_lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._confirm_lock = threading.Lock()
        self._confirm_event = threading.Event()
        self._confirm_result = False
        self._task_thread: threading.Thread | None = None
        self._bg_stop = threading.Event()
        self._bg_thread: threading.Thread | None = None

        self.orb_state = "idle"
        self.busy = False
        self.active_agents: dict[int, dict[str, str]] = {}
        self.timer_total = 0
        self.timer_remaining = 0
        self._last_proactive_check = 0.0
        self._last_bg_check = 0.0

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        if self.watcher_enabled:
            self.watcher.start()
        self._bg_stop.clear()
        self._bg_thread = threading.Thread(target=self._background_loop, name="MerlinV2Bg", daemon=True)
        self._bg_thread.start()

    def stop(self) -> None:
        self._bg_stop.set()
        self._cancel_event.set()
        self._confirm_event.set()
        self.watcher.stop(timeout=2.0)
        if self._bg_thread is not None and self._bg_thread.is_alive():
            self._bg_thread.join(timeout=1.5)
        if self._task_thread is not None and self._task_thread.is_alive():
            self._task_thread.join(timeout=1.5)

    def reload_config(self) -> None:
        self.settings = self.service.reload_settings()
        self.llm_client = LLMClient(self.settings, audit_store=self.memory)
        self.permissions.enable_gui_actions = self.settings.enable_gui_actions
        self.permissions.set_auto_allow(
            bool(self.memory.get_state("auto_allow_actions", self.settings.auto_allow_actions))
        )
        w_on = bool(self.memory.get_state("activity_watcher_enabled", self.settings.enable_activity_watcher))
        self.watcher.set_enabled(w_on)
        self.focus_guard.set_enabled(bool(self.memory.get_state("focus_guard_enabled", True)))
        self.companion.set_enabled(
            bool(self.memory.get_state("proactive_enabled", self.settings.enable_proactive_companion))
        )
        self.companion.allow_vision = self.settings.proactive_allow_vision

    def broadcast(self, event_type: str, data: dict[str, Any] | None = None) -> None:
        payload = {"type": event_type, "ts": time.time(), **(data or {})}
        if event_type == "orb_state" and "state" in payload:
            self.orb_state = str(payload["state"])
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        asyncio.run_coroutine_threadsafe(self._async_broadcast(payload), loop)

    async def _async_broadcast(self, payload: dict[str, Any]) -> None:
        text = json.dumps(payload, ensure_ascii=False)
        dead: list[WebSocket] = []
        with self._clients_lock:
            targets = list(self._clients)
        for ws in targets:
            try:
                await ws.send_text(text)
            except Exception:
                dead.append(ws)
        if dead:
            with self._clients_lock:
                for ws in dead:
                    self._clients.discard(ws)

    def add_client(self, ws: WebSocket) -> None:
        with self._clients_lock:
            self._clients.add(ws)

    def remove_client(self, ws: WebSocket) -> None:
        with self._clients_lock:
            self._clients.discard(ws)

    def stop_all(self, reason: str = "Tugas dihentikan Bos.") -> None:
        self._cancel_event.set()
        self._confirm_result = False
        self._confirm_event.set()
        self.broadcast("confirm_hide")
        if self.busy:
            self.broadcast("orb_state", {"state": "error", "busy": False})
            self.broadcast("bubble_final", {"text": reason, "is_error": True})

    def resolve_confirmation(self, approved: bool) -> None:
        self._confirm_result = bool(approved)
        self._confirm_event.set()

    def _ask_confirmation(self, preview: ActionPreview) -> bool:
        import base64

        with self._confirm_lock:
            if self._cancel_event.is_set():
                return False
            self._confirm_event.clear()
            self._confirm_result = False
            b64_png = (
                "data:image/png;base64," + base64.b64encode(preview.preview_png).decode("ascii")
                if preview.preview_png
                else None
            )
            self.broadcast(
                "confirm_request",
                {
                    "tool_name": preview.tool_name,
                    "summary": preview.summary,
                    "monitor_label": preview.monitor_label,
                    "abs_x": preview.abs_x,
                    "abs_y": preview.abs_y,
                    "preview_data_url": b64_png,
                },
            )
            while not self._confirm_event.is_set():
                if self._cancel_event.is_set():
                    return False
                self._confirm_event.wait(timeout=0.05)
            return self._confirm_result and (not self._cancel_event.is_set())

    def submit_prompt(
        self,
        prompt: str,
        *,
        monitor_index: int | None = None,
        agent_mode: bool = True,
        attached_files: list[str] | None = None,
    ) -> dict[str, Any]:
        cleaned = (prompt or "").strip()
        if not cleaned:
            return {"ok": False, "error": "Prompt kosong."}

        # Fast-path Pomodoro timer updates handled directly over WS
        sys_cmd = parse_system_command(cleaned)
        if sys_cmd is not None:
            s_act, s_args = sys_cmd
            if s_act == "timer_start":
                secs = int(s_args["seconds"])
                self.timer_total = secs
                self.timer_remaining = secs
                self.broadcast("timer_update", {"progress": 1.0, "remaining": secs})
                self.broadcast("bubble_final", {"text": f"Timer {s_args['label']} dimulai.", "is_error": False})
                return {"ok": True, "fast_path": "timer_start"}
            if s_act == "timer_stop":
                self.timer_total = 0
                self.timer_remaining = 0
                self.broadcast("timer_update", {"progress": None, "remaining": 0})
                self.broadcast("bubble_final", {"text": "Timer dihentikan.", "is_error": False})
                return {"ok": True, "fast_path": "timer_stop"}

        if self.busy:
            return {"ok": False, "error": "Merlin masih mengerjakan tugas sebelumnya."}
        if not self.settings.is_api_key_configured:
            self.broadcast("orb_state", {"state": "error", "busy": False})
            self.broadcast("bubble_final", {"text": "LLM_API_KEY belum diisi di .env!", "is_error": True})
            return {"ok": False, "error": "LLM_API_KEY belum dikonfigurasi."}

        self.companion.note_user_prompt()
        self._cancel_event.clear()
        self.active_agents.clear()
        self.busy = True
        self.broadcast("orb_state", {"state": "working", "busy": True, "active_tasks": 0})

        def _worker() -> None:
            try:
                mon_idx = monitor_index if monitor_index is not None else detect_target_monitor(cleaned)
                ctx = SubAgentContext(
                    settings=self.settings,
                    llm_client=self.llm_client,
                    memory=self.memory,
                    permissions=self.permissions,
                    mcp_client=self.mcp_client,
                    confirm_callback=self._ask_confirmation,
                    on_progress=lambda txt: self.broadcast("bubble_progress", {"text": txt}),
                )
                orch = Orchestrator(
                    ctx,
                    max_workers=3,
                    cancel_event=self._cancel_event,
                    on_ack=lambda ack: self.broadcast("bubble_ack", {"text": ack}) if ack.strip() else None,
                    on_plan=lambda tasks: self.broadcast("orb_state", {"state": "working", "busy": True, "active_tasks": len(tasks)}),
                    on_agent_status=self._on_agent_status,
                )
                res: OrchestratorResult = orch.run(
                    cleaned,
                    monitor_index=mon_idx,
                    agent_mode=agent_mode,
                    attached_files=attached_files or [],
                )
                final_msg = (res.final_text or "").strip() or "Maaf Bos, belum ada respons dari model."
                self.broadcast("orb_state", {"state": "error" if res.cancelled else "idle", "busy": False, "active_tasks": 0})
                self.broadcast("bubble_final", {"text": final_msg, "is_error": res.cancelled})
            except Exception as exc:
                err_msg = f"Waduh Bos, ada error: {type(exc).__name__}: {exc}"
                self.broadcast("orb_state", {"state": "error", "busy": False, "active_tasks": 0})
                self.broadcast("bubble_final", {"text": err_msg, "is_error": True})
            finally:
                self.busy = False
                self.active_agents.clear()

        self._task_thread = threading.Thread(target=_worker, name="MerlinV2Task", daemon=True)
        self._task_thread.start()
        return {"ok": True}

    def _on_agent_status(self, idx: int, agent: str, state: str, note: str) -> None:
        self.active_agents[idx] = {"agent": agent, "state": state, "note": note[:120]}
        running = sum(1 for v in self.active_agents.values() if v["state"] == "running")
        self.broadcast("agent_status", {"idx": idx, "agent": agent, "state": state, "running": running})

    def run_selection_assistant(self, mode: str) -> dict[str, Any]:
        if self.busy or not self.settings.is_api_key_configured:
            return {"ok": False}
        text, blocked = capture_selected_text()
        if blocked:
            self.broadcast("orb_state", {"state": "error", "busy": False})
            self.broadcast("bubble_final", {"text": "Teks berisi kredensial/secret — tidak dikirim ke API.", "is_error": True})
            return {"ok": False, "blocked": True}
        if not text:
            return {"ok": True, "empty": True}

        self.busy = True
        self.broadcast("orb_state", {"state": "working", "busy": True, "active_tasks": 1})

        def _worker() -> None:
            try:
                if mode == "rewrite":
                    sys_p, usr_p = build_rewrite_prompt(text)
                else:
                    sys_p, usr_p = build_understand_prompt(text, soul_text=self.memory.load_soul(max_chars=500))
                resp = self.llm_client.chat(usr_p, system_prompt=sys_p, max_tokens=1536, temperature=0.2)
                self.broadcast("orb_state", {"state": "idle", "busy": False, "active_tasks": 0})
                if mode == "rewrite" and resp.content:
                    self.broadcast(
                        "bubble_actions",
                        {
                            "text": resp.content.strip(),
                            "rewrite_text": resp.content.strip(),
                            "actions": [
                                {"label": "Salin", "key": "rewrite_copy", "primary": True},
                                {"label": "Ganti", "key": "rewrite_replace", "primary": False},
                            ],
                        },
                    )
                elif resp.content:
                    self.broadcast("bubble_final", {"text": resp.content.strip(), "is_error": False})
            except Exception as exc:
                self.broadcast("orb_state", {"state": "error", "busy": False, "active_tasks": 0})
                self.broadcast("bubble_final", {"text": f"Gagal memproses teks: {type(exc).__name__}: {exc}", "is_error": True})
            finally:
                self.busy = False

        threading.Thread(target=_worker, name="MerlinV2Selection", daemon=True).start()
        return {"ok": True}

    def trigger_proactive(self, *, force: bool = False) -> dict[str, Any]:
        if self.busy or not self.settings.is_api_key_configured:
            return {"ok": False}
        if not force and not self.companion.enabled:
            return {"ok": False}
        win = get_active_window_info()
        if win is None or not win.title.strip():
            return {"ok": False}
        app_name = win.class_name
        if win.pid > 0:
            try:
                app_name = psutil.Process(win.pid).name() or app_name
            except Exception:
                pass
        sig = self.companion.evaluate_tier1(
            app_name=app_name,
            window_title=win.title.strip(),
            idle_seconds=get_windows_idle_seconds(),
            recent_activity=self.memory.get_recent_activity(limit=10),
            force=force,
        )
        if sig is None:
            if force:
                self.broadcast("bubble_final", {"text": "Jendela ini lagi mode tenang/sensitif, Bos — Merlin diam dulu.", "is_error": False})
            return {"ok": False}

        def _worker() -> None:
            try:
                msg = self.companion.generate_message(
                    sig,
                    llm_client=self.llm_client,
                    memory=self.memory,
                    capture_fn=capture_monitor if self.companion.allow_vision else None,
                )
                if msg.should_speak and msg.message:
                    self.broadcast("orb_state", {"state": "proactive", "busy": False})
                    if msg.suggested_prompt:
                        self.broadcast(
                            "bubble_actions",
                            {
                                "text": msg.message,
                                "suggested_prompt": msg.suggested_prompt,
                                "actions": [{"label": "Bantu", "key": "proactive_help", "primary": True}],
                                "auto_hide_ms": 10000,
                            },
                        )
                    else:
                        self.broadcast("bubble_final", {"text": msg.message, "is_error": False, "auto_hide_ms": 10000})
            except Exception as exc:
                _LOG.warning("Proactive check failed: %s", exc)

        threading.Thread(target=_worker, name="MerlinV2Proactive", daemon=True).start()
        return {"ok": True}

    def _background_loop(self) -> None:
        while not self._bg_stop.wait(timeout=1.0):
            now = time.monotonic()
            # 1s Pomodoro tick
            if self.timer_remaining > 0:
                self.timer_remaining = max(0, self.timer_remaining - 1)
                if self.timer_remaining == 0:
                    self.broadcast("timer_update", {"progress": None, "remaining": 0})
                    self.broadcast("bubble_final", {"text": "Timer selesai, Bos.", "is_error": False})
                else:
                    self.broadcast(
                        "timer_update",
                        {"progress": self.timer_remaining / float(max(1, self.timer_total)), "remaining": self.timer_remaining},
                    )
            # 30s reminders & focus guard
            if now - self._last_bg_check >= 30.0:
                self._last_bg_check = now
                try:
                    due = get_due_reminders(self.memory)
                    if due:
                        r = due[0]
                        self.broadcast("orb_state", {"state": "proactive", "busy": False})
                        self.broadcast(
                            "bubble_actions",
                            {
                                "text": f"Pengingat: {r.text}",
                                "reminder_id": r.id,
                                "actions": [
                                    {"label": "Selesai", "key": "rem_done", "primary": True},
                                    {"label": "Tunda 15m", "key": "rem_snooze", "primary": False},
                                ],
                            },
                        )
                    elif self.focus_guard.enabled:
                        switches = count_recent_window_switches(self.memory, minutes=5)
                        nudge = self.focus_guard.check(recent_switches_5m=switches)
                        if nudge:
                            self.broadcast("orb_state", {"state": "proactive", "busy": False})
                            self.broadcast("bubble_final", {"text": nudge, "is_error": False, "auto_hide_ms": 9000})
                except Exception as exc:
                    _LOG.warning("Background check failed: %s", exc)
            # Proactive check interval
            if now - self._last_proactive_check >= max(30, self.settings.proactive_check_interval_sec):
                self._last_proactive_check = now
                if self.companion.enabled and not self.busy:
                    self.trigger_proactive(force=False)


def create_app(*, token: str | None = None, service: MerlinService | None = None) -> tuple[FastAPI, MerlinEngine]:
    auth_token = token or os.getenv("MERLIN_API_TOKEN") or secrets.token_urlsafe(32)
    engine = MerlinEngine(token=auth_token, service=service)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        engine.start(asyncio.get_running_loop())
        try:
            yield
        finally:
            engine.stop()

    app = FastAPI(title="MerlinDesk v2 Engine", version="2.0.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://tauri.localhost", "https://tauri.localhost", "http://localhost:1420", "http://127.0.0.1:1420"],
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

    def _check_auth(authorization: str | None = Header(default=None)) -> None:
        raw = str(authorization or "").strip()
        if not raw.lower().startswith("bearer "):
            raise HTTPException(status_code=401, detail="Missing bearer token")
        provided = raw[7:].strip()
        if not hmac.compare_digest(provided, auth_token):
            raise HTTPException(status_code=401, detail="Invalid bearer token")

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        rss_mb = psutil.Process(os.getpid()).memory_info().rss / (1024.0 * 1024.0)
        return {"ok": True, "version": "2.0.0", "dpi": _DPI_MODE, "ram_mb": round(rss_mb, 1), "orb_state": engine.orb_state}

    @app.get("/api/state", dependencies=[Depends(_check_auth)])
    def get_state() -> dict[str, Any]:
        return engine.service.get_state()

    @app.post("/api/general", dependencies=[Depends(_check_auth)])
    def save_general(payload: dict[str, Any]) -> dict[str, Any]:
        out = engine.service.save_general(payload)
        engine.reload_config()
        engine.broadcast("state_changed", {"tab": "general"})
        return out

    @app.post("/api/api", dependencies=[Depends(_check_auth)])
    def save_api(payload: dict[str, Any]) -> dict[str, Any]:
        out = engine.service.save_api(payload)
        engine.reload_config()
        return out

    @app.post("/api/security", dependencies=[Depends(_check_auth)])
    def save_security(payload: dict[str, Any]) -> dict[str, Any]:
        out = engine.service.save_security(payload)
        engine.reload_config()
        return out

    @app.post("/api/test-api", dependencies=[Depends(_check_auth)])
    def test_api(payload: dict[str, Any]) -> dict[str, Any]:
        return engine.service.test_api(payload)

    @app.get("/api/soul", dependencies=[Depends(_check_auth)])
    def get_soul() -> dict[str, Any]:
        return {"ok": True, "content": engine.service.get_soul()}

    @app.post("/api/soul", dependencies=[Depends(_check_auth)])
    def save_soul(payload: dict[str, Any]) -> dict[str, Any]:
        return engine.service.save_soul(str(payload.get("content", "")))

    @app.get("/api/memory", dependencies=[Depends(_check_auth)])
    def get_memory() -> dict[str, Any]:
        return {"ok": True, "content": engine.service.get_memory_md()}

    @app.post("/api/memory", dependencies=[Depends(_check_auth)])
    def save_memory(payload: dict[str, Any]) -> dict[str, Any]:
        return engine.service.save_memory_md(str(payload.get("content", "")))

    @app.post("/api/forget", dependencies=[Depends(_check_auth)])
    def forget(payload: dict[str, Any]) -> dict[str, Any]:
        return engine.service.forget_topic(str(payload.get("topic", "")))

    @app.get("/api/today", dependencies=[Depends(_check_auth)])
    def today() -> dict[str, Any]:
        return engine.service.get_today_and_audit()

    @app.get("/api/monitors", dependencies=[Depends(_check_auth)])
    def monitors() -> dict[str, Any]:
        return {"monitors": [m.to_dict() for m in list_monitors(include_virtual=False)]}

    @app.post("/api/open-file", dependencies=[Depends(_check_auth)])
    def open_file(payload: dict[str, Any]) -> dict[str, Any]:
        return engine.service.open_file(str(payload.get("kind", "")))

    @app.post("/api/prompt", dependencies=[Depends(_check_auth)])
    def prompt(payload: PromptPayload) -> dict[str, Any]:
        return engine.submit_prompt(
            payload.prompt,
            monitor_index=payload.monitor_index,
            agent_mode=payload.agent_mode,
            attached_files=payload.attached_files,
        )

    @app.post("/api/stop", dependencies=[Depends(_check_auth)])
    def stop() -> dict[str, Any]:
        engine.stop_all("Dihentikan.")
        return {"ok": True}

    @app.post("/api/confirm", dependencies=[Depends(_check_auth)])
    def confirm(payload: ConfirmPayload) -> dict[str, Any]:
        engine.resolve_confirmation(payload.approved)
        return {"ok": True}

    @app.post("/api/selection", dependencies=[Depends(_check_auth)])
    def selection(payload: SelectionPayload) -> dict[str, Any]:
        return engine.run_selection_assistant(payload.mode)

    @app.post("/api/proactive/test", dependencies=[Depends(_check_auth)])
    def proactive_test() -> dict[str, Any]:
        return engine.trigger_proactive(force=True)

    @app.post("/api/quick-action", dependencies=[Depends(_check_auth)])
    def quick_action(payload: QuickActionPayload) -> dict[str, Any]:
        if payload.key == "rewrite_copy" and payload.text:
            import pyperclip

            pyperclip.copy(payload.text)
            engine.broadcast("bubble_final", {"text": "Disalin ke clipboard.", "is_error": False})
        elif payload.key == "rewrite_replace" and payload.text:
            threading.Thread(target=lambda: replace_selected_text(payload.text), daemon=True).start()
        elif payload.key == "rem_done" and payload.reminder_id is not None:
            mark_reminder_done(engine.memory, payload.reminder_id)
            engine.broadcast("bubble_final", {"text": "Pengingat ditandai selesai.", "is_error": False})
        elif payload.key == "rem_snooze" and payload.reminder_id is not None:
            snooze_reminder(engine.memory, payload.reminder_id, minutes=15)
            engine.broadcast("bubble_final", {"text": "Pengingat ditunda 15 menit.", "is_error": False})
        elif payload.key == "worklog_save":
            p = save_daily_worklog(engine.memory)
            engine.broadcast("bubble_final", {"text": f"Worklog disimpan: {p.name}", "is_error": False})
        elif payload.key == "proactive_help" and payload.text:
            return engine.submit_prompt(payload.text)
        return {"ok": True}

    @app.websocket("/ws")
    async def ws_endpoint(websocket: WebSocket) -> None:
        token_q = str(websocket.query_params.get("token", "") or "")
        if not token_q or not hmac.compare_digest(token_q, auth_token):
            await websocket.close(code=4401)
            return
        await websocket.accept()
        engine.add_client(websocket)
        await websocket.send_text(
            json.dumps(
                {
                    "type": "hello",
                    "orb_state": engine.orb_state,
                    "busy": engine.busy,
                    "dpi": _DPI_MODE,
                },
                ensure_ascii=False,
            )
        )
        try:
            while True:
                raw = await websocket.receive_text()
                if raw == "ping":
                    await websocket.send_text('{"type":"pong"}')
        except WebSocketDisconnect:
            pass
        finally:
            engine.remove_client(websocket)

    return app, engine


def main(argv: list[str] | None = None) -> int:
    import uvicorn

    parser = argparse.ArgumentParser(description="MerlinDesk v2.0 Python AI Engine Sidecar")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=47821)
    parser.add_argument("--token", default=os.getenv("MERLIN_API_TOKEN", ""))
    args = parser.parse_args(argv)

    # Strictly enforce localhost binding
    if args.host not in {"127.0.0.1", "localhost"}:
        raise SystemExit("Refusing to bind api_server outside localhost!")

    token = args.token or secrets.token_urlsafe(32)
    app, _ = create_app(token=token)
    print(f"MERLIN_SIDECAR_READY host=127.0.0.1 port={args.port} dpi={_DPI_MODE}", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
