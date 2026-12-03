import asyncio
import os
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import flet as ft

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from gui.app_controller import AppController
from gui.components.adaptive_filter_menu import (
    AdaptiveFilterMenu,
    FilterMenuOption,
)
from gui.view_manager import ViewManager


class _FakePage:
    def __init__(self):
        self.update_count = 0
        self.controls = []
        self.width = 420
        self.height = 800

    def update(self):
        self.update_count += 1

    def add(self, *controls):
        self.controls.extend(controls)


def test_view_manager_preserves_persistent_overlays_after_navigation():
    page = _FakePage()
    dashboard = SimpleNamespace(visible=True, opacity=1.0)
    detail = SimpleNamespace(
        visible=False,
        offset=None,
        opacity=1.0,
        show_loading=lambda _data: None,
        update_detail=lambda _data: None,
    )
    calendar = SimpleNamespace(
        visible=False,
        show=lambda _data: None,
        hide=lambda: None,
        offset=None,
        opacity=1.0,
    )
    settings = SimpleNamespace(
        visible=False,
        offset=None,
        opacity=1.0,
        load_current_settings=lambda: asyncio.sleep(0),
        cancel_pending_load=lambda: None,
    )
    grades = SimpleNamespace(
        visible=False,
        show_loading=lambda: None,
        hide=lambda: None,
        update_theme=Mock(),
    )
    dismiss_called = []
    controller = SimpleNamespace(
        calendar_btn=SimpleNamespace(icon_color=None),
        grades_btn=SimpleNamespace(icon_color=None),
        courses_btn=SimpleNamespace(icon_color=None),
        _dismiss_desktop_filter_menu=lambda: dismiss_called.append("dismiss"),
    )
    host = SimpleNamespace(controls=[])

    overlay1 = SimpleNamespace(name="top_dismiss")
    overlay2 = SimpleNamespace(name="upper_body_dismiss")
    overlay3 = SimpleNamespace(name="dismiss")
    overlay4 = SimpleNamespace(name="popup_host")
    overlays = [overlay1, overlay2, overlay3, overlay4]

    manager = ViewManager(
        page=page,
        dashboard=dashboard,
        detail_view=detail,
        settings_view=settings,
        calendar_view=calendar,
        grade_overview_view=grades,
        controller=controller,
        view_host=host,
        overlays=overlays,
    )

    # 1. Initially show dashboard
    manager.show_dashboard()
    assert host.controls == [dashboard, overlay1, overlay2, overlay3, overlay4]

    # 2. Open Calendar then Close Calendar
    manager.show_calendar([])
    assert host.controls == [calendar, overlay1, overlay2, overlay3, overlay4]
    asyncio.run(manager.close_calendar())
    assert host.controls == [dashboard, overlay1, overlay2, overlay3, overlay4]

    # 3. Open Settings then Close Settings
    asyncio.run(manager.show_settings())
    assert host.controls == [settings, overlay1, overlay2, overlay3, overlay4]
    asyncio.run(manager.close_settings())
    assert host.controls == [dashboard, overlay1, overlay2, overlay3, overlay4]

    # 4. Open Detail Card then Close Detail
    manager.show_detail_loading({"id": 1})
    assert host.controls == [dashboard, detail, overlay1, overlay2, overlay3, overlay4]
    asyncio.run(manager.close_detail(detail_from_calendar=False))
    assert host.controls == [dashboard, overlay1, overlay2, overlay3, overlay4]

    # 5. Open Grades then Close Grades
    manager.show_grades_loading()
    grades.update_theme.assert_called_once_with()
    assert host.controls == [grades, overlay1, overlay2, overlay3, overlay4]
    asyncio.run(manager.close_grades())
    assert host.controls == [dashboard, overlay1, overlay2, overlay3, overlay4]


