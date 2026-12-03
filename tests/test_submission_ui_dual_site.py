"""TDD tests for Task 7: Unified dual-site submission UI (DetailView, PaneAssignmentView, AppController, table)."""

from __future__ import annotations

import asyncio
from pathlib import Path
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from config import settings
from core.client import MoodleClient
from core.moodle.ports import UploadProgressEvent
from core.moodle.submission_web_gateway import WebSubmissionGateway
from core.submission_models import (
    FileMutationIntent,
    MutationOperation,
    RemoteFile,
    SubmissionSnapshot,
)
from core.use_cases.submission_workflow import (
    FinalizeSubmissionIntent,
    MutationOutcome,
    SubmissionError,
    SubmissionErrorCode,
    SubmissionMutationResult,
)
from gui.app_controller import AppController
from gui.components.courses.activity_views import PaneAssignmentView
from gui.components.detail.submission_presenter import SubmissionUiPolicy
from gui.components.detail.submitted_files_table import build_submitted_files_ui
from gui.components.detail_view import DetailView
from gui.core.theme import C


COURSES_ORIGIN = "https://courses.ut.edu.vn"
THNN_ORIGIN = "https://thnn.ut.edu.vn"


class _MockPage:
    def __init__(self) -> None:
        self.overlay: list[Any] = []
        self.controls: list[Any] = []
        self.width = 1024
        self.height = 768
        self.web = False
        self.update_calls = 0
        self.run_task_calls: list[tuple[Any, tuple[Any, ...], dict[str, Any]]] = []

    def update(self) -> None:
        self.update_calls += 1

    def run_task(self, fn: Any, *args: Any, **kwargs: Any) -> None:
        self.run_task_calls.append((fn, args, kwargs))

    def show_dialog(self, dlg: Any) -> None:
        if dlg not in self.overlay:
            self.overlay.append(dlg)
        dlg.open = True

    def pop_dialog(self) -> None:
        for dlg in reversed(self.overlay):
            if getattr(dlg, "open", False):
                dlg.open = False
                break


def _make_snapshot(**overrides: Any) -> SubmissionSnapshot:
    base: dict[str, Any] = {
        "assignment_id": 123,
        "raw_status": "draft",
        "can_edit": True,
        "can_submit": True,
        "locked": False,
        "graded": False,
        "submissions_enabled": True,
        "submission_drafts": True,
        "statement_required": False,
        "maximum_file_count": 5,
        "maximum_file_bytes": 10 * 1024 * 1024,
        "accepted_file_types": (".pdf",),
        "remote_files": (
            RemoteFile(
                name="old.pdf",
                filepath="/",
                size=0,
                mimetype="application/pdf",
                modified_time=0,
                url=f"{THNN_ORIGIN}/pluginfile.php/1/assignsubmission_file/submission_files/9/old.pdf",
            ),
        ),
        "online_text": "",
        "online_text_format": 1,
        "attempt_number": 0,
        "submission_id": 9,
        "submission_modified_time": 0,
        "file_submission_enabled": True,
        "team_submission": False,
        "has_exact_file_sizes": False,
        "view_revision": "rev-1",
        "has_timelimit_gate": False,
        "time_remaining_text": "",
        "can_remove": True,
    }
    base.update(overrides)
    return SubmissionSnapshot(**base)


def test_thnn_assignment_enabled_in_detail_view_and_workflow_factory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "MOODLE_BASE_URL", COURSES_ORIGIN)
    monkeypatch.setattr(settings, "UTH_USERNAME", "2251120001")
    monkeypatch.setattr(settings, "UTH_PASSWORD", "secret")
    monkeypatch.setattr(settings, "UTH_CREDENTIALS_ORIGIN", COURSES_ORIGIN)

    courses_client = MoodleClient(COURSES_ORIGIN)
    courses_client.ws_gate.record_ws_disabled(COURSES_ORIGIN, "enablewsdescription")
    thnn_client = MoodleClient(THNN_ORIGIN)
    thnn_client.ws_gate.record_ws_disabled(THNN_ORIGIN, "enablewsdescription")

    ctrl = AppController.__new__(AppController)
    ctrl.orchestrator = SimpleNamespace(client=courses_client, thnn_client=thnn_client)
    ctrl._notify_maintenance_from_worker = lambda *_a, **_kw: None

    wf_courses = ctrl._submission_workflow_factory(courses_client)
    wf_thnn = ctrl._submission_workflow_factory(thnn_client)

    assert wf_courses is not None
    assert wf_thnn is not None
    assert isinstance(wf_courses._gateway, WebSubmissionGateway)
    assert isinstance(wf_thnn._gateway, WebSubmissionGateway)
    assert wf_thnn.client is thnn_client

    # Dynamic client resolver picks thnn_client for THNN and courses_client for Courses
    ctrl.detail_view = SimpleNamespace(
        _current_data={
            "site_identity": "thnn",
            "url": f"{THNN_ORIGIN}/mod/assign/view.php?id=555",
        }
    )
    assert ctrl._resolve_detail_client() is thnn_client
    ctrl.detail_view._current_data = {
        "site_identity": "courses",
        "url": f"{COURSES_ORIGIN}/mod/assign/view.php?id=444",
    }
    assert ctrl._resolve_detail_client() is courses_client

    # DetailView does NOT block site_identity == "thnn" and uses can_access_web_session()
    page = _MockPage()
    view = DetailView(
        page,
        lambda: None,
        get_client=lambda: thnn_client,
        submission_workflow_factory=ctrl._submission_workflow_factory,
    )
    view.update_detail(
        {
            "title": "THNN Writing Task",
            "site_identity": "thnn",
            "url": f"{THNN_ORIGIN}/mod/assign/view.php?id=555",
            "course_id": 201,
            "type": "assignment",
            "details": {},
        }
    )
    assert "chưa được hỗ trợ" not in (view._submission_status_value.value or "").lower()
    assert len(page.run_task_calls) == 1  # Scheduled native snapshot load for THNN!


