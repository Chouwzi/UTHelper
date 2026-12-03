"""Tests for Task 8: Unified Dual Moodle 4.3/4.5 Quiz Overview, Review, Entry & UI."""

from __future__ import annotations

import ast
import asyncio
from http.cookiejar import Cookie
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import flet as ft
import pytest

from core.activity_status import normalize_submission_status
from core.courses.activity_service import (
    CourseActivityService,
    QuizActivitySummary,
    QuizAttemptInfo,
    parse_quiz_review_html_page,
)
from core.courses.models import CourseModuleItem
from core.data_orchestrator import DataOrchestrator
from core.moodle.capability_gate import WsCapabilityGate
from core.moodle.quiz_overview_parser import (
    ParsedQuizOverview,
    parse_quiz_overview_html,
)
from core.moodle_sites import moodle_site_from_origin
import core.quiz_entry as quiz_entry
from core.quiz_entry import QuizEntryError, prepare_quiz_entry
from core.quiz_player import (
    QuizLaunchTarget,
    acquire_quiz_session_lease,
    build_quiz_launch_target,
)
from gui.app_controller import AppController
from gui.components.courses.activity_views import QuizActivityView
from gui.components.detail_view import DetailView
from gui.components.quiz_player_view import QuizPlayerView
import platform_utils


def _walk_controls(control):
    yield control
    content = getattr(control, "content", None)
    if isinstance(content, ft.Control):
        yield from _walk_controls(content)
    for item in getattr(control, "controls", ()) or ():
        if isinstance(item, ft.Control):
            yield from _walk_controls(item)


def _session_cookie(host: str) -> Cookie:
    return Cookie(
        version=0,
        name="MoodleSession",
        value="quiz-test-session",
        port=None,
        port_specified=False,
        domain=host,
        domain_specified=False,
        domain_initial_dot=False,
        path="/",
        path_specified=True,
        secure=True,
        expires=None,
        discard=True,
        comment=None,
        comment_url=None,
        rest={"HttpOnly": None},
        rfc2109=False,
    )


# ---------------------------------------------------------------------------
# Fixtures: Real-world Moodle 4.3 (courses) & 4.5 (thnn) HTML shapes
# ---------------------------------------------------------------------------

_MOODLE_43_POST_FORM_HTML = """<!DOCTYPE html>
<html lang="vi">
<body>
  <header><h2>UTH E-Learning</h2></header>
  <aside id="block-region-side-pre">
    <h2>Các khối</h2>
    <table class="quizattemptsummary"><tr><td>Noise outside region-main</td></tr></table>
  </aside>
  <div id="region-main">
    <div role="main">
      <h2>Kiểm tra giữa kỳ Chương 1-3<span class="sr-only">Quiz</span></h2>
      <div class="activity-dates">
        <div><strong>Opened:</strong> Monday, 1 December 2025, 8:00 AM</div>
        <div><strong>Closed:</strong> Sunday, 7 December 2025, 11:59 PM</div>
      </div>
      <div id="intro" class="box generalbox">
        <div class="no-overflow"><p>Đọc kỹ đề trước khi làm bài.</p></div>
      </div>
      <div class="box py-3 quizinfo">
        <p>Attempts allowed: 3</p>
        <p>Thời gian làm bài: 45 phút</p>
        <p>Grading method: Highest grade</p>
        <p>To attempt this quiz you need to know the quiz password</p>
        <p>This quiz has been configured so that students may only attempt it using the Safe Exam Browser.</p>
      </div>
      <table class="generaltable quizattemptsummary">
        <thead>
          <tr>
            <th class="header c0">Làm lại</th>
            <th class="header c1">Trạng thái</th>
            <th class="header c2">Điểm / 20,00</th>
            <th class="header c3">Điểm / 10,00</th>
            <th class="header c4">Xem lại</th>
          </tr>
        </thead>
        <tbody>
          <tr class="bestrow">
            <td class="cell c0">1</td>
            <td class="cell c1">Đã xong<span class="statedetails">Đã nộp Thứ ba, 2 Tháng mười hai 2025, 9:30 PM</span></td>
            <td class="cell c2">18,00</td>
            <td class="cell c3">9,00</td>
            <td class="cell c4">
              <form method="post" action="https://courses.ut.edu.vn/mod/quiz/review.php">
                <input type="hidden" name="attempt" value="5611371" />
                <input type="hidden" name="cmid" value="779484" />
                <button type="submit" class="btn btn-secondary">Xem lại</button>
              </form>
            </td>
          </tr>
          <tr>
            <td class="cell c0">2</td>
            <td class="cell c1">Đang hoàn thiện</td>
            <td class="cell c2"></td>
            <td class="cell c3"></td>
            <td class="cell c4"></td>
          </tr>
          <tr>
            <td class="cell c0">3</td>
            <td class="cell c1">Không bao giờ được nộp</td>
            <td class="cell c2">-</td>
            <td class="cell c3">-</td>
            <td class="cell c4"><span class="noreviewmessage">Không được phép</span></td>
          </tr>
        </tbody>
      </table>
      <div id="feedback"><h3>Điểm cuối cùng của bạn cho bài trắc nghiệm này là 9,00/10,00.</h3></div>
    </div>
  </div>
</body>
</html>
"""

_MOODLE_43_SINGLE_ATTEMPT_4COL_HTML = """<!DOCTYPE html>
<html lang="vi">
<body>
  <div id="region-main">
    <div role="main">
      <h2>Quiz 1 lượt</h2>
      <div class="box quizinfo">
        <p>Số lần được phép làm bài: 1</p>
        <p>Không cho phép nhiều lần thử</p>
      </div>
      <table class="generaltable quizattemptsummary">
        <thead>
          <tr>
            <th class="header c0">Trạng thái</th>
            <th class="header c1">Điểm / 20,00</th>
            <th class="header c2">Điểm / 10,00</th>
            <th class="header c3">Xem lại</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td class="cell c0">Đã xong<span class="statedetails">Đã nộp Thứ tư, 3 Tháng mười hai 2025, 10:00 AM</span></td>
            <td class="cell c1">17,00</td>
            <td class="cell c2">8,50</td>
            <td class="cell c3">
              <form method="post" action="review.php">
                <input type="hidden" name="attempt" value="600112" />
                <input type="hidden" name="cmid" value="88123" />
                <button type="submit">Xem lại</button>
              </form>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</body>
</html>
"""

_MOODLE_43_NO_REVIEW_HTML = """<!DOCTYPE html>
<html lang="vi">
<body>
  <div id="region-main">
    <div role="main">
      <h2>Quiz ẩn xem lại</h2>
      <table class="generaltable quizattemptsummary">
        <thead>
          <tr>
            <th class="header c0">Làm lại</th>
            <th class="header c1">Trạng thái</th>
            <th class="header c2">Điểm / 10,00</th>
            <th class="header c3">Xem lại</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td class="cell c0">1</td>
            <td class="cell c1">Finished<span class="statedetails">Submitted Wednesday, 3 December 2025, 10:05 AM</span></td>
            <td class="cell c2">7,50</td>
            <td class="cell c3"><span class="noreviewmessage">Not permitted</span></td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</body>
</html>
"""

