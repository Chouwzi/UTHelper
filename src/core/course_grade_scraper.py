"""Unified Moodle 4.3 / 4.5 gradebook HTML parsers (user-grade & overview-grade).

Handles both ``/grade/report/user/index.php?id=<course_id>`` (``table.user-grade``)
and ``/grade/report/overview/index.php`` (``table#overview-grade``) across
``courses.ut.edu.vn`` (Moodle 4.3) and ``thnn.ut.edu.vn`` (Moodle 4.5).

Pure core module — zero imports from ``config``, ``platform_utils``, ``gui``,
or ``core.ws_functions``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import html as _html
import logging
import re
from typing import Any, List, Optional
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup

from core.courses.models import CourseGradeItem
from core.html_compat import BS4_PARSER
from core.security import HTMLSanitizer

logger = logging.getLogger(__name__)

_EMPTY = frozenset({"", "-", "\u2013", "\u2014"})
_ROW_ID_RE = re.compile(r"^row_(\d+)(?:_\d+)?$")
_MOD_URL_RE = re.compile(r"/mod/([a-z0-9_]+)/", re.IGNORECASE)
_DECIMAL_COMMA_RE = re.compile(r"(?<=\d),(?=\d)")
_HTML_ENTITY_SEMI_RE = re.compile(r"&(?:#\d+|#x[0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]+);")

_GRADE_CELL_NOISE_SELECTOR = (
    ".action-menu, .moodle-actionmenu, .gradestatus, "
    ".accesshide, .sr-only, .visually-hidden"
)
_ITEMNAME_NOISE_SELECTOR = (
    "span.d-block.text-uppercase.small, span.dimmed_text, "
    ".action-menu, .moodle-actionmenu, .accesshide, .sr-only, .visually-hidden"
)
_UNGRADED_CELL_CLASSES = frozenset({"datesubmitted", "gradingerror"})


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("\xa0", " ")).strip()


def _normalize_numeric_text(text: str) -> str:
    cleaned = _clean(text)
    if cleaned in _EMPTY:
        return ""
    return _DECIMAL_COMMA_RE.sub(".", cleaned)


def _unescape_url(url: str) -> str:
    return _HTML_ENTITY_SEMI_RE.sub(lambda m: _html.unescape(m.group(0)), url or "")


def _parse_float(text: str) -> Optional[float]:
    normalized = _DECIMAL_COMMA_RE.sub(".", text or "")
    m = re.search(r"-?\d+(?:\.\d+)?", normalized)
    if not m:
        return None
    try:
        return float(m.group(0))
    except ValueError:
        return None


@dataclass
class GradeRow:
    """Normalized single gradebook row from ``table.user-grade``."""

    name: str
    grade: str = ""  # normalized text, e.g. "6.50" or "" when ungraded
    percentage: str = ""  # normalized text, e.g. "65.00 %"
    grade_value: Optional[float] = None
    percentage_value: Optional[float] = None
    is_attendance: bool = False
    url: str = ""
    item_id: int = 0
    item_module: str = ""
    range_text: str = ""
    weight: str = ""
    feedback_html: str = ""
    is_course_total: bool = False
    is_category: bool = False


@dataclass(frozen=True, slots=True)
class OverviewCourseGrade:
    """Single course row parsed from ``table#overview-grade``."""

    course_id: int
    course_name: str
    grade: str = ""
    grade_value: Optional[float] = None
    url: str = ""


@dataclass
class CourseGradeReport:
    """Parsed gradebook report for a single course."""

    course_id: int
    rows: List[GradeRow] = field(default_factory=list)

    @property
    def attendance(self) -> Optional[GradeRow]:
        return next((r for r in self.rows if r.is_attendance), None)

    def to_course_grade_items(self) -> list[CourseGradeItem]:
        """Convert parsed rows to ``CourseGradeItem`` DTOs for Courses tab / Grade popup."""
        items: list[CourseGradeItem] = []
        for idx, row in enumerate(self.rows):
            mod = row.item_module
            if not mod:
                if row.is_course_total:
                    mod = "course"
                elif row.is_category:
                    mod = "category"
                else:
                    mod = "mod"
            items.append(
                CourseGradeItem(
                    id=row.item_id if row.item_id > 0 else idx + 1,
                    item_name=row.name,
                    item_module=mod,
                    grade_formatted=row.grade or "-",
                    range_formatted=row.range_text,
                    percentage=row.percentage,
                    weight=row.weight,
                    feedback_html=row.feedback_html,
                )
            )
        return items


