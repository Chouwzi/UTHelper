import os
from pathlib import Path
import re
import sys
import threading
from collections.abc import Mapping
from typing import Any, Optional
from urllib.parse import parse_qsl, urlsplit

# Patch path for direct execution / Flet preview compatibility
_project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

import flet as ft
import asyncio
import inspect
import logging
from collections import Counter
import platform_utils
from config import settings
from core.demo_sandbox import is_demo_account
from gui.core.theme import C, refresh_semantic_control_colors, semantic_palette
from gui.core.utils import (
    DEMO_LMS_WEBVIEW_GUARD_MESSAGE,
    clean_course_name,
    format_deadline,
    get_card_countdown,
    get_urgency_badge,
    is_late_submission_active,
    is_uth_lms_url,
)
from gui.components.courses._shared import build_assignment_loading_skeleton
from gui.components.detail.submitted_files_table import build_submitted_files_ui
from gui.components.detail.submission_presenter import (
    SubmissionUiPolicy,
    mutation_message,
)
from core.submission_models import (
    FileIdentity,
    FileMutationIntent,
    MutationOperation,
    RemoteFile,
    SelectedFile,
    SubmissionSnapshot,
    normalize_filepath,
)
from core.moodle.ports import UploadProgressEvent
from core.moodle_sites import moodle_site_from_origin, moodle_site_from_url
from core.activity_status import normalize_submission_status
from core.url_validation import validate_https_url
from core.use_cases.submission_workflow import (
    FinalizeSubmissionIntent,
    MutationOutcome,
    SelectedSubmissionFile,
    SubmissionErrorCode,
    SubmissionMutationResult,
    SubmissionTarget,
)
from gui.components.in_app_webview import InAppWebViewDialog

logger = logging.getLogger(__name__)

_STATUS_TRANSLATIONS = {
    "No submissions have been made yet": "Chưa nộp bài",
    "Nothing has been submitted for this assignment": "Chưa nộp bài",
    "No submission": "Chưa nộp",
    "No submissions": "Chưa nộp",
    "Not submitted": "Chưa nộp",
    "not_submitted": "Chưa nộp",
    "Submitted for grading": "Đã nộp, chờ chấm",
    "submitted": "Đã nộp",
    "Draft (not submitted)": "Bản nháp (chưa nộp)",
    "draft": "Bản nháp",
    "Not graded": "Chưa chấm",
    "Graded": "Đã chấm",
    "graded": "Đã chấm",
    "No attempt": "Chưa thực hiện",
    "Finished": "Đã hoàn thành",
    "In progress": "Đang thực hiện",
    "in_progress": "Đang thực hiện",
    "Not yet open": "Chưa mở",
    "not_opened": "Chưa mở",
    "This submission is being graded": "Đang chấm bài",
    "Reopened": "Được mở lại",
    "reopened": "Được mở lại",
    "abandoned": "Chưa hoàn thành",
    "This assignment does not require you to submit anything online": "Không yêu cầu nộp trực tuyến",
    "not_required": "Không yêu cầu nộp trực tuyến",
}
_STATUS_TRANSLATIONS_CF = {
    k.casefold(): v for k, v in _STATUS_TRANSLATIONS.items()
}


def _translate_status(text: str) -> str:
    """Translate common Moodle English status strings to Vietnamese."""
    if not text:
        return text
    cleaned = " ".join(str(text).strip().split())
    if cleaned in _STATUS_TRANSLATIONS:
        return _STATUS_TRANSLATIONS[cleaned]
    cleaned_cf = cleaned.casefold()
    if cleaned_cf in _STATUS_TRANSLATIONS_CF:
        return _STATUS_TRANSLATIONS_CF[cleaned_cf]
    # Partial match for 'remaining' → 'còn lại'
    if "remaining" in cleaned_cf:
        return cleaned.replace("remaining", "còn lại").replace("Remaining", "còn lại")
    return text


# Also translate status keys (keep 'Grade', 'Điểm', 'Chấm điểm' distinct)
_KEY_TRANSLATIONS = {
    "Submission status": "Trạng thái nộp bài",
    "Trạng thái bài nộp": "Trạng thái nộp bài",
    "Grading status": "Trạng thái chấm",
    "Trạng thái chấm điểm": "Trạng thái chấm",
    "Time remaining": "Thời gian còn lại",
    "Last modified": "Sửa lần cuối",
    "Lần sửa đổi cuối": "Sửa lần cuối",
    "Chỉnh sửa lần cuối": "Sửa lần cuối",
    "Sửa đổi lần cuối": "Sửa lần cuối",
    "Attempts allowed": "Số lần cho phép",
    "File submissions": "Bài nộp",
    "Grading method": "Phương pháp chấm",
    "Cut-off date": "Hạn cuối",
    "Group": "Nhóm",
    "Submission group": "Nhóm nộp bài",
    "Attempt number": "Lần nộp thứ",
    "Feedback comments": "Nhận xét của giảng viên",
    "Graded on": "Chấm lúc",
    "Graded by": "Người chấm",
}
_KEY_TRANSLATIONS_CF = {
    k.casefold(): v for k, v in _KEY_TRANSLATIONS.items()
}


def _translate_key(key: str) -> str:
    cleaned = " ".join(str(key).strip().rstrip(":").split())
    if cleaned in _KEY_TRANSLATIONS:
        return _KEY_TRANSLATIONS[cleaned]
    return _KEY_TRANSLATIONS_CF.get(cleaned.casefold(), cleaned or key)


_SKIP_STATUS_KEYS_CF: frozenset[str] = frozenset(
    {
        "online text",
        "văn bản trực tuyến",
        "submission comments",
        "nhận xét bài nộp",
        "bình luận bài nộp",
        "đăng tải các bình luận.",
        "time remaining",
        "thời gian còn lại",
        "mở từ",
        "opened",
        "opens",
        "đã mở",
        "due",
        "due date",
        "đến hạn",
        "tới hạn",
        "hạn chót",
        "closed",
        "closes",
        "đã đóng",
        "đóng",
        "đóng lúc",
        "file submissions",
        "bài nộp",
        "nộp tập tin",
        "nộp tệp tin",
        "các tệp đã nộp",
        "tập tin đã nộp",
        "tệp tin đã nộp",
        "file nộp",
    }
)
_SUBMISSION_STATUS_KEYS_CF: frozenset[str] = frozenset(
    {
        "submission status",
        "trạng thái bài nộp",
        "trạng thái nộp bài",
    }
)


def _resolve_submission_status_color(raw_val: str, translated_val: str) -> str:
    """Resolve semantic color for submission status without EN/VI substring traps."""
    raw_cf = " ".join(str(raw_val or "").strip().casefold().split())
    if raw_cf in {"reopened", "được mở lại", "đã mở lại"}:
        return C.WARNING
    norm = normalize_submission_status(raw_val)
    if norm == "unknown":
        norm = normalize_submission_status(translated_val)
    if norm in {"submitted", "graded"}:
        return C.SAFE
    if norm in {"draft", "in_progress"}:
        return C.WARNING
    if norm in {"not_required", "not_opened"}:
        return C.TEXT_SECONDARY
    if norm in {"not_submitted", "overdue", "abandoned"}:
        return C.CRITICAL
    val_cf = f"{raw_cf} {str(translated_val or '').casefold()}"
    if any(
        tok in val_cf
        for tok in ("đã nộp", "đã chấm", "đã hoàn thành", "submitted", "finished", "graded")
    ) and not any(tok in val_cf for tok in ("chưa", "không", "no ", "not ")):
        return C.SAFE
    return C.CRITICAL


def _format_grade_for_display(text: str) -> str:
    """Remove fractional padding and use a decimal comma without rounding."""
    grade = text.strip()
    if not re.fullmatch(r"[+-]?[0-9]+[.,][0-9]+", grade):
        return text
    return grade.rstrip("0").rstrip(".,").replace(".", ",")


_UNAMBIGUOUS_TIMESTAMP_RE = re.compile(
    r"(?:\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b"
    r"|^\d{4}-\d{2}-\d{2}(?:[T\s]\d{2}:\d{2})?)",
    re.IGNORECASE,
)


def _format_metadata_timestamp(text: str) -> str:
    """Format unambiguous English/ISO metadata timestamps without swapping DD/MM/YYYY."""
    cleaned = str(text or "").strip()
    if not cleaned or not _UNAMBIGUOUS_TIMESTAMP_RE.search(cleaned):
        return text
    return format_deadline(cleaned)


