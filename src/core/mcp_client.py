"""Lazy MCP client wrapper that adds zero overhead when no servers are enabled."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.core.permissions import PermissionManager, PermissionTier
from src.core.sentinel import is_mcp_tool_allowed_readonly


@dataclass(frozen=True)
class MCPServerConfig:
    name: str
    command: str
    args: list[str]
    env: dict[str, str]
    enabled: bool = False
    permission_tier: PermissionTier = PermissionTier.CONFIRM
    read_only: bool = True


@dataclass(frozen=True)
class MCPToolSpec:
    server_name: str
    raw_name: str
    namespaced_name: str
    description: str
    input_schema: dict[str, Any]
    permission_tier: PermissionTier


def load_mcp_configs(config_path: Path | str) -> list[MCPServerConfig]:
    """Parse mcp_servers.json safely without importing heavy MCP runtime."""
    path = Path(config_path)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []

    servers_raw = data.get("servers", {})
    if not isinstance(servers_raw, dict):
        return []

    configs: list[MCPServerConfig] = []
    for name, spec in servers_raw.items():
        if not isinstance(spec, dict):
            continue
        command = str(spec.get("command", "")).strip()
        if not command:
            continue
        raw_tier = str(spec.get("permission_tier", "CONFIRM")).upper()
        try:
            tier = PermissionTier(raw_tier)
        except ValueError:
            tier = PermissionTier.CONFIRM
        configs.append(
            MCPServerConfig(
                name=str(name),
                command=command,
                args=[str(a) for a in spec.get("args", [])],
                env={str(k): str(v) for k, v in spec.get("env", {}).items()},
                enabled=bool(spec.get("enabled", False)),
                permission_tier=tier,
                read_only=bool(spec.get("read_only", True)),
            )
        )
    return configs


class LazyMCPClient:
    """Connects to configured stdio MCP servers ONLY if at least one is enabled."""

    def __init__(self, config_path: Path | str, *, audit_store: Any = None) -> None:
        self.config_path = Path(config_path)
        self._audit_store = audit_store
        self._configs = load_mcp_configs(self.config_path)
        self._enabled_configs = [c for c in self._configs if c.enabled]
        self._connected = False
        self._tools: dict[str, MCPToolSpec] = {}

    def set_audit_store(self, store: Any) -> None:
        self._audit_store = store

    def _evaluate_readonly_gate(self, cfg: MCPServerConfig, raw_name: str) -> tuple[PermissionTier, str]:
        if cfg.read_only:
            allowed, reason = is_mcp_tool_allowed_readonly(raw_name)
            if not allowed:
                return PermissionTier.BLOCKED, reason
            return PermissionTier.SAFE_READ, reason
        return cfg.permission_tier, "Server MCP non-read_only."

    @property
    def configured_servers(self) -> list[MCPServerConfig]:
        return list(self._configs)

    @property
    def enabled_servers(self) -> list[MCPServerConfig]:
        return list(self._enabled_configs)

    @property
    def has_enabled_servers(self) -> bool:
        return bool(self._enabled_configs)

    @property
    def is_connected(self) -> bool:
        return self._connected

    def refresh_config(self) -> None:
        self._configs = load_mcp_configs(self.config_path)
        self._enabled_configs = [c for c in self._configs if c.enabled]
        self._connected = False
        self._tools.clear()

    def discover_tools(self, permissions: PermissionManager | None = None) -> list[MCPToolSpec]:
        """Lazily discover tools from enabled MCP servers (no-op when none enabled)."""
        if not self._enabled_configs:
            self._connected = False
            self._tools.clear()
            return []

        return asyncio.run(self._async_discover_tools(permissions))

    async def _async_discover_tools(
        self, permissions: PermissionManager | None = None
    ) -> list[MCPToolSpec]:
        # Deferred import keeps idle RAM lean when no MCP server is active
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        discovered: list[MCPToolSpec] = []
        self._tools.clear()

        for cfg in self._enabled_configs:
            params = StdioServerParameters(
                command=cfg.command,
                args=cfg.args,
                env=cfg.env or None,
            )
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.list_tools()
                    for tool in getattr(result, "tools", []):
                        ns_name = f"mcp__{cfg.name}__{tool.name}"
                        schema = getattr(tool, "inputSchema", None) or {
                            "type": "object",
                            "properties": {},
                        }
                        effective_tier, gate_reason = self._evaluate_readonly_gate(cfg, tool.name)
                        spec = MCPToolSpec(
                            server_name=cfg.name,
                            raw_name=tool.name,
                            namespaced_name=ns_name,
                            description=str(getattr(tool, "description", "") or ""),
                            input_schema=schema,
                            permission_tier=effective_tier,
                        )
                        self._tools[ns_name] = spec
                        discovered.append(spec)
                        if permissions is not None:
                            permissions.register_mcp_tool(ns_name, effective_tier)
                        if effective_tier == PermissionTier.BLOCKED and self._audit_store is not None:
                            self._audit_store.record_audit("mcp", ns_name, cfg.name, "BLOCKED", "SKIP", gate_reason)

        self._connected = True
        return discovered

    def get_openai_tool_schemas(self) -> list[dict[str, Any]]:
        """Convert discovered MCP tools into OpenAI function-calling tool schemas."""
        schemas: list[dict[str, Any]] = []
        for spec in self._tools.values():
            schemas.append(
                {
                    "type": "function",
                    "function": {
                        "name": spec.namespaced_name,
                        "description": f"[MCP:{spec.server_name}] {spec.description}".strip(),
                        "parameters": spec.input_schema,
                    },
                }
            )
        return schemas

    def has_tool(self, namespaced_name: str) -> bool:
        return namespaced_name in self._tools

    def call_tool(self, namespaced_name: str, arguments: dict[str, Any]) -> str:
        """Execute a discovered MCP tool (permission check must happen before calling)."""
        spec = self._tools.get(namespaced_name)
        if spec is None:
            raise KeyError(f"MCP tool '{namespaced_name}' tidak ditemukan.")
        cfg = next((c for c in self._enabled_configs if c.name == spec.server_name), None)
        if cfg is None:
            raise RuntimeError(f"MCP server '{spec.server_name}' tidak aktif.")
        effective_tier, gate_reason = self._evaluate_readonly_gate(cfg, spec.raw_name)
        if effective_tier == PermissionTier.BLOCKED:
            if self._audit_store is not None:
                self._audit_store.record_audit("mcp", namespaced_name, cfg.name, "BLOCKED", "DENIED", gate_reason)
            raise PermissionError(gate_reason)
        return asyncio.run(self._async_call_tool(cfg, spec.raw_name, arguments))

    @staticmethod
    async def _async_call_tool(
        cfg: MCPServerConfig, raw_name: str, arguments: dict[str, Any]
    ) -> str:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        params = StdioServerParameters(
            command=cfg.command,
            args=cfg.args,
            env=cfg.env or None,
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.call_tool(raw_name, arguments)
                parts: list[str] = []
                for item in getattr(result, "content", []):
                    text = getattr(item, "text", None)
                    parts.append(text if text is not None else str(item))
                return "\n".join(parts).strip() or "(MCP tool selesai tanpa output teks)"
