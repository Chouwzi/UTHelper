"""Tests for unified 4.3/4.5 gradebook parsers, dual-site GradeMonitor migration, and Portal JWT redaction."""

from __future__ import annotations

from datetime import date, datetime
import json
from types import SimpleNamespace
from typing import Any

from core.course_grade_scraper import (
    OverviewCourseGrade,
    parse_course_grade_report,
    parse_overview_grade_report,
)
from core.course_grades_service import fetch_current_courses_with_grades
from core.courses.models import CourseGradeItem
from core.courses.providers import ThnnCourseProvider
from core.data_orchestrator import DataOrchestrator
from core.grade_monitor import GradeMonitor
from core.moodle.capability_gate import WsCapabilityGate
from core.moodle.web_course_provider import MoodleWebCourseProvider
from core.today_schedule import (
    ClassSession,
    parse_portal_week,
    sanitize_portal_link,
)
from gui.components.courses.grade_rows import analyze_grade_item


def test_user_grade_parser_handles_45_grade_analysis_th_baggb_and_datesubmitted():
    """Strips Moodle 4.5 'Grade analysis'/'Phân tích điểm' action menus, classifies
    div.courseitem/categoryitem/item + th.baggb/baggt, skips thead & th.category rows
    without th[id^='row_'], treats datesubmitted/gradingerror as ungraded, normalizes ',' -> '.'.
    """
    html_45 = """
    <div id="region-main">
      <table class="user-grade generaltable">
        <thead>
          <tr>
            <th class="column-itemname">Grade item</th>
            <th class="column-weight">Weight</th>
            <th class="column-grade">Grade</th>
            <th class="column-range">Range</th>
            <th class="column-percentage">Percentage</th>
            <th class="column-feedback">Feedback</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <th class="category column-itemname" colspan="6">General English 4</th>
          </tr>
          <tr>
            <th id="row_101_42" class="column-itemname level2 item">
              <div class="item">
                <span class="d-block text-uppercase small">Quiz</span>
                <a class="gradeitemheader" href="https://thnn.ut.edu.vn/mod/quiz/view.php?id=55">Midterm Exam</a>
              </div>
            </th>
            <td class="column-weight">30,00 %</td>
            <td class="column-grade">
              6,50
              <div class="action-menu"><a href="#">Grade analysis</a></div>
              <div class="moodle-actionmenu"><span class="gradestatus">Phân tích điểm</span></div>
              <span class="accesshide">Extra screen reader text</span>
            </td>
            <td class="column-range">0–10</td>
            <td class="column-percentage">65,00 %</td>
            <td class="column-feedback">Good work</td>
          </tr>
          <tr>
            <th id="row_102_42" class="column-itemname level2 item">
              <div class="item">
                <span class="dimmed_text">Assignment</span>
                <a class="gradeitemheader" href="https://thnn.ut.edu.vn/mod/assign/view.php?id=56">Hidden Essay</a>
              </div>
            </th>
            <td class="column-weight">20 %</td>
            <td class="column-grade datesubmitted">03/12/2026 14:30</td>
            <td class="column-range">0–10</td>
            <td class="column-percentage">-</td>
            <td class="column-feedback"></td>
          </tr>
          <tr>
            <th id="row_103_42" class="column-itemname level2 item">
              <div class="item">
                <span class="rowtitle">Broken Item</span>
              </div>
            </th>
            <td class="column-weight">10 %</td>
            <td class="column-grade gradingerror">Error 500</td>
            <td class="column-range">0–10</td>
            <td class="column-percentage">-</td>
            <td class="column-feedback"></td>
          </tr>
          <tr>
            <th id="row_104_42" class="column-itemname level2 baggb">
              <div class="categoryitem">
                <span class="rowtitle">Quá trình</span>
              </div>
            </th>
            <td class="column-weight">50 %</td>
            <td class="column-grade">7,50</td>
            <td class="column-range">0–10</td>
            <td class="column-percentage">75,00 %</td>
            <td class="column-feedback"></td>
          </tr>
          <tr>
            <th id="row_105_42" class="column-itemname level1 baggb">
              <div class="courseitem">
                <span class="rowtitle">Tổng khóa học</span>
              </div>
            </th>
            <td class="column-weight">-</td>
            <td class="column-grade">8,25 <span class="action-menu">Grade analysis</span></td>
            <td class="column-range">0–10</td>
            <td class="column-percentage">82,50 %</td>
            <td class="column-feedback"></td>
          </tr>
          <tr>
            <th id="row_106_42" class="column-itemname level1 baggt">
              <span class="rowtitle">Fallback Total</span>
            </th>
            <td class="column-weight">-</td>
            <td class="column-grade">8.00</td>
            <td class="column-range">0–10</td>
            <td class="column-percentage">80.00 %</td>
            <td class="column-feedback"></td>
          </tr>
        </tbody>
      </table>
    </div>
    """

    report = parse_course_grade_report(html_45, course_id=4377)
    # thead and th.category rows MUST be excluded
    names = [r.name for r in report.rows]
    assert "Grade item" not in names
    assert "General English 4" not in names
    assert len(report.rows) == 6

    graded_row = report.rows[0]
    assert graded_row.item_id == 101
    assert graded_row.name == "Midterm Exam"
    assert "Quiz" not in graded_row.name
    assert "Grade analysis" not in graded_row.grade
    assert "Phân tích điểm" not in graded_row.grade
    assert graded_row.grade == "6.50"
    assert graded_row.grade_value == 6.5
    assert graded_row.percentage == "65.00 %"
    assert graded_row.weight == "30.00 %"
    assert graded_row.is_course_total is False
    assert graded_row.is_category is False

    hidden_date_row = report.rows[1]
    assert hidden_date_row.name == "Hidden Essay"
    assert hidden_date_row.grade == ""
    assert hidden_date_row.grade_value is None

    error_row = report.rows[2]
    assert error_row.name == "Broken Item"
    assert error_row.grade == ""
    assert error_row.grade_value is None

    cat_row = report.rows[3]
    assert cat_row.is_category is True
    assert cat_row.is_course_total is False
    assert cat_row.item_module == "category"

    total_row = report.rows[4]
    assert total_row.name == "Tổng khóa học"
    assert total_row.is_course_total is True
    assert total_row.item_module == "course"
    assert total_row.grade_value == 8.25

    fallback_total_row = report.rows[5]
    assert fallback_total_row.is_course_total is True
    assert fallback_total_row.item_module == "course"

    # grade_rows recognizes 'tổng khóa học'
    analyzed = analyze_grade_item(
        CourseGradeItem(id=105, item_name="Tổng khóa học", item_module="mod", grade_formatted="8.25")
    )
    assert analyzed.is_course_total is True

    # Both MoodleWebCourseProvider and ThnnCourseProvider delegate to the unified parser
    fake_client = SimpleNamespace(
        moodle_site_origin="https://thnn.ut.edu.vn",
        open_session_url=lambda u: (u, html_45, False),
    )
    web_items = MoodleWebCourseProvider(fake_client, "thnn").fetch_course_grades(4377)
    thnn_items = ThnnCourseProvider(client=fake_client).fetch_course_grades(4377)
    assert len(web_items) == 6
    assert len(thnn_items) == 6
    assert web_items[0].grade_formatted == "6.50"
    assert web_items[4].item_module == "course"
    assert thnn_items[0].grade_formatted == "6.50"
    assert thnn_items[4].item_module == "course"


