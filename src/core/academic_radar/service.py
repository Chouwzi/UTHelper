from __future__ import annotations

import hashlib
import logging
import math
import re
import unicodedata
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional

from config import get_data_dir, settings
from core.academic_radar.calculator import calculate_radar_profile
from core.academic_radar.gpa_planner import CreditProgress, parse_credit_progress
from core.academic_radar.models import (
    CourseEligibility,
    CourseGradeItem,
    RadarProfile,
    SemesterGradeData,
)
from core.academic_radar.normalizer import SemesterNormalizer
from core.courses.shortname_parser import (
    parse_course_identity,
    parse_portal_semester_label,
)
from core.demo_sandbox import is_demo_account, normalize_demo_username
from core.maintenance import MaintenanceNotice, UthMaintenanceError
from core.portal_client import PortalAuthenticationError, PortalClient
from core.safe_file_io import SafeFileIO

logger = logging.getLogger(__name__)


def _resolve_credentials(
    username: str | None = "", password: str | None = None
) -> tuple[str, str]:
    if username is not None and username != "" and not username.strip():
        return "", ""
    explicit_username = bool(username and username.strip())
    stored_user = str(getattr(settings, "UTH_USERNAME", "") or "").strip()
    resolved_user = username.strip() if explicit_username and username is not None else stored_user
    if not explicit_username and (password is None or password == ""):
        resolved_pwd = str(getattr(settings, "UTH_PASSWORD", "") or "")
    elif password is None:
        active_norm = normalize_demo_username(stored_user).casefold()
        target_norm = normalize_demo_username(resolved_user).casefold()
        if active_norm and target_norm == active_norm:
            resolved_pwd = str(getattr(settings, "UTH_PASSWORD", "") or "")
        else:
            resolved_pwd = ""
    else:
        resolved_pwd = str(password)
    return resolved_user, resolved_pwd


def _safe_moodle_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, str):
        stripped = val.strip()
        if not stripped or stripped == "-":
            return None
        val = stripped.replace(",", ".")
    try:
        numeric = float(val)
    except (ValueError, TypeError):
        return None
    return numeric if math.isfinite(numeric) else None


def _namespace_digest(username: str) -> str:
    base = str(getattr(settings, "PORTAL_API_BASE", "") or "").strip()
    owner = normalize_demo_username(username) or "anonymous"
    return hashlib.sha256(f"{base}|{owner}".casefold().encode("utf-8")).hexdigest()[:12]


def _normalized_semester_key(value: Any) -> tuple[str, ...]:
    raw = str(value or "").strip()
    parsed_label, _ = parse_portal_semester_label(raw)
    text = parsed_label or raw
    text = unicodedata.normalize("NFKD", text.casefold()).replace("đ", "d")
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = re.sub(r"[^a-z0-9]+", " ", text).strip()
    return (text,)


def _same_academic_course(left: CourseGradeItem, right: CourseGradeItem) -> bool:
    def normalize_code(code: str) -> str:
        return re.sub(r"[^a-z0-9]", "", str(code or "").casefold())

    left_codes = {
        normalize_code(code)
        for code in (left.subject_code, left.course_code, left.class_code)
        if code
    }
    right_codes = {
        normalize_code(code)
        for code in (right.subject_code, right.course_code, right.class_code)
        if code
    }
    if left_codes & right_codes:
        return True

    def class_code_matches_subject(class_code: str, subject_code: str) -> bool:
        class_code = normalize_code(class_code)
        subject_code = normalize_code(subject_code)
        suffix = class_code[len(subject_code) :]
        return bool(
            subject_code
            and len(suffix) == 2
            and suffix.isdigit()
            and class_code.startswith(subject_code)
        )

    if (
        class_code_matches_subject(left.class_code, right.subject_code)
        or class_code_matches_subject(right.class_code, left.subject_code)
    ):
        return True

    # Names are a useful fallback only when at least one source has no stable
    # identity. Distinct known codes can represent lecture/lab courses with the
    # same display name and must remain separate.
    if left_codes and right_codes:
        return False

    def normalize_name(name: str) -> str:
        value = unicodedata.normalize("NFKD", str(name or "").casefold()).replace("đ", "d")
        value = "".join(char for char in value if not unicodedata.combining(char))
        return re.sub(r"[^a-z0-9]+", " ", value).strip()

    left_name = normalize_name(left.course_name)
    return bool(left_name and left_name == normalize_name(right.course_name))


