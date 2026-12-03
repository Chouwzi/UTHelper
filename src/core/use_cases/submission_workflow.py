"""Verified exact-set workflow for Moodle assignment file submissions."""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import parse_qsl, urlsplit

from core.client import MoodleClient
from core.demo_sandbox import is_demo_account
from core.moodle.ports import (
    MoodleTransportPort,
    SubmissionGatewayPort,
    UploadProgressEvent,
)
from core.moodle.submission_web_gateway import (
    UploadCancelledError,
    WebSubmissionGateway,
    WebSubmissionGatewayError,
)
from core.moodle_service import MoodleService
from core.moodle_sites import MoodleSite, moodle_site_from_origin, moodle_site_from_url
from core.submission_models import (
    FileIdentity,
    FileMutationIntent,
    MutationOperation,
    RemoteFile,
    SelectedFile,
    SubmissionIssueCode,
    SubmissionSnapshot,
    normalize_filepath,
)
from core.submission_snapshot import parse_submission_snapshot, validate_desired_files

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SubmissionTarget:
    url: str
    course_id: int | None


@dataclass(frozen=True)
class SelectedSubmissionFile:
    """Picker file content (disk-backed ``source_path`` or in-memory ``bytes``)."""

    name: str
    bytes: bytes = field(default=b"", repr=False)
    filepath: str = "/"
    source_path: Path | None = field(default=None, repr=False)


@dataclass(frozen=True)
class FinalizeSubmissionIntent:
    """Finalize the authoritative current draft without rebuilding its file area."""

    accept_statement: bool = False
    expected_fingerprint: str = ""


@dataclass(frozen=True)
class SubmittedFile:
    """Legacy display value retained until the GUI consumes snapshots."""

    name: str
    url: str
    filepath: str = "/"


@dataclass(frozen=True)
class FileMetadataUpdate:
    """Legacy rename input; author/license are intentionally not transported."""

    new_name: str
    author: str = ""
    license: str = "unknown"
    filepath: str = "/"


@dataclass(frozen=True)
class SubmittedFilesResult:
    files: list[SubmittedFile]
    last_server_status: Optional[str] = None


class SubmissionErrorCode(str, Enum):
    INVALID_TARGET = "invalid_target"
    CLIENT_ORIGIN_MISMATCH = "client_origin_mismatch"
    ASSIGNMENT_NOT_FOUND = "assignment_not_found"
    SNAPSHOT_LOAD_FAILED = "snapshot_load_failed"
    SUBMISSIONS_CLOSED = "submissions_closed"
    LOCKED = "locked"
    GRADED = "graded"
    NOT_EDITABLE = "not_editable"
    STALE_SNAPSHOT = "stale_snapshot"
    DUPLICATE_FILENAME = "duplicate_filename"
    TOO_MANY_FILES = "too_many_files"
    FILE_TOO_LARGE = "file_too_large"
    FILE_TYPE_NOT_ALLOWED = "file_type_not_allowed"
    UNSUPPORTED_OPERATION = "unsupported_operation"
    DOWNLOAD_FAILED = "download_failed"
    DOWNLOAD_SIZE_MISMATCH = "download_size_mismatch"
    LOCAL_FILE_READ_FAILED = "local_file_read_failed"
    DRAFT_ALLOCATION_FAILED = "draft_allocation_failed"
    UPLOAD_FAILED = "upload_failed"
    UPLOAD_CANCELLED = "upload_cancelled"
    SAVE_REJECTED = "save_rejected"
    REMOVE_REJECTED = "remove_rejected"
    FINALIZE_REJECTED = "finalize_rejected"
    STATEMENT_NOT_ACCEPTED = "statement_not_accepted"
    VERIFICATION_FAILED = "verification_failed"
    DEMO_READ_ONLY = "demo_read_only"


@dataclass(frozen=True)
class SubmissionError:
    code: SubmissionErrorCode
    message: str
    identity: FileIdentity | None = None
    statement_text: str = ""


class MutationOutcome(str, Enum):
    DRAFT_SAVED = "draft_saved"
    SUBMISSION_SAVED = "submission_saved"
    SUBMISSION_REMOVED = "submission_removed"
    SUBMITTED_FOR_GRADING = "submitted_for_grading"


@dataclass(frozen=True)
class SubmissionSnapshotResult:
    ok: bool
    snapshot: SubmissionSnapshot | None = None
    issue: SubmissionError | None = None

    @classmethod
    def success(cls, snapshot: SubmissionSnapshot) -> SubmissionSnapshotResult:
        return cls(ok=True, snapshot=snapshot)

    @classmethod
    def failure(cls, issue: SubmissionError) -> SubmissionSnapshotResult:
        return cls(ok=False, issue=issue)

    def as_mutation_failure(self) -> SubmissionMutationResult:
        if self.issue is None:
            issue = _error(SubmissionErrorCode.SNAPSHOT_LOAD_FAILED)
        else:
            issue = self.issue
        return SubmissionMutationResult.failure(issue, self.snapshot)


@dataclass(frozen=True)
class SubmissionMutationResult:
    ok: bool
    snapshot: SubmissionSnapshot | None
    issue: SubmissionError | None = None
    outcome: MutationOutcome | None = None
    partial: bool = False

    @classmethod
    def success(
        cls,
        snapshot: SubmissionSnapshot,
        outcome: MutationOutcome,
    ) -> SubmissionMutationResult:
        return cls(ok=True, snapshot=snapshot, outcome=outcome)

    @classmethod
    def failure(
        cls,
        issue: SubmissionError,
        snapshot: SubmissionSnapshot | None,
        *,
        partial: bool = False,
    ) -> SubmissionMutationResult:
        return cls(ok=False, snapshot=snapshot, issue=issue, partial=partial)


_ERROR_MESSAGES = {
    SubmissionErrorCode.INVALID_TARGET: "The assignment URL is invalid.",
    SubmissionErrorCode.CLIENT_ORIGIN_MISMATCH: "The Moodle client is not authenticated for this assignment site.",
    SubmissionErrorCode.ASSIGNMENT_NOT_FOUND: "The assignment could not be found.",
    SubmissionErrorCode.SNAPSHOT_LOAD_FAILED: "The latest submission state could not be loaded.",
    SubmissionErrorCode.SUBMISSIONS_CLOSED: "Submissions are not enabled for this assignment.",
    SubmissionErrorCode.LOCKED: "The submission is locked.",
    SubmissionErrorCode.GRADED: "The submission has already been graded.",
    SubmissionErrorCode.NOT_EDITABLE: "The submission is not editable.",
    SubmissionErrorCode.STALE_SNAPSHOT: "The submission changed on Moodle. Refresh and try again.",
    SubmissionErrorCode.DUPLICATE_FILENAME: "Two files have the same path and filename.",
    SubmissionErrorCode.TOO_MANY_FILES: "The desired submission contains too many files.",
    SubmissionErrorCode.FILE_TOO_LARGE: "A file exceeds the assignment size limit.",
    SubmissionErrorCode.FILE_TYPE_NOT_ALLOWED: "A file type is not allowed for this assignment.",
    SubmissionErrorCode.UNSUPPORTED_OPERATION: "The requested file change is not supported.",
    SubmissionErrorCode.DOWNLOAD_FAILED: "An existing submitted file could not be downloaded.",
    SubmissionErrorCode.DOWNLOAD_SIZE_MISMATCH: "An existing file did not match Moodle's recorded size.",
    SubmissionErrorCode.LOCAL_FILE_READ_FAILED: "A selected local file could not be read safely.",
    SubmissionErrorCode.DRAFT_ALLOCATION_FAILED: "Moodle could not allocate a draft area.",
    SubmissionErrorCode.UPLOAD_FAILED: "A file could not be uploaded to the Moodle draft area.",
    SubmissionErrorCode.UPLOAD_CANCELLED: "The file upload was cancelled.",
    SubmissionErrorCode.SAVE_REJECTED: "Moodle rejected the submission save.",
    SubmissionErrorCode.REMOVE_REJECTED: "Moodle rejected removal of the submission.",
    SubmissionErrorCode.FINALIZE_REJECTED: "The draft was saved, but Moodle did not finalize it.",
    SubmissionErrorCode.STATEMENT_NOT_ACCEPTED: "The submission statement must be accepted explicitly.",
    SubmissionErrorCode.VERIFICATION_FAILED: "Moodle's refreshed submission does not match the requested files.",
    SubmissionErrorCode.DEMO_READ_ONLY: "Demo mode is read-only and does not submit changes to UTH servers.",
}


def _error(
    code: SubmissionErrorCode,
    identity: FileIdentity | None = None,
    *,
    statement_text: str = "",
) -> SubmissionError:
    return SubmissionError(code, _ERROR_MESSAGES[code], identity, statement_text=statement_text)


_FALLBACK_SUBMISSION_LOCKS_GUARD = threading.Lock()
_FALLBACK_SUBMISSION_LOCKS: dict[tuple[int, str, int], threading.Lock] = {}

_GATEWAY_ERROR_CODE_MAP: dict[str, SubmissionErrorCode] = {
    "unsupported_operation": SubmissionErrorCode.UNSUPPORTED_OPERATION,
    "not_editable": SubmissionErrorCode.NOT_EDITABLE,
    "stale_snapshot": SubmissionErrorCode.STALE_SNAPSHOT,
    "duplicate_filename": SubmissionErrorCode.DUPLICATE_FILENAME,
    "statement_not_accepted": SubmissionErrorCode.STATEMENT_NOT_ACCEPTED,
    "save_rejected": SubmissionErrorCode.SAVE_REJECTED,
    "finalize_rejected": SubmissionErrorCode.FINALIZE_REJECTED,
    "remove_rejected": SubmissionErrorCode.REMOVE_REJECTED,
    "upload_failed": SubmissionErrorCode.UPLOAD_FAILED,
    "snapshot_load_failed": SubmissionErrorCode.SNAPSHOT_LOAD_FAILED,
    "demo_read_only": SubmissionErrorCode.DEMO_READ_ONLY,
}