def test_overview_grade_parser_and_dual_site_grade_monitor_migration_emits_zero_false_alerts(tmp_path):
    """Matches /course/user.php?mode=grade&id=30418 and /grade/report/user/index.php?id=4377,
    skips tr.emptyrow and non-overview tables; migrates bare numeric keys to 'courses:<cid>'
    with 0 false alerts; polls both courses & thnn respecting QuizSessionLease & InteractiveWebSessionLease.
    """
    courses_overview_html = """
    <div id="region-main">
      <table id="overview-grade" class="generaltable">
        <tbody>
          <tr class="r0">
            <td class="cell c0"><a href="https://courses.ut.edu.vn/course/user.php?mode=grade&amp;id=30418&amp;user=99">Lập trình mạng</a></td>
            <td class="cell c1">8,50</td>
          </tr>
          <tr class="emptyrow"><td colspan="2"></td></tr>
        </tbody>
      </table>
      <table id="teacher-grade" class="generaltable">
        <tbody>
          <tr>
            <td class="cell c0"><a href="https://courses.ut.edu.vn/course/user.php?mode=grade&amp;id=99999&amp;user=99">Teacher Only</a></td>
            <td class="cell c1">10.0</td>
          </tr>
        </tbody>
      </table>
    </div>
    """
    thnn_overview_html = """
    <div id="region-main">
      <table id="overview-grade" class="generaltable">
        <tbody>
          <tr class="r0">
            <td class="cell c0"><a href="https://thnn.ut.edu.vn/grade/report/user/index.php?id=4377">General English 4</a></td>
            <td class="cell c1">9.00</td>
          </tr>
          <tr class="emptyrow"><td colspan="2"></td></tr>
          <tr class="emptyrow"><td colspan="2"></td></tr>
        </tbody>
      </table>
    </div>
    """
    thnn_overview_updated_html = thnn_overview_html.replace("9.00", "9.50")

    user_detail_html_30418 = """
    <table class="user-grade"><tbody>
      <tr>
        <th id="row_1_99" class="column-itemname level1 baggb"><div class="courseitem"><span class="rowtitle">Course total</span></div></th>
        <td class="column-grade">8.50</td>
      </tr>
    </tbody></table>
    """
    user_detail_html_4377_v1 = """
    <table class="user-grade"><tbody>
      <tr>
        <th id="row_2_99" class="column-itemname"><div class="item"><span class="rowtitle">Speaking Test</span></div></th>
        <td class="column-grade">9.00</td>
      </tr>
    </tbody></table>
    """
    user_detail_html_4377_v2 = user_detail_html_4377_v1.replace("9.00", "9.50")

    parsed_courses = parse_overview_grade_report(courses_overview_html)
    assert len(parsed_courses) == 1
    assert isinstance(parsed_courses[0], OverviewCourseGrade)
    assert parsed_courses[0].course_id == 30418
    assert parsed_courses[0].course_name == "Lập trình mạng"
    assert parsed_courses[0].grade == "8.50"
    assert parsed_courses[0].grade_value == 8.5

    parsed_thnn = parse_overview_grade_report(thnn_overview_html)
    assert len(parsed_thnn) == 1
    assert parsed_thnn[0].course_id == 4377
    assert parsed_thnn[0].grade == "9.00"

    # Seed legacy numeric snapshot on disk
    snap_path = tmp_path / "grade_snapshot_legacy.json"
    snap_path.write_text(
        json.dumps({"30418": {"Course total": "8.5"}}),
        encoding="utf-8",
    )

    monitor = GradeMonitor(snapshot_path=str(snap_path))
    assert "courses:30418" in monitor._snapshot
    assert "30418" not in monitor._snapshot

    class _FakeGradeClient:
        def __init__(
            self,
            origin: str,
            overview_html: str,
            detail_html: str,
            *,
            quiz_leased: bool = False,
            web_leased: bool = False,
            ws_disabled: bool = True,
        ) -> None:
            self.moodle_site_origin = origin
            self.overview_html = overview_html
            self.detail_html = detail_html
            self.quiz_leased = quiz_leased
            self.has_interactive_web_lease = web_leased
            self.ws_gate = WsCapabilityGate()
            if ws_disabled:
                self.ws_gate.record_ws_disabled(origin, "enablewsdescription")
            self.opened_urls: list[str] = []

        def can_access_web_session(self) -> bool:
            return True

        def _is_active_quiz_session_leased(self, username=None) -> bool:
            return self.quiz_leased

        def open_session_url(self, url: str):
            self.opened_urls.append(url)
            if "grade/report/overview" in url:
                return url, self.overview_html, False
            return url, self.detail_html, False

    courses_client = _FakeGradeClient(
        "https://courses.ut.edu.vn", courses_overview_html, user_detail_html_30418
    )
    thnn_client = _FakeGradeClient(
        "https://thnn.ut.edu.vn", thnn_overview_html, user_detail_html_4377_v1
    )

    orch = DataOrchestrator.__new__(DataOrchestrator)
    orch._sync_account_scope = lambda: None
    orch._get_userid = lambda: None
    orch.client = courses_client
    orch.thnn_client = thnn_client
    orch.moodle_service = SimpleNamespace()
    orch.grade_monitor = monitor

    # Reload after legacy migration + initial THNN baseline MUST emit 0 false alerts
    changes_after_migration = orch.check_grade_changes()
    assert changes_after_migration == []
    assert "courses:30418" in monitor._snapshot
    assert "thnn:4377" in monitor._snapshot

    # Now THNN updates 9.00 -> 9.50: while QuizSessionLease is active on THNN, 0 calls to THNN
    thnn_client.overview_html = thnn_overview_updated_html
    thnn_client.detail_html = user_detail_html_4377_v2
    thnn_client.quiz_leased = True
    thnn_client.opened_urls.clear()
    courses_client.has_interactive_web_lease = True
    courses_client.opened_urls.clear()

    assert orch.check_grade_changes() == []
    assert thnn_client.opened_urls == []
    assert courses_client.opened_urls == []

    # Release THNN lease -> detects THNN grade change cleanly
    thnn_client.quiz_leased = False
    thnn_changes = orch.check_grade_changes()
    assert any(c.course_name == "General English 4" and c.new_grade == "9.50" for c in thnn_changes)


