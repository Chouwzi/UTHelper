"""TDD regression tests for Windows maximized Snap (Win+Arrow) and header drag-restore."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import flet as ft

from core.version import APP_VERSION
from gui.app_controller import AppController
from gui.components.desktop_window_header import build_desktop_window_header


ROOT = Path(__file__).resolve().parents[1]


def _walk(control):
    yield control
    content = getattr(control, "content", None)
    if content is not None:
        yield from _walk(content)
    for child in getattr(control, "controls", ()):
        yield from _walk(child)


def test_compute_unmaximized_drag_origin_preserves_cursor_ratio_and_clamps():
    from gui.controllers.desktop_window_drag import compute_unmaximized_drag_origin

    # 2560x1392 work area, cursor at 25% horizontally (640, 14), restored window 1120px wide
    left, top = compute_unmaximized_drag_origin(
        cursor_x=640.0,
        cursor_y=14.0,
        work_left=0.0,
        work_top=0.0,
        work_width=2560.0,
        work_height=1392.0,
        restored_width=1120.0,
        header_height=34.0,
    )
    # 25% of 1120 = 280 -> left = 640 - 280 = 360; top = max(0, 14 - 17) = 0
    assert left == 360.0
    assert top == 0.0

    # Secondary monitor at negative X coordinates (-1920..0), cursor near right edge (-50, 20)
    left_neg, top_neg = compute_unmaximized_drag_origin(
        cursor_x=-50.0,
        cursor_y=20.0,
        work_left=-1920.0,
        work_top=0.0,
        work_width=1920.0,
        work_height=1040.0,
        restored_width=1120.0,
        header_height=34.0,
    )
    assert -1920.0 <= left_neg <= -1120.0
    assert top_neg == 3.0


def test_drag_coordinator_noop_when_window_not_maximized():
    from gui.controllers.desktop_window_drag import DesktopWindowDragCoordinator

    start_dragging = AsyncMock()
    updates = []
    page = SimpleNamespace(
        window=SimpleNamespace(
            maximized=False,
            width=1120.0,
            height=760.0,
            left=100.0,
            top=100.0,
            start_dragging=start_dragging,
        ),
        update=lambda: updates.append("update"),
    )
    coordinator = DesktopWindowDragCoordinator(
        page,
        cursor_work_area_provider=lambda: (500.0, 16.0, 0.0, 0.0, 2560.0, 1392.0),
        primary_button_down_fn=lambda: True,
    )

    asyncio.run(coordinator.handle_drag_start(SimpleNamespace(global_x=500.0, global_y=16.0)))

    assert page.window.maximized is False
    assert page.window.left == 100.0
    assert page.window.top == 100.0
    assert updates == []
    start_dragging.assert_not_awaited()


def test_drag_coordinator_unmaximizes_under_cursor_and_starts_drag():
    from gui.controllers.desktop_window_drag import DesktopWindowDragCoordinator

    events = []

    async def fake_start_dragging():
        events.append(("start_dragging", page.window.maximized, page.window.left, page.window.top))

    page = SimpleNamespace(
        window=SimpleNamespace(
            maximized=True,
            width=2576.0,
            height=1408.0,
            left=-8.0,
            top=-8.0,
            start_dragging=fake_start_dragging,
        ),
        update=lambda: events.append(("update", page.window.maximized, page.window.left, page.window.top)),
    )
    coordinator = DesktopWindowDragCoordinator(
        page,
        default_restored_width=1120.0,
        cursor_work_area_provider=lambda: (1280.0, 17.0, 0.0, 0.0, 2560.0, 1392.0),
        primary_button_down_fn=lambda: True,
        settle_delay_seconds=0.0,
    )

    asyncio.run(coordinator.handle_drag_start(SimpleNamespace(global_x=1280.0, global_y=17.0)))

    assert page.window.maximized is False
    assert page.window.left == 720.0  # 1280 - 1120 * 0.5
    assert page.window.top == 0.0
    assert events[0][0] == "update"
    assert events[-1] == ("start_dragging", False, 720.0, 0.0)


def test_drag_coordinator_skips_start_dragging_if_mouse_button_already_released():
    from gui.controllers.desktop_window_drag import DesktopWindowDragCoordinator

    start_dragging = AsyncMock()
    page = SimpleNamespace(
        window=SimpleNamespace(
            maximized=True,
            width=2576.0,
            height=1408.0,
            left=-8.0,
            top=-8.0,
            start_dragging=start_dragging,
        ),
        update=Mock(),
    )
    coordinator = DesktopWindowDragCoordinator(
        page,
        default_restored_width=1120.0,
        cursor_work_area_provider=lambda: (1280.0, 17.0, 0.0, 0.0, 2560.0, 1392.0),
        primary_button_down_fn=lambda: False,
        settle_delay_seconds=0.0,
    )

    asyncio.run(coordinator.handle_drag_start(SimpleNamespace(global_x=1280.0, global_y=17.0)))

    assert page.window.maximized is False
    assert page.window.left == 720.0
    start_dragging.assert_not_awaited()


def test_desktop_window_header_wires_on_drag_start_onto_window_drag_area():
    drag_cb = Mock()
    header = build_desktop_window_header(
        on_minimize=lambda _e: None,
        on_maximize=lambda _e: None,
        on_close=lambda _e: None,
        on_drag_start=drag_cb,
    )
    drag_areas = [item for item in _walk(header) if isinstance(item, ft.WindowDragArea)]
    assert len(drag_areas) == 1
    assert drag_areas[0].on_drag_start is drag_cb


def test_app_controller_desktop_header_wires_maximized_drag_handler():
    controller = AppController.__new__(AppController)
    controller.page = SimpleNamespace(
        window=SimpleNamespace(maximized=False, width=1120.0, height=760.0),
        update=Mock(),
    )
    controller._safe_run_task = lambda *_args, **_kwargs: None
    controller._app_title = ft.Text("UTHelper")
    controller._version_badge = ft.Container(content=ft.Text(f"v{APP_VERSION}"))

    header = controller._build_desktop_window_header()
    drag_areas = [item for item in _walk(header) if isinstance(item, ft.WindowDragArea)]
    assert len(drag_areas) == 1
    assert callable(drag_areas[0].on_drag_start)


def test_webview2_dock_hands_foreground_to_parent_on_win_key_down(monkeypatch):
    from gui.components.courses.embedded_webview_host import WindowsWebView2Dock

    dock = WindowsWebView2Dock.__new__(WindowsWebView2Dock)
    dock._parent_hwnd = 0x123456
    dock._hwnd = 0x654321

    bound_handlers = []

    class FakeController:
        def add_accelerator_key_pressed(self, handler):
            bound_handlers.append(handler)
            return 1

    foreground_calls = []

    class FakeUser32:
        def IsWindow(self, hwnd):
            return int(hwnd) == 0x123456

        def SetForegroundWindow(self, hwnd):
            foreground_calls.append(int(hwnd))
            return 1

    dock._bind_controller_accelerator_keys(FakeController(), user32_mod=FakeUser32())
    assert len(bound_handlers) == 1
    handler = bound_handlers[0]

    # Left Win key down -> hands foreground to main UTHelper HWND without marking handled
    ev_lwin = SimpleNamespace(virtual_key=0x5B, key_event_kind=0, handled=False)
    handler(None, ev_lwin)
    assert foreground_calls == [0x123456]
    assert ev_lwin.handled is False

    # Right Win system key down -> also hands foreground to main HWND
    ev_rwin = SimpleNamespace(virtual_key=0x5C, key_event_kind=2, handled=False)
    handler(None, ev_rwin)
    assert foreground_calls == [0x123456, 0x123456]
    assert ev_rwin.handled is False

    # Normal keys and key-up must NOT steal focus from WebView2
    handler(None, SimpleNamespace(virtual_key=0x5B, key_event_kind=1, handled=False))
    handler(None, SimpleNamespace(virtual_key=0x25, key_event_kind=0, handled=False))
    handler(None, SimpleNamespace(virtual_key=0x41, key_event_kind=0, handled=False))
    assert foreground_calls == [0x123456, 0x123456]


def test_flet_uth_quiz_declares_windows_native_frame_plugin():
    import re

    flutter_pkg = ROOT / "extensions" / "flet_uth_quiz" / "flutter" / "flet_uth_quiz"
    pubspec = (flutter_pkg / "pubspec.yaml").read_text(encoding="utf-8")
    assert "pluginClass: FletUthQuizPluginCApi" in pubspec
    # Must NOT register Android/iOS native plugins (keeps Android/iOS pure Dart)
    assert re.search(r"^\s+android:\s*$", pubspec, re.MULTILINE) is None
    assert re.search(r"^\s+ios:\s*$", pubspec, re.MULTILINE) is None

    windows_dir = flutter_pkg / "windows"
    required = [
        windows_dir / "CMakeLists.txt",
        windows_dir / "include" / "flet_uth_quiz" / "flet_uth_quiz_plugin_c_api.h",
        windows_dir / "flet_uth_quiz_plugin_c_api.cpp",
        windows_dir / "flet_uth_quiz_plugin.h",
        windows_dir / "flet_uth_quiz_plugin.cpp",
        windows_dir / "windows_frame_hit_test.h",
    ]
    for path in required:
        assert path.is_file(), f"Missing native Windows plugin file: {path}"

    hit_test_src = (windows_dir / "windows_frame_hit_test.h").read_text(encoding="utf-8")
    assert "kHeaderHeightDip = 34" in hit_test_src
    assert "kCaptionButtonWidthDip = 42" in hit_test_src

    plugin_src = (windows_dir / "flet_uth_quiz_plugin.cpp").read_text(encoding="utf-8")
    for token in (
        "SetWindowSubclass",
        "WM_NCHITTEST",
        "HTTRANSPARENT",
        "HTCAPTION",
        "HTMAXBUTTON",
        "WM_NCCALCSIZE",
        "WM_NCACTIVATE",
        "WM_SYSCOMMAND",
    ):
        assert token in plugin_src, f"Expected Win32 handler token {token!r} in plugin"
