"""Local persistent memory using SQLite FTS5 (chat + activity_log) + MEMORY.md."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


from src.core.sentinel import scrub_sensitive_text


@dataclass(frozen=True)
class AuditEntry:
    id: int
    timestamp: str
    agent: str
    tool: str
    target: str
    decision: str
    status: str
    detail: str


@dataclass(frozen=True)
class MemoryEntry:
    id: int
    created_at: str
    role: str
    content: str
    window_title: str
    monitor_label: str
    screen_summary: str
    model: str
    elapsed_sec: float | None
    total_tokens: int | None


@dataclass(frozen=True)
class ActivityEntry:
    id: int
    created_at: str
    app_name: str
    window_title: str
    monitor_index: int


class MemoryStore:
    """Thread-safe-per-call SQLite FTS5 store plus MEMORY.md long-term memory helpers."""

    def __init__(
        self,
        db_path: Path | str,
        memory_md_path: Path | str,
        *,
        soul_path: Path | str | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.memory_md_path = Path(memory_md_path)
        self.soul_path = Path(soul_path) if soul_path is not None else self.memory_md_path.parent / "SOUL.md"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._fts_available = False
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS interactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    window_title TEXT NOT NULL DEFAULT '',
                    monitor_label TEXT NOT NULL DEFAULT '',
                    screen_summary TEXT NOT NULL DEFAULT '',
                    model TEXT NOT NULL DEFAULT '',
                    elapsed_sec REAL,
                    total_tokens INTEGER
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS activity_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    app_name TEXT NOT NULL,
                    window_title TEXT NOT NULL,
                    monitor_index INTEGER NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_activity_created_at
                ON activity_log (created_at)
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS app_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    agent TEXT NOT NULL,
                    tool TEXT NOT NULL,
                    target TEXT NOT NULL DEFAULT '',
                    decision TEXT NOT NULL,
                    status TEXT NOT NULL,
                    detail TEXT NOT NULL DEFAULT ''
                )
                """
            )
            try:
                # FTS5 for chat/interaction history
                conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS interactions_fts USING fts5(
                        content,
                        window_title,
                        screen_summary,
                        content='interactions',
                        content_rowid='id'
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TRIGGER IF NOT EXISTS interactions_ai AFTER INSERT ON interactions BEGIN
                        INSERT INTO interactions_fts(rowid, content, window_title, screen_summary)
                        VALUES (new.id, new.content, new.window_title, new.screen_summary);
                    END
                    """
                )
                conn.execute(
                    """
                    CREATE TRIGGER IF NOT EXISTS interactions_ad AFTER DELETE ON interactions BEGIN
                        INSERT INTO interactions_fts(interactions_fts, rowid, content, window_title, screen_summary)
                        VALUES ('delete', old.id, old.content, old.window_title, old.screen_summary);
                    END
                    """
                )
                conn.execute(
                    """
                    CREATE TRIGGER IF NOT EXISTS interactions_au AFTER UPDATE ON interactions BEGIN
                        INSERT INTO interactions_fts(interactions_fts, rowid, content, window_title, screen_summary)
                        VALUES ('delete', old.id, old.content, old.window_title, old.screen_summary);
                        INSERT INTO interactions_fts(rowid, content, window_title, screen_summary)
                        VALUES (new.id, new.content, new.window_title, new.screen_summary);
                    END
                    """
                )

                # FTS5 for passive window activity_log
                conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS activity_log_fts USING fts5(
                        app_name,
                        window_title,
                        content='activity_log',
                        content_rowid='id'
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TRIGGER IF NOT EXISTS activity_log_ai AFTER INSERT ON activity_log BEGIN
                        INSERT INTO activity_log_fts(rowid, app_name, window_title)
                        VALUES (new.id, new.app_name, new.window_title);
                    END
                    """
                )
                conn.execute(
                    """
                    CREATE TRIGGER IF NOT EXISTS activity_log_ad AFTER DELETE ON activity_log BEGIN
                        INSERT INTO activity_log_fts(activity_log_fts, rowid, app_name, window_title)
                        VALUES ('delete', old.id, old.app_name, old.window_title);
                    END
                    """
                )
                self._fts_available = True
            except sqlite3.OperationalError:
                self._fts_available = False

    @property
    def fts_enabled(self) -> bool:
        return self._fts_available

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")

    # ------------------------------------------------------------------
    # Interaction history & FTS5 search
    # ------------------------------------------------------------------
    def add_interaction(
        self,
        role: str,
        content: str,
        *,
        window_title: str = "",
        monitor_label: str = "",
        screen_summary: str = "",
        model: str = "",
        elapsed_sec: float | None = None,
        total_tokens: int | None = None,
    ) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO interactions (
                    created_at, role, content, window_title, monitor_label,
                    screen_summary, model, elapsed_sec, total_tokens
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    self._now_iso(),
                    role,
                    content,
                    window_title,
                    monitor_label,
                    screen_summary,
                    model,
                    elapsed_sec,
                    total_tokens,
                ),
            )
            return int(cur.lastrowid)

    def get_recent(self, limit: int = 12) -> list[MemoryEntry]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, created_at, role, content, window_title, monitor_label,
                       screen_summary, model, elapsed_sec, total_tokens
                FROM interactions
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [self._row_to_entry(r) for r in reversed(rows)]

    def search(self, query: str, limit: int = 10) -> list[MemoryEntry]:
        cleaned = query.strip()
        if not cleaned:
            return []

        with self._connect() as conn:
            if self._fts_available:
                safe_tokens = [
                    '"' + tok.replace('"', '""') + '"'
                    for tok in cleaned.split()
                    if tok.strip()
                ]
                fts_query = " OR ".join(safe_tokens) if safe_tokens else cleaned
                try:
                    rows = conn.execute(
                        """
                        SELECT i.id, i.created_at, i.role, i.content, i.window_title,
                               i.monitor_label, i.screen_summary, i.model,
                               i.elapsed_sec, i.total_tokens
                        FROM interactions_fts f
                        JOIN interactions i ON i.id = f.rowid
                        WHERE interactions_fts MATCH ?
                        ORDER BY rank
                        LIMIT ?
                        """,
                        (fts_query, limit),
                    ).fetchall()
                    return [self._row_to_entry(r) for r in rows]
                except sqlite3.OperationalError:
                    pass

            like_q = f"%{cleaned}%"
            rows = conn.execute(
                """
                SELECT id, created_at, role, content, window_title, monitor_label,
                       screen_summary, model, elapsed_sec, total_tokens
                FROM interactions
                WHERE content LIKE ? OR window_title LIKE ? OR screen_summary LIKE ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (like_q, like_q, like_q, limit),
            ).fetchall()
            return [self._row_to_entry(r) for r in rows]

    @staticmethod
    def _row_to_entry(row: sqlite3.Row) -> MemoryEntry:
        return MemoryEntry(
            id=int(row["id"]),
            created_at=str(row["created_at"]),
            role=str(row["role"]),
            content=str(row["content"]),
            window_title=str(row["window_title"]),
            monitor_label=str(row["monitor_label"]),
            screen_summary=str(row["screen_summary"]),
            model=str(row["model"]),
            elapsed_sec=float(row["elapsed_sec"]) if row["elapsed_sec"] is not None else None,
            total_tokens=int(row["total_tokens"]) if row["total_tokens"] is not None else None,
        )

    # ------------------------------------------------------------------
    # Passive window activity log + FTS5 + retention cleanup
    # ------------------------------------------------------------------
    def record_activity(
        self,
        app_name: str,
        window_title: str,
        monitor_index: int,
        *,
        created_at: str | None = None,
    ) -> int:
        ts = created_at or self._now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO activity_log (created_at, app_name, window_title, monitor_index)
                VALUES (?, ?, ?, ?)
                """,
                (ts, app_name.strip(), window_title.strip(), int(monitor_index)),
            )
            return int(cur.lastrowid)

    def get_recent_activity(
        self,
        limit: int = 15,
        monitor_index: int | None = None,
    ) -> list[ActivityEntry]:
        with self._connect() as conn:
            if monitor_index is not None:
                rows = conn.execute(
                    """
                    SELECT id, created_at, app_name, window_title, monitor_index
                    FROM activity_log
                    WHERE monitor_index = ?
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (int(monitor_index), int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, created_at, app_name, window_title, monitor_index
                    FROM activity_log
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (int(limit),),
                ).fetchall()
        return [
            ActivityEntry(
                id=int(r["id"]),
                created_at=str(r["created_at"]),
                app_name=str(r["app_name"]),
                window_title=str(r["window_title"]),
                monitor_index=int(r["monitor_index"]),
            )
            for r in rows
        ]

    def search_activity(self, query: str, limit: int = 10) -> list[ActivityEntry]:
        cleaned = query.strip()
        if not cleaned:
            return []
        with self._connect() as conn:
            if self._fts_available:
                safe_tokens = [
                    '"' + tok.replace('"', '""') + '"'
                    for tok in cleaned.split()
                    if tok.strip()
                ]
                fts_query = " OR ".join(safe_tokens) if safe_tokens else cleaned
                try:
                    rows = conn.execute(
                        """
                        SELECT a.id, a.created_at, a.app_name, a.window_title, a.monitor_index
                        FROM activity_log_fts f
                        JOIN activity_log a ON a.id = f.rowid
                        WHERE activity_log_fts MATCH ?
                        ORDER BY a.id DESC
                        LIMIT ?
                        """,
                        (fts_query, int(limit)),
                    ).fetchall()
                    return [
                        ActivityEntry(
                            id=int(r["id"]),
                            created_at=str(r["created_at"]),
                            app_name=str(r["app_name"]),
                            window_title=str(r["window_title"]),
                            monitor_index=int(r["monitor_index"]),
                        )
                        for r in rows
                    ]
                except sqlite3.OperationalError:
                    pass

            like_q = f"%{cleaned}%"
            rows = conn.execute(
                """
                SELECT id, created_at, app_name, window_title, monitor_index
                FROM activity_log
                WHERE app_name LIKE ? OR window_title LIKE ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (like_q, like_q, int(limit)),
            ).fetchall()
            return [
                ActivityEntry(
                    id=int(r["id"]),
                    created_at=str(r["created_at"]),
                    app_name=str(r["app_name"]),
                    window_title=str(r["window_title"]),
                    monitor_index=int(r["monitor_index"]),
                )
                for r in rows
            ]

    def prune_old_activity(self, retention_days: int = 14) -> int:
        cutoff = (datetime.now(timezone.utc).astimezone() - timedelta(days=retention_days)).isoformat(
            timespec="seconds"
        )
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM activity_log WHERE created_at < ?", (cutoff,))
            return int(cur.rowcount)

    def format_recent_activity_context(self, *, limit: int = 4, max_chars: int = 380) -> str:
        entries = self.get_recent_activity(limit=limit)
        if not entries:
            return ""
        lines: list[str] = []
        for e in entries:
            short_ts = e.created_at[11:16] if len(e.created_at) >= 16 else e.created_at
            short_title = e.window_title if len(e.window_title) <= 55 else e.window_title[:52] + "..."
            lines.append(f"- [{short_ts}] M{e.monitor_index} {e.app_name}: {short_title}")
        text = "\n".join(lines)
        if len(text) > max_chars:
            text = text[:max_chars].rstrip() + "..."
        return text

    # ------------------------------------------------------------------
    # Short-term session state & recent conversation context (Planner)
    # ------------------------------------------------------------------
    def get_session_state(self) -> dict[str, Any]:
        raw = self.get_state("session_state", {})
        if not isinstance(raw, dict):
            return {}
        return dict(raw)

    def update_session_state(
        self,
        *,
        last_opened_app: str | None = None,
        last_focused_window: str | None = None,
        last_monitor: int | None = None,
        last_action_result: str | None = None,
    ) -> dict[str, Any]:
        cur = self.get_session_state()
        if last_opened_app is not None and last_opened_app.strip():
            cur["last_opened_app"] = last_opened_app.strip()
        if last_focused_window is not None and last_focused_window.strip():
            cur["last_focused_window"] = last_focused_window.strip()[:80]
        if last_monitor is not None:
            cur["last_monitor"] = int(last_monitor)
        if last_action_result is not None and last_action_result.strip():
            cur["last_action_result"] = last_action_result.strip()[:160]
        self.set_state("session_state", cur)
        return cur

    def format_recent_chat_context(self, *, limit: int = 6, max_chars: int = 720) -> str:
        """Format last N user/assistant turns for Stage 1 short-term planner memory."""
        entries = self.get_recent(limit=limit)
        if not entries:
            return ""
        lines: list[str] = []
        for e in entries:
            if e.role not in {"user", "assistant"}:
                continue
            txt = e.content.replace("[ORCH] ", "").strip()
            if not txt:
                continue
            if len(txt) > 130:
                txt = txt[:127] + "..."
            label = "Bos" if e.role == "user" else "Merlin"
            lines.append(f"- {label}: {txt}")
        out = "\n".join(lines[-limit:])
        if len(out) > max_chars:
            out = out[-max_chars:].lstrip()
        return out

    # ------------------------------------------------------------------
    # Persistent UI/app state
    # ------------------------------------------------------------------
    def set_state(self, key: str, value: Any) -> None:
        encoded = json.dumps(value, ensure_ascii=False)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO app_state (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (key, encoded, self._now_iso()),
            )

    def get_state(self, key: str, default: Any = None) -> Any:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM app_state WHERE key = ?", (key,)).fetchone()
        if not row:
            return default
        try:
            return json.loads(row["value"])
        except (TypeError, json.JSONDecodeError):
            return default

    # ------------------------------------------------------------------
    # MEMORY.md long-term memory helpers
    # ------------------------------------------------------------------
    def read_memory_md(self, *, max_chars: int = 1200) -> str:
        if not self.memory_md_path.exists():
            return ""
        text = self.memory_md_path.read_text(encoding="utf-8", errors="replace").strip()
        if max_chars > 0 and len(text) > max_chars:
            return text[:max_chars].rstrip() + "\n...(dipotong untuk hemat token)"
        return text

    def append_memory_note(self, note: str, *, section: str = "Learned Facts") -> bool:
        """Append a single concise bullet point into MEMORY.md if not already present."""
        cleaned = " ".join(note.strip().splitlines())
        if not cleaned:
            return False

        header = f"## {section}"
        if not self.memory_md_path.exists():
            content = f"# MerlinDesk Long-Term Memory\n\n{header}\n- {cleaned}\n"
            self.memory_md_path.write_text(content, encoding="utf-8")
            return True

        existing = self.memory_md_path.read_text(encoding="utf-8", errors="replace")
        if any(line.strip().lower() == f"- {cleaned.lower()}" for line in existing.splitlines()):
            return False

        bullet = f"- {cleaned}"
        if header in existing:
            lines = existing.splitlines()
            insert_idx = len(lines)
            for idx, line in enumerate(lines):
                if line.strip() == header:
                    insert_idx = idx + 1
                    while insert_idx < len(lines) and not lines[insert_idx].startswith("## "):
                        insert_idx += 1
                    break
            lines.insert(insert_idx, bullet)
            updated = "\n".join(lines).rstrip() + "\n"
        else:
            updated = existing.rstrip() + f"\n\n{header}\n{bullet}\n"

        self.memory_md_path.write_text(updated, encoding="utf-8")
        return True

    def memory_save(self, fact: str, *, section: str = "Learned Facts") -> bool:
        """Alias for append_memory_note with duplicate protection."""
        return self.append_memory_note(fact, section=section)

    def search_memory_md(self, query: str) -> list[str]:
        cleaned = query.strip().lower()
        if not cleaned or not self.memory_md_path.exists():
            return []
        lines = self.memory_md_path.read_text(encoding="utf-8", errors="replace").splitlines()
        return [line.strip() for line in lines if cleaned in line.lower() and line.strip()]

    # ------------------------------------------------------------------
    # SOUL.md identity loader (separate from MEMORY.md)
    # ------------------------------------------------------------------
    def load_soul(self, *, max_chars: int = 700) -> str:
        """Load Merlin's personality & style directives from SOUL.md safely."""
        if not self.soul_path.exists():
            return ""
        text = self.soul_path.read_text(encoding="utf-8", errors="replace").strip()
        if max_chars > 0 and len(text) > max_chars:
            return text[:max_chars].rstrip() + "..."
        return text

    # ------------------------------------------------------------------
    # Forget skill: remove topic from MEMORY.md + SQLite (+ FTS5 sync)
    # ------------------------------------------------------------------
    def memory_forget(self, topic: str) -> dict[str, int]:
        """Remove entries matching topic (case-insensitive) from MEMORY.md and SQLite tables."""
        cleaned = (topic or "").strip()
        counts = {"memory_md": 0, "interactions": 0, "activity_log": 0, "reminders": 0}
        if not cleaned:
            return counts

        needle_l = cleaned.lower()
        # 1. Clean MEMORY.md while preserving markdown headings and structure
        if self.memory_md_path.exists():
            lines = self.memory_md_path.read_text(encoding="utf-8", errors="replace").splitlines()
            kept: list[str] = []
            for ln in lines:
                stripped = ln.strip()
                if stripped.startswith("#") or stripped.startswith(">") or not stripped:
                    kept.append(ln)
                    continue
                if needle_l in stripped.lower():
                    counts["memory_md"] += 1
                    continue
                kept.append(ln)
            if counts["memory_md"] > 0:
                self.memory_md_path.write_text("\n".join(kept).rstrip() + "\n", encoding="utf-8")

        # 2. Clean SQLite tables (FTS5 delete triggers handle index sync automatically)
        like_q = f"%{cleaned}%"
        with self._connect() as conn:
            cur = conn.execute(
                """
                DELETE FROM interactions
                WHERE lower(content) LIKE lower(?)
                   OR lower(window_title) LIKE lower(?)
                   OR lower(screen_summary) LIKE lower(?)
                """,
                (like_q, like_q, like_q),
            )
            counts["interactions"] = max(0, int(cur.rowcount))

            cur = conn.execute(
                """
                DELETE FROM activity_log
                WHERE lower(app_name) LIKE lower(?)
                   OR lower(window_title) LIKE lower(?)
                """,
                (like_q, like_q),
            )
            counts["activity_log"] = max(0, int(cur.rowcount))

            has_reminders = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='reminders'"
            ).fetchone()
            if has_reminders:
                cur = conn.execute(
                    "DELETE FROM reminders WHERE lower(text) LIKE lower(?)",
                    (like_q,),
                )
                counts["reminders"] = max(0, int(cur.rowcount))

        return counts

    # ------------------------------------------------------------------
    # Audit trail (all target/detail fields scrubbed by Sentinel)
    # ------------------------------------------------------------------
    def record_audit(
        self,
        agent: str,
        tool: str,
        target: str,
        decision: str,
        status: str,
        detail: str = "",
    ) -> int:
        safe_target = scrub_sensitive_text(str(target or ""))[:240]
        safe_detail = scrub_sensitive_text(str(detail or ""))[:400]
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO audit_log (timestamp, agent, tool, target, decision, status, detail)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    self._now_iso(),
                    str(agent or "system")[:40],
                    str(tool or "")[:80],
                    safe_target,
                    str(decision or "ALLOWED")[:24],
                    str(status or "OK")[:24],
                    safe_detail,
                ),
            )
            return int(cur.lastrowid)

    def get_recent_audit(self, limit: int = 80) -> list[AuditEntry]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, timestamp, agent, tool, target, decision, status, detail
                FROM audit_log
                ORDER BY id DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [
            AuditEntry(
                id=int(r["id"]),
                timestamp=str(r["timestamp"]),
                agent=str(r["agent"]),
                tool=str(r["tool"]),
                target=str(r["target"]),
                decision=str(r["decision"]),
                status=str(r["status"]),
                detail=str(r["detail"]),
            )
            for r in rows
        ]

    def build_system_prompt(
        self,
        *,
        max_memory_chars: int = 900,
        max_soul_chars: int = 700,
        include_recent_activity: bool = True,
    ) -> str:
        soul = self.load_soul(max_chars=max_soul_chars)
        base = (
            soul
            if soul
            else (
                "Kamu adalah MerlinDesk, asisten AI desktop Windows yang ringkas, akurat, dan praktis. "
                "Jawab dalam Bahasa Indonesia yang natural dan langsung ke inti. "
                "Jika menerima screenshot, analisis fakta yang terlihat di layar tanpa mengarang."
            )
        )
        parts = [base]
        mem = self.read_memory_md(max_chars=max_memory_chars)
        if mem:
            parts.append(f"[Ingatan Jangka Panjang]\n{mem}")
        if include_recent_activity:
            act = self.format_recent_activity_context(limit=4, max_chars=360)
            if act:
                parts.append(f"[Aktivitas Jendela Terbaru]\n{act}")
        return "\n\n".join(parts)
