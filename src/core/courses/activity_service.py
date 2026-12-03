"""Activity services & offline-testable HTML/WS parsers for Moodle course activities."""

from __future__ import annotations

from dataclasses import dataclass
import html
import logging
import re
from typing import Any, Optional, Sequence
from urllib.parse import parse_qs, parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from core.courses.models import CourseModuleItem, CourseSource
from core.html_compat import BS4_PARSER
from core.security import HTMLSanitizer

logger = logging.getLogger(__name__)

_SAFE_SCHEME_SET = frozenset({"http", "https"})


def _safe_http_url(url: Any, fallback: str = "") -> str:
    candidate = str(url or "").strip()
    if not candidate or any(ord(ch) < 32 or ord(ch) == 127 for ch in candidate):
        return fallback
    parsed = urlsplit(candidate)
    if parsed.scheme.lower() in _SAFE_SCHEME_SET and parsed.netloc:
        return candidate
    return fallback


def _same_origin(url_a: str, url_b: str) -> bool:
    pa = urlsplit(url_a)
    pb = urlsplit(url_b)
    return (
        bool(pa.netloc)
        and pa.scheme.lower() == pb.scheme.lower()
        and pa.netloc.lower() == pb.netloc.lower()
    )


def _clean_text(node: Any) -> str:
    if node is None:
        return ""
    return " ".join(node.get_text(" ", strip=True).split())


@dataclass(frozen=True, slots=True)
class AttendanceRecord:
    """Single row in a Moodle ``mod_attendance`` student history table."""

    date_str: str
    description: str
    status: str
    points: str
    remarks: str
    can_submit: bool = False
    submit_url: str = ""


@dataclass(frozen=True, slots=True)
class AttendanceSummary:
    """Normalized attendance report and optional self-check-in form payload."""

    cmid: int
    title: str
    taken_sessions: str = ""
    points_over_taken: str = ""
    percentage: str = ""
    records: tuple[AttendanceRecord, ...] = ()
    submit_form: Optional[dict[str, str]] = None
    submit_action_url: str = ""
    status_options: tuple[tuple[str, str], ...] = ()
    requires_password: bool = False
    status_message: str = ""


@dataclass(frozen=True, slots=True)
class CourseGroupEntry:
    """Single group option inside ``mod_groupselect``, ``mod_choicegroup``, or ``mod_choice``."""

    group_id: str
    name: str
    description: str = ""
    member_count_label: str = ""
    members: tuple[str, ...] = ()
    is_member: bool = False
    can_join: bool = False
    can_leave: bool = False
    action_url: str = ""
    action_fields: tuple[tuple[str, str], ...] = ()
    choice_option_id: Optional[int] = None


@dataclass(frozen=True, slots=True)
class GroupActivitySummary:
    """Unified DTO for self-enrollment groups (``groupselect``/``choicegroup``/``choice``)."""

    cmid: int
    modname: str
    title: str
    intro: str = ""
    my_group_names: tuple[str, ...] = ()
    groups: tuple[CourseGroupEntry, ...] = ()
    is_radio_choice: bool = False
    submit_url: str = ""
    submit_fields: tuple[tuple[str, str], ...] = ()
    message: str = ""


@dataclass(frozen=True, slots=True)
class QuizAttemptInfo:
    """Student's single quiz attempt summary."""

    attempt_number: int
    attempt_id: int
    state: str
    score_text: str = ""
    time_submitted: str = ""
    review_url: str = ""
    review_permitted: bool = True
    review_notice: str = ""
    has_grade: bool = False
    grade_value: Optional[float] = None


_UNGRADED_SCORE_VALUES = frozenset({"", "-", "–", "—", "--", "n/a"})
_UNGRADED_SCORE_PHRASES = (
    "not yet graded",
    "chưa được chấm",
    "chưa chấm",
    "chưa có điểm",
    "not graded",
)


def _score_text_has_numeric_grade(score_text: str) -> bool:
    cleaned = " ".join(str(score_text or "").strip().split())
    low = cleaned.casefold()
    if low in _UNGRADED_SCORE_VALUES:
        return False
    if any(phrase in low for phrase in _UNGRADED_SCORE_PHRASES):
        return False
    return bool(re.search(r"\d", cleaned))


def resolve_quiz_summary_submission_status(summary: Any) -> str:
    """Resolve canonical submission status (``graded``/``submitted``/...) from a quiz summary."""
    attempts = getattr(summary, "attempts", None) or ()
    if not attempts:
        return "unknown"
    from core.activity_status import (
        COMPLETED_SUBMISSION_STATUSES,
        normalize_submission_status,
    )

    normalized_states = [
        normalize_submission_status(getattr(att, "state", ""))
        for att in attempts
    ]
    has_completed = any(
        st in COMPLETED_SUBMISSION_STATUSES for st in normalized_states
    )
    has_graded = any(
        st == "graded"
        or (
            st in COMPLETED_SUBMISSION_STATUSES
            and (
                getattr(att, "grade_value", None) is not None
                or bool(getattr(att, "has_grade", False))
                or _score_text_has_numeric_grade(
                    str(getattr(att, "score_text", "") or "")
                )
            )
        )
        for att, st in zip(attempts, normalized_states)
    )
    if has_graded:
        return "graded"
    if has_completed:
        return "submitted"
    if "in_progress" in normalized_states:
        return "in_progress"
    if "overdue" in normalized_states:
        return "overdue"
    if "abandoned" in normalized_states:
        return "abandoned"
    return "unknown"


@dataclass(frozen=True, slots=True)
class QuizActivitySummary:
    """Metadata, access rules, and previous attempts for ``mod_quiz``."""

    cmid: int
    quiz_id: int
    title: str
    intro: str = ""
    time_open: int = 0
    time_close: int = 0
    time_limit_seconds: int = 0
    max_attempts: int = 0
    grade_method: str = ""
    access_rules: tuple[str, ...] = ()
    prevent_reasons: tuple[str, ...] = ()
    attempts: tuple[QuizAttemptInfo, ...] = ()
    can_attempt_in_webview: bool = True
    web_url: str = ""


@dataclass(frozen=True, slots=True)
class ForumPostEntry:
    """Single post inside a forum discussion thread."""

    post_id: int
    author: str
    created_at: str
    subject: str
    message_text: str
    attachments: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ForumDiscussionEntry:
    """Discussion topic row inside a Moodle forum."""

    discussion_id: int
    name: str
    author: str
    created_at: str
    num_replies: int = 0
    pinned: bool = False
    message_preview: str = ""
    discussion_url: str = ""


@dataclass(frozen=True, slots=True)
class ForumActivitySummary:
    """Forum metadata and discussions list."""

    cmid: int
    forum_id: int
    title: str
    intro: str = ""
    discussions: tuple[ForumDiscussionEntry, ...] = ()


@dataclass(frozen=True, slots=True)
class BookChapterEntry:
    """Single chapter inside a Moodle ``mod_book`` activity."""

    chapter_id: str
    title: str
    content_markdown: str
    subchapter: bool = False


@dataclass(frozen=True, slots=True)
class RichActivityPage:
    """Rendered readable chapters/HTML for ``mod_page``, ``mod_label``, or ``mod_book``."""

    cmid: int
    modname: str
    title: str
    intro_markdown: str = ""
    chapters: tuple[BookChapterEntry, ...] = ()


@dataclass(frozen=True, slots=True)
class QuizReviewChoice:
    """Single answer option or matching pair inside a Moodle quiz attempt review."""

    label: str
    text: str
    is_selected: bool = False
    state: str = "neutral"  # "correct" | "incorrect" | "partial" | "neutral"
    feedback: str = ""


@dataclass(frozen=True, slots=True)
class QuizReviewQuestion:
    """Structured question item extracted from Moodle ``mod_quiz`` review HTML/WS."""

    display_number: str
    slot: str
    question_code: str = ""
    qtype: str = ""
    state_kind: str = "neutral"  # "correct" | "incorrect" | "partial" | "complete" | "unanswered"
    status_label: str = ""
    mark: str = ""
    max_mark: str = ""
    question_text: str = ""
    choices: tuple[QuizReviewChoice, ...] = ()
    student_response_text: str = ""
    right_answer_text: str = ""
    specific_feedback: str = ""
    general_feedback: str = ""
    media_hints: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class QuizAttemptReviewReport:
    """Complete parsed quiz attempt review with score metrics and ordered questions."""

    attempt_id: int
    attempt_number: int = 1
    state_label: str = ""
    grade_text: str = ""
    raw_score_text: str = ""
    duration_text: str = ""
    finished_at_text: str = ""
    correct_count: int = 0
    incorrect_count: int = 0
    partial_count: int = 0
    unanswered_count: int = 0
    questions: tuple[QuizReviewQuestion, ...] = ()
    has_rich_media: bool = False
    media_hints: tuple[str, ...] = ()
    review_not_permitted: bool = False
    notice: str = ""


_NON_READABLE_TAGS = (
    "script",
    "style",
    "noscript",
    "template",
    "svg",
    "canvas",
    "head",
    "title",
    "meta",
    "link",
    "iframe",
    "object",
    "embed",
)
_GIFT_PREFIX_RE = re.compile(
    r"^\s*(#{1,6}\s+)?::((?:(?!::)[^\r\n]){1,120})::(?:\s*\[(?:html|markdown|moodle|plain)\])?\s*",
    re.IGNORECASE,
)
_FORMAT_TAG_PREFIX_RE = re.compile(
    r"^\s*\[(?:html|markdown|moodle|plain)\]\s*",
    re.IGNORECASE,
)
_LONG_UNDERSCORE_RE = re.compile(r"_{4,}")
_RIGHT_ANSWER_PREFIX_RE = re.compile(
    r"^\s*(?:"
    r"the\s+correct\s+answers?\s+(?:is|are)"
    r"|correct\s+answers?"
    r"|câu\s+trả\s+lời\s+đúng\s+là"
    r"|các\s+câu\s+trả\s+lời\s+đúng\s+là"
    r"|đáp\s+án\s+đúng\s+là"
    r")\s*[:：\-]?\s*",
    re.IGNORECASE,
)
_BLOCK_HTML_TAGS = frozenset(
    {
        "h1", "h2", "h3", "h4", "h5", "h6",
        "p", "ul", "ol", "li", "pre", "blockquote", "table", "hr",
        "div", "section", "article", "main", "header", "footer", "aside",
        "dl", "dt", "dd", "figure", "figcaption", "form", "fieldset",
    }
)


def clean_moodle_question_text(raw_text: str) -> tuple[str, str]:
    """Strip GIFT ``::CODE::[html]`` artifacts and normalize blanks; return ``(text, code)``."""
    text = html.unescape(str(raw_text or "")).strip()
    if not text:
        return "", ""
    code = ""
    match = _GIFT_PREFIX_RE.match(text)
    if match:
        heading_prefix = (match.group(1) or "").strip()
        code = " ".join(match.group(2).split())
        rest = text[match.end() :].lstrip()
        rest = _FORMAT_TAG_PREFIX_RE.sub("", rest).strip()
        text = f"{heading_prefix} {rest}".strip() if (heading_prefix and rest) else rest
    else:
        text = _FORMAT_TAG_PREFIX_RE.sub("", text).strip()
    text = _LONG_UNDERSCORE_RE.sub(" ______ ", text)
    lines = [" ".join(line.split()) for line in text.splitlines()]
    cleaned = "\n".join(line for line in lines if line).strip()
    return cleaned, code


def _render_md_table(table_el: Any) -> str:
    rows: list[list[str]] = []
    for tr in table_el.find_all("tr"):
        cells = [
            _clean_text(cell).replace("|", "\\|")
            for cell in tr.find_all(["th", "td"], recursive=False)
        ]
        if any(cells):
            rows.append(cells)
    if not rows:
        return ""
    col_count = min(24, max(len(r) for r in rows))
    if col_count <= 0:
        return ""
    norm_rows = [
        [r[i] if i < len(r) else "" for i in range(col_count)]
        for r in rows[:80]
    ]
    header = "| " + " | ".join(norm_rows[0]) + " |"
    sep = "| " + " | ".join("---" for _ in range(col_count)) + " |"
    body = ["| " + " | ".join(r) + " |" for r in norm_rows[1:]]
    return "\n".join([header, sep, *body])


