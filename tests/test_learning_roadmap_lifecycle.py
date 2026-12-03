"""Regression coverage for the roadmap's account and navigation boundaries."""
import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import flet as ft
import pytest

from core.learning_roadmap.planner import PlanState
from core.learning_roadmap.service import (
    SOURCE_NONE,
    LearningRoadmapService,
    RoadmapLoadResult,
)
from core.portal_client import PortalAuthenticationError, PortalClient
from gui.app_controller import AppController
from gui.components.courses.adaptive_nav import AdaptiveNavShell, NAV_DESTINATIONS
from gui.components.learning_roadmap_view import LearningRoadmapView
from tests.test_learning_roadmap import FakePortal, bundle


@pytest.mark.parametrize("status", [401, 403])
def test_rejected_session_removes_cached_data(tmp_path, status):
    client = SimpleNamespace(fetch_roadmap_bundle=Mock(return_value=bundle()))
    cache = tmp_path / "account.json"
    service = LearningRoadmapService(cache, client)
    assert service.load("student", "password").snapshot is not None
    assert cache.exists()
    client.fetch_roadmap_bundle.side_effect = PortalAuthenticationError(status)

    result = service.load("student", "wrong", force_refresh=True)

    assert result.snapshot is None
    assert result.source == SOURCE_NONE
    assert not cache.exists()


