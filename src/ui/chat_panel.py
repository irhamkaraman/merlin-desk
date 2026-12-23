"""Compact translucent chat panel with Read-only/Agent mode, confirmation card, and Stop button."""

from __future__ import annotations

import html
import threading
from typing import Callable

from PySide6.QtCore import QEvent, Qt, QThread, Signal
from PySide6.QtGui import QColor, QKeyEvent, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from src.actions.desktop import ActionPreview
from src.config import Settings
from src.core.agent_loop import AgentLoop, AgentResult
from src.core.llm_client import LLMClient, LLMResponse
from src.core.mcp_client import LazyMCPClient
from src.core.permissions import PermissionManager
from src.memory.store import MemoryStore
from src.ui.floating_orb import (
    WDA_EXCLUDEFROMCAPTURE,
    clamp_rect_to_monitors,
    find_monitor_for_point,
    set_window_display_affinity,
)
from src.vision.screen import (
    MonitorInfo,
    capture_monitor,
    compress_image_to_base64,
    get_active_window_info,
    list_monitors,
)


class _ChatWorker(QThread):
    """Background worker for read-only chat/vision requests."""

    state_changed = Signal(str, str)
    finished_ok = Signal(object, str, str)
    failed = Signal(str)

    def __init__(
        self,
        *,
        settings: Settings,
        llm_client: LLMClient,
        memory: MemoryStore,
        prompt: str,
        monitor_index: int | None,
        monitor_label: str,
        cancel_event: threading.Event,
    ) -> None:
        super().__init__()
        self.settings = settings
        self.llm_client = llm_client
        self.memory = memory
        self.prompt = prompt
        self.monitor_index = monitor_index
        self.monitor_label = monitor_label
        self.cancel_event = cancel_event

    def run(self) -> None:
        try:
            if self.cancel_event.is_set():
                self.failed.emit("Dibatalkan oleh user.")
                return

            active_win = get_active_window_info()
            window_title = active_win.title if active_win else ""

            encoded = None
            if self.monitor_index is not None:
                self.state_changed.emit("seeing", f"Melihat {self.monitor_label}...")
                img, mon_info = capture_monitor(self.monitor_index)
                if self.cancel_event.is_set():
                    self.failed.emit("Dibatalkan oleh user.")
                    return
                encoded = compress_image_to_base64(
                    img,
                    max_width=self.settings.max_image_width,
                    quality=self.settings.image_quality,
                    image_format=self.settings.image_format,
                )
                kb = encoded.byte_length / 1024.0
                self.state_changed.emit(
                    "thinking",
                    f"Berpikir... ({mon_info.width}x{mon_info.height} → {encoded.encoded_size[0]}x{encoded.encoded_size[1]}, {kb:.0f} KB)",
                )
            else:
                self.state_changed.emit("thinking", "Berpikir...")

            recent = self.memory.get_recent(limit=4)
            history = [
                {"role": entry.role, "content": entry.content}
                for entry in recent
                if entry.role in {"user", "assistant"}
            ]

            self.memory.add_interaction(
                "user",
                self.prompt,
                window_title=window_title,
                monitor_label=self.monitor_label,
                model=self.settings.llm_model,
            )

            system_prompt = self.memory.build_system_prompt(max_memory_chars=900)
            response = self.llm_client.chat(
                self.prompt,
                encoded_image=encoded,
                system_prompt=system_prompt,
                history=history,
            )
            if self.cancel_event.is_set():
                self.failed.emit("Dibatalkan oleh user.")
                return

            screen_summary = response.content[:240] if encoded is not None else ""
            self.memory.add_interaction(
                "assistant",
                response.content,
                window_title=window_title,
                monitor_label=self.monitor_label,
                screen_summary=screen_summary,
                model=response.model,
                elapsed_sec=response.elapsed_sec,
                total_tokens=response.total_tokens,
            )
            self.finished_ok.emit(response, self.monitor_label, window_title)
        except Exception as exc:
            self.failed.emit(f"{type(exc).__name__}: {exc}")


