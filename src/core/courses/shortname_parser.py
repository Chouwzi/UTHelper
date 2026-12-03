"""Parse UTH Moodle shortnames, fullnames, and teacher/Meet metadata."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import Iterable, Optional

from bs4 import BeautifulSoup, CData, NavigableString

from core.html_compat import BS4_PARSER

_PROGRAM_RE = re.compile(r"^\[(?P<prog>[A-Za-z0-9_-]{2,10})\]_")
_SEMESTER_LONG_RE = re.compile(
    r"(?:^|(?<=[_\s\[-]))(?P<term>HK(?:I{1,3}|H|HE|3))[-_\s]*(?P<y1>20\d{2})[-–](?P<y2>20\d{2})(?=$|[_\s\]-])",
    re.IGNORECASE,
)
_SEMESTER_COMPACT_RE = re.compile(
    r"(?:^|(?<=[\[\s_-]))(?P<term>HK(?:I{1,3}|H|HE|3))[-_\s]*(?P<y1>\d{2})(?P<sep>[-–]?)(?P<y2>\d{2})(?=$|[\]\s_-])",
    re.IGNORECASE,
)
_CODE_RE = re.compile(r"(?<!\d)(\d{10,14})(?!\d)")
_SHORT_NUMERIC_CODE_RE = re.compile(r"(?<!\d)(\d{8,9})(?!\d)")
_ALNUM_THNN_CODE_RE = re.compile(
    r"(?<![A-Za-z0-9])(?!HK(?:I{1,3}|H|HE|3)\d)([A-Z]{2,4}\d{4,6})(?![A-Za-z0-9])"
)
_TRAILING_CAMPUS_RE = re.compile(
    r"\s*-\s*(?:CNS_CS\d|HTHN_[A-Z0-9]+|HOI TRUONG [A-Z0-9]+|CS\d)\s*$",
    re.IGNORECASE,
)
_BRACKET_PREFIX_RE = re.compile(r"^(?:\[[^\]]+\]\s*[-–_]?\s*)+")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(r"(?<!\d)(0\d{2,3}[ .\-]?\d{3,4}[ .\-]?\d{3,4})(?!\d)")
_TEACHER_RE = re.compile(
    r"(?:Giảng[ \t]*viên|GV(?:[ \t]*phụ[ \t]*trách)?)[ \t]*[:\-][ \t]*([^\n\r(;,\|]{3,60})",
    re.IGNORECASE,
)
_TEACHER_TRAILING_MARKER_RE = re.compile(
    r"(?:\s+[-–]\s*(?:E-?mail|SĐT|SDT|ĐT|DĐ|Điện\s*thoại|Phone|Tel|Link(?:\s*học(?:\s*online)?)?|Meet|Zoom)\b"
    r"|\s+(?:E-?mail|SĐT|SDT|ĐT|DĐ|Điện\s*thoại|Phone|Tel|Link(?:\s*học(?:\s*online)?)?)\s*[:\-]).*$",
    re.IGNORECASE,
)
_MEET_URL_RE = re.compile(
    r"https://(?:meet\.google\.com|(?:[a-z0-9-]+\.)*zoom\.us|teams\.microsoft\.com)/[^\s\"'<>]+",
    re.IGNORECASE,
)
_ANY_URL_RE = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)
_URL_TRAILING_PUNCT = ".,;:!?)]}"
_BLOCK_TAGS = (
    "p",
    "div",
    "li",
    "tr",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "blockquote",
    "dt",
    "dd",
    "section",
    "article",
)

_TERM_ORDER = {"HKI": 3, "HKII": 2, "HKIII": 1, "HKH": 1, "HKHE": 1, "HK3": 1}
_TERM_DISPLAY = {
    "HKI": "HKI",
    "HKII": "HKII",
    "HKIII": "HK Hè",
    "HKH": "HK Hè",
    "HKHE": "HK Hè",
    "HK3": "HK Hè",
}


@dataclass(frozen=True, slots=True)
class ParsedCourseIdentity:
    """Normalized identity fields extracted from a course shortname and fullname."""

    display_name: str
    course_code: str
    semester_label: str
    semester_sort_key: tuple[int, int]
    program_tag: str


@dataclass(frozen=True, slots=True)
class TeacherContactInfo:
    """Lecturer contact details and online meeting link parsed from course HTML."""

    teacher_name: str = ""
    teacher_email: str = ""
    teacher_phone: str = ""
    meet_url: str = ""


def _normalize_term(raw_term: str, y1: int, y2: int) -> tuple[str, tuple[int, int]]:
    upper = raw_term.upper()
    label_term = _TERM_DISPLAY.get(upper, upper)
    order = _TERM_ORDER.get(upper, 0)
    return f"{label_term} {y1}-{y2}", (y1, order)


def _find_valid_semester_match(
    pattern: re.Pattern[str], text: str, *, year_offset: int
) -> Optional[tuple[re.Match[str], str, tuple[int, int]]]:
    for match in pattern.finditer(text):
        raw_y1 = match.group("y1")
        raw_y2 = match.group("y2")
        if year_offset == 2000 and not match.groupdict().get("sep") and raw_y1 in {"19", "20"}:
            # Reject bare 4-digit calendar years such as [HKI 2021] or [HKI 1999] without a separator.
            continue
        y1 = year_offset + int(raw_y1)
        y2 = year_offset + int(raw_y2)
        # Academic years always span consecutive calendar years; rejects single 4-digit years like 2026 -> 20-26.
        if y2 != y1 + 1:
            continue
        label, sort_key = _normalize_term(match.group("term"), y1, y2)
        return match, label, sort_key
    return None


def _extract_display_name_from_short(
    without_prog: str, sem_match: re.Match[str], course_code: str
) -> str:
    remainder = f"{without_prog[:sem_match.start()]} {without_prog[sem_match.end():]}"
    remainder = re.sub(r"\[\s*\]", " ", remainder)
    if course_code:
        remainder = re.sub(rf"\[?{re.escape(course_code)}\]?", " ", remainder)
    return re.sub(r"\s+", " ", remainder.replace("_", " ")).strip(" -–_")


def _extract_course_code(short: str, full: str) -> str:
    for pattern in (_CODE_RE, _SHORT_NUMERIC_CODE_RE, _ALNUM_THNN_CODE_RE):
        match = pattern.search(short) or pattern.search(full)
        if match:
            return match.group(1)
    return ""


def parse_course_identity(
    shortname: str,
    fullname: str,
    *,
    coursecategory: str = "",
) -> ParsedCourseIdentity:
    """Extract clean display name, course code, semester metadata, and program tag."""
    short = html.unescape(shortname or "").strip()
    full = html.unescape(fullname or "").strip()
    category = html.unescape(coursecategory or "").strip()

    prog_match = _PROGRAM_RE.match(short)
    program_tag = prog_match.group("prog").upper() if prog_match else ""
    short_without_prog = _PROGRAM_RE.sub("", short, count=1) if prog_match else short

    semester_label = "Khác"
    semester_sort_key = (0, 0)
    short_long = _find_valid_semester_match(_SEMESTER_LONG_RE, short_without_prog, year_offset=0)
    sem_found = (
        short_long
        or _find_valid_semester_match(_SEMESTER_LONG_RE, full, year_offset=0)
        or _find_valid_semester_match(_SEMESTER_COMPACT_RE, short, year_offset=2000)
        or _find_valid_semester_match(_SEMESTER_COMPACT_RE, full, year_offset=2000)
    )
    if sem_found is None and category:
        sem_found = (
            _find_valid_semester_match(_SEMESTER_LONG_RE, category, year_offset=0)
            or _find_valid_semester_match(_SEMESTER_COMPACT_RE, category, year_offset=2000)
        )
    if sem_found:
        _, semester_label, semester_sort_key = sem_found

    course_code = _extract_course_code(short, full)

    # Prefer structured segment from UTH shortname when it contains a valid long semester span.
    display_name = ""
    if "_" in short and short_long:
        display_name = _extract_display_name_from_short(
            short_without_prog, short_long[0], course_code
        )

    if not display_name:
        cleaned = _BRACKET_PREFIX_RE.sub("", full)
        if course_code:
            cleaned = cleaned.replace(f"[{course_code}]", "")
            cleaned = re.sub(
                rf"(?<![A-Za-z0-9]){re.escape(course_code)}(?![A-Za-z0-9])",
                "",
                cleaned,
            )
        cleaned = _TRAILING_CAMPUS_RE.sub("", cleaned)
        cleaned = re.sub(r"\s+[-–](?:\s*[-–])*\s+", " - ", cleaned)
        cleaned = re.sub(r"\s{2,}", " ", cleaned)
        cleaned = re.sub(r"^[\s\-–_]+|[\s\-–_]+$", "", cleaned)
        display_name = cleaned or full or short

    return ParsedCourseIdentity(
        display_name=display_name,
        course_code=course_code,
        semester_label=semester_label,
        semester_sort_key=semester_sort_key,
        program_tag=program_tag,
    )


def _soup_to_lines(soup: BeautifulSoup) -> str:
    """Convert parsed HTML to newline-delimited block text without splitting inline tags."""
    # Collapse source formatting newlines inside content text nodes before adding block breaks.
    for node in list(soup.descendants):
        node_type = type(node)
        if node_type is NavigableString or node_type is CData:
            raw = str(node)
            normalized = re.sub(r"\s+", " ", raw)
            if normalized != raw:
                node.replace_with(
                    CData(normalized) if node_type is CData else NavigableString(normalized)
                )

    for br in soup.find_all("br"):
        br.replace_with("\n")
    for tag in soup.find_all(_BLOCK_TAGS):
        tag.insert_before("\n")
        tag.insert_after("\n")
    for cell in soup.find_all(("td", "th")):
        cell.insert_after(" ")
    raw_text = soup.get_text()
    lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in raw_text.splitlines()]
    return "\n".join(line for line in lines if line)


_PORTAL_SEM_RE = re.compile(
    r"(?:học\s*kỳ|hoc\s*ky|hk)\s*(?P<term>1|2|3|i{1,3}|hè|he|h)\D*(?P<y1>20\d{2})\s*[-–/]\s*(?P<y2>20\d{2})",
    re.IGNORECASE,
)


def parse_portal_semester_label(ten_dot: str) -> tuple[str, tuple[int, int]]:
    """Convert a UTH Portal semester string (e.g. 'Học kỳ 1 năm học 2026-2027') to ('HKI 2026-2027', (2026, 3))."""
    raw = html.unescape(str(ten_dot or "")).strip()
    if not raw:
        return ("", (0, 0))
    m = _PORTAL_SEM_RE.search(raw)
    if m:
        y1 = int(m.group("y1"))
        y2 = int(m.group("y2"))
        t = m.group("term").strip().upper()
        if t in {"1", "I"}:
            norm_t = "HKI"
        elif t in {"2", "II"}:
            norm_t = "HKII"
        else:
            norm_t = "HKH"
        return _normalize_term(norm_t, y1, y2)
    direct = _find_valid_semester_match(_SEMESTER_LONG_RE, raw, year_offset=0)
    if direct:
        return (direct[1], direct[2])
    return ("", (0, 0))


def extract_teacher_and_meet_info(html_fragments: Iterable[str]) -> TeacherContactInfo:
    """Scan Moodle HTML fragments for teacher name, email, phone, and meeting URL."""
    teacher_name = ""
    teacher_email = ""
    teacher_phone = ""
    meet_url = ""

    for fragment in html_fragments:
        if not fragment:
            continue
        soup = BeautifulSoup(fragment, BS4_PARSER)
        for tag in soup.find_all(("style", "script", "noscript", "template")):
            tag.decompose()
        for anchor in soup.find_all("a", href=True):
            href = str(anchor["href"]).strip()
            if not meet_url and _MEET_URL_RE.match(href):
                meet_url = href
            elif not teacher_email and href.lower().startswith("mailto:"):
                candidate = href[7:].split("?", 1)[0].strip()
                m_mailto = _EMAIL_RE.search(candidate)
                if m_mailto:
                    teacher_email = m_mailto.group(0)

        text = _soup_to_lines(soup)
        non_url_text = _ANY_URL_RE.sub(" ", text)

        if not teacher_name:
            m_teacher = _TEACHER_RE.search(non_url_text)
            if m_teacher:
                raw_name = _TEACHER_TRAILING_MARKER_RE.sub("", m_teacher.group(1))
                teacher_name = raw_name.strip(" .;-:")
        if not teacher_email:
            m_email = _EMAIL_RE.search(text)
            if m_email:
                teacher_email = m_email.group(0)
        if not teacher_phone:
            for m_phone in _PHONE_RE.finditer(non_url_text):
                digits = re.sub(r"\D", "", m_phone.group(1))
                if 10 <= len(digits) <= 11:
                    teacher_phone = digits
                    break
        if not meet_url:
            m_meet = _MEET_URL_RE.search(text)
            if m_meet:
                meet_url = m_meet.group(0).rstrip(_URL_TRAILING_PUNCT)

    return TeacherContactInfo(
        teacher_name=teacher_name,
        teacher_email=teacher_email,
        teacher_phone=teacher_phone,
        meet_url=meet_url,
    )