def _html_to_readable_markdown(raw_html: str) -> str:
    from bs4.element import NavigableString, Tag

    raw_soup = BeautifulSoup(raw_html or "", BS4_PARSER)
    for junk in list(raw_soup.find_all(_NON_READABLE_TAGS)):
        if not getattr(junk, "decomposed", False):
            junk.decompose()
    HTMLSanitizer.sanitize_soup(raw_soup)
    root = raw_soup.body if raw_soup.body is not None else raw_soup
    blocks: list[str] = []
    inline_buf: list[str] = []

    def _flush_inline() -> None:
        if not inline_buf:
            return
        merged = " ".join("".join(inline_buf).split())
        inline_buf.clear()
        if merged:
            blocks.append(merged)

    def _li_own_text(li_el: Tag) -> str:
        parts: list[str] = []
        for ch in li_el.children:
            if isinstance(ch, Tag) and ch.name and ch.name.lower() in {"ul", "ol"}:
                continue
            if isinstance(ch, NavigableString):
                parts.append(str(ch))
            elif isinstance(ch, Tag):
                if ch.name.lower() == "br":
                    parts.append(" ")
                else:
                    parts.append(ch.get_text(" ", strip=False))
        return " ".join("".join(parts).split())

    def _walk_list(list_el: Tag, depth: int = 0) -> list[str]:
        ordered = list_el.name.lower() == "ol"
        out: list[str] = []
        indent = "  " * min(depth, 4)
        idx = 0
        for child in list_el.children:
            if not isinstance(child, Tag) or (child.name or "").lower() != "li":
                continue
            idx += 1
            txt = _li_own_text(child)
            marker = f"{idx}." if ordered else "-"
            if txt:
                out.append(f"{indent}{marker} {txt}")
            for sub in child.children:
                if isinstance(sub, Tag) and (sub.name or "").lower() in {"ul", "ol"}:
                    out.extend(_walk_list(sub, depth + 1))
        return out

    def _walk(node: Any) -> None:
        for child in getattr(node, "children", ()):
            if isinstance(child, NavigableString):
                inline_buf.append(str(child))
                continue
            if not isinstance(child, Tag):
                continue
            tag = (child.name or "").lower()
            if tag == "br":
                inline_buf.append(" ")
                continue
            if tag not in _BLOCK_HTML_TAGS:
                inline_buf.append(child.get_text(" ", strip=False))
                continue

            _flush_inline()
            if tag in {"h1", "h2"}:
                txt = _clean_text(child)
                if txt:
                    blocks.append(f"## {txt}")
            elif tag in {"h3", "h4", "h5", "h6"}:
                txt = _clean_text(child)
                if txt:
                    blocks.append(f"### {txt}")
            elif tag == "pre":
                code_txt = child.get_text().strip("\r\n")
                if code_txt:
                    blocks.append(f"```\n{code_txt}\n```")
            elif tag == "blockquote":
                txt = _clean_text(child)
                if txt:
                    blocks.append(f"> {txt}")
            elif tag in {"ul", "ol"}:
                list_lines = _walk_list(child, 0)
                if list_lines:
                    blocks.append("\n".join(list_lines))
            elif tag == "li":
                txt = _li_own_text(child)
                if txt:
                    blocks.append(f"- {txt}")
            elif tag == "table":
                tbl = _render_md_table(child)
                if tbl:
                    blocks.append(tbl)
            elif tag == "hr":
                blocks.append("---")
            elif tag == "p":
                if child.find(["table", "ul", "ol", "pre", "blockquote"]):
                    _walk(child)
                else:
                    txt = _clean_text(child)
                    if txt:
                        blocks.append(txt)
            else:
                _walk(child)
        _flush_inline()

    _walk(root)
    if not blocks:
        return " ".join(raw_soup.get_text("\n", strip=True).split())
    return "\n\n".join(blocks)


def _normalize_match_key(text: str) -> str:
    cleaned, _ = clean_moodle_question_text(text)
    lowered = " ".join(cleaned.lower().split()).rstrip(".。;；,， ")
    return lowered


def _format_score_num(val: Any) -> str:
    if val is None or isinstance(val, bool) or val == "":
        return ""
    try:
        num = float(val)
    except (TypeError, ValueError):
        return str(val).strip()
    if abs(num - round(num)) < 1e-6:
        return str(int(round(num)))
    return f"{num:.2f}".rstrip("0").rstrip(".")


def _format_duration_human(seconds: int) -> str:
    if seconds <= 0:
        return ""
    hours, rem = divmod(int(seconds), 3600)
    mins, secs = divmod(rem, 60)
    parts: list[str] = []
    if hours:
        parts.append(f"{hours} giờ")
    if mins:
        parts.append(f"{mins} phút")
    if secs and not hours:
        parts.append(f"{secs} giây")
    return " ".join(parts) or f"{seconds} giây"


def _format_epoch_vn(ts: Any) -> str:
    try:
        epoch = int(float(ts or 0))
    except (TypeError, ValueError):
        return ""
    if epoch <= 0:
        return ""
    import datetime as _dt

    dt = _dt.datetime.fromtimestamp(epoch)
    return dt.strftime("%H:%M %d/%m/%Y")


def _classify_question_state(
    raw_state: str,
    raw_status: str,
    que_classes: set[str],
    mark_val: str,
    max_val: str,
) -> tuple[str, str]:
    st = (raw_state or "").strip().lower()
    classes = {c.lower() for c in que_classes}
    if st in {"gradedright", "mangrright"} or "correct" in classes:
        return "correct", "Đúng"
    if st in {"gradedpartial", "mangrpartial"} or "partiallycorrect" in classes:
        return "partial", "Đúng một phần"
    if st in {"gradedwrong", "mangrwrong"} or "incorrect" in classes:
        return "incorrect", "Sai"
    if st in {"gaveup", "todo"} or "notanswered" in classes:
        return "unanswered", "Chưa trả lời"

    try:
        m_f = float(mark_val)
        mx_f = float(max_val)
        if mx_f > 0:
            if m_f >= mx_f - 1e-4:
                return "correct", "Đúng"
            if m_f > 0:
                return "partial", "Đúng một phần"
            if st in {"complete", "finished"} or raw_status:
                return "incorrect", "Sai"
    except (TypeError, ValueError):
        pass

    status_clean = " ".join((raw_status or "").split())
    low_status = status_clean.lower()
    if low_status in {"correct", "đúng"}:
        return "correct", "Đúng"
    if low_status in {"incorrect", "sai", "not correct"}:
        return "incorrect", "Sai"
    if "partial" in low_status or "một phần" in low_status:
        return "partial", "Đúng một phần"
    if "not answered" in low_status or "chưa trả lời" in low_status or "không trả lời" in low_status:
        return "unanswered", "Chưa trả lời"
    if (
        "complete" in low_status
        or "hoàn thành" in low_status
        or st == "complete"
        or "complete" in classes
    ):
        return "complete", status_clean or "Đã trả lời"
    return "neutral", status_clean or "Đã chấm"


_AUDIO_HREF_RE = re.compile(r"\.(?:mp3|wav|ogg|m4a|aac|flac)(?:[?#]|$)", re.IGNORECASE)
_ICON_IMG_CLASSES = frozenset(
    {"icon", "iconsmall", "smallicon", "questioncorrectnessicon"}
)


def _detect_question_media_hints(
    que_root: Any, qtype: str, que_classes: set[str]
) -> tuple[str, ...]:
    """Detect audio, non-icon content images, Cloze subquestions, and MathJax before tag stripping."""
    hints: list[str] = []
    lower_classes = {c.lower() for c in que_classes}

    has_audio = (
        que_root.find("audio") is not None
        or que_root.select_one(
            "source[type^='audio'], .mediaplugin_videojs, .mediaplugin_html5audio"
        )
        is not None
        or any(
            _AUDIO_HREF_RE.search(str(a.get("href") or ""))
            for a in que_root.find_all("a", href=True)
        )
    )
    if has_audio:
        hints.append("audio")

    content_imgs = que_root.select(".qtext img, .answer img, .formulation img, .feedback img")
    if not content_imgs:
        content_imgs = que_root.find_all("img")
    has_content_image = False
    for img in content_imgs:
        src = str(img.get("src") or "").strip()
        if not src:
            continue
        img_cls = {str(c).lower() for c in (img.get("class") or [])}
        src_low = src.lower()
        if (img_cls & _ICON_IMG_CLASSES) or "/theme/image.php" in src_low or "/pix/" in src_low:
            continue
        has_content_image = True
        break
    if has_content_image:
        hints.append("image")

    if (
        qtype == "multianswer"
        or "multianswer" in lower_classes
        or que_root.select_one(".subquestion, span.subquestion") is not None
    ):
        hints.append("cloze")

    has_mathjax = (
        que_root.select_one(
            "script[type*='math/tex'], .filter_mathjaxloader_equation, math"
        )
        is not None
    )
    if not has_mathjax:
        raw_qtext = _clean_text(que_root.select_one(".qtext") or que_root)
        if (
            ("\\(" in raw_qtext and "\\)" in raw_qtext)
            or ("\\[" in raw_qtext and "\\]" in raw_qtext)
            or "$$" in raw_qtext
        ):
            has_mathjax = True
    if has_mathjax:
        hints.append("mathjax")

    return tuple(hints)


def _extract_choice_label(raw_num: str, idx: int) -> str:
    cleaned = raw_num.strip().rstrip(".): ")
    if cleaned and len(cleaned) <= 4:
        return cleaned.upper() if len(cleaned) == 1 and cleaned.isalpha() else cleaned
    return chr(65 + (idx % 26))


