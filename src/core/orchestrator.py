"""Fast Orchestrator with Merlin personality, instant ack, and parallel sub-agents."""

from __future__ import annotations

import json
import logging
import re
import threading
import time

_LOG = logging.getLogger(__name__)
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Callable

from pathlib import Path

from src.actions.system_control import (
    adjust_volume,
    get_system_status_summary,
    media_control,
    parse_system_command,
    set_brightness,
)
from src.actions.window_manager import (
    close_window,
    move_window_to_monitor,
    parse_window_command,
    snap_window,
    tile_two_windows,
)
from src.memory.insights import (
    add_reminder,
    build_context_resume,
    compute_daily_worklog,
    list_reminders,
    parse_insight_command,
    save_daily_worklog,
)
from src.core.sub_agents import (
    APP_ALIASES,
    SubAgentContext,
    SubAgentResult,
    SubAgentTask,
    create_sub_agent,
    parse_type_into_app_command,
    resolve_app_target,
)
from src.ui.floating_orb import find_monitor_for_point
from src.vision.screen import (
    ActiveWindowInfo,
    MonitorInfo,
    get_active_window_info,
    list_monitors,
)

_FAST_OPEN_RE = re.compile(
    r"^\s*(?:tolong\s+|merlin\s+)?(?:buka(?:\s+kan|kan)?|open|launch|jalankan)\s+([a-zA-Z0-9 ._-]{2,28})\s*[.!?]*$",
    re.I,
)
_JSON_OBJ_RE = re.compile(r"\{[\s\S]*\}")
_VALID_AGENTS: frozenset[str] = frozenset({"app", "vision", "memory", "gui", "mcp"})

_ACTION_INTENT_RE = re.compile(
    r"\b(ketikkan|ketik|tuliskan|tulis|isikan|isi|jalankan|eksekusi|klik|tekan|buka|bukakan|tutup|tutupkan|close|cari|carikan|kirim|salin|copy|paste|pindah|fokus|type|write|click|press|run|open|launch)\b",
    re.I,
)
_SCREEN_QUERY_RE = re.compile(
    r"(apa yang ada di layar|isi layar|tampil di layar|lihat layar|screenshot|ringkas layar|baca layar|what(?:'s| is) on (?:my )?screen)",
    re.I,
)
_RAW_SCREEN_LEAK_RE = re.compile(
    r"(pada layar monitor\s*\d|jendela merlindesk|merlindesk poni menampilkan|di layar monitor\s*\d.*menampilkan)",
    re.I,
)
_FORGET_CMD_RE = re.compile(
    r"^\s*(?:tolong\s+|merlin\s+)?(?:lupakan(?:\s+soal|\s+tentang|\s+mengenai)?|hapus\s+ingatan(?:\s+tentang|\s+soal)?|forget(?:\s+about)?)\s+(.+?)\s*[.!?]*$",
    re.I,
)


def parse_forget_command(prompt: str) -> str | None:
    """Parse 'lupakan soal X' / 'hapus ingatan tentang X' / 'forget X' -> topic."""
    m = _FORGET_CMD_RE.match(prompt or "")
    if not m:
        return None
    topic = m.group(1).strip().strip('"\'“”`')
    return topic if len(topic) >= 2 else None


def has_action_intent(prompt: str) -> bool:
    return bool(_ACTION_INTENT_RE.search(prompt or ""))


def is_screen_query(prompt: str) -> bool:
    return bool(_SCREEN_QUERY_RE.search(prompt or ""))


def sanitize_reply(reply: str, prompt: str, results: list[SubAgentResult] | None = None) -> str:
    """Prevent raw screenshot dumps or internal debug chatter from leaking to user."""
    cleaned = (reply or "").strip()
    if not cleaned:
        return ""
    if not is_screen_query(prompt) and _RAW_SCREEN_LEAK_RE.search(cleaned):
        if results:
            actual = [r.summary for r in results if r.agent != "vision" and r.summary.strip()]
            if actual:
                return actual[-1]
        return "Belum berhasil mengeksekusi aksi itu, Bos. Boleh coba ulangi perintahnya lebih spesifik?"
    return cleaned


_TEXT_FILE_EXTS: frozenset[str] = frozenset(
    {
        ".txt", ".md", ".py", ".js", ".ts", ".tsx", ".jsx", ".json", ".yaml", ".yml",
        ".toml", ".ini", ".cfg", ".log", ".csv", ".sql", ".html", ".css", ".ps1",
        ".bat", ".sh", ".xml", ".php", ".go", ".rs", ".java", ".cs", ".cpp", ".c", ".h",
    }
)


