"""Cross-surface activity status synchronization bus gated by account_epoch & cache.generation."""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
import logging
import time
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, urlsplit

from core.activity_status import (
    COMPLETED_SUBMISSION_STATUSES,
    normalize_submission_status,
)

logger = logging.getLogger(__name__)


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
    ) -> bool:
        """Broadcast an activity status mutation to every subscribed UI & cache surface.

        Returns ``False`` when rejected by the ``account_epoch`` gate.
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

        # 1. Always invalidate detail cache, even for undated items absent from all_data.
        if clean_url and callable(self._invalidate_detail_cache):
            try:
                self._invalidate_detail_cache(clean_url)
            except Exception:
                logger.debug("ActivityStateBus detail cache invalidate failed", exc_info=True)

        if (
            clean_url
            and isinstance(details_patch, dict)
            and details_patch
            and callable(self._seed_detail_cache)
        ):
            try:
                self._seed_detail_cache(clean_url, dict(details_patch))
            except Exception:
                logger.debug("ActivityStateBus detail cache seed failed", exc_info=True)

        # 2. Dashboard: patch all_data for ALL canonical statuses, record _pending_updates.
        updated = False
        changed_ids: list[str] = []
        data_copy: list[dict[str, Any]] = []
        lock_ctx = self._data_lock if self._data_lock is not None else contextlib.nullcontext()
        with lock_ctx:
            if not self._is_epoch_current(account_epoch):
                return False
            pending = self._resolve_pending_updates()
            if clean_url and isinstance(pending, dict):
                pending[clean_url] = (float(self._now_fn()), canonical)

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
                        if resolved_course_id is None:
                            resolved_course_id = _coerce_positive_int(item.get("course_id"))
                        if resolved_cmid <= 0 and item_cmid > 0:
                            resolved_cmid = item_cmid
                        cur_norm = normalize_submission_status(
                            item.get("submission_status")
                        )
                        has_patch = isinstance(details_patch, dict) and bool(details_patch)
                        if cur_norm != canonical or has_patch:
                            new_item = dict(item)
                            new_item["submission_status"] = canonical
                            merged_details = dict(new_item.get("details") or {})
                            if isinstance(details_patch, dict):
                                for key, val in details_patch.items():
                                    if key != "description_html":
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
                        else:
                            new_data.append(item)
                    else:
                        new_data.append(item)
                if updated and callable(self._set_all_data):
                    self._set_all_data(new_data)
                data_copy = list(new_data if updated else current_items)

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
        catalog_svc = self._resolve_catalog_service()
        courses_view = self._resolve_courses_view()
        completed = canonical in COMPLETED_SUBMISSION_STATUSES
        if (
            catalog_svc is not None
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
        elif courses_view is not None and resolved_course_id is not None and resolved_cmid > 0:
            apply_fn = getattr(courses_view, "apply_local_module_completion", None)
            if callable(apply_fn):
                try:
                    apply_fn(resolved_site, resolved_course_id, resolved_cmid, completed)
                except Exception:
                    logger.debug("ActivityStateBus Courses UI patch failed", exc_info=True)

        # 5. Grades: invalidate cached grade freshness when graded / new grade reported.
        has_new_grade = canonical == "graded" or bool(
            isinstance(details_patch, dict)
            and any(
                details_patch.get(k) not in (None, "", "-")
                for k in ("grade", "quiz_grade", "grade_formatted")
            )
        )
        if has_new_grade and resolved_course_id is not None:
            if catalog_svc is not None:
                inv_grades = getattr(catalog_svc, "invalidate_course_grades", None)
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

                    if not self._dispatch_background(_inv_grades_async):
                        try:
                            inv_grades(resolved_site, resolved_course_id, generation=gen)
                        except Exception:
                            logger.debug(
                                "ActivityStateBus sync grade invalidate failed",
                                exc_info=True,
                            )

            if callable(self._on_grades_invalidated) and self._is_epoch_current(
                account_epoch
            ):
                try:
                    self._on_grades_invalidated(resolved_site, resolved_course_id)
                except Exception:
                    logger.debug(
                        "ActivityStateBus grade invalidation callback failed",
                        exc_info=True,
                    )

        return True