def _get_submission_lock(client: Any, origin: str, cmid: int) -> threading.Lock:
    """Return a shared per-(origin, cmid) lock anchored on ``client``."""
    key = (origin, int(cmid))
    try:
        guard = getattr(client, "_submission_locks_guard", None)
        if guard is None:
            with _FALLBACK_SUBMISSION_LOCKS_GUARD:
                guard = getattr(client, "_submission_locks_guard", None)
                if guard is None:
                    guard = threading.Lock()
                    setattr(client, "_submission_locks_guard", guard)
                    setattr(client, "_submission_locks", {})
        with guard:
            locks = getattr(client, "_submission_locks", None)
            if not isinstance(locks, dict):
                locks = {}
                setattr(client, "_submission_locks", locks)
            lock = locks.get(key)
            if lock is None:
                lock = threading.Lock()
                locks[key] = lock
            return lock
    except Exception:
        fb_key = (id(client), origin, int(cmid))
        with _FALLBACK_SUBMISSION_LOCKS_GUARD:
            lock = _FALLBACK_SUBMISSION_LOCKS.get(fb_key)
            if lock is None:
                lock = threading.Lock()
                _FALLBACK_SUBMISSION_LOCKS[fb_key] = lock
            return lock


def _map_gateway_error(exc: WebSubmissionGatewayError) -> SubmissionError:
    code = _GATEWAY_ERROR_CODE_MAP.get(
        str(exc.error_code or "").strip().lower(),
        SubmissionErrorCode.SNAPSHOT_LOAD_FAILED,
    )
    return _error(code, statement_text=exc.statement_text)


@dataclass(frozen=True)
class _SnapshotContext:
    assignment_id: int
    course_id: int
    assignment: dict[str, Any]
    snapshot: SubmissionSnapshot


@dataclass(frozen=True)
class _PlannedFile:
    metadata: SelectedFile
    remote: RemoteFile | None = None


_VALIDATION_CODES = {
    SubmissionIssueCode.DUPLICATE_FILENAME: SubmissionErrorCode.DUPLICATE_FILENAME,
    SubmissionIssueCode.TOO_MANY_FILES: SubmissionErrorCode.TOO_MANY_FILES,
    SubmissionIssueCode.FILE_TOO_LARGE: SubmissionErrorCode.FILE_TOO_LARGE,
    SubmissionIssueCode.FILE_TYPE_NOT_ALLOWED: SubmissionErrorCode.FILE_TYPE_NOT_ALLOWED,
}


