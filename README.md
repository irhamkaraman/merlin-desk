# MerlinDesk

Lightweight, dual-monitor-aware floating **Dynamic Island** AI assistant for Windows 10/11. Built in Python (`PySide6-Essentials`, `mss`, `pyautogui`, `sqlite3` FTS5, and any OpenAI-compatible vision API) with zero Electron, zero Chromium, and no local LLM—designed to run comfortably on laptops with **4 GB RAM**.

## Features

- **Modern WebView2 Glacial Snow Control Center (`src/ui/web_panel/` + `pywebview`):**
  - Opened from System Tray left/double-click or Poni right-click → **Pengaturan...**.
  - Runs as an **isolated subprocess** using Windows 11 built-in **Edge WebView2** + ephemeral `127.0.0.1` token-authenticated API (**0 MB overhead when closed!**).
  - Powered by the Tauri-ready **`src/core/service.py` (`MerlinService`)** facade covering 6 tabs: **Umum** (including `Auto Allow` & `Auto-Start`), **API & Model**, **SOUL.md**, **MEMORY.md** (+ `memory_forget`), **Keamanan & Pintasan**, and **Today & Audit** (2-column timeline).
- **Minimalist Dynamic Island / Poni (`PySide6-Essentials`):**
  - Top-center obsidian glass capsule (`96×30` idle, `122×30` working, `440×46` expanded) with zero status text inside the notch.
  - **Optical Prismatic Glass Orb** pre-rendered from the Siri Sheet concept (`assets/orb/orb_idle.webp`, `orb_working.webp`, supports `custom_orb.gif`/`.webp` drop-in override) + 4 micro equalizer bars + morphing Send/Stop icon button.
  - Smooth hover-to-expand (`OutExpo`) with 450 ms auto-collapse, Pomodoro rim progress arc, and **Drag-and-Drop file attachment** (safe bounded text reads with secret redaction).
- **Shrink-to-Fit Floating Speech Bubble:**
  - Dynamic width (`160–460 px`) hugging text length, re-centered beneath the Poni on **Monitor 1 & Monitor 2** (including negative `Y` coordinates like `(0, -1080)`).
  - Safe regex **Markdown renderer** (`**bold**`, `*italic*`, `` `code` ``, bullet lists) with HTML escaping and snake_case protection.
  - Inline action confirmation card with red-crosshair target thumbnail (`Izinkan` / `Tolak`), zero-dummy progress updates, and hover-aware auto-fade.
- **Invisible to Its Own Eyes (`WDA_EXCLUDEFROMCAPTURE`):**
  - Calls Win32 `SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)` on Poni, Speech Bubble, and Audit Trail viewer (`pixel diff 0.000`).
- **Orchestrator & Parallel Sub-Agents:**
  - `ThreadPoolExecutor(max_workers=3)` coordinating `AppSubAgent`, `VisionSubAgent`, `MemorySubAgent`, `GuiSubAgent` (shared `gui_lock` prevents cursor collisions), and `McpSubAgent`.
  - Action-first routing, `depends_on` sequential chaining, bounded 1× retry/replan, anti-leak reply sanitizer, and zero-token fast-paths (window manager, system controls, reminders, worklog, `memory_forget`).
- **Identity & Local Memory (`SOUL.md` + `MEMORY.md` + SQLite FTS5):**
  - **`SOUL.md`**: customizable personality & response style separate from factual memory.
  - **`MEMORY.md`**: concise long-term facts with dedup (`memory_save`).
  - **Forget Skill (`memory_forget`)**: *"lupakan soal X"* removes matching lines from `MEMORY.md` and rows from SQLite `interactions`, `activity_log`, and `reminders` with confirmation & FTS5 sync.
  - Passive metadata-only `ActivityWatcher` with auto-retention cleanup (`ACTIVITY_RETENTION_DAYS=14`).
