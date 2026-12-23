"""MerlinDesk Settings / Control Center — Cool Glacial Snow theme (lazy-loaded).

Palette:
  - Background : #0A111B (deep arctic navy)
  - Sidebar    : #0C1521
  - Cards      : #111C2B (1px solid rgba(147, 212, 255, 0.16))
  - Accent     : #38BDF8 -> #7DD3FC -> #E0F2FE (ice gradient)
  - Text       : #F0F7FF / secondary #94B0CC
  - Danger     : #FF6B78 (soft coral)
"""

from __future__ import annotations

import math
import os
from typing import Any, Callable

from PySide6.QtCore import QPointF, Qt, QThread, Signal
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.config import Settings, update_env_values
from src.core.autostart import is_autostart_enabled
from src.core.llm_client import LLMClient
from src.memory.insights import compute_daily_worklog, list_reminders
from src.memory.store import MemoryStore
from src.ui.floating_orb import WDA_EXCLUDEFROMCAPTURE, set_window_display_affinity
from src.ui.notch_ui import make_ui_font
from src.vision.screen import list_monitors

SNOW_STYLESHEET = """
QWidget#SettingsRoot {
    background-color: #0a111b;
    color: #f0f7ff;
}
QWidget#Sidebar {
    background-color: #0c1521;
    border-right: 1px solid rgba(147, 212, 255, 0.14);
}
QListWidget#NavList {
    background: transparent;
    border: none;
    outline: none;
    padding: 4px 8px;
}
QListWidget#NavList::item {
    color: #94b0cc;
    padding: 11px 14px;
    margin: 3px 0;
    border-radius: 12px;
    font-size: 14px;
    font-weight: 500;
}
QListWidget#NavList::item:hover {
    background-color: rgba(56, 189, 248, 0.10);
    color: #e0f2fe;
}
QListWidget#NavList::item:selected {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 rgba(56, 189, 248, 0.24), stop:1 rgba(125, 211, 252, 0.08));
    color: #e0f2fe;
    border: 1px solid rgba(125, 211, 252, 0.30);
    font-weight: 600;
}
QFrame.SnowCard {
    background-color: #111c2b;
    border: 1px solid rgba(147, 212, 255, 0.16);
    border-radius: 15px;
}
QScrollArea {
    background: transparent;
    border: none;
}
QScrollArea > QWidget > QWidget {
    background: transparent;
}
QLabel {
    color: #f0f7ff;
    background: transparent;
}
QLabel.Secondary {
    color: #94b0cc;
    font-size: 12.5px;
}
QLabel.CardTitle {
    color: #e0f2fe;
    font-size: 15px;
    font-weight: 600;
}
QLabel.PageTitle {
    color: #f0f7ff;
    font-size: 20px;
    font-weight: 600;
}
QLineEdit, QPlainTextEdit, QSpinBox, QComboBox {
    background-color: #0b1420;
    color: #f0f7ff;
    border: 1px solid rgba(147, 212, 255, 0.22);
    border-radius: 10px;
    padding: 8px 12px;
    font-size: 14px;
    selection-background-color: rgba(56, 189, 248, 0.38);
}
QLineEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QComboBox:focus {
    border: 1px solid rgba(125, 211, 252, 0.65);
}
QComboBox QAbstractItemView {
    background-color: #0e1928;
    color: #f0f7ff;
    border: 1px solid rgba(147, 212, 255, 0.24);
    selection-background-color: rgba(56, 189, 248, 0.28);
}
QCheckBox {
    color: #f0f7ff;
    font-size: 14px;
    spacing: 10px;
    background: transparent;
}
QCheckBox::indicator {
    width: 20px;
    height: 20px;
    border-radius: 6px;
    border: 1px solid rgba(147, 212, 255, 0.36);
    background-color: #0b1420;
}
QCheckBox::indicator:checked {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 #38bdf8, stop:1 #7dd3fc);
    border: 1px solid #e0f2fe;
}
QPushButton.Primary {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 #38bdf8, stop:0.55 #7dd3fc, stop:1 #bae6fd);
    color: #071320;
    border: none;
    border-radius: 10px;
    padding: 9px 18px;
    font-size: 13.5px;
    font-weight: 600;
}
QPushButton.Primary:hover {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 #7dd3fc, stop:1 #e0f2fe);
}
QPushButton.Ghost {
    background-color: rgba(147, 212, 255, 0.08);
    color: #cfe9ff;
    border: 1px solid rgba(147, 212, 255, 0.24);
    border-radius: 10px;
    padding: 9px 16px;
    font-size: 13.5px;
    font-weight: 500;
}
QPushButton.Ghost:hover {
    background-color: rgba(56, 189, 248, 0.18);
    color: #ffffff;
}
QPushButton.Danger {
    background-color: rgba(255, 107, 120, 0.14);
    color: #ffc2c7;
    border: 1px solid rgba(255, 107, 120, 0.42);
    border-radius: 10px;
    padding: 9px 16px;
    font-size: 13.5px;
    font-weight: 600;
}
QPushButton.Danger:hover {
    background-color: #ff6b78;
    color: #1a0b0d;
}
QTableWidget {
    background-color: #0b1420;
    color: #e6f2ff;
    gridline-color: rgba(147, 212, 255, 0.10);
    border: 1px solid rgba(147, 212, 255, 0.16);
    border-radius: 10px;
    font-size: 12.5px;
}
QHeaderView::section {
    background-color: #122133;
    color: #7dd3fc;
    border: none;
    border-bottom: 1px solid rgba(147, 212, 255, 0.18);
    padding: 7px 8px;
    font-weight: 600;
}
QScrollBar:vertical {
    background: transparent;
    width: 8px;
    margin: 2px;
}
QScrollBar::handle:vertical {
    background: rgba(125, 211, 252, 0.25);
    border-radius: 4px;
    min-height: 28px;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}
"""


