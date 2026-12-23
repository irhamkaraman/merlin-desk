"""Smoke & unit tests for MerlinDesk (Phase 1 + Phase 2)."""

from __future__ import annotations

import io
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

from PIL import Image

from src.actions.desktop import (
    ActionPreview,
    DesktopExecutor,
    LaunchCandidate,
    detect_default_browser_exe,
    find_app_path_in_registry,
    find_start_menu_shortcut,
    norm_to_absolute,
    render_click_preview,
    resolve_launch_candidates,
)
from src.config import Settings, load_settings, normalize_base_url
from src.core.agent_loop import AgentLoop
from src.core.autostart import (
    SingleInstanceGuard,
    build_launch_command,
    is_autostart_enabled,
    restart_app,
    set_autostart_enabled,
)
from src.core.llm_client import LLMResponse, ToolCallRequest
from src.core.mcp_client import LazyMCPClient
from src.actions.system_control import parse_system_command
from src.actions.window_manager import (
    compute_snap_rect,
    compute_tile_rects,
    parse_window_command,
)
from src.core.orchestrator import (
    Orchestrator,
    detect_target_monitor,
    has_action_intent,
    is_screen_query,
    parse_orchestrator_plan,
    read_attached_files_context,
    sanitize_reply,
    try_fast_path,
)
from src.core.focus_guard import FocusGuard
from src.core.proactive_companion import (
    ProactiveCompanion,
    ProactiveSignal,
    detect_proactive_signal,
    is_quiet_window,
    parse_proactive_json,
)
from src.core.selection_assistant import capture_selected_text
from src.memory.clipboard_watcher import contains_secret, detect_error_snippet
from src.memory.insights import (
    add_reminder,
    build_context_resume,
    compute_daily_worklog,
    get_due_reminders,
    list_reminders,
    mark_reminder_done,
    parse_insight_command,
    save_daily_worklog,
    snooze_reminder,
)
from src.core.permissions import PermissionManager, PermissionTier
from src.core.sub_agents import (
    GuiSubAgent,
    SubAgentContext,
    SubAgentTask,
    parse_type_into_app_command,
)
from src.memory.store import MemoryStore
from src.memory.watcher import ActivityWatcher
from src.ui.bubble import (
    compute_bubble_card_width,
    compute_bubble_geometry,
    format_bubble_text,
    strip_markdown_markup,
)
from src.ui.floating_orb import clamp_rect_to_monitors, find_monitor_for_point
from src.ui.notch_ui import (
    ACTIVE_FRAME_MS,
    IDLE_FRAME_MS,
    adaptive_interval_for_state,
    compute_notch_geometry,
    extract_local_paths_from_urls,
    lerp_rgb,
    resolve_orb_asset_paths,
    resolve_ui_font_family,
)
from src.vision.screen import (
    ActiveWindowInfo,
    MonitorInfo,
    compress_image_to_base64,
    enable_dpi_awareness,
    list_monitors,
)

_DUAL_MONITORS = [
    MonitorInfo(index=0, left=0, top=-1080, width=1920, height=2280, is_virtual=True, is_primary=False),
    MonitorInfo(index=1, left=0, top=0, width=1920, height=1200, is_virtual=False, is_primary=True),
    MonitorInfo(index=2, left=0, top=-1080, width=1920, height=1080, is_virtual=False, is_primary=False),
]


def test_normalize_base_url() -> None:
    assert normalize_base_url("https://api.example.com/v1/") == "https://api.example.com/v1"
    assert (
        normalize_base_url("https://api.example.com/v1/chat/completions")
        == "https://api.example.com/v1"
    )
    assert (
        normalize_base_url("https://api.example.com/v1/chat/completions/")
        == "https://api.example.com/v1"
    )


def test_load_settings_defaults() -> None:
    settings = load_settings()
    assert settings.llm_base_url.startswith("http")
    assert not settings.llm_base_url.endswith("/chat/completions")
    assert settings.max_image_width >= 320
    assert 20 <= settings.image_quality <= 95
    assert settings.max_agent_steps >= 1


def test_monitor_enumeration() -> None:
    enable_dpi_awareness()
    monitors = list_monitors(include_virtual=True)
    assert len(monitors) >= 2
    assert monitors[0].is_virtual is True
    for mon in monitors[1:]:
        assert mon.is_virtual is False
        assert mon.width > 0
        assert mon.height > 0


def test_compress_image_to_base64() -> None:
    img = Image.new("RGB", (1920, 1080), color=(30, 40, 50))
    encoded = compress_image_to_base64(img, max_width=640, quality=75, image_format="JPEG")
    assert encoded.encoded_size == (640, 360)
    assert encoded.mime_type == "image/jpeg"
    assert encoded.byte_length > 0
    assert encoded.data_url.startswith("data:image/jpeg;base64,")


def test_memory_store_fts5_and_md(tmp_path: Path) -> None:
    db_file = tmp_path / "test_mem.db"
    md_file = tmp_path / "MEMORY.md"
    store = MemoryStore(db_file, md_file)

    assert store.fts_enabled is True
    store.add_interaction(
        "user",
        "Jelaskan error Kubernetes CrashLoopBackOff di terminal",
        window_title="Windows Terminal",
        monitor_label="Monitor 1",
    )
    store.add_interaction(
        "assistant",
        "Container restart karena missing env variable DATABASE_URL.",
        window_title="Windows Terminal",
        monitor_label="Monitor 1",
        screen_summary="Log pod Kubernetes menunjukkan CrashLoopBackOff",
        elapsed_sec=2.1,
        total_tokens=320,
    )

    hits = store.search("CrashLoopBackOff")
    assert len(hits) == 2
    hits2 = store.search("DATABASE_URL")
    assert len(hits2) == 1
    assert "DATABASE_URL" in hits2[0].content

    store.set_state("orb_position", [120, -640])
    assert store.get_state("orb_position") == [120, -640]

    store.append_memory_note("Bos suka jawaban singkat dan langsung ke inti.")
    assert "Bos suka jawaban singkat" in store.read_memory_md(max_chars=500)
    assert len(store.search_memory_md("singkat")) == 1

    store.append_memory_note("x" * 600)
    assert "dipotong" in store.read_memory_md(max_chars=200)


def test_dual_monitor_negative_y_clamping() -> None:
    mon = find_monitor_for_point(500, -500, _DUAL_MONITORS)
    assert mon is not None and mon.index == 2

    cx, cy = clamp_rect_to_monitors(100, -1120, 76, 76, _DUAL_MONITORS, margin=8)
    assert (cx, cy) == (100, -1072)

    px, py = clamp_rect_to_monitors(1800, -900, 356, 440, _DUAL_MONITORS, margin=10)
    assert (px, py) == (1920 - 356 - 10, -900)

    px1, py1 = clamp_rect_to_monitors(2000, 1150, 76, 76, _DUAL_MONITORS, margin=8)
    assert (px1, py1) == (1920 - 76 - 8, 1200 - 76 - 8)


def test_norm_to_absolute_dual_monitor() -> None:
    mon1 = _DUAL_MONITORS[1]  # 1920x1200 @ (0, 0)
    mon2 = _DUAL_MONITORS[2]  # 1920x1080 @ (0, -1080)

    # Center of Monitor 1
    assert norm_to_absolute(500, 500, mon1) == (960, 600)
    # Edges clamped inside Monitor 1
    assert norm_to_absolute(-50, 1200, mon1) == (0, 1199)
    assert norm_to_absolute(1000, 0, mon1) == (1919, 0)

    # Center of Monitor 2 (negative Y)
    assert norm_to_absolute(500, 500, mon2) == (960, -540)
    # Top-left and bottom-right clamped strictly inside Monitor 2 (-1080..-1)
    assert norm_to_absolute(0, 0, mon2) == (0, -1080)
    assert norm_to_absolute(1000, 1000, mon2) == (1919, -1)


def test_tiered_permissions() -> None:
    pm = PermissionManager(enable_gui_actions=True, require_action_confirm=True)

    # SAFE_READ
    d_read = pm.evaluate("list_monitors", {})
    assert d_read.tier == PermissionTier.SAFE_READ
    assert d_read.allowed is True
    assert d_read.needs_confirmation is False

    # CONFIRM
    d_click = pm.evaluate("click_at", {"monitor_index": 2, "x_norm": 500, "y_norm": 500})
    assert d_click.tier == PermissionTier.CONFIRM
    assert d_click.allowed is True
    assert d_click.needs_confirmation is True

    # BLOCKED destructive commands & credentials
    assert pm.evaluate("type_text", {"text": "rm -rf /tmp/foo"}).tier == PermissionTier.BLOCKED
    assert pm.evaluate("type_text", {"text": "Format-Volume -DriveLetter C"}).tier == PermissionTier.BLOCKED
    assert pm.evaluate("type_text", {"text": "del /s /q C:\\temp"}).tier == PermissionTier.BLOCKED
    assert pm.evaluate("type_text", {"text": "sk-1234567890abcdefghijklmnop"}).tier == PermissionTier.BLOCKED
    assert pm.evaluate("press_hotkey", {"keys": ["ctrl", "alt", "del"]}).tier == PermissionTier.BLOCKED

    # Unknown MCP tool defaults safely to CONFIRM
    d_unknown = pm.evaluate("mcp__custom__do_thing", {})
    assert d_unknown.tier == PermissionTier.CONFIRM
    assert d_unknown.needs_confirmation is True

    # Disabled GUI actions blocks CONFIRM GUI tools
    pm_off = PermissionManager(enable_gui_actions=False, require_action_confirm=True)
    assert pm_off.evaluate("click_at", {"monitor_index": 1, "x_norm": 100, "y_norm": 100}).allowed is False


def test_agent_loop_dry_run_mocked(tmp_path: Path) -> None:
    settings = Settings(
        llm_base_url="https://example.com/v1",
        llm_api_key="sk-test-key-placeholder",
        llm_model="mock-model",
        memory_db_path=tmp_path / "agent.db",
        memory_md_path=tmp_path / "MEMORY.md",
        max_agent_steps=4,
    )
    memory = MemoryStore(settings.memory_db_path, settings.memory_md_path)
    pm = PermissionManager(enable_gui_actions=True, require_action_confirm=True)

    hook_events: list[str] = []
    pm.add_before_hook(lambda name, args: hook_events.append(f"before:{name}"))
    pm.add_after_hook(lambda name, args, res: hook_events.append(f"after:{name}"))

    mock_llm = MagicMock()
    mock_llm.chat.side_effect = [
        LLMResponse(
            content="",
            elapsed_sec=0.1,
            model="mock-model",
            total_tokens=100,
            tool_calls=[
                ToolCallRequest(
                    id="c1",
                    name="click_at",
                    arguments={"monitor_index": 2, "x_norm": 500, "y_norm": 500},
                )
            ],
        ),
        LLMResponse(
            content="Klik berhasil diverifikasi di Monitor 2.",
            elapsed_sec=0.1,
            model="mock-model",
            total_tokens=80,
        ),
    ]

    mock_executor = MagicMock()
    mock_executor.click_at.return_value = "Clicked left x1 at (960, -540) on Monitor 2."

    seen_previews: list[ActionPreview] = []

    def _confirm(preview: ActionPreview) -> bool:
        seen_previews.append(preview)
        return True

    fake_img = Image.new("RGB", (640, 360), color=(20, 20, 20))
    loop = AgentLoop(
        settings=settings,
        llm_client=mock_llm,
        memory=memory,
        permissions=pm,
        executor=mock_executor,
        monitors_provider=lambda: _DUAL_MONITORS,
        capture_fn=lambda idx: (fake_img, _DUAL_MONITORS[idx]),
        confirm_callback=_confirm,
        cancel_event=threading.Event(),
        verify_delay_sec=0.0,
    )

    result = loop.run("Klik tengah Monitor 2", monitor_index=2)

    assert result.cancelled is False
    assert result.steps_taken == 2
    assert result.total_tokens == 180
    assert "verifikasi" in result.final_text
    assert len(seen_previews) == 1
    assert seen_previews[0].abs_x == 960
    assert seen_previews[0].abs_y == -540
    assert seen_previews[0].preview_png is not None
    assert seen_previews[0].preview_png.startswith(b"\x89PNG")
    mock_executor.click_at.assert_called_once()
    assert hook_events == ["before:click_at", "after:click_at"]


