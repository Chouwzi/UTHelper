"""Unified Pure DI non-WS Moodle course provider (Moodle 4.3 courses & 4.5 thnn).

Strictly zero imports from ``config``, ``platform_utils``, ``gui``, ``analytics``,
``diagnostics``, or ``core.ws_functions``.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import html
import json
import logging
import math
import posixpath
import re
from typing import Any, Callable, Optional
from urllib.parse import (
    parse_qsl,
    unquote,
    urlencode,
    urljoin,
    urlsplit,
    urlunsplit,
)

from bs4 import BeautifulSoup

from core.courses.models import (
    CourseAttachment,
    CourseGradeItem,
    CourseModuleItem,
    CourseSection,
    CourseSource,
    CourseSummary,
)
from core.courses.providers import (
    CourseProviderError,
    ThnnSessionError,
    classify_open_strategy,
    classify_preview_kind,
    is_synthetic_moodle_attachment,
)
from core.courses.shortname_parser import (
    extract_teacher_and_meet_info,
    parse_course_identity,
)
from core.html_compat import BS4_PARSER
from core.moodle.ports import WsCapabilityPort
from core.security import HTMLSanitizer

logger = logging.getLogger(__name__)

_COURSE_DB_QUERY_LIMIT = 1000
_MAX_COURSE_PAGES = 20
_NON_CONTENT_TAGS = ("script", "style", "noscript", "template")
_EXTERNAL_LINK_SELECTORS = (
    ".urlworkaround a[href]",
    ".resourceworkaround a[href]",
    "a[href*='pluginfile.php']",
    "a[href*='meet.google.com']",
    "a[href*='drive.google.com']",
)
_DEFAULT_ORIGIN_BY_SOURCE: dict[str, str] = {
    "courses": "https://courses.ut.edu.vn",
    "thnn": "https://thnn.ut.edu.vn",
}


def _as_int(value: Any, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


_HTML_ENTITY_SEMI_RE = re.compile(r"&(?:#\d+|#x[0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]+);")


def _unescape_text(value: Any) -> str:
    return html.unescape(str(value or "")).strip()


def _unescape_url(url: str) -> str:
    """Decode only semicolon-terminated HTML entities (avoids HTML5 ``&sect`` -> ``§`` on ``&section=``)."""
    return _HTML_ENTITY_SEMI_RE.sub(lambda m: html.unescape(m.group(0)), url)


def _safe_http_url(url: Any, fallback: str = "") -> str:
    if not isinstance(url, str):
        return fallback
    raw = _unescape_url(url).strip()
    if not raw or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        return fallback
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return fallback
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return fallback
    return raw


def _same_origin(url_a: str, url_b: str) -> bool:
    try:
        a, b = urlsplit(url_a), urlsplit(url_b)
    except ValueError:
        return False
    return bool(a.netloc) and (a.scheme.lower(), a.netloc.lower()) == (
        b.scheme.lower(),
        b.netloc.lower(),
    )


def _sanitize_course_html(raw_html: Any) -> str:
    if not raw_html:
        return ""
    soup = BeautifulSoup(str(raw_html), BS4_PARSER)
    for tag in list(soup.find_all(_NON_CONTENT_TAGS)):
        if not getattr(tag, "decomposed", False):
            tag.decompose()
    return HTMLSanitizer.sanitize(str(soup))


def normalize_pluginfile_url(url: str) -> str:
    """Rewrite ``/webservice/pluginfile.php`` to ``/pluginfile.php`` and strip ``token=``."""
    safe = _safe_http_url(url)
    if not safe:
        return ""
    parsed = urlsplit(safe)
    path = parsed.path
    if "/webservice/pluginfile.php/" in path:
        path = path.replace("/webservice/pluginfile.php/", "/pluginfile.php/", 1)
    elif path.endswith("/webservice/pluginfile.php"):
        path = path[: -len("/webservice/pluginfile.php")] + "/pluginfile.php"
    query_pairs = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if k.lower() != "token"
    ]
    return urlunsplit(
        (
            parsed.scheme,
            parsed.netloc,
            path,
            urlencode(query_pairs, doseq=True),
            parsed.fragment,
        )
    )


def strip_embed_query_param(url: str) -> str:
    """Strip Moodle's ``embed=1`` query parameter from an iframe resource URL."""
    safe = _safe_http_url(url)
    if not safe:
        return ""
    parsed = urlsplit(safe)
    query_pairs = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if k.lower() != "embed"
    ]
    return urlunsplit(
        (
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            urlencode(query_pairs, doseq=True),
            parsed.fragment,
        )
    )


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


def _is_ajax_session_error(res: dict[str, Any]) -> bool:
    exc = res.get("exception")
    exc_code = exc.get("errorcode", "") if isinstance(exc, dict) else ""
    exc_msg = exc.get("message", "") if isinstance(exc, dict) else ""
    errorcode = f"{res.get('errorcode') or ''} {exc_code}".lower()
    message = f"{res.get('message') or ''} {exc_msg}".lower()
    return (
        "requirelogin" in errorcode
        or "servicerequireslogin" in errorcode
        or "invalidsesskey" in errorcode
        or "sessionipnomatch2" in errorcode
        or "sesskey" in message
    )


def _resolve_state_completion_mode(cm: dict[str, Any]) -> int:
    raw_completion = cm.get("completion")
    if (
        raw_completion is not None
        and not isinstance(raw_completion, bool)
        and _as_int(raw_completion, -1) in {0, 1, 2}
    ):
        return _as_int(raw_completion)
    if not (cm.get("hascompletion") or cm.get("isoverallcomplete") is not None):
        return 0
    if cm.get("isautomatic") is False:
        return 1
    return 2


