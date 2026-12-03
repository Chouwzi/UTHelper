"""Pure DI Moodle Web submission gateway & FD-pinned 64 KiB streaming multipart upload.

Strictly zero imports from ``config``, ``platform_utils``, ``gui``, or ``core.ws_functions``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from hashlib import sha256
import io
import json
import mimetypes
import os
from pathlib import Path
import re
import stat
import threading
import time
from typing import Any
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit, urlunsplit
import uuid

from bs4 import BeautifulSoup, Tag

from core.moodle.ports import (
    FormSubmitOutcome,
    MoodleTransportPort,
    UploadProgressEvent,
)
from core.submission_models import (
    FileIdentity,
    RemoteFile,
    SubmissionSnapshot,
    normalize_filepath,
)


_STREAM_CHUNK_SIZE = 65536
_PROGRESS_MIN_BYTES = 65536
_PROGRESS_MIN_INTERVAL_S = 0.05
_EWMA_ALPHA = 0.3

_FULL_FILE_CLASS_RE = re.compile(r"^full_assignsubmission_file_(\d+)$")
_SUMMARY_FILE_CLASS_RE = re.compile(r"^summary_assignsubmission_file_(\d+)$")
_FULL_TEXT_CLASS_RE = re.compile(r"^full_assignsubmission_onlinetext_(\d+)$")
_SUMMARY_TEXT_CLASS_RE = re.compile(r"^summary_assignsubmission_onlinetext_(\d+)$")
_SUBMISSION_FILES_MARKER = "/assignsubmission_file/submission_files/"
_INTRO_ATTACH_MARKER = "/mod_assign/introattachment/"

_ALLOWED_EDIT_FORM_EXACT_NAMES: frozenset[str] = frozenset(
    {
        "id",
        "userid",
        "action",
        "sesskey",
        "lastmodified",
        "_qf__mod_assign_submission_form",
        "submitbutton",
        "cancel",
        "submissionstatement",
        "rownum",
        "useridlistid",
        "coursemodule",
        "returnaction",
        "returnparams",
        "files_filemanager",
    }
)
_ALLOWED_EDIT_FORM_PREFIXES: tuple[str, ...] = (
    "mform_isexpanded_",
    "mform_showmore_",
    "files_filemanager",
    "onlinetext_editor[",
    "assignsubmission_file_",
    "assignsubmission_onlinetext_",
    "assignsubmission_comments_",
)

_TEAM_ROW_HEADERS: frozenset[str] = frozenset(
    {
        "group",
        "nhóm",
        "submission group",
        "nhóm nộp bài",
    }
)
_LAST_MODIFIED_HEADERS: frozenset[str] = frozenset(
    {
        "last modified",
        "lần sửa đổi cuối",
        "chỉnh sửa lần cuối",
        "sửa đổi lần cuối",
    }
)
_TIME_REMAINING_HEADERS: frozenset[str] = frozenset(
    {
        "time remaining",
        "thời gian còn lại",
    }
)
_SUBMISSION_STATUS_HEADERS: frozenset[str] = frozenset(
    {
        "submission status",
        "trạng thái bài nộp",
        "trạng thái nộp bài",
    }
)
_FILE_SUBMISSION_HEADERS: frozenset[str] = frozenset(
    {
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
_IGNORED_STATUS_TABLE_HEADERS: frozenset[str] = _FILE_SUBMISSION_HEADERS | frozenset(
    {
        "online text",
        "văn bản trực tuyến",
        "submission comments",
        "nhận xét bài nộp",
        "bình luận bài nộp",
        "đăng tải các bình luận.",
    }
)


def _is_non_metadata_status_row(header_key: str, td: Tag) -> bool:
    """Return True for file-list, online-text, or comment rows rendered elsewhere."""
    if header_key in _IGNORED_STATUS_TABLE_HEADERS:
        return True
    if td.select_one(
        f"a[href*='{_SUBMISSION_FILES_MARKER}'], .fileuploadsubmission, .comment-ctrl, .comment-link"
    ):
        return True
    for div in td.find_all("div"):
        for cls in _tag_classes(div):
            if (
                _FULL_FILE_CLASS_RE.match(cls)
                or _SUMMARY_FILE_CLASS_RE.match(cls)
                or _FULL_TEXT_CLASS_RE.match(cls)
                or _SUMMARY_TEXT_CLASS_RE.match(cls)
            ):
                return True
    return False


class UploadCancelledError(RuntimeError):
    """Raised when a streaming multipart upload is cancelled via ``cancel_event``."""


class WebSubmissionGatewayError(RuntimeError):
    """Structured fail-closed error emitted by ``WebSubmissionGateway``."""

    def __init__(
        self,
        error_code: str,
        message: str = "",
        *,
        statement_text: str = "",
    ) -> None:
        super().__init__(message or error_code)
        self.error_code = error_code
        self.message = message or error_code
        self.statement_text = statement_text


@dataclass(frozen=True)
class DraftFileEntry:
    """One file entry returned by ``draftfiles_ajax.php?action=list``."""

    name: str
    filepath: str
    size: int
    file_type: str = "file"
    modified_time: int = 0
    created_time: int = 0

    @property
    def identity(self) -> FileIdentity:
        return normalize_filepath(self.filepath), self.name


@dataclass(frozen=True)
class DraftAreaListing:
    """Recursive snapshot of a Moodle draft area."""

    files: tuple[DraftFileEntry, ...]
    filecount: int
    folders: tuple[str, ...] = ()


@dataclass(frozen=True)
class EditSubmissionContext:
    """Authoritative server context scraped from ``action=editsubmission``."""

    cmid: int
    draft_itemid: int
    sesskey: str
    lastmodified: str
    ctx_id: int
    client_id: str
    upload_repo_id: str
    maxbytes: int
    maxfiles: int
    areamaxbytes: int
    upload_accepted_types: tuple[str, ...]
    snapshot_accepted_types: tuple[str, ...]
    author: str
    default_license: str
    form_fields: tuple[tuple[str, str], ...] = field(repr=False)
    has_onlinetext: bool = False
    online_text: str = field(default="", repr=False)
    online_text_format: int = 0
    statement_required: bool = False
    statement_text: str = ""


@dataclass(frozen=True)
class ConfirmSubmitContext:
    """Authoritative confirmation form scraped from ``action=submit``."""

    cmid: int
    sesskey: str
    form_fields: tuple[tuple[str, str], ...] = field(repr=False)
    statement_required: bool = False
    statement_text: str = ""


@dataclass(frozen=True)
class DraftUploadOutcome:
    """Structured result of uploading one file to ``repository_ajax.php``."""

    ok: bool
    filename: str = ""
    filepath: str = "/"
    error_code: str = ""
    message: str = ""


def _escape_multipart_param(value: str) -> str:
    """Sanitize and escape an RFC-7578 ``Content-Disposition`` parameter value."""
    cleaned = str(value or "").replace("\r", "").replace("\n", "").replace("\x00", "")
    return cleaned.replace("\\", "\\\\").replace('"', '\\"')


def _sanitize_header_value(value: str, default: str = "application/octet-stream") -> str:
    """Strip CR/LF/NUL from a MIME header value to prevent header injection."""
    cleaned = str(value or "").replace("\r", "").replace("\n", "").replace("\x00", "").strip()
    return cleaned or default


class _MultipartStreamReader(io.RawIOBase):
    """FD-pinned ``O(64 KiB)`` streaming ``multipart/form-data`` reader.

    - Opens ``source_path`` once (``O_NOFOLLOW`` where available, plus ``lstat`` symlink
      check on platforms without ``O_NOFOLLOW``) and verifies ``S_ISREG`` and ``st_size > 0``
      via ``os.fstat(fd)``.
    - Reads strictly from the pinned descriptor and aborts immediately with ``OSError`` if
      the underlying file truncates or grows mid-transfer (preventing ``Content-Length``
      framing desynchronization).
    - Supports repeated fields (e.g. ``accepted_types[]``) via ``Sequence[tuple[str, str]]``.
    - Checks ``cancel_event`` before every chunk, raising ``UploadCancelledError`` immediately.
    - Reports EWMA ``speed_bps`` progress throttled to ``>= 64 KiB`` or ``>= 50ms``.
    """

    def __init__(
        self,
        fields: Sequence[tuple[str, str]] | Mapping[str, str],
        file_field: str,
        filename: str,
        source_path: Path | str | None = None,
        raw_bytes: bytes | None = None,
        content_type: str = "application/octet-stream",
        cancel_event: threading.Event | None = None,
        on_progress: Callable[[int, int, float], None] | None = None,
        *,
        boundary: str | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        super().__init__()
        if (source_path is None) == (raw_bytes is None):
            raise ValueError("Provide exactly one of source_path or raw_bytes")

        self._cancel_event = cancel_event
        self._on_progress = on_progress
        self._clock = clock or time.monotonic
        self._fd: int | None = None
        self._raw_bytes: bytes | None = None
        self._raw_pos: int = 0
        self._file_size: int = 0
        self._file_bytes_sent: int = 0
        self._closed_reader: bool = False

        if raw_bytes is not None:
            payload = bytes(raw_bytes)
            if len(payload) <= 0:
                raise ValueError("Empty (0-byte) file cannot be uploaded to Moodle")
            self._raw_bytes = payload
            self._file_size = len(payload)
        else:
            assert source_path is not None
            path_str = os.fspath(source_path)
            if not hasattr(os, "O_NOFOLLOW"):
                lst = os.lstat(path_str)
                if stat.S_ISLNK(lst.st_mode):
                    raise OSError("Refusing to follow symbolic link for upload")
            flags = (
                os.O_RDONLY
                | getattr(os, "O_BINARY", 0)
                | getattr(os, "O_NOFOLLOW", 0)
            )
            fd = os.open(path_str, flags)
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    raise OSError("Upload source is not a regular file")
                if st.st_size <= 0:
                    raise ValueError("Empty (0-byte) file cannot be uploaded to Moodle")
                self._file_size = int(st.st_size)
                self._fd = fd
            except BaseException:
                try:
                    os.close(fd)
                except OSError:
                    pass
                raise

        raw_boundary = boundary or f"----UTHelperFormBoundary{uuid.uuid4().hex}"
        clean_boundary = (
            str(raw_boundary).replace("\r", "").replace("\n", "").replace("\x00", "").strip()
            or f"----UTHelperFormBoundary{uuid.uuid4().hex}"
        )
        self.boundary: str = clean_boundary

        field_pairs: Sequence[tuple[str, str]]
        if isinstance(fields, Mapping):
            field_pairs = list(fields.items())
        else:
            field_pairs = list(fields)

        prefix_chunks: list[bytes] = []
        for key, val in field_pairs:
            esc_key = _escape_multipart_param(key)
            val_str = str(val if val is not None else "")
            prefix_chunks.append(
                (
                    f"--{self.boundary}\r\n"
                    f'Content-Disposition: form-data; name="{esc_key}"\r\n'
                    f"\r\n"
                    f"{val_str}\r\n"
                ).encode("utf-8")
            )

        esc_file_field = _escape_multipart_param(file_field)
        esc_filename = _escape_multipart_param(filename)
        clean_ct = _sanitize_header_value(content_type)
        prefix_chunks.append(
            (
                f"--{self.boundary}\r\n"
                f'Content-Disposition: form-data; name="{esc_file_field}"; filename="{esc_filename}"\r\n'
                f"Content-Type: {clean_ct}\r\n"
                f"\r\n"
            ).encode("utf-8")
        )

        self._prefix: bytes = b"".join(prefix_chunks)
        self._prefix_pos: int = 0
        self._suffix: bytes = f"\r\n--{self.boundary}--\r\n".encode("utf-8")
        self._suffix_pos: int = 0
        self._stage: int = 0  # 0=prefix, 1=file payload, 2=suffix, 3=done

        self.content_length: int = len(self._prefix) + self._file_size + len(self._suffix)

        now = float(self._clock())
        self._start_time: float = now
        self._last_progress_time: float = now
        self._last_progress_bytes: int = 0
        self._ewma_speed_bps: float = 0.0

    def readable(self) -> bool:
        return True

    def _check_cancelled(self) -> None:
        if self._cancel_event is not None and self._cancel_event.is_set():
            self.close()
            raise UploadCancelledError("Upload cancelled by user")

    def _close_fd(self) -> None:
        fd = self._fd
        self._fd = None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    def _emit_progress(self, *, force: bool = False) -> None:
        cb = self._on_progress
        if cb is None:
            return
        now = float(self._clock())
        dt = now - self._last_progress_time
        bytes_since_last = self._file_bytes_sent - self._last_progress_bytes
        if not force and bytes_since_last < _PROGRESS_MIN_BYTES and dt < _PROGRESS_MIN_INTERVAL_S:
            return
        if dt > 1e-6 and bytes_since_last > 0:
            instant_bps = bytes_since_last / dt
            if self._ewma_speed_bps <= 0.0:
                self._ewma_speed_bps = instant_bps
            else:
                self._ewma_speed_bps = (
                    _EWMA_ALPHA * instant_bps
                    + (1.0 - _EWMA_ALPHA) * self._ewma_speed_bps
                )
        elif self._ewma_speed_bps <= 0.0 and self._file_bytes_sent > 0:
            elapsed = max(now - self._start_time, 1e-6)
            self._ewma_speed_bps = self._file_bytes_sent / elapsed
        self._last_progress_time = now
        self._last_progress_bytes = self._file_bytes_sent
        try:
            cb(self._file_bytes_sent, self._file_size, self._ewma_speed_bps)
        except UploadCancelledError:
            self.close()
            raise
        except Exception:
            pass

    def read(self, size: int | None = -1) -> bytes:
        if self._closed_reader:
            return b""
        if size is None or size < 0:
            parts: list[bytes] = []
            while True:
                piece = self.read(_STREAM_CHUNK_SIZE)
                if not piece:
                    break
                parts.append(piece)
            return b"".join(parts)
        if size == 0:
            self._check_cancelled()
            return b""
        if self._stage >= 3:
            return b""

        self._check_cancelled()
        out = bytearray()
        remaining = int(size)

        while remaining > 0 and self._stage < 3:
            self._check_cancelled()
            if self._stage == 0:
                avail = len(self._prefix) - self._prefix_pos
                if avail <= 0:
                    self._stage = 1
                    continue
                take = min(remaining, avail)
                out.extend(self._prefix[self._prefix_pos : self._prefix_pos + take])
                self._prefix_pos += take
                remaining -= take
                if self._prefix_pos >= len(self._prefix):
                    self._stage = 1
            elif self._stage == 1:
                left = self._file_size - self._file_bytes_sent
                if left <= 0:
                    self._stage = 2
                    continue
                take = min(remaining, left)
                if self._raw_bytes is not None:
                    chunk = self._raw_bytes[self._raw_pos : self._raw_pos + take]
                    self._raw_pos += len(chunk)
                else:
                    if self._fd is None:
                        self.close()
                        raise OSError("Upload file descriptor closed prematurely")
                    chunk = os.read(self._fd, take)
                    if not chunk:
                        self.close()
                        raise OSError(
                            f"File truncated during upload: expected {self._file_size} bytes, "
                            f"read {self._file_bytes_sent}"
                        )
                out.extend(chunk)
                self._file_bytes_sent += len(chunk)
                remaining -= len(chunk)
                is_done = self._file_bytes_sent >= self._file_size
                if is_done:
                    if self._fd is not None:
                        extra = os.read(self._fd, 1)
                        if extra:
                            self.close()
                            raise OSError(
                                f"File grew during upload beyond {self._file_size} bytes"
                            )
                        self._close_fd()
                    self._stage = 2
                self._emit_progress(force=is_done)
            elif self._stage == 2:
                avail = len(self._suffix) - self._suffix_pos
                if avail <= 0:
                    self._stage = 3
                    break
                take = min(remaining, avail)
                out.extend(self._suffix[self._suffix_pos : self._suffix_pos + take])
                self._suffix_pos += take
                remaining -= take
                if self._suffix_pos >= len(self._suffix):
                    self._stage = 3

        return bytes(out)

    def readinto(self, b: bytearray | memoryview) -> int:  # type: ignore[override]
        data = self.read(len(b))
        n = len(data)
        b[:n] = data
        return n

    def close(self) -> None:
        self._closed_reader = True
        self._close_fd()
        if not self.closed:
            super().close()


# ---------------------------------------------------------------------------
# Pure HTML parsers for /mod/assign/view.php & action=editsubmission / submit
# ---------------------------------------------------------------------------


def _normalize_pluginfile_url(url: str, base_url: str) -> str:
    resolved = urljoin(base_url, str(url or "").strip())
    parsed = urlsplit(resolved)
    path = parsed.path.replace("/webservice/pluginfile.php/", "/pluginfile.php/")
    query_pairs = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if k.lower() != "token"
    ]
    return urlunsplit((parsed.scheme, parsed.netloc, path, urlencode(query_pairs), ""))


def _is_inside_previous_attempts(tag: Tag) -> bool:
    return tag.find_parent(class_="previousattempts") is not None


def _tag_classes(tag: Tag) -> list[str]:
    raw = tag.get("class")
    if isinstance(raw, list):
        return [str(c) for c in raw]
    if isinstance(raw, str):
        return raw.split()
    return []


def _parse_submission_file_href(
    href: str, base_url: str
) -> tuple[int, str, str, str] | None:
    """Extract ``(submission_id, filepath, filename, clean_url)`` from a submission file link."""
    clean_url = _normalize_pluginfile_url(href, base_url)
    path = urlsplit(clean_url).path
    marker_idx = path.find(_SUBMISSION_FILES_MARKER)
    if marker_idx < 0:
        return None
    tail = path[marker_idx + len(_SUBMISSION_FILES_MARKER) :].strip("/")
    segments = [seg for seg in tail.split("/") if seg]
    if not segments:
        return None
    submission_id = 0
    if segments[0].isdigit() and len(segments) >= 2:
        submission_id = int(segments[0])
        segments = segments[1:]
    if not segments:
        return None
    filename = unquote(segments[-1]).strip()
    if not filename:
        return None
    folder_parts = [unquote(seg) for seg in segments[:-1]]
    filepath = normalize_filepath("/".join(folder_parts)) if folder_parts else "/"
    return submission_id, filepath, filename, clean_url


def _extract_remote_files_from_container(
    container: Tag, base_url: str
) -> tuple[list[RemoteFile], dict[FileIdentity, str], int]:
    """Scan a submission-file container and return files, timestamp strings, and detected sid."""
    files: list[RemoteFile] = []
    time_texts: dict[FileIdentity, str] = {}
    seen: set[FileIdentity] = set()
    detected_sid = 0

    for anchor in container.find_all("a", href=True):
        if _is_inside_previous_attempts(anchor):
            continue
        parsed = _parse_submission_file_href(str(anchor.get("href") or ""), base_url)
        if parsed is None:
            continue
        sid, filepath, filename, clean_url = parsed
        if sid > 0 and detected_sid == 0:
            detected_sid = sid
        ident = (filepath, filename)
        if ident in seen:
            continue
        seen.add(ident)

        # Look for nearby .fileuploadsubmissiontime text for view_revision change detection.
        ts_text = ""
        parent_row = anchor.find_parent(class_="fileuploadsubmission")
        if parent_row is not None:
            sib = parent_row.find_next_sibling(class_="fileuploadsubmissiontime")
            if sib is not None:
                ts_text = sib.get_text(" ", strip=True)
            else:
                inner = parent_row.find(class_="fileuploadsubmissiontime")
                if inner is not None:
                    ts_text = inner.get_text(" ", strip=True)
        time_texts[ident] = ts_text

        guessed_mime = mimetypes.guess_type(filename)[0] or ""
        files.append(
            RemoteFile(
                name=filename,
                filepath=filepath,
                size=0,
                mimetype=guessed_mime,
                modified_time=0,
                url=clean_url,
            )
        )
    return files, time_texts, detected_sid


def _is_inside_intro(tag: Tag) -> bool:
    return tag.find_parent(id="intro") is not None


def _is_assign_view_target(target_href: str, cmid: int) -> bool:
    raw = str(target_href or "").strip()
    if not raw:
        return True
    parsed = urlsplit(raw)
    path = parsed.path.lower()
    if path and not (
        path.endswith("/mod/assign/view.php")
        or path in {"view.php", "./view.php"}
    ):
        return False
    qs = dict(parse_qsl(parsed.query, keep_blank_values=True))
    if "id" in qs and str(qs["id"]).strip() != str(int(cmid)):
        return False
    return True


def _extract_view_action_capabilities(
    root: Tag, cmid: int
) -> tuple[bool, bool, bool, bool]:
    """Return ``(can_edit, can_submit, can_remove, has_timelimit_gate)`` from ``view.php``."""
    has_edit_form = False
    has_edit_anchor_btn = False
    can_submit = False
    can_remove = False
    cmid_str = str(int(cmid))

    for form in root.find_all("form"):
        if _is_inside_previous_attempts(form) or _is_inside_intro(form):
            continue
        form_action = str(form.get("action") or "")
        if not _is_assign_view_target(form_action, cmid):
            continue
        id_input = form.find("input", attrs={"name": "id"})
        if id_input is not None:
            id_val = str(id_input.get("value") or "").strip()
            if id_val and id_val != cmid_str:
                continue
        action_input = form.find("input", attrs={"name": "action"})
        if action_input is not None:
            action_val = str(action_input.get("value") or "").strip().lower()
        else:
            qs = dict(parse_qsl(urlsplit(form_action).query, keep_blank_values=True))
            action_val = str(qs.get("action") or "").strip().lower()
        if not action_val:
            continue
        if action_val == "editsubmission":
            has_edit_form = True
        elif action_val == "submit":
            can_submit = True
        elif action_val == "removesubmissionconfirm":
            can_remove = True

    for anchor in root.find_all("a", href=True):
        if _is_inside_previous_attempts(anchor) or _is_inside_intro(anchor):
            continue
        href = str(anchor.get("href") or "")
        if not _is_assign_view_target(href, cmid):
            continue
        qs = dict(parse_qsl(urlsplit(href).query, keep_blank_values=True))
        action_val = str(qs.get("action") or "").strip().lower()
        if not action_val:
            continue
        classes = {c.lower() for c in _tag_classes(anchor)}
        is_button_link = bool(
            classes.intersection({"btn", "btn-primary", "btn-secondary", "btn-outline-secondary"})
        ) or str(anchor.get("role") or "").lower() == "button"
        if action_val == "editsubmission" and is_button_link:
            has_edit_anchor_btn = True
        elif action_val == "submit" and is_button_link:
            can_submit = True
        elif action_val == "removesubmissionconfirm" and is_button_link:
            can_remove = True

    has_timelimit_gate = bool(has_edit_anchor_btn and not has_edit_form)
    can_edit = bool(has_edit_form or has_edit_anchor_btn)
    return can_edit, can_submit, can_remove, has_timelimit_gate


def parse_assign_view_details(html: str, base_url: str, cmid: int) -> dict[str, Any]:
    """Parse ``GET /mod/assign/view.php?id=<cmid>`` once for both UI details & snapshot."""
    soup = BeautifulSoup(html or "", "html.parser")
    root = soup.select_one("#region-main") or soup

    # 1. Description HTML & teacher intro attachments (#intro / .activity-description)
    intro_node = (
        root.select_one("#intro")
        or root.select_one(".activity-description")
        or root.select_one(".box.generalbox.boxaligncenter")
    )
    description_html = intro_node.decode_contents().strip() if intro_node is not None else ""
    intro_attachments: list[dict[str, Any]] = []
    if intro_node is not None:
        seen_intro: set[str] = set()
        for anchor in intro_node.find_all("a", href=True):
            href = str(anchor.get("href") or "")
            if _INTRO_ATTACH_MARKER not in href:
                continue
            clean_url = _normalize_pluginfile_url(href, base_url)
            if clean_url in seen_intro:
                continue
            seen_intro.add(clean_url)
            fname = unquote(urlsplit(clean_url).path.rsplit("/", 1)[-1]).strip() or anchor.get_text(strip=True)
            intro_attachments.append(
                {
                    "name": fname,
                    "filename": fname,
                    "url": clean_url,
                    "fileurl": clean_url,
                    "filepath": "/",
                    "size": 0,
                    "mimetype": mimetypes.guess_type(fname)[0] or "",
                }
            )

    # 2. Scope strictly to primary .submissionstatustable (excluding .previousattempts)
    status_tables = [
        tbl
        for tbl in root.select(".submissionstatustable")
        if not _is_inside_previous_attempts(tbl)
    ]
    primary_table: Tag | None = status_tables[0] if status_tables else None

    raw_status = ""
    locked = False
    graded = False
    team_submission = False
    time_remaining_text = ""
    last_modified_text = ""
    status_data: dict[str, str] = {}
    submission_id = 0
    remote_files: list[RemoteFile] = []
    file_time_texts: dict[FileIdentity, str] = {}
    online_text = ""
    online_text_format = 0
    has_file_row = False

    if primary_table is not None:
        # Rows metadata (status_data, team_submission, time_remaining, last_modified)
        for tr in primary_table.find_all("tr"):
            if _is_inside_previous_attempts(tr):
                continue
            th = tr.find("th")
            td = tr.find("td")
            if th is None or td is None:
                continue
            header_raw = th.get_text(" ", strip=True)
            header_key = " ".join(header_raw.split()).rstrip(":").strip().casefold()
            val_text = td.get_text(" ", strip=True)
            if (
                header_raw
                and val_text
                and not _is_non_metadata_status_row(header_key, td)
            ):
                target_header = (
                    "Trạng thái nộp bài"
                    if header_key in _SUBMISSION_STATUS_HEADERS
                    else header_raw
                )
                status_data[target_header] = val_text
            if header_key in _TEAM_ROW_HEADERS:
                team_submission = True
            if header_key in _LAST_MODIFIED_HEADERS:
                last_modified_text = val_text
            if header_key in _TIME_REMAINING_HEADERS and not time_remaining_text:
                time_remaining_text = val_text

            td_classes = {c.lower() for c in _tag_classes(td)}
            if "submissionstatussubmitted" in td_classes:
                raw_status = "submitted"
            elif "submissionstatusdraft" in td_classes:
                raw_status = "draft"
            elif "submissionstatusreopened" in td_classes:
                raw_status = "reopened"
            elif "submissionstatusnew" in td_classes:
                raw_status = "new"
            if "submissionlocked" in td_classes:
                locked = True
            if "submissiongraded" in td_classes:
                graded = True
            if "timeremaining" in td_classes and val_text:
                time_remaining_text = val_text

        # Explicit .timeremaining element anywhere in primary_table
        tr_el = primary_table.select_one(".timeremaining")
        if tr_el is not None and not _is_inside_previous_attempts(tr_el):
            text_val = tr_el.get_text(" ", strip=True)
            if text_val:
                time_remaining_text = text_val

        # Absent submissionstatus* class -> Moodle omits submissionstatusnew!
        if not raw_status:
            raw_status = "new"

        # 3. Files: prefer .full_assignsubmission_file_<sid> (6+ files in .hidefull!),
        #    fallback .summary_assignsubmission_file_<sid>, fallback table links filtered strictly.
        full_file_divs: list[Tag] = []
        summary_file_divs: list[Tag] = []
        full_text_divs: list[Tag] = []
        summary_text_divs: list[Tag] = []
        for div in primary_table.find_all("div"):
            if _is_inside_previous_attempts(div):
                continue
            for cls in _tag_classes(div):
                m_ff = _FULL_FILE_CLASS_RE.match(cls)
                if m_ff:
                    full_file_divs.append(div)
                    if submission_id == 0:
                        submission_id = int(m_ff.group(1))
                m_sf = _SUMMARY_FILE_CLASS_RE.match(cls)
                if m_sf:
                    summary_file_divs.append(div)
                    if submission_id == 0:
                        submission_id = int(m_sf.group(1))
                m_ft = _FULL_TEXT_CLASS_RE.match(cls)
                if m_ft:
                    full_text_divs.append(div)
                    if submission_id == 0:
                        submission_id = int(m_ft.group(1))
                m_st = _SUMMARY_TEXT_CLASS_RE.match(cls)
                if m_st:
                    summary_text_divs.append(div)
                    if submission_id == 0:
                        submission_id = int(m_st.group(1))

        file_containers = full_file_divs or summary_file_divs
        if file_containers:
            has_file_row = True
            for container in file_containers:
                found_files, found_times, sid = _extract_remote_files_from_container(
                    container, base_url
                )
                if sid > 0 and submission_id == 0:
                    submission_id = sid
                for rf in found_files:
                    if not any(existing.identity == rf.identity for existing in remote_files):
                        remote_files.append(rf)
                file_time_texts.update(found_times)
        else:
            found_files, found_times, sid = _extract_remote_files_from_container(
                primary_table, base_url
            )
            if sid > 0 and submission_id == 0:
                submission_id = sid
            if found_files:
                has_file_row = True
                remote_files = found_files
                file_time_texts = found_times

        # 4. Online text: prefer .full_assignsubmission_onlinetext_<sid> (never read whole <td>!)
        text_containers = full_text_divs or summary_text_divs
        if text_containers:
            text_el = text_containers[0]
            visible_txt = text_el.get_text(" ", strip=True).replace("\xa0", "").strip()
            has_embedded = (
                text_el.find(["img", "audio", "video", "iframe", "a", "object"])
                is not None
            )
            if visible_txt or has_embedded:
                online_text = text_el.decode_contents().strip()
                online_text_format = 1 if online_text else 0
            else:
                online_text = ""
                online_text_format = 0
    else:
        raw_status = "new"

    # 5. Server action capabilities & timelimit gate
    can_edit, can_submit, can_remove, has_timelimit_gate = _extract_view_action_capabilities(
        root, cmid
    )
    submission_drafts = bool(can_submit or raw_status == "draft")

    page_text_lower = root.get_text(" ", strip=True).casefold()
    no_online_required = any(
        marker in page_text_lower
        for marker in (
            "this assignment does not require you to submit anything online",
            "bài tập này không yêu cầu bạn nộp bài trực tuyến",
            "this assignment is not accepting submissions",
            "bài tập này không chấp nhận bài nộp",
        )
    )
    submissions_enabled = not (
        no_online_required and not can_edit and not can_submit and not can_remove and not remote_files
    )
    file_submission_enabled = bool(can_edit or has_file_row or remote_files)

    # 6. Compute view_revision hash for same-filename overwrite detection on HTML view.php
    rev_payload = [
        submission_id,
        raw_status,
        last_modified_text,
        sorted(
            (rf.filepath, rf.name, file_time_texts.get(rf.identity, ""))
            for rf in remote_files
        ),
    ]
    view_revision = sha256(
        json.dumps(rev_payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()

    snapshot = SubmissionSnapshot(
        assignment_id=int(cmid),
        raw_status=raw_status,
        can_edit=can_edit,
        can_submit=can_submit,
        locked=locked,
        graded=graded,
        submissions_enabled=submissions_enabled,
        submission_drafts=submission_drafts,
        statement_required=False,  # Authoritatively checked on editsubmission / action=submit
        maximum_file_count=0,
        maximum_file_bytes=0,
        accepted_file_types=(),
        remote_files=tuple(remote_files),
        online_text=online_text,
        online_text_format=online_text_format,
        attempt_number=0,
        submission_id=submission_id,
        submission_modified_time=0,
        file_submission_enabled=file_submission_enabled,
        team_submission=team_submission,
        has_exact_file_sizes=False,
        view_revision=view_revision,
        has_timelimit_gate=has_timelimit_gate,
        time_remaining_text=time_remaining_text,
        can_remove=can_remove,
    )

    canonical_status = (
        "graded"
        if graded
        else (
            "submitted"
            if raw_status == "submitted"
            else ("draft" if raw_status == "draft" else "not_submitted")
        )
    )
    return {
        "description_html": description_html,
        "intro_attachments": intro_attachments,
        "status_data": status_data,
        "prefetched_snapshot": snapshot,
        "submission_status": canonical_status,
        "time_remaining_text": time_remaining_text,
    }


def parse_assign_view_snapshot(html: str, base_url: str, cmid: int) -> SubmissionSnapshot:
    """Parse read-only ``SubmissionSnapshot`` from ``GET /mod/assign/view.php?id=<cmid>``."""
    return parse_assign_view_details(html, base_url, cmid)["prefetched_snapshot"]


def _is_allowed_edit_field(name: str) -> bool:
    if not name:
        return True
    if name in _ALLOWED_EDIT_FORM_EXACT_NAMES:
        return True
    return any(name.startswith(prefix) for prefix in _ALLOWED_EDIT_FORM_PREFIXES)


def _extract_statement_label(form: Tag, checkbox: Tag) -> str:
    cb_id = str(checkbox.get("id") or "").strip()
    if cb_id:
        lbl = form.find("label", attrs={"for": cb_id})
        if lbl is not None:
            txt = lbl.get_text(" ", strip=True)
            if txt:
                return txt
    parent_label = checkbox.find_parent("label")
    if parent_label is not None:
        txt = parent_label.get_text(" ", strip=True)
        if txt:
            return txt
    container = checkbox.find_parent(id="fitem_id_submissionstatement") or checkbox.find_parent(
        class_="form-check"
    )
    if container is not None:
        txt = container.get_text(" ", strip=True)
        if txt:
            return txt
    return ""


def _parse_filemanager_init_json(html: str, target_itemid: int) -> dict[str, Any] | None:
    """Extract ``M.form_filemanager.init(Y, {...})`` via ``json.JSONDecoder().raw_decode``."""
    decoder = json.JSONDecoder()
    marker = "M.form_filemanager.init("
    pos = 0
    fallback_obj: dict[str, Any] | None = None
    while True:
        idx = html.find(marker, pos)
        if idx < 0:
            break
        search_from = idx + len(marker)
        brace_idx = html.find("{", search_from)
        if brace_idx < 0:
            break
        try:
            obj, end_idx = decoder.raw_decode(html, brace_idx)
        except json.JSONDecodeError:
            pos = brace_idx + 1
            continue
        pos = max(end_idx, brace_idx + 1)
        if not isinstance(obj, dict):
            continue
        try:
            obj_itemid = int(obj.get("itemid", 0))
        except (TypeError, ValueError):
            obj_itemid = 0
        if target_itemid > 0:
            if obj_itemid == target_itemid:
                return obj
        elif fallback_obj is None:
            fallback_obj = obj
    return None if target_itemid > 0 else fallback_obj


def _normalize_filepicker_accepted_types(raw: Any) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return ``(upload_accepted_types, snapshot_accepted_types)`` from ``filepicker.accepted_types``."""
    if raw is None or raw == "*" or raw == "":
        return ("*",), ()
    items: list[str] = []
    if isinstance(raw, str):
        items = [tok.strip() for tok in raw.replace(",", " ").replace(";", " ").split() if tok.strip()]
    elif isinstance(raw, (list, tuple)):
        items = [str(tok).strip() for tok in raw if str(tok).strip()]
    if not items or any(tok in {"*", "all"} for tok in items):
        return ("*",), ()
    upload_types = tuple(dict.fromkeys(items))
    snap_types = tuple(
        dict.fromkeys(
            tok.lower() if tok.startswith(".") or "/" in tok else f".{tok.lower()}"
            for tok in upload_types
        )
    )
    return upload_types, snap_types


