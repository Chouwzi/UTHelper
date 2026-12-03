from __future__ import annotations

import logging
import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sanitize_activities(activities: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    volatile = {
        "_deadline_dt",
        "_title_lower",
        "_course_lower",
        "_remaining_seconds",
        "_overdue",
        "urgency",
    }
    sanitized: List[Dict[str, Any]] = []
    for activity in activities:
        clean = {
            key: value for key, value in dict(activity).items() if key not in volatile
        }
        details = clean.get("details")
        if isinstance(details, dict) and "prefetched_snapshot" in details:
            clean["details"] = {
                k: v for k, v in details.items() if k != "prefetched_snapshot"
            }
        sanitized.append(clean)
    return sanitized


@dataclass(frozen=True)
class ActivitySnapshot:
    """A persisted activity snapshot with separate local/server timestamps."""

    activities: List[Dict[str, Any]] = field(default_factory=list)
    generation: int = 0
    updated_at: Optional[str] = None
    last_successful_sync_at: Optional[str] = None
    last_attempt_at: Optional[str] = None
    last_error: Optional[str] = None
    activity_catalog_version: int = 0
    requires_server_refresh: bool = False


class DataCache:
    """Versioned offline activity repository backed by atomic JSON writes."""

    SCHEMA_VERSION = 2
    # v3 persists assignment/quiz instance IDs used by the one-call status path.
    ACTIVITY_CATALOG_VERSION = 3

    def __init__(
        self,
        cache_dir: Optional[Path] = None,
        namespace: Optional[str] = None,
        allow_legacy_migration: bool = True,
    ):
        if cache_dir is None:
            from config import _USER_DATA_DIR

            cache_dir = _USER_DATA_DIR
        self._legacy_cache_path = cache_dir / "activities_cache.json"
        norm_ns = namespace.strip().lower() if isinstance(namespace, str) and namespace.strip() else ""
        self._is_logged_out = norm_ns == "__logged_out__" or (
            not norm_ns and not allow_legacy_migration
        )
        self._allow_legacy_migration = bool(allow_legacy_migration) and not self._is_logged_out
        if norm_ns:
            digest = hashlib.sha256(norm_ns.encode("utf-8")).hexdigest()[:12]
            self._cache_path = cache_dir / f"activities_cache_{digest}.json"
        elif not allow_legacy_migration:
            digest = hashlib.sha256(b"__logged_out__").hexdigest()[:12]
            self._cache_path = cache_dir / f"activities_cache_{digest}.json"
        else:
            self._cache_path = self._legacy_cache_path
        self._last_saved_at: Optional[str] = None

    @property
    def last_saved_at(self) -> Optional[str]:
        """ISO timestamp committed by the most recent successful ``save_server_snapshot``."""
        return self._last_saved_at

    def _read_payload(self) -> dict:
        from core.safe_file_io import SafeFileIO

        return SafeFileIO.read_json_safe(self._cache_path, dict)

    @classmethod
    def _snapshot_from_payload(cls, payload: dict) -> ActivitySnapshot:
        if not isinstance(payload, dict):
            return ActivitySnapshot()
        activities = payload.get("activities", [])
        if not isinstance(activities, list):
            activities = []
        version = int(payload.get("version", 1) or 1)
        catalog_version = int(payload.get("activity_catalog_version", 0) or 0)
        requires_server_refresh = catalog_version < cls.ACTIVITY_CATALOG_VERSION
        saved_at = payload.get("saved_at")
        if version < 2:
            # A v1 save only happened after a full fetch or a local mutation.
            # Treat it as the best available server cursor once, then v2 keeps
            # local updates from moving this timestamp again.
            return ActivitySnapshot(
                activities=activities,
                generation=0,
                updated_at=saved_at,
                last_successful_sync_at=saved_at,
                activity_catalog_version=catalog_version,
                requires_server_refresh=requires_server_refresh,
            )
        return ActivitySnapshot(
            activities=activities,
            generation=int(payload.get("generation", 0) or 0),
            updated_at=payload.get("updated_at") or saved_at,
            last_successful_sync_at=payload.get("last_successful_sync_at"),
            last_attempt_at=payload.get("last_attempt_at"),
            last_error=payload.get("last_error"),
            activity_catalog_version=catalog_version,
            requires_server_refresh=requires_server_refresh,
        )

    def load_snapshot(self) -> ActivitySnapshot:
        if self._is_logged_out:
            return ActivitySnapshot()
        # One-time compatibility migration into the current account namespace.
        if (
            self._allow_legacy_migration
            and not self._cache_path.exists()
            and self._cache_path != self._legacy_cache_path
        ):
            if self._legacy_cache_path.exists():
                from core.safe_file_io import SafeFileIO

                payload = SafeFileIO.read_json_safe(self._legacy_cache_path, dict)
                if payload and SafeFileIO.write_json_atomic(self._cache_path, payload):
                    try:
                        self._legacy_cache_path.unlink()
                    except OSError:
                        logger.warning("Không thể xóa cache legacy sau migration")
        if not self._cache_path.exists():
            return ActivitySnapshot()
        try:
            snapshot = self._snapshot_from_payload(self._read_payload())
            logger.info(
                "Đã tải cache %d activities (server sync lúc %s)",
                len(snapshot.activities),
                snapshot.last_successful_sync_at,
            )
            return snapshot
        except Exception as exc:
            logger.warning("Không thể đọc data cache: %s", exc)
            return ActivitySnapshot()

    def _write(
        self,
        activities: List[Dict[str, Any]],
        *,
        server_sync: bool,
    ) -> tuple[bool, Optional[str]]:
        if self._is_logged_out:
            return False, None
        from core.safe_file_io import SafeFileIO

        now = _utc_now_iso()
        persisted_activities = _sanitize_activities(activities)

        def build_payload() -> dict:
            current = self._snapshot_from_payload(self._read_payload())
            return {
                "version": self.SCHEMA_VERSION,
                "activity_catalog_version": (
                    self.ACTIVITY_CATALOG_VERSION
                    if server_sync
                    else current.activity_catalog_version
                ),
                "generation": current.generation + 1,
                "updated_at": now,
                "last_successful_sync_at": (
                    now if server_sync else current.last_successful_sync_at
                ),
                "last_attempt_at": now if server_sync else current.last_attempt_at,
                "last_error": None if server_sync else current.last_error,
                "count": len(persisted_activities),
                "activities": persisted_activities,
            }

        try:
            written = bool(SafeFileIO.write_json_atomic(self._cache_path, build_payload))
            if written:
                if server_sync:
                    self._last_saved_at = now
                logger.debug("Lưu cache %d activities", len(activities))
                return True, now
            return False, None
        except Exception as exc:
            logger.warning("Không thể lưu data cache: %s", exc)
            return False, None

    def save_server_snapshot(
        self,
        activities: List[Dict[str, Any]],
        *,
        return_saved_at: bool = False,
    ) -> bool | Optional[str]:
        """Commit an authoritative successful Moodle fetch.

        When ``return_saved_at=True``, returns the committed ISO timestamp string
        directly on success (or ``None`` on failure) so callers avoid a second
        JSON disk read just to extract ``last_successful_sync_at``.
        """
        ok, saved_at = self._write(activities, server_sync=True)
        if return_saved_at:
            return saved_at if ok else None
        return ok

    def save_local_activities(self, activities: List[Dict[str, Any]]) -> bool:
        """Persist a local mutation without making the server cursor fresher."""
        ok, _ = self._write(activities, server_sync=False)
        return ok

    def record_failed_attempt(self, error: str) -> bool:
        """Record diagnostics while preserving the last good activity snapshot."""
        if self._is_logged_out:
            return False
        from core.safe_file_io import SafeFileIO

        now = _utc_now_iso()

        def build_payload() -> dict:
            current = self._snapshot_from_payload(self._read_payload())
            return {
                "version": self.SCHEMA_VERSION,
                "activity_catalog_version": current.activity_catalog_version,
                "generation": current.generation,
                "updated_at": current.updated_at,
                "last_successful_sync_at": current.last_successful_sync_at,
                "last_attempt_at": now,
                "last_error": str(error),
                "count": len(current.activities),
                "activities": current.activities,
            }

        return bool(SafeFileIO.write_json_atomic(self._cache_path, build_payload))

    def save(self, activities: List[Dict[str, Any]]) -> None:
        """Backward-compatible alias for an authoritative server snapshot."""
        self.save_server_snapshot(activities)

    def load(self) -> tuple[List[Dict[str, Any]], Optional[str]]:
        """Backward-compatible tuple API used by existing views/tests."""
        snapshot = self.load_snapshot()
        return snapshot.activities, snapshot.last_successful_sync_at

    def clear(self) -> None:
        from core.safe_file_io import SafeFileIO, get_memory_lock

        mem_lock = get_memory_lock(self._cache_path)
        lock = SafeFileIO.get_file_lock(self._cache_path)
        try:
            with mem_lock:
                with lock.acquire(timeout=2):
                    if self._cache_path.exists():
                        self._cache_path.unlink()
        except Exception:
            logger.debug("Ignored exception while clearing data cache", exc_info=True)
