"""Context Resume, Daily Auto-Worklog (SQLite), and Smart Reminders."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.memory.store import MemoryStore


@dataclass(frozen=True)
class ReminderEntry:
    id: int
    text: str
    due_at: str
    status: str  # "pending" | "done"
    created_at: str


def ensure_reminders_table(memory: MemoryStore) -> None:
    with sqlite3.connect(str(memory.db_path), timeout=10.0) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS reminders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                text TEXT NOT NULL,
                due_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_reminders_status_due ON reminders (status, due_at)"
        )


def _now_local() -> datetime:
    return datetime.now(timezone.utc).astimezone()


def add_reminder(
    memory: MemoryStore,
    text: str,
    due_at: datetime | str,
    *,
    created_at: datetime | None = None,
) -> int:
    ensure_reminders_table(memory)
    due_iso = due_at.isoformat(timespec="seconds") if isinstance(due_at, datetime) else str(due_at)
    created_iso = (created_at or _now_local()).isoformat(timespec="seconds")
    with sqlite3.connect(str(memory.db_path), timeout=10.0) as conn:
        cur = conn.execute(
            "INSERT INTO reminders (text, due_at, status, created_at) VALUES (?, ?, 'pending', ?)",
            (text.strip(), due_iso, created_iso),
        )
        return int(cur.lastrowid)


def list_reminders(memory: MemoryStore, *, status: str = "pending", limit: int = 10) -> list[ReminderEntry]:
    ensure_reminders_table(memory)
    with sqlite3.connect(str(memory.db_path), timeout=10.0) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT id, text, due_at, status, created_at FROM reminders WHERE status = ? ORDER BY due_at ASC LIMIT ?",
            (status, int(limit)),
        ).fetchall()
    return [
        ReminderEntry(
            id=int(r["id"]),
            text=str(r["text"]),
            due_at=str(r["due_at"]),
            status=str(r["status"]),
            created_at=str(r["created_at"]),
        )
        for r in rows
    ]


def get_due_reminders(memory: MemoryStore, *, now: datetime | None = None) -> list[ReminderEntry]:
    ensure_reminders_table(memory)
    now_iso = (now or _now_local()).isoformat(timespec="seconds")
    with sqlite3.connect(str(memory.db_path), timeout=10.0) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT id, text, due_at, status, created_at FROM reminders WHERE status = 'pending' AND due_at <= ? ORDER BY due_at ASC",
            (now_iso,),
        ).fetchall()
    return [
        ReminderEntry(
            id=int(r["id"]),
            text=str(r["text"]),
            due_at=str(r["due_at"]),
            status=str(r["status"]),
            created_at=str(r["created_at"]),
        )
        for r in rows
    ]


def mark_reminder_done(memory: MemoryStore, reminder_id: int) -> None:
    ensure_reminders_table(memory)
    with sqlite3.connect(str(memory.db_path), timeout=10.0) as conn:
        conn.execute("UPDATE reminders SET status = 'done' WHERE id = ?", (int(reminder_id),))


def snooze_reminder(
    memory: MemoryStore,
    reminder_id: int,
    minutes: int = 15,
    *,
    now: datetime | None = None,
) -> str:
    ensure_reminders_table(memory)
    new_due = ((now or _now_local()) + timedelta(minutes=max(1, int(minutes)))).isoformat(timespec="seconds")
    with sqlite3.connect(str(memory.db_path), timeout=10.0) as conn:
        conn.execute(
            "UPDATE reminders SET due_at = ?, status = 'pending' WHERE id = ?",
            (new_due, int(reminder_id)),
        )
    return new_due


def count_recent_window_switches(memory: MemoryStore, *, minutes: int = 5, now: datetime | None = None) -> int:
    cutoff = ((now or _now_local()) - timedelta(minutes=minutes)).isoformat(timespec="seconds")
    with sqlite3.connect(str(memory.db_path), timeout=10.0) as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM activity_log WHERE created_at >= ?",
            (cutoff,),
        ).fetchone()
    return int(row[0]) if row else 0


# ---------------------------------------------------------------------------
# Context Resume & Daily Auto-Worklog (pure SQL + Python, 0 LLM tokens)
# ---------------------------------------------------------------------------
def build_context_resume(memory: MemoryStore, *, max_items: int = 4) -> str:
    """Summarize last unique windows/apps across Monitor 1 & 2."""
    entries = memory.get_recent_activity(limit=20)
    if not entries:
        return ""
    unique: list[str] = []
    seen: set[tuple[str, str]] = set()
    for e in entries:
        key = (e.app_name.lower(), e.window_title.lower()[:40])
        if key in seen:
            continue
        seen.add(key)
        short_title = e.window_title if len(e.window_title) <= 38 else e.window_title[:35] + "..."
        unique.append(f"{e.app_name} ({short_title}) di M{e.monitor_index}")
        if len(unique) >= max_items:
            break
    if not unique:
        return ""
    return "Terakhir Bos aktif di " + ", ".join(unique[:3]) + "."


def _parse_iso(ts: str) -> datetime | None:
    try:
        return datetime.fromisoformat(ts)
    except ValueError:
        return None


def compute_daily_worklog(
    memory: MemoryStore,
    *,
    date_str: str | None = None,
    max_gap_minutes: int = 20,
) -> tuple[str, str]:
    """Aggregate rough duration per app for a given YYYY-MM-DD from activity_log.

    Returns (compact_bubble_summary, markdown_report).
    """
    target_date = date_str or _now_local().strftime("%Y-%m-%d")
    with sqlite3.connect(str(memory.db_path), timeout=10.0) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT created_at, app_name, window_title, monitor_index
            FROM activity_log
            WHERE substr(created_at, 1, 10) = ?
            ORDER BY created_at ASC
            """,
            (target_date,),
        ).fetchall()

    if not rows:
        return (
            f"Belum ada catatan aktivitas untuk {target_date}.",
            f"# Worklog {target_date}\n\nBelum ada catatan aktivitas.\n",
        )

    durations_sec: dict[str, float] = {}
    counts: dict[str, int] = {}
    max_gap = float(max_gap_minutes * 60)

    for i, row in enumerate(rows):
        app = str(row["app_name"]) or "unknown"
        counts[app] = counts.get(app, 0) + 1
        t_cur = _parse_iso(str(row["created_at"]))
        if t_cur is None:
            continue
        if i + 1 < len(rows):
            t_next = _parse_iso(str(rows[i + 1]["created_at"]))
            delta = (t_next - t_cur).total_seconds() if t_next else 60.0
        else:
            delta = 60.0
        delta = min(max(delta, 10.0), max_gap)
        durations_sec[app] = durations_sec.get(app, 0.0) + delta

    ranked = sorted(durations_sec.items(), key=lambda kv: kv[1], reverse=True)
    total_min = sum(v for _, v in ranked) / 60.0

    def _fmt_dur(sec: float) -> str:
        mins = max(1, int(round(sec / 60.0)))
        if mins >= 60:
            return f"{mins // 60}j {mins % 60}m"
        return f"{mins}m"

    top_parts = [f"{app} ({_fmt_dur(sec)})" for app, sec in ranked[:4]]
    summary = f"Rekap {target_date} (~{int(round(total_min))}m): " + ", ".join(top_parts) + "."

    md_lines = [
        f"# Worklog {target_date}",
        "",
        f"- Estimasi total aktif: **~{int(round(total_min))} menit**",
        f"- Total perpindahan jendela tercatat: **{len(rows)}**",
        "",
        "## Ringkasan per Aplikasi",
        "",
        "| Aplikasi | Estimasi Durasi | Fokus |",
        "|---|---:|---:|",
    ]
    for app, sec in ranked:
        md_lines.append(f"| `{app}` | {_fmt_dur(sec)} | {counts.get(app, 0)}x |")

    return summary, "\n".join(md_lines) + "\n"