def test_course_grades_service_uses_ajax_inprogress_when_ws_disabled():
    """fetch_current_courses_with_grades uses AJAX 'inprogress' when WS is disabled."""
    ajax_calls: list[tuple[str, dict[str, Any]]] = []
    ws_calls: list[str] = []

    gate = WsCapabilityGate()
    gate.record_ws_disabled("https://courses.ut.edu.vn", "enablewsdescription")

    grade_html = """
    <table class="user-grade"><tbody>
      <tr>
        <th id="row_10_1" class="column-itemname"><div class="item"><span class="rowtitle">Quiz 1</span></div></th>
        <td class="column-grade">8,50 <div class="action-menu">Grade analysis</div></td>
      </tr>
    </tbody></table>
    """

    class _FakeClient:
        moodle_site_origin = "https://courses.ut.edu.vn"
        ws_gate = gate
        _session_generation = 1

        def call_ajax_api(self, fn: str, **params: Any):
            ajax_calls.append((fn, dict(params)))
            return {
                "error": False,
                "data": {
                    "courses": [
                        {"id": 30418, "fullname": "Lập trình mạng", "shortname": "LTM"}
                    ]
                },
            }

        def open_session_url(self, url: str):
            return url, grade_html, False

    fake_service = SimpleNamespace(
        get_enrolled_courses=lambda cls: (ws_calls.append(cls), [])[1],
        fetch_grade_report_html=lambda cid: grade_html,
        get_current_user_id=lambda: None,
        get_grade_items=lambda cid, uid: [],
    )
    orch = SimpleNamespace(client=_FakeClient(), moodle_service=fake_service)
    results = fetch_current_courses_with_grades(orch)

    assert ws_calls == []
    assert ajax_calls[0][0] == "core_course_get_enrolled_courses_by_timeline_classification"
    assert ajax_calls[0][1]["classification"] == "inprogress"
    assert len(results) == 1
    assert results[0].course_id == 30418
    assert results[0].report is not None
    assert results[0].report.rows[0].grade_value == 8.5


