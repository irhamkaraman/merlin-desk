"""Select-to-Understand / Translate (Ctrl+Alt+X) & Smart Rewrite (Ctrl+Alt+W)."""

from __future__ import annotations

import time
from typing import Callable

import pyautogui
import pyperclip

from src.core.sentinel import contains_sensitive_data, scrub_sensitive_text
from src.vision.screen import get_active_window_info

_MERLIN_TITLES: frozenset[str] = frozenset(
    {"MerlinDesk Poni", "MerlinDesk Bubble", "MerlinDesk Orb", "MerlinDesk Chat", "MerlinDesk — Audit Trail"}
)


def capture_selected_text(
    *,
    copy_fn: Callable[[], None] | None = None,
    get_clip: Callable[[], str] | None = None,
    set_clip: Callable[[str], None] | None = None,
    active_title_fn: Callable[[], str] | None = None,
    settle_sec: float = 0.14,
) -> tuple[str, bool]:
    """Read selected text via Ctrl+C, ALWAYS restoring the user's original clipboard.

    Returns (text, blocked_as_secret). Empty selection returns ("", False) silently.
    """
    title_getter = active_title_fn or (lambda: (get_active_window_info().title if get_active_window_info() else ""))
    if title_getter().strip() in _MERLIN_TITLES:
        return "", False

    read_cb = get_clip or (lambda: pyperclip.paste() or "")
    write_cb = set_clip or pyperclip.copy
    do_copy = copy_fn or (lambda: pyautogui.hotkey("ctrl", "c"))

    prev_clip = ""
    try:
        prev_clip = str(read_cb())
    except Exception:
        prev_clip = ""

    sentinel = f"__MERLIN_SEL_{time.monotonic_ns()}__"
    selected = ""
    try:
        write_cb(sentinel)
        do_copy()
        if settle_sec > 0:
            time.sleep(settle_sec)
        raw = str(read_cb())
        if raw != sentinel:
            selected = raw.strip()
    except Exception:
        selected = ""
    finally:
        try:
            write_cb(prev_clip)
        except Exception:
            pass

    if not selected:
        return "", False
    if contains_sensitive_data(selected):
        return "", True
    return scrub_sensitive_text(selected)[:3500], False


def replace_selected_text(
    new_text: str,
    *,
    paste_fn: Callable[[], None] | None = None,
    get_clip: Callable[[], str] | None = None,
    set_clip: Callable[[str], None] | None = None,
    settle_sec: float = 0.12,
) -> bool:
    """Replace active selection with new_text via clipboard paste, restoring original clipboard."""
    cleaned = (new_text or "").strip()
    if not cleaned:
        return False

    read_cb = get_clip or (lambda: pyperclip.paste() or "")
    write_cb = set_clip or pyperclip.copy
    do_paste = paste_fn or (lambda: pyautogui.hotkey("ctrl", "v"))

    prev_clip = ""
    try:
        prev_clip = str(read_cb())
    except Exception:
        prev_clip = ""

    try:
        write_cb(cleaned)
        do_paste()
        if settle_sec > 0:
            time.sleep(settle_sec)
        return True
    except Exception:
        return False
    finally:
        try:
            write_cb(prev_clip)
        except Exception:
            pass


def build_understand_prompt(selected_text: str, *, soul_text: str = "") -> tuple[str, str]:
    soul_prefix = f"{soul_text.strip()}\n\n" if soul_text and soul_text.strip() else ""
    system_prompt = (
        f"{soul_prefix}"
        "Kamu adalah Merlin, asisten desktop super ringkas. "
        "Langsung ke inti: MAKSIMAL 1-2 kalimat pendek (≤ 25-30 kata) atau maksimal 3 bullet singkat (`- **item** — arti`). "
        "Jika teks asing, terjemahkan natural ke Bahasa Indonesia; jika kode/istilah teknis, jelaskan padat. "
        "DILARANG menambah kesimpulan/spekulasi basa-basi (misal 'maksudnya Bos sedang menyorot...')."
    )
    return system_prompt, scrub_sensitive_text(selected_text)


def build_rewrite_prompt(selected_text: str) -> tuple[str, str]:
    system_prompt = (
        "Rapikan teks berikut agar lebih jelas, natural, dan profesional dalam bahasa yang sama "
        "dengan teks aslinya. Keluarkan HANYA hasil teks yang sudah dirapikan tanpa penjelasan tambahan "
        "atau tanda kutip pembungkus."
    )
    return system_prompt, scrub_sensitive_text(selected_text)
