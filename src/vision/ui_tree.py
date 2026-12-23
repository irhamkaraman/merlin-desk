"""Accessibility-Tree-First UI lookup via Windows UI Automation (lightweight, bounded)."""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from typing import Any

_TARGET_CONTROL_TYPES: frozenset[str] = frozenset(
    {
        "ButtonControl",
        "EditControl",
        "DocumentControl",
        "TabItemControl",
        "MenuItemControl",
        "HyperlinkControl",
        "ComboBoxControl",
        "CheckBoxControl",
        "RadioButtonControl",
        "ListItemControl",
        "TreeItemControl",
    }
)


@dataclass(frozen=True)
class UIElementInfo:
    name: str
    control_type: str
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)

    @property
    def center(self) -> tuple[int, int]:
        """Return absolute (x, y) center (supports negative Y on Monitor 2)."""
        return (self.left + self.right) // 2, (self.top + self.bottom) // 2


def element_center(el: UIElementInfo) -> tuple[int, int]:
    return el.center


def find_best_ui_element(
    elements: list[UIElementInfo],
    query: str,
    *,
    preferred_type: str | None = None,
) -> UIElementInfo | None:
    """Rank extracted UIA elements against a target label/query."""
    q = (query or "").strip().lower()
    if not q or not elements:
        return None
    pref = (preferred_type or "").strip().lower()
    q_tokens = [t for t in q.split() if t]

    best: UIElementInfo | None = None
    best_score = 0
    for el in elements:
        if el.width <= 0 or el.height <= 0:
            continue
        name_l = el.name.strip().lower()
        if not name_l:
            continue
        score = 0
        if name_l == q:
            score = 100
        elif name_l.startswith(q):
            score = 80
        elif q in name_l:
            score = 60
        elif q_tokens and all(tok in name_l for tok in q_tokens):
            score = 50
        if score > 0 and pref and pref in el.control_type.lower():
            score += 15
        if score > best_score:
            best_score = score
            best = el
    return best


def get_active_ui_elements(
    *,
    max_nodes: int = 120,
    timeout_sec: float = 0.40,
    max_depth: int = 5,
) -> list[UIElementInfo]:
    """Read compact UIA elements from the foreground window with strict node & time caps."""
    if sys.platform != "win32":
        return []
    try:
        import uiautomation as auto  # lazy import keeps idle RAM lean
    except Exception:
        return []

    deadline = time.monotonic() + max(0.1, float(timeout_sec))
    results: list[UIElementInfo] = []
    visited = 0

    try:
        root = auto.GetForegroundControl()
        if root is None:
            return []
        stack: list[tuple[Any, int]] = [(root, 0)]
        while stack and len(results) < max_nodes and visited < max_nodes * 3:
            if time.monotonic() >= deadline:
                break
            ctrl, depth = stack.pop()
            visited += 1
            try:
                ctype = str(getattr(ctrl, "ControlTypeName", "") or "")
                name = str(getattr(ctrl, "Name", "") or "").strip()
                if ctype in _TARGET_CONTROL_TYPES and name:
                    rect = ctrl.BoundingRectangle
                    if rect and rect.right > rect.left and rect.bottom > rect.top:
                        results.append(
                            UIElementInfo(
                                name=name[:80],
                                control_type=ctype.replace("Control", ""),
                                left=int(rect.left),
                                top=int(rect.top),
                                right=int(rect.right),
                                bottom=int(rect.bottom),
                            )
                        )
                if depth < max_depth:
                    children = ctrl.GetChildren() or []
                    for ch in reversed(children[:28]):
                        stack.append((ch, depth + 1))
            except Exception:
                continue
    except Exception:
        return results
    return results
