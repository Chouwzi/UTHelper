"""Pure DI Moodle transport, capability gating, and protocol primitives."""

from __future__ import annotations

from core.moodle.capability_gate import (
    AMBIGUOUS_DISABLED_TTL_SECONDS,
    DEFAULT_DISABLED_ORIGINS,
    DEFINITE_DISABLED_REASONS,
    DEFINITE_DISABLED_TTL_SECONDS,
    CapabilityState,
    SystemClock,
    WsCapabilityGate,
    normalize_origin,
)
from core.moodle.keepalive_handler import (
    IDEMPOTENT_READ_AJAX_METHODS,
    KeepAliveHTTPSHandler,
    is_idempotent_ajax_batch,
)
from core.moodle.ports import (
    ClockPort,
    FormSubmitOutcome,
    MoodleTransportPort,
    PersistedSiteSession,
    PublicSiteConfig,
    SessionStorePort,
    SubmissionGatewayPort,
    UploadProgressEvent,
    WsCapabilityPort,
)
from core.moodle.session_store import (
    MAX_SESSION_BLOB_UTF16LE_BYTES,
    MoodleSessionStore,
)

__all__ = [
    "AMBIGUOUS_DISABLED_TTL_SECONDS",
    "CapabilityState",
    "ClockPort",
    "DEFAULT_DISABLED_ORIGINS",
    "DEFINITE_DISABLED_REASONS",
    "DEFINITE_DISABLED_TTL_SECONDS",
    "FormSubmitOutcome",
    "IDEMPOTENT_READ_AJAX_METHODS",
    "KeepAliveHTTPSHandler",
    "MAX_SESSION_BLOB_UTF16LE_BYTES",
    "MoodleSessionStore",
    "MoodleTransportPort",
    "PersistedSiteSession",
    "PublicSiteConfig",
    "SessionStorePort",
    "SubmissionGatewayPort",
    "SystemClock",
    "UploadProgressEvent",
    "WsCapabilityGate",
    "WsCapabilityPort",
    "is_idempotent_ajax_batch",
    "normalize_origin",
]