def test_app_controller_filter_overlay_available_after_navigating_tabs_and_detail(monkeypatch):
    page = _FakePage()
    controller = AppController.__new__(AppController)
    controller.page = page
    import inspect

    controller._safe_run_task = lambda fn, *args: asyncio.run(fn(*args)) if inspect.iscoroutinefunction(fn) else fn(*args)

    # Create filter overlays and view host as in _init_ui
    top_dismiss = ft.Container(visible=False)
    upper_dismiss = ft.Container(visible=False)
    dismiss_layer = ft.Container(visible=False)
    popup_host = ft.Container(visible=True, opacity=0, ignore_interactions=True)

    controller._desktop_filter_top_dismiss_layer = top_dismiss
    controller._desktop_filter_upper_body_dismiss_layer = upper_dismiss
    controller._desktop_filter_dismiss_layer = dismiss_layer
    controller._desktop_filter_popup_host = popup_host
    controller._active_desktop_filter_menu = None

    dashboard = ft.Container(visible=True)
    detail = ft.Container(visible=False)
    settings = ft.Container(visible=False)
    calendar = ft.Container(visible=False)
    grades = ft.Container(visible=False)

    detail.show_loading = lambda _d: None
    detail.update_detail = lambda _d: None
    calendar.show = lambda _d: None
    calendar.hide = lambda: None
    settings.load_current_settings = lambda: asyncio.sleep(0)
    settings.cancel_pending_load = lambda: None
    grades.show_loading = lambda: None
    grades.hide = lambda: None
    grades.update_theme = Mock()

    controller.calendar_btn = ft.IconButton(icon_color=None)
    controller.grades_btn = ft.IconButton(icon_color=None)

    overlays = [top_dismiss, upper_dismiss, dismiss_layer, popup_host]
    main_stack = ft.Stack(controls=[dashboard, *overlays])

    view_manager = ViewManager(
        page=page,
        dashboard=dashboard,
        detail_view=detail,
        settings_view=settings,
        calendar_view=calendar,
        grade_overview_view=grades,
        controller=controller,
        view_host=main_stack,
        overlays=overlays,
    )
    controller.view_manager = view_manager

    menu = AdaptiveFilterMenu(
        page=page,
        title="Mức độ",
        options=[
            FilterMenuOption("all", "Tất cả", "#E2E8F0", count=5),
            FilterMenuOption("warning", "Sắp tới", "#F59E0B", count=2),
        ],
        selected_key="all",
        on_select=lambda _k: None,
        mobile=False,
    )

    # Step 1: User navigates to detail card and closes it
    view_manager.show_detail_loading({"id": 101})
    assert popup_host in main_stack.controls
    asyncio.run(view_manager.close_detail(detail_from_calendar=False))
    assert popup_host in main_stack.controls
    assert main_stack.controls == [dashboard, top_dismiss, upper_dismiss, dismiss_layer, popup_host]

    # Step 2: User clicks filter button on dashboard
    event = SimpleNamespace(
        global_position=SimpleNamespace(x=100.0, y=120.0),
        local_position=SimpleNamespace(x=20.0, y=10.0),
    )
    controller._toggle_desktop_filter_menu(menu, event)

    # Popup host should be populated and active in the stack
    assert controller._active_desktop_filter_menu is menu
    assert menu._expanded is True
    assert popup_host.content is menu.popup_panel
    assert popup_host.ignore_interactions is False
    assert dismiss_layer.visible is True
    assert popup_host in main_stack.controls

    # Step 3: User dismisses filter
    controller._dismiss_desktop_filter_menu()
    assert controller._active_desktop_filter_menu is None
    assert menu._expanded is False
    assert popup_host.opacity == 0
    assert popup_host.ignore_interactions is True
    assert dismiss_layer.visible is False
    assert popup_host in main_stack.controls


