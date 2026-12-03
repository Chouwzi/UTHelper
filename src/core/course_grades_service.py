"""Lấy các môn đang học + điểm/chuyên cần.

Ưu tiên cào HTML grade report (/grade/report/user/index.php?id=<id>).
Nếu không đăng nhập session được (thiếu mật khẩu, SSO...), dùng Web Service
``gradereport_user_get_grade_items`` làm phương án dự phòng (cùng dữ liệu).
"""
from __future__ import annotations

import html as _html
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, List, Optional

from core.course_grade_scraper import (
    CourseGradeReport,
    GradeRow,
    _parse_float,
    parse_course_grade_report,
)

logger = logging.getLogger(__name__)

_EMPTY = {"", "-", "\u2013", "\u2014"}


@dataclass
class CourseWithGrades:
    course_id: int
    name: str
    shortname: str = ""
    report: Optional[CourseGradeReport] = None
    error: bool = False
    error_detail: str = ""
    source: str = ""  # "web" | "ws"


def _txt(value: Any) -> str:
    text = re.sub(r"<[^>]+>", "", _html.unescape(str(value or ""))).replace("\xa0", " ").strip()
    return "" if text in _EMPTY else text


def report_from_ws_items(course_id: int, items: list[dict]) -> CourseGradeReport:
    """Chuyển gradeitems của WS thành CourseGradeReport (cùng dữ liệu với trang web)."""
    report = CourseGradeReport(course_id=course_id)
    for it in items or []:
        if not isinstance(it, dict):
            continue
        itype = str(it.get("itemtype") or "")
        module = str(it.get("itemmodule") or "")
        name = _txt(it.get("itemname"))
        if not name:
            name = "Course total" if itype == "course" else ("Grade item" if itype == "category" else "")
        if not name:
            continue
        grade = _txt(it.get("gradeformatted"))
        pct = _txt(it.get("percentageformatted"))
        report.rows.append(GradeRow(
            name=name, grade=grade, percentage=pct,
            grade_value=_parse_float(grade), percentage_value=_parse_float(pct),
            is_attendance=(module == "attendance"),
        ))
    return report


def _fetch_inprogress_courses_via_ajax(client: Any) -> list[dict]:
    """Fetch ``inprogress`` enrolled courses via Moodle AJAX when WS is disabled."""
    if client is None or not callable(getattr(client, "call_ajax_api", None)):
        return []
    gen = int(getattr(client, "_session_generation", 0) or 0)
    try:
        res = client.call_ajax_api(
            "core_course_get_enrolled_courses_by_timeline_classification",
            classification="inprogress",
            limit=0,
            offset=0,
            sort="fullname",
        )
        if isinstance(res, dict) and res.get("error"):
            err_text = f"{res.get('errorcode') or ''} {res.get('message') or ''}".lower()
            if any(
                tok in err_text
                for tok in ("requirelogin", "invalidsesskey", "sessionipnomatch2", "sesskey")
            ):
                login_fn = getattr(client, "login_session", None)
                if callable(login_fn):
                    try:
                        ok_login = bool(login_fn(stale_generation=gen))
                    except TypeError:
                        ok_login = bool(login_fn(force=True))
                    if ok_login:
                        res = client.call_ajax_api(
                            "core_course_get_enrolled_courses_by_timeline_classification",
                            classification="inprogress",
                            limit=0,
                            offset=0,
                            sort="fullname",
                        )
        if not isinstance(res, dict) or res.get("error"):
            return []
        data = res.get("data")
        courses = data.get("courses") if isinstance(data, dict) else None
        return [c for c in courses if isinstance(c, dict)] if isinstance(courses, list) else []
    except Exception as exc:
        logger.warning("AJAX inprogress courses fetch failed: %s", exc)
        return []


def fetch_current_courses_with_grades(orchestrator: Any, max_workers: int = 4) -> List[CourseWithGrades]:
    """Danh sách môn đang học (Moodle 'inprogress') kèm bảng điểm."""
    service = getattr(orchestrator, "moodle_service", None)
    client = getattr(orchestrator, "client", None)
    ws_gate = getattr(client, "ws_gate", None) if client is not None else None
    origin = str(getattr(client, "moodle_site_origin", "") or "").strip() if client is not None else ""
    ws_available = (
        ws_gate is None or not origin or bool(ws_gate.is_ws_available(origin))
    )

    raw: list[dict] = []
    if not ws_available and client is not None:
        raw = _fetch_inprogress_courses_via_ajax(client)
    elif service is not None:
        raw = service.get_enrolled_courses("inprogress") or []
        if not raw and client is not None:
            raw = _fetch_inprogress_courses_via_ajax(client)

    courses: list[CourseWithGrades] = []
    for c in raw:
        try:
            cid = int(c.get("id"))
        except (TypeError, ValueError):
            continue
        courses.append(CourseWithGrades(
            course_id=cid,
            name=_html.unescape(str(c.get("fullname") or c.get("shortname") or f"Môn {cid}")),
            shortname=str(c.get("shortname") or ""),
        ))
    if not courses:
        return []

    userid_holder: dict[str, Optional[int]] = {}

    def get_userid() -> Optional[int]:
        if "v" not in userid_holder:
            try:
                userid_holder["v"] = service.get_current_user_id() if service is not None else None
            except Exception:
                userid_holder["v"] = None
        return userid_holder["v"]

    def work(item: CourseWithGrades) -> CourseWithGrades:
        html_text = None
        try:
            if service is not None and callable(getattr(service, "fetch_grade_report_html", None)):
                html_text = service.fetch_grade_report_html(item.course_id)
            elif client is not None and callable(getattr(client, "open_session_url", None)) and origin:
                _furl, body, redirected = client.open_session_url(
                    f"{origin.rstrip('/')}/grade/report/user/index.php?id={item.course_id}"
                )
                if not redirected and body:
                    html_text = body
        except Exception as exc:  # không để một môn làm hỏng cả danh sách
            logger.warning("Grade report web lỗi (môn %s): %s", item.course_id, exc)
        web_reason = getattr(service, "last_grade_report_error", "") if service is not None else ""
        if html_text is not None:
            item.report = parse_course_grade_report(html_text, item.course_id)
            item.source = "web"
            if item.report.rows:
                return item
            web_reason = "no_rows_in_html"

        # Dự phòng: Web Service (chỉ khi WS khả dụng)
        if ws_available and service is not None:
            uid = get_userid()
            if uid:
                try:
                    ws_items = service.get_grade_items(item.course_id, uid)
                except Exception as exc:
                    ws_items = None
                    web_reason = f"{web_reason}; ws:{exc}"
                if ws_items:
                    item.report = report_from_ws_items(item.course_id, ws_items)
                    item.source = "ws"
                    return item
                if ws_items is not None and item.report is None:
                    item.report = CourseGradeReport(course_id=item.course_id)
                    item.source = "ws"
                    return item
        if item.report is None:
            item.error = True
            item.error_detail = web_reason or "unknown"
            logger.warning("Không lấy được điểm môn %s: %s", item.course_id, item.error_detail)
        return item

    effective_workers = 1 if not ws_available else max(1, int(max_workers or 1))
    if effective_workers == 1:
        return [work(c) for c in courses]
    with ThreadPoolExecutor(max_workers=effective_workers) as pool:
        return list(pool.map(work, courses))