_MOODLE_45_REVERSED_CARDS_HTML = """<!DOCTYPE html>
<html lang="en">
<body>
  <div id="region-main">
    <div role="main">
      <h2>Unit 4 Listening &amp; Reading Test</h2>
      <div class="activity-dates">
        <div><strong>Opened:</strong> Monday, 1 December 2025, 7:00 AM</div>
        <div><strong>Closed:</strong> Friday, 12 December 2025, 11:59 PM</div>
      </div>
      <div id="intro"><p>Listen carefully to both audio tracks.</p></div>
      <div class="box quizinfo">
        <p>Attempts allowed: 2</p>
        <p>Time limit: 1 hour 15 mins</p>
        <p>Grading method: Highest grade</p>
      </div>
      <div class="mod_quiz-attempt-list">
        <div class="card mb-3">
          <div class="card-header"><h4 class="card-title mb-0">Attempt 2</h4></div>
          <div class="card-body">
            <table class="generaltable generalbox quizreviewsummary mb-0">
              <tbody>
                <tr><th scope="row">Status</th><td>Finished</td></tr>
                <tr><th scope="row">Started</th><td>Tuesday, 2 December 2025, 2:00 PM</td></tr>
                <tr><th scope="row">Completed</th><td>Tuesday, 2 December 2025, 2:28 PM</td></tr>
                <tr><th scope="row">Duration</th><td>28 mins 12 secs</td></tr>
                <tr><th scope="row">Marks (Listening)</th><td>9,00/10,00</td></tr>
                <tr><th scope="row">Marks (Reading)</th><td>8,50/10,00</td></tr>
                <tr><th scope="row">Marks</th><td>17,50/20,00</td></tr>
                <tr><th scope="row">Grade</th><td><b>8,75</b> out of 10,00 (<b>87,5</b>%)</td></tr>
              </tbody>
            </table>
            <div class="mt-3">
              <a class="btn btn-secondary" href="https://thnn.ut.edu.vn/mod/quiz/review.php?attempt=902&amp;cmid=164518">Review</a>
            </div>
          </div>
        </div>
        <div class="card mb-3">
          <div class="card-header"><h4 class="card-title mb-0">Attempt 1</h4></div>
          <div class="card-body">
            <table class="generaltable generalbox quizreviewsummary mb-0">
              <tbody>
                <tr><th scope="row">Status</th><td>Finished</td></tr>
                <tr><th scope="row">Started</th><td>Monday, 1 December 2025, 8:00 PM</td></tr>
                <tr><th scope="row">Completed</th><td>Monday, 1 December 2025, 8:20 PM</td></tr>
                <tr><th scope="row">Duration</th><td>20 mins 5 secs</td></tr>
                <tr><th scope="row">Điểm</th><td>14,00/20,00</td></tr>
                <tr><th scope="row">Điểm</th><td>7,00 trên 10,00 (70%)</td></tr>
              </tbody>
            </table>
            <div class="mt-3">
              <span class="noreviewmessage">Review not permitted</span>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# 1. Dual 4.3 / 4.5 Quiz Overview Parser Tests (Review Focus #1)
# ---------------------------------------------------------------------------


def test_parse_quiz_overview_43_post_form_and_mixed_locale():
    ov = parse_quiz_overview_html(
        _MOODLE_43_POST_FORM_HTML,
        "https://courses.ut.edu.vn/mod/quiz/view.php?id=779484",
    )
    assert isinstance(ov, ParsedQuizOverview)
    assert ov.moodle_format == "m403_table"
    assert ov.title == "Kiểm tra giữa kỳ Chương 1-3"
    assert ov.max_attempts == 3
    assert ov.time_limit_seconds == 45 * 60
    assert ov.requires_seb is True
    assert ov.requires_password is True
    assert len(ov.attempts) == 3

    a1, a2, a3 = ov.attempts
    assert a1.attempt_number == 1
    assert a1.attempt_id == 5611371
    assert a1.cmid == 779484
    assert a1.state == "finished"
    assert "Thứ ba, 2 Tháng mười hai 2025" in a1.time_submitted
    assert a1.marks_text == "18,00"
    assert a1.grade_value == 9.0
    assert a1.max_grade == 10.0
    assert a1.review_permitted is True
    assert a1.review_url.endswith(
        "/mod/quiz/review.php?attempt=5611371&cmid=779484&showall=1"
    )

    assert a2.attempt_number == 2
    assert a2.state == "in_progress"
    assert a2.review_permitted is False
    assert a2.review_url == ""

    assert a3.attempt_number == 3
    assert a3.state == "abandoned"
    assert a3.review_permitted is False
    assert a3.review_url == ""

    # 4-col single-attempt table omitting the Attempt column
    single_ov = parse_quiz_overview_html(
        _MOODLE_43_SINGLE_ATTEMPT_4COL_HTML,
        "https://courses.ut.edu.vn/mod/quiz/view.php?id=88123",
    )
    assert len(single_ov.attempts) == 1
    assert single_ov.attempts[0].attempt_number == 1
    assert single_ov.attempts[0].state == "finished"
    assert single_ov.attempts[0].grade_value == 8.5
    assert single_ov.attempts[0].max_grade == 10.0
    assert single_ov.attempts[0].review_url.endswith(
        "/mod/quiz/review.php?attempt=600112&cmid=88123&showall=1"
    )
    assert single_ov.max_attempts == 1
    assert any("Không cho phép nhiều lần thử" in m for m in single_ov.prevent_messages)

    # .noreviewmessage -> review_permitted=False
    no_rev = parse_quiz_overview_html(
        _MOODLE_43_NO_REVIEW_HTML,
        "https://courses.ut.edu.vn/mod/quiz/view.php?id=779484",
    )
    assert len(no_rev.attempts) == 1
    assert no_rev.attempts[0].state == "finished"
    assert no_rev.attempts[0].review_permitted is False
    assert no_rev.attempts[0].review_url == ""
    assert "Not permitted" in no_rev.attempts[0].review_notice


def test_parse_quiz_overview_45_reversed_cards_multi_grade_and_decimal_comma():
    ov45 = parse_quiz_overview_html(
        _MOODLE_45_REVERSED_CARDS_HTML,
        "https://thnn.ut.edu.vn/mod/quiz/view.php?id=164518",
    )
    assert ov45.moodle_format == "m405_cards"
    assert ov45.title == "Unit 4 Listening & Reading Test"
    assert ov45.max_attempts == 2
    assert ov45.time_limit_seconds == 75 * 60
    assert [a.attempt_number for a in ov45.attempts] == [1, 2]

    first, second = ov45.attempts
    assert first.marks_text == "14,00/20,00"
    assert first.grade_value == 7.0
    assert first.max_grade == 10.0
    assert first.duration_text == "20 mins 5 secs"
    assert first.review_permitted is False
    assert first.review_url == ""

    assert second.attempt_id == 902
    assert second.cmid == 164518
    assert second.state == "finished"
    assert second.duration_text == "28 mins 12 secs"
    assert second.grade_value == 8.75
    assert second.max_grade == 10.0
    assert second.review_permitted is True
    assert second.review_url.endswith(
        "/mod/quiz/review.php?attempt=902&cmid=164518&showall=1"
    )


def test_activity_status_normalizes_live_vi_quiz_states():
    assert normalize_submission_status("Đã xong") == "submitted"
    assert normalize_submission_status("Đang hoàn thiện") == "in_progress"
    assert normalize_submission_status("Không bao giờ được nộp") == "abandoned"
    assert normalize_submission_status("In progress") == "in_progress"
    assert normalize_submission_status("Never submitted") == "abandoned"


# ---------------------------------------------------------------------------
# 2. Quiz Entry VI Phrases, Honestycheck Checkbox & HTTP 200 Validation Errors
# ---------------------------------------------------------------------------


def test_quiz_entry_vi_phrases_and_honestycheck_checkbox_preflight(monkeypatch):
    # Live VI phrases
    assert quiz_entry._wrong_password("Mật khẩu chưa đúng") is True
    assert quiz_entry._page_reason("Không cho phép nhiều lần thử") == "attempts_exhausted"
    assert (
        quiz_entry._page_reason("Bài trắc nghiệm kết thúc vào thứ Hai, 1/12/2025")
        == "quiz_closed"
    )
    assert quiz_entry._label_mode(["Thực hiện bài trắc nghiệm"]) == "start"
    assert quiz_entry._label_mode(["Làm lại bài trắc nghiệm"]) == "start"
    assert quiz_entry._label_mode(["Tiếp tục lần làm bài"]) == "resume"

    # Honestycheck checkbox in #mod_quiz_preflight_form (including hidden 0)
    overview_html = """<html><body>
      <div class="quizstartbuttondiv">
        <form method="post" action="/mod/quiz/startattempt.php">
          <input type="hidden" name="cmid" value="52">
          <input type="hidden" name="sesskey" value="sk-123">
          <button type="submit">Thực hiện bài trắc nghiệm</button>
        </form>
      </div>
      <form id="mod_quiz_preflight_form" method="post" action="/mod/quiz/startattempt.php">
        <input type="hidden" name="cmid" value="52">
        <input type="hidden" name="sesskey" value="sk-123">
        <input type="hidden" name="_qf__mod_quiz_preflight_form" value="1">
        <input type="hidden" name="honestycheck" value="0">
        <label for="id_honestycheck">
          <input type="checkbox" name="honestycheck" value="1" id="id_honestycheck">
          Tôi cam kết tự làm bài trung thực.
        </label>
        <input type="submit" name="submitbutton" value="Bắt đầu làm bài">
        <input type="submit" name="cancel" value="Hủy">
      </form>
    </body></html>"""

    target = build_quiz_launch_target(
        "https://courses.ut.edu.vn/mod/quiz/view.php?id=52", "student-42"
    )
    lease = acquire_quiz_session_lease(target.session_key)
    op_lease = acquire_quiz_session_lease(target.session_key)
    site = moodle_site_from_origin("https://courses.ut.edu.vn")
    assert site is not None

    from core.client import MoodleClient

    client = MoodleClient(site.origin)
    client._cookie_jar.set_cookie(_session_cookie("courses.ut.edu.vn"))
    calls: list[tuple[str, dict | None]] = []

    def fake_open_html(path, *, data=None):
        calls.append((path, data))
        if data is None:
            return target.url, overview_html
        return f"{site.origin}/mod/quiz/attempt.php?attempt=900&page=0", "<html>OK</html>"

    client._open_html = fake_open_html
    monkeypatch.setattr(
        quiz_entry,
        "_authenticated_quiz_client",
        lambda _t, _l, **_kw: (client, site, op_lease),
    )

    prepared = prepare_quiz_entry(target, lease)
    try:
        assert prepared.mode == "start"
        assert prepared.requires_checkboxes == ("honestycheck",)
        assert "cam kết" in prepared.checkbox_labels.get("honestycheck", "").casefold()

        # Cannot submit without checking honestycheck
        with pytest.raises(QuizEntryError) as err:
            prepared.enter(confirmed=True)
        assert err.value.reason == "checkbox_required"
        assert len(calls) == 1

        # Checking honestycheck overrides Moodle QuickForm hidden "0" with "1"
        res = prepared.enter(confirmed=True, checkboxes={"honestycheck": True})
        assert res.launch_url.endswith("/mod/quiz/attempt.php?attempt=900&page=0")
        assert calls[1][1]["honestycheck"] == "1"
    finally:
        prepared.close()
        lease.release()


def test_quiz_entry_fails_closed_on_unknown_preflight_input_and_parses_http_200_errors(
    monkeypatch,
):
    unknown_input_html = """<html><body>
      <div class="quizstartbuttondiv">
        <form method="post" action="/mod/quiz/startattempt.php">
          <input type="hidden" name="cmid" value="52">
          <input type="hidden" name="sesskey" value="sk-1">
          <button type="submit">Start attempt</button>
        </form>
      </div>
      <form id="mod_quiz_preflight_form" method="post" action="/mod/quiz/startattempt.php">
        <input type="hidden" name="cmid" value="52">
        <input type="hidden" name="sesskey" value="sk-1">
        <input type="text" name="proctor_pin" required>
        <input type="submit" name="submitbutton" value="Start attempt">
      </form>
    </body></html>"""

    site = moodle_site_from_origin("https://courses.ut.edu.vn")
    assert site is not None
    target = build_quiz_launch_target(
        "https://courses.ut.edu.vn/mod/quiz/view.php?id=52", "student-42"
    )
    mode, _sec, reason, form, _pw = quiz_entry._inspect_page(
        unknown_input_html, target, site
    )
    assert mode == "unavailable"
    assert reason == "unsupported_action"
    assert form is None

    # HTTP 200 on POST startattempt.php with .invalid-feedback inside #mod_quiz_preflight_form
    pw_overview = """<html><body>
      <div class="quizstartbuttondiv">
        <form method="post" action="/mod/quiz/startattempt.php">
          <input type="hidden" name="cmid" value="52">
          <input type="hidden" name="sesskey" value="sk-2">
          <button type="submit">Thực hiện bài trắc nghiệm</button>
        </form>
      </div>
      <form id="mod_quiz_preflight_form" method="post" action="/mod/quiz/startattempt.php">
        <input type="hidden" name="cmid" value="52">
        <input type="hidden" name="sesskey" value="sk-2">
        <input type="password" name="quizpassword">
        <input type="submit" name="submitbutton" value="Bắt đầu">
      </form>
    </body></html>"""

    http200_error_html = """<html><body>
      <form id="mod_quiz_preflight_form" method="post" action="/mod/quiz/startattempt.php">
        <input type="hidden" name="cmid" value="52">
        <input type="password" name="quizpassword">
        <div class="invalid-feedback d-block">Bạn cần hoàn thành<br>xác minh thiết bị trước khi thi.</div>
      </form>
    </body></html>"""

    lease = acquire_quiz_session_lease(target.session_key)
    op_lease = acquire_quiz_session_lease(target.session_key)
    from core.client import MoodleClient

    client = MoodleClient(site.origin)
    client._cookie_jar.set_cookie(_session_cookie("courses.ut.edu.vn"))
    responses = [
        (target.url, pw_overview),
        (f"{site.origin}/mod/quiz/startattempt.php", http200_error_html),
    ]
    client._open_html = lambda _p, *, data=None: responses.pop(0)
    monkeypatch.setattr(
        quiz_entry,
        "_authenticated_quiz_client",
        lambda _t, _l, **_kw: (client, site, op_lease),
    )

    prepared = prepare_quiz_entry(target, lease)
    try:
        with pytest.raises(QuizEntryError) as err:
            prepared.enter(password="abc", confirmed=True)
        assert err.value.reason == "preflight_validation_failed"
        assert prepared._uncertain is True
        assert "xác minh thiết bị" in prepared.last_preflight_error
    finally:
        prepared.close()
        lease.release()


def test_quiz_player_view_honestycheck_checkbox_prompt(monkeypatch):
    monkeypatch.setattr(platform_utils, "IS_WINDOWS", True)
    monkeypatch.setattr(platform_utils, "IS_ANDROID", False)
    monkeypatch.setattr(platform_utils, "IS_IOS", False)

    class _FakePage:
        def __init__(self):
            self.dialogs = []

        def update(self):
            return None

        def run_task(self, fn, *args):
            return asyncio.get_running_loop().create_task(fn(*args))

        def show_dialog(self, dlg):
            dlg.open = True
            self.dialogs.append(dlg)

        def pop_dialog(self):
            if self.dialogs:
                self.dialogs[-1].open = False

    class _FakePrepared:
        def __init__(self):
            self.mode = "start"
            self.secure_window = False
            self.password_required = False
            self.requires_checkboxes = ("honestycheck",)
            self.checkbox_labels = {"honestycheck": "Tôi cam kết tự làm bài."}
            self.reason = None
            self.enter_calls = []

        def enter(self, *, password=None, confirmed=False, checkboxes=None):
            self.enter_calls.append((password, confirmed, checkboxes))
            return SimpleNamespace(
                launch_url="https://courses.ut.edu.vn/mod/quiz/attempt.php?attempt=77&page=0",
                secure_window=False,
                to_native_cookies=lambda: [{"name": "MoodleSession", "value": "v"}],
                clear=lambda: None,
            )

        def close(self):
            return None

    async def _run():
        page = _FakePage()
        prepared = _FakePrepared()
        players = []

        def player_factory(**kwargs):
            c = ft.Container(expand=True)
            c.callbacks = kwargs
            players.append(c)
            return c

        lease = SimpleNamespace(
            is_ready=True,
            wait_until_ready=lambda _t=None: True,
            release=lambda: None,
        )
        view = QuizPlayerView(
            page,
            player_factory=player_factory,
            target_builder=build_quiz_launch_target,
            lease_provider=lambda _k: lease,
            entry_provider=lambda _t, _l: prepared,
        )
        target = build_quiz_launch_target(
            "https://courses.ut.edu.vn/mod/quiz/view.php?id=52", "student-42"
        )
        assert view.open_activity(
            target,
            {"title": "Quiz Honesty", "url": target.url, "type": "quiz"},
        )
        await asyncio.sleep(0.05)

        assert view._entry_prompt_open is True
        checkboxes = [c for c in _walk_controls(view._entry_dialog) if isinstance(c, ft.Checkbox)]
        assert len(checkboxes) == 1
        assert "cam kết" in str(checkboxes[0].label).casefold()

        # Submitting unchecked shows error without calling enter()
        await view._confirm_entry_prompt()
        assert prepared.enter_calls == []
        assert view._entry_prompt_error.visible is True

        # Check the box and confirm -> passes checkboxes={"honestycheck": True}
        checkboxes[0].value = True
        await view._confirm_entry_prompt()
        assert prepared.enter_calls == [(None, True, {"honestycheck": True})]
        assert len(players) == 1

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 3. Review HTML Parsing (4.5 labels, media hints, review-not-permitted) & Service
# ---------------------------------------------------------------------------


def test_parse_quiz_review_html_45_labels_media_hints_and_not_permitted():
    review_html = """<!DOCTYPE html>
    <html lang="en">
    <body>
      <div id="region-main">
        <table class="generaltable generalbox quizreviewsummary">
          <tbody>
            <tr><th>Status</th><td>Finished</td></tr>
            <tr><th>Completed</th><td>Tuesday, 2 December 2025, 2:28 PM</td></tr>
            <tr><th>Duration</th><td>28 mins 12 secs</td></tr>
            <tr><th>Grade</th><td><b>8,75</b> out of 10,00 (87,5%)</td></tr>
          </tbody>
        </table>
        <div class="que multichoice deferredfeedback correct">
          <div class="info">
            <h3 class="no">Question <span class="qno">1</span></h3>
            <div class="state">Hoàn thành</div>
            <div class="grade">Mark 1,00 out of 1,00</div>
          </div>
          <div class="content">
            <div class="qtext">
              <p>Listen to Track 1 and look at the diagram:</p>
              <audio controls="true"><source src="https://thnn.ut.edu.vn/pluginfile.php/10/track1.mp3" type="audio/mpeg"></audio>
              <img src="https://thnn.ut.edu.vn/pluginfile.php/10/diagram.png" alt="Diagram" />
            </div>
            <div class="answer">
              <div class="r0 correct">
                <input type="radio" checked="checked" />
                <label>a. Option A</label>
                <img class="icon" src="https://thnn.ut.edu.vn/theme/image.php/edly/core/1/i/grade_correct" />
              </div>
            </div>
          </div>
        </div>
        <div class="que multianswer deferredfeedback notanswered">
          <div class="info">
            <h3 class="no">Question <span class="qno">2</span></h3>
            <div class="state">Không trả lời</div>
            <div class="grade">Mark 0,00 out of 1,00</div>
          </div>
          <div class="content">
            <div class="qtext">
              <p>Compute <script type="math/tex">x^2 + 1</script> and fill the blank:</p>
              <span class="subquestion"><input type="text" value="" /></span>
            </div>
          </div>
        </div>
      </div>
    </body>
    </html>
    """
    report = parse_quiz_review_html_page(
        review_html,
        attempt_id=902,
        attempt_number=2,
        state_label="Đã hoàn thành",
    )
    assert report.attempt_id == 902
    assert report.attempt_number == 2
    assert report.state_label == "Đã hoàn thành"
    assert report.duration_text == "28 mins 12 secs"
    assert "8,75" in report.grade_text
    assert report.correct_count == 1
    assert report.unanswered_count == 1
    assert report.has_rich_media is True
    assert set(report.media_hints) == {"audio", "image", "cloze", "mathjax"}
    assert "audio" in report.questions[0].media_hints
    assert "image" in report.questions[0].media_hints
    assert "cloze" in report.questions[1].media_hints
    assert "mathjax" in report.questions[1].media_hints

    # Icon-only question must NOT falsely trigger "image" media hint
    icon_only_html = """<div id="region-main"><div class="que multichoice correct">
      <div class="info"><span class="qno">1</span><div class="state">Hoàn thành</div></div>
      <div class="content">
        <div class="qtext"><p>Simple text question</p></div>
        <div class="answer">
          <div class="r0 correct">
            <input type="radio" checked="checked" /><label>a. Yes</label>
            <img class="icon" src="https://courses.ut.edu.vn/theme/image.php/edly/core/1/i/grade_correct" />
          </div>
        </div>
      </div>
    </div></div>"""
    clean_rep = parse_quiz_review_html_page(icon_only_html, attempt_id=11)
    assert clean_rep.has_rich_media is False
    assert clean_rep.media_hints == ()

    # Review not permitted or redirected to view.php
    denied = parse_quiz_review_html_page(
        '<div id="region-main"><div class="noreviewmessage">Review not permitted</div></div>',
        attempt_id=903,
        final_url="https://thnn.ut.edu.vn/mod/quiz/view.php?id=164518",
    )
    assert denied.review_not_permitted is True
    assert denied.questions == ()


def test_course_activity_service_fetches_dual_43_and_45_quiz_and_review():
    ws_gate_courses = WsCapabilityGate()
    ws_gate_courses.record_ws_disabled("https://courses.ut.edu.vn", "enablewsdescription")

    courses_urls: list[str] = []
    courses_client = SimpleNamespace(
        moodle_site_origin="https://courses.ut.edu.vn",
        ws_gate=ws_gate_courses,
        open_session_url=lambda u: (
            courses_urls.append(u)
            or (
                u,
                _MOODLE_43_POST_FORM_HTML
                if "/mod/quiz/view.php" in u
                else '<div id="region-main"><div class="que truefalse correct"><div class="info"><span class="qno">1</span></div><div class="content"><div class="qtext">Q1</div></div></div></div>',
                False,
            )
        ),
    )
    thnn_urls: list[str] = []
    thnn_client = SimpleNamespace(
        moodle_site_origin="https://thnn.ut.edu.vn",
        open_session_url=lambda u: (
            thnn_urls.append(u)
            or (u, _MOODLE_45_REVERSED_CARDS_HTML, False)
        ),
    )
    ws_service = SimpleNamespace(
        get_quizzes_by_courses=Mock(side_effect=AssertionError("WS must not be called when disabled")),
        get_quiz_attempt_review=Mock(side_effect=AssertionError("WS review must not be called when disabled")),
    )
    svc = CourseActivityService(
        moodle_service=ws_service,
        courses_client=courses_client,
        thnn_client=thnn_client,
    )

    c_mod = CourseModuleItem(
        cmid=779484,
        instance_id=0,
        modname="quiz",
        name="Midterm",
        section_id=1,
        web_url="https://courses.ut.edu.vn/mod/quiz/view.php?id=779484",
    )
    c_summary = svc.fetch_quiz_activity("courses", c_mod, course_id=101)
    assert len(c_summary.attempts) == 3
    assert c_summary.attempts[0].attempt_id == 5611371
    assert c_summary.attempts[0].review_url.endswith(
        "/mod/quiz/review.php?attempt=5611371&cmid=779484&showall=1"
    )
    assert c_summary.attempts[2].review_url == ""

    rep = svc.fetch_quiz_review_report(
        5611371,
        source="courses",
        review_url=c_summary.attempts[0].review_url,
        attempt_number=2,
        state_label="Đã hoàn thành",
    )
    assert rep.attempt_number == 2
    assert rep.state_label == "Đã hoàn thành"
    assert len(rep.questions) == 1
    assert courses_urls[-1].endswith(
        "/mod/quiz/review.php?attempt=5611371&cmid=779484&showall=1"
    )

    t_mod = CourseModuleItem(
        cmid=164518,
        instance_id=0,
        modname="quiz",
        name="Unit 4",
        section_id=1,
        web_url="https://thnn.ut.edu.vn/mod/quiz/view.php?id=164518",
    )
    t_summary = svc.fetch_quiz_activity("thnn", t_mod, course_id=202)
    assert [a.attempt_number for a in t_summary.attempts] == [1, 2]
    assert t_summary.attempts[0].review_url == ""
    assert t_summary.attempts[1].review_url.endswith(
        "/mod/quiz/review.php?attempt=902&cmid=164518&showall=1"
    )


# ---------------------------------------------------------------------------
# 4. DataOrchestrator Quiz Detail Hydration (Non-WS Courses & THNN)
# ---------------------------------------------------------------------------


def test_data_orchestrator_hydrates_dual_site_quiz_details_via_html(monkeypatch):
    from config import settings

    monkeypatch.setattr(settings, "MOODLE_WS_TOKEN", "")
    orch = DataOrchestrator()
    orch.client = SimpleNamespace(
        moodle_site_origin="https://courses.ut.edu.vn",
        ws_gate=WsCapabilityGate(),
        can_access_web_session=lambda: True,
        open_session_url=lambda u: (u, _MOODLE_43_POST_FORM_HTML, False),
    )
    orch.client.ws_gate.record_ws_disabled("https://courses.ut.edu.vn", "enablewsdescription")
    orch.thnn_client = SimpleNamespace(
        moodle_site_origin="https://thnn.ut.edu.vn",
        ws_gate=WsCapabilityGate(),
        can_access_web_session=lambda: True,
        open_session_url=lambda u: (u, _MOODLE_45_REVERSED_CARDS_HTML, False),
    )

    courses_res = orch.fetch_full_details(
        {
            "id": "quiz:779484",
            "type": "quiz",
            "title": "Midterm",
            "url": "https://courses.ut.edu.vn/mod/quiz/view.php?id=779484",
            "course_id": 101,
            "site_identity": "courses",
        },
        force_refresh=True,
    )
    c_det = courses_res["details"]
    assert c_det["quiz_review_permitted"] is True
    assert c_det["quiz_review_url"].endswith(
        "/mod/quiz/review.php?attempt=5611371&cmid=779484&showall=1"
    )
    assert c_det["quiz_has_unfinished_attempt"] is True
    assert "quizaccess_seb" in c_det["quiz_security"]["activerulenames"]
    assert c_det["open_time"].startswith("2025-12-01T08:00")
    assert courses_res["submission_status"] in {"graded", "submitted"}

    thnn_res = orch.fetch_full_details(
        {
            "id": "thnn:quiz:164518",
            "type": "quiz",
            "title": "Unit 4",
            "url": "https://thnn.ut.edu.vn/mod/quiz/view.php?id=164518",
            "course_id": 202,
            "site_identity": "thnn",
        },
        force_refresh=True,
    )
    t_det = thnn_res["details"]
    assert t_det["quiz_review_permitted"] is True
    assert t_det["quiz_review_url"].endswith(
        "/mod/quiz/review.php?attempt=902&cmid=164518&showall=1"
    )
    assert t_det["quiz_attempts_remaining"] == 0
    assert t_det["quiz_has_unfinished_attempt"] is False
    assert t_det["open_time"].startswith("2025-12-01T07:00")
    assert thnn_res["submission_status"] == "graded"


# ---------------------------------------------------------------------------
# 5. AppController Routing (_guarded_open_quiz_activity) & 1-GET Post-Close Sync
# ---------------------------------------------------------------------------


def test_guarded_open_quiz_activity_routes_thnn_and_post_close_does_single_get(
    monkeypatch,
):
    # A. _guarded_open_quiz_activity inspects QuizLaunchTarget (arg0) for "thnn"
    routed_sites: list[str] = []
    forwarded_calls: list[tuple] = []

    ctrl = AppController.__new__(AppController)
    ctrl._resolve_active_maintenance_notice = lambda site_kind: (
        routed_sites.append(site_kind) or None
    )
    ctrl._handle_uth_maintenance = Mock()

    # Build the exact guarded wrapper using AppController's helper
    orig_open = lambda *a, **kw: forwarded_calls.append((a, kw)) or True  # noqa: E731
    guarded = AppController._wrap_guarded_open_quiz_activity(ctrl, orig_open)

    thnn_target = QuizLaunchTarget(
        site_identity="thnn",
        course_module_id=164518,
        url="https://thnn.ut.edu.vn/mod/quiz/view.php?id=164518",
        session_key="k",
    )
    guarded(thnn_target, {"title": "THNN Quiz", "url": thnn_target.url})
    assert routed_sites == ["thnn"]
    assert len(forwarded_calls) == 1

    # Also test when QuizLaunchTarget has empty site_identity -> classify from target.url / q_args[0]
    routed_sites.clear()
    guarded(
        SimpleNamespace(url="https://thnn.ut.edu.vn/mod/quiz/view.php?id=164518"),
        {"url": "https://thnn.ut.edu.vn/mod/quiz/view.php?id=164518"},
    )
    assert routed_sites == ["thnn"]

    # B. _on_quiz_player_closed runs 1 GET + QuizActivityView.apply_summary (0 overlay.reload)
    async def _run_close():
        monkeypatch.setattr(QuizActivityView, "_load_async", lambda _self: None)
        get_count = 0

        def fake_open_session_url(u: str):
            nonlocal get_count
            get_count += 1
            return u, _MOODLE_45_REVERSED_CARDS_HTML, False

        thnn_client = SimpleNamespace(
            moodle_site_origin="https://thnn.ut.edu.vn",
            open_session_url=fake_open_session_url,
        )
        act_svc = CourseActivityService(thnn_client=thnn_client)
        mod = CourseModuleItem(
            cmid=164518,
            instance_id=0,
            modname="quiz",
            name="Unit 4",
            section_id=1,
            web_url="https://thnn.ut.edu.vn/mod/quiz/view.php?id=164518",
        )
        overlay = QuizActivityView(
            source="thnn",
            course_id=202,
            module=mod,
            activity_service=act_svc,
            on_close=lambda: None,
            on_open_webview=lambda _t, _u: None,
        )
        reload_spy = Mock()
        overlay.reload = reload_spy

        close_ctrl = AppController.__new__(AppController)
        close_ctrl._sync_quiz_immersive = Mock()
        close_ctrl._account_epoch = 7
        close_ctrl.orchestrator = SimpleNamespace(invalidate_detail_cache=Mock())
        close_ctrl.detail_view = SimpleNamespace(
            visible=False, _current_url="", focus_quiz_opener=AsyncMock()
        )
        close_ctrl._course_activity_service = act_svc
        close_ctrl._sync_resolved_activity_status_async = AsyncMock()
        close_ctrl.courses_view = SimpleNamespace(visible=True, _overlays=[overlay])

        activity = {
            "id": "thnn:quiz:164518",
            "title": "Unit 4",
            "url": "https://thnn.ut.edu.vn/mod/quiz/view.php?id=164518",
            "cmid": 164518,
            "course_id": 202,
            "site_identity": "thnn",
            "source": "thnn_sync",
        }
        await close_ctrl._on_quiz_player_closed(activity)

        assert get_count == 1
        reload_spy.assert_not_called()
        assert overlay._summary is not None
        assert [a.attempt_number for a in overlay._summary.attempts] == [1, 2]
        close_ctrl._sync_resolved_activity_status_async.assert_awaited_once_with(
            activity["url"],
            "graded",
            expected_epoch=7,
            site_identity="thnn",
            cmid=164518,
            course_id=202,
            invalidate_detail=False,
            record_pending=True,
        )

    asyncio.run(_run_close())


# ---------------------------------------------------------------------------
# 6. QuizActivityView (apply_summary, VI states, disabled review) & DetailView
# ---------------------------------------------------------------------------


def test_quiz_activity_view_apply_summary_vi_states_and_disabled_review_button(
    monkeypatch,
):
    monkeypatch.setattr(QuizActivityView, "_load_async", lambda _self: None)
    fetch_spy = Mock(side_effect=AssertionError("apply_summary must not trigger fetch"))
    mod = CourseModuleItem(
        cmid=779484,
        instance_id=0,
        modname="quiz",
        name="Midterm",
        section_id=1,
        web_url="https://courses.ut.edu.vn/mod/quiz/view.php?id=779484",
    )
    view = QuizActivityView(
        source="courses",
        course_id=101,
        module=mod,
        activity_service=SimpleNamespace(fetch_quiz_activity=fetch_spy),  # type: ignore[arg-type]
        on_close=lambda: None,
        on_open_webview=lambda _t, _u: None,
        on_start_quiz=lambda: None,
    )
    summary = QuizActivitySummary(
        cmid=779484,
        quiz_id=0,
        title="Midterm",
        max_attempts=2,
        web_url="https://courses.ut.edu.vn/mod/quiz/view.php?id=779484",
        attempts=(
            QuizAttemptInfo(
                attempt_number=1,
                attempt_id=5611371,
                state="Đã xong",
                score_text="9,00 / 10",
                review_url="https://courses.ut.edu.vn/mod/quiz/review.php?attempt=5611371&cmid=779484&showall=1",
            ),
            QuizAttemptInfo(
                attempt_number=2,
                attempt_id=0,
                state="Không bao giờ được nộp",
                score_text="",
                review_url="",
            ),
        ),
    )
    view.apply_summary(summary)
    fetch_spy.assert_not_called()

    # Both attempts are terminal ("Đã xong" + "Không bao giờ được nộp") with max_attempts=2 -> exhausted
    filled_btns = [c for c in _walk_controls(view) if isinstance(c, ft.FilledButton)]
    assert len(filled_btns) == 1
    assert filled_btns[0].disabled is True

    # Review buttons: enabled for attempt 1 (has review_url), disabled "Chưa cho phép xem lại" for attempt 2
    outlined_btns = [c for c in _walk_controls(view) if isinstance(c, ft.OutlinedButton)]
    by_label = {str(b.content): b for b in outlined_btns}
    assert "Xem lại" in by_label and by_label["Xem lại"].disabled is False
    assert (
        "Chưa cho phép xem lại" in by_label
        and by_label["Chưa cho phép xem lại"].disabled is True
    )


def test_detail_view_native_quiz_review_button_courses_and_thnn():
    page = SimpleNamespace(
        overlay=[],
        web=False,
        platform="windows",
        width=1120,
        height=760,
        update=lambda: None,
        show_dialog=lambda _d: None,
        pop_dialog=lambda: None,
        run_task=lambda *_a: None,
    )
    review_clicks: list[tuple[dict, dict]] = []
    view = DetailView(
        page,
        on_close=lambda: None,
        on_open_url=lambda _u, _t="": None,
        on_open_quiz_review=lambda act, att: review_clicks.append((act, att)),
    )

    for site_id, url, rev_url in (
        (
            "courses",
            "https://courses.ut.edu.vn/mod/quiz/view.php?id=779484",
            "https://courses.ut.edu.vn/mod/quiz/review.php?attempt=5611371&cmid=779484&showall=1",
        ),
        (
            "thnn",
            "https://thnn.ut.edu.vn/mod/quiz/view.php?id=164518",
            "https://thnn.ut.edu.vn/mod/quiz/review.php?attempt=902&cmid=164518&showall=1",
        ),
    ):
        view.update_detail(
            {
                "id": f"{site_id}:quiz",
                "type": "quiz",
                "title": f"Quiz {site_id}",
                "url": url,
                "site_identity": site_id,
                "submission_status": "graded",
                "details": {
                    "quiz_review_permitted": True,
                    "quiz_review_url": rev_url,
                    "quiz_review_attempt_id": 902,
                    "quiz_review_attempt_number": 2,
                    "quiz_review_state_label": "Đã hoàn thành",
                },
            }
        )
        assert view._quiz_review_btn.visible is True
        assert view._quiz_review_btn.content == "Xem lại bài làm"
        asyncio.run(view._open_quiz_review(None))
        assert review_clicks[-1][1]["review_url"] == rev_url
        assert review_clicks[-1][1]["source_site"] == site_id

    # Attempted quiz with review_permitted=False -> shown DISABLED with muted tooltip
    view.update_detail(
        {
            "id": "courses:quiz-norev",
            "type": "quiz",
            "title": "Quiz No Review",
            "url": "https://courses.ut.edu.vn/mod/quiz/view.php?id=779484",
            "site_identity": "courses",
            "submission_status": "submitted",
            "details": {
                "quiz_review_permitted": False,
                "quiz_review_url": "",
                "quiz_attempts": [
                    {
                        "attempt_number": 1,
                        "state": "finished",
                        "review_permitted": False,
                        "review_url": "",
                    }
                ],
            },
        }
    )
    assert view._quiz_review_btn.visible is True
    assert view._quiz_review_btn.disabled is True
    assert "chưa cho phép xem lại" in str(view._quiz_review_btn.tooltip).casefold()
    clicks_before = len(review_clicks)
    asyncio.run(view._open_quiz_review(None))
    assert len(review_clicks) == clicks_before

    # Unattempted quiz -> review button hidden and disabled flag reset
    view.update_detail(
        {
            "id": "courses:quiz-fresh",
            "type": "quiz",
            "title": "Quiz Fresh",
            "url": "https://courses.ut.edu.vn/mod/quiz/view.php?id=779485",
            "site_identity": "courses",
            "submission_status": "not_submitted",
            "details": {},
        }
    )
    assert view._quiz_review_btn.visible is False
    assert view._quiz_review_btn.disabled is False


def test_quiz_overview_parser_has_zero_forbidden_imports():
    parser_path = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "core"
        / "moodle"
        / "quiz_overview_parser.py"
    )
    tree = ast.parse(parser_path.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    forbidden_prefixes = (
        "config",
        "platform_utils",
        "gui",
        "analytics",
        "diagnostics",
        "core.ws_functions",
    )
    bad = [
        mod
        for mod in imported
        if any(mod == p or mod.startswith(f"{p}.") for p in forbidden_prefixes)
    ]
    assert bad == []


def test_parse_quiz_overview_security_cross_origin_and_seb_uri_and_domain_base():
    html_snippet = """<div id="region-main">
      <div class="quizinfo"><a href="seb://courses.ut.edu.vn/config.seb">Launch SEB</a></div>
      <table class="quizattemptsummary">
        <thead><tr><th>Làm lại</th><th>Trạng thái</th><th>Điểm / 10</th><th>Xem lại</th></tr></thead>
        <tbody>
          <tr>
            <td>1</td>
            <td>Quá hạn</td>
            <td>-</td>
            <td><a href="review.php?attempt=42&amp;cmid=77">Xem lại</a></td>
          </tr>
          <tr>
            <td>2</td>
            <td>Overdue</td>
            <td>-</td>
            <td><a href="https://evil.example.com/mod/quiz/review.php?attempt=99&amp;cmid=77">Evil</a></td>
          </tr>
        </tbody>
      </table>
    </div>"""
    ov = parse_quiz_overview_html(html_snippet, "https://courses.ut.edu.vn")
    assert ov.requires_seb is True
    assert len(ov.attempts) == 2
    assert ov.attempts[0].state == "overdue"
    assert ov.attempts[0].review_permitted is True
    assert ov.attempts[0].review_url == (
        "https://courses.ut.edu.vn/mod/quiz/review.php?attempt=42&cmid=77&showall=1"
    )
    # Cross-origin review link must be rejected
    assert ov.attempts[1].state == "overdue"
    assert ov.attempts[1].review_permitted is False
    assert ov.attempts[1].review_url == ""


def test_quiz_activity_view_renders_media_hint_banner_and_detail_view_native_dialog(
    monkeypatch,
):
    monkeypatch.setattr(QuizActivityView, "_load_async", lambda _self: None)
    review_html = """<div id="region-main">
      <table class="quizreviewsummary">
        <tr><th>Duration</th><td>10 mins</td></tr>
        <tr><th>Grade</th><td><b>9,00</b> out of 10,00</td></tr>
      </table>
      <div class="que multichoice correct">
        <div class="info"><span class="qno">1</span><div class="state">Hoàn thành</div></div>
        <div class="content">
          <div class="qtext">
            <p>Audio stem</p>
            <audio><source src="https://thnn.ut.edu.vn/pluginfile.php/1/a.mp3" type="audio/mpeg"></audio>
          </div>
        </div>
      </div>
    </div>"""
    report = parse_quiz_review_html_page(
        review_html, attempt_id=902, attempt_number=2, state_label="Đã hoàn thành"
    )
    assert report.has_rich_media is True

    mod = CourseModuleItem(
        cmid=164518,
        instance_id=0,
        modname="quiz",
        name="Listening Quiz",
        section_id=1,
        web_url="https://thnn.ut.edu.vn/mod/quiz/view.php?id=164518",
    )
    summary = QuizActivitySummary(
        cmid=164518,
        quiz_id=0,
        title="Listening Quiz",
        web_url=mod.web_url,
        attempts=(
            QuizAttemptInfo(
                attempt_number=2,
                attempt_id=902,
                state="Đã hoàn thành",
                score_text="9,00 / 10",
                review_url="https://thnn.ut.edu.vn/mod/quiz/review.php?attempt=902&cmid=164518&showall=1",
            ),
        ),
    )
    qview = QuizActivityView(
        source="thnn",
        course_id=202,
        module=mod,
        activity_service=SimpleNamespace(fetch_quiz_review_report=lambda *_a, **_k: report),  # type: ignore[arg-type]
        on_close=lambda: None,
        on_open_webview=lambda _t, _u: None,
    )
    qview._render_attempt_review(summary, summary.attempts[0], report)
    texts = [str(c.value) for c in _walk_controls(qview) if isinstance(c, ft.Text) and c.value]
    assert any("âm thanh" in t.casefold() and "webview" in t.casefold() for t in texts)

    # DetailView native fallback dialog when on_open_quiz_review is not injected
    shown_dialogs: list[ft.AlertDialog] = []
    page = SimpleNamespace(
        overlay=[],
        web=False,
        platform="windows",
        width=1120,
        height=760,
        update=lambda: None,
        show_dialog=lambda d: shown_dialogs.append(d),
        pop_dialog=lambda: None,
        run_task=lambda *_a: None,
    )
    thnn_client = SimpleNamespace(
        moodle_site_origin="https://thnn.ut.edu.vn",
        open_session_url=lambda u: (u, review_html, False),
    )
    dview = DetailView(
        page,
        on_close=lambda: None,
        get_client=lambda: thnn_client,
        on_open_url=lambda _u, _t="": None,
    )
    dview.update_detail(
        {
            "id": "thnn:quiz:164518",
            "type": "quiz",
            "title": "Listening Quiz",
            "url": "https://thnn.ut.edu.vn/mod/quiz/view.php?id=164518",
            "site_identity": "thnn",
            "submission_status": "graded",
            "details": {
                "quiz_review_permitted": True,
                "quiz_review_url": "https://thnn.ut.edu.vn/mod/quiz/review.php?attempt=902&cmid=164518&showall=1",
                "quiz_review_attempt_id": 902,
                "quiz_review_attempt_number": 2,
                "quiz_review_state_label": "Đã hoàn thành",
            },
        }
    )
    assert dview._quiz_review_btn.visible is True
    asyncio.run(dview._open_quiz_review(None))
    assert len(shown_dialogs) == 1
    dlg_texts = [
        str(c.value)
        for c in _walk_controls(shown_dialogs[0])
        if isinstance(c, ft.Text) and c.value
    ]
    assert any("Lần 2" in t for t in dlg_texts)
    assert any("âm thanh" in t.casefold() for t in dlg_texts)


# ---------------------------------------------------------------------------
# 7. Regressions for rev-quiz #90 Findings 1-4
# ---------------------------------------------------------------------------


def test_app_controller_dashboard_quiz_review_routes_thnn_guards_staleness_and_handles_denied():
    async def _run():
        shown_dialogs: list[tuple] = []
        shown_notices: list[str] = []
        webview_fallbacks: list[tuple] = []
        fetch_calls: list[dict] = []

        review_html = """<div id="region-main">
          <div class="que truefalse correct">
            <div class="info"><span class="qno">1</span><div class="state">Hoàn thành</div></div>
            <div class="content"><div class="qtext">THNN Q1</div></div>
          </div>
        </div>"""
        thnn_report = parse_quiz_review_html_page(
            review_html, attempt_id=902, attempt_number=2, state_label="Đã hoàn thành"
        )
        denied_report = parse_quiz_review_html_page(
            '<div id="region-main"><div class="noreviewmessage">Không được phép xem lại</div></div>',
            attempt_id=903,
            final_url="https://thnn.ut.edu.vn/mod/quiz/view.php?id=164518",
        )

        ctrl = AppController.__new__(AppController)
        ctrl._account_epoch = 3
        ctrl._open_url_in_app = lambda u, t="": webview_fallbacks.append((u, t))
        ctrl.detail_view = SimpleNamespace(
            visible=True,
            _current_url="https://thnn.ut.edu.vn/mod/quiz/view.php?id=164518",
            _view_generation=5,
            show_native_quiz_review_dialog=lambda t, u, r: shown_dialogs.append((t, u, r)),
            show_quiz_runtime_notice=lambda m: shown_notices.append(m),
        )

        # 1. THNN review routes via _course_activity_service with source="thnn"
        ctrl._course_activity_service = SimpleNamespace(
            fetch_quiz_review_report=lambda aid, **kw: (
                fetch_calls.append({"aid": aid, **kw}) or thnn_report
            )
        )
        activity = {
            "title": "Unit 4",
            "url": "https://thnn.ut.edu.vn/mod/quiz/view.php?id=164518",
            "site_identity": "thnn",
        }
        attempt_meta = {
            "attempt_id": 902,
            "attempt_number": 2,
            "state_label": "Đã hoàn thành",
            "review_url": "https://thnn.ut.edu.vn/mod/quiz/review.php?attempt=902&cmid=164518&showall=1",
            "source_site": "thnn",
        }
        await ctrl._open_dashboard_quiz_review(activity, attempt_meta)
        assert len(fetch_calls) == 1
        assert fetch_calls[0]["source"] == "thnn"
        assert len(shown_dialogs) == 1
        assert webview_fallbacks == []

        # 2. review_not_permitted shows inline notice, NEVER falls through to WebView
        ctrl._course_activity_service = SimpleNamespace(
            fetch_quiz_review_report=lambda aid, **kw: denied_report
        )
        await ctrl._open_dashboard_quiz_review(activity, attempt_meta)
        assert len(shown_notices) == 1
        assert "không được phép" in shown_notices[0].casefold()
        assert webview_fallbacks == []

        # 3. Stale view_generation after await aborts silently
        def _mutating_fetch(aid, **kw):
            ctrl.detail_view._view_generation = 6
            return thnn_report

        ctrl._course_activity_service = SimpleNamespace(
            fetch_quiz_review_report=_mutating_fetch
        )
        await ctrl._open_dashboard_quiz_review(activity, attempt_meta)
        assert len(shown_dialogs) == 1  # unchanged!
        assert webview_fallbacks == []

    asyncio.run(_run())


def test_detail_view_open_quiz_review_runs_off_ui_thread_guards_staleness_and_handles_denied():
    import threading

    async def _run():
        main_tid = threading.get_ident()
        parse_tids: list[int] = []
        shown_dialogs: list[ft.AlertDialog] = []
        webview_calls: list[tuple] = []

        page = SimpleNamespace(
            overlay=[],
            web=False,
            platform="windows",
            width=1120,
            height=760,
            update=lambda: None,
            show_dialog=lambda d: shown_dialogs.append(d),
            pop_dialog=lambda: None,
            run_task=lambda *_a: None,
        )

        # Case A: review_not_permitted shows notice without falling through to WebView
        def denied_open(u):
            parse_tids.append(threading.get_ident())
            return (
                "https://courses.ut.edu.vn/mod/quiz/view.php?id=779484",
                '<div id="region-main"><div class="noreviewmessage">Review not permitted</div></div>',
                False,
            )

        client = SimpleNamespace(
            moodle_site_origin="https://courses.ut.edu.vn",
            open_session_url=denied_open,
        )
        dview = DetailView(
            page,
            on_close=lambda: None,
            get_client=lambda: client,
            on_open_url=lambda u, t="": webview_calls.append((u, t)),
        )
        dview.update_detail(
            {
                "id": "courses:quiz",
                "type": "quiz",
                "title": "Midterm",
                "url": "https://courses.ut.edu.vn/mod/quiz/view.php?id=779484",
                "site_identity": "courses",
                "details": {
                    "quiz_review_permitted": True,
                    "quiz_review_url": "https://courses.ut.edu.vn/mod/quiz/review.php?attempt=5611371&cmid=779484&showall=1",
                    "quiz_review_attempt_id": 5611371,
                },
            }
        )
        await dview._open_quiz_review(None)
        assert parse_tids and parse_tids[0] != main_tid
        assert dview._quiz_runtime_notice.visible is True
        assert "not permitted" in dview._quiz_runtime_notice.value.casefold()
        assert webview_calls == []
        assert shown_dialogs == []

        # Case B: stale navigation during worker fetch aborts without showing dialog
        def stale_open(u):
            dview._view_generation += 1
            return (
                u,
                '<div id="region-main"><div class="que truefalse correct"><div class="info"><span class="qno">1</span></div><div class="content"><div class="qtext">Q1</div></div></div></div>',
                False,
            )

        client.open_session_url = stale_open
        await dview._open_quiz_review(None)
        assert shown_dialogs == []
        assert webview_calls == []

    asyncio.run(_run())


def test_quiz_activity_view_emits_graded_for_scored_mcq_and_submitted_when_ungraded(
    monkeypatch,
):
    monkeypatch.setattr(QuizActivityView, "_load_async", lambda _self: None)
    emitted: list[tuple[str, str]] = []
    mod = CourseModuleItem(
        cmid=164518,
        instance_id=0,
        modname="quiz",
        name="Unit 4",
        section_id=1,
        web_url="https://thnn.ut.edu.vn/mod/quiz/view.php?id=164518",
    )
    view = QuizActivityView(
        source="thnn",
        course_id=202,
        module=mod,
        activity_service=SimpleNamespace(),  # type: ignore[arg-type]
        on_close=lambda: None,
        on_open_webview=lambda _t, _u: None,
        on_status_changed=lambda u, s: emitted.append((u, s)),
    )

    # Auto-graded MCQ -> emits "graded", never downgrades to "submitted"
    view.apply_summary(
        QuizActivitySummary(
            cmid=164518,
            quiz_id=0,
            title="Unit 4",
            web_url=mod.web_url,
            attempts=(
                QuizAttemptInfo(
                    attempt_number=1,
                    attempt_id=902,
                    state="Đã hoàn thành",
                    score_text="8,75 out of 10,00 (87,5%)",
                    has_grade=True,
                    grade_value=8.75,
                ),
            ),
        )
    )
    assert emitted[-1] == (mod.web_url, "graded")

    # Ungraded / essay waiting for grading -> emits "submitted"
    view.apply_summary(
        QuizActivitySummary(
            cmid=164518,
            quiz_id=0,
            title="Unit 4",
            web_url=mod.web_url,
            attempts=(
                QuizAttemptInfo(
                    attempt_number=1,
                    attempt_id=903,
                    state="Đã hoàn thành",
                    score_text="Not yet graded",
                ),
            ),
        )
    )
    assert emitted[-1] == (mod.web_url, "submitted")


def test_parser_edge_cases_feedback_prose_fallback_max_review_notice_and_dates():
    # 1. #feedback prose ("Hoàn thành bài 2!") must NOT trigger final_grade_value or "graded"
    # 2. 4.3 multi-col: blank grade cell + marks "18,00" must use Marks max (20.0), not Grade max (10.0)
    # 3. Vietnamese .activity-dates parsed to real non-zero Unix epochs
    html_prose = """<div id="region-main">
      <div class="activity-dates">
        <div><strong>Mở:</strong> Thứ Hai, 1 Tháng Mười Hai 2025, 8:00 SA</div>
        <div><strong>Đóng:</strong> Chủ Nhật, 7 Tháng 12 2025, 11:59 CH</div>
      </div>
      <table class="quizattemptsummary">
        <thead>
          <tr><th>Làm lại</th><th>Trạng thái</th><th>Điểm / 20,00</th><th>Điểm / 10,00</th><th>Xem lại</th></tr>
        </thead>
        <tbody>
          <tr>
            <td>1</td>
            <td>Đã xong</td>
            <td>18,00</td>
            <td>-</td>
            <td>Không được phép</td>
          </tr>
        </tbody>
      </table>
      <div id="feedback"><h3>Hoàn thành bài 2!</h3></div>
    </div>"""
    ov = parse_quiz_overview_html(
        html_prose, "https://courses.ut.edu.vn/mod/quiz/view.php?id=555"
    )
    assert ov.final_grade_value is None
    assert ov.final_grade_text == ""
    assert ov.attempts[0].grade_value == 18.0
    assert ov.attempts[0].max_grade == 20.0
    assert ov.time_open > 0
    assert ov.time_close > ov.time_open

    # Unscored essay attempt + prose #feedback -> canonical_submission_status stays "submitted"
    html_ungraded_prose = """<div id="region-main">
      <table class="quizattemptsummary">
        <thead><tr><th>Trạng thái</th><th>Điểm / 10,00</th><th>Xem lại</th></tr></thead>
        <tbody><tr><td>Đã xong</td><td>Chưa được chấm</td><td></td></tr></tbody>
      </table>
      <div id="feedback"><h3>Hoàn thành bài 2!</h3></div>
    </div>"""
    ov_ungraded = parse_quiz_overview_html(
        html_ungraded_prose, "https://courses.ut.edu.vn/mod/quiz/view.php?id=556"
    )
    assert ov_ungraded.final_grade_value is None
    assert ov_ungraded.canonical_submission_status == "submitted"

    # 4. 4.5 card with "Not permitted" outside .noreviewmessage must NOT dump whole table into review_notice,
    #    and marks_rows + single diem_rows must preserve marks_text
    html_card = """<div id="region-main">
      <div class="activity-dates">
        <div><strong>Opened:</strong> Monday, 1 December 2025, 8:00 AM</div>
        <div><strong>Closed:</strong> Friday, 12 December 2025, 11:59 PM</div>
      </div>
      <div class="card">
        <div class="card-header"><h4 class="card-title">Attempt 1</h4></div>
        <div class="card-body">
          <table class="quizreviewsummary">
            <tbody>
              <tr><th>Status</th><td>Finished</td></tr>
              <tr><th>Duration</th><td>15 mins</td></tr>
              <tr><th>Marks</th><td>16,00/20,00</td></tr>
              <tr><th>Điểm</th><td>8,00 trên 10,00 (80%)</td></tr>
            </tbody>
          </table>
          <p class="text-muted">Not permitted at this time</p>
        </div>
      </div>
    </div>"""
    ov45 = parse_quiz_overview_html(
        html_card, "https://thnn.ut.edu.vn/mod/quiz/view.php?id=164518"
    )
    assert ov45.time_open > 0
    assert ov45.time_close > ov45.time_open
    assert ov45.attempts[0].marks_text == "16,00/20,00"
    assert ov45.attempts[0].grade_value == 8.0
    assert ov45.attempts[0].review_notice == "Not permitted at this time"
    assert "Duration" not in ov45.attempts[0].review_notice
    assert "16,00/20,00" not in ov45.attempts[0].review_notice


def test_preflight_validation_failed_has_explicit_vietnamese_ui_messages():
    async def _run():
        page = SimpleNamespace(
            overlay=[],
            web=False,
            platform="windows",
            width=1120,
            height=760,
            update=lambda: None,
            show_dialog=lambda _d: None,
            pop_dialog=lambda: None,
            run_task=lambda *_a: None,
        )
        dview = DetailView(page, on_close=lambda: None)
        dview.update_detail(
            {
                "id": "courses:quiz:52",
                "type": "quiz",
                "title": "Quiz 52",
                "url": "https://courses.ut.edu.vn/mod/quiz/view.php?id=52",
            }
        )
        await dview._on_quiz_entry_unavailable(
            {"url": "https://courses.ut.edu.vn/mod/quiz/view.php?id=52"},
            "preflight_validation_failed",
        )
        assert dview._quiz_runtime_notice.visible is True
        assert "điều kiện trước khi làm bài" in dview._quiz_runtime_notice.value.casefold()

        notices: list[str] = []
        ctrl = AppController.__new__(AppController)
        ctrl._sync_quiz_immersive = Mock()
        ctrl._active_course_quiz_overlay = lambda _a=None: SimpleNamespace(
            reload=Mock(),
            set_runtime_notice=lambda m: notices.append(m),
        )
        await ctrl._on_course_quiz_entry_unavailable(
            {"url": "https://courses.ut.edu.vn/mod/quiz/view.php?id=52"},
            "preflight_validation_failed",
        )
        assert notices and "điều kiện trước khi làm bài" in notices[0].casefold()

    asyncio.run(_run())


