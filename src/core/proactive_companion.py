"""Proactive Ambient Companion — 2-Tier Smart Trigger (0-token detector + 1x cheap JSON LLM)."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Any, Callable

from src.core.sentinel import contains_sensitive_data
from src.memory.store import ActivityEntry, MemoryStore

_JSON_OBJ_RE = re.compile(r"\{[\s\S]*\}")

# Quiet guard: meetings, login, banking, password managers, private browsing
_MEETING_KEYWORDS: tuple[str, ...] = (
    "zoom", "google meet", "meet.google", "microsoft teams", "teams.exe",
    "webex", "skype", "discord - call",
)
_SENSITIVE_KEYWORDS: tuple[str, ...] = (
    "login", "sign in", "signin", "log in", "password", "otp", "2fa", "mfa",
    "verifikasi", "bank", "bca", "mandiri", "bri", "bni", "cimb", "jenius",
    "paypal", "stripe", "checkout", "pembayaran", "incognito", "inprivate",
    "bitwarden", "1password", "keepass", "lastpass",
)

# Tier 1 signal matchers
_AI_CHAT_KEYWORDS: tuple[str, ...] = (
    "chatgpt", "claude", "gemini", "perplexity", "copilot", "grok", "deepseek",
)
_IDE_DOC_KEYWORDS: tuple[str, ...] = (
    "code.exe", "visual studio code", "powershell", "windowsterminal", "terminal",
    "word", "excel", "winword", "acrobat", "pdf", "notion", "obsidian",
)
_MEDIA_KEYWORDS: tuple[str, ...] = (
    "netflix", "vlc", "youtube", "prime video", "disney+", "disney plus",
    "media player", "hotstar", "plex", "spotify", "mpv",
)
_DEEP_WORK_KEYWORDS: tuple[str, ...] = (
    "code.exe", "visual studio code", "powershell", "windowsterminal",
    "winword", "word", "excel", "pdf", "acrobat", "pycharm",
)


@dataclass(frozen=True)
class ProactiveSignal:
    trigger_type: str  # "ai_chat_struggle" | "media_relax" | "deep_work_stuck" | "welcome_back" | "general_context"
    app_name: str
    window_title: str
    duration_min: int
    detail: str


@dataclass(frozen=True)
class ProactiveMessage:
    should_speak: bool
    message: str
    suggested_prompt: str | None = None


def is_quiet_window(app_name: str, window_title: str) -> bool:
    """Return True if window is a meeting, login/banking page, private tab, or contains secrets."""
    combined = f"{app_name} {window_title}".lower()
    if any(k in combined for k in _MEETING_KEYWORDS):
        return True
    if any(k in combined for k in _SENSITIVE_KEYWORDS):
        return True
    if contains_sensitive_data(window_title):
        return True
    return False


def _matches_any(text: str, keywords: tuple[str, ...]) -> bool:
    low = text.lower()
    return any(k in low for k in keywords)


def detect_proactive_signal(
    *,
    app_name: str,
    window_title: str,
    window_duration_min: int,
    recent_activity: list[ActivityEntry],
    just_returned_from_idle: bool = False,
    force: bool = False,
) -> ProactiveSignal | None:
    """Tier 1 (0 token): detect a meaningful ambient trigger from window & activity metadata."""
    title = (window_title or "").strip()
    app = (app_name or "").strip()
    if not title and not app:
        return None
    if not force and is_quiet_window(app, title):
        return None

    combined = f"{app} {title}"

    # 1. Welcome back after >= 5 min idle
    if just_returned_from_idle:
        return ProactiveSignal(
            trigger_type="welcome_back",
            app_name=app,
            window_title=title,
            duration_min=0,
            detail="User baru kembali setelah jeda >= 5 menit.",
        )

    # 2. AI chat struggle (long time in ChatGPT/Claude/Gemini OR >=3 IDE<->AI switches)
    is_ai_chat = _matches_any(combined, _AI_CHAT_KEYWORDS)
    if is_ai_chat:
        switches = 0
        prev_kind: str | None = None
        for entry in recent_activity[:10]:
            e_comb = f"{entry.app_name} {entry.window_title}"
            kind = "ai" if _matches_any(e_comb, _AI_CHAT_KEYWORDS) else (
                "work" if _matches_any(e_comb, _IDE_DOC_KEYWORDS) else "other"
            )
            if kind in {"ai", "work"}:
                if prev_kind and prev_kind != kind:
                    switches += 1
                prev_kind = kind
        if window_duration_min >= 5 or switches >= 3:
            return ProactiveSignal(
                trigger_type="ai_chat_struggle",
                app_name=app,
                window_title=title,
                duration_min=max(1, window_duration_min),
                detail=f"Bolak-balik AI chat/IDE {switches}x, durasi {window_duration_min} mnt.",
            )

    # 3. Media / relaxing
    if _matches_any(combined, _MEDIA_KEYWORDS):
        return ProactiveSignal(
            trigger_type="media_relax",
            app_name=app,
            window_title=title,
            duration_min=max(1, window_duration_min),
            detail="User sedang menikmati film/video/musik.",
        )

    # 4. Deep work / possibly stuck
    if _matches_any(combined, _DEEP_WORK_KEYWORDS) and window_duration_min >= 15:
        return ProactiveSignal(
            trigger_type="deep_work_stuck",
            app_name=app,
            window_title=title,
            duration_min=window_duration_min,
            detail=f"Aktif {window_duration_min} mnt di jendela kerja yang sama.",
        )

    if force:
        return ProactiveSignal(
            trigger_type="general_context",
            app_name=app,
            window_title=title,
            duration_min=max(0, window_duration_min),
            detail="Uji sapaan proaktif manual oleh Bos.",
        )

    return None


def parse_proactive_json(raw_text: str) -> ProactiveMessage:
    """Safely parse Tier 2 strict JSON response."""
    text = (raw_text or "").strip()
    if not text:
        return ProactiveMessage(should_speak=False, message="", suggested_prompt=None)
    match = _JSON_OBJ_RE.search(text)
    if not match:
        return ProactiveMessage(should_speak=False, message="", suggested_prompt=None)
    try:
        obj = json.loads(match.group(0))
    except json.JSONDecodeError:
        return ProactiveMessage(should_speak=False, message="", suggested_prompt=None)
    if not isinstance(obj, dict):
        return ProactiveMessage(should_speak=False, message="", suggested_prompt=None)

    should = bool(obj.get("should_speak", False))
    msg = str(obj.get("message") or "").strip()
    sug_raw = obj.get("suggested_prompt")
    sug = str(sug_raw).strip() if isinstance(sug_raw, str) and sug_raw.strip() else None
    if not msg:
        return ProactiveMessage(should_speak=False, message="", suggested_prompt=None)
    return ProactiveMessage(should_speak=should, message=msg, suggested_prompt=sug)


class ProactiveCompanion:
    """Stateful ambient companion managing cooldown, quiet guard, and Tier 2 generation."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        cooldown_minutes: int = 15,
        recent_prompt_quiet_sec: int = 180,
        idle_welcome_threshold_sec: int = 300,
        allow_vision: bool = False,
        clock_fn: Callable[[], float] | None = None,
    ) -> None:
        self._enabled = bool(enabled)
        self.cooldown_seconds = max(60, int(cooldown_minutes) * 60)
        self.recent_prompt_quiet_sec = max(0, int(recent_prompt_quiet_sec))
        self.idle_welcome_threshold_sec = max(60, int(idle_welcome_threshold_sec))
        self.allow_vision = bool(allow_vision)
        self._clock = clock_fn or time.monotonic

        self._last_spoke_at: float | None = None
        self._last_user_prompt_at: float | None = None
        self._was_idle_long = False
        self._current_win_key: str = ""
        self._current_win_since: float = self._clock()

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)

    def note_user_prompt(self) -> None:
        self._last_user_prompt_at = self._clock()

    def note_spoke(self) -> None:
        self._last_spoke_at = self._clock()

    def update_idle_state(self, idle_seconds: float) -> bool:
        """Update idle tracker; returns True once when user returns from >= 5 min idle."""
        if idle_seconds >= self.idle_welcome_threshold_sec:
            self._was_idle_long = True
            return False
        if self._was_idle_long and idle_seconds < 30.0:
            self._was_idle_long = False
            return True
        return False

    def update_window_duration_min(self, app_name: str, window_title: str) -> int:
        key = f"{app_name.lower()}|{window_title.lower()[:60]}"
        now = self._clock()
        if key != self._current_win_key:
            self._current_win_key = key
            self._current_win_since = now
            return 0
        return int((now - self._current_win_since) // 60.0)

    def is_quiet_now(self, app_name: str, window_title: str, *, force: bool = False) -> bool:
        if force:
            return is_quiet_window(app_name, window_title)
        if not self._enabled:
            return True
        now = self._clock()
        if self._last_spoke_at is not None and (now - self._last_spoke_at) < self.cooldown_seconds:
            return True
        if self._last_user_prompt_at is not None and (now - self._last_user_prompt_at) < self.recent_prompt_quiet_sec:
            return True
        if is_quiet_window(app_name, window_title):
            return True
        return False

    def evaluate_tier1(
        self,
        *,
        app_name: str,
        window_title: str,
        idle_seconds: float,
        recent_activity: list[ActivityEntry],
        force: bool = False,
    ) -> ProactiveSignal | None:
        just_returned = self.update_idle_state(idle_seconds)
        dur_min = self.update_window_duration_min(app_name, window_title)
        if self.is_quiet_now(app_name, window_title, force=force):
            return None
        return detect_proactive_signal(
            app_name=app_name,
            window_title=window_title,
            window_duration_min=dur_min,
            recent_activity=recent_activity,
            just_returned_from_idle=just_returned,
            force=force,
        )

    def generate_message(
        self,
        signal: ProactiveSignal,
        *,
        llm_client: Any,
        memory: MemoryStore,
        capture_fn: Callable[[int], tuple[Any, Any]] | None = None,
    ) -> ProactiveMessage:
        """Tier 2: 1x lightweight JSON LLM call generating a natural 1-2 sentence ambient greeting."""
        soul_hint = memory.load_soul(max_chars=450)
        mem_hint = memory.read_memory_md(max_chars=360)
        recent = memory.get_recent_activity(limit=3)
        recent_txt = "\n".join(
            f"- {e.app_name}: {e.window_title[:48]}" for e in recent
        )

        soul_prefix = f"{soul_hint}\n\n" if soul_hint else ""
        sys_prompt = (
            f"{soul_prefix}"
            "Kamu adalah Merlin, companion desktop Windows yang hangat dan ringkas. "
            "Panggil user 'Bos'. Langsung ke inti: MAKSIMAL 1-2 kalimat pendek (≤ 25 kata), "
            "tanpa spekulasi panjang atau basa-basi.\n"
            "Keluarkan JSON valid SAJA tanpa markdown fence:\n"
            '{"should_speak":true|false,"message":"...","suggested_prompt":"...|null"}\n'
            "Set should_speak=false jika konteks tidak perlu disapa. "
            "Jika ada aksi/bantuan spesifik yang cocok, isi suggested_prompt dengan perintah singkat siap eksekusi."
        )
        user_prompt = (
            f"Trigger: {signal.trigger_type}\n"
            f"App: {signal.app_name}\n"
            f"Judul jendela: {signal.window_title[:90]}\n"
            f"Durasi: {signal.duration_min} menit\n"
            f"Detail: {signal.detail}\n"
            + (f"Aktivitas terakhir:\n{recent_txt}\n" if recent_txt else "")
            + (f"Catatan user:\n{mem_hint}\n" if mem_hint else "")
        )

        encoded_img = None
        if self.allow_vision and capture_fn is not None:
            try:
                from src.vision.screen import compress_image_to_base64

                img, _ = capture_fn(1)
                encoded_img = compress_image_to_base64(img, max_width=640, quality=65)
            except Exception:
                encoded_img = None

        # Use 384 max_tokens so SenseNova reasoning_tokens (~60) never truncate short JSON
        resp = llm_client.chat(
            user_prompt,
            encoded_image=encoded_img,
            system_prompt=sys_prompt,
            max_tokens=384,
            temperature=0.5,
        )
        msg = parse_proactive_json(resp.content)
        if msg.should_speak:
            self.note_spoke()
        return msg