def test_view_manager_with_tab_and_detail_switchers():
    page = _FakePage()
    dashboard = SimpleNamespace(visible=True, opacity=1.0)
    detail = SimpleNamespace(
        visible=False,
        offset=None,
        opacity=1.0,
        show_loading=lambda _data: None,
        update_detail=lambda _data: None,
    )
    calendar = SimpleNamespace(
        visible=False,
        show=lambda _data: None,
        hide=lambda: None,
        offset=None,
        opacity=1.0,
    )
    settings = SimpleNamespace(
        visible=False,
        offset=None,
        opacity=1.0,
        load_current_settings=lambda: asyncio.sleep(0),
        cancel_pending_load=lambda: None,
    )
    grades = SimpleNamespace(
        visible=False,
        show_loading=lambda: None,
        hide=lambda: None,
        update_theme=Mock(),
    )
    controller = SimpleNamespace(
        calendar_btn=SimpleNamespace(icon_color=None),
        grades_btn=SimpleNamespace(icon_color=None),
        courses_btn=SimpleNamespace(icon_color=None),
        _dismiss_desktop_filter_menu=lambda: None,
    )
    empty_detail = ft.Container(expand=True, ignore_interactions=True)
    tab_switcher = ft.AnimatedSwitcher(content=dashboard)
    detail_switcher = ft.AnimatedSwitcher(content=empty_detail)
    main_stack = ft.Stack(controls=[tab_switcher, detail_switcher])

    manager = ViewManager(
        page=page,
        dashboard=dashboard,
        detail_view=detail,
        settings_view=settings,
        calendar_view=calendar,
        grade_overview_view=grades,
        controller=controller,
        view_host=main_stack,
        tab_switcher=tab_switcher,
        detail_switcher=detail_switcher,
        empty_detail=empty_detail,
    )

    # 1. Open and Close Calendar via tab_switcher
    manager.show_calendar([])
    assert tab_switcher.content is calendar
    assert detail_switcher.content is empty_detail
    asyncio.run(manager.close_calendar())
    assert tab_switcher.content is dashboard
    assert detail_switcher.content is empty_detail

    # 2. Open and Close Settings via tab_switcher
    asyncio.run(manager.show_settings())
    assert tab_switcher.content is settings
    asyncio.run(manager.close_settings())
    assert tab_switcher.content is dashboard

    # 3. Open Detail Card over Dashboard via detail_switcher without touching tab_switcher
    manager.show_detail_loading({"id": "item-1"})
    assert tab_switcher.content is dashboard  # Dashboard is still mounted in tab_switcher!
    assert detail_switcher.content is detail  # Detail view is presented on top layer
    asyncio.run(manager.close_detail(detail_from_calendar=False))
    assert tab_switcher.content is dashboard  # Dashboard remains intact
    assert detail_switcher.content is empty_detail

    # 4. Open and Close Grades via tab_switcher
    manager.show_grades_loading()
    grades.update_theme.assert_called_once_with()
    assert tab_switcher.content is grades
    asyncio.run(manager.close_grades())
    assert tab_switcher.content is dashboard


def test_view_manager_toggles_detail_view_global_webview_occlusion():
    from gui.components.courses.embedded_webview_host import (
        clear_global_webview_occlusion,
        is_globally_occluded,
    )

    clear_global_webview_occlusion()
    page = _FakePage()
    dashboard = SimpleNamespace(visible=True, opacity=1.0)
    detail = SimpleNamespace(
        visible=False,
        offset=None,
        opacity=1.0,
        show_loading=lambda _data: None,
        update_detail=lambda _data: None,
    )
    calendar = SimpleNamespace(
        visible=False,
        show=lambda _data: None,
        hide=lambda: None,
        offset=None,
        opacity=1.0,
    )
    settings = SimpleNamespace(
        visible=False,
        offset=None,
        opacity=1.0,
        load_current_settings=lambda: asyncio.sleep(0),
        cancel_pending_load=lambda: None,
    )
    grades = SimpleNamespace(
        visible=False,
        show_loading=lambda: None,
        hide=lambda: None,
        update_theme=Mock(),
    )
    controller = SimpleNamespace(
        calendar_btn=SimpleNamespace(icon_color=None),
        grades_btn=SimpleNamespace(icon_color=None),
        courses_btn=SimpleNamespace(icon_color=None),
        _dismiss_desktop_filter_menu=lambda: None,
    )
    empty_detail = ft.Container(expand=True, ignore_interactions=True)
    tab_switcher = ft.AnimatedSwitcher(content=dashboard)
    detail_switcher = ft.AnimatedSwitcher(content=empty_detail)
    main_stack = ft.Stack(controls=[tab_switcher, detail_switcher])

    manager = ViewManager(
        page=page,
        dashboard=dashboard,
        detail_view=detail,
        settings_view=settings,
        calendar_view=calendar,
        grade_overview_view=grades,
        controller=controller,
        view_host=main_stack,
        tab_switcher=tab_switcher,
        detail_switcher=detail_switcher,
        empty_detail=empty_detail,
    )
    try:
        assert is_globally_occluded() is False
        manager.show_detail_loading({"id": "item-occlude"})
        assert is_globally_occluded() is True
        asyncio.run(manager.close_detail(detail_from_calendar=False))
        assert is_globally_occluded() is False
    finally:
        clear_global_webview_occlusion()


