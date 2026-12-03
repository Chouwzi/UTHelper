"""Grade change monitor - detects new/changed grades across courses & THNN.

Compares current grades against a persisted dual-site snapshot keyed by
``"{site_id}:{course_id}"`` (e.g. ``"courses:30418"``, ``"thnn:4377"``) with
silent backward-compatible migration of legacy bare numeric keys
``"<course_id>" -> "courses:<course_id>"``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
import logging
import math
import os
from pathlib import Path
import threading
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

_LEGACY_OVERALL_KEYS = (
    "_overall",
    "Course total",
    "Tổng khóa học",
    "Tổng kết môn",
    "Tổng kết",
)


def _default_grade_namespace() -> str:
    try:
        from config import settings

        base = str(getattr(settings, "MOODLE_BASE_URL", "") or "").strip()
        user = str(getattr(settings, "UTH_USERNAME", "") or "").strip()
        return f"{base}|{user or '__logged_out__'}"
    except Exception:
        return "__logged_out__"


def _grade_namespace_digest(namespace: str) -> str:
    return hashlib.sha256(namespace.strip().casefold().encode("utf-8")).hexdigest()[:12]


def _parse_numeric_grade(value: str) -> Optional[float]:
    raw = str(value or "").strip().replace(",", ".")
    if not raw or raw in {"-", "\u2013", "\u2014"}:
        return None
    try:
        num = float(raw)
        return num if math.isfinite(num) else None
    except ValueError:
        return None


def _grades_equivalent(old_grade: str, new_grade: str) -> bool:
    """Compare two formatted grades so formatting drift (e.g. '8.5' vs '8.50') avoids false alerts."""
    a = str(old_grade or "").strip()
    b = str(new_grade or "").strip()
    if a == b:
        return True
    num_a = _parse_numeric_grade(a)
    num_b = _parse_numeric_grade(b)
    if num_a is not None and num_b is not None:
        return abs(num_a - num_b) < 1e-6
    return False


def _extract_overall_from_entry(entry: Dict[str, str]) -> str:
    if not isinstance(entry, dict):
        return ""
    for key in _LEGACY_OVERALL_KEYS:
        val = str(entry.get(key) or "").strip()
        if val and val not in {"-", "\u2013", "\u2014"}:
            return val
    return ""


def _migrate_legacy_snapshot(
    raw: Any,
) -> tuple[Dict[str, Dict[str, str]], bool]:
    """Silently migrate bare numeric keys ``'<cid>'`` to ``'courses:<cid>'``."""
    if not isinstance(raw, dict):
        return {}, False
    migrated: Dict[str, Dict[str, str]] = {}
    changed = False

    # Pass 1: preserve already-namespaced entries first
    for key, val in raw.items():
        if not isinstance(key, str) or not isinstance(val, dict):
            continue
        if ":" in key:
            entry = {str(k): str(v) for k, v in val.items() if isinstance(k, str)}
            if "_overall" not in entry:
                inferred = _extract_overall_from_entry(entry)
                if inferred:
                    entry["_overall"] = inferred
            migrated[key] = entry

    # Pass 2: migrate bare numeric keys -> "courses:<cid>"
    for key, val in raw.items():
        if not isinstance(key, str) or not isinstance(val, dict):
            continue
        if ":" in key:
            continue
        clean_key = key.strip()
        if clean_key.isdigit():
            target_key = f"courses:{clean_key}"
            changed = True
        else:
            target_key = clean_key
        entry = {str(k): str(v) for k, v in val.items() if isinstance(k, str)}
        if "_overall" not in entry:
            inferred = _extract_overall_from_entry(entry)
            if inferred:
                entry["_overall"] = inferred
        if target_key in migrated:
            # Keep already-namespaced values on collision, fill any missing keys
            merged = dict(entry)
            merged.update(migrated[target_key])
            migrated[target_key] = merged
        else:
            migrated[target_key] = entry

    return migrated, changed


def _is_client_session_leased(client: Any) -> bool:
    """Return True if an active QuizSessionLease or InteractiveWebSessionLease guards ``client``."""
    if client is None:
        return True
    quiz_leased_fn = getattr(client, "_is_active_quiz_session_leased", None)
    if callable(quiz_leased_fn):
        try:
            if quiz_leased_fn():
                return True
        except Exception:
            pass
    if bool(getattr(client, "has_interactive_web_lease", False)):
        return True
    return False


def _client_origin(client: Any, site_id: str) -> str:
    for attr in ("moodle_site_origin", "base_url"):
        val = getattr(client, attr, None)
        if isinstance(val, str) and val.strip():
            return val.strip().rstrip("/")
    return "https://thnn.ut.edu.vn" if site_id == "thnn" else "https://courses.ut.edu.vn"


@dataclass
class GradeChange:
    """Represents a grade that changed."""

    course_name: str
    item_name: str
    old_grade: Optional[str]
    new_grade: str
    timestamp: str  # ISO format


class GradeMonitor:
    """Monitors grades across enrolled courses on both ``courses`` and ``thnn``.

    Stores a snapshot of grades in a JSON file keyed by ``"{site_id}:{course_id}"``.
    Silently migrates legacy bare numeric keys ``"<course_id>" -> "courses:<course_id>"``
    on load without emitting false grade change alerts.
    """

    def __init__(
        self,
        snapshot_path: Optional[str] = None,
        namespace: Optional[str] = None,
    ):
        self._explicit_path = snapshot_path is not None
        self._lock = threading.RLock()
        self._generation: int = 0
        if snapshot_path is None:
            from config import _USER_DATA_DIR

            self._base_dir = Path(_USER_DATA_DIR)
            digest = _grade_namespace_digest(
                namespace if namespace is not None else _default_grade_namespace()
            )
            snapshot_path = str(self._base_dir / f"grade_snapshot_{digest}.json")
        else:
            self._base_dir = Path(snapshot_path).parent
        self._snapshot_path = snapshot_path
        self._snapshot: Dict[str, Dict[str, str]] = self._load_snapshot()

    def set_namespace(self, namespace: Optional[str]) -> None:
        """Switch the persisted grade snapshot to another account namespace."""
        if self._explicit_path:
            return
        resolved = namespace if (namespace and namespace.strip()) else _default_grade_namespace()
        digest = _grade_namespace_digest(resolved)
        with self._lock:
            self._generation += 1
            self._snapshot_path = str(self._base_dir / f"grade_snapshot_{digest}.json")
            self._snapshot = self._load_snapshot()

    def reset(self) -> None:
        """Clear in-memory snapshot state (and detach from active account on logout)."""
        with self._lock:
            self._generation += 1
            self._snapshot = {}
            if self._explicit_path:
                self._save_snapshot()
            else:
                digest = _grade_namespace_digest("__logged_out__")
                self._snapshot_path = str(self._base_dir / f"grade_snapshot_{digest}.json")

    def _load_snapshot(self) -> Dict[str, Dict[str, str]]:
        """Load the grade snapshot from disk and silently migrate legacy bare numeric keys.

        Format: ``{ "{site_id}:{course_id}": { "_overall": "8.50", "item": "8.0" }, ... }``
        """
        if not os.path.exists(self._snapshot_path):
            return {}
        try:
            from core.safe_file_io import SafeFileIO

            raw = SafeFileIO.read_json_safe(Path(self._snapshot_path), dict)
            migrated, did_migrate = _migrate_legacy_snapshot(raw)
            if did_migrate:
                try:
                    SafeFileIO.write_json_atomic(Path(self._snapshot_path), migrated)
                except Exception as save_exc:
                    logger.debug("Deferred persisting migrated grade snapshot: %s", save_exc)
            return migrated
        except Exception as e:
            logger.warning("Cannot load grade snapshot: %s", e)
            return {}

    def _save_snapshot(self) -> None:
        """Persist the grade snapshot to disk."""
        try:
            from core.safe_file_io import SafeFileIO

            SafeFileIO.write_json_atomic(Path(self._snapshot_path), self._snapshot)
        except Exception as e:
            logger.error("Cannot save grade snapshot: %s", e)

    @staticmethod
    def _lookup_course_snapshot(
        snapshot: Dict[str, Dict[str, str]],
        site_id: str,
        course_id: int,
    ) -> Dict[str, str]:
        course_key = f"{site_id}:{course_id}"
        entry = snapshot.get(course_key)
        if entry is not None:
            return dict(entry)
        # Fallback for direct in-memory legacy key assignment in tests
        if site_id == "courses":
            legacy = snapshot.get(str(course_id))
            if legacy is not None:
                return dict(legacy)
        return {}

    def _reconcile_course_grades(
        self,
        *,
        site_id: str,
        start_gen: int,
        valid_courses: List[tuple[int, str, str]],
        fetched_items: Dict[str, Optional[List[Dict[str, Any]]]],
    ) -> List[GradeChange]:
        changes: List[GradeChange] = []
        with self._lock:
            if self._generation != start_gen:
                return []

            for course_id, course_name, grade_str in valid_courses:
                course_key = f"{site_id}:{course_id}"
                old_course = self._lookup_course_snapshot(self._snapshot, site_id, course_id)
                if site_id == "courses" and str(course_id) in self._snapshot:
                    legacy_val = self._snapshot.pop(str(course_id), {})
                    if course_key not in self._snapshot and isinstance(legacy_val, dict):
                        self._snapshot[course_key] = dict(legacy_val)

                old_overall = _extract_overall_from_entry(old_course)
                is_initial_baseline = old_overall == ""
                overall_changed = (
                    not is_initial_baseline
                    and not _grades_equivalent(old_overall, grade_str)
                )

                if overall_changed:
                    changes.append(
                        GradeChange(
                            course_name=course_name,
                            item_name="Tổng kết",
                            old_grade=old_overall if old_overall else None,
                            new_grade=grade_str,
                            timestamp=datetime.now().isoformat(),
                        )
                    )

                if course_key in fetched_items:
                    items = fetched_items[course_key]
                    items_were_baselined = old_course.get("_items_baselined") == "1"
                    if course_key not in self._snapshot:
                        self._snapshot[course_key] = dict(old_course)
                    if items is not None:
                        for item in items:
                            item_name = str(item.get("itemname") or "").strip()
                            item_grade = str(item.get("gradeformatted") or "").strip()
                            if not item_name or not item_grade or item_grade in {"-", "\u2013", "\u2014"}:
                                continue

                            old_item_grade = old_course.get(item_name, "")
                            if overall_changed and not _grades_equivalent(old_item_grade, item_grade):
                                if old_item_grade != "" or items_were_baselined:
                                    changes.append(
                                        GradeChange(
                                            course_name=course_name,
                                            item_name=item_name,
                                            old_grade=old_item_grade if old_item_grade else None,
                                            new_grade=item_grade,
                                            timestamp=datetime.now().isoformat(),
                                        )
                                    )

                            self._snapshot[course_key][item_name] = item_grade
                        self._snapshot[course_key]["_items_baselined"] = "1"

                if grade_str and grade_str not in {"-", "\u2013", "\u2014"}:
                    if course_key not in self._snapshot:
                        self._snapshot[course_key] = dict(old_course)
                    self._snapshot[course_key]["_overall"] = grade_str

            self._save_snapshot()
        return changes

    def check_for_changes(
        self,
        grade_source: Any,
        userid: int,
        *,
        site_id: str = "courses",
    ) -> List[GradeChange]:
        """Compare current WS grades against snapshot and return changes."""
        changes: List[GradeChange] = []
        service = self._grade_service(grade_source)

        with self._lock:
            start_gen = self._generation
            baseline_snapshot = {
                cid: dict(items) for cid, items in self._snapshot.items()
            }

        try:
            courses_grades = service.get_course_grades(userid)
            if not courses_grades:
                return changes

            with self._lock:
                if self._generation != start_gen:
                    return []

            valid_courses: List[tuple[int, str, str]] = []
            fetched_items: Dict[str, Optional[List[Dict[str, Any]]]] = {}

            for course_grade in courses_grades:
                try:
                    course_id = int(course_grade.get("courseid", 0))
                except (ValueError, TypeError):
                    continue
                if not course_id:
                    continue
                course_key = f"{site_id}:{course_id}"
                course_name = course_grade.get("coursename", f"Course {course_id}")
                grade_str = str(course_grade.get("grade") or "").strip()

                if not grade_str or grade_str in {"-", "\u2013", "\u2014"}:
                    continue

                valid_courses.append((course_id, course_name, grade_str))

                old_course = self._lookup_course_snapshot(
                    baseline_snapshot, site_id, course_id
                )
                old_overall = _extract_overall_from_entry(old_course)
                is_initial_baseline = old_overall == ""
                overall_changed = (
                    not is_initial_baseline
                    and not _grades_equivalent(old_overall, grade_str)
                )

                if is_initial_baseline or overall_changed:
                    with self._lock:
                        if self._generation != start_gen:
                            return []
                    try:
                        fetched_items[course_key] = service.get_grade_items(
                            course_id, userid
                        )
                    except Exception as e:
                        logger.debug(
                            "Grade items fetch failed for course %s: %s",
                            course_id,
                            e,
                        )

            changes = self._reconcile_course_grades(
                site_id=site_id,
                start_gen=start_gen,
                valid_courses=valid_courses,
                fetched_items=fetched_items,
            )

        except Exception as e:
            logger.error("Grade check failed: %s", e)

        if changes:
            logger.info("Detected %d grade changes", len(changes))
        return changes

    def check_web_overview_changes(
        self,
        client: Any,
        *,
        site_id: str = "courses",
    ) -> List[GradeChange]:
        """Poll ``/grade/report/overview/index.php`` over web session for ``site_id``.

        Strictly respects ``QuizSessionLease`` and ``InteractiveWebSessionLease`` so
        background polling never kicks an active exam or interactive WebView.
        """
        if _is_client_session_leased(client):
            logger.debug("Skipping web grade overview poll for %s: session leased", site_id)
            return []
        open_fn = getattr(client, "open_session_url", None)
        if not callable(open_fn):
            return []

        from core.course_grade_scraper import (
            parse_course_grade_report,
            parse_overview_grade_report,
        )

        with self._lock:
            start_gen = self._generation
            baseline_snapshot = {
                cid: dict(items) for cid, items in self._snapshot.items()
            }

        origin = _client_origin(client, site_id)
        overview_url = f"{origin}/grade/report/overview/index.php"

        try:
            final_url, html_text, redirected = open_fn(overview_url)
            if (
                redirected
                or not html_text
                or "/login/index.php" in urlsplit(final_url or "").path.lower()
            ):
                return []

            overview_rows = parse_overview_grade_report(html_text)
            if not overview_rows:
                return []

            with self._lock:
                if self._generation != start_gen:
                    return []

            valid_courses: List[tuple[int, str, str]] = []
            fetched_items: Dict[str, Optional[List[Dict[str, Any]]]] = {}

            for entry in overview_rows:
                grade_str = str(entry.grade or "").strip()
                if not grade_str or grade_str in {"-", "\u2013", "\u2014"}:
                    continue
                course_key = f"{site_id}:{entry.course_id}"
                valid_courses.append((entry.course_id, entry.course_name, grade_str))

                old_course = self._lookup_course_snapshot(
                    baseline_snapshot, site_id, entry.course_id
                )
                old_overall = _extract_overall_from_entry(old_course)
                is_initial_baseline = old_overall == ""
                overall_changed = (
                    not is_initial_baseline
                    and not _grades_equivalent(old_overall, grade_str)
                )

                if is_initial_baseline or overall_changed:
                    if _is_client_session_leased(client):
                        return []
                    with self._lock:
                        if self._generation != start_gen:
                            return []
                    try:
                        detail_url = f"{origin}/grade/report/user/index.php?id={entry.course_id}"
                        d_url, d_html, d_redir = open_fn(detail_url)
                        if (
                            not d_redir
                            and d_html
                            and "/login/index.php" not in urlsplit(d_url or "").path.lower()
                        ):
                            report = parse_course_grade_report(d_html, course_id=entry.course_id)
                            if report.rows:
                                fetched_items[course_key] = [
                                    {
                                        "itemname": r.name,
                                        "gradeformatted": r.grade or "-",
                                    }
                                    for r in report.rows
                                    if not r.is_course_total
                                ]
                    except Exception as exc:
                        logger.debug(
                            "Web grade detail fetch failed (%s:%s): %s",
                            site_id,
                            entry.course_id,
                            exc,
                        )

            if not valid_courses:
                return []

            changes = self._reconcile_course_grades(
                site_id=site_id,
                start_gen=start_gen,
                valid_courses=valid_courses,
                fetched_items=fetched_items,
            )
            if changes:
                logger.info("Detected %d web grade changes on %s", len(changes), site_id)
            return changes
        except Exception as exc:
            logger.warning("Web grade overview check failed (%s): %s", site_id, exc)
            return []

    @staticmethod
    def _grade_service(grade_source: Any):
        from core.moodle_service import MoodleService

        if (
            isinstance(grade_source, MoodleService)
            or (
                not callable(grade_source)
                and hasattr(grade_source, "get_course_grades")
                and hasattr(grade_source, "get_grade_items")
            )
            or "get_course_grades" in getattr(grade_source, "__dict__", {})
            or "get_course_grades" in getattr(grade_source, "_mock_children", {})
        ):
            return grade_source
        if callable(grade_source):
            return MoodleService(grade_source)

        raise TypeError("grade_source must be a MoodleService-like object or WS API callable")
