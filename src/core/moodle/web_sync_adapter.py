"""Pure DI dual-site Tier-1/Tier-2 Web/AJAX sync adapter for Moodle 4.3 & 4.5.

Strictly zero imports from ``config``, ``platform_utils``, ``gui``, or ``core.ws_functions``.
Handles both ``courses.ut.edu.vn`` (Moodle 4.3 ``edly``) and ``thnn.ut.edu.vn`` (Moodle 4.5 ``edly``)
when ``$CFG->enablewebservices = 0``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import html as _html
import logging
import re
from typing import Any, Callable, Mapping, Sequence
import urllib.parse

from bs4 import BeautifulSoup

from core.activity_status import (
    COMPLETED_SUBMISSION_STATUSES,
    normalize_submission_status,
    prefer_known_submission_status,
)
from core.activity_time_policy import ActivityTimePolicy
from core.moodle.capability_gate import SystemClock, normalize_origin
from core.moodle.ports import ClockPort, MoodleTransportPort

logger = logging.getLogger(__name__)

_COURSE_DB_QUERY_LIMIT = 1000
_ACTION_EVENTS_PAGE_LIMIT = 50
_MAX_PAGINATION_PAGES = 10
_UPDATE_FILTER = ["configuration", "completion", "gradeitems"]

_EMPTY_GRADE_MARKERS = frozenset({"", "-", "–", "—", "n/a", "chưa chấm", "not graded"})

_MODULE_TYPE_MAP: dict[str, str] = {
    "assign": "assignment",
    "quiz": "quiz",
    "attendance": "attendance",
    "scorm": "quiz",
    "lesson": "quiz",
    "groupselect": "deadline",
    "googlemeet": "other",
}

_DEFER_ERROR_CODES = frozenset({"quiz_session_active", "maintenance"})

_ASSIGN_STATUS_CLASS_MAP: tuple[tuple[str, str], ...] = (
    ("submissiongraded", "graded"),
    ("submissionstatussubmitted", "submitted"),
    ("submissionstatusdraft", "draft"),
    ("submissionstatusreopened", "not_submitted"),
)

_QUIZ_STATE_HEADERS = frozenset({"state", "status", "trạng thái"})
_QUIZ_GRADE_HEADERS = frozenset({"grade", "điểm", "marks", "kết quả"})
_ASSIGN_SUBMISSION_STATUS_HEADERS = frozenset(
    {
        "submission status",
        "trạng thái bài nộp",
        "trạng thái nộp bài",
    }
)
_ASSIGN_IGNORED_STATUS_ROWS = frozenset(
    {
        "file submissions",
        "bài nộp",
        "nộp tập tin",
        "nộp tệp tin",
        "các tệp đã nộp",
        "tập tin đã nộp",
        "tệp tin đã nộp",
        "file nộp",
        "online text",
        "văn bản trực tuyến",
        "submission comments",
        "nhận xét bài nộp",
        "bình luận bài nộp",
        "đăng tải các bình luận.",
    }
)
_ACTIVITY_DATE_DEADLINE_TOKENS = (
    "due",
    "closed",
    "closes",
    "đến hạn",
    "tới hạn",
    "hạn chót",
    "đóng",
    "kết thúc",
)


def _is_non_metadata_assign_row(key_cf: str, td: Any) -> bool:
    """Exclude file-submission, online-text, and comment widgets from status_data."""
    if key_cf in _ASSIGN_IGNORED_STATUS_ROWS:
        return True
    if td.select_one(
        "a[href*='/assignsubmission_file/submission_files/'], "
        ".fileuploadsubmission, .comment-ctrl, .comment-link"
    ):
        return True
    for div in td.find_all("div"):
        for cls in div.get("class") or ():
            cls_s = str(cls)
            if cls_s.startswith(
                (
                    "full_assignsubmission_file_",
                    "summary_assignsubmission_file_",
                    "full_assignsubmission_onlinetext_",
                    "summary_assignsubmission_onlinetext_",
                )
            ):
                return True
    return False


@dataclass(slots=True)
class SiteSyncResult:
    """Result of one site-scoped Tier-1/Tier-2 Moodle web sync."""

    site_identity: str
    activities: list[dict[str, Any]] = field(default_factory=list)
    courses: list[dict[str, Any]] = field(default_factory=list)
    userid: int | None = None
    server_ts: int | None = None
    tier2_full_reconciled: bool = False
    deferred: bool = False
    defer_reason: str = ""
    error: str = ""
    ok: bool = True


def normalize_pluginfile_url(url: str) -> str:
    """Rewrite ``/webservice/pluginfile.php`` to ``/pluginfile.php`` and strip ``token=``."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError:
        return raw

    path = parts.path or ""
    if path == "/webservice/pluginfile.php":
        path = "/pluginfile.php"
    elif path.startswith("/webservice/pluginfile.php/"):
        path = "/pluginfile.php/" + path[len("/webservice/pluginfile.php/") :]

    new_query = parts.query
    if parts.query:
        query_items = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        filtered = [
            (key, val)
            for key, val in query_items
            if key.strip().casefold() != "token"
        ]
        new_query = urllib.parse.urlencode(filtered, doseq=True)

    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, path, new_query, parts.fragment)
    )


def _normalize_html_pluginfile_links(html_text: str) -> str:
    if not html_text or "pluginfile.php" not in html_text:
        return html_text

    def _replace_attr(match: re.Match[str]) -> str:
        prefix, raw_url, suffix = match.group(1), match.group(2), match.group(3)
        unescaped = _html.unescape(raw_url)
        normalized = normalize_pluginfile_url(unescaped)
        return f"{prefix}{_html.escape(normalized, quote=True)}{suffix}"

    return re.sub(
        r"""((?:href|src)\s*=\s*["'])([^"']*pluginfile\.php[^"']*)(["'])""",
        _replace_attr,
        html_text,
        flags=re.IGNORECASE,
    )


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    total = (year * 12 + (month - 1)) + delta
    return total // 12, (total % 12) + 1


def _extract_cmid_from_url(url: str) -> int | None:
    if not url:
        return None
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    for key, val in urllib.parse.parse_qsl(parts.query, keep_blank_values=False):
        if key == "id" and val.isdigit():
            parsed = int(val)
            if parsed > 0:
                return parsed
    return None


