"""Offline HTML and RFC 5545 ICS page renderers for Demo Mode Moodle sessions."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import html
from typing import Any
from urllib.parse import parse_qs, urlsplit

from core.demo.files import (
    COURSES_ORIGIN,
    LECTURE_PDF_PATH,
    MARKDOWN_SUMMARY_PATH,
    SAMPLE_LAB_ZIP_PATH,
    SUBMITTED_REPORT_PDF_PATH,
    THNN_ORIGIN,
    THNN_READING_PDF_PATH,
)
from core.demo.moodle_fixtures import (
    assignments_by_course,
    course_contents,
    courses_catalog,
    grade_items_for_course,
    quiz_review_questions_spec,
    render_question_dom_html,
    thnn_catalog,
)


def _as_int(val: Any, default: int = 0) -> int:
    if val is None or isinstance(val, bool):
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def render_grade_report_html(course_id: int, *, site_origin: str) -> str:
    """Render Moodle 4.3/4.5 `/grade/report/user/index.php` HTML compatible with all scrapers."""
    origin = (site_origin or COURSES_ORIGIN).rstrip("/")
    items = grade_items_for_course(int(course_id or 101))
    rows_html: list[str] = []
    for item in items:
        iid = item["id"]
        is_course = item["itemtype"] == "course"
        tr_cls = "level1 baggt" if is_course else "item"
        th_cls = (
            "level1 d1 baggb column-itemname"
            if is_course
            else "level2 d2 item b1b column-itemname"
        )
        mod = item["itemmodule"]
        href = (
            f"{origin}/mod/attendance/view.php?id=106"
            if mod == "attendance"
            else (f"{origin}/mod/{mod}/view.php?id={iid}" if mod else "")
        )
        name_html = (
            f'<a class="gradeitemheader" href="{html.escape(href)}">{html.escape(item["itemname"])}</a>'
            if href
            else f'<span class="rowtitle">{html.escape(item["itemname"])}</span>'
        )
        div_cls = (
            "courseitem d-flex align-items-center"
            if is_course
            else "item d-flex align-items-center"
        )
        rows_html.append(
            f'<tr class="{tr_cls}">'
            f'<th class="{th_cls}" id="row_{iid}"><div class="{div_cls}">{name_html}</div></th>'
            f'<td class="column-weight">{html.escape(item["weightformatted"])}</td>'
            f'<td class="column-grade" headers="grade{iid}">{html.escape(item["gradeformatted"])}</td>'
            f'<td class="column-range">{html.escape(item["rangeformatted"])}</td>'
            f'<td class="column-percentage" headers="percentage{iid}">{html.escape(item["percentageformatted"])}</td>'
            f'<td class="column-feedback">{item["feedback"]}</td>'
            "</tr>"
        )
    return (
        "<!DOCTYPE html><html><head><meta charset='utf-8'><title>Grade report</title></head>"
        "<body><div id='region-main'>"
        f"<table class='generaltable user-grade'><tbody>{''.join(rows_html)}</tbody></table>"
        "</div></body></html>"
    )


def _render_overview_grade_report_html(origin: str, now: datetime) -> str:
    """Render Moodle `/grade/report/overview/index.php` (`table#overview-grade`)."""
    catalog = (
        thnn_catalog(origin, now)
        if origin == THNN_ORIGIN
        else courses_catalog(origin, now)
    )
    rows: list[str] = []
    for course in catalog:
        cid = int(course["id"])
        course_items = grade_items_for_course(cid)
        total_item = next(
            (it for it in course_items if it.get("itemtype") == "course"), None
        )
        grade_str = total_item["gradeformatted"] if total_item else "-"
        href = f"{origin}/course/user.php?mode=grade&amp;id={cid}&amp;user=990001"
        rows.append(
            "<tr>"
            f'<td class="cell c0"><a href="{href}">{html.escape(str(course["fullname"]))}</a></td>'
            f'<td class="cell c1">{html.escape(str(grade_str))}</td>'
            "</tr>"
        )
    rows.append('<tr class="emptyrow"><td colspan="2"></td></tr>')
    return (
        "<!DOCTYPE html><html><head><meta charset='utf-8'><title>Overview report</title></head>"
        "<body><div id='region-main'>"
        "<table id='overview-grade' class='generaltable'>"
        "<thead><tr><th>Course name</th><th>Grade</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody>"
        "</table></div></body></html>"
    )


def _render_course_view_html(course_id: int, origin: str, now: datetime) -> str:
    """Render Moodle 4.3/4.5 `/course/view.php` with `#region-main`, section summaries, and CM items."""
    is_thnn = origin == THNN_ORIGIN or course_id == 201
    if is_thnn:
        sections_data = [
            {
                "id": 2101,
                "section": 0,
                "name": "Course Announcements & Guidelines",
                "summary": "<p>Course guidelines, academic writing rubric, and instructor notices for IT English.</p>",
                "modules": [
                    {
                        "id": 2000,
                        "modname": "forum",
                        "name": "Thông báo học phần Tiếng Anh chuyên ngành CNTT",
                        "url": f"{origin}/mod/forum/view.php?id=2000",
                        "description": "<p>Weekly schedule and speaking session announcements.</p>",
                        "completion": 0,
                        "completiondata": {"state": 0},
                    },
                    {
                        "id": 2004,
                        "modname": "page",
                        "name": "Hướng dẫn viết bài luận kỹ thuật (Technical Writing)",
                        "url": f"{origin}/mod/page/view.php?id=2004",
                        "description": "<p>Structure and style checklist for cloud architecture essays.</p>",
                        "completion": 1,
                        "completiondata": {"state": 1},
                    },
                ],
            },
            {
                "id": 2102,
                "section": 1,
                "name": "Unit 3: Cloud Computing & Distributed Telemetry",
                "summary": "<p>Reading packet, comprehension quiz, and technical summary assignment.</p>",
                "modules": [
                    {
                        "id": 2003,
                        "modname": "resource",
                        "name": "Unit 3 Reading: Cloud Architecture (PDF)",
                        "url": f"{origin}/mod/resource/view.php?id=2003",
                        "description": "",
                        "completion": 1,
                        "completiondata": {"state": 1},
                    },
                    {
                        "id": 2002,
                        "modname": "quiz",
                        "name": "Vocabulary & Reading Quiz - Unit 3",
                        "url": f"{origin}/mod/quiz/view.php?id=2002",
                        "description": "<p>20-minute unit comprehension check.</p>",
                        "completion": 2,
                        "completiondata": {"state": 1},
                    },
                    {
                        "id": 2001,
                        "modname": "assign",
                        "name": "Bài viết luận: Technical Summary on Cloud Gateways",
                        "url": f"{origin}/mod/assign/view.php?id=2001",
                        "description": "<p>Write a 500-word technical summary in PDF format.</p>",
                        "completion": 2,
                        "completiondata": {"state": 0},
                    },
                ],
            },
        ]
    else:
        sections_data = course_contents(course_id, origin, now) or course_contents(
            101, origin, now
        )

    sec_blocks: list[str] = []
    for sec in sections_data:
        cm_items: list[str] = []
        for mod in sec.get("modules") or []:
            cmid = int(mod["id"])
            modname = str(mod["modname"])
            name = html.escape(str(mod["name"]))
            mod_url = html.escape(str(mod["url"]))
            desc_html = str(mod.get("description") or "")
            comp_mode = int(mod.get("completion") or 0)
            comp_state = int((mod.get("completiondata") or {}).get("state") or 0)

            comp_html = ""
            if comp_mode == 1:
                toggle_type = "manual:undo" if comp_state == 1 else "manual:mark-done"
                btn_cls = "btn btn-success" if comp_state == 1 else "btn btn-outline-secondary"
                comp_html = (
                    f'<button type="button" class="{btn_cls}" '
                    f'data-action="toggle-manual-completion" '
                    f'data-cmid="{cmid}" data-toggletype="{toggle_type}">'
                    f'{"Done" if comp_state == 1 else "Mark as done"}</button>'
                )
            elif comp_mode == 2:
                badge_cls = "badge badge-success" if comp_state == 1 else "badge badge-secondary"
                status_attr = "complete" if comp_state == 1 else "incomplete"
                comp_html = (
                    '<div data-region="completionrequirements">'
                    f'<span class="{badge_cls}" data-status="{status_attr}">'
                    f'{"Done" if comp_state == 1 else "To do"}</span></div>'
                )

            link_html = (
                ""
                if modname == "label"
                else (
                    f'<div class="activityname">'
                    f'<a class="aalink" href="{mod_url}">'
                    f'<span class="instancename">{name}</span></a></div>'
                )
            )
            alt_html = (
                f'<div class="activity-altcontent"><div class="no-overflow">{desc_html}</div></div>'
                if desc_html
                else ""
            )
            cm_items.append(
                f'<li data-for="cmitem" data-id="{cmid}" '
                f'class="activity activity-wrapper {modname} modtype_{modname}">'
                f"{link_html}{alt_html}{comp_html}</li>"
            )
        summary_html = str(sec.get("summary") or "")
        summary_block = (
            f'<div data-for="sectioninfo"><div class="summary"><div class="no-overflow">{summary_html}</div></div></div>'
            if summary_html
            else ""
        )
        sec_blocks.append(
            f'<li data-for="section" data-id="{int(sec["id"])}" class="section course-section main">'
            f'<h3>{html.escape(str(sec["name"]))}</h3>'
            f"{summary_block}"
            f'<ul data-for="cmlist">{"".join(cm_items)}</ul></li>'
        )
    return (
        "<!DOCTYPE html><html><head><meta charset='utf-8'></head><body>"
        '<script>M.cfg = {"sesskey":"demoSessKey2026"};</script>'
        f"<div id='region-main'><ul class='topics'>{''.join(sec_blocks)}</ul></div>"
        "</body></html>"
    )


def _render_assign_index_html(course_id: int, origin: str, now: datetime) -> str:
    """Render Moodle `/mod/assign/index.php?id=<cid>` 5-column assignment overview table."""
    is_thnn = origin == THNN_ORIGIN or course_id == 201
    rows: list[str] = []
    if is_thnn:
        due_str = (now + timedelta(hours=76)).strftime("%A, %d %B %Y, %I:%M %p")
        rows.append(
            "<tr>"
            "<td>Unit 3: Cloud Computing &amp; Distributed Telemetry</td>"
            f'<td><a href="{origin}/mod/assign/view.php?id=2001">'
            "Bài viết luận: Technical Summary on Cloud Gateways</a></td>"
            f"<td>{html.escape(due_str)}</td>"
            "<td>No submission</td>"
            "<td>-</td>"
            "</tr>"
        )
    else:
        assigns = assignments_by_course(now).get(course_id, [])
        for item in assigns:
            cmid = int(item["cmid"])
            due_str = datetime.fromtimestamp(int(item["duedate"])).strftime(
                "%d/%m/%Y %H:%M"
            )
            status_str = (
                "Đã nộp để chấm điểm" if cmid == 104 else "Không có bài nộp"
            )
            rows.append(
                "<tr>"
                "<td>Chương 1–2</td>"
                f'<td><a href="{origin}/mod/assign/view.php?id={cmid}">'
                f'{html.escape(str(item["name"]))}</a></td>'
                f"<td>{html.escape(due_str)}</td>"
                f"<td>{status_str}</td>"
                "<td>-</td>"
                "</tr>"
            )
    return (
        "<!DOCTYPE html><html><head><meta charset='utf-8'></head><body>"
        "<div id='region-main'><table class='generaltable'>"
        "<thead><tr><th>Section</th><th>Assignments</th><th>Due date</th><th>Submission</th><th>Grade</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table></div></body></html>"
    )


def _render_assign_view_html(cmid: int, origin: str, now: datetime) -> str:
    """Render realistic Moodle 4.3/4.5 `/mod/assign/view.php?id=<cmid>` HTML.

    Faithfully omits `td.submissionstatusnew` on unsubmitted assignments (matching
    real Moodle `mod/assign/renderer.php:704-715`) and includes primary
    `.submissionstatustable` + `.summary_assignsubmission_file_9504` on `cmid=104`.
    """
    is_thnn = origin == THNN_ORIGIN or cmid == 2001
    all_assigns = [
        item for items in assignments_by_course(now).values() for item in items
    ]
    matched = next((a for a in all_assigns if int(a["cmid"]) == cmid), None)

    if is_thnn:
        title = "Bài viết luận: Technical Summary on Cloud Gateways"
        intro = (
            "<p>Write a 500-word technical summary comparing edge gateways and "
            "cloud load balancers for resilient telemetry ingestion. Submit as PDF.</p>"
        )
        open_str = (now - timedelta(days=5)).strftime("%A, %d %B %Y, %I:%M %p")
        due_str = (now + timedelta(hours=76)).strftime("%A, %d %B %Y, %I:%M %p")
        course_title = thnn_catalog(origin, now)[0]["fullname"]
    elif matched is not None:
        title = str(matched["name"])
        intro = str(matched["intro"])
        open_str = datetime.fromtimestamp(int(matched["allowsubmissionsfromdate"])).strftime(
            "%d/%m/%Y %H:%M"
        )
        due_str = datetime.fromtimestamp(int(matched["duedate"])).strftime(
            "%d/%m/%Y %H:%M"
        )
        cid = int(matched["course"])
        course_obj = next(
            (c for c in courses_catalog(origin, now) if int(c["id"]) == cid), None
        )
        course_title = str(course_obj["fullname"]) if course_obj else "UTH Demo Course"
    else:
        title = f"Demo Assignment #{cmid}"
        intro = "<p>Bài tập mẫu ngoại tuyến trong chế độ Demo.</p>"
        open_str = (now - timedelta(days=5)).strftime("%d/%m/%Y %H:%M")
        due_str = (now + timedelta(days=2)).strftime("%d/%m/%Y %H:%M")
        course_title = "UTH Demo Course"

    if cmid == 104 and not is_thnn:
        mod_str = (now - timedelta(hours=5)).strftime("%d/%m/%Y %H:%M")
        report_href = f"{origin}{SUBMITTED_REPORT_PDF_PATH.removeprefix('/webservice')}"
        status_rows = (
            "<tr><th>Trạng thái bài nộp</th>"
            '<td class="submissionstatussubmitted cell c1 lastcol">Đã nộp để chấm điểm</td></tr>'
            "<tr><th>Trạng thái chấm điểm</th>"
            '<td class="submissionnotgraded cell c1 lastcol">Chưa chấm điểm</td></tr>'
            "<tr><th>Thời gian còn lại</th>"
            '<td class="cell c1 lastcol"><div class="timeremaining">Đã nộp sớm 1 ngày</div></td></tr>'
            f"<tr><th>Chỉnh sửa lần cuối</th><td class=\"cell c1 lastcol\">{html.escape(mod_str)}</td></tr>"
            "<tr><th>Tệp tin đã nộp</th><td class=\"cell c1 lastcol\">"
            '<div class="summary_assignsubmission_file_9504">'
            f'<div class="fileuploadsubmission"><a href="{html.escape(report_href)}">Bao_cao_nhom_01.pdf</a></div>'
            f'<div class="fileuploadsubmissiontime">{html.escape(mod_str)}</div>'
            "</div></td></tr>"
        )
        action_forms = (
            f'<form method="get" action="{origin}/mod/assign/view.php">'
            f'<input type="hidden" name="id" value="{cmid}">'
            '<input type="hidden" name="action" value="editsubmission">'
            '<button type="submit" class="btn btn-primary">Sửa bài nộp</button></form>'
            f'<form method="get" action="{origin}/mod/assign/view.php">'
            f'<input type="hidden" name="id" value="{cmid}">'
            '<input type="hidden" name="action" value="removesubmissionconfirm">'
            '<button type="submit" class="btn btn-secondary">Xóa bài nộp</button></form>'
        )
    else:
        if is_thnn:
            status_rows = (
                "<tr><th>Submission status</th>"
                '<td class="cell c1 lastcol">No submissions have been made yet</td></tr>'
                "<tr><th>Grading status</th>"
                '<td class="submissionnotgraded cell c1 lastcol">Not graded</td></tr>'
                "<tr><th>Time remaining</th>"
                '<td class="cell c1 lastcol"><div class="timeremaining">3 days 4 hours remaining</div></td></tr>'
            )
            btn_label = "Add submission"
        else:
            status_rows = (
                "<tr><th>Trạng thái bài nộp</th>"
                '<td class="cell c1 lastcol">Không có bài nộp</td></tr>'
                "<tr><th>Trạng thái chấm điểm</th>"
                '<td class="submissionnotgraded cell c1 lastcol">Chưa chấm điểm</td></tr>'
                "<tr><th>Thời gian còn lại</th>"
                '<td class="cell c1 lastcol"><div class="timeremaining">Còn 2 ngày</div></td></tr>'
            )
            btn_label = "Thêm bài nộp"
        action_forms = (
            f'<form method="get" action="{origin}/mod/assign/view.php">'
            f'<input type="hidden" name="id" value="{cmid}">'
            '<input type="hidden" name="action" value="editsubmission">'
            f'<button type="submit" class="btn btn-primary">{btn_label}</button></form>'
        )

    opened_lbl = "Opened:" if is_thnn else "Đã mở:"
    due_lbl = "Due:" if is_thnn else "Đến hạn:"
    return (
        "<!DOCTYPE html><html><head><meta charset='utf-8'></head><body>"
        '<script>M.cfg = {"sesskey":"demoSessKey2026"};</script>'
        f"<header id='page-header'><h1>{html.escape(course_title)}</h1></header>"
        "<div id='region-main'>"
        f"<h2>{html.escape(title)}</h2>"
        '<div class="activity-dates">'
        f"<div><strong>{opened_lbl}</strong> {html.escape(open_str)}</div>"
        f"<div><strong>{due_lbl}</strong> {html.escape(due_str)}</div>"
        "</div>"
        f'<div id="intro" class="box generalbox">{intro}</div>'
        '<div class="submissionstatustable">'
        f'<table class="generaltable"><tbody>{status_rows}</tbody></table>'
        f"{action_forms}"
        "</div></div></body></html>"
    )


def _render_quiz_index_html(course_id: int, origin: str, now: datetime) -> str:
    """Render Moodle 4.3 `/mod/quiz/index.php?id=<cid>` with relative `view.php?id=...` hrefs."""
    rows = ""
    if course_id == 101 and origin != THNN_ORIGIN:
        close_str = (now + timedelta(hours=96)).strftime("%d/%m/%Y %H:%M")
        rows = (
            "<tr>"
            "<td>Chương 1–2</td>"
            '<td><a href="view.php?id=105">Kiểm tra trắc nghiệm Chương 1–2: Lập trình Socket</a></td>'
            f"<td>{html.escape(close_str)}</td>"
            "<td>7.50 / 10.00</td>"
            "</tr>"
        )
    return (
        "<!DOCTYPE html><html><head><meta charset='utf-8'></head><body>"
        "<div id='region-main'><table class='generaltable'>"
        "<thead><tr><th>Chủ đề</th><th>Tên</th><th>Bài trắc nghiệm đóng</th><th>Điểm</th></tr></thead>"
        f"<tbody>{rows}</tbody></table></div></body></html>"
    )


def _render_quiz_view_html(cmid: int, origin: str, now: datetime) -> str:
    """Render Moodle 4.5 `list_of_attempts` cards (THNN) or Moodle 4.3 POST-form table (Courses)."""
    is_m45 = origin == THNN_ORIGIN or cmid == 2002
    if is_m45:
        start2 = (now - timedelta(hours=12, minutes=14)).strftime("%A, %d %B %Y, %I:%M %p")
        end2 = (now - timedelta(hours=12)).strftime("%A, %d %B %Y, %I:%M %p")
        start1 = (now - timedelta(days=1, minutes=17)).strftime("%A, %d %B %Y, %I:%M %p")
        end1 = (now - timedelta(days=1)).strftime("%A, %d %B %Y, %I:%M %p")
        return (
            "<!DOCTYPE html><html><head><meta charset='utf-8'></head><body>"
            "<div id='region-main'>"
            "<h2>Vocabulary &amp; Reading Quiz - Unit 3</h2>"
            '<div id="intro"><p>Cloud architecture vocabulary and reading comprehension quiz.</p></div>'
            '<div class="quizinfo">'
            "<p>Attempts allowed: 2</p>"
            "<p>Time limit: 20 mins</p>"
            "<p>Grading method: Highest grade</p>"
            "</div>"
            '<div class="card mb-3">'
            '<div class="card-header"><h4 class="card-title">Attempt 2</h4></div>'
            '<div class="card-body">'
            '<table class="generaltable generalbox quizreviewsummary"><tbody>'
            "<tr><th>Status</th><td>Finished</td></tr>"
            f"<tr><th>Started</th><td>{html.escape(start2)}</td></tr>"
            f"<tr><th>Completed</th><td>{html.escape(end2)}</td></tr>"
            "<tr><th>Duration</th><td>14 mins 20 secs</td></tr>"
            "<tr><th>Grade</th><td>8.00 out of 10.00 (80%)</td></tr>"
            "</tbody></table>"
            f'<a class="btn btn-secondary" href="{origin}/mod/quiz/review.php?attempt=2702&amp;cmid=2002">Review</a>'
            "</div></div>"
            '<div class="card mb-3">'
            '<div class="card-header"><h4 class="card-title">Attempt 1</h4></div>'
            '<div class="card-body">'
            '<table class="generaltable generalbox quizreviewsummary"><tbody>'
            "<tr><th>Status</th><td>Finished</td></tr>"
            f"<tr><th>Started</th><td>{html.escape(start1)}</td></tr>"
            f"<tr><th>Completed</th><td>{html.escape(end1)}</td></tr>"
            "<tr><th>Duration</th><td>17 mins 10 secs</td></tr>"
            "<tr><th>Grade</th><td>7.00 out of 10.00 (70%)</td></tr>"
            "</tbody></table>"
            f'<a class="btn btn-secondary" href="{origin}/mod/quiz/review.php?attempt=2701&amp;cmid=2002">Review</a>'
            "</div></div>"
            "</div></body></html>"
        )

    sub_str = (now - timedelta(hours=18)).strftime("%H:%M %d/%m/%Y")
    return (
        "<!DOCTYPE html><html><head><meta charset='utf-8'></head><body>"
        "<div id='region-main'>"
        "<h2>Kiểm tra trắc nghiệm Chương 1–2: Lập trình Socket</h2>"
        '<div id="intro"><p>Bài kiểm tra 30 phút ôn tập kiến trúc TCP/UDP, vòng đời Socket và Message Framing.</p></div>'
        '<div class="quizinfo">'
        "<p>Số lần làm bài: 2</p>"
        "<p>Thời gian làm bài: 30 phút</p>"
        "<p>Cách tính điểm: Lần cao nhất</p>"
        "</div>"
        '<table class="generaltable quizattemptsummary">'
        "<thead><tr><th>Làm lại</th><th>Trạng thái</th><th>Điểm / 10.00</th><th>Xem lại</th></tr></thead>"
        "<tbody><tr>"
        "<td>1</td>"
        f'<td>Đã xong<span class="statedetails">Đã nộp {html.escape(sub_str)}</span></td>'
        "<td>7.50</td>"
        '<td><div class="singlebutton">'
        f'<form method="post" action="{origin}/mod/quiz/review.php">'
        '<input type="hidden" name="attempt" value="701">'
        f'<input type="hidden" name="cmid" value="{cmid}">'
        '<input type="hidden" name="sesskey" value="demoSessKey2026">'
        '<button type="submit" class="btn btn-secondary">Xem lại</button>'
        "</form></div></td>"
        "</tr></tbody></table>"
        "</div></body></html>"
    )


def render_thnn_calendar_ics(now: datetime | None = None) -> str:
    """Render valid RFC 5545 ICS calendar export for THNN activities."""
    ref_now = now or datetime.now()
    base_utc = ref_now.astimezone(timezone.utc)
    due_assign = (base_utc + timedelta(hours=76)).strftime("%Y%m%dT%H%M%SZ")
    due_quiz = (base_utc + timedelta(hours=120)).strftime("%Y%m%dT%H%M%SZ")
    return (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//UTH THNN Demo Sandbox//VN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:801@thnn.ut.edu.vn\r\n"
        "SUMMARY:Bài viết luận: Technical Summary on Cloud Gateways tới hạn\r\n"
        f"DTEND:{due_assign}\r\n"
        "CATEGORIES:[THNN] Tiếng Anh chuyên ngành CNTT\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:802@thnn.ut.edu.vn\r\n"
        "SUMMARY:Vocabulary & Reading Quiz - Unit 3 closes\r\n"
        f"DTEND:{due_quiz}\r\n"
        "CATEGORIES:[THNN] Tiếng Anh chuyên ngành CNTT\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR"
    )


def _render_attendance_page_html(now: datetime) -> str:
    statuses = (
        ("Có mặt (P)", "2 / 2", "Đúng giờ - Phòng B.304"),
        ("Có mặt (P)", "2 / 2", "Thực hành Lab Mạng A.202"),
        ("Có mặt (P)", "2 / 2", "Đúng giờ - Phòng B.304"),
        ("Đến trễ (L)", "1 / 2", "Báo trước lý do kẹt xe tuyến Quốc lộ 1A"),
        ("Có mặt (P)", "2 / 2", "Thực hành Lab Mạng A.202"),
        ("Có mặt (P)", "2 / 2", "Thảo luận thiết kế giao thức nhóm"),
    )
    rows = "".join(
        "<tr>"
        f"<td>{(now - timedelta(days=(6 - idx) * 4)).strftime('%d/%m/%Y 07:00')}</td>"
        f"<td>Buổi học tuần {idx + 1}</td>"
        f"<td>{st_label}</td><td>{pts}</td><td>{remark}</td></tr>"
        for idx, (st_label, pts, remark) in enumerate(statuses)
    )
    return (
        "<!DOCTYPE html><html><head><meta charset='utf-8'></head><body>"
        "<div class='page-header-headings'><h1>Điểm danh chuyên cần Lập trình mạng</h1></div>"
        "<table class='attlist'>"
        "<tr><th>Số buổi đã điểm danh</th><td>6</td></tr>"
        "<tr><th>Điểm trên số buổi</th><td>11 / 12</td></tr>"
        "<tr><th>Tỷ lệ chuyên cần (%)</th><td>91.7%</td></tr>"
        "</table>"
        f"<table class='generaltable attwidth'><tbody>{rows}</tbody></table>"
        "</body></html>"
    )


def render_session_html(
    url: str,
    *,
    now: datetime | None = None,
) -> tuple[str, str, bool]:
    """Render offline Moodle session HTML/ICS for `MoodleClient.open_session_url`."""
    ref_now = now or datetime.now()
    raw = str(url or "").strip()
    if not raw:
        return (f"{COURSES_ORIGIN}/", "<html><body></body></html>", False)

    parsed = urlsplit(raw)
    if parsed.scheme and parsed.netloc:
        origin = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
        if origin not in {COURSES_ORIGIN, THNN_ORIGIN}:
            return (raw, "", True)
        final_url = raw
    else:
        origin = COURSES_ORIGIN
        final_url = f"{origin}/{raw.lstrip('/')}"
        parsed = urlsplit(final_url)

    path = parsed.path or "/"
    qs = parse_qs(parsed.query)

    if path == "/calendar/export.php":
        return (final_url, render_thnn_calendar_ics(ref_now), False)

    if path == "/calendar/view.php":
        return (
            final_url,
            (
                "<!DOCTYPE html><html><head><meta charset='utf-8'></head><body>"
                f"<a data-action='view-event' data-event-id='801' href='{origin}/mod/assign/view.php?id=2001'>"
                "Bài viết luận: Technical Summary on Cloud Gateways</a>"
                f"<a data-action='view-event' data-event-id='802' href='{origin}/mod/quiz/view.php?id=2002'>"
                "Vocabulary &amp; Reading Quiz - Unit 3</a></body></html>"
            ),
            False,
        )

    if path == "/course/view.php":
        cid = _as_int((qs.get("id") or ["201" if origin == THNN_ORIGIN else "101"])[0], 101)
        return (final_url, _render_course_view_html(cid, origin, ref_now), False)

    if path == "/grade/report/overview/index.php":
        return (final_url, _render_overview_grade_report_html(origin, ref_now), False)

    if path == "/grade/report/user/index.php":
        cid = _as_int((qs.get("id") or ["101"])[0], 101)
        return (final_url, render_grade_report_html(cid, site_origin=origin), False)

    if path == "/mod/assign/index.php":
        cid = _as_int((qs.get("id") or ["201" if origin == THNN_ORIGIN else "101"])[0], 101)
        return (final_url, _render_assign_index_html(cid, origin, ref_now), False)

    if path == "/mod/assign/view.php":
        cmid = _as_int((qs.get("id") or ["2001" if origin == THNN_ORIGIN else "101"])[0], 101)
        return (final_url, _render_assign_view_html(cmid, origin, ref_now), False)

    if "/mod/attendance/" in path:
        return (final_url, _render_attendance_page_html(ref_now), False)

    if path == "/mod/quiz/index.php":
        cid = _as_int((qs.get("id") or ["101"])[0], 101)
        return (final_url, _render_quiz_index_html(cid, origin, ref_now), False)

    if path == "/mod/quiz/review.php":
        finished_str = (ref_now - timedelta(hours=18)).strftime("%H:%M %d/%m/%Y")
        q_blocks = "".join(render_question_dom_html(q) for q in quiz_review_questions_spec())
        return (
            final_url,
            (
                "<!DOCTYPE html><html><head><meta charset='utf-8'></head><body>"
                "<table class='quizreviewsummary'>"
                f"<tr><th>Kết thúc vào</th><td>{finished_str}</td></tr>"
                "<tr><th>Thời gian thực hiện</th><td>18 phút 40 giây</td></tr>"
                "<tr><th>Điểm</th><td>7.50 trên 10.00 (75%)</td></tr>"
                f"</table>{q_blocks}</body></html>"
            ),
            False,
        )

    if path == "/mod/quiz/view.php":
        cmid = _as_int((qs.get("id") or ["2002" if origin == THNN_ORIGIN else "105"])[0], 105)
        return (final_url, _render_quiz_view_html(cmid, origin, ref_now), False)

    if path == "/mod/resource/view.php":
        cmid = _as_int((qs.get("id") or ["2003"])[0], 2003)
        resource_map = {
            114: (
                f"{COURSES_ORIGIN}{LECTURE_PDF_PATH.removeprefix('/webservice')}",
                "Bai_giang_Chuong_01_Socket_TCP_UDP.pdf",
            ),
            115: (
                f"{COURSES_ORIGIN}{SAMPLE_LAB_ZIP_PATH.removeprefix('/webservice')}",
                "Lab02_TCP_MultiClient_Sample.zip",
            ),
            122: (
                f"{COURSES_ORIGIN}{MARKDOWN_SUMMARY_PATH.removeprefix('/webservice')}",
                "Tom_tat_on_tap_CSDL_phan_tan.md",
            ),
            2003: (
                f"{THNN_ORIGIN}{THNN_READING_PDF_PATH}",
                "IT_English_Unit_03_Cloud_Architecture.pdf",
            ),
        }
        default_res = resource_map[2003] if (origin == THNN_ORIGIN or cmid >= 2000) else resource_map[114]
        file_href, label = resource_map.get(cmid, default_res)
        return (
            final_url,
            (
                "<!DOCTYPE html><html><head><meta charset='utf-8'></head><body>"
                "<div id='region-main'><div class='resourceworkaround'>"
                f"Nhấn vào liên kết <a href='{file_href}'>{label}</a> để mở tài liệu."
                "</div></div></body></html>"
            ),
            False,
        )

    if path == "/mod/forum/view.php":
        return (
            final_url,
            (
                "<!DOCTYPE html><html><head><meta charset='utf-8'></head><body>"
                "<table class='discussion-list'><tbody><tr>"
                f"<th class='topic'><a href='{origin}/mod/forum/discuss.php?d=3901'>"
                "Hướng dẫn học tập và lịch kiểm tra giữa kỳ</a></th>"
                "<td class='author'>ThS. Đặng Minh Châu</td><td class='replies'>2</td>"
                "</tr></tbody></table></body></html>"
            ),
            False,
        )

    if path == "/mod/page/view.php":
        return (
            final_url,
            (
                "<!DOCTYPE html><html><head><meta charset='utf-8'></head><body>"
                "<div id='region-main'><div class='box generalbox'><div class='no-overflow'>"
                "<h2>Technical Writing Structure for IT Students</h2>"
                "<p>Bài viết tóm tắt kỹ thuật cần nêu rõ bài toán, kiến trúc đề xuất và các chỉ số độ trễ / khả năng chịu lỗi.</p>"
                "<ul><li>Mở bài: giới thiệu ngữ cảnh hệ thống giao thông thông minh.</li>"
                "<li>Thân bài: phân tích kiến trúc Edge Gateway &amp; Cloud Cluster.</li>"
                "<li>Kết luận: tóm tắt ưu nhược điểm trong 2 câu ngắn gọn.</li></ul>"
                "</div></div></div></body></html>"
            ),
            False,
        )

    return (
        final_url,
        (
            "<!DOCTYPE html><html><head><meta charset='utf-8'></head><body>"
            '<script>M.cfg = {"sesskey":"demoSessKey2026"};</script>'
            "<div id='region-main'><h1>UTH Demo Sandbox</h1>"
            "<p>Phiên xem thử ngoại tuyến dành cho kiểm duyệt ứng dụng.</p></div></body></html>"
        ),
        False,
    )