def read_attached_files_context(
    paths: list[str],
    *,
    max_chars_per_file: int = 2000,
    max_total_chars: int = 4200,
) -> str:
    """Safely read bounded snippets from attached text/code files (skips binaries & secrets)."""
    if not paths:
        return ""
    from src.core.sentinel import contains_sensitive_data

    chunks: list[str] = []
    used = 0
    for raw in paths:
        if used >= max_total_chars:
            break
        p = Path(raw)
        if not p.exists() or not p.is_file():
            continue
        if p.suffix.lower() not in _TEXT_FILE_EXTS:
            chunks.append(f"[File terlampir: {p.name} ({p.suffix or 'binary'}, tidak dibaca sebagai teks)]")
            continue
        try:
            content = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if contains_sensitive_data(content):
            chunks.append(f"[File terlampir: {p.name} — isi disensor karena terdeteksi kredensial/secret]")
            continue
        limit = min(max_chars_per_file, max_total_chars - used)
        snippet = content[:limit].strip()
        truncated = " ...(dipotong)" if len(content) > limit else ""
        block = f"[File: {p.name}]\n{snippet}{truncated}"
        chunks.append(block)
        used += len(block)
    return "\n\n".join(chunks)


def detect_target_monitor(
    prompt: str,
    *,
    active_window: ActiveWindowInfo | None = None,
    cursor_pos: tuple[int, int] | None = None,
    monitors: list[MonitorInfo] | None = None,
) -> int:
    """Auto-detect target monitor from natural language prompt, active window, or cursor position."""
    lower = (prompt or "").lower()

    if any(
        kw in lower
        for kw in ("semua layar", "semua monitor", "kedua layar", "kedua monitor", "all screens", "all monitors")
    ):
        return 0
    if any(
        kw in lower
        for kw in ("monitor 2", "layar 2", "layar atas", "monitor atas", "eksternal", "external")
    ):
        return 2
    if any(
        kw in lower
        for kw in ("monitor 1", "layar 1", "layar bawah", "monitor bawah", "laptop", "layar utama", "primary")
    ):
        return 1

    mons = monitors if monitors is not None else list_monitors(include_virtual=True)

    # Prefer monitor containing active foreground window
    win = active_window if active_window is not None else get_active_window_info()
    if win is not None and win.title.strip() not in {"MerlinDesk Poni", "MerlinDesk Bubble"}:
        cx = (win.left + win.right) // 2
        cy = (win.top + win.bottom) // 2
        found = find_monitor_for_point(cx, cy, mons)
        if found is not None:
            return found.index

    # Fallback to mouse cursor monitor
    if cursor_pos is not None:
        found = find_monitor_for_point(cursor_pos[0], cursor_pos[1], mons)
        if found is not None:
            return found.index

    return 1


@dataclass(frozen=True)
class OrchestratorPlan:
    ack: str
    tasks: list[SubAgentTask] = field(default_factory=list)
    direct_reply: str | None = None
    fast_path: bool = False


@dataclass(frozen=True)
class OrchestratorResult:
    ack: str
    final_text: str
    results: list[SubAgentResult]
    elapsed_sec: float
    cancelled: bool = False


def parse_orchestrator_plan(
    raw_text: str,
    *,
    default_monitor: int | None = 1,
    agent_mode: bool = True,
    user_prompt: str = "",
) -> OrchestratorPlan:
    """Parse Stage 1 JSON plan safely with action-first routing & depends_on chaining."""
    text = (raw_text or "").strip()
    if not text:
        return OrchestratorPlan(ack="", direct_reply="")

    match = _JSON_OBJ_RE.search(text)
    if match:
        try:
            obj = json.loads(match.group(0))
            if isinstance(obj, dict):
                ack = str(obj.get("ack") or "").strip()
                raw_plan = obj.get("plan")
                direct = obj.get("reply")
                if isinstance(raw_plan, list) and raw_plan:
                    tasks: list[SubAgentTask] = []
                    for item in raw_plan[:3]:
                        if not isinstance(item, dict):
                            continue
                        agent = str(item.get("agent", "vision")).strip().lower()
                        if agent not in _VALID_AGENTS:
                            agent = "vision"
                        if not agent_mode and agent in {"app", "gui", "mcp"}:
                            continue
                        task_desc = str(item.get("task", "")).strip()
                        if not task_desc:
                            continue
                        mon = item.get("monitor", default_monitor)
                        mon_idx = int(mon) if isinstance(mon, (int, float)) else default_monitor
                        args = item.get("args") if isinstance(item.get("args"), dict) else {}
                        raw_deps = item.get("depends_on")
                        deps: list[int] = []
                        if isinstance(raw_deps, list):
                            for d in raw_deps:
                                if isinstance(d, int) and 0 <= d < len(tasks):
                                    deps.append(d)
                        tasks.append(
                            SubAgentTask(
                                agent=agent,
                                task=task_desc,
                                monitor=mon_idx,
                                args=args,
                                depends_on=tuple(deps),
                            )
                        )
                    # Deterministic action-first guard: NEVER leave an action command as vision-only!
                    if (
                        agent_mode
                        and user_prompt
                        and has_action_intent(user_prompt)
                        and not is_screen_query(user_prompt)
                        and tasks
                        and all(t.agent == "vision" for t in tasks)
                    ):
                        tasks = [
                            SubAgentTask(
                                agent="gui",
                                task=user_prompt,
                                monitor=default_monitor,
                            )
                        ]
                    if tasks:
                        return OrchestratorPlan(ack=ack, tasks=tasks)
                if isinstance(direct, str) and direct.strip():
                    return OrchestratorPlan(ack=ack, direct_reply=direct.strip())
        except (json.JSONDecodeError, ValueError, TypeError):
            pass

    return OrchestratorPlan(ack="", direct_reply=text)