def _coerce_int(value: Any, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _is_non_empty_grade(grade_text: str) -> bool:
    clean = " ".join(str(grade_text or "").strip().split())
    if not clean:
        return False
    return clean.casefold() not in _EMPTY_GRADE_MARKERS


def _extract_event_url(event: Mapping[str, Any], origin: str) -> str:
    """Strictly prefer ``event['url']`` (module URL), never ``event['viewurl']``."""
    raw = str(event.get("url") or "").strip()
    if not raw:
        return ""
    unescaped = _html.unescape(raw).strip()
    if not unescaped:
        return ""
    resolved = urllib.parse.urljoin(f"{origin}/", unescaped)
    if normalize_origin(resolved) != origin:
        return ""
    return resolved


def _extract_monthly_events(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, Mapping):
        return []
    weeks = payload.get("weeks")
    if not isinstance(weeks, list):
        return []
    events: list[dict[str, Any]] = []
    for week in weeks:
        if not isinstance(week, Mapping):
            continue
        days = week.get("days")
        if not isinstance(days, list):
            continue
        for day in days:
            if not isinstance(day, Mapping):
                continue
            day_events = day.get("events")
            if not isinstance(day_events, list):
                continue
            for ev in day_events:
                if isinstance(ev, dict):
                    events.append(ev)
    return events


def _map_activity_type(modulename: str, eventtype: str) -> str:
    mod_norm = modulename.strip().casefold()
    mapped = _MODULE_TYPE_MAP.get(mod_norm)
    if mapped is not None:
        return mapped
    ev_norm = eventtype.strip().casefold()
    if ev_norm in {"due", "close"}:
        return "deadline"
    return "other"


def _strip_statedetails_text(cell: Any) -> str:
    clone_parts: list[str] = []
    for child in cell.children:
        if getattr(child, "name", None) is not None:
            classes = child.get("class") or []
            if any(
                c in {"statedetails", "sr-only", "accesshide", "visually-hidden"}
                for c in classes
            ):
                continue
            text = child.get_text(" ", strip=True)
            if text:
                clone_parts.append(text)
        else:
            text = str(child).strip()
            if text:
                clone_parts.append(text)
    return " ".join(clone_parts).strip()


def _detect_quiz_overview_status_lightweight(html_text: str) -> tuple[str, str]:
    """Lightweight Slice-1 status-only detector for Moodle 4.3 table and 4.5 cards."""
    if not html_text:
        return "unknown", ""
    soup = BeautifulSoup(html_text, "html.parser")
    root = soup.select_one("#region-main") or soup

    states: list[str] = []
    grades: list[str] = []

    # Branch 1: Moodle 4.5 mod_quiz/list_of_attempts cards (table.quizreviewsummary)
    review_tables = root.select("table.quizreviewsummary")
    for table in review_tables:
        for row in table.select("tbody tr, tr"):
            th = row.find("th")
            td = row.find("td")
            if th is None or td is None:
                continue
            label = " ".join(th.get_text(" ", strip=True).casefold().split())
            val_clean = _strip_statedetails_text(td)
            if not val_clean:
                val_clean = td.get_text(" ", strip=True)
            if any(k in label for k in _QUIZ_STATE_HEADERS):
                norm = normalize_submission_status(val_clean)
                if norm != "unknown":
                    states.append(norm)
            elif any(k in label for k in _QUIZ_GRADE_HEADERS):
                if _is_non_empty_grade(val_clean) and any(ch.isdigit() for ch in val_clean):
                    grades.append(val_clean)

    # Branch 2: Moodle 4.3 table.quizattemptsummary
    attempt_tables = root.select("table.quizattemptsummary")
    for table in attempt_tables:
        header_cells = table.select("thead th")
        state_col: int | None = None
        grade_cols: list[int] = []
        for idx, th in enumerate(header_cells):
            h_text = " ".join(th.get_text(" ", strip=True).casefold().split())
            if state_col is None and any(k in h_text for k in _QUIZ_STATE_HEADERS):
                state_col = idx
            elif any(k in h_text for k in _QUIZ_GRADE_HEADERS):
                grade_cols.append(idx)

        body_rows = table.select("tbody tr")
        if not body_rows:
            body_rows = [r for r in table.select("tr") if r.find("td") is not None]
        for row in body_rows:
            tds = row.find_all("td")
            if not tds:
                continue
            if state_col is not None and state_col < len(tds):
                state_val = _strip_statedetails_text(tds[state_col])
                norm = normalize_submission_status(state_val)
                if norm != "unknown":
                    states.append(norm)
            else:
                for td in tds:
                    norm = normalize_submission_status(_strip_statedetails_text(td))
                    if norm != "unknown":
                        states.append(norm)
                        break
            for g_col in grade_cols:
                if g_col < len(tds):
                    g_val = tds[g_col].get_text(" ", strip=True)
                    if _is_non_empty_grade(g_val) and any(ch.isdigit() for ch in g_val):
                        grades.append(g_val)

    # Check overall quiz grade summary banner (#feedback / .quizgradefeedback)
    for feedback_el in root.select("#feedback h3, .quizgradefeedback"):
        text = feedback_el.get_text(" ", strip=True)
        match = re.search(r"(\d+(?:[.,]\d+)?\s*/\s*\d+(?:[.,]\d+)?)", text)
        if match:
            grades.append(match.group(1).replace(" ", ""))

    grade_text = grades[-1] if grades else ""
    if grade_text:
        return "graded", grade_text
    if "graded" in states:
        return "graded", ""
    if "submitted" in states:
        return "submitted", ""
    if "in_progress" in states:
        return "in_progress", ""
    if "overdue" in states:
        return "overdue", ""
    if "abandoned" in states:
        return "abandoned", ""
    if states:
        return states[0], ""

    if not review_tables and not attempt_tables:
        # Authentic quiz page with zero attempts -> not_submitted
        has_login_form = root.select_one("form#login, input[name='logintoken']") is not None
        if not has_login_form and (
            root.select_one(".quizinfo, .quizattempt, form[action*='startattempt.php'], #intro")
            is not None
            or soup.select_one("#region-main") is not None
        ):
            return "not_submitted", ""
    return "unknown", ""


def _resolve_status_from_quiz_parser_result(parsed: Any) -> tuple[str, str]:
    """Adapt an injected ``quiz_overview_parser`` result (object or dict) into (status, grade)."""
    if parsed is None:
        return "unknown", ""

    def _get(obj: Any, *keys: str, default: Any = None) -> Any:
        for key in keys:
            if isinstance(obj, Mapping):
                if key in obj and obj[key] is not None:
                    return obj[key]
            else:
                val = getattr(obj, key, None)
                if val is not None:
                    return val
        return default

    direct_status = normalize_submission_status(
        _get(parsed, "submission_status", "canonical_submission_status", default="")
    )
    overall_grade = str(
        _get(
            parsed,
            "final_grade_text",
            "final_grade",
            "grade",
            "overall_grade",
            default="",
        )
        or ""
    ).strip()
    attempts = _get(parsed, "attempts", default=None)

    attempt_states: list[str] = []
    attempt_grades: list[str] = []
    if isinstance(attempts, Sequence) and not isinstance(attempts, (str, bytes)):
        for att in attempts:
            st_raw = _get(att, "state", "status", default="")
            st_norm = normalize_submission_status(st_raw)
            if st_norm != "unknown":
                attempt_states.append(st_norm)
            g_raw = str(
                _get(att, "grade_text", "grade", "marks_text", "marks", default="")
                or ""
            ).strip()
            if _is_non_empty_grade(g_raw) and any(ch.isdigit() for ch in g_raw):
                attempt_grades.append(g_raw)

    grade_text = (
        overall_grade
        if _is_non_empty_grade(overall_grade)
        else (attempt_grades[-1] if attempt_grades else "")
    )
    if grade_text and (
        not attempt_states
        or "submitted" in attempt_states
        or "graded" in attempt_states
        or direct_status in {"submitted", "graded"}
    ):
        return "graded", grade_text
    if direct_status != "unknown":
        return direct_status, grade_text if direct_status == "graded" else ""
    if "graded" in attempt_states:
        return "graded", ""
    if "submitted" in attempt_states:
        return "submitted", ""
    if "in_progress" in attempt_states:
        return "in_progress", ""
    if "overdue" in attempt_states:
        return "overdue", ""
    if "abandoned" in attempt_states:
        return "abandoned", ""
    if attempt_states:
        return attempt_states[0], ""
    if isinstance(attempts, Sequence) and not isinstance(attempts, (str, bytes)) and len(attempts) == 0:
        return "not_submitted", ""
    return "unknown", ""


def _parse_assign_view_status_table(root: Any) -> tuple[str, dict[str, str], str]:
    """Parse ``.submissionstatustable`` (excluding ``.previousattempts``) language-independently."""
    status_table = None
    for candidate in root.select(".submissionstatustable"):
        if candidate.find_parent(class_="previousattempts") is not None:
            continue
        status_table = candidate
        break
    if status_table is None:
        return "unknown", {}, ""

    status_data: dict[str, str] = {}
    css_status = "unknown"
    has_any_submissionstatus_class = False
    grade_text = ""

    for row in status_table.select("tr"):
        if row.find_parent(class_="previousattempts") is not None:
            continue
        th = row.find("th")
        td = row.find("td")
        if th is None or td is None:
            continue
        key = " ".join(th.get_text(" ", strip=True).split())
        val = " ".join(td.get_text(" ", strip=True).split())
        key_cf = key.rstrip(":").strip().casefold()
        if key and not _is_non_metadata_assign_row(key_cf, td):
            target_key = (
                "Trạng thái nộp bài"
                if key_cf in _ASSIGN_SUBMISSION_STATUS_HEADERS
                else key
            )
            status_data[target_key] = val

        classes = {str(c).casefold() for c in (td.get("class") or [])}
        if any(c.startswith("submissionstatus") for c in classes):
            has_any_submissionstatus_class = True
        for cls_name, mapped in _ASSIGN_STATUS_CLASS_MAP:
            if cls_name in classes:
                if mapped == "graded" or css_status == "unknown":
                    css_status = mapped
                elif css_status not in {"graded", "submitted"} and mapped == "submitted":
                    css_status = mapped

        if key_cf in {"grade", "điểm", "kết quả"} and _is_non_empty_grade(val):
            grade_text = val

    if grade_text:
        return "graded", status_data, grade_text
    if css_status != "unknown":
        return css_status, status_data, grade_text

    # Fallback to text normalization on status_data
    for k, v in status_data.items():
        k_cf = k.casefold()
        if any(tok in k_cf for tok in ("grading", "chấm điểm", "trạng thái chấm")):
            if normalize_submission_status(v) == "graded":
                return "graded", status_data, grade_text
    for k, v in status_data.items():
        k_cf = k.casefold()
        if any(tok in k_cf for tok in ("submission status", "trạng thái nộp", "trạng thái bài nộp")):
            norm = normalize_submission_status(v)
            if norm != "unknown":
                return norm, status_data, grade_text

    # Spec §5.4A: Moodle renders no td.submissionstatusnew when unsubmitted
    if not has_any_submissionstatus_class and status_data:
        return "not_submitted", status_data, grade_text
    return "unknown", status_data, grade_text


def parse_activity_detail_html(
    html_text: str,
    final_url: str,
    modulename: str,
    *,
    quiz_overview_parser: Callable[[str, str], Any] | None = None,
) -> dict[str, Any]:
    """Parse on-demand Moodle ``/mod/<mod>/view.php`` HTML into UTHelper detail dict."""
    soup = BeautifulSoup(html_text or "", "html.parser")
    root = soup.select_one("#region-main") or soup
    origin = normalize_origin(final_url)

    details: dict[str, Any] = {
        "description_html": "",
        "status_data": {},
        "course_full_name": "",
        "open_time": None,
        "quiz_info": [],
        "quiz_attempt_status": None,
        "attempts_allowed": None,
        "time_limit": None,
        "intro_attachments": [],
    }

    # 1. Description HTML (#intro / .activity-description)
    intro_el = (
        root.select_one("#intro")
        or root.select_one(".activity-description")
        or root.select_one(".box.generalbox.mod_introbox")
    )
    if intro_el is not None:
        details["description_html"] = _normalize_html_pluginfile_links(
            intro_el.decode_contents().strip()
        )

    # 2. Lecturer intro attachments (mod_assign/introattachment) inside #intro / .activity-description
    seen_att_urls: set[str] = set()
    att_containers = [
        el
        for el in (
            root.select_one("#intro"),
            root.select_one(".activity-description"),
            root.select_one(".introattachments"),
        )
        if el is not None
    ]
    for container in att_containers:
        for anchor in container.select("a[href*='pluginfile.php']"):
            if anchor.find_parent(class_="submissionstatustable") is not None:
                continue
            href = str(anchor.get("href") or "").strip()
            if not href:
                continue
            resolved = urllib.parse.urljoin(final_url, _html.unescape(href))
            if origin and normalize_origin(resolved) != origin:
                continue
            norm_url = normalize_pluginfile_url(resolved)
            if (
                "mod_assign/introattachment" not in norm_url
                and "/pluginfile.php/" not in norm_url
            ):
                continue
            if norm_url in seen_att_urls:
                continue
            seen_att_urls.add(norm_url)
            name = " ".join(anchor.get_text(" ", strip=True).split())
            if not name:
                name = urllib.parse.unquote(
                    urllib.parse.urlsplit(norm_url).path.rsplit("/", 1)[-1]
                )
            resolved_name = name or "attachment"
            details["intro_attachments"].append(
                {
                    "name": resolved_name,
                    "filename": resolved_name,
                    "url": norm_url,
                    "fileurl": norm_url,
                    "filepath": "/",
                    "size": 0,
                }
            )
    # Also scan explicit mod_assign/introattachment anchors anywhere in #region-main outside submission table
    for anchor in root.select("a[href*='mod_assign/introattachment']"):
        if anchor.find_parent(class_="submissionstatustable") is not None:
            continue
        href = str(anchor.get("href") or "").strip()
        if not href:
            continue
        resolved = urllib.parse.urljoin(final_url, _html.unescape(href))
        if origin and normalize_origin(resolved) != origin:
            continue
        norm_url = normalize_pluginfile_url(resolved)
        if norm_url in seen_att_urls:
            continue
        seen_att_urls.add(norm_url)
        name = " ".join(anchor.get_text(" ", strip=True).split())
        if not name:
            name = urllib.parse.unquote(
                urllib.parse.urlsplit(norm_url).path.rsplit("/", 1)[-1]
            )
        resolved_name = name or "attachment"
        details["intro_attachments"].append(
            {
                "name": resolved_name,
                "filename": resolved_name,
                "url": norm_url,
                "fileurl": norm_url,
                "filepath": "/",
                "size": 0,
            }
        )

    # 3. Activity dates
    dates_el = root.select_one('[data-region="activity-dates"], .activity-dates')
    if dates_el is not None:
        for div in dates_el.find_all("div", recursive=False):
            text = " ".join(div.get_text(" ", strip=True).split())
            if ":" not in text:
                continue
            label, value = [part.strip() for part in text.split(":", 1)]
            label_cf = label.casefold()
            if any(tok in label_cf for tok in ("opened", "opens", "mở", "bắt đầu")):
                if not details["open_time"] and value:
                    details["open_time"] = value
            elif any(tok in label_cf for tok in _ACTIVITY_DATE_DEADLINE_TOKENS):
                continue
            elif label and value:
                details["status_data"].setdefault(label, value)

    # 4. Course full name from header/breadcrumb
    header_h1 = soup.select_one("#page-header h1, header h1")
    if header_h1 is not None:
        h1_text = " ".join(header_h1.get_text(" ", strip=True).split())
        if h1_text:
            details["course_full_name"] = h1_text

    # 5. Module-specific status
    mod_norm = str(modulename or "").strip().casefold()
    resolved_status = "unknown"
    if mod_norm in {"assign", "assignment"}:
        resolved_status, assign_status_data, _grade = _parse_assign_view_status_table(root)
        if assign_status_data:
            details["status_data"].update(assign_status_data)
    elif mod_norm == "quiz":
        info_lines: list[str] = []
        quizinfo = root.select_one(".quizinfo")
        if quizinfo is not None:
            for p in quizinfo.find_all("p"):
                txt = " ".join(p.get_text(" ", strip=True).split())
                if not txt:
                    continue
                info_lines.append(txt)
                low = txt.casefold()
                if "time limit" in low or "thời gian làm bài" in low:
                    details["time_limit"] = txt.split(":", 1)[-1].strip() if ":" in txt else txt
                elif "attempts allowed" in low or "số lần làm bài" in low:
                    details["attempts_allowed"] = txt.split(":", 1)[-1].strip() if ":" in txt else txt
        if info_lines:
            details["quiz_info"] = info_lines

        if quiz_overview_parser is not None:
            parsed = quiz_overview_parser(html_text, final_url)
            resolved_status, grade_text = _resolve_status_from_quiz_parser_result(parsed)
        else:
            resolved_status, grade_text = _detect_quiz_overview_status_lightweight(html_text)
        if resolved_status != "unknown":
            details["quiz_attempt_status"] = resolved_status
            details["status_data"]["Trạng thái nộp bài"] = resolved_status
        if grade_text:
            details["status_data"]["KẾT QUẢ"] = grade_text

    if resolved_status != "unknown":
        details["submission_status"] = resolved_status
    return details


class MoodleWebSyncAdapter:
    """Unified dual-site Tier-1 (batched AJAX) + Tier-2 (delta + course HTML) sync adapter."""

    def __init__(
        self,
        transport: MoodleTransportPort,
        site_identity: str,
        is_moodle_45: bool,
        quiz_overview_parser: Callable[[str, str], Any] | None = None,
        *,
        clock: ClockPort | None = None,
        critical_hours: int = 24,
        warning_hours: int = 72,
    ) -> None:
        self._transport = transport
        self._site_identity = str(site_identity or "").strip().casefold() or "courses"
        self._is_moodle_45 = bool(is_moodle_45)
        if quiz_overview_parser is None:
            from core.moodle.quiz_overview_parser import parse_quiz_overview_html

            quiz_overview_parser = parse_quiz_overview_html
        self._quiz_overview_parser = quiz_overview_parser
        self._clock: ClockPort = clock if clock is not None else SystemClock()
        self._critical_hours = max(1, int(critical_hours))
        self._warning_hours = max(1, int(warning_hours))
        self._cached_status_by_url: dict[str, dict[str, Any]] = {}

    def clear_cache(self) -> None:
        """Clear cached per-activity Tier-2 status metadata (e.g. on account switch)."""
        self._cached_status_by_url.clear()

    def _resolve_server_ts(self) -> int:
        raw = getattr(self._transport, "last_server_date_ts", None)
        if isinstance(raw, (int, float)) and not isinstance(raw, bool) and int(raw) > 0:
            return int(raw)
        return int(self._clock.now_epoch())

    @staticmethod
    def _extract_error_code(item: Mapping[str, Any]) -> str:
        code = str(item.get("errorcode") or "").strip().casefold()
        if not code:
            exc = item.get("exception")
            if isinstance(exc, Mapping):
                code = str(exc.get("errorcode") or "").strip().casefold()
        return code

    def _fetch_all_courses_paginated(
        self, first_data: Mapping[str, Any]
    ) -> list[dict[str, Any]]:
        courses: list[dict[str, Any]] = [
            c for c in (first_data.get("courses") or []) if isinstance(c, dict)
        ]
        offset = 0
        next_offset = _coerce_int(first_data.get("nextoffset"), 0)

        for _ in range(_MAX_PAGINATION_PAGES - 1):
            if next_offset <= offset or (next_offset - offset) < _COURSE_DB_QUERY_LIMIT:
                break
            offset = next_offset
            page_resp = self._transport.call_ajax_batch(
                [
                    (
                        "core_course_get_enrolled_courses_by_timeline_classification",
                        {
                            "classification": "allincludinghidden",
                            "limit": 0,
                            "offset": offset,
                            "sort": "fullname",
                        },
                    )
                ]
            )
            if not page_resp or page_resp[0].get("error"):
                break
            data = page_resp[0].get("data")
            if not isinstance(data, Mapping):
                break
            page_courses = [
                c for c in (data.get("courses") or []) if isinstance(c, dict)
            ]
            if not page_courses:
                break
            courses.extend(page_courses)
            next_offset = _coerce_int(data.get("nextoffset"), 0)
        return courses

    def _fetch_all_action_events_paginated(
        self,
        first_data: Mapping[str, Any],
        *,
        timesort_from: int,
        timesort_to: int,
    ) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = [
            ev for ev in (first_data.get("events") or []) if isinstance(ev, dict)
        ]
        page_events = list(events)
        more = bool(first_data.get("moreevents", len(page_events) >= _ACTION_EVENTS_PAGE_LIMIT))
        seen_last_ids: set[int] = set()
        raw_last = first_data.get("lastid")
        if not raw_last and page_events:
            raw_last = page_events[-1].get("id")
        last_id = _coerce_int(raw_last, 0)

        for _ in range(_MAX_PAGINATION_PAGES - 1):
            if not more or last_id <= 0 or last_id in seen_last_ids:
                break
            seen_last_ids.add(last_id)
            page_resp = self._transport.call_ajax_batch(
                [
                    (
                        "core_calendar_get_action_events_by_timesort",
                        {
                            "timesortfrom": timesort_from,
                            "timesortto": timesort_to,
                            "limitnum": _ACTION_EVENTS_PAGE_LIMIT,
                            "aftereventid": last_id,
                        },
                    )
                ]
            )
            if not page_resp or page_resp[0].get("error"):
                break
            data = page_resp[0].get("data")
            if not isinstance(data, Mapping):
                break
            page_events = [
                ev for ev in (data.get("events") or []) if isinstance(ev, dict)
            ]
            events.extend(page_events)
            more = bool(data.get("moreevents", len(page_events) >= _ACTION_EVENTS_PAGE_LIMIT))
            raw_last = data.get("lastid")
            if not raw_last and page_events:
                raw_last = page_events[-1].get("id")
            last_id = _coerce_int(raw_last, 0)
        return events

    def _prune_unchanged_courses(
        self,
        course_ids: list[int],
        *,
        last_server_ts: int,
    ) -> set[int]:
        """Use ``core_course_get_updates_since`` with ``server Date - 60s`` to prune unchanged courses."""
        if not course_ids:
            return set()
        since_ts = max(1, int(last_server_ts) - 60)
        calls = [
            (
                "core_course_get_updates_since",
                {
                    "courseid": cid,
                    "since": since_ts,
                    "filter": list(_UPDATE_FILTER),
                },
            )
            for cid in course_ids
        ]
        responses = self._transport.call_ajax_batch(calls)
        has_seq = isinstance(responses, Sequence) and not isinstance(
            responses, (str, bytes)
        )
        changed: set[int] = set()
        for idx, cid in enumerate(course_ids):
            if not has_seq or idx >= len(responses):
                changed.add(cid)
                continue
            resp = responses[idx]
            if not isinstance(resp, Mapping) or resp.get("error"):
                changed.add(cid)
                continue
            data = resp.get("data")
            if not isinstance(data, Mapping):
                changed.add(cid)
                continue
            instances = data.get("instances")
            if isinstance(instances, list) and len(instances) > 0:
                changed.add(cid)
                continue
            warnings = data.get("warnings")
            if isinstance(warnings, list):
                non_benign = [
                    w
                    for w in warnings
                    if isinstance(w, Mapping)
                    and str(w.get("warningcode") or "").strip().casefold() != "missingcallback"
                ]
                if non_benign:
                    changed.add(cid)
        return changed

    def _hydrate_course_assignments(
        self,
        origin: str,
        course_id: int,
        assign_activities: list[dict[str, Any]],
    ) -> None:
        """Hydrate all assignment cards in ``course_id`` via ``/mod/assign/index.php?id=<cid>``."""
        index_url = f"{origin}/mod/assign/index.php?id={course_id}"
        by_cmid: dict[int, list[dict[str, Any]]] = {}
        for act in assign_activities:
            cmid = _extract_cmid_from_url(str(act.get("url") or ""))
            if cmid is not None:
                by_cmid.setdefault(cmid, []).append(act)
        if not by_cmid:
            return

        hydrated_cmids: set[int] = set()
        fallback_cmids: list[int] = []

        try:
            final_url, html_text, redirected = self._transport.open_session_url(index_url)
            if redirected or not html_text:
                return
            soup = BeautifulSoup(html_text, "html.parser")
            root = soup.select_one("#region-main") or soup
            for tr in root.select("table tr"):
                if tr.find("th") is not None and tr.find("td") is None:
                    continue
                tds = tr.find_all("td")
                if not tds:
                    continue
                # Skip horizontal divider / colspan rows
                if len(tds) == 1 and tds[0].get("colspan"):
                    continue

                anchor_idx: int | None = None
                row_cmid: int | None = None
                for idx, td in enumerate(tds):
                    for anchor in td.find_all("a"):
                        href = str(anchor.get("href") or "").strip()
                        if not href:
                            continue
                        resolved = urllib.parse.urljoin(final_url, _html.unescape(href))
                        if "/mod/assign/view.php" not in urllib.parse.urlsplit(resolved).path:
                            continue
                        cmid = _extract_cmid_from_url(resolved)
                        if cmid is not None:
                            anchor_idx = idx
                            row_cmid = cmid
                            break
                    if anchor_idx is not None:
                        break

                if anchor_idx is None or row_cmid is None or row_cmid not in by_cmid:
                    continue

                status_text = (
                    " ".join(tds[anchor_idx + 2].get_text(" ", strip=True).split())
                    if anchor_idx + 2 < len(tds)
                    else ""
                )
                grade_text = (
                    " ".join(tds[anchor_idx + 3].get_text(" ", strip=True).split())
                    if anchor_idx + 3 < len(tds)
                    else ""
                )

                if _is_non_empty_grade(grade_text):
                    resolved_status = "graded"
                else:
                    resolved_status = normalize_submission_status(status_text)

                if resolved_status == "unknown":
                    fallback_cmids.append(row_cmid)
                    continue

                hydrated_cmids.add(row_cmid)
                for act in by_cmid[row_cmid]:
                    act["submission_status"] = resolved_status
                    details = act.setdefault("details", {})
                    status_data = details.setdefault("status_data", {})
                    status_data["Trạng thái nộp bài"] = status_text or resolved_status
                    if _is_non_empty_grade(grade_text):
                        status_data["Điểm"] = grade_text
                    if self._site_identity == "courses":
                        act["source"] = "web_assign_api"
        except Exception as exc:
            logger.debug(
                "Assign index hydration failed for %s course=%s: %s",
                self._site_identity,
                course_id,
                exc,
            )

        # Fallback to /mod/assign/view.php?id=<cmid> for rows whose status stayed unknown
        for cmid in fallback_cmids:
            if cmid in hydrated_cmids:
                continue
            view_url = f"{origin}/mod/assign/view.php?id={cmid}"
            try:
                _furl, view_html, redirected = self._transport.open_session_url(view_url)
                if redirected or not view_html:
                    continue
                soup = BeautifulSoup(view_html, "html.parser")
                root = soup.select_one("#region-main") or soup
                v_status, v_status_data, v_grade = _parse_assign_view_status_table(root)
                if v_status != "unknown":
                    for act in by_cmid[cmid]:
                        act["submission_status"] = v_status
                        details = act.setdefault("details", {})
                        sdata = details.setdefault("status_data", {})
                        if v_status_data:
                            sdata.update(v_status_data)
                        else:
                            sdata["Trạng thái nộp bài"] = v_status
                        if _is_non_empty_grade(v_grade):
                            sdata["Điểm"] = v_grade
                        if self._site_identity == "courses":
                            act["source"] = "web_assign_api"
            except Exception as exc:
                logger.debug("Assign view fallback failed for cmid=%s: %s", cmid, exc)

    def _hydrate_single_quiz_view(
        self, origin: str, cmid: int, acts: list[dict[str, Any]]
    ) -> None:
        view_url = f"{origin}/mod/quiz/view.php?id={cmid}"
        try:
            final_url, html_text, redirected = self._transport.open_session_url(view_url)
            if redirected or not html_text:
                return
            if self._quiz_overview_parser is not None:
                parsed = self._quiz_overview_parser(html_text, final_url)
                status, grade_text = _resolve_status_from_quiz_parser_result(parsed)
            else:
                status, grade_text = _detect_quiz_overview_status_lightweight(html_text)
            if status != "unknown":
                for act in acts:
                    act["submission_status"] = status
                    details = act.setdefault("details", {})
                    details["quiz_attempt_status"] = status
                    sdata = details.setdefault("status_data", {})
                    sdata["Trạng thái nộp bài"] = status
                    if grade_text:
                        sdata["KẾT QUẢ"] = grade_text
                    if self._site_identity == "courses":
                        act["source"] = "web_quiz_api"
        except Exception as exc:
            logger.debug("Quiz view hydration failed for cmid=%s: %s", cmid, exc)

    @staticmethod
    def _is_quiz_view_fallback_eligible(
        acts: list[dict[str, Any]],
        *,
        month_0_start_ts: int,
        action_cmids: set[int],
        cmid: int,
        include_past_due: bool,
    ) -> bool:
        """Builder Check #3: never crawl closed month_-1 quizzes unless in action_events or include_past_due."""
        if include_past_due or cmid in action_cmids:
            return True
        for act in acts:
            due_ts = _coerce_int(act.get("_due_ts"), 0)
            if due_ts == 0 or due_ts >= month_0_start_ts:
                return True
        return False

    def _hydrate_course_quizzes(
        self,
        origin: str,
        course_id: int,
        quiz_activities: list[dict[str, Any]],
        *,
        month_0_start_ts: int,
        action_cmids: set[int],
        include_past_due: bool,
    ) -> None:
        """Hydrate quiz cards: skip ``/mod/quiz/index.php`` on Moodle 4.5 (THNN); urljoin on 4.3."""
        by_cmid: dict[int, list[dict[str, Any]]] = {}
        for act in quiz_activities:
            cmid = _extract_cmid_from_url(str(act.get("url") or ""))
            if cmid is not None:
                by_cmid.setdefault(cmid, []).append(act)
        if not by_cmid:
            return

        # Moodle 4.5 (THNN): NEVER call /mod/quiz/index.php (live PHP TypeError when graded)
        if self._is_moodle_45:
            for cmid, acts in by_cmid.items():
                if self._is_quiz_view_fallback_eligible(
                    acts,
                    month_0_start_ts=month_0_start_ts,
                    action_cmids=action_cmids,
                    cmid=cmid,
                    include_past_due=include_past_due,
                ):
                    self._hydrate_single_quiz_view(origin, cmid, acts)
            return

        # Moodle 4.3 (Courses): fetch /mod/quiz/index.php?id=<cid> with urljoin(final_url, href)
        index_url = f"{origin}/mod/quiz/index.php?id={course_id}"
        graded_cmids: set[int] = set()
        try:
            final_url, html_text, redirected = self._transport.open_session_url(index_url)
            if redirected or not html_text:
                return
            soup = BeautifulSoup(html_text, "html.parser")
            root = soup.select_one("#region-main") or soup

            for table in root.select("table"):
                header_cells = table.select("thead th")
                grade_col: int | None = None
                for idx, th in enumerate(header_cells):
                    h_text = " ".join(th.get_text(" ", strip=True).casefold().split())
                    if any(k in h_text for k in _QUIZ_GRADE_HEADERS):
                        grade_col = idx
                        break

                for tr in table.select("tr"):
                    if tr.find("th") is not None and tr.find("td") is None:
                        continue
                    tds = tr.find_all("td")
                    if not tds or (len(tds) == 1 and tds[0].get("colspan")):
                        continue

                    anchor_idx: int | None = None
                    row_cmid: int | None = None
                    for idx, td in enumerate(tds):
                        for anchor in td.find_all("a"):
                            href = str(anchor.get("href") or "").strip()
                            if not href:
                                continue
                            resolved = urllib.parse.urljoin(
                                final_url, _html.unescape(href)
                            )
                            if "/mod/quiz/view.php" not in urllib.parse.urlsplit(resolved).path:
                                continue
                            cmid = _extract_cmid_from_url(resolved)
                            if cmid is not None:
                                anchor_idx = idx
                                row_cmid = cmid
                                break
                        if anchor_idx is not None:
                            break

                    if anchor_idx is None or row_cmid is None or row_cmid not in by_cmid:
                        continue

                    effective_grade_col = (
                        grade_col
                        if grade_col is not None and grade_col < len(tds)
                        else (anchor_idx + 2 if anchor_idx + 2 < len(tds) else None)
                    )
                    grade_text = (
                        " ".join(tds[effective_grade_col].get_text(" ", strip=True).split())
                        if effective_grade_col is not None
                        else ""
                    )

                    # Non-empty grade -> graded; blank grade NEVER classified as not_submitted!
                    if _is_non_empty_grade(grade_text):
                        graded_cmids.add(row_cmid)
                        for act in by_cmid[row_cmid]:
                            act["submission_status"] = "graded"
                            details = act.setdefault("details", {})
                            details["quiz_attempt_status"] = "graded"
                            sdata = details.setdefault("status_data", {})
                            sdata["Trạng thái nộp bài"] = "graded"
                            sdata["KẾT QUẢ"] = grade_text
                            act["source"] = "web_quiz_api"
        except Exception as exc:
            logger.debug(
                "Quiz index hydration failed for %s course=%s: %s",
                self._site_identity,
                course_id,
                exc,
            )

        # Fallback to /mod/quiz/view.php?id=<cmid> ONLY for eligible non-graded quizzes
        for cmid, acts in by_cmid.items():
            if cmid in graded_cmids:
                continue
            if self._is_quiz_view_fallback_eligible(
                acts,
                month_0_start_ts=month_0_start_ts,
                action_cmids=action_cmids,
                cmid=cmid,
                include_past_due=include_past_due,
            ):
                self._hydrate_single_quiz_view(origin, cmid, acts)

    def _apply_cached_tier2_status(
        self,
        act: dict[str, Any],
        previous_by_url: Mapping[str, Mapping[str, Any]],
    ) -> None:
        url = str(act.get("url") or "")
        if not url:
            return
        cached = self._cached_status_by_url.get(url) or previous_by_url.get(url)
        if not isinstance(cached, Mapping):
            return
        cached_status = normalize_submission_status(cached.get("submission_status"))
        if cached_status == "unknown":
            return
        current_status = normalize_submission_status(act.get("submission_status"))
        act["submission_status"] = prefer_known_submission_status(
            cached_status, current_status
        )
        cached_details = cached.get("details")
        if isinstance(cached_details, Mapping):
            details = act.setdefault("details", {})
            if isinstance(cached_details.get("status_data"), Mapping):
                details.setdefault("status_data", {}).update(cached_details["status_data"])
            if cached_details.get("quiz_attempt_status"):
                details["quiz_attempt_status"] = cached_details["quiz_attempt_status"]
        cached_source = cached.get("source")
        if self._site_identity == "courses" and cached_source in {
            "web_assign_api",
            "web_quiz_api",
        }:
            act["source"] = cached_source

    def fetch_site_activities(
        self,
        *,
        include_past_due: bool = False,
        fetch_months: int = 1,
        last_server_ts: int | None = None,
        force_full_tier2: bool = False,
        previous_activities: Sequence[Mapping[str, Any]] | None = None,
    ) -> SiteSyncResult:
        """Execute Tier-1 batched AJAX + Tier-2 delta/course HTML hydration for one site."""
        origin = normalize_origin(getattr(self._transport, "moodle_site_origin", ""))
        if not origin:
            return SiteSyncResult(
                site_identity=self._site_identity,
                ok=False,
                error="untrusted_site",
            )

        clamped_months = max(1, min(int(fetch_months), 3))
        now_epoch = float(self._clock.now_epoch())
        now_dt = datetime.fromtimestamp(now_epoch)
        now_ts = int(now_epoch)

        month_0_start_ts = int(datetime(now_dt.year, now_dt.month, 1).timestamp())
        prev_y, prev_m = _shift_month(now_dt.year, now_dt.month, -1)
        month_minus_1_start_ts = int(datetime(prev_y, prev_m, 1).timestamp())
        end_y, end_m = _shift_month(now_dt.year, now_dt.month, clamped_months + 1)
        window_end_ts = int(datetime(end_y, end_m, 1).timestamp())

        months: list[tuple[int, int]] = [
            _shift_month(now_dt.year, now_dt.month, delta)
            for delta in range(-1, clamped_months + 1)
        ]

        # --- Tier-1 Single Gzip Batch (0-based sequential index) ---
        tier1_calls: list[tuple[str, dict[str, Any]]] = [
            ("core_session_time_remaining", {}),
            (
                "core_course_get_enrolled_courses_by_timeline_classification",
                {
                    "classification": "allincludinghidden",
                    "limit": 0,
                    "offset": 0,
                    "sort": "fullname",
                },
            ),
            (
                "core_calendar_get_action_events_by_timesort",
                {
                    "timesortfrom": month_minus_1_start_ts,
                    "timesortto": window_end_ts,
                    "limitnum": _ACTION_EVENTS_PAGE_LIMIT,
                },
            ),
        ]
        for y, m in months:
            tier1_calls.append(
                (
                    "core_calendar_get_calendar_monthly_view",
                    {
                        "year": y,
                        "month": m,
                        "courseid": 1,
                        "includenavigation": False,
                        "mini": False,
                    },
                )
            )

        tier1_resp = self._transport.call_ajax_batch(tier1_calls)
        if not isinstance(tier1_resp, list) or len(tier1_resp) < len(tier1_calls):
            return SiteSyncResult(
                site_identity=self._site_identity,
                ok=False,
                error="tier1_batch_incomplete",
            )

        # Check for quiz_session_active / maintenance deferral across Tier-1
        for entry in tier1_resp:
            if isinstance(entry, Mapping) and entry.get("error"):
                err_code = self._extract_error_code(entry)
                if err_code in _DEFER_ERROR_CODES:
                    return SiteSyncResult(
                        site_identity=self._site_identity,
                        ok=False,
                        deferred=True,
                        defer_reason=err_code,
                        error=err_code,
                    )

        time_resp = tier1_resp[0]
        courses_resp = tier1_resp[1]
        action_resp = tier1_resp[2]
        monthly_resps = tier1_resp[3:]

        core_all_failed = (
            bool(courses_resp.get("error"))
            and bool(action_resp.get("error"))
            and all(bool(r.get("error")) for r in monthly_resps)
        )
        if core_all_failed:
            first_err = (
                self._extract_error_code(courses_resp)
                or self._extract_error_code(action_resp)
                or "tier1_failed"
            )
            return SiteSyncResult(
                site_identity=self._site_identity,
                ok=False,
                error=first_err,
            )

        # Extract userid
        userid: int | None = None
        if not time_resp.get("error") and isinstance(time_resp.get("data"), Mapping):
            uid = _coerce_int(time_resp["data"].get("userid"), 0)
            if uid > 1:
                userid = uid

        # Extract & paginate courses
        courses: list[dict[str, Any]] = []
        if not courses_resp.get("error") and isinstance(courses_resp.get("data"), Mapping):
            courses = self._fetch_all_courses_paginated(courses_resp["data"])
        course_names: dict[int, str] = {}
        for course in courses:
            cid = _coerce_int(course.get("id"), 0)
            if cid > 0:
                course_names[cid] = _html.unescape(str(course.get("fullname") or ""))

        # Extract & paginate action events
        action_events: list[dict[str, Any]] = []
        if not action_resp.get("error") and isinstance(action_resp.get("data"), Mapping):
            action_events = self._fetch_all_action_events_paginated(
                action_resp["data"],
                timesort_from=month_minus_1_start_ts,
                timesort_to=window_end_ts,
            )

        # Extract monthly calendar events and deduplicate by int(event["id"])
        deduped_monthly: dict[Any, dict[str, Any]] = {}
        for m_resp in monthly_resps:
            if not isinstance(m_resp, Mapping) or m_resp.get("error"):
                continue
            for ev in _extract_monthly_events(m_resp.get("data")):
                ev_id = _coerce_int(ev.get("id"), 0)
                if ev_id > 0:
                    dedup_key: Any = ev_id
                else:
                    ev_url = _extract_event_url(ev, origin)
                    ev_type = str(ev.get("eventtype") or "").strip().casefold()
                    dedup_key = (origin, ev_url, ev_type)
                if dedup_key not in deduped_monthly:
                    deduped_monthly[dedup_key] = ev

        # Collect quiz:open indicators (NEVER deadline cards) and index action_events
        quiz_open_times: dict[tuple[str, int], int] = {}
        action_by_key: dict[Any, dict[str, Any]] = {}
        action_quiz_cmids: set[int] = set()

        def _event_merge_key(ev: Mapping[str, Any], url: str, cmid: int | None) -> Any:
            ev_type = str(ev.get("eventtype") or "").strip().casefold()
            if cmid is not None:
                return (origin, cmid, ev_type)
            ev_id = _coerce_int(ev.get("id"), 0)
            if ev_id > 0:
                return (origin, "id", ev_id)
            return (origin, url, ev_type)

        for ev in action_events:
            modulename = str(ev.get("modulename") or "").strip().casefold()
            eventtype = str(ev.get("eventtype") or "").strip().casefold()
            if not modulename or eventtype == "gradingdue":
                continue
            url = _extract_event_url(ev, origin)
            if not url:
                continue
            cmid = _extract_cmid_from_url(url)
            if modulename == "quiz" and eventtype == "open":
                open_ts = _coerce_int(ev.get("timesort") or ev.get("timestart"), 0)
                if cmid is not None and open_ts > 0:
                    quiz_open_times[(origin, cmid)] = open_ts
                continue
            if modulename == "quiz" and cmid is not None:
                action_quiz_cmids.add(cmid)
            key = _event_merge_key(ev, url, cmid)
            action_by_key[key] = ev

        # Merge monthly_view + action_events by (origin, cmid, eventtype)
        merged_events: dict[Any, tuple[dict[str, Any], dict[str, Any] | None]] = {}
        for ev in deduped_monthly.values():
            modulename = str(ev.get("modulename") or "").strip().casefold()
            eventtype = str(ev.get("eventtype") or "").strip().casefold()
            if not modulename or eventtype == "gradingdue":
                continue
            url = _extract_event_url(ev, origin)
            if not url:
                continue
            cmid = _extract_cmid_from_url(url)
            if modulename == "quiz" and eventtype == "open":
                open_ts = _coerce_int(ev.get("timesort") or ev.get("timestart"), 0)
                if cmid is not None and open_ts > 0:
                    quiz_open_times[(origin, cmid)] = open_ts
                continue
            key = _event_merge_key(ev, url, cmid)
            merged_events[key] = (ev, action_by_key.get(key))

        for key, act_ev in action_by_key.items():
            if key not in merged_events:
                merged_events[key] = (act_ev, act_ev)

        # Build canonical activity dicts from merged Tier-1 events
        activities: list[dict[str, Any]] = []
        default_source = "thnn_sync" if self._site_identity == "thnn" else "ajax_api"
        courses_with_assign: dict[int, list[dict[str, Any]]] = {}
        courses_with_quiz: dict[int, list[dict[str, Any]]] = {}

        for primary_ev, action_ev in merged_events.values():
            modulename = str(primary_ev.get("modulename") or "").strip().casefold()
            eventtype = str(primary_ev.get("eventtype") or "").strip().casefold()
            url = _extract_event_url(primary_ev, origin)
            if not url:
                continue
            cmid = _extract_cmid_from_url(url)
            act_type = _map_activity_type(modulename, eventtype)

            due_ts = _coerce_int(
                primary_ev.get("timesort") or primary_ev.get("timestart"), 0
            )
            deadline_str = ""
            if due_ts > 0:
                try:
                    deadline_str = datetime.fromtimestamp(due_ts).strftime(
                        "%Y-%m-%d %H:%M:%S"
                    )
                except (OSError, ValueError, OverflowError):
                    deadline_str = ""

            course_obj = primary_ev.get("course")
            course_obj = course_obj if isinstance(course_obj, Mapping) else {}
            course_id = _coerce_int(
                course_obj.get("id") or primary_ev.get("courseid"), 0
            )
            course_fullname = _html.unescape(
                str(course_obj.get("fullname") or course_names.get(course_id, "") or "")
            )

            ev_id = _coerce_int(primary_ev.get("id"), 0)
            act_id = (
                str(ev_id)
                if ev_id > 0
                else (f"{modulename}_{cmid}" if cmid is not None else url)
            )
            title = _html.unescape(str(primary_ev.get("name") or "Không tên")).strip()

            details: dict[str, Any] = {}
            if modulename == "quiz" and cmid is not None:
                open_ts = quiz_open_times.get((origin, cmid))
                if open_ts:
                    try:
                        details["open_time"] = datetime.fromtimestamp(open_ts).isoformat()
                    except (OSError, ValueError, OverflowError):
                        pass

            # Tier-1 immediate status & late_status inference
            submission_status = "unknown"
            late_status = "open" if (due_ts <= 0 or now_ts < due_ts) else "closed"
            if modulename == "assign" and action_ev is not None:
                submission_status = "not_submitted"
                if due_ts > 0 and now_ts >= due_ts:
                    action_info = action_ev.get("action")
                    actionable = (
                        bool(action_info.get("actionable"))
                        if isinstance(action_info, Mapping)
                        else False
                    )
                    late_status = "late_allowed" if actionable else "closed"

            activity: dict[str, Any] = {
                "id": act_id,
                "title": title,
                "course_name": course_fullname,
                "course": course_fullname,
                "course_id": course_id,
                "deadline": deadline_str,
                "deadline_str": deadline_str,
                "url": url,
                "type": act_type,
                "modulename": modulename,
                "eventtype": eventtype,
                "urgency": "safe",
                "source": default_source,
                "submission_status": submission_status,
                "details": details,
                "is_open": False,
                "site_identity": self._site_identity,
                "cutoff_date": 0,
                "late_status": late_status,
                "_due_ts": due_ts,
            }
            if cmid is not None:
                activity["cmid"] = cmid
            activities.append(activity)

            if course_id > 0:
                if modulename == "assign":
                    courses_with_assign.setdefault(course_id, []).append(activity)
                elif modulename == "quiz":
                    courses_with_quiz.setdefault(course_id, []).append(activity)

        # --- Tier-2 Delta Pruning & Sequential Same-Origin Course Hydration ---
        relevant_course_ids = sorted(set(courses_with_assign) | set(courses_with_quiz))
        previous_by_url: dict[str, Mapping[str, Any]] = {
            str(item.get("url") or ""): item
            for item in (previous_activities or ())
            if isinstance(item, Mapping) and item.get("url")
        }

        tier2_full = bool(
            force_full_tier2 or last_server_ts is None or int(last_server_ts) <= 0
        )
        if tier2_full:
            courses_to_hydrate = set(relevant_course_ids)
        else:
            assert last_server_ts is not None
            courses_to_hydrate = self._prune_unchanged_courses(
                relevant_course_ids,
                last_server_ts=int(last_server_ts),
            )

        # Restore cached Tier-2 status for pruned/unchanged courses
        for cid in relevant_course_ids:
            if cid in courses_to_hydrate:
                continue
            for act in courses_with_assign.get(cid, []):
                self._apply_cached_tier2_status(act, previous_by_url)
            for act in courses_with_quiz.get(cid, []):
                self._apply_cached_tier2_status(act, previous_by_url)

        # Same-origin HTML runs strictly sequential (max_workers=1) on warm Keep-Alive
        for cid in sorted(courses_to_hydrate):
            assigns = courses_with_assign.get(cid)
            if assigns:
                self._hydrate_course_assignments(origin, cid, assigns)
            quizzes = courses_with_quiz.get(cid)
            if quizzes:
                self._hydrate_course_quizzes(
                    origin,
                    cid,
                    quizzes,
                    month_0_start_ts=month_0_start_ts,
                    action_cmids=action_quiz_cmids,
                    include_past_due=include_past_due,
                )

        # Evaluate urgency and update per-adapter Tier-2 status cache
        policy = ActivityTimePolicy(
            critical_hours=self._critical_hours,
            warning_hours=self._warning_hours,
            clock=lambda: datetime.fromtimestamp(self._clock.now_epoch()),
        )
        for act in activities:
            act.pop("_due_ts", None)
            # Once completed (submitted/graded), late_status is no longer active
            if (
                normalize_submission_status(act.get("submission_status"))
                in COMPLETED_SUBMISSION_STATUSES
                and act.get("late_status") == "late_allowed"
            ):
                act["late_status"] = "closed"
            act["urgency"] = policy.evaluate(act).urgency
            url = str(act.get("url") or "")
            if url and normalize_submission_status(act.get("submission_status")) != "unknown":
                self._cached_status_by_url[url] = {
                    "submission_status": act["submission_status"],
                    "source": act.get("source"),
                    "details": {
                        "status_data": dict(
                            (act.get("details") or {}).get("status_data") or {}
                        ),
                        "quiz_attempt_status": (act.get("details") or {}).get(
                            "quiz_attempt_status"
                        ),
                    },
                }

        server_ts = self._resolve_server_ts()
        return SiteSyncResult(
            site_identity=self._site_identity,
            activities=activities,
            courses=courses,
            userid=userid,
            server_ts=server_ts,
            tier2_full_reconciled=tier2_full,
            ok=True,
        )
