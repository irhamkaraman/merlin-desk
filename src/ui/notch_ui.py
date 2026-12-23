"""Dynamic Island / Poni UI — Optical Prismatic Glass Orb + Drag-and-Drop.

Pure procedural QPainter rendering (no WebGL/Chromium/video) keeping RAM ultra-lean.
Zero status text inside the Poni: state communicated strictly through optical light & motion.
"""

from __future__ import annotations

import logging
import math
from pathlib import Path
from typing import Callable, Iterable

_LOG = logging.getLogger(__name__)

from PySide6.QtCore import (
    QEasingCurve,
    QPointF,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QColor,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDragMoveEvent,
    QDropEvent,
    QFont,
    QFontDatabase,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QWidget,
)

from src.ui.floating_orb import WDA_EXCLUDEFROMCAPTURE, set_window_display_affinity
from src.vision.screen import MonitorInfo, list_monitors

NOTCH_STATES = ("idle", "listening", "thinking", "working", "error", "proactive")

SURFACE_HEX = "#08070A"
SURFACE_RGBA = (8, 7, 10, 242)
RIM_SUBTLE = (255, 255, 255, 20)  # rgba(255, 255, 255, 0.08)

# Optical Prismatic Palette
CORE_WHITE = (255, 255, 255)
PRISM_CYAN = (108, 240, 255)      # #6CF0FF
PRISM_BLUE = (43, 127, 255)       # #2B7FFF
PRISM_WARM = (255, 138, 76)       # subtle chromatic top/bottom dispersion
PRISM_MAGENTA = (212, 92, 255)    # soft violet/magenta dispersion
PRISM_GREEN = (98, 240, 178)      # subtle green flare hint
CORAL_ERROR = (255, 90, 95)       # #FF5A5F

ACTIVE_FRAME_MS = 18   # ~55 FPS active
IDLE_FRAME_MS = 55     # ~18 FPS idle


def extract_local_paths_from_urls(urls: Iterable[QUrl | str]) -> list[str]:
    """Parse dropped QUrl objects or file:// strings into existing local file paths."""
    paths: list[str] = []
    seen: set[str] = set()
    for item in urls:
        if isinstance(item, QUrl):
            if not item.isLocalFile():
                continue
            raw_path = item.toLocalFile()
        else:
            s = str(item).strip()
            if s.lower().startswith("file:///"):
                raw_path = QUrl(s).toLocalFile()
            else:
                raw_path = s
        if not raw_path:
            continue
        norm = str(Path(raw_path))
        if norm not in seen and Path(norm).exists():
            seen.add(norm)
            paths.append(norm)
    return paths


def resolve_ui_font_family(
    available_families: list[str] | set[str] | None = None,
    *,
    prefer_display: bool = False,
) -> str:
    families = set(available_families) if available_families is not None else set(QFontDatabase.families())
    candidates = (
        ("Segoe UI Variable Display", "Segoe UI Variable Text", "Segoe UI")
        if prefer_display
        else ("Segoe UI Variable Text", "Segoe UI Variable Display", "Segoe UI")
    )
    for name in candidates:
        if name in families:
            return name
    return "Segoe UI"


def make_ui_font(
    pixel_size: float,
    weight: QFont.Weight = QFont.Weight.Normal,
    *,
    prefer_display: bool = False,
) -> QFont:
    font = QFont(resolve_ui_font_family(prefer_display=prefer_display))
    font.setPixelSize(int(round(pixel_size)))
    font.setWeight(weight)
    font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.PreferQuality)
    return font


def adaptive_interval_for_state(state: str, *, settling: bool = False) -> int:
    if state != "idle" or settling:
        return ACTIVE_FRAME_MS
    return IDLE_FRAME_MS


def lerp_rgb(
    current: tuple[float, float, float],
    target: tuple[int, int, int],
    factor: float = 0.14,
) -> tuple[float, float, float]:
    return (
        current[0] + (target[0] - current[0]) * factor,
        current[1] + (target[1] - current[1]) * factor,
        current[2] + (target[2] - current[2]) * factor,
    )


def compute_notch_geometry(
    monitor: MonitorInfo,
    width: int,
    height: int,
) -> tuple[int, int]:
    x = monitor.left + (monitor.width - width) // 2
    y = monitor.top
    return int(x), int(y)


ORB_ASSETS_DIR = Path(__file__).resolve().parents[2] / "assets" / "orb"