def save_daily_worklog(memory: MemoryStore, *, date_str: str | None = None, worklog_dir: Path | None = None) -> Path:
    target_date = date_str or _now_local().strftime("%Y-%m-%d")
    base_dir = Path(worklog_dir) if worklog_dir else (memory.db_path.parent / "worklogs")
    base_dir.mkdir(parents=True, exist_ok=True)
    _, md = compute_daily_worklog(memory, date_str=target_date)
    out_path = base_dir / f"{target_date}.md"
    out_path.write_text(md, encoding="utf-8")
    return out_path


# ---------------------------------------------------------------------------
# Fast-path natural Indonesian parsers (0 LLM tokens)
# ---------------------------------------------------------------------------
_RESUME_RE = re.compile(r"\b(tadi\s+sampai\s+mana|lanjut\s+kerja|terakhir\s+buka\s+apa|resume\s+konteks)\b", re.I)
_WORKLOG_RE = re.compile(r"\b(hari\s+ini\s+ngapain\s+aja|rekap\s+hari\s+ini|worklog|simpan\s+worklog)\b", re.I)
_LIST_REM_RE = re.compile(r"\b(cek\s+pengingat|daftar\s+pengingat|lihat\s+pengingat|cek\s+reminder|list\s+reminder)\b", re.I)
_REL_REM_RE = re.compile(
    r"^\s*(?:tolong\s+)?(?:ingetin|ingatkan|remind(?:\s+me)?)\s+(\d+)\s*(detik|dtk|menit|mnt|jam|sec|min|hr)\s*(?:lagi\s+)?(.+?)\s*[.!?]*$",
    re.I,
)
_ABS_REM_RE = re.compile(
    r"^\s*(?:tolong\s+)?(?:ingetin|ingatkan|remind(?:\s+me)?)\s+(besok\s+)?(?:jam|pukul)\s+(\d{1,2})(?:[:.](\d{2}))?\s+(.+?)\s*[.!?]*$",
    re.I,
)


def parse_reminder_command(prompt: str, *, now: datetime | None = None) -> tuple[str, dict[str, Any]] | None:
    raw = (prompt or "").strip()
    if not raw:
        return None
    if _LIST_REM_RE.search(raw):
        return ("list_reminders", {})

    ref = now or _now_local()

    m = _REL_REM_RE.match(raw)
    if m:
        val = int(m.group(1))
        unit = m.group(2).lower()
        task_text = m.group(3).strip()
        if unit in {"jam", "hr"}:
            due = ref + timedelta(hours=val)
        elif unit in {"menit", "mnt", "min"}:
            due = ref + timedelta(minutes=val)
        else:
            due = ref + timedelta(seconds=val)
        return ("add_reminder", {"text": task_text, "due_at": due})

    m = _ABS_REM_RE.match(raw)
    if m:
        is_tomorrow = bool(m.group(1))
        hour = int(m.group(2))
        minute = int(m.group(3) or 0)
        task_text = m.group(4).strip()
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            due = ref.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if is_tomorrow or due <= ref:
                due += timedelta(days=1)
            return ("add_reminder", {"text": task_text, "due_at": due})

    return None


def parse_insight_command(prompt: str, *, now: datetime | None = None) -> tuple[str, dict[str, Any]] | None:
    raw = (prompt or "").strip()
    if not raw:
        return None
    rem = parse_reminder_command(raw, now=now)
    if rem is not None:
        return rem
    if _RESUME_RE.search(raw):
        return ("context_resume", {})
    if _WORKLOG_RE.search(raw):
        return ("daily_worklog", {"save": "simpan" in raw.lower()})
    return None