def _parse_single_quiz_question_dom(
    que_soup: Any,
    *,
    seq_number: int,
    raw_meta: Optional[dict[str, Any]] = None,
) -> tuple[QuizReviewQuestion, bool]:
    """Parse one Moodle ``div.que`` DOM block into a structured ``QuizReviewQuestion``."""
    meta = raw_meta or {}
    que_root_pre = que_soup.select_one("div.que") or que_soup
    raw_classes_pre = que_root_pre.get("class") if hasattr(que_root_pre, "get") else None
    que_classes_pre = {str(c) for c in (raw_classes_pre or []) if c}
    qtype_pre = str(meta.get("type") or "").strip().lower()
    if not qtype_pre:
        for cls_tok in que_classes_pre:
            if cls_tok.lower() in {
                "multichoice",
                "truefalse",
                "shortanswer",
                "match",
                "numerical",
                "essay",
                "multianswer",
                "description",
                "gapselect",
                "ddwtos",
            }:
                qtype_pre = cls_tok.lower()
                break
    media_hints = _detect_question_media_hints(que_root_pre, qtype_pre, que_classes_pre)

    for junk in list(que_soup.find_all(_NON_READABLE_TAGS)):
        if not getattr(junk, "decomposed", False):
            junk.decompose()

    que_root = que_soup.select_one("div.que") or que_soup
    raw_classes = que_root.get("class") if hasattr(que_root, "get") else None
    que_classes = {str(c) for c in (raw_classes or []) if c}

    qtype = str(meta.get("type") or "").strip().lower()
    if not qtype:
        known_types = {
            "multichoice",
            "truefalse",
            "shortanswer",
            "match",
            "numerical",
            "essay",
            "multianswer",
            "description",
            "gapselect",
            "ddwtos",
        }
        for cls_tok in que_classes:
            if cls_tok.lower() in known_types:
                qtype = cls_tok.lower()
                break

    raw_number = str(meta.get("number") or "").strip()
    if not raw_number:
        qno_el = que_root.select_one(".info .qno")
        if qno_el is not None:
            raw_number = _clean_text(qno_el)

    is_info_only = qtype == "description" or raw_number.lower() == "i"
    display_number = "Thông tin" if is_info_only else str(seq_number)
    slot = str(meta.get("slot") or raw_number or seq_number)

    # Extract grade/mark & state from metadata or .info block
    mark = _format_score_num(meta.get("mark"))
    max_mark = _format_score_num(meta.get("maxmark"))
    if not mark or not max_mark:
        grade_div = que_root.select_one(".info .grade")
        if grade_div is not None:
            grade_txt = _clean_text(grade_div)
            nums = re.findall(r"\d+(?:[.,]\d+)?", grade_txt)
            if len(nums) >= 2:
                mark = mark or _format_score_num(nums[0].replace(",", "."))
                max_mark = max_mark or _format_score_num(nums[1].replace(",", "."))

    raw_status = str(meta.get("status") or "").strip()
    if not raw_status:
        state_div = que_root.select_one(".info .state")
        if state_div is not None:
            raw_status = _clean_text(state_div)

    state_kind, status_label = _classify_question_state(
        str(meta.get("state") or ""),
        raw_status,
        que_classes,
        mark,
        max_mark,
    )

    # Remove screen-reader-only labels (.accesshide) before text extraction
    for hidden in list(que_root.select(".accesshide")):
        if not getattr(hidden, "decomposed", False):
            hidden.decompose()

    # Extract outcome blocks (.rightanswer, .specificfeedback, .generalfeedback)
    right_el = que_root.select_one(".outcome .rightanswer, .rightanswer")
    raw_right = _clean_text(right_el) if right_el is not None else ""
    stripped_right = _RIGHT_ANSWER_PREFIX_RE.sub("", raw_right).strip()
    clean_right, _ = clean_moodle_question_text(stripped_right)

    gen_fb_el = que_root.select_one(".outcome .generalfeedback, .generalfeedback")
    general_fb, _ = clean_moodle_question_text(_clean_text(gen_fb_el)) if gen_fb_el is not None else ("", "")

    spec_fb_el = que_root.select_one(".outcome > .specificfeedback, .outcome .feedback > .specificfeedback")
    specific_fb, _ = clean_moodle_question_text(_clean_text(spec_fb_el)) if spec_fb_el is not None else ("", "")

    # Extract question stem (.qtext), stripping any leading GIFT code before Markdown heading formatting
    qtext_el = que_root.select_one(".qtext")
    raw_stem = ""
    pre_code = ""
    if qtext_el is not None:
        _, pre_code = clean_moodle_question_text(_clean_text(qtext_el))
        raw_stem = _html_to_readable_markdown(str(qtext_el)) or _clean_text(qtext_el)
    else:
        formulation = que_root.select_one(".formulation")
        raw_stem = _clean_text(formulation or que_root)[:600]
    stem_text, q_code = clean_moodle_question_text(raw_stem)
    if not q_code and pre_code:
        q_code = pre_code
    if stem_text.startswith(("## ", "### ")) and "\n" not in stem_text:
        stem_text = stem_text.lstrip("#").strip()

    # Parse answer choices / student response inside .ablock / .answer
    choices: list[QuizReviewChoice] = []
    student_response_text = ""
    is_multi_checkbox = False

    answer_container = que_root.select_one(".ablock .answer, .answer")
    if answer_container is not None:
        # 1. Matching question table (<select>)
        select_rows = [
            tr for tr in answer_container.select("tr") if tr.find("select") is not None
        ]
        if select_rows:
            for idx_m, tr in enumerate(select_rows):
                stem_td = tr.select_one("td.text") or tr.find("td")
                sel = tr.find("select")
                chosen_opt = ""
                if sel is not None:
                    sel_opt = sel.find("option", selected=True) or sel.find(
                        "option", attrs={"selected": True}
                    )
                    if sel_opt is not None:
                        chosen_opt = _clean_text(sel_opt)
                tr_classes = {str(c).lower() for c in (tr.get("class") or [])}
                row_state = (
                    "correct"
                    if "correct" in tr_classes
                    else ("incorrect" if "incorrect" in tr_classes else "neutral")
                )
                left_txt, _ = clean_moodle_question_text(_clean_text(stem_td))
                right_txt, _ = clean_moodle_question_text(chosen_opt)
                pair_txt = f"{left_txt}  →  {right_txt or '(Chưa chọn)'}"
                choices.append(
                    QuizReviewChoice(
                        label=str(idx_m + 1),
                        text=pair_txt,
                        is_selected=bool(right_txt),
                        state=row_state,
                    )
                )
        else:
            # 2. Multiple choice / True-False option rows
            option_divs = [
                div
                for div in answer_container.find_all("div", recursive=False)
                if div.find("input", attrs={"type": lambda t: str(t or "").lower() in {"radio", "checkbox"}})
                is not None
                or any(str(c).startswith("r") for c in (div.get("class") or []))
            ]
            if not option_divs:
                option_divs = [
                    div
                    for div in answer_container.select("div.r0, div.r1")
                ]

            for idx_c, opt_div in enumerate(option_divs):
                inp = opt_div.find(
                    "input",
                    attrs={"type": lambda t: str(t or "").lower() in {"radio", "checkbox"}},
                )
                if inp is not None and str(inp.get("type") or "").lower() == "checkbox":
                    is_multi_checkbox = True
                is_checked = bool(
                    inp is not None
                    and (inp.has_attr("checked") or str(inp.get("checked") or "").lower() in {"checked", "true", "1"})
                )

                row_classes = {str(c).lower() for c in (opt_div.get("class") or [])}
                opt_state = "neutral"
                if "correct" in row_classes:
                    opt_state = "correct"
                elif "partiallycorrect" in row_classes:
                    opt_state = "partial"
                elif "incorrect" in row_classes:
                    opt_state = "incorrect"
                else:
                    icon_el = opt_div.select_one(
                        "i.fa-check, i.fa-check-circle, i.text-success, i.fa-remove, i.fa-times, i.fa-xmark, i.text-danger"
                    )
                    if icon_el is not None:
                        ic_cls = " ".join(icon_el.get("class") or []).lower()
                        if "check" in ic_cls or "success" in ic_cls:
                            opt_state = "correct"
                        elif any(k in ic_cls for k in ("remove", "times", "xmark", "danger")):
                            opt_state = "incorrect"

                # Clone option HTML to remove answernumber & inline feedback cleanly
                opt_clone = BeautifulSoup(str(opt_div), BS4_PARSER)
                ans_num_el = opt_clone.select_one(".answernumber")
                raw_ans_num = _clean_text(ans_num_el) if ans_num_el is not None else ""
                if ans_num_el is not None:
                    ans_num_el.decompose()
                inline_fb_el = opt_clone.select_one(".specificfeedback")
                inline_fb = ""
                if inline_fb_el is not None:
                    inline_fb, _ = clean_moodle_question_text(_clean_text(inline_fb_el))
                    inline_fb_el.decompose()
                for tag_rm in opt_clone.find_all(["input", "script", "style"]):
                    tag_rm.decompose()

                choice_txt, _ = clean_moodle_question_text(_clean_text(opt_clone))
                if not choice_txt:
                    continue
                if not raw_ans_num:
                    m_lead = re.match(r"^([A-Ha-h]|[1-8])[.)]\s+(.+)$", choice_txt, flags=re.DOTALL)
                    if m_lead:
                        raw_ans_num = m_lead.group(1)
                        choice_txt = m_lead.group(2).strip()
                label_str = _extract_choice_label(raw_ans_num, idx_c)
                if is_checked and opt_state == "neutral":
                    if state_kind == "correct":
                        opt_state = "correct"
                    elif state_kind == "incorrect":
                        opt_state = "incorrect"
                    elif state_kind == "partial":
                        opt_state = "partial"

                choices.append(
                    QuizReviewChoice(
                        label=label_str,
                        text=choice_txt,
                        is_selected=is_checked,
                        state=opt_state,
                        feedback=inline_fb,
                    )
                )

            # 3. Short-answer / numerical / essay inputs if no option rows
            if not choices:
                text_inp = answer_container.find(
                    "input",
                    attrs={"type": lambda t: str(t or "text").lower() in {"text", "number"}},
                )
                if text_inp is not None:
                    student_response_text = str(text_inp.get("value") or "").strip()
                else:
                    ta = answer_container.find("textarea")
                    if ta is not None:
                        student_response_text = _clean_text(ta)
                    else:
                        essay_box = que_root.select_one(".qtype_essay_response, .ablock")
                        if essay_box is not None and qtype in {"essay", "shortanswer", "numerical"}:
                            student_response_text, _ = clean_moodle_question_text(_clean_text(essay_box))

    # Cross-highlight the official right answer option when Moodle only put it in .rightanswer
    if choices and clean_right and not any(c.state == "correct" for c in choices):
        right_norm = _normalize_match_key(clean_right)
        candidate_norms = {right_norm}
        if is_multi_checkbox and ("," in clean_right or ";" in clean_right):
            for piece in re.split(r"[;,]", clean_right):
                pn = _normalize_match_key(piece)
                if pn:
                    candidate_norms.add(pn)
        upgraded: list[QuizReviewChoice] = []
        for ch in choices:
            ch_norm = _normalize_match_key(ch.text)
            if ch_norm and ch_norm in candidate_norms and ch.state == "neutral":
                upgraded.append(
                    QuizReviewChoice(
                        label=ch.label,
                        text=ch.text,
                        is_selected=ch.is_selected,
                        state="correct",
                        feedback=ch.feedback,
                    )
                )
            else:
                upgraded.append(ch)
        choices = upgraded

    return (
        QuizReviewQuestion(
            display_number=display_number,
            slot=slot,
            question_code=q_code,
            qtype=qtype,
            state_kind="neutral" if is_info_only else state_kind,
            status_label="" if is_info_only else status_label,
            mark="" if is_info_only else mark,
            max_mark="" if is_info_only else max_mark,
            question_text=stem_text,
            choices=tuple(choices),
            student_response_text=student_response_text,
            right_answer_text=clean_right,
            specific_feedback=specific_fb,
            general_feedback=general_fb,
            media_hints=media_hints,
        ),
        not is_info_only,
    )


def parse_quiz_attempt_review_payload(
    data: dict[str, Any], *, fallback_attempt_id: int = 0
) -> QuizAttemptReviewReport:
    """Parse Moodle ``mod_quiz_get_attempt_review`` JSON payload into a rich report."""
    att_obj = data.get("attempt") if isinstance(data.get("attempt"), dict) else {}
    attempt_id = int(att_obj.get("id") or fallback_attempt_id or 0)
    attempt_num = int(att_obj.get("attempt") or 1)
    raw_state = str(att_obj.get("state") or "finished").lower()
    state_map = {
        "finished": "Đã hoàn thành",
        "inprogress": "Đang làm",
        "overdue": "Quá hạn",
        "abandoned": "Đã hủy",
    }
    state_label = state_map.get(raw_state, raw_state)

    grade_str = _format_score_num(data.get("grade"))
    sumgrades_str = _format_score_num(att_obj.get("sumgrades"))

    t_start = int(float(att_obj.get("timestart") or 0))
    t_finish = int(float(att_obj.get("timefinish") or 0))
    duration_text = _format_duration_human(t_finish - t_start) if (t_finish > t_start > 0) else ""
    finished_at_text = _format_epoch_vn(t_finish)

    # Also check additionaldata table rows (Moodle often puts formatted Grade '9.50 out of 10.00 (95%)' here)
    formatted_grade_banner = ""
    for extra in data.get("additionaldata") or []:
        if not isinstance(extra, dict):
            continue
        title_l = str(extra.get("title") or "").lower()
        if "grade" in title_l or "điểm" in title_l:
            soup_ex = BeautifulSoup(str(extra.get("content") or ""), BS4_PARSER)
            formatted_grade_banner = _clean_text(soup_ex)
            break

    questions: list[QuizReviewQuestion] = []
    seq = 1
    correct_n = 0
    incorrect_n = 0
    partial_n = 0
    unanswered_n = 0

    for raw_q in data.get("questions") or []:
        if not isinstance(raw_q, dict):
            continue
        q_html = str(raw_q.get("html") or "")
        q_soup = BeautifulSoup(q_html, BS4_PARSER)
        parsed_q, counted = _parse_single_quiz_question_dom(
            q_soup, seq_number=seq, raw_meta=raw_q
        )
        questions.append(parsed_q)
        if counted:
            seq += 1
            if parsed_q.state_kind == "correct":
                correct_n += 1
            elif parsed_q.state_kind == "incorrect":
                incorrect_n += 1
            elif parsed_q.state_kind == "partial":
                partial_n += 1
            elif parsed_q.state_kind == "unanswered":
                unanswered_n += 1

    all_media_hints: list[str] = []
    for q in questions:
        for hint in q.media_hints:
            if hint not in all_media_hints:
                all_media_hints.append(hint)

    grade_display = formatted_grade_banner or (f"{grade_str} / 10" if grade_str else sumgrades_str)
    return QuizAttemptReviewReport(
        attempt_id=attempt_id,
        attempt_number=attempt_num,
        state_label=state_label,
        grade_text=grade_display,
        raw_score_text=sumgrades_str,
        duration_text=duration_text,
        finished_at_text=finished_at_text,
        correct_count=correct_n,
        incorrect_count=incorrect_n,
        partial_count=partial_n,
        unanswered_count=unanswered_n,
        questions=tuple(questions),
        has_rich_media=bool(all_media_hints),
        media_hints=tuple(all_media_hints),
    )


_REVIEW_STATE_LABEL_MAP: dict[str, str] = {
    "finished": "Đã hoàn thành",
    "đã xong": "Đã hoàn thành",
    "đã hoàn thành": "Đã hoàn thành",
    "in progress": "Đang làm",
    "inprogress": "Đang làm",
    "đang hoàn thiện": "Đang làm",
    "đang làm": "Đang làm",
    "overdue": "Quá hạn",
    "quá hạn": "Quá hạn",
    "never submitted": "Đã hủy",
    "không bao giờ được nộp": "Đã hủy",
    "abandoned": "Đã hủy",
    "đã hủy": "Đã hủy",
}

_REVIEW_DENIED_PHRASES = (
    "review not permitted",
    "reviewing is not permitted",
    "you are not allowed to review",
    "không được phép xem lại",
    "bạn không được phép xem lại",
    "không được phép",
    "not permitted",
)


