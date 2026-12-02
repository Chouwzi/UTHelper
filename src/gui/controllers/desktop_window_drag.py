"""Fallback controller for dragging a maximized custom-header desktop window.

When UTHelper runs with the custom Windows Flutter client (``UTHelper.exe``),
the native Win32 frame subclass returns ``HTCAPTION`` over the header strip so
Windows executes native ``DragFromMaximize`` and Aero Snap directly.

When running on stock ``flet.exe`` (without the custom client) or non-Windows
desktops where ``WindowDragArea`` delegates to ``window_manager`` 0.5.x's
``StartDragging()``, dragging a maximized window does not automatically restore
it. This coordinator catches ``WindowDragArea.on_drag_start`` while maximized,
restores the window proportionally beneath the cursor, and hands off to
``page.window.start_dragging()`` if the primary mouse button is still held.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import ctypes
from ctypes import wintypes
import inspect
import logging
import sys
from typing import Any

logger = logging.getLogger(__name__)

_DEFAULT_RESTORED_WIDTH = 1120.0
_DEFAULT_HEADER_HEIGHT = 34.0
_MIN_HORIZONTAL_RATIO = 0.05
_MAX_HORIZONTAL_RATIO = 0.95
_VK_LBUTTON = 0x01
_VK_RBUTTON = 0x02
_SM_SWAPBUTTON = 23
_MONITOR_DEFAULTTONEAREST = 2


def compute_unmaximized_drag_origin(
    *,
    cursor_x: float,
    cursor_y: float,
    work_left: float,
    work_top: float,
    work_width: float,
    work_height: float,
    restored_width: float,
    header_height: float = _DEFAULT_HEADER_HEIGHT,
) -> tuple[float, float]:
    """Compute restored ``(left, top)`` keeping the header anchored under the cursor."""
    safe_work_w = max(1.0, float(work_width))
    safe_work_h = max(1.0, float(work_height))
    safe_restored_w = max(200.0, min(float(restored_width), safe_work_w))
    safe_header_h = max(16.0, float(header_height))

    raw_ratio = (float(cursor_x) - float(work_left)) / safe_work_w
    ratio = max(_MIN_HORIZONTAL_RATIO, min(_MAX_HORIZONTAL_RATIO, raw_ratio))

    min_left = float(work_left)
    max_left = float(work_left) + max(0.0, safe_work_w - safe_restored_w)
    target_left = float(cursor_x) - safe_restored_w * ratio
    clamped_left = max(min_left, min(max_left, target_left))

    min_top = float(work_top)
    max_top = float(work_top) + max(0.0, safe_work_h - safe_header_h)
    target_top = float(cursor_y) - (safe_header_h / 2.0)
    clamped_top = max(min_top, min(max_top, target_top))

    return (round(clamped_left, 1), round(clamped_top, 1))


def _is_primary_mouse_button_down() -> bool:
    if sys.platform != "win32":
        return True
    try:
        user32 = ctypes.windll.user32
        vk = _VK_RBUTTON if user32.GetSystemMetrics(_SM_SWAPBUTTON) else _VK_LBUTTON
        return bool(user32.GetAsyncKeyState(vk) & 0x8000)
    except Exception:
        return True


def _query_windows_cursor_and_work_area() -> (
    tuple[float, float, float, float, float, float] | None
):
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.windll.user32

        class _MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD),
            ]

        cursor = wintypes.POINT()
        if not user32.GetCursorPos(ctypes.byref(cursor)):
            return None

        monitor = user32.MonitorFromPoint(cursor, _MONITOR_DEFAULTTONEAREST)
        if not monitor:
            return None

        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(_MONITORINFO)
        if not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return None

        scale = 1.0
        try:
            shcore = ctypes.windll.shcore
            dpi_x = wintypes.UINT(96)
            dpi_y = wintypes.UINT(96)
            if shcore.GetDpiForMonitor(monitor, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y)) == 0:
                if dpi_x.value > 0:
                    scale = float(dpi_x.value) / 96.0
        except Exception:
            scale = 1.0

        work = info.rcWork
        return (
            float(cursor.x) / scale,
            float(cursor.y) / scale,
            float(work.left) / scale,
            float(work.top) / scale,
            float(work.right - work.left) / scale,
            float(work.bottom - work.top) / scale,
        )
    except Exception:
        return None


class DesktopWindowDragCoordinator:
    """Restores a maximized custom-header window before continuing a drag gesture."""

    def __init__(
        self,
        page: Any,
        *,
        default_restored_width: float = _DEFAULT_RESTORED_WIDTH,
        header_height: float = _DEFAULT_HEADER_HEIGHT,
        cursor_work_area_provider: Callable[
            [], tuple[float, float, float, float, float, float] | None
        ]
        | None = None,
        primary_button_down_fn: Callable[[], bool] | None = None,
        settle_delay_seconds: float = 0.03,
    ) -> None:
        self._page = page
        self._restored_width = float(default_restored_width)
        self._header_height = float(header_height)
        self._cursor_work_area_provider = (
            cursor_work_area_provider or _query_windows_cursor_and_work_area
        )
        self._primary_button_down_fn = (
            primary_button_down_fn or _is_primary_mouse_button_down
        )
        self._settle_delay_seconds = max(0.0, float(settle_delay_seconds))
        self._in_progress = False

    def remember_normal_width(self, width: float | None) -> None:
        """Track the latest non-maximized window width for proportional restore."""
        window = getattr(self._page, "window", None)
        if window is not None and bool(getattr(window, "maximized", False)):
            return
        if isinstance(width, (int, float)) and width >= 420:
            self._restored_width = float(width)

    async def handle_drag_start(self, event: Any = None) -> None:
        """Unmaximize under the cursor and re-enter native window drag if needed."""
        window = getattr(self._page, "window", None)
        if window is None or not bool(getattr(window, "maximized", False)):
            return
        if self._in_progress:
            return
        self._in_progress = True
        try:
            geometry = self._resolve_cursor_and_work_area(event, window)
            window.maximized = False
            if geometry is not None:
                cursor_x, cursor_y, work_left, work_top, work_w, work_h = geometry
                new_left, new_top = compute_unmaximized_drag_origin(
                    cursor_x=cursor_x,
                    cursor_y=cursor_y,
                    work_left=work_left,
                    work_top=work_top,
                    work_width=work_w,
                    work_height=work_h,
                    restored_width=self._restored_width,
                    header_height=self._header_height,
                )
                window.left = new_left
                window.top = new_top

            update_fn = getattr(self._page, "update", None)
            if callable(update_fn):
                update_fn()

            if self._settle_delay_seconds > 0.0:
                await asyncio.sleep(self._settle_delay_seconds)

            if not self._primary_button_down_fn():
                return

            start_dragging = getattr(window, "start_dragging", None)
            if callable(start_dragging):
                result = start_dragging()
                if inspect.isawaitable(result):
                    await result
        except Exception:
            logger.debug("Maximized header drag restore skipped", exc_info=True)
        finally:
            self._in_progress = False

    def _resolve_cursor_and_work_area(
        self,
        event: Any,
        window: Any,
    ) -> tuple[float, float, float, float, float, float] | None:
        try:
            native = self._cursor_work_area_provider()
        except Exception:
            native = None
        if native is not None:
            return native

        global_x = getattr(event, "global_x", None)
        global_y = getattr(event, "global_y", None)
        win_w = getattr(window, "width", None)
        win_h = getattr(window, "height", None)
        if not (
            isinstance(global_x, (int, float))
            and isinstance(global_y, (int, float))
            and isinstance(win_w, (int, float))
            and isinstance(win_h, (int, float))
            and win_w > 0
            and win_h > 0
        ):
            return None
        win_left = float(getattr(window, "left", 0.0) or 0.0)
        win_top = float(getattr(window, "top", 0.0) or 0.0)
        return (
            float(global_x),
            float(global_y),
            max(0.0, win_left),
            max(0.0, win_top),
            float(win_w),
            float(win_h),
        )
