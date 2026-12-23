"""Compact obsidian-dark Audit Trail viewer window (WDA_EXCLUDEFROMCAPTURE)."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.memory.store import MemoryStore
from src.ui.floating_orb import WDA_EXCLUDEFROMCAPTURE, set_window_display_affinity
from src.ui.notch_ui import make_ui_font


class AuditTrailViewer(QWidget):
    """Lightweight read-only SQLite audit_log viewer."""

    def __init__(self, memory: MemoryStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.memory = memory
        self.setWindowTitle("MerlinDesk — Audit Trail")
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.WindowStaysOnTopHint)
        self.resize(760, 400)
        self.setStyleSheet(
            """
            QWidget {
                background-color: #0d0c10;
                color: #f4f6fb;
            }
            QTableWidget {
                background-color: #121117;
                color: #e6e9f2;
                gridline-color: rgba(255, 255, 255, 0.08);
                border: 1px solid rgba(255, 255, 255, 0.10);
                border-radius: 8px;
                font-size: 12px;
            }
            QHeaderView::section {
                background-color: #191821;
                color: #8adbe8;
                border: none;
                border-bottom: 1px solid rgba(255, 255, 255, 0.12);
                padding: 6px;
                font-weight: 600;
            }
            QPushButton {
                background-color: rgba(108, 240, 255, 0.16);
                color: #ccf8ff;
                border: 1px solid rgba(108, 240, 255, 0.42);
                border-radius: 7px;
                padding: 5px 14px;
                font-size: 12px;
                font-weight: 600;
            }
            QPushButton:hover { background-color: rgba(108, 240, 255, 0.28); color: white; }
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        header = QHBoxLayout()
        title = QLabel("Audit Trail (disensor Sentinel)")
        title.setFont(make_ui_font(14, QFont.Weight.DemiBold, prefer_display=True))
        refresh_btn = QPushButton("Refresh")
        refresh_btn.clicked.connect(self.refresh)
        close_btn = QPushButton("Tutup")
        close_btn.clicked.connect(self.hide)
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(refresh_btn)
        header.addWidget(close_btn)
        root.addLayout(header)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Waktu", "Agent", "Tool", "Target", "Decision", "Detail"])
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        root.addWidget(self.table, 1)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        set_window_display_affinity(int(self.winId()), WDA_EXCLUDEFROMCAPTURE)
        self.refresh()

    def refresh(self) -> None:
        rows = self.memory.get_recent_audit(limit=80)
        self.table.setRowCount(len(rows))
        for r_idx, entry in enumerate(rows):
            short_ts = entry.timestamp[11:19] if len(entry.timestamp) >= 19 else entry.timestamp
            vals = (
                short_ts,
                entry.agent,
                entry.tool,
                entry.target,
                f"{entry.decision}/{entry.status}",
                entry.detail,
            )
            for c_idx, val in enumerate(vals):
                self.table.setItem(r_idx, c_idx, QTableWidgetItem(val))