class _SnowflakeIcon(QWidget):
    """Minimalist 6-axis vector snowflake brand accent (pure QPainter)."""

    def __init__(self, size: int = 26, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(size, size)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        cx, cy = w / 2.0, h / 2.0
        r = min(w, h) * 0.43

        grad = QLinearGradient(0.0, 0.0, w, h)
        grad.setColorAt(0.0, QColor("#38BDF8"))
        grad.setColorAt(0.55, QColor("#7DD3FC"))
        grad.setColorAt(1.0, QColor("#E0F2FE"))
        pen = QPen(grad, 1.65)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)

        for k in range(6):
            ang = math.radians(k * 60.0 - 90.0)
            ca, sa = math.cos(ang), math.sin(ang)
            ex, ey = cx + ca * r, cy + sa * r
            p.drawLine(QPointF(cx, cy), QPointF(ex, ey))

            # Subtle V crystal branch near tip
            bx, by = cx + ca * (r * 0.62), cy + sa * (r * 0.62)
            for off in (-36.0, 36.0):
                bang = ang + math.radians(off)
                p.drawLine(
                    QPointF(bx, by),
                    QPointF(bx + math.cos(bang) * (r * 0.28), by + math.sin(bang) * (r * 0.28)),
                )


class _ApiTestWorker(QThread):
    done = Signal(bool, str)

    def __init__(self, base_url: str, api_key: str, model: str, reasoning_effort: str) -> None:
        super().__init__()
        self.base_url = base_url
        self.api_key = api_key
        self.model = model
        self.reasoning_effort = reasoning_effort

    def run(self) -> None:
        try:
            temp = Settings(
                llm_base_url=self.base_url,
                llm_api_key=self.api_key,
                llm_model=self.model,
                reasoning_effort=self.reasoning_effort,
            )
            client = LLMClient(temp, timeout=25.0)
            resp = client.chat("Balas 2 kata: Koneksi OK.", max_tokens=256, temperature=0.0)
            self.done.emit(True, f"OK ({resp.elapsed_sec:.2f}s) · {resp.content[:80]}")
        except Exception as exc:
            self.done.emit(False, f"Gagal: {type(exc).__name__}: {exc}")


def _make_card(title: str, subtitle: str = "") -> tuple[QFrame, QVBoxLayout]:
    card = QFrame()
    card.setProperty("class", "SnowCard")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(22, 20, 22, 20)
    lay.setSpacing(12)
    t_lbl = QLabel(title)
    t_lbl.setProperty("class", "CardTitle")
    t_lbl.setFont(make_ui_font(15, QFont.Weight.DemiBold, prefer_display=True))
    lay.addWidget(t_lbl)
    if subtitle:
        s_lbl = QLabel(subtitle)
        s_lbl.setProperty("class", "Secondary")
        s_lbl.setFont(make_ui_font(12.5))
        s_lbl.setWordWrap(True)
        lay.addWidget(s_lbl)
    return card, lay


def _wrap_scroll(content: QWidget) -> QScrollArea:
    sa = QScrollArea()
    sa.setWidgetResizable(True)
    sa.setFrameShape(QFrame.Shape.NoFrame)
    sa.setWidget(content)
    return sa