@pytest.mark.anyio
async def test_drafts_enabled_statement_required_partial_true_finalizes_without_reupload() -> None:
    page = _MockPage()
    dispatched: list[Any] = []
    saved_draft_snap = _make_snapshot(
        raw_status="draft",
        submission_drafts=True,
        can_submit=True,
        remote_files=(
            RemoteFile(
                name="old.pdf",
                filepath="/",
                size=0,
                mimetype="application/pdf",
                modified_time=0,
                url=f"{COURSES_ORIGIN}/pluginfile.php/1/assignsubmission_file/submission_files/9/old.pdf",
            ),
            RemoteFile(
                name="new.pdf",
                filepath="/",
                size=0,
                mimetype="application/pdf",
                modified_time=0,
                url=f"{COURSES_ORIGIN}/pluginfile.php/1/assignsubmission_file/submission_files/9/new.pdf",
            ),
        ),
        view_revision="rev-after-draft",
    )
    final_snap = _make_snapshot(
        raw_status="submitted",
        submission_drafts=True,
        can_submit=False,
        remote_files=saved_draft_snap.remote_files,
        view_revision="rev-final",
    )

    class _FakeTwoPhaseWorkflow:
        def mutate_files(self, target, intent, **_kwargs):
            del target
            dispatched.append(intent)
            return SubmissionMutationResult.failure(
                SubmissionError(
                    SubmissionErrorCode.STATEMENT_NOT_ACCEPTED,
                    "The submission statement must be accepted explicitly.",
                    statement_text="Tôi cam kết bài nộp này là công sức của riêng tôi.",
                ),
                saved_draft_snap,
                partial=True,
            )

        def finalize_submission(self, target, intent, **_kwargs):
            del target
            dispatched.append(intent)
            return SubmissionMutationResult.success(
                final_snap, MutationOutcome.SUBMITTED_FOR_GRADING
            )

    client = SimpleNamespace(
        moodle_site_origin=COURSES_ORIGIN,
        can_access_web_session=lambda: True,
    )
    wf = _FakeTwoPhaseWorkflow()
    view = DetailView(
        page,
        lambda: None,
        get_client=lambda: client,
        submission_workflow_factory=lambda _c: wf,
    )
    initial_snap = _make_snapshot(
        raw_status="draft",
        submission_drafts=True,
        can_submit=True,
        view_revision="rev-initial",
    )
    view.update_detail(
        {
            "title": "Draft Assign",
            "url": f"{COURSES_ORIGIN}/mod/assign/view.php?id=123",
            "course_id": 456,
            "type": "assignment",
            "details": {"prefetched_snapshot": initial_snap},
        }
    )
    view._selected_files = [
        SimpleNamespace(name="new.pdf", size=12, path=None, bytes=b"pdf-contents", mime_type="application/pdf")
    ]
    view._update_file_preview()

    # Step 1: User clicks "Tải lên & Nộp chính thức" -> mutate_files(finalize=True)
    await view._execute_file_mutation(MutationOperation.ADD, True)

    # _selected_files MUST be cleared immediately on partial=True STATEMENT_NOT_ACCEPTED!
    assert view._selected_files == []
    assert isinstance(dispatched[-1], FileMutationIntent)
    assert view._statement_confirm_dialog.open is True
    assert "công sức của riêng tôi" in view._statement_confirm_text.value

    # Step 2: User confirms statement modal -> MUST dispatch FinalizeSubmissionIntent(accept_statement=True)!
    view._statement_confirm_checkbox.value = True
    await view._confirm_statement_modal()

    assert len(dispatched) == 2
    assert isinstance(dispatched[-1], FinalizeSubmissionIntent)
    assert dispatched[-1].accept_statement is True
    assert dispatched[-1].expected_fingerprint == saved_draft_snap.fingerprint
    assert view._submission_snapshot == final_snap

    # Also verify partial=False (drafts=0): preserves _selected_files and re-dispatches FileMutationIntent
    dispatched_zero: list[Any] = []

    class _FakeDraftZeroWorkflow:
        def mutate_files(self, target, intent, **_kwargs):
            del target
            dispatched_zero.append(intent)
            if not intent.accept_statement:
                return SubmissionMutationResult.failure(
                    SubmissionError(
                        SubmissionErrorCode.STATEMENT_NOT_ACCEPTED,
                        "Statement required",
                        statement_text="Cam kết trực tiếp (drafts=0).",
                    ),
                    _make_snapshot(submission_drafts=False, can_submit=False, raw_status="new"),
                    partial=False,
                )
            return SubmissionMutationResult.success(
                _make_snapshot(submission_drafts=False, can_submit=False, raw_status="submitted"),
                MutationOutcome.SUBMISSION_SAVED,
            )

    view0 = DetailView(
        _MockPage(),
        lambda: None,
        get_client=lambda: client,
        submission_workflow_factory=lambda _c: _FakeDraftZeroWorkflow(),
    )
    view0.update_detail(
        {
            "title": "Direct Assign",
            "url": f"{COURSES_ORIGIN}/mod/assign/view.php?id=124",
            "course_id": 456,
            "type": "assignment",
            "details": {
                "prefetched_snapshot": _make_snapshot(
                    submission_drafts=False, can_submit=False, raw_status="new", remote_files=()
                )
            },
        }
    )
    view0._selected_files = [
        SimpleNamespace(name="direct.pdf", size=4, path=None, bytes=b"1234", mime_type="application/pdf")
    ]
    await view0._execute_file_mutation(MutationOperation.ADD, False)
    assert len(view0._selected_files) == 1  # Preserved for retry!
    view0._statement_confirm_checkbox.value = True
    await view0._confirm_statement_modal()
    assert len(dispatched_zero) == 2
    assert isinstance(dispatched_zero[-1], FileMutationIntent)
    assert dispatched_zero[-1].accept_statement is True