def test_agent_loop_cancel_via_event(tmp_path: Path) -> None:
    settings = Settings(
        llm_base_url="https://example.com/v1",
        llm_api_key="sk-test-key-placeholder",
        llm_model="mock-model",
        memory_db_path=tmp_path / "cancel.db",
        memory_md_path=tmp_path / "MEMORY.md",
        max_agent_steps=4,
    )
    memory = MemoryStore(settings.memory_db_path, settings.memory_md_path)
    pm = PermissionManager()
    cancel = threading.Event()
    cancel.set()

    loop = AgentLoop(
        settings=settings,
        llm_client=MagicMock(),
        memory=memory,
        permissions=pm,
        cancel_event=cancel,
        verify_delay_sec=0.0,
    )
    res = loop.run("Apa saja", monitor_index=1)
    assert res.cancelled is True
    assert res.steps_taken == 0


def test_mcp_client_lazy_load_empty(tmp_path: Path) -> None:
    cfg_path = tmp_path / "mcp_servers.json"
    cfg_path.write_text(json.dumps({"servers": {}}), encoding="utf-8")

    client = LazyMCPClient(cfg_path)
    assert client.has_enabled_servers is False
    assert client.is_connected is False
    assert client.discover_tools() == []
    assert client.get_openai_tool_schemas() == []
    assert client.is_connected is False

    # Disabled server must also stay disconnected
    cfg_path.write_text(
        json.dumps(
            {
                "servers": {
                    "demo": {"command": "python", "args": ["-V"], "enabled": False}
                }
            }
        ),
        encoding="utf-8",
    )
    client.refresh_config()
    assert client.has_enabled_servers is False
    assert client.discover_tools() == []
    assert client.is_connected is False


def test_activity_log_fts5_and_retention(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "act.db", tmp_path / "MEMORY.md")
    old_ts = (datetime.now(timezone.utc).astimezone() - timedelta(days=20)).isoformat(timespec="seconds")
    store.record_activity("chrome.exe", "Old Research Tab", 2, created_at=old_ts)
    store.record_activity("Code.exe", "merlin-desk - VS Code", 1)
    store.record_activity("chrome.exe", "YouTube Studio Dashboard", 2)

    all_recent = store.get_recent_activity(limit=10)
    assert len(all_recent) == 3

    mon2_only = store.get_recent_activity(limit=10, monitor_index=2)
    assert len(mon2_only) == 2
    assert all(e.monitor_index == 2 for e in mon2_only)

    hits = store.search_activity("VS Code")
    assert len(hits) == 1
    assert hits[0].app_name == "Code.exe"

    ctx = store.format_recent_activity_context(limit=2, max_chars=300)
    assert "M2" in ctx or "M1" in ctx

    deleted = store.prune_old_activity(retention_days=14)
    assert deleted == 1
    assert len(store.get_recent_activity(limit=10)) == 2


def test_activity_watcher_dedup_and_ignore(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "watch.db", tmp_path / "MEMORY.md")
    win_seq = [
        ActiveWindowInfo(hwnd=1, title="MerlinDesk Orb", class_name="Qt", pid=1, left=100, top=100, right=176, bottom=176),
        ActiveWindowInfo(hwnd=2, title="Terminal Utama", class_name="CASCADIA", pid=10, left=100, top=100, right=900, bottom=700),
        ActiveWindowInfo(hwnd=2, title="Terminal Utama", class_name="CASCADIA", pid=10, left=100, top=100, right=900, bottom=700),
        ActiveWindowInfo(hwnd=3, title="Chrome Dual", class_name="Chrome", pid=20, left=0, top=-1080, right=1920, bottom=0),
    ]
    idx = {"i": 0}

    def _next_win():
        w = win_seq[idx["i"]]
        idx["i"] = min(idx["i"] + 1, len(win_seq) - 1)
        return w

    watcher = ActivityWatcher(
        store,
        enabled=True,
        window_provider=_next_win,
        monitors_provider=lambda: _DUAL_MONITORS,
        app_name_resolver=lambda pid, cls: {10: "WindowsTerminal.exe", 20: "chrome.exe"}.get(pid, cls),
    )

    assert watcher.poll_once() is False  # MerlinDesk Orb ignored
    assert watcher.poll_once() is True   # Terminal Utama M1 logged
    assert watcher.poll_once() is False  # Duplicate skipped
    assert watcher.poll_once() is True   # Chrome Dual M2 (negative Y) logged

    rows = store.get_recent_activity(limit=10)
    assert len(rows) == 2
    assert rows[0].monitor_index == 2
    assert rows[0].app_name == "chrome.exe"
    assert rows[1].monitor_index == 1
    assert rows[1].app_name == "WindowsTerminal.exe"


def test_memory_save_dedup_and_permissions(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "mem.db", tmp_path / "MEMORY.md")
    assert store.memory_save("Bos pakai layout dual monitor vertikal.") is True
    assert store.memory_save("Bos pakai layout dual monitor vertikal.") is False
    assert store.memory_save("   ") is False
    assert len(store.search_memory_md("vertikal")) == 1

    pm = PermissionManager(enable_gui_actions=False, require_action_confirm=True)
    # get_recent_activity is SAFE_READ
    assert pm.evaluate("get_recent_activity", {"limit": 5}).tier == PermissionTier.SAFE_READ
    # memory_save stays CONFIRM even if GUI actions are disabled
    d_save = pm.evaluate("memory_save", {"fact": "User prefers concise Indonesian."})
    assert d_save.tier == PermissionTier.CONFIRM
    assert d_save.allowed is True
    assert d_save.needs_confirmation is True
    # Secrets blocked from MEMORY.md too
    assert pm.evaluate("memory_save", {"fact": "sk-1234567890abcdefghijklmnop"}).tier == PermissionTier.BLOCKED


def test_render_click_preview_dual_monitor() -> None:
    # Monitor 1 (1920x1200 @ (0, 0))
    img1 = Image.new("RGB", (1920, 1200), color=(25, 30, 45))
    png1 = render_click_preview(img1, 960, 600, _DUAL_MONITORS[1], crop_w=320, crop_h=200)
    parsed1 = Image.open(io.BytesIO(png1))
    assert parsed1.size == (320, 200)
    # Center pixel of crop should be red crosshair dot (239, 68, 68)
    assert parsed1.getpixel((160, 100))[:3] == (239, 68, 68)

    # Monitor 2 (1920x1080 @ (0, -1080)) — edge target with negative Y
    img2 = Image.new("RGB", (1920, 1080), color=(15, 20, 30))
    png2 = render_click_preview(img2, 10, -1070, _DUAL_MONITORS[2], crop_w=320, crop_h=200)
    parsed2 = Image.open(io.BytesIO(png2))
    assert parsed2.size == (320, 200)
    # Target clamped near top-left (10, 10) inside crop
    assert parsed2.getpixel((10, 10))[:3] == (239, 68, 68)


def test_orchestrator_plan_and_instant_ack(tmp_path: Path) -> None:
    # Unit test plan parsing + read-only filtering
    raw = json.dumps(
        {
            "ack": "Baik Boss, Merlin cek layar dan riwayat!",
            "plan": [
                {"agent": "vision", "task": "Lihat layar Monitor 2", "monitor": 2},
                {"agent": "memory", "task": "Cek aktivitas terbaru", "monitor": 2},
                {"agent": "app", "task": "buka notepad", "monitor": 1},
            ],
        }
    )
    plan_ro = parse_orchestrator_plan(raw, default_monitor=2, agent_mode=False)
    assert plan_ro.ack.startswith("Baik Boss")
    assert [t.agent for t in plan_ro.tasks] == ["vision", "memory"]  # app blocked in read-only!

    # End-to-end mocked Orchestrator run verifying instant ack before summary
    settings = Settings(
        llm_base_url="https://example.com/v1",
        llm_api_key="sk-test-placeholder",
        llm_model="mock-model",
        memory_db_path=tmp_path / "orch.db",
        memory_md_path=tmp_path / "MEMORY.md",
    )
    memory = MemoryStore(settings.memory_db_path, settings.memory_md_path)
    memory.record_activity("chrome.exe", "Docs Tab", 2)

    mock_llm = MagicMock()
    mock_llm.chat.side_effect = [
        # Stage 1 planner JSON
        LLMResponse(
            content=json.dumps(
                {
                    "ack": "Baik Boss, Merlin cek sekarang!",
                    "plan": [
                        {"agent": "vision", "task": "Ringkas Monitor 2", "monitor": 2},
                        {"agent": "memory", "task": "Riwayat Monitor 2", "monitor": 2},
                    ],
                }
            ),
            elapsed_sec=0.1,
            model="mock-model",
        ),
        # VisionSubAgent call
        LLMResponse(content="Monitor 2 menampilkan Chrome.", elapsed_sec=0.1, model="mock-model"),
        # Stage 3 summary synthesis
        LLMResponse(content="Beress Boss! Chrome kebuka di Monitor 2. Ada lagi?", elapsed_sec=0.1, model="mock-model"),
    ]

    fake_img = Image.new("RGB", (640, 360), color=(20, 20, 20))
    ctx = SubAgentContext(
        settings=settings,
        llm_client=mock_llm,
        memory=memory,
        permissions=PermissionManager(),
        monitors_provider=lambda: _DUAL_MONITORS,
        capture_fn=lambda idx: (fake_img, _DUAL_MONITORS[idx]),
    )

    events: list[str] = []
    orch = Orchestrator(
        ctx,
        max_workers=3,
        on_ack=lambda a: events.append(f"ack:{a}"),
        on_agent_status=lambda i, ag, st, note: events.append(f"st:{ag}:{st}"),
    )
    res = orch.run("Cek layar dan aktivitas Monitor 2", monitor_index=2, agent_mode=True)

    assert res.cancelled is False
    assert len(res.results) == 2
    assert events[0].startswith("ack:Baik Boss")
    assert "Beress Boss" in res.final_text