def _make_attachment(
    file_url: str,
    *,
    base_url: str,
    preferred_name: str = "",
    fallback_name: str = "Tài liệu",
    modname: str = "",
    seen_urls: set[str],
) -> Optional[CourseAttachment]:
    joined = urljoin(f"{base_url.rstrip('/')}/", _unescape_url(file_url or "").strip())
    normalized = normalize_pluginfile_url(joined)
    if not normalized or not _same_origin(normalized, base_url) or normalized in seen_urls:
        return None
    path_name = unquote(posixpath.basename(urlsplit(normalized).path) or "").strip()
    clean_name = " ".join(html.unescape(preferred_name or "").split()).strip()
    if not clean_name:
        clean_name = path_name or fallback_name
    elif "." not in clean_name and "." in path_name:
        clean_name = path_name
    if modname and is_synthetic_moodle_attachment(modname, clean_name, normalized):
        return None
    seen_urls.add(normalized)
    ext = posixpath.splitext(clean_name.lower())[1]
    kind = classify_preview_kind(clean_name)
    return CourseAttachment(
        file_name=clean_name,
        file_url=normalized,
        extension=ext,
        preview_kind=kind,
        is_archive=(kind == "archive"),
    )


def extract_resource_attachments_from_html(
    html_text: str,
    *,
    base_url: str,
    final_url: str = "",
    fallback_name: str = "Tài liệu",
) -> tuple[CourseAttachment, ...]:
    """Scan ``mod/resource/view.php?forceview=1`` HTML using all 7 Spec §5.3E selectors.

    Strips ``?embed=1`` from ``iframe#resourceobject`` URLs and falls back to full ``soup``
    when ``<frameset>`` pages have no ``#region-main``.
    """
    attachments: list[CourseAttachment] = []
    seen_urls: set[str] = set()

    def _add(raw_url: str, label: str = "", *, strip_embed: bool = False) -> None:
        candidate = raw_url
        if strip_embed:
            resolved = urljoin(
                f"{base_url.rstrip('/')}/", _unescape_url(candidate or "").strip()
            )
            candidate = strip_embed_query_param(resolved) or candidate
        att = _make_attachment(
            candidate,
            base_url=base_url,
            preferred_name=label,
            fallback_name=fallback_name,
            modname="resource",
            seen_urls=seen_urls,
        )
        if att is not None:
            attachments.append(att)

    if "/pluginfile.php/" in (final_url or "") or "/webservice/pluginfile.php/" in (
        final_url or ""
    ):
        _add(final_url, fallback_name)

    soup = BeautifulSoup(html_text or "", BS4_PARSER)
    region = soup.select_one("#region-main")
    scope = region if region is not None else soup

    # 1. .resourceworkaround a[href*='pluginfile.php'] (OPEN / DOWNLOAD / NEW / POPUP)
    if not attachments:
        for anchor in scope.select(".resourceworkaround a[href*='pluginfile.php']"):
            href = str(anchor.get("href") or "").strip()
            if href:
                _add(href, anchor.get_text(" ", strip=True), strip_embed=True)

    # 2. object#resourceobject[data*='pluginfile.php'] (+ case-insensitive <param name="src">)
    if not attachments:
        for obj in scope.select("object#resourceobject"):
            data_attr = str(obj.get("data") or "").strip()
            if "pluginfile.php" in data_attr:
                _add(data_attr, fallback_name, strip_embed=True)
            for param in obj.find_all("param"):
                if str(param.get("name") or "").strip().lower() != "src":
                    continue
                val = str(param.get("value") or "").strip()
                if "pluginfile.php" in val:
                    _add(val, fallback_name, strip_embed=True)

    # 3. iframe#resourceobject[src*='pluginfile.php'] (MUST strip ?embed=1)
    if not attachments:
        for iframe in scope.select("iframe#resourceobject[src*='pluginfile.php']"):
            src = str(iframe.get("src") or "").strip()
            if src:
                _add(src, str(iframe.get("title") or fallback_name), strip_embed=True)

    # 4. img.resourceimage[src*='pluginfile.php']
    if not attachments:
        for img in scope.select("img.resourceimage[src*='pluginfile.php']"):
            src = str(img.get("src") or "").strip()
            if src:
                _add(src, str(img.get("alt") or fallback_name))

    # 5. frame[src*='pluginfile.php'] (<frameset> has NO #region-main -> always scan soup)
    if not attachments:
        for frame in soup.select("frame[src*='pluginfile.php']"):
            src = str(frame.get("src") or "").strip()
            if src:
                _add(src, str(frame.get("title") or fallback_name), strip_embed=True)

    # 6. source[src*='pluginfile.php'] (audio/video EMBED)
    if not attachments:
        for source_el in scope.select("source[src*='pluginfile.php']"):
            src = str(source_el.get("src") or "").strip()
            if src:
                _add(src, fallback_name)

    # 7. Fallback inside #region-main (or soup): a[href*='pluginfile.php']
    if not attachments:
        for anchor in scope.select("a[href*='pluginfile.php']"):
            href = str(anchor.get("href") or "").strip()
            if href:
                _add(href, anchor.get_text(" ", strip=True), strip_embed=True)

    return tuple(attachments)


def extract_folder_attachments_from_html(
    html_text: str,
    *,
    cmid: int,
    base_url: str,
    final_url: str = "",
    fallback_name: str = "Tài liệu",
) -> tuple[CourseAttachment, ...]:
    """Extract ``mod_folder`` files, strictly scoping inline folders to their ``cmitem``."""
    soup = BeautifulSoup(html_text or "", BS4_PARSER)
    region = soup.select_one("#region-main")
    root = region if region is not None else soup

    is_course_page = "/course/view.php" in (final_url or "").lower()
    if is_course_page:
        cm_container = root.select_one(
            f'li[data-for="cmitem"][data-id="{int(cmid)}"]'
        ) or root.select_one(f"li#module-{int(cmid)}")
        if cm_container is None:
            return ()
        search_root = cm_container
    else:
        search_root = root

    attachments: list[CourseAttachment] = []
    seen_urls: set[str] = set()
    anchors = search_root.select(".foldertree a[href*='pluginfile.php']")
    if not anchors:
        anchors = search_root.select("a[href*='pluginfile.php']")
    for anchor in anchors:
        href = str(anchor.get("href") or "").strip()
        if not href:
            continue
        att = _make_attachment(
            href,
            base_url=base_url,
            preferred_name=anchor.get_text(" ", strip=True),
            fallback_name=fallback_name,
            modname="folder",
            seen_urls=seen_urls,
        )
        if att is not None:
            attachments.append(att)
    return tuple(attachments)