def _cell(tr: Any, kind: str) -> Any:
    """Find ``td`` by ``column-<kind>`` class or ``headers`` attribute ``<kind><id>``."""
    td = tr.find("td", class_=lambda c: c and f"column-{kind}" in (c if isinstance(c, list) else str(c).split()))
    if td is not None:
        return td
    return tr.find("td", attrs={"headers": re.compile(rf"\b{kind}\d+\b")})


def _strip_nodes(node: Any, selector: str) -> None:
    for el in list(node.select(selector)):
        if not getattr(el, "decomposed", False):
            el.decompose()


def _extract_clean_item_name(name_cell: Any) -> str:
    """Extract item title from ``.rowtitle`` / ``a.gradeitemheader`` without uppercase type noise."""
    title_el = (
        name_cell.select_one(".rowtitle")
        or name_cell.select_one("a.gradeitemheader")
        or name_cell.select_one("a")
    )
    if title_el is not None:
        _strip_nodes(title_el, _ITEMNAME_NOISE_SELECTOR)
        text = _clean(title_el.get_text(" "))
        if text:
            return text
    _strip_nodes(name_cell, _ITEMNAME_NOISE_SELECTOR)
    return _clean(name_cell.get_text(" "))


def _classify_row_kind(
    name_cell: Any,
    tr: Any,
    *,
    allow_tr_legacy_fallback: bool,
) -> tuple[bool, bool]:
    """Return ``(is_course_total, is_category)`` strictly language-independently."""
    if name_cell.select_one("div.courseitem") is not None:
        return True, False
    if name_cell.select_one("div.categoryitem") is not None:
        return False, True
    if name_cell.select_one("div.item") is not None:
        return False, False

    th_classes = {str(c).lower() for c in (name_cell.get("class") or [])}
    if "baggb" in th_classes or "baggt" in th_classes:
        if "level1" in th_classes:
            return True, False
        return False, True

    if allow_tr_legacy_fallback:
        tr_classes = {str(c).lower() for c in (tr.get("class") or [])}
        if "baggt" in tr_classes or "baggb" in tr_classes:
            if "level1" in tr_classes:
                return True, False
            return False, True

    return False, False


def _extract_grade_cell(grade_td: Any) -> tuple[str, Optional[float]]:
    if grade_td is None:
        return "", None
    td_classes = {str(c).lower() for c in (grade_td.get("class") or [])}
    if td_classes & _UNGRADED_CELL_CLASSES:
        return "", None
    if grade_td.select_one(".datesubmitted, .gradingerror") is not None:
        return "", None
    _strip_nodes(grade_td, _GRADE_CELL_NOISE_SELECTOR)
    grade_text = _normalize_numeric_text(grade_td.get_text(" "))
    if not grade_text:
        return "", None
    return grade_text, _parse_float(grade_text)