class DetailView(ft.Container):
    def __init__(
        self,
        page: ft.Page,
        on_close,
        get_client=None,
        on_status_changed=None,
        submission_workflow_factory=None,
        quiz_player_view=None,
        get_quiz_account_id=None,
        on_open_url=None,
        on_open_external=None,
        get_account_epoch=None,
        on_telemetry_submission=None,
        on_telemetry_quiz_action=None,
        on_open_quiz_review=None,
        *,
        embedded_in_pane: bool = False,
    ):
        super().__init__()
        self._init_variables(
            page,
            get_client,
            on_status_changed,
            submission_workflow_factory,
            quiz_player_view,
            get_quiz_account_id,
            on_open_url,
            on_open_external,
            get_account_epoch,
            on_telemetry_submission=on_telemetry_submission,
            on_telemetry_quiz_action=on_telemetry_quiz_action,
            on_open_quiz_review=on_open_quiz_review,
            embedded_in_pane=embedded_in_pane,
        )
        self._init_controls()
        self._init_layout(on_close)
        self._rendered_palette = semantic_palette()

    def _init_variables(
        self,
        page: ft.Page,
        get_client,
        on_status_changed,
        submission_workflow_factory,
        quiz_player_view=None,
        get_quiz_account_id=None,
        on_open_url=None,
        on_open_external=None,
        get_account_epoch=None,
        *,
        on_telemetry_submission=None,
        on_telemetry_quiz_action=None,
        on_open_quiz_review=None,
        embedded_in_pane: bool = False,
    ):
        self._page          = page
        self.visible        = False
        self.expand         = True
        self.bgcolor        = C.BG
        self._embedded_in_pane = bool(embedded_in_pane)
        self._current_url   = ""
        self._current_data  = {}
        self._get_client    = get_client
        self._on_status_changed = on_status_changed
        self._submission_workflow_factory = submission_workflow_factory
        self._quiz_player_view = quiz_player_view
        self._get_quiz_account_id = get_quiz_account_id
        self._on_open_url = on_open_url
        self._on_open_external = on_open_external
        self._get_account_epoch = get_account_epoch
        self._on_telemetry_submission = on_telemetry_submission
        self._on_telemetry_quiz_action = on_telemetry_quiz_action
        self._on_open_quiz_review = on_open_quiz_review
        self._quiz_launch_target = None
        self._quiz_review_url: str = ""
        self._quiz_review_attempt: dict[str, Any] | None = None
        self._quiz_player_state: str | None = None
        self._quiz_blocked_telemetry_emitted: bool = False
        self._selected_files = []          
        self._is_uploading  = False
        self._submission_snapshot: SubmissionSnapshot | None = None
        self._submission_fingerprint = ""
        self._submission_policy: SubmissionUiPolicy | None = None
        self._pending_file_mutation: tuple[MutationOperation, bool] | None = None
        self._pending_statement_action: tuple[Any, ...] | None = None
        self._pending_finalize_confirm: tuple[MutationOperation, bool] | None = None
        self._upload_cancel_event: threading.Event | None = None
        self._view_generation = 0
        self._snapshot_load_generation = 0
        self._account_generation = 0
        self._owner_account_epoch = (
            self._current_account_epoch() if self._embedded_in_pane else None
        )
        self._pane_width: float | None = None

    def _current_account_epoch(self) -> int | None:
        getter = getattr(self, "_get_account_epoch", None)
        if callable(getter):
            try:
                val = getter()
                if isinstance(val, int) and not isinstance(val, bool):
                    return val
            except Exception:
                pass
        for cb_attr in ("_on_status_changed", "_submission_workflow_factory"):
            cb = getattr(self, cb_attr, None)
            owner = getattr(cb, "__self__", None) or getattr(
                getattr(cb, "func", None), "__self__", None
            )
            if owner is not None and hasattr(owner, "_account_epoch"):
                val = getattr(owner, "_account_epoch", None)
                if isinstance(val, int) and not isinstance(val, bool):
                    return val
        return None

    def _effective_expected_account_epoch(self) -> int | None:
        owner_epoch = getattr(self, "_owner_account_epoch", None)
        if owner_epoch is not None:
            return owner_epoch
        current = getattr(self, "_current_account_epoch", None)
        return current() if callable(current) else None

    def _is_account_context_current(
        self, account_generation: int, expected_account_epoch: int | None
    ) -> bool:
        if getattr(self, "_account_generation", 0) != account_generation:
            return False
        if expected_account_epoch is not None:
            current_epoch = self._current_account_epoch()
            if current_epoch is not None and current_epoch != expected_account_epoch:
                return False
        return True

    def reset_for_account_switch(self, account_epoch: int | None = None) -> None:
        """Invalidate in-flight work and clear account-owned state on account switch/logout."""
        self._account_generation = getattr(self, "_account_generation", 0) + 1
        self._view_generation = getattr(self, "_view_generation", 0) + 1
        self._snapshot_load_generation = (
            getattr(self, "_snapshot_load_generation", 0) + 1
        )
        self._owner_account_epoch = (
            account_epoch
            if account_epoch is not None
            else self._current_account_epoch()
        )
        self.visible = False
        self._current_url = ""
        self._current_data = {}
        self._quiz_launch_target = None
        self._quiz_review_url = ""
        self._quiz_review_attempt = None
        self._quiz_player_state = None
        self._quiz_blocked_telemetry_emitted = False
        self._last_server_status = ""
        for coll_attr in (
            "_selected_files",
            "_submitted_files",
            "_selected_file_indices",
        ):
            coll = getattr(self, coll_attr, None)
            if coll is not None and hasattr(coll, "clear"):
                coll.clear()
        self._is_multiselect_mode = False
        self._editing_file_index = -1
        self._pending_delete_indices = []
        self._pending_file_mutation = None
        self._pending_statement_action = None
        self._pending_finalize_confirm = None
        cancel_ev = getattr(self, "_upload_cancel_event", None)
        if cancel_ev is not None:
            try:
                cancel_ev.set()
            except Exception:
                pass
        self._upload_cancel_event = None
        self._submission_snapshot = None
        self._submission_fingerprint = ""
        self._submission_policy = None
        self._is_uploading = False

        for dlg_attr in (
            "_file_edit_dialog",
            "_delete_confirm_dialog",
            "_replace_confirm_dialog",
            "_statement_confirm_dialog",
            "_finalize_confirm_dialog",
        ):
            dlg = getattr(self, dlg_attr, None)
            if dlg is not None:
                dlg.open = False

        for ctrl_attr in (
            "_loading_bar",
            "_error_banner",
            "_badge_ctrl",
            "_file_list_col",
            "_submitted_files_col",
            "_submitted_area",
            "_submission_area",
            "_draft_warning_banner",
            "_timelimit_remaining_banner",
            "_timelimit_webview_btn",
            "_upload_progress",
            "_upload_cancel_btn",
            "_upload_status",
            "_upload_mode_row",
            "_submission_statement",
            "_submission_policy_text",
            "_pick_btn",
            "_submit_btn",
            "_save_draft_btn",
            "_finalize_btn",
            "_batch_delete_btn",
            "_multiselect_btn",
            "_edit_submitted_btn",
            "_open_btn",
            "_quiz_open_btn",
            "_quiz_review_btn",
            "_quiz_auth_btn",
            "_quiz_runtime_notice",
            "_edit_status",
            "_opentime_row",
            "_cutoff_row",
        ):
            ctrl = getattr(self, ctrl_attr, None)
            if ctrl is not None:
                ctrl.visible = False
        for text_attr in (
            "_title_text",
            "_course_text",
            "_upload_status",
            "_submission_policy_text",
            "_edit_filename",
            "_edit_status",
            "_delete_confirm_text",
            "_submission_status_value",
            "_countdown_txt",
            "_deadline_txt",
            "_opentime_txt",
            "_cutoff_txt",
        ):
            txt = getattr(self, text_attr, None)
            if txt is not None:
                txt.value = ""
        edit_fp = getattr(self, "_edit_filepath", None)
        if edit_fp is not None:
            edit_fp.value = "/"
        for col_attr in ("_content_col", "_file_list_col", "_submitted_files_col"):
            col = getattr(self, col_attr, None)
            controls = getattr(col, "controls", None)
            if controls is not None and hasattr(controls, "clear"):
                controls.clear()
        for dis_attr in (
            "_file_list_col",
            "_upload_mode_row",
            "_quiz_open_btn",
            "_quiz_review_btn",
        ):
            ctrl = getattr(self, dis_attr, None)
            if ctrl is not None:
                ctrl.disabled = False
        prog = getattr(self, "_upload_progress", None)
        if prog is not None:
            prog.value = None
        stmt = getattr(self, "_submission_statement", None)
        if stmt is not None:
            stmt.value = False
        DetailView._set_header_open_visible(self, False)

    @staticmethod
    def _normalize_width(width) -> float | None:
        if width is None or isinstance(width, bool):
            return None
        try:
            numeric = float(width)
        except (TypeError, ValueError):
            return None
        if numeric > 0:
            return numeric
        return None

    def _effective_width(self) -> float | None:
        if getattr(self, "_pane_width", None) is not None:
            return self._pane_width
        page = getattr(self, "_page", None)
        if page is not None:
            for candidate in (
                getattr(page, "width", None),
                getattr(getattr(page, "window", None), "width", None),
            ):
                normalized = DetailView._normalize_width(candidate)
                if normalized is not None:
                    return normalized
        return None

    def _is_narrow(self) -> bool:
        eff = self._effective_width()
        if eff is not None:
            return eff < 600.0
        return bool(platform_utils.UI_IS_MOBILE)

    def _sync_dialog_widths(self) -> None:
        narrow = self._is_narrow()
        eff = self._effective_width() or 360.0
        if narrow:
            edit_w = min(340.0, max(220.0, eff - 112.0))
            del_w = min(320.0, max(220.0, eff - 112.0))
        else:
            edit_w = 340.0
            del_w = 320.0
        edit_content = getattr(self, "_file_edit_dialog_content", None)
        if edit_content is not None:
            edit_content.width = edit_w
        del_content = getattr(self, "_delete_confirm_dialog_content", None)
        if del_content is not None:
            del_content.width = del_w

    def _sync_responsive_layout(self) -> None:
        narrow = self._is_narrow()
        row = getattr(self, "_submission_actions_row", None)
        if row is not None:
            row.wrap = narrow
        for btn_name in ("_submit_btn", "_finalize_btn"):
            btn = getattr(self, btn_name, None)
            if btn is not None:
                btn.expand = not narrow
        self._sync_dialog_widths()

    def set_width(self, width: float) -> None:
        """Apply active Pane-3 width and adapt narrow submission/dialog layout."""
        self._pane_width = DetailView._normalize_width(width)
        self._sync_responsive_layout()
        try:
            if self.page is not None:
                self.update()
        except Exception:
            pass

    def _submission_workflow(self, client):
        if self._submission_workflow_factory:
            workflow = self._submission_workflow_factory(client)
            if workflow is not None:
                return workflow
        raise RuntimeError("Submission workflow factory is not configured.")

    def _has_submission_workflow(self, client) -> bool:
        if not self._submission_workflow_factory:
            return False
        try:
            return self._submission_workflow_factory(client) is not None
        except Exception:
            logger.exception("Submission workflow factory failed")
            return False

    def _submission_target(
        self, url: str, course_id: int | None
    ) -> SubmissionTarget:
        return SubmissionTarget(url=url, course_id=course_id)

    @staticmethod
    def _positive_course_id(value) -> int | None:
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            course_id = value
        elif isinstance(value, str) and re.fullmatch(r"[0-9]+", value):
            try:
                course_id = int(value)
            except ValueError:
                return None
        else:
            return None
        return course_id if course_id > 0 else None

    @classmethod
    def _course_context(cls, value) -> tuple[bool, int | None]:
        """Accept missing course metadata, but reject malformed supplied values."""

        if value in (None, ""):
            return True, None
        course_id = cls._positive_course_id(value)
        return course_id is not None, course_id

    @staticmethod
    def _is_safe_browser_url(url) -> bool:
        return validate_https_url(url) is not None

    @classmethod
    def _is_native_submission_url(cls, url) -> bool:
        if not cls._is_safe_browser_url(url):
            return False
        try:
            parsed = urlsplit(url)
            port = parsed.port
            query = parse_qsl(
                parsed.query, keep_blank_values=True, strict_parsing=True
            )
        except (TypeError, ValueError):
            return False
        if (
            len(query) != 1
            or query[0][0] != "id"
            or re.fullmatch(r"[0-9]+", query[0][1]) is None
        ):
            return False
        try:
            cmid = int(query[0][1])
        except ValueError:
            return False
        return (
            parsed.scheme.lower() == "https"
            and moodle_site_from_url(url) is not None
            and port is None
            and parsed.path == "/mod/assign/view.php"
            and not parsed.fragment
            and cmid > 0
        )

    @staticmethod
    def _client_matches_native_submission_site(client, url: str) -> bool:
        """Require a bound client with web-session access before native Moodle submission."""
        assignment_site = moodle_site_from_url(url)
        client_origin = getattr(client, "moodle_site_origin", None)
        if client_origin is None:
            # Test adapters that do not represent a real client remain usable;
            # SubmissionWorkflow itself still fails closed before any mutation.
            return True
        if assignment_site is None or moodle_site_from_origin(client_origin) != assignment_site:
            return False
        can_web = getattr(client, "can_access_web_session", None)
        if callable(can_web):
            try:
                return bool(can_web())
            except Exception:
                return False
        return bool(getattr(client, "has_site_credentials", True))

    @staticmethod
    def _submitted_file_dicts(files: tuple[RemoteFile, ...]) -> list[dict]:
        return [
            {
                "name": file_item.name,
                "url": file_item.url,
                "filepath": file_item.filepath,
                "size": file_item.size,
                "mimetype": file_item.mimetype,
                "timemodified": file_item.modified_time,
            }
            for file_item in files
        ]

    def _init_controls(self):
        self._title_text    = ft.Text("", size=18, weight=ft.FontWeight.BOLD,
                                      color=C.TEXT_PRIMARY, max_lines=3)
        self._course_text   = ft.Text("", size=12, color=C.ACCENT)
        self._badge_ctrl    = ft.Container(visible=False)
        self._countdown_txt = ft.Text("", size=13, weight=ft.FontWeight.W_600)
        self._deadline_txt  = ft.Text("", size=13, color=C.TEXT_PRIMARY)
        self._opentime_txt  = ft.Text("", size=13, color=C.TEXT_PRIMARY)
        self._cutoff_txt    = ft.Text("", size=13, color=C.WARNING)
        self._loading_bar   = ft.ProgressBar(color=C.ACCENT, bgcolor=C.BORDER,
                                             bar_height=2, visible=False)
        self._error_banner = ft.Container(
            content=ft.Row(controls=[
                ft.Icon(ft.Icons.WARNING_AMBER_ROUNDED, size=14, color=C.WARNING),
                ft.Text("Không thể tải chi tiết đầy đủ", size=11, color=C.WARNING),
            ], spacing=6),
            bgcolor=C.SURFACE,
            padding=ft.Padding.symmetric(horizontal=12, vertical=6),
            border_radius=6,
            border=ft.Border.all(1, C.WARNING),
            visible=False,
        )
        self._content_col   = ft.Column(spacing=12)

        self._file_list_col = ft.Column(spacing=4, visible=False)
        self._upload_progress = ft.ProgressBar(
            color=C.SAFE, bgcolor=C.BORDER, visible=False, expand=True
        )
        self._upload_cancel_btn = ft.OutlinedButton(
            "Hủy",
            icon=ft.Icons.CLOSE_ROUNDED,
            on_click=self._on_cancel_upload,
            visible=False,
            disabled=False,
            style=ft.ButtonStyle(
                color=C.CRITICAL,
                padding=ft.Padding.symmetric(horizontal=10, vertical=4),
            ),
        )
        self._upload_progress_row = ft.Row(
            controls=[self._upload_progress, self._upload_cancel_btn],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        self._upload_status = ft.Text("", size=12, color=C.TEXT_SECONDARY, visible=False)
        self._draft_warning_banner = ft.Container(
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.WARNING_AMBER_ROUNDED, size=16, color=C.WARNING),
                    ft.Text(
                        "Bài đang ở trạng thái BẢN NHÁP — Giảng viên chưa thể chấm cho đến khi bạn bấm 'Nộp chính thức để chấm điểm'.",
                        size=11,
                        color=C.WARNING,
                        weight=ft.FontWeight.W_500,
                        expand=True,
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            bgcolor=C.BG,
            border=ft.Border.all(1, C.WARNING),
            border_radius=6,
            padding=ft.Padding.symmetric(horizontal=10, vertical=8),
            visible=False,
        )
        self._timelimit_remaining_text = ft.Text(
            "", size=12, color=C.WARNING, weight=ft.FontWeight.W_600, expand=True
        )
        self._timelimit_remaining_banner = ft.Container(
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.TIMER_OUTLINED, size=16, color=C.WARNING),
                    self._timelimit_remaining_text,
                ],
                spacing=6,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            bgcolor=C.BG,
            border=ft.Border.all(1, C.WARNING),
            border_radius=6,
            padding=ft.Padding.symmetric(horizontal=10, vertical=6),
            visible=False,
        )
        self._timelimit_webview_btn = ft.Container(
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.TIMER_ROUNDED, size=16, color=C.ON_ACCENT),
                    ft.Text(
                        "Mở trên WebView để bắt đầu tính giờ",
                        size=13,
                        color=C.ON_ACCENT,
                        weight=ft.FontWeight.W_600,
                    ),
                ],
                spacing=6,
                alignment=ft.MainAxisAlignment.CENTER,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            bgcolor=C.ACCENT,
            padding=ft.Padding.symmetric(vertical=12, horizontal=16),
            border_radius=8,
            on_click=self._open_in_app,
            ink=True,
            visible=False,
        )
        self._statement_confirm_text = ft.Text("", size=13, color=C.TEXT_PRIMARY)
        self._statement_confirm_checkbox = ft.Checkbox(
            label="Tôi đồng ý với cam kết nộp bài trên Moodle.",
            value=False,
            active_color=C.ACCENT,
        )
        self._statement_confirm_error = ft.Text(
            "", size=11, color=C.CRITICAL, visible=False
        )
        self._statement_confirm_dialog = ft.AlertDialog(
            modal=True,
            semantics_label="Cam kết nộp bài",
            title=ft.Text(
                "Xác nhận cam kết nộp bài",
                size=16,
                weight=ft.FontWeight.BOLD,
                color=C.ACCENT,
                semantics_label="Xác nhận cam kết nộp bài",
            ),
            bgcolor=C.SURFACE,
            content=ft.Container(
                width=360,
                content=ft.Column(
                    controls=[
                        self._statement_confirm_text,
                        self._statement_confirm_checkbox,
                        self._statement_confirm_error,
                    ],
                    spacing=10,
                    tight=True,
                ),
            ),
            actions=[
                ft.TextButton(
                    "Hủy",
                    on_click=self._close_statement_modal,
                    style=ft.ButtonStyle(color=C.TEXT_SECONDARY),
                ),
                ft.Button(
                    "Xác nhận & Nộp",
                    icon=ft.Icons.CHECK_CIRCLE_ROUNDED,
                    on_click=self._confirm_statement_modal,
                    bgcolor=C.SAFE,
                    color=C.ON_SAFE,
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self._finalize_confirm_dialog = ft.AlertDialog(
            modal=True,
            semantics_label="Xác nhận nộp chính thức",
            title=ft.Text(
                "Xác nhận nộp chính thức",
                size=16,
                weight=ft.FontWeight.BOLD,
                color=C.WARNING,
                semantics_label="Xác nhận nộp chính thức",
            ),
            bgcolor=C.SURFACE,
            content=ft.Text(
                "Sau khi nộp chính thức để chấm điểm, bạn có thể không chỉnh sửa được bài nộp nữa. Bạn có chắc chắn muốn tiếp tục?",
                size=13,
                color=C.TEXT_PRIMARY,
            ),
            actions=[
                ft.TextButton(
                    "Hủy",
                    on_click=self._close_finalize_confirm,
                    style=ft.ButtonStyle(color=C.TEXT_SECONDARY),
                ),
                ft.Button(
                    "Nộp chính thức",
                    icon=ft.Icons.SEND_ROUNDED,
                    on_click=self._confirm_finalize_upload,
                    bgcolor=C.SAFE,
                    color=C.ON_SAFE,
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self._submission_status_value = ft.Text(
            "", size=12, color=C.TEXT_PRIMARY, expand=True
        )

        self._submitted_files = []  
        self._editing_file_index = -1  
        self._selected_file_indices = set()  
        self._is_multiselect_mode = False

        self._edit_filename = ft.TextField(
            label="Tên", text_size=13, dense=True,
            border_color=C.BORDER, focused_border_color=C.ACCENT,
            color=C.TEXT_PRIMARY, label_style=ft.TextStyle(color=C.TEXT_SECONDARY),
            bgcolor=C.BG,
        )
        self._edit_filepath = ft.TextField(
            label="Đường dẫn", text_size=13, dense=True,
            border_color=C.BORDER, focused_border_color=C.ACCENT,
            color=C.TEXT_PRIMARY, label_style=ft.TextStyle(color=C.TEXT_SECONDARY),
            bgcolor=C.BG, value="/",
        )
        self._edit_status = ft.Text("", size=12, visible=False)
        self._file_edit_dialog_content = ft.Container(
            content=ft.Column(controls=[
                self._edit_filename,
                self._edit_filepath,
                self._edit_status,
            ], spacing=12, tight=True),
            width=340,
        )
        self._file_edit_dialog = ft.AlertDialog(
            modal=True,
            semantics_label="Chỉnh sửa file",
            title=ft.Text("Chỉnh sửa file", size=16, weight=ft.FontWeight.BOLD,
                          color=C.TEXT_PRIMARY, semantics_label="Chỉnh sửa file"),
            bgcolor=C.SURFACE,
            content=self._file_edit_dialog_content,
            actions=[
                ft.TextButton("Hủy", on_click=self._close_edit_dialog,
                              style=ft.ButtonStyle(color=C.TEXT_SECONDARY)),
                ft.Button(
                    "Cập nhật",
                    icon=ft.Icons.SAVE_ROUNDED,
                    on_click=self._on_update_file_metadata,
                    bgcolor=C.ACCENT, color=C.ON_ACCENT,
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )

        self._delete_confirm_text = ft.Text("", size=13, color=C.TEXT_PRIMARY)
        self._delete_confirm_dialog_content = ft.Container(
            content=self._delete_confirm_text,
            width=320,
        )
        self._delete_confirm_dialog = ft.AlertDialog(
            modal=True,
            semantics_label="Xác nhận xóa",
            title=ft.Text("Xác nhận xóa", size=16, weight=ft.FontWeight.BOLD,
                          color=C.CRITICAL, semantics_label="Xác nhận xóa"),
            bgcolor=C.SURFACE,
            content=self._delete_confirm_dialog_content,
            actions=[
                ft.TextButton("Hủy", on_click=self._close_delete_confirm,
                              style=ft.ButtonStyle(color=C.TEXT_SECONDARY)),
                ft.Button(
                    "Xóa",
                    icon=ft.Icons.DELETE_ROUNDED,
                    on_click=self._do_confirmed_delete,
                    bgcolor=C.CRITICAL, color=C.ON_CRITICAL,
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self._pending_delete_indices = []

        self._replace_confirm_dialog = ft.AlertDialog(
            modal=True,
            semantics_label="Xác nhận thay thế",
            title=ft.Text("Xác nhận thay thế", size=16, weight=ft.FontWeight.BOLD,
                          color=C.WARNING, semantics_label="Xác nhận thay thế"),
            bgcolor=C.SURFACE,
            content=ft.Text(
                "Thao tác này sẽ thay thế toàn bộ danh sách file hiện có trên Moodle.",
                size=13,
                color=C.TEXT_PRIMARY,
            ),
            actions=[
                ft.TextButton("Hủy", on_click=self._close_replace_confirmation,
                              style=ft.ButtonStyle(color=C.TEXT_SECONDARY)),
                ft.Button(
                    "Tiếp tục",
                    icon=ft.Icons.SWAP_HORIZ_ROUNDED,
                    on_click=self._confirm_replace_mutation,
                    bgcolor=C.WARNING,
                    color=C.ON_WARNING,
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )

        self._submitted_files_col = ft.Column(spacing=4, visible=False)

        self._batch_delete_btn = ft.Container(
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.DELETE_SWEEP_ROUNDED, size=14, color=C.CRITICAL),
                    ft.Text("Xóa đã chọn", size=12, color=C.CRITICAL,
                            weight=ft.FontWeight.W_500),
                ],
                spacing=6, alignment=ft.MainAxisAlignment.CENTER,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            bgcolor=C.SURFACE,
            border=ft.Border.all(1, C.CRITICAL),
            height=44,
            alignment=ft.Alignment(0, 0),
            padding=ft.Padding.symmetric(horizontal=12),
            border_radius=6,
            on_click=self._on_confirm_batch_delete_async,
            ink=True,
            visible=False,
        )

        self._multiselect_btn = ft.Container(
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.CHECKLIST_ROUNDED, size=14, color=C.TEXT_SECONDARY),
                    ft.Text("Chọn nhiều", size=12, color=C.TEXT_SECONDARY,
                            weight=ft.FontWeight.W_500),
                ],
                spacing=6, alignment=ft.MainAxisAlignment.CENTER,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            bgcolor=C.SURFACE,
            border=ft.Border.all(1, C.BORDER),
            height=44,
            alignment=ft.Alignment(0, 0),
            padding=ft.Padding.symmetric(horizontal=12),
            border_radius=6,
            on_click=self._on_toggle_multiselect_async,
            ink=True,
            visible=False,
        )

        self._edit_submitted_btn = ft.Container(
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.EDIT_ROUNDED, size=14, color=C.WARNING),
                    ft.Text("Chỉnh sửa bài nộp", size=12, color=C.WARNING,
                            weight=ft.FontWeight.W_500),
                ],
                spacing=6, alignment=ft.MainAxisAlignment.CENTER,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            bgcolor=C.SURFACE,
            border=ft.Border.all(1, C.WARNING),
            height=44,
            alignment=ft.Alignment(0, 0),
            padding=ft.Padding.symmetric(horizontal=12),
            border_radius=6,
            on_click=self._on_edit_submitted,
            ink=True,
            visible=False,
        )
        self._submitted_area = ft.Container(
            content=ft.Column(controls=[
                ft.Row(controls=[
                    ft.Icon(ft.Icons.FOLDER_ROUNDED, size=14, color=C.TEXT_SECONDARY),
                    ft.Text("File đã nộp:", size=13, color=C.TEXT_SECONDARY,
                            weight=ft.FontWeight.W_500),
                ], spacing=6),
                self._submitted_files_col,
                ft.Row(controls=[
                    self._multiselect_btn,
                    self._batch_delete_btn,
                ], spacing=8, run_spacing=6, wrap=True),
                self._edit_submitted_btn,
            ], spacing=8),
            bgcolor=C.SURFACE,
            border=ft.Border.all(1, ft.Colors.with_opacity(0.25, C.SAFE)),
            border_radius=8,
            padding=ft.Padding.all(14),
            visible=False,
        )

        self._pick_btn = ft.Container(
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.ATTACH_FILE_ROUNDED, size=16, color=C.ACCENT),
                    ft.Text("Chọn file", size=13, color=C.ACCENT, weight=ft.FontWeight.W_600),
                ],
                spacing=6, alignment=ft.MainAxisAlignment.CENTER,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            bgcolor=C.SURFACE,
            border=ft.Border.all(1, C.ACCENT),
            padding=ft.Padding.symmetric(vertical=10, horizontal=16),
            border_radius=8,
            on_click=self._on_pick_files,
            ink=True,
            visible=False,
        )

        self._submit_btn = ft.Container(
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.CLOUD_UPLOAD_ROUNDED, size=16, color=C.ON_SAFE),
                    ft.Text("Lưu bài nộp", size=13, color=C.ON_SAFE, weight=ft.FontWeight.W_600),
                ],
                spacing=6, alignment=ft.MainAxisAlignment.CENTER,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            bgcolor=C.SAFE,
            padding=ft.Padding.symmetric(vertical=13, horizontal=16),
            border_radius=8,
            on_click=self._on_submit,
            ink=True,
            visible=False,
            expand=True,
        )

        self._save_draft_btn = ft.Container(
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.SAVE_OUTLINED, size=16, color=C.WARNING),
                    ft.Text(
                        "Chỉ lưu bản nháp",
                        size=13,
                        color=C.WARNING,
                        weight=ft.FontWeight.W_600,
                    ),
                ],
                spacing=6,
                alignment=ft.MainAxisAlignment.CENTER,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            bgcolor=C.SURFACE,
            border=ft.Border.all(1, C.WARNING),
            padding=ft.Padding.symmetric(vertical=12, horizontal=14),
            border_radius=8,
            on_click=self._on_save_draft_only,
            ink=True,
            visible=False,
        )

        self._finalize_btn = ft.Container(
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.SEND_ROUNDED, size=16, color=C.ON_SAFE),
                    ft.Text("Nộp chính thức để chấm điểm", size=13, color=C.ON_SAFE,
                            weight=ft.FontWeight.W_600),
                ],
                spacing=6,
                alignment=ft.MainAxisAlignment.CENTER,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            bgcolor=C.SAFE,
            padding=ft.Padding.symmetric(vertical=13, horizontal=16),
            border_radius=8,
            on_click=self._on_finalize,
            ink=True,
            visible=False,
            expand=True,
        )

        self._submission_statement = ft.Checkbox(
            label="Tôi xác nhận bài nộp này là sản phẩm của mình.",
            value=False,
            active_color=C.ACCENT,
            visible=False,
        )
        self._submission_policy_text = ft.Text(
            "", size=11, color=C.TEXT_SECONDARY, visible=False
        )

        self._upload_mode_overwrite = False  
        self._mode_overwrite_btn = ft.Container(
            content=ft.Row([
                ft.Icon(ft.Icons.SWAP_HORIZ_ROUNDED, size=14, color=C.TEXT_SECONDARY),
                ft.Text("Ghi đè", size=11, color=C.TEXT_SECONDARY, weight=ft.FontWeight.W_500),
            ], spacing=4, alignment=ft.MainAxisAlignment.CENTER),
            bgcolor=C.BG,
            border=ft.Border.all(1, C.BORDER),
            border_radius=6,
            height=44,
            alignment=ft.Alignment(0, 0),
            padding=ft.Padding.symmetric(horizontal=12),
            on_click=self._on_mode_overwrite_async,
            ink=True,
            expand=True,
        )
        self._mode_append_btn = ft.Container(
            content=ft.Row([
                ft.Icon(ft.Icons.ADD_CIRCLE_OUTLINE_ROUNDED, size=14, color=C.ON_ACCENT),
                ft.Text("Thêm file", size=11, color=C.ON_ACCENT, weight=ft.FontWeight.W_600),
            ], spacing=4, alignment=ft.MainAxisAlignment.CENTER),
            bgcolor=C.ACCENT,
            border_radius=6,
            height=44,
            alignment=ft.Alignment(0, 0),
            padding=ft.Padding.symmetric(horizontal=12),
            on_click=self._on_mode_append_async,
            ink=True,
            expand=True,
        )
        self._upload_mode_warning_icon = ft.Icon(ft.Icons.INFO_OUTLINE_ROUNDED, size=12, color=C.ACCENT)
        self._upload_mode_warning_text = ft.Text(
            "Chỉ tải lên file mới; file đã nộp trước đó được giữ nguyên trên Moodle.",
            size=10, color=C.TEXT_SECONDARY, italic=True, expand=True,
        )
        self._upload_mode_warning = ft.Container(
            content=ft.Row([
                self._upload_mode_warning_icon,
                self._upload_mode_warning_text,
            ], spacing=4),
            visible=True,
        )
        self._upload_mode_row = ft.Column(
            controls=[
                ft.Row([
                    self._mode_overwrite_btn,
                    self._mode_append_btn,
                ], spacing=6),
                self._upload_mode_warning,
            ],
            spacing=4,
            visible=False,  
        )

        self._submission_actions_row = ft.Row(
            controls=[
                self._pick_btn,
                self._submit_btn,
                self._save_draft_btn,
                self._finalize_btn,
            ],
            spacing=8,
            run_spacing=8,
            wrap=False,
        )
        self._submission_area = ft.Container(
            content=ft.Column(controls=[
                ft.Row(controls=[
                    ft.Icon(ft.Icons.ATTACH_FILE_ROUNDED, size=14, color=C.TEXT_SECONDARY),
                    ft.Text("Chọn file để nộp:", size=13, color=C.TEXT_SECONDARY,
                            weight=ft.FontWeight.W_500),
                ], spacing=6),
                self._draft_warning_banner,
                self._timelimit_remaining_banner,
                self._file_list_col,
                self._upload_mode_row,
                self._submission_policy_text,
                self._timelimit_webview_btn,
                self._submission_statement,
                self._upload_progress_row,
                self._upload_status,
                self._submission_actions_row,
            ], spacing=10),
            bgcolor=C.SURFACE,
            border=ft.Border.all(1, C.BORDER),
            border_radius=8,
            padding=ft.Padding.all(14),
            visible=False,
        )

        cta_default_label = (
            "Mở trang gốc ngay trong ứng dụng"
            if self._embedded_in_pane
            else "Mở trong ứng dụng"
        )
        cta_default_icon = (
            ft.Icons.WEB_ASSET_ROUNDED
            if self._embedded_in_pane
            else ft.Icons.OPEN_IN_BROWSER_ROUNDED
        )
        self._cta_icon = ft.Icon(cta_default_icon, size=16, color=C.ON_ACCENT)
        self._cta_text = ft.Text(cta_default_label, size=13, color=C.ON_ACCENT,
                            weight=ft.FontWeight.W_600)
        self._open_btn = ft.Container(
            content=ft.Semantics(
                label="Mở trong ứng dụng",
                button=True,
                content=ft.Row(
                    controls=[self._cta_icon, self._cta_text],
                    spacing=8, alignment=ft.MainAxisAlignment.CENTER,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ),
            bgcolor=C.ACCENT,
            padding=ft.Padding.symmetric(vertical=13),
            border_radius=8,
            on_click=self._open_in_app,
            ink=True,
            alignment=ft.Alignment(0, 0),
        )
        self._quiz_open_btn = ft.Button(
            "Làm bài",
            icon=ft.Icons.QUIZ_OUTLINED,
            on_click=self._open_quiz,
            bgcolor=C.ACCENT,
            color=C.ON_ACCENT,
            expand=True,
            tooltip="Làm bài trong ứng dụng",
            style=ft.ButtonStyle(
                shape=ft.RoundedRectangleBorder(radius=8),
                padding=ft.Padding.symmetric(horizontal=16, vertical=13),
            ),
            visible=False,
            disabled=False,
        )
        self._quiz_review_btn = ft.Button(
            "Xem lại bài làm",
            icon=ft.Icons.FACT_CHECK_OUTLINED,
            on_click=self._open_quiz_review,
            bgcolor=C.SURFACE,
            color=C.ACCENT,
            expand=True,
            tooltip="Xem lại bài làm trực tiếp trong ứng dụng",
            style=ft.ButtonStyle(
                shape=ft.RoundedRectangleBorder(radius=8),
                side=ft.BorderSide(1, C.ACCENT),
                padding=ft.Padding.symmetric(horizontal=16, vertical=13),
            ),
            visible=False,
            disabled=False,
        )
        self._quiz_runtime_notice = ft.Text(
            "",
            size=12,
            color=C.TEXT_SECONDARY,
            text_align=ft.TextAlign.CENTER,
            visible=False,
        )
        self._quiz_auth_btn = ft.Button(
            "Đăng nhập",
            icon=ft.Icons.LOGIN_ROUNDED,
            on_click=self._login_for_quiz,
            bgcolor=C.ACCENT,
            color=C.ON_ACCENT,
            expand=True,
            style=ft.ButtonStyle(
                shape=ft.RoundedRectangleBorder(radius=8),
                padding=ft.Padding.symmetric(horizontal=16, vertical=13),
            ),
            visible=False,
        )

        self._opentime_row = ft.Row(controls=[
                    ft.Text("Mở từ", size=11, color=C.TEXT_SECONDARY,
                            weight=ft.FontWeight.W_500),
                    self._opentime_txt,
                ], spacing=8, alignment=ft.MainAxisAlignment.SPACE_BETWEEN)
        self._opentime_row.visible = False

        self._cutoff_row = ft.Row(controls=[
                    ft.Text("Hạn nộp muộn", size=11, color=C.WARNING,
                            weight=ft.FontWeight.W_500),
                    self._cutoff_txt,
                ], spacing=8, alignment=ft.MainAxisAlignment.SPACE_BETWEEN)
        self._cutoff_row.visible = False

        self._header_open_btn = ft.IconButton(
            ft.Icons.OPEN_IN_NEW_ROUNDED,
            icon_color=C.ACCENT, icon_size=20,
            tooltip="Mở bằng trình duyệt ngoài",
            padding=0,
            size_constraints=ft.BoxConstraints(
                min_width=44, max_width=44, min_height=44, max_height=44
            ),
            on_click=self._open_external,
        )
        self._sync_responsive_layout()

    def _init_layout(self, on_close):
        self._back_icon = ft.Icon(
            ft.Icons.ARROW_BACK_ROUNDED, size=16, color=C.TEXT_SECONDARY
        )
        self._back_text = ft.Text("Quay lại", size=14, color=C.TEXT_SECONDARY)
        back_btn = ft.TextButton(
            content=ft.Row(controls=[
                self._back_icon,
                self._back_text,
            ], spacing=4, tight=True),
            height=44,
            on_click=lambda _: on_close(),
            style=ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=8, vertical=10)),
        )

        self._deadline_label = ft.Text(
            "Thời hạn",
            size=11,
            color=C.TEXT_SECONDARY,
            weight=ft.FontWeight.W_500,
        )
        self._countdown_label = ft.Text(
            "Còn lại",
            size=11,
            color=C.TEXT_SECONDARY,
            weight=ft.FontWeight.W_500,
        )
        self._info_box = ft.Container(
            content=ft.Column(controls=[
                self._opentime_row,
                ft.Row(controls=[
                    self._deadline_label,
                    self._deadline_txt,
                ], spacing=8, alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
                ft.Row(controls=[
                    self._countdown_label,
                    self._countdown_txt,
                ], spacing=8, alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
                self._cutoff_row,
            ], spacing=10),
            bgcolor=C.SURFACE,
            padding=ft.Padding.all(14),
            border_radius=8,
            border=ft.Border.all(1, C.BORDER),
        )
        self._details_divider = ft.Divider(height=16, color=C.BORDER)

        self._header_open_semantics = ft.Semantics(
            label="Mở bằng trình duyệt ngoài",
            button=True,
            content=self._header_open_btn,
            visible=False,
        )
        self._header_open_btn.visible = False
        self._top_bar_container = ft.Container(
            content=ft.Row(
                controls=[
                    back_btn,
                    self._header_open_semantics,
                ],
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            ),
            padding=ft.Padding.only(left=8, right=8, top=20, bottom=8),
            visible=not self._embedded_in_pane,
        )

        self.content = ft.Column(
            controls=[
                self._top_bar_container,
                self._loading_bar,
                self._error_banner,
                ft.Container(
                    content=ft.Column(
                        controls=[
                            ft.Container(
                                content=ft.Column(controls=[
                                    self._badge_ctrl,
                                    self._title_text,
                                    self._course_text,
                                    self._details_divider,
                                    self._info_box,
                                ], spacing=8),
                                padding=ft.Padding.symmetric(horizontal=16),
                            ),
                            ft.Container(
                                content=self._content_col,
                                padding=ft.Padding.symmetric(horizontal=16),
                            ),
                            ft.Container(
                                content=self._submitted_area,
                                padding=ft.Padding.symmetric(horizontal=16),
                            ),
                            ft.Container(
                                content=self._submission_area,
                                padding=ft.Padding.symmetric(horizontal=16),
                            ),
                            ft.Container(
                                content=ft.Column(
                                    controls=[
                                        self._open_btn,
                                        self._quiz_open_btn,
                                        self._quiz_review_btn,
                                        self._quiz_auth_btn,
                                        self._quiz_runtime_notice,
                                    ],
                                    spacing=8,
                                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                                ),
                                padding=ft.Padding.only(
                                    left=16, right=16, top=8, bottom=20),
                            ),
                        ],
                        spacing=12,
                        scroll=ft.ScrollMode.AUTO,
                    ),
                    expand=True,
                ),
            ],
            spacing=0,
            expand=True,
        )

    # Hàm công khai
    @staticmethod
    def _coerce_open_time_str(raw_open_time) -> str:
        if raw_open_time is None:
            return ""
        if hasattr(raw_open_time, "isoformat"):
            try:
                return raw_open_time.isoformat(sep=" ")
            except TypeError:
                return raw_open_time.isoformat()
        return str(raw_open_time).strip()

    @staticmethod
    def _parse_cutoff_datetime(cutoff_raw):
        if not cutoff_raw:
            return None
        from datetime import datetime as _dt
        from core.time_utils import parse_datetime

        try:
            if isinstance(cutoff_raw, (int, float)):
                return _dt.fromtimestamp(cutoff_raw) if cutoff_raw > 0 else None
            text = str(cutoff_raw).strip()
            if not text:
                return None
            try:
                numeric = float(text)
                return _dt.fromtimestamp(numeric) if numeric > 0 else None
            except ValueError:
                return parse_datetime(text)
        except (OSError, OverflowError, TypeError, ValueError):
            return None

    @staticmethod
    def _set_header_open_visible(target_view, visible: bool) -> None:
        show = bool(visible)
        semantics = getattr(target_view, "_header_open_semantics", None)
        btn = getattr(target_view, "_header_open_btn", None)
        if show:
            if btn is not None:
                btn.visible = True
            if semantics is not None:
                semantics.visible = True
        else:
            if semantics is not None:
                semantics.visible = False
            if btn is not None:
                btn.visible = False

    @staticmethod
    def _format_elapsed_short(elapsed_seconds: float) -> str:
        secs = max(60, int(elapsed_seconds))
        days = secs // 86400
        hours = (secs % 86400) // 3600
        mins = (secs % 3600) // 60
        if days >= 1:
            return f"{days} ngày" if hours == 0 else f"{days} ngày {hours} giờ"
        if hours >= 1:
            return f"{hours} giờ" if mins == 0 else f"{hours} giờ {mins} phút"
        return f"{max(1, mins)} phút"

    @staticmethod
    def _is_late_allowed_without_cutoff(data: Mapping[str, Any]) -> tuple[bool, str]:
        from datetime import datetime as _dt
        from core.time_utils import parse_datetime

        deadline_str = str(data.get("deadline") or "")
        if not deadline_str:
            return False, ""
        cutoff_dt = DetailView._parse_cutoff_datetime(
            data.get("cutoff_date") or data.get("cutoffdate")
        )
        if cutoff_dt is not None:
            return False, ""
        now = _dt.now()
        if not is_late_submission_active(dict(data), now):
            return False, ""
        deadline_dt = parse_datetime(deadline_str)
        if deadline_dt is None:
            return False, ""
        elapsed = (now - deadline_dt).total_seconds()
        if elapsed <= 0:
            return False, ""
        return True, DetailView._format_elapsed_short(elapsed)

    def _apply_deadline_and_cutoff(self, data: Mapping[str, Any]) -> bool:
        """Render deadline, countdown/late-status row, and cutoff row consistently."""
        deadline_str = str(data.get("deadline") or "")
        cd_text, _overdue, cd_color, _ = get_card_countdown(dict(data))
        is_late_open, elapsed_short = DetailView._is_late_allowed_without_cutoff(data)

        if is_late_open:
            target_label = "Trạng thái hạn"
            target_cd_text = f"Quá hạn {elapsed_short} · Vẫn cho nộp muộn"
            target_cd_color = C.WARNING
        else:
            target_label = "Còn lại"
            if deadline_str:
                target_cd_text = cd_text or "Không xác định"
                target_cd_color = cd_color if cd_text else C.TEXT_SECONDARY
            else:
                target_cd_text = cd_text or "Không giới hạn thời gian"
                target_cd_color = cd_color if cd_text else C.TEXT_SECONDARY

        changed = False
        countdown_label = getattr(self, "_countdown_label", None)
        if countdown_label is not None and countdown_label.value != target_label:
            countdown_label.value = target_label
            changed = True
        if self._countdown_txt.value != target_cd_text:
            self._countdown_txt.value = target_cd_text
            changed = True
        if self._countdown_txt.color != target_cd_color:
            self._countdown_txt.color = target_cd_color
            changed = True

        deadline_ctrl = getattr(self, "_deadline_txt", None)
        if deadline_ctrl is not None:
            deadline_ctrl.value = (
                (format_deadline(deadline_str) or "Không giới hạn")
                if deadline_str
                else "Không giới hạn"
            )

        cutoff_row = getattr(self, "_cutoff_row", None)
        cutoff_txt = getattr(self, "_cutoff_txt", None)
        if cutoff_row is not None and cutoff_txt is not None:
            cutoff_dt = DetailView._parse_cutoff_datetime(
                data.get("cutoff_date") or data.get("cutoffdate")
            )
            if is_late_open:
                cutoff_txt.value = "Đang mở (Moodle không hiển thị giờ đóng)"
                cutoff_row.visible = True
            elif cutoff_dt is not None:
                cutoff_txt.value = format_deadline(cutoff_dt.isoformat())
                deadline_dt = None
                if deadline_str:
                    from core.time_utils import parse_datetime

                    deadline_dt = parse_datetime(deadline_str)
                cutoff_row.visible = bool(
                    deadline_dt and abs((cutoff_dt - deadline_dt).total_seconds()) > 60
                )
            else:
                cutoff_row.visible = False

        return changed

    def show_loading(self, data: dict):
        if getattr(self, "_embedded_in_pane", False):
            if not DetailView._is_account_context_current(
                self,
                getattr(self, "_account_generation", 0),
                getattr(self, "_owner_account_epoch", None),
            ):
                return
        else:
            self._owner_account_epoch = DetailView._current_account_epoch(self)
        # Navigation has already changed targets, so invalidate background
        # submission work and hide controls belonging to the previous item.
        self._view_generation += 1
        prev_url = getattr(self, "_current_url", "")
        next_url = str(data.get("url") or "")
        details = data.get("details")
        if not isinstance(details, Mapping):
            details = {}
        has_cached_details = bool(
            details.get("description_html")
            or details.get("description_markdown")
            or details.get("status_data")
            or details.get("quiz_info")
            or details.get("attendance_records")
        )
        preserve_swr = bool(
            next_url
            and next_url == prev_url
            and has_cached_details
            and bool(self._content_col.controls)
        )

        self._error_banner.visible = False
        if not preserve_swr:
            self._submission_area.visible = False
            self._submitted_area.visible = False
            self._open_btn.visible = False
            DetailView._set_header_open_visible(self, False)
            quiz_open_btn = getattr(self, "_quiz_open_btn", None)
            if quiz_open_btn is not None:
                quiz_open_btn.visible = False
                quiz_open_btn.disabled = False
            quiz_review_btn = getattr(self, "_quiz_review_btn", None)
            if quiz_review_btn is not None:
                quiz_review_btn.visible = False
                quiz_review_btn.disabled = False
                quiz_review_btn.bgcolor = C.SURFACE
                quiz_review_btn.color = C.ACCENT
                quiz_review_btn.content = "Xem lại bài làm"
                quiz_review_btn.tooltip = "Xem lại bài làm trực tiếp trong ứng dụng"
                quiz_review_btn.style = ft.ButtonStyle(
                    shape=ft.RoundedRectangleBorder(radius=8),
                    side=ft.BorderSide(1, C.ACCENT),
                    padding=ft.Padding.symmetric(horizontal=16, vertical=13),
                )
            if hasattr(self, "_quiz_review_url"):
                self._quiz_review_url = ""
            if hasattr(self, "_quiz_review_attempt"):
                self._quiz_review_attempt = None
            quiz_runtime_notice = getattr(self, "_quiz_runtime_notice", None)
            if quiz_runtime_notice is not None:
                quiz_runtime_notice.visible = False
            quiz_auth_btn = getattr(self, "_quiz_auth_btn", None)
            if quiz_auth_btn is not None:
                quiz_auth_btn.visible = False
            if hasattr(self, "_quiz_launch_target"):
                self._quiz_launch_target = None
        self._title_text.value  = data.get("title", "Đang tải...")
        self._course_text.value = clean_course_name(data.get("course", ""))
        self._current_url       = next_url
        self._current_data      = data
        if not preserve_swr:
            self._content_col.controls.clear()
            if not getattr(self, "_embedded_in_pane", False):
                self._content_col.controls.append(
                    build_assignment_loading_skeleton(
                        title=str(data.get("title") or ""),
                    )
                )
        self._loading_bar.visible = True

        badge_text, badge_color = get_urgency_badge(data.get("urgency", "safe"))
        self._badge_ctrl.content = ft.Text(
            badge_text, size=10, color=badge_color, weight=ft.FontWeight.W_600
        )
        self._badge_ctrl.bgcolor = ft.Colors.with_opacity(0.11, badge_color)
        self._badge_ctrl.border = None
        self._badge_ctrl.padding = ft.Padding.symmetric(horizontal=8, vertical=3)
        self._badge_ctrl.border_radius = 6
        self._badge_ctrl.visible = True

        DetailView._apply_deadline_and_cutoff(self, data)

        open_time_str = DetailView._coerce_open_time_str(details.get("open_time"))
        if open_time_str:
            self._opentime_txt.value = format_deadline(open_time_str)
            self._opentime_row.visible = True
        else:
            self._opentime_row.visible = False

        self.visible = True
        # Hàm gọi chịu trách nhiệm page.update() tránh việc gọi thừa

    def refresh_countdown(self) -> bool:
        """Re-evaluate volatile deadline text while the detail view stays open."""
        data = self._current_data or {}
        deadline_str = data.get("deadline", "")
        if not deadline_str:
            return False
        return DetailView._apply_deadline_and_cutoff(self, data)

    def update_detail(self, data: dict):
        if getattr(self, "_embedded_in_pane", False):
            if not DetailView._is_account_context_current(
                self,
                getattr(self, "_account_generation", 0),
                getattr(self, "_owner_account_epoch", None),
            ):
                return
        else:
            self._owner_account_epoch = DetailView._current_account_epoch(self)
        self._view_generation += 1
        sync_resp = getattr(self, "_sync_responsive_layout", None)
        if callable(sync_resp):
            sync_resp()
        prev_url = getattr(self, "_current_url", "")
        new_url = data.get("url", "")
        self._loading_bar.visible  = False
        self._error_banner.visible = False
        self._title_text.value     = data.get("title", "Không có tiêu đề")
        self._current_url          = new_url
        self._current_data         = data
        browser_available = self._is_safe_browser_url(self._current_url)
        self._open_btn.visible = browser_available
        DetailView._set_header_open_visible(
            self, browser_available and not self._embedded_in_pane
        )
        self._quiz_open_btn.visible = False
        self._quiz_open_btn.disabled = False
        self._quiz_open_btn.bgcolor = C.ACCENT
        self._quiz_open_btn.color = C.ON_ACCENT
        if hasattr(self, "_quiz_review_btn") and self._quiz_review_btn is not None:
            self._quiz_review_btn.visible = False
            self._quiz_review_btn.disabled = False
            self._quiz_review_btn.bgcolor = C.SURFACE
            self._quiz_review_btn.color = C.ACCENT
            self._quiz_review_btn.content = "Xem lại bài làm"
            self._quiz_review_btn.tooltip = "Xem lại bài làm trực tiếp trong ứng dụng"
            self._quiz_review_btn.style = ft.ButtonStyle(
                shape=ft.RoundedRectangleBorder(radius=8),
                side=ft.BorderSide(1, C.ACCENT),
                padding=ft.Padding.symmetric(horizontal=16, vertical=13),
            )
        self._quiz_auth_btn.visible = False
        self._quiz_runtime_notice.visible = False
        self._quiz_launch_target = None
        self._quiz_review_url = ""
        self._quiz_review_attempt = None
        self._quiz_player_state = None
        if new_url != prev_url:
            self._quiz_blocked_telemetry_emitted = False
        self._content_col.controls.clear()

        badge_text, badge_color = get_urgency_badge(data.get("urgency", "safe"))
        self._badge_ctrl.content = ft.Text(
            badge_text, size=10, color=badge_color, weight=ft.FontWeight.W_600
        )
        self._badge_ctrl.bgcolor = ft.Colors.with_opacity(0.11, badge_color)
        self._badge_ctrl.border = None
        self._badge_ctrl.padding = ft.Padding.symmetric(horizontal=8, vertical=3)
        self._badge_ctrl.border_radius = 6
        self._badge_ctrl.visible = True

        DetailView._apply_deadline_and_cutoff(self, data)

        # UX-8: Dynamic CTA based on submission status and type
        sub_status = data.get("submission_status", "unknown")
        act_type = data.get("type", "other")
        is_assignment = act_type in ("assignment", "assign")
        quiz_details = data.get("details", {})
        if not isinstance(quiz_details, Mapping):
            quiz_details = {}
        attempts_remaining = quiz_details.get("quiz_attempts_remaining")
        has_unfinished_attempt = quiz_details.get(
            "quiz_has_unfinished_attempt"
        )
        quiz_exhausted = (
            type(attempts_remaining) is int
            and attempts_remaining == 0
            and has_unfinished_attempt is False
        )

        # Reset submission UI
        self._selected_files.clear()
        self._file_list_col.controls.clear()
        self._file_list_col.visible = False
        self._upload_progress.visible = False
        self._upload_status.visible = False
        self._is_uploading = False
        self._pending_file_mutation = None
        self._pending_statement_action = None
        self._pending_finalize_confirm = None
        self._replace_confirm_dialog.open = False
        if getattr(self, "_statement_confirm_dialog", None) is not None:
            self._statement_confirm_dialog.open = False
        if getattr(self, "_finalize_confirm_dialog", None) is not None:
            self._finalize_confirm_dialog.open = False
        self._upload_mode_row.visible = False
        self._submitted_files.clear()
        self._submission_snapshot = None
        self._submission_fingerprint = ""
        self._submission_policy = None
        self._submission_statement.value = False
        self._submission_statement.visible = False
        self._submission_policy_text.visible = False
        self._submission_area.visible = False
        self._pick_btn.visible = False
        self._submit_btn.visible = False
        self._finalize_btn.visible = False
        self._save_draft_btn.visible = False
        self._draft_warning_banner.visible = False
        self._timelimit_remaining_banner.visible = False
        self._timelimit_webview_btn.visible = False
        self._upload_cancel_btn.visible = False
        self._upload_cancel_btn.disabled = False
        self._submitted_files_col.controls.clear()
        self._submitted_area.visible = False

        web_cta_icon = (
            ft.Icons.WEB_ASSET_ROUNDED
            if self._embedded_in_pane
            else ft.Icons.OPEN_IN_BROWSER_ROUNDED
        )
        web_cta_label = (
            "Mở trang gốc ngay trong ứng dụng"
            if self._embedded_in_pane
            else "Mở trong ứng dụng"
        )
        if is_assignment and sub_status not in ("submitted", "graded", "Đã nộp", "Đã chấm điểm"):
            # CTA chính → mở trong ứng dụng (InAppWebView / Pane 3)
            self._cta_icon.name = web_cta_icon
            self._cta_text.value = web_cta_label
            self._open_btn.bgcolor = C.SURFACE
            self._open_btn.border = ft.Border.all(1, C.ACCENT)
            self._cta_text.color = C.ACCENT
            self._cta_icon.color = C.ACCENT
        elif sub_status in ("submitted", "Đã nộp"):
            self._cta_icon.name = ft.Icons.VISIBILITY_ROUNDED
            self._cta_text.value = "Xem bài nộp"
            self._open_btn.bgcolor = C.SURFACE
            self._open_btn.border = ft.Border.all(1, C.ACCENT)
            self._cta_text.color = C.ACCENT
            self._cta_icon.color = C.ACCENT
        elif sub_status in ("graded", "Đã chấm điểm"):
            # Đã chấm điểm → ẩn submission area
            self._submission_area.visible = False
            self._cta_icon.name = ft.Icons.VISIBILITY_ROUNDED
            self._cta_text.value = "Xem bài nộp"
            self._open_btn.bgcolor = C.SURFACE
            self._open_btn.border = ft.Border.all(1, C.ACCENT)
            self._cta_text.color = C.ACCENT
            self._cta_icon.color = C.ACCENT

        submission_context_reason = ""
        snapshot_applied = False
        applied_snapshot_canonical = "unknown"

        # Load submitted files in background (for assignments on BOTH Courses & THNN)
        if is_assignment:
            url = data.get("url", "")
            raw_course_id = data.get("course_id")
            course_context_valid, course_id = self._course_context(raw_course_id)
            client = None
            if not browser_available:
                submission_context_reason = (
                    "Không thể xác định đường dẫn bài tập an toàn trên Moodle."
                )
            elif not self._is_native_submission_url(url):
                submission_context_reason = (
                    "Đường dẫn này không phải bài tập Moodle. Hãy mở trực tiếp trong ứng dụng."
                    if self._embedded_in_pane
                    else (
                        "Đường dẫn này không phải bài tập Moodle. "
                        "Hãy mở trong ứng dụng hoặc dùng nút mở bằng trình duyệt ngoài."
                    )
                )
            elif not course_context_valid:
                submission_context_reason = (
                    "Thông tin học phần không hợp lệ nên không thể đồng bộ bài nộp. Hãy mở bài tập trực tiếp trong ứng dụng."
                    if self._embedded_in_pane
                    else (
                        "Thông tin học phần không hợp lệ nên không thể đồng bộ bài nộp. "
                        "Hãy mở trong ứng dụng hoặc dùng nút mở bằng trình duyệt ngoài."
                    )
                )
            else:
                try:
                    client = self._get_client() if self._get_client else None
                except Exception:
                    import logging as _fb_log
                    _fb_log.getLogger(__name__).debug("Ignored exception", exc_info=True)
                client_is_bound = getattr(client, "moodle_site_origin", None) is not None
                if (
                    client
                    and self._client_matches_native_submission_site(client, url)
                    and (not client_is_bound or self._has_submission_workflow(client))
                    and self._is_account_context_current(
                        getattr(self, "_account_generation", 0),
                        self._effective_expected_account_epoch(),
                    )
                ):
                    prefetched_snapshot = quiz_details.get("prefetched_snapshot")
                    if isinstance(prefetched_snapshot, SubmissionSnapshot):
                        self._apply_submission_snapshot(
                            prefetched_snapshot,
                            expected_account_epoch=self._effective_expected_account_epoch(),
                        )
                        snapshot_applied = True
                        applied_snapshot_canonical = normalize_submission_status(
                            prefetched_snapshot.raw_status
                        )
                    else:
                        prefetched = quiz_details.get("raw_submission_status")
                        load_generation, view_generation = (
                            self._reserve_submission_snapshot_load()
                        )
                        self._page.run_task(
                            self._async_load_submitted_files,
                            client,
                            url,
                            course_id,
                            prefetched,
                            load_generation,
                            view_generation,
                        )
                elif client:
                    submission_context_reason = (
                        "Moodle cho trang bài tập này chưa được cấu hình. "
                        "Hãy mở trong ứng dụng hoặc dùng nút mở bằng trình duyệt ngoài."
                    )
                else:
                    submission_context_reason = (
                        "Không thể kết nối Moodle trong ứng dụng. "
                        "Hãy mở trong ứng dụng hoặc dùng nút ở góc trên để mở bằng trình duyệt ngoài."
                    )
            if submission_context_reason:
                self._cta_icon.name = web_cta_icon
                self._cta_text.value = web_cta_label
                self._open_btn.bgcolor = C.SURFACE
                self._open_btn.border = ft.Border.all(1, C.ACCENT)
                self._cta_text.color = C.ACCENT
                self._cta_icon.color = C.ACCENT
        else:
            self._submission_area.visible = False
            self._cta_icon.name = web_cta_icon
            self._cta_text.value = web_cta_label
            self._open_btn.bgcolor = C.ACCENT
            self._open_btn.border = None
            self._cta_text.color = C.ON_ACCENT
            self._cta_icon.color = C.ON_ACCENT

        if act_type == "quiz" and self._quiz_player_view is not None:
            account_id = ""
            if callable(self._get_quiz_account_id):
                try:
                    account_id = self._get_quiz_account_id() or ""
                except Exception:
                    logger.debug("Quiz account identity is unavailable", exc_info=True)
            try:
                target, player_state = self._quiz_player_view.prepare_activity(
                    data, account_id
                )
            except Exception:
                logger.warning("Unable to prepare embedded quiz target")
                target, player_state = None, None
            if target is not None and player_state is None:
                self._quiz_launch_target = target
                self._open_btn.visible = browser_available and quiz_exhausted
                status_key = normalize_submission_status(sub_status)
                if quiz_exhausted:
                    self._quiz_open_btn.content = "Hết lượt làm bài"
                    self._quiz_open_btn.disabled = True
                    self._quiz_open_btn.bgcolor = C.SURFACE
                    self._quiz_open_btn.color = C.TEXT_SECONDARY
                elif has_unfinished_attempt is True:
                    self._quiz_open_btn.content = "Tiếp tục làm bài"
                else:
                    self._quiz_open_btn.content = (
                        "Mở bài"
                        if status_key
                        in {
                            "draft",
                            "submitted",
                            "graded",
                            "in_progress",
                            "attempted",
                            "abandoned",
                        }
                        else "Làm bài"
                    )
                self._quiz_open_btn.tooltip = self._quiz_open_btn.content
                self._quiz_open_btn.visible = True
            elif target is not None and player_state == "player_unavailable":
                self._quiz_player_state = "player_unavailable"
                self._quiz_runtime_notice.value = (
                    "Trình xem bài chưa sẵn sàng. "
                    "Hãy mở trong ứng dụng hoặc dùng nút mở bằng trình duyệt ngoài."
                )
                self._quiz_runtime_notice.visible = True
            elif target is not None and player_state == "unsupported_runtime":
                self._quiz_player_state = "unsupported_runtime"
            elif player_state == "requires_safe_exam_browser":
                self._quiz_player_state = "requires_safe_exam_browser"
                self._quiz_runtime_notice.value = (
                    "Bài kiểm tra yêu cầu Safe Exam Browser. Hãy mở bằng trình duyệt."
                )
                self._quiz_runtime_notice.visible = True
            elif player_state == "missing_account":
                self._quiz_player_state = "missing_account"
                self._quiz_auth_btn.visible = True

        if act_type == "quiz" and getattr(self, "_quiz_review_btn", None) is not None:
            review_permitted = bool(quiz_details.get("quiz_review_permitted"))
            review_url = str(quiz_details.get("quiz_review_url") or "").strip()
            review_att_id = int(quiz_details.get("quiz_review_attempt_id") or 0)
            review_att_num = int(quiz_details.get("quiz_review_attempt_number") or 1)
            review_state_lbl = str(quiz_details.get("quiz_review_state_label") or "")
            review_notice = ""
            raw_attempts = quiz_details.get("quiz_attempts")
            has_attempts = isinstance(raw_attempts, (list, tuple)) and len(raw_attempts) > 0
            if (not review_permitted or not review_url) and has_attempts:
                for raw_att in reversed(raw_attempts):
                    if not isinstance(raw_att, Mapping):
                        continue
                    if (
                        bool(raw_att.get("review_permitted"))
                        and str(raw_att.get("review_url") or "").strip()
                    ):
                        review_permitted = True
                        review_url = str(raw_att.get("review_url") or "").strip()
                        review_att_id = int(raw_att.get("attempt_id") or 0)
                        review_att_num = int(raw_att.get("attempt_number") or 1)
                        review_state_lbl = str(raw_att.get("state_label") or "")
                        break
                    if not review_notice and str(raw_att.get("review_notice") or "").strip():
                        review_notice = str(raw_att.get("review_notice") or "").strip()
            if review_permitted and self._is_safe_browser_url(review_url):
                self._quiz_review_url = review_url
                self._quiz_review_attempt = {
                    "attempt_id": review_att_id,
                    "attempt_number": review_att_num,
                    "state_label": review_state_lbl,
                    "review_url": review_url,
                    "source_site": DetailView._resolve_quiz_source_site(data),
                }
                self._quiz_review_btn.disabled = False
                self._quiz_review_btn.visible = True
            else:
                norm_sub = normalize_submission_status(sub_status)
                attempted_without_review = has_attempts or (
                    quiz_details.get("quiz_review_permitted") is False
                    and norm_sub
                    in {
                        "submitted",
                        "graded",
                        "in_progress",
                        "overdue",
                        "abandoned",
                        "attempted",
                    }
                )
                if attempted_without_review:
                    self._quiz_review_btn.visible = True
                    self._quiz_review_btn.disabled = True
                    self._quiz_review_btn.bgcolor = C.SURFACE
                    self._quiz_review_btn.color = C.TEXT_SECONDARY
                    self._quiz_review_btn.tooltip = (
                        review_notice
                        or "Giảng viên chưa cho phép xem lại bài làm này."
                    )
                    self._quiz_review_btn.style = ft.ButtonStyle(
                        shape=ft.RoundedRectangleBorder(radius=8),
                        side=ft.BorderSide(1, C.BORDER),
                        padding=ft.Padding.symmetric(horizontal=16, vertical=13),
                    )

        details = data.get("details")
        if not isinstance(details, Mapping):
            details = {}

        open_time_str = DetailView._coerce_open_time_str(details.get("open_time"))
        if open_time_str:
            self._opentime_txt.value = format_deadline(open_time_str)
        else:
            self._opentime_txt.value = "Không giới hạn"
        self._opentime_row.visible = True

        # Cutoff date display in detail panel (already handled by _apply_deadline_and_cutoff)
        DetailView._apply_deadline_and_cutoff(self, data)

        # Trích xuất thông tin Tên môn học
        full_name = str(details.get("course_full_name") or "")
        self._course_text.value = clean_course_name(full_name or str(data.get("course") or ""))

        # Trạng thái nộp bài
        status_data = details.get("status_data", {})
        if not isinstance(status_data, dict):
            status_data = {}
        rows = []
        label_w = 110 if (callable(getattr(self, "_is_narrow", None)) and self._is_narrow()) else 130
        has_submission_status = False
        seen_non_submission_rows: dict[str, ft.Text] = {}
        if not snapshot_applied:
            self._submission_status_value.value = "Đang đồng bộ với Moodle..."
            self._submission_status_value.color = C.TEXT_SECONDARY
            self._submission_status_value.weight = ft.FontWeight.W_600

        has_explicit_quiz_grade = (not is_assignment) and any(
            " ".join(str(rk).strip().rstrip(":").casefold().split()) in {"điểm", "grade"}
            and rv
            and str(rv).strip() not in ("-", "")
            and "___" not in str(rv)
            for rk, rv in status_data.items()
        )

        for k, v in status_data.items():
            key_norm = " ".join(str(k).strip().rstrip(":").casefold().split())
            if (
                not key_norm
                or key_norm in _SKIP_STATUS_KEYS_CF
                or not v
                or str(v).strip() in ("-", "")
                or "___" in str(v)
            ):
                continue

            if not is_assignment and key_norm == "kết quả":
                if has_explicit_quiz_grade:
                    continue
                translated_key = "Điểm"
            else:
                translated_key = _translate_key(k)

            translated_val = _translate_status(str(v))
            if translated_key in ("Điểm", "Grade") or key_norm == "kết quả":
                translated_val = _format_grade_for_display(translated_val)
            elif translated_key in ("Sửa lần cuối", "Chấm lúc"):
                translated_val = _format_metadata_timestamp(translated_val)

            is_submission_status = (
                key_norm in _SUBMISSION_STATUS_KEYS_CF
                or translated_key == "Trạng thái nộp bài"
            )

            if is_submission_status:
                if not is_assignment:
                    continue
                row_canonical = normalize_submission_status(str(v))
                if row_canonical == "unknown":
                    row_canonical = normalize_submission_status(translated_val)
                if not snapshot_applied or (
                    applied_snapshot_canonical != "unknown"
                    and row_canonical == applied_snapshot_canonical
                ):
                    self._submission_status_value.value = translated_val
                    self._submission_status_value.color = _resolve_submission_status_color(
                        str(v), translated_val
                    )
                    self._submission_status_value.weight = ft.FontWeight.W_600
                if has_submission_status:
                    continue
                has_submission_status = True
                rows.append(
                    ft.Row(
                        controls=[
                            ft.Text(
                                "Trạng thái nộp bài",
                                size=12,
                                color=C.TEXT_SECONDARY,
                                width=label_w,
                            ),
                            self._submission_status_value,
                        ],
                        spacing=8,
                    )
                )
            else:
                dedup_label = translated_key.casefold()
                existing_val_ctrl = seen_non_submission_rows.get(dedup_label)
                if existing_val_ctrl is not None:
                    existing_val_ctrl.value = translated_val
                    continue
                value_control = ft.Text(
                    translated_val,
                    size=12,
                    color=C.TEXT_PRIMARY,
                    expand=True,
                    weight=ft.FontWeight.NORMAL,
                )
                seen_non_submission_rows[dedup_label] = value_control
                rows.append(
                    ft.Row(
                        controls=[
                            ft.Text(
                                translated_key,
                                size=12,
                                color=C.TEXT_SECONDARY,
                                width=label_w,
                            ),
                            value_control,
                        ],
                        spacing=8,
                    )
                )
        if is_assignment and not has_submission_status:
            rows.insert(
                0,
                ft.Row(
                    controls=[
                        ft.Text(
                            "Trạng thái nộp bài",
                            size=12,
                            color=C.TEXT_SECONDARY,
                            width=label_w,
                        ),
                        self._submission_status_value,
                    ],
                    spacing=8,
                ),
            )
        if submission_context_reason:
            self._submission_status_value.value = submission_context_reason
            self._submission_status_value.color = C.WARNING
            self._submission_status_value.weight = ft.FontWeight.W_600
        if rows:
            self._content_col.controls.append(self._section("Trạng thái", rows))

        # Thông tin Quiz
        quiz_rows = []
        attempts = str(details.get("attempts_allowed") or "").strip()
        time_limit = str(details.get("time_limit") or "").strip()
        if attempts:
            quiz_rows.append(ft.Row(controls=[
                ft.Text("Số lần làm:", size=12, color=C.TEXT_SECONDARY, width=label_w),
                ft.Text(attempts, size=12, color=C.TEXT_PRIMARY, expand=True),
            ], spacing=8))
        if time_limit:
            quiz_rows.append(ft.Row(controls=[
                ft.Text("Thời gian:", size=12, color=C.TEXT_SECONDARY, width=label_w),
                ft.Text(time_limit, size=12, color=C.TEXT_PRIMARY, expand=True),
            ], spacing=8))
        quiz_info_items = details.get("quiz_info") or []
        if isinstance(quiz_info_items, (list, tuple)):
            for raw_info in quiz_info_items:
                info = str(raw_info or "").strip()
                if not info:
                    continue
                if attempts and attempts in info:
                    continue
                if time_limit and time_limit in info:
                    continue
                quiz_rows.append(ft.Text(info, size=12, color=C.TEXT_SECONDARY))
        if quiz_rows:
            self._content_col.controls.append(self._section("Thông tin Quiz", quiz_rows))

        # Thông tin Điểm danh
        att_records = details.get("attendance_records") or []
        # Các cột phổ biến, dùng layout đặc biệt
        _ATT_SKIP = {"Description", "Status", "Points", "Ngày", "Ngay", "Date"}
        if isinstance(att_records, (list, tuple)) and att_records:
            att_rows = []
            for rec in att_records:
                if not isinstance(rec, Mapping):
                    continue
                status = str(rec.get("Status") or "")
                status_color = (C.SAFE     if any(x in status.lower() for x in ("present", "có mặt"))
                                else C.CRITICAL if any(x in status.lower() for x in ("absent", "vắng"))
                                else C.TEXT_SECONDARY)
                date_raw = str(
                    rec.get("Ngày") or rec.get("Ngay") or rec.get("Date") or ""
                )
                date_parts = date_raw.split("\n")

                # Các cột phụ khác
                extra_rows = [
                    ft.Row(controls=[
                        ft.Text(str(k), size=11, color=C.TEXT_SECONDARY, width=110),
                        ft.Text(str(v), size=11, color=C.TEXT_PRIMARY, expand=True),
                    ], spacing=8)
                    for k, v in rec.items()
                    if k not in _ATT_SKIP and v
                ]

                att_rows.append(
                    ft.Container(
                        content=ft.Column(controls=[
                            ft.Row(controls=[
                                ft.Column(controls=[
                                    ft.Text(str(rec.get("Description") or ""), size=12,
                                            weight=ft.FontWeight.BOLD, color=C.TEXT_PRIMARY),
                                    ft.Text(date_parts[0] if date_parts else "",
                                            size=11, color=C.TEXT_SECONDARY),
                                    *(
                                        [ft.Text(date_parts[1], size=10, color=C.TEXT_SECONDARY)]
                                        if len(date_parts) > 1 else []
                                    ),
                                ], spacing=2, expand=True),
                                ft.Column(controls=[
                                    ft.Text(status, size=12, color=status_color,
                                            weight=ft.FontWeight.BOLD),
                                    ft.Text(str(rec.get("Points") or ""), size=11,
                                            color=C.TEXT_SECONDARY),
                                ], spacing=2,
                                   horizontal_alignment=ft.CrossAxisAlignment.END),
                            ]),
                            *extra_rows,
                        ], spacing=4),
                        bgcolor=C.SURFACE, border_radius=8,
                        padding=ft.Padding.all(10),
                        border=ft.Border.all(1, C.BORDER),
                    )
                )
            if att_rows:
                self._content_col.controls.append(self._section("Điểm danh", att_rows))

        # Mô tả
        precomputed_md = details.get("description_markdown")
        desc_html = details.get("description_html", "")
        if isinstance(precomputed_md, str):
            desc_md = precomputed_md
        elif desc_html:
            from gui.core.utils import html_to_markdown
            desc_md = html_to_markdown(desc_html)
        else:
            desc_md = ""
        if desc_md:
            self._content_col.controls.append(self._section("Mô tả", [
                ft.Container(
                    content=ft.Markdown(
                        desc_md,
                        selectable=True,
                        extension_set=ft.MarkdownExtensionSet.GITHUB_WEB,
                        on_tap_link=self._handle_link_tap,
                    ),
                    bgcolor=C.SURFACE, border_radius=8,
                    padding=ft.Padding.all(12),
                )
            ]))

        # Chỉ thay đổi giao diện, không tự gọi update

    def _show_demo_lms_guard_snackbar(self) -> None:
        sb = ft.SnackBar(
            content=ft.Row(
                [
                    ft.Icon(ft.Icons.INFO_OUTLINE_ROUNDED, color=C.WARNING, size=16),
                    ft.Text(
                        DEMO_LMS_WEBVIEW_GUARD_MESSAGE,
                        size=13,
                        color=C.TEXT_PRIMARY,
                        expand=True,
                    ),
                ],
                spacing=8,
            ),
            bgcolor=C.SURFACE,
            duration=3000,
        )
        overlay = getattr(self._page, "overlay", None)
        if overlay is not None:
            overlay[:] = [item for item in overlay if not isinstance(item, ft.SnackBar)]
            overlay.append(sb)
            sb.open = True
            update_fn = getattr(self._page, "update", None)
            if callable(update_fn):
                try:
                    update_fn()
                except Exception:
                    pass
            return
        show_dlg = getattr(self._page, "show_dialog", None)
        if callable(show_dlg):
            try:
                show_dlg(sb)
            except (AttributeError, TypeError):
                pass

    def _open_url_in_app(self, url: str, title: str = "") -> None:
        validated = validate_https_url(url)
        if validated is None:
            logger.warning("Blocked invalid or non-HTTPS URL in DetailView")
            return
        if callable(self._on_open_url):
            try:
                sig = inspect.signature(self._on_open_url)
                positional = [
                    p
                    for p in sig.parameters.values()
                    if p.kind
                    in (
                        inspect.Parameter.POSITIONAL_ONLY,
                        inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    )
                ]
                has_varargs = any(
                    p.kind == inspect.Parameter.VAR_POSITIONAL
                    for p in sig.parameters.values()
                )
            except (TypeError, ValueError):
                positional = []
                has_varargs = True
            if has_varargs or len(positional) >= 2:
                res = self._on_open_url(validated, title)
            else:
                res = self._on_open_url(validated)
            if inspect.isawaitable(res):
                run_task = getattr(self._page, "run_task", None)
                if callable(run_task):
                    run_task(lambda: res)
            return
        if is_demo_account(getattr(settings, "UTH_USERNAME", "")) and is_uth_lms_url(
            validated
        ):
            self._show_demo_lms_guard_snackbar()
            return
        InAppWebViewDialog(
            self._page,
            url=validated,
            title=title,
            on_open_external=lambda target: self._launch_external_sync(target),
        ).show()

    def _launch_external_sync(self, url: str) -> None:
        validated = validate_https_url(url)
        if validated is None:
            return
        if callable(self._on_open_external):
            self._on_open_external(validated)
            return
        if is_demo_account(getattr(settings, "UTH_USERNAME", "")) and is_uth_lms_url(
            validated
        ):
            self._show_demo_lms_guard_snackbar()
            return

        async def _launch() -> None:
            try:
                await ft.UrlLauncher().launch_url(validated)
            except Exception as exc:
                logger.warning("Failed to launch external url: %s", exc)

        run_task = getattr(self._page, "run_task", None)
        if callable(run_task):
            run_task(_launch)

    async def _handle_link_tap(self, e):
        title = str(self._current_data.get("title", "") or "")
        self._open_url_in_app(getattr(e, "data", ""), title)

    def show_error_banner(self):
        self._error_banner.visible = True

    # Hàm nội bộ (Private)
    def _section(self, title: str, controls: list) -> ft.Container:
        return ft.Container(
            content=ft.Column(controls=[
                ft.Text(title.upper(), size=10, weight=ft.FontWeight.W_600,
                        color=C.TEXT_SECONDARY),
                ft.Container(
                    content=ft.Column(controls=controls, spacing=8),
                    bgcolor=C.SURFACE, border_radius=8,
                    padding=ft.Padding.all(12),
                    border=ft.Border.all(1, C.BORDER),
                ),
            ], spacing=6),
        )

    def _emit_blocked_quiz_launch_telemetry_once(self) -> None:
        current_data = getattr(self, "_current_data", None)
        if not isinstance(current_data, Mapping):
            return
        if str(current_data.get("type", "")).casefold() != "quiz":
            return
        if getattr(self, "_quiz_blocked_telemetry_emitted", False):
            return
        state = getattr(self, "_quiz_player_state", None)
        if state == "requires_safe_exam_browser":
            self._quiz_blocked_telemetry_emitted = True
            DetailView._emit_quiz_telemetry(self, "player_blocked_seb", current_data)
        elif state in {"player_unavailable", "unsupported_runtime"}:
            self._quiz_blocked_telemetry_emitted = True
            DetailView._emit_quiz_telemetry(self, "player_unavailable", current_data)

    async def _open_in_app(self, e=None):
        DetailView._emit_blocked_quiz_launch_telemetry_once(self)
        title = str(self._current_data.get("title", "") or "")
        self._open_url_in_app(self._current_url, title)

    async def _open_external(self, e=None):
        DetailView._emit_blocked_quiz_launch_telemetry_once(self)
        validated = validate_https_url(self._current_url)
        if validated is None:
            return
        if callable(self._on_open_external):
            self._on_open_external(validated)
            return
        if is_demo_account(getattr(settings, "UTH_USERNAME", "")) and is_uth_lms_url(
            validated
        ):
            self._show_demo_lms_guard_snackbar()
            return
        await ft.UrlLauncher().launch_url(validated)

    async def _open_browser(self, e):
        await self._open_in_app(e)

    def show_quiz_runtime_notice(self, message: str) -> None:
        """Display an inline quiz notice on DetailView."""
        notice = getattr(self, "_quiz_runtime_notice", None)
        if notice is None:
            return
        notice.value = str(message or "").strip()
        notice.visible = bool(notice.value)
        try:
            self._page.update()
        except Exception:
            pass

    async def _open_quiz_review(self, _event=None):
        """Open native quiz review for both Courses (4.3) and THNN (4.5)."""
        review_btn = getattr(self, "_quiz_review_btn", None)
        if review_btn is not None and getattr(review_btn, "disabled", False):
            return
        review_url = str(getattr(self, "_quiz_review_url", "") or "").strip()
        attempt_meta = getattr(self, "_quiz_review_attempt", None)
        if not review_url or not self._is_safe_browser_url(review_url):
            return
        if callable(getattr(self, "_on_open_quiz_review", None)):
            res = self._on_open_quiz_review(
                dict(self._current_data),
                dict(attempt_meta or {"review_url": review_url}),
            )
            if inspect.isawaitable(res):
                await res
            return

        title = str(self._current_data.get("title") or "Xem lại bài làm")
        view_generation = getattr(self, "_view_generation", 0)
        account_generation = getattr(self, "_account_generation", 0)
        expected_epoch = self._effective_expected_account_epoch()
        target_url = self._current_url

        client = self._get_client() if callable(self._get_client) else None
        open_session_fn = getattr(client, "open_session_url", None) if client is not None else None
        client_origin = (
            str(getattr(client, "moodle_site_origin", "") or "").rstrip("/").casefold()
            if client is not None
            else ""
        )
        rev_parsed = urlsplit(review_url)
        rev_origin = f"{rev_parsed.scheme.casefold()}://{rev_parsed.netloc.casefold()}"
        if callable(open_session_fn) and (not client_origin or client_origin == rev_origin):
            meta = dict(attempt_meta or {})

            def _fetch_and_parse_review():
                from core.courses.activity_service import parse_quiz_review_html_page

                final_u, html_text, redir = open_session_fn(review_url)
                if redir or not html_text:
                    return None
                return parse_quiz_review_html_page(
                    html_text,
                    attempt_id=int(meta.get("attempt_id") or 0),
                    attempt_number=int(meta.get("attempt_number") or 1),
                    state_label=str(meta.get("state_label") or ""),
                    final_url=final_u or review_url,
                )

            try:
                report = await asyncio.to_thread(_fetch_and_parse_review)
            except Exception:
                logger.debug(
                    "Native DetailView quiz review fallback to WebView", exc_info=True
                )
                report = None

            if (
                getattr(self, "_view_generation", 0) != view_generation
                or self._current_url != target_url
                or not self._is_account_context_current(
                    account_generation, expected_epoch
                )
            ):
                return

            if report is not None:
                if report.questions:
                    self.show_native_quiz_review_dialog(title, review_url, report)
                    return
                if getattr(report, "review_not_permitted", False):
                    self.show_quiz_runtime_notice(
                        getattr(report, "notice", "")
                        or "Giảng viên chưa cho phép xem lại chi tiết bài làm này."
                    )
                    return

        if (
            getattr(self, "_view_generation", 0) != view_generation
            or self._current_url != target_url
            or not self._is_account_context_current(account_generation, expected_epoch)
        ):
            return

        if callable(self._on_open_url):
            res = self._on_open_url(review_url, f"Xem lại: {title}")
            if inspect.isawaitable(res):
                await res
            return
        await self._open_in_app(_event)

    def show_native_quiz_review_dialog(
        self, title: str, review_url: str, report: Any
    ) -> None:
        self._show_native_quiz_review_dialog(title, review_url, report)

    def _show_native_quiz_review_dialog(self, title: str, review_url: str, report: Any) -> None:
        items: list[ft.Control] = []
        headline = report.grade_text or f"{report.correct_count}/{len(report.questions)} câu đúng"
        items.append(
            ft.Text(
                f"Lần {report.attempt_number} · {report.state_label} · {headline}",
                size=13,
                weight=ft.FontWeight.W_600,
                color=C.TEXT_PRIMARY,
            )
        )
        if getattr(report, "has_rich_media", False):
            items.append(
                ft.Text(
                    "Bài làm có âm thanh/hình ảnh/Cloze — dùng 'Mở WebView' để xem đầy đủ.",
                    size=11,
                    color=C.WARNING,
                )
            )
        for q in report.questions:
            q_head = f"Câu {q.display_number} ({q.status_label or 'Đã chấm'})"
            q_lines = [
                ft.Text(q_head, size=12, weight=ft.FontWeight.W_600, color=C.TEXT_PRIMARY),
                ft.Text(q.question_text or "", size=12, color=C.TEXT_PRIMARY, selectable=True),
            ]
            if q.right_answer_text:
                q_lines.append(
                    ft.Text(
                        f"Đáp án đúng: {q.right_answer_text}",
                        size=11,
                        color=C.SAFE,
                        selectable=True,
                    )
                )
            items.append(
                ft.Container(
                    bgcolor=C.BG,
                    border=ft.Border.all(1, C.BORDER),
                    border_radius=8,
                    padding=10,
                    content=ft.Column(spacing=4, controls=q_lines),
                )
            )

        def _close_dlg(_e=None):
            dlg.open = False
            try:
                self._page.pop_dialog()
            except Exception:
                pass
            try:
                self._page.update()
            except Exception:
                pass

        async def _open_web(_e=None):
            _close_dlg()
            if callable(self._on_open_url):
                res = self._on_open_url(review_url, title)
                if inspect.isawaitable(res):
                    await res

        actions: list[ft.Control] = []
        if callable(self._on_open_url):
            actions.append(
                ft.TextButton(
                    "Mở WebView",
                    on_click=_open_web,
                )
            )
        actions.append(ft.TextButton("Đóng", on_click=_close_dlg))

        dlg = ft.AlertDialog(
            modal=True,
            bgcolor=C.SURFACE,
            title=ft.Text(f"Xem lại: {title}", size=15, color=C.TEXT_PRIMARY),
            content=ft.Container(
                width=520,
                height=440,
                content=ft.ListView(controls=items, spacing=8, expand=True),
            ),
            actions=actions,
            actions_alignment=ft.MainAxisAlignment.END,
        )
        try:
            self._page.show_dialog(dlg)
        except Exception:
            dlg.open = True
        try:
            self._page.update()
        except Exception:
            pass

    async def _open_quiz(self, _event=None):
        if self._quiz_open_btn.disabled:
            return
        target = self._quiz_launch_target
        if target is None or self._quiz_player_view is None:
            DetailView._emit_blocked_quiz_launch_telemetry_once(self)
            return
        account_id = ""
        if callable(self._get_quiz_account_id):
            try:
                account_id = self._get_quiz_account_id() or ""
            except Exception:
                logger.debug("Quiz account identity is unavailable", exc_info=True)
        if is_demo_account(account_id or getattr(settings, "UTH_USERNAME", "")):
            self._show_demo_lms_guard_snackbar()
            return
        open_for_account = getattr(
            self._quiz_player_view, "open_activity_for_account", None
        )
        if callable(open_for_account):
            opened = open_for_account(
                target,
                self._current_data,
                account_id,
                on_entry_unavailable=self._on_quiz_entry_unavailable,
            )
        else:
            opened = self._quiz_player_view.open_activity(target, self._current_data)
        if not opened and not self._quiz_player_view.visible:
            if not callable(
                getattr(self._quiz_player_view, "_on_telemetry_quiz_action", None)
            ):
                DetailView._emit_quiz_telemetry(
                    self, "player_unavailable", self._current_data
                )
            self._quiz_blocked_telemetry_emitted = True
            self._open_btn.visible = True
            self._quiz_open_btn.visible = False
            self._quiz_open_btn.disabled = False
            self._quiz_runtime_notice.value = (
                "Trình xem bài chưa sẵn sàng. "
                "Hãy mở trong ứng dụng hoặc dùng nút mở bằng trình duyệt ngoài."
            )
            self._quiz_runtime_notice.visible = True
        try:
            self._page.update()
        except Exception:
            pass

    async def _on_quiz_entry_unavailable(self, activity, reason: str):
        """Apply a confirmed attempt state while preserving browser actions."""
        activity_url = activity.get("url") if isinstance(activity, Mapping) else None
        if activity_url and activity_url != self._current_url:
            return
        if reason in {
            "requires_safe_exam_browser",
            "quiz_unavailable",
            "unsupported_action",
            "preflight_validation_failed",
            "entry_not_opened",
        }:
            self._quiz_blocked_telemetry_emitted = True
        if reason == "attempts_exhausted":
            updated = dict(self._current_data or {})
            details = updated.get("details")
            details = dict(details) if isinstance(details, Mapping) else {}
            details["quiz_attempts_remaining"] = 0
            details["quiz_has_unfinished_attempt"] = False
            updated["details"] = details
            self.update_detail(updated)
        else:
            messages = {
                "quiz_closed": "Bài kiểm tra hiện đã đóng.",
                "quiz_unavailable": "Bài kiểm tra hiện không thể mở.",
                "unsupported_action": "Bài kiểm tra hiện không thể mở trong ứng dụng.",
                "preflight_validation_failed": "Không thể xác nhận điều kiện trước khi làm bài. Hãy mở trang web để kiểm tra.",
                "requires_safe_exam_browser": "Bài kiểm tra yêu cầu Safe Exam Browser. Hãy mở bằng trình duyệt.",
                "entry_in_progress": "Bài kiểm tra đang được thực hiện.",
                "entry_not_opened": "Không thể mở lượt làm bài.",
            }
            if reason in {"requires_safe_exam_browser", "quiz_closed"}:
                self._quiz_open_btn.visible = False
                self._open_btn.visible = self._is_safe_browser_url(self._current_url)
            self._quiz_runtime_notice.value = messages.get(
                reason,
                "Không thể mở bài trong ứng dụng. Hãy mở trong ứng dụng hoặc thử nút mở bằng trình duyệt ngoài.",
            )
            self._quiz_runtime_notice.visible = bool(self._quiz_runtime_notice.value)
        try:
            self._page.update()
        except Exception:
            pass
        await self.focus_quiz_opener()

    async def _login_for_quiz(self, _event=None):
        player_view = self._quiz_player_view
        request_app_auth = getattr(player_view, "request_app_auth", None)
        if not callable(request_app_auth):
            return

        async def refresh_quiz_target():
            self.update_detail(dict(self._current_data))
            try:
                self._page.update()
            except Exception:
                pass

        try:
            await request_app_auth(refresh_quiz_target)
        except Exception:
            logger.warning("Quiz app login could not be opened")

    async def focus_quiz_opener(self) -> None:
        """Restore keyboard focus after the quiz surface closes when possible."""
        control = self._quiz_open_btn
        if self._quiz_open_btn.disabled or not self._quiz_open_btn.visible:
            control = (
                self._header_open_btn
                if self._header_open_btn.visible
                else self._open_btn
            )
        if not getattr(control, "visible", False):
            return
        try:
            await control.focus()
        except Exception:
            pass

    # In-App Submission

    async def _on_pick_files(self, e):
        """Mở file picker để chọn file nộp bài."""
        if self._is_uploading:
            return
        try:
            files = await ft.FilePicker().pick_files(
                dialog_title="Chọn file nộp bài",
                allow_multiple=True,
                with_data=bool(
                    platform_utils.IS_MOBILE or getattr(self._page, "web", False)
                ),
            )
            if files:
                # Append mode: thêm vào danh sách hiện tại
                existing_names = {f.name for f in self._selected_files}
                for f in files:
                    if f.name not in existing_names:
                        self._selected_files.append(f)
                        existing_names.add(f.name)
                self._update_file_preview()
        except Exception as ex:
            logger.error("FilePicker error: %s", ex)

    def _update_file_preview(self):
        """Cập nhật danh sách file đã chọn trong UI."""
        self._file_list_col.controls.clear()
        for i, f in enumerate(self._selected_files):
            size_kb = (f.size or 0) / 1024
            size_str = f"{size_kb:.1f} KB" if size_kb < 1024 else f"{size_kb/1024:.1f} MB"
            row = ft.Container(
                content=ft.Row(
                    controls=[
                        ft.Icon(ft.Icons.DESCRIPTION_ROUNDED, size=16, color=C.ACCENT),
                        ft.Text(f.name, size=12, color=C.TEXT_PRIMARY, expand=True,
                                max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                        ft.Text(size_str, size=11, color=C.TEXT_SECONDARY),
                        ft.Semantics(
                            label="Xóa file khỏi danh sách",
                            button=True,
                            content=ft.IconButton(
                                ft.Icons.CLOSE_ROUNDED, icon_size=14,
                                icon_color=C.TEXT_SECONDARY,
                                tooltip="Xóa file khỏi danh sách",
                                on_click=self._create_remove_handler(i),
                                padding=0,
                                size_constraints=ft.BoxConstraints(
                                    min_width=44, max_width=44, min_height=44, max_height=44
                                ),
                            ),
                        ),
                    ],
                    spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                bgcolor=C.BG,
                border=ft.Border.all(1, C.BORDER),
                border_radius=6,
                padding=ft.Padding.symmetric(horizontal=10, vertical=6),
            )
            self._file_list_col.controls.append(row)

        has_files = len(self._selected_files) > 0
        self._file_list_col.visible = has_files
        self._submit_btn.visible = has_files
        self._upload_status.visible = False
        self._upload_progress.visible = False
        # Show upload mode toggle when there are both new files and existing submitted files
        self._upload_mode_row.visible = has_files and bool(self._submitted_files)
        self._render_submission_policy()
        self._page.update()


    async def _on_confirm_batch_delete_async(self, e):
        self._confirm_batch_delete()

    async def _on_toggle_multiselect_async(self, e):
        self._toggle_multiselect()

    async def _on_mode_overwrite_async(self, e):
        self._set_upload_mode(True)

    async def _on_mode_append_async(self, e):
        self._set_upload_mode(False)

    def _create_remove_handler(self, idx):
        async def handler(e):
            self._remove_file(idx)
        return handler

    def _remove_file(self, index: int):
        """Xóa file khỏi danh sách đã chọn."""
        if 0 <= index < len(self._selected_files):
            self._selected_files.pop(index)
            self._update_file_preview()

    def _set_upload_mode(self, overwrite: bool):
        """Chuyển chế độ upload: ghi đè hoặc thêm file."""
        if self._is_uploading:
            return
        self._upload_mode_overwrite = overwrite
        if overwrite:
            # Overwrite active
            self._mode_overwrite_btn.bgcolor = C.ACCENT
            self._mode_overwrite_btn.border = None
            self._mode_overwrite_btn.content.controls[0].color = C.ON_ACCENT
            self._mode_overwrite_btn.content.controls[1].color = C.ON_ACCENT
            self._mode_overwrite_btn.content.controls[1].weight = ft.FontWeight.W_600
            # Append inactive
            self._mode_append_btn.bgcolor = C.BG
            self._mode_append_btn.border = ft.Border.all(1, C.BORDER)
            self._mode_append_btn.content.controls[0].color = C.TEXT_SECONDARY
            self._mode_append_btn.content.controls[1].color = C.TEXT_SECONDARY
            self._mode_append_btn.content.controls[1].weight = ft.FontWeight.W_500
            self._upload_mode_warning_icon.name = ft.Icons.WARNING_AMBER_ROUNDED
            self._upload_mode_warning_text.value = "Sẽ ghi đè toàn bộ file đã nộp trước đó."
        else:
            # Append active
            self._mode_append_btn.bgcolor = C.ACCENT
            self._mode_append_btn.border = None
            self._mode_append_btn.content.controls[0].color = C.ON_ACCENT
            self._mode_append_btn.content.controls[1].color = C.ON_ACCENT
            self._mode_append_btn.content.controls[1].weight = ft.FontWeight.W_600
            # Overwrite inactive
            self._mode_overwrite_btn.bgcolor = C.BG
            self._mode_overwrite_btn.border = ft.Border.all(1, C.BORDER)
            self._mode_overwrite_btn.content.controls[0].color = C.TEXT_SECONDARY
            self._mode_overwrite_btn.content.controls[1].color = C.TEXT_SECONDARY
            self._mode_overwrite_btn.content.controls[1].weight = ft.FontWeight.W_500
            self._upload_mode_warning_icon.name = ft.Icons.INFO_OUTLINE_ROUNDED
            self._upload_mode_warning_icon.color = C.ACCENT
            self._upload_mode_warning_text.color = C.TEXT_SECONDARY
            self._upload_mode_warning_text.value = (
                "Chỉ tải lên file mới; file đã nộp trước đó được giữ nguyên trên Moodle."
            )
        self._page.update()

    def _apply_submission_snapshot(
        self,
        snapshot: SubmissionSnapshot,
        *,
        expected_account_epoch: int | None = None,
    ):
        """Replace displayed submission state with one authoritative snapshot."""
        self._submission_snapshot = snapshot
        self._submission_fingerprint = snapshot.fingerprint
        self._submission_policy = SubmissionUiPolicy.from_snapshot(snapshot)
        self._submitted_files = DetailView._submitted_file_dicts(snapshot.remote_files)
        self._last_server_status = DetailView._map_submission_status(snapshot.raw_status)
        DetailView._update_visible_submission_status(self, snapshot.raw_status)
        self._render_submission_policy()
        self._build_submitted_files_ui()

        DetailView._notify_submission_status(
            self,
            snapshot,
            self._current_url,
            expected_account_epoch=expected_account_epoch,
        )

    @staticmethod
    def _map_submission_status(raw_status: str) -> str:
        return {
            "submitted": "Đã nộp",
            "draft": "Bản nháp",
            "new": "Chưa nộp",
            "reopened": "Được mở lại",
            "graded": "Đã chấm điểm",
        }.get(raw_status, raw_status)

    def _update_visible_submission_status(self, raw_status: str):
        status = DetailView._map_submission_status(raw_status)
        colors = {
            "new": C.CRITICAL,
            "draft": C.WARNING,
            "reopened": C.WARNING,
            "submitted": C.SAFE,
            "graded": C.SAFE,
        }
        self._submission_status_value.value = status
        self._submission_status_value.color = colors.get(raw_status, C.TEXT_PRIMARY)
        self._submission_status_value.weight = ft.FontWeight.W_600

    def _notify_submission_status(
        self,
        snapshot: SubmissionSnapshot,
        target_url: str,
        *,
        expected_account_epoch: int | None = None,
        course_id: int | None = None,
    ):
        status = DetailView._map_submission_status(snapshot.raw_status)
        same_target = target_url == self._current_url
        if same_target:
            self._last_server_status = status
            self._current_data["submission_status"] = status
        if status and self._on_status_changed and target_url:
            epoch = (
                expected_account_epoch
                if expected_account_epoch is not None
                else DetailView._effective_expected_account_epoch(self)
            )
            # Only read _current_data when target_url still matches the displayed card;
            # background completions after navigating away must never inherit the new card's metadata.
            cur_data = (
                self._current_data
                if (same_target and isinstance(self._current_data, Mapping))
                else {}
            )
            site_identity = str(cur_data.get("site_identity") or "").strip()
            raw_cmid = getattr(snapshot, "cmid", None) or cur_data.get("cmid")
            try:
                cmid = int(raw_cmid) if raw_cmid is not None and not isinstance(raw_cmid, bool) else 0
            except (TypeError, ValueError):
                cmid = 0
            raw_cid = course_id if course_id is not None else cur_data.get("course_id")
            try:
                resolved_course_id = (
                    int(raw_cid)
                    if raw_cid is not None and not isinstance(raw_cid, bool) and int(raw_cid) > 0
                    else None
                )
            except (TypeError, ValueError):
                resolved_course_id = None

            call_kwargs: dict[str, Any] = {}
            try:
                sig = inspect.signature(self._on_status_changed)
                has_var_kw = any(
                    p.kind == inspect.Parameter.VAR_KEYWORD
                    for p in sig.parameters.values()
                )
                params = sig.parameters
                if epoch is not None and (has_var_kw or "expected_account_epoch" in params):
                    call_kwargs["expected_account_epoch"] = epoch
                if site_identity and (has_var_kw or "site_identity" in params):
                    call_kwargs["site_identity"] = site_identity
                if cmid > 0 and (has_var_kw or "cmid" in params):
                    call_kwargs["cmid"] = cmid
                if resolved_course_id is not None and (has_var_kw or "course_id" in params):
                    call_kwargs["course_id"] = resolved_course_id
            except (TypeError, ValueError):
                call_kwargs = {}

            if call_kwargs:
                self._on_status_changed(target_url, status, **call_kwargs)
                return
            self._on_status_changed(target_url, status)

    def _apply_mutation_result(
        self,
        result: SubmissionMutationResult,
        *,
        expected_account_epoch: int | None = None,
    ):
        """Render verified server truth, retaining the last truth if refresh failed."""
        if result.snapshot is not None:
            try:
                self._apply_submission_snapshot(
                    result.snapshot,
                    expected_account_epoch=expected_account_epoch,
                )
            except TypeError:
                self._apply_submission_snapshot(result.snapshot)
            if result.partial:
                changed = DetailView._reconcile_selected_files(
                    self, result.snapshot
                )
                if changed and hasattr(self, "_update_file_preview"):
                    self._update_file_preview()
        if result.ok and result.outcome is MutationOutcome.DRAFT_SAVED:
            color = C.WARNING
        elif result.ok:
            color = C.SAFE
        else:
            color = C.CRITICAL
        self._show_upload_status(mutation_message(result), color)

    def _reconcile_selected_files(self, snapshot: SubmissionSnapshot) -> bool:
        """Drop pending picker entries already verified in a partial result."""
        use_exact_size = bool(getattr(snapshot, "has_exact_file_sizes", True))
        if use_exact_size:
            verified = Counter(
                (normalize_filepath(item.filepath), item.name, item.size)
                for item in snapshot.remote_files
            )
        else:
            verified = Counter(
                (normalize_filepath(item.filepath), item.name)
                for item in snapshot.remote_files
            )
        pending = []
        for item in self._selected_files:
            if use_exact_size:
                identity: tuple[Any, ...] = (
                    normalize_filepath(getattr(item, "filepath", "/") or "/"),
                    getattr(item, "name", "file"),
                    int(getattr(item, "size", 0) or 0),
                )
            else:
                identity = (
                    normalize_filepath(getattr(item, "filepath", "/") or "/"),
                    getattr(item, "name", "file"),
                )
            if verified[identity]:
                verified[identity] -= 1
            else:
                pending.append(item)
        changed = len(pending) != len(self._selected_files)
        if changed:
            self._selected_files[:] = pending
        return changed

    def _selected_file_models(self) -> tuple[SelectedFile, ...]:
        selected = []
        for item in self._selected_files:
            selected.append(
                SelectedFile(
                    name=getattr(item, "name", "file"),
                    size=int(getattr(item, "size", 0) or 0),
                    mimetype=getattr(item, "mime_type", "") or "",
                    source_path=getattr(item, "path", "") or "",
                )
            )
        return tuple(selected)

    def _selected_submission_files(self) -> tuple[SelectedSubmissionFile, ...]:
        """Capture picker payloads without reading disk-backed desktop files into RAM."""
        payloads = []
        for item in self._selected_files:
            content = getattr(item, "bytes", None)
            raw_path = getattr(item, "path", None)
            filepath = getattr(item, "filepath", "/") or "/"
            name = getattr(item, "name", "file")
            if isinstance(content, bytes):
                payloads.append(
                    SelectedSubmissionFile(
                        name=name,
                        bytes=content,
                        filepath=filepath,
                    )
                )
            elif raw_path:
                payloads.append(
                    SelectedSubmissionFile(
                        name=name,
                        bytes=b"",
                        filepath=filepath,
                        source_path=Path(str(raw_path)),
                    )
                )
        return tuple(payloads)

    def _build_file_intent(
        self,
        operation: MutationOperation,
        *,
        finalize: bool,
        remove_identities: tuple[FileIdentity, ...] = (),
        rename_identity: FileIdentity | None = None,
        new_name: str = "",
        new_filepath: str = "/",
        accept_statement_override: bool | None = None,
    ) -> FileMutationIntent:
        if accept_statement_override is not None:
            accepted = bool(accept_statement_override)
        else:
            statement_value = getattr(self._submission_statement, "value", False)
            accepted = statement_value if isinstance(statement_value, bool) else False
        return FileMutationIntent(
            operation=operation,
            selected_files=DetailView._selected_file_models(self),
            remove_identities=remove_identities,
            rename_identity=rename_identity,
            new_name=new_name,
            new_filepath=new_filepath,
            finalize=finalize,
            accept_statement=accepted,
            expected_fingerprint=self._submission_fingerprint,
        )

    def _render_submission_policy(self):
        policy = self._submission_policy
        if policy is None:
            return
        snapshot = self._submission_snapshot
        busy = self._is_uploading
        has_selected = bool(self._selected_files)
        has_any_files = has_selected or bool(self._submitted_files)
        has_submission_content = has_any_files or bool(
            snapshot and snapshot.online_text.strip()
        )
        timelimit_gated = bool(snapshot and getattr(snapshot, "has_timelimit_gate", False))
        time_rem = str(getattr(snapshot, "time_remaining_text", "") or "").strip() if snapshot else ""

        self._file_list_col.disabled = busy
        self._upload_mode_row.disabled = busy
        self._upload_mode_row.visible = (
            has_selected
            and bool(self._submitted_files)
            and policy.show_picker
            and not busy
        )

        draft_banner = getattr(self, "_draft_warning_banner", None)
        if draft_banner is not None:
            draft_banner.visible = bool(
                snapshot and snapshot.submission_drafts and snapshot.raw_status == "draft"
            )
        tr_banner = getattr(self, "_timelimit_remaining_banner", None)
        tr_txt = getattr(self, "_timelimit_remaining_text", None)
        if tr_banner is not None and tr_txt is not None:
            if not timelimit_gated and time_rem:
                tr_txt.value = f"Thời gian còn lại: {time_rem}"
                tr_banner.visible = True
            else:
                tr_banner.visible = False
        tl_btn = getattr(self, "_timelimit_webview_btn", None)
        if tl_btn is not None:
            tl_btn.visible = timelimit_gated and not busy

        self._submission_area.visible = (
            policy.show_picker
            or policy.show_finalize
            or bool(policy.edit_reason)
            or bool(draft_banner and draft_banner.visible)
        )
        self._pick_btn.visible = policy.show_picker and not busy

        save_draft_btn = getattr(self, "_save_draft_btn", None)
        if policy.show_save_draft and policy.show_finalize and has_selected:
            self._submit_btn.visible = not busy
            self._submit_btn.content.controls[1].value = "Tải lên & Nộp chính thức"
            if save_draft_btn is not None:
                save_draft_btn.visible = not busy
            # Hide standalone finalize button when local files are pending upload
            self._finalize_btn.visible = False
        else:
            if save_draft_btn is not None:
                save_draft_btn.visible = False
            self._submit_btn.visible = (
                has_selected
                and not busy
                and (policy.show_save_submission or policy.show_save_draft)
            )
            self._submit_btn.content.controls[1].value = policy.primary_action_label
            self._finalize_btn.visible = (
                (not has_selected)
                and has_submission_content
                and policy.show_finalize
                and not busy
            )

        self._submission_statement.visible = (
            has_submission_content and policy.show_statement and not busy
        )
        self._submission_policy_text.value = policy.edit_reason or policy.limit_text
        self._submission_policy_text.color = (
            C.WARNING if policy.edit_reason else C.TEXT_SECONDARY
        )
        self._submission_policy_text.visible = True
        self._build_submitted_files_ui()

    async def _on_submit(self, e=None):
        if self._is_uploading:
            return
        operation = (
            MutationOperation.REPLACE
            if self._upload_mode_overwrite
            else MutationOperation.ADD
        )
        policy = self._submission_policy
        if policy and policy.show_save_draft and policy.show_finalize:
            self._pending_finalize_confirm = (operation, True)
            dlg = getattr(self, "_finalize_confirm_dialog", None)
            if dlg is not None:
                if dlg not in self._page.overlay:
                    self._page.overlay.append(dlg)
                dlg.open = True
                self._page.update()
                return
            await self._request_file_mutation(operation, finalize=True)
            return
        await self._request_file_mutation(operation, finalize=False)

    async def _on_save_draft_only(self, e=None):
        if self._is_uploading:
            return
        operation = (
            MutationOperation.REPLACE
            if self._upload_mode_overwrite
            else MutationOperation.ADD
        )
        await self._request_file_mutation(operation, finalize=False)

    def _close_finalize_confirm(self, e=None):
        self._pending_finalize_confirm = None
        dlg = getattr(self, "_finalize_confirm_dialog", None)
        if dlg is not None:
            dlg.open = False
        if getattr(self, "_page", None) is not None:
            self._page.update()

    async def _confirm_finalize_upload(self, e=None):
        pending = self._pending_finalize_confirm
        self._pending_finalize_confirm = None
        dlg = getattr(self, "_finalize_confirm_dialog", None)
        if dlg is not None:
            dlg.open = False
        if getattr(self, "_page", None) is not None:
            self._page.update()
        if pending is not None:
            await self._request_file_mutation(pending[0], finalize=pending[1])

    def _on_cancel_upload(self, e=None):
        cancel_ev = getattr(self, "_upload_cancel_event", None)
        if cancel_ev is not None:
            cancel_ev.set()
        btn = getattr(self, "_upload_cancel_btn", None)
        if btn is not None:
            btn.disabled = True
        self._show_upload_status("Đang hủy tải tệp lên Moodle...", C.WARNING)
        if getattr(self, "_page", None) is not None:
            self._page.update()

    def _handle_upload_progress(self, event: UploadProgressEvent) -> None:
        total = max(1, int(event.total_bytes))
        sent = max(0, min(int(event.sent_bytes), total))
        ratio = sent / total
        pct = int(round(ratio * 100))
        mb_s = max(0.0, float(event.speed_bps)) / (1024.0 * 1024.0)
        self._upload_progress.visible = True
        self._upload_progress.value = ratio
        btn = getattr(self, "_upload_cancel_btn", None)
        if btn is not None:
            btn.visible = True
            btn.disabled = bool(
                self._upload_cancel_event is not None
                and self._upload_cancel_event.is_set()
            )
        self._show_upload_status(
            f"Đang tải tệp {event.file_index}/{event.total_files} · {pct}% ({mb_s:.1f} MB/s)...",
            C.TEXT_SECONDARY,
        )
        page = getattr(self, "_page", None)
        if page is not None:
            try:
                page.update()
            except Exception:
                pass

    def _handle_upload_committing(self) -> None:
        self._upload_progress.visible = True
        self._upload_progress.value = None
        btn = getattr(self, "_upload_cancel_btn", None)
        if btn is not None:
            btn.disabled = True
        self._show_upload_status(
            "Đang xác nhận & lưu bài trên Moodle...", C.TEXT_SECONDARY
        )
        page = getattr(self, "_page", None)
        if page is not None:
            try:
                page.update()
            except Exception:
                pass

    def _show_statement_consent_modal(
        self,
        statement_text: str,
        pending_action: tuple[Any, ...],
    ) -> None:
        self._pending_statement_action = pending_action
        txt = (statement_text or "").strip() or (
            "Tôi xác nhận bài nộp này là sản phẩm của riêng mình."
        )
        self._statement_confirm_text.value = txt
        self._statement_confirm_checkbox.value = False
        self._statement_confirm_error.value = ""
        self._statement_confirm_error.visible = False
        dlg = self._statement_confirm_dialog
        if dlg not in self._page.overlay:
            self._page.overlay.append(dlg)
        dlg.open = True
        self._page.update()

    def _close_statement_modal(self, e=None) -> None:
        self._pending_statement_action = None
        dlg = getattr(self, "_statement_confirm_dialog", None)
        if dlg is not None:
            dlg.open = False
        if getattr(self, "_page", None) is not None:
            self._page.update()

    async def _confirm_statement_modal(self, e=None) -> None:
        if getattr(self._statement_confirm_checkbox, "value", False) is not True:
            self._statement_confirm_error.value = (
                "Vui lòng đánh dấu đồng ý với cam kết trước khi tiếp tục."
            )
            self._statement_confirm_error.visible = True
            self._page.update()
            return
        pending = self._pending_statement_action
        self._pending_statement_action = None
        self._statement_confirm_dialog.open = False
        self._page.update()
        if not pending:
            return
        kind = pending[0]
        if kind == "finalize":
            expected_fp = str(pending[1] or "")
            await self._execute_finalize_submission(
                accept_statement_override=True,
                expected_fingerprint_override=expected_fp,
            )
        elif kind == "mutate":
            (
                _kind,
                operation,
                finalize,
                remove_identities,
                rename_identity,
                new_name,
                new_filepath,
            ) = pending
            await self._execute_file_mutation(
                operation,
                finalize,
                remove_identities=remove_identities,
                rename_identity=rename_identity,
                new_name=new_name,
                new_filepath=new_filepath,
                accept_statement_override=True,
            )

    async def _on_finalize(self, e=None):
        await self._request_finalize_submission()

    async def _request_finalize_submission(self):
        if self._is_uploading:
            return
        policy = self._submission_policy
        if policy is None or not policy.show_finalize:
            return
        if policy.show_statement:
            if getattr(self._submission_statement, "value", False) is not True:
                self._show_upload_status(
                    "Bạn cần xác nhận cam kết trước khi nộp bài.", C.WARNING
                )
                return
        await self._execute_finalize_submission()

    async def _request_file_mutation(
        self, operation: MutationOperation, *, finalize: bool
    ):
        if self._is_uploading:
            return
        policy = self._submission_policy
        if finalize and policy and policy.show_statement:
            if getattr(self._submission_statement, "value", False) is not True:
                self._show_upload_status(
                    "Bạn cần xác nhận cam kết trước khi nộp bài.", C.WARNING
                )
                return
        if operation is MutationOperation.REPLACE and self._submitted_files:
            self._pending_file_mutation = (operation, finalize)
            self._show_replace_confirmation()
            return
        await self._execute_file_mutation(operation, finalize)

    def _show_replace_confirmation(self):
        dialog = self._replace_confirm_dialog
        if dialog not in self._page.overlay:
            self._page.overlay.append(dialog)
        dialog.open = True
        self._page.update()

    def _close_replace_confirmation(self, e=None):
        self._replace_confirm_dialog.open = False
        self._pending_file_mutation = None
        self._page.update()

    async def _confirm_replace_mutation(self, e=None):
        pending = self._pending_file_mutation
        self._pending_file_mutation = None
        dialog = getattr(self, "_replace_confirm_dialog", None)
        if dialog is not None:
            dialog.open = False
        page = getattr(self, "_page", None)
        if page is not None:
            page.update()
        if pending is not None:
            await self._execute_file_mutation(*pending)

    @staticmethod
    def _resolve_quiz_source_site(data: Mapping[str, Any] | None) -> str:
        if isinstance(data, Mapping):
            site_id = str(data.get("site_identity") or "").strip().casefold()
            if site_id == "thnn" or str(data.get("source") or "") == "thnn_sync":
                return "thnn"
            raw_url = str(data.get("url") or "").strip()
            if raw_url:
                host = (urlsplit(raw_url).hostname or "").casefold()
                if host == "thnn.ut.edu.vn":
                    return "thnn"
        return "courses"

    def _emit_quiz_telemetry(
        self, action: str, data: Mapping[str, Any] | None = None
    ) -> None:
        cb = getattr(self, "_on_telemetry_quiz_action", None)
        if not callable(cb):
            return
        try:
            source_site = DetailView._resolve_quiz_source_site(
                data if data is not None else getattr(self, "_current_data", None)
            )
            cb(action, source_site)
        except Exception:
            pass

    @staticmethod
    def _submission_telemetry_action(operation: MutationOperation) -> str:
        if operation is MutationOperation.ADD:
            return "upload_add"
        if operation is MutationOperation.REPLACE:
            return "upload_replace"
        if operation in (MutationOperation.REMOVE, MutationOperation.CLEAR):
            return "delete_file"
        return "rename_file"

    @staticmethod
    def _submission_telemetry_outcome(result: SubmissionMutationResult) -> str:
        if result.ok:
            return "succeeded"
        issue = getattr(result, "issue", None)
        code = str(getattr(issue, "code", "") or "").casefold()
        msg = str(getattr(issue, "message", "") or "").casefold()
        if "maintenance" in code or "bảo trì" in msg:
            return "maintenance"
        return "failed"

    def _emit_submission_telemetry(
        self, action: str, outcome: str, file_count: int = 1
    ) -> None:
        cb = getattr(self, "_on_telemetry_submission", None)
        if not callable(cb):
            return
        try:
            cb(action, outcome, max(1, int(file_count)))
        except Exception:
            pass

    async def _execute_file_mutation(
        self,
        operation: MutationOperation,
        finalize: bool,
        *,
        remove_identities: tuple[FileIdentity, ...] = (),
        rename_identity: FileIdentity | None = None,
        new_name: str = "",
        new_filepath: str = "/",
        accept_statement_override: bool | None = None,
    ):
        client = self._get_client() if self._get_client else None
        data = self._current_data
        url = data.get("url", "")
        course_context_valid, course_id = self._course_context(
            data.get("course_id")
        )
        if not client:
            self._show_upload_status("Chưa đăng nhập. Vui lòng đăng nhập lại.", C.CRITICAL)
            return
        if not self._is_native_submission_url(url) or not course_context_valid:
            self._show_upload_status("Không thể xác định bài tập trên Moodle.", C.CRITICAL)
            return

        generation = self._view_generation
        account_generation = getattr(self, "_account_generation", 0)
        expected_epoch = self._effective_expected_account_epoch()
        target_url = url
        target_course_id = course_id
        intent = self._build_file_intent(
            operation,
            finalize=finalize,
            remove_identities=remove_identities,
            rename_identity=rename_identity,
            new_name=new_name,
            new_filepath=new_filepath,
            accept_statement_override=accept_statement_override,
        )
        selected_files = DetailView._selected_submission_files(self)
        telemetry_action = DetailView._submission_telemetry_action(operation)
        if operation in (MutationOperation.ADD, MutationOperation.REPLACE):
            telemetry_file_count = max(1, len(selected_files) or len(self._selected_files))
        elif operation in (MutationOperation.REMOVE, MutationOperation.CLEAR):
            telemetry_file_count = max(1, len(remove_identities))
        else:
            telemetry_file_count = 1
        cancel_event = threading.Event()
        self._upload_cancel_event = cancel_event
        self._is_uploading = True
        self._upload_progress.visible = True
        self._upload_progress.value = None
        cancel_btn = getattr(self, "_upload_cancel_btn", None)
        if cancel_btn is not None:
            cancel_btn.visible = operation in (
                MutationOperation.ADD,
                MutationOperation.REPLACE,
            )
            cancel_btn.disabled = False
        self._show_upload_status("Đang đồng bộ với Moodle...", C.TEXT_SECONDARY)
        self._render_submission_policy()
        self._page.update()
        loop = asyncio.get_running_loop()

        def _marshaled_progress(ev: UploadProgressEvent) -> None:
            def _apply() -> None:
                if (
                    not self._is_account_context_current(account_generation, expected_epoch)
                    or not self._is_current_mutation_context(
                        generation, target_url, target_course_id
                    )
                ):
                    return
                self._handle_upload_progress(ev)

            try:
                loop.call_soon_threadsafe(_apply)
            except RuntimeError:
                pass

        def _marshaled_committing() -> None:
            def _apply() -> None:
                if (
                    not self._is_account_context_current(account_generation, expected_epoch)
                    or not self._is_current_mutation_context(
                        generation, target_url, target_course_id
                    )
                ):
                    return
                self._handle_upload_committing()

            try:
                loop.call_soon_threadsafe(_apply)
            except RuntimeError:
                pass

        try:
            result = await asyncio.to_thread(
                self._do_mutate_files_sync,
                client,
                target_url,
                target_course_id,
                intent,
                selected_files,
                cancel_event,
                _marshaled_progress,
                _marshaled_committing,
            )
            if not self._is_account_context_current(
                account_generation, expected_epoch
            ):
                return
            telemetry_outcome = DetailView._submission_telemetry_outcome(result)
            DetailView._emit_submission_telemetry(
                self, telemetry_action, telemetry_outcome, telemetry_file_count
            )
            if finalize and result.ok:
                DetailView._emit_submission_telemetry(
                    self, "finalize", "succeeded", telemetry_file_count
                )
            if self._is_current_mutation_context(
                generation, target_url, target_course_id
            ):
                is_statement_required = (
                    not result.ok
                    and result.issue is not None
                    and result.issue.code is SubmissionErrorCode.STATEMENT_NOT_ACCEPTED
                )
                if is_statement_required and result.partial:
                    # Two-phase drafts=1 consent: draft already saved! Clear _selected_files immediately.
                    self._selected_files.clear()
                    self._file_list_col.controls.clear()
                    self._file_list_col.visible = False
                self._apply_mutation_result(
                    result, expected_account_epoch=expected_epoch
                )
                if result.ok:
                    self._selected_files.clear()
                    self._file_list_col.controls.clear()
                    self._file_list_col.visible = False
                    self._upload_progress.value = 1.0
                elif is_statement_required:
                    stmt_text = getattr(result.issue, "statement_text", "") or ""
                    if result.partial:
                        saved_fp = (
                            result.snapshot.fingerprint
                            if result.snapshot is not None
                            else self._submission_fingerprint
                        )
                        self._show_statement_consent_modal(
                            stmt_text, ("finalize", saved_fp)
                        )
                    else:
                        self._show_statement_consent_modal(
                            stmt_text,
                            (
                                "mutate",
                                operation,
                                finalize,
                                remove_identities,
                                rename_identity,
                                new_name,
                                new_filepath,
                            ),
                        )
            elif result.snapshot is not None:
                DetailView._notify_submission_status(
                    self,
                    result.snapshot,
                    target_url,
                    expected_account_epoch=expected_epoch,
                    course_id=target_course_id,
                )
        except Exception as exc:
            logger.error("Submission mutation failed unexpectedly")
            if self._is_account_context_current(
                account_generation, expected_epoch
            ):
                exc_outcome = (
                    "maintenance"
                    if "maintenance" in type(exc).__name__.casefold()
                    else "failed"
                )
                DetailView._emit_submission_telemetry(
                    self, telemetry_action, exc_outcome, telemetry_file_count
                )
                if self._is_current_mutation_context(
                    generation, target_url, target_course_id
                ):
                    self._show_upload_status(
                        "Không thể đồng bộ bài nộp với Moodle.", C.CRITICAL
                    )
        finally:
            if getattr(self, "_upload_cancel_event", None) is cancel_event:
                self._upload_cancel_event = None
            if getattr(
                self, "_account_generation", 0
            ) == account_generation and self._is_current_mutation_context(
                generation, target_url, target_course_id
            ):
                self._is_uploading = False
                self._upload_progress.visible = False
                cancel_btn = getattr(self, "_upload_cancel_btn", None)
                if cancel_btn is not None:
                    cancel_btn.visible = False
                    cancel_btn.disabled = False
                if self._is_account_context_current(
                    account_generation, expected_epoch
                ):
                    self._render_submission_policy()
                    self._page.update()

    async def _execute_finalize_submission(
        self,
        *,
        accept_statement_override: bool | None = None,
        expected_fingerprint_override: str | None = None,
    ):
        client = self._get_client() if self._get_client else None
        data = self._current_data
        url = data.get("url", "")
        course_context_valid, course_id = self._course_context(
            data.get("course_id")
        )
        if not client:
            self._show_upload_status(
                "Chưa đăng nhập. Vui lòng đăng nhập lại.", C.CRITICAL
            )
            return
        if not self._is_native_submission_url(url) or not course_context_valid:
            self._show_upload_status(
                "Không thể xác định bài tập trên Moodle.", C.CRITICAL
            )
            return

        generation = self._view_generation
        account_generation = getattr(self, "_account_generation", 0)
        expected_epoch = self._effective_expected_account_epoch()
        target_url = url
        target_course_id = course_id
        telemetry_file_count = max(
            1, len(getattr(self, "_submitted_files", ()) or ())
        )
        accepted = (
            bool(accept_statement_override)
            if accept_statement_override is not None
            else (getattr(self._submission_statement, "value", False) is True)
        )
        expected_fp = (
            expected_fingerprint_override
            if expected_fingerprint_override is not None
            else self._submission_fingerprint
        )
        finalize_intent = FinalizeSubmissionIntent(
            accept_statement=accepted,
            expected_fingerprint=expected_fp,
        )
        self._is_uploading = True
        self._upload_progress.visible = True
        self._upload_progress.value = None
        cancel_btn = getattr(self, "_upload_cancel_btn", None)
        if cancel_btn is not None:
            cancel_btn.visible = False
            cancel_btn.disabled = True
        self._show_upload_status("Đang xác nhận & lưu bài trên Moodle...", C.TEXT_SECONDARY)
        self._render_submission_policy()
        self._page.update()
        loop = asyncio.get_running_loop()

        def _marshaled_committing() -> None:
            def _apply() -> None:
                if (
                    not self._is_account_context_current(account_generation, expected_epoch)
                    or not self._is_current_mutation_context(
                        generation, target_url, target_course_id
                    )
                ):
                    return
                self._handle_upload_committing()

            try:
                loop.call_soon_threadsafe(_apply)
            except RuntimeError:
                pass

        try:
            result = await asyncio.to_thread(
                self._do_finalize_submission_sync,
                client,
                target_url,
                target_course_id,
                finalize_intent,
                _marshaled_committing,
            )
            if not self._is_account_context_current(
                account_generation, expected_epoch
            ):
                return
            DetailView._emit_submission_telemetry(
                self,
                "finalize",
                DetailView._submission_telemetry_outcome(result),
                telemetry_file_count,
            )
            if self._is_current_mutation_context(
                generation, target_url, target_course_id
            ):
                self._apply_mutation_result(
                    result, expected_account_epoch=expected_epoch
                )
                if result.ok:
                    self._upload_progress.value = 1.0
                elif (
                    result.issue is not None
                    and result.issue.code is SubmissionErrorCode.STATEMENT_NOT_ACCEPTED
                ):
                    stmt_text = getattr(result.issue, "statement_text", "") or ""
                    saved_fp = (
                        result.snapshot.fingerprint
                        if result.snapshot is not None
                        else self._submission_fingerprint
                    )
                    self._show_statement_consent_modal(
                        stmt_text, ("finalize", saved_fp)
                    )
            elif result.snapshot is not None:
                DetailView._notify_submission_status(
                    self,
                    result.snapshot,
                    target_url,
                    expected_account_epoch=expected_epoch,
                    course_id=target_course_id,
                )
        except Exception as exc:
            logger.error("Submission finalization failed unexpectedly")
            if self._is_account_context_current(
                account_generation, expected_epoch
            ):
                exc_outcome = (
                    "maintenance"
                    if "maintenance" in type(exc).__name__.casefold()
                    else "failed"
                )
                DetailView._emit_submission_telemetry(
                    self, "finalize", exc_outcome, telemetry_file_count
                )
                if self._is_current_mutation_context(
                    generation, target_url, target_course_id
                ):
                    self._show_upload_status(
                        "Không thể đồng bộ bài nộp với Moodle.", C.CRITICAL
                    )
        finally:
            if getattr(
                self, "_account_generation", 0
            ) == account_generation and self._is_current_mutation_context(
                generation, target_url, target_course_id
            ):
                self._is_uploading = False
                self._upload_progress.visible = False
                if self._is_account_context_current(
                    account_generation, expected_epoch
                ):
                    self._render_submission_policy()
                    self._page.update()

    def _is_current_mutation_context(
        self, generation: int, target_url: str, target_course_id: int | None
    ) -> bool:
        try:
            valid, current_course_id = self._course_context(
                self._current_data.get("course_id")
            )
        except AttributeError:
            return False
        return (
            valid
            and self._view_generation == generation
            and self._current_url == target_url
            and current_course_id == target_course_id
        )

    def _do_mutate_files_sync(
        self,
        client,
        url: str,
        course_id: int | None,
        intent: FileMutationIntent,
        selected_files: tuple[SelectedSubmissionFile, ...] = (),
        cancel_event: threading.Event | None = None,
        on_progress: Any = None,
        on_committing: Any = None,
    ) -> SubmissionMutationResult:
        wf = self._submission_workflow(client)
        mutate_fn = wf.mutate_files
        kwargs: dict[str, Any] = {"selected_files": selected_files}
        try:
            params = inspect.signature(mutate_fn).parameters
            has_var_kw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            )
            if has_var_kw or "on_progress" in params:
                kwargs["on_progress"] = (
                    on_progress if callable(on_progress) else self._handle_upload_progress
                )
            if has_var_kw or "cancel_event" in params:
                kwargs["cancel_event"] = cancel_event
            if has_var_kw or "on_committing" in params:
                kwargs["on_committing"] = (
                    on_committing
                    if callable(on_committing)
                    else self._handle_upload_committing
                )
        except (TypeError, ValueError):
            pass
        return mutate_fn(self._submission_target(url, course_id), intent, **kwargs)

    def _do_finalize_submission_sync(
        self,
        client,
        url: str,
        course_id: int | None,
        intent: FinalizeSubmissionIntent,
        on_committing: Any = None,
    ) -> SubmissionMutationResult:
        wf = self._submission_workflow(client)
        fin_fn = wf.finalize_submission
        kwargs: dict[str, Any] = {}
        try:
            params = inspect.signature(fin_fn).parameters
            has_var_kw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            )
            if has_var_kw or "on_committing" in params:
                kwargs["on_committing"] = (
                    on_committing
                    if callable(on_committing)
                    else self._handle_upload_committing
                )
        except (TypeError, ValueError):
            pass
        return fin_fn(self._submission_target(url, course_id), intent, **kwargs)

    @staticmethod
    def _save_download_unique_sync(safe_name: str, data: bytes) -> Path:
        """Create Downloads dir and write ``data`` to a unique non-clobbering filename."""
        downloads_dir = Path.home() / "Downloads"
        downloads_dir.mkdir(parents=True, exist_ok=True)
        base_path = Path(safe_name)
        stem = base_path.stem or "submission_file"
        suffix = base_path.suffix
        open_flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
        for counter in range(1000):
            candidate_name = safe_name if counter == 0 else f"{stem} ({counter}){suffix}"
            candidate = downloads_dir / candidate_name
            try:
                fd = os.open(os.fspath(candidate), open_flags, 0o600)
            except FileExistsError:
                continue
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(data)
            except BaseException:
                try:
                    candidate.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            return candidate
        raise FileExistsError(f"Could not allocate unique download filename for {safe_name}")

    def _on_download_submitted_file(self, index: int) -> None:
        """Download a submitted file via cookie session off the UI thread."""
        if index < 0 or index >= len(self._submitted_files):
            return
        file_entry = self._submitted_files[index]
        url = str(file_entry.get("url") or "").strip()
        name = str(file_entry.get("name") or "file").strip() or "file"
        if not url:
            return
        client = self._get_client() if self._get_client else None
        if client is None or not callable(getattr(client, "download_session_file", None)):
            self._open_url_in_app(url, name)
            return
        self._page.run_task(self._async_download_submitted_file, client, url, name)

    async def _async_download_submitted_file(self, client: Any, url: str, name: str) -> None:
        generation = self._view_generation
        account_generation = getattr(self, "_account_generation", 0)
        expected_epoch = self._effective_expected_account_epoch()
        target_url = self._current_url

        self._show_upload_status(f"Đang tải xuống {name}...", C.TEXT_SECONDARY)
        self._page.update()
        try:
            data = await asyncio.to_thread(client.download_session_file, url)
        except Exception:
            data = None
        if (
            not self._is_account_context_current(account_generation, expected_epoch)
            or self._view_generation != generation
            or self._current_url != target_url
        ):
            return
        if not data:
            self._show_upload_status(f"Không thể tải tệp {name}.", C.CRITICAL)
            self._page.update()
            return
        safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name).strip(" .") or "submission_file"
        try:
            dest = await asyncio.to_thread(
                DetailView._save_download_unique_sync, safe_name, data
            )
            if (
                not self._is_account_context_current(account_generation, expected_epoch)
                or self._view_generation != generation
                or self._current_url != target_url
            ):
                return
            self._show_upload_status(f"Đã tải xuống: {dest.name}", C.SAFE)
        except Exception:
            if (
                not self._is_account_context_current(account_generation, expected_epoch)
                or self._view_generation != generation
                or self._current_url != target_url
            ):
                return
            self._show_upload_status(f"Đã đọc tệp {safe_name} ({len(data)} bytes).", C.SAFE)
        self._page.update()

    def _show_upload_status(self, text: str, color: str):
        """Hiện thông báo trạng thái upload."""
        self._upload_status.value = text
        self._upload_status.color = color
        self._upload_status.visible = True

    def _reserve_submission_snapshot_load(self) -> tuple[int, int]:
        """Reserve load/view generations synchronously at scheduling time."""
        self._snapshot_load_generation += 1
        return self._snapshot_load_generation, self._view_generation

    async def _async_load_submitted_files(
        self,
        client,
        url: str,
        course_id: int | None,
        prefetched_status: Optional[dict],
        load_generation: int,
        view_generation: int,
    ):
        """Load one already-reserved snapshot request and apply it if current."""
        account_generation = getattr(self, "_account_generation", 0)
        expected_epoch = self._effective_expected_account_epoch()
        try:
            result = await asyncio.to_thread(
                self._load_submission_snapshot,
                client,
                url,
                course_id,
                prefetched_status,
            )
            if not self._is_account_context_current(
                account_generation, expected_epoch
            ) or not self._is_current_snapshot_load(
                load_generation,
                view_generation,
                url,
                course_id,
            ):
                return
            if result.ok and result.snapshot is not None:
                try:
                    self._apply_submission_snapshot(
                        result.snapshot,
                        expected_account_epoch=expected_epoch,
                    )
                except TypeError:
                    self._apply_submission_snapshot(result.snapshot)
            elif result.issue is not None:
                self._resolve_pending_submission_status_on_error()
                failed = SubmissionMutationResult.failure(result.issue, None)
                self._show_upload_status(mutation_message(failed), C.CRITICAL)
            self._page.update()
        except Exception:
            logger.exception("Load submitted snapshot failed unexpectedly")
            if not self._is_account_context_current(
                account_generation, expected_epoch
            ) or not self._is_current_snapshot_load(
                load_generation,
                view_generation,
                url,
                course_id,
            ):
                return
            self._resolve_pending_submission_status_on_error()
            self._show_upload_status(
                "Không thể kiểm tra trạng thái bài nộp mới nhất.", C.CRITICAL
            )
            self._page.update()

    def _resolve_pending_submission_status_on_error(self) -> None:
        """Clear stuck 'Đang đồng bộ với Moodle...' label when snapshot fetch fails."""
        if getattr(self._submission_status_value, "value", "") != "Đang đồng bộ với Moodle...":
            return
        fallback_raw = str(
            getattr(self, "_last_server_status", "")
            or (self._current_data or {}).get("submission_status")
            or ""
        ).strip()
        if fallback_raw and fallback_raw.lower() not in {"unknown", "none", "-"}:
            mapped = DetailView._map_submission_status(fallback_raw)
            is_ok = any(k in mapped.lower() for k in ("đã nộp", "đã chấm", "hoàn thành"))
            self._submission_status_value.value = mapped
            self._submission_status_value.color = C.SAFE if is_ok else C.WARNING
            return
        self._submission_status_value.value = "Chưa thể đồng bộ trực tuyến"
        self._submission_status_value.color = C.WARNING

    def _is_current_snapshot_load(
        self,
        load_generation: int,
        view_generation: int,
        url: str,
        course_id: int | None,
    ) -> bool:
        try:
            valid, current_course_id = self._course_context(
                self._current_data.get("course_id")
            )
        except AttributeError:
            return False
        return (
            valid
            and self._snapshot_load_generation == load_generation
            and self._view_generation == view_generation
            and self._current_url == url
            and current_course_id == course_id
        )

    def _load_submission_snapshot(self, client, url: str, course_id: int | None,
                                  prefetched_status: Optional[dict] = None):
        return self._submission_workflow(client).load_snapshot(
            target=self._submission_target(url, course_id),
            prefetched_status=prefetched_status,
        )

    def _build_submitted_files_ui(self):
        policy = self._submission_policy
        show_actions = bool(
            policy and policy.show_file_actions and not self._is_uploading
        )
        build_submitted_files_ui(self, show_file_actions=show_actions)

    async def _on_remove_submitted_files(self, indices: list):
        """Remove the selected server identities through the verified workflow."""
        if self._is_uploading:
            return
        valid = sorted({i for i in indices if 0 <= i < len(self._submitted_files)})
        identities = tuple(
            (
                self._submitted_files[i].get("filepath", "/"),
                self._submitted_files[i].get("name", ""),
            )
            for i in valid
        )
        if not identities:
            return
        operation = (
            MutationOperation.CLEAR
            if len(identities) == len(self._submitted_files)
            else MutationOperation.REMOVE
        )
        await self._execute_file_mutation(
            operation,
            False,
            remove_identities=identities,
        )

    async def _on_edit_submitted(self, e):
        """Mở bài nộp trong ứng dụng để chỉnh sửa."""
        if not self._current_url:
            return
        title = str(self._current_data.get("title", "") or "")
        self._open_url_in_app(self._current_url, title)

    # File Edit Dialog

    def _show_file_edit_dialog(self, index: int):
        """Mở popup chỉnh sửa thông tin file đã nộp."""
        if index < 0 or index >= len(self._submitted_files):
            return
        self._editing_file_index = index
        f = self._submitted_files[index]

        self._edit_filename.value = f.get('name', '')
        self._edit_filepath.value = f.get('filepath', '/')
        self._edit_status.value = ""
        self._edit_status.visible = False

        sync_dlgs = getattr(self, "_sync_dialog_widths", None)
        if callable(sync_dlgs):
            sync_dlgs()
        dlg = self._file_edit_dialog
        if dlg not in self._page.overlay:
            self._page.overlay.append(dlg)
        dlg.open = True
        self._page.update()

    def _close_edit_dialog(self, e=None):
        """Đóng popup chỉnh sửa file."""
        self._file_edit_dialog.open = False
        self._page.update()

    # Delete Confirmation

    def _confirm_single_delete(self, index: int):
        """Hiện popup xác nhận xóa 1 file."""
        if index < 0 or index >= len(self._submitted_files):
            return
        name = self._submitted_files[index].get('name', 'file')
        self._pending_delete_indices = [index]
        if len(self._submitted_files) == 1:
            if self._submission_snapshot and self._submission_snapshot.online_text.strip():
                self._delete_confirm_text.value = (
                    "Bạn chỉ xóa toàn bộ file khỏi bài nộp. "
                    f"Nội dung văn bản vẫn được giữ lại.\n  • {name}"
                )
            else:
                self._delete_confirm_text.value = (
                    "Bạn đang xóa toàn bộ bài nộp khỏi Moodle. "
                    f"Thao tác này không thể hoàn tác.\n  • {name}"
                )
        else:
            self._delete_confirm_text.value = f"Bạn có chắc chắn muốn xóa file '{name}'?"
        sync_dlgs = getattr(self, "_sync_dialog_widths", None)
        if callable(sync_dlgs):
            sync_dlgs()
        dlg = self._delete_confirm_dialog
        if dlg not in self._page.overlay:
            self._page.overlay.append(dlg)
        dlg.open = True
        self._page.update()

    def _confirm_batch_delete(self):
        """Hiện popup xác nhận xóa nhiều file đã chọn."""
        if not self._selected_file_indices:
            return
        indices = sorted(self._selected_file_indices)
        names = [self._submitted_files[i].get('name', '') for i in indices]
        self._pending_delete_indices = indices
        deleting_all = len(indices) == len(self._submitted_files)
        if deleting_all:
            file_list = "\n".join(f"  • {n}" for n in names)
            if self._submission_snapshot and self._submission_snapshot.online_text.strip():
                self._delete_confirm_text.value = (
                    "Bạn chỉ xóa toàn bộ file khỏi bài nộp. "
                    f"Nội dung văn bản vẫn được giữ lại.\n{file_list}"
                )
            else:
                self._delete_confirm_text.value = (
                    "Bạn đang xóa toàn bộ bài nộp khỏi Moodle. "
                    f"Thao tác này không thể hoàn tác.\n{file_list}"
                )
        elif len(names) == 1:
            self._delete_confirm_text.value = f"Bạn có chắc chắn muốn xóa file '{names[0]}'?"
        else:
            file_list = "\n".join(f"  • {n}" for n in names)
            self._delete_confirm_text.value = f"Bạn có chắc chắn muốn xóa {len(names)} file?\n{file_list}"
        sync_dlgs = getattr(self, "_sync_dialog_widths", None)
        if callable(sync_dlgs):
            sync_dlgs()
        dlg = self._delete_confirm_dialog
        if dlg not in self._page.overlay:
            self._page.overlay.append(dlg)
        dlg.open = True
        self._page.update()

    def _close_delete_confirm(self, e=None):
        """Đóng popup xác nhận xóa."""
        self._delete_confirm_dialog.open = False
        self._pending_delete_indices = []
        self._page.update()

    async def _do_confirmed_delete(self, e=None):
        """Thực hiện xóa sau khi người dùng xác nhận."""
        self._delete_confirm_dialog.open = False
        self._page.update()
        indices = self._pending_delete_indices
        self._pending_delete_indices = []
        if not indices:
            return
        await self._on_remove_submitted_files(indices)

    # Multi-select Mode

    def _toggle_multiselect(self):
        """Bật/tắt chế độ chọn nhiều file."""
        if not self._submission_policy or not self._submission_policy.show_file_actions:
            return
        self._is_multiselect_mode = not self._is_multiselect_mode
        self._selected_file_indices.clear()

        # Update button appearance
        btn_row = self._multiselect_btn.content
        if self._is_multiselect_mode:
            btn_row.controls[0].color = C.ACCENT
            btn_row.controls[1].value = "Hủy chọn"
            btn_row.controls[1].color = C.ACCENT
            self._multiselect_btn.border = ft.Border.all(1, C.ACCENT)
        else:
            btn_row.controls[0].color = C.TEXT_SECONDARY
            btn_row.controls[1].value = "Chọn nhiều"
            btn_row.controls[1].color = C.TEXT_SECONDARY
            self._multiselect_btn.border = ft.Border.all(1, C.BORDER)

        # Show/hide checkboxes
        for container in self._submitted_files_col.controls:
            header_row = container.content.controls[0]  # Row with [cb, icon, text, edit, delete]
            cb = header_row.controls[0]  # Checkbox
            cb.visible = self._is_multiselect_mode
            cb.value = False

        self._batch_delete_btn.visible = False
        self._page.update()

    def _on_file_checkbox_changed(self, index: int, checked: bool):
        """Xử lý khi checkbox file thay đổi."""
        if checked:
            self._selected_file_indices.add(index)
        else:
            self._selected_file_indices.discard(index)
        # Show/hide batch delete button
        self._batch_delete_btn.visible = len(self._selected_file_indices) > 0
        # Update batch delete text
        count = len(self._selected_file_indices)
        btn_row = self._batch_delete_btn.content
        btn_row.controls[1].value = f"Xóa đã chọn ({count})" if count > 0 else "Xóa đã chọn"
        self._page.update()

    async def _on_update_file_metadata(self, e=None):
        """Rename or move a submitted file through the verified workflow."""
        idx = self._editing_file_index
        if idx < 0 or idx >= len(self._submitted_files):
            return
        if self._is_uploading:
            return

        old_file = self._submitted_files[idx]
        new_name = (self._edit_filename.value or '').strip()
        new_filepath = (self._edit_filepath.value or '/').strip()

        if not new_name:
            self._edit_status.value = "Tên file không được trống"
            self._edit_status.color = C.WARNING
            self._edit_status.visible = True
            self._page.update()
            return

        name_changed = new_name != old_file.get('name', '')
        path_changed = new_filepath != old_file.get('filepath', '/')

        if not name_changed and not path_changed:
            self._close_edit_dialog()
            return
        self._file_edit_dialog.open = False
        await self._execute_file_mutation(
            MutationOperation.RENAME,
            False,
            rename_identity=(
                old_file.get("filepath", "/"),
                old_file.get("name", ""),
            ),
            new_name=new_name,
            new_filepath=new_filepath,
        )

    def update_theme(self):
        """Update colors of all detail view controls dynamically on theme switch."""
        from gui.core.theme import C
        current_palette = semantic_palette()
        refresh_semantic_control_colors(
            [
                self,
                *(
                    value
                    for value in vars(self).values()
                    if isinstance(value, ft.BaseControl)
                ),
            ],
            self._rendered_palette,
            current_palette,
        )
        self._rendered_palette = current_palette
        self.bgcolor = C.BG
        
        # Static Text & Control Colors
        self._title_text.color = C.TEXT_PRIMARY
        self._course_text.color = C.ACCENT
        self._deadline_txt.color = C.TEXT_PRIMARY
        self._opentime_txt.color = C.TEXT_PRIMARY
        self._cutoff_txt.color = C.WARNING
        
        # Loading and status
        self._loading_bar.color = C.ACCENT
        self._loading_bar.bgcolor = C.BORDER
        self._upload_progress.color = C.SAFE
        self._upload_progress.bgcolor = C.BORDER
        self._upload_status.color = C.TEXT_SECONDARY
        self._submission_statement.active_color = C.ACCENT
        self._submission_statement.check_color = C.ON_ACCENT
        self._submission_statement.label_text_style = ft.TextStyle(
            color=C.TEXT_PRIMARY
        )
        self._submission_policy_text.color = (
            C.WARNING
            if self._submission_policy and self._submission_policy.edit_reason
            else C.TEXT_SECONDARY
        )

        # Error Banner
        try:
            self._error_banner.bgcolor = C.SURFACE
            self._error_banner.border = ft.Border.all(1, C.WARNING)
            self._error_banner.content.controls[0].color = C.WARNING
            self._error_banner.content.controls[1].color = C.WARNING
        except Exception:
            import logging as _fb_log
            _fb_log.getLogger(__name__).debug("Ignored exception", exc_info=True)

        # Replace confirmation dialog
        self._replace_confirm_dialog.title.color = C.WARNING
        self._replace_confirm_dialog.bgcolor = C.SURFACE
        self._replace_confirm_dialog.content.color = C.TEXT_PRIMARY
        self._replace_confirm_dialog.actions[0].style = ft.ButtonStyle(
            color=C.TEXT_SECONDARY
        )
        self._replace_confirm_dialog.actions[1].bgcolor = C.WARNING
        self._replace_confirm_dialog.actions[1].color = C.ON_WARNING

        # Draft warning, timelimit CTA, and statement/finalize modals
        if getattr(self, "_draft_warning_banner", None) is not None:
            self._draft_warning_banner.bgcolor = C.BG
            self._draft_warning_banner.border = ft.Border.all(1, C.WARNING)
        if getattr(self, "_timelimit_remaining_banner", None) is not None:
            self._timelimit_remaining_banner.bgcolor = C.BG
            self._timelimit_remaining_banner.border = ft.Border.all(1, C.WARNING)
        if getattr(self, "_timelimit_webview_btn", None) is not None:
            self._timelimit_webview_btn.bgcolor = C.ACCENT
        if getattr(self, "_save_draft_btn", None) is not None:
            self._save_draft_btn.bgcolor = C.SURFACE
            self._save_draft_btn.border = ft.Border.all(1, C.WARNING)
        if getattr(self, "_statement_confirm_dialog", None) is not None:
            self._statement_confirm_dialog.bgcolor = C.SURFACE
            self._statement_confirm_text.color = C.TEXT_PRIMARY
        if getattr(self, "_finalize_confirm_dialog", None) is not None:
            self._finalize_confirm_dialog.bgcolor = C.SURFACE

        # Text Fields & Dropdowns (Edit metadata dialog)
        _edit_fields = [
            self._edit_filename, self._edit_filepath
        ]
        for f in _edit_fields:
            if f:
                f.border_color = C.BORDER
                f.focused_border_color = C.ACCENT
                f.color = C.TEXT_PRIMARY
                if hasattr(f, 'label_style') and f.label_style:
                    f.label_style.color = C.TEXT_SECONDARY
                f.bgcolor = C.BG
                if hasattr(f, 'fill_color') and f.fill_color:
                    f.fill_color = C.BG

        # Edit Dialog
        try:
            self._file_edit_dialog.title.color = C.TEXT_PRIMARY
            self._file_edit_dialog.bgcolor = C.SURFACE
            # Cancel Button
            self._file_edit_dialog.actions[0].style.color = C.TEXT_SECONDARY
            # Update Button
            self._file_edit_dialog.actions[1].bgcolor = C.ACCENT
            self._file_edit_dialog.actions[1].color = C.ON_ACCENT
        except Exception:
            import logging as _fb_log
            _fb_log.getLogger(__name__).debug("Ignored exception", exc_info=True)

        # Delete Dialog
        try:
            self._delete_confirm_text.color = C.TEXT_PRIMARY
            self._delete_confirm_dialog.title.color = C.CRITICAL
            self._delete_confirm_dialog.bgcolor = C.SURFACE
            # Cancel Button
            self._delete_confirm_dialog.actions[0].style.color = C.TEXT_SECONDARY
            # Delete Button
            self._delete_confirm_dialog.actions[1].bgcolor = C.CRITICAL
            self._delete_confirm_dialog.actions[1].color = C.ON_CRITICAL
        except Exception:
            import logging as _fb_log
            _fb_log.getLogger(__name__).debug("Ignored exception", exc_info=True)

        # Buttons (Batch delete, multiselect, edit submitted)
        try:
            # Batch delete button
            self._batch_delete_btn.bgcolor = C.SURFACE
            self._batch_delete_btn.border = ft.Border.all(1, C.CRITICAL)
            self._batch_delete_btn.content.controls[0].color = C.CRITICAL
            self._batch_delete_btn.content.controls[1].color = C.CRITICAL
            
            # Multiselect button
            self._multiselect_btn.bgcolor = C.SURFACE
            self._multiselect_btn.border = ft.Border.all(1, C.BORDER)
            self._multiselect_btn.content.controls[0].color = C.TEXT_SECONDARY
            self._multiselect_btn.content.controls[1].color = C.TEXT_SECONDARY
            
            # Edit submitted button
            self._edit_submitted_btn.bgcolor = C.SURFACE
            self._edit_submitted_btn.border = ft.Border.all(1, C.WARNING)
            self._edit_submitted_btn.content.controls[0].color = C.WARNING
            self._edit_submitted_btn.content.controls[1].color = C.WARNING
        except Exception:
            import logging as _fb_log
            _fb_log.getLogger(__name__).debug("Ignored exception", exc_info=True)

        # Areas (submitted, submission, pick, submit, upload modes)
        try:
            self._submitted_area.bgcolor = C.SURFACE
            self._submitted_area.border = ft.Border.all(
                1, ft.Colors.with_opacity(0.25, C.SAFE)
            )
            self._submitted_area.content.controls[0].controls[0].color = C.TEXT_SECONDARY
            self._submitted_area.content.controls[0].controls[1].color = C.TEXT_SECONDARY
            
            self._pick_btn.bgcolor = C.SURFACE
            self._pick_btn.border = ft.Border.all(1, C.ACCENT)
            self._pick_btn.content.controls[0].color = C.ACCENT
            self._pick_btn.content.controls[1].color = C.ACCENT
            
            self._submit_btn.bgcolor = C.SAFE
            for control in self._submit_btn.content.controls:
                control.color = C.ON_SAFE

            self._finalize_btn.bgcolor = C.SAFE
            for control in self._finalize_btn.content.controls:
                control.color = C.ON_SAFE
            
            self._mode_overwrite_btn.bgcolor = C.BG
            self._mode_overwrite_btn.border = ft.Border.all(1, C.BORDER)
            self._mode_overwrite_btn.content.controls[0].color = C.TEXT_SECONDARY
            self._mode_overwrite_btn.content.controls[1].color = C.TEXT_SECONDARY
            
            self._mode_append_btn.bgcolor = C.ACCENT
            for control in self._mode_append_btn.content.controls:
                control.color = C.ON_ACCENT
            self._upload_mode_warning_icon.color = C.WARNING
            self._upload_mode_warning_text.color = C.WARNING
            
            self._submission_area.bgcolor = C.SURFACE
            self._submission_area.border = ft.Border.all(1, C.BORDER)
            self._submission_area.content.controls[0].controls[0].color = C.TEXT_SECONDARY
            self._submission_area.content.controls[0].controls[1].color = C.TEXT_SECONDARY
            
            self._open_btn.bgcolor = C.ACCENT
            self._cta_icon.color = C.ON_ACCENT
            self._cta_text.color = C.ON_ACCENT
            
            self._opentime_row.controls[0].color = C.TEXT_SECONDARY
            self._cutoff_row.controls[0].color = C.WARNING
            self._header_open_btn.icon_color = C.ACCENT
        except Exception:
            import logging as _fb_log
            _fb_log.getLogger(__name__).debug("Ignored exception", exc_info=True)

        # Stable references avoid silently breaking theme refresh when layout
        # controls are inserted or reordered.
        self._back_icon.color = C.TEXT_SECONDARY
        self._back_text.color = C.TEXT_SECONDARY
        self._details_divider.color = C.BORDER
        self._info_box.bgcolor = C.SURFACE
        self._info_box.border = ft.Border.all(1, C.BORDER)
        self._opentime_row.controls[0].color = C.TEXT_SECONDARY
        self._deadline_label.color = C.TEXT_SECONDARY
        self._countdown_label.color = C.TEXT_SECONDARY
        self._cutoff_row.controls[0].color = C.WARNING

        # If data is currently shown, refresh dynamic content
        if self._current_data:
            self.update_detail(self._current_data)

        try:
            self.update()
        except Exception:
            import logging as _fb_log
            _fb_log.getLogger(__name__).debug("Ignored exception", exc_info=True)

def main(page: ft.Page):
    """Stub main function to support Flet Preview on this file directly."""
    # Apply compatibility shims if running directly
    try:
        from gui.flet_compat import patch_flet
        patch_flet()
    except Exception:
        import logging as _fb_log
        _fb_log.getLogger(__name__).debug("Ignored exception", exc_info=True)
    from gui.app_controller import AppController
    AppController(page)

if __name__ == "__main__":
    ft.run(main=main, assets_dir=os.path.join(_project_root, "assets"))