def resolve_orb_asset_paths(assets_dir: Path | None = None) -> tuple[Path | None, Path | None, bool]:
    """Resolve absolute (idle_path, working_path, is_custom_override) from assets/orb/."""
    base = (Path(assets_dir) if assets_dir is not None else ORB_ASSETS_DIR).resolve()
    for custom_name in ("custom_orb.gif", "custom_orb.webp"):
        custom_path = base / custom_name
        if custom_path.exists():
            return custom_path, custom_path, True
    idle_p = base / "orb_idle.webp"
    work_p = base / "orb_working.webp"
    return (idle_p if idle_p.exists() else None), (work_p if work_p.exists() else None), False


def _load_animation_frames(path: Path | None, *, decode_px: int = 64) -> tuple[list[QPixmap], int]:
    """Decode ALL animated WebP/GIF RGBA frames via Pillow (works in PySide6-Essentials!)."""
    if path is None or not path.exists():
        return [], 50
    try:
        from PIL import Image, ImageSequence
        from PySide6.QtGui import QImage

        frames: list[QPixmap] = []
        delay_ms = 50
        with Image.open(path) as im:
            raw_delay = im.info.get("duration")
            if isinstance(raw_delay, (int, float)) and raw_delay > 0:
                delay_ms = max(20, min(int(raw_delay), 200))
            for idx, frame in enumerate(ImageSequence.Iterator(im)):
                if idx >= 120:
                    break
                rgba = frame.convert("RGBA").resize(
                    (decode_px, decode_px), Image.Resampling.LANCZOS
                )
                raw_bytes = rgba.tobytes("raw", "RGBA")
                qimg = QImage(
                    raw_bytes,
                    rgba.width,
                    rgba.height,
                    rgba.width * 4,
                    QImage.Format.Format_RGBA8888,
                ).copy()  # detach from temporary bytes buffer
                frames.append(QPixmap.fromImage(qimg))
        return frames, delay_ms
    except Exception:
        return [], 50


class _OpticalPrismaticOrb(QWidget):
    """Lightweight pre-rendered Siri Sheet glass sphere sprite orb (zero spinner lines)."""

    def __init__(self, size: int = 28, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = "idle"
        self._frame_idx = 0
        self._pulse_phase = 0.0
        self._error_tint = 0.0
        self._scale = 1.0
        self._timer_progress: float | None = None
        self._drag_hot = False
        self.setFixedSize(size, size)

        idle_path, work_path, _ = resolve_orb_asset_paths()
        self._idle_frames, self._idle_delay = _load_animation_frames(idle_path, decode_px=64)
        if work_path == idle_path:
            self._work_frames, self._work_delay = self._idle_frames, max(24, int(self._idle_delay * 0.72))
        else:
            self._work_frames, self._work_delay = _load_animation_frames(work_path, decode_px=64)

        if not self._idle_frames:
            _LOG.warning("Orb idle asset failed to load from %s", idle_path)
        else:
            _LOG.info("Orb idle loaded: %d frames from %s", len(self._idle_frames), idle_path)
        if not self._work_frames:
            _LOG.warning("Orb working asset failed to load from %s", work_path)
        else:
            _LOG.info("Orb working loaded: %d frames from %s", len(self._work_frames), work_path)

        self._timer = QTimer(self)
        self._timer.setInterval(self._idle_delay if self._idle_frames else 50)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    @property
    def current_rgb(self) -> tuple[int, int, int]:
        if self._state == "error":
            return CORAL_ERROR
        if self._state in {"thinking", "working"}:
            return PRISM_CYAN
        if self._state == "proactive":
            return PRISM_MAGENTA
        return PRISM_BLUE

    @property
    def loaded_frame_counts(self) -> tuple[int, int]:
        return len(self._idle_frames), len(self._work_frames)

    def set_drag_highlight(self, hot: bool) -> None:
        self._drag_hot = bool(hot)
        self._sync_timer_interval()
        self.update()

    def set_timer_progress(self, progress: float | None) -> None:
        self._timer_progress = None if progress is None else min(max(float(progress), 0.0), 1.0)
        self.update()

    def _sync_timer_interval(self) -> None:
        if self._state in {"thinking", "working"} or self._drag_hot:
            desired = self._work_delay if self._work_frames else 34
        else:
            desired = self._idle_delay if self._idle_frames else 52
        if self._timer.interval() != desired:
            self._timer.setInterval(desired)

    def set_state(self, state: str) -> None:
        self._state = state if state in NOTCH_STATES else "idle"
        if self._state == "error":
            self._error_tint = 1.0
        self._sync_timer_interval()
        self.update()

    def _tick(self) -> None:
        active = self._state in {"thinking", "working"} or self._drag_hot
        frames = self._work_frames if (active and self._work_frames) else self._idle_frames
        if frames:
            self._frame_idx = (self._frame_idx + 1) % len(frames)

        # Smooth subtle scale transition (24px idle -> 26px hover -> 28px working)
        self._pulse_phase = (self._pulse_phase + 0.20) % (math.tau * 100.0)
        if self._drag_hot:
            target_scale = 1.0
        elif self._state == "proactive":
            target_scale = 0.90 + 0.10 * (0.5 + 0.5 * math.sin(self._pulse_phase * 1.4))
        elif self._state in {"thinking", "working"}:
            # Gentle living pulse while working (never a rotating spinner)
            target_scale = 0.95 + 0.05 * (0.5 + 0.5 * math.sin(self._pulse_phase * 1.6))
        elif self._state == "listening":
            target_scale = 0.93
        else:
            target_scale = 0.86
        self._scale += (target_scale - self._scale) * 0.22

        # Smoothly decay error coral tint
        target_err = 0.55 if self._state == "error" else 0.0
        self._error_tint += (target_err - self._error_tint) * 0.18

        self.update()
        parent = self.parentWidget()
        if parent is not None:
            parent.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform,
            True,
        )
        w, h = float(self.width()), float(self.height())
        cx, cy = w / 2.0, h / 2.0
        draw_size = min(w, h) * self._scale - 0.6
        draw_rect = QRectF(cx - draw_size / 2.0, cy - draw_size / 2.0, draw_size, draw_size)

        active = self._state in {"thinking", "working"} or self._drag_hot
        frames = self._work_frames if (active and self._work_frames) else self._idle_frames

        if frames:
            pm = frames[self._frame_idx % len(frames)]
            p.drawPixmap(draw_rect, pm, QRectF(0.0, 0.0, float(pm.width()), float(pm.height())))
            if self._error_tint > 0.02:
                p.save()
                clip = QPainterPath()
                clip.addEllipse(draw_rect)
                p.setClipPath(clip)
                p.fillRect(draw_rect, QColor(*CORAL_ERROR, int(self._error_tint * 145)))
                p.restore()
            elif self._timer_progress is not None:
                # Subtle translucent tint ring indicating active Pomodoro progress (no drawArc spinner)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(QColor(*PRISM_CYAN, int(60 + 130 * self._timer_progress)), 1.4))
                p.drawEllipse(draw_rect.adjusted(0.8, 0.8, -0.8, -0.8))
        else:
            # Minimal dark glass sphere fallback (no spinner lines)
            g = QRadialGradient(QPointF(cx, cy), draw_size / 2.0)
            g.setColorAt(0.0, QColor(*PRISM_CYAN))
            g.setColorAt(0.65, QColor(*PRISM_BLUE))
            g.setColorAt(1.0, QColor(8, 10, 18))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(g)
            p.drawEllipse(draw_rect)