def _make_flet_client_mirror():
    """Create a real Flet Session + msgpack-serialized Flutter tree mirror."""
    import msgpack
    from flet.controls.base_control import BaseControl
    from flet.controls.object_patch import Operation
    from flet.messaging.protocol import configure_encode_object_for_msgpack
    from flet.messaging.session import Session

    def _resolve_paths(tree_idx):
        paths = {}

        def _walk(node, cur):
            paths[node[0]] = cur
            if len(node) > 1 and isinstance(node[1], dict):
                for seg, child in node[1].items():
                    _walk(child, cur + [seg])

        _walk(tree_idx, [])
        return paths

    def _get_target(doc, path):
        cur = doc
        for seg in path:
            cur = cur[seg]
        return cur

    def _apply_patch(doc, patch_msg):
        paths = _resolve_paths(patch_msg[0])
        for op in patch_msg[1:]:
            kind = op[0]
            if kind == Operation.Replace.value:
                _, nid, key, val = op
                _get_target(doc, paths[nid])[key] = val
            elif kind == Operation.Add.value:
                _, nid, key, val = op
                target = _get_target(doc, paths[nid])
                if isinstance(target, list):
                    target.insert(key, val)
                else:
                    target[key] = val
            elif kind == Operation.Remove.value:
                _, nid, key = op
                target = _get_target(doc, paths[nid])
                if isinstance(target, list):
                    target.pop(key)
                else:
                    target.pop(key, None)
            elif kind == Operation.Move.value:
                _, fnid, fkey, tnid, tkey = op
                ftarget = _get_target(doc, paths[fnid])
                ttarget = _get_target(doc, paths[tnid])
                val = ftarget.pop(fkey)
                if isinstance(ttarget, list):
                    ttarget.insert(tkey, val)
                else:
                    ttarget[tkey] = val

    class _MirrorConn:
        pubsubhub = None

        def __init__(self):
            self.doc = None
            self.patch_count = 0

        def init_doc(self, page_obj):
            raw = msgpack.packb(
                page_obj,
                default=configure_encode_object_for_msgpack(BaseControl),
            )
            self.doc = msgpack.unpackb(raw, strict_map_key=False)

        def send_message(self, msg):
            raw = msgpack.packb(
                [msg.action, msg.body],
                default=configure_encode_object_for_msgpack(BaseControl),
            )
            unpacked = msgpack.unpackb(raw, strict_map_key=False)
            body = unpacked[1]
            if isinstance(body, dict) and "patch" in body:
                self.patch_count += 1
                root = _find_control_by_id(self.doc, body["id"]) if "id" in body else self.doc
                if root is not None:
                    _apply_patch(root, body["patch"])

    conn = _MirrorConn()
    session = Session(conn)
    conn.session = session
    conn.init_doc(session.get_page_patch())
    return session.page, conn


def _count_text_value(node, needle: str) -> int:
    count = 0
    if isinstance(node, dict):
        if node.get("value") == needle:
            count += 1
        for val in node.values():
            count += _count_text_value(val, needle)
    elif isinstance(node, list):
        for val in node:
            count += _count_text_value(val, needle)
    return count


def _find_control_by_id(node, control_id: int):
    if isinstance(node, dict):
        if node.get("_i") == control_id:
            return node
        for val in node.values():
            found = _find_control_by_id(val, control_id)
            if found is not None:
                return found
    elif isinstance(node, list):
        for val in node:
            found = _find_control_by_id(val, control_id)
            if found is not None:
                return found
    return None