def test_prefetched_snapshot_eliminates_second_get_and_timelimit_gate_shows_webview_cta() -> None:
    page = _MockPage()
    client = SimpleNamespace(
        moodle_site_origin=COURSES_ORIGIN,
        can_access_web_session=lambda: True,
    )
    gated_snap = _make_snapshot(
        raw_status="new",
        remote_files=(),
        submission_drafts=False,
        can_submit=False,
        has_timelimit_gate=True,
    )

    policy = SubmissionUiPolicy.from_snapshot(gated_snap)
    assert policy.show_picker is False
    assert policy.show_file_actions is False
    assert "Mở trên WebView để bắt đầu tính giờ" in policy.edit_reason

    view = DetailView(
        page,
        lambda: None,
        get_client=lambda: client,
        submission_workflow_factory=lambda _c: SimpleNamespace(),
    )
    view.update_detail(
        {
            "title": "Timed Assignment",
            "url": f"{COURSES_ORIGIN}/mod/assign/view.php?id=901",
            "course_id": 456,
            "type": "assignment",
            "details": {"prefetched_snapshot": gated_snap},
        }
    )

    # Zero _async_load_submitted_files scheduled because prefetched_snapshot was consumed synchronously!
    async_load_calls = sum(
        1 for fn, _a, _kw in page.run_task_calls if fn == view._async_load_submitted_files
    )
    assert async_load_calls == 0
    assert view._pick_btn.visible is False
    assert view._timelimit_webview_btn.visible is True
    cta_text = view._submission_policy_text.value
    assert "Mở trên WebView để bắt đầu tính giờ" in cta_text

    # Started timed assignment (has_timelimit_gate=False) allows native picker + shows time remaining
    started_snap = _make_snapshot(
        raw_status="new",
        remote_files=(),
        submission_drafts=False,
        can_submit=False,
        has_timelimit_gate=False,
        time_remaining_text="25 mins 10 secs",
    )
    view.update_detail(
        {
            "title": "Started Timed Assignment",
            "url": f"{COURSES_ORIGIN}/mod/assign/view.php?id=902",
            "course_id": 456,
            "type": "assignment",
            "details": {"prefetched_snapshot": started_snap},
        }
    )
    assert view._pick_btn.visible is True
    assert view._timelimit_webview_btn.visible is False
    assert view._timelimit_remaining_banner.visible is True
    assert "25 mins 10 secs" in view._timelimit_remaining_text.value


