"""Clean Tauri-ready local service layer for MerlinDesk settings, memory, audit, and API testing.

Decouples all business logic from UI frameworks (PySide6 / WebView2 / future Tauri shell).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from src.config import PROJECT_ROOT, Settings, load_settings, update_env_values
from src.core.autostart import is_autostart_enabled, set_autostart_enabled
from src.core.llm_client import LLMClient
from src.memory.insights import compute_daily_worklog, list_reminders
from src.memory.store import MemoryStore
from src.vision.screen import list_monitors


class MerlinService:
    """Stateless-friendly facade over MerlinDesk config, memory, audit trail, and diagnostics."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        memory: MemoryStore | None = None,
        env_path: Path | str | None = None,
    ) -> None:
        self._env_path = Path(env_path) if env_path is not None else (PROJECT_ROOT / ".env")
        self.settings = settings if settings is not None else load_settings(self._env_path)
        self.memory = (
            memory
            if memory is not None
            else MemoryStore(self.settings.memory_db_path, self.settings.memory_md_path)
        )

    def reload_settings(self) -> Settings:
        self.settings = load_settings(self._env_path)
        return self.settings

    def get_state(self) -> dict[str, Any]:
        """Return safe settings snapshot for Control Panel UI."""
        self.reload_settings()
        monitors = []
        for m in list_monitors(include_virtual=False):
            monitors.append(
                {
                    "index": m.index,
                    "label": f"Monitor {m.index} ({'Primary' if m.is_primary else 'Secondary'} {m.width}x{m.height})",
                    "is_primary": m.is_primary,
                }
            )
        return {
            "host_monitor_index": int(self.memory.get_state("notch_monitor_index", 1) or 1),
            "monitors": monitors,
            "auto_allow_actions": bool(
                self.memory.get_state("auto_allow_actions", self.settings.auto_allow_actions)
            ),
            "autostart_enabled": bool(is_autostart_enabled()),
            "enable_startup_brief": bool(self.settings.enable_startup_brief),
            "watcher_enabled": bool(
                self.memory.get_state("activity_watcher_enabled", self.settings.enable_activity_watcher)
            ),
            "clipboard_enabled": bool(self.memory.get_state("clipboard_watcher_enabled", True)),
            "focus_guard_enabled": bool(self.memory.get_state("focus_guard_enabled", True)),
            "proactive_enabled": bool(
                self.memory.get_state("proactive_enabled", self.settings.enable_proactive_companion)
            ),
            "activity_poll_seconds": int(self.settings.activity_poll_seconds),
            "focus_break_minutes": int(self.settings.focus_break_minutes),
            "proactive_check_interval_sec": int(self.settings.proactive_check_interval_sec),
            "proactive_cooldown_minutes": int(self.settings.proactive_cooldown_minutes),
            "enable_gui_actions": bool(self.settings.enable_gui_actions),
            "proactive_allow_vision": bool(self.settings.proactive_allow_vision),
            "llm_base_url": self.settings.llm_base_url,
            "llm_model": self.settings.llm_model,
            "llm_api_key": self.settings.llm_api_key,
            "llm_api_key_masked": self.settings.masked_api_key(),
            "reasoning_effort": self.settings.reasoning_effort,
            "max_agent_steps": int(self.settings.max_agent_steps),
            "shortcuts": [
                {"keys": "Ctrl+Alt+Esc", "desc": "Global Kill-Switch — hentikan semua aksi seketika"},
                {"keys": "Ctrl+Alt+R", "desc": "Restart cepat MerlinDesk (lepas mutex & muat ulang)"},
                {"keys": "Ctrl+Alt+X", "desc": "Select-to-Understand / Translate teks terseleksi"},
                {"keys": "Ctrl+Alt+W", "desc": "Smart Rewrite teks terseleksi (Salin / Ganti)"},
            ],
        }

    def save_general(self, payload: dict[str, Any]) -> dict[str, Any]:
        updates: dict[str, str] = {}
        if "host_monitor_index" in payload:
            self.memory.set_state("notch_monitor_index", int(payload["host_monitor_index"]))
        if "auto_allow_actions" in payload:
            val = bool(payload["auto_allow_actions"])
            self.memory.set_state("auto_allow_actions", val)
            updates["AUTO_ALLOW_ACTIONS"] = "true" if val else "false"
        if "enable_startup_brief" in payload:
            updates["ENABLE_STARTUP_BRIEF"] = "true" if bool(payload["enable_startup_brief"]) else "false"
        if "watcher_enabled" in payload:
            val = bool(payload["watcher_enabled"])
            self.memory.set_state("activity_watcher_enabled", val)
            updates["ENABLE_ACTIVITY_WATCHER"] = "true" if val else "false"
        if "clipboard_enabled" in payload:
            self.memory.set_state("clipboard_watcher_enabled", bool(payload["clipboard_enabled"]))
        if "focus_guard_enabled" in payload:
            self.memory.set_state("focus_guard_enabled", bool(payload["focus_guard_enabled"]))
        if "proactive_enabled" in payload:
            val = bool(payload["proactive_enabled"])
            self.memory.set_state("proactive_enabled", val)
            updates["ENABLE_PROACTIVE_COMPANION"] = "true" if val else "false"

        for js_key, env_key in (
            ("activity_poll_seconds", "ACTIVITY_POLL_SECONDS"),
            ("focus_break_minutes", "FOCUS_BREAK_MINUTES"),
            ("proactive_check_interval_sec", "PROACTIVE_CHECK_INTERVAL_SEC"),
            ("proactive_cooldown_minutes", "PROACTIVE_COOLDOWN_MINUTES"),
        ):
            if js_key in payload:
                updates[env_key] = str(int(payload[js_key]))

        if updates:
            update_env_values(updates, env_path=self._env_path)

        autostart_msg = ""
        if "autostart_enabled" in payload:
            want = bool(payload["autostart_enabled"])
            if want != is_autostart_enabled():
                _, autostart_msg = set_autostart_enabled(want)

        self.memory.set_state("config_version", int(self.memory.get_state("config_version", 0) or 0) + 1)
        self.reload_settings()
        return {"ok": True, "message": autostart_msg or "Pengaturan umum tersimpan & diterapkan."}

    def save_api(self, payload: dict[str, Any]) -> dict[str, Any]:
        updates: dict[str, str] = {}
        if "llm_base_url" in payload:
            updates["LLM_BASE_URL"] = str(payload["llm_base_url"]).strip().rstrip("/")
        if "llm_model" in payload:
            updates["LLM_MODEL"] = str(payload["llm_model"]).strip()
        if "reasoning_effort" in payload:
            updates["REASONING_EFFORT"] = str(payload["reasoning_effort"]).strip()
        if "max_agent_steps" in payload:
            updates["MAX_AGENT_STEPS"] = str(max(1, min(20, int(payload["max_agent_steps"]))))
        if "llm_api_key" in payload:
            raw_key = str(payload["llm_api_key"]).strip()
            if raw_key:
                updates["LLM_API_KEY"] = raw_key
        if updates:
            update_env_values(updates, env_path=self._env_path)
            self.memory.set_state("config_version", int(self.memory.get_state("config_version", 0) or 0) + 1)
        self.reload_settings()
        return {"ok": True, "message": "Pengaturan API disimpan ke .env & diterapkan."}

    def save_security(self, payload: dict[str, Any]) -> dict[str, Any]:
        updates: dict[str, str] = {}
        if "auto_allow_actions" in payload:
            val = bool(payload["auto_allow_actions"])
            self.memory.set_state("auto_allow_actions", val)
            updates["AUTO_ALLOW_ACTIONS"] = "true" if val else "false"
        if "enable_gui_actions" in payload:
            updates["ENABLE_GUI_ACTIONS"] = "true" if bool(payload["enable_gui_actions"]) else "false"
        if "proactive_allow_vision" in payload:
            updates["PROACTIVE_ALLOW_VISION"] = "true" if bool(payload["proactive_allow_vision"]) else "false"
        if updates:
            update_env_values(updates, env_path=self._env_path)
            self.memory.set_state("config_version", int(self.memory.get_state("config_version", 0) or 0) + 1)
        self.reload_settings()
        return {"ok": True, "message": "Pengaturan keamanan disimpan & aktif."}

    def test_api(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.reload_settings()
        base_url = str(payload.get("llm_base_url") or self.settings.llm_base_url).strip().rstrip("/")
        model = str(payload.get("llm_model") or self.settings.llm_model).strip()
        api_key = str(payload.get("llm_api_key") or self.settings.llm_api_key).strip()
        effort = str(payload.get("reasoning_effort", self.settings.reasoning_effort)).strip()
        if not api_key:
            return {"ok": False, "message": "LLM_API_KEY kosong."}
        try:
            temp = Settings(
                llm_base_url=base_url,
                llm_api_key=api_key,
                llm_model=model,
                reasoning_effort=effort,
            )
            res = LLMClient(temp, timeout=25.0).chat("Balas 2 kata: Koneksi OK.", max_tokens=1536, temperature=0.0)
            return {
                "ok": True,
                "message": f"OK ({res.elapsed_sec:.2f}s · r:{res.reasoning_tokens or 0}) — {res.content[:90]}",
            }
        except Exception as exc:
            return {"ok": False, "message": f"{type(exc).__name__}: {exc}"}

    def get_soul(self) -> str:
        return (
            self.memory.soul_path.read_text(encoding="utf-8", errors="replace")
            if self.memory.soul_path.exists()
            else ""
        )

    def save_soul(self, text: str) -> dict[str, Any]:
        self.memory.soul_path.write_text(str(text), encoding="utf-8")
        return {"ok": True, "message": "SOUL.md tersimpan & langsung aktif."}

    def get_memory_md(self) -> str:
        return (
            self.memory.memory_md_path.read_text(encoding="utf-8", errors="replace")
            if self.memory.memory_md_path.exists()
            else ""
        )

    def save_memory_md(self, text: str) -> dict[str, Any]:
        self.memory.memory_md_path.write_text(str(text), encoding="utf-8")
        return {"ok": True, "message": "MEMORY.md tersimpan & langsung aktif."}

    def forget_topic(self, topic: str) -> dict[str, Any]:
        cleaned = str(topic or "").strip()
        if not cleaned:
            return {"ok": False, "message": "Topik kosong.", "counts": {}}
        counts = self.memory.memory_forget(cleaned)
        self.memory.record_audit("memory", "memory_forget", cleaned, "ALLOWED", "OK", str(counts))
        total = sum(counts.values())
        return {
            "ok": True,
            "counts": counts,
            "total": total,
            "memory_md": self.get_memory_md(),
            "message": f"Dihapus {total} item soal '{cleaned}'.",
        }

    def get_today_and_audit(self) -> dict[str, Any]:
        summary, md = compute_daily_worklog(self.memory)
        rems = [
            {"id": r.id, "text": r.text, "due_at": r.due_at[5:16].replace("T", " "), "status": r.status}
            for r in list_reminders(self.memory, status="pending", limit=12)
        ]
        acts = [
            {
                "time": e.created_at[11:16] if len(e.created_at) >= 16 else e.created_at,
                "app": e.app_name,
                "title": e.window_title,
                "monitor": e.monitor_index,
            }
            for e in self.memory.get_recent_activity(limit=16)
        ]
        audits = [
            {
                "time": a.timestamp[11:19] if len(a.timestamp) >= 19 else a.timestamp,
                "agent": a.agent,
                "tool": a.tool,
                "target": a.target,
                "decision": a.decision,
                "status": a.status,
                "detail": a.detail,
            }
            for a in self.memory.get_recent_audit(limit=60)
        ]
        return {
            "worklog_summary": summary,
            "worklog_markdown": md,
            "reminders": rems,
            "recent_activity": acts,
            "audit_log": audits,
        }

    def open_file(self, kind: str) -> dict[str, Any]:
        mapping = {
            "soul": self.memory.soul_path,
            "memory": self.memory.memory_md_path,
            "mcp": self.settings.mcp_config_path,
        }
        target = mapping.get(kind)
        if target is None or not target.exists():
            return {"ok": False, "message": f"File '{kind}' tidak ditemukan."}
        try:
            os.startfile(str(target))
            return {"ok": True, "message": f"Membuka {target.name}."}
        except OSError as exc:
            return {"ok": False, "message": str(exc)}
