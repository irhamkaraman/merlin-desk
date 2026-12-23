"""Multi-monitor screen capture, DPI awareness, and active window inspection."""

from __future__ import annotations

import base64
import ctypes
import io
import sys
from ctypes import wintypes
from dataclasses import asdict, dataclass
from typing import Any

import mss
from PIL import Image

# Windows constants
_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)
_PROCESS_PER_MONITOR_DPI_AWARE = 2
_MONITOR_DEFAULTTONEAREST = 2
_MDT_EFFECTIVE_DPI = 0


@dataclass(frozen=True)
class MonitorInfo:
    index: int
    left: int
    top: int
    width: int
    height: int
    is_virtual: bool
    is_primary: bool
    dpi_x: int | None = None
    dpi_y: int | None = None
    scale_percent: int | None = None

    @property
    def right(self) -> int:
        return self.left + self.width

    @property
    def bottom(self) -> int:
        return self.top + self.height

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ActiveWindowInfo:
    hwnd: int
    title: str
    class_name: str
    pid: int
    left: int
    top: int
    right: int
    bottom: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class EncodedImage:
    base64_data: str
    mime_type: str
    image_format: str
    original_size: tuple[int, int]
    encoded_size: tuple[int, int]
    byte_length: int

    @property
    def data_url(self) -> str:
        return f"data:{self.mime_type};base64,{self.base64_data}"


def enable_dpi_awareness() -> str:
    """Enable PER_MONITOR_AWARE_V2 DPI awareness on Windows.

    Should be called at application startup before creating windows or capturing screens.
    """
    if sys.platform != "win32":
        return "non-windows"

    user32 = ctypes.windll.user32
    try:
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        if user32.SetProcessDpiAwarenessContext(_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2):
            return "PER_MONITOR_AWARE_V2"
    except (AttributeError, OSError):
        pass

    try:
        shcore = ctypes.windll.shcore
        res = shcore.SetProcessDpiAwareness(_PROCESS_PER_MONITOR_DPI_AWARE)
        if res == 0:
            return "PER_MONITOR_DPI_AWARE"
    except (AttributeError, OSError):
        pass

    try:
        if user32.SetProcessDPIAware():
            return "SYSTEM_DPI_AWARE"
    except (AttributeError, OSError):
        pass

    return "UNCHANGED"


def _get_monitor_dpi(left: int, top: int, width: int, height: int) -> tuple[int | None, int | None]:
    """Query effective DPI for the monitor containing the given rectangle center."""
    if sys.platform != "win32":
        return None, None
    try:
        cx = left + width // 2
        cy = top + height // 2
        point = wintypes.POINT(cx, cy)
        hmonitor = ctypes.windll.user32.MonitorFromPoint(point, _MONITOR_DEFAULTTONEAREST)
        if not hmonitor:
            return None, None
        dpi_x = ctypes.c_uint(0)
        dpi_y = ctypes.c_uint(0)
        res = ctypes.windll.shcore.GetDpiForMonitor(
            hmonitor, _MDT_EFFECTIVE_DPI, ctypes.byref(dpi_x), ctypes.byref(dpi_y)
        )
        if res == 0:
            return int(dpi_x.value), int(dpi_y.value)
    except (AttributeError, OSError):
        pass
    return None, None


def list_monitors(include_virtual: bool = True) -> list[MonitorInfo]:
    """Enumerate connected monitors with offsets, dimensions, and Windows DPI scale."""
    monitors: list[MonitorInfo] = []
    with mss.MSS() as sct:
        for idx, raw in enumerate(sct.monitors):
            is_virtual = idx == 0
            if is_virtual and not include_virtual:
                continue

            left = int(raw["left"])
            top = int(raw["top"])
            width = int(raw["width"])
            height = int(raw["height"])
            is_primary = (not is_virtual) and (left == 0 and top == 0)

            dpi_x = dpi_y = scale = None
            if not is_virtual:
                dpi_x, dpi_y = _get_monitor_dpi(left, top, width, height)
                if dpi_x:
                    scale = round(dpi_x / 96 * 100)

            monitors.append(
                MonitorInfo(
                    index=idx,
                    left=left,
                    top=top,
                    width=width,
                    height=height,
                    is_virtual=is_virtual,
                    is_primary=is_primary,
                    dpi_x=dpi_x,
                    dpi_y=dpi_y,
                    scale_percent=scale,
                )
            )
    return monitors


def capture_monitor(monitor_index: int = 1) -> tuple[Image.Image, MonitorInfo]:
    """Capture a single monitor (1..N) or virtual combined screen (0)."""
    with mss.MSS() as sct:
        if monitor_index < 0 or monitor_index >= len(sct.monitors):
            raise IndexError(
                f"Monitor index {monitor_index} out of range (0..{len(sct.monitors) - 1})."
            )
        raw_mon = sct.monitors[monitor_index]
        shot = sct.grab(raw_mon)
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

    left = int(raw_mon["left"])
    top = int(raw_mon["top"])
    width = int(raw_mon["width"])
    height = int(raw_mon["height"])
    is_virtual = monitor_index == 0
    dpi_x, dpi_y = (None, None) if is_virtual else _get_monitor_dpi(left, top, width, height)
    scale = round(dpi_x / 96 * 100) if dpi_x else None

    info = MonitorInfo(
        index=monitor_index,
        left=left,
        top=top,
        width=width,
        height=height,
        is_virtual=is_virtual,
        is_primary=(not is_virtual) and (left == 0 and top == 0),
        dpi_x=dpi_x,
        dpi_y=dpi_y,
        scale_percent=scale,
    )
    return img, info


def compress_image_to_base64(
    image: Image.Image,
    *,
    max_width: int = 1280,
    quality: int = 75,
    image_format: str = "JPEG",
) -> EncodedImage:
    """Resize if wider than max_width and compress to JPEG/WebP base64."""
    fmt = image_format.upper()
    if fmt not in {"JPEG", "WEBP"}:
        fmt = "JPEG"

    orig_size = image.size
    work = image.convert("RGB") if image.mode != "RGB" else image

    if max_width > 0 and work.width > max_width:
        ratio = max_width / float(work.width)
        new_height = max(1, int(round(work.height * ratio)))
        work = work.resize((max_width, new_height), Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    save_kwargs: dict[str, Any] = {"quality": quality, "optimize": True}
    if fmt == "WEBP":
        save_kwargs["method"] = 4
    work.save(buf, format=fmt, **save_kwargs)
    raw_bytes = buf.getvalue()

    mime = "image/jpeg" if fmt == "JPEG" else "image/webp"
    b64 = base64.b64encode(raw_bytes).decode("ascii")
    return EncodedImage(
        base64_data=b64,
        mime_type=mime,
        image_format=fmt,
        original_size=orig_size,
        encoded_size=work.size,
        byte_length=len(raw_bytes),
    )


def get_active_window_info() -> ActiveWindowInfo | None:
    """Return metadata for the currently focused Windows foreground window."""
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None

        title_len = user32.GetWindowTextLengthW(hwnd)
        title_buf = ctypes.create_unicode_buffer(title_len + 1)
        user32.GetWindowTextW(hwnd, title_buf, title_len + 1)

        class_buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, class_buf, 256)

        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))

        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))

        return ActiveWindowInfo(
            hwnd=int(hwnd),
            title=title_buf.value,
            class_name=class_buf.value,
            pid=int(pid.value),
            left=int(rect.left),
            top=int(rect.top),
            right=int(rect.right),
            bottom=int(rect.bottom),
        )
    except (AttributeError, OSError):
        return None