def test_class_session_repr_and_sanitizer_strip_544_char_portal_jwt():
    """repr(session) hides link & meeting_url; sanitize_portal_link strips 544-char ?token= JWT
    while preserving idnumber and other safe query parameters.
    """
    jwt_544 = (
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
        + ("A" * 440)
        + "."
        + ("B" * 66)
    )
    assert len(jwt_544) == 544

    raw_url = (
        f"https://courses.ut.edu.vn/course/view.php?idnumber=76TT0445&token={jwt_544}&lang=vi"
    )
    meeting_secret = f"https://zoom.us/j/999111222?pwd=SuperSecretPass&token={jwt_544}"

    session = ClassSession(
        session_id="s-1",
        subject="General English 4",
        course_code="TT0445",
        start_at=datetime(2026, 12, 3, 7, 0),
        end_at=datetime(2026, 12, 3, 9, 30),
        room="A101",
        campus="CS1",
        period_start=1,
        period_end=3,
        cancelled=False,
        note="",
        link=raw_url,
        meeting_url=meeting_secret,
    )

    session_repr = repr(session)
    assert "eyJhbGci" not in session_repr
    assert "SuperSecretPass" not in session_repr
    assert "General English 4" in session_repr

    sanitized = sanitize_portal_link(raw_url)
    assert "token=" not in sanitized
    assert "eyJhbGci" not in sanitized
    assert "idnumber=76TT0445" in sanitized
    assert "lang=vi" in sanitized

    # parse_portal_week also sanitizes Portal JWT out of ClassSession.link
    week_payload = {
        "success": True,
        "body": [
            {
                "id": 77,
                "tenMonHoc": "General English 4",
                "maLopHocPhan": "TT0445",
                "ngayBatDauHoc": "03/12/2026",
                "tuGio": "07:00",
                "denGio": "09:30",
                "link": raw_url,
                "text1": meeting_secret,
            }
        ],
    }
    grouped = parse_portal_week(week_payload, date(2026, 12, 3))
    parsed_session = grouped[date(2026, 12, 3)][0]
    assert "token=" not in parsed_session.link
    assert "eyJhbGci" not in parsed_session.link
    assert "idnumber=76TT0445" in parsed_session.link
    assert "eyJhbGci" not in repr(parsed_session)


