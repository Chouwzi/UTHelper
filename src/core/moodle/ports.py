"""Pure DI ports and immutable DTOs for UTHelper's Moodle engine (ADR 0006 1:1 parity).

Strictly Python stdlib only — zero imports from ``config``, ``platform_utils``, ``gui``,
or ``core.ws_functions``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import threading
from typing import Any, Callable, Mapping, Protocol, Sequence, runtime_checkable


@dataclass(frozen=True, slots=True)
class PersistedSiteSession:
    """Immutable snapshot of one Moodle origin's web cookie session."""

    cookie_name: str = "MoodleSession"
    cookie_value: str = field(default="", repr=False)
    moodle_id_cookie: str = field(default="", repr=False)
    sesskey: str = field(default="", repr=False)
    user_id: int | None = None
    saved_at: float = 0.0
    secure: bool = True
    http_only: bool = True
    same_site: str = "Lax"


@dataclass(frozen=True, slots=True)
class FormSubmitOutcome:
    """Outcome of a non-redirecting Moodle web form POST."""

    ok: bool
    status: int
    location: str = ""
    final_url: str = ""
    html: str = ""
    error_code: str = ""
    redirected: bool = False

    @property
    def status_code(self) -> int:
        return self.status

    @property
    def body_html(self) -> str:
        return self.html

    @property
    def is_redirect_303(self) -> bool:
        return bool(self.status in (302, 303) and (self.redirected or bool(self.location)))


@dataclass(frozen=True, slots=True)
class UploadProgressEvent:
    """Chunked upload progress sample emitted during streaming multipart uploads."""

    file_index: int
    total_files: int
    sent_bytes: int
    total_bytes: int
    speed_bps: float = 0.0


@dataclass(frozen=True, slots=True)
class PublicSiteConfig:
    """Unauthenticated Moodle site capability snapshot from ``tool_mobile_get_public_config``."""

    origin: str
    enable_web_services: bool
    enable_mobile_web_service: bool = False
    maintenance_enabled: bool = False
    maintenance_message: str = ""
    site_name: str = ""
    lang: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class ClockPort(Protocol):
    """Monotonic and wall-clock time provider (mirrors ADR 0006 Rust ``Clock``)."""

    def now_epoch(self) -> float: ...

    def monotonic(self) -> float: ...


@runtime_checkable
class MoodleTransportPort(Protocol):
    """Low-level authenticated Moodle HTTP transport (mirrors ADR 0006 ``HttpTransport``)."""

    @property
    def moodle_site_origin(self) -> str: ...

    def open_session_url(self, url: str) -> tuple[str, str, bool]: ...

    def open_session_raw(
        self,
        url: str,
        *,
        method: str = "GET",
        body: bytes | None = None,
        content_type: str = "",
        accept: str = "*/*",
        max_bytes: int = 8 * 1024 * 1024,
        timeout: int = 20,
    ) -> tuple[int, str, str, bytes]: ...

    def call_ajax_api(self, function: str, **params: Any) -> dict[str, Any] | None: ...

    def call_ajax_batch(
        self,
        calls: Sequence[tuple[str, dict[str, Any]]],
        *,
        timeout: float = 20.0,
        allow_retry_on_session_expiry: bool = True,
    ) -> list[dict[str, Any]]: ...

    def post_session_form_no_redirect(
        self,
        url: str,
        form_data: Mapping[str, str] | Sequence[tuple[str, str]] | None = None,
        *,
        fields: Mapping[str, str] | Sequence[tuple[str, str]] | None = None,
        timeout: float = 30.0,
    ) -> FormSubmitOutcome: ...

    def post_session_multipart(
        self,
        url: str,
        fields: Sequence[tuple[str, str]],
        file_field: str,
        filename: str,
        *,
        source_path: Path | None = None,
        raw_bytes: bytes | None = None,
        file_bytes: bytes | None = None,
        content_type: str = "application/octet-stream",
        timeout: float = 120.0,
        on_progress: Callable[..., None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]: ...

    def download_session_file(
        self,
        url: str,
        *,
        max_bytes: int = 100 * 1024 * 1024,
        progress_callback: Callable[[int, int], None] | None = None,
    ) -> bytes | None: ...

    def download_session_file_to_path(
        self,
        url: str,
        dest_stream: Any,
        *,
        max_bytes: int = 100 * 1024 * 1024,
        progress_callback: Callable[[int, int], None] | None = None,
    ) -> bool: ...


@runtime_checkable
class SessionStorePort(Protocol):
    """Encrypted multi-site Moodle session persistence (mirrors ADR 0006 ``SecretStore``)."""

    def load_site_session(self, origin: str, username: str) -> PersistedSiteSession | None: ...

    def save_site_session(
        self, origin: str, username: str, session: PersistedSiteSession
    ) -> bool: ...

    def clear_site_session(self, origin: str, username: str) -> bool: ...

    def clear_all(self, username: str) -> bool: ...


@runtime_checkable
class WsCapabilityPort(Protocol):
    """Per-origin Web Services availability circuit breaker."""

    def is_ws_available(self, origin: str) -> bool: ...

    def record_ws_disabled(
        self, origin: str, reason: str, ttl_seconds: float | None = None
    ) -> None: ...

    def record_ws_enabled(self, origin: str) -> None: ...

    def should_probe_half_open(self, origin: str) -> bool: ...


@runtime_checkable
class SubmissionGatewayPort(Protocol):
    """Assignment submission read/draft/commit gateway independent of WS vs Web backend."""

    def load_snapshot(self, cmid: int) -> Any: ...

    def open_edit_context(self, cmid: int) -> Any: ...

    def list_draft_files(self, ctx: Any, filepath: str = "/") -> Any: ...

    def upload_draft_file(
        self,
        ctx: Any,
        file_item: Any,
        *,
        savepath: str = "/",
        overwrite: bool = False,
        on_progress: Callable[[UploadProgressEvent], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> Any: ...

    def delete_draft_files(self, ctx: Any, targets: Sequence[tuple[str, str]]) -> bool: ...

    def mkdir_draft(self, ctx: Any, filepath: str, dirname: str) -> bool: ...

    def update_draft_file(
        self,
        ctx: Any,
        *,
        filepath: str,
        filename: str,
        new_filename: str | None = None,
        new_filepath: str | None = None,
    ) -> bool: ...

    def save_submission(
        self, ctx: Any, *, accept_statement: bool = False
    ) -> FormSubmitOutcome: ...

    def load_confirm_context(self, cmid: int) -> Any: ...

    def confirm_submit(
        self, confirm_ctx: Any, *, accept_statement: bool = False
    ) -> FormSubmitOutcome: ...

    def remove_submission(self, cmid: int) -> FormSubmitOutcome: ...
