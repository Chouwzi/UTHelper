"""Per-origin Web Services circuit breaker and zero-auth Moodle public config probe."""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import math
import os
from pathlib import Path
import threading
import time
from typing import Any, Callable, Iterable, Literal
import urllib.parse

from core.moodle.ports import ClockPort, PublicSiteConfig

logger = logging.getLogger(__name__)

CapabilityState = Literal["CLOSED", "OPEN_DISABLED", "HALF_OPEN"]

DEFINITE_DISABLED_TTL_SECONDS: float = 21600.0  # 6 hours
AMBIGUOUS_DISABLED_TTL_SECONDS: float = 900.0  # 15 minutes

DEFINITE_DISABLED_REASONS: frozenset[str] = frozenset(
    {
        "enablewsdescription",
        "servicenotavailable",
        "webservicedisabled",
        "webservice_path_403",
    }
)

DEFAULT_DISABLED_ORIGINS: frozenset[str] = frozenset({"https://thnn.ut.edu.vn"})

_STATE_SCHEMA_VERSION = 1


def normalize_origin(origin: str) -> str:
    """Normalize a URL or origin into ``scheme://host[:port]`` lowercase, or ``''`` if invalid."""
    raw = str(origin or "").strip()
    if not raw or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        return ""
    try:
        parsed = urllib.parse.urlsplit(raw)
        port = parsed.port
    except ValueError:
        return ""
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    if parsed.username is not None or parsed.password is not None:
        return ""
    host = (parsed.hostname or "").lower()
    if not host:
        return ""
    host_display = f"[{host}]" if ":" in host else host
    default_port = 443 if scheme == "https" else 80
    if port is not None and port != default_port:
        return f"{scheme}://{host_display}:{port}"
    return f"{scheme}://{host_display}"


class SystemClock:
    """Default wall-clock and monotonic time provider."""

    def now_epoch(self) -> float:
        return time.time()

    def monotonic(self) -> float:
        return time.monotonic()


@dataclass(slots=True)
class _OriginEntry:
    state: Literal["CLOSED", "OPEN_DISABLED"]
    reason: str = ""
    updated_at: float = 0.0
    retry_after_epoch: float = 0.0


@dataclass(slots=True)
class _InflightProbe:
    event: threading.Event
    result: PublicSiteConfig | None = None


def _coerce_bool_flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(int(value))
    text = str(value or "").strip().lower()
    if text in {"1", "true", "yes"}:
        return True
    if text in {"0", "false", "no", ""}:
        return False
    return bool(text)


