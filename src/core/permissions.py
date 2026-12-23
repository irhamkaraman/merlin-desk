"""Tiered permission engine & lightweight lifecycle hooks (OpenHarness-inspired)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable


class PermissionTier(str, Enum):
    SAFE_READ = "SAFE_READ"
    CONFIRM = "CONFIRM"
    BLOCKED = "BLOCKED"


SAFE_READ_TOOLS: frozenset[str] = frozenset(
    {
        "list_monitors",
        "capture_screen",
        "get_active_window",
        "memory_search",
        "get_recent_activity",
        "focus_window",
    }
)

CONFIRM_TOOLS: frozenset[str] = frozenset(
    {
        "click_at",
        "double_click_at",
        "right_click_at",
        "type_text",
        "type_into_active",
        "press_hotkey",
        "scroll_at",
        "open_app",
        "close_window",
        "run_shell_command",
        "memory_save",
        "memory_forget",
    }
)

# Patterns that must never be executed or typed automatically
_BLOCKED_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("destructive rm -rf command", re.compile(r"\brm\s+-[a-z]*r[a-z]*f|\brm\s+-[a-z]*f[a-z]*r", re.I)),
    ("Windows recursive delete", re.compile(r"\b(del|erase)\s+.*\/[sq]\b|\b(rd|rmdir)\s+.*\/s\b", re.I)),
    ("PowerShell recursive force remove", re.compile(r"\bRemove-Item\b.*(-Recurse|-Force)", re.I)),
    ("Disk format / partition command", re.compile(r"\b(Format-Volume|diskpart|format\s+[a-z]:)\b", re.I)),
    ("System shutdown / reboot command", re.compile(r"\b(shutdown\s+/[sr]|Stop-Computer|Restart-Computer)\b", re.I)),
    ("Registry deletion", re.compile(r"\breg\s+delete\b", re.I)),
    ("Cipher wipe free space", re.compile(r"\bcipher\s+/w:", re.I)),
    ("OpenAI/API secret key pattern", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}")),
    ("Google API key pattern", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}")),
    ("GitHub token pattern", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}")),
    ("Private key block", re.compile(r"BEGIN\s+(RSA|EC|OPENSSH|DSA|PRIVATE)\s+KEY", re.I)),
    ("Explicit password assignment", re.compile(r"\b(password|passwd|api[_-]?key|secret)\s*[:=]\s*\S{4,}", re.I)),
)

# Dangerous hotkeys (blocked unless explicitly done by user manually)
_BLOCKED_HOTKEYS: frozenset[str] = frozenset(
    {
        "ctrl+alt+del",
        "ctrl+alt+delete",
    }
)

BeforeHook = Callable[[str, dict[str, Any]], None]
AfterHook = Callable[[str, dict[str, Any], str], None]


@dataclass(frozen=True)
class PermissionDecision:
    tier: PermissionTier
    allowed: bool
    needs_confirmation: bool
    reason: str


class PermissionManager:
    """Evaluates tool calls against tiered rules and runs thin before/after hooks."""

    def __init__(
        self,
        *,
        enable_gui_actions: bool = True,
        require_action_confirm: bool = True,
        auto_allow_actions: bool = False,
    ) -> None:
        self.enable_gui_actions = bool(enable_gui_actions)
        self.require_action_confirm = bool(require_action_confirm)
        self.auto_allow_actions = bool(auto_allow_actions)
        self._before_hooks: list[BeforeHook] = []
        self._after_hooks: list[AfterHook] = []
        self._mcp_tool_tiers: dict[str, PermissionTier] = {}

    def set_auto_allow(self, enabled: bool) -> None:
        """Toggle Auto Allow live (BLOCKED Sentinel rules remain strictly enforced)."""
        self.auto_allow_actions = bool(enabled)

    def register_mcp_tool(self, name: str, tier: PermissionTier = PermissionTier.CONFIRM) -> None:
        self._mcp_tool_tiers[name] = tier

    def add_before_hook(self, hook: BeforeHook) -> None:
        self._before_hooks.append(hook)

    def add_after_hook(self, hook: AfterHook) -> None:
        self._after_hooks.append(hook)

    def run_before_hooks(self, tool_name: str, args: dict[str, Any]) -> None:
        for hook in self._before_hooks:
            hook(tool_name, args)

    def run_after_hooks(self, tool_name: str, args: dict[str, Any], result: str) -> None:
        for hook in self._after_hooks:
            hook(tool_name, args, result)

    def _scan_blocked_content(self, tool_name: str, args: dict[str, Any]) -> str | None:
        if tool_name == "press_hotkey":
            keys = args.get("keys", [])
            if isinstance(keys, list):
                combo = "+".join(str(k).strip().lower() for k in keys)
            else:
                combo = str(keys).strip().lower()
            if combo in _BLOCKED_HOTKEYS:
                return f"Hotkey '{combo}' diblokir demi keamanan."

        # Check all string arguments for dangerous commands or credentials
        strings_to_check: list[str] = []
        for key, value in args.items():
            if isinstance(value, str):
                strings_to_check.append(value)
            elif isinstance(value, list):
                strings_to_check.extend(str(item) for item in value)
        combined = " ".join(strings_to_check)
        for label, pattern in _BLOCKED_PATTERNS:
            if pattern.search(combined):
                return f"Diblokir ({label})."
        return None

    def evaluate(self, tool_name: str, args: dict[str, Any] | None = None) -> PermissionDecision:
        params = args or {}

        blocked_reason = self._scan_blocked_content(tool_name, params)
        if blocked_reason:
            return PermissionDecision(
                tier=PermissionTier.BLOCKED,
                allowed=False,
                needs_confirmation=False,
                reason=blocked_reason,
            )

        if tool_name in SAFE_READ_TOOLS:
            return PermissionDecision(
                tier=PermissionTier.SAFE_READ,
                allowed=True,
                needs_confirmation=False,
                reason="Aksi baca-saja (otomatis diizinkan).",
            )

        if tool_name in CONFIRM_TOOLS:
            if tool_name not in {"memory_save", "memory_forget"} and not self.enable_gui_actions:
                return PermissionDecision(
                    tier=PermissionTier.BLOCKED,
                    allowed=False,
                    needs_confirmation=False,
                    reason="ENABLE_GUI_ACTIONS=false di .env.",
                )
            needs_confirm = self.require_action_confirm and (not self.auto_allow_actions)
            if self.auto_allow_actions:
                reason = "Auto Allow aktif (Sentinel BLOCKED tetap berlaku)."
            elif tool_name == "memory_save" and needs_confirm:
                reason = "Simpan fakta ke MEMORY.md memerlukan konfirmasi user."
            elif tool_name == "memory_forget" and needs_confirm:
                reason = "Hapus ingatan dari MEMORY.md & SQLite memerlukan konfirmasi user."
            else:
                reason = "Aksi GUI memerlukan konfirmasi user." if needs_confirm else "Auto-confirm aktif."
            return PermissionDecision(
                tier=PermissionTier.CONFIRM,
                allowed=True,
                needs_confirmation=needs_confirm,
                reason=reason,
            )

        # Registered MCP tool or unknown tool defaults safely to CONFIRM
        mcp_tier = self._mcp_tool_tiers.get(tool_name, PermissionTier.CONFIRM)
        if mcp_tier == PermissionTier.SAFE_READ:
            return PermissionDecision(
                tier=PermissionTier.SAFE_READ,
                allowed=True,
                needs_confirmation=False,
                reason="MCP tool ditandai baca-saja.",
            )
        if mcp_tier == PermissionTier.BLOCKED:
            return PermissionDecision(
                tier=PermissionTier.BLOCKED,
                allowed=False,
                needs_confirmation=False,
                reason=f"Tool '{tool_name}' diblokir.",
            )
        return PermissionDecision(
            tier=PermissionTier.CONFIRM,
            allowed=True,
            needs_confirmation=True,
            reason="Tool eksternal/MCP memerlukan konfirmasi user.",
        )