class SubmissionWorkflow:
    """Own Moodle file mutation policy and return only refreshed server truth."""

    def __init__(
        self,
        client: Any,
        moodle_service: Optional[MoodleService] = None,
        *,
        site_origin: str | MoodleSite | None = None,
        username_getter: Callable[[], str] | None = None,
        gateway: SubmissionGatewayPort | None = None,
    ):
        self.client = client
        self._username_getter = username_getter
        if isinstance(site_origin, MoodleSite):
            self.site = site_origin
        elif site_origin is not None:
            self.site = moodle_site_from_origin(site_origin)
        else:
            self.site = moodle_site_from_origin(
                getattr(client, "moodle_site_origin", None)
            )
        if gateway is not None:
            self._gateway: SubmissionGatewayPort | None = gateway
        else:
            self._gateway = self._resolve_default_web_gateway(client, self.site)

        if moodle_service is not None:
            self.moodle_service: Any = moodle_service
        elif hasattr(client, "call_ws_api"):
            self.moodle_service = MoodleService(client.call_ws_api, client=client)
        else:
            self.moodle_service = None

    @staticmethod
    def _resolve_default_web_gateway(
        client: Any, site: MoodleSite | None
    ) -> SubmissionGatewayPort | None:
        if site is None or client is None:
            return None
        ws_gate = getattr(client, "ws_gate", None)
        if ws_gate is None or not callable(getattr(ws_gate, "is_ws_available", None)):
            return None
        try:
            ws_available = bool(ws_gate.is_ws_available(site.origin))
        except Exception:
            ws_available = True
        if ws_available:
            return None
        if isinstance(client, MoodleTransportPort):
            return WebSubmissionGateway(client, site.origin)
        return None

    def _is_demo_read_only(self) -> bool:
        if callable(self._username_getter):
            try:
                resolved = self._username_getter()
            except Exception:
                resolved = None
            if isinstance(resolved, str):
                return is_demo_account(resolved)
        candidates = (
            self.client,
            getattr(self.moodle_service, "client", None),
            getattr(self.moodle_service, "_client", None),
            self.moodle_service,
        )
        for candidate in candidates:
            if candidate is None:
                continue
            demo_prop = getattr(candidate, "is_demo_mode", None)
            if isinstance(demo_prop, bool):
                return demo_prop
            demo_fn = getattr(candidate, "_is_demo_mode", None)
            if callable(demo_fn):
                try:
                    demo_res = demo_fn()
                except Exception:
                    demo_res = None
                if isinstance(demo_res, bool):
                    return demo_res
            for attr in ("username", "_username"):
                raw_user = getattr(candidate, attr, None)
                if isinstance(raw_user, str) and raw_user.strip():
                    return is_demo_account(raw_user)
        return MoodleClient._is_demo_mode()

    def load_snapshot(
        self,
        target: SubmissionTarget,
        prefetched_status: Optional[dict[str, Any] | SubmissionSnapshot] = None,
    ) -> SubmissionSnapshotResult:
        if isinstance(prefetched_status, SubmissionSnapshot):
            cmid = self._extract_cmid(target.url)
            if cmid is None:
                return SubmissionSnapshotResult.failure(_error(SubmissionErrorCode.INVALID_TARGET))
            if not self._client_matches_selected_site():
                return SubmissionSnapshotResult.failure(
                    _error(SubmissionErrorCode.CLIENT_ORIGIN_MISMATCH)
                )
            return SubmissionSnapshotResult.success(prefetched_status)
        if self._gateway is not None:
            return self._load_snapshot_via_web_gateway(target)
        loaded = self._load_context(target, prefetched_status)
        if isinstance(loaded, SubmissionError):
            return SubmissionSnapshotResult.failure(loaded)
        return SubmissionSnapshotResult.success(loaded.snapshot)

    def mutate_files(
        self,
        target: SubmissionTarget,
        intent: FileMutationIntent,
        *,
        selected_files: tuple[SelectedSubmissionFile, ...] = (),
        safety_guard: Callable[[SubmissionSnapshot], bool] | None = None,
        on_progress: Callable[[UploadProgressEvent], None] | None = None,
        cancel_event: threading.Event | None = None,
        on_committing: Callable[[], None] | None = None,
    ) -> SubmissionMutationResult:
        if self._gateway is not None:
            return self._mutate_files_via_web_gateway(
                target,
                intent,
                selected_files=selected_files,
                safety_guard=safety_guard,
                on_progress=on_progress,
                cancel_event=cancel_event,
                on_committing=on_committing,
            )
        selected_bytes = {
            (normalize_filepath(item.filepath), item.name): item.bytes
            for item in selected_files
            if item.source_path is None
        }
        return self._mutate_files(target, intent, selected_bytes, safety_guard)

    def finalize_submission(
        self,
        target: SubmissionTarget,
        intent: FinalizeSubmissionIntent,
        *,
        safety_guard: Callable[[SubmissionSnapshot], bool] | None = None,
        on_committing: Callable[[], None] | None = None,
    ) -> SubmissionMutationResult:
        """Finalize the current server draft without saving a file manager."""
        if self._gateway is not None:
            return self._finalize_via_web_gateway(
                target,
                intent,
                safety_guard=safety_guard,
                on_committing=on_committing,
            )
        loaded = self._load_context(target, None)
        if isinstance(loaded, SubmissionError):
            return SubmissionMutationResult.failure(loaded, None)
        snapshot = loaded.snapshot
        if self._is_demo_read_only():
            return SubmissionMutationResult.failure(
                _error(SubmissionErrorCode.DEMO_READ_ONLY), snapshot
            )

        issue = self._finalize_issue(snapshot, intent)
        if issue is not None:
            return SubmissionMutationResult.failure(issue, snapshot)
        if (
            intent.expected_fingerprint
            and intent.expected_fingerprint != snapshot.fingerprint
        ):
            return SubmissionMutationResult.failure(
                _error(SubmissionErrorCode.STALE_SNAPSHOT), snapshot
            )
        if not self._passes_safety_guard(snapshot, safety_guard):
            return SubmissionMutationResult.failure(
                _error(SubmissionErrorCode.STALE_SNAPSHOT), snapshot
            )

        fresh = self._reload_context(loaded)
        if isinstance(fresh, SubmissionError):
            return SubmissionMutationResult.failure(fresh, None)
        issue = self._finalize_issue(fresh.snapshot, intent)
        if issue is not None:
            return SubmissionMutationResult.failure(issue, fresh.snapshot)
        if fresh.snapshot.fingerprint != snapshot.fingerprint:
            return SubmissionMutationResult.failure(
                _error(SubmissionErrorCode.STALE_SNAPSHOT), fresh.snapshot
            )
        if not self._passes_safety_guard(fresh.snapshot, safety_guard):
            return SubmissionMutationResult.failure(
                _error(SubmissionErrorCode.STALE_SNAPSHOT), fresh.snapshot
            )

        try:
            finalized = self.moodle_service.submit_for_grading_result(
                fresh.assignment_id, intent.accept_statement
            )
        except Exception:
            logger.exception("Moodle finalization failed")
            finalized = None
        if finalized is None or not finalized.ok or finalized.warnings:
            return SubmissionMutationResult.failure(
                _error(SubmissionErrorCode.FINALIZE_REJECTED), fresh.snapshot
            )

        final_snapshot = self._refresh_snapshot(fresh)
        if isinstance(final_snapshot, SubmissionError):
            return SubmissionMutationResult.failure(
                final_snapshot, None, partial=True
            )
        if (
            final_snapshot.raw_status != "submitted"
            or not self._submission_content_matches(fresh.snapshot, final_snapshot)
        ):
            return SubmissionMutationResult.failure(
                _error(SubmissionErrorCode.VERIFICATION_FAILED),
                final_snapshot,
                partial=True,
            )
        return SubmissionMutationResult.success(
            final_snapshot, MutationOutcome.SUBMITTED_FOR_GRADING
        )

    def _mutate_files(
        self,
        target: SubmissionTarget,
        intent: FileMutationIntent,
        selected_bytes: dict[FileIdentity, bytes],
        safety_guard: Callable[[SubmissionSnapshot], bool] | None = None,
    ) -> SubmissionMutationResult:
        loaded = self._load_context(target, None)
        if isinstance(loaded, SubmissionError):
            return SubmissionMutationResult.failure(loaded, None)
        snapshot = loaded.snapshot
        if self._is_demo_read_only():
            return SubmissionMutationResult.failure(
                _error(SubmissionErrorCode.DEMO_READ_ONLY), snapshot
            )

        issue = self._permission_issue(snapshot)
        if issue is not None:
            return SubmissionMutationResult.failure(issue, snapshot)
        issue = self._file_mutation_issue(snapshot)
        if issue is not None:
            return SubmissionMutationResult.failure(issue, snapshot)
        if intent.expected_fingerprint and intent.expected_fingerprint != snapshot.fingerprint:
            return SubmissionMutationResult.failure(
                _error(SubmissionErrorCode.STALE_SNAPSHOT), snapshot
            )
        if not self._passes_safety_guard(snapshot, safety_guard):
            return SubmissionMutationResult.failure(
                _error(SubmissionErrorCode.STALE_SNAPSHOT), snapshot
            )

        plan_or_issue = self._build_plan(snapshot, intent)
        if isinstance(plan_or_issue, SubmissionError):
            return SubmissionMutationResult.failure(plan_or_issue, snapshot)
        plan = plan_or_issue
        validation = validate_desired_files(snapshot, (item.metadata for item in plan))
        if validation:
            first = validation[0]
            code = _VALIDATION_CODES[first.code]
            return SubmissionMutationResult.failure(_error(code, first.identity), snapshot)

        materialized = self._materialize(plan, selected_bytes)
        if isinstance(materialized, SubmissionError):
            return SubmissionMutationResult.failure(materialized, snapshot)
        if (
            intent.operation in {MutationOperation.CLEAR, MutationOperation.REMOVE}
            and not plan
            and not snapshot.online_text.strip()
        ):
            return self._remove_submission_verify(
                loaded, target, safety_guard
            )
        return self._upload_save_verify(
            loaded, plan, materialized, intent, safety_guard
        )

    def _remove_submission_verify(
        self,
        context: _SnapshotContext,
        target: SubmissionTarget,
        safety_guard: Callable[[SubmissionSnapshot], bool] | None,
    ) -> SubmissionMutationResult:
        snapshot = context.snapshot
        fresh = self._reload_context(context)
        if isinstance(fresh, SubmissionError):
            return SubmissionMutationResult.failure(fresh, None)
        issue = self._permission_issue(fresh.snapshot)
        if issue is None:
            issue = self._file_mutation_issue(fresh.snapshot)
        if issue is not None:
            return SubmissionMutationResult.failure(issue, fresh.snapshot)
        if fresh.snapshot.fingerprint != snapshot.fingerprint or not self._passes_safety_guard(
            fresh.snapshot, safety_guard
        ):
            return SubmissionMutationResult.failure(
                _error(SubmissionErrorCode.STALE_SNAPSHOT), fresh.snapshot
            )

        cmid = self._extract_cmid(target.url)
        if cmid is None:
            return SubmissionMutationResult.failure(
                _error(SubmissionErrorCode.INVALID_TARGET), fresh.snapshot
            )
        try:
            user_id_getter = getattr(self.moodle_service, "get_user_id", None)
            if callable(user_id_getter):
                expected_user_id = user_id_getter(refresh=True)
            else:
                expected_user_id = self.client.get_user_id(refresh=True)
        except Exception:
            logger.exception("Could not verify the active Moodle account")
            expected_user_id = None
        if not isinstance(expected_user_id, int) or isinstance(expected_user_id, bool):
            return SubmissionMutationResult.failure(
                _error(SubmissionErrorCode.REMOVE_REJECTED), fresh.snapshot
            )

        pre_commit_issue: SubmissionError | None = None
        pre_commit_snapshot = fresh.snapshot

        def revalidate_before_commit() -> bool:
            nonlocal pre_commit_issue, pre_commit_snapshot
            latest = self._reload_context(fresh)
            if isinstance(latest, SubmissionError):
                pre_commit_issue = latest
                return False
            pre_commit_snapshot = latest.snapshot
            pre_commit_issue = self._permission_issue(latest.snapshot)
            if pre_commit_issue is None:
                pre_commit_issue = self._file_mutation_issue(latest.snapshot)
            if pre_commit_issue is not None:
                return False
            if latest.snapshot.fingerprint != fresh.snapshot.fingerprint:
                pre_commit_issue = _error(SubmissionErrorCode.STALE_SNAPSHOT)
                return False
            if not self._passes_safety_guard(latest.snapshot, safety_guard):
                pre_commit_issue = _error(SubmissionErrorCode.STALE_SNAPSHOT)
                return False
            return True

        try:
            remover = getattr(
                self.moodle_service, "remove_assignment_submission", None
            )
            if callable(remover):
                removed = bool(
                    remover(
                        cmid,
                        expected_user_id=expected_user_id,
                        before_commit=revalidate_before_commit,
                    )
                )
            else:
                removed = bool(
                    self.client.remove_assignment_submission(
                        cmid,
                        expected_user_id=expected_user_id,
                        before_commit=revalidate_before_commit,
                    )
                )
        except Exception:
            logger.exception("Moodle web submission removal failed")
            removed = False
        if pre_commit_issue is not None:
            return SubmissionMutationResult.failure(
                pre_commit_issue, pre_commit_snapshot
            )
        if not removed:
            return SubmissionMutationResult.failure(
                _error(SubmissionErrorCode.REMOVE_REJECTED), fresh.snapshot
            )

        refreshed = self._refresh_snapshot(fresh)
        if isinstance(refreshed, SubmissionError):
            return SubmissionMutationResult.failure(
                refreshed, None, partial=True
            )
        if refreshed.remote_files or refreshed.raw_status not in {"new", "reopened"}:
            return SubmissionMutationResult.failure(
                _error(SubmissionErrorCode.VERIFICATION_FAILED),
                refreshed,
                partial=True,
            )
        return SubmissionMutationResult.success(
            refreshed, MutationOutcome.SUBMISSION_REMOVED
        )

    def _load_context(
        self,
        target: SubmissionTarget,
        prefetched_status: Optional[dict[str, Any]],
    ) -> _SnapshotContext | SubmissionError:
        cmid = self._extract_cmid(target.url)
        if cmid is None:
            return _error(SubmissionErrorCode.INVALID_TARGET)
        if not self._client_matches_selected_site():
            return _error(SubmissionErrorCode.CLIENT_ORIGIN_MISMATCH)
        if target.course_id is None:
            try:
                response = self.moodle_service.get_assignments([])
            except Exception:
                logger.exception("Could not load Moodle assignment list")
                return _error(SubmissionErrorCode.SNAPSHOT_LOAD_FAILED)
            resolved = self._find_assignment_by_cmid(response, cmid)
            if resolved is None:
                return _error(SubmissionErrorCode.ASSIGNMENT_NOT_FOUND)
            assignment, course_id = resolved
            try:
                assignment_id = int(assignment.get("id", 0))
            except (TypeError, ValueError):
                assignment_id = 0
        else:
            try:
                course_id = int(target.course_id)
                assignment_id = self.moodle_service.resolve_cmid_to_assign_id(
                    cmid, course_id
                )
            except Exception:
                logger.exception("Could not resolve Moodle assignment")
                return _error(SubmissionErrorCode.ASSIGNMENT_NOT_FOUND)
            if not assignment_id:
                return _error(SubmissionErrorCode.ASSIGNMENT_NOT_FOUND)
            try:
                response = self.moodle_service.get_assignments([course_id])
                assignment = self._find_assignment(response, int(assignment_id))
            except Exception:
                logger.exception("Could not load Moodle assignment list")
                return _error(SubmissionErrorCode.SNAPSHOT_LOAD_FAILED)
        if not assignment_id or course_id <= 0:
            return _error(SubmissionErrorCode.ASSIGNMENT_NOT_FOUND)

        try:
            status = prefetched_status
            if status is None:
                status = self.moodle_service.get_submission_status(int(assignment_id))
        except Exception:
            logger.exception("Could not load Moodle submission snapshot")
            return _error(SubmissionErrorCode.SNAPSHOT_LOAD_FAILED)
        if assignment is None or not isinstance(status, dict):
            return _error(SubmissionErrorCode.SNAPSHOT_LOAD_FAILED)
        snapshot = parse_submission_snapshot(int(assignment_id), assignment, status)
        return _SnapshotContext(
            int(assignment_id), course_id, assignment, snapshot
        )

    def _client_matches_selected_site(self) -> bool:
        if self.site is None:
            return False
        origin = getattr(self.moodle_service, "moodle_site_origin", None)
        if origin is None:
            origin = getattr(self.client, "moodle_site_origin", None)
        client_site = moodle_site_from_origin(origin)
        return client_site == self.site

    def _web_gateway_preflight(self, target: SubmissionTarget) -> int | SubmissionError:
        cmid = self._extract_cmid(target.url)
        if cmid is None:
            return _error(SubmissionErrorCode.INVALID_TARGET)
        if not self._client_matches_selected_site():
            return _error(SubmissionErrorCode.CLIENT_ORIGIN_MISMATCH)
        can_access = getattr(self.client, "can_access_web_session", None)
        if callable(can_access):
            try:
                if not can_access():
                    return _error(SubmissionErrorCode.CLIENT_ORIGIN_MISMATCH)
            except Exception:
                return _error(SubmissionErrorCode.CLIENT_ORIGIN_MISMATCH)
        return cmid

    def _load_snapshot_via_web_gateway(
        self, target: SubmissionTarget
    ) -> SubmissionSnapshotResult:
        assert self._gateway is not None
        cmid_or_err = self._web_gateway_preflight(target)
        if isinstance(cmid_or_err, SubmissionError):
            return SubmissionSnapshotResult.failure(cmid_or_err)
        try:
            snapshot = self._gateway.load_snapshot(cmid_or_err)
        except WebSubmissionGatewayError as exc:
            return SubmissionSnapshotResult.failure(_map_gateway_error(exc))
        except Exception:
            logger.exception("Web submission snapshot load failed")
            return SubmissionSnapshotResult.failure(
                _error(SubmissionErrorCode.SNAPSHOT_LOAD_FAILED)
            )
        return SubmissionSnapshotResult.success(snapshot)

    @staticmethod
    def _seed_known_draft_dirs(listing: Any) -> set[str]:
        known: set[str] = {"/"}
        for raw_dir in getattr(listing, "folders", ()) or ():
            norm_dir = normalize_filepath(str(raw_dir))
            segs = [seg for seg in norm_dir.strip("/").split("/") if seg]
            cur = "/"
            for seg in segs:
                cur = normalize_filepath(f"{cur.rstrip('/')}/{seg}/")
                known.add(cur)
        for entry in getattr(listing, "files", ()) or ():
            norm_fp = normalize_filepath(getattr(entry, "filepath", "/"))
            segs = [seg for seg in norm_fp.strip("/").split("/") if seg]
            cur = "/"
            for seg in segs:
                cur = normalize_filepath(f"{cur.rstrip('/')}/{seg}/")
                known.add(cur)
        return known

    @staticmethod
    def _ensure_draft_directory(
        gateway: SubmissionGatewayPort,
        ctx: Any,
        filepath: str,
        known_dirs: set[str] | None = None,
    ) -> None:
        norm = normalize_filepath(filepath)
        if norm == "/":
            return
        segments = [seg for seg in norm.strip("/").split("/") if seg]
        current_parent = "/"
        for seg in segments:
            next_dir = normalize_filepath(f"{current_parent.rstrip('/')}/{seg}/")
            if known_dirs is None or next_dir not in known_dirs:
                gateway.mkdir_draft(ctx, current_parent, seg)
                if known_dirs is not None:
                    known_dirs.add(next_dir)
            current_parent = next_dir

    @staticmethod
    def _resolve_local_file_size(
        selected: SelectedSubmissionFile | None, meta: SelectedFile
    ) -> int | None:
        if selected is not None:
            if selected.source_path is not None:
                try:
                    return int(Path(selected.source_path).stat().st_size)
                except OSError:
                    return None
            return len(selected.bytes)
        if meta.source_path:
            try:
                return int(Path(meta.source_path).stat().st_size)
            except OSError:
                return None
        return meta.size if meta.size > 0 else None

    def _remove_via_web_gateway(
        self,
        cmid: int,
        snapshot: SubmissionSnapshot,
        safety_guard: Callable[[SubmissionSnapshot], bool] | None,
        on_committing: Callable[[], None] | None,
    ) -> SubmissionMutationResult:
        assert self._gateway is not None
        if not snapshot.can_remove:
            return SubmissionMutationResult.failure(
                _error(SubmissionErrorCode.UNSUPPORTED_OPERATION), snapshot
            )
        try:
            fresh = self._gateway.load_snapshot(cmid)
        except WebSubmissionGatewayError as exc:
            return SubmissionMutationResult.failure(_map_gateway_error(exc), None)
        except Exception:
            logger.exception("Web snapshot reload before removal failed")
            return SubmissionMutationResult.failure(
                _error(SubmissionErrorCode.SNAPSHOT_LOAD_FAILED), None
            )
        issue = self._permission_issue(fresh)
        if issue is None:
            issue = self._file_mutation_issue(fresh)
        if issue is not None:
            return SubmissionMutationResult.failure(issue, fresh)
        if not fresh.can_remove:
            return SubmissionMutationResult.failure(
                _error(SubmissionErrorCode.UNSUPPORTED_OPERATION), fresh
            )
        if fresh.fingerprint != snapshot.fingerprint or not self._passes_safety_guard(
            fresh, safety_guard
        ):
            return SubmissionMutationResult.failure(
                _error(SubmissionErrorCode.STALE_SNAPSHOT), fresh
            )

        if callable(on_committing):
            try:
                on_committing()
            except Exception:
                pass
        try:
            outcome = self._gateway.remove_submission(cmid)
        except WebSubmissionGatewayError as exc:
            return SubmissionMutationResult.failure(_map_gateway_error(exc), fresh)
        except Exception:
            logger.exception("Web submission removal failed")
            return SubmissionMutationResult.failure(
                _error(SubmissionErrorCode.REMOVE_REJECTED), fresh
            )
        if not outcome.ok:
            err_code = (
                SubmissionErrorCode.STALE_SNAPSHOT
                if outcome.error_code == "stale_snapshot"
                else SubmissionErrorCode.REMOVE_REJECTED
            )
            return SubmissionMutationResult.failure(_error(err_code), fresh)

        try:
            refreshed = self._gateway.load_snapshot(cmid)
        except Exception:
            logger.exception("Web snapshot refresh after removal failed")
            return SubmissionMutationResult.failure(
                _error(SubmissionErrorCode.SNAPSHOT_LOAD_FAILED), None, partial=True
            )
        if refreshed.remote_files or refreshed.raw_status not in {"new", "reopened"}:
            return SubmissionMutationResult.failure(
                _error(SubmissionErrorCode.VERIFICATION_FAILED),
                refreshed,
                partial=True,
            )
        return SubmissionMutationResult.success(
            refreshed, MutationOutcome.SUBMISSION_REMOVED
        )

    def _mutate_files_via_web_gateway(
        self,
        target: SubmissionTarget,
        intent: FileMutationIntent,
        *,
        selected_files: tuple[SelectedSubmissionFile, ...] = (),
        safety_guard: Callable[[SubmissionSnapshot], bool] | None = None,
        on_progress: Callable[[UploadProgressEvent], None] | None = None,
        cancel_event: threading.Event | None = None,
        on_committing: Callable[[], None] | None = None,
    ) -> SubmissionMutationResult:
        assert self._gateway is not None
        cmid_or_err = self._web_gateway_preflight(target)
        if isinstance(cmid_or_err, SubmissionError):
            return SubmissionMutationResult.failure(cmid_or_err, None)
        cmid = cmid_or_err
        origin = self.site.origin if self.site is not None else ""

        lock = _get_submission_lock(self.client, origin, cmid)
        with lock:
            try:
                snapshot = self._gateway.load_snapshot(cmid)
            except WebSubmissionGatewayError as exc:
                return SubmissionMutationResult.failure(_map_gateway_error(exc), None)
            except Exception:
                logger.exception("Web snapshot load failed")
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.SNAPSHOT_LOAD_FAILED), None
                )

            if self._is_demo_read_only():
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.DEMO_READ_ONLY), snapshot
                )

            issue = self._permission_issue(snapshot)
            if issue is not None:
                return SubmissionMutationResult.failure(issue, snapshot)
            issue = self._file_mutation_issue(snapshot)
            if issue is not None:
                return SubmissionMutationResult.failure(issue, snapshot)
            if intent.expected_fingerprint and intent.expected_fingerprint != snapshot.fingerprint:
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.STALE_SNAPSHOT), snapshot
                )
            if not self._passes_safety_guard(snapshot, safety_guard):
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.STALE_SNAPSHOT), snapshot
                )

            plan_or_issue = self._build_plan(snapshot, intent)
            if isinstance(plan_or_issue, SubmissionError):
                return SubmissionMutationResult.failure(plan_or_issue, snapshot)
            plan = plan_or_issue

            # Last-file REMOVE or CLEAR with empty online_text routes directly to removesubmission.
            if (
                intent.operation in {MutationOperation.CLEAR, MutationOperation.REMOVE}
                and not plan
                and not snapshot.online_text.strip()
            ):
                return self._remove_via_web_gateway(
                    cmid, snapshot, safety_guard, on_committing
                )

            if cancel_event is not None and cancel_event.is_set():
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.UPLOAD_CANCELLED), snapshot
                )

            try:
                ctx = self._gateway.open_edit_context(cmid)
            except WebSubmissionGatewayError as exc:
                return SubmissionMutationResult.failure(_map_gateway_error(exc), snapshot)
            except Exception:
                logger.exception("Opening Moodle editsubmission failed")
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.SNAPSHOT_LOAD_FAILED), snapshot
                )

            # On submissiondrafts=0, Moodle puts the statement checkbox directly on editsubmission.
            # Stop BEFORE uploading a single byte if the user hasn't accepted it yet!
            if ctx.statement_required and not intent.accept_statement:
                return SubmissionMutationResult.failure(
                    _error(
                        SubmissionErrorCode.STATEMENT_NOT_ACCEPTED,
                        statement_text=ctx.statement_text,
                    ),
                    snapshot,
                    partial=False,
                )

            try:
                listing = self._gateway.list_draft_files(ctx)
            except WebSubmissionGatewayError as exc:
                return SubmissionMutationResult.failure(_map_gateway_error(exc), snapshot)
            except Exception:
                logger.exception("Listing Moodle draft files failed")
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.SNAPSHOT_LOAD_FAILED), snapshot
                )

            # Verify draft area matches view.php snapshot before applying in-place diff.
            draft_identities = sorted(entry.identity for entry in listing.files)
            snap_identities = sorted(rf.identity for rf in snapshot.remote_files)
            if draft_identities != snap_identities:
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.STALE_SNAPSHOT), snapshot
                )
            draft_size_map = {entry.identity: entry.size for entry in listing.files}

            selected_map: dict[FileIdentity, SelectedSubmissionFile] = {
                (normalize_filepath(item.filepath), item.name): item
                for item in selected_files
            }
            # Resolve exact sizes for validation and pre-POST assertion.
            validated_metas: list[SelectedFile] = []
            local_size_map: dict[FileIdentity, int] = {}
            for planned in plan:
                if planned.remote is not None:
                    exact_sz = draft_size_map.get(planned.remote.identity, planned.metadata.size)
                    validated_metas.append(replace(planned.metadata, size=exact_sz))
                else:
                    sel = selected_map.get(planned.metadata.identity)
                    local_sz = self._resolve_local_file_size(sel, planned.metadata)
                    if local_sz is None or local_sz <= 0:
                        return SubmissionMutationResult.failure(
                            _error(
                                SubmissionErrorCode.LOCAL_FILE_READ_FAILED,
                                planned.metadata.identity,
                            ),
                            snapshot,
                        )
                    local_size_map[planned.metadata.identity] = local_sz
                    validated_metas.append(replace(planned.metadata, size=local_sz))

            enriched_limits = replace(
                snapshot,
                maximum_file_count=ctx.maxfiles if ctx.maxfiles > 0 else 0,
                maximum_file_bytes=ctx.maxbytes if ctx.maxbytes > 0 else 0,
                accepted_file_types=ctx.snapshot_accepted_types,
            )
            validation = validate_desired_files(enriched_limits, validated_metas)
            if validation:
                first = validation[0]
                code = _VALIDATION_CODES[first.code]
                return SubmissionMutationResult.failure(
                    _error(code, first.identity), snapshot
                )
            if ctx.areamaxbytes > 0 and sum(m.size for m in validated_metas) > ctx.areamaxbytes:
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.FILE_TOO_LARGE), snapshot
                )

            # Execute minimal in-place draft mutation (0 downloads of kept files!).
            known_dirs = self._seed_known_draft_dirs(listing)
            try:
                if intent.operation is MutationOperation.ADD:
                    new_items = [p for p in plan if p.remote is None]
                    total_up = len(new_items)
                    for idx, planned in enumerate(new_items, start=1):
                        sel = selected_map.get(planned.metadata.identity)
                        if sel is None:
                            if not planned.metadata.source_path:
                                return SubmissionMutationResult.failure(
                                    _error(
                                        SubmissionErrorCode.LOCAL_FILE_READ_FAILED,
                                        planned.metadata.identity,
                                    ),
                                    snapshot,
                                )
                            sel = SelectedSubmissionFile(
                                name=planned.metadata.name,
                                filepath=planned.metadata.filepath,
                                source_path=Path(planned.metadata.source_path),
                            )
                        self._ensure_draft_directory(
                            self._gateway, ctx, planned.metadata.filepath, known_dirs
                        )
                        up_out = self._gateway.upload_draft_file(
                            ctx,
                            sel,
                            savepath=planned.metadata.filepath,
                            overwrite=False,
                            file_index=idx,
                            total_files=total_up,
                            on_progress=on_progress,
                            cancel_event=cancel_event,
                        )
                        if not up_out.ok:
                            err_c = (
                                SubmissionErrorCode.DUPLICATE_FILENAME
                                if up_out.error_code == "duplicate_filename"
                                else SubmissionErrorCode.UPLOAD_FAILED
                            )
                            return SubmissionMutationResult.failure(
                                _error(err_c, planned.metadata.identity), snapshot
                            )
                elif intent.operation is MutationOperation.REPLACE:
                    if listing.files:
                        self._gateway.delete_draft_files(
                            ctx, [entry.identity for entry in listing.files]
                        )
                    total_up = len(plan)
                    for idx, planned in enumerate(plan, start=1):
                        sel = selected_map.get(planned.metadata.identity)
                        if sel is None:
                            if not planned.metadata.source_path:
                                return SubmissionMutationResult.failure(
                                    _error(
                                        SubmissionErrorCode.LOCAL_FILE_READ_FAILED,
                                        planned.metadata.identity,
                                    ),
                                    snapshot,
                                )
                            sel = SelectedSubmissionFile(
                                name=planned.metadata.name,
                                filepath=planned.metadata.filepath,
                                source_path=Path(planned.metadata.source_path),
                            )
                        self._ensure_draft_directory(
                            self._gateway, ctx, planned.metadata.filepath, known_dirs
                        )
                        up_out = self._gateway.upload_draft_file(
                            ctx,
                            sel,
                            savepath=planned.metadata.filepath,
                            overwrite=True,
                            file_index=idx,
                            total_files=total_up,
                            on_progress=on_progress,
                            cancel_event=cancel_event,
                        )
                        if not up_out.ok:
                            err_c = (
                                SubmissionErrorCode.DUPLICATE_FILENAME
                                if up_out.error_code == "duplicate_filename"
                                else SubmissionErrorCode.UPLOAD_FAILED
                            )
                            return SubmissionMutationResult.failure(
                                _error(err_c, planned.metadata.identity), snapshot
                            )
                elif intent.operation is MutationOperation.REMOVE:
                    targets_to_del = [
                        (normalize_filepath(fp), fn) for fp, fn in intent.remove_identities
                    ]
                    self._gateway.delete_draft_files(ctx, targets_to_del)
                elif intent.operation is MutationOperation.CLEAR:
                    if listing.files:
                        self._gateway.delete_draft_files(
                            ctx, [entry.identity for entry in listing.files]
                        )
                elif intent.operation is MutationOperation.RENAME:
                    assert intent.rename_identity is not None
                    old_fp = normalize_filepath(intent.rename_identity[0])
                    old_fn = intent.rename_identity[1]
                    new_fp = normalize_filepath(intent.new_filepath)
                    self._ensure_draft_directory(
                        self._gateway, ctx, new_fp, known_dirs
                    )
                    self._gateway.update_draft_file(
                        ctx,
                        filepath=old_fp,
                        filename=old_fn,
                        new_filename=intent.new_name,
                        new_filepath=new_fp,
                    )
            except UploadCancelledError:
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.UPLOAD_CANCELLED), snapshot
                )
            except WebSubmissionGatewayError as exc:
                return SubmissionMutationResult.failure(_map_gateway_error(exc), snapshot)
            except (OSError, ValueError):
                logger.exception("Local file read or streaming upload error")
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.UPLOAD_FAILED), snapshot
                )
            except Exception:
                logger.exception("Moodle draft mutation failed")
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.UPLOAD_FAILED), snapshot
                )

            # Layer-1 Pre-POST Verification: exact (filepath, name, size) & filecount in draft area.
            try:
                post_listing = self._gateway.list_draft_files(ctx)
            except Exception:
                logger.exception("Pre-POST draft verification list failed")
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.VERIFICATION_FAILED), snapshot
                )

            expected_prepost = sorted(
                (m.identity[0], m.name, m.size) for m in validated_metas
            )
            actual_prepost = sorted(
                (entry.identity[0], entry.name, entry.size)
                for entry in post_listing.files
            )
            if actual_prepost != expected_prepost or post_listing.filecount != len(
                expected_prepost
            ):
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.VERIFICATION_FAILED), snapshot
                )

            if cancel_event is not None and cancel_event.is_set():
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.UPLOAD_CANCELLED), snapshot
                )
            if not self._passes_safety_guard(snapshot, safety_guard):
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.STALE_SNAPSHOT), snapshot
                )

            # Phase 2 Commit: disable cancel button & POST savesubmission (explicit HTTP 303 check).
            if callable(on_committing):
                try:
                    on_committing()
                except Exception:
                    pass
            try:
                save_outcome = self._gateway.save_submission(
                    ctx, accept_statement=intent.accept_statement
                )
            except WebSubmissionGatewayError as exc:
                return SubmissionMutationResult.failure(_map_gateway_error(exc), snapshot)
            except Exception:
                logger.exception("Web savesubmission POST failed")
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.SAVE_REJECTED), snapshot
                )

            if not save_outcome.ok:
                if save_outcome.error_code == "stale_snapshot":
                    return SubmissionMutationResult.failure(
                        _error(SubmissionErrorCode.STALE_SNAPSHOT), snapshot
                    )
                if save_outcome.error_code == "statement_not_accepted":
                    return SubmissionMutationResult.failure(
                        _error(
                            SubmissionErrorCode.STATEMENT_NOT_ACCEPTED,
                            statement_text=ctx.statement_text,
                        ),
                        snapshot,
                    )
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.SAVE_REJECTED), snapshot
                )

            # Layer-2 Post-POST Verification: fresh read-only GET view.php.
            try:
                refreshed = self._gateway.load_snapshot(cmid)
            except Exception:
                logger.exception("Post-POST view.php refresh failed")
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.SNAPSHOT_LOAD_FAILED),
                    None,
                    partial=True,
                )

            if not self._files_match(plan, refreshed):
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.VERIFICATION_FAILED), refreshed
                )

            uses_drafts = bool(refreshed.submission_drafts or snapshot.submission_drafts)
            if not uses_drafts:
                if refreshed.raw_status != "submitted":
                    return SubmissionMutationResult.failure(
                        _error(SubmissionErrorCode.VERIFICATION_FAILED), refreshed
                    )
                return SubmissionMutationResult.success(
                    refreshed, MutationOutcome.SUBMISSION_SAVED
                )
            if not intent.finalize:
                if refreshed.raw_status != "draft":
                    return SubmissionMutationResult.failure(
                        _error(SubmissionErrorCode.VERIFICATION_FAILED), refreshed
                    )
                return SubmissionMutationResult.success(
                    refreshed, MutationOutcome.DRAFT_SAVED
                )
            if not refreshed.can_submit:
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.FINALIZE_REJECTED),
                    refreshed,
                    partial=True,
                )

            # Finalize draft via GET action=submit -> POST action=confirmsubmit (HTTP 303).
            try:
                confirm_ctx = self._gateway.load_confirm_context(cmid)
            except WebSubmissionGatewayError as exc:
                return SubmissionMutationResult.failure(
                    _map_gateway_error(exc), refreshed, partial=True
                )
            except Exception:
                logger.exception("Loading confirm submit form failed")
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.FINALIZE_REJECTED),
                    refreshed,
                    partial=True,
                )

            if confirm_ctx.statement_required and not intent.accept_statement:
                return SubmissionMutationResult.failure(
                    _error(
                        SubmissionErrorCode.STATEMENT_NOT_ACCEPTED,
                        statement_text=confirm_ctx.statement_text,
                    ),
                    refreshed,
                    partial=True,
                )

            try:
                confirm_outcome = self._gateway.confirm_submit(
                    confirm_ctx, accept_statement=intent.accept_statement
                )
            except WebSubmissionGatewayError as exc:
                return SubmissionMutationResult.failure(
                    _map_gateway_error(exc), refreshed, partial=True
                )
            except Exception:
                logger.exception("Confirm submit POST failed")
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.FINALIZE_REJECTED),
                    refreshed,
                    partial=True,
                )
            if not confirm_outcome.ok:
                if confirm_outcome.error_code == "stale_snapshot":
                    return SubmissionMutationResult.failure(
                        _error(SubmissionErrorCode.STALE_SNAPSHOT),
                        refreshed,
                        partial=True,
                    )
                if confirm_outcome.error_code == "statement_not_accepted":
                    return SubmissionMutationResult.failure(
                        _error(
                            SubmissionErrorCode.STATEMENT_NOT_ACCEPTED,
                            statement_text=confirm_ctx.statement_text,
                        ),
                        refreshed,
                        partial=True,
                    )
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.FINALIZE_REJECTED),
                    refreshed,
                    partial=True,
                )

            try:
                final_snapshot = self._gateway.load_snapshot(cmid)
            except Exception:
                logger.exception("Post-finalize view.php refresh failed")
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.SNAPSHOT_LOAD_FAILED),
                    None,
                    partial=True,
                )
            if final_snapshot.raw_status != "submitted" or not self._files_match(
                plan, final_snapshot
            ):
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.VERIFICATION_FAILED),
                    final_snapshot,
                    partial=True,
                )
            return SubmissionMutationResult.success(
                final_snapshot, MutationOutcome.SUBMITTED_FOR_GRADING
            )

    def _finalize_via_web_gateway(
        self,
        target: SubmissionTarget,
        intent: FinalizeSubmissionIntent,
        *,
        safety_guard: Callable[[SubmissionSnapshot], bool] | None = None,
        on_committing: Callable[[], None] | None = None,
    ) -> SubmissionMutationResult:
        assert self._gateway is not None
        cmid_or_err = self._web_gateway_preflight(target)
        if isinstance(cmid_or_err, SubmissionError):
            return SubmissionMutationResult.failure(cmid_or_err, None)
        cmid = cmid_or_err
        origin = self.site.origin if self.site is not None else ""

        lock = _get_submission_lock(self.client, origin, cmid)
        with lock:
            try:
                snapshot = self._gateway.load_snapshot(cmid)
            except WebSubmissionGatewayError as exc:
                return SubmissionMutationResult.failure(_map_gateway_error(exc), None)
            except Exception:
                logger.exception("Web snapshot load before finalize failed")
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.SNAPSHOT_LOAD_FAILED), None
                )

            if self._is_demo_read_only():
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.DEMO_READ_ONLY), snapshot
                )
            issue = self._finalize_issue(snapshot, intent)
            if issue is not None:
                return SubmissionMutationResult.failure(issue, snapshot)
            if (
                intent.expected_fingerprint
                and intent.expected_fingerprint != snapshot.fingerprint
            ):
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.STALE_SNAPSHOT), snapshot
                )
            if not self._passes_safety_guard(snapshot, safety_guard):
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.STALE_SNAPSHOT), snapshot
                )

            try:
                confirm_ctx = self._gateway.load_confirm_context(cmid)
            except WebSubmissionGatewayError as exc:
                return SubmissionMutationResult.failure(_map_gateway_error(exc), snapshot)
            except Exception:
                logger.exception("Loading confirm submit form failed")
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.FINALIZE_REJECTED), snapshot
                )

            if confirm_ctx.statement_required and not intent.accept_statement:
                return SubmissionMutationResult.failure(
                    _error(
                        SubmissionErrorCode.STATEMENT_NOT_ACCEPTED,
                        statement_text=confirm_ctx.statement_text,
                    ),
                    snapshot,
                )

            if callable(on_committing):
                try:
                    on_committing()
                except Exception:
                    pass
            try:
                confirm_outcome = self._gateway.confirm_submit(
                    confirm_ctx, accept_statement=intent.accept_statement
                )
            except WebSubmissionGatewayError as exc:
                return SubmissionMutationResult.failure(_map_gateway_error(exc), snapshot)
            except Exception:
                logger.exception("Confirm submit POST failed")
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.FINALIZE_REJECTED), snapshot
                )
            if not confirm_outcome.ok:
                if confirm_outcome.error_code == "stale_snapshot":
                    return SubmissionMutationResult.failure(
                        _error(SubmissionErrorCode.STALE_SNAPSHOT), snapshot
                    )
                if confirm_outcome.error_code == "statement_not_accepted":
                    return SubmissionMutationResult.failure(
                        _error(
                            SubmissionErrorCode.STATEMENT_NOT_ACCEPTED,
                            statement_text=confirm_ctx.statement_text,
                        ),
                        snapshot,
                    )
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.FINALIZE_REJECTED), snapshot
                )

            try:
                final_snapshot = self._gateway.load_snapshot(cmid)
            except Exception:
                logger.exception("Post-finalize view.php refresh failed")
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.SNAPSHOT_LOAD_FAILED),
                    None,
                    partial=True,
                )
            if (
                final_snapshot.raw_status != "submitted"
                or not self._submission_content_matches(snapshot, final_snapshot)
            ):
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.VERIFICATION_FAILED),
                    final_snapshot,
                    partial=True,
                )
            return SubmissionMutationResult.success(
                final_snapshot, MutationOutcome.SUBMITTED_FOR_GRADING
            )

    def _extract_cmid(self, url: str) -> int | None:
        if not isinstance(url, str) or url != url.strip() or "#" in url:
            return None
        try:
            parsed = urlsplit(url)
            port = parsed.port
            query = parse_qsl(
                parsed.query,
                keep_blank_values=True,
                strict_parsing=True,
            )
        except (TypeError, ValueError):
            return None
        if (
            parsed.scheme.lower() != "https"
            or self.site is None
            or moodle_site_from_url(url) != self.site
            or parsed.username is not None
            or parsed.password is not None
            or port not in (None, 443)
            or parsed.path != "/mod/assign/view.php"
            or parsed.fragment
            or len(query) != 1
            or query[0][0] != "id"
            or re.fullmatch(r"[0-9]+", query[0][1]) is None
        ):
            return None
        cmid = int(query[0][1])
        return cmid if cmid > 0 else None

    @classmethod
    def _find_assignment(
        cls,
        response: object,
        assignment_id: int,
    ) -> dict[str, Any] | None:
        if isinstance(response, dict):
            try:
                is_assignment = int(response.get("id", 0)) == assignment_id
            except (TypeError, ValueError):
                is_assignment = False
            if is_assignment and "assignments" not in response:
                return response
            for key in ("assignments", "courses"):
                found = cls._find_assignment(response.get(key), assignment_id)
                if found is not None:
                    return found
        elif isinstance(response, (list, tuple)):
            for item in response:
                found = cls._find_assignment(item, assignment_id)
                if found is not None:
                    return found
        return None

    @classmethod
    def _find_assignment_by_cmid(
        cls,
        response: object,
        cmid: int,
        inherited_course_id: int | None = None,
    ) -> tuple[dict[str, Any], int] | None:
        if isinstance(response, dict):
            course_id = inherited_course_id
            if "assignments" in response:
                try:
                    candidate = int(response.get("id", 0))
                except (TypeError, ValueError):
                    candidate = 0
                if candidate > 0:
                    course_id = candidate
            try:
                is_assignment = int(response.get("cmid", 0)) == cmid
            except (TypeError, ValueError):
                is_assignment = False
            if is_assignment and "assignments" not in response:
                try:
                    resolved_course = int(response.get("course") or course_id or 0)
                except (TypeError, ValueError):
                    resolved_course = 0
                if resolved_course > 0:
                    return response, resolved_course
            for key in ("assignments", "courses"):
                found = cls._find_assignment_by_cmid(
                    response.get(key), cmid, course_id
                )
                if found is not None:
                    return found
        elif isinstance(response, (list, tuple)):
            for item in response:
                found = cls._find_assignment_by_cmid(
                    item, cmid, inherited_course_id
                )
                if found is not None:
                    return found
        return None

    @staticmethod
    def _permission_issue(snapshot: SubmissionSnapshot) -> SubmissionError | None:
        if not snapshot.submissions_enabled:
            return _error(SubmissionErrorCode.SUBMISSIONS_CLOSED)
        if snapshot.locked:
            return _error(SubmissionErrorCode.LOCKED)
        if snapshot.graded:
            return _error(SubmissionErrorCode.GRADED)
        if not snapshot.can_edit:
            return _error(SubmissionErrorCode.NOT_EDITABLE)
        return None

    @staticmethod
    def _file_mutation_issue(
        snapshot: SubmissionSnapshot,
    ) -> SubmissionError | None:
        if (
            not snapshot.file_submission_enabled
            or snapshot.team_submission
            or snapshot.has_timelimit_gate
        ):
            return _error(SubmissionErrorCode.UNSUPPORTED_OPERATION)
        return None

    @classmethod
    def _finalize_issue(
        cls,
        snapshot: SubmissionSnapshot,
        intent: FinalizeSubmissionIntent,
    ) -> SubmissionError | None:
        issue = cls._permission_issue(snapshot)
        if issue is not None:
            return issue
        if (
            snapshot.team_submission
            or snapshot.has_timelimit_gate
            or not snapshot.submission_drafts
        ):
            return _error(SubmissionErrorCode.UNSUPPORTED_OPERATION)
        if not snapshot.can_submit:
            return _error(SubmissionErrorCode.FINALIZE_REJECTED)
        if not snapshot.remote_files and not snapshot.online_text.strip():
            return _error(SubmissionErrorCode.UNSUPPORTED_OPERATION)
        if snapshot.statement_required and not intent.accept_statement:
            return _error(SubmissionErrorCode.STATEMENT_NOT_ACCEPTED)
        return None

    @staticmethod
    def _passes_safety_guard(
        snapshot: SubmissionSnapshot,
        safety_guard: Callable[[SubmissionSnapshot], bool] | None,
    ) -> bool:
        if safety_guard is None:
            return True
        try:
            return bool(safety_guard(snapshot))
        except Exception:
            return False

    @staticmethod
    def _build_plan(
        snapshot: SubmissionSnapshot,
        intent: FileMutationIntent,
    ) -> tuple[_PlannedFile, ...] | SubmissionError:
        remote_items = [
            _PlannedFile(
                SelectedFile(
                    name=item.name,
                    size=item.size,
                    mimetype=item.mimetype,
                    filepath=item.filepath,
                ),
                remote=item,
            )
            for item in snapshot.remote_files
        ]
        local_items = [_PlannedFile(item) for item in intent.selected_files]

        if intent.operation is MutationOperation.ADD:
            return tuple(remote_items + local_items)
        if intent.operation is MutationOperation.REPLACE:
            return tuple(local_items)
        if intent.operation is MutationOperation.CLEAR:
            return ()
        if intent.operation is MutationOperation.REMOVE:
            wanted = {
                (normalize_filepath(filepath), name)
                for filepath, name in intent.remove_identities
            }
            existing = {item.remote.identity for item in remote_items if item.remote}
            if not wanted or not wanted.issubset(existing):
                return _error(SubmissionErrorCode.UNSUPPORTED_OPERATION)
            return tuple(
                item for item in remote_items if item.remote and item.remote.identity not in wanted
            )
        if intent.operation is MutationOperation.RENAME:
            if intent.rename_identity is None or not intent.new_name:
                return _error(SubmissionErrorCode.UNSUPPORTED_OPERATION)
            target = (normalize_filepath(intent.rename_identity[0]), intent.rename_identity[1])
            changed = False
            result = []
            for item in remote_items:
                if item.remote and item.remote.identity == target:
                    changed = True
                    result.append(
                        _PlannedFile(
                            SelectedFile(
                                name=intent.new_name,
                                size=item.metadata.size,
                                mimetype=item.metadata.mimetype,
                                filepath=normalize_filepath(intent.new_filepath),
                            ),
                            remote=item.remote,
                        )
                    )
                else:
                    result.append(item)
            if not changed:
                return _error(SubmissionErrorCode.UNSUPPORTED_OPERATION, target)
            return tuple(result)
        return _error(SubmissionErrorCode.UNSUPPORTED_OPERATION)

    def _materialize(
        self,
        plan: tuple[_PlannedFile, ...],
        selected_bytes: dict[FileIdentity, bytes],
    ) -> tuple[tuple[_PlannedFile, bytes], ...] | SubmissionError:
        materialized: list[tuple[_PlannedFile, bytes]] = []
        for item in plan:
            if item.remote is not None:
                if not item.remote.url:
                    return _error(SubmissionErrorCode.DOWNLOAD_FAILED, item.remote.identity)
                try:
                    downloader = getattr(self.moodle_service, "download_file", None)
                    if callable(downloader):
                        content = downloader(item.remote.url)
                    else:
                        content = self.client.download_file(item.remote.url)
                except Exception:
                    logger.exception("Could not download retained submission file")
                    return _error(SubmissionErrorCode.DOWNLOAD_FAILED, item.remote.identity)
                if not isinstance(content, bytes) or not content:
                    return _error(SubmissionErrorCode.DOWNLOAD_FAILED, item.remote.identity)
                if item.remote.size and len(content) != item.remote.size:
                    return _error(
                        SubmissionErrorCode.DOWNLOAD_SIZE_MISMATCH,
                        item.remote.identity,
                    )
            else:
                content = selected_bytes.get(item.metadata.identity)
                if content is None:
                    try:
                        with Path(item.metadata.source_path).open("rb") as selected:
                            content = selected.read(item.metadata.size + 1)
                    except (OSError, ValueError):
                        return _error(
                            SubmissionErrorCode.LOCAL_FILE_READ_FAILED,
                            item.metadata.identity,
                        )
                if len(content) != item.metadata.size:
                    return _error(
                        SubmissionErrorCode.LOCAL_FILE_READ_FAILED,
                        item.metadata.identity,
                    )
            materialized.append((item, content))
        return tuple(materialized)

    def _upload_save_verify(
        self,
        context: _SnapshotContext,
        plan: tuple[_PlannedFile, ...],
        materialized: tuple[tuple[_PlannedFile, bytes], ...],
        intent: FileMutationIntent,
        safety_guard: Callable[[SubmissionSnapshot], bool] | None,
    ) -> SubmissionMutationResult:
        snapshot = context.snapshot
        try:
            draft_id = self.moodle_service.get_unused_draft_itemid()
        except Exception:
            draft_id = None
        if not draft_id:
            return SubmissionMutationResult.failure(
                _error(SubmissionErrorCode.DRAFT_ALLOCATION_FAILED), snapshot
            )

        tracked: list[FileIdentity] = []
        save_attempted = False
        failure: SubmissionError | None = None
        try:
            for item, content in materialized:
                expected_identity = item.metadata.identity
                try:
                    uploader = getattr(
                        self.moodle_service, "upload_draft_file_record", None
                    )
                    if callable(uploader):
                        record = uploader(
                            item.metadata.name,
                            content,
                            itemid=draft_id,
                            filepath=item.metadata.filepath,
                        )
                    else:
                        record = self.client.upload_draft_file_record(
                            item.metadata.name,
                            content,
                            itemid=draft_id,
                            filepath=item.metadata.filepath,
                        )
                except Exception:
                    logger.error("Moodle draft upload failed")
                    record = None
                if record is None:
                    failure = _error(SubmissionErrorCode.UPLOAD_FAILED, expected_identity)
                    break
                tracked.append((normalize_filepath(record.filepath), record.filename))
                if record.itemid != draft_id or tracked[-1] != expected_identity:
                    failure = _error(SubmissionErrorCode.UPLOAD_FAILED, expected_identity)
                    break

            if failure is None:
                try:
                    text_draft_id = self.moodle_service.get_unused_draft_itemid()
                except Exception:
                    text_draft_id = None
                if not text_draft_id:
                    failure = _error(SubmissionErrorCode.DRAFT_ALLOCATION_FAILED)

            if failure is not None:
                return SubmissionMutationResult.failure(failure, snapshot)

            fresh = self._reload_context(context)
            if isinstance(fresh, SubmissionError):
                return SubmissionMutationResult.failure(fresh, None)
            issue = self._permission_issue(fresh.snapshot)
            if issue is None:
                issue = self._file_mutation_issue(fresh.snapshot)
            if issue is not None:
                return SubmissionMutationResult.failure(issue, fresh.snapshot)
            if fresh.snapshot.fingerprint != snapshot.fingerprint:
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.STALE_SNAPSHOT), fresh.snapshot
                )
            if not self._passes_safety_guard(fresh.snapshot, safety_guard):
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.STALE_SNAPSHOT), fresh.snapshot
                )
            context = fresh
            snapshot = fresh.snapshot

            save_attempted = True
            try:
                saved = self.moodle_service.save_assignment_submission_result(
                    context.assignment_id,
                    draft_id,
                    snapshot.online_text,
                    snapshot.online_text_format,
                    text_draft_id,
                )
            except Exception:
                logger.exception("Moodle submission save failed")
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.SAVE_REJECTED), snapshot
                )
            if not saved.ok or saved.warnings:
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.SAVE_REJECTED), snapshot
                )
        finally:
            if not save_attempted and tracked:
                try:
                    cleanup_ok = self.moodle_service.delete_draft_files(draft_id, tracked)
                except Exception:
                    cleanup_ok = False
                if not cleanup_ok:
                    logger.warning("Could not clean tracked Moodle draft files")

        refreshed = self._refresh_snapshot(context)
        if isinstance(refreshed, SubmissionError):
            return SubmissionMutationResult.failure(
                refreshed, None, partial=True
            )
        if not self._files_match(plan, refreshed):
            return SubmissionMutationResult.failure(
                _error(SubmissionErrorCode.VERIFICATION_FAILED), refreshed
            )

        if not snapshot.submission_drafts:
            if refreshed.raw_status != "submitted":
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.VERIFICATION_FAILED), refreshed
                )
            return SubmissionMutationResult.success(
                refreshed, MutationOutcome.SUBMISSION_SAVED
            )
        if not intent.finalize:
            if refreshed.raw_status != "draft":
                return SubmissionMutationResult.failure(
                    _error(SubmissionErrorCode.VERIFICATION_FAILED), refreshed
                )
            return SubmissionMutationResult.success(refreshed, MutationOutcome.DRAFT_SAVED)
        if not refreshed.can_submit:
            return SubmissionMutationResult.failure(
                _error(SubmissionErrorCode.FINALIZE_REJECTED),
                refreshed,
                partial=True,
            )
        if refreshed.statement_required and not intent.accept_statement:
            return SubmissionMutationResult.failure(
                _error(SubmissionErrorCode.STATEMENT_NOT_ACCEPTED),
                refreshed,
                partial=True,
            )

        try:
            finalized = self.moodle_service.submit_for_grading_result(
                context.assignment_id, intent.accept_statement
            )
        except Exception:
            logger.exception("Moodle finalization failed")
            finalized = None
        if finalized is None or not finalized.ok or finalized.warnings:
            return SubmissionMutationResult.failure(
                _error(SubmissionErrorCode.FINALIZE_REJECTED),
                refreshed,
                partial=True,
            )

        final_snapshot = self._refresh_snapshot(context)
        if isinstance(final_snapshot, SubmissionError):
            return SubmissionMutationResult.failure(
                final_snapshot, None, partial=True
            )
        if final_snapshot.raw_status != "submitted" or not self._files_match(
            plan, final_snapshot
        ):
            return SubmissionMutationResult.failure(
                _error(SubmissionErrorCode.VERIFICATION_FAILED),
                final_snapshot,
                partial=True,
            )
        return SubmissionMutationResult.success(
            final_snapshot, MutationOutcome.SUBMITTED_FOR_GRADING
        )

    def _refresh_snapshot(
        self,
        context: _SnapshotContext,
    ) -> SubmissionSnapshot | SubmissionError:
        try:
            status = self.moodle_service.get_submission_status(context.assignment_id)
        except Exception:
            logger.exception("Could not refresh Moodle submission status")
            return _error(SubmissionErrorCode.SNAPSHOT_LOAD_FAILED)
        if not isinstance(status, dict):
            return _error(SubmissionErrorCode.SNAPSHOT_LOAD_FAILED)
        return parse_submission_snapshot(
            context.assignment_id, context.assignment, status
        )

    def _reload_context(
        self,
        context: _SnapshotContext,
    ) -> _SnapshotContext | SubmissionError:
        """Re-read assignment configuration and status without resolving again."""
        try:
            response = self.moodle_service.get_assignments([context.course_id])
            assignment = self._find_assignment(response, context.assignment_id)
            status = self.moodle_service.get_submission_status(context.assignment_id)
        except Exception:
            logger.exception("Could not reload Moodle submission snapshot")
            return _error(SubmissionErrorCode.SNAPSHOT_LOAD_FAILED)
        if assignment is None or not isinstance(status, dict):
            return _error(SubmissionErrorCode.SNAPSHOT_LOAD_FAILED)
        snapshot = parse_submission_snapshot(
            context.assignment_id, assignment, status
        )
        return _SnapshotContext(
            context.assignment_id,
            context.course_id,
            assignment,
            snapshot,
        )

    @staticmethod
    def _files_match(
        plan: tuple[_PlannedFile, ...],
        snapshot: SubmissionSnapshot,
    ) -> bool:
        if not snapshot.has_exact_file_sizes:
            expected_ids = sorted(
                (item.metadata.identity[0], item.metadata.name) for item in plan
            )
            actual_ids = sorted(
                (item.identity[0], item.name) for item in snapshot.remote_files
            )
            return expected_ids == actual_ids
        expected = sorted(
            (item.metadata.identity[0], item.metadata.name, item.metadata.size)
            for item in plan
        )
        actual = sorted(
            (item.identity[0], item.name, item.size)
            for item in snapshot.remote_files
        )
        return expected == actual

    @staticmethod
    def _submission_content_matches(
        before: SubmissionSnapshot,
        after: SubmissionSnapshot,
    ) -> bool:
        if not before.has_exact_file_sizes or not after.has_exact_file_sizes:
            before_ids = sorted(item.identity for item in before.remote_files)
            after_ids = sorted(item.identity for item in after.remote_files)
            return before_ids == after_ids and before.online_text == after.online_text
        before_files = sorted(
            (item.identity, item.size, item.mimetype)
            for item in before.remote_files
        )
        after_files = sorted(
            (item.identity, item.size, item.mimetype)
            for item in after.remote_files
        )
        return (
            before_files == after_files
            and before.online_text == after.online_text
            and before.online_text_format == after.online_text_format
        )

    # Deprecated adapters retained until the submission GUI migration.
    def load_submitted_files(
        self,
        target: SubmissionTarget,
        prefetched_status: Optional[dict[str, Any]] = None,
    ) -> SubmittedFilesResult:
        result = self.load_snapshot(target, prefetched_status)
        if not result.ok or result.snapshot is None:
            return SubmittedFilesResult([], None)
        return SubmittedFilesResult(
            [
                SubmittedFile(item.name, item.url, item.filepath)
                for item in result.snapshot.remote_files
            ],
            self._map_submission_status(result.snapshot.raw_status),
        )

    def submit_files(
        self,
        target: SubmissionTarget,
        selected_files: list[SelectedSubmissionFile],
        submitted_files: list[SubmittedFile],
        overwrite: bool,
        accept_submission_statement: bool = False,
    ) -> bool:
        del submitted_files
        metadata = tuple(
            SelectedFile(item.name, len(item.bytes), source_path="")
            for item in selected_files
        )
        byte_map = {item.identity: legacy.bytes for item, legacy in zip(metadata, selected_files)}
        result = self._mutate_files(
            target,
            FileMutationIntent(
                operation=MutationOperation.REPLACE if overwrite else MutationOperation.ADD,
                selected_files=metadata,
                finalize=accept_submission_statement,
                accept_statement=accept_submission_statement,
            ),
            byte_map,
            None,
        )
        return result.ok

    def remove_files(
        self,
        target: SubmissionTarget,
        files_to_keep: list[SubmittedFile],
        accept_submission_statement: bool = False,
    ) -> bool:
        if not files_to_keep:
            raise ValueError(
                "Bài tập này không hỗ trợ xóa thông qua app. "
                "Vui lòng mở trình duyệt để xóa bài làm."
            )
        current = self.load_snapshot(target)
        if not current.ok or current.snapshot is None:
            return False
        keep = {
            (normalize_filepath(item.filepath), item.name) for item in files_to_keep
        }
        remove = tuple(
            item.identity for item in current.snapshot.remote_files if item.identity not in keep
        )
        if not remove:
            return True
        result = self.mutate_files(
            target,
            FileMutationIntent(
                operation=MutationOperation.REMOVE,
                remove_identities=remove,
                finalize=accept_submission_statement,
                accept_statement=accept_submission_statement,
            ),
        )
        if not result.ok:
            raise ValueError("Moodle từ chối lưu bài nộp. Thử lại hoặc mở trình duyệt.")
        return True

    def update_file_metadata(
        self,
        target: SubmissionTarget,
        submitted_files: list[SubmittedFile],
        target_idx: int,
        meta: FileMetadataUpdate,
        accept_submission_statement: bool = False,
    ) -> bool:
        if target_idx < 0 or target_idx >= len(submitted_files):
            return False
        selected = submitted_files[target_idx]
        result = self.mutate_files(
            target,
            FileMutationIntent(
                operation=MutationOperation.RENAME,
                rename_identity=(normalize_filepath(selected.filepath), selected.name),
                new_name=meta.new_name,
                new_filepath=meta.filepath,
                finalize=accept_submission_statement,
                accept_statement=accept_submission_statement,
            ),
        )
        return result.ok

    @staticmethod
    def _map_submission_status(raw_status: str) -> str:
        return {
            "submitted": "Đã nộp",
            "new": "Chưa nộp",
            "draft": "Bản nháp",
            "reopened": "Được mở lại",
        }.get(raw_status, "Chưa nộp")
