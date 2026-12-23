"""Configuration loader for MerlinDesk (.env based)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(value: str | None, default: int, *, minimum: int = 1, maximum: int | None = None) -> int:
    if value is None or not value.strip():
        return default
    parsed = int(value.strip())
    if parsed < minimum:
        return minimum
    if maximum is not None and parsed > maximum:
        return maximum
    return parsed


def normalize_base_url(raw_url: str) -> str:
    """Ensure LLM_BASE_URL is clean and does not end with /chat/completions."""
    url = raw_url.strip().rstrip("/")
    for suffix in ("/chat/completions", "/completions"):
        if url.endswith(suffix):
            url = url[: -len(suffix)].rstrip("/")
    return url


@dataclass(frozen=True)
class Settings:
    llm_base_url: str
    llm_api_key: str
    llm_model: str
    max_image_width: int = 1280
    image_quality: int = 75
    image_format: str = "JPEG"
    memory_db_path: Path = PROJECT_ROOT / "data" / "merlin_memory.db"
    memory_md_path: Path = PROJECT_ROOT / "MEMORY.md"
    mcp_config_path: Path = PROJECT_ROOT / "mcp_servers.json"
    enable_gui_actions: bool = True
    require_action_confirm: bool = True
    auto_allow_actions: bool = False
    kill_switch_hotkey: str = "Ctrl+Alt+Esc"
    max_agent_steps: int = 6
    reasoning_effort: str = "minimal"
    enable_activity_watcher: bool = True
    activity_poll_seconds: int = 10
    activity_retention_days: int = 14
    focus_break_minutes: int = 60
    focus_idle_reset_minutes: int = 3
    focus_cooldown_minutes: int = 20
    enable_startup_brief: bool = True
    enable_proactive_companion: bool = True
    proactive_check_interval_sec: int = 120
    proactive_cooldown_minutes: int = 15
    proactive_allow_vision: bool = False

    def resolve_path(self, raw_path: str | Path) -> Path:
        path = Path(raw_path)
        return path if path.is_absolute() else (PROJECT_ROOT / path)

    @property
    def is_api_key_configured(self) -> bool:
        key = self.llm_api_key.strip()
        return bool(key) and key != "sk-your-api-key-here"

    def masked_api_key(self) -> str:
        key = self.llm_api_key.strip()
        if not key:
            return "(empty)"
        if len(key) <= 10:
            return "***"
        return f"{key[:6]}...{key[-4:]}"


def load_settings(env_path: Path | str | None = None) -> Settings:
    """Load settings from .env file and environment variables."""
    target_env = Path(env_path) if env_path else (PROJECT_ROOT / ".env")
    if target_env.exists():
        load_dotenv(dotenv_path=target_env, override=False)

    base_url = normalize_base_url(os.getenv("LLM_BASE_URL", "https://token.sensenova.ai/v1"))
    api_key = os.getenv("LLM_API_KEY", "").strip()
    model = os.getenv("LLM_MODEL", "sensenova-6.8-flash-lite").strip()

    image_format = os.getenv("IMAGE_FORMAT", "JPEG").strip().upper()
    if image_format not in {"JPEG", "WEBP"}:
        image_format = "JPEG"

    raw_db = Path(os.getenv("MEMORY_DB_PATH", "data/merlin_memory.db"))
    raw_md = Path(os.getenv("MEMORY_MD_PATH", "MEMORY.md"))
    raw_mcp = Path(os.getenv("MCP_CONFIG_PATH", "mcp_servers.json"))

    db_path = raw_db if raw_db.is_absolute() else (PROJECT_ROOT / raw_db)
    md_path = raw_md if raw_md.is_absolute() else (PROJECT_ROOT / raw_md)
    mcp_path = raw_mcp if raw_mcp.is_absolute() else (PROJECT_ROOT / raw_mcp)

    return Settings(
        llm_base_url=base_url,
        llm_api_key=api_key,
        llm_model=model,
        max_image_width=_parse_int(os.getenv("MAX_IMAGE_WIDTH"), 1280, minimum=320, maximum=4096),
        image_quality=_parse_int(os.getenv("IMAGE_QUALITY"), 75, minimum=20, maximum=95),
        image_format=image_format,
        memory_db_path=db_path,
        memory_md_path=md_path,
        mcp_config_path=mcp_path,
        enable_gui_actions=_parse_bool(os.getenv("ENABLE_GUI_ACTIONS"), True),
        require_action_confirm=_parse_bool(os.getenv("REQUIRE_ACTION_CONFIRM"), True),
        auto_allow_actions=_parse_bool(os.getenv("AUTO_ALLOW_ACTIONS"), False),
        kill_switch_hotkey=os.getenv("KILL_SWITCH_HOTKEY", "Ctrl+Alt+Esc").strip() or "Ctrl+Alt+Esc",
        max_agent_steps=_parse_int(os.getenv("MAX_AGENT_STEPS"), 6, minimum=1, maximum=20),
        reasoning_effort=os.getenv("REASONING_EFFORT", "minimal").strip(),
        enable_activity_watcher=_parse_bool(os.getenv("ENABLE_ACTIVITY_WATCHER"), True),
        activity_poll_seconds=_parse_int(os.getenv("ACTIVITY_POLL_SECONDS"), 10, minimum=2, maximum=300),
        activity_retention_days=_parse_int(os.getenv("ACTIVITY_RETENTION_DAYS"), 14, minimum=1, maximum=365),
        focus_break_minutes=_parse_int(os.getenv("FOCUS_BREAK_MINUTES"), 60, minimum=5, maximum=240),
        focus_idle_reset_minutes=_parse_int(os.getenv("FOCUS_IDLE_RESET_MINUTES"), 3, minimum=1, maximum=30),
        focus_cooldown_minutes=_parse_int(os.getenv("FOCUS_COOLDOWN_MINUTES"), 20, minimum=1, maximum=120),
        enable_startup_brief=_parse_bool(os.getenv("ENABLE_STARTUP_BRIEF"), True),
        enable_proactive_companion=_parse_bool(os.getenv("ENABLE_PROACTIVE_COMPANION"), True),
        proactive_check_interval_sec=_parse_int(os.getenv("PROACTIVE_CHECK_INTERVAL_SEC"), 120, minimum=15, maximum=900),
        proactive_cooldown_minutes=_parse_int(os.getenv("PROACTIVE_COOLDOWN_MINUTES"), 15, minimum=1, maximum=120),
        proactive_allow_vision=_parse_bool(os.getenv("PROACTIVE_ALLOW_VISION"), False),
    )


def update_env_values(updates: dict[str, str], env_path: Path | str | None = None) -> Path:
    """Safely update key=value pairs in .env while preserving comments and other keys."""
    target = Path(env_path) if env_path else (PROJECT_ROOT / ".env")
    if not target.exists():
        example = PROJECT_ROOT / ".env.example"
        lines = example.read_text(encoding="utf-8", errors="replace").splitlines() if example.exists() else []
    else:
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()

    remaining = {str(k).strip(): str(v).replace("\r", "").replace("\n", "") for k, v in updates.items()}
    new_lines: list[str] = []
    for ln in lines:
        stripped = ln.strip()
        if not stripped or stripped.startswith("#") or "=" not in ln:
            new_lines.append(ln)
            continue
        key = ln.split("=", 1)[0].strip()
        if key in remaining:
            new_lines.append(f"{key}={remaining.pop(key)}")
        else:
            new_lines.append(ln)

    for key, val in remaining.items():
        new_lines.append(f"{key}={val}")

    target.write_text("\n".join(new_lines).rstrip() + "\n", encoding="utf-8")
    # Update current process env so subsequent load_settings() sees updated values immediately
    for k, v in updates.items():
        os.environ[str(k).strip()] = str(v).replace("\r", "").replace("\n", "")
    return target