class _AgentWorker(QThread):
    """Background worker for AgentLoop with thread-safe UI confirmation gate."""

    state_changed = Signal(str, str)
    action_logged = Signal(str)
    confirm_requested = Signal(object)  # ActionPreview
    finished_ok = Signal(object)  # AgentResult
    failed = Signal(str)

    def __init__(
        self,
        *,
        settings: Settings,
        llm_client: LLMClient,
        memory: MemoryStore,
        permissions: PermissionManager,
        mcp_client: LazyMCPClient | None,
        goal: str,
        monitor_index: int | None,
        cancel_event: threading.Event,
    ) -> None:
        super().__init__()
        self.settings = settings
        self.llm_client = llm_client
        self.memory = memory
        self.permissions = permissions
        self.mcp_client = mcp_client
        self.goal = goal
        self.monitor_index = monitor_index
        self.cancel_event = cancel_event
        self._confirm_event = threading.Event()
        self._confirm_result = False

    def resolve_confirmation(self, approved: bool) -> None:
        self._confirm_result = approved
        self._confirm_event.set()

    def _ask_confirmation(self, preview: ActionPreview) -> bool:
        self._confirm_event.clear()
        self._confirm_result = False
        self.confirm_requested.emit(preview)
        while not self._confirm_event.is_set():
            if self.cancel_event.is_set():
                return False
            self._confirm_event.wait(timeout=0.05)
        return self._confirm_result and (not self.cancel_event.is_set())

    def run(self) -> None:
        try:
            loop = AgentLoop(
                settings=self.settings,
                llm_client=self.llm_client,
                memory=self.memory,
                permissions=self.permissions,
                mcp_client=self.mcp_client,
                confirm_callback=self._ask_confirmation,
                status_callback=lambda s, t: self.state_changed.emit(s, t),
                action_log_callback=lambda line: self.action_logged.emit(line),
                cancel_event=self.cancel_event,
            )
            result = loop.run(self.goal, monitor_index=self.monitor_index)
            self.finished_ok.emit(result)
        except Exception as exc:
            self.failed.emit(f"{type(exc).__name__}: {exc}")