- **Sentinel Security Middleware & Audit Trail:**
  - `scrub_sensitive_text()` redacts API keys, Bearer/JWT tokens, OTP codes, reset/magic URLs, and explicit passwords before LLM API calls, selection actions, clipboard error offers, or logs.
  - **Audit Trail** SQLite table (`audit_log`) + compact obsidian-dark viewer (`PySide6-Essentials`, `WDA_EXCLUDEFROMCAPTURE`) accessible from right-click menu & System Tray.
  - **Least-Privilege MCP (`read_only: true` default):** read-oriented tools allowed automatically; write/delete/exec tools blocked and audited.
- **Accessibility-Tree-First (`src/vision/ui_tree.py`):**
  - Bounded Windows UI Automation lookup (`0.4s` timeout, Monitor 2 negative `Y` aware) before falling back to vision screenshots.
- **Human Augmentation & Proactive Companion:**
  - **Select-to-Understand / Translate (`Ctrl+Alt+X`)** & **Smart Rewrite (`Ctrl+Alt+W`)** with clipboard sentinel restore and secret blocking.
  - **Focus & Eye-Care Guard** (`GetLastInputInfo`, 0% CPU polling) with polite cooldown nudges.
  - **Context Resume**, **Daily Worklog** (`data/worklogs/YYYY-MM-DD.md`), and **Smart Reminders** (Snooze / Done).
  - **Clipboard Error Watcher** (event-driven `QClipboard.dataChanged`, no auto-send).
  - **Proactive Ambient Companion** (2-tier 0-token detector + cheap 1× JSON LLM greeting with quiet guard for meetings/banking/login).
  - **Smart Dual-Monitor Window Arranger** (`move`, `snap`, `tile`) & **System Controls** (volume, media, brightness, Pomodoro timer, battery/RAM).

## Global Shortcuts

| Shortcut | Action |
| :--- | :--- |
| `Ctrl+Alt+Esc` | **Global Kill-Switch** — immediately cancels running actions & sub-agents |
| `Ctrl+Alt+R` | **Quick Restart** — graceful shutdown, releases mutex, relaunches MerlinDesk |
| `Ctrl+Alt+X` | **Select-to-Understand / Translate** — explains or translates selected text in bubble |
| `Ctrl+Alt+W` | **Smart Rewrite** — polishes selected text with 1-click `Salin` / `Ganti` |

## Resource Footprint & Benchmark

Measured on Windows 11 (Python 3.11.6, dual stacked monitors: `1920x1200 @ (0,0)` + `1920x1080 @ (0,-1080)`):

| Metric | Result |
| :--- | :--- |
| RAM — Idle (Poni collapsed) | **~103 MB** |
| RAM — Expanded + Bubble active | **~105 MB** |
| RAM — Post-screenshot capture | **~124 MB** |
| `WDA_EXCLUDEFROMCAPTURE` (Poni & Bubble) | **`diff_excl = 0.000`** (verified) |
| DPI Awareness | **`PER_MONITOR_AWARE_V2`** |
| SenseNova (`sensenova-6.8-flash-lite`, `minimal`) | Native tool calling **~1.54s** |
| Orb sprite assets (`128×128`, 32-frame WebP) | `98.4 KB` idle / `104.1 KB` working |

## Architecture