def parse_quiz_review_html_page(
    html_text: str,
    *,
    attempt_id: int = 0,
    attempt_number: int = 1,
    state_label: str = "",
    final_url: str = "",
) -> QuizAttemptReviewReport:
    """Parse ``/mod/quiz/review.php`` HTML directly (Moodle 4.3 & 4.5, EN & VI)."""
    soup = BeautifulSoup(html_text or "", BS4_PARSER)
    root = soup.select_one("#region-main") or soup
    grade_text = ""
    raw_score_text = ""
    duration_text = ""
    finished_text = ""
    parsed_state_label = ""
    diem_values: list[str] = []

    for tr in root.select("table.quizreviewsummary tr"):
        th = " ".join(_clean_text(tr.find("th")).casefold().split())
        td = _clean_text(tr.find("td"))
        if not td:
            continue
        if th in {"status", "state", "trạng thái"} or "status" in th or "trạng thái" in th:
            parsed_state_label = _REVIEW_STATE_LABEL_MAP.get(td.casefold(), td)
        elif "grade" in th:
            grade_text = td
        elif "marks" in th or "điểm số" in th:
            raw_score_text = td
        elif "điểm" in th:
            diem_values.append(td)
        elif (
            "time taken" in th
            or "duration" in th
            or "thời gian thực hiện" in th
            or "thời gian" in th
        ):
            duration_text = td
        elif "completed" in th or "kết thúc" in th:
            finished_text = td

    if not grade_text and diem_values:
        if len(diem_values) >= 2:
            raw_score_text = raw_score_text or diem_values[0]
            grade_text = diem_values[-1]
        else:
            grade_text = diem_values[0]

    questions: list[QuizReviewQuestion] = []
    all_media_hints: list[str] = []
    seq = 1
    correct_n = 0
    incorrect_n = 0
    partial_n = 0
    unanswered_n = 0
    for que_div in root.select("div.que"):
        parsed_q, counted = _parse_single_quiz_question_dom(que_div, seq_number=seq)
        questions.append(parsed_q)
        for hint in parsed_q.media_hints:
            if hint not in all_media_hints:
                all_media_hints.append(hint)
        if counted:
            seq += 1
            if parsed_q.state_kind == "correct":
                correct_n += 1
            elif parsed_q.state_kind == "incorrect":
                incorrect_n += 1
            elif parsed_q.state_kind == "partial":
                partial_n += 1
            elif parsed_q.state_kind == "unanswered":
                unanswered_n += 1

    review_not_permitted = False
    notice = ""
    if not questions:
        redirected_to_view = (
            bool(final_url)
            and urlsplit(final_url).path.casefold().endswith("/mod/quiz/view.php")
        )
        norev_node = root.select_one(".noreviewmessage")
        root_low = _clean_text(root).casefold()
        if (
            redirected_to_view
            or norev_node is not None
            or any(phrase in root_low for phrase in _REVIEW_DENIED_PHRASES)
        ):
            review_not_permitted = True
            notice = (
                _clean_text(norev_node)
                or "Không được phép xem lại chi tiết bài làm này."
            )

    resolved_state = state_label or parsed_state_label or "Đã hoàn thành"
    return QuizAttemptReviewReport(
        attempt_id=attempt_id,
        attempt_number=max(1, int(attempt_number or 1)),
        state_label=resolved_state,
        grade_text=grade_text,
        raw_score_text=raw_score_text,
        duration_text=duration_text,
        finished_at_text=finished_text,
        correct_count=correct_n,
        incorrect_count=incorrect_n,
        partial_count=partial_n,
        unanswered_count=unanswered_n,
        questions=tuple(questions),
        has_rich_media=bool(all_media_hints),
        media_hints=tuple(all_media_hints),
        review_not_permitted=review_not_permitted,
        notice=notice,
    )


def _extract_cmid_from_url(url: str) -> int:
    qs = parse_qs(urlsplit(url or "").query)
    raw = (qs.get("id") or [""])[0]
    try:
        return int(raw)
    except ValueError:
        return 0


_HIDDEN_HEADING_CLASSES = frozenset({"sr-only", "accesshide", "visually-hidden"})
_EDLY_CHROME_HEADINGS = frozenset(
    {
        "các khối",
        "blocks",
        "dàn bài theo chủ đề",
        "topic outline",
        "course blocks",
    }
)


def _is_hidden_or_chrome_heading(node: Any) -> bool:
    if node is None:
        return True
    classes = {str(c).lower() for c in (node.get("class") or [])}
    if classes & _HIDDEN_HEADING_CLASSES:
        return True
    if node.find_parent(("nav", "header", "aside")) is not None:
        return True
    if node.find_parent("section", class_="block") is not None:
        return True
    return False


def _clean_visible_heading_text(node: Any) -> str:
    if node is None:
        return ""
    parts: list[str] = []
    for child in node.descendants:
        if isinstance(child, str):
            parent = child.parent
            skip = False
            while parent is not None and parent is not node:
                p_classes = {str(c).lower() for c in (parent.get("class") or [])}
                if p_classes & _HIDDEN_HEADING_CLASSES:
                    skip = True
                    break
                parent = parent.parent
            if not skip:
                parts.append(str(child))
    return " ".join(" ".join(parts).split())


def _extract_main_heading(soup: BeautifulSoup, fallback: str) -> str:
    """Scope heading lookup to ``#region-main`` ``div[role='main'] h2`` skipping edly chrome."""
    region = soup.select_one("#region-main")
    main_div = (
        region.select_one('div[role="main"]')
        if region is not None
        else soup.select_one('div[role="main"]')
    )
    candidate_groups: list[list[Any]] = []
    if main_div is not None:
        candidate_groups.append(main_div.select("h2"))
    if region is not None:
        candidate_groups.append(region.select("h2"))
        candidate_groups.append(region.select(".page-header-headings h1"))
    if not candidate_groups:
        candidate_groups.append(soup.select("h2, .page-header-headings h1"))
    else:
        candidate_groups.append(soup.select(".page-header-headings h1"))

    for group in candidate_groups:
        for heading in group:
            if _is_hidden_or_chrome_heading(heading):
                continue
            text = _clean_visible_heading_text(heading)
            if not text or text.casefold() in _EDLY_CHROME_HEADINGS:
                continue
            return text
    return fallback


def _with_query_param(url: str, key: str, value: str) -> str:
    parsed = urlsplit(url)
    pairs = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if k.lower() != key.lower()
    ]
    pairs.append((key, value))
    return urlunsplit(
        (
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            urlencode(pairs, doseq=True),
            parsed.fragment,
        )
    )


def parse_attendance_html(
    html_text: str, *, base_url: str, page_url: str, title: str = "Điểm danh"
) -> AttendanceSummary:
    """Parse Moodle ``mod_attendance`` summary stats, session table, and self check-in form."""
    soup = BeautifulSoup(html_text or "", BS4_PARSER)
    root = soup.select_one("#region-main") or soup
    clean_title = _extract_main_heading(soup, title)

    taken_sessions = ""
    points_over_taken = ""
    percentage = ""
    for row in root.select("table.attlist tr"):
        cells = row.find_all(["th", "td"])
        if len(cells) < 2:
            continue
        label = _clean_text(cells[0]).lower()
        value = _clean_text(cells[1])
        if "points" in label or "điểm" in label:
            points_over_taken = value
        elif "percentage" in label or "tỷ lệ" in label or "%" in label:
            percentage = value
        elif "taken" in label or "buổi" in label:
            taken_sessions = value

    records: list[AttendanceRecord] = []
    att_table = root.select_one("table.generaltable.attwidth") or root.select_one(
        "table.generaltable"
    )
    submit_form: Optional[dict[str, str]] = None
    submit_action_url = ""
    status_options: list[tuple[str, str]] = []
    requires_password = False

    if att_table is not None:
        for row in att_table.select("tbody tr"):
            cols = row.find_all(["td", "th"])
            if len(cols) < 3:
                continue
            date_str = _clean_text(cols[0])
            desc = _clean_text(cols[1]) if len(cols) > 1 else ""
            status = _clean_text(cols[2]) if len(cols) > 2 else ""
            points = _clean_text(cols[3]) if len(cols) > 3 else ""
            remarks = _clean_text(cols[4]) if len(cols) > 4 else ""
            action_link = row.select_one("a[href*='attendance.php']")
            submit_url = ""
            if action_link is not None:
                submit_url = _safe_http_url(
                    urljoin(f"{base_url.rstrip('/')}/", str(action_link.get("href") or ""))
                )
            records.append(
                AttendanceRecord(
                    date_str=date_str,
                    description=desc,
                    status=status,
                    points=points,
                    remarks=remarks,
                    can_submit=bool(submit_url),
                    submit_url=submit_url,
                )
            )

    # Detect direct self-attendance submission form if present on page
    for form in root.select("form[action*='attendance']"):
        radios = form.select("input[type='radio'][name='status']")
        pwd_input = form.select_one("input[name='studentpassword']")
        if not radios and pwd_input is None:
            continue
        fields: dict[str, str] = {}
        for inp in form.select("input"):
            name = str(inp.get("name") or "").strip()
            if not name:
                continue
            itype = str(inp.get("type") or "text").lower()
            val = str(inp.get("value") or "")
            if itype == "radio":
                label_el = inp.find_parent("label") or form.find(
                    "label", attrs={"for": inp.get("id")}
                )
                opt_label = _clean_text(label_el) or val
                if val:
                    status_options.append((val, opt_label))
                if inp.has_attr("checked") and "status" not in fields:
                    fields["status"] = val
            elif itype == "password" or name == "studentpassword":
                requires_password = True
                fields[name] = val
            elif itype in {"hidden", "submit"}:
                fields[name] = val
        if status_options and "status" not in fields:
            fields["status"] = status_options[0][0]
        raw_action = str(form.get("action") or page_url or "").strip()
        resolved_action = _safe_http_url(urljoin(f"{base_url.rstrip('/')}/", raw_action))
        if resolved_action and _same_origin(resolved_action, base_url):
            submit_action_url = resolved_action
            submit_form = fields
            break

    status_notice_el = root.select_one(".alert-success, .alert-info, .alert-danger")
    status_message = _clean_text(status_notice_el)

    return AttendanceSummary(
        cmid=_extract_cmid_from_url(page_url),
        title=clean_title,
        taken_sessions=taken_sessions,
        points_over_taken=points_over_taken,
        percentage=percentage,
        records=tuple(records),
        submit_form=submit_form,
        submit_action_url=submit_action_url,
        status_options=tuple(status_options),
        requires_password=requires_password,
        status_message=status_message,
    )


def parse_groupselect_html(
    html_text: str,
    *,
    base_url: str,
    page_url: str,
    title: str = "Chọn nhóm",
    my_groups: tuple[str, ...] = (),
) -> GroupActivitySummary:
    """Parse Moodle ``mod_groupselect`` HTML table and join/leave form actions."""
    soup = BeautifulSoup(html_text or "", BS4_PARSER)
    root = soup.select_one("#region-main") or soup
    clean_title = _extract_main_heading(soup, title)
    intro_el = root.select_one("#intro, .activity-description")
    intro = _clean_text(intro_el)

    table = root.select_one("table.groupselect-table") or root.select_one("table.generaltable")
    groups: list[CourseGroupEntry] = []
    if table is not None:
        for row_idx, row in enumerate(table.select("tbody tr")):
            cols = row.find_all("td")
            if len(cols) < 2:
                continue
            name = _clean_text(cols[0])
            if not name:
                continue
            desc = _clean_text(cols[1]) if len(cols) > 1 else ""
            count_label = _clean_text(cols[2]) if len(cols) > 2 else ""
            members_text = _clean_text(cols[3]) if len(cols) > 3 else ""
            members = tuple(m.strip() for m in re.split(r"[,;\n]+", members_text) if m.strip())

            form = row.select_one("form")
            action_url = ""
            action_fields: list[tuple[str, str]] = []
            can_join = False
            can_leave = False
            is_member = name in my_groups
            if form is not None:
                raw_action = str(form.get("action") or page_url).strip()
                resolved = _safe_http_url(urljoin(f"{base_url.rstrip('/')}/", raw_action))
                if resolved and _same_origin(resolved, base_url):
                    action_url = resolved
                for inp in form.select("input, button"):
                    inp_name = str(inp.get("name") or "").strip()
                    inp_val = str(inp.get("value") or "").strip()
                    if inp_name:
                        action_fields.append((inp_name, inp_val))
                        if inp_name == "select" or "join" in inp_name.lower():
                            can_join = True
                        if inp_name == "unselect" or "leave" in inp_name.lower():
                            can_leave = True
                            is_member = True
                btn_text = _clean_text(form.select_one("button, input[type='submit']")).lower()
                if not can_leave and ("unselect" in btn_text or "rời" in btn_text or "hủy" in btn_text):
                    can_leave = True
                    is_member = True
                elif not can_leave and (action_url and (can_join or "tham" in btn_text or "chọn" in btn_text or "become" in btn_text)):
                    can_join = True

            gid = ""
            for k, v in action_fields:
                if k in {"select", "unselect", "group"} and v:
                    gid = v
                    break
            if not gid:
                gid = str(row_idx + 1)

            groups.append(
                CourseGroupEntry(
                    group_id=gid,
                    name=name,
                    description=desc,
                    member_count_label=count_label,
                    members=members,
                    is_member=is_member,
                    can_join=can_join,
                    can_leave=can_leave,
                    action_url=action_url,
                    action_fields=tuple(action_fields),
                )
            )

    notice = _clean_text(root.select_one(".alert-success, .alert-info, .alert-danger"))
    return GroupActivitySummary(
        cmid=_extract_cmid_from_url(page_url),
        modname="groupselect",
        title=clean_title,
        intro=intro,
        my_group_names=my_groups,
        groups=tuple(groups),
        is_radio_choice=False,
        message=notice,
    )