def test_gradebook_action_menu_link_never_leaks_and_overview_guards_datesubmitted():
    """Finding #4: .action-menu <a> inside a courseitem row with no .rowtitle must never leak into name or url."""
    html_text = """
    <table class="user-grade">
      <tbody>
        <tr>
          <th id="row_201_42" class="column-itemname level1 baggb">
            <div class="courseitem">
              Course total
              <div class="action-menu">
                <a href="https://thnn.ut.edu.vn/grade/analysis.php?id=201">Grade analysis</a>
              </div>
            </div>
          </th>
          <td class="column-grade">8,75</td>
        </tr>
      </tbody>
    </table>
    """
    report = parse_course_grade_report(html_text, course_id=4377)
    assert len(report.rows) == 1
    row = report.rows[0]
    assert row.is_course_total is True
    assert row.name == "Course total"
    assert row.url == ""
    assert row.grade == "8.75"
    assert row.grade_value == 8.75

    overview_html = """
    <table id="overview-grade"><tbody>
      <tr>
        <td class="c0"><a href="https://courses.ut.edu.vn/course/user.php?mode=grade&amp;id=30418">Net</a></td>
        <td class="c1 datesubmitted">03/12/2026</td>
      </tr>
    </tbody></table>
    """
    ov = parse_overview_grade_report(overview_html)
    assert len(ov) == 1
    assert ov[0].grade == ""
    assert ov[0].grade_value is None


def test_grade_monitor_expired_detail_login_guard_and_midflight_ws_fallback(tmp_path):
    """Finding #5: login redirect / empty detail rows must NOT set _items_baselined='1';
    mid-flight ws_gate trip falls back to web overview in the same check_grade_changes() cycle.
    """
    overview_html = """
    <table id="overview-grade"><tbody>
      <tr>
        <td class="c0"><a href="https://courses.ut.edu.vn/course/user.php?mode=grade&amp;id=500">Algorithms</a></td>
        <td class="c1">8.50</td>
      </tr>
    </tbody></table>
    """
    snap_path = tmp_path / "grades.json"
    monitor = GradeMonitor(snapshot_path=str(snap_path))

    # Detail request redirects to /login/index.php -> must NOT mark _items_baselined="1"
    login_detail_client = SimpleNamespace(
        moodle_site_origin="https://courses.ut.edu.vn",
        has_interactive_web_lease=False,
        _is_active_quiz_session_leased=lambda: False,
        open_session_url=lambda u: (
            (u, overview_html, False)
            if "overview" in u
            else ("https://courses.ut.edu.vn/login/index.php", "<html>Login</html>", False)
        ),
    )
    assert monitor.check_web_overview_changes(login_detail_client, site_id="courses") == []
    assert monitor._snapshot["courses:500"]["_overall"] == "8.50"
    assert monitor._snapshot["courses:500"].get("_items_baselined") is None

    # Mid-flight ws_gate trip during DataOrchestrator.check_grade_changes() falls back immediately
    gate = WsCapabilityGate()  # starts CLOSED (ws_available=True)
    snap2 = tmp_path / "grades2.json"
    snap2.write_text(json.dumps({"courses:500": {"_overall": "7.00"}}), encoding="utf-8")
    monitor2 = GradeMonitor(snapshot_path=str(snap2))

    def _ws_trip_and_empty(_userid):
        gate.record_ws_disabled("https://courses.ut.edu.vn", "enablewsdescription")
        return []

    courses_client = SimpleNamespace(
        moodle_site_origin="https://courses.ut.edu.vn",
        ws_gate=gate,
        has_interactive_web_lease=False,
        can_access_web_session=lambda: True,
        _is_active_quiz_session_leased=lambda: False,
        open_session_url=lambda u: (
            (u, overview_html, False)
            if "overview" in u
            else (
                u,
                '<table class="user-grade"><tbody><tr><th id="row_9_1" class="column-itemname"><div class="item"><span class="rowtitle">Final</span></div></th><td class="column-grade">8.50</td></tr></tbody></table>',
                False,
            )
        ),
    )
    orch = DataOrchestrator.__new__(DataOrchestrator)
    orch._sync_account_scope = lambda: None
    orch._get_userid = lambda: 42
    orch.client = courses_client
    orch.thnn_client = None
    orch.moodle_service = SimpleNamespace(
        get_course_grades=_ws_trip_and_empty,
        get_grade_items=lambda _cid, _uid: [],
    )
    orch.grade_monitor = monitor2

    changes = orch.check_grade_changes()
    assert any(c.course_name == "Algorithms" and c.new_grade == "8.50" for c in changes)