def test_orchestrator_fast_path_open_app() -> None:
    fp = try_fast_path("Buka Chrome", default_monitor=1, agent_mode=True)
    assert fp is not None
    assert fp.fast_path is True
    assert fp.ack == ""  # No dummy pre-action text before real execution!
    assert fp.tasks[0].agent == "app"
    assert fp.tasks[0].args["target"] == "chrome"

    # Non-JSON plain text reply must NOT fabricate a dummy ack
    plain = parse_orchestrator_plan("Jawaban langsung tanpa JSON.", default_monitor=1)
    assert plain.ack == ""
    assert plain.direct_reply == "Jawaban langsung tanpa JSON."

    # Fast-path must NOT fire in Read-only mode
    assert try_fast_path("Buka Chrome", default_monitor=1, agent_mode=False) is None


def test_parallel_gui_sub_agents_respect_gui_lock(tmp_path: Path) -> None:
    settings = Settings(
        llm_base_url="https://example.com/v1",
        llm_api_key="sk-test-placeholder",
        llm_model="mock-model",
        memory_db_path=tmp_path / "lock.db",
        memory_md_path=tmp_path / "MEMORY.md",
    )
    memory = MemoryStore(settings.memory_db_path, settings.memory_md_path)
    state_lock = threading.Lock()
    active_inside = {"count": 0, "max_seen": 0}

    mock_llm = MagicMock()

    def _slow_chat(*args, **kwargs):
        with state_lock:
            active_inside["count"] += 1
            active_inside["max_seen"] = max(active_inside["max_seen"], active_inside["count"])
        time.sleep(0.08)
        with state_lock:
            active_inside["count"] -= 1
        return LLMResponse(content="Selesai.", elapsed_sec=0.08, model="mock-model")

    mock_llm.chat.side_effect = _slow_chat
    fake_img = Image.new("RGB", (320, 200), color=(10, 10, 10))
    ctx = SubAgentContext(
        settings=settings,
        llm_client=mock_llm,
        memory=memory,
        permissions=PermissionManager(),
        monitors_provider=lambda: _DUAL_MONITORS,
        capture_fn=lambda idx: (fake_img, _DUAL_MONITORS[idx]),
    )

    cancel = threading.Event()
    out: list = []
    t1 = threading.Thread(
        target=lambda: out.append(GuiSubAgent(ctx).run(SubAgentTask("gui", "t1", 1), cancel))
    )
    t2 = threading.Thread(
        target=lambda: out.append(GuiSubAgent(ctx).run(SubAgentTask("gui", "t2", 2), cancel))
    )
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    assert len(out) == 2
    assert all(r.ok for r in out)
    # gui_lock MUST prevent overlapping GUI execution!
    assert active_inside["max_seen"] == 1


def test_orchestrator_cancel_event(tmp_path: Path) -> None:
    settings = Settings(
        llm_base_url="https://example.com/v1",
        llm_api_key="sk-test-placeholder",
        llm_model="mock-model",
        memory_db_path=tmp_path / "ocancel.db",
        memory_md_path=tmp_path / "MEMORY.md",
    )
    memory = MemoryStore(settings.memory_db_path, settings.memory_md_path)
    ctx = SubAgentContext(
        settings=settings,
        llm_client=MagicMock(),
        memory=memory,
        permissions=PermissionManager(),
    )
    cancel = threading.Event()
    cancel.set()
    orch = Orchestrator(ctx, cancel_event=cancel)
    res = orch.run("Buka Chrome", monitor_index=1, agent_mode=True)
    assert res.cancelled is True


