"""Cross-surface activity status synchronization bus gated by account_epoch & cache.generation."""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
import logging
import math
import time
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, urlsplit

from core.activity_status import (
    COMPLETED_SUBMISSION_STATUSES,
    normalize_submission_status,
)

logger = logging.getLogger(__name__)

_NON_PERSISTED_DETAIL_KEYS = frozenset(
    {
        "description_html",
        "description_markdown",
        "prefetched_snapshot",
    }
)
_GRADE_DETAIL_KEYS = ("grade", "quiz_grade", "grade_formatted")


def _is_json_safe(value: Any, *, _depth: int = 0) -> bool:
    if _depth > 8:
        return False
    if value is None or isinstance(value, (bool, int, str)):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, (list, tuple)):
        return all(_is_json_safe(item, _depth=_depth + 1) for item in value)
    if isinstance(value, dict):
        return all(
            isinstance(k, str) and _is_json_safe(v, _depth=_depth + 1)
            for k, v in value.items()
        )
    return False


def _sanitize_details_patch(details_patch: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(details_patch, dict) or not details_patch:
        return {}
    cleaned: dict[str, Any] = {}
    for key, val in details_patch.items():
        if not isinstance(key, str) or key in _NON_PERSISTED_DETAIL_KEYS:
            continue
        if _is_json_safe(val):
            cleaned[key] = val
    return cleaned


@dataclass(frozen=True)
class ActivityChangeEvent:
    """Canonical activity status mutation propagated across UTHelper surfaces."""

    site_identity: str
    cmid: int
    course_id: int | None
    url: str
    status: str
    details_patch: dict[str, Any] | None
    account_epoch: int


def _infer_site_identity(site_identity: str, url: str) -> str:
    cleaned = str(site_identity or "").strip().lower()
    if cleaned in {"courses", "thnn"}:
        return cleaned
    host = (urlsplit(str(url or "")).hostname or "").casefold()
    if host == "thnn.ut.edu.vn" or host.endswith(".thnn.ut.edu.vn"):
        return "thnn"
    return "courses"


def _infer_cmid(cmid: int, url: str) -> int:
    if isinstance(cmid, int) and not isinstance(cmid, bool) and cmid > 0:
        return cmid
    if not url:
        return 0
    try:
        qs = parse_qs(urlsplit(url).query)
        raw = qs.get("id", [""])[0]
        parsed = int(raw)
        return parsed if parsed > 0 else 0
    except (TypeError, ValueError, IndexError):
        return 0


def _coerce_positive_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


class ActivityStateBus:
    """Fan-out coordinator keeping Dashboard, Calendar, Courses, Grades, and alarms in sync.

    Every publish is strictly gated by ``account_epoch`` (and ``cache.generation``
    when mutating ``CourseCacheStore``) per Red-Team #13 so account switches or
    logouts never leak stale status mutations across accounts.
    """

    def __init__(
        self,
        *,
        get_account_epoch: Callable[[], int],
        get_all_data: Optional[Callable[[], list[dict[str, Any]]]] = None,
        set_all_data: Optional[Callable[[list[dict[str, Any]]], None]] = None,
        data_lock: Any = None,
        pending_updates: Optional[dict[str, tuple[float, str]]] = None,
        get_pending_updates: Optional[Callable[[], Optional[dict[str, tuple[float, str]]]]] = None,
        invalidate_detail_cache: Optional[Callable[[str], Any]] = None,
        seed_detail_cache: Optional[Callable[[str, dict[str, Any]], Any]] = None,
        persist_local_activities: Optional[Callable[[list[dict[str, Any]]], Any]] = None,
        on_dashboard_updated: Optional[
            Callable[[list[dict[str, Any]], list[str]], Any]
        ] = None,
        calendar_view: Any = None,
        get_calendar_view: Optional[Callable[[], Any]] = None,
        on_calendar_dirty: Optional[Callable[[], Any]] = None,
        course_catalog_service: Any = None,
        get_course_catalog_service: Optional[Callable[[], Any]] = None,
        courses_view: Any = None,
        get_courses_view: Optional[Callable[[], Any]] = None,
        on_grades_invalidated: Optional[Callable[[str, int], Any]] = None,
        schedule_async: Optional[Callable[..., Any]] = None,
        now_fn: Callable[[], float] = time.time,
    ) -> None:
        self._get_account_epoch = get_account_epoch
        self._get_all_data = get_all_data
        self._set_all_data = set_all_data
        self._data_lock = data_lock
        self._pending_updates = pending_updates
        self._get_pending_updates = get_pending_updates
        self._invalidate_detail_cache = invalidate_detail_cache
        self._seed_detail_cache = seed_detail_cache
        self._persist_local_activities = persist_local_activities
        self._on_dashboard_updated = on_dashboard_updated
        self._calendar_view = calendar_view
        self._get_calendar_view = get_calendar_view
        self._on_calendar_dirty = on_calendar_dirty
        self._course_catalog_service = course_catalog_service
        self._get_course_catalog_service = get_course_catalog_service
        self._courses_view = courses_view
        self._get_courses_view = get_courses_view
        self._on_grades_invalidated = on_grades_invalidated
        self._schedule_async = schedule_async
        self._now_fn = now_fn

    def _is_epoch_current(self, account_epoch: int) -> bool:
        try:
            return int(account_epoch) == int(self._get_account_epoch())
        except Exception:
            return False

    def _resolve_pending_updates(self) -> Optional[dict[str, tuple[float, str]]]:
        if callable(self._get_pending_updates):
            return self._get_pending_updates()
        return self._pending_updates

    def _resolve_calendar_view(self) -> Any:
        if callable(self._get_calendar_view):
            return self._get_calendar_view()
        return self._calendar_view

    def _resolve_catalog_service(self) -> Any:
        if callable(self._get_course_catalog_service):
            return self._get_course_catalog_service()
        return self._course_catalog_service

    def _resolve_courses_view(self) -> Any:
        if callable(self._get_courses_view):
            return self._get_courses_view()
        return self._courses_view

    def _dispatch_background(self, coro_fn: Callable[..., Any], *args: Any) -> bool:
        scheduler = self._schedule_async
        if callable(scheduler):
            try:
                res = scheduler(coro_fn, *args)
                if res is not None and res is not False:
                    return True
            except Exception:
                logger.debug("ActivityStateBus async schedule skipped", exc_info=True)
        return False

    def publish_activity_changed(
        self,
        *,
        site_identity: str,
        cmid: int,
        course_id: int | None,
        url: str,
        status: str,
        details_patch: dict[str, Any] | None,
        account_epoch: int,
        invalidate_detail: bool = True,
        record_pending: bool = True,
    ) -> bool:
        """Broadcast an activity status mutation to every subscribed UI & cache surface.

        Returns ``False`` when rejected by the ``account_epoch`` gate.
        When ``invalidate_detail=False`` and ``record_pending=False`` (read-only
        detail discovery), avoids evicting freshly fetched detail cache and avoids
        write/invalidation storms when status and grade did not actually change.
        """
        if not self._is_epoch_current(account_epoch):
            logger.info(
                "ActivityStateBus discarding stale mutation for %s (epoch %s)",
                url,
                account_epoch,
            )
            return False

        canonical = normalize_submission_status(status)
        clean_url = str(url or "").strip()
        resolved_site = _infer_site_identity(site_identity, clean_url)
        resolved_cmid = _infer_cmid(cmid, clean_url)
        resolved_course_id = _coerce_positive_int(course_id)
        sanitized_patch = _sanitize_details_patch(details_patch)

        # 1. Invalidate detail cache on mutations, even for undated items absent from all_data.
        if invalidate_detail and clean_url and callable(self._invalidate_detail_cache):
            try:
                self._invalidate_detail_cache(clean_url)
            except Exception:
                logger.debug("ActivityStateBus detail cache invalidate failed", exc_info=True)

        if (
            clean_url
            and sanitized_patch
            and callable(self._seed_detail_cache)
        ):
            try:
                self._seed_detail_cache(clean_url, dict(sanitized_patch))
            except Exception:
                logger.debug("ActivityStateBus detail cache seed failed", exc_info=True)

        # 2. Dashboard: patch all_data for ALL canonical statuses, record _pending_updates.
        updated = False
        status_changed = False
        grade_changed = False
        matched_in_all_data = False
        changed_ids: list[str] = []
        data_copy: list[dict[str, Any]] = []
        lock_ctx = self._data_lock if self._data_lock is not None else contextlib.nullcontext()
        with lock_ctx:
            if not self._is_epoch_current(account_epoch):
                return False

            current_items = (
                self._get_all_data() if callable(self._get_all_data) else None
            )
            if isinstance(current_items, list):
                new_data: list[dict[str, Any]] = []
                for item in current_items:
                    item_url = str(item.get("url") or "").strip()
                    item_cmid = _infer_cmid(
                        _coerce_positive_int(item.get("cmid")) or 0, item_url
                    )
                    item_site = _infer_site_identity(
                        str(item.get("site_identity") or ""), item_url
                    )
                    matches = bool(clean_url and item_url == clean_url) or (
                        resolved_cmid > 0
                        and item_cmid == resolved_cmid
                        and item_site == resolved_site
                    )
                    if matches:
                        matched_in_all_data = True
                        if resolved_course_id is None:
                            resolved_course_id = _coerce_positive_int(item.get("course_id"))
                        if resolved_cmid <= 0 and item_cmid > 0:
                            resolved_cmid = item_cmid
                        cur_norm = normalize_submission_status(
                            item.get("submission_status")
                        )
                        existing_details = (
                            item.get("details")
                            if isinstance(item.get("details"), dict)
                            else {}
                        )
                        item_status_changed = cur_norm != canonical
                        item_grade_changed = any(
                            sanitized_patch.get(k) not in (None, "", "-")
                            and existing_details.get(k) != sanitized_patch.get(k)
                            for k in _GRADE_DETAIL_KEYS
                            if k in sanitized_patch
                        )
                        patch_changes_details = any(
                            existing_details.get(k) != v
                            for k, v in sanitized_patch.items()
                        )
                        should_update_item = (
                            item_status_changed
                            or item_grade_changed
                            or (record_pending and patch_changes_details)
                        )
                        if should_update_item:
                            new_item = dict(item)
                            new_item["submission_status"] = canonical
                            merged_details = dict(existing_details)
                            for key, val in sanitized_patch.items():
                                merged_details[key] = val
                            status_data = dict(merged_details.get("status_data") or {})
                            status_data["Trạng thái nộp bài"] = canonical
                            merged_details["status_data"] = status_data
                            if new_item.get("type") == "quiz":
                                merged_details["quiz_attempt_status"] = canonical
                            new_item["details"] = merged_details
                            new_data.append(new_item)
                            if item.get("id"):
                                changed_ids.append(str(item["id"]))
                            updated = True
                            if item_status_changed:
                                status_changed = True
                            if item_grade_changed:
                                grade_changed = True
                        else:
                            new_data.append(item)
                    else:
                        new_data.append(item)
                if updated and callable(self._set_all_data):
                    self._set_all_data(new_data)
                data_copy = list(new_data if updated else current_items)

            pending = self._resolve_pending_updates()
            if clean_url and isinstance(pending, dict) and (record_pending or status_changed):
                pending[clean_url] = (float(self._now_fn()), canonical)

        is_real_mutation = bool(record_pending or status_changed or grade_changed)

        if updated:
            if callable(self._persist_local_activities):
                persist_fn = self._persist_local_activities

                async def _persist_async(
                    fn: Callable[[list[dict[str, Any]]], Any] = persist_fn,
                    payload: list[dict[str, Any]] = data_copy,
                    epoch: int = account_epoch,
                ) -> None:
                    if not self._is_epoch_current(epoch):
                        return
                    try:
                        await asyncio.to_thread(fn, payload)
                    except Exception:
                        logger.debug(
                            "ActivityStateBus async local persist failed", exc_info=True
                        )

                if not self._dispatch_background(_persist_async):
                    try:
                        persist_fn(data_copy)
                    except Exception:
                        logger.debug(
                            "ActivityStateBus sync local persist failed", exc_info=True
                        )

            if callable(self._on_dashboard_updated) and self._is_epoch_current(
                account_epoch
            ):
                try:
                    self._on_dashboard_updated(data_copy, changed_ids)
                except Exception:
                    logger.debug(
                        "ActivityStateBus dashboard callback failed", exc_info=True
                    )

        # 3. Calendar: patch in place when visible, else mark dirty for 0ms next open.
        if is_real_mutation:
            cal_view = self._resolve_calendar_view()
            if cal_view is not None and clean_url:
                if getattr(cal_view, "visible", False):
                    patch_fn = getattr(cal_view, "patch_activity_status", None)
                    if callable(patch_fn):
                        try:
                            patch_fn(clean_url, canonical)
                        except Exception:
                            logger.debug(
                                "ActivityStateBus calendar patch failed", exc_info=True
                            )
                elif callable(self._on_calendar_dirty):
                    try:
                        self._on_calendar_dirty()
                    except Exception:
                        logger.debug(
                            "ActivityStateBus calendar dirty mark failed", exc_info=True
                        )
            elif callable(self._on_calendar_dirty) and updated:
                try:
                    self._on_calendar_dirty()
                except Exception:
                    logger.debug(
                        "ActivityStateBus calendar dirty mark failed", exc_info=True
                    )

        # 4. Courses: patch CourseCacheStore completion + recompute progress + patch live UI.
        should_patch_courses = bool(record_pending or status_changed)
        catalog_svc = self._resolve_catalog_service()
        courses_view = self._resolve_courses_view()
        completed = canonical in COMPLETED_SUBMISSION_STATUSES
        if (
            should_patch_courses
            and catalog_svc is not None
            and resolved_course_id is not None
            and resolved_cmid > 0
        ):
            patch_local_fn = getattr(catalog_svc, "patch_module_completion_local", None)
            if callable(patch_local_fn):
                cache_obj = getattr(catalog_svc, "_cache", None)
                gen = int(
                    getattr(
                        catalog_svc,
                        "cache_generation",
                        getattr(cache_obj, "generation", 0),
                    )
                    or 0
                )

                def _apply_courses_ui() -> None:
                    if not self._is_epoch_current(account_epoch):
                        return
                    cv = self._resolve_courses_view()
                    apply_fn = getattr(cv, "apply_local_module_completion", None)
                    if callable(apply_fn):
                        try:
                            apply_fn(
                                resolved_site,
                                resolved_course_id,
                                resolved_cmid,
                                completed,
                            )
                        except Exception:
                            logger.debug(
                                "ActivityStateBus Courses UI patch failed", exc_info=True
                            )

                async def _patch_courses_async(
                    fn: Any = patch_local_fn,
                    src: str = resolved_site,
                    cid: int = resolved_course_id,
                    mod_id: int = resolved_cmid,
                    done: bool = completed,
                    expected_gen: int = gen,
                    epoch: int = account_epoch,
                ) -> None:
                    if not self._is_epoch_current(epoch):
                        return
                    try:
                        patched = await asyncio.to_thread(
                            fn, src, cid, mod_id, done, generation=expected_gen
                        )
                    except Exception:
                        logger.debug(
                            "ActivityStateBus async Courses patch failed", exc_info=True
                        )
                        return
                    if patched and self._is_epoch_current(epoch):
                        _apply_courses_ui()

                if not self._dispatch_background(_patch_courses_async):
                    try:
                        patched = patch_local_fn(
                            resolved_site,
                            resolved_course_id,
                            resolved_cmid,
                            completed,
                            generation=gen,
                        )
                        if patched:
                            _apply_courses_ui()
                    except Exception:
                        logger.debug(
                            "ActivityStateBus sync Courses patch failed", exc_info=True
                        )
        elif (
            should_patch_courses
            and courses_view is not None
            and resolved_course_id is not None
            and resolved_cmid > 0
        ):
            apply_fn = getattr(courses_view, "apply_local_module_completion", None)
            if callable(apply_fn):
                try:
                    apply_fn(resolved_site, resolved_course_id, resolved_cmid, completed)
                except Exception:
                    logger.debug("ActivityStateBus Courses UI patch failed", exc_info=True)

        # 5. Grades: invalidate cached grade freshness ONLY on transition to graded
        #    or newly discovered/mutated grade value — never on unchanged read-only open.
        patch_has_grade = any(
            sanitized_patch.get(k) not in (None, "", "-")
            for k in _GRADE_DETAIL_KEYS
        )
        should_invalidate_grades = bool(
            (canonical == "graded" and (status_changed or (record_pending and not matched_in_all_data)))
            or grade_changed
            or (record_pending and not matched_in_all_data and patch_has_grade)
        )
        if should_invalidate_grades and resolved_course_id is not None:
            def _notify_grades_invalidated(
                src: str = resolved_site,
                cid: int = resolved_course_id,
                epoch: int = account_epoch,
            ) -> None:
                if callable(self._on_grades_invalidated) and self._is_epoch_current(epoch):
                    try:
                        self._on_grades_invalidated(src, cid)
                    except Exception:
                        logger.debug(
                            "ActivityStateBus grade invalidation callback failed",
                            exc_info=True,
                        )

            inv_grades = (
                getattr(catalog_svc, "invalidate_course_grades", None)
                if catalog_svc is not None
                else None
            )
            if callable(inv_grades):
                cache_obj = getattr(catalog_svc, "_cache", None)
                gen = int(
                    getattr(
                        catalog_svc,
                        "cache_generation",
                        getattr(cache_obj, "generation", 0),
                    )
                    or 0
                )

                async def _inv_grades_async(
                    fn: Any = inv_grades,
                    src: str = resolved_site,
                    cid: int = resolved_course_id,
                    expected_gen: int = gen,
                    epoch: int = account_epoch,
                ) -> None:
                    if not self._is_epoch_current(epoch):
                        return
                    try:
                        await asyncio.to_thread(fn, src, cid, generation=expected_gen)
                    except Exception:
                        logger.debug(
                            "ActivityStateBus async grade invalidate failed",
                            exc_info=True,
                        )
                        return
                    _notify_grades_invalidated(src, cid, epoch)

                if not self._dispatch_background(_inv_grades_async):
                    try:
                        inv_grades(resolved_site, resolved_course_id, generation=gen)
                    except Exception:
                        logger.debug(
                            "ActivityStateBus sync grade invalidate failed",
                            exc_info=True,
                        )
                    _notify_grades_invalidated()
            else:
                _notify_grades_invalidated()

        return updated if (not record_pending and not invalidate_detail) else True