def _resolve_upload_repo_id(filepicker_cfg: Mapping[str, Any]) -> str:
    repos = filepicker_cfg.get("repositories")
    candidates: list[tuple[str, Any]] = []
    if isinstance(repos, Mapping):
        candidates = [(str(k), v) for k, v in repos.items()]
    elif isinstance(repos, list):
        candidates = [(str(idx), v) for idx, v in enumerate(repos)]
    for key, repo in candidates:
        if not isinstance(repo, Mapping):
            continue
        if str(repo.get("type") or "").strip().lower() == "upload":
            repo_id = str(repo.get("id") or key).strip()
            if repo_id:
                return repo_id
    return ""


def _safe_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _url_origin(url: str) -> str:
    parsed = urlsplit(str(url or "").strip())
    if not parsed.scheme or not parsed.netloc:
        return ""
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


def _is_valid_assign_view_redirect(
    outcome: FormSubmitOutcome, origin: str, cmid: int
) -> bool:
    if not outcome.ok or not outcome.is_redirect_303:
        return False
    loc = outcome.location or outcome.final_url
    if not loc:
        return False
    resolved = urljoin(f"{origin}/mod/assign/view.php", loc)
    if _url_origin(resolved) != origin:
        return False
    parsed = urlsplit(resolved)
    if parsed.path != "/mod/assign/view.php":
        return False
    qs = dict(parse_qsl(parsed.query, keep_blank_values=True))
    if qs.get("id") != str(cmid):
        return False
    action = str(qs.get("action") or "").strip().lower()
    if action in {"editsubmission", "submit", "removesubmissionconfirm"}:
        return False
    return True


