"""Floating Speech Bubble — Raycast / Apple Dynamic Island floating rounded card.

No top pointer triangle: clean 18px rounded obsidian glass (#0D0C10, alpha 238),
1px inner rim rgba(255,255,255,0.09), soft ambient shadow, and pure vector agent dots.
"""

from __future__ import annotations

import html
import re
from typing import Callable

from PySide6.QtCore import (
    QEasingCurve,
    QParallelAnimationGroup,
    QPoint,
    QPropertyAnimation,
    QRectF,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.actions.desktop import ActionPreview
from src.ui.floating_orb import WDA_EXCLUDEFROMCAPTURE, set_window_display_affinity
from src.ui.notch_ui import make_ui_font
from src.vision.screen import MonitorInfo, list_monitors


_CODE_SPAN_RE = re.compile(r"`([^`\n]+)`")
_BOLD_RE = re.compile(r"\*\*([^*\n]+?)\*\*")
_ITALIC_STAR_RE = re.compile(r"(?<!\*)\*([^*\n]+?)\*(?!\*)")
# Match _italic_ only at non-word boundaries so snake_case (my_var_name) is untouched!
_ITALIC_UNDER_RE = re.compile(r"(?<![A-Za-z0-9_])_([^_\n]+?)_(?![A-Za-z0-9_])")
_BULLET_LINE_RE = re.compile(r"^\s*[-*]\s+(.+)$")


def strip_markdown_markup(text: str) -> str:
    """Strip light Markdown tokens for accurate shrink-to-fit width measurement."""
    out_lines: list[str] = []
    for raw_line in (text or "").splitlines():
        m = _BULLET_LINE_RE.match(raw_line)
        line = f"• {m.group(1)}" if m else raw_line
        line = _CODE_SPAN_RE.sub(r"\1", line)
        line = _BOLD_RE.sub(r"\1", line)
        line = _ITALIC_STAR_RE.sub(r"\1", line)
        line = _ITALIC_UNDER_RE.sub(r"\1", line)
        out_lines.append(line)
    return "\n".join(out_lines)


def format_bubble_text(text: str) -> str:
    """Safely render lightweight Markdown inside QLabel RichText (escapes HTML first)."""
    lines: list[str] = []
    code_placeholders: list[str] = []

    def _stash_code(match: re.Match[str]) -> str:
        inner = match.group(1)
        idx = len(code_placeholders)
        code_placeholders.append(
            '<span style="background:rgba(255,255,255,0.08); padding:1px 4px; '
            'border-radius:4px; font-family:Consolas,monospace; font-size:12.5px;">'
            f"{inner}</span>"
        )
        return f"\x00CODE{idx}\x00"

    for raw_line in (text or "").splitlines():
        escaped = html.escape(raw_line)
        # 1. Bullet list prefix: `- item` or `* item` -> `• item`
        bm = _BULLET_LINE_RE.match(escaped)
        if bm:
            escaped = f"• {bm.group(1)}"
        # 2. Protect inline `code` spans before bold/italic regex runs
        escaped = _CODE_SPAN_RE.sub(_stash_code, escaped)
        # 3. Bold (**text**) then italic (*text* / _text_ safe for snake_case)
        escaped = _BOLD_RE.sub(r"<b>\1</b>", escaped)
        escaped = _ITALIC_STAR_RE.sub(r"<i>\1</i>", escaped)
        escaped = _ITALIC_UNDER_RE.sub(r"<i>\1</i>", escaped)
        # 4. Restore inline code spans
        for idx, snippet in enumerate(code_placeholders):
            token = f"\x00CODE{idx}\x00"
            if token in escaped:
                escaped = escaped.replace(token, snippet)
        lines.append(escaped)

    body = "<br>".join(lines)
    return f"<div style='line-height:1.42;'>{body}</div>"


def compute_bubble_card_width(
    text: str,
    font: QFont,
    *,
    min_width: int = 160,
    max_width: int = 460,
    h_pad: int = 18,
    min_content_width: int = 0,
) -> int:
    """Compute shrink-to-fit visible card width hugging text length within [min_width, max_width]."""
    fm = QFontMetrics(font)
    lines = (text or "").splitlines() or [""]
    longest_px = max((fm.horizontalAdvance(line) for line in lines), default=0)
    # Small safety slack so rich-text wrapper never clips the final glyph or wraps prematurely
    text_needed = longest_px + 14
    content_needed = max(text_needed, int(min_content_width))
    raw_width = content_needed + h_pad * 2
    return min(max(int(raw_width), int(min_width)), int(max_width))


def compute_bubble_geometry(
    monitor: MonitorInfo,
    notch_height: int,
    bubble_width: int,
    bubble_height: int,
    *,
    gap: int = 10,
    margin: int = 12,
) -> tuple[int, int]:
    """Compute top-left (x, y) centered below the notch, clamped inside monitor (supports negative Y)."""
    x = monitor.left + (monitor.width - bubble_width) // 2
    y = monitor.top + notch_height + gap
    min_x = monitor.left + margin
    max_x = max(min_x, monitor.right - bubble_width - margin)
    min_y = monitor.top + margin
    max_y = max(min_y, monitor.bottom - bubble_height - margin)
    return min(max(x, min_x), max_x), min(max(y, min_y), max_y)


class _AgentDot(QWidget):
    """Minimal vector dot / check / cross indicator for sub-agent state."""

    def __init__(self, agent_name: str, state: str = "running", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.agent_name = agent_name
        self.state = state
        self.setToolTip(f"{agent_name}: {state}")
        self.setFixedSize(16, 16)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        cx, cy = self.width() / 2.0, self.height() / 2.0

        if self.state == "done":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(116, 204, 132, 38))
            p.drawEllipse(QRectF(1.0, 1.0, 14.0, 14.0))
            pen = QPen(QColor(134, 218, 148), 1.6)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.drawLine(4.5, 8.2, 7.0, 10.6)
            p.drawLine(7.0, 10.6, 11.4, 5.6)
        elif self.state == "error":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 90, 95, 42))
            p.drawEllipse(QRectF(1.0, 1.0, 14.0, 14.0))
            pen = QPen(QColor(255, 118, 122), 1.6)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawLine(5.4, 5.4, 10.6, 10.6)
            p.drawLine(10.6, 5.4, 5.4, 10.6)
        elif self.state == "cancelled":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(180, 170, 162, 160))
            p.drawEllipse(QRectF(5.0, 5.0, 6.0, 6.0))
        else:
            # Running warm orange dot
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 154, 68, 55))
            p.drawEllipse(QRectF(1.0, 1.0, 14.0, 14.0))
            p.setBrush(QColor(255, 176, 92))
            p.drawEllipse(QRectF(4.6, 4.6, 6.8, 6.8))