def test_notch_and_bubble_geometry_dual_monitor() -> None:
    mon1 = _DUAL_MONITORS[1]  # 1920x1200 @ (0, 0)
    mon2 = _DUAL_MONITORS[2]  # 1920x1080 @ (0, -1080)

    # Poni top-center Monitor 1
    assert compute_notch_geometry(mon1, 188, 36) == ((1920 - 188) // 2, 0)
    # Poni top-center Monitor 2 (negative Y)
    assert compute_notch_geometry(mon2, 540, 96) == ((1920 - 540) // 2, -1080)

    # SpeechBubble directly below Poni on Monitor 1
    bx1, by1 = compute_bubble_geometry(mon1, 36, 430, 120, gap=8)
    assert bx1 == (1920 - 430) // 2
    assert by1 == 44

    # SpeechBubble directly below Poni on Monitor 2 (negative Y)
    bx2, by2 = compute_bubble_geometry(mon2, 96, 430, 140, gap=8)
    assert bx2 == (1920 - 430) // 2
    assert by2 == -1080 + 96 + 8


def test_single_instance_mutex_guard() -> None:
    name = f"Local\\MerlinDeskTestMutex_{threading.get_ident()}_{int(time.time() * 1000)}"
    g1 = SingleInstanceGuard(name)
    g2 = SingleInstanceGuard(name)
    try:
        assert g1.acquire() is True
        assert g2.acquire() is False
        assert g2.already_running is True
    finally:
        g2.release()
        g1.release()

    # After release, acquiring again succeeds
    g3 = SingleInstanceGuard(name)
    try:
        assert g3.acquire() is True
    finally:
        g3.release()


def test_autostart_registry_helper_mocked(tmp_path: Path) -> None:
    fake_store: dict[str, str] = {}

    class _FakeKey:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    class _FakeWinreg:
        HKEY_CURRENT_USER = 1
        KEY_READ = 2
        KEY_SET_VALUE = 4
        REG_SZ = 1

        @staticmethod
        def OpenKey(root, path, reserved, access):
            return _FakeKey()

        @staticmethod
        def QueryValueEx(key, name):
            if name not in fake_store:
                raise FileNotFoundError(name)
            return fake_store[name], 1

        @staticmethod
        def SetValueEx(key, name, reserved, typ, val):
            fake_store[name] = val

        @staticmethod
        def DeleteValue(key, name):
            if name not in fake_store:
                raise FileNotFoundError(name)
            del fake_store[name]

    # Dry-run never mutates registry
    ok, msg = set_autostart_enabled(True, project_root=tmp_path, dry_run=True, reg_module=_FakeWinreg)
    assert ok is True
    assert "[DRY-RUN]" in msg
    assert fake_store == {}

    # Mocked enable -> check -> disable
    ok, _ = set_autostart_enabled(True, project_root=tmp_path, use_vbs=False, reg_module=_FakeWinreg)
    assert ok is True
    assert is_autostart_enabled(reg_module=_FakeWinreg) is True
    assert "pythonw.exe" in build_launch_command(tmp_path, use_vbs=False)

    ok, _ = set_autostart_enabled(False, project_root=tmp_path, reg_module=_FakeWinreg)
    assert ok is True
    assert is_autostart_enabled(reg_module=_FakeWinreg) is False


def test_adaptive_fps_lerp_and_font_fallback() -> None:
    # Adaptive FPS drops in idle once settled
    assert adaptive_interval_for_state("idle", settling=False) == IDLE_FRAME_MS
    assert adaptive_interval_for_state("idle", settling=True) == ACTIVE_FRAME_MS
    assert adaptive_interval_for_state("thinking") == ACTIVE_FRAME_MS
    assert adaptive_interval_for_state("working") == ACTIVE_FRAME_MS
    assert IDLE_FRAME_MS > ACTIVE_FRAME_MS

    # Smooth RGB lerp converges toward target
    start = (0.0, 0.0, 0.0)
    nxt = lerp_rgb(start, (255, 106, 43), factor=0.2)
    assert 49.0 < nxt[0] < 52.0
    assert 20.0 < nxt[1] < 22.0

    # Font resolution prefers Segoe UI Variable and falls back cleanly
    assert resolve_ui_font_family(["Arial", "Segoe UI Variable Text", "Segoe UI"]) == "Segoe UI Variable Text"
    assert (
        resolve_ui_font_family(["Segoe UI Variable Display", "Segoe UI"], prefer_display=True)
        == "Segoe UI Variable Display"
    )
    assert resolve_ui_font_family(["Arial", "Calibri"]) == "Segoe UI"


def test_detect_target_monitor_from_prompt_and_context() -> None:
    # Explicit keywords
    assert detect_target_monitor("cek monitor 1 sekarang", monitors=_DUAL_MONITORS) == 1
    assert detect_target_monitor("lihat layar bawah", monitors=_DUAL_MONITORS) == 1
    assert detect_target_monitor("apa yang ada di laptop", monitors=_DUAL_MONITORS) == 1
    assert detect_target_monitor("cek monitor 2 dong", monitors=_DUAL_MONITORS) == 2
    assert detect_target_monitor("baca error di layar atas", monitors=_DUAL_MONITORS) == 2
    assert detect_target_monitor("cek monitor eksternal", monitors=_DUAL_MONITORS) == 2
    assert detect_target_monitor("tangkap semua layar", monitors=_DUAL_MONITORS) == 0

    # Active window fallback on Monitor 2 (negative Y)
    win_m2 = ActiveWindowInfo(
        hwnd=99, title="Chrome Docs", class_name="Chrome", pid=100, left=100, top=-900, right=1400, bottom=-100
    )
    assert detect_target_monitor("ringkas halaman ini", active_window=win_m2, monitors=_DUAL_MONITORS) == 2

    # Ignore MerlinDesk own windows -> fall back to cursor position on Monitor 2
    win_self = ActiveWindowInfo(
        hwnd=100, title="MerlinDesk Poni", class_name="Qt", pid=101, left=700, top=0, right=1220, bottom=54
    )
    assert (
        detect_target_monitor(
            "lihat ini", active_window=win_self, cursor_pos=(500, -400), monitors=_DUAL_MONITORS
        )
        == 2
    )
    # Cursor on Monitor 1
    assert (
        detect_target_monitor(
            "lihat ini", active_window=win_self, cursor_pos=(500, 400), monitors=_DUAL_MONITORS
        )
        == 1
    )


def test_restart_app_order_and_slim_notch_geometry(tmp_path: Path) -> None:
    events: list[str] = []

    def _shutdown():
        events.append("shutdown")

    def _release():
        events.append("release_mutex")

    def _popen(cmd, cwd=None):
        events.append(f"spawn:{Path(cwd).name if cwd else ''}")

    def _quit():
        events.append("quit")

    # Dry-run executes nothing
    dry_cmd = restart_app(_shutdown, _release, popen_fn=_popen, quit_fn=_quit, root_dir=tmp_path, dry_run=True)
    assert "-m" in dry_cmd and "src.main" in dry_cmd
    assert events == []

    # Real sequence MUST release mutex BEFORE spawning new process
    restart_app(_shutdown, _release, popen_fn=_popen, quit_fn=_quit, root_dir=tmp_path)
    assert events == ["shutdown", "release_mutex", f"spawn:{tmp_path.name}", "quit"]

    # Slim Dynamic Island proportions on Monitor 1 & Monitor 2 (negative Y)
    assert compute_notch_geometry(_DUAL_MONITORS[1], 96, 30) == ((1920 - 96) // 2, 0)
    assert compute_notch_geometry(_DUAL_MONITORS[1], 440, 46) == ((1920 - 440) // 2, 0)
    assert compute_notch_geometry(_DUAL_MONITORS[2], 96, 30) == ((1920 - 96) // 2, -1080)
    assert compute_notch_geometry(_DUAL_MONITORS[2], 440, 46) == ((1920 - 440) // 2, -1080)


def test_bubble_shrink_to_fit_width() -> None:
    from PySide6.QtWidgets import QApplication

    from src.ui.notch_ui import make_ui_font

    _ = QApplication.instance() or QApplication([])
    font = make_ui_font(13.5)

    w_short = compute_bubble_card_width("Baik Boss!", font, min_width=160, max_width=460, h_pad=18)
    w_long = compute_bubble_card_width(
        "Beress bosss, Chrome sudah Merlin buka dan halaman dokumentasinya sedang tampil rapi di Monitor 2!",
        font,
        min_width=160,
        max_width=460,
        h_pad=18,
    )
    assert 160 <= w_short < 220
    assert w_long == 460
    assert w_short < w_long

    # Minimum content width expands card neatly when confirm thumbnail needs room
    w_confirm = compute_bubble_card_width(
        "Konfirmasi", font, min_width=160, max_width=460, h_pad=18, min_content_width=384
    )
    assert w_confirm >= 420


def test_app_launcher_browser_alias_and_app_paths(tmp_path: Path) -> None:
    fake_chrome = tmp_path / "chrome.exe"
    fake_chrome.write_text("stub", encoding="utf-8")

    class _FakeKey:
        def __init__(self, value: str) -> None:
            self._value = value

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    class _FakeReg:
        HKEY_CURRENT_USER = 1
        HKEY_LOCAL_MACHINE = 2
        KEY_READ = 4

        @staticmethod
        def OpenKey(hive, path, reserved, access):
            if "UserChoice" in path:
                return _FakeKey("ChromeHTML")
            if r"App Paths\chrome.exe" in path and hive == _FakeReg.HKEY_LOCAL_MACHINE:
                return _FakeKey(str(fake_chrome))
            raise FileNotFoundError(path)

        @staticmethod
        def QueryValueEx(key, name):
            return key._value, 1

    assert detect_default_browser_exe(reg_module=_FakeReg) == "chrome.exe"
    assert find_app_path_in_registry("chrome", reg_module=_FakeReg) == str(fake_chrome)

    cands = resolve_launch_candidates(
        "browser",
        reg_module=_FakeReg,
        which_fn=lambda exe: None,
        start_menu_dirs=[],
        use_cache=False,
    )
    strategies = [c.strategy for c in cands]
    assert "app_paths" in strategies
    assert "url_https" in strategies
    assert any(c.value == str(fake_chrome) for c in cands)


def test_app_launcher_start_menu_lnk_fallback(tmp_path: Path) -> None:
    menu_dir = tmp_path / "Programs"
    menu_dir.mkdir()
    (menu_dir / "Uninstall SuperNote.lnk").write_text("", encoding="utf-8")
    good_lnk = menu_dir / "SuperNote Studio.lnk"
    good_lnk.write_text("", encoding="utf-8")

    found = find_start_menu_shortcut("supernote", search_dirs=[menu_dir], use_cache=False)
    assert found == str(good_lnk)


def test_open_app_strategy_fallback_on_file_not_found() -> None:
    cands = [
        LaunchCandidate("path", "Chrome", "missing_chrome.exe", "chrome"),
        LaunchCandidate("app_paths", "Chrome", r"C:\Fake\chrome.exe", "chrome"),
    ]
    calls: list[str] = []

    def _fake_popen(args, shell=False):
        target = args[0]
        calls.append(target)
        if target == "missing_chrome.exe":
            raise FileNotFoundError("not found")
        return MagicMock()

    executor = DesktopExecutor()
    out = executor.open_app(
        "browser",
        verify=False,
        candidates_override=cands,
        popen_fn=_fake_popen,
    )
    assert calls == ["missing_chrome.exe", r"C:\Fake\chrome.exe"]
    assert "Chrome sudah dibuka" in out
    assert "app_paths" in out


def test_orchestrator_bounded_retry_on_app_failure(tmp_path: Path) -> None:
    settings = Settings(
        llm_base_url="https://example.com/v1",
        llm_api_key="sk-test-placeholder",
        llm_model="mock-model",
        memory_db_path=tmp_path / "retry.db",
        memory_md_path=tmp_path / "MEMORY.md",
    )
    memory = MemoryStore(settings.memory_db_path, settings.memory_md_path)
    pm = PermissionManager(enable_gui_actions=True, require_action_confirm=False)

    mock_exec = MagicMock()
    mock_exec.open_app.side_effect = [
        FileNotFoundError("WinError 2: Browser"),
        "Chrome sudah dibuka (via app_paths).",
    ]
    mock_llm = MagicMock()
    mock_llm.chat.return_value = LLMResponse(content="chrome.exe", elapsed_sec=0.1, model="mock-model")

    ctx = SubAgentContext(
        settings=settings,
        llm_client=mock_llm,
        memory=memory,
        permissions=pm,
        executor=mock_exec,
    )
    orch = Orchestrator(ctx)
    res = orch.run("buka browser", monitor_index=1, agent_mode=True)
    assert res.cancelled is False
    assert len(res.results) == 1
    assert res.results[0].ok is True
    assert "Chrome sudah dibuka" in res.final_text
    assert mock_exec.open_app.call_count == 2


def test_action_first_routing_and_typing_parser() -> None:
    # Intent detection
    assert has_action_intent("ketikkan hello di PowerShell") is True
    assert is_screen_query("ketikkan hello di PowerShell") is False
    assert is_screen_query("apa yang ada di layar sekarang?") is True

    # Parser extracts (app, text, press_enter) accurately
    assert parse_type_into_app_command("ketikkan hello di PowerShell") == ("PowerShell", "hello", False)
    assert parse_type_into_app_command("tulis 'pytest -v' di terminal lalu enter") == (
        "terminal",
        "pytest -v",
        True,
    )

    # Fast-path routes directly to gui (never vision!)
    fp = try_fast_path("ketikkan hello di PowerShell", default_monitor=1, agent_mode=True)
    assert fp is not None
    assert len(fp.tasks) == 1
    assert fp.tasks[0].agent == "gui"
    assert fp.tasks[0].args["app"] == "PowerShell"
    assert fp.tasks[0].args["text"] == "hello"

    # Even if LLM planner wrongly emits vision-only for an action command, guard reroutes to gui!
    bad_plan_json = json.dumps(
        {
            "ack": "",
            "plan": [{"agent": "vision", "task": "Lihat PowerShell", "monitor": 1}],
        }
    )
    fixed = parse_orchestrator_plan(
        bad_plan_json,
        default_monitor=1,
        agent_mode=True,
        user_prompt="ketikkan hello di PowerShell",
    )
    assert fixed.tasks[0].agent == "gui"


def test_anti_leak_sanitize_reply() -> None:
    leaked = (
        "Pada layar monitor 1, jendela MerlinDesk Poni menampilkan hasil verifikasi "
        "'pytest -v: 30 passed in 3.33s' dengan jendela PowerShell terbuka di atasnya."
    )
    # Must block raw screenshot leak on action commands
    cleaned = sanitize_reply(leaked, "ketikkan hello di PowerShell")
    assert "Pada layar monitor 1" not in cleaned
    assert "MerlinDesk Poni" not in cleaned

    # Allowed when user explicitly asks what's on screen
    assert sanitize_reply(leaked, "apa yang ada di layar?") == leaked


def test_depends_on_sequential_chaining_and_real_progress(tmp_path: Path) -> None:
    settings = Settings(
        llm_base_url="https://example.com/v1",
        llm_api_key="sk-test-placeholder",
        llm_model="mock-model",
        memory_db_path=tmp_path / "chain.db",
        memory_md_path=tmp_path / "MEMORY.md",
    )
    memory = MemoryStore(settings.memory_db_path, settings.memory_md_path)
    pm = PermissionManager(enable_gui_actions=True, require_action_confirm=False)

    order: list[str] = []
    progress_events: list[str] = []

    mock_exec = MagicMock()
    mock_exec.open_app.side_effect = lambda target, cancel_event=None: (
        order.append(f"open:{target}"),
        "PowerShell sudah dibuka.",
    )[1]
    mock_exec.focus_window.side_effect = lambda name, cancel_event=None: (
        order.append(f"focus:{name}"),
        (True, "Windows PowerShell"),
    )[1]
    mock_exec.type_into_active.side_effect = lambda text, press_enter=False, cancel_event=None: (
        order.append(f"type:{text}"),
        "Teks diketik ke Windows PowerShell.",
    )[1]

    mock_llm = MagicMock()
    mock_llm.chat.side_effect = [
        # Planner returns sequential app -> gui with depends_on:[0]
        LLMResponse(
            content=json.dumps(
                {
                    "ack": "",
                    "plan": [
                        {"agent": "app", "task": "buka powershell", "monitor": 1, "args": {"target": "powershell"}},
                        {
                            "agent": "gui",
                            "task": "ketik hello di powershell",
                            "monitor": 1,
                            "args": {"app": "powershell", "text": "hello", "press_enter": False},
                            "depends_on": [0],
                        },
                    ],
                }
            ),
            elapsed_sec=0.1,
            model="mock-model",
        ),
        # Summary synthesis
        LLMResponse(
            content="Beress Bos, PowerShell sudah dibuka dan 'hello' sudah Merlin ketik.",
            elapsed_sec=0.1,
            model="mock-model",
        ),
    ]

    ctx = SubAgentContext(
        settings=settings,
        llm_client=mock_llm,
        memory=memory,
        permissions=pm,
        executor=mock_exec,
        on_progress=lambda txt: progress_events.append(txt),
    )
    orch = Orchestrator(ctx)
    res = orch.run("buka powershell lalu ketik hello", monitor_index=1, agent_mode=True)

    assert res.cancelled is False
    # app MUST run strictly before gui!
    assert order == ["open:powershell", "focus:powershell", "type:hello"]
    # Real progress events emitted in exact execution order!
    assert any("Membuka" in p for p in progress_events)
    assert any("Fokus ke" in p for p in progress_events)
    assert any("Mengetik di" in p for p in progress_events)
    assert "Beress Bos" in res.final_text


def test_new_shell_and_type_permissions() -> None:
    pm = PermissionManager(enable_gui_actions=True, require_action_confirm=True)
    assert pm.evaluate("focus_window", {"app_or_title": "PowerShell"}).tier == PermissionTier.SAFE_READ
    assert pm.evaluate("type_into_active", {"text": "hello"}).tier == PermissionTier.CONFIRM
    assert pm.evaluate("run_shell_command", {"command": "Get-Date"}).tier == PermissionTier.CONFIRM
    assert pm.evaluate("run_shell_command", {"command": "rm -rf /"}).tier == PermissionTier.BLOCKED
    assert pm.evaluate("run_shell_command", {"command": "Format-Volume -DriveLetter C"}).tier == PermissionTier.BLOCKED
    assert pm.evaluate("type_into_active", {"text": "sk-1234567890abcdefghijklmnop"}).tier == PermissionTier.BLOCKED


def test_clipboard_error_detector_and_secret_filter() -> None:
    tb = "Traceback (most recent call last):\n  File 'a.py', line 1\nModuleNotFoundError: No module named 'foo'"
    summary = detect_error_snippet(tb)
    assert summary is not None and "ModuleNotFoundError" in summary

    assert detect_error_snippet("Halo Bos, ini catatan biasa.") is None

    # Secrets / API keys MUST be filtered out even if mixed with an error!
    leaked = "RuntimeError: failed auth with sk-1234567890abcdefghijklmnop"
    assert contains_secret(leaked) is True
    assert detect_error_snippet(leaked) is None
    assert contains_secret("Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9") is True


def test_window_arranger_geometry_dual_monitor() -> None:
    wa1 = (0, 0, 1920, 1152)       # Monitor 1 with taskbar
    wa2 = (0, -1080, 1920, 0)      # Monitor 2 (negative Y)

    assert compute_snap_rect("left", wa1) == (0, 0, 960, 1152)
    assert compute_snap_rect("right", wa1) == (960, 0, 960, 1152)
    assert compute_snap_rect("maximize", wa2) == (0, -1080, 1920, 1080)

    left_r, right_r = compute_tile_rects(wa2)
    assert left_r == (0, -1080, 960, 1080)
    assert right_r == (960, -1080, 960, 1080)

    assert parse_window_command("split vs code kiri dan powershell kanan di layar atas") == (
        "tile_two_windows",
        {"app_a": "vs code", "app_b": "powershell", "monitor_index": 2},
    )
    assert parse_window_command("pindahkan chrome ke monitor 2") == (
        "move_window_to_monitor",
        {"app_or_title": "chrome", "monitor_index": 2},
    )
    assert parse_window_command("snap notepad ke kanan") == (
        "snap_window",
        {"app_or_title": "notepad", "position": "right", "monitor_index": None},
    )


def test_system_control_fast_path_parsing() -> None:
    assert parse_system_command("naikkan volume") == ("volume", {"action": "up", "steps": 5})
    assert parse_system_command("turunkan volume") == ("volume", {"action": "down", "steps": 5})
    assert parse_system_command("mute") == ("volume", {"action": "mute"})
    assert parse_system_command("pause") == ("media", {"action": "toggle"})
    assert parse_system_command("next lagu") == ("media", {"action": "next"})
    assert parse_system_command("kecerahan 70%") == ("brightness", {"percent": 70})
    assert parse_system_command("timer fokus 25 menit") == (
        "timer_start",
        {"seconds": 1500, "label": "25 menit"},
    )
    assert parse_system_command("batalkan timer") == ("timer_stop", {})
    assert parse_system_command("cek baterai dan RAM") == ("system_status", {})


def test_drag_drop_urls_and_safe_file_context(tmp_path: Path) -> None:
    from PySide6.QtCore import QUrl

    note = tmp_path / "notes.py"
    note.write_text("print('hello merlin')\n" * 300, encoding="utf-8")
    secret_file = tmp_path / "env_leak.txt"
    secret_file.write_text("api_key=sk-1234567890abcdefghijklmnop", encoding="utf-8")
    bin_file = tmp_path / "image.png"
    bin_file.write_bytes(b"\x89PNG\r\n\x1a\n")

    dropped = extract_local_paths_from_urls(
        [
            QUrl.fromLocalFile(str(note)),
            QUrl("https://example.com"),
            QUrl.fromLocalFile(str(tmp_path / "missing.txt")),
        ]
    )
    assert dropped == [str(note)]

    ctx = read_attached_files_context(
        [str(note), str(secret_file), str(bin_file)],
        max_chars_per_file=200,
        max_total_chars=600,
    )
    assert "notes.py" in ctx and "dipotong" in ctx
    assert "disensor" in ctx and "sk-123456" not in ctx
    assert "image.png" in ctx and "tidak dibaca" in ctx


def test_selection_assistant_secret_filter_and_empty_clipboard() -> None:
    clip = {"val": "original clipboard"}

    def _get():
        return clip["val"]

    def _set(v):
        clip["val"] = v

    # Empty selection (copy does not overwrite sentinel) -> silent ("", False) + clipboard restored!
    txt, blocked = capture_selected_text(
        copy_fn=lambda: None,
        get_clip=_get,
        set_clip=_set,
        active_title_fn=lambda: "Notepad",
        settle_sec=0.0,
    )
    assert (txt, blocked) == ("", False)
    assert clip["val"] == "original clipboard"

    # Secret selection -> blocked and clipboard restored!
    txt2, blocked2 = capture_selected_text(
        copy_fn=lambda: clip.__setitem__("val", "api_key=sk-1234567890abcdefghijklmnop"),
        get_clip=_get,
        set_clip=_set,
        active_title_fn=lambda: "VS Code",
        settle_sec=0.0,
    )
    assert (txt2, blocked2) == ("", True)
    assert clip["val"] == "original clipboard"

    # Normal selection -> returned cleanly and clipboard restored!
    txt3, blocked3 = capture_selected_text(
        copy_fn=lambda: clip.__setitem__("val", "Hello world"),
        get_clip=_get,
        set_clip=_set,
        active_title_fn=lambda: "Chrome",
        settle_sec=0.0,
    )
    assert (txt3, blocked3) == ("Hello world", False)
    assert clip["val"] == "original clipboard"


def test_focus_guard_nudge_idle_reset_and_cooldown() -> None:
    clock = {"now": 0.0}
    idle = {"sec": 0.0}
    fg = FocusGuard(
        enabled=True,
        break_minutes=60,
        idle_reset_minutes=3,
        cooldown_minutes=20,
        idle_provider=lambda: idle["sec"],
        clock_fn=lambda: clock["now"],
    )

    clock["now"] = 30 * 60
    assert fg.check() is None  # not yet 60 min

    clock["now"] = 61 * 60
    nudge = fg.check()
    assert nudge is not None and "istirahatkan mata" in nudge

    # Cooldown prevents nagging 5 min later
    clock["now"] = 66 * 60
    assert fg.check() is None

    # After 3+ min idle break, session resets cleanly
    idle["sec"] = 200.0
    clock["now"] = 90 * 60
    assert fg.check() is None
    idle["sec"] = 0.0
    clock["now"] = 100 * 60
    assert fg.check() is None


def test_insights_worklog_resume_and_reminders_crud(tmp_path: Path) -> None:
    from datetime import datetime, timedelta, timezone

    store = MemoryStore(tmp_path / "ins.db", tmp_path / "MEMORY.md")
    now = datetime.now(timezone.utc).astimezone().replace(hour=12, minute=0, second=0, microsecond=0)
    today_str = now.strftime("%Y-%m-%d")

    t0 = (now - timedelta(minutes=25)).isoformat(timespec="seconds")
    t1 = (now - timedelta(minutes=10)).isoformat(timespec="seconds")
    store.record_activity("Code.exe", "merlin-desk", 1, created_at=t0)
    store.record_activity("chrome.exe", "Docs", 2, created_at=t1)

    resume = build_context_resume(store)
    assert "Code.exe" in resume and "chrome.exe" in resume

    summary, md = compute_daily_worklog(store, date_str=today_str)
    assert "Code.exe" in summary and "Worklog" in md

    saved_md = save_daily_worklog(store, date_str=today_str, worklog_dir=tmp_path / "worklogs")
    assert saved_md.exists() and "Code.exe" in saved_md.read_text(encoding="utf-8")

    # Reminder CRUD + due + snooze + done
    rid = add_reminder(store, "push repo", now - timedelta(minutes=1))
    assert len(list_reminders(store)) == 1
    assert len(get_due_reminders(store, now=now)) == 1

    snooze_reminder(store, rid, minutes=15, now=now)
    assert len(get_due_reminders(store, now=now)) == 0
    assert len(get_due_reminders(store, now=now + timedelta(minutes=16))) == 1

    mark_reminder_done(store, rid)
    assert len(list_reminders(store, status="pending")) == 0

    # Natural Indonesian parser checks
    assert parse_insight_command("tadi sampai mana?") == ("context_resume", {})
    assert parse_insight_command("rekap hari ini") == ("daily_worklog", {"save": False})
    assert parse_insight_command("simpan worklog") == ("daily_worklog", {"save": True})
    assert parse_insight_command("cek pengingat") == ("list_reminders", {})
    rem = parse_insight_command("ingetin 30 menit lagi push repo", now=now)
    assert rem is not None and rem[0] == "add_reminder" and rem[1]["text"] == "push repo"


def test_proactive_triggers_and_quiet_guard() -> None:
    from src.memory.store import ActivityEntry

    # 1. media_relax
    sig_media = detect_proactive_signal(
        app_name="chrome.exe",
        window_title="Inception - Netflix",
        window_duration_min=3,
        recent_activity=[],
    )
    assert sig_media is not None and sig_media.trigger_type == "media_relax"

    # 2. ai_chat_struggle via switches
    recent_ai = [
        ActivityEntry(1, "2026-12-23T10:00:00+07:00", "chrome.exe", "ChatGPT", 2),
        ActivityEntry(2, "2026-12-23T10:01:00+07:00", "Code.exe", "main.py - Visual Studio Code", 1),
        ActivityEntry(3, "2026-12-23T10:02:00+07:00", "chrome.exe", "ChatGPT", 2),
        ActivityEntry(4, "2026-12-23T10:03:00+07:00", "Code.exe", "main.py - Visual Studio Code", 1),
    ]
    sig_ai = detect_proactive_signal(
        app_name="chrome.exe",
        window_title="ChatGPT - Prompt Draft",
        window_duration_min=2,
        recent_activity=recent_ai,
    )
    assert sig_ai is not None and sig_ai.trigger_type == "ai_chat_struggle"

    # 3. deep_work_stuck
    sig_work = detect_proactive_signal(
        app_name="Code.exe",
        window_title="agent_loop.py - Visual Studio Code",
        window_duration_min=18,
        recent_activity=[],
    )
    assert sig_work is not None and sig_work.trigger_type == "deep_work_stuck"

    # 4. welcome_back
    sig_wb = detect_proactive_signal(
        app_name="Code.exe",
        window_title="merlin-desk",
        window_duration_min=0,
        recent_activity=[],
        just_returned_from_idle=True,
    )
    assert sig_wb is not None and sig_wb.trigger_type == "welcome_back"

    # Quiet guard blocks meetings & sensitive/bank/login windows
    assert is_quiet_window("Zoom.exe", "Zoom Meeting") is True
    assert is_quiet_window("chrome.exe", "Google Meet - abc-def") is True
    assert is_quiet_window("chrome.exe", "Sign in - BCA Mobile Bank") is True
    assert is_quiet_window("chrome.exe", "New Tab - Incognito") is True
    assert is_quiet_window("Code.exe", "main.py") is False


def test_proactive_cooldown_and_json_parser(tmp_path: Path) -> None:
    clock = {"now": 100.0}
    comp = ProactiveCompanion(enabled=True, cooldown_minutes=15, recent_prompt_quiet_sec=180, clock_fn=lambda: clock["now"])

    # Recent user prompt silences companion for 3 min
    comp.note_user_prompt()
    assert comp.is_quiet_now("chrome.exe", "YouTube") is True
    clock["now"] += 200.0
    assert comp.is_quiet_now("chrome.exe", "YouTube") is False

    # JSON parsing
    parsed = parse_proactive_json('{"should_speak": true, "message": "Lagi nonton nih Bos!", "suggested_prompt": "pause"}')
    assert parsed.should_speak is True
    assert parsed.suggested_prompt == "pause"
    assert parse_proactive_json('{"should_speak": false, "message": ""}').should_speak is False

    # Mocked Tier 2 generate_message sets cooldown
    store = MemoryStore(tmp_path / "pro.db", tmp_path / "MEMORY.md")
    mock_llm = MagicMock()
    mock_llm.chat.return_value = LLMResponse(
        content='{"should_speak": true, "message": "Bos mau Merlin bantu rapikan prompt?", "suggested_prompt": "rapikan prompt"}',
        elapsed_sec=0.2,
        model="mock-model",
    )
    sig = ProactiveSignal("ai_chat_struggle", "chrome.exe", "ChatGPT", 6, "test")
    out = comp.generate_message(sig, llm_client=mock_llm, memory=store)
    assert out.should_speak is True
    assert out.suggested_prompt == "rapikan prompt"
    # Immediately in cooldown afterward
    assert comp.is_quiet_now("chrome.exe", "YouTube") is True
    # Force bypasses cooldown for manual test (still respects sensitive windows!)
    assert comp.is_quiet_now("chrome.exe", "YouTube", force=True) is False
    assert comp.is_quiet_now("chrome.exe", "Bank Login", force=True) is True


def test_orb_sprite_assets_and_custom_override(tmp_path: Path) -> None:
    idle_p, work_p, is_custom = resolve_orb_asset_paths()
    assert is_custom is False
    assert idle_p is not None and idle_p.exists() and idle_p.stat().st_size < 250 * 1024
    assert work_p is not None and work_p.exists() and work_p.stat().st_size < 250 * 1024

    # Verify 100% transparent corners on rendered animated WebPs
    for p in (idle_p, work_p):
        im = Image.open(p)
        assert im.size == (128, 128)
        assert getattr(im, "n_frames", 1) >= 24
        rgba = im.convert("RGBA")
        assert rgba.getpixel((0, 0))[3] == 0
        assert rgba.getpixel((127, 127))[3] == 0

    # Custom override takes precedence automatically
    custom = tmp_path / "custom_orb.gif"
    custom.write_bytes(b"GIF89a")
    c_idle, c_work, c_flag = resolve_orb_asset_paths(tmp_path)
    assert c_flag is True
    assert c_idle == custom and c_work == custom


def test_format_bubble_text_markdown_and_xss_safety() -> None:
    sample = (
        "Itu 3 pintasan:\n"
        "- **Ctrl+Alt+X** — *jelaskan* dengan `my_var_name`\n"
        "- _miring_ dan <script>alert(1)</script>\n"
        "1. tetap rapi"
    )
    rendered = format_bubble_text(sample)
    assert "<b>Ctrl+Alt+X</b>" in rendered
    assert "<i>jelaskan</i>" in rendered
    assert "<i>miring</i>" in rendered
    assert "Consolas,monospace" in rendered and "my_var_name" in rendered
    # snake_case inside code or plain text MUST NOT become italic!
    plain_snake = format_bubble_text("variabel my_var_name aktif")
    assert "<i>" not in plain_snake and "my_var_name" in plain_snake
    # HTML escaping MUST run first
    assert "<script>" not in rendered
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in rendered
    # Bullet lines converted to • and numbered lines kept intact
    assert "• <b>Ctrl+Alt+X</b>" in rendered
    assert "1. tetap rapi" in rendered

    # Plain width stripping removes ** / * / ` markup cleanly
    stripped = strip_markdown_markup("- **Ctrl+Alt+X** — `kode`")
    assert stripped == "• Ctrl+Alt+X — kode"


def test_load_soul_and_memory_forget(tmp_path: Path) -> None:
    from datetime import datetime, timezone

    soul_file = tmp_path / "SOUL.md"
    soul_file.write_text("# Merlin SOUL\n" + ("Panggil user Bos. " * 60), encoding="utf-8")
    mem_file = tmp_path / "MEMORY.md"
    mem_file.write_text(
        "# Memory\n\n## User Preferences\n- Suka kopi tubruk\n- Tema gelap\n\n## Notes\n- Proyek alpha rahasia\n",
        encoding="utf-8",
    )
    store = MemoryStore(tmp_path / "p10.db", mem_file, soul_path=soul_file)

    soul_text = store.load_soul(max_chars=120)
    assert soul_text.startswith("# Merlin SOUL") and len(soul_text) <= 125
    assert "# Merlin SOUL" in store.build_system_prompt(max_soul_chars=120)

    store.add_interaction("user", "Info soal kopi tubruk dong")
    store.add_interaction("user", "Info soal cuaca cerah")
    store.record_activity("chrome.exe", "Resep Kopi Tubruk", 1)
    store.record_activity("Code.exe", "main.py", 1)
    add_reminder(store, "beli kopi tubruk", datetime.now(timezone.utc).astimezone())

    counts = store.memory_forget("kopi tubruk")
    assert counts == {"memory_md": 1, "interactions": 1, "activity_log": 1, "reminders": 1}

    # Headings preserved, unrelated facts untouched
    md_after = mem_file.read_text(encoding="utf-8")
    assert "## User Preferences" in md_after
    assert "Tema gelap" in md_after
    assert "kopi tubruk" not in md_after.lower()
    assert len(store.get_recent(limit=10)) == 1
    assert len(store.get_recent_activity(limit=10)) == 1
    assert len(list_reminders(store)) == 0

    # Forget command parser + permission tier (allowed even if ENABLE_GUI_ACTIONS=false)
    from src.core.orchestrator import parse_forget_command

    assert parse_forget_command("lupakan soal kopi tubruk") == "kopi tubruk"
    assert parse_forget_command("hapus ingatan tentang mantan") == "mantan"
    pm_ro = PermissionManager(enable_gui_actions=False, require_action_confirm=True)
    dec = pm_ro.evaluate("memory_forget", {"topic": "kopi"})
    assert dec.tier == PermissionTier.CONFIRM and dec.allowed is True and dec.needs_confirmation is True


def test_sentinel_scrub_sensitive_text() -> None:
    from src.core.sentinel import contains_sensitive_data, scrub_sensitive_text

    # API key + Bearer + JWT
    raw_keys = (
        "key=sk-1234567890abcdefghijklmnop "
        "Authorization: Bearer abcdef1234567890xyz "
        "jwt=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.TJVA95OrM7E2cBab30RMHrHDcEfxjoYZgeFONFh7HgQ"
    )
    scrubbed = scrub_sensitive_text(raw_keys)
    assert "sk-1234567890" not in scrubbed
    assert "abcdef1234567890xyz" not in scrubbed
    assert "eyJhbGciOiJIUzI1NiJ9" not in scrubbed
    assert scrubbed.count("[REDACTED_TOKEN]") >= 2

    # OTP codes
    raw_otp = "Kode verifikasi Anda adalah 482910 dan OTP: 9304"
    sc_otp = scrub_sensitive_text(raw_otp)
    assert "482910" not in sc_otp and "9304" not in sc_otp
    assert "[REDACTED_OTP]" in sc_otp

    # Reset-password / magic links
    raw_url = "Klik https://app.example.com/reset-password?token=abc123def456 segera"
    sc_url = scrub_sensitive_text(raw_url)
    assert "abc123def456" not in sc_url and "[REDACTED_URL]" in sc_url

    # Explicit password
    raw_pwd = "password=supersecret99"
    sc_pwd = scrub_sensitive_text(raw_pwd)
    assert "supersecret99" not in sc_pwd and "[REDACTED_SECRET]" in sc_pwd

    # Normal text untouched
    assert contains_sensitive_data("Halo Bos, jalankan pytest hari ini!") is False


def test_ui_tree_bounds_monitor2_negative_y() -> None:
    from src.vision.ui_tree import UIElementInfo, element_center, find_best_ui_element

    els = [
        UIElementInfo("Cancel", "Button", 100, -200, 180, -160),
        UIElementInfo("Save Changes", "Button", 200, -500, 340, -450),
        UIElementInfo("Search", "Edit", 400, -900, 700, -860),
    ]
    hit = find_best_ui_element(els, "save", preferred_type="Button")
    assert hit is not None and hit.name == "Save Changes"
    assert element_center(hit) == (270, -475)  # negative Y preserved accurately!


def test_audit_log_scrubbing_and_mcp_readonly_gate(tmp_path: Path) -> None:
    from src.core.mcp_client import LazyMCPClient, load_mcp_configs
    from src.core.sentinel import is_mcp_tool_allowed_readonly

    store = MemoryStore(tmp_path / "audit.db", tmp_path / "MEMORY.md")
    store.record_audit(
        "gui",
        "type_into_active",
        "PowerShell",
        "CONFIRMED",
        "OK",
        "secret sk-1234567890abcdefghijklmnop otp 552190",
    )
    rows = store.get_recent_audit(limit=10)
    assert len(rows) == 1
    assert rows[0].agent == "gui"
    assert "sk-1234567890" not in rows[0].detail and "552190" not in rows[0].detail
    assert "[REDACTED_TOKEN]" in rows[0].detail and "[REDACTED_OTP]" in rows[0].detail

    # MCP read_only=true defaults & gate enforcement
    cfg_file = tmp_path / "mcp.json"
    cfg_file.write_text(
        json.dumps({"servers": {"docs": {"command": "python", "args": ["-m", "srv"], "enabled": True}}}),
        encoding="utf-8",
    )
    cfgs = load_mcp_configs(cfg_file)
    assert len(cfgs) == 1 and cfgs[0].read_only is True

    assert is_mcp_tool_allowed_readonly("list_items")[0] is True
    assert is_mcp_tool_allowed_readonly("get_status")[0] is True
    assert is_mcp_tool_allowed_readonly("search_docs")[0] is True
    assert is_mcp_tool_allowed_readonly("delete_file")[0] is False
    assert is_mcp_tool_allowed_readonly("write_note")[0] is False
    assert is_mcp_tool_allowed_readonly("run_cmd")[0] is False
    assert is_mcp_tool_allowed_readonly("unknown_op")[0] is False

    client = LazyMCPClient(cfg_file, audit_store=store)
    t_allow, _ = client._evaluate_readonly_gate(cfgs[0], "list_notes")
    t_block, _ = client._evaluate_readonly_gate(cfgs[0], "delete_note")
    assert t_allow == PermissionTier.SAFE_READ
    assert t_block == PermissionTier.BLOCKED


def test_bug1_terminal_focus_aliases_and_retry() -> None:
    import pytest

    import src.actions.desktop as desktop_mod
    from src.actions.desktop import DesktopExecutor, VisibleWindow

    # Ensure ctypes is imported at module level (root cause of NameError!)
    assert hasattr(desktop_mod, "ctypes")

    # Monitor 2 negative Y terminal window matching alias 'terminal'
    term_win = VisibleWindow(
        hwnd=4242,
        title="Windows PowerShell",
        process_name="WindowsTerminal.exe",
        pid=1234,
        left=100,
        top=-900,
        right=1100,
        bottom=-200,
    )
    fg_seq = iter([9999, 4242])  # 1st attempt blocked (still MerlinDesk/other), 2nd retry succeeds!
    attempts: list[int] = []

    def _fake_focus(hwnd: int, rect=None) -> bool:
        attempts.append(hwnd)
        return True

    executor = DesktopExecutor()
    ok, msg = executor.focus_window(
        "terminal",
        windows_provider=lambda: [term_win],
        focus_fn=_fake_focus,
        foreground_hwnd_fn=lambda: next(fg_seq),
    )
    assert ok is True and "PowerShell" in msg
    assert attempts == [4242, 4242]

    # type_into_active refuses to type when foreground is still MerlinDesk
    with pytest.raises(RuntimeError, match="MerlinDesk"):
        from unittest.mock import patch

        from src.vision.screen import ActiveWindowInfo

        with patch(
            "src.vision.screen.get_active_window_info",
            return_value=ActiveWindowInfo(1, "MerlinDesk Poni", "Qt", 10, 0, 0, 100, 30),
        ):
            executor.type_into_active("echo MerlinOK", press_enter=True)


def test_bug2_short_term_memory_prevents_vscode_hijack(tmp_path: Path) -> None:
    settings = Settings(
        llm_base_url="https://example.com/v1",
        llm_api_key="sk-test-placeholder",
        llm_model="mock-model",
        memory_db_path=tmp_path / "stm.db",
        memory_md_path=tmp_path / "MEMORY.md",
    )
    memory = MemoryStore(settings.memory_db_path, settings.memory_md_path)
    pm = PermissionManager(enable_gui_actions=True, require_action_confirm=False)

    # Old unrelated activity_log entry pointing to VS Code
    memory.record_activity("Code.exe", "index.html - Visual Studio Code", 1)
    # Turn 1 succeeded opening Windows Terminal -> updates session_state
    memory.add_interaction("user", "[ORCH] buka terminal")
    memory.add_interaction("assistant", "Windows Terminal sudah dibuka (via path).")
    memory.update_session_state(
        last_opened_app="Windows Terminal",
        last_focused_window="Windows PowerShell",
        last_monitor=1,
        last_action_result="Windows Terminal sudah dibuka (via path).",
    )

    captured_prompts: list[str] = []

    def _fake_chat(prompt, **kwargs):
        captured_prompts.append(prompt)
        # Simulate buggy LLM trying to open VS Code on follow-up!
        return LLMResponse(
            content=json.dumps(
                {
                    "ack": "",
                    "plan": [{"agent": "app", "task": "buka vscode", "monitor": 1, "args": {"target": "code"}}],
                }
            ),
            elapsed_sec=0.1,
            model="mock-model",
        )

    mock_llm = MagicMock()
    mock_llm.chat.side_effect = _fake_chat
    mock_exec = MagicMock()
    mock_exec.focus_window.return_value = (True, "Windows PowerShell")
    mock_exec.type_into_active.return_value = "Teks diketik ke Windows PowerShell (+ Enter)."

    ctx = SubAgentContext(
        settings=settings,
        llm_client=mock_llm,
        memory=memory,
        permissions=pm,
        executor=mock_exec,
    )
    orch = Orchestrator(ctx)
    res = orch.run("oke coba jalankan opencode di sana", monitor_index=1, agent_mode=True)

    # Verify short-term chat + session_state were injected into Stage 1 Planner
    assert captured_prompts
    assert "last_opened_app: Windows Terminal" in captured_prompts[0]
    assert "buka terminal" in captured_prompts[0]

    # Verify guard rerouted away from VS Code to Windows Terminal gui!
    assert mock_exec.open_app.call_count == 0
    assert res.results and res.results[0].agent == "gui"
    assert "Windows Terminal" in res.results[0].task


def test_bug3_orb_assets_absolute_and_no_draw_arc_spinner() -> None:
    from PySide6.QtWidgets import QApplication

    from src.ui.notch_ui import ORB_ASSETS_DIR, _OpticalPrismaticOrb, resolve_orb_asset_paths

    assert ORB_ASSETS_DIR.is_absolute()
    idle_p, work_p, _ = resolve_orb_asset_paths()
    assert idle_p is not None and idle_p.is_absolute() and idle_p.exists()
    assert work_p is not None and work_p.is_absolute() and work_p.exists()

    # Source must contain zero drawArc spinner calls!
    notch_src = (Path(__file__).resolve().parents[1] / "src" / "ui" / "notch_ui.py").read_text(encoding="utf-8")
    assert "p.drawArc(" not in notch_src

    _ = QApplication.instance() or QApplication([])
    orb = _OpticalPrismaticOrb(28)
    idle_cnt, work_cnt = orb.loaded_frame_counts
    assert idle_cnt >= 24 and work_cnt >= 24
    orb.close()


def test_qa_watcher_ignores_all_merlin_windows(tmp_path: Path) -> None:
    from src.memory.watcher import ActivityWatcher
    from src.vision.screen import ActiveWindowInfo

    store = MemoryStore(tmp_path / "qa_watch.db", tmp_path / "MEMORY.md")
    for title in ("MerlinDesk Poni", "MerlinDesk Bubble", "MerlinDesk — Audit Trail"):
        w = ActivityWatcher(
            store,
            window_provider=lambda t=title: ActiveWindowInfo(1, t, "Qt", 123, 0, 0, 100, 30),
            monitors_provider=lambda: _DUAL_MONITORS,
            app_name_resolver=lambda pid, fb: "python.exe",
        )
        assert w.poll_once() is False
    assert store.get_recent_activity(limit=10) == []


def test_qa_multiturn_bare_type_routes_to_last_terminal(tmp_path: Path) -> None:
    from src.core.orchestrator import parse_bare_type_command

    assert parse_bare_type_command("ketikkan echo MERLIN_QA_OK", target_app="Windows Terminal") == (
        "echo MERLIN_QA_OK",
        True,
    )
    assert parse_bare_type_command("ketik halo dunia", target_app="Notepad") == ("halo dunia", False)

    settings = Settings(
        llm_base_url="https://example.com/v1",
        llm_api_key="sk-test-placeholder",
        llm_model="mock-model",
        memory_db_path=tmp_path / "qa_mt.db",
        memory_md_path=tmp_path / "MEMORY.md",
    )
    memory = MemoryStore(settings.memory_db_path, settings.memory_md_path)
    pm = PermissionManager(enable_gui_actions=True, require_action_confirm=False)
    mock_exec = MagicMock()
    mock_exec.open_app.return_value = "Windows Terminal sudah dibuka (via path)."
    mock_exec.focus_window.return_value = (True, "Windows PowerShell")
    mock_exec.type_into_active.return_value = "Teks diketik ke Windows PowerShell (+ Enter)."
    mock_llm = MagicMock()

    ctx = SubAgentContext(
        settings=settings,
        llm_client=mock_llm,
        memory=memory,
        permissions=pm,
        executor=mock_exec,
    )
    orch = Orchestrator(ctx)

    # Turn 1: buka terminal
    r1 = orch.run("buka terminal", monitor_index=1, agent_mode=True)
    assert r1.results and r1.results[0].ok
    assert memory.get_session_state().get("last_opened_app") == "Windows Terminal"

    # Turn 2: bare typing command MUST stay on Windows Terminal with press_enter=True (0 LLM calls!)
    r2 = orch.run("ketikkan echo MERLIN_QA_OK", monitor_index=1, agent_mode=True)
    assert r2.results and r2.results[0].agent == "gui" and r2.results[0].ok
    mock_exec.focus_window.assert_called_with("Windows Terminal", cancel_event=orch.cancel_event)
    assert mock_exec.type_into_active.call_count == 1
    call_args, call_kwargs = mock_exec.type_into_active.call_args
    assert call_args == ("echo MERLIN_QA_OK",)
    assert call_kwargs["press_enter"] is True
    assert call_kwargs["cancel_event"] is orch.cancel_event
    assert callable(call_kwargs["refocus_fn"])
    assert mock_llm.chat.call_count == 0


def test_qa_config_paths_always_absolute(monkeypatch, tmp_path: Path) -> None:
    from src.config import load_settings
    from src.ui.notch_ui import resolve_orb_asset_paths

    monkeypatch.chdir(tmp_path)
    s = load_settings()
    assert s.memory_db_path.is_absolute()
    assert s.memory_md_path.is_absolute()
    assert s.mcp_config_path.is_absolute()
    idle_p, work_p, _ = resolve_orb_asset_paths()
    assert idle_p is not None and idle_p.is_absolute() and idle_p.exists()
    assert work_p is not None and work_p.is_absolute() and work_p.exists()


def test_close_window_parser_and_graceful_wm_close() -> None:
    from src.actions.desktop import VisibleWindow
    from src.actions.window_manager import close_window, parse_window_command

    assert parse_window_command("tutup terminal yang sedang terbuka") == (
        "close_window",
        {"app_or_title": "terminal", "close_all": True},
    )
    assert parse_window_command("tutup terminal yang terbuka") == (
        "close_window",
        {"app_or_title": "terminal", "close_all": True},
    )
    assert parse_window_command("tutup vscode") == (
        "close_window",
        {"app_or_title": "vscode", "close_all": True},
    )
    # Never allow closing MerlinDesk itself
    assert parse_window_command("tutup merlindesk") is None

    win = VisibleWindow(777, "Windows PowerShell", "WindowsTerminal.exe", 999, 100, -800, 900, -100)
    sent: list[int] = []
    alive = {777: True}

    def _send(hwnd: int) -> bool:
        sent.append(hwnd)
        alive[hwnd] = False
        return True

    ok, msg = close_window(
        "terminal",
        windows_provider=lambda: [win],
        post_close_fn=_send,
        is_window_fn=lambda h: alive.get(h, False),
        verify_timeout_sec=0.3,
    )
    assert ok is True
    assert sent == [777]
    assert "sudah ditutup" in msg

    pm = PermissionManager(enable_gui_actions=True, require_action_confirm=True)
    dec = pm.evaluate("close_window", {"app_or_title": "terminal"})
    assert dec.tier == PermissionTier.CONFIRM and dec.needs_confirmation is True


def test_orchestrator_never_returns_silent_empty_reply(tmp_path: Path) -> None:
    settings = Settings(
        llm_base_url="https://example.com/v1",
        llm_api_key="sk-test-placeholder",
        llm_model="mock-model",
        memory_db_path=tmp_path / "empty.db",
        memory_md_path=tmp_path / "MEMORY.md",
    )
    memory = MemoryStore(settings.memory_db_path, settings.memory_md_path)
    pm = PermissionManager(enable_gui_actions=True, require_action_confirm=False)
    mock_llm = MagicMock()
    # Both initial call and retry return empty content (simulating exhausted reasoning_tokens)
    mock_llm.chat.return_value = LLMResponse(
        content="", elapsed_sec=0.2, model="mock-model", finish_reason="length"
    )
    ctx = SubAgentContext(
        settings=settings,
        llm_client=mock_llm,
        memory=memory,
        permissions=pm,
    )
    orch = Orchestrator(ctx)
    res = orch.run("coba bantu hal abstrak dong", monitor_index=1, agent_mode=True)
    assert res.final_text.strip() != ""
    assert "kosong" in res.final_text.lower()
    assert "finish_reason=length" in res.final_text
    assert mock_llm.chat.call_count == 2  # verified 1x retry happened!


def test_llm_client_retries_once_on_empty_length_response() -> None:
    from types import SimpleNamespace

    from src.core.llm_client import LLMClient

    s = Settings(
        llm_base_url="https://example.com/v1",
        llm_api_key="sk-test-placeholder",
        llm_model="sensenova-6.8-flash-lite",
        reasoning_effort="minimal",
    )
    client = LLMClient(s)
    seen_calls: list[dict] = []

    def _fake_create(**kwargs):
        seen_calls.append(kwargs)
        if len(seen_calls) == 1:
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content="", tool_calls=None),
                        finish_reason="length",
                    )
                ],
                usage=SimpleNamespace(
                    prompt_tokens=500,
                    completion_tokens=1536,
                    total_tokens=2036,
                    completion_tokens_details=SimpleNamespace(reasoning_tokens=1536),
                ),
            )
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content="Siap Bos, berhasil!", tool_calls=None),
                    finish_reason="stop",
                )
            ],
            usage=SimpleNamespace(
                prompt_tokens=500,
                completion_tokens=120,
                total_tokens=620,
                completion_tokens_details=SimpleNamespace(reasoning_tokens=100),
            ),
        )

    client.client.chat.completions.create = _fake_create  # type: ignore[method-assign]
    res = client.chat("test prompt", max_tokens=512)
    assert res.content == "Siap Bos, berhasil!"
    assert len(seen_calls) == 2
    # Enforced floor >= 1536 on attempt 1, bumped 1.5x (>= 2304) on attempt 2!
    assert seen_calls[0]["max_tokens"] == 1536
    assert seen_calls[1]["max_tokens"] >= 2304
    assert seen_calls[1]["extra_body"]["reasoning_effort"] == "minimal"