def _classify_form_rerender_error(html: str) -> str:
    low = (html or "").casefold()
    if any(
        marker in low
        for marker in (
            "submissionmodified",
            "submissionmodifiedgroup",
            "id_error_lastmodified",
            "existing submission data",
            "dữ liệu bài nộp",
            "modified by somebody else",
            "chỉnh sửa bởi người khác",
        )
    ):
        return "stale_snapshot"
    if "submissionstatement" in low and (
        "invalid-feedback" in low or "id_error_submissionstatement" in low
    ):
        return "statement_not_accepted"
    if "submissionempty" in low:
        return "submission_empty"
    return "form_rerendered"


_EDIT_TEAM_SUBMISSION_TEXT_MARKERS: tuple[str, ...] = (
    "for the whole group",
    "cho cả nhóm",
    "submission for the group",
    "nộp bài cho nhóm",
    "submit on behalf of your group",
    "thay mặt nhóm",
)


def _detect_team_submission_on_edit_form(root: Tag, target_form: Tag) -> bool:
    for elem in target_form.find_all(["input", "select", "textarea"]):
        name = str(elem.get("name") or "").strip().lower()
        if name in {"submissionstatementteamsubmission", "groupid"}:
            return True
    form_text = target_form.get_text(" ", strip=True).casefold()
    if any(marker in form_text for marker in _EDIT_TEAM_SUBMISSION_TEXT_MARKERS):
        return True
    for alert in root.select(".alert, .box, .submissionstatement, #fitem_id_submissionstatement"):
        txt = alert.get_text(" ", strip=True).casefold()
        if any(marker in txt for marker in _EDIT_TEAM_SUBMISSION_TEXT_MARKERS):
            return True
    return False