class SpeechBubble(QWidget):
    """Floating rounded obsidian glass card directly beneath the Poni (no pointer triangle)."""

    confirmation_resolved = Signal(bool)
    proactive_accepted = Signal()
    proactive_dismissed = Signal()
    quick_action_clicked = Signal(str)

    SHADOW_PAD = 10
    MIN_CARD_W = 160
    MAX_CARD_W = 460
    H_PAD = 18
    AUTO_HIDE_MS = 8000

    def __init__(
        self,
        *,
        monitors_provider: Callable[[], list[MonitorInfo]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._monitors_provider = monitors_provider or (lambda: list_monitors(include_virtual=True))
        self._capture_excluded = False
        self._target_monitor_index = 1
        self._notch_height = 30
        self._waiting_confirm = False
        self._proactive_offer = False
        self._hovering = False
        self._is_error = False
        self._raw_message = ""
        self._card_width = self.MIN_CARD_W
        self._agent_states: dict[int, tuple[str, str, str]] = {}

        self.setWindowTitle("MerlinDesk Bubble")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFixedWidth(self.MIN_CARD_W + self.SHADOW_PAD * 2)

        self._build_ui()

        self._enter_pos_anim = QPropertyAnimation(self, b"pos", self)
        self._enter_pos_anim.setDuration(220)
        self._enter_pos_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._enter_op_anim = QPropertyAnimation(self, b"windowOpacity", self)
        self._enter_op_anim.setDuration(200)
        self._enter_op_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._enter_group = QParallelAnimationGroup(self)
        self._enter_group.addAnimation(self._enter_pos_anim)
        self._enter_group.addAnimation(self._enter_op_anim)

        # Smooth resize/re-center when transitioning from short ack -> longer summary
        self._morph_anim = QPropertyAnimation(self, b"geometry", self)
        self._morph_anim.setDuration(190)
        self._morph_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        self._fade_anim = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade_anim.setDuration(280)
        self._fade_anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self._fade_anim.finished.connect(self._on_fade_finished)

        self._auto_hide_timer = QTimer(self)
        self._auto_hide_timer.setSingleShot(True)
        self._auto_hide_timer.setInterval(self.AUTO_HIDE_MS)
        self._auto_hide_timer.timeout.connect(self._maybe_fade_out)

    @property
    def capture_excluded(self) -> bool:
        return self._capture_excluded

    def _build_ui(self) -> None:
        pad = self.SHADOW_PAD
        root = QVBoxLayout(self)
        root.setContentsMargins(pad + 18, pad + 11, pad + 26, pad + 11)
        root.setSpacing(6)

        # Clean message body (13.5px, relaxed line-height 1.45, tight vertical hug)
        self.message_label = QLabel("")
        self.message_label.setFont(make_ui_font(13.5, QFont.Weight.Normal))
        self.message_label.setWordWrap(True)
        self.message_label.setTextFormat(Qt.TextFormat.RichText)
        self.message_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.message_label.setStyleSheet("color: #f4efe9; background: transparent;")
        root.addWidget(self.message_label)

        # Minimal vector agent dots strip (hidden when empty — zero wasted height)
        self.agents_row = QHBoxLayout()
        self.agents_row.setContentsMargins(0, 0, 0, 0)
        self.agents_row.setSpacing(5)
        self.agents_container = QWidget()
        self.agents_container.setStyleSheet("background: transparent;")
        self.agents_container.setLayout(self.agents_row)
        self.agents_container.setVisible(False)
        root.addWidget(self.agents_container)

        # Subtle floating close button tucked into top-right corner (adds zero row height)
        self._close_btn = QPushButton("×", self)
        self._close_btn.setFixedSize(18, 18)
        self._close_btn.setFont(make_ui_font(13, QFont.Weight.Normal))
        self._close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._close_btn.setStyleSheet(
            "QPushButton { color: #7e7670; background: transparent; border: none; border-radius: 5px; }"
            "QPushButton:hover { color: #f4efe9; background: rgba(255,255,255,0.08); }"
        )
        self._close_btn.clicked.connect(self.dismiss)

        # Inline confirmation card (clean obsidian-amber surface)
        self.confirm_card = QFrame()
        self.confirm_card.setVisible(False)
        self.confirm_card.setStyleSheet(
            """
            QFrame {
                background-color: rgba(34, 22, 16, 228);
                border: 1px solid rgba(255, 154, 68, 0.36);
                border-radius: 12px;
            }
            """
        )
        c_layout = QVBoxLayout(self.confirm_card)
        c_layout.setContentsMargins(12, 10, 12, 10)
        c_layout.setSpacing(8)

        self.confirm_text = QLabel("")
        self.confirm_text.setFont(make_ui_font(12, QFont.Weight.Normal))
        self.confirm_text.setWordWrap(True)
        self.confirm_text.setStyleSheet("color: #f5e6d8; border: none; background: transparent;")

        self.confirm_preview = QLabel()
        self.confirm_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.confirm_preview.setVisible(False)
        self.confirm_preview.setStyleSheet(
            "border: 1px solid rgba(255, 255, 255, 0.10); border-radius: 8px; background: #08070a;"
        )

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.allow_btn = QPushButton("Izinkan")
        self.allow_btn.setFont(make_ui_font(12, QFont.Weight.DemiBold))
        self.allow_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.allow_btn.setStyleSheet(
            """
            QPushButton {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 #ff5a1f, stop:0.6 #ff9a44, stop:1 #ffd08a);
                color: #140f0a;
                border: none;
                border-radius: 8px;
                padding: 7px 14px;
            }
            QPushButton:hover { background: #ffd08a; }
            """
        )
        self.allow_btn.clicked.connect(lambda: self._emit_confirm(True))

        self.deny_btn = QPushButton("Tolak")
        self.deny_btn.setFont(make_ui_font(12, QFont.Weight.Medium))
        self.deny_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.deny_btn.setStyleSheet(
            """
            QPushButton {
                background: rgba(255, 90, 95, 0.14);
                color: #ffb3b5;
                border: 1px solid rgba(255, 90, 95, 0.42);
                border-radius: 8px;
                padding: 7px 14px;
            }
            QPushButton:hover { background: #ff5a5f; color: #1a0c0d; }
            """
        )
        self.deny_btn.clicked.connect(lambda: self._emit_confirm(False))

        btn_row.addWidget(self.allow_btn, 1)
        btn_row.addWidget(self.deny_btn, 1)

        c_layout.addWidget(self.confirm_text)
        c_layout.addWidget(self.confirm_preview)
        c_layout.addLayout(btn_row)
        root.addWidget(self.confirm_card)

        # Compact proactive clipboard-error offer strip (shown only on hover)
        self.proactive_bar = QWidget()
        self.proactive_bar.setVisible(False)
        self.proactive_bar.setStyleSheet("background: transparent;")
        p_row = QHBoxLayout(self.proactive_bar)
        p_row.setContentsMargins(0, 2, 0, 0)
        p_row.setSpacing(6)
        self.explain_btn = QPushButton("Jelaskan")
        self.explain_btn.setFont(make_ui_font(11.5, QFont.Weight.DemiBold))
        self.explain_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.explain_btn.setStyleSheet(
            "QPushButton { background: rgba(108,240,255,0.20); color: #ccf8ff; "
            "border: 1px solid rgba(108,240,255,0.52); border-radius: 7px; padding: 4px 12px; }"
            "QPushButton:hover { background: rgba(108,240,255,0.34); color: white; }"
        )
        self.explain_btn.clicked.connect(self._on_proactive_accept)
        self.ignore_btn = QPushButton("Abaikan")
        self.ignore_btn.setFont(make_ui_font(11.5, QFont.Weight.Normal))
        self.ignore_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ignore_btn.setStyleSheet(
            "QPushButton { background: transparent; color: #9aa2b2; "
            "border: 1px solid rgba(255,255,255,0.14); border-radius: 7px; padding: 4px 10px; }"
            "QPushButton:hover { color: white; }"
        )
        self.ignore_btn.clicked.connect(self._on_proactive_dismiss)
        p_row.addWidget(self.explain_btn)
        p_row.addWidget(self.ignore_btn)
        p_row.addStretch(1)
        root.addWidget(self.proactive_bar)

        # Reusable compact action buttons bar (Rewrite: Salin/Ganti, Reminder: Selesai/Tunda, Worklog: Simpan .md)
        self.quick_actions_row = QHBoxLayout()
        self.quick_actions_row.setContentsMargins(0, 2, 0, 0)
        self.quick_actions_row.setSpacing(6)
        self.quick_actions_bar = QWidget()
        self.quick_actions_bar.setVisible(False)
        self.quick_actions_bar.setStyleSheet("background: transparent;")
        self.quick_actions_bar.setLayout(self.quick_actions_row)
        root.addWidget(self.quick_actions_bar)

    def _set_rich_message(self, text: str) -> None:
        self._raw_message = text or ""
        self.message_label.setText(format_bubble_text(self._raw_message))

    def _compute_needed_card_width(self) -> int:
        # Minimum width for active agent dots strip (if any)
        dots_w = len(self._agent_states) * 21 if self._agent_states else 0

        confirm_min = 0
        if self._waiting_confirm:
            confirm_min = 384 if self.confirm_preview.isVisible() else 280

        return compute_bubble_card_width(
            strip_markdown_markup(self._raw_message),
            self.message_label.font(),
            min_width=self.MIN_CARD_W,
            max_width=self.MAX_CARD_W,
            h_pad=self.H_PAD + 6,
            min_content_width=max(dots_w, confirm_min),
        )

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        pad = self.SHADOW_PAD
        self._close_btn.move(self.width() - pad - 24, pad + 6)

    def _compute_target_geometry(self, monitor_index: int, notch_height: int):
        from PySide6.QtCore import QRect

        self._target_monitor_index = monitor_index
        self._notch_height = notch_height

        card_w = self._compute_needed_card_width()
        self._card_width = card_w
        total_w = card_w + self.SHADOW_PAD * 2
        self.setFixedWidth(total_w)
        # Force layout to recalculate height for the exact wrapped width
        inner_w = max(80, card_w - 44)
        self.message_label.setFixedWidth(inner_w)
        self.layout().activate()
        target_h = max(self.minimumSizeHint().height(), self.sizeHint().height())

        mon = self._get_monitor(monitor_index)
        if mon is not None:
            bx, by = compute_bubble_geometry(
                mon, notch_height, total_w, target_h, gap=max(0, 10 - self.SHADOW_PAD)
            )
            return QRect(bx, by, total_w, target_h)
        return QRect(self.x(), self.y(), total_w, target_h)

    def apply_capture_exclusion(self) -> bool:
        ok = set_window_display_affinity(int(self.winId()), WDA_EXCLUDEFROMCAPTURE)
        self._capture_excluded = ok
        return ok

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.apply_capture_exclusion()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovering = True
        self._auto_hide_timer.stop()
        if self._fade_anim.state() == QPropertyAnimation.State.Running:
            self._fade_anim.stop()
            self.setWindowOpacity(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovering = False
        if self.isVisible() and not self._waiting_confirm and self._is_all_done():
            self._auto_hide_timer.start(self.AUTO_HIDE_MS)
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform,
            True,
        )
        pad = float(self.SHADOW_PAD)
        rect = QRectF(pad + 0.5, pad + 0.5, self.width() - pad * 2.0 - 1.0, self.height() - pad * 2.0 - 1.0)
        radius = 18.0

        # Soft layered warm-dark ambient shadow
        for i in range(4, 0, -1):
            spread = float(i * 2)
            s_rect = rect.adjusted(-spread * 0.65, spread * 0.2, spread * 0.65, spread * 0.85)
            alpha = 18 - i * 3
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(8, 5, 4, max(4, alpha)))
            p.drawRoundedRect(s_rect, radius + spread * 0.4, radius + spread * 0.4)

        # Card body (#0D0C10, alpha 238)
        card_path = QPainterPath()
        card_path.addRoundedRect(rect, radius, radius)
        p.fillPath(card_path, QColor(13, 12, 16, 238))

        # Subtle crisp 1px inner hairline rim
        rim = QColor(255, 90, 95, 115) if self._is_error else QColor(255, 255, 255, 23)
        p.setPen(QPen(rim, 1.0))
        p.drawPath(card_path)

    def _get_monitor(self, index: int) -> MonitorInfo | None:
        monitors = self._monitors_provider()
        physical = [m for m in monitors if not m.is_virtual]
        for m in physical:
            if m.index == index:
                return m
        return next((m for m in physical if m.is_primary), physical[0] if physical else None)

    def _target_pos(self, monitor_index: int, notch_height: int) -> tuple[int, int]:
        rect = self._compute_target_geometry(monitor_index, notch_height)
        return rect.x(), rect.y()

    def reposition(self, monitor_index: int, notch_height: int) -> None:
        rect = self._compute_target_geometry(monitor_index, notch_height)
        self.setGeometry(rect)

    def _present(
        self,
        *,
        auto_hide: bool = False,
        animate_slide: bool = False,
        auto_hide_ms: int | None = None,
    ) -> None:
        self._auto_hide_timer.stop()
        if self._fade_anim.state() == QPropertyAnimation.State.Running:
            self._fade_anim.stop()

        was_hidden = not self.isVisible()
        old_geom = self.geometry()
        target_geom = self._compute_target_geometry(self._target_monitor_index, self._notch_height)

        if animate_slide and was_hidden:
            self._morph_anim.stop()
            self._enter_group.stop()
            self.setGeometry(target_geom.x(), target_geom.y() - 8, target_geom.width(), target_geom.height())
            self.setWindowOpacity(0.0)
            self.show()
            self.raise_()
            self._enter_pos_anim.setStartValue(QPoint(target_geom.x(), target_geom.y() - 8))
            self._enter_pos_anim.setEndValue(target_geom.topLeft())
            self._enter_op_anim.setStartValue(0.0)
            self._enter_op_anim.setEndValue(1.0)
            self._enter_group.start()
        elif not was_hidden and old_geom != target_geom:
            self._enter_group.stop()
            self.setWindowOpacity(1.0)
            self._morph_anim.stop()
            self.setMinimumWidth(0)
            self.setMaximumWidth(16777215)
            self._morph_anim.setStartValue(old_geom)
            self._morph_anim.setEndValue(target_geom)
            self._morph_anim.start()
        else:
            self.setGeometry(target_geom)
            self.setWindowOpacity(1.0)
            self.show()
            self.raise_()

        if auto_hide and not self._hovering and not self._waiting_confirm:
            self._auto_hide_timer.start(int(auto_hide_ms or self.AUTO_HIDE_MS))

    def _is_all_done(self) -> bool:
        return not any(state == "running" for _, state, _ in self._agent_states.values())

    def _rebuild_agent_dots(self) -> None:
        while self.agents_row.count():
            item = self.agents_row.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

        if not self._agent_states:
            self.agents_container.setVisible(False)
            return

        for idx in sorted(self._agent_states.keys()):
            agent, state, _ = self._agent_states[idx]
            self.agents_row.addWidget(_AgentDot(agent, state, self.agents_container))
        self.agents_container.setVisible(True)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def _clear_quick_actions(self) -> None:
        while self.quick_actions_row.count():
            item = self.quick_actions_row.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self.quick_actions_bar.setVisible(False)

    def show_action_message(
        self,
        text: str,
        actions: list[tuple[str, str, bool]],
        *,
        monitor_index: int,
        notch_height: int,
        auto_hide: bool = False,
        auto_hide_ms: int | None = None,
    ) -> None:
        """Display message with compact 1-click buttons: actions=[(label, key, is_primary)]."""
        cleaned = (text or "").strip()
        if not cleaned:
            return
        self._proactive_offer = False
        self.proactive_bar.setVisible(False)
        self.hide_confirmation()
        self._clear_quick_actions()
        self._is_error = False
        self._set_rich_message(cleaned)

        for label, key, is_primary in actions:
            btn = QPushButton(label)
            btn.setFont(make_ui_font(11.5, QFont.Weight.DemiBold if is_primary else QFont.Weight.Normal))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            if is_primary:
                btn.setStyleSheet(
                    "QPushButton { background: rgba(108,240,255,0.20); color: #ccf8ff; "
                    "border: 1px solid rgba(108,240,255,0.52); border-radius: 7px; padding: 4px 12px; }"
                    "QPushButton:hover { background: rgba(108,240,255,0.34); color: white; }"
                )
            else:
                btn.setStyleSheet(
                    "QPushButton { background: transparent; color: #b2bac9; "
                    "border: 1px solid rgba(255,255,255,0.16); border-radius: 7px; padding: 4px 10px; }"
                    "QPushButton:hover { color: white; }"
                )
            btn.clicked.connect(lambda checked=False, k=key: self._on_quick_action(k))
            self.quick_actions_row.addWidget(btn)
        self.quick_actions_row.addStretch(1)
        self.quick_actions_bar.setVisible(True)

        self._target_monitor_index = monitor_index
        self._notch_height = notch_height
        self.update()
        self._present(auto_hide=auto_hide, animate_slide=True, auto_hide_ms=auto_hide_ms)

    def _on_quick_action(self, key: str) -> None:
        self._clear_quick_actions()
        self.quick_action_clicked.emit(key)

    def show_proactive_offer(self, summary: str, *, monitor_index: int, notch_height: int) -> None:
        cleaned = (summary or "").strip()
        if not cleaned or self._waiting_confirm:
            return
        self._proactive_offer = True
        self._is_error = False
        self._set_rich_message(f"Error di clipboard: {cleaned}")
        self.proactive_bar.setVisible(True)
        self._target_monitor_index = monitor_index
        self._notch_height = notch_height
        self.update()
        self._present(auto_hide=True, animate_slide=True)

    def _on_proactive_accept(self) -> None:
        self._proactive_offer = False
        self.proactive_bar.setVisible(False)
        self.proactive_accepted.emit()

    def _on_proactive_dismiss(self) -> None:
        self._proactive_offer = False
        self.proactive_bar.setVisible(False)
        self.dismiss()
        self.proactive_dismissed.emit()

    def show_progress(self, text: str, *, monitor_index: int, notch_height: int) -> None:
        """Replace the single compact line in-place with a real-time execution step."""
        cleaned = (text or "").strip()
        if not cleaned or self._waiting_confirm:
            return
        self._proactive_offer = False
        self.proactive_bar.setVisible(False)
        self._is_error = False
        self._set_rich_message(cleaned)
        self._target_monitor_index = monitor_index
        self._notch_height = notch_height
        self.update()
        self._present(auto_hide=False, animate_slide=not self.isVisible())

    def show_ack(self, ack_text: str, *, monitor_index: int, notch_height: int) -> None:
        cleaned = (ack_text or "").strip()
        if not cleaned:
            return
        self._proactive_offer = False
        self.proactive_bar.setVisible(False)
        self._agent_states.clear()
        self._rebuild_agent_dots()
        self.hide_confirmation()
        self._is_error = False
        self._set_rich_message(cleaned)
        self._target_monitor_index = monitor_index
        self._notch_height = notch_height
        self.update()
        self._present(auto_hide=False, animate_slide=True)

    def update_agent_status(self, idx: int, agent: str, state: str, note: str) -> None:
        self._agent_states[idx] = (agent, state, note)
        self._rebuild_agent_dots()
        if self.isVisible():
            self.reposition(self._target_monitor_index, self._notch_height)

    def show_final(
        self,
        summary: str,
        *,
        elapsed_sec: float | None = None,
        is_error: bool = False,
        auto_hide_ms: int | None = None,
    ) -> None:
        cleaned = (summary or "").strip()
        if not cleaned:
            return
        self._proactive_offer = False
        self.proactive_bar.setVisible(False)
        self._clear_quick_actions()
        self.hide_confirmation()
        self._is_error = bool(is_error)
        self._set_rich_message(cleaned)
        self.update()
        self._present(auto_hide=True, animate_slide=True, auto_hide_ms=auto_hide_ms)

    def show_confirmation(self, preview: ActionPreview) -> None:
        self._waiting_confirm = True
        self._auto_hide_timer.stop()
        details = preview.summary
        if preview.abs_x is not None and preview.abs_y is not None:
            details += f"\nTarget: {preview.monitor_label} · ({preview.abs_x}, {preview.abs_y})"
        self.confirm_text.setText(details)

        if preview.preview_png:
            pm = QPixmap()
            if pm.loadFromData(preview.preview_png, "PNG"):
                scaled = pm.scaled(
                    360,
                    160,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                self.confirm_preview.setPixmap(scaled)
                self.confirm_preview.setVisible(True)
            else:
                self.confirm_preview.clear()
                self.confirm_preview.setVisible(False)
        else:
            self.confirm_preview.clear()
            self.confirm_preview.setVisible(False)

        self._is_error = False
        self.confirm_card.setVisible(True)
        self.update()
        self._present(auto_hide=False, animate_slide=True)

    def hide_confirmation(self) -> None:
        self._waiting_confirm = False
        self.confirm_preview.clear()
        self.confirm_preview.setVisible(False)
        self.confirm_card.setVisible(False)
        if self.isVisible():
            self.reposition(self._target_monitor_index, self._notch_height)

    def _emit_confirm(self, approved: bool) -> None:
        self.hide_confirmation()
        self.confirmation_resolved.emit(approved)

    def dismiss(self) -> None:
        self._auto_hide_timer.stop()
        self._waiting_confirm = False
        self.hide()

    def _maybe_fade_out(self) -> None:
        if self._hovering or self._waiting_confirm or not self._is_all_done():
            return
        self._fade_anim.stop()
        self._fade_anim.setStartValue(self.windowOpacity())
        self._fade_anim.setEndValue(0.0)
        self._fade_anim.start()

    def _on_fade_finished(self) -> None:
        if self.windowOpacity() <= 0.02:
            self.hide()
            self.setWindowOpacity(1.0)