```text
merlin-desk/
├── .env.example                 # Safe placeholder config (never commit .env)
├── .gitignore                   # Excludes .venv/, .env, data/, *.db
├── requirements.txt             # Lean deps (PySide6-Essentials, mss, pyautogui, openai, mcp)
├── SOUL.md                      # Editable Merlin personality & response rules
├── MEMORY.md                    # Editable long-term factual memory
├── mcp_servers.json             # Lazy MCP servers (read_only: true by default)
├── assets/orb/                  # Transparent Siri Sheet animated WebP orbs
├── scripts/
│   ├── build_orb_assets.py      # Pre-renders orb_idle.webp & orb_working.webp
│   ├── launch_merlin.vbs        # Silent pythonw.exe launcher (working dir safe)
│   ├── install_autostart.ps1    # HKCU Run or Task Scheduler installer
│   └── uninstall_autostart.ps1
├── src/
│   ├── main.py                  # DPI lock, Single-Instance Mutex, hotkeys, tray, GUI
│   ├── config.py                # .env loader
│   ├── ui/
│   │   ├── notch_ui.py          # Dynamic Island Poni + Optical Orb + DnD
│   │   ├── bubble.py            # Shrink-to-fit Speech Bubble + Markdown renderer
│   │   ├── audit_viewer.py      # Obsidian-dark Audit Trail viewer
│   │   └── floating_orb.py      # Win32 WDA_EXCLUDEFROMCAPTURE & monitor helpers
│   ├── core/
│   │   ├── orchestrator.py      # Action-first planner, chaining, forget fast-path
│   │   ├── sub_agents.py        # App, Vision, Memory, Gui (UIA-first), MCP
│   │   ├── agent_loop.py        # Bounded observe-think-confirm-act loop
│   │   ├── sentinel.py          # Privacy redaction & MCP read_only gate
│   │   ├── permissions.py       # SAFE_READ / CONFIRM / BLOCKED + hooks
│   │   ├── llm_client.py        # OpenAI-compatible client (Sentinel-scrubbed)
│   │   ├── mcp_client.py        # Lazy stdio MCP client with read_only gate
│   │   ├── selection_assistant.py
│   │   ├── focus_guard.py
│   │   ├── proactive_companion.py
│   │   └── autostart.py
│   ├── vision/
│   │   ├── screen.py            # mss multi-monitor capture & compression
│   │   └── ui_tree.py           # Bounded Windows UI Automation lookup
│   ├── actions/
│   │   ├── desktop.py           # Multi-strategy launcher, smart cursor, click preview
│   │   ├── window_manager.py    # Move / snap / tile dual-monitor work-area aware
│   │   └── system_control.py    # Volume, media, brightness, Pomodoro, battery/RAM
│   └── memory/
│       ├── store.py             # SQLite WAL + FTS5 + SOUL/MEMORY/forget/audit_log
│       ├── watcher.py           # Passive window activity watcher
│       ├── clipboard_watcher.py # Event-driven error detector (secret-filtered)
│       └── insights.py          # Context resume, daily worklog, reminders
└── tests/
    └── test_smoke.py
```

## Windows Setup

1. **Create virtual environment & install lean dependencies:**
   ```powershell
   py -3.11 -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```
2. **Configure `.env`:**
   ```powershell
   Copy-Item .env.example .env
   ```
   Set `LLM_BASE_URL` (without `/chat/completions`), `LLM_API_KEY`, and `LLM_MODEL`.
3. **Run diagnostics & tests:**
   ```powershell
   .\.venv\Scripts\python.exe -m pytest -v
   .\.venv\Scripts\python.exe -m src.main --list-monitors
   .\.venv\Scripts\python.exe -m src.main --test-api
   .\.venv\Scripts\python.exe -m src.main --verify-notch-exclude
   ```
4. **Launch MerlinDesk:**
   ```powershell
   .\.venv\Scripts\python.exe -m src.main
   ```

## Auto-Start on Windows (Background, No Console)

```powershell
.\scripts\install_autostart.ps1 -DryRun                 # Preview HKCU Run entry
.\scripts\install_autostart.ps1                         # Enable via HKCU Run
.\scripts\install_autostart.ps1 -UseTaskScheduler       # Enable with auto-restart
.\scripts\uninstall_autostart.ps1                       # Disable & remove
```

## Security & Privacy Highlights

- **`.env`, `data/`, `*.db`, and `.venv/` are gitignored** — credentials never enter Git.
- **Sentinel Middleware** scrubs API keys, Bearer/JWT tokens, OTP codes, reset/magic links, and explicit passwords before any outbound LLM call or audit log entry.
- **`WDA_EXCLUDEFROMCAPTURE`** prevents MerlinDesk overlays from appearing in screenshots.
- **Fail-safe desktop control**: `pyautogui.FAILSAFE = True`, `REQUIRE_ACTION_CONFIRM=true` by default, cursor save/restore, mouse intervention abort, and `Ctrl+Alt+Esc` kill-switch.
- **Least-privilege MCP**: servers default to `"read_only": true`.

## License

MIT — built for lightweight, privacy-conscious Windows productivity.