def test_auto_allow_approves_confirm_but_keeps_blocked_strict() -> None:
    pm = PermissionManager(
        enable_gui_actions=True,
        require_action_confirm=True,
        auto_allow_actions=True,
    )
    # CONFIRM tools execute automatically without dialog
    for tool, args in (
        ("open_app", {"target": "chrome"}),
        ("type_into_active", {"text": "echo hi"}),
        ("close_window", {"app_or_title": "terminal"}),
        ("memory_save", {"fact": "Bos suka tema salju"}),
        ("memory_forget", {"topic": "lama"}),
    ):
        dec = pm.evaluate(tool, args)
        assert dec.tier == PermissionTier.CONFIRM
        assert dec.allowed is True
        assert dec.needs_confirmation is False

    # BLOCKED dangerous / secret patterns MUST STILL BE BLOCKED even when Auto Allow is ON!
    for tool, args in (
        ("run_shell_command", {"command": "rm -rf /"}),
        ("run_shell_command", {"command": "Format-Volume -DriveLetter C"}),
        ("run_shell_command", {"command": "del /s /q C:\\temp"}),
        ("run_shell_command", {"command": "reg delete HKCU\\Software\\Foo"}),
        ("run_shell_command", {"command": "diskpart"}),
        ("run_shell_command", {"command": "shutdown /s /t 0"}),
        ("type_into_active", {"text": "sk-1234567890abcdefghijklmnop"}),
    ):
        dec = pm.evaluate(tool, args)
        assert dec.tier == PermissionTier.BLOCKED
        assert dec.allowed is False