def try_fast_path(prompt: str, *, default_monitor: int | None = 1, agent_mode: bool = True) -> OrchestratorPlan | None:
    """Zero-LLM-roundtrip fast-path for simple app open or 'ketik X di App' commands."""
    if not agent_mode:
        return None

    # 1. Direct typing command: "ketikkan hello di PowerShell (lalu enter)"
    typed = parse_type_into_app_command(prompt or "")
    if typed is not None:
        app_name, text_to_type, press_enter = typed
        return OrchestratorPlan(
            ack="",
            tasks=[
                SubAgentTask(
                    agent="gui",
                    task=prompt.strip(),
                    monitor=default_monitor,
                    args={"app": app_name, "text": text_to_type, "press_enter": press_enter},
                )
            ],
            fast_path=True,
        )

    # 2. Direct app open: "buka chrome", "buka browser", "buka notepad" (only if NOT a compound command!)
    m = _FAST_OPEN_RE.match(prompt or "")
    if not m:
        return None
    tail = m.group(1).lower()
    if any(
        kw in tail
        for kw in ("lalu", "terus", "kemudian", "dan ", "ketik", "tulis", "klik", "cari", "type", "write", "click", "enter")
    ):
        return None
    display, target = resolve_app_target(m.group(1))
    if target not in APP_ALIASES.values() and display.lower() not in APP_ALIASES:
        return None
    return OrchestratorPlan(
        ack="",
        tasks=[SubAgentTask(agent="app", task=f"buka {display}", monitor=default_monitor, args={"target": target})],
        fast_path=True,
    )


_IMPLICIT_FOLLOWUP_RE = re.compile(
    r"\b(di sana|yang tadi|barusan|lanjutkan|coba lagi|ulang(?:i)?|itu|tadi|jalankan|ketikkan|ketik|type)\b",
    re.I,
)


def has_implicit_followup(prompt: str) -> bool:
    return bool(_IMPLICIT_FOLLOWUP_RE.search(prompt or ""))


_BARE_TYPE_RE = re.compile(
    r"^\s*(?:tolong\s+|merlin\s+)?(?:ketikkan|ketik|tuliskan|tulis|type|write)\s+"
    r"(?:kata\s+|teks\s+|perintah\s+)?(.+?)(?:\s+(?:lalu|terus|dan|,)\s*(?:tekan\s+)?enter)?\s*[.!?]*$",
    re.I,
)
_SHELL_CMD_START_RE = re.compile(
    r"^(?:echo|ls|dir|cd|pwd|cat|type|cls|clear|python|py|pytest|git|npm|node|pip|opencode|ping|tracert|ipconfig|whoami|get-|set-|curl)\b",
    re.I,
)


def parse_bare_type_command(prompt: str, *, target_app: str = "") -> tuple[str, bool] | None:
    """Parse follow-up 'ketikkan echo MERLIN_QA_OK' without 'di <app>' -> (text, press_enter)."""
    raw = (prompt or "").strip()
    if not raw or parse_type_into_app_command(raw) is not None:
        return None
    m = _BARE_TYPE_RE.match(raw)
    if not m:
        return None
    txt = m.group(1).strip().strip('"\'“”`')
    if not txt:
        return None
    press_enter = bool(re.search(r"(?:lalu|terus|dan|,)\s*(?:tekan\s+)?enter\s*[.!?]*$", raw, re.I))
    if not press_enter and any(k in target_app.lower() for k in ("terminal", "powershell", "pwsh", "cmd", "wt")):
        if _SHELL_CMD_START_RE.match(txt):
            press_enter = True
    return txt, press_enter


