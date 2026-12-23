"""Event-driven clipboard error watcher (QClipboard.dataChanged, 0% CPU polling)."""

from __future__ import annotations

import re

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from src.core.sentinel import contains_sensitive_data

# Patterns indicating a terminal/code error worth offering help for
_ERROR_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"Traceback \(most recent call last\)", re.I),
    re.compile(r"\bWinError\s+\d+\b", re.I),
    re.compile(
        r"\b(Exception|TypeError|ValueError|KeyError|AttributeError|IndexError|"
        r"SyntaxError|ImportError|ModuleNotFoundError|FileNotFoundError|"
        r"RuntimeError|PermissionError|ZeroDivisionError|NameError|OSError)\s*:",
        re.I,
    ),
    re.compile(r"\bnpm ERR!\b", re.I),
    re.compile(r"\bFAILED\b.*::|\bAssertionError\b", re.I),
    re.compile(r"\bexit code\s+[1-9]\d*\b", re.I),
    re.compile(r"\bCommand exited with code\s+[1-9]\d*\b", re.I),
)

def contains_secret(text: str) -> bool:
    """Return True if clipboard text appears to contain API keys, tokens, OTPs, reset URLs, or passwords."""
    return contains_sensitive_data(text)


def detect_error_snippet(text: str) -> str | None:
    """Inspect clipboard text and return a short 1-line error summary, or None if not an error/secret."""
    raw = (text or "").strip()
    if len(raw) < 10 or len(raw) > 25000:
        return None
    if contains_secret(raw):
        return None

    matched = any(p.search(raw) for p in _ERROR_PATTERNS)
    if not matched:
        return None

    # Prefer the most informative error line (last matching non-empty line, else first line)
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    best = lines[0] if lines else ""
    for ln in reversed(lines):
        if any(p.search(ln) for p in _ERROR_PATTERNS):
            best = ln
            break
    if len(best) > 90:
        best = best[:87] + "..."
    return best


class ClipboardWatcher(QObject):
    """Listens to QClipboard.dataChanged without polling."""

    error_detected = Signal(str, str)  # (short_summary, full_text_capped)

    def __init__(self, *, enabled: bool = True, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._enabled = bool(enabled)
        self._last_seen = ""
        self._connected = False

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)

    def start(self) -> bool:
        app = QApplication.instance()
        if app is None or self._connected:
            return self._connected
        cb = app.clipboard()
        if cb is None:
            return False
        cb.dataChanged.connect(self._on_data_changed)
        self._connected = True
        return True

    def stop(self) -> None:
        if not self._connected:
            return
        app = QApplication.instance()
        if app is not None:
            try:
                app.clipboard().dataChanged.disconnect(self._on_data_changed)
            except (TypeError, RuntimeError):
                pass
        self._connected = False

    def _on_data_changed(self) -> None:
        if not self._enabled:
            return
        app = QApplication.instance()
        if app is None:
            return
        text = app.clipboard().text() or ""
        if not text or text == self._last_seen:
            return
        self._last_seen = text
        summary = detect_error_snippet(text)
        if summary:
            capped = text[:3500]
            self.error_detected.emit(summary, capped)