class ChatPanel(QWidget):
    """Compact semi-transparent chat popup with Read-only/Agent mode and safety controls."""

    orb_state_changed = Signal(str)
    monitor_changed = Signal(object)  # int | None

    PANEL_W = 368
    PANEL_H = 500

    def __init__(
        self,
        *,
        settings: Settings,
        llm_client: LLMClient,
        memory: MemoryStore,
        permissions: PermissionManager | None = None,
        mcp_client: LazyMCPClient | None = None,
        monitors_provider: Callable[[], list[MonitorInfo]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.llm_client = llm_client
        self.memory = memory
        self.permissions = permissions or PermissionManager(
            enable_gui_actions=settings.enable_gui_actions,
            require_action_confirm=settings.require_action_confirm,
        )
        self.mcp_client = mcp_client
        self._monitors_provider = monitors_provider or (lambda: list_monitors(include_virtual=True))

        self._worker: QThread | None = None
        self._cancel_event = threading.Event()
        self._agent_mode = False
        self._messages_html: list[str] = []

        self.setWindowTitle("MerlinDesk Chat")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(self.PANEL_W, self.PANEL_H)

        self._build_ui()
        self.refresh_monitors()
        self._load_recent_history()
        self._apply_mode_styles()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(7)

        # Header
        header = QHBoxLayout()
        header.setSpacing(6)
        title = QLabel("MerlinDesk")
        title.setStyleSheet("color: #f3f4f6; font-size: 13px; font-weight: 700;")
        self._model_badge = QLabel(self.settings.llm_model)
        self._model_badge.setStyleSheet(
            "color: #93c5fd; font-size: 10px; background: rgba(37,99,235,0.22); "
            "border: 1px solid rgba(96,165,250,0.35); border-radius: 6px; padding: 2px 6px;"
        )
        close_btn = QPushButton("×")
        close_btn.setFixedSize(24, 24)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(
            "QPushButton { color: #9ca3af; background: transparent; border: none; "
            "font-size: 16px; border-radius: 6px; }"
            "QPushButton:hover { color: #ffffff; background: rgba(255,255,255,0.10); }"
        )
        close_btn.clicked.connect(self.hide)

        header.addWidget(title)
        header.addWidget(self._model_badge)
        header.addStretch(1)
        header.addWidget(close_btn)
        root.addLayout(header)

        # Mode toggle row (Read-only vs Agent)
        mode_row = QHBoxLayout()
        mode_row.setSpacing(6)
        self.ask_mode_btn = QPushButton("Mode Tanya (Read-only)")
        self.ask_mode_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ask_mode_btn.clicked.connect(lambda: self.set_agent_mode(False))

        self.agent_mode_btn = QPushButton("Mode Aksi (Agent)")
        self.agent_mode_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.agent_mode_btn.clicked.connect(lambda: self.set_agent_mode(True))

        mode_row.addWidget(self.ask_mode_btn, 1)
        mode_row.addWidget(self.agent_mode_btn, 1)
        root.addLayout(mode_row)

        # Monitor selector row
        mon_row = QHBoxLayout()
        mon_row.setSpacing(6)
        self.monitor_combo = QComboBox()
        self.monitor_combo.setStyleSheet(
            """
            QComboBox {
                background-color: rgba(30, 36, 52, 220);
                color: #e5e7eb;
                border: 1px solid #334155;
                border-radius: 6px;
                padding: 4px 8px;
                font-size: 11px;
            }
            QComboBox QAbstractItemView {
                background-color: #161a26;
                color: #e5e7eb;
                selection-background-color: #2563eb;
                border: 1px solid #334155;
            }
            """
        )
        self.monitor_combo.currentIndexChanged.connect(self._on_combo_changed)

        self.see_btn = QPushButton("Lihat")
        self.see_btn.setFixedWidth(56)
        self.see_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.see_btn.setToolTip("Tangkap & jelaskan isi layar target sekarang")
        self.see_btn.setStyleSheet(
            """
            QPushButton {
                background-color: rgba(14, 165, 233, 0.25);
                color: #7dd3fc;
                border: 1px solid rgba(56, 189, 248, 0.45);
                border-radius: 6px;
                padding: 4px 8px;
                font-size: 11px;
                font-weight: 600;
            }
            QPushButton:hover { background-color: rgba(14, 165, 233, 0.42); color: white; }
            QPushButton:disabled { opacity: 0.45; }
            """
        )
        self.see_btn.clicked.connect(self.trigger_quick_see)

        mon_row.addWidget(self.monitor_combo, 1)
        mon_row.addWidget(self.see_btn)
        root.addLayout(mon_row)

        # Chat transcript
        self.chat_view = QTextBrowser()
        self.chat_view.setOpenExternalLinks(True)
        self.chat_view.setStyleSheet(
            """
            QTextBrowser {
                background-color: rgba(12, 16, 26, 185);
                color: #e5e7eb;
                border: 1px solid rgba(71, 85, 105, 0.45);
                border-radius: 8px;
                padding: 6px;
                font-size: 12px;
            }
            """
        )
        root.addWidget(self.chat_view, 1)

        # Inline confirmation card (shown only for CONFIRM actions)
        self.confirm_card = QFrame()
        self.confirm_card.setVisible(False)
        self.confirm_card.setStyleSheet(
            """
            QFrame {
                background-color: rgba(69, 26, 3, 215);
                border: 1px solid rgba(251, 191, 36, 0.75);
                border-radius: 8px;
            }
            """
        )
        c_layout = QVBoxLayout(self.confirm_card)
        c_layout.setContentsMargins(10, 8, 10, 8)
        c_layout.setSpacing(6)

        c_title = QLabel("Konfirmasi Aksi GUI")
        c_title.setStyleSheet("color: #fde68a; font-size: 11px; font-weight: 700; border: none; background: transparent;")
        self.confirm_text = QLabel("")
        self.confirm_text.setWordWrap(True)
        self.confirm_text.setStyleSheet("color: #fef3c7; font-size: 11px; border: none; background: transparent;")

        self.confirm_preview_label = QLabel()
        self.confirm_preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.confirm_preview_label.setVisible(False)
        self.confirm_preview_label.setStyleSheet(
            "border: 1px solid rgba(251, 191, 36, 0.55); border-radius: 4px; background: #0b0f19;"
        )

        c_btns = QHBoxLayout()
        c_btns.setSpacing(6)
        self.allow_btn = QPushButton("Izinkan")
        self.allow_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.allow_btn.setStyleSheet(
            "QPushButton { background: #16a34a; color: white; border: none; border-radius: 6px; "
            "padding: 5px 10px; font-size: 11px; font-weight: 700; }"
            "QPushButton:hover { background: #15803d; }"
        )
        self.allow_btn.clicked.connect(lambda: self._resolve_confirm(True))

        self.deny_btn = QPushButton("Tolak")
        self.deny_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.deny_btn.setStyleSheet(
            "QPushButton { background: #dc2626; color: white; border: none; border-radius: 6px; "
            "padding: 5px 10px; font-size: 11px; font-weight: 700; }"
            "QPushButton:hover { background: #b91c1c; }"
        )
        self.deny_btn.clicked.connect(lambda: self._resolve_confirm(False))

        c_btns.addWidget(self.allow_btn, 1)
        c_btns.addWidget(self.deny_btn, 1)
        c_layout.addWidget(c_title)
        c_layout.addWidget(self.confirm_text)
        c_layout.addWidget(self.confirm_preview_label)
        c_layout.addLayout(c_btns)
        root.addWidget(self.confirm_card)

        # Status & kill-switch hint
        self.status_label = QLabel(f"Siap. Kill-Switch: {self.settings.kill_switch_hotkey}")
        self.status_label.setStyleSheet("color: #94a3b8; font-size: 10px;")
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        # Input row + Send + Stop
        input_row = QHBoxLayout()
        input_row.setSpacing(6)
        self.input_box = QTextEdit()
        self.input_box.setPlaceholderText("Tanya sesuatu... (Enter kirim, Shift+Enter baris baru)")
        self.input_box.setFixedHeight(52)
        self.input_box.setStyleSheet(
            """
            QTextEdit {
                background-color: rgba(24, 30, 44, 235);
                color: #f3f4f6;
                border: 1px solid #334155;
                border-radius: 8px;
                padding: 6px;
                font-size: 12px;
            }
            """
        )
        self.input_box.installEventFilter(self)

        btn_col = QVBoxLayout()
        btn_col.setSpacing(4)
        self.send_btn = QPushButton("Kirim")
        self.send_btn.setFixedSize(62, 28)
        self.send_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.send_btn.setStyleSheet(
            """
            QPushButton {
                background-color: #2563eb;
                color: white;
                border: none;
                border-radius: 6px;
                font-size: 11px;
                font-weight: 600;
            }
            QPushButton:hover { background-color: #1d4ed8; }
            QPushButton:disabled { background-color: #334155; color: #94a3b8; }
            """
        )
        self.send_btn.clicked.connect(self.send_current_input)

        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setFixedSize(62, 20)
        self.stop_btn.setEnabled(False)
        self.stop_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_btn.setToolTip(f"Hentikan task aktif ({self.settings.kill_switch_hotkey})")
        self.stop_btn.setStyleSheet(
            """
            QPushButton {
                background-color: #991b1b;
                color: #fecaca;
                border: 1px solid #dc2626;
                border-radius: 5px;
                font-size: 10px;
                font-weight: 700;
            }
            QPushButton:hover { background-color: #dc2626; color: white; }
            QPushButton:disabled { background-color: rgba(30,41,59,120); color: #64748b; border-color: #334155; }
            """
        )
        self.stop_btn.clicked.connect(lambda: self.stop_active_task("Dihentikan lewat tombol Stop."))

        btn_col.addWidget(self.send_btn)
        btn_col.addWidget(self.stop_btn)
        input_row.addWidget(self.input_box, 1)
        input_row.addLayout(btn_col)
        root.addLayout(input_row)

    def _apply_mode_styles(self) -> None:
        active_ask = (
            "QPushButton { background: rgba(37,99,235,0.40); color: #dbeafe; "
            "border: 1px solid #60a5fa; border-radius: 6px; padding: 4px 6px; font-size: 10px; font-weight: 700; }"
        )
        active_agent = (
            "QPushButton { background: rgba(217,119,6,0.42); color: #fef3c7; "
            "border: 1px solid #fbbf24; border-radius: 6px; padding: 4px 6px; font-size: 10px; font-weight: 700; }"
        )
        inactive = (
            "QPushButton { background: rgba(30,36,52,180); color: #94a3b8; "
            "border: 1px solid #334155; border-radius: 6px; padding: 4px 6px; font-size: 10px; }"
            "QPushButton:hover { color: #e2e8f0; }"
        )
        self.ask_mode_btn.setStyleSheet(inactive if self._agent_mode else active_ask)
        self.agent_mode_btn.setStyleSheet(active_agent if self._agent_mode else inactive)
        if self._agent_mode:
            self.input_box.setPlaceholderText("Perintah aksi GUI... (maks " + str(self.settings.max_agent_steps) + " langkah)")
        else:
            self.input_box.setPlaceholderText("Tanya sesuatu... (Enter kirim, Shift+Enter baris baru)")

    def set_agent_mode(self, enabled: bool) -> None:
        self._agent_mode = bool(enabled)
        self._apply_mode_styles()

    def is_agent_mode(self) -> bool:
        return self._agent_mode

    def is_busy(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        path = QPainterPath()
        path.addRoundedRect(1, 1, self.width() - 2, self.height() - 2, 14, 14)
        painter.fillPath(path, QColor(15, 20, 32, 234))
        painter.setPen(QColor(71, 85, 105, 150))
        painter.drawPath(path)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        set_window_display_affinity(int(self.winId()), WDA_EXCLUDEFROMCAPTURE)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is self.input_box and event.type() == QEvent.Type.KeyPress:
            key_event = event
            if isinstance(key_event, QKeyEvent) and key_event.key() in (
                Qt.Key.Key_Return,
                Qt.Key.Key_Enter,
            ):
                if not (key_event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
                    self.send_current_input()
                    return True
        return super().eventFilter(obj, event)

    # ------------------------------------------------------------------
    # Monitor selection & positioning near orb
    # ------------------------------------------------------------------
    def refresh_monitors(self, select_value: int | None = None) -> None:
        current = self.selected_monitor() if self.monitor_combo.count() else 1
        target = current if select_value is None else select_value

        self.monitor_combo.blockSignals(True)
        self.monitor_combo.clear()
        monitors = self._monitors_provider()
        for m in monitors:
            if m.is_virtual:
                continue
            tag = "Primary" if m.is_primary else "Secondary"
            self.monitor_combo.addItem(f"Monitor {m.index} ({tag} {m.width}x{m.height})", m.index)
        self.monitor_combo.addItem("Semua (Virtual)", 0)
        self.monitor_combo.addItem("Tanpa Gambar (Teks saja)", None)

        chosen_idx = 0
        for i in range(self.monitor_combo.count()):
            if self.monitor_combo.itemData(i) == target:
                chosen_idx = i
                break
        self.monitor_combo.setCurrentIndex(chosen_idx)
        self.monitor_combo.blockSignals(False)

    def set_selected_monitor(self, value: int | None) -> None:
        for i in range(self.monitor_combo.count()):
            if self.monitor_combo.itemData(i) == value:
                self.monitor_combo.setCurrentIndex(i)
                return

    def selected_monitor(self) -> int | None:
        return self.monitor_combo.currentData()

    def selected_monitor_label(self) -> str:
        return self.monitor_combo.currentText()

    def _on_combo_changed(self) -> None:
        self.monitor_changed.emit(self.selected_monitor())

    def position_near(self, orb_x: int, orb_y: int, orb_size: int) -> None:
        monitors = self._monitors_provider()
        cx = orb_x + orb_size // 2
        cy = orb_y + orb_size // 2
        mon = find_monitor_for_point(cx, cy, monitors)
        gap = 12

        if mon is not None:
            px = orb_x - self.PANEL_W - gap if cx >= mon.left + mon.width // 2 else orb_x + orb_size + gap
            py = orb_y + orb_size - self.PANEL_H if cy >= mon.top + mon.height // 2 else orb_y
        else:
            px = orb_x - self.PANEL_W - gap
            py = orb_y + orb_size - self.PANEL_H

        px, py = clamp_rect_to_monitors(px, py, self.PANEL_W, self.PANEL_H, monitors, margin=10)
        self.move(px, py)

    # ------------------------------------------------------------------
    # Chat rendering, confirmation card & stop control
    # ------------------------------------------------------------------
    def _load_recent_history(self) -> None:
        entries = self.memory.get_recent(limit=6)
        if not entries:
            self._append_bubble(
                "system",
                f"Halo Bos! Mode default: <b>Tanya (Read-only)</b>. "
                f"Kill-switch darurat: <b>{html.escape(self.settings.kill_switch_hotkey)}</b>.",
            )
            return
        for entry in entries:
            meta = ""
            if entry.elapsed_sec is not None:
                tok = f" · {entry.total_tokens} tok" if entry.total_tokens else ""
                meta = f"{entry.elapsed_sec:.2f}s{tok}"
            self._append_bubble(entry.role, entry.content, meta=meta)

    def _append_bubble(self, role: str, text: str, *, meta: str = "") -> None:
        if role == "system":
            block = f"<div style='color:#94a3b8; font-size:11px; margin:4px 0;'>{text}</div>"
        elif role == "action":
            safe = html.escape(text).replace("\n", "<br>")
            block = (
                f"<div style='background:#451a03; color:#fde68a; padding:4px 7px; "
                f"border-radius:6px; margin:3px 0; font-size:10px; border:1px solid #92400e;'>"
                f"{safe}</div>"
            )
        elif role == "user":
            safe = html.escape(text).replace("\n", "<br>")
            meta_html = (
                f"<div style='color:#93c5fd; font-size:9px; margin-bottom:2px;'>Bos · {html.escape(meta)}</div>"
                if meta
                else "<div style='color:#93c5fd; font-size:9px; margin-bottom:2px;'>Bos</div>"
            )
            block = (
                f"<div style='background:#1e3a8a; color:#f8fafc; padding:6px 8px; "
                f"border-radius:7px; margin:5px 0 5px 28px;'>{meta_html}{safe}</div>"
            )
        elif role == "error":
            safe = html.escape(text).replace("\n", "<br>")
            block = (
                f"<div style='background:#450a0a; color:#fca5a5; padding:6px 8px; "
                f"border-radius:7px; margin:5px 0; border:1px solid #7f1d1d;'>{safe}</div>"
            )
        else:
            safe = html.escape(text).replace("\n", "<br>")
            meta_html = (
                f"<div style='color:#94a3b8; font-size:9px; margin-bottom:2px;'>MerlinDesk · {html.escape(meta)}</div>"
                if meta
                else "<div style='color:#94a3b8; font-size:9px; margin-bottom:2px;'>MerlinDesk</div>"
            )
            block = (
                f"<div style='background:#1f2937; color:#f3f4f6; padding:6px 8px; "
                f"border-radius:7px; margin:5px 22px 5px 0;'>{meta_html}{safe}</div>"
            )

        self._messages_html.append(block)
        if len(self._messages_html) > 80:
            self._messages_html = self._messages_html[-80:]
        self.chat_view.setHtml("".join(self._messages_html))
        bar = self.chat_view.verticalScrollBar()
        bar.setValue(bar.maximum())

    def trigger_quick_see(self) -> None:
        if self.selected_monitor() is None:
            self.set_selected_monitor(1)
        self._start_readonly_request("Ringkas singkat apa yang sedang tampil di layar ini.")

    def send_current_input(self) -> None:
        text = self.input_box.toPlainText().strip()
        if not text:
            return
        self.input_box.clear()
        if self._agent_mode:
            self._start_agent_request(text)
        else:
            self._start_readonly_request(text)

    def _set_busy(self, busy: bool) -> None:
        self.send_btn.setEnabled(not busy)
        self.see_btn.setEnabled(not busy)
        self.monitor_combo.setEnabled(not busy)
        self.ask_mode_btn.setEnabled(not busy)
        self.agent_mode_btn.setEnabled(not busy)
        self.stop_btn.setEnabled(busy)

    def _start_readonly_request(self, prompt: str) -> None:
        if self.is_busy():
            return
        if not self.settings.is_api_key_configured:
            self._append_bubble("error", "LLM_API_KEY belum diisi di .env.")
            self.orb_state_changed.emit("error")
            return

        self._cancel_event.clear()
        mon_idx = self.selected_monitor()
        mon_label = self.selected_monitor_label()
        self._append_bubble("user", prompt, meta=f"Tanya · {mon_label}")
        self._set_busy(True)

        worker = _ChatWorker(
            settings=self.settings,
            llm_client=self.llm_client,
            memory=self.memory,
            prompt=prompt,
            monitor_index=mon_idx,
            monitor_label=mon_label,
            cancel_event=self._cancel_event,
        )
        worker.state_changed.connect(self._on_worker_state)
        worker.finished_ok.connect(self._on_chat_ok)
        worker.failed.connect(self._on_worker_failed)
        worker.finished.connect(self._on_worker_done)
        self._worker = worker
        worker.start()

    def _start_agent_request(self, goal: str) -> None:
        if self.is_busy():
            return
        if not self.settings.is_api_key_configured:
            self._append_bubble("error", "LLM_API_KEY belum diisi di .env.")
            self.orb_state_changed.emit("error")
            return

        self._cancel_event.clear()
        mon_idx = self.selected_monitor()
        mon_label = self.selected_monitor_label()
        self._append_bubble("user", goal, meta=f"Agent · {mon_label}")
        self._set_busy(True)

        worker = _AgentWorker(
            settings=self.settings,
            llm_client=self.llm_client,
            memory=self.memory,
            permissions=self.permissions,
            mcp_client=self.mcp_client,
            goal=goal,
            monitor_index=mon_idx,
            cancel_event=self._cancel_event,
        )
        worker.state_changed.connect(self._on_worker_state)
        worker.action_logged.connect(lambda line: self._append_bubble("action", line))
        worker.confirm_requested.connect(self._show_confirm_card)
        worker.finished_ok.connect(self._on_agent_ok)
        worker.failed.connect(self._on_worker_failed)
        worker.finished.connect(self._on_worker_done)
        self._worker = worker
        worker.start()

    def stop_active_task(self, reason: str = "Task dihentikan.") -> None:
        self._cancel_event.set()
        self.confirm_preview_label.clear()
        self.confirm_preview_label.setVisible(False)
        self.confirm_card.setVisible(False)
        if isinstance(self._worker, _AgentWorker):
            self._worker.resolve_confirmation(False)
        if self.is_busy():
            self._append_bubble("error", f"[STOP] {reason}")
            self.status_label.setText(reason)
            self.orb_state_changed.emit("error")
        else:
            self.status_label.setText(f"Kill-Switch siap ({self.settings.kill_switch_hotkey}).")

    def _show_confirm_card(self, preview: ActionPreview) -> None:
        details = preview.summary
        if preview.abs_x is not None and preview.abs_y is not None:
            details += f"\nTarget: {preview.monitor_label} · absolut=({preview.abs_x}, {preview.abs_y})"
        self.confirm_text.setText(details)
        if preview.preview_png:
            pixmap = QPixmap()
            if pixmap.loadFromData(preview.preview_png, "PNG"):
                scaled = pixmap.scaled(
                    300,
                    140,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                self.confirm_preview_label.setPixmap(scaled)
                self.confirm_preview_label.setVisible(True)
            else:
                self.confirm_preview_label.clear()
                self.confirm_preview_label.setVisible(False)
        else:
            self.confirm_preview_label.clear()
            self.confirm_preview_label.setVisible(False)
        self.confirm_card.setVisible(True)
        self.raise_()
        self.activateWindow()

    def _resolve_confirm(self, approved: bool) -> None:
        self.confirm_preview_label.clear()
        self.confirm_preview_label.setVisible(False)
        self.confirm_card.setVisible(False)
        if isinstance(self._worker, _AgentWorker):
            self._worker.resolve_confirmation(approved)

    def _on_worker_state(self, orb_state: str, status_text: str) -> None:
        self.status_label.setText(status_text)
        self.orb_state_changed.emit(orb_state)

    def _on_chat_ok(self, response: LLMResponse, monitor_label: str, window_title: str) -> None:
        self._append_bubble("assistant", response.content, meta=response.summary_stats)
        win_hint = f" · jendela: {window_title[:36]}" if window_title else ""
        self.status_label.setText(f"Selesai ({response.summary_stats}){win_hint}")
        self.orb_state_changed.emit("idle")

    def _on_agent_ok(self, result: AgentResult) -> None:
        self.confirm_card.setVisible(False)
        meta = f"{result.steps_taken} step · {result.elapsed_sec:.2f}s"
        if result.total_tokens:
            meta += f" · {result.total_tokens} tok"
        role = "error" if result.cancelled else "assistant"
        self._append_bubble(role, result.final_text, meta=meta)
        self.status_label.setText(f"Agent selesai ({meta}).")
        self.orb_state_changed.emit("error" if result.cancelled else "idle")

    def _on_worker_failed(self, error_msg: str) -> None:
        self.confirm_card.setVisible(False)
        self._append_bubble("error", f"Gagal: {error_msg}")
        self.status_label.setText("Terjadi error — cek koneksi/API.")
        self.orb_state_changed.emit("error")

    def wait_for_worker(self, timeout_ms: int = 1500) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.wait(timeout_ms)

    def _on_worker_done(self) -> None:
        self.confirm_preview_label.clear()
        self.confirm_preview_label.setVisible(False)
        self.confirm_card.setVisible(False)
        self._set_busy(False)
        if self._worker is not None:
            self._worker.deleteLater()
            self._worker = None