class WebSubmissionGateway:
    """Pure DI Moodle 4.3 & 4.5 Web/AJAX submission gateway implementing ``SubmissionGatewayPort``."""

    def __init__(self, transport: MoodleTransportPort, origin: str | None = None) -> None:
        self._transport = transport
        resolved_origin = (origin or getattr(transport, "moodle_site_origin", "") or "").strip().rstrip("/")
        self.origin = resolved_origin

    def _full_url(self, path: str) -> str:
        if path.startswith("https://") or path.startswith("http://"):
            return path
        return urljoin(f"{self.origin}/", path.lstrip("/"))

    def load_snapshot(self, cmid: int) -> SubmissionSnapshot:
        """Read-only ``GET /mod/assign/view.php?id=<cmid>`` (0 side effects)."""
        final_url, html, untrusted = self._transport.open_session_url(
            f"/mod/assign/view.php?id={int(cmid)}"
        )
        if untrusted or not html:
            raise WebSubmissionGatewayError("snapshot_load_failed", "Could not load assignment page")
        return parse_assign_view_snapshot(html, final_url, int(cmid))

    def open_edit_context(self, cmid: int) -> EditSubmissionContext:
        """Fetch & validate ``GET /mod/assign/view.php?id=<cmid>&action=editsubmission``."""
        final_url, html, untrusted = self._transport.open_session_url(
            f"/mod/assign/view.php?id={int(cmid)}&action=editsubmission"
        )
        if untrusted or not html:
            raise WebSubmissionGatewayError("not_editable", "Could not load editsubmission form")

        soup = BeautifulSoup(html, "html.parser")
        root = soup.select_one("#region-main") or soup

        # Find submission form (must contain action=savesubmission)
        target_form: Tag | None = None
        for form in root.find_all("form"):
            act_input = form.find("input", attrs={"name": "action"})
            if act_input is not None and str(act_input.get("value") or "").strip() == "savesubmission":
                target_form = form
                break
        if target_form is None:
            raise WebSubmissionGatewayError("not_editable", "Submission edit form not found")

        if _detect_team_submission_on_edit_form(root, target_form):
            raise WebSubmissionGatewayError(
                "unsupported_operation",
                "Team/group submission is not supported natively",
            )

        form_pairs: list[tuple[str, str]] = []
        field_map: dict[str, str] = {}
        statement_required = False
        statement_text = ""
        has_onlinetext = False
        online_text = ""
        online_text_format = 0

        # Collect <input>, <textarea>, <select> and fail closed on unknown plugin fields
        for elem in target_form.find_all(["input", "textarea", "select"]):
            name = str(elem.get("name") or "").strip()
            if not name:
                continue
            if not _is_allowed_edit_field(name):
                raise WebSubmissionGatewayError(
                    "unsupported_operation",
                    f"Unsupported submission form field: {name}",
                )
            tag_name = elem.name.lower()
            if tag_name == "input":
                input_type = str(elem.get("type") or "text").strip().lower()
                if name == "submissionstatement" and input_type == "checkbox":
                    statement_required = True
                    statement_text = _extract_statement_label(target_form, elem)
                    continue
                if input_type in {"button", "reset", "file", "image"}:
                    continue
                if input_type == "submit" and name == "cancel":
                    continue
                if input_type in {"checkbox", "radio"} and not elem.has_attr("checked"):
                    continue
                val = str(elem.get("value") if elem.get("value") is not None else "")
                form_pairs.append((name, val))
                field_map[name] = val
            elif tag_name == "textarea":
                val = elem.text or ""
                form_pairs.append((name, val))
                field_map[name] = val
                if name == "onlinetext_editor[text]":
                    has_onlinetext = True
                    online_text = val
            elif tag_name == "select":
                selected_opt = elem.find("option", attrs={"selected": True}) or elem.find("option")
                val = (
                    str(selected_opt.get("value") if selected_opt.get("value") is not None else selected_opt.get_text())
                    if selected_opt is not None
                    else ""
                )
                form_pairs.append((name, val))
                field_map[name] = val

        if "onlinetext_editor[format]" in field_map:
            has_onlinetext = True
            online_text_format = _safe_int(field_map.get("onlinetext_editor[format]"), 1)

        draft_itemid = _safe_int(field_map.get("files_filemanager"), 0)
        if draft_itemid <= 0:
            raise WebSubmissionGatewayError(
                "unsupported_operation",
                "Assignment edit form does not expose a file submission draft area",
            )
        sesskey = field_map.get("sesskey", "").strip()
        if not sesskey:
            raise WebSubmissionGatewayError("not_editable", "Missing sesskey in edit form")

        fm_obj = _parse_filemanager_init_json(html, draft_itemid)
        if fm_obj is None:
            raise WebSubmissionGatewayError(
                "unsupported_operation",
                "Could not parse M.form_filemanager.init configuration",
            )

        filepicker_cfg = fm_obj.get("filepicker")
        if not isinstance(filepicker_cfg, Mapping):
            filepicker_cfg = {}

        upload_repo_id = _resolve_upload_repo_id(filepicker_cfg)
        if not upload_repo_id:
            raise WebSubmissionGatewayError(
                "unsupported_operation",
                "Could not resolve Moodle upload repository ID",
            )

        upload_accepted, snap_accepted = _normalize_filepicker_accepted_types(
            filepicker_cfg.get("accepted_types")
        )
        maxbytes = _safe_int(fm_obj.get("maxbytes"), 0)
        maxfiles = _safe_int(fm_obj.get("maxfiles"), -1)
        areamaxbytes = _safe_int(fm_obj.get("areamaxbytes"), -1)
        ctx_obj = fm_obj.get("context")
        ctx_id = _safe_int(ctx_obj.get("id") if isinstance(ctx_obj, Mapping) else 0, 0)
        client_id = str(fm_obj.get("client_id") or "").strip()
        author = str(fm_obj.get("author") or filepicker_cfg.get("author") or "")
        default_license = str(
            fm_obj.get("defaultlicense") or filepicker_cfg.get("defaultlicense") or "unknown"
        )

        return EditSubmissionContext(
            cmid=int(cmid),
            draft_itemid=draft_itemid,
            sesskey=sesskey,
            lastmodified=str(field_map.get("lastmodified") or ""),
            ctx_id=ctx_id,
            client_id=client_id,
            upload_repo_id=upload_repo_id,
            maxbytes=maxbytes,
            maxfiles=maxfiles,
            areamaxbytes=areamaxbytes,
            upload_accepted_types=upload_accepted,
            snapshot_accepted_types=snap_accepted,
            author=author,
            default_license=default_license,
            form_fields=tuple(form_pairs),
            has_onlinetext=has_onlinetext,
            online_text=online_text,
            online_text_format=online_text_format,
            statement_required=statement_required,
            statement_text=statement_text,
        )

    def _post_draftfiles_ajax(
        self, action: str, fields: Sequence[tuple[str, str]]
    ) -> dict[str, Any]:
        encoded = urlencode(list(fields)).encode("utf-8")
        status, _final_url, _ct, raw = self._transport.open_session_raw(
            f"/repository/draftfiles_ajax.php?action={action}",
            method="POST",
            body=encoded,
            content_type="application/x-www-form-urlencoded",
            accept="application/json, */*",
        )
        if status != 200:
            if status == 403 and b"demo mode is read-only" in (raw or b"").lower():
                raise WebSubmissionGatewayError(
                    "demo_read_only", "Demo mode is read-only"
                )
            raise WebSubmissionGatewayError(
                "upload_failed", f"draftfiles_ajax action={action} returned HTTP {status}"
            )
        try:
            parsed = json.loads(raw.decode("utf-8", errors="replace"))
        except (json.JSONDecodeError, ValueError) as exc:
            raise WebSubmissionGatewayError(
                "upload_failed", f"Invalid JSON from draftfiles_ajax action={action}"
            ) from exc
        if not isinstance(parsed, dict):
            raise WebSubmissionGatewayError(
                "upload_failed", f"Unexpected draftfiles_ajax response for {action}"
            )
        if parsed.get("error"):
            raise WebSubmissionGatewayError(
                "upload_failed", str(parsed.get("error"))
            )
        return parsed

    def list_draft_files(
        self, ctx: EditSubmissionContext, filepath: str = "/"
    ) -> DraftAreaListing:
        """Recursively list all files in the draft area using int ``size`` & ``type != 'folder'``."""
        collected: list[DraftFileEntry] = []
        visited_dirs: set[str] = set()
        top_filecount: int | None = None

        def _walk(cur_path: str) -> None:
            nonlocal top_filecount
            norm_path = normalize_filepath(cur_path)
            if norm_path in visited_dirs:
                return
            visited_dirs.add(norm_path)
            data = self._post_draftfiles_ajax(
                "list",
                [
                    ("action", "list"),
                    ("sesskey", ctx.sesskey),
                    ("itemid", str(ctx.draft_itemid)),
                    ("filepath", norm_path),
                ],
            )
            if norm_path == "/" and "filecount" in data:
                top_filecount = _safe_int(data.get("filecount"), 0)

            entries = data.get("list")
            if not isinstance(entries, list):
                return
            for item in entries:
                if not isinstance(item, Mapping):
                    continue
                item_type = str(item.get("type") or "").strip().lower()
                fname = str(item.get("filename") or "").strip()
                item_fp = normalize_filepath(str(item.get("filepath") or norm_path))
                if item_type == "folder":
                    if fname:
                        # Moodle sets folder filepath to either "/sub/" or parent "/"; derive child path cleanly
                        child_fp = (
                            item_fp
                            if item_fp != norm_path
                            else normalize_filepath(f"{norm_path.rstrip('/')}/{fname}/")
                        )
                        _walk(child_fp)
                    continue
                if not fname:
                    continue
                # CRITICAL: use int item["size"], NEVER parse formatted string item["filesize"] ("1.2 MB")!
                raw_size = item.get("size")
                size_int = _safe_int(raw_size, 0) if raw_size is not None else 0
                collected.append(
                    DraftFileEntry(
                        name=fname,
                        filepath=item_fp,
                        size=max(0, size_int),
                        file_type=item_type or "file",
                        modified_time=max(0, _safe_int(item.get("datemodified"), 0)),
                        created_time=max(0, _safe_int(item.get("datecreated"), 0)),
                    )
                )

        _walk(filepath)
        filecount = top_filecount if top_filecount is not None else len(collected)
        return DraftAreaListing(
            files=tuple(collected),
            filecount=filecount,
            folders=tuple(sorted(visited_dirs)),
        )

    def _delete_tmp_file(
        self,
        ctx: EditSubmissionContext,
        *,
        newfilepath: str,
        newfilename: str,
    ) -> None:
        fields = [
            ("action", "deletetmpfile"),
            ("repo_id", ctx.upload_repo_id),
            ("itemid", str(ctx.draft_itemid)),
            ("ctx_id", str(ctx.ctx_id)),
            ("sesskey", ctx.sesskey),
            ("client_id", ctx.client_id),
            ("newfilepath", normalize_filepath(newfilepath)),
            ("newfilename", str(newfilename)),
        ]
        try:
            self._transport.open_session_raw(
                "/repository/repository_ajax.php?action=deletetmpfile",
                method="POST",
                body=urlencode(fields).encode("utf-8"),
                content_type="application/x-www-form-urlencoded",
                accept="application/json, */*",
            )
        except Exception:
            pass

    def upload_draft_file(
        self,
        ctx: EditSubmissionContext,
        file_item: Any,
        *,
        savepath: str = "/",
        overwrite: bool = False,
        file_index: int = 1,
        total_files: int = 1,
        on_progress: Callable[[UploadProgressEvent], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> DraftUploadOutcome:
        """Stream one file into Moodle's draft area via ``repository_ajax.php?action=upload``."""
        filename = str(getattr(file_item, "name", "") or "")
        source_path = getattr(file_item, "source_path", None)
        raw_bytes = getattr(file_item, "bytes", None)
        if source_path is not None:
            source_path = Path(source_path) if not isinstance(source_path, Path) else source_path
            raw_bytes = None
        else:
            raw_bytes = bytes(raw_bytes) if raw_bytes is not None else b""

        norm_savepath = normalize_filepath(savepath)
        fields: list[tuple[str, str]] = [
            ("action", "upload"),
            ("repo_id", ctx.upload_repo_id),
            ("itemid", str(ctx.draft_itemid)),
            ("ctx_id", str(ctx.ctx_id)),
            ("sesskey", ctx.sesskey),
            ("client_id", ctx.client_id),
            ("env", "filemanager"),
            ("maxbytes", str(ctx.maxbytes)),
            ("areamaxbytes", str(ctx.areamaxbytes)),
            ("savepath", norm_savepath),
            ("title", ""),  # MUST stay empty so Moodle preserves complex extensions like .c++
            ("author", ctx.author),
            ("license", ctx.default_license),
        ]
        for acc in ctx.upload_accepted_types:
            fields.append(("accepted_types[]", acc))
        if overwrite:
            fields.append(("overwrite", "1"))

        content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"

        def _forward_progress(sent: int, total: int, speed_bps: float) -> None:
            if callable(on_progress):
                on_progress(
                    UploadProgressEvent(
                        file_index=file_index,
                        total_files=total_files,
                        sent_bytes=sent,
                        total_bytes=total,
                        speed_bps=speed_bps,
                    )
                )

        resp = self._transport.post_session_multipart(
            "/repository/repository_ajax.php?action=upload",
            fields,
            "repo_upload_file",
            filename,
            source_path=source_path,
            raw_bytes=raw_bytes,
            content_type=content_type,
            cancel_event=cancel_event,
            on_progress=_forward_progress if on_progress is not None else None,
            timeout=120.0,
        )
        if not isinstance(resp, Mapping):
            return DraftUploadOutcome(ok=False, error_code="upload_failed", message="Invalid upload response")

        if resp.get("event") == "fileexists":
            newfile = resp.get("newfile") if isinstance(resp.get("newfile"), Mapping) else {}
            self._delete_tmp_file(
                ctx,
                newfilepath=str(newfile.get("newfilepath") or norm_savepath),
                newfilename=str(newfile.get("newfilename") or filename),
            )
            return DraftUploadOutcome(
                ok=False,
                filename=filename,
                filepath=norm_savepath,
                error_code="duplicate_filename",
                message="File already exists in draft area",
            )

        if resp.get("error"):
            return DraftUploadOutcome(
                ok=False,
                filename=filename,
                filepath=norm_savepath,
                error_code=str(resp.get("errorcode") or "upload_failed"),
                message=str(resp.get("error")),
            )
        return DraftUploadOutcome(ok=True, filename=filename, filepath=norm_savepath)

    def delete_draft_files(
        self, ctx: EditSubmissionContext, targets: Sequence[tuple[str, str]]
    ) -> bool:
        """Delete one or more draft files in a single ``deleteselected`` POST."""
        items = [
            {"filepath": normalize_filepath(fp), "filename": str(fn)}
            for fp, fn in targets
        ]
        if not items:
            return True
        self._post_draftfiles_ajax(
            "deleteselected",
            [
                ("action", "deleteselected"),
                ("sesskey", ctx.sesskey),
                ("itemid", str(ctx.draft_itemid)),
                ("filepath", "/"),
                ("selected", json.dumps(items, separators=(",", ":"))),
            ],
        )
        return True

    def delete_draft_file(
        self, ctx: EditSubmissionContext, filepath: str, filename: str
    ) -> bool:
        """Delete a single file (or folder recursively when ``filename='.'``)."""
        self._post_draftfiles_ajax(
            "delete",
            [
                ("action", "delete"),
                ("sesskey", ctx.sesskey),
                ("itemid", str(ctx.draft_itemid)),
                ("filepath", normalize_filepath(filepath)),
                ("filename", str(filename)),
            ],
        )
        return True

    def mkdir_draft(
        self, ctx: EditSubmissionContext, filepath: str, dirname: str
    ) -> bool:
        """Create a subdirectory inside the Moodle draft area."""
        self._post_draftfiles_ajax(
            "mkdir",
            [
                ("action", "mkdir"),
                ("sesskey", ctx.sesskey),
                ("itemid", str(ctx.draft_itemid)),
                ("filepath", normalize_filepath(filepath)),
                ("newdirname", str(dirname)),
            ],
        )
        return True

    def update_draft_file(
        self,
        ctx: EditSubmissionContext,
        *,
        filepath: str,
        filename: str,
        new_filename: str | None = None,
        new_filepath: str | None = None,
    ) -> bool:
        """Rename or move a draft file in-place (omits ``newauthor``/``newlicense``)."""
        fields: list[tuple[str, str]] = [
            ("action", "updatefile"),
            ("sesskey", ctx.sesskey),
            ("itemid", str(ctx.draft_itemid)),
            ("filepath", normalize_filepath(filepath)),
            ("filename", str(filename)),
        ]
        if new_filename is not None:
            fields.append(("newfilename", str(new_filename)))
        if new_filepath is not None:
            fields.append(("newfilepath", normalize_filepath(new_filepath)))
        self._post_draftfiles_ajax("updatefile", fields)
        return True

    def save_submission(
        self, ctx: EditSubmissionContext, *, accept_statement: bool = False
    ) -> FormSubmitOutcome:
        """POST ``action=savesubmission`` enforcing explicit HTTP 303/302 -> ``view.php``."""
        pairs = list(ctx.form_fields)
        if ctx.statement_required and accept_statement:
            pairs = [(k, v) for k, v in pairs if k != "submissionstatement"]
            pairs.append(("submissionstatement", "1"))
        outcome = self._transport.post_session_form_no_redirect(
            "/mod/assign/view.php", pairs, timeout=30.0
        )
        if _is_valid_assign_view_redirect(outcome, self.origin, ctx.cmid):
            return outcome
        err_code = (
            _classify_form_rerender_error(outcome.html)
            if outcome.status == 200
            else (outcome.error_code or "save_rejected")
        )
        return FormSubmitOutcome(
            ok=False,
            status=outcome.status,
            location=outcome.location,
            final_url=outcome.final_url,
            html=outcome.html,
            error_code=err_code,
            redirected=outcome.redirected,
        )

    def load_confirm_context(self, cmid: int) -> ConfirmSubmitContext:
        """Fetch & parse ``GET /mod/assign/view.php?id=<cmid>&action=submit``."""
        _final_url, html, untrusted = self._transport.open_session_url(
            f"/mod/assign/view.php?id={int(cmid)}&action=submit"
        )
        if untrusted or not html:
            raise WebSubmissionGatewayError("finalize_rejected", "Could not load confirm submit form")
        soup = BeautifulSoup(html, "html.parser")
        root = soup.select_one("#region-main") or soup

        confirm_form: Tag | None = None
        for form in root.find_all("form"):
            act_in = form.find("input", attrs={"name": "action"})
            qf_in = form.find("input", attrs={"name": "_qf__mod_assign_confirm_submission_form"})
            if (
                act_in is not None
                and str(act_in.get("value") or "").strip() == "confirmsubmit"
            ) or qf_in is not None:
                confirm_form = form
                break
        if confirm_form is None:
            raise WebSubmissionGatewayError("finalize_rejected", "Confirm submission form not found")

        pairs: list[tuple[str, str]] = []
        field_map: dict[str, str] = {}
        statement_required = False
        statement_text = ""

        for elem in confirm_form.find_all(["input", "select", "textarea"]):
            name = str(elem.get("name") or "").strip()
            if not name:
                continue
            if elem.name.lower() == "input":
                itype = str(elem.get("type") or "text").strip().lower()
                if name == "submissionstatement" and itype == "checkbox":
                    statement_required = True
                    statement_text = _extract_statement_label(confirm_form, elem)
                    continue
                if itype in {"button", "reset", "file", "image"}:
                    continue
                if itype == "submit" and name == "cancel":
                    continue
                if itype in {"checkbox", "radio"} and not elem.has_attr("checked"):
                    continue
                val = str(elem.get("value") if elem.get("value") is not None else "")
                pairs.append((name, val))
                field_map[name] = val

        if field_map.get("action") != "confirmsubmit":
            pairs = [(k, v) for k, v in pairs if k != "action"]
            pairs.append(("action", "confirmsubmit"))
        if "_qf__mod_assign_confirm_submission_form" not in field_map:
            pairs.append(("_qf__mod_assign_confirm_submission_form", "1"))

        sesskey = field_map.get("sesskey", "").strip()
        if not sesskey:
            raise WebSubmissionGatewayError("finalize_rejected", "Missing sesskey in confirm form")

        return ConfirmSubmitContext(
            cmid=int(cmid),
            sesskey=sesskey,
            form_fields=tuple(pairs),
            statement_required=statement_required,
            statement_text=statement_text,
        )

    def confirm_submit(
        self, confirm_ctx: ConfirmSubmitContext, *, accept_statement: bool = False
    ) -> FormSubmitOutcome:
        """POST ``action=confirmsubmit`` enforcing explicit HTTP 303/302 -> ``view.php``."""
        pairs = list(confirm_ctx.form_fields)
        if confirm_ctx.statement_required and accept_statement:
            pairs = [(k, v) for k, v in pairs if k != "submissionstatement"]
            pairs.append(("submissionstatement", "1"))
        outcome = self._transport.post_session_form_no_redirect(
            "/mod/assign/view.php", pairs, timeout=30.0
        )
        if _is_valid_assign_view_redirect(outcome, self.origin, confirm_ctx.cmid):
            return outcome
        err_code = (
            _classify_form_rerender_error(outcome.html)
            if outcome.status == 200
            else (outcome.error_code or "finalize_rejected")
        )
        return FormSubmitOutcome(
            ok=False,
            status=outcome.status,
            location=outcome.location,
            final_url=outcome.final_url,
            html=outcome.html,
            error_code=err_code,
            redirected=outcome.redirected,
        )

    def remove_submission(self, cmid: int) -> FormSubmitOutcome:
        """Confirm & POST ``action=removesubmission`` enforcing explicit HTTP 303/302 -> ``view.php``."""
        _final_url, html, untrusted = self._transport.open_session_url(
            f"/mod/assign/view.php?id={int(cmid)}&action=removesubmissionconfirm"
        )
        if untrusted or not html:
            return FormSubmitOutcome(
                ok=False, status=0, error_code="remove_rejected", redirected=False
            )
        soup = BeautifulSoup(html, "html.parser")
        root = soup.select_one("#region-main") or soup

        remove_form: Tag | None = None
        for form in root.find_all("form"):
            if str(form.get("method") or "").strip().lower() != "post":
                continue
            act_in = form.find("input", attrs={"name": "action"})
            id_in = form.find("input", attrs={"name": "id"})
            if (
                act_in is not None
                and str(act_in.get("value") or "").strip() == "removesubmission"
                and id_in is not None
                and str(id_in.get("value") or "").strip() == str(int(cmid))
            ):
                remove_form = form
                break
        if remove_form is None:
            return FormSubmitOutcome(
                ok=False, status=0, error_code="remove_rejected", redirected=False
            )

        pairs: list[tuple[str, str]] = []
        field_map: dict[str, str] = {}
        for inp in remove_form.find_all("input"):
            name = str(inp.get("name") or "").strip()
            if not name:
                continue
            itype = str(inp.get("type") or "text").strip().lower()
            if itype in {"button", "reset", "file", "image"} or (
                itype == "submit" and name == "cancel"
            ):
                continue
            val = str(inp.get("value") if inp.get("value") is not None else "")
            pairs.append((name, val))
            field_map[name] = val

        if not field_map.get("sesskey"):
            return FormSubmitOutcome(
                ok=False, status=0, error_code="remove_rejected", redirected=False
            )

        outcome = self._transport.post_session_form_no_redirect(
            "/mod/assign/view.php", pairs, timeout=30.0
        )
        if _is_valid_assign_view_redirect(outcome, self.origin, int(cmid)):
            return outcome
        err_code = (
            _classify_form_rerender_error(outcome.html)
            if outcome.status == 200
            else (outcome.error_code or "remove_rejected")
        )
        return FormSubmitOutcome(
            ok=False,
            status=outcome.status,
            location=outcome.location,
            final_url=outcome.final_url,
            html=outcome.html,
            error_code=err_code,
            redirected=outcome.redirected,
        )