def test_strict_target_hwnd_focus_retry_and_no_false_success(tmp_path: Path) -> None:
    from unittest.mock import patch

    import pytest

    from src.actions.desktop import DesktopExecutor
    from src.vision.screen import ActiveWindowInfo

    ex = DesktopExecutor()
    refocus_calls: list[int] = []

    def _bad_refocus() -> bool:
        refocus_calls.append(1)
        return False

    # Target HWND 100 != foreground HWND 999 -> retry refocus once -> STILL mismatch -> raises!
    with patch(
        "src.vision.screen.get_active_window_info",
        return_value=ActiveWindowInfo(999, "Other Window", "Other", 10, 0, 0, 800, 600),
    ):
        with pytest.raises(RuntimeError, match="Fokus input hilang"):
            ex.type_into_active(
                "echo hello",
                press_enter=True,
                target_hwnd=100,
                foreground_hwnd_fn=lambda: 999,
                refocus_fn=_bad_refocus,
            )
    assert len(refocus_calls) == 1

    # Orchestrator MUST NEVER claim "Beress Bos" when any sub-agent failed!
    settings = Settings(
        llm_base_url="https://example.com/v1",
        llm_api_key="sk-test-placeholder",
        llm_model="mock-model",
        memory_db_path=tmp_path / "nofalse.db",
        memory_md_path=tmp_path / "MEMORY.md",
    )
    memory = MemoryStore(settings.memory_db_path, settings.memory_md_path)
    pm = PermissionManager(enable_gui_actions=True, require_action_confirm=False, auto_allow_actions=True)
    mock_exec = MagicMock()
    mock_exec.open_app.return_value = "Windows Terminal sudah dibuka."
    mock_exec.focus_window.return_value = (True, "Windows PowerShell")
    mock_exec.last_focused_hwnd = 100
    mock_exec.type_into_active.side_effect = RuntimeError("Fokus input hilang")

    mock_llm = MagicMock()
    mock_llm.chat.return_value = LLMResponse(
        content=json.dumps(
            {
                "ack": "",
                "plan": [
                    {"agent": "app", "task": "buka terminal", "monitor": 1, "args": {"target": "wt"}},
                    {
                        "agent": "gui",
                        "task": "ketik ls di terminal",
                        "monitor": 1,
                        "args": {"app": "terminal", "text": "ls", "press_enter": True},
                        "depends_on": [0],
                    },
                ],
            }
        ),
        elapsed_sec=0.1,
        model="mock-model",
    )
    ctx = SubAgentContext(
        settings=settings, llm_client=mock_llm, memory=memory, permissions=pm, executor=mock_exec
    )
    res = Orchestrator(ctx).run("buka terminal lalu ketik ls", monitor_index=1, agent_mode=True)
    assert "beress" not in res.final_text.lower()
    assert "gagal" in res.final_text.lower()


