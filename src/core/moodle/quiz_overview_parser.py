"""Pure DI dual-version Moodle 4.3 / 4.5 quiz overview HTML parser.

Supports both:
- Moodle 4.5 ``mod_quiz/list_of_attempts`` (``div.card`` + ``table.quizreviewsummary``)
  emitted newest-first and sorted ascending by ``attempt_number``.
- Moodle 4.3 ``table.quizattemptsummary`` with mixed VI/EN headers (including live
  ``"Làm lại"``), 4-column single-attempt tables omitting the Attempt column, and
  review links emitted as either ``<a>`` or ``<form method="post" action*="review.php">``.

Strictly zero imports from ``config``, ``platform_utils``, ``gui``, ``analytics``,
``diagnostics``, or ``core.ws_functions``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import html
import re
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit

from bs4 import BeautifulSoup

from core.html_compat import BS4_PARSER

_SAFE_SCHEMES = frozenset({"http", "https"})

_DASH_VALUES = frozenset({"-", "–", "—", "--", "n/a"})

_NO_GRADE_PHRASES = (
    "not yet graded",
    "chưa được chấm",
    "chưa chấm",
    "chưa có điểm",
    "not graded",
)

_STATE_CANONICAL_MAP: dict[str, tuple[str, str]] = {
    "finished": ("finished", "Đã hoàn thành"),
    "đã xong": ("finished", "Đã hoàn thành"),
    "đã hoàn thành": ("finished", "Đã hoàn thành"),
    "hoàn thành": ("finished", "Đã hoàn thành"),
    "submitted": ("finished", "Đã hoàn thành"),
    "in progress": ("in_progress", "Đang làm"),
    "inprogress": ("in_progress", "Đang làm"),
    "đang hoàn thiện": ("in_progress", "Đang làm"),
    "đang làm": ("in_progress", "Đang làm"),
    "đang thực hiện": ("in_progress", "Đang làm"),
    "overdue": ("overdue", "Quá hạn"),
    "quá hạn": ("overdue", "Quá hạn"),
    "never submitted": ("abandoned", "Đã hủy"),
    "không bao giờ được nộp": ("abandoned", "Đã hủy"),
    "abandoned": ("abandoned", "Đã hủy"),
    "đã hủy": ("abandoned", "Đã hủy"),
    "đã huỷ": ("abandoned", "Đã hủy"),
    "chưa hoàn thành": ("abandoned", "Đã hủy"),
}

_STATE_PREFIX_SPLITTER = re.compile(
    r"^(finished|đã xong|đã hoàn thành|in progress|đang hoàn thiện|đang làm|"
    r"overdue|quá hạn|never submitted|không bao giờ được nộp|đã h[uủ]y)"
    r"\s+(?:submitted|đã nộp|nộp lúc)?\s*(.+)$",
    re.IGNORECASE,
)

_SUBMITTED_PREFIX_RE = re.compile(
    r"^(?:submitted|đã nộp|nộp lúc)\s*[:：\-]?\s*",
    re.IGNORECASE,
)

_PERCENT_PAREN_RE = re.compile(r"\([^)]*%[^)]*\)")
_NUM_RE = re.compile(r"\d+(?:[.,]\d+)?")
_HEADER_MAX_RE = re.compile(r"/\s*(\d+(?:[.,]\d+)?)")

_ATTEMPTS_ALLOWED_RE = re.compile(
    r"(?:attempts\s+allowed|số\s+lần\s+(?:được\s+phép\s+)?(?:làm\s+bài|thử)(?:\s+cho\s+phép)?|cho\s+phép\s+làm\s+lại)\s*[:：]\s*(\d+)",
    re.IGNORECASE,
)
_TIME_LIMIT_LINE_RE = re.compile(
    r"(?:time\s+limit|thời\s+gian\s+làm\s+bài|giới\s+hạn\s+thời\s+gian)\s*[:：]\s*(.+)",
    re.IGNORECASE,
)
_GRADE_METHOD_LINE_RE = re.compile(
    r"(?:grading\s+method|cách\s+tính\s+điểm|phương\s+pháp\s+chấm(?:\s+điểm)?)\s*[:：]\s*(.+)",
    re.IGNORECASE,
)

_DURATION_UNIT_RE = re.compile(
    r"(\d+)\s*(days?|ngày|hours?|hrs?|giờ|mins?|minutes?|phút|secs?|seconds?|giây)",
    re.IGNORECASE,
)

_SEB_PHRASES = (
    "safe exam browser",
    "trình duyệt thi an toàn",
)

_PASSWORD_PHRASES = (
    "require a password",
    "requires a password",
    "know the quiz password",
    "quiz password",
    "password to attempt",
    "cần biết mật khẩu",
    "yêu cầu mật khẩu",
    "mật khẩu bài trắc nghiệm",
    "mật khẩu bài kiểm tra",
    "mật khẩu để làm bài",
)

_PREVENT_PHRASES = (
    "no more attempts",
    "no attempts remaining",
    "không cho phép nhiều lần thử",
    "không còn lần kiểm tra",
    "không còn lượt làm bài",
    "đã hết số lần",
    "quiz is closed",
    "quiz has closed",
    "quiz closed",
    "bài trắc nghiệm kết thúc",
    "bài trắc nghiệm đã đóng",
    "bài trắc nghiệm chưa mở",
    "currently not available",
    "not currently available",
    "safe exam browser",
    "trình duyệt thi an toàn",
)

_CONTINUE_BUTTON_PHRASES = (
    "continue attempt",
    "continue the attempt",
    "continue your attempt",
    "continue the last attempt",
    "resume attempt",
    "tiếp tục lần làm bài",
    "tiếp tục",
    "làm tiếp",
)

_REATTEMPT_BUTTON_PHRASES = (
    "re-attempt quiz",
    "reattempt quiz",
    "try another attempt",
    "làm lại bài trắc nghiệm",
    "thực hiện lại đề thi",
)

_START_BUTTON_PHRASES = (
    "attempt quiz",
    "start attempt",
    "start a new attempt",
    "thực hiện bài trắc nghiệm",
    "thực hiện đề thi",
    "bắt đầu làm bài",
    "làm bài",
)


@dataclass(frozen=True, slots=True)
class ParsedQuizAttempt:
    """Single normalized quiz attempt scraped from Moodle 4.3 or 4.5 overview HTML."""

    attempt_number: int
    attempt_id: int = 0
    cmid: int = 0
    state: str = "unknown"  # "finished" | "in_progress" | "overdue" | "abandoned" | "unknown"
    raw_state: str = ""
    state_label: str = ""
    time_submitted: str = ""
    started_on: str = ""
    completed_on: str = ""
    duration_text: str = ""
    marks_text: str = ""
    grade_text: str = ""
    grade_value: float | None = None
    max_grade: float | None = None
    review_url: str = ""
    review_permitted: bool = False
    review_notice: str = ""


@dataclass(frozen=True, slots=True)
class ParsedQuizOverview:
    """Unified Moodle 4.3 / 4.5 quiz overview parsed from ``/mod/quiz/view.php`` HTML."""

    title: str = ""
    intro_html: str = ""
    cmid: int = 0
    attempts: tuple[ParsedQuizAttempt, ...] = ()
    time_open_text: str = ""
    time_close_text: str = ""
    time_open: int = 0
    time_close: int = 0
    time_limit_text: str = ""
    time_limit_seconds: int = 0
    max_attempts: int = 0
    attempts_allowed_text: str = ""
    grade_method: str = ""
    quiz_info: tuple[str, ...] = ()
    prevent_messages: tuple[str, ...] = ()
    access_rules: tuple[str, ...] = ()
    requires_seb: bool = False
    requires_password: bool = False
    has_start_action: bool = False
    has_continue_action: bool = False
    has_reattempt_action: bool = False
    final_grade_text: str = ""
    final_grade_value: float | None = None
    moodle_format: str = "unknown"  # "m405_cards" | "m403_table" | "unknown"

    @property
    def has_unfinished_attempt(self) -> bool:
        if any(att.state in {"in_progress", "overdue"} for att in self.attempts):
            return True
        return bool(self.has_continue_action)

    @property
    def attempts_remaining(self) -> int | None:
        if self.max_attempts <= 0:
            return None
        return max(0, self.max_attempts - len(self.attempts))

    @property
    def latest_reviewable_attempt(self) -> ParsedQuizAttempt | None:
        for att in reversed(self.attempts):
            if att.review_permitted and att.review_url:
                return att
        return None

    @property
    def canonical_submission_status(self) -> str:
        if not self.attempts:
            return "not_submitted"
        states = {att.state for att in self.attempts}
        has_grade = (
            self.final_grade_value is not None
            or any(att.grade_value is not None for att in self.attempts)
        )
        if "finished" in states and has_grade:
            return "graded"
        if "finished" in states:
            return "submitted"
        if "in_progress" in states:
            return "in_progress"
        if "overdue" in states:
            return "overdue"
        if "abandoned" in states:
            return "abandoned"
        return "attempted"


def _clean_text(node: Any) -> str:
    if node is None:
        return ""
    return " ".join(node.get_text(" ", strip=True).split())


def _norm(text: str) -> str:
    return " ".join(str(text or "").strip().casefold().split())


def _safe_http_url(url: str) -> str:
    candidate = str(url or "").strip()
    if not candidate or any(ord(ch) < 32 or ord(ch) == 127 for ch in candidate):
        return ""
    parsed = urlsplit(candidate)
    if parsed.scheme.casefold() in _SAFE_SCHEMES and parsed.netloc:
        return candidate
    return ""


def _origin_from_url(url: str) -> str:
    parsed = urlsplit(str(url or "").strip())
    if parsed.scheme.casefold() in _SAFE_SCHEMES and parsed.netloc:
        return f"{parsed.scheme.casefold()}://{parsed.netloc.casefold()}"
    return ""


def _quiz_join_base(base_url: str) -> str:
    clean = _safe_http_url(base_url)
    if not clean:
        return ""
    parsed = urlsplit(clean)
    origin = f"{parsed.scheme.casefold()}://{parsed.netloc.casefold()}"
    if "/mod/quiz/" in parsed.path.casefold():
        return clean
    return f"{origin}/mod/quiz/view.php"


def _parse_int_positive(raw: Any) -> int:
    text = str(raw or "").strip()
    if not text:
        return 0
    if text.isdigit():
        val = int(text)
        return val if val > 0 else 0
    match = re.search(r"\d+", text)
    if match:
        val = int(match.group(0))
        return val if val > 0 else 0
    return 0


def _parse_decimal(raw: str) -> float | None:
    text = str(raw or "").strip()
    if not text or text.casefold() in _DASH_VALUES:
        return None
    try:
        return float(text.replace(",", "."))
    except ValueError:
        return None


def _parse_grade_pair(
    text: str, *, fallback_max_grade: float | None = None
) -> tuple[float | None, float | None]:
    cleaned = " ".join(str(text or "").strip().split())
    if not cleaned:
        return None, fallback_max_grade
    folded = cleaned.casefold()
    if folded in _DASH_VALUES or any(phrase in folded for phrase in _NO_GRADE_PHRASES):
        return None, fallback_max_grade

    stripped = _PERCENT_PAREN_RE.sub("", cleaned)
    nums = _NUM_RE.findall(stripped)
    if not nums:
        return None, fallback_max_grade
    grade_val = _parse_decimal(nums[0])
    max_val = _parse_decimal(nums[1]) if len(nums) >= 2 else fallback_max_grade
    return grade_val, max_val


_GRADE_MARKER_TOKENS = (
    "/",
    "out of",
    "trên",
    "trong tổng số",
    "grade",
    "điểm",
    "%",
)

_EN_MONTHS: dict[str, int] = {
    "january": 1,
    "jan": 1,
    "february": 2,
    "feb": 2,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "may": 5,
    "june": 6,
    "jun": 6,
    "july": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sep": 9,
    "sept": 9,
    "october": 10,
    "oct": 10,
    "november": 11,
    "nov": 11,
    "december": 12,
    "dec": 12,
}

_VI_MONTH_WORDS: tuple[tuple[str, int], ...] = (
    ("tháng mười hai", 12),
    ("tháng mười một", 11),
    ("tháng mười", 10),
    ("tháng chín", 9),
    ("tháng tám", 8),
    ("tháng bảy", 7),
    ("tháng sáu", 6),
    ("tháng năm", 5),
    ("tháng tư", 4),
    ("tháng ba", 3),
    ("tháng hai", 2),
    ("tháng một", 1),
    ("tháng giêng", 1),
    ("tháng chạp", 12),
)

_DMY_MONTH_NAME_RE = re.compile(
    r"\b(\d{1,2})\s+([a-zà-ỹ]+(?:\s+[a-zà-ỹ]+){0,2}|\d{1,2})\s*,?\s*(?:năm\s+)?(\d{4})\b",
    re.IGNORECASE,
)
_MDY_MONTH_NAME_RE = re.compile(
    r"\b([a-z]+)\s+(\d{1,2})\s*,\s*(\d{4})\b",
    re.IGNORECASE,
)
_VI_NUMERIC_MONTH_RE = re.compile(
    r"\b(\d{1,2})\s+(?:tháng|thg)\s*(\d{1,2})\s*,?\s*(?:năm\s+)?(\d{4})\b",
    re.IGNORECASE,
)
_SLASH_DMY_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")
_ISO_YMD_RE = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
_TIME_HM_RE = re.compile(
    r"\b(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(am|pm|sa|ch)?\b",
    re.IGNORECASE,
)


def _has_grade_marker(text: str) -> bool:
    low = str(text or "").casefold()
    return any(tok in low for tok in _GRADE_MARKER_TOKENS)


def _parse_moodle_date_to_epoch(text: str) -> int:
    """Parse Moodle EN or VI `.activity-dates` strings into a local Unix epoch (0 on failure)."""
    raw = " ".join(str(text or "").strip().split())
    if not raw:
        return 0
    low = raw.casefold()

    year = month = day = 0

    # 1. Vietnamese word months: e.g. "Thứ hai, 1 Tháng mười hai 2025, 8:00 AM"
    for vi_word, m_num in _VI_MONTH_WORDS:
        if vi_word in low:
            pat = re.compile(
                rf"\b(\d{{1,2}})\s+{re.escape(vi_word)}\s*,?\s*(?:năm\s+)?(\d{{4}})\b",
                re.IGNORECASE,
            )
            match = pat.search(low)
            if match:
                day = int(match.group(1))
                month = m_num
                year = int(match.group(2))
                break

    # 2. Vietnamese numeric month: "1 Tháng 12 2025" / "1 Thg 12 2025"
    if not year:
        m_vi_num = _VI_NUMERIC_MONTH_RE.search(low)
        if m_vi_num:
            day = int(m_vi_num.group(1))
            month = int(m_vi_num.group(2))
            year = int(m_vi_num.group(3))

    # 3. English DD Month YYYY: "1 December 2025" / "12 Dec 2025"
    if not year:
        for match in _DMY_MONTH_NAME_RE.finditer(low):
            cand_month = _EN_MONTHS.get(match.group(2).strip())
            if cand_month is not None:
                day = int(match.group(1))
                month = cand_month
                year = int(match.group(3))
                break

    # 4. English Month DD, YYYY: "December 1, 2025"
    if not year:
        m_mdy = _MDY_MONTH_NAME_RE.search(low)
        if m_mdy:
            cand_month = _EN_MONTHS.get(m_mdy.group(1).strip())
            if cand_month is not None:
                month = cand_month
                day = int(m_mdy.group(2))
                year = int(m_mdy.group(3))

    # 5. ISO YYYY-MM-DD or DD/MM/YYYY
    if not year:
        m_iso = _ISO_YMD_RE.search(low)
        if m_iso:
            year = int(m_iso.group(1))
            month = int(m_iso.group(2))
            day = int(m_iso.group(3))
    if not year:
        m_slash = _SLASH_DMY_RE.search(low)
        if m_slash:
            day = int(m_slash.group(1))
            month = int(m_slash.group(2))
            year = int(m_slash.group(3))

    if not (year and 1 <= month <= 12 and 1 <= day <= 31):
        return 0

    hour = minute = second = 0
    m_time = _TIME_HM_RE.search(low)
    if m_time:
        hour = int(m_time.group(1))
        minute = int(m_time.group(2))
        second = int(m_time.group(3) or 0)
        meridiem = (m_time.group(4) or "").casefold()
        if meridiem in {"pm", "ch"} and hour < 12:
            hour += 12
        elif meridiem in {"am", "sa"} and hour == 12:
            hour = 0

    try:
        dt = datetime(year, month, day, hour, minute, second)
        ts = int(dt.timestamp())
        return ts if ts > 0 else 0
    except (ValueError, OSError, OverflowError):
        return 0


def _parse_duration_seconds(text: str) -> int:
    total = 0
    for amount_raw, unit_raw in _DURATION_UNIT_RE.findall(str(text or "")):
        amount = int(amount_raw)
        unit = unit_raw.casefold()
        if unit.startswith(("day", "ngày")):
            total += amount * 86400
        elif unit.startswith(("hour", "hr", "giờ")):
            total += amount * 3600
        elif unit.startswith(("min", "phút")):
            total += amount * 60
        elif unit.startswith(("sec", "giây")):
            total += amount
    return total


def _normalize_state_cell(cell: Any) -> tuple[str, str, str, str]:
    """Return ``(canonical_state, raw_state, state_label, time_submitted)``."""
    if cell is None:
        return "unknown", "", "", ""

    time_submitted = ""
    raw_state = ""

    if hasattr(cell, "select"):
        clone = BeautifulSoup(str(cell), BS4_PARSER)
        details_nodes = clone.select(".statedetails")
        if details_nodes:
            details_text = " ".join(_clean_text(node) for node in details_nodes).strip()
            time_submitted = _SUBMITTED_PREFIX_RE.sub("", details_text).strip()
            for node in details_nodes:
                node.decompose()
        raw_state = _clean_text(clone)
    else:
        raw_state = " ".join(str(cell).split())

    folded = _norm(raw_state)
    if folded not in _STATE_CANONICAL_MAP:
        split_match = _STATE_PREFIX_SPLITTER.match(raw_state)
        if split_match:
            raw_state = split_match.group(1).strip()
            if not time_submitted:
                time_submitted = _SUBMITTED_PREFIX_RE.sub(
                    "", split_match.group(2).strip()
                ).strip()
            folded = _norm(raw_state)

    if folded in _STATE_CANONICAL_MAP:
        canonical, label = _STATE_CANONICAL_MAP[folded]
        return canonical, raw_state, label, time_submitted

    return "unknown", raw_state, raw_state, time_submitted


def _build_canonical_review_url(
    origin: str, attempt_id: int, cmid: int
) -> str:
    if attempt_id <= 0 or not origin:
        return ""
    if cmid > 0:
        return f"{origin}/mod/quiz/review.php?attempt={attempt_id}&cmid={cmid}&showall=1"
    return f"{origin}/mod/quiz/review.php?attempt={attempt_id}&showall=1"


def _extract_review_target(
    container: Any,
    *,
    base_url: str,
    fallback_cmid: int = 0,
) -> tuple[int, int, str, bool, str]:
    """Extract ``(attempt_id, cmid, review_url, review_permitted, review_notice)``.

    Inspects BOTH ``a[href*='review.php']`` and ``form[action*='review.php']``
    (required for live Moodle 4.3 ``courses.ut.edu.vn`` where review buttons are
    POST forms with zero ``<a>`` links).
    """
    if container is None:
        return 0, fallback_cmid, "", False, ""

    join_base = _quiz_join_base(base_url)
    expected_origin = _origin_from_url(base_url)

    # 1. Check <a> links pointing to review.php
    for anchor in container.select("a[href*='review.php']"):
        href = html.unescape(str(anchor.get("href") or "").strip())
        if not href:
            continue
        resolved = _safe_http_url(urljoin(join_base, href) if join_base else href)
        if not resolved:
            continue
        parsed = urlsplit(resolved)
        res_origin = f"{parsed.scheme.casefold()}://{parsed.netloc.casefold()}"
        if expected_origin and res_origin != expected_origin:
            continue
        if not parsed.path.casefold().endswith("/mod/quiz/review.php"):
            continue
        qs = parse_qs(parsed.query)
        attempt_id = _parse_int_positive((qs.get("attempt") or [""])[0])
        cmid = _parse_int_positive((qs.get("cmid") or [""])[0]) or fallback_cmid
        if attempt_id > 0:
            canonical = _build_canonical_review_url(res_origin, attempt_id, cmid)
            return attempt_id, cmid, canonical, True, ""

    # 2. Check <form action*="review.php"> (Moodle 4.3 live POST form review button)
    for form in container.select("form[action*='review.php']"):
        action = html.unescape(str(form.get("action") or "").strip())
        if not action:
            continue
        resolved = _safe_http_url(urljoin(join_base, action) if join_base else action)
        if not resolved:
            continue
        parsed = urlsplit(resolved)
        res_origin = f"{parsed.scheme.casefold()}://{parsed.netloc.casefold()}"
        if expected_origin and res_origin != expected_origin:
            continue
        if not parsed.path.casefold().endswith("/mod/quiz/review.php"):
            continue
        qs = parse_qs(parsed.query)
        attempt_id = _parse_int_positive((qs.get("attempt") or [""])[0])
        cmid = _parse_int_positive((qs.get("cmid") or [""])[0])

        for inp in form.select("input[name]"):
            name = str(inp.get("name") or "").strip().casefold()
            val = str(inp.get("value") or "").strip()
            if name == "attempt" and attempt_id <= 0:
                attempt_id = _parse_int_positive(val)
            elif name == "cmid" and cmid <= 0:
                cmid = _parse_int_positive(val)

        if cmid <= 0:
            cmid = fallback_cmid
        if attempt_id > 0:
            canonical = _build_canonical_review_url(res_origin, attempt_id, cmid)
            return attempt_id, cmid, canonical, True, ""

    # 3. No review link/form found -> check .noreviewmessage or isolated non-table notice leaf
    norev_el = container.select_one(".noreviewmessage")
    notice = _clean_text(norev_el)
    if not notice:
        denial_phrases = ("not permitted", "không được phép", "chưa cho phép")
        tag_name = str(getattr(container, "name", "") or "").casefold()
        if tag_name in {"td", "th"}:
            raw_txt = _clean_text(container)
            if any(phrase in raw_txt.casefold() for phrase in denial_phrases):
                notice = raw_txt
        else:
            for leaf in container.select("p, span, div, small, em, strong"):
                if leaf.find_parent("table") is not None or leaf.find("table") is not None:
                    continue
                if leaf.find(["p", "div"]) is not None:
                    continue
                leaf_txt = _clean_text(leaf)
                if (
                    leaf_txt
                    and len(leaf_txt) <= 200
                    and any(phrase in leaf_txt.casefold() for phrase in denial_phrases)
                ):
                    notice = leaf_txt
                    break
    return 0, fallback_cmid, "", False, notice


def _is_scaled_grade_text(text: str) -> bool:
    low = str(text or "").casefold()
    return (
        "out of" in low
        or "trên" in low
        or "trong tổng số" in low
        or "%" in low
    )


def _parse_m405_attempt_cards(
    root: Any, *, base_url: str, fallback_cmid: int
) -> list[ParsedQuizAttempt]:
    cards = [
        card
        for card in root.select("div.card")
        if card.select_one("table.quizreviewsummary") is not None
    ]
    if not cards:
        return []

    parsed_entries: list[tuple[int, int, ParsedQuizAttempt]] = []
    total_cards = len(cards)
    for idx, card in enumerate(cards):
        heading = card.select_one("h4.card-title, h3.card-title, .card-title, .card-header")
        heading_txt = _clean_text(heading)
        explicit_num = _parse_int_positive(heading_txt)
        # Moodle 4.5 reverses the attempt list (newest first), so fallback order is reversed
        attempt_num = explicit_num if explicit_num > 0 else (total_cards - idx)

        state = "unknown"
        raw_state = ""
        state_label = ""
        time_submitted = ""
        started_on = ""
        completed_on = ""
        duration_text = ""
        marks_rows: list[str] = []
        grade_rows: list[str] = []
        diem_rows: list[str] = []
        review_row_cell: Any = None

        summary_table = card.select_one("table.quizreviewsummary")
        rows = (
            summary_table.select("tbody tr")
            or summary_table.select("tr")
            if summary_table is not None
            else []
        )
        for tr in rows:
            th = tr.find("th")
            td = tr.find("td")
            if th is None or td is None:
                continue
            key = _norm(_clean_text(th))
            val_text = _clean_text(td)
            if not key:
                continue

            if key in {"status", "state", "trạng thái"} or "status" in key or "trạng thái" in key:
                state, raw_state, state_label, ts = _normalize_state_cell(td)
                if ts:
                    time_submitted = ts
            elif key.startswith(("started", "bắt đầu")):
                started_on = val_text
            elif key.startswith(("completed", "kết thúc")):
                completed_on = val_text
                if not time_submitted:
                    time_submitted = val_text
            elif (
                key in {"duration", "time taken", "thời gian thực hiện"}
                or "duration" in key
                or "time taken" in key
                or "thời gian" in key
            ):
                duration_text = val_text
            elif key.startswith("grade") or "final grade" in key:
                if val_text:
                    grade_rows.append(val_text)
            elif key.startswith("marks") or "điểm số" in key:
                if val_text:
                    marks_rows.append(val_text)
            elif key.startswith("điểm"):
                if val_text:
                    diem_rows.append(val_text)
            elif key in {"review", "xem lại"}:
                review_row_cell = td

        # Pick last scaled grade row across multi-grade-item / duplicate VI "Điểm" rows
        marks_text = ""
        grade_text = ""
        if grade_rows:
            marks_text = marks_rows[-1] if marks_rows else ""
            scaled = [g for g in grade_rows if _is_scaled_grade_text(g)]
            grade_text = scaled[-1] if scaled else grade_rows[-1]
        elif diem_rows:
            if len(diem_rows) >= 2:
                marks_text = marks_rows[-1] if marks_rows else diem_rows[0]
                scaled = [g for g in diem_rows if _is_scaled_grade_text(g)]
                grade_text = scaled[-1] if scaled else diem_rows[-1]
            else:
                marks_text = marks_rows[-1] if marks_rows else ""
                grade_text = diem_rows[0]
        elif marks_rows:
            marks_text = marks_rows[-1]
            grade_text = marks_rows[-1]

        grade_val, max_grade = _parse_grade_pair(grade_text or marks_text)

        review_container = card.select_one(".card-body") or card
        attempt_id, cmid, review_url, review_permitted, review_notice = (
            _extract_review_target(
                review_container,
                base_url=base_url,
                fallback_cmid=fallback_cmid,
            )
        )
        if not review_permitted and review_row_cell is not None:
            r_aid, r_cmid, r_url, r_ok, r_notice = _extract_review_target(
                review_row_cell,
                base_url=base_url,
                fallback_cmid=fallback_cmid,
            )
            if r_ok or (not review_notice and r_notice):
                attempt_id, cmid, review_url, review_permitted, review_notice = (
                    r_aid,
                    r_cmid,
                    r_url,
                    r_ok,
                    r_notice,
                )

        parsed_entries.append(
            (
                attempt_num,
                total_cards - idx,
                ParsedQuizAttempt(
                    attempt_number=attempt_num,
                    attempt_id=attempt_id,
                    cmid=cmid,
                    state=state,
                    raw_state=raw_state,
                    state_label=state_label,
                    time_submitted=time_submitted or completed_on,
                    started_on=started_on,
                    completed_on=completed_on,
                    duration_text=duration_text,
                    marks_text=marks_text,
                    grade_text=grade_text,
                    grade_value=grade_val,
                    max_grade=max_grade,
                    review_url=review_url,
                    review_permitted=review_permitted,
                    review_notice=review_notice,
                ),
            )
        )

    parsed_entries.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in parsed_entries]


def _classify_m403_headers(
    header_cells: list[Any],
) -> tuple[dict[str, int], dict[str, float | None]]:
    col_map: dict[str, int] = {}
    max_map: dict[str, float | None] = {}
    grade_cols: list[tuple[int, float | None, bool]] = []

    for idx, th in enumerate(header_cells):
        text = _clean_text(th)
        key = _norm(text)
        m_max = _HEADER_MAX_RE.search(text)
        col_max = _parse_decimal(m_max.group(1)) if m_max else None

        if any(
            tok in key
            for tok in ("attempt", "làm lại", "lần thử", "lần làm", "lượt")
        ) and "review" not in key:
            col_map.setdefault("attempt", idx)
        elif any(tok in key for tok in ("state", "status", "trạng thái")):
            col_map.setdefault("state", idx)
        elif any(tok in key for tok in ("review", "xem lại")):
            col_map.setdefault("review", idx)
        elif any(tok in key for tok in ("feedback", "phản hồi")):
            col_map.setdefault("feedback", idx)
        elif "marks" in key or "điểm số" in key:
            grade_cols.append((idx, col_max, False))
        elif "grade" in key or "điểm" in key:
            grade_cols.append((idx, col_max, True))

    if len(grade_cols) == 1:
        idx, col_max, is_grade = grade_cols[0]
        target_key = "grade" if is_grade else "marks"
        col_map[target_key] = idx
        max_map[target_key] = col_max
    elif len(grade_cols) >= 2:
        # First marks/grade column is raw marks, last column is scaled final grade
        first_idx, first_max, _ = grade_cols[0]
        last_idx, last_max, _ = grade_cols[-1]
        col_map["marks"] = first_idx
        max_map["marks"] = first_max
        col_map["grade"] = last_idx
        max_map["grade"] = last_max

    return col_map, max_map


def _parse_m403_attempt_table(
    root: Any, *, base_url: str, fallback_cmid: int
) -> list[ParsedQuizAttempt]:
    table = root.select_one("table.quizattemptsummary")
    if table is None:
        return []

    header_cells = table.select("thead th")
    body_rows = table.select("tbody tr")
    if not header_cells:
        all_rows = table.select("tr")
        if all_rows and all_rows[0].find("th") is not None:
            header_cells = all_rows[0].find_all("th")
            if not body_rows:
                body_rows = all_rows[1:]
        elif not body_rows:
            body_rows = all_rows

    col_map, max_map = _classify_m403_headers(header_cells)
    attempts: list[ParsedQuizAttempt] = []
    seq = 0

    for tr in body_rows:
        cells = tr.find_all(["td", "th"], recursive=False)
        if not cells:
            continue
        if len(cells) == 1 and cells[0].get("colspan"):
            continue
        if not any(_clean_text(c) for c in cells) and tr.find("form") is None:
            continue

        seq += 1
        attempt_idx = col_map.get("attempt")
        state_idx = col_map.get("state")
        marks_idx = col_map.get("marks")
        grade_idx = col_map.get("grade")
        review_idx = col_map.get("review")

        # Fallback positional mapping when a minimal table omits <thead>
        if not col_map:
            if len(cells) >= 1 and _clean_text(cells[0]).isdigit():
                attempt_idx = 0
                state_idx = 1 if len(cells) > 1 else None
                grade_idx = 2 if len(cells) > 2 else None
                review_idx = len(cells) - 1 if len(cells) > 3 else None
            else:
                state_idx = 0
                grade_idx = 1 if len(cells) > 1 else None
                review_idx = len(cells) - 1 if len(cells) > 2 else None

        if attempt_idx is not None and attempt_idx < len(cells):
            parsed_num = _parse_int_positive(_clean_text(cells[attempt_idx]))
            attempt_num = parsed_num if parsed_num > 0 else seq
        else:
            attempt_num = seq

        state_cell = (
            cells[state_idx]
            if state_idx is not None and state_idx < len(cells)
            else None
        )
        state, raw_state, state_label, time_submitted = _normalize_state_cell(
            state_cell
        )

        marks_text = (
            _clean_text(cells[marks_idx])
            if marks_idx is not None and marks_idx < len(cells)
            else ""
        )
        grade_text = (
            _clean_text(cells[grade_idx])
            if grade_idx is not None and grade_idx < len(cells)
            else ""
        )
        if marks_text.casefold() in _DASH_VALUES:
            marks_text = ""
        if grade_text.casefold() in _DASH_VALUES:
            grade_text = ""

        fallback_max = max_map.get("grade") if grade_text else max_map.get("marks")
        grade_val, max_grade = _parse_grade_pair(
            grade_text or marks_text,
            fallback_max_grade=fallback_max,
        )

        review_cell = (
            cells[review_idx]
            if review_idx is not None and review_idx < len(cells)
            else tr
        )
        attempt_id, cmid, review_url, review_permitted, review_notice = (
            _extract_review_target(
                review_cell,
                base_url=base_url,
                fallback_cmid=fallback_cmid,
            )
        )
        if not review_permitted and review_cell is not tr:
            r_aid, r_cmid, r_url, r_ok, r_notice = _extract_review_target(
                tr,
                base_url=base_url,
                fallback_cmid=fallback_cmid,
            )
            if r_ok or (not review_notice and r_notice):
                attempt_id, cmid, review_url, review_permitted, review_notice = (
                    r_aid,
                    r_cmid,
                    r_url,
                    r_ok,
                    r_notice,
                )

        attempts.append(
            ParsedQuizAttempt(
                attempt_number=attempt_num,
                attempt_id=attempt_id,
                cmid=cmid,
                state=state,
                raw_state=raw_state,
                state_label=state_label,
                time_submitted=time_submitted,
                marks_text=marks_text,
                grade_text=grade_text,
                grade_value=grade_val,
                max_grade=max_grade,
                review_url=review_url,
                review_permitted=review_permitted,
                review_notice=review_notice,
            )
        )

    attempts.sort(key=lambda att: att.attempt_number)
    return attempts


def _extract_title(root: Any) -> str:
    for selector in ('div[role="main"] h2', ".page-header-headings h1", "h2"):
        el = root.select_one(selector)
        if el is None:
            continue
        clone = BeautifulSoup(str(el), BS4_PARSER)
        for hidden in clone.select(".sr-only, .accesshide, .visually-hidden"):
            hidden.decompose()
        txt = _clean_text(clone)
        if txt:
            return html.unescape(txt)
    return ""


def _extract_intro_html(root: Any) -> str:
    for selector in (
        "#intro .no-overflow",
        "#intro",
        ".activity-description .no-overflow",
        ".activity-description",
    ):
        el = root.select_one(selector)
        if el is not None and _clean_text(el):
            return str(el)
    return ""


def _extract_activity_dates(root: Any) -> tuple[str, str]:
    open_text = ""
    close_text = ""
    dates_box = root.select_one(".activity-dates, [data-region='activity-dates']")
    if dates_box is None:
        return open_text, close_text

    for div in dates_box.select("div"):
        txt = _clean_text(div)
        if not txt:
            continue
        low = txt.casefold()
        if any(
            low.startswith(prefix)
            for prefix in ("opened:", "opens:", "mở:", "đã mở:", "bắt đầu:")
        ):
            open_text = txt.split(":", 1)[1].strip() if ":" in txt else txt
        elif any(
            low.startswith(prefix)
            for prefix in ("closed:", "closes:", "đóng:", "đã đóng:", "kết thúc:")
        ):
            close_text = txt.split(":", 1)[1].strip() if ":" in txt else txt
    return open_text, close_text


def _extract_cmid(root: Any, base_url: str) -> int:
    qs = parse_qs(urlsplit(str(base_url or "")).query)
    for param in ("id", "cmid"):
        val = _parse_int_positive((qs.get(param) or [""])[0])
        if val > 0:
            return val
    cmid_inp = root.select_one("input[name='cmid']")
    if cmid_inp is not None:
        return _parse_int_positive(cmid_inp.get("value"))
    return 0


def parse_quiz_overview_html(
    html_text: str, base_url: str = ""
) -> ParsedQuizOverview:
    """Parse Moodle 4.3 or 4.5 ``/mod/quiz/view.php`` HTML into ``ParsedQuizOverview``."""
    raw_html = html_text or ""
    soup = BeautifulSoup(raw_html, BS4_PARSER)
    root = soup.select_one("#region-main") or soup

    cmid = _extract_cmid(root, base_url)
    title = _extract_title(root)
    intro_html = _extract_intro_html(root)
    time_open_text, time_close_text = _extract_activity_dates(root)

    # Branch 1: Moodle 4.5 div.card list_of_attempts; Branch 2: Moodle 4.3 table.quizattemptsummary
    attempts = _parse_m405_attempt_cards(root, base_url=base_url, fallback_cmid=cmid)
    moodle_format = "m405_cards" if attempts else "unknown"
    if not attempts:
        attempts = _parse_m403_attempt_table(
            root, base_url=base_url, fallback_cmid=cmid
        )
        if attempts or root.select_one("table.quizattemptsummary") is not None:
            moodle_format = "m403_table"

    if cmid <= 0:
        for att in attempts:
            if att.cmid > 0:
                cmid = att.cmid
                break

    # Parse .quizinfo & access / prevent rules
    quiz_info: list[str] = []
    prevent_messages: list[str] = []
    access_rules: list[str] = []
    max_attempts = 0
    attempts_allowed_text = ""
    time_limit_text = ""
    time_limit_seconds = 0
    grade_method = ""

    info_nodes = root.select(".quizinfo p")
    if not info_nodes:
        info_box = root.select_one(".quizinfo")
        if info_box is not None:
            info_nodes = [info_box]

    for node in info_nodes:
        line = _clean_text(node)
        if not line:
            continue
        quiz_info.append(line)
        low = line.casefold()

        m_att = _ATTEMPTS_ALLOWED_RE.search(line)
        if m_att:
            max_attempts = int(m_att.group(1))
            attempts_allowed_text = str(max_attempts)

        m_lim = _TIME_LIMIT_LINE_RE.search(line)
        if m_lim:
            time_limit_text = m_lim.group(1).strip()
            time_limit_seconds = _parse_duration_seconds(time_limit_text)

        m_gm = _GRADE_METHOD_LINE_RE.search(line)
        if m_gm:
            grade_method = m_gm.group(1).strip()

        if any(phrase in low for phrase in _PREVENT_PHRASES):
            prevent_messages.append(line)
        if any(phrase in low for phrase in _SEB_PHRASES) or any(
            phrase in low for phrase in _PASSWORD_PHRASES
        ):
            access_rules.append(line)

    # Also capture top-level alert banners inside #region-main (e.g., closed/exhausted/SEB)
    for alert in root.select(".alert-danger, .alert-warning, .quizattempt .alert"):
        msg = _clean_text(alert)
        if msg and msg not in prevent_messages:
            low = msg.casefold()
            if any(phrase in low for phrase in _PREVENT_PHRASES):
                prevent_messages.append(msg)

    root_text_low = _clean_text(root).casefold()
    raw_html_low = raw_html.casefold()

    requires_seb = (
        "quizaccess_seb" in raw_html_low
        or "seb://" in raw_html_low
        or "sebs://" in raw_html_low
        or any(phrase in root_text_low for phrase in _SEB_PHRASES)
    )
    requires_password = (
        root.select_one("input[type='password']") is not None
        or "quizpassword" in raw_html_low
        or any(phrase in root_text_low for phrase in _PASSWORD_PHRASES)
    )

    # Inspect start / continue / reattempt action buttons
    has_start_action = False
    has_continue_action = False
    has_reattempt_action = False
    for btn in root.select(
        ".quizstartbuttondiv button, .quizstartbuttondiv input[type='submit'], "
        "form[action*='startattempt.php'] button, form[action*='startattempt.php'] input[type='submit']"
    ):
        lbl = _norm(_clean_text(btn) or str(btn.get("value") or ""))
        if not lbl:
            continue
        if any(p in lbl for p in _CONTINUE_BUTTON_PHRASES):
            has_continue_action = True
        elif any(p in lbl for p in _REATTEMPT_BUTTON_PHRASES):
            has_reattempt_action = True
            has_start_action = True
        elif any(p in lbl for p in _START_BUTTON_PHRASES):
            has_start_action = True

    # Final grade banner (#feedback h3 / .quizgradefeedback)
    # Only extract grade values when explicit grade markers are present so
    # teacher prose feedback (e.g., "Hoàn thành bài 2!") never triggers false "graded".
    final_grade_text = ""
    final_grade_value: float | None = None
    feedback_h3 = root.select_one("#feedback h3, .quizgradefeedback h3, #feedback")
    if feedback_h3 is not None:
        fb_txt = _clean_text(feedback_h3)
        if fb_txt and _has_grade_marker(fb_txt):
            final_grade_text = fb_txt
            final_grade_value, _ = _parse_grade_pair(fb_txt)

    time_open_epoch = _parse_moodle_date_to_epoch(time_open_text)
    time_close_epoch = _parse_moodle_date_to_epoch(time_close_text)

    return ParsedQuizOverview(
        title=title,
        intro_html=intro_html,
        cmid=cmid,
        attempts=tuple(attempts),
        time_open_text=time_open_text,
        time_close_text=time_close_text,
        time_open=time_open_epoch,
        time_close=time_close_epoch,
        time_limit_text=time_limit_text,
        time_limit_seconds=time_limit_seconds,
        max_attempts=max_attempts,
        attempts_allowed_text=attempts_allowed_text,
        grade_method=grade_method,
        quiz_info=tuple(quiz_info),
        prevent_messages=tuple(prevent_messages),
        access_rules=tuple(access_rules),
        requires_seb=requires_seb,
        requires_password=requires_password,
        has_start_action=has_start_action,
        has_continue_action=has_continue_action,
        has_reattempt_action=has_reattempt_action,
        final_grade_text=final_grade_text,
        final_grade_value=final_grade_value,
        moodle_format=moodle_format,
    )