def test_view_manager_tab_switch_and_hidden_resize_never_duplicates_today_schedule_card():
    from datetime import date, datetime
    from core.today_schedule import (
        ClassSession,
        ScheduleLoadStatus,
        TodayScheduleSnapshot,
        TodayScheduleViewState,
    )
    from gui.components.today_schedule_panel import TodaySchedulePanel

    page, conn = _make_flet_client_mirror()

    schedule_comp = TodaySchedulePanel(on_need_data=lambda: None, page=page, mobile=False)
    schedule_comp.set_state(TodayScheduleViewState(ScheduleLoadStatus.READY))
    schedule_panel = schedule_comp.control

    card1 = ft.Container(content=ft.Text("[012012103313] - Trí tuệ nhân tạo"))
    card2 = ft.Container(content=ft.Text("[012012103314] - Mạng máy tính"))
    card3 = ft.Container(content=ft.Text("[012012103315] - An toàn thông tin"))
    cards_column = ft.ListView(
        controls=[card1, card2],
        spacing=8,
        build_controls_on_demand=False,
    )
    sidebar_title = ft.Text("LỊCH HỌC HÔM NAY")
    sidebar_column = ft.Column(controls=[sidebar_title, schedule_panel])
    sidebar = ft.Container(content=sidebar_column, visible=True)
    dashboard = ft.Row(controls=[ft.Column(controls=[cards_column]), sidebar])

    courses_view = ft.Container(content=ft.Text("Môn học"), visible=False)
    calendar_view = ft.Container(content=ft.Text("Lịch"), visible=False)
    calendar_view.show = lambda _snap: None
    calendar_view.hide = lambda: None
    settings_view = ft.Container(content=ft.Text("Cài đặt"), visible=False)

    async def _noop_load():
        return None

    settings_view.load_current_settings = _noop_load
    settings_view.cancel_pending_load = lambda: None
    grade_view = ft.Container(content=ft.Text("Bảng điểm"), visible=False)
    grade_view.show_loading = lambda: None
    grade_view.hide = lambda: None
    grade_view.update_theme = lambda: None
    detail_view = ft.Container(content=ft.Text("Chi tiết"), visible=False)
    detail_view.show_loading = lambda _d: None
    empty_detail = ft.Container(expand=True, ignore_interactions=True)

    tab_switcher = ft.AnimatedSwitcher(content=dashboard)
    detail_switcher = ft.AnimatedSwitcher(content=empty_detail)
    main_stack = ft.Stack(controls=[tab_switcher, detail_switcher])
    controller = SimpleNamespace(
        calendar_btn=SimpleNamespace(icon_color=None),
        grades_btn=SimpleNamespace(icon_color=None),
        courses_btn=SimpleNamespace(icon_color=None),
        _dismiss_desktop_filter_menu=lambda: None,
    )

    manager = ViewManager(
        page=page,
        dashboard=dashboard,
        detail_view=detail_view,
        settings_view=settings_view,
        calendar_view=calendar_view,
        grade_overview_view=grade_view,
        courses_view=courses_view,
        controller=controller,
        view_host=main_stack,
        tab_switcher=tab_switcher,
        detail_switcher=detail_switcher,
        empty_detail=empty_detail,
    )

    # 1. Start in wide layout on Dashboard: schedule in sidebar only
    page.add(main_stack)
    assert _count_text_value(conn.doc, "Hôm nay không có lịch học") == 1
    assert len(_find_control_by_id(conn.doc, cards_column._i)["controls"]) == 2

    # 2. Switch to Courses tab, resize to narrow while hidden, then return to Dashboard
    manager.show_courses()
    assert _count_text_value(conn.doc, "Hôm nay không có lịch học") == 0

    sidebar.visible = False
    sidebar_column.controls = []
    cards_column.controls = [schedule_panel, card1, card2]
    page.update()

    manager.show_dashboard()
    flutter_lv = _find_control_by_id(conn.doc, cards_column._i)
    assert len(flutter_lv["controls"]) == 3
    assert _count_text_value(conn.doc, "Hôm nay không có lịch học") == 1
    assert _find_control_by_id(conn.doc, sidebar_column._i).get("controls", []) == []

    # 3. Subsequent live card add on Dashboard still works incrementally
    cards_column.controls = [schedule_panel, card1, card2, card3]
    page.update()
    flutter_lv = _find_control_by_id(conn.doc, cards_column._i)
    assert len(flutter_lv["controls"]) == 4
    assert _count_text_value(conn.doc, "Hôm nay không có lịch học") == 1

    # 4. Switch to Calendar, shrink cards while hidden, return via close_calendar (must NOT crash/duplicate)
    manager.show_calendar([])
    cards_column.controls = [schedule_panel, card1]
    page.update()
    asyncio.run(manager.close_calendar())
    flutter_lv = _find_control_by_id(conn.doc, cards_column._i)
    assert len(flutter_lv["controls"]) == 2
    assert _count_text_value(conn.doc, "Hôm nay không có lịch học") == 1

    # 5. Populated schedule + hidden resize + theme refresh -> return via close_settings
    session = ClassSession(
        session_id="cls-1",
        subject="Lập trình mạng",
        course_code="012012103314",
        start_at=datetime(2026, 12, 3, 7, 30),
        end_at=datetime(2026, 12, 3, 10, 0),
        room="A.202",
        campus="CS1",
        cancelled=False,
        note="",
        period_start=1,
        period_end=3,
    )
    populated = TodayScheduleViewState(
        ScheduleLoadStatus.READY,
        snapshot=TodayScheduleSnapshot(
            schedule_date=date(2026, 12, 3),
            sessions=(session,),
            fetched_at=datetime(2026, 12, 3, 7, 0),
        ),
    )
    asyncio.run(manager.show_settings())
    schedule_comp.set_state(populated, now=datetime(2026, 12, 3, 8, 0))
    schedule_comp.refresh_theme()
    sidebar.visible = True
    sidebar_column.controls = [sidebar_title, schedule_panel]
    cards_column.controls = [card1]
    page.update()
    sidebar.visible = False
    sidebar_column.controls = []
    cards_column.controls = [schedule_panel, card1, card2]
    page.update()

    asyncio.run(manager.close_settings())
    flutter_lv = _find_control_by_id(conn.doc, cards_column._i)
    assert len(flutter_lv["controls"]) == 3
    assert _count_text_value(conn.doc, "Lập trình mạng") == 1
    assert _count_text_value(conn.doc, "Xem lịch hôm nay · 1 buổi") == 1

    # 6. Live wide <-> narrow resize on Dashboard keeps schedule strictly mutually exclusive
    sidebar.visible = True
    sidebar_column.controls = [sidebar_title, schedule_panel]
    cards_column.controls = [card1, card2]
    page.update()
    assert _count_text_value(conn.doc, "Lập trình mạng") == 1
    assert len(_find_control_by_id(conn.doc, cards_column._i)["controls"]) == 2
    assert len(_find_control_by_id(conn.doc, sidebar_column._i)["controls"]) == 2

    sidebar.visible = False
    sidebar_column.controls = []
    cards_column.controls = [schedule_panel, card1, card2]
    page.update()
    assert _count_text_value(conn.doc, "Lập trình mạng") == 1
    assert len(_find_control_by_id(conn.doc, cards_column._i)["controls"]) == 3
    assert _find_control_by_id(conn.doc, sidebar_column._i).get("controls", []) == []