def parse_course_grade_report(html: str, course_id: int = 0) -> CourseGradeReport:
    """Parse ``table.user-grade`` across Moodle 4.3 (courses) and Moodle 4.5 (thnn)."""
    soup = BeautifulSoup(html or "", BS4_PARSER)
    report = CourseGradeReport(course_id=course_id)

    table = soup.select_one("table.user-grade")
    if table is None:
        return report

    tbody_rows = table.select("tbody tr")
    if not tbody_rows:
        return report

    # Real Moodle 4.3/4.5 & DemoSandbox rows carry th[id^="row_"].
    has_row_ids = any(
        tr.find("th", id=_ROW_ID_RE) is not None for tr in tbody_rows
    )

    for idx, tr in enumerate(tbody_rows):
        row_id_num = 0
        if has_row_ids:
            name_cell = tr.find("th", id=_ROW_ID_RE)
            if name_cell is None:
                continue
            m_id = _ROW_ID_RE.match(str(name_cell.get("id") or ""))
            if m_id:
                row_id_num = int(m_id.group(1))
        else:
            name_cell = tr.select_one("th.column-itemname, td.column-itemname")
            if name_cell is None:
                continue
            cell_classes = {str(c).lower() for c in (name_cell.get("class") or [])}
            if "category" in cell_classes and name_cell.select_one(
                "div.courseitem, div.categoryitem, div.item"
            ) is None:
                continue

        # Classify BEFORE stripping tags inside name_cell
        is_course_total, is_category = _classify_row_kind(
            name_cell,
            tr,
            allow_tr_legacy_fallback=not has_row_ids,
        )

        link = name_cell.select_one("a.gradeitemheader") or name_cell.select_one("a")
        href = _unescape_url(str(link.get("href") or "")).strip() if link is not None else ""
        img = name_cell.find("img", class_="itemicon")
        icon_alt = (img.get("alt") or "") if img is not None else ""

        name = _extract_clean_item_name(name_cell)
        if not name:
            continue

        grade_td = _cell(tr, "grade")
        pct_td = _cell(tr, "percentage")
        range_td = _cell(tr, "range")
        weight_td = _cell(tr, "weight")
        feedback_td = _cell(tr, "feedback")

        grade, grade_value = _extract_grade_cell(grade_td)

        pct = ""
        if pct_td is not None:
            _strip_nodes(pct_td, _GRADE_CELL_NOISE_SELECTOR)
            pct = _normalize_numeric_text(pct_td.get_text(" "))

        range_text = ""
        if range_td is not None:
            _strip_nodes(range_td, _GRADE_CELL_NOISE_SELECTOR)
            range_text = _normalize_numeric_text(range_td.get_text(" "))

        weight = ""
        if weight_td is not None:
            _strip_nodes(weight_td, _GRADE_CELL_NOISE_SELECTOR)
            weight = _normalize_numeric_text(weight_td.get_text(" "))

        feedback_html = ""
        if feedback_td is not None:
            _strip_nodes(feedback_td, _GRADE_CELL_NOISE_SELECTOR)
            fb_text = _clean(feedback_td.get_text(" "))
            if fb_text and fb_text not in _EMPTY:
                feedback_html = HTMLSanitizer.sanitize(str(feedback_td))

        if not has_row_ids and not is_course_total and not any(
            (grade, range_text, pct, weight, feedback_html)
        ):
            continue

        is_att = (
            "/mod/attendance/" in href.lower()
            or "điểm danh" in icon_alt.lower()
            or "attendance" in icon_alt.lower()
        )

        if is_course_total:
            item_module = "course"
        elif is_category:
            item_module = "category"
        else:
            m_mod = _MOD_URL_RE.search(href)
            item_module = m_mod.group(1).lower() if m_mod else "mod"

        report.rows.append(
            GradeRow(
                name=name,
                grade=grade,
                percentage=pct,
                grade_value=grade_value,
                percentage_value=_parse_float(pct),
                is_attendance=is_att,
                url=href,
                item_id=row_id_num if row_id_num > 0 else idx + 1,
                item_module=item_module,
                range_text=range_text,
                weight=weight,
                feedback_html=feedback_html,
                is_course_total=is_course_total,
                is_category=is_category,
            )
        )
    return report


def parse_overview_grade_report(html: str) -> list[OverviewCourseGrade]:
    """Parse ``table#overview-grade`` from ``/grade/report/overview/index.php``.

    Strictly scoped to ``table#overview-grade`` (ignores teacher tables), skips
    ``tr.emptyrow``, and matches both ``course/user.php`` and ``grade/report/user`` links.
    """
    soup = BeautifulSoup(html or "", BS4_PARSER)
    table = soup.select_one("table#overview-grade")
    if table is None:
        return []

    results: list[OverviewCourseGrade] = []
    seen_ids: set[int] = set()

    for tr in table.select("tbody tr"):
        tr_classes = {str(c).lower() for c in (tr.get("class") or [])}
        if "emptyrow" in tr_classes:
            continue

        link = tr.select_one(
            "a[href*='course/user.php'], a[href*='grade/report/user']"
        )
        if link is None:
            continue

        href = _unescape_url(str(link.get("href") or "")).strip()
        qs = parse_qs(urlsplit(href).query)
        raw_id = (qs.get("id") or [""])[0]
        try:
            course_id = int(raw_id)
        except ValueError:
            continue
        if course_id <= 0 or course_id in seen_ids:
            continue

        course_name = _clean(link.get_text(" ")) or f"Course {course_id}"

        grade_td = tr.select_one("td.c1")
        if grade_td is None:
            tds = tr.find_all("td")
            if len(tds) >= 2:
                grade_td = tds[1]

        grade_text = ""
        grade_val: Optional[float] = None
        if grade_td is not None:
            _strip_nodes(grade_td, _GRADE_CELL_NOISE_SELECTOR)
            grade_text = _normalize_numeric_text(grade_td.get_text(" "))
            if grade_text:
                grade_val = _parse_float(grade_text)

        seen_ids.add(course_id)
        results.append(
            OverviewCourseGrade(
                course_id=course_id,
                course_name=course_name,
                grade=grade_text,
                grade_value=grade_val,
                url=href,
            )
        )

    return results
