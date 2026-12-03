"""TDD regression suite for Task 11:
- ActivityStateBus & cross-warming (Spec §5.6A)
- 6 UI-thread offloads, Skeleton/SWR & THNN prefetch (Spec §5.6B)
- late_allowed copy without cutoff_date (Spec §5.6B)
- Complete logout & account-switch wipe (Red-Team #13, Spec §5.2 #6 & §5.7A #13)
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import flet as ft
import pytest

from core.courses.cache_store import CourseCacheStore
from core.courses.catalog_service import CourseCatalogService
from core.courses.models import (
    CourseAttachment,
    CourseGradeItem,
    CourseModuleItem,
    CourseSection,
    CourseSummary,
)
from core.courses.preview_cache import PreviewFileCache
from core.data_cache import DataCache
from gui.core.theme import C
from gui.core.utils import get_card_countdown


def _walk_controls(root):
    stack = [root]
    seen = set()
    while stack:
        ctrl = stack.pop()
        if ctrl is None or id(ctrl) in seen:
            continue
        seen.add(id(ctrl))
        yield ctrl
        for attr in ("content", "leading", "trailing", "title", "subtitle"):
            child = getattr(ctrl, attr, None)
            if child is not None:
                stack.append(child)
        for attr in ("controls", "actions"):
            children = getattr(ctrl, attr, None)
            if isinstance(children, (list, tuple)):
                stack.extend(children)


def _sample_course(
    course_id: int = 101,
    *,
    source: str = "courses",
    name: str = "Cấu trúc dữ liệu",
    completed_count: int = 0,
    total_trackable: int = 2,
    progress: float | None = 0.0,
) -> CourseSummary:
    return CourseSummary(
        id=course_id,
        source=source,  # type: ignore[arg-type]
        fullname=f"[HKI_2026-2027] {name} (010100{course_id})",
        shortname=f"HKI_2026-2027_010100{course_id}",
        display_name=name,
        course_code=f"010100{course_id}",
        semester_label="HKI 2026-2027",
        semester_sort_key=(2026, 3),
        completed_count=completed_count,
        total_trackable=total_trackable,
        progress=progress,
    )


def _sample_sections(
    course_id: int = 101,
    *,
    source: str = "courses",
    cmids: tuple[int, ...] = (501, 502),
    completed: tuple[int, ...] = (0, 0),
) -> list[CourseSection]:
    mods = tuple(
        CourseModuleItem(
            cmid=cid,
            instance_id=cid,
            modname="assign",
            name=f"Bài tập {cid}",
            section_id=1,
            url=f"https://{'thnn' if source == 'thnn' else 'courses'}.ut.edu.vn/mod/assign/view.php?id={cid}",
            web_url=f"https://{'thnn' if source == 'thnn' else 'courses'}.ut.edu.vn/mod/assign/view.php?id={cid}",
            completion_mode=2,
            completion_state=state,
        )
        for cid, state in zip(cmids, completed)
    )
    return [
        CourseSection(
            id=1,
            course_id=course_id,
            source=source,  # type: ignore[arg-type]
            section_num=1,
            name="Chương 1",
            modules=mods,
        )
    ]


# ---------------------------------------------------------------------------
# 1. ActivityStateBus, Cross-Warming & Epoch/Generation Gates
# ---------------------------------------------------------------------------


def test_state_bus_propagates_all_statuses_invalidates_undated_and_rejects_stale_epoch(
    tmp_path: Path,
):
    from gui.controllers.state_sync_bus import ActivityStateBus

    store = CourseCacheStore(cache_dir=tmp_path, namespace="https://courses.ut.edu.vn|alice")
    preview = PreviewFileCache(cache_dir=tmp_path / "preview")
    svc = CourseCatalogService(cache_store=store, preview_cache=preview)
    store.save_catalog([_sample_course(101, source="courses")], synced_at=1000)
    store.save_course_detail(
        "courses",
        101,
        _sample_sections(101, source="courses", cmids=(501, 502), completed=(0, 0)),
        [CourseGradeItem(id=1, item_name="BT1", grade_formatted="8.5")],
        synced_at=1000,
    )

    dated_url = "https://courses.ut.edu.vn/mod/assign/view.php?id=501"
    undated_url = "https://courses.ut.edu.vn/mod/assign/view.php?id=999"

    state = {
        "epoch": 3,
        "all_data": [
            {
                "id": "assign_501",
                "url": dated_url,
                "cmid": 501,
                "course_id": 101,
                "site_identity": "courses",
                "type": "assignment",
                "submission_status": "not_submitted",
                "details": {"status_data": {}},
            }
        ],
        "pending": {},
        "calendar_dirty": False,
    }
    invalidated_urls: list[str] = []
    persisted_snapshots: list[list[dict]] = []
    dashboard_events: list[tuple[list[dict], list[str]]] = []
    calendar_patches: list[tuple[str, str]] = []
    grades_invalidated: list[tuple[str, int]] = []
    courses_ui_patches: list[tuple[str, int, int, bool]] = []

    fake_calendar = SimpleNamespace(
        visible=True,
        patch_activity_status=lambda url, status: calendar_patches.append((url, status)) or True,
    )
    fake_courses_view = SimpleNamespace(
        apply_local_module_completion=lambda src, cid, cmid, done: (
            courses_ui_patches.append((src, cid, cmid, done)) or True
        ),
    )

    bus = ActivityStateBus(
        get_account_epoch=lambda: state["epoch"],
        get_all_data=lambda: state["all_data"],
        set_all_data=lambda items: state.__setitem__("all_data", items),
        data_lock=threading.Lock(),
        pending_updates=state["pending"],
        invalidate_detail_cache=invalidated_urls.append,
        persist_local_activities=lambda items: persisted_snapshots.append(list(items)),
        on_dashboard_updated=lambda items, ids: dashboard_events.append((list(items), list(ids))),
        calendar_view=fake_calendar,
        on_calendar_dirty=lambda: state.__setitem__("calendar_dirty", True),
        course_catalog_service=svc,
        courses_view=fake_courses_view,
        on_grades_invalidated=lambda src, cid: grades_invalidated.append((src, cid)),
    )

    # All statuses propagate cleanly: draft -> submitted -> graded -> not_submitted
    for next_status in ("draft", "submitted", "graded", "not_submitted"):
        applied = bus.publish_activity_changed(
            site_identity="courses",
            cmid=501,
            course_id=101,
            url=dated_url,
            status=next_status,
            details_patch={"grade": "9.0"} if next_status == "graded" else None,
            account_epoch=3,
        )
        assert applied is True
        assert state["all_data"][0]["submission_status"] == next_status
        assert state["pending"][dated_url][1] == next_status

    assert [s for _, s in calendar_patches] == [
        "draft",
        "submitted",
        "graded",
        "not_submitted",
    ]
    assert len(persisted_snapshots) == 4
    assert len(dashboard_events) == 4
    assert grades_invalidated == [("courses", 101)]
    # Final status was not_submitted -> completion_state reset to 0 and Courses UI patched
    assert courses_ui_patches[-1] == ("courses", 101, 501, False)
    assert courses_ui_patches[1] == ("courses", 101, 501, True)

    # Verify Courses tree progress recomputed on submitted
    bus.publish_activity_changed(
        site_identity="courses",
        cmid=501,
        course_id=101,
        url=dated_url,
        status="submitted",
        details_patch=None,
        account_epoch=3,
    )
    reloaded_detail = store.load_course_detail("courses", 101)
    assert reloaded_detail.sections[0].modules[0].completion_state == 1
    reloaded_courses, _, _ = svc.load_cached_catalog()
    assert reloaded_courses[0].completed_count == 1
    assert reloaded_courses[0].total_trackable == 2
    assert reloaded_courses[0].progress == pytest.approx(0.5)

    # Hidden calendar marks _calendar_dirty instead of patching visible controls
    fake_calendar.visible = False
    state["calendar_dirty"] = False
    bus.publish_activity_changed(
        site_identity="courses",
        cmid=501,
        course_id=101,
        url=dated_url,
        status="draft",
        details_patch=None,
        account_epoch=3,
    )
    assert state["calendar_dirty"] is True

    # Undated assignment NOT in all_data MUST STILL invalidate orchestrator detail cache
    invalidated_urls.clear()
    bus.publish_activity_changed(
        site_identity="courses",
        cmid=999,
        course_id=101,
        url=undated_url,
        status="submitted",
        details_patch=None,
        account_epoch=3,
    )
    assert invalidated_urls == [undated_url]

    # Stale account_epoch is strictly rejected with 0 side effects
    invalidated_urls.clear()
    before_status = state["all_data"][0]["submission_status"]
    stale_applied = bus.publish_activity_changed(
        site_identity="courses",
        cmid=501,
        course_id=101,
        url=dated_url,
        status="submitted",
        details_patch=None,
        account_epoch=2,
    )
    assert stale_applied is False
    assert invalidated_urls == []
    assert state["all_data"][0]["submission_status"] == before_status

    # Stale cache.generation is rejected on patch_module_completion_local & ingest_catalog_from_sync
    old_gen = store.generation
    store.set_namespace("https://courses.ut.edu.vn|bob")
    assert (
        svc.patch_module_completion_local(
            "courses", 101, 501, True, generation=old_gen
        )
        is False
    )
    assert (
        svc.ingest_catalog_from_sync(
            "courses", [_sample_course(101)], synced_at=2000.0, generation=old_gen
        )
        is False
    )


def test_bidirectional_cross_warming_and_singleflight_grades(tmp_path: Path):
    from gui.controllers.refresh_coordinator import apply_cached_course_completions

    store = CourseCacheStore(cache_dir=tmp_path, namespace="https://courses.ut.edu.vn|u1")
    preview = PreviewFileCache(cache_dir=tmp_path / "preview")

    # Seed existing THNN course + pin + portal term
    thnn_course = _sample_course(201, source="thnn", name="Tiếng Anh B1")
    store.save_catalog(
        [thnn_course],
        synced_at=1000,
        current_term_label="Học kỳ 1 năm học 2026-2027",
        portal_course_specs=[
            {"maHocPhan": "010100101", "tenMonHoc": "Cấu trúc dữ liệu", "soTinChi": 3}
        ],
    )
    store.set_pinned(thnn_course.course_key, True)
    store.set_unseen(thnn_course.course_key, True)

    grade_calls = 0
    gate = threading.Event()

    class _SlowGradesProvider:
        def fetch_courses(self):
            return []

        def fetch_course_sections(self, course_id: int):
            return []

        def fetch_course_grades(self, course_id: int):
            nonlocal grade_calls
            grade_calls += 1
            gate.wait(timeout=2.0)
            return [CourseGradeItem(id=10, item_name="Giữa kỳ", grade_formatted="9.0")]

        def download_file(self, file_url: str):
            return b""

    svc = CourseCatalogService(
        cache_store=store,
        preview_cache=preview,
        courses_provider=_SlowGradesProvider(),
    )

    # Dashboard -> Courses cross-warming preserves THNN, pins, unseen, and Portal metadata
    ok = svc.ingest_catalog_from_sync(
        "courses",
        [_sample_course(101, source="courses", name="Cấu trúc dữ liệu")],
        synced_at=2500.0,
        generation=store.generation,
    )
    assert ok is True
    courses, _, synced_at, has_portal = svc.load_cached_catalog(include_portal=True)
    by_key = {c.course_key: c for c in courses}
    assert set(by_key.keys()) == {"courses:101", "thnn:201"}
    assert by_key["thnn:201"].is_pinned is True
    assert by_key["thnn:201"].has_unseen_updates is True
    assert by_key["courses:101"].is_current_term is True
    assert by_key["courses:101"].credits == 3
    assert synced_at == 2500
    assert has_portal is True

    # Courses -> Dashboard cross-warming generalizes to BOTH courses and thnn
    items = [
        {
            "url": "https://courses.ut.edu.vn/mod/assign/view.php?id=501",
            "site_identity": "courses",
            "cmid": 501,
            "submission_status": "unknown",
        },
        {
            "url": "https://thnn.ut.edu.vn/mod/quiz/view.php?id=601",
            "site_identity": "thnn",
            "cmid": 601,
            "submission_status": "unknown",
        },
        {
            "url": "https://courses.ut.edu.vn/mod/assign/view.php?id=502",
            "site_identity": "courses",
            "cmid": 502,
            "submission_status": "not_submitted",
        },
    ]
    apply_cached_course_completions(items, {"courses": {501, 502}, "thnn": {601}})
    assert items[0]["submission_status"] == "submitted"
    assert items[1]["submission_status"] == "submitted"
    assert items[2]["submission_status"] == "not_submitted"  # never overrides known status

    # SingleFlight grade fetch coalesces concurrent callers into 1 RPC
    results: list[list[CourseGradeItem]] = []

    def _worker():
        results.append(svc.load_course_grades("courses", 101, force=True))

    t1 = threading.Thread(target=_worker)
    t2 = threading.Thread(target=_worker)
    t1.start()
    t2.start()
    time.sleep(0.05)
    gate.set()
    t1.join(timeout=3.0)
    t2.join(timeout=3.0)

    assert grade_calls == 1
    assert len(results) == 2
    assert results[0][0].grade_formatted == "9.0"
    assert results[1][0].grade_formatted == "9.0"


# ---------------------------------------------------------------------------
# 2. 6 UI-Thread Offloads, Skeleton/SWR & THNN Attachment Prefetch
# ---------------------------------------------------------------------------


def test_six_ui_thread_offloads_and_thnn_prefetch(tmp_path: Path, monkeypatch):
    from gui.app_controller import AppController
    from gui.components.detail_view import DetailView
    from gui.controllers.courses_coordinator import CoursesCoordinator
    from gui.view_models import courses_state

    # Offload 1: lru_cache(maxsize=512) on extract_readable_html_and_links + prewarm
    courses_state.extract_readable_html_and_links.cache_clear()
    sample_html = '<p>Thông báo <a href="https://courses.ut.edu.vn/mod/url/view.php?id=1">Link</a></p>'
    t1, l1 = courses_state.extract_readable_html_and_links(sample_html)
    t2, l2 = courses_state.extract_readable_html_and_links(sample_html)
    info = courses_state.extract_readable_html_and_links.cache_info()
    assert t1 == t2 and l1 == l2
    assert info.maxsize == 512
    assert info.hits >= 1
    assert hasattr(courses_state, "prewarm_sections_html_cache")

    # Offload 2: DetailView uses precomputed details["description_markdown"] without calling html_to_markdown
    import gui.core.utils as gui_utils

    page = SimpleNamespace(
        width=1000,
        height=800,
        overlay=[],
        update=Mock(),
        run_task=Mock(),
        launch_url=Mock(),
    )
    detail_view = DetailView(page, on_close=lambda: None, get_client=lambda: None)
    monkeypatch.setattr(
        gui_utils,
        "html_to_markdown",
        lambda _html: (_ for _ in ()).throw(AssertionError("html_to_markdown called on UI thread!")),
    )
    detail_view.update_detail(
        {
            "title": "Bài tập 1",
            "course": "Toán",
            "type": "assignment",
            "url": "https://courses.ut.edu.vn/mod/assign/view.php?id=11",
            "deadline": (datetime.now() + timedelta(days=2)).isoformat(),
            "submission_status": "not_submitted",
            "details": {
                "description_html": "<p>Raw HTML</p>",
                "description_markdown": "**Precomputed** markdown",
                "status_data": {"Submission status": "No attempt"},
            },
        }
    )
    md_controls = [
        c for c in _walk_controls(detail_view._content_col) if isinstance(c, ft.Markdown)
    ]
    assert md_controls and md_controls[0].value == "**Precomputed** markdown"

    # Cold DetailView.show_loading renders assignment loading skeleton
    detail_view.show_loading(
        {
            "title": "Cold Assignment",
            "course": "Toán",
            "type": "assignment",
            "url": "https://courses.ut.edu.vn/mod/assign/view.php?id=12",
            "deadline": (datetime.now() + timedelta(days=2)).isoformat(),
            "details": {},
        }
    )
    assert len(detail_view._content_col.controls) >= 1

    # Offload 3: open_attachment_bytes_in_overlay schedules record_recent async (not sync on UI thread)
    scheduled_tasks: list[tuple] = []
    record_calls: list[object] = []
    coord = CoursesCoordinator.__new__(CoursesCoordinator)
    coord._page = page
    coord._account_epoch = 1
    coord._schedule = lambda fn, *args, **kwargs: scheduled_tasks.append((fn, args, kwargs)) or True
    coord.catalog_service = SimpleNamespace(
        record_recent=lambda entry: record_calls.append(entry) or [entry]
    )
    coord.courses_view = SimpleNamespace(
        _state=SimpleNamespace(recent_items=[]),
        pop_overlay=lambda: None,
        push_overlay=lambda *_a, **_kw: None,
        toggle_pane3_expanded=lambda: None,
    )
    coord._open_entry_reader = Mock()
    course = _sample_course(101)
    mod = _sample_sections(101)[0].modules[0]
    att = CourseAttachment(
        file_name="notes.txt",
        file_url="https://courses.ut.edu.vn/pluginfile.php/1/notes.txt",
        file_size=12,
        preview_kind="text",
    )
    coord.open_attachment_bytes_in_overlay(course, mod, att, b"hello world!")
    assert record_calls == [], "record_recent must not run synchronously on UI thread"
    assert len(scheduled_tasks) == 1
    asyncio.run(scheduled_tasks[0][0](*scheduled_tasks[0][1], **scheduled_tasks[0][2]))
    assert len(record_calls) == 1

    # Offload 5: RAM-only peek_cached_* on CourseCacheStore & zero disk read on cold grade popup
    store_writer = CourseCacheStore(cache_dir=tmp_path, namespace="peek-test")
    store_writer.save_catalog([course], synced_at=100)
    store_writer.save_course_detail(
        "courses",
        101,
        sections=[],
        grades=[CourseGradeItem(id=1, item_name="Lab", grade_formatted="9.0")],
        synced_at=100,
    )
    # Warm store hits RAM directly
    assert store_writer.peek_cached_catalog() is not None
    assert store_writer.peek_cached_course_detail("courses", 101) is not None

    # Cold store never touches disk on peek_cached_*
    cold_store = CourseCacheStore(cache_dir=tmp_path, namespace="peek-test")
    monkeypatch.setattr(
        cold_store,
        "load_catalog",
        lambda: (_ for _ in ()).throw(AssertionError("Disk load_catalog called on UI thread!")),
    )
    monkeypatch.setattr(
        cold_store,
        "load_course_detail",
        lambda *_a, **_kw: (_ for _ in ()).throw(
            AssertionError("Disk load_course_detail called on UI thread!")
        ),
    )
    assert cold_store.peek_cached_catalog() is None
    assert cold_store.peek_cached_course_detail("courses", 101) is None

    ctrl = AppController.__new__(AppController)
    ctrl._course_cache_store = cold_store
    ctrl._course_catalog_service = SimpleNamespace()
    ctrl.orchestrator = SimpleNamespace(
        latest_course_grades=[],
        course_grade_monitor=SimpleNamespace(
            load_cached=lambda: (_ for _ in ()).throw(
                AssertionError("Disk course_grade_monitor.load_cached called on UI thread!")
            )
        ),
    )
    from core.academic_radar.models import CourseGradeItem as RadarGradeItem

    lookup_res = ctrl._lookup_moodle_course_grades_cached(
        RadarGradeItem(
            course_id="101",
            course_code="010100101",
            course_name="Cấu trúc dữ liệu",
            credits=3,
        ),
        "Học kỳ 1 năm học 2026-2027",
    )
    assert lookup_res.needs_async_fetch is True

    # Offload 6: DataCache.save_server_snapshot returns saved_at directly when requested
    dcache = DataCache(cache_dir=tmp_path, namespace="saved-at-test")
    saved_at = dcache.save_server_snapshot([{"id": "a1"}], return_saved_at=True)
    assert isinstance(saved_at, str) and len(saved_at) >= 10
    assert dcache.save_server_snapshot([{"id": "a2"}]) is True

    # THNN attachment prefetch enabled in CoursesCoordinator._prefetch_course_attachments_async
    fetched_sources: list[tuple[str, str]] = []
    thnn_course = _sample_course(201, source="thnn", name="Tiếng Anh B1")
    thnn_att = CourseAttachment(
        file_name="unit1.pdf",
        file_url="https://thnn.ut.edu.vn/pluginfile.php/10/unit1.pdf",
        file_size=1024,
        preview_kind="pdf",
    )
    thnn_sec = CourseSection(
        id=1,
        course_id=201,
        source="thnn",
        section_num=1,
        name="Unit 1",
        modules=(
            CourseModuleItem(
                cmid=701,
                instance_id=701,
                modname="resource",
                name="Unit 1 PDF",
                section_id=1,
                attachments=(thnn_att,),
            ),
        ),
    )
    coord_thnn = CoursesCoordinator.__new__(CoursesCoordinator)
    coord_thnn.courses_view = SimpleNamespace(
        _state=SimpleNamespace(selected_course_key=thnn_course.course_key)
    )
    coord_thnn.preview_cache = SimpleNamespace(get_cached_path=lambda *_a, **_kw: None)
    coord_thnn.catalog_service = SimpleNamespace(
        fetch_or_cache_preview_file=lambda src, url, mtime, fname: fetched_sources.append(
            (src, fname)
        )
    )
    asyncio.run(coord_thnn._prefetch_course_attachments_async(thnn_course, [thnn_sec]))
    assert fetched_sources == [("thnn", "unit1.pdf")]


# ---------------------------------------------------------------------------
# 3. late_allowed Copy Without cutoff_date
# ---------------------------------------------------------------------------


def test_late_allowed_without_cutoff_renders_clean_copy_and_no_empty_progress_bar():
    from gui.components.activity_card import ActivityCard
    from gui.components.calendar_view import CalendarView
    from gui.components.detail_view import DetailView

    now = datetime.now()
    late_item = {
        "id": "assign_late_no_cutoff",
        "title": "Bài tập nộp muộn không có cutoff",
        "course": "[HKI] Kỹ thuật lập trình",
        "type": "assignment",
        "url": "https://courses.ut.edu.vn/mod/assign/view.php?id=777",
        "deadline": (now - timedelta(days=2, hours=3)).isoformat(),
        "cutoff_date": 0,
        "late_status": "late_allowed",
        "submission_status": "not_submitted",
        "urgency": "critical",
        "details": {},
    }

    # 1. gui/core/utils.py
    label, overdue, color, prog = get_card_countdown(late_item)
    assert label == "Cho phép nộp muộn"
    assert overdue is False
    assert color == C.WARNING
    assert prog is None

    # 2. ActivityCard hides empty 0% progress bar and shows amber "Vẫn cho nộp muộn"
    card = ActivityCard(late_item, lambda _d: None)
    assert card._progress_ctrl.visible is False
    assert card._countdown_ctrl.value == "Cho phép nộp muộn"
    badge_texts = [
        c.value
        for c in _walk_controls(card._optional_rows)
        if isinstance(c, ft.Text) and isinstance(c.value, str)
    ]
    assert "Vẫn cho nộp muộn" in badge_texts

    # 3. DetailView shows clean late status label, elapsed text, and open cutoff row
    page = SimpleNamespace(
        width=900,
        height=760,
        overlay=[],
        update=Mock(),
        run_task=Mock(),
        launch_url=Mock(),
    )
    dv = DetailView(page, on_close=lambda: None, get_client=lambda: None)
    dv.show_loading(late_item)
    assert dv._countdown_label.value == "Trạng thái hạn"
    assert "Quá hạn" in dv._countdown_txt.value
    assert "Vẫn cho nộp muộn" in dv._countdown_txt.value
    assert dv._cutoff_row.visible is True
    assert dv._cutoff_txt.value == "Đang mở (Moodle không hiển thị giờ đóng)"

    dv.update_detail(late_item)
    assert dv._countdown_label.value == "Trạng thái hạn"
    assert "Quá hạn" in dv._countdown_txt.value
    assert "Vẫn cho nộp muộn" in dv._countdown_txt.value
    assert dv._cutoff_row.visible is True
    assert dv._cutoff_txt.value == "Đang mở (Moodle không hiển thị giờ đóng)"

    # 4. CalendarView._make_mini_card uses get_card_countdown (no red "Quá hạn" on late_allowed)
    cal = CalendarView.__new__(CalendarView)
    cal._on_open_detail = None
    mini_card = CalendarView._make_mini_card(cal, late_item)
    mini_texts = [
        (c.value, c.color)
        for c in _walk_controls(mini_card)
        if isinstance(c, ft.Text) and isinstance(c.value, str)
    ]
    assert ("Cho phép nộp muộn", C.WARNING) in mini_texts


# ---------------------------------------------------------------------------
# 4. Complete Logout & Account-Switch Wipe (Red-Team #13)
# ---------------------------------------------------------------------------


def test_logout_and_account_switch_wipe_keyring_pool_and_force_webview_purge(monkeypatch):
    import config
    from config import settings
    from gui.app_controller import AppController
    from gui.components.login_dialog import show_login_dialog
    from gui.components.quiz_player_view import QuizPlayerView
    from core.today_schedule import ScheduleLoadStatus, TodayScheduleViewState

    cleared_secrets = 0
    pool_resets = 0
    forced_webview_purge = False
    client_a_cleared = 0
    client_b_cleared = 0
    thnn_cleared = 0

    def _fake_clear_persisted_secrets():
        nonlocal cleared_secrets
        cleared_secrets += 1
        settings.UTH_PASSWORD = ""
        settings.MOODLE_SESSION = ""
        settings.MOODLE_WS_TOKEN = ""
        return True

    monkeypatch.setattr(config, "clear_persisted_secrets", _fake_clear_persisted_secrets)
    monkeypatch.setattr("gui.app_controller.save_settings", lambda: True)
    monkeypatch.setattr("gui.components.login_dialog.save_settings", lambda: True)

    def _make_fake_client(owner: str, on_clear):
        class _FakeKA:
            def reset_pool(self):
                nonlocal pool_resets
                pool_resets += 1

        ka = _FakeKA()
        return SimpleNamespace(
            _session_owner=owner,
            _keep_alive_handler=ka,
            _reset_keep_alive_pool=ka.reset_pool,
            clear_session=on_clear,
        )

    # --- Part A: Full Logout ---
    monkeypatch.setattr(settings, "UTH_USERNAME", "student_A")
    monkeypatch.setattr(settings, "UTH_PASSWORD", "secret_A")
    monkeypatch.setattr(settings, "MOODLE_SESSION", "enc_sess_A")

    async def _fake_clear_persisted_sessions(*, force: bool = False):
        nonlocal forced_webview_purge
        if force:
            forced_webview_purge = True
        return True

    scheduled_logout: list[tuple] = []

    def _logout_run_task(fn, *args, **kwargs):
        scheduled_logout.append((fn, args, kwargs))
        if fn is _fake_clear_persisted_sessions:
            asyncio.get_running_loop().create_task(fn(*args, **kwargs))

    ctrl_logout = AppController.__new__(AppController)
    ctrl_logout._settings_identity = ("student_A", "secret_A")
    ctrl_logout._account_epoch = 1
    ctrl_logout._portal_client = SimpleNamespace(clear_token=Mock())
    ctrl_logout._today_schedule_coordinator = SimpleNamespace(
        replace_cache=Mock(), refresh=Mock()
    )
    ctrl_logout._today_schedule_state = TodayScheduleViewState(ScheduleLoadStatus.READY)
    ctrl_logout._today_schedule_component = SimpleNamespace(set_state=Mock())
    ctrl_logout._reconcile_class_schedule_notifications = Mock()
    ctrl_logout.page = None
    ctrl_logout.quiz_player_view = SimpleNamespace(
        visible=False,
        clear_persisted_sessions=_fake_clear_persisted_sessions,
    )
    ctrl_logout._safe_run_task = _logout_run_task
    ctrl_logout.orchestrator = SimpleNamespace(
        moodle_service=SimpleNamespace(clear_all_caches=Mock()),
        clear_detail_cache=Mock(),
        _userid_cache=42,
        is_logged_in=True,
        client=_make_fake_client(
            "student_A", lambda: (nonlocal_inc("a"))
        ),
        thnn_client=_make_fake_client(
            "student_A", lambda: (nonlocal_inc("thnn"))
        ),
    )

    def nonlocal_inc(which: str):
        nonlocal client_a_cleared, client_b_cleared, thnn_cleared
        if which == "a":
            client_a_cleared += 1
        elif which == "b":
            client_b_cleared += 1
        elif which == "thnn":
            thnn_cleared += 1

    async def _run_logout():
        await AppController._handle_logout_async(ctrl_logout)
        await asyncio.sleep(0.02)

    asyncio.run(_run_logout())
    assert cleared_secrets == 1
    assert pool_resets >= 1
    assert forced_webview_purge is True
    assert client_a_cleared >= 1
    assert thnn_cleared >= 1
    assert settings.UTH_USERNAME == ""
    assert settings.MOODLE_SESSION == ""

    # --- Part B: QuizPlayerView.clear_persisted_sessions(force=True) forces teardown ---
    cleaner_args: list[bool] = []

    class _FakeCleaner:
        async def clear_sessions(self, *, force: bool = False) -> bool:
            cleaner_args.append(force)
            return True

    qpv_page = SimpleNamespace(
        width=800,
        height=600,
        services=[],
        overlay=[],
        update=Mock(),
        run_task=Mock(),
        platform=ft.PagePlatform.WINDOWS,
        web=False,
    )
    qpv = QuizPlayerView(qpv_page)
    qpv.visible = True
    qpv._player = object()
    qpv._session_cleaner = _FakeCleaner()
    qpv.force_close = Mock(
        side_effect=lambda: (setattr(qpv, "visible", False), setattr(qpv, "_player", None))
    )
    assert asyncio.run(qpv.clear_persisted_sessions(force=False)) is False
    assert cleaner_args == []
    assert asyncio.run(qpv.clear_persisted_sessions(force=True)) is True
    assert cleaner_args == [True]
    qpv.force_close.assert_called_once()

    # --- Part C: Account switch A -> B preserves freshly authenticated B session ---
    monkeypatch.setattr(settings, "UTH_USERNAME", "student_A")
    monkeypatch.setattr(settings, "UTH_PASSWORD", "secret_A")
    monkeypatch.setattr(settings, "MOODLE_SESSION", "enc_sess_A")

    events: list[str] = []
    b_session_cleared = 0
    thnn_a_cleared = 0
    pool_resets_before_switch = pool_resets
    secrets_before_switch = cleared_secrets

    class _SwitchClient:
        def __init__(self, owner: str):
            self._session_owner = owner
            self._keep_alive_handler = SimpleNamespace(reset_pool=self._reset_pool)

        def _reset_pool(self):
            nonlocal pool_resets
            pool_resets += 1
            events.append(f"reset_pool:{self._session_owner}")

        def _reset_keep_alive_pool(self):
            self._reset_pool()

        def clear_session(self):
            nonlocal b_session_cleared
            events.append(f"clear_session:{self._session_owner}")
            if self._session_owner == "student_B":
                b_session_cleared += 1
            self._session_owner = ""

        def login(self, username: str, password: str, force: bool = False):
            events.append(f"login:{username}")
            self._session_owner = username
            settings.MOODLE_SESSION = f"enc_sess_{username}"
            return True

    switch_client = _SwitchClient("student_A")
    switch_thnn = _make_fake_client(
        "student_A",
        lambda: (events.append("clear_thnn:student_A"), _inc_thnn()),
    )

    def _inc_thnn():
        nonlocal thnn_a_cleared
        thnn_a_cleared += 1

    shown_dialogs: list = []
    login_page = SimpleNamespace(
        width=400,
        show_dialog=shown_dialogs.append,
        pop_dialog=Mock(),
        update=Mock(),
        run_task=lambda cb: asyncio.get_running_loop().create_task(cb()),
    )

    ctrl_switch = AppController.__new__(AppController)
    ctrl_switch._settings_identity = ("student_A", "secret_A")
    ctrl_switch._account_epoch = 5
    ctrl_switch._portal_client = SimpleNamespace(clear_token=Mock())
    ctrl_switch._today_schedule_coordinator = SimpleNamespace(
        replace_cache=Mock(), refresh=Mock()
    )
    ctrl_switch._today_schedule_state = TodayScheduleViewState(ScheduleLoadStatus.READY)
    ctrl_switch._today_schedule_component = SimpleNamespace(set_state=Mock())
    ctrl_switch._reconcile_class_schedule_notifications = Mock()
    ctrl_switch._load_data_async = AsyncMock()
    ctrl_switch._safe_run_task = lambda fn, *a, **kw: None
    ctrl_switch.quiz_player_view = SimpleNamespace(
        visible=False,
        clear_persisted_sessions=AsyncMock(return_value=True),
    )
    ctrl_switch.orchestrator = SimpleNamespace(
        moodle_service=SimpleNamespace(clear_all_caches=Mock()),
        clear_detail_cache=Mock(),
        _userid_cache=99,
        is_logged_in=True,
        client=switch_client,
        thnn_client=switch_thnn,
    )

    # Speed up login_dialog 0.7s visual pause during test
    real_sleep = asyncio.sleep
    monkeypatch.setattr("gui.components.login_dialog.asyncio.sleep", lambda _s: real_sleep(0))

    async def _run_switch():
        await show_login_dialog(
            login_page,
            ctrl_switch.orchestrator,
            ctrl_switch._complete_login_success,
            on_before_auth=ctrl_switch._invalidate_active_webviews_before_credential_mutation,
        )
        dlg = shown_dialogs[0]
        fields = [c for c in _walk_controls(dlg) if isinstance(c, ft.TextField)]
        user_field = next(f for f in fields if not f.password)
        pw_field = next(f for f in fields if f.password)
        user_field.value = "student_B"
        pw_field.value = "secret_B"
        # Submit via password_field.on_submit (wired to on_login_click)
        await pw_field.on_submit(None)
        await real_sleep(0.05)

    asyncio.run(_run_switch())

    # Old A session & secrets wiped BEFORE B login
    assert cleared_secrets > secrets_before_switch
    assert pool_resets > pool_resets_before_switch
    assert events.index("clear_session:student_A") < events.index("login:student_B")
    # Freshly authenticated B session preserved across _complete_login_success/_teardown_account_session!
    assert switch_client._session_owner == "student_B"
    assert b_session_cleared == 0
    assert settings.MOODLE_SESSION == "enc_sess_student_B"
    # Stale THNN A session was cleared
    assert thnn_a_cleared >= 1


def test_app_controller_status_bus_calendar_patch_and_courses_tab_offloads(
    tmp_path: Path, monkeypatch
):
    from gui.app_controller import AppController
    from gui.components.calendar_view import CalendarView
    from gui.components.courses.courses_tab_view import CoursesTabView
    from flet_uth_quiz import UthQuizSessionCleaner

    # 1. UthQuizSessionCleaner.clear_sessions(force=True) payload & backward compat
    cleaner = UthQuizSessionCleaner()
    invoked: list[tuple] = []

    async def _fake_invoke(name, arguments=None, timeout=None):
        invoked.append((name, arguments, timeout))
        return True

    monkeypatch.setattr(cleaner, "_invoke_method", _fake_invoke)
    assert asyncio.run(cleaner.clear_sessions()) is True
    assert asyncio.run(cleaner.clear_sessions(force=True)) is True
    assert invoked == [
        ("clear_sessions", None, 10),
        ("clear_sessions", {"force": True}, 10),
    ]

    # 2. CoursesTabView.load_initial_async reads has_portal off-thread (never UI-thread property)
    #    and subtab 2 preserves cached grades (SWR) during refresh
    store = CourseCacheStore(cache_dir=tmp_path, namespace="courses-tab-offload")
    preview = PreviewFileCache(cache_dir=tmp_path / "preview")
    course = _sample_course(101, source="courses")
    store.save_catalog(
        [course],
        synced_at=int(time.time()),
        current_term_label="Học kỳ 1 năm học 2026-2027",
        portal_course_specs=[{"maHocPhan": "010100101", "tenMonHoc": "Cấu trúc dữ liệu", "soTinChi": 3}],
    )
    cached_grades = [CourseGradeItem(id=1, item_name="Lab 1", grade_formatted="9.5")]
    store.save_course_detail("courses", 101, _sample_sections(101), cached_grades, synced_at=int(time.time()))

    svc = CourseCatalogService(cache_store=store, preview_cache=preview)
    monkeypatch.setattr(
        CourseCatalogService,
        "has_portal_current_term",
        property(
            lambda _self: (_ for _ in ()).throw(
                AssertionError("has_portal_current_term called synchronously on UI thread!")
            )
        ),
    )
    tab = CoursesTabView(page=None, catalog_service=svc)
    asyncio.run(tab.load_initial_async())
    assert len(tab._state.courses) == 1
    assert tab._state.courses[0].is_current_term is True

    # SWR grades preservation on subtab 2 switch
    tab._state.select_course(course.course_key)
    tab._state.grades = list(cached_grades)
    seen_grades_during_render: list[int] = []
    orig_render = tab._render

    def _spy_render():
        seen_grades_during_render.append(len(tab._state.grades))
        orig_render()

    tab._render = _spy_render  # type: ignore[method-assign]
    asyncio.run(tab._on_subtab_change_async(2))
    assert seen_grades_during_render and all(n == 1 for n in seen_grades_during_render)

    # 3. AppController._on_activity_status_changed & _sync_resolved_activity_status_async
    #    route all canonical statuses + undated invalidation through ActivityStateBus
    dated_url = "https://courses.ut.edu.vn/mod/assign/view.php?id=501"
    undated_url = "https://courses.ut.edu.vn/mod/assign/view.php?id=888"
    invalidated: list[str] = []
    persisted: list[list[dict]] = []
    reconciled: list[list[str]] = []

    cal_page = SimpleNamespace(
        width=900, height=700, overlay=[], update=Mock(), run_task=Mock()
    )
    cal = CalendarView(cal_page)
    cal.visible = True
    cal.update_data(
        [
            {
                "id": "assign_501",
                "title": "BT1",
                "course": "Toán",
                "type": "assignment",
                "url": dated_url,
                "deadline": (datetime.now() + timedelta(days=1)).isoformat(),
                "submission_status": "not_submitted",
                "urgency": "warning",
            }
        ]
    )
    selected_before = cal._selected_date

    ctrl = AppController.__new__(AppController)
    ctrl._account_epoch = 7
    ctrl._data_lock = threading.Lock()
    ctrl._pending_updates = {}
    ctrl.all_data = [
        {
            "id": "assign_501",
            "title": "BT1",
            "course": "Toán",
            "type": "assignment",
            "url": dated_url,
            "cmid": 501,
            "course_id": 101,
            "site_identity": "courses",
            "submission_status": "not_submitted",
            "details": {},
        }
    ]
    ctrl.orchestrator = SimpleNamespace(invalidate_detail_cache=invalidated.append)
    ctrl._data_cache = SimpleNamespace(save_local_activities=persisted.append)
    ctrl._update_footer = Mock()
    ctrl._reconcile_activity_schedules_for_snapshot = (
        lambda _snap, changed_activity_ids=None: reconciled.append(
            list(changed_activity_ids or [])
        )
    )
    ctrl.calendar_view = cal
    ctrl._course_catalog_service = svc
    ctrl.courses_view = tab
    ctrl._safe_run_task = None  # force synchronous execution for deterministic test

    # Draft status propagates via _sync_resolved_activity_status_async (not blocked by COMPLETED gate!)
    ok_draft = asyncio.run(
        ctrl._sync_resolved_activity_status_async(
            dated_url, "draft", expected_epoch=7
        )
    )
    assert ok_draft is True
    assert ctrl.all_data[0]["submission_status"] == "draft"
    assert cal._all_data[0]["submission_status"] == "draft"
    assert cal._selected_date == selected_before

    # Undated item still invalidates orchestrator detail cache
    ctrl._on_activity_status_changed(undated_url, "submitted", expected_account_epoch=7)
    assert undated_url in invalidated
    assert len(persisted) >= 1
    assert len(reconciled) >= 1


# ---------------------------------------------------------------------------
# 5. Targeted Regressions for Review Findings #1-#5
# ---------------------------------------------------------------------------


def test_readonly_detail_open_preserves_cache_avoids_write_storm_and_filters_non_json_patch(
    tmp_path: Path,
):
    import json
    from gui.app_controller import AppController

    store = CourseCacheStore(cache_dir=tmp_path, namespace="readonly-detail-open")
    preview = PreviewFileCache(cache_dir=tmp_path / "preview")
    svc = CourseCatalogService(cache_store=store, preview_cache=preview)
    store.save_catalog([_sample_course(101, source="courses")], synced_at=1000)
    store.save_course_detail(
        "courses",
        101,
        _sample_sections(101, source="courses", cmids=(501,), completed=(1,)),
        [CourseGradeItem(id=1, item_name="BT1", grade_formatted="9.0")],
        synced_at=1000,
    )

    graded_url = "https://courses.ut.edu.vn/mod/assign/view.php?id=501"
    changing_url = "https://courses.ut.edu.vn/mod/assign/view.php?id=502"
    invalidated: list[str] = []
    persisted: list[list[dict]] = []
    reconciled: list[list[str]] = []
    shown_details: list[dict] = []

    class _NonJsonObj:
        pass

    def _fake_fetch_full_details(item: dict) -> dict:
        if item["url"] == graded_url:
            return {
                **item,
                "submission_status": "graded",
                "details": {
                    "description_html": "<p>Desc</p>",
                    "description_markdown": "Desc",
                    "prefetched_snapshot": _NonJsonObj(),
                    "status_data": {"Submission status": "Submitted for grading", "Grading status": "Graded"},
                    "grade": "9.0",
                },
            }
        return {
            **item,
            "submission_status": "graded",
            "details": {
                "description_html": "<p>New</p>",
                "description_markdown": "New",
                "prefetched_snapshot": _NonJsonObj(),
                "custom_obj": _NonJsonObj(),
                "status_data": {"Submission status": "Submitted for grading", "Grading status": "Graded"},
                "grade": "8.5",
            },
        }

    ctrl = AppController.__new__(AppController)
    ctrl._account_epoch = 1
    ctrl._detail_request_epoch = 0
    ctrl._data_lock = threading.Lock()
    ctrl._pending_updates = {}
    ctrl.all_data = [
        {
            "id": "assign_501",
            "url": graded_url,
            "cmid": 501,
            "course_id": 101,
            "site_identity": "courses",
            "type": "assignment",
            "submission_status": "graded",
            "details": {"grade": "9.0"},
        },
        {
            "id": "assign_502",
            "url": changing_url,
            "cmid": 502,
            "course_id": 101,
            "site_identity": "courses",
            "type": "assignment",
            "submission_status": "not_submitted",
            "details": {},
        },
    ]
    ctrl.calendar_view = SimpleNamespace(visible=False)
    ctrl.courses_view = SimpleNamespace(visible=False)
    ctrl._course_catalog_service = svc
    ctrl._data_cache = SimpleNamespace(save_local_activities=persisted.append)
    ctrl._update_footer = Mock()
    ctrl._reconcile_activity_schedules_for_snapshot = (
        lambda _snap, changed_activity_ids=None: reconciled.append(list(changed_activity_ids or []))
    )
    ctrl._set_selected_activity = Mock()
    ctrl._diag_screen = Mock()
    ctrl._diag_breadcrumb = Mock()
    ctrl._safe_run_task = None
    ctrl.view_manager = SimpleNamespace(
        show_detail_loading=Mock(),
        show_detail_data=shown_details.append,
        show_detail_error=Mock(),
    )
    ctrl.orchestrator = SimpleNamespace(
        fetch_full_details=_fake_fetch_full_details,
        invalidate_detail_cache=invalidated.append,
    )

    # Part A: Read-only open of already-graded card -> 0 eviction, 0 writes, grades preserved!
    asyncio.run(ctrl._show_detail_async(ctrl.all_data[0]))
    assert invalidated == []
    assert ctrl._pending_updates == {}
    assert persisted == []
    assert reconciled == []
    assert len(store.load_course_detail("courses", 101).grades) == 1

    # Part B: Opening card whose status changed not_submitted -> graded:
    #         0 detail eviction, JSON-safe details persisted (no non-JSON / bloated keys)!
    asyncio.run(ctrl._show_detail_async(ctrl.all_data[1]))
    assert invalidated == []
    assert ctrl.all_data[1]["submission_status"] == "graded"
    assert len(persisted) == 1
    persisted_details = ctrl.all_data[1]["details"]
    assert "description_html" not in persisted_details
    assert "description_markdown" not in persisted_details
    assert "prefetched_snapshot" not in persisted_details
    assert "custom_obj" not in persisted_details
    assert persisted_details["grade"] == "8.5"
    json.dumps(ctrl.all_data)  # must be strictly JSON-serializable


def test_grades_invalidation_ordering_and_force_refresh_swr(tmp_path: Path):
    from gui.components.courses.courses_tab_view import CoursesTabView
    from gui.controllers.state_sync_bus import ActivityStateBus

    events: list[str] = []
    load_calls: list[tuple[str, int, bool]] = []
    scheduled: list[tuple] = []

    class _OrderedCatalogSvc:
        cache_generation = 4

        def invalidate_course_grades(self, source: str, course_id: int, *, generation: int | None = None) -> bool:
            events.append(f"invalidate:{source}:{course_id}:{generation}")
            return True

        def load_course_grades(self, source: str, course_id: int, force: bool = False):
            load_calls.append((source, course_id, force))
            events.append(f"load_grades:force={force}")
            return [CourseGradeItem(id=2, item_name="BT1", grade_formatted="9.5")]

        def load_cached_catalog(self):
            return [_sample_course(101)], [], 1000

    svc = _OrderedCatalogSvc()
    tab = CoursesTabView(page=None, catalog_service=svc)  # type: ignore[arg-type]
    tab._state.set_courses([_sample_course(101)])
    tab._state.select_course("courses:101")
    tab._state.active_subtab = 2
    tab._state.grades = [CourseGradeItem(id=1, item_name="BT1", grade_formatted="8.0")]

    tab_scheduled: list[tuple] = []
    tab._schedule_task = lambda fn, *a, **kw: tab_scheduled.append((fn, a, kw)) or True  # type: ignore[method-assign]

    bus = ActivityStateBus(
        get_account_epoch=lambda: 1,
        get_all_data=lambda: [
            {
                "id": "assign_501",
                "url": "https://courses.ut.edu.vn/mod/assign/view.php?id=501",
                "cmid": 501,
                "course_id": 101,
                "site_identity": "courses",
                "submission_status": "submitted",
                "details": {},
            }
        ],
        set_all_data=lambda _items: None,
        course_catalog_service=svc,
        on_grades_invalidated=lambda src, cid: (
            events.append(f"notify:{src}:{cid}"),
            tab.refresh_active_course_grades_if_open(src, cid),
        ),
        schedule_async=lambda fn, *a: scheduled.append((fn, a)) or True,
    )

    bus.publish_activity_changed(
        site_identity="courses",
        cmid=501,
        course_id=101,
        url="https://courses.ut.edu.vn/mod/assign/view.php?id=501",
        status="graded",
        details_patch={"grade": "9.5"},
        account_epoch=1,
    )
    # Callback MUST NOT have raced synchronously ahead of async invalidation
    assert events == []
    assert len(scheduled) >= 1

    # Run scheduled bus tasks -> invalidation completes BEFORE on_grades_invalidated fires
    for fn, args in scheduled:
        asyncio.run(fn(*args))
    assert events == ["invalidate:courses:101:4", "notify:courses:101"]

    # refresh_active_course_grades_if_open passes force=True and preserves cached grades during SWR
    assert len(tab_scheduled) == 1
    assert tab_scheduled[0][2] == {"force": True}
    seen_grades_len: list[int] = []
    orig_render = tab._render

    def _spy_render():
        seen_grades_len.append(len(tab._state.grades))
        orig_render()

    tab._render = _spy_render  # type: ignore[method-assign]
    asyncio.run(tab_scheduled[0][0](*tab_scheduled[0][1], **tab_scheduled[0][2]))
    assert load_calls == [("courses", 101, True)]
    assert seen_grades_len and all(n >= 1 for n in seen_grades_len)
    assert tab._state.grades[0].grade_formatted == "9.5"


def test_detail_view_notify_submission_status_forwards_site_cmid_course_id_for_undated_item(
    tmp_path: Path,
):
    from core.submission_models import SubmissionSnapshot
    from gui.app_controller import AppController
    from gui.components.detail_view import DetailView

    store = CourseCacheStore(cache_dir=tmp_path, namespace="undated-pane-assign")
    preview = PreviewFileCache(cache_dir=tmp_path / "preview")
    svc = CourseCatalogService(cache_store=store, preview_cache=preview)
    store.save_catalog([_sample_course(201, source="thnn")], synced_at=1000)
    store.save_course_detail(
        "thnn",
        201,
        _sample_sections(201, source="thnn", cmids=(601, 602), completed=(0, 0)),
        [],
        synced_at=1000,
    )

    thnn_url = "https://thnn.ut.edu.vn/mod/assign/view.php?id=601"
    ctrl = AppController.__new__(AppController)
    ctrl._account_epoch = 2
    ctrl._data_lock = threading.Lock()
    ctrl._pending_updates = {}
    ctrl.all_data = []  # Undated / absent from Dashboard!
    ctrl.orchestrator = SimpleNamespace(invalidate_detail_cache=Mock())
    ctrl._data_cache = None
    ctrl._course_catalog_service = svc
    ctrl.courses_view = SimpleNamespace(apply_local_module_completion=Mock())
    ctrl.calendar_view = SimpleNamespace(visible=False)
    ctrl._safe_run_task = None

    page = SimpleNamespace(
        width=900, height=700, overlay=[], update=Mock(), run_task=Mock(), launch_url=Mock()
    )
    dv = DetailView(
        page,
        on_close=lambda: None,
        get_client=lambda: None,
        on_status_changed=ctrl._on_activity_status_changed,
    )
    dv._current_url = thnn_url
    dv._current_data = {
        "url": thnn_url,
        "site_identity": "thnn",
        "cmid": 601,
        "course_id": 201,
    }
    dv._owner_account_epoch = 2

    snap = SubmissionSnapshot(
        assignment_id=601,
        raw_status="submitted",
        can_edit=True,
        can_submit=False,
        locked=False,
        graded=False,
        submissions_enabled=True,
        submission_drafts=False,
        statement_required=False,
        maximum_file_count=5,
        maximum_file_bytes=1024 * 1024,
        accepted_file_types=(),
        remote_files=(),
        online_text="",
        online_text_format=1,
        attempt_number=0,
        submission_id=1,
        submission_modified_time=1000,
    )
    dv._notify_submission_status(snap, thnn_url, expected_account_epoch=2)

    # CourseCacheStore & Courses UI updated even though assignment was absent from all_data!
    detail = store.load_course_detail("thnn", 201)
    assert detail.sections[0].modules[0].completion_state == 1
    reloaded, _, _ = svc.load_cached_catalog()
    assert reloaded[0].completed_count == 1
    assert reloaded[0].progress == pytest.approx(0.5)
    ctrl.courses_view.apply_local_module_completion.assert_called_once_with(
        "thnn", 201, 601, True
    )

    # Cross-card isolation: after navigating to card B, background completion for card A
    # must NEVER inherit card B's site_identity/course_id/cmid.
    captured_bg: list[tuple] = []

    def _capture_cb(
        url,
        status,
        expected_account_epoch=None,
        *,
        site_identity="",
        cmid=0,
        course_id=None,
    ):
        captured_bg.append((url, status, expected_account_epoch, site_identity, cmid, course_id))

    dv._on_status_changed = _capture_cb
    dv._current_url = "https://courses.ut.edu.vn/mod/assign/view.php?id=999"
    dv._current_data = {
        "url": "https://courses.ut.edu.vn/mod/assign/view.php?id=999",
        "site_identity": "courses",
        "cmid": 999,
        "course_id": 999,
    }
    dv._notify_submission_status(snap, thnn_url, expected_account_epoch=2, course_id=201)
    dv._notify_submission_status(snap, thnn_url, expected_account_epoch=2)
    assert captured_bg == [
        (thnn_url, "Đã nộp", 2, "", 0, 201),
        (thnn_url, "Đã nộp", 2, "", 0, None),
    ]

    # Backward compat: 2-arg callback still works without TypeError
    legacy_calls: list[tuple[str, str]] = []
    dv._on_status_changed = lambda u, s: legacy_calls.append((u, s))
    dv._notify_submission_status(snap, thnn_url, expected_account_epoch=2)
    assert legacy_calls == [(thnn_url, "Đã nộp")]


def test_extract_readable_html_and_links_strips_whitespace_so_prewarm_hits_lru():
    from gui.view_models.courses_state import (
        extract_readable_html_and_links,
        prewarm_sections_html_cache,
    )

    extract_readable_html_and_links.cache_clear()
    unstripped_html = "\n  <p>Thông báo lịch thi</p>  \n"
    sec = CourseSection(
        id=1,
        course_id=101,
        source="courses",
        section_num=1,
        name="Thông báo",
        modules=(
            CourseModuleItem(
                cmid=10,
                instance_id=10,
                modname="label",
                name="Label",
                section_id=1,
                inline_html=unstripped_html,
            ),
        ),
    )
    assert prewarm_sections_html_cache([sec]) == 1
    after_prewarm = extract_readable_html_and_links.cache_info()

    text, links = extract_readable_html_and_links(unstripped_html)
    after_render = extract_readable_html_and_links.cache_info()
    assert text == "Thông báo lịch thi"
    assert links == []
    assert after_render.misses == after_prewarm.misses
    assert after_render.hits == after_prewarm.hits + 1


def test_redteam13_login_dialog_snapshots_owner_before_on_before_auth_and_quiz_cleaner_after_resolve(
    monkeypatch,
):
    import config
    from config import settings
    from gui.components.login_dialog import show_login_dialog
    from gui.components.quiz_player_view import QuizPlayerView

    # (a) login_dialog snapshots client._session_owner BEFORE on_before_auth() wipes it
    monkeypatch.setattr(settings, "UTH_USERNAME", "")  # empty settings; only RAM client owns A
    monkeypatch.setattr("gui.components.login_dialog.save_settings", lambda: True)
    call_order: list[str] = []

    def _clear_secrets():
        call_order.append("clear_persisted_secrets")
        return True

    monkeypatch.setattr(config, "clear_persisted_secrets", _clear_secrets)
    real_sleep = asyncio.sleep
    monkeypatch.setattr("gui.components.login_dialog.asyncio.sleep", lambda _s: real_sleep(0))

    class _Client:
        def __init__(self):
            self._session_owner = "student_A"

        def clear_session(self):
            call_order.append(f"clear_session:{self._session_owner}")
            self._session_owner = ""

        def _reset_keep_alive_pool(self):
            call_order.append("reset_pool")

        def login(self, username: str, password: str, force: bool = False):
            call_order.append(f"login:{username}")
            self._session_owner = username
            return True

    client = _Client()
    orch = SimpleNamespace(client=client, thnn_client=None, is_logged_in=False)
    dialogs: list = []
    page = SimpleNamespace(
        width=400,
        show_dialog=dialogs.append,
        pop_dialog=Mock(),
        update=Mock(),
        run_task=lambda _cb: None,
    )

    def _on_before_auth():
        call_order.append("on_before_auth")
        # Clears client._session_owner just like AppController._invalidate_active_webviews_before_credential_mutation!
        client.clear_session()

    async def _run():
        await show_login_dialog(
            page, orch, AsyncMock(), on_before_auth=_on_before_auth
        )
        fields = [c for c in _walk_controls(dialogs[0]) if isinstance(c, ft.TextField)]
        next(f for f in fields if not f.password).value = "student_B"
        pw = next(f for f in fields if f.password)
        pw.value = "secret_B"
        await pw.on_submit(None)

    asyncio.run(_run())
    assert "clear_persisted_secrets" in call_order
    assert call_order.index("clear_persisted_secrets") < call_order.index("login:student_B")

    # (b) QuizPlayerView._ensure_session_cleaner still works after _resolve_player_factory() runs
    cleaner_calls: list[bool] = []

    class _FakeCleaner:
        async def clear_sessions(self, *, force: bool = False) -> bool:
            cleaner_calls.append(force)
            return True

    qpv_page = SimpleNamespace(
        width=800,
        height=600,
        services=[],
        overlay=[],
        update=Mock(),
        run_task=Mock(),
        platform=ft.PagePlatform.WINDOWS,
        web=False,
    )
    monkeypatch.setattr(
        "gui.components.quiz_player_view._native_runtime_supported", lambda _p: True
    )
    monkeypatch.setattr(
        "gui.components.quiz_player_view._default_player_factory", lambda: object
    )
    # Initially simulate cleaner unavailable during __init__
    monkeypatch.setattr(
        "gui.components.quiz_player_view._default_session_cleaner_factory",
        lambda: (_ for _ in ()).throw(RuntimeError("not ready")),
    )
    qpv = QuizPlayerView(qpv_page)
    assert qpv._session_cleaner is None
    # Production open resolves _player_factory
    assert qpv._resolve_player_factory() is object
    assert qpv._player_factory is object

    # Later at logout, cleaner factory is ready -> must NOT be blocked by resolved _player_factory!
    monkeypatch.setattr(
        "gui.components.quiz_player_view._default_session_cleaner_factory",
        lambda: _FakeCleaner,
    )
    assert asyncio.run(qpv.clear_persisted_sessions(force=True)) is True
    assert cleaner_calls == [True]