@dataclass(slots=True)
class _CmHtmlEnrichment:
    completion_mode: Optional[int] = None
    completion_state: Optional[int] = None
    description_html: str = ""
    inline_html: str = ""
    name: str = ""
    web_url: str = ""


def _closest_cmitem(tag: Any) -> Any:
    return tag.find_parent("li", attrs={"data-for": "cmitem"})


def _closest_section_el(tag: Any) -> Any:
    return tag.find_parent(attrs={"data-for": "section"})


def _parse_single_cm_element(li: Any, *, base_url: str) -> _CmHtmlEnrichment:
    """Parse completion mode/state and altcontent from a single ``li[data-for="cmitem"]``."""
    completion_mode: Optional[int] = None
    completion_state: Optional[int] = None

    # 1. Manual completion button: button[data-action="toggle-manual-completion"]
    manual_btn = None
    for btn in li.select('button[data-action="toggle-manual-completion"]'):
        owner_li = _closest_cmitem(btn)
        if owner_li is None or owner_li is li:
            manual_btn = btn
            break
    if manual_btn is not None:
        completion_mode = 1
        toggle_type = str(manual_btn.get("data-toggletype") or "").strip().lower()
        btn_classes = {str(c).lower() for c in (manual_btn.get("class") or [])}
        if toggle_type == "manual:undo" or "btn-success" in btn_classes:
            completion_state = 1
        elif toggle_type == "manual:mark-done":
            completion_state = 0
    else:
        # 2. Automatic completion requirements: div[data-region="completionrequirements"]
        auto_box = None
        for box in li.select('div[data-region="completionrequirements"]'):
            owner_li = _closest_cmitem(box)
            if owner_li is None or owner_li is li:
                auto_box = box
                break
        if auto_box is not None:
            completion_mode = 2
            complete_classes = frozenset({"badge-success", "alert-success", "text-success"})
            incomplete_classes = frozenset(
                {
                    "bg-light",
                    "badge-light",
                    "alert-secondary",
                    "badge-secondary",
                    "alert-danger",
                    "badge-danger",
                }
            )
            incomplete_statuses = frozenset({"incomplete", "todo", "fail", "failed"})
            has_complete = False
            has_incomplete = False
            pills = auto_box.select("span, div, li")
            for el in [auto_box, *pills]:
                cls_set = {str(c).lower() for c in (el.get("class") or [])}
                data_status = str(el.get("data-status") or "").strip().lower()
                is_el_complete = data_status == "complete" or bool(cls_set & complete_classes)
                is_el_incomplete = (
                    data_status in incomplete_statuses
                    or bool(cls_set & incomplete_classes)
                    or ("badge" in cls_set and not is_el_complete)
                )
                if is_el_incomplete:
                    has_incomplete = True
                elif is_el_complete:
                    has_complete = True
            if has_incomplete:
                completion_state = 0
            elif has_complete:
                completion_state = 1

    # 3. Activity altcontent / mod_label content (.activity-altcontent + .no-overflow)
    alt_html = ""
    for selector in (
        ".activity-altcontent .no-overflow",
        ".activity-altcontent",
        ".contentwithoutlink .no-overflow",
        ".contentwithoutlink",
    ):
        for candidate in li.select(selector):
            if candidate.find_parent(class_="delegated-section") is not None and (
                li.find_parent(class_="delegated-section") is None
            ):
                continue
            owner_li = _closest_cmitem(candidate)
            if owner_li is None or owner_li is li:
                sanitized = _sanitize_course_html(str(candidate))
                if sanitized:
                    alt_html = sanitized
                    break
        if alt_html:
            break

    # Optional name & link (for single-CM core_course_get_module refresh)
    name = ""
    web_url = ""
    link = li.select_one("a.aalink[href], .activityname a[href]")
    if link is not None and (_closest_cmitem(link) in (None, li)):
        href = str(link.get("href") or "").strip()
        if href:
            web_url = _safe_http_url(urljoin(f"{base_url.rstrip('/')}/", href))
        inst_span = link.select_one(".instancename")
        if inst_span is not None:
            # Clone text excluding .accesshide
            for hidden in inst_span.select(".accesshide, .sr-only, .visually-hidden"):
                hidden.decompose()
            name = " ".join(inst_span.get_text(" ", strip=True).split())
        else:
            name = " ".join(link.get_text(" ", strip=True).split())

    return _CmHtmlEnrichment(
        completion_mode=completion_mode,
        completion_state=completion_state,
        description_html=alt_html,
        inline_html=alt_html,
        name=name,
        web_url=web_url,
    )


def _parse_course_page_enrichment(
    html_text: str, *, base_url: str
) -> tuple[dict[int, str], dict[int, _CmHtmlEnrichment]]:
    """Extract section summaries and CM enrichment scoped strictly to ``#region-main``."""
    if not html_text:
        return {}, {}
    soup = BeautifulSoup(html_text, BS4_PARSER)
    root = soup.select_one("#region-main") or soup

    section_summaries: dict[int, str] = {}
    for sec_el in root.select('[data-for="section"][data-id]'):
        sec_classes = {str(c).lower() for c in (sec_el.get("class") or [])}
        if "delegated-section" in sec_classes or sec_el.find_parent(
            class_="delegated-section"
        ):
            continue
        sec_id = _as_int(sec_el.get("data-id"))
        if sec_id <= 0:
            continue
        for info_box in sec_el.select('div[data-for="sectioninfo"]'):
            if _closest_section_el(info_box) is not sec_el:
                continue
            summary_el = info_box.select_one(".summary, .summarytext")
            if summary_el is not None:
                clean = _sanitize_course_html(str(summary_el))
                if clean:
                    section_summaries[sec_id] = clean
            break

    cm_enrichments: dict[int, _CmHtmlEnrichment] = {}
    for li in root.select('li[data-for="cmitem"][data-id]'):
        li_classes = {str(c).lower() for c in (li.get("class") or [])}
        if "modtype_subsection" in li_classes:
            continue
        cmid = _as_int(li.get("data-id"))
        if cmid <= 0 or cmid in cm_enrichments:
            continue
        cm_enrichments[cmid] = _parse_single_cm_element(li, base_url=base_url)

    return section_summaries, cm_enrichments