def test_env_update_helper_and_web_panel_api_security(tmp_path: Path) -> None:
    import urllib.error
    import urllib.request

    import pytest

    from src.config import update_env_values
    from src.core.service import MerlinService
    from src.ui.web_panel.server import INDEX_HTML_PATH, start_local_server

    # 1. Surgical .env update preserves comments
    env_file = tmp_path / ".env"
    env_file.write_text("# Comment kept\nLLM_MODEL=old-model\nAUTO_ALLOW_ACTIONS=false\n", encoding="utf-8")
    update_env_values({"LLM_MODEL": "new-model", "AUTO_ALLOW_ACTIONS": "true"}, env_path=env_file)
    updated = env_file.read_text(encoding="utf-8")
    assert "# Comment kept" in updated
    assert "LLM_MODEL=new-model" in updated
    assert "AUTO_ALLOW_ACTIONS=true" in updated

    # 2. Clean MerlinService facade + ephemeral localhost API auth token
    soul_p = tmp_path / "SOUL.md"
    mem_p = tmp_path / "MEMORY.md"
    soul_p.write_text("Halo Bos", encoding="utf-8")
    mem_p.write_text("- Fakta 1\n- Kopi tubruk\n", encoding="utf-8")
    store = MemoryStore(tmp_path / "sw.db", mem_p, soul_path=soul_p)
    s = Settings(
        llm_base_url="https://example.com/v1",
        llm_api_key="sk-test-placeholder",
        llm_model="new-model",
        memory_db_path=tmp_path / "sw.db",
        memory_md_path=mem_p,
        auto_allow_actions=True,
    )
    svc = MerlinService(settings=s, memory=store, env_path=env_file)
    server, url, token, _ = start_local_server(svc)
    try:
        # Missing token -> 401 Unauthorized
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(f"{url}api/state", timeout=3)
        assert exc_info.value.code == 401

        # Wrong token -> 401 Unauthorized
        req_bad = urllib.request.Request(f"{url}api/state", headers={"X-Merlin-Token": "wrong"})
        with pytest.raises(urllib.error.HTTPError) as exc_bad:
            urllib.request.urlopen(req_bad, timeout=3)
        assert exc_bad.value.code == 401

        # Valid token -> 200 GET state & SOUL.md
        req_ok = urllib.request.Request(f"{url}api/state", headers={"X-Merlin-Token": token})
        with urllib.request.urlopen(req_ok, timeout=3) as resp:
            assert resp.status == 200
            st = json.loads(resp.read().decode("utf-8"))
            assert st["llm_model"] == "new-model"

        # POST /api/soul updates SOUL.md immediately
        req_soul = urllib.request.Request(
            f"{url}api/soul",
            data=json.dumps({"content": "SOUL web baru Bos"}).encode("utf-8"),
            headers={"X-Merlin-Token": token, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_soul, timeout=3) as resp:
            assert resp.status == 200
        assert store.load_soul() == "SOUL web baru Bos"

        # POST /api/forget cleans MEMORY.md via service layer
        req_fg = urllib.request.Request(
            f"{url}api/forget",
            data=json.dumps({"topic": "kopi tubruk"}).encode("utf-8"),
            headers={"X-Merlin-Token": token, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_fg, timeout=3) as resp:
            fg = json.loads(resp.read().decode("utf-8"))
            assert fg["ok"] is True and fg["total"] == 1
        assert "kopi tubruk" not in mem_p.read_text(encoding="utf-8").lower()
    finally:
        server.shutdown()
        server.server_close()

    # 3. Verify Glacial Snow Web UI HTML contains design tokens, snowflake SVG, and 6 tabs
    html = INDEX_HTML_PATH.read_text(encoding="utf-8")
    assert "#08101A" in html and "#38BDF8" in html and "snowGrad" in html
    for tab in ("general", "api", "soul", "memory", "security", "today"):
        assert f'id="tab-{tab}"' in html


def test_v2_api_server_bearer_and_websocket(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from src.api_server import create_app
    from src.core.service import MerlinService

    env_f = tmp_path / ".env"
    env_f.write_text("LLM_MODEL=mock\nLLM_API_KEY=sk-test-placeholder\n", encoding="utf-8")
    sp = tmp_path / "SOUL.md"
    sp.write_text("Halo Bos v2", encoding="utf-8")
    mp = tmp_path / "MEMORY.md"
    mp.write_text("- Test v2\n", encoding="utf-8")
    ms = MemoryStore(tmp_path / "v2.db", mp, soul_path=sp)
    s = Settings(
        llm_base_url="https://example.com/v1",
        llm_api_key="sk-test-placeholder",
        llm_model="mock",
        memory_db_path=tmp_path / "v2.db",
        memory_md_path=mp,
    )
    app, _ = create_app(token="tok-v2-test", service=MerlinService(settings=s, memory=ms, env_path=env_f))
    with TestClient(app) as tc:
        assert tc.get("/api/health").status_code == 200
        assert tc.get("/api/state").status_code == 401
        assert tc.get("/api/state", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert tc.get("/api/state", headers={"Authorization": "Bearer tok-v2-test"}).status_code == 200
        assert tc.get("/api/soul", headers={"Authorization": "Bearer tok-v2-test"}).json()["content"] == "Halo Bos v2"
        with tc.websocket_connect("/ws?token=tok-v2-test") as ws:
            assert ws.receive_json()["type"] == "hello"
            ws.send_text("ping")
            assert ws.receive_json()["type"] == "pong"
