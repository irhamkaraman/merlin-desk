"""Always-on-top animated floating orb overlay using PySide6-Essentials + QPainter."""

from __future__ import annotations

import ctypes
import math
import sys
from ctypes import wintypes
from typing import Callable

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QColor,
    QConicalGradient,
    QMouseEvent,
    QPainter,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import QMenu, QWidget

from src.vision.screen import MonitorInfo, list_monitors

# Windows Display Affinity constant (Windows 10 v2004+ / Windows 11)
WDA_NONE = 0x00000000
WDA_EXCLUDEFROMCAPTURE = 0x00000011

ORB_STATES = ("idle", "seeing", "thinking", "acting", "error")


def set_window_display_affinity(hwnd: int, affinity: int = WDA_EXCLUDEFROMCAPTURE) -> bool:
    """Apply Windows SetWindowDisplayAffinity on the given HWND."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        user32 = ctypes.windll.user32
        user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
        return bool(user32.SetWindowDisplayAffinity(wintypes.HWND(hwnd), wintypes.DWORD(affinity)))
    except (AttributeError, OSError):
        return False


def get_window_display_affinity(hwnd: int) -> int | None:
    """Query current display affinity flag for an HWND (for verification/tests)."""
    if sys.platform != "win32" or not hwnd:
        return None
    try:
        user32 = ctypes.windll.user32
        user32.GetWindowDisplayAffinity.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowDisplayAffinity.restype = wintypes.BOOL
        val = wintypes.DWORD(0)
        if user32.GetWindowDisplayAffinity(wintypes.HWND(hwnd), ctypes.byref(val)):
            return int(val.value)
    except (AttributeError, OSError):
        pass
    return None


def find_monitor_for_point(x: int, y: int, monitors: list[MonitorInfo]) -> MonitorInfo | None:
    """Return the physical monitor containing (x, y), or the nearest physical monitor."""
    physical = [m for m in monitors if not m.is_virtual]
    if not physical:
        return None

    for mon in physical:
        if mon.left <= x < mon.right and mon.top <= y < mon.bottom:
            return mon

    def _dist_sq(mon: MonitorInfo) -> int:
        cx = min(max(x, mon.left), mon.right)
        cy = min(max(y, mon.top), mon.bottom)
        return (x - cx) ** 2 + (y - cy) ** 2

    return min(physical, key=_dist_sq)


def clamp_rect_to_monitors(
    x: int,
    y: int,
    width: int,
    height: int,
    monitors: list[MonitorInfo],
    *,
    margin: int = 8,
) -> tuple[int, int]:
    """Clamp top-left (x, y) to the nearest physical monitor (supports negative X/Y)."""
    anchor_x = x + width // 2
    anchor_y = y + height // 2
    mon = find_monitor_for_point(anchor_x, anchor_y, monitors)
    if mon is None:
        return x, y

    min_x = mon.left + margin
    min_y = mon.top + margin
    max_x = max(min_x, mon.right - width - margin)
    max_y = max(min_y, mon.bottom - height - margin)
    return min(max(x, min_x), max_x), min(max(y, min_y), max_y)


class FloatingOrb(QWidget):
    """Lightweight frameless always-on-top vector orb with screenshot exclusion."""

    clicked = Signal()
    position_changed = Signal(int, int)
    monitor_selected = Signal(object)  # int (0, 1, 2...) or None (text only)
    see_now_requested = Signal()
    open_memory_requested = Signal()
    reset_position_requested = Signal()
    watcher_toggled = Signal(bool)
    quit_requested = Signal()

    ORB_SIZE = 76
    DRAG_THRESHOLD = 6

    def __init__(
        self,
        *,
        initial_pos: tuple[int, int] | None = None,
        selected_monitor: int | None = 1,
        watcher_enabled: bool = True,
        monitors_provider: Callable[[], list[MonitorInfo]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._monitors_provider = monitors_provider or (lambda: list_monitors(include_virtual=True))
        self._state = "idle"
        self._phase = 0.0
        self._selected_monitor: int | None = selected_monitor
        self._watcher_enabled = bool(watcher_enabled)
        self._capture_excluded = False

        self._dragging = False
        self._drag_moved = False
        self._press_global = QPoint()
        self._press_window_pos = QPoint()

        self.setWindowTitle("MerlinDesk Orb")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFixedSize(self.ORB_SIZE, self.ORB_SIZE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("MerlinDesk — klik kiri: chat · klik kanan: menu")

        # Initial placement (supports dual monitor negative Y)
        monitors = self._monitors_provider()
        if initial_pos is not None:
            px, py = clamp_rect_to_monitors(
                initial_pos[0], initial_pos[1], self.ORB_SIZE, self.ORB_SIZE, monitors
            )
            self.move(px, py)
        else:
            self.move_to_default()

        # Lightweight vector animation timer (~25 FPS)
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

        self._error_reset_timer = QTimer(self)
        self._error_reset_timer.setSingleShot(True)
        self._error_reset_timer.timeout.connect(lambda: self.set_state("idle"))

    @property
    def state(self) -> str:
        return self._state

    @property
    def capture_excluded(self) -> bool:
        return self._capture_excluded

    def set_selected_monitor(self, monitor_index: int | None) -> None:
        self._selected_monitor = monitor_index

    def set_watcher_enabled(self, enabled: bool) -> None:
        self._watcher_enabled = bool(enabled)

    def set_state(self, state: str, *, auto_reset_error_ms: int = 3500) -> None:
        if state not in ORB_STATES:
            state = "idle"
        self._state = state
        if state == "error" and auto_reset_error_ms > 0:
            self._error_reset_timer.start(auto_reset_error_ms)
        else:
            self._error_reset_timer.stop()
        self.update()

    def move_to_default(self) -> None:
        monitors = self._monitors_provider()
        physical = [m for m in monitors if not m.is_virtual]
        primary = next((m for m in physical if m.is_primary), physical[0] if physical else None)
        if primary:
            x = primary.right - self.ORB_SIZE - 28
            y = primary.bottom - self.ORB_SIZE - 84
            self.move(x, y)
            self.position_changed.emit(x, y)

    def apply_capture_exclusion(self) -> bool:
        hwnd = int(self.winId())
        ok = set_window_display_affinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
        self._capture_excluded = ok
        return ok

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.apply_capture_exclusion()

    def _tick(self) -> None:
        step_map = {
            "idle": 0.07,
            "seeing": 0.16,
            "thinking": 0.22,
            "acting": 0.20,
            "error": 0.26,
        }
        self._phase = (self._phase + step_map.get(self._state, 0.08)) % (math.tau * 100.0)
        self.update()

    # ------------------------------------------------------------------
    # Vector painting (zero GIF/WebEngine overhead)
    # ------------------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        w = float(self.width())
        h = float(self.height())
        cx, cy = w / 2.0, h / 2.0
        center = QPointF(cx, cy)
        base_r = 21.0
        pulse = 0.5 + 0.5 * math.sin(self._phase)

        # Palette by state
        if self._state == "seeing":
            primary = QColor(34, 211, 238)    # cyan
            secondary = QColor(14, 165, 233)
        elif self._state == "thinking":
            primary = QColor(167, 139, 250)   # violet
            secondary = QColor(99, 102, 241)
        elif self._state == "acting":
            primary = QColor(251, 191, 36)    # amber
            secondary = QColor(245, 158, 11)
        elif self._state == "error":
            primary = QColor(248, 113, 113)   # red
            secondary = QColor(220, 38, 38)
        else:
            primary = QColor(96, 165, 250)    # calm blue
            secondary = QColor(59, 130, 246)

        # Soft outer glow
        glow_r = base_r + 10.0 + pulse * (4.0 if self._state == "idle" else 7.0)
        glow = QRadialGradient(center, glow_r)
        c_outer = QColor(primary)
        c_outer.setAlpha(int(105 + pulse * 55) if self._state != "idle" else int(65 + pulse * 35))
        c_zero = QColor(primary)
        c_zero.setAlpha(0)
        glow.setColorAt(0.35, c_outer)
        glow.setColorAt(1.0, c_zero)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(glow)
        painter.drawEllipse(center, glow_r, glow_r)

        # Dark translucent orb body
        body_r = base_r + (pulse * 1.4 if self._state == "idle" else pulse * 2.0)
        body = QRadialGradient(QPointF(cx - 6.0, cy - 7.0), body_r * 1.25)
        body.setColorAt(0.0, QColor(44, 52, 74, 245))
        body.setColorAt(0.65, QColor(18, 22, 34, 245))
        body.setColorAt(1.0, QColor(10, 12, 20, 250))
        painter.setBrush(body)
        rim_pen = QPen(primary, 2.0 if self._state != "idle" else 1.5)
        painter.setPen(rim_pen)
        painter.drawEllipse(center, body_r, body_r)

        # State-specific animated vector overlay
        if self._state == "seeing":
            # Expanding cyan radar wave + scan sweep
            ring_r = 12.0 + ((self._phase * 2.2) % 1.0) * 16.0
            fade = max(0, int((1.0 - ((self._phase * 2.2) % 1.0)) * 200))
            pen = QPen(QColor(primary.red(), primary.green(), primary.blue(), fade), 2.0)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(center, ring_r, ring_r)

            scan_rect = QRectF(cx - 14, cy - 14, 28, 28)
            arc_pen = QPen(primary, 2.4)
            arc_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(arc_pen)
            angle = int((self._phase * 140) % 360) * 16
            painter.drawArc(scan_rect, angle, 95 * 16)

        elif self._state == "thinking":
            # Dual counter-rotating arcs
            r1 = QRectF(cx - 15, cy - 15, 30, 30)
            r2 = QRectF(cx - 10, cy - 10, 20, 20)
            p1 = QPen(primary, 2.5)
            p1.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(p1)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawArc(r1, int((-self._phase * 160) % 360) * 16, 110 * 16)

            p2 = QPen(secondary, 2.0)
            p2.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(p2)
            painter.drawArc(r2, int((self._phase * 210) % 360) * 16, 130 * 16)

        elif self._state == "acting":
            # Energetic amber pulse ring
            grad = QConicalGradient(center, math.degrees(self._phase * 3.0))
            grad.setColorAt(0.0, primary)
            grad.setColorAt(0.5, secondary)
            grad.setColorAt(1.0, primary)
            pen = QPen(grad, 2.8)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(center, 15.0 + pulse * 2.0, 15.0 + pulse * 2.0)

        elif self._state == "error":
            # Red X inside pulsing ring
            pen = QPen(primary, 2.8)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawLine(QPointF(cx - 7, cy - 7), QPointF(cx + 7, cy + 7))
            painter.drawLine(QPointF(cx + 7, cy - 7), QPointF(cx - 7, cy + 7))

        # Inner core jewel (except error state)
        if self._state != "error":
            core_r = 6.2 + pulse * 1.4
            core = QRadialGradient(QPointF(cx - 1.5, cy - 1.5), core_r * 1.3)
            core.setColorAt(0.0, QColor(255, 255, 255, 235))
            core.setColorAt(0.55, primary)
            core.setColorAt(1.0, secondary)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(core)
            painter.drawEllipse(center, core_r, core_r)

    # ------------------------------------------------------------------
    # Mouse drag across dual monitors + click + context menu
    # ------------------------------------------------------------------
    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_moved = False
            self._press_global = event.globalPosition().toPoint()
            self._press_window_pos = self.pos()
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton:
            self._show_context_menu(event.globalPosition().toPoint())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._dragging:
            delta = event.globalPosition().toPoint() - self._press_global
            if not self._drag_moved and delta.manhattanLength() >= self.DRAG_THRESHOLD:
                self._drag_moved = True
            if self._drag_moved:
                target = self._press_window_pos + delta
                # Free drag across all monitors (including negative Y)
                self.move(target)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            if self._drag_moved:
                monitors = self._monitors_provider()
                px, py = clamp_rect_to_monitors(
                    self.x(), self.y(), self.width(), self.height(), monitors
                )
                self.move(px, py)
                self.position_changed.emit(px, py)
            else:
                self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _show_context_menu(self, global_pos: QPoint) -> None:
        menu = QMenu(self)
        menu.setStyleSheet(
            """
            QMenu {
                background-color: #161a26;
                color: #e5e7eb;
                border: 1px solid #2e3750;
                border-radius: 6px;
                padding: 4px;
                font-size: 12px;
            }
            QMenu::item {
                padding: 6px 18px 6px 12px;
                border-radius: 4px;
            }
            QMenu::item:selected {
                background-color: #2563eb;
                color: white;
            }
            QMenu::separator {
                height: 1px;
                background: #2e3750;
                margin: 4px 6px;
            }
            """
        )

        # Monitor selection submenu
        mon_menu = menu.addMenu("Target Layar")
        group = QActionGroup(menu)
        group.setExclusive(True)

        monitors = self._monitors_provider()
        options: list[tuple[str, int | None]] = []
        for m in monitors:
            if m.is_virtual:
                continue
            tag = "Primary" if m.is_primary else "Secondary"
            options.append((f"Monitor {m.index} ({tag} {m.width}x{m.height})", m.index))
        options.append(("Semua Monitor (Virtual)", 0))
        options.append(("Tanpa Gambar (Teks saja)", None))

        for label, value in options:
            act = QAction(label, menu)
            act.setCheckable(True)
            act.setChecked(self._selected_monitor == value)
            act.triggered.connect(lambda checked=False, v=value: self._on_pick_monitor(v))
            group.addAction(act)
            mon_menu.addAction(act)

        see_act = menu.addAction("Lihat Layar Sekarang")
        see_act.triggered.connect(self.see_now_requested.emit)

        mem_act = menu.addAction("Buka MEMORY.md")
        mem_act.triggered.connect(self.open_memory_requested.emit)

        watcher_act = QAction("Activity Watcher", menu)
        watcher_act.setCheckable(True)
        watcher_act.setChecked(self._watcher_enabled)
        watcher_act.toggled.connect(self._on_toggle_watcher)
        menu.addAction(watcher_act)

        reset_act = menu.addAction("Reset Posisi Orb (Monitor 1)")
        reset_act.triggered.connect(self.reset_position_requested.emit)

        menu.addSeparator()
        status_label = "Screenshot Exclude: ON" if self._capture_excluded else "Screenshot Exclude: OFF"
        info_act = menu.addAction(status_label)
        info_act.setEnabled(False)

        quit_act = menu.addAction("Keluar")
        quit_act.triggered.connect(self.quit_requested.emit)

        menu.exec(global_pos)

    def _on_pick_monitor(self, value: int | None) -> None:
        self._selected_monitor = value
        self.monitor_selected.emit(value)

    def _on_toggle_watcher(self, checked: bool) -> None:
        self._watcher_enabled = bool(checked)
        self.watcher_toggled.emit(bool(checked))