class MoodleWebCourseProvider:
    """Unified non-WS CourseCatalogProvider for both Moodle 4.3 ``courses`` and 4.5 ``thnn``."""

    def __init__(
        self,
        client: Any,
        source: CourseSource = "courses",
        *,
        origin: str = "",
    ) -> None:
        self._client = client
        self.source: CourseSource = source
        self._origin_override = origin.rstrip("/")
        self._section_urls: dict[tuple[int, int], str] = {}

    def _base_url(self) -> str:
        if self._origin_override:
            return self._origin_override
        for attr in ("moodle_site_origin", "base_url"):
            val = getattr(self._client, attr, None)
            if isinstance(val, str) and val.strip():
                return val.strip().rstrip("/")
        return _DEFAULT_ORIGIN_BY_SOURCE.get(self.source, "https://courses.ut.edu.vn")

    def _session_error_cls(self) -> type[CourseProviderError]:
        return ThnnSessionError if self.source == "thnn" else CourseProviderError

    def _relogin_client(self, stale_generation: int) -> bool:
        login_fn = getattr(self._client, "login_session", None)
        if not callable(login_fn):
            return False
        try:
            return bool(login_fn(stale_generation=stale_generation))
        except TypeError:
            return bool(login_fn(force=True))

    def _call_ajax_with_relogin(self, fn: str, **params: Any) -> dict[str, Any]:
        err_cls = self._session_error_cls()
        label = self.source.upper()
        gen = int(getattr(self._client, "_session_generation", 0) or 0)
        res = self._client.call_ajax_api(fn, **params)
        if isinstance(res, dict) and res.get("error") and _is_ajax_session_error(res):
            if not self._relogin_client(gen):
                raise err_cls(f"{label} session re-login failed for {fn}")
            res = self._client.call_ajax_api(fn, **params)
        if not isinstance(res, dict):
            raise CourseProviderError(f"{label} AJAX call returned invalid response for {fn}")
        if res.get("error"):
            msg = str(res.get("message") or res.get("errorcode") or "AJAX error")
            if _is_ajax_session_error(res):
                raise err_cls(f"{label} session error in {fn}: {msg}")
            raise CourseProviderError(f"{label} AJAX error in {fn}: {msg}")
        return res

    def fetch_courses(self) -> list[CourseSummary]:
        """Fetch all enrolled courses via ``allincludinghidden(limit=0)`` + ``nextoffset``."""
        base = self._base_url()
        offset = 0
        seen_ids: set[int] = set()
        summaries: list[CourseSummary] = []

        for _ in range(_MAX_COURSE_PAGES):
            res = self._call_ajax_with_relogin(
                "core_course_get_enrolled_courses_by_timeline_classification",
                classification="allincludinghidden",
                limit=0,
                offset=offset,
                sort="fullname",
            )
            data = res.get("data")
            raw_courses = _as_list(data.get("courses")) if isinstance(data, dict) else []
            if not raw_courses:
                break
            for raw in raw_courses:
                if not isinstance(raw, dict):
                    continue
                cid = _as_int(raw.get("id"))
                if cid <= 0 or cid in seen_ids:
                    continue
                seen_ids.add(cid)
                fullname = _unescape_text(raw.get("fullname"))
                shortname = _unescape_text(raw.get("shortname"))
                coursecategory = _unescape_text(raw.get("coursecategory"))
                idnumber = _unescape_text(raw.get("idnumber"))
                parsed = parse_course_identity(
                    shortname, fullname, coursecategory=coursecategory
                )
                summary_html = _sanitize_course_html(raw.get("summary"))
                summary_text = (
                    BeautifulSoup(summary_html, BS4_PARSER).get_text(" ", strip=True)
                    if summary_html
                    else ""
                )
                contact = extract_teacher_and_meet_info([summary_html]) if summary_html else None

                progress: Optional[float] = None
                has_progress = raw.get("hasprogress")
                progress_val = raw.get("progress")
                if (
                    has_progress is not False
                    and isinstance(progress_val, (int, float))
                    and not isinstance(progress_val, bool)
                ):
                    numeric_progress = float(progress_val)
                    if math.isfinite(numeric_progress):
                        progress = min(1.0, max(0.0, numeric_progress / 100.0))

                fallback_view = _safe_http_url(f"{base}/course/view.php?id={cid}")
                program_tag = parsed.program_tag or ("THNN" if self.source == "thnn" else "")
                summaries.append(
                    CourseSummary(
                        id=cid,
                        source=self.source,
                        fullname=fullname,
                        shortname=shortname,
                        display_name=parsed.display_name,
                        course_code=parsed.course_code,
                        semester_label=parsed.semester_label,
                        semester_sort_key=parsed.semester_sort_key,
                        program_tag=program_tag,
                        teacher_name=contact.teacher_name if contact else "",
                        teacher_email=contact.teacher_email if contact else "",
                        teacher_phone=contact.teacher_phone if contact else "",
                        meet_url=contact.meet_url if contact else "",
                        progress=progress,
                        summary_text=summary_text,
                        web_url=_safe_http_url(raw.get("viewurl"), fallback=fallback_view),
                        idnumber=idnumber,
                    )
                )

            next_offset = _as_int(
                data.get("nextoffset") if isinstance(data, dict) else None, -1
            )
            if next_offset > offset and (next_offset - offset) >= _COURSE_DB_QUERY_LIMIT:
                offset = next_offset
            else:
                break

        return summaries

    def _build_module_item(
        self,
        cm: dict[str, Any],
        *,
        sec_id: int,
        base: str,
        enrichment: Optional[_CmHtmlEnrichment] = None,
        subsection_title: str = "",
    ) -> CourseModuleItem:
        cmid = _as_int(cm.get("id"))
        modname = str(cm.get("module") or "unknown").strip().lower()
        raw_name = _unescape_text(cm.get("name"))
        if subsection_title and raw_name and not raw_name.startswith(subsection_title):
            display_name = f"{subsection_title} · {raw_name}"
        else:
            display_name = raw_name or subsection_title

        fallback_url = _safe_http_url(f"{base}/mod/{modname}/view.php?id={cmid}")
        cm_url = _safe_http_url(cm.get("url"), fallback=fallback_url)
        if "/webservice/pluginfile.php" in cm_url:
            cm_url = normalize_pluginfile_url(cm_url) or cm_url

        comp_mode = _resolve_state_completion_mode(cm)
        raw_comp_state = cm.get("completionstate")
        is_overall = cm.get("isoverallcomplete")
        if raw_comp_state is not None and not isinstance(raw_comp_state, bool):
            comp_state = _as_int(raw_comp_state)
        elif is_overall is True:
            comp_state = 1
        else:
            comp_state = 0
        desc_html = ""
        inline_html = ""
        if enrichment is not None:
            if enrichment.completion_mode is not None:
                comp_mode = enrichment.completion_mode
            if enrichment.completion_state is not None:
                if not (is_overall is False and enrichment.completion_state == 1):
                    comp_state = enrichment.completion_state
            if enrichment.description_html:
                desc_html = enrichment.description_html
            if modname == "label" and enrichment.inline_html:
                inline_html = enrichment.inline_html

        return CourseModuleItem(
            cmid=cmid,
            instance_id=_as_int(cm.get("instance")),
            modname=modname,
            name=display_name,
            section_id=sec_id,
            url=cm_url,
            web_url=cm_url,
            description_html=desc_html,
            inline_html=inline_html,
            completion_mode=comp_mode,
            completion_state=comp_state,
            open_strategy=classify_open_strategy(modname, ()),
        )

    def fetch_course_sections(self, course_id: int) -> list[CourseSection]:
        """Build authoritative skeleton from ``core_courseformat_get_state`` + HTML enrichment."""
        res = self._call_ajax_with_relogin(
            "core_courseformat_get_state", courseid=int(course_id)
        )
        data = res.get("data")
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except ValueError:
                return []
        if not isinstance(data, dict):
            return []

        base = self._base_url()

        # Best-effort HTML enrichment from course/view.php (never fails skeleton fetch)
        section_summaries: dict[int, str] = {}
        cm_enrichments: dict[int, _CmHtmlEnrichment] = {}
        open_fn = getattr(self._client, "open_session_url", None)
        if callable(open_fn):
            try:
                _final, html_text, redirected = open_fn(
                    f"{base}/course/view.php?id={int(course_id)}"
                )
                if not redirected and html_text:
                    section_summaries, cm_enrichments = _parse_course_page_enrichment(
                        html_text, base_url=base
                    )
            except Exception as exc:
                logger.debug(
                    "Course HTML enrichment skipped (source=%s course=%s): %s",
                    self.source,
                    course_id,
                    exc,
                )

        cm_map: dict[int, dict[str, Any]] = {
            cid: c
            for c in _as_list(data.get("cm"))
            if isinstance(c, dict) and (cid := _as_int(c.get("id"))) > 0
        }

        raw_sections = [s for s in _as_list(data.get("section")) if isinstance(s, dict)]

        # Index Moodle 4.5 mod_subsection delegated sections and exclude from top-level list
        delegated_by_id: dict[int, dict[str, Any]] = {}
        delegated_by_itemid: dict[int, dict[str, Any]] = {}
        delegated_by_parent: dict[int, list[dict[str, Any]]] = {}
        top_level_sections: list[dict[str, Any]] = []

        for sec in raw_sections:
            sec_id = _as_int(sec.get("id"))
            comp = str(sec.get("component") or "").strip().lower()
            parent_sec_id = _as_int(sec.get("parentsectionid"))
            is_delegated = (
                comp == "mod_subsection"
                or parent_sec_id > 0
                or bool(sec.get("isdelegated"))
            )
            if is_delegated:
                if sec_id > 0:
                    delegated_by_id[sec_id] = sec
                item_id = _as_int(sec.get("itemid"))
                if item_id > 0:
                    delegated_by_itemid[item_id] = sec
                if parent_sec_id > 0:
                    delegated_by_parent.setdefault(parent_sec_id, []).append(sec)
            else:
                top_level_sections.append(sec)

        seen_cmids: set[int] = set()
        consumed_delegated_ids: set[int] = set()

        def _find_delegated_section(
            cm: dict[str, Any], parent_sec_id: int
        ) -> Optional[dict[str, Any]]:
            del_sec_id = _as_int(cm.get("delegatesectionid") or cm.get("delegatedsectionid"))
            if del_sec_id > 0 and del_sec_id in delegated_by_id:
                return delegated_by_id[del_sec_id]
            inst_id = _as_int(cm.get("instance"))
            if inst_id > 0 and inst_id in delegated_by_itemid:
                return delegated_by_itemid[inst_id]
            cm_title = _unescape_text(cm.get("name")).casefold()
            candidates = delegated_by_parent.get(parent_sec_id, [])
            for cand in candidates:
                cid = _as_int(cand.get("id"))
                if cid in consumed_delegated_ids:
                    continue
                if cm_title and _unescape_text(cand.get("title")).casefold() == cm_title:
                    return cand
            for cand in candidates:
                cid = _as_int(cand.get("id"))
                if cid not in consumed_delegated_ids:
                    return cand
            return None

        def _expand_cmlist(
            cmlist: list[Any],
            *,
            parent_sec_id: int,
            subsection_title: str,
            out_mods: list[CourseModuleItem],
            active_sub_ids: set[int],
        ) -> None:
            for cmid_raw in cmlist:
                cmid_key = _as_int(cmid_raw)
                if cmid_key <= 0 or cmid_key in seen_cmids:
                    continue
                cm = cm_map.get(cmid_key)
                if not cm:
                    continue
                mod_type = str(cm.get("module") or "").strip().lower()
                is_sub = mod_type == "subsection" or bool(cm.get("hasdelegatedsection"))
                if is_sub:
                    seen_cmids.add(cmid_key)
                    sub_sec = _find_delegated_section(cm, parent_sec_id)
                    if sub_sec is None:
                        continue
                    sub_sec_id = _as_int(sub_sec.get("id"))
                    if sub_sec_id in active_sub_ids:
                        continue
                    consumed_delegated_ids.add(sub_sec_id)
                    active_sub_ids.add(sub_sec_id)
                    sub_title = _unescape_text(sub_sec.get("title") or cm.get("name"))
                    _expand_cmlist(
                        _as_list(sub_sec.get("cmlist")),
                        parent_sec_id=parent_sec_id,
                        subsection_title=sub_title,
                        out_mods=out_mods,
                        active_sub_ids=active_sub_ids,
                    )
                    active_sub_ids.discard(sub_sec_id)
                    continue

                seen_cmids.add(cmid_key)
                out_mods.append(
                    self._build_module_item(
                        cm,
                        sec_id=parent_sec_id,
                        base=base,
                        enrichment=cm_enrichments.get(cmid_key),
                        subsection_title=subsection_title,
                    )
                )

        sections: list[CourseSection] = []
        for sec in top_level_sections:
            sec_id = _as_int(sec.get("id"))
            sec_num = _as_int(sec.get("section"))
            sec_name = _unescape_text(sec.get("title") or sec.get("name")) or f"Chủ đề {sec_num}"
            raw_sec_url = sec.get("sectionurl")
            sec_url = ""
            if raw_sec_url:
                joined_sec = urljoin(f"{base}/", _unescape_url(str(raw_sec_url)).strip())
                sec_url = _safe_http_url(joined_sec)
            if sec_url:
                self._section_urls[(int(course_id), sec_id)] = sec_url

            mods: list[CourseModuleItem] = []
            _expand_cmlist(
                _as_list(sec.get("cmlist")),
                parent_sec_id=sec_id,
                subsection_title="",
                out_mods=mods,
                active_sub_ids=set(),
            )
            sections.append(
                CourseSection(
                    id=sec_id,
                    course_id=int(course_id),
                    source=self.source,
                    section_num=sec_num,
                    name=sec_name,
                    summary_html=section_summaries.get(sec_id, ""),
                    visible=bool(sec.get("visible", True)),
                    modules=tuple(mods),
                    section_url=sec_url,
                )
            )
        return sections

    def get_section_url(self, course_id: int, section_id: int) -> str:
        """Return the unescaped ``sectionurl`` cached from ``core_courseformat_get_state``."""
        return self._section_urls.get((int(course_id), int(section_id)), "")

    def fetch_section_html_enrichment(
        self,
        course_id: int,
        section: CourseSection,
    ) -> CourseSection:
        """Lazily fetch a ``coursedisplay=1`` section page to enrich summary and ``mod_label``."""
        target_url = _safe_http_url(
            section.section_url or self.get_section_url(course_id, section.id)
        )
        base = self._base_url()
        if not target_url or not _same_origin(target_url, base):
            return section
        open_fn = getattr(self._client, "open_session_url", None)
        if not callable(open_fn):
            return section
        try:
            _final, html_text, redirected = open_fn(target_url)
        except Exception as exc:
            logger.debug(
                "Lazy section enrichment failed (source=%s course=%s sec=%s): %s",
                self.source,
                course_id,
                section.id,
                exc,
            )
            return section
        if redirected or not html_text:
            return section

        section_summaries, cm_enrichments = _parse_course_page_enrichment(
            html_text, base_url=base
        )
        new_summary = section_summaries.get(section.id, "") or section.summary_html
        updated_mods: list[CourseModuleItem] = []
        for mod in section.modules:
            enr = cm_enrichments.get(mod.cmid)
            if enr is None:
                updated_mods.append(mod)
                continue
            updated_mods.append(
                replace(
                    mod,
                    completion_mode=(
                        enr.completion_mode
                        if enr.completion_mode is not None
                        else mod.completion_mode
                    ),
                    completion_state=(
                        enr.completion_state
                        if enr.completion_state is not None
                        else mod.completion_state
                    ),
                    description_html=enr.description_html or mod.description_html,
                    inline_html=(
                        enr.inline_html
                        if mod.modname == "label" and enr.inline_html
                        else mod.inline_html
                    ),
                )
            )
        return replace(section, summary_html=new_summary, modules=tuple(updated_mods))

    def fetch_course_module(
        self,
        cmid: int,
        *,
        existing: Optional[CourseModuleItem] = None,
    ) -> Optional[CourseModuleItem]:
        """O(1) single-CM refresh via ``core_course_get_module``."""
        if int(cmid) <= 0:
            return existing
        res = self._call_ajax_with_relogin("core_course_get_module", id=int(cmid))
        data = res.get("data")
        base = self._base_url()

        if isinstance(data, str) and data.strip():
            soup = BeautifulSoup(data, BS4_PARSER)
            li = soup.select_one(f'li[data-for="cmitem"][data-id="{int(cmid)}"]') or soup.select_one(
                'li[data-for="cmitem"]'
            ) or soup
            enr = _parse_single_cm_element(li, base_url=base)
            if existing is not None:
                return replace(
                    existing,
                    name=enr.name or existing.name,
                    web_url=enr.web_url or existing.web_url,
                    url=enr.web_url or existing.url,
                    completion_mode=(
                        enr.completion_mode
                        if enr.completion_mode is not None
                        else existing.completion_mode
                    ),
                    completion_state=(
                        enr.completion_state
                        if enr.completion_state is not None
                        else existing.completion_state
                    ),
                    description_html=enr.description_html or existing.description_html,
                    inline_html=(
                        enr.inline_html
                        if existing.modname == "label" and enr.inline_html
                        else existing.inline_html
                    ),
                )
            return CourseModuleItem(
                cmid=int(cmid),
                instance_id=0,
                modname="unknown",
                name=enr.name,
                section_id=0,
                url=enr.web_url,
                web_url=enr.web_url,
                description_html=enr.description_html,
                inline_html=enr.inline_html,
                completion_mode=enr.completion_mode or 0,
                completion_state=enr.completion_state or 0,
            )

        if isinstance(data, dict):
            cm_dict = data.get("cm") if isinstance(data.get("cm"), dict) else data
            if isinstance(cm_dict, dict):
                built = self._build_module_item(
                    cm_dict,
                    sec_id=existing.section_id if existing else _as_int(cm_dict.get("section")),
                    base=base,
                )
                if existing is not None:
                    return replace(
                        existing,
                        name=built.name or existing.name,
                        completion_mode=built.completion_mode,
                        completion_state=built.completion_state,
                    )
                return built
        return existing

    def fetch_updates_since(self, course_id: int, since: int) -> set[int]:
        """Delta-check updated module IDs via ``core_course_get_updates_since`` AJAX."""
        res = self._call_ajax_with_relogin(
            "core_course_get_updates_since",
            courseid=int(course_id),
            since=int(since),
            filter=["configuration", "completion", "gradeitems"],
        )
        data = res.get("data")
        instances = _as_list(data.get("instances")) if isinstance(data, dict) else []
        return {
            cid
            for item in instances
            if isinstance(item, dict) and (cid := _as_int(item.get("id"))) > 0
        }

    def set_manual_completion(self, cmid: int, completed: bool) -> bool:
        """Toggle manual completion state via AJAX on both ``courses`` and ``thnn``."""
        res = self._call_ajax_with_relogin(
            "core_completion_update_activity_completion_status_manually",
            cmid=int(cmid),
            completed=1 if completed else 0,
        )
        data = res.get("data")
        if not isinstance(data, dict):
            return False
        return data.get("status") is True and not data.get("warnings")

    def resolve_module_external_url(self, module: CourseModuleItem) -> str:
        """Lazily resolve external target URL from ``mod_url`` / ``mod_googlemeet`` HTML."""
        web_url = _safe_http_url(module.web_url or module.url)
        if not web_url:
            return ""
        base = self._base_url()
        if not _same_origin(web_url, base):
            return web_url
        try:
            final_url, html_text, redirected_cross_origin = self._client.open_session_url(
                web_url
            )
        except Exception as exc:
            logger.warning("Failed to resolve module URL (%s): %s", web_url, exc)
            return web_url

        safe_final = _safe_http_url(urljoin(f"{base}/", final_url) if final_url else "")
        if redirected_cross_origin or (safe_final and not _same_origin(safe_final, base)):
            return safe_final or web_url
        if safe_final and urlsplit(safe_final).path == "/login/index.php":
            return web_url

        soup = BeautifulSoup(html_text or "", BS4_PARSER)
        root = soup.select_one("#region-main") or soup
        for selector in _EXTERNAL_LINK_SELECTORS:
            anchor = root.select_one(selector)
            href = str(anchor.get("href") or "").strip() if anchor else ""
            if not href:
                continue
            candidate = _safe_http_url(urljoin(f"{base}/", href))
            if candidate:
                if "pluginfile.php" in candidate:
                    candidate = normalize_pluginfile_url(candidate) or candidate
                return candidate
        return safe_final or web_url

    def resolve_module_attachments(
        self, module: CourseModuleItem
    ) -> tuple[CourseAttachment, ...]:
        """Strictly on-demand attachment resolution via ``forceview=1`` + inline folder scope."""
        if module.attachments:
            return tuple(
                replace(
                    att,
                    file_url=normalize_pluginfile_url(att.file_url) or att.file_url,
                )
                for att in module.attachments
            )
        if self._client is None:
            return ()
        web_url = _safe_http_url(module.web_url or module.url)
        base = self._base_url()
        if not web_url or not _same_origin(web_url, base):
            return ()

        modname = (module.modname or "").strip().lower()
        fetch_url = (
            _with_query_param(web_url, "forceview", "1")
            if modname == "resource"
            else web_url
        )
        try:
            final_url, html_text, redirected_cross_origin = self._client.open_session_url(
                fetch_url
            )
        except Exception as exc:
            logger.warning(
                "%s attachment resolution failed (%s): %s",
                self.source.upper(),
                fetch_url,
                exc,
            )
            return ()
        if redirected_cross_origin:
            return ()

        if modname == "folder":
            return extract_folder_attachments_from_html(
                html_text or "",
                cmid=module.cmid,
                base_url=base,
                final_url=final_url or "",
                fallback_name=module.name or "Tài liệu",
            )
        return extract_resource_attachments_from_html(
            html_text or "",
            base_url=base,
            final_url=final_url or "",
            fallback_name=module.name or "Tài liệu",
        )

    def fetch_course_grades(self, course_id: int) -> list[CourseGradeItem]:
        """Fetch and parse ``/grade/report/user/index.php?id=<course_id>`` HTML."""
        if self._client is None:
            return []
        base = self._base_url()
        url = f"{base}/grade/report/user/index.php?id={int(course_id)}"
        try:
            _final_url, html_text, redirected = self._client.open_session_url(url)
        except Exception as exc:
            logger.warning(
                "%s gradebook fetch failed (course=%s): %s",
                self.source.upper(),
                course_id,
                exc,
            )
            return []
        if redirected or not html_text:
            return []

        from core.course_grade_scraper import parse_course_grade_report

        report = parse_course_grade_report(html_text, course_id=int(course_id))
        converter = getattr(report, "to_course_grade_items", None)
        if callable(converter):
            return list(converter())
        return [
            CourseGradeItem(
                id=idx + 1,
                item_name=row.name,
                item_module="mod",
                grade_formatted=row.grade or "-",
                percentage=row.percentage,
            )
            for idx, row in enumerate(report.rows)
        ]

    def download_file(
        self,
        url: str,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ) -> Optional[bytes]:
        if self._client is None:
            return None
        safe_url = normalize_pluginfile_url(url) or _safe_http_url(url)
        base = self._base_url()
        if not safe_url or not _same_origin(safe_url, base):
            return None
        if progress_callback is not None:
            try:
                return self._client.download_session_file(
                    safe_url, progress_callback=progress_callback
                )
            except TypeError:
                pass
        return self._client.download_session_file(safe_url)

    def download_file_to_path(
        self,
        url: str,
        dest_stream: Any,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ) -> bool:
        if self._client is None:
            return False
        safe_url = normalize_pluginfile_url(url) or _safe_http_url(url)
        base = self._base_url()
        if not safe_url or not _same_origin(safe_url, base):
            return False
        stream_fn = getattr(self._client, "download_session_file_to_path", None)
        if callable(stream_fn):
            try:
                return bool(
                    stream_fn(
                        safe_url, dest_stream, progress_callback=progress_callback
                    )
                )
            except TypeError:
                return bool(stream_fn(safe_url, dest_stream))
        raw = self.download_file(safe_url, progress_callback=progress_callback)
        if not raw:
            return False
        dest_stream.write(raw)
        return True