def test_with_inline_schedule_is_idempotent_and_mutually_exclusive_with_wide_sidebar():
    from gui.app_controller import AppController

    ctrl = AppController.__new__(AppController)
    panel = ft.Container(content=ft.Text("Hôm nay không có lịch học"))
    c1 = ft.Container(content=ft.Text("Card 1"))
    c2 = ft.Container(content=ft.Text("Card 2"))
    ctrl.today_schedule_panel = panel

    ctrl._wide_layout = False
    assert ctrl._with_inline_schedule([c1, c2]) == [panel, c1, c2]
    # Idempotent even if caller passes a list already containing today_schedule_panel
    assert ctrl._with_inline_schedule([panel, c1, panel, c2]) == [panel, c1, c2]

    ctrl._wide_layout = True
    assert ctrl._with_inline_schedule([panel, c1, c2]) == [c1, c2]


def test_detail_switcher_and_pane_assignment_body_switcher_do_not_duplicate_on_remount():
    from gui.components.courses.activity_views import PaneAssignmentView

    page, conn = _make_flet_client_mirror()

    # 1. detail_switcher reopen after detach + grow
    detail_col = ft.Column(controls=[ft.Text("Row A")])
    detail_view = ft.Container(content=detail_col, visible=False)
    detail_view.show_loading = lambda _d: None
    empty_detail = ft.Container(expand=True, ignore_interactions=True)
    dashboard = ft.Container(content=ft.Text("Home"), visible=True)
    calendar_view = ft.Container(visible=False)
    settings_view = ft.Container(visible=False)
    settings_view.cancel_pending_load = lambda: None
    grade_view = ft.Container(visible=False)

    tab_switcher = ft.AnimatedSwitcher(content=dashboard)
    detail_switcher = ft.AnimatedSwitcher(content=empty_detail)
    main_stack = ft.Stack(controls=[tab_switcher, detail_switcher])
    controller = SimpleNamespace(
        calendar_btn=SimpleNamespace(icon_color=None),
        grades_btn=SimpleNamespace(icon_color=None),
        courses_btn=SimpleNamespace(icon_color=None),
        _dismiss_desktop_filter_menu=lambda: None,
    )
    manager = ViewManager(
        page=page,
        dashboard=dashboard,
        detail_view=detail_view,
        settings_view=settings_view,
        calendar_view=calendar_view,
        grade_overview_view=grade_view,
        controller=controller,
        view_host=main_stack,
        tab_switcher=tab_switcher,
        detail_switcher=detail_switcher,
        empty_detail=empty_detail,
    )

    page.add(main_stack)
    manager.show_detail_loading({"id": "1"})
    assert _count_text_value(conn.doc, "Row A") == 1

    asyncio.run(manager.close_detail(detail_from_calendar=False))
    detail_col.controls = [ft.Text("Row A"), ft.Text("Row B")]
    manager.show_detail_loading({"id": "2"})
    assert _count_text_value(conn.doc, "Row A") == 1
    assert _count_text_value(conn.doc, "Row B") == 1
    assert len(_find_control_by_id(conn.doc, detail_col._i)["controls"]) == 2

    # 2. PaneAssignmentView._body_switcher skeleton -> detail -> skeleton -> detail (grew)
    page2, conn2 = _make_flet_client_mirror()
    embedded_col = ft.Column(controls=[ft.Text("Status 1")])
    embedded_detail = ft.Container(content=embedded_col)
    embedded_detail.show_loading = lambda _d: None

    def _update_embedded(full_data):
        embedded_col.controls = [ft.Text(lbl) for lbl in full_data["rows"]]

    embedded_detail.update_detail = _update_embedded
    pane = PaneAssignmentView(
        detail_view=embedded_detail,
        title="Assignment 1",
        on_close=lambda: None,
    )
    page2.add(pane)
    pane.update_detail({"rows": ["Status 1"]})
    page2.update()
    assert len(_find_control_by_id(conn2.doc, embedded_col._i)["controls"]) == 1

    pane.show_loading({"title": "Assignment 2"})
    page2.update()
    pane.update_detail({"rows": ["Status 1", "Status 2"]})
    page2.update()
    assert len(_find_control_by_id(conn2.doc, embedded_col._i)["controls"]) == 2
    assert _count_text_value(conn2.doc, "Status 2") == 1


def test_set_switcher_content_same_tick_bounce_preserves_incremental_diff():
    from gui.core.flet_diff_guard import set_switcher_content

    page, conn = _make_flet_client_mirror()
    label = ft.Text("Initial")
    dash = ft.Column(controls=[label])
    other = ft.Container(content=ft.Text("Other"))
    switcher = ft.AnimatedSwitcher(content=dash)
    page.add(switcher)
    assert _count_text_value(conn.doc, "Initial") == 1

    # Bounce dash -> other -> dash in the same tick without flushing to Flutter,
    # while mutating a child inside dash; Flutter still has dash mounted so
    # incremental diff MUST still flush the child change!
    set_switcher_content(switcher, other)
    label.value = "Updated"
    set_switcher_content(switcher, dash)
    page.update()
    assert _count_text_value(conn.doc, "Updated") == 1
    assert _count_text_value(conn.doc, "Initial") == 0