class _MicroEqualizer(QWidget):
    """4 micro cyan-blue-violet sine-wave equalizer bars shown only when working."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._phase = 0.0
        self.setFixedSize(20, 14)
        self._timer = QTimer(self)
        self._timer.setInterval(ACTIVE_FRAME_MS)
        self._timer.timeout.connect(self._tick)

    def start(self) -> None:
        if not self._timer.isActive():
            self._timer.start()
        self.setVisible(True)

    def stop(self) -> None:
        self._timer.stop()
        self.setVisible(False)

    def _tick(self) -> None:
        self._phase = (self._phase + 0.22) % (math.tau * 100.0)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        grad = QLinearGradient(0.0, 0.0, 0.0, float(self.height()))
        grad.setColorAt(0.0, QColor(*CORE_WHITE))
        grad.setColorAt(0.45, QColor(*PRISM_CYAN))
        grad.setColorAt(1.0, QColor(*PRISM_BLUE))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(grad)

        bar_w = 2.4
        gap = 2.5
        total_w = 4 * bar_w + 3 * gap
        sx = (self.width() - total_w) / 2.0
        cy = self.height() / 2.0
        for i in range(4):
            wave = 0.5 + 0.5 * math.sin(self._phase - i * 0.95)
            bh = 3.0 + wave * 9.0
            p.drawRoundedRect(QRectF(sx + i * (bar_w + gap), cy - bh / 2.0, bar_w, bh), 1.2, 1.2)


class _ActionIconButton(QWidget):
    """Minimal 28x28 circular icon button morphing between Send (arrow) and Stop (square)."""

    clicked = Signal()

    def __init__(self, size: int = 28, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._busy = False
        self._hover = False
        self._pressed = False
        self._morph = 0.0
        self._send_pulse = 0.0
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(ACTIVE_FRAME_MS)
        self._anim_timer.timeout.connect(self._tick)

    def set_busy(self, busy: bool) -> None:
        self._busy = bool(busy)
        if not self._anim_timer.isActive():
            self._anim_timer.start()

    def trigger_send_animation(self) -> None:
        self._send_pulse = 1.0
        if not self._anim_timer.isActive():
            self._anim_timer.start()

    def _tick(self) -> None:
        target = 1.0 if self._busy else 0.0
        self._morph += (target - self._morph) * 0.24
        if self._send_pulse > 0.0:
            self._send_pulse = max(0.0, self._send_pulse - 0.06)
        if abs(self._morph - target) < 0.015 and self._send_pulse <= 0.005:
            self._morph = target
            self._send_pulse = 0.0
            self._anim_timer.stop()
        self.update()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover = False
        self._pressed = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._pressed:
            self._pressed = False
            self.update()
            if self.rect().contains(event.position().toPoint()):
                self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        cx, cy = w / 2.0, h / 2.0
        center = QPointF(cx, cy)

        if self._send_pulse > 0.0:
            prog = 1.0 - self._send_pulse
            rip_r = 10.0 + prog * 4.0
            p.setPen(QPen(QColor(*PRISM_CYAN, int(self._send_pulse * 170)), 1.3))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(center, rip_r, rip_r)

        r = (min(w, h) / 2.0) - (1.8 if self._pressed else 1.0)
        if self._morph < 0.5:
            grad = QLinearGradient(0.0, 0.0, w, h)
            if self._hover:
                grad.setColorAt(0.0, QColor(148, 246, 255))
                grad.setColorAt(1.0, QColor(78, 152, 255))
            else:
                grad.setColorAt(0.0, QColor(*CORE_WHITE))
                grad.setColorAt(0.45, QColor(*PRISM_CYAN))
                grad.setColorAt(1.0, QColor(*PRISM_BLUE))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(grad)
            p.drawEllipse(center, r, r)

            alpha = int((1.0 - self._morph * 2.0) * 255)
            ly = -math.sin(self._send_pulse * math.pi) * 3.8
            pen = QPen(QColor(6, 10, 18, alpha), 1.9)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawLine(QPointF(cx, cy + 4.4 + ly), QPointF(cx, cy - 4.2 + ly))
            p.drawLine(QPointF(cx - 3.8, cy - 0.5 + ly), QPointF(cx, cy - 4.4 + ly))
            p.drawLine(QPointF(cx + 3.8, cy - 0.5 + ly), QPointF(cx, cy - 4.4 + ly))
        else:
            p.setPen(QPen(QColor(255, 120, 124, 130), 1.0))
            p.setBrush(QColor(255, 90, 95, 225 if self._hover else 185))
            p.drawEllipse(center, r, r)

            alpha = int(((self._morph - 0.5) * 2.0) * 255)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(24, 10, 12, alpha))
            sq = 8.0
            p.drawRoundedRect(QRectF(cx - sq / 2.0, cy - sq / 2.0, sq, sq), 2.2, 2.2)


class DynamicNotch(QWidget):
    """Optical Prismatic Dynamic Island Poni with drag-and-drop file attachment."""

    prompt_submitted = Signal(str)
    stop_requested = Signal()
    notch_monitor_changed = Signal(int)
    watcher_toggled = Signal(bool)
    clipboard_toggled = Signal(bool)
    focus_guard_toggled = Signal(bool)
    proactive_toggled = Signal(bool)
    test_proactive_requested = Signal()
    autostart_toggled = Signal(bool)
    files_dropped = Signal(list)       # list[str]
    file_removed = Signal(str)         # path
    hovered = Signal()
    open_memory_requested = Signal()
    open_soul_requested = Signal()
    open_audit_requested = Signal()
    open_settings_requested = Signal()
    open_history_requested = Signal()
    restart_requested = Signal()
    quit_requested = Signal()
    geometry_updated = Signal(int, int)

    COLLAPSED_IDLE_SIZE = QSize(96, 30)
    COLLAPSED_WORK_SIZE = QSize(122, 30)
    EXPANDED_SIZE = QSize(440, 46)
    AUTO_COLLAPSE_MS = 450

    def __init__(
        self,
        *,
        host_monitor_index: int = 1,
        watcher_enabled: bool = True,
        clipboard_enabled: bool = True,
        focus_guard_enabled: bool = True,
        proactive_enabled: bool = True,
        autostart_enabled: bool = False,
        monitors_provider: Callable[[], list[MonitorInfo]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._monitors_provider = monitors_provider or (lambda: list_monitors(include_virtual=True))
        self._host_monitor_index = host_monitor_index
        self._watcher_enabled = bool(watcher_enabled)
        self._clipboard_enabled = bool(clipboard_enabled)
        self._focus_guard_enabled = bool(focus_guard_enabled)
        self._proactive_enabled = bool(proactive_enabled)
        self._autostart_enabled = bool(autostart_enabled)
        self._state = "idle"
        self._expanded = False
        self._busy = False
        self._capture_excluded = False
        self._menu_open = False
        self._attached_files: list[str] = []

        self.setWindowTitle("MerlinDesk Poni")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAcceptDrops(True)

        self._build_ui()
        self._set_row_mode(expanded=False)

        self._size_anim = QPropertyAnimation(self, b"size", self)
        self._size_anim.setDuration(240)
        self._size_anim.setEasingCurve(QEasingCurve.Type.OutExpo)
        self._size_anim.valueChanged.connect(self._recenter_on_host_monitor)

        self._collapse_timer = QTimer(self)
        self._collapse_timer.setSingleShot(True)
        self._collapse_timer.setInterval(self.AUTO_COLLAPSE_MS)
        self._collapse_timer.timeout.connect(self._maybe_auto_collapse)

        self._error_reset_timer = QTimer(self)
        self._error_reset_timer.setSingleShot(True)
        self._error_reset_timer.timeout.connect(lambda: self.set_state("idle"))

        self.resize(self.COLLAPSED_IDLE_SIZE)
        self._recenter_on_host_monitor()

    @property
    def host_monitor_index(self) -> int:
        return self._host_monitor_index

    @property
    def capture_excluded(self) -> bool:
        return self._capture_excluded

    @property
    def state(self) -> str:
        return self._state

    @property
    def expanded(self) -> bool:
        return self._expanded

    @property
    def attached_files(self) -> list[str]:
        return list(self._attached_files)

    def _build_ui(self) -> None:
        self._outer = QHBoxLayout(self)
        self._outer.setContentsMargins(18, 2, 18, 4)
        self._outer.setSpacing(10)

        self.orb = _OpticalPrismaticOrb(28, self)
        self.equalizer = _MicroEqualizer(self)
        self.equalizer.setVisible(False)

        self.input_box = QLineEdit()
        self.input_box.setFont(make_ui_font(13.5, QFont.Weight.Normal))
        self.input_box.setPlaceholderText("Tanya Merlin...")
        self.input_box.setFrame(False)
        self.input_box.setStyleSheet(
            """
            QLineEdit {
                background: transparent;
                color: #f4f6fb;
                border: none;
                padding: 2px 2px;
                selection-background-color: rgba(43, 127, 255, 0.55);
            }
            """
        )
        self.input_box.returnPressed.connect(self._on_action_btn)

        self.file_chip = QWidget(self)
        self.file_chip.setVisible(False)
        chip_lay = QHBoxLayout(self.file_chip)
        chip_lay.setContentsMargins(6, 1, 4, 1)
        chip_lay.setSpacing(4)
        self.file_chip.setStyleSheet(
            "QWidget { background: rgba(108,240,255,0.12); border: 1px solid rgba(108,240,255,0.32); border-radius: 9px; }"
        )
        self._file_chip_label = QLabel("")
        self._file_chip_label.setFont(make_ui_font(11, QFont.Weight.Medium))
        self._file_chip_label.setStyleSheet("color: #ccf8ff; border: none; background: transparent;")
        self._file_chip_clear = QPushButton("×")
        self._file_chip_clear.setFixedSize(15, 15)
        self._file_chip_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self._file_chip_clear.setStyleSheet(
            "QPushButton { color: #8adbe8; border: none; background: transparent; font-size: 12px; }"
            "QPushButton:hover { color: white; }"
        )
        self._file_chip_clear.clicked.connect(self.clear_attached_files)
        chip_lay.addWidget(self._file_chip_label)
        chip_lay.addWidget(self._file_chip_clear)

        self.action_btn = _ActionIconButton(28, self)
        self.action_btn.clicked.connect(self._on_action_btn)

        self._outer.addWidget(self.orb, 0, Qt.AlignmentFlag.AlignCenter)
        self._outer.addWidget(self.equalizer, 0, Qt.AlignmentFlag.AlignCenter)
        self._outer.addWidget(self.input_box, 1)
        self._outer.addWidget(self.file_chip, 0, Qt.AlignmentFlag.AlignCenter)
        self._outer.addWidget(self.action_btn, 0, Qt.AlignmentFlag.AlignCenter)

    def _set_row_mode(self, *, expanded: bool) -> None:
        if expanded:
            self._outer.setContentsMargins(18, 4, 16, 6)
            self._outer.setSpacing(9)
            self.input_box.setVisible(True)
            self.action_btn.setVisible(True)
            self.file_chip.setVisible(bool(self._attached_files))
            self.equalizer.setVisible(self._busy)
        else:
            self._outer.setContentsMargins(16, 2, 16, 4)
            self._outer.setSpacing(8)
            self.input_box.setVisible(False)
            self.action_btn.setVisible(False)
            self.file_chip.setVisible(False)
            if self._busy:
                self.equalizer.start()
            else:
                self.equalizer.stop()

    def set_attached_files(self, paths: list[str]) -> None:
        self._attached_files = list(paths)
        if not paths:
            self.file_chip.setVisible(False)
            self.input_box.setPlaceholderText("Tanya Merlin...")
        elif len(paths) == 1:
            name = Path(paths[0]).name
            short = name if len(name) <= 14 else name[:11] + "..."
            self._file_chip_label.setText(short)
            self.file_chip.setToolTip(paths[0])
            self.file_chip.setVisible(self._expanded)
            self.input_box.setPlaceholderText("Instruksi file ini...")
        else:
            self._file_chip_label.setText(f"{len(paths)} file")
            self.file_chip.setToolTip("\n".join(paths))
            self.file_chip.setVisible(self._expanded)
            self.input_box.setPlaceholderText("Instruksi file...")

    def clear_attached_files(self) -> None:
        old = list(self._attached_files)
        self.set_attached_files([])
        for path in old:
            self.file_removed.emit(path)

    def set_timer_progress(self, progress: float | None) -> None:
        self.orb.set_timer_progress(progress)

    def apply_capture_exclusion(self) -> bool:
        ok = set_window_display_affinity(int(self.winId()), WDA_EXCLUDEFROMCAPTURE)
        self._capture_excluded = ok
        return ok

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.apply_capture_exclusion()
        self._recenter_on_host_monitor()

    def _get_host_monitor(self) -> MonitorInfo | None:
        monitors = self._monitors_provider()
        physical = [m for m in monitors if not m.is_virtual]
        for m in physical:
            if m.index == self._host_monitor_index:
                return m
        return next((m for m in physical if m.is_primary), physical[0] if physical else None)

    def _recenter_on_host_monitor(self) -> None:
        mon = self._get_host_monitor()
        if mon is not None:
            nx, ny = compute_notch_geometry(mon, self.width(), self.height())
            self.move(nx, ny)
        self.geometry_updated.emit(self._host_monitor_index, self.height())

    def move_to_monitor(self, monitor_index: int) -> None:
        self._host_monitor_index = int(monitor_index)
        self._recenter_on_host_monitor()
        self.notch_monitor_changed.emit(self._host_monitor_index)

    def set_watcher_enabled(self, enabled: bool) -> None:
        self._watcher_enabled = bool(enabled)

    def set_clipboard_enabled(self, enabled: bool) -> None:
        self._clipboard_enabled = bool(enabled)

    def set_focus_guard_enabled(self, enabled: bool) -> None:
        self._focus_guard_enabled = bool(enabled)

    def set_proactive_enabled(self, enabled: bool) -> None:
        self._proactive_enabled = bool(enabled)

    def set_autostart_enabled(self, enabled: bool) -> None:
        self._autostart_enabled = bool(enabled)

    def _animate_to(self, target: QSize, *, expanding: bool) -> None:
        self._size_anim.stop()
        self._size_anim.setDuration(240 if expanding else 200)
        self._size_anim.setEasingCurve(
            QEasingCurve.Type.OutExpo if expanding else QEasingCurve.Type.OutCubic
        )
        self._size_anim.setStartValue(self.size())
        self._size_anim.setEndValue(target)
        self._size_anim.start()

    def expand(self) -> None:
        self._collapse_timer.stop()
        if self._expanded:
            self.input_box.setFocus()
            return
        self._expanded = True
        self._set_row_mode(expanded=True)
        if not self._busy and self._state not in {"proactive", "error"}:
            self.set_state("listening")
        self._animate_to(self.EXPANDED_SIZE, expanding=True)
        self.input_box.setFocus()

    def collapse(self) -> None:
        self._collapse_timer.stop()
        if not self._expanded:
            return
        self._expanded = False
        self._set_row_mode(expanded=False)
        target = self.COLLAPSED_WORK_SIZE if self._busy else self.COLLAPSED_IDLE_SIZE
        if not self._busy and self._state == "listening":
            self.set_state("idle")
        self._animate_to(target, expanding=False)

    def _maybe_auto_collapse(self) -> None:
        if self._menu_open or self._busy or self.input_box.text().strip():
            return
        if self.underMouse():
            return
        self.collapse()

    def set_state(self, state: str, *, auto_reset_error_ms: int = 2400) -> None:
        self._state = state if state in NOTCH_STATES else "idle"
        self.orb.set_state(self._state)

        if self._state in {"thinking", "working"}:
            self._error_reset_timer.stop()
            self.equalizer.start()
        elif self._state == "error":
            self.equalizer.stop()
            if auto_reset_error_ms > 0:
                self._error_reset_timer.start(auto_reset_error_ms)
        else:
            self._error_reset_timer.stop()
            if not self._busy:
                self.equalizer.stop()
        self.update()

    def set_busy(self, busy: bool, *, active_tasks: int = 0) -> None:
        self._busy = bool(busy)
        self.input_box.setEnabled(not busy)
        self.action_btn.set_busy(busy)
        self._set_row_mode(expanded=self._expanded)
        if busy:
            self._collapse_timer.stop()
            self.set_state("working")
            if not self._expanded:
                self._animate_to(self.COLLAPSED_WORK_SIZE, expanding=True)
        else:
            if not self._expanded:
                self._animate_to(self.COLLAPSED_IDLE_SIZE, expanding=False)
            if self._state != "error":
                self.set_state("listening" if self._expanded else "idle")
            if self._expanded and not self.underMouse() and not self.input_box.text().strip():
                self._collapse_timer.start(self.AUTO_COLLAPSE_MS)

    def set_active_task_count(self, count: int) -> None:
        if self._busy and count > 0:
            self.equalizer.start()

    # ------------------------------------------------------------------
    # Painting: crisp obsidian glass (#08070A) + soft optical inner bleed
    # ------------------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform,
            True,
        )
        w = float(self.width())
        h = float(self.height())
        ear = 10.0
        r = 18.0 if self._expanded else 13.0

        path = QPainterPath()
        path.moveTo(0.0, 0.0)
        path.quadTo(ear, 0.0, ear, ear)
        path.lineTo(ear, h - r - 0.5)
        path.quadTo(ear, h - 0.5, ear + r, h - 0.5)
        path.lineTo(w - ear - r, h - 0.5)
        path.quadTo(w - ear, h - 0.5, w - ear, h - r - 0.5)
        path.lineTo(w - ear, ear)
        path.quadTo(w - ear, 0.0, w, 0.0)
        path.closeSubpath()

        p.fillPath(path, QColor(*SURFACE_RGBA))

        # Subtle prismatic ambient bleed from the Orb inside the dark glass
        p.save()
        p.setClipPath(path)
        oc = self.orb.geometry().center()
        bleed_r = 46.0 if not self._expanded else 68.0
        cr, cg, cb = self.orb.current_rgb
        bleed = QRadialGradient(QPointF(float(oc.x()), float(oc.y()) + 5.0), bleed_r)
        bleed.setColorAt(0.0, QColor(cr, cg, cb, 44 if self._busy else 26))
        bleed.setColorAt(0.6, QColor(cr, cg, cb, 10))
        bleed.setColorAt(1.0, QColor(cr, cg, cb, 0))
        p.fillRect(QRectF(0.0, 0.0, w, h), bleed)
        p.restore()

        rim_col = QColor(255, 90, 95, 110) if self._state == "error" else QColor(*RIM_SUBTLE)
        p.setPen(QPen(rim_col, 1.0))
        p.drawPath(path)

    # ------------------------------------------------------------------
    # Drag-and-Drop files onto Poni
    # ------------------------------------------------------------------
    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            self.orb.set_drag_highlight(True)
            self.expand()
            return
        event.ignore()

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        event.ignore()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:  # noqa: N802
        self.orb.set_drag_highlight(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        self.orb.set_drag_highlight(False)
        paths = extract_local_paths_from_urls(event.mimeData().urls())
        if paths:
            merged = list(dict.fromkeys(self._attached_files + paths))
            self.set_attached_files(merged)
            self.files_dropped.emit(merged)
            event.acceptProposedAction()
            return
        event.ignore()

    # ------------------------------------------------------------------
    # Hover / Click / Context Menu
    # ------------------------------------------------------------------
    def enterEvent(self, event) -> None:  # noqa: N802
        self._collapse_timer.stop()
        if not self._expanded:
            self.expand()
        self.hovered.emit()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        if self._expanded and not self._menu_open and not self._busy and not self.input_box.text().strip():
            self._collapse_timer.start(self.AUTO_COLLAPSE_MS)
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            if not self._expanded:
                self.expand()
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton:
            self._show_context_menu(event.globalPosition().toPoint())
            event.accept()
            return
        super().mousePressEvent(event)

    def _on_action_btn(self) -> None:
        if self._busy:
            self.stop_requested.emit()
            return
        text = self.input_box.text().strip()
        if not text:
            return
        self.action_btn.trigger_send_animation()
        self.input_box.clear()
        self.prompt_submitted.emit(text)

    def _show_context_menu(self, global_pos) -> None:
        self._menu_open = True
        self._collapse_timer.stop()

        menu = QMenu(self)
        menu.setFont(make_ui_font(12.5, QFont.Weight.Normal))
        menu.setStyleSheet(
            """
            QMenu {
                background-color: #0d0c10;
                color: #f4f6fb;
                border: 1px solid rgba(255, 255, 255, 0.10);
                border-radius: 12px;
                padding: 5px;
            }
            QMenu::item { padding: 7px 20px 7px 14px; border-radius: 7px; }
            QMenu::item:selected { background-color: rgba(43, 127, 255, 0.34); color: #ffffff; }
            QMenu::separator { height: 1px; background: rgba(255, 255, 255, 0.08); margin: 4px 8px; }
            """
        )

        mon_menu = menu.addMenu("Pindah Poni ke")
        grp = QActionGroup(menu)
        grp.setExclusive(True)
        for m in self._monitors_provider():
            if m.is_virtual:
                continue
            tag = "Primary" if m.is_primary else "Secondary"
            act = QAction(f"Monitor {m.index} ({tag} {m.width}x{m.height})", menu)
            act.setCheckable(True)
            act.setChecked(self._host_monitor_index == m.index)
            act.triggered.connect(lambda checked=False, idx=m.index: self.move_to_monitor(idx))
            grp.addAction(act)
            mon_menu.addAction(act)

        watcher_act = QAction("Activity Watcher", menu)
        watcher_act.setCheckable(True)
        watcher_act.setChecked(self._watcher_enabled)
        watcher_act.toggled.connect(self._on_watcher_toggle)
        menu.addAction(watcher_act)

        clip_act = QAction("Clipboard Watcher", menu)
        clip_act.setCheckable(True)
        clip_act.setChecked(self._clipboard_enabled)
        clip_act.toggled.connect(self._on_clipboard_toggle)
        menu.addAction(clip_act)

        focus_act = QAction("Focus Guard", menu)
        focus_act.setCheckable(True)
        focus_act.setChecked(self._focus_guard_enabled)
        focus_act.toggled.connect(self._on_focus_guard_toggle)
        menu.addAction(focus_act)

        proact_act = QAction("Proactive Companion", menu)
        proact_act.setCheckable(True)
        proact_act.setChecked(self._proactive_enabled)
        proact_act.toggled.connect(self._on_proactive_toggle)
        menu.addAction(proact_act)

        test_proact = menu.addAction("Tes Sapaan Proaktif Sekarang")
        test_proact.triggered.connect(self.test_proactive_requested.emit)

        autostart_act = QAction("Auto-Start Windows", menu)
        autostart_act.setCheckable(True)
        autostart_act.setChecked(self._autostart_enabled)
        autostart_act.toggled.connect(self._on_autostart_toggle)
        menu.addAction(autostart_act)

        mem_act = menu.addAction("Buka MEMORY.md")
        mem_act.triggered.connect(self.open_memory_requested.emit)

        soul_act = menu.addAction("Buka SOUL.md")
        soul_act.triggered.connect(self.open_soul_requested.emit)

        audit_act = menu.addAction("Audit Trail")
        audit_act.triggered.connect(self.open_audit_requested.emit)

        settings_act = menu.addAction("Pengaturan...")
        settings_act.triggered.connect(self.open_settings_requested.emit)

        hist_act = menu.addAction("Buka Log / History")
        hist_act.triggered.connect(self.open_history_requested.emit)

        menu.addSeparator()
        restart_act = menu.addAction("Restart MerlinDesk  (Ctrl+Alt+R)")
        restart_act.triggered.connect(self.restart_requested.emit)

        quit_act = menu.addAction("Keluar")
        quit_act.triggered.connect(self.quit_requested.emit)

        try:
            menu.exec(global_pos)
        finally:
            self._menu_open = False
            if self._expanded and not self.underMouse() and not self._busy and not self.input_box.text().strip():
                self._collapse_timer.start(self.AUTO_COLLAPSE_MS)

    def _on_watcher_toggle(self, checked: bool) -> None:
        self._watcher_enabled = bool(checked)
        self.watcher_toggled.emit(bool(checked))

    def _on_clipboard_toggle(self, checked: bool) -> None:
        self._clipboard_enabled = bool(checked)
        self.clipboard_toggled.emit(bool(checked))

    def _on_focus_guard_toggle(self, checked: bool) -> None:
        self._focus_guard_enabled = bool(checked)
        self.focus_guard_toggled.emit(bool(checked))

    def _on_proactive_toggle(self, checked: bool) -> None:
        self._proactive_enabled = bool(checked)
        self.proactive_toggled.emit(bool(checked))

    def _on_autostart_toggle(self, checked: bool) -> None:
        self._autostart_enabled = bool(checked)
        self.autostart_toggled.emit(bool(checked))