def parse_choicegroup_html(
    html_text: str,
    *,
    base_url: str,
    page_url: str,
    title: str = "Chọn nhóm",
    my_groups: tuple[str, ...] = (),
) -> GroupActivitySummary:
    """Parse Moodle ``mod_choicegroup`` radio/checkbox form into ``GroupActivitySummary``."""
    soup = BeautifulSoup(html_text or "", BS4_PARSER)
    root = soup.select_one("#region-main") or soup
    clean_title = _extract_main_heading(soup, title)
    intro = _clean_text(root.select_one("#intro, .activity-description"))

    form = root.select_one("form[action*='choicegroup']") or root.select_one("form#form")
    submit_url = ""
    submit_fields: list[tuple[str, str]] = []
    groups: list[CourseGroupEntry] = []

    if form is not None:
        raw_action = str(form.get("action") or page_url).strip()
        resolved = _safe_http_url(urljoin(f"{base_url.rstrip('/')}/", raw_action))
        if resolved and _same_origin(resolved, base_url):
            submit_url = resolved
        for inp in form.select("input[type='hidden']"):
            n = str(inp.get("name") or "").strip()
            if n:
                submit_fields.append((n, str(inp.get("value") or "")))

        rows = form.select("table.choicegroups tbody tr, table.generaltable tbody tr")
        for idx, row in enumerate(rows):
            inp = row.select_one("input[name='answer'], input[name^='answer']")
            cols = row.find_all(["td", "th"])
            name = ""
            count_label = ""
            members: tuple[str, ...] = ()
            if cols:
                name = _clean_text(cols[1] if len(cols) > 1 else cols[0])
                if len(cols) > 2:
                    count_label = _clean_text(cols[2])
                if len(cols) > 3:
                    mtxt = _clean_text(cols[3])
                    members = tuple(m.strip() for m in re.split(r"[,;\n]+", mtxt) if m.strip())
            opt_val = str(inp.get("value") or idx + 1) if inp is not None else str(idx + 1)
            checked = bool(inp is not None and inp.has_attr("checked"))
            disabled = bool(inp is not None and inp.has_attr("disabled"))
            if not name and inp is not None:
                lbl = form.find("label", attrs={"for": inp.get("id")})
                name = _clean_text(lbl)
            if not name:
                continue
            groups.append(
                CourseGroupEntry(
                    group_id=opt_val,
                    name=name,
                    member_count_label=count_label,
                    members=members,
                    is_member=checked or (name in my_groups),
                    can_join=not disabled and bool(submit_url),
                    can_leave=checked and bool(submit_url),
                    action_url=submit_url,
                    action_fields=tuple([*submit_fields, ("answer", opt_val)]),
                )
            )

    notice = _clean_text(root.select_one(".alert-success, .alert-info, .alert-danger"))
    return GroupActivitySummary(
        cmid=_extract_cmid_from_url(page_url),
        modname="choicegroup",
        title=clean_title,
        intro=intro,
        my_group_names=my_groups,
        groups=tuple(groups),
        is_radio_choice=True,
        submit_url=submit_url,
        submit_fields=tuple(submit_fields),
        message=notice,
    )


def parse_choice_html(
    html_text: str,
    cmid: int = 0,
    *,
    base_url: str = "",
    page_url: str = "",
    title: str = "Lựa chọn",
    my_groups: tuple[str, ...] = (),
) -> GroupActivitySummary:
    """Parse Moodle ``mod_choice`` radio/checkbox form or read-only ``#yourselection``."""
    soup = BeautifulSoup(html_text or "", BS4_PARSER)
    root = soup.select_one("#region-main") or soup
    clean_title = _extract_main_heading(soup, title)
    intro = _clean_text(root.select_one("#intro, .activity-description"))
    resolved_cmid = int(cmid or 0) or _extract_cmid_from_url(page_url)

    effective_base = (base_url or "").strip().rstrip("/")
    if not effective_base and page_url:
        parsed_page = urlsplit(page_url)
        if parsed_page.scheme and parsed_page.netloc:
            effective_base = f"{parsed_page.scheme}://{parsed_page.netloc}"

    choice_form = None
    for candidate_form in root.select("form"):
        if candidate_form.select_one(
            "input[name='answer'], input[name='answer[]'], input[name='action'][value='makechoice']"
        ):
            choice_form = candidate_form
            break

    submit_url = ""
    submit_fields: list[tuple[str, str]] = []
    groups: list[CourseGroupEntry] = []
    has_checkbox = False
    del_url = ""

    del_link = root.select_one("a[href*='action=delchoice']")
    if del_link is not None:
        raw_del = re.sub(
            r"&(?:#\d+|#x[0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]+);",
            lambda m: html.unescape(m.group(0)),
            str(del_link.get("href") or ""),
        ).strip()
        if raw_del:
            resolved_del = (
                _safe_http_url(urljoin(f"{effective_base}/", raw_del))
                if effective_base
                else _safe_http_url(raw_del)
            )
            if resolved_del and (not effective_base or _same_origin(resolved_del, effective_base)):
                del_url = resolved_del

    if choice_form is not None:
        raw_action = re.sub(
            r"&(?:#\d+|#x[0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]+);",
            lambda m: html.unescape(m.group(0)),
            str(choice_form.get("action") or page_url or "/mod/choice/view.php"),
        ).strip()
        if effective_base:
            resolved_act = _safe_http_url(urljoin(f"{effective_base}/", raw_action))
            if resolved_act and _same_origin(resolved_act, effective_base):
                submit_url = resolved_act
        else:
            submit_url = _safe_http_url(raw_action) or raw_action

        seen_hidden: set[str] = set()
        for inp in choice_form.select("input[type='hidden']"):
            n = str(inp.get("name") or "").strip()
            if n:
                submit_fields.append((n, str(inp.get("value") or "")))
                seen_hidden.add(n)
        if resolved_cmid > 0 and "id" not in seen_hidden:
            submit_fields.append(("id", str(resolved_cmid)))
        if "action" not in seen_hidden:
            submit_fields.append(("action", "makechoice"))

        inputs = choice_form.select("input[name='answer'], input[name='answer[]']")
        for idx, inp in enumerate(inputs):
            itype = str(inp.get("type") or "radio").lower()
            iname = str(inp.get("name") or "answer")
            if itype == "checkbox" or iname.endswith("[]"):
                has_checkbox = True
            opt_val = str(inp.get("value") or "").strip() or str(idx + 1)
            opt_id = int(opt_val) if opt_val.isdigit() else None
            checked = inp.has_attr("checked")
            disabled = inp.has_attr("disabled")

            lbl = None
            inp_id = inp.get("id")
            if inp_id:
                lbl = choice_form.find("label", attrs={"for": inp_id})
            if lbl is None:
                lbl = inp.find_parent("label")
            opt_name = _clean_text(lbl)
            if not opt_name:
                parent_li = inp.find_parent("li") or inp.find_parent("div")
                opt_name = _clean_text(parent_li)
            if not opt_name:
                opt_name = f"Lựa chọn {idx + 1}"

            hidden_sesskey = next(
                (v for k, v in submit_fields if k == "sesskey" and v), ""
            )
            if checked and del_url:
                del_qs = parse_qs(urlsplit(del_url).query)
                del_sesskey = (del_qs.get("sesskey") or [hidden_sesskey])[0]
                del_action_fields: list[tuple[str, str]] = [
                    ("id", str(resolved_cmid)),
                    ("action", "delchoice"),
                ]
                if del_sesskey:
                    del_action_fields.append(("sesskey", del_sesskey))
                entry_action_url = del_url
                entry_action_fields = tuple(del_action_fields)
            else:
                entry_action_url = submit_url
                entry_action_fields = tuple([*submit_fields, (iname, opt_val)])

            groups.append(
                CourseGroupEntry(
                    group_id=opt_val,
                    name=opt_name,
                    is_member=checked,
                    can_join=(not disabled) and bool(submit_url),
                    can_leave=bool(del_url) and checked,
                    action_url=entry_action_url,
                    action_fields=entry_action_fields,
                    choice_option_id=opt_id,
                )
            )

    your_sel_el = root.select_one("#yourselection, .yourselection")
    your_sel_text = _clean_text(your_sel_el)
    notice = _clean_text(root.select_one(".alert-success, .alert-info, .alert-danger"))
    message = notice or your_sel_text

    return GroupActivitySummary(
        cmid=resolved_cmid,
        modname="choice",
        title=clean_title,
        intro=intro,
        my_group_names=my_groups,
        groups=tuple(groups),
        is_radio_choice=not has_checkbox,
        submit_url=submit_url,
        submit_fields=tuple(submit_fields),
        message=message,
    )


def _is_login_page_url(url: str) -> bool:
    if not url:
        return False
    return "/login/index.php" in urlsplit(url).path.lower()


def _extract_region_error_box(html_text: str) -> str:
    soup = BeautifulSoup(html_text or "", BS4_PARSER)
    root = soup.select_one("#region-main") or soup
    err_box = root.select_one(".alert-danger, .errorbox")
    return _clean_text(err_box) if err_box is not None else ""


def submit_choice_html(
    client: Any,
    *,
    cmid: int,
    answers: int | str | Sequence[int | str] = (),
    sesskey: str = "",
    action_url: str = "",
    is_multiple: bool = False,
    delete: bool = False,
    base_url: str = "",
    fallback_title: str = "Lựa chọn",
) -> tuple[bool, str, GroupActivitySummary]:
    """Submit or delete a Moodle ``mod_choice`` response over web session HTML."""
    empty = GroupActivitySummary(cmid=int(cmid or 0), modname="choice", title=fallback_title)
    if client is None or int(cmid or 0) <= 0:
        return (False, "Thiếu phiên Moodle hoặc mã hoạt động để gửi lựa chọn.", empty)

    origin = (
        base_url.rstrip("/")
        or str(getattr(client, "moodle_site_origin", "") or "").rstrip("/")
    )
    if not origin and action_url:
        p = urlsplit(action_url)
        if p.scheme and p.netloc:
            origin = f"{p.scheme}://{p.netloc}"
    post_url = _safe_http_url(action_url) or (
        f"{origin}/mod/choice/view.php" if origin else ""
    )
    if not post_url or (origin and not _same_origin(post_url, origin)):
        return (False, "Đường dẫn gửi lựa chọn không hợp lệ.", empty)

    action_qs = parse_qs(urlsplit(action_url).query) if action_url else {}
    effective_sesskey = str(
        sesskey
        or (action_qs.get("sesskey") or [""])[0]
        or getattr(client, "_sesskey", "")
        or ""
    ).strip()

    if delete:
        del_params: list[tuple[str, str]] = [
            ("id", str(int(cmid))),
            ("action", "delchoice"),
        ]
        if effective_sesskey:
            del_params.append(("sesskey", effective_sesskey))
        del_base = f"{origin}/mod/choice/view.php" if origin else post_url.split("?", 1)[0]
        del_url = f"{del_base}?{urlencode(del_params)}"
        try:
            final_url, resp_html, redirected = client.open_session_url(del_url)
        except Exception as exc:
            return (False, f"Hủy lựa chọn thất bại: {exc}", empty)
        if redirected or _is_login_page_url(final_url):
            return (False, "Phiên Moodle đã hết hạn hoặc chuyển hướng ngoài hệ thống.", empty)
        parsed = parse_choice_html(
            resp_html,
            int(cmid),
            base_url=origin,
            page_url=final_url or del_url,
            title=fallback_title,
        )
        err_msg = _extract_region_error_box(resp_html)
        if err_msg:
            return (False, err_msg, parsed)
        return (True, parsed.message or "Đã hủy lựa chọn.", parsed)

    if isinstance(answers, (int, str)):
        answer_values = [str(answers)]
    else:
        answer_values = [str(a) for a in answers if str(a).strip()]
    if not answer_values:
        return (False, "Vui lòng chọn ít nhất một phương án.", empty)

    use_array_key = bool(is_multiple or len(answer_values) > 1)
    pairs: list[tuple[str, str]] = [
        ("id", str(int(cmid))),
        ("action", "makechoice"),
    ]
    if effective_sesskey:
        pairs.append(("sesskey", effective_sesskey))
    key_name = "answer[]" if use_array_key else "answer"
    for val in answer_values:
        pairs.append((key_name, val))

    try:
        if len(answer_values) > 1 and callable(getattr(client, "open_session_raw", None)):
            encoded = urlencode(pairs).encode("utf-8")
            status, final_url, _ctype, body = client.open_session_raw(
                post_url,
                method="POST",
                body=encoded,
                content_type="application/x-www-form-urlencoded",
            )
            if status >= 400:
                return (False, f"Gửi lựa chọn thất bại (HTTP {status}).", empty)
            resp_html = (
                body.decode("utf-8", errors="replace")
                if isinstance(body, (bytes, bytearray))
                else ""
            )
            redirected = bool(origin and final_url and not _same_origin(final_url, origin))
        else:
            final_url, resp_html, redirected = client.submit_session_form(
                post_url, dict(pairs)
            )
    except Exception as exc:
        return (False, f"Gửi lựa chọn thất bại: {exc}", empty)

    if redirected or _is_login_page_url(final_url):
        return (False, "Phiên Moodle đã hết hạn hoặc chuyển hướng bất thường.", empty)
    parsed = parse_choice_html(
        resp_html,
        int(cmid),
        base_url=origin,
        page_url=final_url or post_url,
        title=fallback_title,
    )
    err_msg = _extract_region_error_box(resp_html)
    if err_msg:
        return (False, err_msg, parsed)
    return (True, parsed.message or "Đã lưu lựa chọn thành công.", parsed)