class AcademicGradeService:
    """Service for loading, caching, and analyzing student academic grades and radar profiles."""

    def __init__(
        self,
        portal_client: Optional[PortalClient] = None,
        cache_dir: Optional[Path] = None,
        normalizer: Optional[SemesterNormalizer] = None,
    ) -> None:
        self._portal_client = portal_client or PortalClient(settings.PORTAL_API_BASE)
        self._cache_dir = cache_dir or get_data_dir()
        self._normalizer = normalizer or SemesterNormalizer()
        self.last_maintenance_notice: MaintenanceNotice | None = None
        self.last_load_source: str = "empty"

    def clear_session(self) -> None:
        """Clear cached Portal authentication token/session on account switch or logout."""
        self.last_maintenance_notice = None
        self.last_load_source = "empty"
        clear_token = getattr(self._portal_client, "clear_token", None)
        if callable(clear_token):
            clear_token()
        clear_sess = getattr(self._portal_client, "clear_session", None)
        if callable(clear_sess):
            clear_sess()

    def _cache_paths(self, username: str) -> tuple[Path, Path]:
        digest = _namespace_digest(username)
        return (
            self._cache_dir / f"portal_grades_cache_{digest}.json",
            self._cache_dir / f"portal_progress_cache_{digest}.json",
        )

    def _read_cache(self, username: str = "") -> dict[str, Any] | None:
        """Reads cached raw transcript from disk if exists and valid JSON."""
        cache_file, _ = self._cache_paths(username)
        if not cache_file.exists():
            return None
        try:
            data = SafeFileIO.read_json_safe(cache_file, dict)
            return data if isinstance(data, dict) and data else None
        except Exception as exc:
            logger.warning("Failed to read academic grades cache: %s", exc)
            return None

    @staticmethod
    def _cached_current_semester(
        cache: dict[str, Any] | None,
    ) -> tuple[str, list[dict[str, Any]]] | None:
        if not isinstance(cache, dict):
            return None
        current = cache.get("current_semester")
        if not isinstance(current, dict) or not isinstance(current.get("courses"), list):
            return None
        return (
            str(current.get("name") or ""),
            [course for course in current["courses"] if isinstance(course, dict)],
        )

    @staticmethod
    def _current_semester_was_checked(cache: dict[str, Any] | None) -> bool:
        return bool(cache and cache.get("current_semester_checked"))

    def _write_cache(
        self,
        raw_transcript: list[dict[str, Any]],
        username: str = "",
        current_semester: tuple[str, list[dict[str, Any]]] | None = None,
        *,
        current_semester_checked: bool = False,
    ) -> None:
        """Writes transcript and active-term registrations to the daily cache."""
        try:
            cache_file, _ = self._cache_paths(username)
            self._cache_dir.mkdir(parents=True, exist_ok=True)
            payload = {
                "cached_date": date.today().isoformat(),
                "updated_at": datetime.now().isoformat(),
                "transcript": raw_transcript,
            }
            if current_semester is not None:
                name, courses = current_semester
                payload["current_semester"] = {"name": name, "courses": courses}
            if current_semester_checked:
                payload["current_semester_checked"] = True
            SafeFileIO.write_json_atomic(cache_file, payload)
        except Exception as exc:
            logger.warning("Failed to write academic grades cache: %s", exc)

    def _normalize_academic_data(
        self,
        raw_transcript: list[dict[str, Any]],
        current_semester: tuple[str, list[dict[str, Any]]] | None,
    ) -> list[SemesterGradeData]:
        semesters = self._normalizer.normalize_transcript(raw_transcript)
        if current_semester is None:
            return semesters
        name, courses = current_semester
        return self.merge_current_semester_courses(semesters, name, courses)

    def _fetch_current_semester_registration(
        self, username: str, password: str
    ) -> tuple[str, list[dict[str, Any]]]:
        name, courses = self._portal_client.fetch_current_semester_courses(
            username, password
        )
        return (
            str(name or ""),
            [course for course in courses or [] if isinstance(course, dict)],
        )

    def load_academic_data(
        self,
        username: str = "",
        password: str | None = None,
        force_refresh: bool = False,
    ) -> list[SemesterGradeData]:
        """Loads all semesters.

        Uses daily cache if available (fetched once per day) unless force_refresh is True.
        """
        self.last_load_source = "empty"
        username, password = _resolve_credentials(username, password)

        if is_demo_account(username):
            try:
                raw_transcript = self._portal_client.fetch_full_transcript(
                    username, password
                )
                current_semester = self._fetch_current_semester_registration(
                    username, password or ""
                )
            except PortalAuthenticationError:
                self.clear_session()
                raise
            self.last_load_source = "demo"
            return self._normalize_academic_data(raw_transcript or [], current_semester)

        if not username or not password:
            self.last_load_source = "empty"
            return []

        today_str = date.today().isoformat()
        cache = self._read_cache(username)
        cached_transcript = cache.get("transcript") if cache else None
        if not isinstance(cached_transcript, list):
            cached_transcript = None
        cached_current_semester = self._cached_current_semester(cache)
        current_semester_checked = self._current_semester_was_checked(cache)

        if (
            not force_refresh
            and cache
            and cache.get("cached_date") == today_str
            and cached_transcript is not None
        ):
            if cached_current_semester is not None:
                logger.info("Using cached academic data for today (%s)", today_str)
                self.last_load_source = "daily_cache"
                return self._normalize_academic_data(
                    cached_transcript, cached_current_semester
                )

            if current_semester_checked:
                self.last_load_source = "daily_cache"
                return self._normalizer.normalize_transcript(cached_transcript)

            # Older cache versions stored only grades. Fetch the registration list
            # once, then persist it beside the transcript for later tab opens.
            try:
                current_semester = self._fetch_current_semester_registration(
                    username, password
                )
            except PortalAuthenticationError:
                self.clear_session()
                raise
            except UthMaintenanceError as exc:
                self.last_maintenance_notice = exc.notice
                self._write_cache(
                    cached_transcript,
                    username,
                    cached_current_semester,
                    current_semester_checked=True,
                )
                self.last_load_source = "daily_cache"
                return self._normalizer.normalize_transcript(cached_transcript)
            except Exception as exc:
                logger.warning(
                    "Portal current-semester fetch failed: %s; using daily transcript cache",
                    exc,
                )
                self._write_cache(
                    cached_transcript,
                    username,
                    cached_current_semester,
                    current_semester_checked=True,
                )
                self.last_load_source = "daily_cache"
                return self._normalizer.normalize_transcript(cached_transcript)

            self._write_cache(
                cached_transcript,
                username,
                current_semester,
                current_semester_checked=True,
            )
            self.last_load_source = "daily_cache"
            return self._normalize_academic_data(cached_transcript, current_semester)

        try:
            logger.info("Fetching full academic transcript from Portal...")
            raw_transcript = self._portal_client.fetch_full_transcript(username, password)
            self.last_maintenance_notice = None
        except UthMaintenanceError as exc:
            self.last_maintenance_notice = exc.notice
            logger.info(
                "Portal academic transcript unavailable due to UTH maintenance; checking cached transcript"
            )
            if cached_transcript is not None:
                normalized_maint = self._normalize_academic_data(
                    cached_transcript, cached_current_semester
                )
                self.last_load_source = "stale_cache" if normalized_maint else "failed"
                return normalized_maint
            raise
        except PortalAuthenticationError:
            self.clear_session()
            raise
        except Exception as exc:
            logger.warning("Portal academic fetch failed: %s; checking stale cache", exc)
            if cached_transcript is not None:
                logger.info("Falling back to stale academic transcript cache")
                normalized_stale = self._normalize_academic_data(
                    cached_transcript, cached_current_semester
                )
                self.last_load_source = "stale_cache" if normalized_stale else "failed"
                return normalized_stale
            self.last_load_source = "failed"
            return []

        raw_transcript = raw_transcript if isinstance(raw_transcript, list) else []
        current_semester = cached_current_semester
        try:
            current_semester = self._fetch_current_semester_registration(
                username, password
            )
            self.last_maintenance_notice = None
        except PortalAuthenticationError:
            self.clear_session()
            raise
        except UthMaintenanceError as exc:
            self.last_maintenance_notice = exc.notice
            logger.info(
                "Portal current-semester registration unavailable due to UTH maintenance"
            )
            current_semester = cached_current_semester
        except Exception as exc:
            logger.warning("Portal current-semester fetch failed: %s", exc)
            current_semester = cached_current_semester

        if raw_transcript or current_semester is not None or not current_semester_checked:
            cache_transcript = raw_transcript or cached_transcript or []
            self._write_cache(
                cache_transcript,
                username,
                current_semester,
                current_semester_checked=True,
            )

        normalized_live = self._normalize_academic_data(
            raw_transcript or cached_transcript or [], current_semester
        )
        self.last_load_source = "live" if raw_transcript else "live_empty"
        return normalized_live

    def merge_current_semester_courses(
        self,
        semesters: list[SemesterGradeData],
        semester_name: str,
        registered_courses: list[dict[str, Any]],
    ) -> list[SemesterGradeData]:
        """Add the active registration list to the transcript without inventing grades."""
        semester_name = str(semester_name or "").strip()
        raw_courses = [item for item in registered_courses if isinstance(item, dict)]
        if not raw_courses:
            return list(semesters)

        current_name = semester_name or "Học kỳ hiện tại"
        registration = self._normalizer.normalize_semester(
            {
                "id": "current",
                "tenDot": current_name,
                "danhSachMonHoc": raw_courses,
            }
        )

        current_key = _normalized_semester_key(current_name)
        matching_index = next(
            (
                index
                for index, semester in enumerate(semesters)
                if _normalized_semester_key(semester.name) == current_key
            ),
            None,
        )
        transcript_courses = (
            semesters[matching_index].courses if matching_index is not None else []
        )

        merged_courses: list[CourseGradeItem] = []
        for registered in registration.courses:
            graded = next(
                (
                    course
                    for course in transcript_courses
                    if _same_academic_course(registered, course)
                ),
                None,
            )
            merged = (
                replace(
                    registered,
                    course_id=graded.course_id or registered.course_id,
                    course_name=registered.course_name or graded.course_name,
                    credits=registered.credits or graded.credits,
                    process_grade=graded.process_grade,
                    exam_grade=graded.exam_grade,
                    final_grade=graded.final_grade,
                    credit_grade=graded.credit_grade,
                    letter_grade=graded.letter_grade,
                    is_passed=graded.is_passed,
                    is_transferred=graded.is_transferred,
                    eligibility=graded.eligibility,
                    components=graded.components,
                    subject_code=registered.subject_code or graded.subject_code,
                    class_code=graded.class_code,
                    pass_status=graded.pass_status,
                    extra_portal_fields=graded.extra_portal_fields,
                )
                if graded is not None
                else registered
            )
            if not any(_same_academic_course(merged, item) for item in merged_courses):
                merged_courses.append(merged)

        # Preserve grade-only transcript rows as well, in case the enrollment source
        # has already dropped a course that still has recorded results.
        for graded in transcript_courses:
            if not any(_same_academic_course(graded, item) for item in merged_courses):
                merged_courses.append(graded)

        if matching_index is None:
            current_semester = replace(registration, courses=merged_courses)
            return [current_semester, *semesters]

        current_semester = replace(
            semesters[matching_index],
            name=current_name,
            courses=merged_courses,
        )
        remaining = [
            semester for index, semester in enumerate(semesters)
            if index != matching_index
        ]
        return [current_semester, *remaining]

    def merge_registration_semesters_into_moodle_grades(
        self,
        moodle_semesters: list[SemesterGradeData],
        registration_semesters: list[SemesterGradeData],
    ) -> list[SemesterGradeData]:
        """Attach Portal registrations to the Moodle current-term grade fallback."""
        if not moodle_semesters or not registration_semesters:
            return list(moodle_semesters)
        registration = next(
            (semester for semester in registration_semesters if semester.courses), None
        )
        if registration is None:
            return list(moodle_semesters)

        # Older Moodle records do not always encode a term in their shortname.
        # Preserve the legacy current-term fallback only when none of the fetched
        # Moodle semesters has explicit semester metadata.
        if (
            len(moodle_semesters) == 1
            and _normalized_semester_key(moodle_semesters[0].name)
            == _normalized_semester_key("Học kỳ hiện tại")
        ):
            moodle_semesters = [replace(moodle_semesters[0], name=registration.name)]

        raw_courses = [
            {
                "id": course.course_id,
                "maHocPhan": course.subject_code,
                "maLopHocPhan": course.class_code,
                "tenMonHoc": course.course_name,
                "soTinChi": course.credits,
            }
            for course in registration.courses
        ]
        merged = self.merge_current_semester_courses(
            moodle_semesters, registration.name, raw_courses
        )
        historical = [
            semester
            for semester in registration_semesters
            if semester is not registration and self._semester_has_recorded_grades(semester)
        ]
        return [*merged, *historical]

    @staticmethod
    def _semester_has_recorded_grades(semester: SemesterGradeData) -> bool:
        return any(
            course.process_grade is not None
            or course.exam_grade is not None
            or course.final_grade is not None
            or course.credit_grade is not None
            or bool(course.letter_grade.strip())
            or any(component.score is not None for component in course.components)
            for course in semester.courses
        )

    @classmethod
    def has_recorded_grades(cls, semesters: list[SemesterGradeData]) -> bool:
        return any(cls._semester_has_recorded_grades(semester) for semester in semesters)

    def load_credit_progress(
        self,
        username: str = "",
        password: str | None = None,
        force_refresh: bool = False,
    ) -> CreditProgress | None:
        """Loads graduation credit progress (canDat/hienTai); daily cache, stale fallback."""
        username, password = _resolve_credentials(username, password)

        if is_demo_account(username):
            body = self._portal_client.fetch_credit_progress(username, password)
            return parse_credit_progress(body)

        if not username or not password:
            return None

        _, progress_cache_file = self._cache_paths(username)

        cache: dict[str, Any] | None = None
        try:
            if progress_cache_file.exists():
                loaded = SafeFileIO.read_json_safe(progress_cache_file, dict)
                cache = loaded if isinstance(loaded, dict) and loaded else None
        except Exception as exc:
            logger.warning("Failed to read credit progress cache: %s", exc)

        if not force_refresh and cache and cache.get("cached_date") == date.today().isoformat():
            progress = parse_credit_progress(cache.get("body"))
            if progress:
                return progress

        try:
            body = self._portal_client.fetch_credit_progress(username, password)
            self.last_maintenance_notice = None
            progress = parse_credit_progress(body)
            if progress:
                try:
                    self._cache_dir.mkdir(parents=True, exist_ok=True)
                    SafeFileIO.write_json_atomic(
                        progress_cache_file,
                        {"cached_date": date.today().isoformat(), "body": body},
                    )
                except Exception as exc:
                    logger.warning("Failed to write credit progress cache: %s", exc)
                return progress
        except UthMaintenanceError as exc:
            self.last_maintenance_notice = exc.notice
            logger.info("Portal credit progress unavailable due to UTH maintenance")
        except PortalAuthenticationError:
            self.clear_session()
            raise
        except Exception as exc:
            logger.warning("Portal credit progress fetch failed: %s", exc)

        if cache:
            return parse_credit_progress(cache.get("body"))
        return None

    def create_semester_from_moodle_grades(
        self,
        courses_grades: list[dict[str, Any]],
        grade_items: dict[int | str, list[dict[str, Any]]],
    ) -> list[SemesterGradeData]:
        """Convert Moodle grades into semester groups using shortname metadata."""
        if not courses_grades:
            return []

        courses_by_semester: dict[str, list[CourseGradeItem]] = {}
        semester_sort_keys: dict[str, tuple[int, int]] = {}
        has_explicit_semester = False
        for cg in courses_grades:
            if not isinstance(cg, dict):
                continue
            cid = cg.get("courseid") if cg.get("courseid") is not None else (cg.get("id") or 0)
            cname = (
                cg.get("coursename")
                or cg.get("fullname")
                or cg.get("display_name")
                or "Chưa có tên"
            )
            ccode = cg.get("shortname") or cg.get("coursecode") or ""
            parsed_identity = parse_course_identity(str(ccode), str(cname))
            parsed_class_code = parsed_identity.course_code
            semester_label = (
                parsed_identity.semester_label
                if parsed_identity.semester_sort_key != (0, 0)
                else ""
            )
            if semester_label:
                has_explicit_semester = True
                semester_sort_keys[semester_label] = parsed_identity.semester_sort_key
            raw_grade = cg.get("rawgrade") if cg.get("rawgrade") is not None else cg.get("grade")
            final_grade = _safe_moodle_float(raw_grade)

            # Inspect grade items for QT / Thi (keys in fetch_all_grades are str(courseid))
            items: list[dict[str, Any]] = []
            if isinstance(grade_items, dict):
                resolved_items = (
                    grade_items.get(str(cid))
                    if str(cid) in grade_items
                    else grade_items.get(cid, [])
                )
                if isinstance(resolved_items, list):
                    items = resolved_items

            process_grade = None
            exam_grade = None

            for it in items:
                if not isinstance(it, dict):
                    continue
                iname = str(it.get("itemname") or "").lower()
                iraw = (
                    it.get("graderaw")
                    if it.get("graderaw") is not None
                    else it.get("gradeformatted")
                )
                gval = _safe_moodle_float(iraw)
                if gval is None:
                    continue
                if any(k in iname for k in ("quá trình", "qt", "chuyên cần", "thường kỳ", "giữa kỳ")):
                    process_grade = gval
                elif any(k in iname for k in ("thi", "cuối kỳ", "ck", "exam")):
                    exam_grade = gval

            item = CourseGradeItem(
                course_id=str(cid),
                course_code=str(ccode),
                course_name=str(cname),
                credits=0.0,
                process_grade=process_grade,
                exam_grade=exam_grade,
                final_grade=final_grade,
                eligibility=CourseEligibility(
                    status="unknown",
                    reason="Điểm tạm thời từ Moodle (chưa đồng bộ số tín chỉ Portal)",
                ),
                class_code=parsed_class_code,
            )
            courses_by_semester.setdefault(semester_label, []).append(item)

        if not courses_by_semester:
            return []

        if not has_explicit_semester:
            return [
                SemesterGradeData(
                    id=1,
                    name="Học kỳ hiện tại",
                    summary={},
                    courses=courses_by_semester[""],
                )
            ]

        # If metadata is present for only some courses, keep the unclassified
        # rows separate so they cannot silently receive a grade from another term.
        if "" in courses_by_semester:
            courses_by_semester["Khác"] = courses_by_semester.pop("")
            semester_sort_keys["Khác"] = (0, 0)

        semester_labels = sorted(
            courses_by_semester,
            key=lambda label: semester_sort_keys.get(label, (0, 0)),
            reverse=True,
        )
        return [
            SemesterGradeData(
                id=index,
                name=label,
                summary={},
                courses=courses_by_semester[label],
            )
            for index, label in enumerate(semester_labels, start=1)
        ]

    def get_radar_profiles(
        self,
        semesters: list[SemesterGradeData],
    ) -> list[RadarProfile]:
        """Computes RadarProfiles for all semesters, linking each to its chronologically previous semester."""
        if not semesters:
            return []

        profiles: list[RadarProfile] = []
        for i, sem in enumerate(semesters):
            prev_sem = semesters[i + 1] if i + 1 < len(semesters) else None
            profile = calculate_radar_profile(sem, previous_semester=prev_sem)
            profiles.append(profile)
        return profiles