def test_draft_warning_banner_buttons_streaming_progress_and_copy() -> None:
    page = _MockPage()
    view = DetailView(page, lambda: None)

    # Obsolete copy MUST be replaced!
    assert "Chỉ tải lên file mới; file đã nộp trước đó được giữ nguyên trên Moodle." in view._upload_mode_warning_text.value
    view._set_upload_mode(False)
    assert "Chỉ tải lên file mới; file đã nộp trước đó được giữ nguyên trên Moodle." in view._upload_mode_warning_text.value

    # Draft snapshot displays persistent amber warning banner
    draft_snap = _make_snapshot(raw_status="draft", submission_drafts=True, can_submit=True)
    view._apply_submission_snapshot(draft_snap)
    assert view._draft_warning_banner.visible is True
    assert view._finalize_btn.visible is True

    # DRAFT_SAVED outcome colored C.WARNING (never C.SAFE!)
    view._apply_mutation_result(
        SubmissionMutationResult.success(draft_snap, MutationOutcome.DRAFT_SAVED)
    )
    assert view._upload_status.color == C.WARNING

    # Selecting local files while submission_drafts=True hides standalone _finalize_btn
    # and shows "Tải lên & Nộp chính thức" + "Chỉ lưu bản nháp"
    view._selected_files = [
        SimpleNamespace(name="extra.pdf", size=1024, path="/tmp/extra.pdf", bytes=None, mime_type="application/pdf")
    ]
    view._update_file_preview()
    assert view._finalize_btn.visible is False
    assert view._submit_btn.visible is True
    assert "Tải lên & Nộp chính thức" in view._submit_btn.content.controls[1].value
    assert view._save_draft_btn.visible is True
    assert "Chỉ lưu bản nháp" in view._save_draft_btn.content.controls[1].value

    # Desktop disk-backed file creates SelectedSubmissionFile(source_path=Path(...)) without reading bytes
    sel_payloads = view._selected_submission_files()
    assert len(sel_payloads) == 1
    assert sel_payloads[0].source_path == Path("/tmp/extra.pdf")
    assert sel_payloads[0].bytes == b""

    # 2-phase progress updates (% + MB/s + Hủy enabled -> on_committing disables Hủy)
    cancel_ev = threading.Event()
    view._upload_cancel_event = cancel_ev
    view._handle_upload_progress(
        UploadProgressEvent(
            file_index=1,
            total_files=2,
            sent_bytes=640_000,
            total_bytes=1_000_000,
            speed_bps=3_800_000.0,
        )
    )
    assert view._upload_progress.value == pytest.approx(0.64)
    assert "1/2" in view._upload_status.value
    assert "64%" in view._upload_status.value
    assert "MB/s" in view._upload_status.value
    assert view._upload_cancel_btn.visible is True
    assert view._upload_cancel_btn.disabled is False

    view._handle_upload_committing()
    assert view._upload_progress.value is None
    assert view._upload_cancel_btn.disabled is True
    assert "Đang xác nhận" in view._upload_status.value

    # Account switch cancels active upload_cancel_event
    view.reset_for_account_switch()
    assert cancel_ev.is_set() is True