class SettingsWindow(QWidget):
    """Cool Glacial Snow Control Center opened from System Tray / Poni context menu."""

    settings_applied = Signal(dict)
    soul_updated = Signal()
    memory_updated = Signal()
    forget_requested = Signal(str)

    def __init__(
        self,
        *,
        settings: Settings,
        memory: MemoryStore,
        on_toggle_monitor: Callable[[int], None] | None = None,
        on_toggle_auto_allow: Callable[[bool], None] | None = None,
        on_toggle_autostart: Callable[[bool], None] | None = None,
        on_toggle_watcher: Callable[[bool], None] | None = None,
        on_toggle_clipboard: Callable[[bool], None] | None = None,
        on_toggle_focus_guard: Callable[[bool], None] | None = None,
        on_toggle_proactive: Callable[[bool], None] | None = None,
        on_api_saved: Callable[[dict[str, str]], None] | None = None,
        on_security_saved: Callable[[dict[str, str]], None] | None = None,
        state_getter: Callable[[], dict[str, Any]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.memory = memory
        self._on_toggle_monitor = on_toggle_monitor
        self._on_toggle_auto_allow = on_toggle_auto_allow
        self._on_toggle_autostart = on_toggle_autostart
        self._on_toggle_watcher = on_toggle_watcher
        self._on_toggle_clipboard = on_toggle_clipboard
        self._on_toggle_focus_guard = on_toggle_focus_guard
        self._on_toggle_proactive = on_toggle_proactive
        self._on_api_saved = on_api_saved
        self._on_security_saved = on_security_saved
        self._state_getter = state_getter
        self._api_worker: _ApiTestWorker | None = None

        self.setObjectName("SettingsRoot")
        self.setWindowTitle("MerlinDesk — Pengaturan")
        self.resize(920, 640)
        self.setMinimumSize(800, 540)
        self.setStyleSheet(SNOW_STYLESHEET)

        self._build_layout()
        self.reload_from_state()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        set_window_display_affinity(int(self.winId()), WDA_EXCLUDEFROMCAPTURE)
        self.reload_from_state()

    def closeEvent(self, event) -> None:  # noqa: N802
        # Close ONLY the Settings window — MerlinDesk Poni stays alive in background!
        event.ignore()
        self.hide()

    def _build_layout(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Sidebar
        sidebar = QWidget()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(226)
        sb_lay = QVBoxLayout(sidebar)
        sb_lay.setContentsMargins(14, 22, 14, 18)
        sb_lay.setSpacing(14)

        brand_row = QHBoxLayout()
        brand_row.setContentsMargins(8, 0, 4, 4)
        brand_row.setSpacing(10)
        brand_row.addWidget(_SnowflakeIcon(26, sidebar))
        brand_col = QVBoxLayout()
        brand_col.setSpacing(1)
        brand_title = QLabel("MerlinDesk")
        brand_title.setFont(make_ui_font(16, QFont.Weight.DemiBold, prefer_display=True))
        brand_sub = QLabel("Control Center")
        brand_sub.setProperty("class", "Secondary")
        brand_sub.setFont(make_ui_font(11.5))
        brand_col.addWidget(brand_title)
        brand_col.addWidget(brand_sub)
        brand_row.addLayout(brand_col)
        brand_row.addStretch(1)
        sb_lay.addLayout(brand_row)

        self.nav = QListWidget()
        self.nav.setObjectName("NavList")
        for label in (
            "Umum",
            "API & Model",
            "SOUL.md",
            "MEMORY.md",
            "Keamanan & Pintasan",
            "Aktivitas & Audit",
        ):
            self.nav.addItem(QListWidgetItem(label))
        sb_lay.addWidget(self.nav, 1)

        footer = QLabel("Snow Edition · v1.0")
        footer.setProperty("class", "Secondary")
        footer.setContentsMargins(10, 0, 0, 0)
        sb_lay.addWidget(footer)
        root.addWidget(sidebar)

        # Content stack
        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_tab_general())
        self.stack.addWidget(self._build_tab_api())
        self.stack.addWidget(self._build_tab_soul())
        self.stack.addWidget(self._build_tab_memory())
        self.stack.addWidget(self._build_tab_security())
        self.stack.addWidget(self._build_tab_activity())
        root.addWidget(self.stack, 1)

        self.nav.currentRowChanged.connect(self._on_nav_changed)
        self.nav.setCurrentRow(0)

    def _on_nav_changed(self, idx: int) -> None:
        self.stack.setCurrentIndex(idx)
        if idx == 5:
            self.refresh_activity_tab()

    # ------------------------------------------------------------------
    # Tab 1: Umum
    # ------------------------------------------------------------------
    def _build_tab_general(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(16)

        title = QLabel("Pengaturan Umum")
        title.setProperty("class", "PageTitle")
        title.setFont(make_ui_font(20, QFont.Weight.DemiBold, prefer_display=True))
        lay.addWidget(title)

        card_mon, cm = _make_card("Layar & Eksekusi", "Atur monitor tempat Poni tampil dan mode persetujuan aksi.")
        form_mon = QFormLayout()
        form_mon.setSpacing(14)
        self.mon_combo = QComboBox()
        for m in list_monitors(include_virtual=False):
            tag = "Primary" if m.is_primary else "Secondary"
            self.mon_combo.addItem(f"Monitor {m.index} ({tag} {m.width}x{m.height})", m.index)
        if self.mon_combo.count() == 0:
            self.mon_combo.addItem("Monitor 1 (Primary)", 1)
        form_mon.addRow("Monitor Poni", self.mon_combo)
        cm.addLayout(form_mon)

        self.chk_auto_allow = QCheckBox("Auto Allow — eksekusi otomatis aksi CONFIRM tanpa klik Izinkan")
        self.chk_autostart = QCheckBox("Auto-Start Windows saat login (background via pythonw.exe)")
        self.chk_startup_brief = QCheckBox("Startup Brief — tampilkan ringkasan singkat saat mulai")
        cm.addWidget(self.chk_auto_allow)
        note = QLabel("Sentinel tetap memblokir aksi BLOCKED (API key, OTP, rm -rf, Format-Volume, del /s, dll.).")
        note.setProperty("class", "Secondary")
        note.setWordWrap(True)
        cm.addWidget(note)
        cm.addWidget(self.chk_autostart)
        cm.addWidget(self.chk_startup_brief)
        lay.addWidget(card_mon)

        card_bg, cb = _make_card("Pengamat & Companion", "Kontrol modul latar belakang yang hemat RAM & CPU.")
        self.chk_watcher = QCheckBox("Activity Watcher (metadata jendela aktif, tanpa screenshot)")
        self.chk_clipboard = QCheckBox("Clipboard Error Watcher (tawarkan bantuan jika copy error)")
        self.chk_focus = QCheckBox("Focus && Eye-Care Guard (pengingat istirahat sopan)")
        self.chk_proactive = QCheckBox("Proactive Ambient Companion (sapaan kontekstual ringan)")
        for w in (self.chk_watcher, self.chk_clipboard, self.chk_focus, self.chk_proactive):
            cb.addWidget(w)

        grid = QFormLayout()
        grid.setSpacing(12)
        self.spin_poll = QSpinBox()
        self.spin_poll.setRange(2, 300)
        self.spin_poll.setSuffix(" detik")
        self.spin_break = QSpinBox()
        self.spin_break.setRange(5, 240)
        self.spin_break.setSuffix(" menit")
        self.spin_proact_int = QSpinBox()
        self.spin_proact_int.setRange(15, 900)
        self.spin_proact_int.setSuffix(" detik")
        self.spin_proact_cd = QSpinBox()
        self.spin_proact_cd.setRange(1, 120)
        self.spin_proact_cd.setSuffix(" menit")
        grid.addRow("Interval Activity Watcher", self.spin_poll)
        grid.addRow("Target Istirahat Fokus", self.spin_break)
        grid.addRow("Interval Cek Proaktif", self.spin_proact_int)
        grid.addRow("Cooldown Sapaan Proaktif", self.spin_proact_cd)
        cb.addLayout(grid)
        lay.addWidget(card_bg)

        lay.addStretch(1)
        scroll = _wrap_scroll(page)

        wrapper = QWidget()
        wlay = QVBoxLayout(wrapper)
        wlay.setContentsMargins(0, 0, 0, 0)
        wlay.setSpacing(0)
        wlay.addWidget(scroll, 1)

        footer = QFrame()
        footer.setStyleSheet(
            "QFrame { background-color: #0c1521; border-top: 1px solid rgba(147, 212, 255, 0.14); }"
        )
        btn_row = QHBoxLayout(footer)
        btn_row.setContentsMargins(28, 12, 28, 12)
        self.gen_status = QLabel("")
        self.gen_status.setProperty("class", "Secondary")
        btn_save_gen = QPushButton("Simpan && Terapkan")
        btn_save_gen.setProperty("class", "Primary")
        btn_save_gen.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_save_gen.clicked.connect(self._save_general)
        btn_row.addWidget(self.gen_status, 1)
        btn_row.addWidget(btn_save_gen)
        wlay.addWidget(footer)
        return wrapper

    def _save_general(self) -> None:
        mon_idx = int(self.mon_combo.currentData() or 1)
        auto_allow = self.chk_auto_allow.isChecked()
        autostart = self.chk_autostart.isChecked()
        startup_brief = self.chk_startup_brief.isChecked()
        watcher_on = self.chk_watcher.isChecked()
        clip_on = self.chk_clipboard.isChecked()
        focus_on = self.chk_focus.isChecked()
        proact_on = self.chk_proactive.isChecked()

        update_env_values(
            {
                "AUTO_ALLOW_ACTIONS": "true" if auto_allow else "false",
                "ENABLE_STARTUP_BRIEF": "true" if startup_brief else "false",
                "ENABLE_ACTIVITY_WATCHER": "true" if watcher_on else "false",
                "ENABLE_PROACTIVE_COMPANION": "true" if proact_on else "false",
                "ACTIVITY_POLL_SECONDS": str(self.spin_poll.value()),
                "FOCUS_BREAK_MINUTES": str(self.spin_break.value()),
                "PROACTIVE_CHECK_INTERVAL_SEC": str(self.spin_proact_int.value()),
                "PROACTIVE_COOLDOWN_MINUTES": str(self.spin_proact_cd.value()),
            }
        )
        if self._on_toggle_monitor:
            self._on_toggle_monitor(mon_idx)
        if self._on_toggle_auto_allow:
            self._on_toggle_auto_allow(auto_allow)
        if self._on_toggle_autostart:
            self._on_toggle_autostart(autostart)
        if self._on_toggle_watcher:
            self._on_toggle_watcher(watcher_on)
        if self._on_toggle_clipboard:
            self._on_toggle_clipboard(clip_on)
        if self._on_toggle_focus_guard:
            self._on_toggle_focus_guard(focus_on)
        if self._on_toggle_proactive:
            self._on_toggle_proactive(proact_on)

        self.gen_status.setText("Tersimpan & langsung diterapkan.")
        self.settings_applied.emit({"tab": "general", "auto_allow": auto_allow})

    # ------------------------------------------------------------------
    # Tab 2: API & Model
    # ------------------------------------------------------------------
    def _build_tab_api(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(16)

        title = QLabel("API & Model")
        title.setProperty("class", "PageTitle")
        title.setFont(make_ui_font(20, QFont.Weight.DemiBold, prefer_display=True))
        lay.addWidget(title)

        card, cl = _make_card(
            "Endpoint OpenAI-Compatible",
            "Perubahan disimpan ke .env lokal (tidak pernah di-commit ke Git atau ditulis ke log).",
        )
        form = QFormLayout()
        form.setSpacing(14)

        self.api_base_url = QLineEdit()
        self.api_model = QLineEdit()
        self.api_reasoning = QComboBox()
        self.api_reasoning.addItems(["minimal", "low", "medium", "high", ""])
        self.api_max_steps = QSpinBox()
        self.api_max_steps.setRange(1, 20)

        key_row = QHBoxLayout()
        key_row.setSpacing(8)
        self.api_key = QLineEdit()
        self.api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key.setPlaceholderText("sk-...")
        self.btn_toggle_key = QPushButton("Lihat")
        self.btn_toggle_key.setProperty("class", "Ghost")
        self.btn_toggle_key.setCheckable(True)
        self.btn_toggle_key.toggled.connect(
            lambda checked: (
                self.api_key.setEchoMode(QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password),
                self.btn_toggle_key.setText("Sembunyi" if checked else "Lihat"),
            )
        )
        key_row.addWidget(self.api_key, 1)
        key_row.addWidget(self.btn_toggle_key)

        form.addRow("LLM_BASE_URL", self.api_base_url)
        form.addRow("LLM_MODEL", self.api_model)
        form.addRow("REASONING_EFFORT", self.api_reasoning)
        form.addRow("MAX_AGENT_STEPS", self.api_max_steps)
        form.addRow("LLM_API_KEY", key_row)
        cl.addLayout(form)
        lay.addWidget(card)

        self.api_status = QLabel("")
        self.api_status.setProperty("class", "Secondary")
        self.api_status.setWordWrap(True)
        lay.addWidget(self.api_status)

        btn_row = QHBoxLayout()
        self.btn_test_api = QPushButton("Test Koneksi API")
        self.btn_test_api.setProperty("class", "Ghost")
        self.btn_test_api.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_test_api.clicked.connect(self._test_api)
        btn_save_api = QPushButton("Simpan ke .env")
        btn_save_api.setProperty("class", "Primary")
        btn_save_api.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_save_api.clicked.connect(self._save_api)
        btn_row.addWidget(self.btn_test_api)
        btn_row.addStretch(1)
        btn_row.addWidget(btn_save_api)
        lay.addLayout(btn_row)
        lay.addStretch(1)
        return _wrap_scroll(page)

    def _test_api(self) -> None:
        if self._api_worker is not None and self._api_worker.isRunning():
            return
        self.btn_test_api.setEnabled(False)
        self.api_status.setText("Menguji koneksi API...")
        self._api_worker = _ApiTestWorker(
            self.api_base_url.text().strip(),
            self.api_key.text().strip(),
            self.api_model.text().strip(),
            self.api_reasoning.currentText().strip(),
        )
        self._api_worker.done.connect(self._on_api_test_done)
        self._api_worker.start()

    def _on_api_test_done(self, ok: bool, msg: str) -> None:
        self.btn_test_api.setEnabled(True)
        self.api_status.setText(msg)
        self.api_status.setStyleSheet("color: #7dd3fc;" if ok else "color: #ff6b78;")

    def _save_api(self) -> None:
        updates = {
            "LLM_BASE_URL": self.api_base_url.text().strip().rstrip("/"),
            "LLM_MODEL": self.api_model.text().strip(),
            "REASONING_EFFORT": self.api_reasoning.currentText().strip(),
            "MAX_AGENT_STEPS": str(self.api_max_steps.value()),
            "LLM_API_KEY": self.api_key.text().strip(),
        }
        update_env_values(updates)
        if self._on_api_saved:
            self._on_api_saved(updates)
        self.api_status.setStyleSheet("color: #7dd3fc;")
        self.api_status.setText("Pengaturan API disimpan ke .env & diterapkan.")
        self.settings_applied.emit({"tab": "api"})

    # ------------------------------------------------------------------
    # Tab 3: SOUL.md
    # ------------------------------------------------------------------
    def _build_tab_soul(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(14)

        title = QLabel("SOUL.md — Kepribadian Merlin")
        title.setProperty("class", "PageTitle")
        title.setFont(make_ui_font(20, QFont.Weight.DemiBold, prefer_display=True))
        lay.addWidget(title)

        sub = QLabel("Ubah gaya bicara, sapaan, dan aturan ringkas Merlin — langsung aktif tanpa restart.")
        sub.setProperty("class", "Secondary")
        lay.addWidget(sub)

        self.soul_editor = QPlainTextEdit()
        self.soul_editor.setFont(make_ui_font(14))
        lay.addWidget(self.soul_editor, 1)

        row = QHBoxLayout()
        self.soul_status = QLabel("")
        self.soul_status.setProperty("class", "Secondary")
        btn_open = QPushButton("Buka di Editor")
        btn_open.setProperty("class", "Ghost")
        btn_open.clicked.connect(lambda: self._open_path(self.memory.soul_path))
        btn_save = QPushButton("Simpan && Terapkan")
        btn_save.setProperty("class", "Primary")
        btn_save.clicked.connect(self._save_soul)
        row.addWidget(self.soul_status, 1)
        row.addWidget(btn_open)
        row.addWidget(btn_save)
        lay.addLayout(row)
        return page

    def _save_soul(self) -> None:
        self.memory.soul_path.write_text(self.soul_editor.toPlainText(), encoding="utf-8")
        self.soul_status.setText("SOUL.md tersimpan & langsung aktif.")
        self.soul_updated.emit()

    # ------------------------------------------------------------------
    # Tab 4: MEMORY.md + quick memory_forget
    # ------------------------------------------------------------------
    def _build_tab_memory(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(14)

        title = QLabel("MEMORY.md — Ingatan Jangka Panjang")
        title.setProperty("class", "PageTitle")
        title.setFont(make_ui_font(20, QFont.Weight.DemiBold, prefer_display=True))
        lay.addWidget(title)

        self.memory_editor = QPlainTextEdit()
        self.memory_editor.setFont(make_ui_font(14))
        lay.addWidget(self.memory_editor, 1)

        forget_card, fl = _make_card("Lupakan Topik (memory_forget)", "Hapus baris cocok dari MEMORY.md & SQLite FTS5.")
        frow = QHBoxLayout()
        frow.setSpacing(10)
        self.forget_input = QLineEdit()
        self.forget_input.setPlaceholderText("Contoh: proyek lama, kopi tubruk...")
        btn_forget = QPushButton("Lupakan")
        btn_forget.setProperty("class", "Danger")
        btn_forget.clicked.connect(self._do_forget)
        frow.addWidget(self.forget_input, 1)
        frow.addWidget(btn_forget)
        fl.addLayout(frow)
        lay.addWidget(forget_card)

        row = QHBoxLayout()
        self.mem_status = QLabel("")
        self.mem_status.setProperty("class", "Secondary")
        btn_open = QPushButton("Buka di Editor")
        btn_open.setProperty("class", "Ghost")
        btn_open.clicked.connect(lambda: self._open_path(self.memory.memory_md_path))
        btn_save = QPushButton("Simpan && Terapkan")
        btn_save.setProperty("class", "Primary")
        btn_save.clicked.connect(self._save_memory)
        row.addWidget(self.mem_status, 1)
        row.addWidget(btn_open)
        row.addWidget(btn_save)
        lay.addLayout(row)
        return page

    def _save_memory(self) -> None:
        self.memory.memory_md_path.write_text(self.memory_editor.toPlainText(), encoding="utf-8")
        self.mem_status.setText("MEMORY.md tersimpan & langsung aktif.")
        self.memory_updated.emit()

    def _do_forget(self) -> None:
        topic = self.forget_input.text().strip()
        if not topic:
            return
        counts = self.memory.memory_forget(topic)
        self.memory.record_audit("memory", "memory_forget", topic, "ALLOWED", "OK", str(counts))
        total = sum(counts.values())
        self.memory_editor.setPlainText(
            self.memory.memory_md_path.read_text(encoding="utf-8", errors="replace")
            if self.memory.memory_md_path.exists()
            else ""
        )
        self.forget_input.clear()
        self.mem_status.setText(f"Dihapus {total} item soal '{topic}'.")
        self.forget_requested.emit(topic)

    # ------------------------------------------------------------------
    # Tab 5: Keamanan & Pintasan
    # ------------------------------------------------------------------
    def _build_tab_security(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(16)

        title = QLabel("Keamanan & Pintasan")
        title.setProperty("class", "PageTitle")
        title.setFont(make_ui_font(20, QFont.Weight.DemiBold, prefer_display=True))
        lay.addWidget(title)

        card_sec, cs = _make_card(
            "Sentinel & Auto Allow",
            "Saat Auto Allow ON, aksi level CONFIRM (buka app, ketik, tutup jendela, simpan memori) "
            "berjalan otomatis. Aksi level BLOCKED (API key, JWT, OTP, rm -rf, Format-Volume, del /s, "
            "reg delete, diskpart, shutdown) TETAP WAJIB DIBLOKIR oleh Sentinel.",
        )
        self.chk_sec_auto_allow = QCheckBox("Auto Allow — lewati dialog Izinkan untuk aksi CONFIRM")
        self.chk_enable_gui = QCheckBox("ENABLE_GUI_ACTIONS — izinkan klik/ketik/buka/tutup jendela")
        self.chk_proact_vision = QCheckBox("PROACTIVE_ALLOW_VISION — izinkan vision ringan saat sapaan proaktif")
        cs.addWidget(self.chk_sec_auto_allow)
        cs.addWidget(self.chk_enable_gui)
        cs.addWidget(self.chk_proact_vision)

        srow = QHBoxLayout()
        self.sec_status = QLabel("")
        self.sec_status.setProperty("class", "Secondary")
        btn_mcp = QPushButton("Buka mcp_servers.json")
        btn_mcp.setProperty("class", "Ghost")
        btn_mcp.clicked.connect(lambda: self._open_path(self.settings.mcp_config_path))
        btn_save_sec = QPushButton("Simpan Keamanan")
        btn_save_sec.setProperty("class", "Primary")
        btn_save_sec.clicked.connect(self._save_security)
        srow.addWidget(self.sec_status, 1)
        srow.addWidget(btn_mcp)
        srow.addWidget(btn_save_sec)
        cs.addLayout(srow)
        lay.addWidget(card_sec)

        card_hk, ch = _make_card("Pintasan Global (Windows)")
        hk_table = QTableWidget(4, 2)
        hk_table.setHorizontalHeaderLabels(["Pintasan", "Fungsi"])
        hk_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        hk_table.horizontalHeader().setStretchLastSection(True)
        hk_table.verticalHeader().setVisible(False)
        shortcuts = [
            ("Ctrl+Alt+Esc", "Global Kill-Switch — hentikan semua aksi seketika"),
            ("Ctrl+Alt+R", "Restart cepat MerlinDesk (lepas mutex & muat ulang)"),
            ("Ctrl+Alt+X", "Select-to-Understand / Translate teks terseleksi"),
            ("Ctrl+Alt+W", "Smart Rewrite teks terseleksi (Salin / Ganti)"),
        ]
        for r, (k, v) in enumerate(shortcuts):
            hk_table.setItem(r, 0, QTableWidgetItem(k))
            hk_table.setItem(r, 1, QTableWidgetItem(v))
        hk_table.setFixedHeight(156)
        ch.addWidget(hk_table)
        lay.addWidget(card_hk)
        lay.addStretch(1)
        return _wrap_scroll(page)

    def _save_security(self) -> None:
        auto_allow = self.chk_sec_auto_allow.isChecked()
        gui_on = self.chk_enable_gui.isChecked()
        proact_vis = self.chk_proact_vision.isChecked()
        updates = {
            "AUTO_ALLOW_ACTIONS": "true" if auto_allow else "false",
            "ENABLE_GUI_ACTIONS": "true" if gui_on else "false",
            "PROACTIVE_ALLOW_VISION": "true" if proact_vis else "false",
        }
        update_env_values(updates)
        if self._on_toggle_auto_allow:
            self._on_toggle_auto_allow(auto_allow)
        if self._on_security_saved:
            self._on_security_saved(updates)
        self.chk_auto_allow.setChecked(auto_allow)
        self.sec_status.setText("Pengaturan keamanan tersimpan & aktif.")

    # ------------------------------------------------------------------
    # Tab 6: Aktivitas & Audit
    # ------------------------------------------------------------------
    def _build_tab_activity(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(14)

        head = QHBoxLayout()
        title = QLabel("Aktivitas & Audit")
        title.setProperty("class", "PageTitle")
        title.setFont(make_ui_font(20, QFont.Weight.DemiBold, prefer_display=True))
        btn_ref = QPushButton("Refresh")
        btn_ref.setProperty("class", "Ghost")
        btn_ref.clicked.connect(self.refresh_activity_tab)
        head.addWidget(title)
        head.addStretch(1)
        head.addWidget(btn_ref)
        lay.addLayout(head)

        wl_card, wl = _make_card("Worklog Hari Ini & Pengingat Aktif")
        self.worklog_label = QLabel("-")
        self.worklog_label.setWordWrap(True)
        self.reminders_label = QLabel("-")
        self.reminders_label.setProperty("class", "Secondary")
        self.reminders_label.setWordWrap(True)
        wl.addWidget(self.worklog_label)
        wl.addWidget(self.reminders_label)
        lay.addWidget(wl_card)

        self.audit_table = QTableWidget(0, 5)
        self.audit_table.setHorizontalHeaderLabels(["Waktu", "Agent", "Tool", "Decision", "Detail"])
        self.audit_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.audit_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.audit_table.horizontalHeader().setStretchLastSection(True)
        self.audit_table.verticalHeader().setVisible(False)
        lay.addWidget(self.audit_table, 1)
        return page

    def refresh_activity_tab(self) -> None:
        summary, _ = compute_daily_worklog(self.memory)
        self.worklog_label.setText(summary)
        rems = list_reminders(self.memory, status="pending", limit=5)
        if rems:
            self.reminders_label.setText(
                "Pengingat: " + " · ".join(f"[{r.due_at[5:16].replace('T', ' ')}] {r.text}" for r in rems)
            )
        else:
            self.reminders_label.setText("Pengingat: tidak ada yang aktif.")

        rows = self.memory.get_recent_audit(limit=50)
        self.audit_table.setRowCount(len(rows))
        for r_idx, e in enumerate(rows):
            short_ts = e.timestamp[11:19] if len(e.timestamp) >= 19 else e.timestamp
            for c_idx, val in enumerate((short_ts, e.agent, e.tool, f"{e.decision}/{e.status}", e.detail)):
                self.audit_table.setItem(r_idx, c_idx, QTableWidgetItem(val))

    def reload_from_state(self) -> None:
        st = self._state_getter() if self._state_getter else {}
        host_mon = int(st.get("host_monitor_index", 1))
        idx = self.mon_combo.findData(host_mon)
        if idx >= 0:
            self.mon_combo.setCurrentIndex(idx)

        auto_allow = bool(st.get("auto_allow_actions", self.settings.auto_allow_actions))
        self.chk_auto_allow.setChecked(auto_allow)
        self.chk_sec_auto_allow.setChecked(auto_allow)
        self.chk_autostart.setChecked(bool(st.get("autostart_enabled", is_autostart_enabled())))
        self.chk_startup_brief.setChecked(bool(st.get("enable_startup_brief", self.settings.enable_startup_brief)))
        self.chk_watcher.setChecked(bool(st.get("watcher_enabled", self.settings.enable_activity_watcher)))
        self.chk_clipboard.setChecked(bool(st.get("clipboard_enabled", True)))
        self.chk_focus.setChecked(bool(st.get("focus_guard_enabled", True)))
        self.chk_proactive.setChecked(bool(st.get("proactive_enabled", self.settings.enable_proactive_companion)))

        self.spin_poll.setValue(int(st.get("activity_poll_seconds", self.settings.activity_poll_seconds)))
        self.spin_break.setValue(int(st.get("focus_break_minutes", self.settings.focus_break_minutes)))
        self.spin_proact_int.setValue(int(st.get("proactive_check_interval_sec", self.settings.proactive_check_interval_sec)))
        self.spin_proact_cd.setValue(int(st.get("proactive_cooldown_minutes", self.settings.proactive_cooldown_minutes)))

        self.api_base_url.setText(str(st.get("llm_base_url", self.settings.llm_base_url)))
        self.api_model.setText(str(st.get("llm_model", self.settings.llm_model)))
        self.api_key.setText(str(st.get("llm_api_key", self.settings.llm_api_key)))
        r_idx = self.api_reasoning.findText(str(st.get("reasoning_effort", self.settings.reasoning_effort)))
        if r_idx >= 0:
            self.api_reasoning.setCurrentIndex(r_idx)
        self.api_max_steps.setValue(int(st.get("max_agent_steps", self.settings.max_agent_steps)))

        self.chk_enable_gui.setChecked(bool(st.get("enable_gui_actions", self.settings.enable_gui_actions)))
        self.chk_proact_vision.setChecked(bool(st.get("proactive_allow_vision", self.settings.proactive_allow_vision)))

        self.soul_editor.setPlainText(
            self.memory.soul_path.read_text(encoding="utf-8", errors="replace")
            if self.memory.soul_path.exists()
            else ""
        )
        self.memory_editor.setPlainText(
            self.memory.memory_md_path.read_text(encoding="utf-8", errors="replace")
            if self.memory.memory_md_path.exists()
            else ""
        )
        self.refresh_activity_tab()

    @staticmethod
    def _open_path(path) -> None:
        try:
            if path.exists():
                os.startfile(str(path))
        except OSError:
            pass
