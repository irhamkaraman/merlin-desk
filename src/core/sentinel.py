"""Sentinel Middleware — Privacy redaction, OTP/URL/JWT scrubbing, and MCP read-only gate."""

from __future__ import annotations

import re

# Ordered from most specific (URLs/keys/JWT) to broader (OTP/passwords)
_SCRUB_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    # Magic links / password reset URLs with sensitive query tokens
    (
        "[REDACTED_URL]",
        re.compile(
            r"https?://\S*(?:reset[-_]?password|forgot[-_]?password|magic[-_]?link|"
            r"[?&](?:token|code|auth|reset|magic|otp)=[^&\s]+)\S*",
            re.I,
        ),
    ),
    # Private key PEM blocks
    (
        "[REDACTED_SECRET]",
        re.compile(r"-----BEGIN\s+[A-Z ]+PRIVATE\s+KEY-----[\s\S]*?-----END\s+[A-Z ]+PRIVATE\s+KEY-----", re.I),
    ),
    # JWT tokens (header.payload.signature starting with eyJ)
    (
        "[REDACTED_TOKEN]",
        re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    ),
    # Authorization Bearer tokens
    (
        "Bearer [REDACTED_TOKEN]",
        re.compile(r"\bBearer\s+[A-Za-z0-9._\-+/=]{12,}\b", re.I),
    ),
    # Common cloud & LLM API keys
    (
        "[REDACTED_TOKEN]",
        re.compile(
            r"\b(?:sk-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,}|"
            r"gh[pousr]_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9\-]{16,}|"
            r"AKIA[0-9A-Z]{16})\b"
        ),
    ),
    # Explicit password / secret / api_key assignments
    (
        r"\1=[REDACTED_SECRET]",
        re.compile(
            r"\b(password|passwd|pwd|api[_-]?key|secret|client_secret|access_token)\s*[:=]\s*['\"]?[^\s'\";,]{4,}['\"]?",
            re.I,
        ),
    ),
    # 4-8 digit OTP / verification codes near OTP context words
    (
        r"\1[REDACTED_OTP]",
        re.compile(
            r"(\b(?:otp|kode\s+verifikasi|verification\s+code|security\s+code|kode\s+otp|pin)\b[^\d\n]{0,20})\b\d{4,8}\b",
            re.I,
        ),
    ),
)

_MCP_READ_PREFIXES: tuple[str, ...] = (
    "list", "get", "read", "search", "find", "fetch", "status", "query", "describe", "show", "check", "view",
)
_MCP_WRITE_KEYWORDS: tuple[str, ...] = (
    "write", "edit", "delete", "remove", "drop", "create", "send", "exec",
    "run", "post", "update", "put", "patch", "modify", "kill", "restart",
    "deploy", "install", "uninstall", "upload", "overwrite", "clear", "purge",
)


def scrub_sensitive_text(text: str) -> str:
    """Redact API keys, Bearer/JWT tokens, OTPs, reset URLs, and passwords."""
    if not text:
        return text
    cleaned = text
    for replacement, pattern in _SCRUB_RULES:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def contains_sensitive_data(text: str) -> bool:
    """Return True if scrub_sensitive_text modified any part of text."""
    if not text:
        return False
    return scrub_sensitive_text(text) != text


def is_mcp_tool_allowed_readonly(raw_tool_name: str) -> tuple[bool, str]:
    """Least-privilege gate for MCP servers marked read_only=true.

    Allows strictly read-oriented tools and blocks write/delete/exec-like tools.
    """
    name = (raw_tool_name or "").strip().lower()
    if not name:
        return False, "Nama MCP tool kosong."

    tokens = [t for t in re.split(r"[^a-z0-9]+", name) if t]
    for bad in _MCP_WRITE_KEYWORDS:
        if bad in tokens or name.startswith(bad):
            return False, f"Diblokir mode read_only MCP (mengandung operasi tulis/ubah: '{bad}')."

    for good in _MCP_READ_PREFIXES:
        if good in tokens or name.startswith(good):
            return True, f"Diizinkan mode read_only MCP ('{good}')."

    return False, f"Diblokir mode read_only MCP (tool '{raw_tool_name}' tidak teridentifikasi sebagai read-only)."