def test_logout_prevents_inflight_fetch_from_recreating_cache(tmp_path):
    started = threading.Event()
    finish = threading.Event()

    def fetch(*_):
        started.set()
        assert finish.wait(5)
        return bundle()

    cache = tmp_path / "account.json"
    service = LearningRoadmapService(
        cache, SimpleNamespace(fetch_roadmap_bundle=fetch)
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(service.load, "student", "password")
        try:
            assert started.wait(5)
            service.clear_cache()
        finally:
            finish.set()
        future.result(timeout=5)
    assert not cache.exists()


@pytest.mark.parametrize("status", [401, 403])
def test_portal_auth_rejection_stops_at_first_endpoint_and_clears_token(status):
    portal = FakePortal({"hoctap/chuongtrinhkhung": status})
    client = PortalClient("https://portal.ut.edu.vn/api/v1", opener=portal)
    with pytest.raises(PortalAuthenticationError):
        client.fetch_roadmap_bundle("student", "password")
    assert portal.calls == ["user/login", "hoctap/chuongtrinhkhung"]
    assert not client._cached_token("student")


@pytest.mark.parametrize("status", [401, "403"])
def test_json_auth_rejection_also_stops_bundle(status):
    portal = FakePortal({
        "hoctap/chuongtrinhkhung": {"success": False, "status": status}
    })
    client = PortalClient("https://portal.ut.edu.vn/api/v1", opener=portal)
    with pytest.raises(PortalAuthenticationError):
        client.fetch_roadmap_bundle("student", "password")
    assert portal.calls == ["user/login", "hoctap/chuongtrinhkhung"]
    assert not client._cached_token("student")


@pytest.mark.parametrize("interrupted_path", ["user/login", "hoctap/chuongtrinhkhung"])
def test_account_change_aborts_bundle_without_logging_old_account_in_again(interrupted_path):
    portal = FakePortal()

    def opener(request, timeout=None):
        result = portal(request, timeout)
        if portal.calls[-1] == interrupted_path:
            client.clear_token()
        return result

    client = PortalClient("https://portal.ut.edu.vn/api/v1", opener=opener)
    with pytest.raises(PortalAuthenticationError):
        client.fetch_roadmap_bundle("student", "password")
    assert portal.calls[-1] == interrupted_path
    assert portal.logins == 1
    assert not client._cached_token("student")


def test_demo_roadmap_uses_only_local_data(monkeypatch):
    opener = Mock(side_effect=AssertionError("Demo must not contact Portal"))
    client = PortalClient("https://portal.ut.edu.vn/api/v1", opener=opener)
    verify = Mock()
    monkeypatch.setattr(client, "_verify_demo_credentials", verify)

    result = client.fetch_roadmap_bundle("uthelper_demo", "test-placeholder")

    verify.assert_called_once_with("uthelper_demo", "test-placeholder")
    opener.assert_not_called()
    assert result["bodies"]["curriculum"]
    assert result["transcript"]


@pytest.mark.parametrize("raw", [True, "true", "True"])
def test_semester_expansion_accepts_boolean_and_string_events(raw):
    body = ft.Column([ft.Text("Course")])
    tile = LearningRoadmapView._expansion(
        ft.Text("Semester"), None, None, body, False
    ).content
    tile.update = Mock()
    tile.on_change(SimpleNamespace(data=raw, control=tile))
    assert tile.controls == [body]
    tile.on_change(SimpleNamespace(data=False, control=tile))
    assert tile.controls == []


def test_reset_removes_previous_accounts_plan_and_dialog():
    view = LearningRoadmapView()
    view._plan_state = PlanState(target="2027-2")
    view._plan = object()
    view._plan_box.controls = [ft.Text("Previous student's plan")]
    view._show_dialog(ft.AlertDialog(title=ft.Text("Previous account")))
    view.reset()
    assert view._plan_state == PlanState()
    assert view._plan is None
    assert view._plan_box.controls == []
    assert view._dialog is None
    assert view._snapshot is None
    assert view.visible is False


def test_reset_keeps_mounted_switcher_child_visible_until_navigation_replaces_it():
    view = LearningRoadmapView()
    view.show_loading()
    switcher = ft.AnimatedSwitcher(content=view)
    view.reset()
    assert switcher.content.visible is True
    assert view._plan_box.controls == []
    assert view._list.controls == []


def test_home_navigation_from_roadmap_reaches_dashboard():
    controller = AppController.__new__(AppController)
    controller._current_section = lambda: "roadmap"
    controller._dismiss_desktop_filter_menu = Mock()
    controller._close_roadmap = AsyncMock()
    controller._sync_rail_active = Mock()
    controller._diag_screen = Mock()
    controller.view_manager = SimpleNamespace(show_dashboard=Mock())
    asyncio.run(controller._rail_navigate("home"))
    controller._close_roadmap.assert_awaited_once()
    controller.view_manager.show_dashboard.assert_called_once()
    controller._diag_screen.assert_called_once_with("home")


def test_roadmap_is_a_child_of_grades_in_both_navigation_layouts():
    assert [item.key for item in NAV_DESTINATIONS] == [
        "home", "courses", "calendar", "grades", "settings"
    ]
    nav = AdaptiveNavShell(on_navigate=Mock())
    for width in (390, 1200):
        nav.apply_width(width)
        nav.set_active("roadmap")
        assert nav.bar.selected_index == nav.rail.selected_index == 3


def test_controller_uses_separate_cache_files_for_each_account(monkeypatch, tmp_path):
    import config

    monkeypatch.setattr(config, "get_data_dir", lambda: tmp_path)
    monkeypatch.setattr(config.settings, "UTH_PASSWORD", "password")
    controller = AppController.__new__(AppController)
    controller._account_epoch = 1
    controller._diag_screen = Mock()
    controller._diag_breadcrumb = Mock()
    controller._sync_rail_active = Mock()
    controller._portal_client = SimpleNamespace(
        fetch_roadmap_bundle=Mock(return_value=bundle())
    )
    controller.roadmap_view = SimpleNamespace(visible=True, set_plan_owner=Mock())
    controller.view_manager = SimpleNamespace(
        show_roadmap_loading=Mock(), show_roadmap_result=Mock()
    )
    monkeypatch.setattr(config.settings, "UTH_USERNAME", "student-a")
    asyncio.run(controller._show_roadmap())
    first = next(tmp_path.glob("learning_roadmap_cache_*.json"))
    monkeypatch.setattr(config.settings, "UTH_USERNAME", "student-b")
    asyncio.run(controller._show_roadmap())
    second = next(tmp_path.glob("learning_roadmap_cache_*.json"))
    assert second != first
    assert not first.exists()
    controller.roadmap_view.set_plan_owner.assert_called_with("student-b")


@pytest.mark.parametrize("interruption", ["account", "navigation", "newer_request"])
def test_late_roadmap_response_does_not_replace_current_screen(
    monkeypatch, tmp_path, interruption
):
    import config
    import gui.app_controller as module

    monkeypatch.setattr(config, "get_data_dir", lambda: tmp_path)
    monkeypatch.setattr(config.settings, "UTH_USERNAME", "student")
    monkeypatch.setattr(config.settings, "UTH_PASSWORD", "password")
    controller = AppController.__new__(AppController)
    controller._account_epoch = 1
    controller._diag_screen = Mock()
    controller._diag_breadcrumb = Mock()
    controller._sync_rail_active = Mock()
    controller.roadmap_view = SimpleNamespace(visible=True, set_plan_owner=Mock())
    controller.view_manager = SimpleNamespace(
        show_roadmap_loading=Mock(), show_roadmap_result=Mock()
    )

    async def delayed(*_, **__):
        if interruption == "account":
            controller._account_epoch += 1
        elif interruption == "navigation":
            controller.roadmap_view.visible = False
        else:
            controller._roadmap_request_epoch += 1
        return RoadmapLoadResult(None, SOURCE_NONE, datetime.now())

    monkeypatch.setattr(module.asyncio, "to_thread", delayed)
    asyncio.run(controller._show_roadmap())
    controller.view_manager.show_roadmap_result.assert_not_called()
    controller.roadmap_view.set_plan_owner.assert_not_called()