def parse_forum_html(
    html_text: str, *, base_url: str
) -> tuple[ForumDiscussionEntry, ...]:
    """Parse Moodle forum discussion rows from ``/mod/forum/view.php`` HTML."""
    soup = BeautifulSoup(html_text or "", BS4_PARSER)
    entries: list[ForumDiscussionEntry] = []
    for row in soup.select("table.discussion-list tbody tr, table.forumheaderlist tbody tr"):
        topic_link = row.select_one("th.topic a[href*='discuss.php'], td.topic a[href*='discuss.php']")
        if topic_link is None:
            continue
        title = _clean_text(topic_link)
        href = _safe_http_url(urljoin(f"{base_url.rstrip('/')}/", str(topic_link.get("href") or "")))
        qs = parse_qs(urlsplit(href).query)
        try:
            disc_id = int((qs.get("d") or ["0"])[0])
        except ValueError:
            disc_id = 0
        author_el = row.select_one(".author, td.author")
        replies_el = row.select_one(".replies, td.replies")
        try:
            replies = int(re.sub(r"\D+", "", _clean_text(replies_el)) or "0")
        except ValueError:
            replies = 0
        entries.append(
            ForumDiscussionEntry(
                discussion_id=disc_id,
                name=title or "Chủ đề thảo luận",
                author=_clean_text(author_el),
                created_at="",
                num_replies=replies,
                discussion_url=href,
            )
        )
    return tuple(entries)


def parse_book_html(html_text: str, *, title: str) -> tuple[BookChapterEntry, ...]:
    """Parse ``mod_book`` TOC and active chapter HTML into ``BookChapterEntry`` items."""
    soup = BeautifulSoup(html_text or "", BS4_PARSER)
    chapters: list[BookChapterEntry] = []
    toc_links = soup.select(".book_toc a[href*='chapterid='], #book_toc a[href*='chapterid=']")
    main_box = soup.select_one(".book_content, #region-main .box.generalbox")
    current_md = _html_to_readable_markdown(str(main_box)) if main_box is not None else ""
    current_heading = _clean_text(soup.select_one(".book_content h3, .book_content h2"))

    for idx, link in enumerate(toc_links):
        href = str(link.get("href") or "")
        qs = parse_qs(urlsplit(href).query)
        chap_id = (qs.get("chapterid") or [str(idx + 1)])[0]
        chap_title = _clean_text(link) or f"Chương {idx + 1}"
        is_sub = "subchapter" in " ".join(link.find_parent("li").get("class") or []) if link.find_parent("li") else False
        md = current_md if (chap_title == current_heading or idx == 0) else ""
        chapters.append(
            BookChapterEntry(
                chapter_id=chap_id,
                title=chap_title,
                content_markdown=md,
                subchapter=is_sub,
            )
        )

    if not chapters and current_md:
        chapters.append(
            BookChapterEntry(
                chapter_id="1",
                title=current_heading or title,
                content_markdown=current_md,
            )
        )
    return tuple(chapters)


def parse_page_html(html_text: str, *, title: str) -> str:
    """Extract clean Markdown body from a Moodle ``mod_page`` HTML document."""
    soup = BeautifulSoup(html_text or "", BS4_PARSER)
    container = (
        soup.select_one("#region-main .box.generalbox .no-overflow")
        or soup.select_one("#region-main .box.generalbox")
        or soup.select_one("#region-main")
    )
    return _html_to_readable_markdown(str(container or html_text or ""))


