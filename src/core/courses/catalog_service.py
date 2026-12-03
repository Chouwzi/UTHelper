"""Orchestration service for 0ms course catalog loading, sorting, and delta sync."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import html
import logging
import math
import re
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, NoReturn, Optional, Sequence, TypeVar, get_args
from urllib.parse import urlsplit

from core.courses.cache_store import (
    CatalogCacheSnapshot,
    CourseCacheStore,
    CourseDetailSnapshot,
)
from core.courses.models import (
    CourseAttachment,
    CourseGradeItem,
    CourseModuleItem,
    CourseSection,
    CourseSource,
    CourseSummary,
    RecentMaterialEntry,
)
from core.courses.preview_cache import PreviewFileCache
from core.courses.providers import CourseCatalogProvider, CourseProviderError
from core.courses.shortname_parser import (
    extract_teacher_and_meet_info,
    parse_portal_semester_label,
)

logger = logging.getLogger(__name__)

_VALID_SOURCES = frozenset(get_args(CourseSource))
_T = TypeVar("_T")


@dataclass(frozen=True)
class CourseSyncResult:
    """Outcome of synchronizing sections, delta updates, and cached grades."""

    sections: list[CourseSection]
    grades: list[CourseGradeItem]
    changed: bool
    new_cmids: set[int]
    last_synced_at: int
    error: str = ""


def _validate_source(source: Any) -> CourseSource:
    if source not in _VALID_SOURCES:
        raise ValueError(f"Invalid course source: {source!r}")
    return source


def _validate_course_id(course_id: Any) -> int:
    if isinstance(course_id, bool) or not isinstance(course_id, int) or course_id < 0:
        raise ValueError(f"Invalid course_id: {course_id!r}")
    return course_id


def _safe_finite_int(value: Any, *, fallback: int) -> int:
    if value is None or isinstance(value, bool):
        return fallback
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return fallback
    if not math.isfinite(numeric):
        return fallback
    return int(numeric)


def _safe_max_age_seconds(max_age_hours: Any) -> int:
    hours = _safe_finite_int(max_age_hours, fallback=1)
    return max(1, hours) * 3600


def _format_error(exc: BaseException) -> str:
    return str(exc).strip() or type(exc).__name__


def _safe_http_url(url: Any) -> str:
    if not isinstance(url, str):
        return ""
    cleaned = url.strip()
    if not cleaned or any(
        ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned
    ):
        return ""
    try:
        parsed = urlsplit(cleaned)
    except ValueError:
        return ""
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return ""
    return cleaned


def _normalize_subject_name(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip()).casefold()


def _matches_course_idnumber(idnumber: str, p_code: str, id_dot: str = "") -> bool:
    """Match Moodle ``idnumber`` against ``<idDot><maHocPhan><suffix>`` (e.g. ``76TT0445``)."""
    clean_idnum = (idnumber or "").strip()
    clean_code = (p_code or "").strip()
    if not clean_idnum or len(clean_code) < 4:
        return False
    idnum_u = clean_idnum.upper()
    code_u = clean_code.upper()
    if idnum_u == code_u or idnum_u.startswith(code_u):
        return True
    clean_dot = (id_dot or "").strip()
    if clean_dot and idnum_u.startswith(f"{clean_dot.upper()}{code_u}"):
        return True
    has_alpha = any(ch.isalpha() for ch in code_u)
    if has_alpha:
        return bool(re.match(rf"^\d{{1,4}}{re.escape(code_u)}[A-Z0-9]*$", idnum_u))
    if len(code_u) >= 6:
        return bool(re.match(rf"^\d{{1,4}}{re.escape(code_u)}\d*$", idnum_u))
    return False


def _apply_portal_enrichment(
    courses: list[CourseSummary],
    current_term_label: str,
    portal_specs: list[dict[str, Any]],
) -> list[CourseSummary]:
    norm_sem_label, _ = parse_portal_semester_label(current_term_label)
    effective_sem = norm_sem_label or current_term_label.strip()
    if not portal_specs and not effective_sem:
        return courses

    enriched: list[CourseSummary] = []
    for course in courses:
        c_sem = (course.semester_label or "").strip()
        sem_conflicts = bool(
            effective_sem
            and c_sem
            and c_sem != "Khác"
            and c_sem.lower() != "thnn"
            and c_sem != effective_sem
        )
        matched_spec: Optional[dict[str, Any]] = None
        if not sem_conflicts and portal_specs:
            c_code = (course.course_code or "").strip()
            c_code_u = c_code.upper()
            c_idnum = (getattr(course, "idnumber", "") or "").strip()
            c_hay = f"{course.shortname} {course.fullname}"
            c_disp_norm = _normalize_subject_name(course.display_name)
            for spec in portal_specs:
                p_code = str(spec.get("maHocPhan") or "").strip()
                p_code_u = p_code.upper()
                p_dot = str(spec.get("idDot") or "").strip()
                p_name = _normalize_subject_name(str(spec.get("tenMonHoc") or ""))
                if len(p_code) >= 6 and (
                    c_code_u.startswith(p_code_u) or p_code_u in c_hay.upper()
                ):
                    matched_spec = spec
                    break
                if len(p_code) >= 4 and c_code_u and c_code_u.startswith(p_code_u):
                    matched_spec = spec
                    break
                if len(p_code) >= 4 and _matches_course_idnumber(c_idnum, p_code, p_dot):
                    matched_spec = spec
                    break
                if len(p_code) >= 3 and re.search(
                    rf"(?<![A-Za-z0-9]){re.escape(p_code)}(?![A-Za-z0-9])",
                    c_hay,
                    re.IGNORECASE,
                ):
                    matched_spec = spec
                    break
                if len(p_name) >= 5 and c_disp_norm and p_name == c_disp_norm:
                    matched_spec = spec
                    break

        if matched_spec is not None:
            raw_tc = matched_spec.get("soTinChi") or 0
            try:
                tc_val = max(0, int(raw_tc))
            except (TypeError, ValueError):
                tc_val = 0
            enriched.append(
                replace(
                    course,
                    is_current_term=True,
                    credits=tc_val or course.credits,
                )
            )
        elif not portal_specs and effective_sem and c_sem == effective_sem:
            enriched.append(replace(course, is_current_term=True))
        else:
            enriched.append(
                replace(
                    course,
                    is_current_term=False if (portal_specs or effective_sem) else course.is_current_term,
                )
            )
    return enriched


def _apply_course_flags(
    courses: list[CourseSummary],
    pinned_keys: list[str],
    unseen_keys: list[str],
    *,
    current_term_label: str = "",
    portal_specs: Optional[list[dict[str, Any]]] = None,
) -> list[CourseSummary]:
    portal_applied = _apply_portal_enrichment(
        courses, current_term_label, list(portal_specs or ())
    )
    pin_rank = {key: idx for idx, key in enumerate(pinned_keys)}
    unseen = set(unseen_keys)
    default_rank = len(pinned_keys)
    enriched = [
        replace(
            course,
            is_pinned=(course.course_key in pin_rank),
            has_unseen_updates=(course.course_key in unseen) or course.has_unseen_updates,
        )
        for course in portal_applied
    ]
    enriched.sort(
        key=lambda course: (
            0 if course.is_pinned else 1,
            pin_rank.get(course.course_key, default_rank),
            -course.semester_sort_key[0],
            -course.semester_sort_key[1],
            0 if course.source == "courses" else 1,
            course.display_name.lower(),
        )
    )
    return enriched


def _merge_course_with_cached(
    fresh: CourseSummary, prev: Optional[CourseSummary]
) -> CourseSummary:
    if prev is None:
        return fresh
    return replace(
        fresh,
        teacher_name=fresh.teacher_name or prev.teacher_name,
        teacher_email=fresh.teacher_email or prev.teacher_email,
        teacher_phone=fresh.teacher_phone or prev.teacher_phone,
        meet_url=fresh.meet_url or prev.meet_url,
        completed_count=prev.completed_count,
        total_trackable=prev.total_trackable,
        progress=fresh.progress if fresh.progress is not None else prev.progress,
        last_synced_at=prev.last_synced_at,
        has_unseen_updates=(fresh.has_unseen_updates or prev.has_unseen_updates),
        is_current_term=(fresh.is_current_term or prev.is_current_term),
        credits=fresh.credits or prev.credits,
        idnumber=fresh.idnumber or prev.idnumber,
    )


def _apply_progress_to_course(
    summary: CourseSummary, sections: list[CourseSection]
) -> CourseSummary:
    trackable = [mod for sec in sections for mod in sec.modules if mod.completion_mode > 0]
    done = sum(1 for mod in trackable if mod.completion_state > 0)
    progress = (done / len(trackable)) if trackable else summary.progress
    return replace(
        summary,
        completed_count=done,
        total_trackable=len(trackable),
        progress=progress,
    )


def _enrich_course_contact(
    summary: CourseSummary, sections: list[CourseSection]
) -> CourseSummary:
    fragments: list[str] = []
    if summary.summary_text:
        fragments.append(f"<p>{html.escape(summary.summary_text)}</p>")
    for sec in sections[:2]:
        if sec.summary_html:
            fragments.append(sec.summary_html)
        for mod in sec.modules:
            if mod.inline_html:
                fragments.append(mod.inline_html)
            if mod.description_html:
                fragments.append(mod.description_html)
            if mod.name:
                fragments.append(f"<p>{html.escape(mod.name)}</p>")
            if mod.modname in {"url", "googlemeet"} and mod.url:
                fragments.append(f'<a href="{html.escape(mod.url, quote=True)}">link</a>')

    info = extract_teacher_and_meet_info(fragments)
    updated = _apply_progress_to_course(summary, sections)

    return replace(
        updated,
        teacher_name=info.teacher_name or updated.teacher_name,
        teacher_email=info.teacher_email or updated.teacher_email,
        teacher_phone=info.teacher_phone or updated.teacher_phone,
        meet_url=info.meet_url or updated.meet_url,
    )


def _mark_new_modules(
    sections: list[CourseSection], new_cmids: set[int]
) -> list[CourseSection]:
    if not new_cmids:
        return [
            replace(sec, modules=tuple(replace(mod, is_new=False) for mod in sec.modules))
            for sec in sections
        ]
    return [
        replace(
            sec,
            modules=tuple(replace(mod, is_new=(mod.cmid in new_cmids)) for mod in sec.modules),
        )
        for sec in sections
    ]


@dataclass
class _InflightDownload:
    event: threading.Event
    data: Optional[bytes] = None
    path: Optional[Path] = None
    error: Optional[BaseException] = None


@dataclass
class _InflightGrades:
    event: threading.Event
    grades: list[CourseGradeItem] = None  # type: ignore[assignment]
    error: Optional[BaseException] = None


class CourseCatalogService:
    """Thread-safe coordinator for cached course catalogs, delta sync, and THNN lock."""

    COURSES_DELTA_DEBOUNCE_SECONDS = 15
    THNN_TTL_SECONDS = 300

    def __init__(
        self,
        *,
        cache_store: CourseCacheStore,
        preview_cache: PreviewFileCache,
        courses_provider: Optional[CourseCatalogProvider] = None,
        thnn_provider: Optional[CourseCatalogProvider] = None,
        portal_courses_fetcher: Optional[Callable[[], tuple[str, list[dict[str, Any]]]]] = None,
        time_fn: Callable[[], int] = lambda: int(time.time()),
    ) -> None:
        self._cache = cache_store
        self._preview_cache = preview_cache
        self._courses_provider = courses_provider
        self._thnn_provider = thnn_provider
        self._portal_courses_fetcher = portal_courses_fetcher
        self._time_fn = time_fn
        self._thnn_lock = threading.Lock()
        self._catalog_lock = threading.Lock()
        self._error_lock = threading.Lock()
        self._inflight_lock = threading.Lock()
        self._inflight_downloads: dict[tuple[Any, ...], _InflightDownload] = {}
        self._inflight_grades: dict[tuple[int, str, int], _InflightGrades] = {}
        self._last_delta_check: dict[str, int] = {}
        self._last_delta_gen: int = self._cache_generation()
        self._last_thnn_error: str = ""
        self._last_courses_error: str = ""

    @property
    def cache_generation(self) -> int:
        """Current monotonic namespace generation of the backing CourseCacheStore."""
        return self._cache_generation()

    def _cache_generation(self) -> int:
        return int(getattr(self._cache, "generation", 0) or 0)

    def _sync_delta_generation_locked(self) -> int:
        gen = self._cache_generation()
        if gen != self._last_delta_gen:
            self._last_delta_check.clear()
            self._last_delta_gen = gen
        return gen

    @property
    def last_thnn_error(self) -> str:
        """Most recent THNN provider error message, or empty string if healthy."""
        with self._error_lock:
            return self._last_thnn_error

    @last_thnn_error.setter
    def last_thnn_error(self, value: str) -> None:
        with self._error_lock:
            self._last_thnn_error = value

    @property
    def last_courses_error(self) -> str:
        """Most recent Courses WS provider error message, or empty string if healthy."""
        with self._error_lock:
            return self._last_courses_error

    @last_courses_error.setter
    def last_courses_error(self, value: str) -> None:
        with self._error_lock:
            self._last_courses_error = value

    def _now_seconds(self) -> int:
        return max(0, _safe_finite_int(self._time_fn(), fallback=int(time.time())))

    def _provider_for(self, source: CourseSource) -> Optional[CourseCatalogProvider]:
        return self._courses_provider if source == "courses" else self._thnn_provider

    def _execute_provider_call(
        self, source: CourseSource, context: str, fn: Callable[[], _T]
    ) -> _T:
        try:
            result = fn()
        except CourseProviderError as exc:
            self._record_provider_error(source, context, exc)
            raise
        self._clear_provider_error(source)
        return result

    def _call_provider(
        self,
        source: CourseSource,
        fn: Callable[[], _T],
        *,
        context: str = "provider_call",
    ) -> _T:
        if source == "thnn":
            with self._thnn_lock:
                return self._execute_provider_call(source, context, fn)
        return self._execute_provider_call(source, context, fn)

    def _record_provider_error(
        self, source: CourseSource, context: str, exc: BaseException
    ) -> str:
        msg = _format_error(exc)
        with self._error_lock:
            if source == "thnn":
                self._last_thnn_error = msg
            else:
                self._last_courses_error = msg
        logger.warning("%s %s failed: %s", source.upper(), context, msg)
        return msg

    def _clear_provider_error(self, source: CourseSource) -> None:
        with self._error_lock:
            if source == "thnn":
                self._last_thnn_error = ""
            else:
                self._last_courses_error = ""

    @property
    def has_portal_current_term(self) -> bool:
        """True when Portal current-semester registration sync is wired or cached."""
        if callable(self._portal_courses_fetcher):
            return True
        peek_fn = getattr(self._cache, "peek_cached_catalog", None)
        snap = peek_fn() if callable(peek_fn) else None
        if snap is None:
            snap = self._cache.load_catalog()
        return bool(snap.current_term_label or snap.portal_course_specs)

    def load_cached_catalog(
        self, *, include_portal: bool = False
    ) -> (
        tuple[list[CourseSummary], list[RecentMaterialEntry], int]
        | tuple[list[CourseSummary], list[RecentMaterialEntry], int, bool]
    ):
        """Return cached courses with pin/unseen/Portal flags, recent items, and last sync time."""
        snap: CatalogCacheSnapshot = self._cache.load_catalog()
        courses = _apply_course_flags(
            snap.courses,
            snap.pinned_keys,
            snap.unseen_keys,
            current_term_label=snap.current_term_label,
            portal_specs=snap.portal_course_specs,
        )
        if include_portal:
            has_portal = callable(self._portal_courses_fetcher) or bool(
                snap.current_term_label or snap.portal_course_specs
            )
            return courses, snap.recent_items, snap.catalog_synced_at, has_portal
        return courses, snap.recent_items, snap.catalog_synced_at

    def ingest_catalog_from_sync(
        self,
        source: CourseSource,
        summaries: Sequence[CourseSummary],
        synced_at: float,
        *,
        generation: int,
    ) -> bool:
        """Cross-warm the course catalog from a Tier-1 Dashboard sync without losing pins/Portal flags."""
        valid_source = _validate_source(source)
        incoming = [
            item
            for item in summaries
            if isinstance(item, CourseSummary) and item.source == valid_source
        ]
        if not incoming:
            return False
        synced_ts = max(0, _safe_finite_int(synced_at, fallback=self._now_seconds()))
        with self._catalog_lock:
            if self._cache_generation() != generation:
                return False
            snap = self._cache.load_catalog()
            existing_map = {course.course_key: course for course in snap.courses}
            merged: list[CourseSummary] = []
            for item in incoming:
                merged.append(_merge_course_with_cached(item, existing_map.get(item.course_key)))
            for course in snap.courses:
                if course.source != valid_source:
                    merged.append(course)
            merged = _apply_portal_enrichment(
                merged, snap.current_term_label, snap.portal_course_specs
            )
            saved = self._cache.save_catalog(
                merged,
                synced_at=max(synced_ts, snap.catalog_synced_at),
                expected_generation=generation,
            )
            return bool(saved)

    def patch_module_completion_local(
        self,
        source: CourseSource,
        course_id: int,
        cmid: int,
        completed: bool,
        *,
        generation: int,
    ) -> bool:
        """Atomically patch one module's local completion state and recompute course progress."""
        valid_source = _validate_source(source)
        valid_id = _validate_course_id(course_id)
        if isinstance(cmid, bool) or not isinstance(cmid, int) or cmid <= 0:
            return False
        new_state = 1 if completed else 0
        course_key = f"{valid_source}:{valid_id}"
        with self._catalog_lock:
            if self._cache_generation() != generation:
                return False
            latest = self._cache.load_course_detail(valid_source, valid_id)
            if not latest.sections or not any(
                mod.cmid == cmid for sec in latest.sections for mod in sec.modules
            ):
                return False
            updated_sections = [
                replace(
                    sec,
                    modules=tuple(
                        replace(mod, completion_state=new_state)
                        if mod.cmid == cmid
                        else mod
                        for mod in sec.modules
                    ),
                )
                for sec in latest.sections
            ]
            saved = self._cache.save_course_detail(
                valid_source,
                valid_id,
                updated_sections,
                latest.grades,
                synced_at=latest.last_synced_at,
                known_cmids=latest.known_cmids,
                expected_generation=generation,
            )
            if saved is False:
                return False
            self._update_catalog_course_locked(
                course_key,
                lambda course: _apply_progress_to_course(course, updated_sections),
                expected_generation=generation,
            )
            return True

    def is_catalog_stale(self, max_age_hours: int) -> bool:
        """Return True if the catalog is missing, expired, or clock-skewed backward."""
        snap = self._cache.load_catalog()
        if not snap.catalog_synced_at or not snap.courses:
            return True
        delta = self._now_seconds() - snap.catalog_synced_at
        if delta < 0:
            return True
        return delta >= _safe_max_age_seconds(max_age_hours)

    def refresh_catalog(self, include_thnn: bool = False) -> list[CourseSummary]:
        """Fetch course summaries in parallel across providers and merge with cache safely."""
        start_gen = self._cache_generation()
        fresh_courses: Optional[list[CourseSummary]] = None
        fresh_thnn: Optional[list[CourseSummary]] = None

        def _fetch_courses_part() -> Optional[list[CourseSummary]]:
            if self._courses_provider is None:
                return None
            try:
                candidate = self._call_provider(
                    "courses",
                    self._courses_provider.fetch_courses,
                    context="fetch_courses",
                )
                if candidate:
                    return list(candidate)
                logger.warning(
                    "COURSES provider returned empty catalog; preserving cached courses"
                )
            except CourseProviderError:
                pass
            return None

        def _fetch_thnn_part() -> Optional[list[CourseSummary]]:
            if not include_thnn or self._thnn_provider is None:
                return None
            try:
                return list(
                    self._call_provider(
                        "thnn",
                        self._thnn_provider.fetch_courses,
                        context="fetch_courses",
                    )
                )
            except CourseProviderError:
                return None

        def _fetch_portal_part() -> Optional[tuple[str, list[dict[str, Any]]]]:
            if not callable(self._portal_courses_fetcher):
                return None
            try:
                res = self._portal_courses_fetcher()
                if isinstance(res, tuple) and len(res) == 2:
                    t_lbl, specs = res
                    if t_lbl or specs:
                        return (str(t_lbl or ""), list(specs or ()))
            except Exception as exc:
                logger.debug("Portal current-semester course sync skipped: %s", _format_error(exc))
            return None

        portal_result: Optional[tuple[str, list[dict[str, Any]]]] = None
        active_tasks = sum(
            bool(x)
            for x in (
                self._courses_provider is not None,
                include_thnn and self._thnn_provider is not None,
                callable(self._portal_courses_fetcher),
            )
        )
        if active_tasks >= 2:
            with ThreadPoolExecutor(max_workers=3, thread_name_prefix="CatalogSync") as pool:
                fut_c = pool.submit(_fetch_courses_part)
                fut_t = pool.submit(_fetch_thnn_part)
                fut_p = pool.submit(_fetch_portal_part)
                fresh_courses = fut_c.result()
                fresh_thnn = fut_t.result()
                portal_result = fut_p.result()
        else:
            fresh_courses = _fetch_courses_part()
            fresh_thnn = _fetch_thnn_part()
            portal_result = _fetch_portal_part()

        with self._catalog_lock:
            if self._cache_generation() != start_gen:
                return []
            snap = self._cache.load_catalog()
            existing_map = {course.course_key: course for course in snap.courses}
            merged: list[CourseSummary] = []

            for source, fresh_items in (
                ("courses", fresh_courses),
                ("thnn", fresh_thnn),
            ):
                if fresh_items is not None:
                    merged.extend(
                        _merge_course_with_cached(item, existing_map.get(item.course_key))
                        for item in fresh_items
                    )
                else:
                    merged.extend(
                        course for course in snap.courses if course.source == source
                    )

            eff_term = portal_result[0] if portal_result is not None else snap.current_term_label
            eff_specs = portal_result[1] if portal_result is not None else snap.portal_course_specs
            merged = _apply_portal_enrichment(merged, eff_term, eff_specs)

            if fresh_courses is not None or fresh_thnn is not None or portal_result is not None:
                should_advance = fresh_courses is not None or (
                    self._courses_provider is None and fresh_thnn is not None
                )
                synced_at = (
                    self._now_seconds() if should_advance else snap.catalog_synced_at
                )
                saved = self._cache.save_catalog(
                    merged,
                    synced_at=synced_at,
                    current_term_label=eff_term if portal_result is not None else None,
                    portal_course_specs=eff_specs if portal_result is not None else None,
                    expected_generation=start_gen,
                )
                if saved is False:
                    return []
            return _apply_course_flags(
                merged,
                snap.pinned_keys,
                snap.unseen_keys,
                current_term_label=eff_term,
                portal_specs=eff_specs,
            )

    def open_course_cached(self, source: CourseSource, course_id: int) -> CourseDetailSnapshot:
        """Load cached sections, grades, and known module IDs for immediate rendering."""
        valid_source = _validate_source(source)
        valid_id = _validate_course_id(course_id)
        return self._cache.load_course_detail(valid_source, valid_id)

    def _should_skip_by_window(
        self,
        source: CourseSource,
        course_key: str,
        cached: CourseDetailSnapshot,
        now: int,
    ) -> bool:
        with self._catalog_lock:
            self._sync_delta_generation_locked()
            last_probe = self._last_delta_check.get(course_key)
        if (
            last_probe is not None
            and 0 <= (now - last_probe) < self.COURSES_DELTA_DEBOUNCE_SECONDS
        ):
            return True
        if (
            source == "thnn"
            and cached.last_synced_at > 0
            and 0 <= (now - cached.last_synced_at) < self.THNN_TTL_SECONDS
        ):
            return True
        return False

    def _update_catalog_course_locked(
        self,
        course_key: str,
        updater: Callable[[CourseSummary], CourseSummary],
        *,
        synced_at_fallback: int = 0,
        expected_generation: Optional[int] = None,
    ) -> None:
        if expected_generation is not None and self._cache_generation() != expected_generation:
            return
        snap = self._cache.load_catalog()
        updated_catalog: list[CourseSummary] = []
        matched = False
        for course in snap.courses:
            if course.course_key == course_key:
                updated_catalog.append(updater(course))
                matched = True
            else:
                updated_catalog.append(course)
        if matched:
            self._cache.save_catalog(
                updated_catalog,
                synced_at=snap.catalog_synced_at or synced_at_fallback,
                expected_generation=expected_generation,
            )

    def sync_course_delta(
        self,
        source: CourseSource,
        course_id: int,
        force: bool = False,
    ) -> CourseSyncResult:
        """Sync course sections respecting debounce, THNN TTL, and delta update checks."""
        valid_source = _validate_source(source)
        valid_id = _validate_course_id(course_id)
        course_key = f"{valid_source}:{valid_id}"
        start_gen = self._cache_generation()
        cached = self._cache.load_course_detail(valid_source, valid_id)
        now = self._now_seconds()
        provider = self._provider_for(valid_source)

        def _cached_result(error: str = "") -> CourseSyncResult:
            if self._cache_generation() != start_gen:
                return CourseSyncResult(
                    sections=[],
                    grades=[],
                    changed=False,
                    new_cmids=set(),
                    last_synced_at=0,
                    error="",
                )
            return CourseSyncResult(
                sections=cached.sections,
                grades=cached.grades,
                changed=False,
                new_cmids=set(),
                last_synced_at=cached.last_synced_at,
                error=error,
            )

        if provider is None:
            return _cached_result()

        if not force and (cached.sections or cached.last_synced_at > 0):
            if self._should_skip_by_window(valid_source, course_key, cached, now):
                return _cached_result()

            if valid_source == "courses" and 0 < cached.last_synced_at <= now:
                updates_fn = getattr(provider, "fetch_updates_since", None)
                if callable(updates_fn):
                    try:
                        changed_ids = self._call_provider(
                            valid_source,
                            lambda: updates_fn(valid_id, cached.last_synced_at),
                            context="fetch_updates_since",
                        )
                    except CourseProviderError as exc:
                        return _cached_result(error=_format_error(exc))
                    if changed_ids is not None:
                        with self._catalog_lock:
                            if self._sync_delta_generation_locked() == start_gen:
                                self._last_delta_check[course_key] = now
                        if not changed_ids:
                            return _cached_result()

        try:
            fresh_sections = list(
                self._call_provider(
                    valid_source,
                    lambda: provider.fetch_course_sections(valid_id),
                    context="fetch_course_sections",
                )
            )
        except CourseProviderError as exc:
            return _cached_result(error=_format_error(exc))

        with self._catalog_lock:
            if self._sync_delta_generation_locked() != start_gen:
                return CourseSyncResult(
                    sections=[],
                    grades=[],
                    changed=False,
                    new_cmids=set(),
                    last_synced_at=0,
                )
            latest_detail = self._cache.load_course_detail(valid_source, valid_id)
            if not fresh_sections and latest_detail.sections:
                logger.warning(
                    "%s fetch_course_sections returned empty for course %s; preserving cached sections",
                    valid_source.upper(),
                    valid_id,
                )
                return CourseSyncResult(
                    sections=latest_detail.sections,
                    grades=latest_detail.grades,
                    changed=False,
                    new_cmids=set(),
                    last_synced_at=latest_detail.last_synced_at,
                )

            self._last_delta_check[course_key] = now
            has_prior_sync = latest_detail.last_synced_at > 0 or bool(
                latest_detail.known_cmids
            )
            old_cmids = set(latest_detail.known_cmids)
            fresh_cmids = [mod.cmid for sec in fresh_sections for mod in sec.modules]
            new_cmids = (set(fresh_cmids) - old_cmids) if has_prior_sync else set()
            marked_sections = _mark_new_modules(fresh_sections, new_cmids)

            saved = self._cache.save_course_detail(
                valid_source,
                valid_id,
                marked_sections,
                latest_detail.grades,
                synced_at=now,
                known_cmids=fresh_cmids,
                expected_generation=start_gen,
            )
            if saved is False:
                return CourseSyncResult(
                    sections=[],
                    grades=[],
                    changed=False,
                    new_cmids=set(),
                    last_synced_at=0,
                )
            self._update_catalog_course_locked(
                course_key,
                lambda course: replace(
                    _enrich_course_contact(course, marked_sections),
                    last_synced_at=now,
                ),
                synced_at_fallback=now,
                expected_generation=start_gen,
            )

        return CourseSyncResult(
            sections=marked_sections,
            grades=latest_detail.grades,
            changed=True,
            new_cmids=new_cmids,
            last_synced_at=now,
        )

    def invalidate_course_grades(
        self,
        source: CourseSource,
        course_id: int,
        *,
        generation: Optional[int] = None,
    ) -> bool:
        """Clear cached grades for one course so the next view fetches fresh grade data."""
        valid_source = _validate_source(source)
        valid_id = _validate_course_id(course_id)
        with self._catalog_lock:
            cur_gen = self._cache_generation()
            if generation is not None and cur_gen != generation:
                return False
            latest = self._cache.load_course_detail(valid_source, valid_id)
            if not latest.grades:
                return False
            return bool(
                self._cache.save_course_detail(
                    valid_source,
                    valid_id,
                    latest.sections,
                    [],
                    synced_at=latest.last_synced_at,
                    known_cmids=latest.known_cmids,
                    expected_generation=generation if generation is not None else cur_gen,
                )
            )

    def load_course_grades(
        self, source: CourseSource, course_id: int, force: bool = False
    ) -> list[CourseGradeItem]:
        """Return cached course grades or fetch fresh grade items under SingleFlight."""
        valid_source = _validate_source(source)
        valid_id = _validate_course_id(course_id)
        start_gen = self._cache_generation()
        cached = self._cache.load_course_detail(valid_source, valid_id)
        if cached.grades and not force:
            return cached.grades

        provider = self._provider_for(valid_source)
        if provider is None:
            return cached.grades

        inflight_key = (start_gen, valid_source, valid_id)
        with self._inflight_lock:
            existing_flight = self._inflight_grades.get(inflight_key)
            if existing_flight is None:
                flight = _InflightGrades(event=threading.Event())
                self._inflight_grades[inflight_key] = flight
                is_leader = True
            else:
                flight = existing_flight
                is_leader = False

        if not is_leader:
            completed = flight.event.wait(timeout=35.0)
            if self._cache_generation() != start_gen:
                return []
            if completed and flight.grades is not None:
                return list(flight.grades)
            return cached.grades

        try:
            try:
                grades = list(
                    self._call_provider(
                        valid_source,
                        lambda: provider.fetch_course_grades(valid_id),
                        context="fetch_course_grades",
                    )
                )
            except CourseProviderError as exc:
                flight.error = exc
                if self._cache_generation() != start_gen:
                    flight.grades = []
                    return []
                flight.grades = list(cached.grades)
                return cached.grades

            with self._catalog_lock:
                if self._cache_generation() != start_gen:
                    flight.grades = []
                    return []
                latest = self._cache.load_course_detail(valid_source, valid_id)
                if not grades and latest.grades:
                    logger.warning(
                        "%s fetch_course_grades returned empty for course %s; preserving cached grades",
                        valid_source.upper(),
                        valid_id,
                    )
                    flight.grades = list(latest.grades)
                    return latest.grades
                saved = self._cache.save_course_detail(
                    valid_source,
                    valid_id,
                    latest.sections,
                    grades,
                    synced_at=latest.last_synced_at,
                    known_cmids=latest.known_cmids,
                    expected_generation=start_gen,
                )
                if saved is False:
                    flight.grades = []
                    return []
            flight.grades = list(grades)
            return grades
        except BaseException as exc:
            flight.error = exc
            raise
        finally:
            with self._inflight_lock:
                if self._inflight_grades.get(inflight_key) is flight:
                    self._inflight_grades.pop(inflight_key, None)
            flight.event.set()

    def toggle_pin(self, course_key: str) -> list[CourseSummary]:
        """Toggle a course's pinned state and return the newly sorted catalog."""
        with self._catalog_lock:
            snap = self._cache.load_catalog()
            currently_pinned = course_key in snap.pinned_keys
            pins = self._cache.set_pinned(course_key, not currently_pinned)
            return _apply_course_flags(
                snap.courses,
                pins,
                snap.unseen_keys,
                current_term_label=snap.current_term_label,
                portal_specs=snap.portal_course_specs,
            )

    def mark_course_seen(self, course_key: str) -> list[CourseSummary]:
        """Clear the unseen-updates indicator for a course and return sorted summaries."""
        with self._catalog_lock:
            snap = self._cache.load_catalog()
            unseen = self._cache.set_unseen(course_key, False)
            updated_courses = [
                replace(course, has_unseen_updates=False)
                if course.course_key == course_key
                else course
                for course in snap.courses
            ]
            if updated_courses != snap.courses:
                self._cache.save_catalog(
                    updated_courses, synced_at=snap.catalog_synced_at
                )
            return _apply_course_flags(
                updated_courses,
                snap.pinned_keys,
                unseen,
                current_term_label=snap.current_term_label,
                portal_specs=snap.portal_course_specs,
            )

    def record_recent(self, entry: RecentMaterialEntry) -> list[RecentMaterialEntry]:
        """Record a recently opened course material for quick access."""
        return self._cache.record_recent(entry)

    def toggle_completion(
        self, source: CourseSource, course_id: int, cmid: int, completed: bool
    ) -> bool:
        """Update manual completion status on the provider and reflect it in cache."""
        valid_source = _validate_source(source)
        valid_id = _validate_course_id(course_id)
        if isinstance(cmid, bool) or not isinstance(cmid, int) or cmid <= 0:
            return False

        provider = self._provider_for(valid_source)
        setter = getattr(provider, "set_manual_completion", None)
        if not callable(setter):
            return False

        try:
            ok = bool(
                self._call_provider(
                    valid_source,
                    lambda: setter(cmid, bool(completed)),
                    context="set_manual_completion",
                )
            )
        except CourseProviderError:
            return False
        if not ok:
            return False

        new_state = 1 if completed else 0
        course_key = f"{valid_source}:{valid_id}"
        with self._catalog_lock:
            latest = self._cache.load_course_detail(valid_source, valid_id)
            if not latest.sections or not any(
                mod.cmid == cmid for sec in latest.sections for mod in sec.modules
            ):
                return True
            updated_sections = [
                replace(
                    sec,
                    modules=tuple(
                        replace(mod, completion_state=new_state)
                        if mod.cmid == cmid
                        else mod
                        for mod in sec.modules
                    ),
                )
                for sec in latest.sections
            ]
            self._cache.save_course_detail(
                valid_source,
                valid_id,
                updated_sections,
                latest.grades,
                synced_at=latest.last_synced_at,
                known_cmids=latest.known_cmids,
            )
            self._update_catalog_course_locked(
                course_key,
                lambda course: _apply_progress_to_course(course, updated_sections),
            )
        return True

    def _raise_download_error(self, source: CourseSource, message: str) -> NoReturn:
        exc = CourseProviderError(message)
        self._record_provider_error(source, "download_file", exc)
        raise exc

    def _download_bytes(
        self,
        source: CourseSource,
        file_url: str,
        *,
        raise_on_empty: bool = False,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ) -> Optional[bytes]:
        valid_source = _validate_source(source)
        safe_url = _safe_http_url(file_url)
        if not safe_url:
            if raise_on_empty:
                self._raise_download_error(
                    valid_source, f"Invalid or unsafe attachment URL for {valid_source}"
                )
            return None
        provider = self._provider_for(valid_source)
        if provider is None:
            if raise_on_empty:
                self._raise_download_error(
                    valid_source, f"Failed to download attachment from {valid_source}"
                )
            return None

        start_gen = self._cache_generation()
        inflight_key = (start_gen, valid_source, safe_url)
        with self._inflight_lock:
            existing_flight = self._inflight_downloads.get(inflight_key)
            if existing_flight is None:
                flight = _InflightDownload(event=threading.Event())
                self._inflight_downloads[inflight_key] = flight
                is_leader = True
            else:
                flight = existing_flight
                is_leader = False

        if not is_leader:
            completed = flight.event.wait(timeout=65.0)
            if not completed:
                if raise_on_empty:
                    self._raise_download_error(
                        valid_source,
                        f"Timed out waiting for inflight download from {valid_source}",
                    )
                return None
            if flight.error is not None:
                if raise_on_empty or isinstance(flight.error, CourseProviderError):
                    raise flight.error
                return None
            if not flight.data and raise_on_empty:
                self._raise_download_error(
                    valid_source, f"Failed to download attachment from {valid_source}"
                )
            if flight.data and callable(progress_callback):
                try:
                    progress_callback(len(flight.data), len(flight.data))
                except Exception:
                    pass
            return flight.data

        def _fetch() -> Optional[bytes]:
            dl_fn = provider.download_file
            accepts_progress = False
            if progress_callback is not None:
                try:
                    import inspect

                    sig = inspect.signature(dl_fn)
                    accepts_progress = "progress_callback" in sig.parameters or any(
                        p.kind == inspect.Parameter.VAR_KEYWORD
                        for p in sig.parameters.values()
                    )
                except (TypeError, ValueError):
                    accepts_progress = False
            if accepts_progress and progress_callback is not None:
                raw = dl_fn(safe_url, progress_callback=progress_callback)  # type: ignore[call-arg]
            else:
                raw = dl_fn(safe_url)
            if not raw:
                if raise_on_empty:
                    raise CourseProviderError(
                        f"Failed to download attachment from {valid_source}"
                    )
                return None
            return raw

        try:
            data = self._call_provider(valid_source, _fetch, context="download_file")
            flight.data = data
            return data
        except BaseException as exc:
            flight.error = exc
            raise
        finally:
            with self._inflight_lock:
                if self._inflight_downloads.get(inflight_key) is flight:
                    self._inflight_downloads.pop(inflight_key, None)
            flight.event.set()

    def fetch_attachment_bytes(
        self,
        source: CourseSource,
        file_url: str,
        *,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ) -> bytes:
        """Download raw attachment bytes from the site provider under SingleFlight & session guards."""
        raw = self._download_bytes(
            source,
            file_url,
            raise_on_empty=True,
            progress_callback=progress_callback,
        )
        if not raw:
            self._raise_download_error(
                _validate_source(source),
                f"Failed to download attachment from {source}",
            )
        return raw

    def fetch_or_cache_preview_file(
        self,
        source: CourseSource,
        file_url: str,
        time_modified: int,
        file_name: str,
        *,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ) -> Optional[Path]:
        """Return a cached preview file path or stream/persist it under SingleFlight."""
        valid_source = _validate_source(source)
        safe_url = _safe_http_url(file_url)
        if not safe_url or not isinstance(file_name, str) or not file_name.strip():
            return None
        start_gen = self._cache_generation()
        cached_path = self._preview_cache.get_cached_path(
            safe_url, time_modified, file_name
        )
        if cached_path is not None:
            return cached_path

        safe_mtime = _safe_finite_int(time_modified, fallback=0)
        inflight_key = (
            "preview_file",
            start_gen,
            valid_source,
            safe_url,
            safe_mtime,
            file_name.strip(),
        )
        with self._inflight_lock:
            existing_flight = self._inflight_downloads.get(inflight_key)
            if existing_flight is None:
                flight = _InflightDownload(event=threading.Event())
                self._inflight_downloads[inflight_key] = flight
                is_leader = True
            else:
                flight = existing_flight
                is_leader = False

        if not is_leader:
            completed = flight.event.wait(timeout=65.0)
            if not completed or flight.error is not None:
                return None
            if self._cache_generation() != start_gen:
                return None
            if flight.path is not None and flight.path.is_file():
                if callable(progress_callback):
                    try:
                        sz = int(flight.path.stat().st_size)
                        progress_callback(sz, sz)
                    except Exception:
                        pass
                return flight.path
            return self._preview_cache.get_cached_path(
                safe_url, time_modified, file_name
            )

        try:
            if self._cache_generation() != start_gen:
                return None
            cached_again = self._preview_cache.get_cached_path(
                safe_url, time_modified, file_name
            )
            if cached_again is not None:
                flight.path = cached_again
                return cached_again

            provider = self._provider_for(valid_source)
            stream_fn = (
                getattr(provider, "download_file_to_path", None)
                if provider is not None
                else None
            )
            if callable(stream_fn):
                def _stream_into_cache() -> Optional[Path]:
                    def _write(handle: Any) -> bool:
                        if progress_callback is not None:
                            try:
                                return bool(
                                    stream_fn(
                                        safe_url,
                                        handle,
                                        progress_callback=progress_callback,
                                    )
                                )
                            except TypeError:
                                pass
                        return bool(stream_fn(safe_url, handle))

                    return self._preview_cache.stage_and_commit(
                        safe_url,
                        time_modified,
                        file_name,
                        _write,
                        should_commit=lambda: self._cache_generation() == start_gen,
                    )

                try:
                    out_path = self._call_provider(
                        valid_source, _stream_into_cache, context="download_file"
                    )
                    if out_path is None or self._cache_generation() != start_gen:
                        return None
                    flight.path = out_path
                    return out_path
                except (CourseProviderError, OSError) as exc:
                    flight.error = exc
                    logger.warning(
                        "Failed to stream preview file %r for %s: %s",
                        file_name,
                        valid_source,
                        _format_error(exc),
                    )
                    return None

            try:
                raw = self._download_bytes(
                    valid_source, safe_url, progress_callback=progress_callback
                )
            except CourseProviderError as exc:
                flight.error = exc
                return None
            if not raw or self._cache_generation() != start_gen:
                return None
            try:
                out_path = self._preview_cache.put_bytes(
                    safe_url,
                    time_modified,
                    file_name,
                    raw,
                    should_commit=lambda: self._cache_generation() == start_gen,
                )
                if out_path is None or self._cache_generation() != start_gen:
                    return None
                flight.path = out_path
                return out_path
            except OSError as exc:
                flight.error = exc
                logger.warning(
                    "Failed to cache preview file %r for %s: %s",
                    file_name,
                    valid_source,
                    _format_error(exc),
                )
                return None
        except BaseException as exc:
            flight.error = exc
            raise
        finally:
            with self._inflight_lock:
                if self._inflight_downloads.get(inflight_key) is flight:
                    self._inflight_downloads.pop(inflight_key, None)
            flight.event.set()

    def resolve_module_url(self, source: CourseSource, module: CourseModuleItem) -> str:
        """Resolve an external target URL for a module, using lazy web resolution when needed."""
        valid_source = _validate_source(source)
        fallback = _safe_http_url(module.url) or _safe_http_url(module.web_url)
        provider = self._provider_for(valid_source)
        if provider is not None:
            resolver = getattr(provider, "resolve_module_external_url", None)
            if callable(resolver):
                try:
                    resolved = self._call_provider(
                        valid_source,
                        lambda: resolver(module),
                        context="resolve_module_external_url",
                    )
                except CourseProviderError:
                    return fallback
                except Exception as exc:
                    logger.warning(
                        "%s resolve_module_external_url failed (cmid=%s): %s",
                        valid_source.upper(),
                        module.cmid,
                        _format_error(exc),
                    )
                    return fallback
                return _safe_http_url(resolved) or fallback
        return fallback

    def resolve_module_attachments(
        self, source: CourseSource, module: CourseModuleItem
    ) -> tuple[CourseAttachment, ...]:
        """Return existing attachments or resolve them from the provider on demand."""
        if module.attachments:
            return module.attachments
        valid_source = _validate_source(source)
        provider = self._provider_for(valid_source)
        resolver = getattr(provider, "resolve_module_attachments", None)
        if not callable(resolver):
            return ()
        try:
            resolved = self._call_provider(
                valid_source,
                lambda: resolver(module),
                context="resolve_module_attachments",
            )
            return tuple(resolved or ())
        except Exception as exc:
            logger.warning(
                "resolve_module_attachments failed (source=%s cmid=%s): %s",
                valid_source,
                module.cmid,
                _format_error(exc),
            )
            return ()

    def get_user_course_groups(
        self, source: CourseSource, course_id: int
    ) -> list[dict[str, Any]]:
        """Fetch student group membership for a course when supported by provider."""
        valid_source = _validate_source(source)
        valid_course_id = _validate_course_id(course_id)
        provider = self._provider_for(valid_source)
        getter = getattr(provider, "fetch_user_groups", None)
        if not callable(getter):
            return []
        try:
            groups = self._call_provider(
                valid_source,
                lambda: getter(valid_course_id),
                context="fetch_user_groups",
            )
            return list(groups or [])
        except Exception as exc:
            logger.warning(
                "get_user_course_groups failed (source=%s course=%s): %s",
                valid_source,
                valid_course_id,
                _format_error(exc),
            )
            return []