class WsCapabilityGate:
    """Thread-safe per-origin circuit breaker with atomic non-secret JSON persistence.

    Tracks whether Moodle Web Services are available on each trusted origin and uses
    SingleFlight ``tool_mobile_get_public_config`` probes over ``/lib/ajax/service-nologin.php``
    (zero credentials, zero cookies, zero PHP session lock) when a disabled TTL expires.
    """

    def __init__(
        self,
        state_path: Path | None = None,
        clock: ClockPort | None = None,
        *,
        default_disabled_origins: Iterable[str] = DEFAULT_DISABLED_ORIGINS,
    ) -> None:
        self._state_path = Path(state_path) if state_path is not None else None
        self._clock: ClockPort = clock if clock is not None else SystemClock()
        self._default_disabled_origins = frozenset(
            norm for raw in default_disabled_origins if (norm := normalize_origin(raw))
        )
        self._lock = threading.RLock()
        self._entries: dict[str, _OriginEntry] = {}
        self._inflight_probes: dict[str, _InflightProbe] = {}
        self._init_epoch = float(self._clock.now_epoch())
        self._load_state()

    def _default_entry_for(self, norm_origin: str) -> _OriginEntry | None:
        if norm_origin in self._default_disabled_origins:
            return _OriginEntry(
                state="OPEN_DISABLED",
                reason="default_disabled",
                updated_at=self._init_epoch,
                retry_after_epoch=self._init_epoch + DEFINITE_DISABLED_TTL_SECONDS,
            )
        return None

    def _load_state(self) -> None:
        if self._state_path is None or not self._state_path.exists():
            return
        try:
            raw_text = self._state_path.read_text(encoding="utf-8")
            payload = json.loads(raw_text)
        except (OSError, ValueError, TypeError):
            return
        if not isinstance(payload, dict):
            return
        raw_entries = payload.get("entries")
        if not isinstance(raw_entries, dict):
            return
        loaded: dict[str, _OriginEntry] = {}
        for raw_origin, item in raw_entries.items():
            norm = normalize_origin(str(raw_origin))
            if not norm or not isinstance(item, dict):
                continue
            raw_state = str(item.get("state") or "").upper()
            if raw_state not in {"CLOSED", "OPEN_DISABLED"}:
                continue
            raw_updated = item.get("updated_at")
            raw_retry = item.get("retry_after_epoch")
            if isinstance(raw_updated, bool) or isinstance(raw_retry, bool):
                continue
            try:
                updated_at = float(raw_updated or 0.0)
                retry_after = float(raw_retry or 0.0)
            except (TypeError, ValueError):
                continue
            if not (math.isfinite(updated_at) and math.isfinite(retry_after)):
                continue
            loaded[norm] = _OriginEntry(
                state="CLOSED" if raw_state == "CLOSED" else "OPEN_DISABLED",
                reason=str(item.get("reason") or "")[:64],
                updated_at=updated_at,
                retry_after_epoch=retry_after,
            )
        with self._lock:
            self._entries.update(loaded)

    def _persist_state_locked(self) -> None:
        if self._state_path is None:
            return
        payload = {
            "version": _STATE_SCHEMA_VERSION,
            "entries": {
                origin: {
                    "state": entry.state,
                    "reason": entry.reason,
                    "updated_at": entry.updated_at,
                    "retry_after_epoch": entry.retry_after_epoch,
                }
                for origin, entry in sorted(self._entries.items())
            },
        }
        serialized = json.dumps(
            payload, ensure_ascii=True, separators=(",", ":"), allow_nan=False
        )
        tmp_path = self._state_path.with_name(
            f".{self._state_path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
        )
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path.write_text(serialized, encoding="utf-8")
            os.replace(tmp_path, self._state_path)
        except OSError as exc:
            logger.debug("Could not persist ws capability gate state: %s", exc)
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass

    def get_state(self, origin: str) -> CapabilityState:
        """Return ``CLOSED``, ``OPEN_DISABLED``, or ``HALF_OPEN`` for ``origin``."""
        norm = normalize_origin(origin)
        if not norm:
            return "OPEN_DISABLED"
        now = float(self._clock.now_epoch())
        with self._lock:
            entry = self._entries.get(norm)
            if entry is None:
                entry = self._default_entry_for(norm)
            if entry is None or entry.state == "CLOSED":
                return "CLOSED"
            if now < entry.retry_after_epoch:
                return "OPEN_DISABLED"
            return "HALF_OPEN"

    def is_ws_available(self, origin: str) -> bool:
        """O(1) RAM check: True only when origin circuit breaker is ``CLOSED``."""
        return self.get_state(origin) == "CLOSED"

    def record_ws_disabled(
        self,
        origin: str,
        reason: str,
        ttl_seconds: float | None = None,
    ) -> None:
        """Trip origin to ``OPEN_DISABLED`` for the specified (or reason-derived) TTL."""
        norm = normalize_origin(origin)
        if not norm:
            return
        clean_reason = str(reason or "").strip().lower()[:64]
        if ttl_seconds is None:
            effective_ttl = (
                DEFINITE_DISABLED_TTL_SECONDS
                if clean_reason in DEFINITE_DISABLED_REASONS
                else AMBIGUOUS_DISABLED_TTL_SECONDS
            )
        else:
            numeric_ttl = float(ttl_seconds)
            effective_ttl = (
                max(1.0, numeric_ttl)
                if math.isfinite(numeric_ttl)
                else AMBIGUOUS_DISABLED_TTL_SECONDS
            )
        now = float(self._clock.now_epoch())
        with self._lock:
            self._entries[norm] = _OriginEntry(
                state="OPEN_DISABLED",
                reason=clean_reason,
                updated_at=now,
                retry_after_epoch=now + effective_ttl,
            )
            self._persist_state_locked()

    def record_ws_enabled(self, origin: str) -> None:
        """Reset origin to ``CLOSED`` after confirming Moodle Web Services are enabled."""
        norm = normalize_origin(origin)
        if not norm:
            return
        now = float(self._clock.now_epoch())
        with self._lock:
            self._entries[norm] = _OriginEntry(
                state="CLOSED",
                reason="",
                updated_at=now,
                retry_after_epoch=0.0,
            )
            self._persist_state_locked()

    def should_probe_half_open(self, origin: str) -> bool:
        """True if origin TTL expired (``HALF_OPEN``) and no probe is currently in flight."""
        norm = normalize_origin(origin)
        if not norm:
            return False
        with self._lock:
            if norm in self._inflight_probes:
                return False
            return self.get_state(norm) == "HALF_OPEN"

    def probe_public_config(
        self,
        origin: str,
        post_nologin: Callable[[str, list[dict[str, Any]]], list[dict[str, Any]] | None],
    ) -> PublicSiteConfig | None:
        """SingleFlight zero-auth ``tool_mobile_get_public_config`` probe on ``service-nologin.php``."""
        norm = normalize_origin(origin)
        if not norm:
            return None

        owned_probe: _InflightProbe | None = None
        existing_probe: _InflightProbe | None = None
        with self._lock:
            existing_probe = self._inflight_probes.get(norm)
            if existing_probe is None:
                owned_probe = _InflightProbe(event=threading.Event())
                self._inflight_probes[norm] = owned_probe

        if existing_probe is not None:
            existing_probe.event.wait()
            return existing_probe.result

        assert owned_probe is not None
        url = f"{norm}/lib/ajax/service-nologin.php?info=tool_mobile_get_public_config"
        payload = [
            {
                "index": 0,
                "methodname": "tool_mobile_get_public_config",
                "args": {},
            }
        ]
        parsed_config: PublicSiteConfig | None = None
        try:
            response = post_nologin(url, payload)
            if isinstance(response, list) and response and isinstance(response[0], dict):
                first = response[0]
                data = first.get("data")
                if not first.get("error") and isinstance(data, dict):
                    enable_ws = _coerce_bool_flag(data.get("enablewebservices"))
                    enable_mobile = _coerce_bool_flag(data.get("enablemobilewebservice"))
                    maint_enabled = _coerce_bool_flag(data.get("maintenanceenabled"))
                    parsed_config = PublicSiteConfig(
                        origin=norm,
                        enable_web_services=enable_ws,
                        enable_mobile_web_service=enable_mobile,
                        maintenance_enabled=maint_enabled,
                        maintenance_message=str(data.get("maintenancemessage") or ""),
                        site_name=str(data.get("sitename") or ""),
                        lang=str(data.get("lang") or ""),
                        raw=dict(data),
                    )
                    if enable_ws:
                        self.record_ws_enabled(norm)
                    else:
                        self.record_ws_disabled(
                            norm,
                            "enablewsdescription",
                            ttl_seconds=DEFINITE_DISABLED_TTL_SECONDS,
                        )
        except Exception as exc:
            logger.debug("Public config probe failed for %s (%s)", norm, type(exc).__name__)
        finally:
            if parsed_config is None and self.get_state(norm) == "HALF_OPEN":
                self.record_ws_disabled(
                    norm,
                    "probe_failed",
                    ttl_seconds=AMBIGUOUS_DISABLED_TTL_SECONDS,
                )
            with self._lock:
                owned_probe.result = parsed_config
                if self._inflight_probes.get(norm) is owned_probe:
                    self._inflight_probes.pop(norm, None)
                owned_probe.event.set()
        return parsed_config