@pytest.mark.anyio
async def test_submitted_files_table_handles_zero_size_timecreated_and_download_button(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    page = _MockPage()
    downloaded_urls: list[str] = []
    file_url = f"{COURSES_ORIGIN}/pluginfile.php/1/assignsubmission_file/submission_files/9/report.pdf"
    client = SimpleNamespace(
        moodle_site_origin=COURSES_ORIGIN,
        download_session_file=lambda url: downloaded_urls.append(url) or b"%PDF-ok",
    )
    view = DetailView(page, lambda: None, get_client=lambda: client)
    view._submitted_files = [
        {
            "name": "report.pdf",
            "url": file_url,
            "filepath": "/",
            "size": 0,
            "timemodified": 0,
            "timecreated": 0,
        }
    ]
    build_submitted_files_ui(view, show_file_actions=True)

    # Collect all Text values inside the rendered card
    def _collect_texts(ctrl: Any) -> list[str]:
        out: list[str] = []
        if hasattr(ctrl, "value") and isinstance(ctrl.value, str):
            out.append(ctrl.value)
        if hasattr(ctrl, "content") and ctrl.content is not None:
            out.extend(_collect_texts(ctrl.content))
        if hasattr(ctrl, "controls") and ctrl.controls:
            for c in ctrl.controls:
                out.extend(_collect_texts(c))
        return out

    def _collect_tooltips(ctrl: Any) -> list[str]:
        out: list[str] = []
        tt = getattr(ctrl, "tooltip", None)
        if isinstance(tt, str):
            out.append(tt)
        if hasattr(ctrl, "content") and ctrl.content is not None:
            out.extend(_collect_tooltips(ctrl.content))
        if hasattr(ctrl, "controls") and ctrl.controls:
            for c in ctrl.controls:
                out.extend(_collect_tooltips(c))
        return out

    texts = _collect_texts(view._submitted_files_col)
    tooltips = _collect_tooltips(view._submitted_files_col)
    assert "0.0 KB" not in texts
    assert "—" in texts
    assert "Ngày tạo" not in texts
    assert any("Xem" in t or "Tải" in t for t in tooltips)

    # Triggering per-file download routes through client.download_session_file()
    view._on_download_submitted_file(0)
    assert len(page.run_task_calls) == 1
    fn, args, kwargs = page.run_task_calls[0]
    await fn(*args, **kwargs)
    assert downloaded_urls == [file_url]
    assert (tmp_path / "Downloads" / "report.pdf").read_bytes() == b"%PDF-ok"


def test_courses_coordinator_wires_account_epoch_and_open_external_and_pane_dispose() -> None:
    from core.courses.models import CourseModuleItem, CourseSummary
    from gui.controllers.courses_coordinator import CoursesCoordinator

    page = _MockPage()
    captured_dv_kwargs: dict[str, Any] = {}
    real_dv = DetailView

    def _capturing_dv(*args: Any, **kwargs: Any) -> DetailView:
        captured_dv_kwargs.update(kwargs)
        return real_dv(*args, **kwargs)

    coord = CoursesCoordinator.__new__(CoursesCoordinator)
    coord._page = page
    coord._account_epoch = 7
    coord._assignment_detail_fetcher = lambda p: p
    coord._all_assignments_provider = None
    coord._on_open_assignment = None
    coord._on_assignment_status_changed = None
    coord._submission_workflow_factory = lambda _c: None
    coord._emit_submission_telemetry = lambda *_a, **_kw: None
    coord._emit_course_activity_opened = lambda *_a, **_kw: None
    coord._handle_course_url_action = lambda *_a, **_kw: None
    coord._client_for = lambda _src: None
    coord._schedule = lambda *_a, **_kw: None
    coord.courses_view = SimpleNamespace(
        pop_overlay=lambda: None,
        push_overlay=lambda *_a, **_kw: None,
        toggle_pane3_expanded=lambda: None,
    )
    coord._open_external_url = MagicMock()

    course = CourseSummary(
        id=201,
        source="thnn",
        fullname="English 4",
        display_name="English 4",
        shortname="THNN_E4",
    )
    mod = CourseModuleItem(
        cmid=888,
        instance_id=44,
        section_id=1,
        name="Writing 1",
        modname="assign",
        url=f"{THNN_ORIGIN}/mod/assign/view.php?id=888",
    )

    import gui.controllers.courses_coordinator as cc_mod

    orig_dv = cc_mod.DetailView
    cc_mod.DetailView = _capturing_dv  # type: ignore[assignment]
    try:
        coord._handle_open_assignment(course, mod)
    finally:
        cc_mod.DetailView = orig_dv  # type: ignore[assignment]

    assert captured_dv_kwargs.get("get_account_epoch") == coord._resolve_account_epoch
    assert captured_dv_kwargs.get("on_open_external") == coord._launch_url_safe

    # PaneAssignmentView.dispose cancels active upload
    dv = DetailView(page, lambda: None, embedded_in_pane=True)
    ev = threading.Event()
    dv._upload_cancel_event = ev
    pane = PaneAssignmentView(detail_view=dv, title="W1", on_close=lambda: None)
    pane.dispose()
    assert ev.is_set() is True


@pytest.mark.anyio
async def test_review_finding5_threadsafe_progress_stale_modals_can_submit_false_and_download_dedup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    loop_thread_id = threading.get_ident()
    progress_thread_ids: list[int] = []
    commit_thread_ids: list[int] = []

    page = _MockPage()
    client = SimpleNamespace(
        moodle_site_origin=COURSES_ORIGIN,
        can_access_web_session=lambda: True,
        download_session_file=lambda _url: b"NEW-PDF-BYTES",
    )
    final_snap = _make_snapshot(raw_status="submitted", submission_drafts=False, can_submit=False)

    class _ThreadCheckingWorkflow:
        def mutate_files(
            self, target, intent, *, selected_files=(), on_progress=None, cancel_event=None, on_committing=None
        ):
            del target, intent, selected_files, cancel_event
            assert threading.get_ident() != loop_thread_id  # Runs on worker thread!
            if callable(on_progress):
                on_progress(
                    UploadProgressEvent(
                        file_index=1,
                        total_files=1,
                        sent_bytes=50,
                        total_bytes=100,
                        speed_bps=1_000_000.0,
                    )
                )
            if callable(on_committing):
                on_committing()
            return SubmissionMutationResult.success(
                final_snap, MutationOutcome.SUBMISSION_SAVED
            )

    view = DetailView(
        page,
        lambda: None,
        get_client=lambda: client,
        submission_workflow_factory=lambda _c: _ThreadCheckingWorkflow(),
    )
    orig_prog = view._handle_upload_progress
    orig_commit = view._handle_upload_committing

    def spy_prog(ev: UploadProgressEvent) -> None:
        progress_thread_ids.append(threading.get_ident())
        orig_prog(ev)

    def spy_commit() -> None:
        commit_thread_ids.append(threading.get_ident())
        orig_commit()

    view._handle_upload_progress = spy_prog  # type: ignore[method-assign]
    view._handle_upload_committing = spy_commit  # type: ignore[method-assign]

    view.update_detail(
        {
            "title": "Assign A",
            "url": f"{COURSES_ORIGIN}/mod/assign/view.php?id=123",
            "course_id": 456,
            "type": "assignment",
            "details": {
                "prefetched_snapshot": _make_snapshot(
                    raw_status="new", submission_drafts=False, can_submit=False, remote_files=()
                )
            },
        }
    )
    view._selected_files = [
        SimpleNamespace(name="a.pdf", size=4, path=None, bytes=b"1234", mime_type="application/pdf")
    ]
    await view._execute_file_mutation(MutationOperation.ADD, False)
    await asyncio.sleep(0)  # Flush call_soon_threadsafe callbacks on event loop

    assert progress_thread_ids == [loop_thread_id]
    assert commit_thread_ids == [loop_thread_id]

    # 5b. update_detail resets pending statement/finalize dialogs & actions
    view._pending_statement_action = ("finalize", "stale-fp")
    view._pending_finalize_confirm = (MutationOperation.ADD, True)
    view._statement_confirm_dialog.open = True
    view._finalize_confirm_dialog.open = True
    view.update_detail(
        {
            "title": "Assign B",
            "url": f"{COURSES_ORIGIN}/mod/assign/view.php?id=124",
            "course_id": 456,
            "type": "assignment",
            "details": {
                "prefetched_snapshot": _make_snapshot(
                    raw_status="draft",
                    submission_drafts=True,
                    can_submit=False,  # Drafts enabled, but finalize NOT allowed!
                )
            },
        }
    )
    assert view._pending_statement_action is None
    assert view._pending_finalize_confirm is None
    assert view._statement_confirm_dialog.open is False
    assert view._finalize_confirm_dialog.open is False

    # 5c. When show_save_draft=True and show_finalize=False, do NOT show "Tải lên & Nộp chính thức"
    view._selected_files = [
        SimpleNamespace(name="draft.pdf", size=4, path=None, bytes=b"1234", mime_type="application/pdf")
    ]
    view._update_file_preview()
    assert view._save_draft_btn.visible is False
    assert view._submit_btn.content.controls[1].value == "Lưu bản nháp"

    dispatched_flags: list[bool] = []

    async def spy_req(op: MutationOperation, *, finalize: bool) -> None:
        del op
        dispatched_flags.append(finalize)

    view._request_file_mutation = spy_req  # type: ignore[method-assign]
    await view._on_submit()
    assert dispatched_flags == [False]
    assert view._finalize_confirm_dialog.open is False

    # _on_submit / _on_save_draft_only guard against concurrent _is_uploading
    view._is_uploading = True
    await view._on_submit()
    await view._on_save_draft_only()
    assert dispatched_flags == [False]
    view._is_uploading = False

    # 5d. Download deduplicates colliding filenames instead of overwriting existing ~/Downloads/report.pdf
    dl_dir = tmp_path / "Downloads"
    dl_dir.mkdir(parents=True, exist_ok=True)
    (dl_dir / "report.pdf").write_bytes(b"ORIGINAL-CONTENT")
    await view._async_download_submitted_file(
        client, f"{COURSES_ORIGIN}/pluginfile.php/1/report.pdf", "report.pdf"
    )
    assert (dl_dir / "report.pdf").read_bytes() == b"ORIGINAL-CONTENT"
    assert (dl_dir / "report (1).pdf").read_bytes() == b"NEW-PDF-BYTES"

    # Stale download after navigating away does NOT overwrite new assignment's _upload_status
    view._upload_status.value = "KEEP-NEW-VIEW-STATUS"

    def slow_dl(_url: str) -> bytes:
        view._view_generation += 1
        return b"STALE"

    stale_client = SimpleNamespace(download_session_file=slow_dl)
    await view._async_download_submitted_file(
        stale_client, f"{COURSES_ORIGIN}/pluginfile.php/1/old.pdf", "old.pdf"
    )
    assert view._upload_status.value != "Đã tải xuống: old.pdf"


def _extract_status_section_rows(view: DetailView) -> list[tuple[str, Any]]:
    """Return [(label_text, value_control), ...] from DetailView's 'TRẠNG THÁI' section."""
    for section in view._content_col.controls:
        col = getattr(section, "content", None)
        if col is None or not getattr(col, "controls", None):
            continue
        header = col.controls[0]
        if getattr(header, "value", None) == "TRẠNG THÁI" and len(col.controls) >= 2:
            card = col.controls[1]
            inner_col = getattr(card, "content", None)
            out: list[tuple[str, Any]] = []
            for row in getattr(inner_col, "controls", []) or []:
                ctrls = getattr(row, "controls", None)
                if ctrls and len(ctrls) >= 2:
                    out.append((str(getattr(ctrls[0], "value", "")), ctrls[1]))
            return out
    return []


def test_detail_view_and_pane_assignment_view_clean_metadata_rows_en_vi_and_stale_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "MOODLE_BASE_URL", COURSES_ORIGIN)
    monkeypatch.setattr(settings, "UTH_USERNAME", "2251120001")
    monkeypatch.setattr(settings, "UTH_PASSWORD", "secret")
    monkeypatch.setattr(settings, "UTH_CREDENTIALS_ORIGIN", COURSES_ORIGIN)

    page = _MockPage()
    client = MoodleClient(COURSES_ORIGIN)
    view = DetailView(
        page,
        on_close=lambda: None,
        get_client=lambda: client,
        submission_workflow_factory=lambda _c: MagicMock(),
    )
    pane = PaneAssignmentView(
        detail_view=view,
        title="Báo cáo đồ án cuối kỳ",
        on_close=lambda: None,
    )

    # 1. Exact screenshot-1 reproduction: stale pre-fix cache + EN live HTML merged
    submitted_snap = _make_snapshot(
        assignment_id=701,
        raw_status="submitted",
        can_edit=True,
        can_submit=False,
        submission_drafts=False,
        remote_files=(
            RemoteFile(
                name="Link repo dự án.txt",
                filepath="/",
                size=0,
                mimetype="text/plain",
                modified_time=0,
                url=f"{COURSES_ORIGIN}/pluginfile.php/10/assignsubmission_file/submission_files/701/Link%20repo%20d%E1%BB%B1%20%C3%A1n.txt",
            ),
            RemoteFile(
                name="UTHelper-Bao-cao-tong-ket-cuoi-ky.pdf",
                filepath="/",
                size=0,
                mimetype="application/pdf",
                modified_time=0,
                url=f"{COURSES_ORIGIN}/pluginfile.php/10/assignsubmission_file/submission_files/701/UTHelper-Bao-cao-tong-ket-cuoi-ky.pdf",
            ),
        ),
    )
    pane.update_detail(
        {
            "title": "Báo cáo đồ án cuối kỳ",
            "url": f"{COURSES_ORIGIN}/mod/assign/view.php?id=701",
            "course_id": 10,
            "type": "assignment",
            "deadline": "2026-12-03T09:07:00",
            "details": {
                "open_time": "Wednesday, 3 December 2025, 12:00 AM",
                "prefetched_snapshot": submitted_snap,
                "status_data": {
                    "Trạng thái nộp bài": "Submitted for grading",
                    "Due": "Thursday, 3 December 2026, 9:07 AM",
                    "Submission status": "Submitted for grading",
                    "Grading status": "Not graded",
                    "Time remaining": "Assignment was submitted 3 hours 6 mins early",
                    "Last modified": "Thursday, 3 December 2026, 6:01 AM",
                    "File submissions": "Link repo dự án.txt 3 December 2026, 6:01 AM UTHelper-Bao-cao-tong-ket-cuoi-ky.pdf 3 December 2026, 5:59 AM",
                },
            },
        }
    )
    rows_en = _extract_status_section_rows(view)
    labels_en = [lbl for lbl, _ctrl in rows_en]
    assert labels_en.count("Trạng thái nộp bài") == 1
    assert "Due" not in labels_en
    assert "Bài nộp" not in labels_en
    assert "File submissions" not in labels_en
    assert labels_en == ["Trạng thái nộp bài", "Trạng thái chấm", "Sửa lần cuối"]
    row_map_en = dict(rows_en)
    assert row_map_en["Trạng thái nộp bài"] is view._submission_status_value
    assert view._submission_status_value.value == "Đã nộp, chờ chấm"
    assert view._submission_status_value.color == C.SAFE
    assert row_map_en["Trạng thái chấm"].value == "Chưa chấm"
    assert row_map_en["Sửa lần cuối"].value == "Thứ Năm, 03/12/2026 • 06:01"

    # 2. Exact screenshot-2 & VI unsubmitted reproduction: VI "Không có bài nộp" MUST be CRITICAL (red), not SAFE (green)
    unsubmitted_snap = _make_snapshot(
        assignment_id=702,
        raw_status="new",
        can_edit=True,
        can_submit=False,
        submission_drafts=False,
        remote_files=(),
    )
    view.update_detail(
        {
            "title": "Nộp bài tập tuần 10",
            "url": f"{COURSES_ORIGIN}/mod/assign/view.php?id=702",
            "course_id": 10,
            "type": "assignment",
            "deadline": "2027-01-24T23:59:00",
            "details": {
                "prefetched_snapshot": unsubmitted_snap,
                "status_data": {
                    "Trạng thái nộp bài": "Không có bài nộp",
                    "Đến hạn": "Chủ Nhật, 24 Tháng 1 2027, 11:59 PM",
                    "Trạng thái bài nộp": "Không có bài nộp",
                    "Trạng thái chấm điểm": "Chưa chấm điểm",
                    "Chỉnh sửa lần cuối": "03/12/2026 06:01",
                    "Tệp tin đã nộp": "Bai_lam.pdf 3/12/2026",
                    "Văn bản trực tuyến": "Nội dung",
                    "Nhận xét bài nộp": "Bình luận (0)",
                },
            },
        }
    )
    rows_vi = _extract_status_section_rows(view)
    labels_vi = [lbl for lbl, _ctrl in rows_vi]
    assert labels_vi.count("Trạng thái nộp bài") == 1
    assert "Trạng thái bài nộp" not in labels_vi
    assert "Đến hạn" not in labels_vi
    assert "Tệp tin đã nộp" not in labels_vi
    assert "Văn bản trực tuyến" not in labels_vi
    assert "Nhận xét bài nộp" not in labels_vi
    assert labels_vi == ["Trạng thái nộp bài", "Trạng thái chấm", "Sửa lần cuối"]
    assert dict(rows_vi)["Sửa lần cuối"].value == "03/12/2026 06:01"
    assert view._submission_status_value.value == "Không có bài nộp"
    assert view._submission_status_value.color == C.CRITICAL

    # 3. Draft status colored WARNING (not CRITICAL) + prefetched_snapshot NOT clobbered when status_data is empty
    draft_snap = _make_snapshot(
        assignment_id=703,
        raw_status="draft",
        can_edit=True,
        can_submit=True,
        submission_drafts=True,
    )
    view.update_detail(
        {
            "title": "Draft Empty StatusData",
            "url": f"{COURSES_ORIGIN}/mod/assign/view.php?id=703",
            "course_id": 10,
            "type": "assignment",
            "details": {
                "prefetched_snapshot": draft_snap,
                "status_data": {},
            },
        }
    )
    rows_draft_empty = _extract_status_section_rows(view)
    assert [lbl for lbl, _ in rows_draft_empty] == ["Trạng thái nộp bài"]
    assert view._submission_status_value.value == "Bản nháp"
    assert view._submission_status_value.color == C.WARNING

    # 4. Authoritative prefetched_snapshot ("submitted") is NOT overwritten by stale status_data ("No submission")
    view.update_detail(
        {
            "title": "Stale StatusData vs Fresh Snapshot",
            "url": f"{COURSES_ORIGIN}/mod/assign/view.php?id=704",
            "course_id": 10,
            "type": "assignment",
            "details": {
                "prefetched_snapshot": submitted_snap,
                "status_data": {
                    "Trạng thái nộp bài": "No submission",
                    "Grading status": "Not graded",
                },
            },
        }
    )
    assert view._submission_status_value.value == "Đã nộp"
    assert view._submission_status_value.color == C.SAFE

    # 5. Draft in status_data without snapshot -> colored WARNING
    view.update_detail(
        {
            "title": "Draft StatusData Only",
            "url": f"{COURSES_ORIGIN}/mod/assign/view.php?id=705",
            "course_id": 10,
            "type": "assignment",
            "details": {
                "status_data": {
                    "Submission status": "Draft (not submitted)",
                },
            },
        }
    )
    assert view._submission_status_value.value == "Bản nháp (chưa nộp)"
    assert view._submission_status_value.color == C.WARNING

    # 6. Quiz metadata rows (EN & VI): no Due/Closed, no Trạng thái nộp bài, no duplicate KẾT QUẢ + Điểm
    view.update_detail(
        {
            "title": "Quiz Chương 1-2",
            "url": f"{COURSES_ORIGIN}/mod/quiz/view.php?id=801",
            "course_id": 10,
            "type": "quiz",
            "details": {
                "status_data": {
                    "KẾT QUẢ": "8.50 / 10.00",
                    "Due": "Sunday, 24 January 2027, 11:59 PM",
                    "Closed": "Sunday, 24 January 2027, 11:59 PM",
                    "Đóng lúc": "Chủ Nhật, 24 Tháng 1 2027, 11:59 PM",
                    "Submission status": "Finished",
                    "Trạng thái": "Đã hoàn thành",
                    "Số lần đã làm": "1",
                    "Điểm": "8.50 / 10.00",
                },
            },
        }
    )
    rows_quiz = _extract_status_section_rows(view)
    labels_quiz = [lbl for lbl, _ in rows_quiz]
    assert "Due" not in labels_quiz
    assert "Closed" not in labels_quiz
    assert "Đóng lúc" not in labels_quiz
    assert "Trạng thái nộp bài" not in labels_quiz
    assert "KẾT QUẢ" not in labels_quiz
    assert labels_quiz.count("Điểm") == 1
    assert labels_quiz == ["Trạng thái", "Số lần đã làm", "Điểm"]

    # Quiz with ONLY Tier-2 KẾT QUẢ (before HTML detail arrives) shows single clean Điểm row
    view.update_detail(
        {
            "title": "Quiz Tier2 Only",
            "url": f"{COURSES_ORIGIN}/mod/quiz/view.php?id=802",
            "course_id": 10,
            "type": "quiz",
            "details": {
                "status_data": {
                    "KẾT QUẢ": "9.00",
                },
            },
        }
    )
    rows_quiz_t2 = _extract_status_section_rows(view)
    assert [lbl for lbl, _ in rows_quiz_t2] == ["Điểm"]
    assert rows_quiz_t2[0][1].value == "9"