class CourseActivityService:
    """Unified service powering native in-app Attendance, Groups, Quiz, Forum, and Book flows."""

    def __init__(
        self,
        *,
        moodle_service: Any = None,
        courses_client: Any = None,
        thnn_client: Any = None,
    ) -> None:
        self._service = moodle_service
        self._clients = {"courses": courses_client, "thnn": thnn_client}

    def _client_for(self, source: CourseSource) -> Any:
        return self._clients.get(source)

    @staticmethod
    def _origin_for(client: Any, module_url: str) -> str:
        origin = getattr(client, "moodle_site_origin", "") or ""
        if origin:
            return origin.rstrip("/")
        parsed = urlsplit(module_url or "")
        if parsed.scheme and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}"
        return ""

    # ------------------------------------------------------------------
    # Attendance
    # ------------------------------------------------------------------
    def fetch_attendance(
        self, source: CourseSource, module: CourseModuleItem
    ) -> AttendanceSummary:
        client = self._client_for(source)
        target_url = _safe_http_url(module.web_url or module.url)
        if client is None or not target_url:
            return AttendanceSummary(
                cmid=module.cmid,
                title=module.name or "Điểm danh",
                status_message="Chưa có phiên Moodle để tải dữ liệu điểm danh.",
            )
        if "/mod/attendance/view.php" in target_url:
            target_url = _with_query_param(target_url, "view", "5")
        try:
            final_url, html_text, redirected = client.open_session_url(target_url)
        except Exception as exc:
            return AttendanceSummary(
                cmid=module.cmid,
                title=module.name or "Điểm danh",
                status_message=f"Không thể tải trang điểm danh: {exc}",
            )
        if redirected:
            return AttendanceSummary(
                cmid=module.cmid,
                title=module.name or "Điểm danh",
                status_message="Trang điểm danh chuyển hướng ngoài hệ thống.",
            )
        base = self._origin_for(client, final_url or target_url)
        parsed = parse_attendance_html(
            html_text,
            base_url=base,
            page_url=final_url or target_url,
            title=module.name or "Điểm danh",
        )
        # If there's a session check-in link in the table and no inline form yet, follow first link
        if parsed.submit_form is None:
            for rec in parsed.records:
                if rec.can_submit and rec.submit_url and _same_origin(rec.submit_url, base):
                    try:
                        s_url, s_html, s_redir = client.open_session_url(rec.submit_url)
                    except Exception:
                        break
                    if not s_redir:
                        sub_parsed = parse_attendance_html(
                            s_html,
                            base_url=base,
                            page_url=s_url or rec.submit_url,
                            title=parsed.title,
                        )
                        if sub_parsed.submit_form is not None:
                            return AttendanceSummary(
                                cmid=parsed.cmid or module.cmid,
                                title=parsed.title,
                                taken_sessions=parsed.taken_sessions,
                                points_over_taken=parsed.points_over_taken,
                                percentage=parsed.percentage,
                                records=parsed.records,
                                submit_form=sub_parsed.submit_form,
                                submit_action_url=sub_parsed.submit_action_url,
                                status_options=sub_parsed.status_options,
                                requires_password=sub_parsed.requires_password,
                                status_message=sub_parsed.status_message or parsed.status_message,
                            )
                    break
        return parsed

    def submit_attendance(
        self,
        source: CourseSource,
        action_url: str,
        fields: dict[str, str],
        *,
        fallback_title: str = "Điểm danh",
    ) -> tuple[bool, str, Optional[AttendanceSummary]]:
        client = self._client_for(source)
        if client is None or not action_url:
            return (False, "Không thể gửi điểm danh do thiếu phiên đăng nhập.", None)
        try:
            final_url, resp_html, redirected = client.submit_session_form(action_url, fields)
        except Exception as exc:
            return (False, f"Gửi điểm danh thất bại: {exc}", None)
        if redirected:
            return (False, "Phiên gửi điểm danh chuyển hướng ngoài trang trường.", None)
        base = self._origin_for(client, final_url or action_url)
        updated = parse_attendance_html(
            resp_html,
            base_url=base,
            page_url=final_url or action_url,
            title=fallback_title,
        )
        err_box = BeautifulSoup(resp_html, BS4_PARSER).select_one(".alert-danger, .errorbox")
        if err_box is not None:
            return (False, _clean_text(err_box) or "Không thể lưu điểm danh.", updated)
        return (
            True,
            updated.status_message or "Đã gửi điểm danh thành công.",
            updated,
        )

    # ------------------------------------------------------------------
    # Groups (groupselect / choicegroup / choice)
    # ------------------------------------------------------------------
    def _is_ws_allowed(self, source: CourseSource, module_url: str = "") -> bool:
        if source != "courses":
            return False
        client = self._client_for(source)
        if client is None:
            return True
        ws_gate = getattr(client, "ws_gate", None)
        origin = self._origin_for(client, module_url)
        return ws_gate is None or not origin or bool(ws_gate.is_ws_available(origin))

    def _my_group_names(self, source: CourseSource, course_id: int) -> tuple[str, ...]:
        if (
            source != "courses"
            or self._service is None
            or course_id <= 0
            or not self._is_ws_allowed(source)
        ):
            return ()
        getter = getattr(self._service, "get_course_user_groups", None)
        if not callable(getter):
            return ()
        try:
            rows = getter(int(course_id)) or []
        except Exception:
            return ()
        return tuple(
            str(item.get("name") or "").strip()
            for item in rows
            if isinstance(item, dict) and str(item.get("name") or "").strip()
        )

    def fetch_group_activity(
        self,
        source: CourseSource,
        module: CourseModuleItem,
        *,
        course_id: int,
    ) -> GroupActivitySummary:
        my_groups = self._my_group_names(source, course_id)
        modname = (module.modname or "").lower()

        if (
            modname == "choice"
            and source == "courses"
            and self._service is not None
            and module.instance_id > 0
            and self._is_ws_allowed(source, module.web_url or module.url)
        ):
            opts_fn = getattr(self._service, "get_choice_options", None)
            if callable(opts_fn):
                raw_opts = opts_fn(int(module.instance_id)) or []
                entries: list[CourseGroupEntry] = []
                for opt in raw_opts:
                    if not isinstance(opt, dict):
                        continue
                    oid = int(opt.get("id") or 0)
                    text = html.unescape(str(opt.get("text") or "").strip())
                    checked = bool(opt.get("checked"))
                    disabled = bool(opt.get("disabled"))
                    count = int(opt.get("numberofuser") or 0)
                    max_ans = int(opt.get("maxanswers") or 0)
                    cnt_label = f"{count}/{max_ans}" if max_ans > 0 else str(count)
                    usernames = tuple(
                        str(u.get("fullname") or "").strip()
                        for u in (opt.get("userresponses") or [])
                        if isinstance(u, dict) and str(u.get("fullname") or "").strip()
                    )
                    entries.append(
                        CourseGroupEntry(
                            group_id=str(oid),
                            name=text or f"Lựa chọn {oid}",
                            member_count_label=cnt_label,
                            members=usernames,
                            is_member=checked,
                            can_join=not disabled,
                            can_leave=checked and not disabled,
                            choice_option_id=oid,
                        )
                    )
                if entries:
                    return GroupActivitySummary(
                        cmid=module.cmid,
                        modname="choice",
                        title=module.name or "Lựa chọn nhóm",
                        intro=_html_to_readable_markdown(module.description_html or ""),
                        my_group_names=my_groups,
                        groups=tuple(entries),
                        is_radio_choice=True,
                    )

        client = self._client_for(source)
        target_url = _safe_http_url(module.web_url or module.url)
        if client is None or not target_url:
            return GroupActivitySummary(
                cmid=module.cmid,
                modname=modname,
                title=module.name or "Nhóm học phần",
                my_group_names=my_groups,
                message="Chưa thể kết nối phiên web để xem danh sách nhóm.",
            )
        try:
            final_url, html_text, redirected = client.open_session_url(target_url)
        except Exception as exc:
            return GroupActivitySummary(
                cmid=module.cmid,
                modname=modname,
                title=module.name or "Nhóm học phần",
                my_group_names=my_groups,
                message=f"Không thể tải hoạt động chọn nhóm: {exc}",
            )
        if redirected:
            return GroupActivitySummary(
                cmid=module.cmid,
                modname=modname,
                title=module.name or "Nhóm học phần",
                my_group_names=my_groups,
                message="Trang chọn nhóm chuyển hướng ra ngoài.",
            )
        base = self._origin_for(client, final_url or target_url)
        if modname == "choice":
            return parse_choice_html(
                html_text,
                module.cmid,
                base_url=base,
                page_url=final_url or target_url,
                title=module.name or "Lựa chọn",
                my_groups=my_groups,
            )
        if modname == "choicegroup":
            return parse_choicegroup_html(
                html_text,
                base_url=base,
                page_url=final_url or target_url,
                title=module.name or "Chọn nhóm",
                my_groups=my_groups,
            )
        return parse_groupselect_html(
            html_text,
            base_url=base,
            page_url=final_url or target_url,
            title=module.name or "Chọn nhóm",
            my_groups=my_groups,
        )

    def submit_group_action(
        self,
        source: CourseSource,
        module: CourseModuleItem,
        *,
        action_url: str = "",
        fields: Optional[dict[str, str]] = None,
        choice_option_id: Optional[int] = None,
        course_id: int = 0,
    ) -> tuple[bool, str, GroupActivitySummary]:
        modname = (module.modname or "").lower()
        client = self._client_for(source)
        field_map = dict(fields or {})
        is_delchoice = (
            str(field_map.get("action") or "").strip().lower() == "delchoice"
            or "action=delchoice" in (action_url or "").lower()
        )

        # Route explicit mod_choice deletion before WS or makechoice
        if modname == "choice" and client is not None and is_delchoice:
            ok, msg, updated = submit_choice_html(
                client,
                cmid=module.cmid,
                sesskey=field_map.get("sesskey", ""),
                action_url=action_url,
                delete=True,
                fallback_title=module.name or "Lựa chọn",
            )
            return (ok, msg, updated)

        if (
            modname == "choice"
            and source == "courses"
            and choice_option_id is not None
            and self._service is not None
            and module.instance_id > 0
            and self._is_ws_allowed(source, module.web_url or module.url)
        ):
            submit_fn = getattr(self._service, "submit_choice_response", None)
            if callable(submit_fn):
                ok = bool(submit_fn(int(module.instance_id), [int(choice_option_id)]))
                if ok or client is None:
                    refreshed = self.fetch_group_activity(source, module, course_id=course_id)
                    return (
                        ok,
                        "Đã lưu lựa chọn thành công." if ok else "Không thể gửi lựa chọn.",
                        refreshed,
                    )

        if modname == "choice" and client is not None and (choice_option_id is not None or field_map):
            ans_val: str | int = (
                choice_option_id
                if choice_option_id is not None
                else (field_map.get("answer") or field_map.get("answer[]") or "")
            )
            if str(ans_val).strip():
                ok, msg, updated = submit_choice_html(
                    client,
                    cmid=module.cmid,
                    answers=ans_val,
                    sesskey=field_map.get("sesskey", ""),
                    action_url=action_url,
                    is_multiple=("answer[]" in field_map),
                    fallback_title=module.name or "Lựa chọn",
                )
                return (ok, msg, updated)

        if client is None or not action_url:
            empty = GroupActivitySummary(cmid=module.cmid, modname=modname, title=module.name)
            return (False, "Thiếu đường dẫn xác nhận tham gia/rời nhóm.", empty)
        try:
            _final_url, _html_text, redirected = client.submit_session_form(
                action_url, dict(fields or {})
            )
        except Exception as exc:
            refreshed = self.fetch_group_activity(source, module, course_id=course_id)
            return (False, f"Thao tác nhóm thất bại: {exc}", refreshed)
        if redirected:
            refreshed = self.fetch_group_activity(source, module, course_id=course_id)
            return (False, "Trang thao tác nhóm chuyển hướng bất thường.", refreshed)
        refreshed = self.fetch_group_activity(source, module, course_id=course_id)
        return (True, refreshed.message or "Đã cập nhật trạng thái nhóm.", refreshed)

    # ------------------------------------------------------------------
    # Quiz
    # ------------------------------------------------------------------
    def _ws_available_for_courses(self, web_url: str = "") -> bool:
        courses_cli = self._client_for("courses")
        if courses_cli is None:
            return True
        ws_gate = getattr(courses_cli, "ws_gate", None)
        if ws_gate is None:
            return True
        origin = self._origin_for(courses_cli, web_url or "https://courses.ut.edu.vn")
        if not origin:
            return True
        try:
            return bool(ws_gate.is_ws_available(origin))
        except Exception:
            return True

    @staticmethod
    def build_quiz_summary_from_overview(
        module: CourseModuleItem,
        overview: Any,
        *,
        web_url: str = "",
        quiz_id: int = 0,
    ) -> QuizActivitySummary:
        """Convert a ``ParsedQuizOverview`` into ``QuizActivitySummary``."""
        resolved_web_url = _safe_http_url(web_url or module.web_url or module.url)
        attempts: list[QuizAttemptInfo] = []
        for att in getattr(overview, "attempts", ()) or ():
            score_text = str(att.grade_text or att.marks_text or "").strip()
            if (
                score_text
                and att.max_grade is not None
                and "/" not in score_text
                and "out of" not in score_text.casefold()
                and "trên" not in score_text.casefold()
            ):
                score_text = f"{score_text} / {_format_score_num(att.max_grade)}"
            review_url = att.review_url if att.review_permitted else ""
            attempts.append(
                QuizAttemptInfo(
                    attempt_number=int(att.attempt_number),
                    attempt_id=int(att.attempt_id or 0),
                    state=str(att.state_label or att.raw_state or att.state or "Đã hoàn thành"),
                    score_text=score_text,
                    time_submitted=str(att.time_submitted or att.completed_on or ""),
                    review_url=_safe_http_url(review_url),
                    review_permitted=bool(att.review_permitted and review_url),
                    review_notice=str(att.review_notice or ""),
                    has_grade=att.grade_value is not None,
                    grade_value=att.grade_value,
                )
            )
        intro_src = str(getattr(overview, "intro_html", "") or module.description_html or "")
        return QuizActivitySummary(
            cmid=int(module.cmid or getattr(overview, "cmid", 0) or 0),
            quiz_id=int(quiz_id or module.instance_id or 0),
            title=html.unescape(
                str(getattr(overview, "title", "") or module.name or "Bài kiểm tra")
            ),
            intro=_html_to_readable_markdown(intro_src) if intro_src else "",
            time_open=int(getattr(overview, "time_open", 0) or 0),
            time_close=int(getattr(overview, "time_close", 0) or 0),
            time_limit_seconds=int(getattr(overview, "time_limit_seconds", 0) or 0),
            max_attempts=int(getattr(overview, "max_attempts", 0) or 0),
            grade_method=str(getattr(overview, "grade_method", "") or ""),
            access_rules=tuple(getattr(overview, "access_rules", ()) or ()),
            prevent_reasons=tuple(getattr(overview, "prevent_messages", ()) or ()),
            attempts=tuple(attempts),
            can_attempt_in_webview=bool(resolved_web_url),
            web_url=resolved_web_url,
        )

    def fetch_quiz_activity(
        self,
        source: CourseSource,
        module: CourseModuleItem,
        *,
        course_id: int,
    ) -> QuizActivitySummary:
        quiz_meta: dict[str, Any] = {}
        access_info: dict[str, Any] = {}
        attempts: list[QuizAttemptInfo] = []
        quiz_id = int(module.instance_id or 0)
        web_url = _safe_http_url(module.web_url or module.url)
        ws_used = False

        if (
            source == "courses"
            and self._service is not None
            and self._ws_available_for_courses(web_url)
        ):
            try:
                quizzes = self._service.get_quizzes_by_courses([int(course_id)]) or []
                for q in quizzes:
                    if isinstance(q, dict) and (
                        int(q.get("coursemodule") or 0) == int(module.cmid)
                        or (quiz_id > 0 and int(q.get("id") or 0) == quiz_id)
                    ):
                        quiz_meta = q
                        quiz_id = int(q.get("id") or quiz_id)
                        ws_used = True
                        break
            except Exception as exc:
                logger.warning("get_quizzes_by_courses failed: %s", exc)

            if quiz_id > 0:
                access_fn = getattr(self._service, "get_quiz_access_information", None)
                if callable(access_fn):
                    res_acc = access_fn(quiz_id)
                    if isinstance(res_acc, dict):
                        access_info = res_acc
                try:
                    raw_attempts = self._service.get_quiz_attempts(quiz_id) or []
                    att_state_map = {
                        "finished": "Đã hoàn thành",
                        "inprogress": "Đang làm",
                        "overdue": "Quá hạn",
                        "abandoned": "Đã hủy",
                    }
                    origin_base = "https://courses.ut.edu.vn"
                    courses_cli = self._client_for("courses")
                    if courses_cli is not None:
                        origin_base = (
                            getattr(courses_cli, "moodle_site_origin", "")
                            or origin_base
                        ).rstrip("/")
                    for idx, att in enumerate(raw_attempts, start=1):
                        if not isinstance(att, dict):
                            continue
                        att_id = int(att.get("id") or 0)
                        sumgrades = att.get("sumgrades")
                        max_sum = quiz_meta.get("sumgrades")
                        max_grade = quiz_meta.get("grade")
                        score_text = ""
                        grade_val_f: Optional[float] = None
                        if sumgrades is not None:
                            try:
                                sg_f = float(sumgrades)
                                ms_f = float(max_sum) if max_sum is not None else 0.0
                                mg_f = float(max_grade) if max_grade is not None else 0.0
                                if ms_f > 0 and mg_f > 0 and abs(ms_f - mg_f) > 1e-6:
                                    scaled = (sg_f / ms_f) * mg_f
                                    grade_val_f = scaled
                                    score_text = f"{_format_score_num(scaled)} / {_format_score_num(mg_f)}"
                                elif max_sum is not None:
                                    grade_val_f = sg_f
                                    score_text = f"{sumgrades} / {max_sum}"
                                else:
                                    grade_val_f = sg_f
                                    score_text = str(sumgrades)
                            except (TypeError, ValueError):
                                score_text = (
                                    f"{sumgrades} / {max_sum}" if max_sum else str(sumgrades)
                                )
                        raw_st = str(att.get("state") or "finished").lower()
                        fin_str = _format_epoch_vn(att.get("timefinish"))
                        rev_url = (
                            f"{origin_base}/mod/quiz/review.php?attempt={att_id}&cmid={module.cmid}&showall=1"
                            if att_id > 0 and module.cmid > 0
                            else (
                                f"{origin_base}/mod/quiz/review.php?attempt={att_id}&showall=1"
                                if att_id > 0
                                else ""
                            )
                        )
                        attempts.append(
                            QuizAttemptInfo(
                                attempt_number=int(att.get("attempt") or idx),
                                attempt_id=att_id,
                                state=att_state_map.get(raw_st, raw_st),
                                score_text=score_text,
                                time_submitted=fin_str,
                                review_url=rev_url,
                                review_permitted=bool(rev_url),
                                has_grade=(
                                    grade_val_f is not None
                                    or _score_text_has_numeric_grade(score_text)
                                ),
                                grade_value=grade_val_f,
                            )
                        )
                    if attempts:
                        ws_used = True
                except Exception as exc:
                    logger.warning("get_quiz_attempts failed: %s", exc)

        if not ws_used:
            client = self._client_for(source)
            if client is not None and web_url:
                try:
                    final_u, html_text, redir = client.open_session_url(web_url)
                    if not redir and html_text:
                        from core.moodle.quiz_overview_parser import (
                            parse_quiz_overview_html,
                        )

                        overview = parse_quiz_overview_html(
                            html_text, final_u or web_url
                        )
                        return self.build_quiz_summary_from_overview(
                            module,
                            overview,
                            web_url=final_u or web_url,
                            quiz_id=quiz_id,
                        )
                except Exception as exc:
                    logger.debug("%s quiz summary HTML parse skipped: %s", source, exc)

        grade_methods = {
            1: "Điểm cao nhất",
            2: "Điểm trung bình",
            3: "Lần làm đầu tiên",
            4: "Lần làm cuối cùng",
        }
        return QuizActivitySummary(
            cmid=module.cmid,
            quiz_id=quiz_id,
            title=html.unescape(str(quiz_meta.get("name") or module.name or "Bài kiểm tra")),
            intro=_html_to_readable_markdown(str(quiz_meta.get("intro") or module.description_html or "")),
            time_open=int(quiz_meta.get("timeopen") or 0),
            time_close=int(quiz_meta.get("timeclose") or 0),
            time_limit_seconds=int(quiz_meta.get("timelimit") or 0),
            max_attempts=int(quiz_meta.get("attempts") or 0),
            grade_method=grade_methods.get(int(quiz_meta.get("grademethod") or 0), ""),
            access_rules=tuple(str(r) for r in (access_info.get("accessrules") or []) if r),
            prevent_reasons=tuple(
                str(r) for r in (access_info.get("preventaccessreasons") or []) if r
            ),
            attempts=tuple(attempts),
            can_attempt_in_webview=bool(web_url),
            web_url=web_url,
        )

    def fetch_quiz_review_report(
        self,
        attempt_id: int,
        *,
        source: CourseSource = "courses",
        review_url: str = "",
        attempt_number: int = 1,
        state_label: str = "",
    ) -> QuizAttemptReviewReport:
        """Fetch and parse structured quiz review questions, options, and feedback."""
        if (
            source == "courses"
            and self._service is not None
            and attempt_id > 0
            and self._ws_available_for_courses(review_url)
        ):
            fn = getattr(self._service, "get_quiz_attempt_review", None)
            if callable(fn):
                try:
                    data = fn(int(attempt_id))
                    if isinstance(data, dict) and data.get("questions"):
                        return parse_quiz_attempt_review_payload(
                            data, fallback_attempt_id=int(attempt_id)
                        )
                except Exception as exc:
                    logger.warning("get_quiz_attempt_review failed: %s", exc)

        # Session HTML scrape (/mod/quiz/review.php?attempt=ID&cmid=CMID&showall=1)
        client = self._client_for(source)
        if client is not None and (review_url or attempt_id > 0):
            base = self._origin_for(client, review_url or f"https://{source}.ut.edu.vn")
            target = _safe_http_url(review_url) or f"{base}/mod/quiz/review.php?attempt={int(attempt_id)}&showall=1"
            if "showall=" not in target:
                sep = "&" if "?" in target else "?"
                target = f"{target}{sep}showall=1"
            try:
                final_u, html_text, redir = client.open_session_url(target)
                if not redir and html_text:
                    report = parse_quiz_review_html_page(
                        html_text,
                        attempt_id=int(attempt_id),
                        attempt_number=int(attempt_number or 1),
                        state_label=state_label,
                        final_url=final_u or target,
                    )
                    if report.questions or report.review_not_permitted:
                        return report
            except Exception as exc:
                logger.debug("Quiz HTML review fallback skipped: %s", exc)

        return QuizAttemptReviewReport(
            attempt_id=int(attempt_id),
            attempt_number=max(1, int(attempt_number or 1)),
            state_label=state_label,
        )

    def fetch_quiz_review(self, attempt_id: int) -> list[dict[str, Any]]:
        report = self.fetch_quiz_review_report(attempt_id, source="courses")
        items: list[dict[str, Any]] = []
        for q in report.questions:
            items.append(
                {
                    "number": q.display_number,
                    "slot": q.slot,
                    "question_code": q.question_code,
                    "state_kind": q.state_kind,
                    "status": q.status_label,
                    "mark": q.mark,
                    "maxmark": q.max_mark,
                    "question_text": q.question_text,
                    "choices": [
                        {
                            "label": c.label,
                            "text": c.text,
                            "is_selected": c.is_selected,
                            "state": c.state,
                            "feedback": c.feedback,
                        }
                        for c in q.choices
                    ],
                    "right_answer": q.right_answer_text,
                    "general_feedback": q.general_feedback,
                }
            )
        return items

    # ------------------------------------------------------------------
    # Forum
    # ------------------------------------------------------------------
    def fetch_forum_activity(
        self,
        source: CourseSource,
        module: CourseModuleItem,
        *,
        course_id: int,
    ) -> ForumActivitySummary:
        forum_id = int(module.instance_id or 0)
        intro = ""
        discussions: list[ForumDiscussionEntry] = []

        if source == "courses" and self._service is not None:
            forums_fn = getattr(self._service, "get_forums_by_courses", None)
            disc_fn = getattr(self._service, "get_forum_discussions", None)
            if callable(forums_fn):
                for f in forums_fn([int(course_id)]) or []:
                    if isinstance(f, dict) and (
                        int(f.get("cmid") or 0) == int(module.cmid)
                        or (forum_id > 0 and int(f.get("id") or 0) == forum_id)
                    ):
                        forum_id = int(f.get("id") or forum_id)
                        intro = _html_to_readable_markdown(str(f.get("intro") or ""))
                        break
            if forum_id > 0 and callable(disc_fn):
                for d in disc_fn(forum_id) or []:
                    if not isinstance(d, dict):
                        continue
                    discussions.append(
                        ForumDiscussionEntry(
                            discussion_id=int(d.get("discussion") or d.get("id") or 0),
                            name=html.unescape(str(d.get("name") or d.get("subject") or "Chủ đề")),
                            author=str(d.get("userfullname") or ""),
                            created_at=str(d.get("created") or ""),
                            num_replies=int(d.get("numreplies") or 0),
                            pinned=bool(d.get("pinned")),
                            message_preview=_html_to_readable_markdown(str(d.get("message") or ""))[:220],
                        )
                    )

        if not discussions:
            client = self._client_for(source)
            url = _safe_http_url(module.web_url or module.url)
            if client is not None and url:
                try:
                    final_url, html_text, redir = client.open_session_url(url)
                    if not redir:
                        base = self._origin_for(client, final_url or url)
                        discussions = list(parse_forum_html(html_text, base_url=base))
                except Exception:
                    pass

        return ForumActivitySummary(
            cmid=module.cmid,
            forum_id=forum_id,
            title=module.name or "Diễn đàn",
            intro=intro or _html_to_readable_markdown(module.description_html or ""),
            discussions=tuple(discussions),
        )

    @staticmethod
    def _parse_forum_posts(raw_posts: Any) -> list[ForumPostEntry]:
        if not isinstance(raw_posts, list):
            return []
        posts: list[ForumPostEntry] = []
        for p in raw_posts:
            if not isinstance(p, dict):
                continue
            author_obj = p.get("author") or {}
            author_name = (
                str(author_obj.get("fullname") or "")
                if isinstance(author_obj, dict)
                else ""
            )
            atts = tuple(
                str(a.get("filename") or "")
                for a in (p.get("attachments") or [])
                if isinstance(a, dict) and a.get("filename")
            )
            posts.append(
                ForumPostEntry(
                    post_id=int(p.get("id") or 0),
                    author=author_name or "Thành viên",
                    created_at=str(p.get("timecreated") or ""),
                    subject=html.unescape(str(p.get("subject") or "")),
                    message_text=_html_to_readable_markdown(str(p.get("message") or "")),
                    attachments=atts,
                )
            )
        return posts

    def fetch_discussion_posts(
        self, source: CourseSource, discussion_id: int
    ) -> list[ForumPostEntry]:
        if discussion_id <= 0:
            return []
        client = self._client_for(source)

        # Prefer WS only on courses when WS capability gate is closed/available
        if source == "courses" and self._service is not None:
            ws_gate = getattr(client, "ws_gate", None) if client is not None else None
            origin = self._origin_for(client, "") if client is not None else ""
            ws_allowed = ws_gate is None or not origin or bool(ws_gate.is_ws_available(origin))
            posts_fn = getattr(self._service, "get_discussion_posts", None)
            if ws_allowed and callable(posts_fn):
                ws_posts = self._parse_forum_posts(posts_fn(int(discussion_id)))
                if ws_posts or client is None:
                    return ws_posts

        # AJAX /lib/ajax/service.php works on BOTH courses (4.3) and thnn (4.5)
        if client is None or not callable(getattr(client, "call_ajax_api", None)):
            return []
        try:
            gen = int(getattr(client, "_session_generation", 0) or 0)
            res = client.call_ajax_api(
                "mod_forum_get_discussion_posts",
                discussionid=int(discussion_id),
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
                                "mod_forum_get_discussion_posts",
                                discussionid=int(discussion_id),
                            )
            if not isinstance(res, dict) or res.get("error"):
                return []
            data = res.get("data") if isinstance(res.get("data"), dict) else res
            return self._parse_forum_posts(data.get("posts") if isinstance(data, dict) else [])
        except Exception as exc:
            logger.warning(
                "AJAX mod_forum_get_discussion_posts failed (source=%s discussion=%s): %s",
                source,
                discussion_id,
                exc,
            )
            return []

    # ------------------------------------------------------------------
    # Book / Page / Label
    # ------------------------------------------------------------------
    def fetch_rich_content(
        self,
        source: CourseSource,
        module: CourseModuleItem,
        *,
        course_id: int,
    ) -> RichActivityPage:
        modname = (module.modname or "").lower()
        title = module.name or "Nội dung"
        intro_md = _html_to_readable_markdown(module.description_html or "")
        inline_md = _html_to_readable_markdown(module.inline_html or "")

        if modname == "page" and source == "courses" and self._service is not None:
            try:
                pages = self._service.get_pages_by_courses(int(course_id)) or []
                for p in pages:
                    if isinstance(p, dict) and (
                        int(p.get("coursemodule") or 0) == int(module.cmid)
                        or (module.instance_id and int(p.get("id") or 0) == int(module.instance_id))
                    ):
                        body_md = _html_to_readable_markdown(str(p.get("content") or ""))
                        page_title = html.unescape(str(p.get("name") or title))
                        final_md = body_md or inline_md or intro_md
                        return RichActivityPage(
                            cmid=module.cmid,
                            modname="page",
                            title=page_title,
                            intro_markdown=intro_md or "Trang này hiện chưa có nội dung văn bản.",
                            chapters=(
                                (
                                    BookChapterEntry(
                                        chapter_id="1",
                                        title=page_title,
                                        content_markdown=final_md,
                                    ),
                                )
                                if final_md
                                else ()
                            ),
                        )
            except Exception:
                pass

        if modname in {"page", "label"} and (inline_md or intro_md):
            content_md = inline_md or intro_md
            return RichActivityPage(
                cmid=module.cmid,
                modname=modname,
                title=title,
                intro_markdown=intro_md,
                chapters=(
                    BookChapterEntry(
                        chapter_id="1",
                        title=title,
                        content_markdown=content_md,
                    ),
                ),
            )

        client = self._client_for(source)
        if client is not None and module.attachments:
            for att in module.attachments:
                if att.file_name.strip().lower() in {"index.html", "index.htm"} and att.file_url:
                    try:
                        raw_bytes = client.download_file(att.file_url)
                        if raw_bytes:
                            decoded = raw_bytes.decode("utf-8", errors="replace")
                            att_md = _html_to_readable_markdown(decoded)
                            return RichActivityPage(
                                cmid=module.cmid,
                                modname=modname,
                                title=title,
                                intro_markdown=intro_md or "Mục này hiện chưa có nội dung văn bản.",
                                chapters=(
                                    (
                                        BookChapterEntry(
                                            chapter_id="1",
                                            title=title,
                                            content_markdown=att_md,
                                        ),
                                    )
                                    if att_md
                                    else ()
                                ),
                            )
                    except Exception:
                        pass

        target_url = _safe_http_url(module.web_url or module.url)
        if client is not None and target_url and modname != "label":
            try:
                _final, html_text, redir = client.open_session_url(target_url)
                if not redir and html_text:
                    if modname == "book":
                        chapters = parse_book_html(html_text, title=title)
                    else:
                        parsed_md = parse_page_html(html_text, title=title)
                        chapters = (
                            (
                                BookChapterEntry(
                                    chapter_id="1",
                                    title=title,
                                    content_markdown=parsed_md,
                                ),
                            )
                            if parsed_md
                            else ()
                        )
                    return RichActivityPage(
                        cmid=module.cmid,
                        modname=modname,
                        title=title,
                        intro_markdown=intro_md or "Mục này hiện chưa có nội dung văn bản.",
                        chapters=chapters,
                    )
            except Exception:
                pass

        fallback_md = inline_md or intro_md
        return RichActivityPage(
            cmid=module.cmid,
            modname=modname,
            title=title,
            intro_markdown=fallback_md or "Mục này hiện chưa có nội dung văn bản.",
            chapters=(
                (BookChapterEntry(chapter_id="1", title=title, content_markdown=fallback_md),)
                if fallback_md
                else ()
            ),
        )