def _resolve_followup_app_target(user_prompt: str, session_state: dict) -> str | None:
    """Return last_opened_app / last_focused_window when prompt refers implicitly without naming an app."""
    low = (user_prompt or "").lower()
    if not has_implicit_followup(low):
        return None
    # Skip if prompt explicitly mentions a known app alias
    for alias in APP_ALIASES:
        if re.search(rf"\b{re.escape(alias)}\b", low):
            return None
    last_app = str(session_state.get("last_opened_app") or "").strip()
    if last_app:
        return last_app
    last_win = str(session_state.get("last_focused_window") or "").strip()
    if last_win:
        return last_win
    return None


def _build_planner_context_block(memory, *, max_turns: int = 6) -> str:
    """Build compact short-term conversation + session_state context for Stage 1 Planner."""
    parts: list[str] = []
    session = memory.get_session_state()
    if session:
        s_lines = [
            f"- last_opened_app: {session.get('last_opened_app', '-')}",
            f"- last_focused_window: {session.get('last_focused_window', '-')}",
            f"- last_monitor: {session.get('last_monitor', '-')}",
            f"- last_action_result: {session.get('last_action_result', '-')}",
        ]
        parts.append("[Session State Terakhir — PRIORITAS UTAMA]\n" + "\n".join(s_lines))
    chat_ctx = memory.format_recent_chat_context(limit=max_turns, max_chars=720)
    if chat_ctx:
        parts.append("[Percakapan Terakhir]\n" + chat_ctx)
    return "\n\n".join(parts)