class AdaptiveCoursesProvider:
    """Routes course catalog requests between WS and Web providers via ``WsCapabilityPort``."""

    def __init__(
        self,
        ws_provider: Any,
        web_provider: Any,
        ws_gate: WsCapabilityPort | None = None,
        *,
        origin: str = "",
    ) -> None:
        self._ws_provider = ws_provider
        self._web_provider = web_provider
        self._ws_gate = ws_gate
        self._origin_override = origin.rstrip("/")
        self.source: CourseSource = getattr(
            web_provider, "source", getattr(ws_provider, "source", "courses")
        )

    def _origin(self) -> str:
        if self._origin_override:
            return self._origin_override
        for prov in (self._ws_provider, self._web_provider):
            val = getattr(prov, "_origin", None)
            if isinstance(val, str) and val.strip():
                return val.strip().rstrip("/")
            base_fn = getattr(prov, "_base_url", None)
            if callable(base_fn):
                res = base_fn()
                if isinstance(res, str) and res.strip():
                    return res.strip().rstrip("/")
        return _DEFAULT_ORIGIN_BY_SOURCE.get(self.source, "https://courses.ut.edu.vn")

    def _use_ws(self) -> bool:
        if self._ws_provider is None:
            return False
        if self._ws_gate is None:
            return True
        return bool(self._ws_gate.is_ws_available(self._origin()))

    def _call_with_fallback(self, method_name: str, *args: Any, **kwargs: Any) -> Any:
        if self._use_ws():
            ws_fn = getattr(self._ws_provider, method_name, None)
            if callable(ws_fn):
                result = ws_fn(*args, **kwargs)
                # If WS call tripped the gate mid-flight and returned empty/None, fall back cleanly
                if (
                    self._ws_gate is not None
                    and not self._ws_gate.is_ws_available(self._origin())
                    and not result
                ):
                    web_fn = getattr(self._web_provider, method_name, None)
                    if callable(web_fn):
                        return web_fn(*args, **kwargs)
                return result
        web_fn = getattr(self._web_provider, method_name, None)
        if callable(web_fn):
            return web_fn(*args, **kwargs)
        return None

    def fetch_courses(self) -> list[CourseSummary]:
        res = self._call_with_fallback("fetch_courses")
        return list(res or ())

    def fetch_course_sections(self, course_id: int) -> list[CourseSection]:
        res = self._call_with_fallback("fetch_course_sections", course_id)
        return list(res or ())

    def fetch_course_grades(self, course_id: int) -> list[CourseGradeItem]:
        res = self._call_with_fallback("fetch_course_grades", course_id)
        return list(res or ())

    def fetch_updates_since(self, course_id: int, since: int) -> set[int]:
        res = self._call_with_fallback("fetch_updates_since", course_id, since)
        return set(res) if res is not None else set()

    def set_manual_completion(self, cmid: int, completed: bool) -> bool:
        return bool(self._call_with_fallback("set_manual_completion", cmid, completed))

    def download_file(
        self,
        url: str,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ) -> Optional[bytes]:
        if self._use_ws():
            return self._ws_provider.download_file(url, progress_callback=progress_callback)
        return self._web_provider.download_file(url, progress_callback=progress_callback)

    def download_file_to_path(
        self,
        url: str,
        dest_stream: Any,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ) -> bool:
        if self._use_ws():
            return bool(
                self._ws_provider.download_file_to_path(
                    url, dest_stream, progress_callback=progress_callback
                )
            )
        return bool(
            self._web_provider.download_file_to_path(
                url, dest_stream, progress_callback=progress_callback
            )
        )

    def resolve_module_external_url(self, module: CourseModuleItem) -> str:
        if self._use_ws():
            ws_fn = getattr(self._ws_provider, "resolve_module_external_url", None)
            if callable(ws_fn):
                return str(ws_fn(module) or "")
            return _safe_http_url(module.url) or _safe_http_url(module.web_url)
        return str(self._web_provider.resolve_module_external_url(module) or "")

    def resolve_module_attachments(
        self, module: CourseModuleItem
    ) -> tuple[CourseAttachment, ...]:
        if module.attachments:
            if self._use_ws():
                return module.attachments
            return tuple(
                replace(
                    att,
                    file_url=normalize_pluginfile_url(att.file_url) or att.file_url,
                )
                for att in module.attachments
            )
        if self._use_ws():
            ws_fn = getattr(self._ws_provider, "resolve_module_attachments", None)
            if callable(ws_fn):
                return tuple(ws_fn(module) or ())
            return ()
        return tuple(self._web_provider.resolve_module_attachments(module) or ())

    def fetch_user_groups(self, course_id: int) -> list[dict[str, Any]]:
        if self._use_ws():
            ws_fn = getattr(self._ws_provider, "fetch_user_groups", None)
            if callable(ws_fn):
                return list(ws_fn(course_id) or ())
        web_fn = getattr(self._web_provider, "fetch_user_groups", None)
        if callable(web_fn):
            return list(web_fn(course_id) or ())
        return []

    def fetch_section_html_enrichment(
        self, course_id: int, section: CourseSection
    ) -> CourseSection:
        web_fn = getattr(self._web_provider, "fetch_section_html_enrichment", None)
        if callable(web_fn):
            return web_fn(course_id, section)
        return section

    def fetch_course_module(
        self, cmid: int, *, existing: Optional[CourseModuleItem] = None
    ) -> Optional[CourseModuleItem]:
        web_fn = getattr(self._web_provider, "fetch_course_module", None)
        if callable(web_fn):
            return web_fn(cmid, existing=existing)
        return existing