class Orchestrator:
    """Coordinates Stage 1 (Plan + Ack) -> Stage 2 (Parallel Sub-Agents) -> Stage 3 (Summary)."""

    def __init__(
        self,
        ctx: SubAgentContext,
        *,
        max_workers: int = 3,
        cancel_event: threading.Event | None = None,
        on_ack: Callable[[str], None] | None = None,
        on_plan: Callable[[list[SubAgentTask]], None] | None = None,
        on_agent_status: Callable[[int, str, str, str], None] | None = None,
    ) -> None:
        self.ctx = ctx
        self.max_workers = max(1, min(int(max_workers), 4))
        self.cancel_event = cancel_event or threading.Event()
        self.on_ack = on_ack
        self.on_plan = on_plan
        self.on_agent_status = on_agent_status

    def _plan(self, user_prompt: str, monitor_index: int | None, agent_mode: bool) -> OrchestratorPlan:
        fast = try_fast_path(user_prompt, default_monitor=monitor_index, agent_mode=agent_mode)
        if fast is not None:
            return fast

        session_state = self.ctx.memory.get_session_state()
        followup_app = _resolve_followup_app_target(user_prompt, session_state)

        # Deterministic follow-up fast-path: Turn 1 'buka terminal' -> Turn 2 'ketikkan echo MERLIN_QA_OK'
        if agent_mode and followup_app:
            bare = parse_bare_type_command(user_prompt, target_app=followup_app)
            if bare is not None:
                text_to_type, press_enter = bare
                return OrchestratorPlan(
                    ack="",
                    tasks=[
                        SubAgentTask(
                            agent="gui",
                            task=user_prompt.strip(),
                            monitor=session_state.get("last_monitor") or monitor_index,
                            args={"app": followup_app, "text": text_to_type, "press_enter": press_enter},
                        )
                    ],
                    fast_path=True,
                )

        active_win = get_active_window_info()
        win_hint = active_win.title if active_win else "-"
        short_term_ctx = _build_planner_context_block(self.ctx.memory, max_turns=6)
        act_hint = self.ctx.memory.format_recent_activity_context(limit=3, max_chars=200)
        mode_hint = (
            "Mode Aksi AKTIF (boleh app, vision, memory, gui, mcp)."
            if agent_mode
            else "Mode Tanya READ-ONLY (hanya boleh vision atau memory, atau jawab langsung lewat 'reply')."
        )

        soul = self.ctx.memory.load_soul(max_chars=700)
        soul_prefix = f"{soul}\n\n" if soul else ""
        planner_sys = (
            f"{soul_prefix}"
            "Kamu adalah Merlin, asisten desktop Windows sekelas Jarvis yang sigap, ringkas, dan memanggil user 'Bos'.\n"
            f"{mode_hint}\n"
            "Aturan routing WAJIB (ACTION-FIRST & SHORT-TERM MEMORY):\n"
            "- Perintah mengetik/menulis/mengisi/menjalankan/klik/tekan/buka/fokus/kirim/salin/pindah jendela "
            "WAJIB diarahkan ke 'gui' (atau 'app' lalu 'gui' dengan depends_on:[0] jika aplikasi belum terbuka). "
            "DILARANG mengarahkan perintah aksi ke 'vision' saja!\n"
            "- Jika Bos memberi perintah lanjutan/implisit (misal 'ketikkan ...', 'jalankan ...', 'di sana', 'coba lagi', 'yang tadi', 'lanjutkan'), "
            "WAJIB gunakan `last_opened_app` / `last_focused_window` dari Session State atau Percakapan Terakhir — "
            "JANGAN menebak aplikasi lain (seperti VS Code) dari activity_log lama!\n"
            "- Gunakan 'vision' HANYA jika Bos memang bertanya apa yang sedang tampil di layar.\n"
            "Keluarkan JSON valid TANPA markdown code fence:\n"
            '{"ack":"","plan":[{"agent":"app|vision|memory|gui|mcp","task":"...","monitor":1,"depends_on":[]}]}\n'
            'Atau jika cukup dijawab langsung tanpa tool:\n'
            '{"ack":"","plan":[],"reply":"jawaban 1-2 kalimat ringkas"}'
        )
        planner_user = (
            f"Perintah Bos: {user_prompt}\n"
            f"Monitor dipilih: {monitor_index if monitor_index is not None else 'tanpa gambar'}\n"
            f"Jendela aktif: {win_hint}\n"
            + (f"Hint follow-up (WAJIB dipakai jika Bos tidak menyebut app baru): {followup_app}\n" if followup_app else "")
            + (f"\n{short_term_ctx}\n" if short_term_ctx else "")
            + (f"\n[Activity Log Sekunder — jangan override percakapan aktif]\n{act_hint}\n" if act_hint else "")
            + "Keluarkan JSON valid saja."
        )
        resp = self.ctx.llm_client.chat(
            planner_user,
            system_prompt=planner_sys,
            max_tokens=1024,
            temperature=0.1,
        )
        plan = parse_orchestrator_plan(
            resp.content,
            default_monitor=monitor_index,
            agent_mode=agent_mode,
            user_prompt=user_prompt,
        )
        # Safety retry once if reasoning tokens exhausted planner output -> empty response
        if not plan.tasks and not (plan.direct_reply or "").strip():
            _LOG.warning("Stage 1 Planner returned empty reply (finish=%s); retrying concise.", resp.finish_reason)
            retry_resp = self.ctx.llm_client.chat(
                planner_user,
                system_prompt=planner_sys,
                max_tokens=1536,
                temperature=0.1,
            )
            plan = parse_orchestrator_plan(
                retry_resp.content,
                default_monitor=monitor_index,
                agent_mode=agent_mode,
                user_prompt=user_prompt,
            )
            if not plan.tasks and not (plan.direct_reply or "").strip():
                return OrchestratorPlan(
                    ack="",
                    direct_reply="Maaf Bos, belum ada respons dari model — coba ulangi perintahnya sekali lagi.",
                )
        # Deterministic short-term memory guard: prevent follow-up from jumping to wrong app (e.g. VS Code!)
        if followup_app and plan.tasks:
            norm_follow = followup_app.lower()
            patched_tasks: list[SubAgentTask] = []
            for t in plan.tasks:
                t_low = t.task.lower()
                t_target = str(t.args.get("target") or t.args.get("app") or "").lower()
                # If planner erroneously picked 'app' to open an unrelated app when user gave an implicit follow-up
                if t.agent == "app" and norm_follow not in t_target and norm_follow not in t_low:
                    patched_tasks.append(
                        SubAgentTask(
                            agent="gui",
                            task=f"di {followup_app}: {user_prompt}",
                            monitor=session_state.get("last_monitor") or t.monitor,
                            args={**t.args, "app": followup_app},
                        )
                    )
                else:
                    patched_tasks.append(t)
            plan = OrchestratorPlan(
                ack=plan.ack,
                tasks=patched_tasks,
                direct_reply=plan.direct_reply,
                fast_path=plan.fast_path,
            )
        return plan

    def _summarize(self, user_prompt: str, results: list[SubAgentResult], fast_path: bool) -> str:
        if not results:
            return ""

        # Direct factual outcome (no template fluff) for fast-path or single sub-agent
        if len(results) == 1:
            return sanitize_reply(results[0].summary, user_prompt, results)

        # NEVER claim "Beress Bos, sudah selesai!" if ANY sub-agent failed!
        failed = [r for r in results if not r.ok]
        if failed:
            fail_notes = " · ".join(r.summary[:160] for r in failed)
            return sanitize_reply(f"Ada langkah yang gagal, Bos: {fail_notes}", user_prompt, results)

        # Multi-agent synthesis with strict Jarvis anti-leak prompt
        report_lines = [
            f"- [{r.agent}] {'OK' if r.ok else 'GAGAL'}: {r.summary[:220]}"
            for r in results
        ]
        synth_prompt = (
            f"Permintaan Bos: {user_prompt}\n"
            f"Hasil nyata sub-agent:\n" + "\n".join(report_lines) + "\n\n"
            "Rangkum langsung ke inti: MAKSIMAL 1-2 kalimat pendek (≤ 25-30 kata) atau maksimal 3 bullet singkat. "
            "DILARANG mendeskripsikan isi layar yang tidak diminta, DILARANG menambah spekulasi/basa-basi "
            "('maksudnya Bos sedang...'), DILARANG mengutip log/debug internal."
        )
        soul = self.ctx.memory.load_soul(max_chars=700)
        synth_sys = (
            f"{soul}\n\n"
            "Kamu Merlin, asisten desktop Jarvis yang ringkas, natural, dan action-oriented."
            if soul
            else "Kamu Merlin, asisten desktop Jarvis yang ringkas, natural, dan action-oriented."
        )
        try:
            resp = self.ctx.llm_client.chat(
                synth_prompt,
                system_prompt=synth_sys,
                max_tokens=512,
                temperature=0.2,
            )
            if resp.content:
                return sanitize_reply(resp.content, user_prompt, results)
        except Exception as exc:
            _LOG.warning("Orchestrator _summarize failed: %s", exc)
        joined = " · ".join(r.summary[:120] for r in results if r.agent != "vision" or is_screen_query(user_prompt))
        return sanitize_reply(joined or results[-1].summary, user_prompt, results)

    def run(
        self,
        user_prompt: str,
        *,
        monitor_index: int | None = None,
        agent_mode: bool = True,
        attached_files: list[str] | None = None,
    ) -> OrchestratorResult:
        t0 = time.perf_counter()
        if monitor_index is None:
            monitor_index = detect_target_monitor(
                user_prompt,
                monitors=self.ctx.monitors_provider(),
            )
        self.ctx.memory.add_interaction(
            "user",
            f"[ORCH] {user_prompt}",
            monitor_label=f"Monitor {monitor_index}" if monitor_index != 0 else "Semua layar",
            model=self.ctx.settings.llm_model,
        )

        if self.cancel_event.is_set():
            return OrchestratorResult("", "Tugas dihentikan.", [], 0.0, cancelled=True)

        # Forget skill fast-path (CONFIRM tier + Audit Trail)
        forget_topic = parse_forget_command(user_prompt)
        if forget_topic:
            from src.actions.desktop import build_action_preview
            from src.core.permissions import PermissionTier

            decision = self.ctx.permissions.evaluate("memory_forget", {"topic": forget_topic})
            if decision.tier == PermissionTier.BLOCKED or not decision.allowed:
                self.ctx.memory.record_audit("memory", "memory_forget", forget_topic, "BLOCKED", "DENIED", decision.reason)
                return OrchestratorResult("", f"Diblokir: {decision.reason}", [], time.perf_counter() - t0)
            if decision.needs_confirmation:
                preview = build_action_preview(
                    "memory_forget", {"topic": forget_topic}, monitors_provider=self.ctx.monitors_provider
                )
                if self.ctx.confirm_callback is None or not self.ctx.confirm_callback(preview):
                    self.ctx.memory.record_audit("memory", "memory_forget", forget_topic, "DENIED", "CANCELLED", "Ditolak user.")
                    return OrchestratorResult("", f"Hapus ingatan '{forget_topic}' dibatalkan.", [], time.perf_counter() - t0)
                f_dec = "CONFIRMED"
            else:
                f_dec = "ALLOWED"
            counts = self.ctx.memory.memory_forget(forget_topic)
            total = sum(counts.values())
            detail = (
                f"MEMORY.md={counts['memory_md']}, interactions={counts['interactions']}, "
                f"activity={counts['activity_log']}, reminders={counts['reminders']}"
            )
            self.ctx.memory.record_audit("memory", "memory_forget", forget_topic, f_dec, "OK", detail)
            msg = (
                f"Dihapus {total} item soal '{forget_topic}' ({detail})."
                if total > 0
                else f"Tidak ditemukan ingatan yang cocok soal '{forget_topic}'."
            )
            return OrchestratorResult("", msg, [], time.perf_counter() - t0)

        # 0-token fast-path: context resume, daily worklog, smart reminders
        ins_cmd = parse_insight_command(user_prompt)
        if ins_cmd is not None:
            action, kwargs = ins_cmd
            if action == "context_resume":
                msg = build_context_resume(self.ctx.memory) or "Belum ada riwayat aktivitas terbaru."
            elif action == "daily_worklog":
                summary, _ = compute_daily_worklog(self.ctx.memory)
                if kwargs.get("save"):
                    saved_path = save_daily_worklog(self.ctx.memory)
                    msg = f"{summary}\nDisimpan ke {saved_path.name}."
                else:
                    msg = summary
            elif action == "list_reminders":
                rems = list_reminders(self.ctx.memory, status="pending", limit=6)
                if not rems:
                    msg = "Tidak ada pengingat aktif."
                else:
                    msg = "\n".join(f"• [{r.due_at[5:16].replace('T', ' ')}] {r.text}" for r in rems)
            elif action == "add_reminder":
                due_dt = kwargs["due_at"]
                add_reminder(self.ctx.memory, kwargs["text"], due_dt)
                msg = f"Pengingat diset {due_dt.strftime('%d/%m %H:%M')}: {kwargs['text']}."
            else:
                msg = ""
            if msg:
                elapsed = time.perf_counter() - t0
                return OrchestratorResult("", msg, [], elapsed, cancelled=False)

        # 0-token fast-path: window manager (close, move, snap, tile two windows)
        win_cmd = parse_window_command(user_prompt)
        if win_cmd is not None and agent_mode:
            action, kwargs = win_cmd
            if action == "close_window":
                from src.actions.desktop import build_action_preview
                from src.core.permissions import PermissionTier

                target_app = str(kwargs.get("app_or_title", "")).strip()
                decision = self.ctx.permissions.evaluate("close_window", {"app_or_title": target_app})
                if decision.tier == PermissionTier.BLOCKED or not decision.allowed:
                    self.ctx.memory.record_audit("gui", "close_window", target_app, "BLOCKED", "DENIED", decision.reason)
                    msg = f"Diblokir: {decision.reason}"
                    self.ctx.memory.add_interaction("assistant", msg, model=self.ctx.settings.llm_model, elapsed_sec=time.perf_counter() - t0)
                    return OrchestratorResult("", msg, [], time.perf_counter() - t0, cancelled=False)
                if decision.needs_confirmation:
                    preview = build_action_preview(
                        "close_window", {"app_or_title": target_app}, monitors_provider=self.ctx.monitors_provider
                    )
                    if self.ctx.confirm_callback is None or not self.ctx.confirm_callback(preview):
                        self.ctx.memory.record_audit("gui", "close_window", target_app, "DENIED", "CANCELLED", "Ditolak user.")
                        msg = f"Menutup {target_app} dibatalkan."
                        self.ctx.memory.add_interaction("assistant", msg, model=self.ctx.settings.llm_model, elapsed_sec=time.perf_counter() - t0)
                        return OrchestratorResult("", msg, [], time.perf_counter() - t0, cancelled=False)
                    c_dec = "CONFIRMED"
                else:
                    c_dec = "ALLOWED"
                self.ctx.emit_progress(f"Menutup {target_app}...")
                ok, msg = close_window(**kwargs)
                self.ctx.memory.record_audit("gui", "close_window", target_app, c_dec, "OK" if ok else "ERROR", msg)
                if ok:
                    cur_sess = self.ctx.memory.get_session_state()
                    last_app = str(cur_sess.get("last_opened_app") or "").lower()
                    if target_app.lower() in last_app or (target_app.lower() == "terminal" and "terminal" in last_app):
                        self.ctx.memory.set_state("session_state", {})
            elif action == "tile_two_windows":
                _, msg = tile_two_windows(**kwargs, monitors_provider=self.ctx.monitors_provider)
            elif action == "move_window_to_monitor":
                _, msg = move_window_to_monitor(**kwargs, monitors_provider=self.ctx.monitors_provider)
            else:
                _, msg = snap_window(**kwargs, monitors_provider=self.ctx.monitors_provider)
            elapsed = time.perf_counter() - t0
            self.ctx.memory.add_interaction("assistant", msg, model=self.ctx.settings.llm_model, elapsed_sec=elapsed)
            return OrchestratorResult("", msg, [], elapsed, cancelled=False)

        # 0-token fast-path: volume, media, brightness, battery/RAM status
        sys_cmd = parse_system_command(user_prompt)
        if sys_cmd is not None:
            action, kwargs = sys_cmd
            if action == "volume":
                msg = adjust_volume(**kwargs)
            elif action == "media":
                msg = media_control(**kwargs)
            elif action == "brightness":
                msg = set_brightness(**kwargs)
            elif action == "system_status":
                msg = get_system_status_summary()
            else:
                msg = ""
            if msg:
                elapsed = time.perf_counter() - t0
                return OrchestratorResult("", msg, [], elapsed, cancelled=False)

        # Attach bounded file context safely if user dropped files onto Poni
        effective_prompt = user_prompt
        if attached_files:
            file_ctx = read_attached_files_context(attached_files)
            if file_ctx:
                effective_prompt = f"{user_prompt}\n\n{file_ctx}"

        # Stage 1: Plan & real LLM ack (emit only when LLM returned non-empty ack)
        plan = self._plan(effective_prompt, monitor_index, agent_mode)
        if self.on_ack and plan.ack.strip():
            self.on_ack(plan.ack.strip())

        if plan.direct_reply is not None and not plan.tasks:
            reply_text = plan.direct_reply.strip() or "Maaf Bos, belum ada respons dari model — coba ulangi sekali lagi."
            elapsed = time.perf_counter() - t0
            self.ctx.memory.add_interaction(
                "assistant",
                reply_text,
                model=self.ctx.settings.llm_model,
                elapsed_sec=elapsed,
            )
            return OrchestratorResult(plan.ack, reply_text, [], elapsed, cancelled=False)

        if self.on_plan:
            self.on_plan(plan.tasks)

        # Stage 2: Parallel Sub-Agents with sequential depends_on chaining
        results_map: dict[int, SubAgentResult] = {}
        pending: set[int] = set(range(len(plan.tasks)))
        workers = min(self.max_workers, max(1, len(plan.tasks)))

        def _execute_task(idx: int, task: SubAgentTask) -> SubAgentResult:
            try:
                res = create_sub_agent(task.agent, self.ctx).run(task, self.cancel_event)
            except Exception as exc:
                res = SubAgentResult(
                    task.agent, task.task, False, f"{type(exc).__name__}: {exc}", 0.0
                )

            # Bounded 1x retry/replan for failed AppSubAgent (skip if cancelled or blocked)
            if (
                task.agent == "app"
                and not res.ok
                and not res.cancelled
                and not self.cancel_event.is_set()
                and "diblokir" not in res.summary.lower()
                and "dibatalkan" not in res.summary.lower()
            ):
                retry_target = None
                try:
                    replan_resp = self.ctx.llm_client.chat(
                        f"Gagal membuka aplikasi untuk perintah '{task.task}' ({res.summary}). "
                        "Jawab HANYA 1 nama executable/aplikasi Windows alternatif paling akurat (contoh: chrome.exe atau msedge.exe).",
                        max_tokens=128,
                        temperature=0.0,
                    )
                    cand = (replan_resp.content or "").strip().strip('"\'` .')
                    if cand and len(cand) <= 40 and " " not in cand:
                        retry_target = cand
                except Exception as exc:
                    _LOG.warning("Orchestrator app replan failed: %s", exc)
                if retry_target:
                    retry_task = SubAgentTask(
                        agent="app",
                        task=task.task,
                        monitor=task.monitor,
                        args={**task.args, "target": retry_target},
                    )
                    res = create_sub_agent("app", self.ctx).run(retry_task, self.cancel_event)
            return res

        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="MerlinSub") as pool:
            in_flight: dict = {}
            while pending or in_flight:
                # Submit every pending task whose dependencies are completed
                ready = [
                    i for i in sorted(pending)
                    if all(dep in results_map for dep in plan.tasks[i].depends_on)
                ]
                for idx in ready:
                    pending.remove(idx)
                    task = plan.tasks[idx]
                    if self.on_agent_status:
                        self.on_agent_status(idx, task.agent, "running", task.task)
                    fut = pool.submit(_execute_task, idx, task)
                    in_flight[fut] = (idx, task)

                if not in_flight:
                    # Safety guard against circular depends_on
                    break

                for fut in as_completed(list(in_flight.keys())):
                    idx, task = in_flight.pop(fut)
                    res = fut.result()
                    results_map[idx] = res
                    state = "cancelled" if res.cancelled else ("done" if res.ok else "error")
                    if self.on_agent_status:
                        self.on_agent_status(idx, task.agent, state, res.summary)
                    # Break back to outer loop immediately so newly unblocked dependents launch!
                    break

        ordered_results = [results_map[i] for i in sorted(results_map.keys())]
        cancelled = self.cancel_event.is_set() or any(r.cancelled for r in ordered_results)

        # Stage 3: Summary Report (never store/return empty string)
        if cancelled:
            final_text = "Tugas dihentikan."
        else:
            final_text = self._summarize(user_prompt, ordered_results, plan.fast_path)
            if not final_text.strip():
                final_text = (
                    ordered_results[-1].summary
                    if ordered_results and ordered_results[-1].summary.strip()
                    else "Maaf Bos, belum ada respons dari model — coba ulangi sekali lagi."
                )

        elapsed = time.perf_counter() - t0
        self.ctx.memory.add_interaction(
            "assistant",
            final_text,
            monitor_label=f"Monitor {monitor_index}" if monitor_index is not None else "Teks saja",
            model=self.ctx.settings.llm_model,
            elapsed_sec=elapsed,
        )
        return OrchestratorResult(plan.ack, final_text, ordered_results, elapsed, cancelled=cancelled)
