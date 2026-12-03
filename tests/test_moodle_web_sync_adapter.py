"""TDD tests for Task 3: MoodleWebSyncAdapter, /pluginfile.php guard, and secondary bugs."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import io
import threading
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import pytest

import config
from core.client import MoodleClient
from core.data_orchestrator import DataOrchestrator
from core.moodle.capability_gate import WsCapabilityGate
from core.moodle.web_sync_adapter import (
    MoodleWebSyncAdapter,
    normalize_pluginfile_url,
)
from core.moodle_service import MoodleService
from core.notification_types import classify_uth_activity_site
from core.quiz_player import acquire_quiz_session_lease, quiz_session_key
from core.sync_coordinator import ActivitySyncCoordinator
from gui.app_controller import AppController
from gui.controllers.refresh_coordinator import status_hydration_candidates
from notifiers.windows import WindowsNotifier


class _FixedClock:
    def __init__(self, dt: datetime, mono: float = 1000.0):
        self._epoch = dt.timestamp()
        self._mono = mono

    def now_epoch(self) -> float:
        return self._epoch

    def monotonic(self) -> float:
        return self._mono


class _FakeWebTransport:
    """In-memory MoodleTransportPort double recording all AJAX & HTML calls."""

    def __init__(
        self,
        origin: str,
        *,
        batch_handler,
        html_pages: dict[str, tuple[str, str]] | None = None,
        server_date_ts: int | None = None,
    ):
        self.moodle_site_origin = origin
        self._batch_handler = batch_handler
        self._html_pages = dict(html_pages or {})
        self.last_server_date_ts = server_date_ts
        self.batch_calls: list[list[tuple[str, dict[str, Any]]]] = []
        self.opened_urls: list[str] = []

    def call_ajax_batch(
        self,
        calls,
        *,
        timeout: float = 20.0,
        allow_retry_on_session_expiry: bool = True,
    ) -> list[dict[str, Any]]:
        del timeout, allow_retry_on_session_expiry
        normalized = [(str(fn), dict(args or {})) for fn, args in calls]
        self.batch_calls.append(normalized)
        return self._batch_handler(normalized)

    def open_session_url(self, url: str) -> tuple[str, str, bool]:
        self.opened_urls.append(url)
        if url in self._html_pages:
            final_url, body = self._html_pages[url]
            return final_url, body, False
        path = urlsplit(url).path
        query = urlsplit(url).query
        key = f"{path}?{query}" if query else path
        if key in self._html_pages:
            final_url, body = self._html_pages[key]
            return final_url, body, False
        raise KeyError(f"Unexpected HTML URL requested: {url}")


def test_tier1_batch_starts_both_timesort_and_monthly_at_month_minus_1_and_filters_events():
    now_dt = datetime(2026, 12, 3, 10, 0, 0)
    month_minus_1_start_ts = int(datetime(2026, 11, 1, 0, 0, 0).timestamp())
    nov29_ts = int(datetime(2026, 11, 29, 23, 59, 0).timestamp())
    nov28_ts = int(datetime(2026, 11, 28, 23, 59, 0).timestamp())
    dec10_open_ts = int(datetime(2026, 12, 10, 8, 0, 0).timestamp())
    dec12_close_ts = int(datetime(2026, 12, 12, 23, 59, 0).timestamp())
    dec15_gs_ts = int(datetime(2026, 12, 15, 18, 0, 0).timestamp())
    dec16_gm_ts = int(datetime(2026, 12, 16, 9, 0, 0).timestamp())

    origin = "https://courses.ut.edu.vn"

    assign_nov29_ev = {
        "id": 5001,
        "name": "Lab Nov 29 is due",
        "modulename": "assign",
        "eventtype": "due",
        "instance": 701,
        "timestart": nov29_ts,
        "timesort": nov29_ts,
        "url": f"{origin}/mod/assign/view.php?id=1001",
        "viewurl": f"{origin}/calendar/view.php?view=day&time={nov29_ts}",
        "course": {"id": 10, "fullname": "Software Engineering"},
        "action": {"name": "Add submission", "url": f"{origin}/mod/assign/view.php?id=1001", "actionable": True},
    }
    assign_nov28_closed_ev = {
        "id": 5002,
        "name": "Lab Nov 28 closed",
        "modulename": "assign",
        "eventtype": "due",
        "instance": 702,
        "timestart": nov28_ts,
        "timesort": nov28_ts,
        "url": f"{origin}/mod/assign/view.php?id=1002",
        "viewurl": f"{origin}/calendar/view.php?view=day&time={nov28_ts}",
        "course": {"id": 10, "fullname": "Software Engineering"},
        "action": {"name": "Add submission", "url": f"{origin}/mod/assign/view.php?id=1002", "actionable": False},
    }
    quiz_open_only_ev = {
        "id": 5003,
        "name": "Quiz 1 opens",
        "modulename": "quiz",
        "eventtype": "open",
        "instance": 801,
        "timestart": dec10_open_ts,
        "timesort": dec10_open_ts,
        "url": f"{origin}/mod/quiz/view.php?id=2001",
        "viewurl": f"{origin}/calendar/view.php?view=day&time={dec10_open_ts}",
        "course": {"id": 10, "fullname": "Software Engineering"},
    }
    quiz_open_orphan_ev = {
        "id": 5004,
        "name": "Quiz Open Only opens",
        "modulename": "quiz",
        "eventtype": "open",
        "instance": 802,
        "timestart": dec10_open_ts,
        "timesort": dec10_open_ts,
        "url": f"{origin}/mod/quiz/view.php?id=2002",
        "viewurl": f"{origin}/calendar/view.php?view=day&time={dec10_open_ts}",
        "course": {"id": 10, "fullname": "Software Engineering"},
    }
    quiz_close_ev = {
        "id": 5005,
        "name": "Quiz 1 closes",
        "modulename": "quiz",
        "eventtype": "close",
        "instance": 801,
        "timestart": dec12_close_ts,
        "timesort": dec12_close_ts,
        "url": f"{origin}/mod/quiz/view.php?id=2001",
        "viewurl": f"{origin}/calendar/view.php?view=day&time={dec12_close_ts}",
        "course": {"id": 10, "fullname": "Software Engineering"},
    }
    gradingdue_ev = {
        "id": 5006,
        "name": "Grading reminder",
        "modulename": "assign",
        "eventtype": "gradingdue",
        "timestart": dec12_close_ts,
        "timesort": dec12_close_ts,
        "url": f"{origin}/mod/assign/view.php?id=1099",
        "course": {"id": 10, "fullname": "Software Engineering"},
    }
    non_module_ev = {
        "id": 5007,
        "name": "Holiday",
        "modulename": "",
        "eventtype": "site",
        "timestart": dec12_close_ts,
        "timesort": dec12_close_ts,
        "url": f"{origin}/calendar/view.php?view=day",
    }
    groupselect_ev = {
        "id": 5008,
        "name": "Chọn nhóm đồ án",
        "modulename": "groupselect",
        "eventtype": "due",
        "timestart": dec15_gs_ts,
        "timesort": dec15_gs_ts,
        "url": f"{origin}/mod/groupselect/view.php?id=3001",
        "viewurl": f"{origin}/calendar/view.php?view=day&time={dec15_gs_ts}",
        "course": {"id": 10, "fullname": "Software Engineering"},
    }
    googlemeet_ev = {
        "id": 5009,
        "name": "Buổi học online Google Meet",
        "modulename": "googlemeet",
        "eventtype": "googlemeet_event",
        "timestart": dec16_gm_ts,
        "timesort": dec16_gm_ts,
        "url": f"{origin}/mod/googlemeet/view.php?id=3002",
        "viewurl": f"{origin}/calendar/view.php?view=day&time={dec16_gm_ts}",
        "course": {"id": 10, "fullname": "Software Engineering"},
    }

    def handle_batch(calls):
        out = []
        for idx, (fn, args) in enumerate(calls):
            if fn == "core_session_time_remaining":
                out.append({"index": idx, "error": False, "data": {"userid": 42, "timeremaining": 3500}})
            elif fn == "core_course_get_enrolled_courses_by_timeline_classification":
                out.append(
                    {
                        "index": idx,
                        "error": False,
                        "data": {
                            "courses": [{"id": 10, "fullname": "Software Engineering"}],
                            "nextoffset": 1,
                        },
                    }
                )
            elif fn == "core_calendar_get_action_events_by_timesort":
                out.append(
                    {
                        "index": idx,
                        "error": False,
                        "data": {
                            "events": [assign_nov29_ev, assign_nov28_closed_ev],
                            "moreevents": False,
                            "lastid": 5002,
                        },
                    }
                )
            elif fn == "core_calendar_get_calendar_monthly_view":
                m = args["month"]
                if m == 11:
                    # Multi-day duplicate event id=5001 across two days
                    weeks = [
                        {
                            "days": [
                                {"events": [assign_nov29_ev, assign_nov28_closed_ev]},
                                {"events": [assign_nov29_ev]},
                            ]
                        }
                    ]
                elif m == 12:
                    weeks = [
                        {
                            "days": [
                                {
                                    "events": [
                                        quiz_open_only_ev,
                                        quiz_open_orphan_ev,
                                        quiz_close_ev,
                                        gradingdue_ev,
                                        non_module_ev,
                                        groupselect_ev,
                                        googlemeet_ev,
                                    ]
                                }
                            ]
                        }
                    ]
                else:
                    weeks = [{"days": [{"events": []}]}]
                out.append({"index": idx, "error": False, "data": {"weeks": weeks}})
            else:
                raise AssertionError(f"Unexpected RPC: {fn}")
        return out

    assign_index_html = """
    <div id="region-main">
      <table class="generaltable">
        <tbody>
          <tr><td colspan="5" class="tabledivider"></td></tr>
          <tr>
            <td>Week 1</td>
            <td><a href="https://courses.ut.edu.vn/mod/assign/view.php?id=1001">Lab Nov 29</a></td>
            <td>29 Nov</td>
            <td>Không có bài nộp</td>
            <td>-</td>
          </tr>
          <tr>
            <td>Week 1</td>
            <td><a href="https://courses.ut.edu.vn/mod/assign/view.php?id=1002">Lab Nov 28</a></td>
            <td>28 Nov</td>
            <td>No submission</td>
            <td>-</td>
          </tr>
        </tbody>
      </table>
    </div>
    """
    quiz_index_html = """
    <div id="region-main">
      <table class="generaltable">
        <tbody>
          <tr>
            <td>Week 2</td>
            <td><a href="view.php?id=2001">Quiz 1</a></td>
            <td>12 Dec</td>
            <td>9.50 / 10.00</td>
          </tr>
        </tbody>
      </table>
    </div>
    """

    transport = _FakeWebTransport(
        origin,
        batch_handler=handle_batch,
        html_pages={
            f"{origin}/mod/assign/index.php?id=10": (
                f"{origin}/mod/assign/index.php?id=10",
                assign_index_html,
            ),
            f"{origin}/mod/quiz/index.php?id=10": (
                f"{origin}/mod/quiz/index.php?id=10",
                quiz_index_html,
            ),
        },
        server_date_ts=1_796_292_000,
    )
    adapter = MoodleWebSyncAdapter(
        transport,
        "courses",
        is_moodle_45=False,
        clock=_FixedClock(now_dt),
    )

    result = adapter.fetch_site_activities(
        include_past_due=False,
        fetch_months=1,
        last_server_ts=None,
        force_full_tier2=True,
    )

    assert result.ok is True
    assert result.userid == 42
    assert result.server_ts == 1_796_292_000

    # Verify Tier-1 single batch shape & parameters
    tier1 = transport.batch_calls[0]
    methods = [m for m, _ in tier1]
    assert "core_course_get_enrolled_users_by_cmid" not in methods
    assert methods[0] == "core_session_time_remaining"
    assert methods[1] == "core_course_get_enrolled_courses_by_timeline_classification"
    assert tier1[1][1]["classification"] == "allincludinghidden"
    assert tier1[1][1]["limit"] == 0
    assert methods[2] == "core_calendar_get_action_events_by_timesort"
    assert tier1[2][1]["timesortfrom"] == month_minus_1_start_ts
    monthly_calls = [(a["year"], a["month"], a["courseid"]) for m, a in tier1 if m == "core_calendar_get_calendar_monthly_view"]
    assert monthly_calls == [(2026, 11, 1), (2026, 12, 1), (2027, 1, 1)]

    # Verify dedup, filtering, URL choice, quiz:open -> open_time, late_allowed
    by_url = {act["url"]: act for act in result.activities}
    assert len(result.activities) == 5  # nov29, nov28, quiz_close, groupselect, googlemeet
    assert all("/calendar/view.php" not in act["url"] for act in result.activities)

    deadline_ids = {act["id"] for act in result.activities}
    assert "5003" not in deadline_ids
    assert "5004" not in deadline_ids
    assert "5006" not in deadline_ids  # gradingdue dropped
    assert "5007" not in deadline_ids  # non-module dropped

    assign_nov29 = by_url[f"{origin}/mod/assign/view.php?id=1001"]
    assert assign_nov29["late_status"] == "late_allowed"
    assert assign_nov29["cutoff_date"] == 0
    assert assign_nov29["submission_status"] == "not_submitted"
    assert assign_nov29["urgency"] == "critical"

    assign_nov28 = by_url[f"{origin}/mod/assign/view.php?id=1002"]
    assert assign_nov28["late_status"] == "closed"

    quiz1 = by_url[f"{origin}/mod/quiz/view.php?id=2001"]
    assert quiz1["details"]["open_time"] == datetime.fromtimestamp(dec10_open_ts).isoformat()
    assert quiz1["submission_status"] == "graded"

    assert f"{origin}/mod/groupselect/view.php?id=3001" in by_url
    assert f"{origin}/mod/googlemeet/view.php?id=3002" in by_url


def test_tier2_updates_since_uses_server_date_minus_60s_and_skips_thnn_quiz_index():
    now_dt = datetime(2026, 12, 3, 10, 0, 0)
    prev_month_quiz_ts = int(datetime(2026, 11, 20, 23, 59, 0).timestamp())
    curr_month_quiz_ts = int(datetime(2026, 12, 15, 23, 59, 0).timestamp())

    # --- Part A: courses (Moodle 4.3) delta pruning + urljoin + month_-1 quiz scope ---
    courses_origin = "https://courses.ut.edu.vn"
    updates_calls: list[dict[str, Any]] = []

    def courses_batch(calls):
        out = []
        for idx, (fn, args) in enumerate(calls):
            if fn == "core_session_time_remaining":
                out.append({"index": idx, "error": False, "data": {"userid": 42, "timeremaining": 3500}})
            elif fn == "core_course_get_enrolled_courses_by_timeline_classification":
                out.append(
                    {
                        "index": idx,
                        "error": False,
                        "data": {
                            "courses": [
                                {"id": 10, "fullname": "Changed Course"},
                                {"id": 20, "fullname": "Unchanged Course"},
                            ],
                            "nextoffset": 2,
                        },
                    }
                )
            elif fn == "core_calendar_get_action_events_by_timesort":
                out.append({"index": idx, "error": False, "data": {"events": [], "moreevents": False}})
            elif fn == "core_calendar_get_calendar_monthly_view":
                m = args["month"]
                if m == 11:
                    evs = [
                        {
                            "id": 8101,
                            "name": "Old Nov Quiz closes",
                            "modulename": "quiz",
                            "eventtype": "close",
                            "timestart": prev_month_quiz_ts,
                            "timesort": prev_month_quiz_ts,
                            "url": f"{courses_origin}/mod/quiz/view.php?id=4001",
                            "course": {"id": 10, "fullname": "Changed Course"},
                        }
                    ]
                elif m == 12:
                    evs = [
                        {
                            "id": 8102,
                            "name": "Dec Quiz Graded closes",
                            "modulename": "quiz",
                            "eventtype": "close",
                            "timestart": curr_month_quiz_ts,
                            "timesort": curr_month_quiz_ts,
                            "url": f"{courses_origin}/mod/quiz/view.php?id=4002",
                            "course": {"id": 10, "fullname": "Changed Course"},
                        },
                        {
                            "id": 8103,
                            "name": "Dec Quiz Hidden Grade closes",
                            "modulename": "quiz",
                            "eventtype": "close",
                            "timestart": curr_month_quiz_ts,
                            "timesort": curr_month_quiz_ts,
                            "url": f"{courses_origin}/mod/quiz/view.php?id=4003",
                            "course": {"id": 10, "fullname": "Changed Course"},
                        },
                        {
                            "id": 8104,
                            "name": "Unchanged Course Assign",
                            "modulename": "assign",
                            "eventtype": "due",
                            "timestart": curr_month_quiz_ts,
                            "timesort": curr_month_quiz_ts,
                            "url": f"{courses_origin}/mod/assign/view.php?id=4004",
                            "course": {"id": 20, "fullname": "Unchanged Course"},
                        },
                    ]
                else:
                    evs = []
                out.append({"index": idx, "error": False, "data": {"weeks": [{"days": [{"events": evs}]}]}})
            elif fn == "core_course_get_updates_since":
                updates_calls.append(dict(args))
                if args["courseid"] == 10:
                    out.append({"index": idx, "error": False, "data": {"instances": [{"id": 4002}], "warnings": []}})
                else:
                    # Benign missingcallback warning + empty instances -> MUST be skipped!
                    out.append(
                        {
                            "index": idx,
                            "error": False,
                            "data": {
                                "instances": [],
                                "warnings": [{"warningcode": "missingcallback", "message": "mod_attendance"}],
                            },
                        }
                    )
            else:
                raise AssertionError(f"Unexpected RPC: {fn}")
        return out

    courses_quiz_index_html = """
    <div id="region-main">
      <table class="generaltable">
        <tbody>
          <tr><td><a href="view.php?id=4001">Old Nov Quiz</a></td><td>20 Nov</td><td></td></tr>
          <tr><td><a href="view.php?id=4002">Dec Quiz Graded</a></td><td>15 Dec</td><td>8.00 / 10.00</td></tr>
          <tr><td><a href="view.php?id=4003">Dec Quiz Hidden Grade</a></td><td>15 Dec</td><td>-</td></tr>
        </tbody>
      </table>
    </div>
    """
    courses_quiz_4003_view_html = """
    <div id="region-main">
      <table class="quizattemptsummary">
        <thead><tr><th>Làm lại</th><th>Trạng thái</th><th>Điểm</th></tr></thead>
        <tbody><tr><td>1</td><td>Đã xong<span class="statedetails">Nộp lúc 10:00</span></td><td>Chưa chấm</td></tr></tbody>
      </table>
    </div>
    """
    courses_transport = _FakeWebTransport(
        courses_origin,
        batch_handler=courses_batch,
        html_pages={
            f"{courses_origin}/mod/quiz/index.php?id=10": (
                f"{courses_origin}/mod/quiz/index.php?id=10",
                courses_quiz_index_html,
            ),
            f"{courses_origin}/mod/quiz/view.php?id=4003": (
                f"{courses_origin}/mod/quiz/view.php?id=4003",
                courses_quiz_4003_view_html,
            ),
        },
        server_date_ts=1_796_292_500,
    )
    courses_adapter = MoodleWebSyncAdapter(
        courses_transport,
        "courses",
        is_moodle_45=False,
        clock=_FixedClock(now_dt),
    )

    last_server_ts = 1_796_292_000
    c_res = courses_adapter.fetch_site_activities(
        include_past_due=False,
        fetch_months=1,
        last_server_ts=last_server_ts,
        force_full_tier2=False,
    )

    assert len(updates_calls) == 2
    for call in updates_calls:
        assert call["since"] == last_server_ts - 60
        assert call["filter"] == ["configuration", "completion", "gradeitems"]

    # Course 20 had missingcallback warning + empty instances -> 0 HTML fetches for course 20
    assert not any("id=20" in u for u in courses_transport.opened_urls)
    # Closed month_-1 quiz (4001) with blank grade MUST NOT be crawled via quiz/view.php!
    closed_prev_month_quiz_view_calls = sum(
        1 for u in courses_transport.opened_urls if "mod/quiz/view.php?id=4001" in u
    )
    assert closed_prev_month_quiz_view_calls == 0

    c_by_url = {a["url"]: a for a in c_res.activities}
    # Relative href="view.php?id=4002" resolved via urljoin -> graded
    assert c_by_url[f"{courses_origin}/mod/quiz/view.php?id=4002"]["submission_status"] == "graded"
    # Blank grade on 4003 NEVER assumed not_submitted -> crawled quiz/view.php -> submitted ("Đã xong")
    assert c_by_url[f"{courses_origin}/mod/quiz/view.php?id=4003"]["submission_status"] == "submitted"
    # Closed month_-1 quiz 4001 with blank grade NEVER classified as not_submitted
    assert c_by_url[f"{courses_origin}/mod/quiz/view.php?id=4001"]["submission_status"] == "unknown"

    # --- Part B: thnn (Moodle 4.5) skips /mod/quiz/index.php completely ---
    thnn_origin = "https://thnn.ut.edu.vn"

    def thnn_batch(calls):
        out = []
        for idx, (fn, args) in enumerate(calls):
            if fn == "core_session_time_remaining":
                out.append({"index": idx, "error": False, "data": {"userid": 99, "timeremaining": 3500}})
            elif fn == "core_course_get_enrolled_courses_by_timeline_classification":
                out.append(
                    {
                        "index": idx,
                        "error": False,
                        "data": {"courses": [{"id": 55, "fullname": "English 4"}], "nextoffset": 1},
                    }
                )
            elif fn == "core_calendar_get_action_events_by_timesort":
                out.append({"index": idx, "error": False, "data": {"events": [], "moreevents": False}})
            elif fn == "core_calendar_get_calendar_monthly_view":
                m = args["month"]
                if m == 11:
                    evs = [
                        {
                            "id": 9101,
                            "name": "THNN Old Quiz closes",
                            "modulename": "quiz",
                            "eventtype": "close",
                            "timestart": prev_month_quiz_ts,
                            "timesort": prev_month_quiz_ts,
                            "url": f"{thnn_origin}/mod/quiz/view.php?id=7001",
                            "course": {"id": 55, "fullname": "English 4"},
                        }
                    ]
                elif m == 12:
                    evs = [
                        {
                            "id": 9102,
                            "name": "THNN Dec Quiz closes",
                            "modulename": "quiz",
                            "eventtype": "close",
                            "timestart": curr_month_quiz_ts,
                            "timesort": curr_month_quiz_ts,
                            "url": f"{thnn_origin}/mod/quiz/view.php?id=7002",
                            "course": {"id": 55, "fullname": "English 4"},
                        }
                    ]
                else:
                    evs = []
                out.append({"index": idx, "error": False, "data": {"weeks": [{"days": [{"events": evs}]}]}})
            else:
                raise AssertionError(f"Unexpected THNN RPC: {fn}")
        return out

    thnn_m45_quiz_view = """
    <div id="region-main">
      <div class="card">
        <div class="card-body">
          <h4 class="card-title">Attempt 1</h4>
          <table class="quizreviewsummary">
            <tbody>
              <tr><th>Status</th><td>Finished</td></tr>
              <tr><th>Grade</th><td>9.00 out of 10.00 (90%)</td></tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
    """
    thnn_transport = _FakeWebTransport(
        thnn_origin,
        batch_handler=thnn_batch,
        html_pages={
            f"{thnn_origin}/mod/quiz/view.php?id=7002": (
                f"{thnn_origin}/mod/quiz/view.php?id=7002",
                thnn_m45_quiz_view,
            ),
        },
        server_date_ts=1_796_292_500,
    )
    thnn_adapter = MoodleWebSyncAdapter(
        thnn_transport,
        "thnn",
        is_moodle_45=True,
        clock=_FixedClock(now_dt),
    )

    t_res = thnn_adapter.fetch_site_activities(
        include_past_due=False,
        fetch_months=1,
        last_server_ts=None,
        force_full_tier2=True,
    )

    thnn_urls = thnn_transport.opened_urls
    assert all("/mod/quiz/index.php" not in u for u in thnn_urls)
    assert all("id=7001" not in u for u in thnn_urls)
    t_by_url = {a["url"]: a for a in t_res.activities}
    assert t_by_url[f"{thnn_origin}/mod/quiz/view.php?id=7002"]["submission_status"] == "graded"


def test_non_ws_disables_background_detail_prefetch_and_normalizes_pluginfile_and_clamps_windows_wait(
    monkeypatch,
):
    # 1. AppController Builder Check #1: Non-WS disables background prefetch, keeps on-demand detail
    gate = WsCapabilityGate()
    gate.record_ws_disabled("https://courses.ut.edu.vn", "enablewsdescription")

    fake_courses_client = SimpleNamespace(
        moodle_site_origin="https://courses.ut.edu.vn",
        ws_gate=gate,
        has_site_credentials=True,
        can_access_web_session=lambda: True,
    )
    fake_thnn_client = SimpleNamespace(
        moodle_site_origin="https://thnn.ut.edu.vn",
        ws_gate=gate,
        has_site_credentials=True,
        can_access_web_session=lambda: True,
    )
    ctrl = AppController.__new__(AppController)
    ctrl.orchestrator = SimpleNamespace(
        client=fake_courses_client,
        thnn_client=fake_thnn_client,
    )
    monkeypatch.setattr(config.settings, "UTH_USERNAME", "2251120001")
    monkeypatch.setattr(config.settings, "MOODLE_WS_TOKEN", "stale-ws-token")

    assert ctrl.should_background_prefetch_details() is False
    assert ctrl.can_fetch_activity_detail() is True

    # 2. normalize_pluginfile_url strips /webservice/ and token=
    normalized = normalize_pluginfile_url(
        "https://courses.ut.edu.vn/webservice/pluginfile.php/42/mod_assign/intro/spec.pdf?token=abc123&forcedownload=1"
    )
    assert normalized == "https://courses.ut.edu.vn/pluginfile.php/42/mod_assign/intro/spec.pdf?forcedownload=1"
    assert "token=" not in normalized
    assert "/webservice/" not in normalized

    # 3. MoodleClient.download_session_file normalizes URL + rejects text/html for .pdf
    client = MoodleClient("https://courses.ut.edu.vn", ws_gate=gate, session_store=None)
    client._sesskey = "sk_valid"
    client._session_owner = "2251120001"
    client._session_generation = 1
    captured_urls: list[str] = []

    class _FakeResp:
        def __init__(self, final_url: str, body: bytes, content_type: str):
            self.status = 200
            self._final_url = final_url
            self._buf = io.BytesIO(body)
            self.headers = {"Content-Type": content_type, "Date": "Thu, 03 Dec 2026 08:30:00 GMT"}

        def geturl(self):
            return self._final_url

        def read(self, n=-1):
            return self._buf.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    class _FakeOpener:
        def __init__(self, resp_factory):
            self._factory = resp_factory

        def open(self, req, timeout=60):
            del timeout
            captured_urls.append(req.full_url)
            return self._factory(req.full_url)

    # Return text/html error page for a .pdf download -> MUST be rejected (None)
    client._html_opener = _FakeOpener(
        lambda u: _FakeResp(u, b"<html><body>Error</body></html>", "text/html; charset=utf-8")
    )
    res_html = client.download_session_file(
        "https://courses.ut.edu.vn/webservice/pluginfile.php/42/mod_assign/intro/doc.pdf?token=secret"
    )
    assert res_html is None
    assert captured_urls[-1] == "https://courses.ut.edu.vn/pluginfile.php/42/mod_assign/intro/doc.pdf"

    # Return genuine PDF bytes -> MUST succeed
    client._html_opener = _FakeOpener(
        lambda u: _FakeResp(u, b"%PDF-1.4 ok", "application/pdf")
    )
    res_pdf = client.download_session_file(
        "https://courses.ut.edu.vn/webservice/pluginfile.php/42/mod_assign/intro/doc.pdf?token=secret"
    )
    assert res_pdf == b"%PDF-1.4 ok"

    # 4. WindowsNotifier._schedule_worker clamps wait timeout <= min(3600.0, TIMEOUT_MAX / 2.0)
    notifier = WindowsNotifier.__new__(WindowsNotifier)
    notifier._ensure_schedule_runtime()
    far_future = (datetime.now() + timedelta(days=120)).isoformat()
    notifier._schedule_state = {
        "far:1": {"activity_id": "1", "scheduled_at": far_future, "deadline": far_future}
    }
    observed_timeouts: list[float | None] = []

    class _FakeCond:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def wait(self, timeout=None):
            observed_timeouts.append(timeout)
            notifier._scheduler_stopping = True
            return True

    notifier._schedule_condition = _FakeCond()
    notifier._scheduler_stopping = False
    notifier._schedule_worker()

    expected_cap = min(3600.0, float(threading.TIMEOUT_MAX) / 2.0)
    assert len(observed_timeouts) == 1
    assert observed_timeouts[0] is not None
    assert 0 < observed_timeouts[0] <= expected_cap


def test_sync_coordinator_and_orchestrator_defer_under_quiz_session_lease(monkeypatch):
    monkeypatch.setattr(config.settings, "UTH_USERNAME", "2251120001")
    monkeypatch.setattr(config.settings, "UTH_PASSWORD", "secret")
    monkeypatch.setattr(config.settings, "UTH_CREDENTIALS_ORIGIN", "https://courses.ut.edu.vn")

    key = quiz_session_key("courses", "2251120001")
    coord = ActivitySyncCoordinator(
        lambda _trigger: asyncio.sleep(0),
        interval_provider=lambda: 15,
        last_success_provider=lambda: 100.0,
        startup_grace_seconds=0,
        clock=lambda: 2000.0,
    )
    assert coord.due_at() is not None

    with acquire_quiz_session_lease(key):
        # Timer refresh MUST be paused while any QuizSessionLease is active
        assert coord.due_at() is None
        res = asyncio.run(coord.request("timer"))
        assert res.skipped_not_due is True

    # Released -> resumes cleanly
    assert coord.due_at() is not None


def test_orchestrator_non_ws_fetches_detail_html_with_intro_attachments(monkeypatch):
    gate = WsCapabilityGate()
    gate.record_ws_disabled("https://courses.ut.edu.vn", "enablewsdescription")

    orch = DataOrchestrator()
    orch.client.set_ws_gate(gate)
    monkeypatch.setattr(config.settings, "UTH_USERNAME", "2251120001")
    monkeypatch.setattr(config.settings, "UTH_PASSWORD", "secret")
    monkeypatch.setattr(config.settings, "UTH_CREDENTIALS_ORIGIN", "https://courses.ut.edu.vn")
    monkeypatch.setattr(config.settings, "MOODLE_WS_TOKEN", "")

    assign_url = "https://courses.ut.edu.vn/mod/assign/view.php?id=555"
    assign_html = """
    <div id="region-main">
      <div data-region="activity-dates">
        <div><strong>Opened:</strong> Tuesday, 1 December 2026, 8:00 AM</div>
        <div><strong>Due:</strong> Friday, 10 December 2026, 11:59 PM</div>
      </div>
      <div id="intro" class="box generalbox mod_introbox">
        <div class="no-overflow"><p>Nộp báo cáo PDF kèm mã nguồn.</p></div>
        <div class="fileuploadsubmission">
          <a href="https://courses.ut.edu.vn/webservice/pluginfile.php/99/mod_assign/introattachment/0/De_bai.pdf?token=leak">De_bai.pdf</a>
        </div>
      </div>
      <table class="submissionstatustable">
        <tbody>
          <tr><th>Trạng thái bài nộp</th><td class="submissionstatussubmitted">Đã nộp để chấm điểm</td></tr>
          <tr><th>Trạng thái chấm điểm</th><td class="submissionnotgraded">Chưa chấm</td></tr>
        </tbody>
      </table>
    </div>
    """
    monkeypatch.setattr(
        orch.client,
        "open_session_url",
        lambda u: (assign_url, assign_html, False),
    )

    detail = orch.fetch_full_details(
        {
            "id": "555",
            "url": assign_url,
            "type": "assignment",
            "course_id": 10,
            "site_identity": "courses",
            "submission_status": "unknown",
            "details": {},
        },
        force_refresh=True,
    )

    assert detail["submission_status"] == "submitted"
    assert "Nộp báo cáo PDF" in detail["details"]["description_html"]
    attachments = detail["details"].get("intro_attachments") or []
    assert len(attachments) == 1
    assert attachments[0]["name"] == "De_bai.pdf"
    assert attachments[0]["url"] == "https://courses.ut.edu.vn/pluginfile.php/99/mod_assign/introattachment/0/De_bai.pdf"


def test_notification_types_and_refresh_coordinator_web_source_tags():
    for src in ("ajax_api", "web_assign_api", "web_quiz_api"):
        assert classify_uth_activity_site("", "", src) == "courses"

    items = [
        {
            "url": "https://courses.ut.edu.vn/mod/assign/view.php?id=10",
            "type": "assignment",
            "source": "ajax_api",
            "submission_status": "not_submitted",
            "details": {},
        },
        {
            "url": "https://courses.ut.edu.vn/mod/assign/view.php?id=11",
            "type": "assignment",
            "source": "web_assign_api",
            "submission_status": "not_submitted",
            "details": {"status_data": {"Trạng thái nộp bài": "Không có bài nộp"}},
        },
    ]
    candidates = status_hydration_candidates(items)
    assert [c["url"] for c in candidates] == ["https://courses.ut.edu.vn/mod/assign/view.php?id=10"]


def test_moodle_service_routes_ajax_when_ws_gate_disabled():
    gate = WsCapabilityGate()
    gate.record_ws_disabled("https://courses.ut.edu.vn", "enablewsdescription")
    ajax_calls = []
    ws_calls = []

    class _DualClient:
        moodle_site_origin = "https://courses.ut.edu.vn"
        ws_gate = gate
        userid = 77

        def call_ws_api(self, fn, **kw):
            ws_calls.append((fn, kw))
            return {}

        def call_ajax_api(self, fn, **kw):
            ajax_calls.append((fn, kw))
            if fn == "core_course_get_enrolled_courses_by_timeline_classification":
                return {"error": False, "data": {"courses": [{"id": 10, "fullname": "CS101"}]}}
            if fn == "core_course_get_updates_since":
                return {"error": False, "data": {"instances": [{"id": 1}]}}
            return {"error": False, "data": {}}

        def download_session_file(self, url):
            return f"session:{url}".encode("utf-8")

    client = _DualClient()
    svc = MoodleService(client.call_ws_api, client=client)

    assert svc.get_current_user_id() == 77
    assert svc.get_enrolled_courses() == [{"id": 10, "fullname": "CS101"}]
    assert svc.get_course_updates_since(10, 1000) == [{"id": 1}]
    assert svc.download_file("https://courses.ut.edu.vn/pluginfile.php/1/a.pdf") == (
        b"session:https://courses.ut.edu.vn/pluginfile.php/1/a.pdf"
    )
    assert ws_calls == []
    assert len(ajax_calls) == 2


def test_tier1_paginates_allincludinghidden_by_nextoffset_and_action_events_by_aftereventid():
    now_dt = datetime(2026, 12, 3, 10, 0, 0)
    origin = "https://courses.ut.edu.vn"
    due_ts = int(datetime(2026, 12, 10, 23, 59, 0).timestamp())

    def handle_batch(calls):
        out = []
        for idx, (fn, args) in enumerate(calls):
            if fn == "core_session_time_remaining":
                out.append({"index": idx, "error": False, "data": {"userid": 42, "timeremaining": 3600}})
            elif fn == "core_course_get_enrolled_courses_by_timeline_classification":
                if args.get("offset", 0) == 0:
                    out.append(
                        {
                            "index": idx,
                            "error": False,
                            "data": {
                                "courses": [{"id": 10, "fullname": "Page 1 Course"}],
                                "nextoffset": 1000,
                            },
                        }
                    )
                else:
                    out.append(
                        {
                            "index": idx,
                            "error": False,
                            "data": {
                                "courses": [{"id": 20, "fullname": "Page 2 Course"}],
                                "nextoffset": 1001,
                            },
                        }
                    )
            elif fn == "core_calendar_get_action_events_by_timesort":
                if not args.get("aftereventid"):
                    out.append(
                        {
                            "index": idx,
                            "error": False,
                            "data": {
                                "events": [
                                    {
                                        "id": 100,
                                        "name": "Page 1 Assign",
                                        "modulename": "assign",
                                        "eventtype": "due",
                                        "timestart": due_ts,
                                        "timesort": due_ts,
                                        "url": f"{origin}/mod/assign/view.php?id=101",
                                        "course": {"id": 10, "fullname": "Page 1 Course"},
                                        "action": {"actionable": True},
                                    }
                                ],
                                "moreevents": True,
                                "lastid": 100,
                            },
                        }
                    )
                else:
                    out.append(
                        {
                            "index": idx,
                            "error": False,
                            "data": {
                                "events": [
                                    {
                                        "id": 200,
                                        "name": "Page 2 Assign",
                                        "modulename": "assign",
                                        "eventtype": "due",
                                        "timestart": due_ts,
                                        "timesort": due_ts,
                                        "url": f"{origin}/mod/assign/view.php?id=202",
                                        "course": {"id": 20, "fullname": "Page 2 Course"},
                                        "action": {"actionable": True},
                                    }
                                ],
                                "moreevents": False,
                                "lastid": 200,
                            },
                        }
                    )
            elif fn == "core_calendar_get_calendar_monthly_view":
                out.append({"index": idx, "error": False, "data": {"weeks": []}})
        return out

    # 4-column table (usesections=false): unknown status on 101 triggers assign/view.php fallback;
    # non-empty grade on 202 upgrades to graded regardless of status wording.
    assign_index_10 = """
    <div id="region-main">
      <table class="generaltable">
        <tbody>
          <tr><td><a href="">Placeholder</a></td><td></td><td></td><td></td></tr>
          <tr><td><a href="view.php?id=101">Page 1 Assign</a></td><td>10 Dec</td><td>Custom Status XYZ</td><td>-</td></tr>
        </tbody>
      </table>
    </div>
    """
    assign_view_101 = """
    <div id="region-main">
      <table class="submissionstatustable">
        <tbody><tr><th>Status</th><td class="submissionstatusdraft">Draft</td></tr></tbody>
      </table>
    </div>
    """
    assign_index_20 = """
    <div id="region-main">
      <table class="generaltable">
        <tbody>
          <tr><td><a href="view.php?id=202">Page 2 Assign</a></td><td>10 Dec</td><td>Submitted</td><td>9.25 / 10.00</td></tr>
        </tbody>
      </table>
    </div>
    """

    transport = _FakeWebTransport(
        origin,
        batch_handler=handle_batch,
        html_pages={
            f"{origin}/mod/assign/index.php?id=10": (f"{origin}/mod/assign/index.php?id=10", assign_index_10),
            f"{origin}/mod/assign/view.php?id=101": (f"{origin}/mod/assign/view.php?id=101", assign_view_101),
            f"{origin}/mod/assign/index.php?id=20": (f"{origin}/mod/assign/index.php?id=20", assign_index_20),
        },
        server_date_ts=1_796_292_100,
    )
    adapter = MoodleWebSyncAdapter(transport, "courses", is_moodle_45=False, clock=_FixedClock(now_dt))

    res = adapter.fetch_site_activities(
        include_past_due=False,
        fetch_months=1,
        last_server_ts=None,
        force_full_tier2=True,
    )

    assert len(res.courses) == 2
    assert {c["id"] for c in res.courses} == {10, 20}
    by_url = {a["url"]: a for a in res.activities}
    assert by_url[f"{origin}/mod/assign/view.php?id=101"]["submission_status"] == "draft"
    assert by_url[f"{origin}/mod/assign/view.php?id=202"]["submission_status"] == "graded"
    assert any(
        fn == "core_course_get_enrolled_courses_by_timeline_classification"
        and args.get("offset") == 1000
        and args.get("limit") == 0
        for batch in transport.batch_calls
        for fn, args in batch
    )
    assert any(
        fn == "core_calendar_get_action_events_by_timesort"
        and args.get("aftereventid") == 100
        for batch in transport.batch_calls
        for fn, args in batch
    )


def test_quiz_view_fallback_honors_include_past_due_and_injected_quiz_overview_parser():
    now_dt = datetime(2026, 12, 3, 10, 0, 0)
    prev_ts = int(datetime(2026, 11, 15, 23, 59, 0).timestamp())
    origin = "https://thnn.ut.edu.vn"
    parser_calls: list[tuple[str, str]] = []

    def custom_parser(html_text: str, final_url: str):
        parser_calls.append((html_text, final_url))
        return SimpleNamespace(attempts=[SimpleNamespace(state="in progress", grade="")], final_grade="")

    def handle_batch(calls):
        out = []
        for idx, (fn, args) in enumerate(calls):
            if fn == "core_session_time_remaining":
                out.append({"index": idx, "error": False, "data": {"userid": 55, "timeremaining": 3600}})
            elif fn == "core_course_get_enrolled_courses_by_timeline_classification":
                out.append({"index": idx, "error": False, "data": {"courses": [{"id": 7, "fullname": "EN"}], "nextoffset": 1}})
            elif fn == "core_calendar_get_action_events_by_timesort":
                out.append({"index": idx, "error": False, "data": {"events": [], "moreevents": False}})
            elif fn == "core_calendar_get_calendar_monthly_view":
                evs = (
                    [
                        {
                            "id": 9901,
                            "name": "Past Quiz closes",
                            "modulename": "quiz",
                            "eventtype": "close",
                            "timestart": prev_ts,
                            "timesort": prev_ts,
                            "url": f"{origin}/mod/quiz/view.php?id=8801",
                            "course": {"id": 7, "fullname": "EN"},
                        }
                    ]
                    if args["month"] == 11
                    else []
                )
                out.append({"index": idx, "error": False, "data": {"weeks": [{"days": [{"events": evs}]}]}})
        return out

    transport = _FakeWebTransport(
        origin,
        batch_handler=handle_batch,
        html_pages={
            f"{origin}/mod/quiz/view.php?id=8801": (
                f"{origin}/mod/quiz/view.php?id=8801",
                "<div id='region-main'>injected</div>",
            )
        },
        server_date_ts=1_796_292_100,
    )
    adapter = MoodleWebSyncAdapter(
        transport,
        "thnn",
        is_moodle_45=True,
        quiz_overview_parser=custom_parser,
        clock=_FixedClock(now_dt),
    )

    res = adapter.fetch_site_activities(
        include_past_due=True,
        fetch_months=1,
        last_server_ts=None,
        force_full_tier2=True,
    )

    assert len(parser_calls) == 1
    assert res.activities[0]["submission_status"] == "in_progress"


def test_orchestrator_non_ws_runs_courses_and_thnn_parallel_and_preserves_cache_on_quiz_lease(
    monkeypatch,
):
    gate = WsCapabilityGate()
    gate.record_ws_disabled("https://courses.ut.edu.vn", "enablewsdescription")
    monkeypatch.setattr(config.settings, "UTH_USERNAME", "2251120001")
    monkeypatch.setattr(config.settings, "UTH_PASSWORD", "secret")
    monkeypatch.setattr(config.settings, "UTH_CREDENTIALS_ORIGIN", "https://courses.ut.edu.vn")
    monkeypatch.setattr(config.settings, "MOODLE_WS_TOKEN", "")

    orch = DataOrchestrator()
    orch._ws_gate = gate
    orch.client.set_ws_gate(gate)
    orch.thnn_client.set_ws_gate(gate)

    def _empty_ok_batch(calls, **_kw):
        out = []
        for idx, (fn, _args) in enumerate(calls):
            if fn == "core_session_time_remaining":
                out.append({"index": idx, "error": False, "data": {"userid": 42, "timeremaining": 3600}})
            elif fn == "core_course_get_enrolled_courses_by_timeline_classification":
                out.append({"index": idx, "error": False, "data": {"courses": [], "nextoffset": 0}})
            elif fn == "core_calendar_get_action_events_by_timesort":
                out.append({"index": idx, "error": False, "data": {"events": [], "moreevents": False}})
            elif fn == "core_calendar_get_calendar_monthly_view":
                out.append({"index": idx, "error": False, "data": {"weeks": []}})
        return out

    monkeypatch.setattr(orch.client, "call_ajax_batch", _empty_ok_batch)
    monkeypatch.setattr(orch.thnn_client, "call_ajax_batch", _empty_ok_batch)

    # First sync succeeds cleanly with 0 WS calls
    activities = orch.get_latest_activities()
    assert activities == []
    assert orch.is_logged_in is True

    # Under active QuizSessionLease on courses: with empty in-memory cache returns None
    # (so caller keeps disk cache); with warm cache preserves cached items without network!
    courses_lease_key = quiz_session_key("courses", "2251120001")
    with acquire_quiz_session_lease(courses_lease_key):
        assert orch._fetch_via_ws_api() is None

        cached_item = {"id": "cached-1", "site_identity": "courses", "url": "https://courses.ut.edu.vn/mod/assign/view.php?id=1"}
        orch._courses_cache_by_account[orch._thnn_account_key()] = [cached_item]
        preserved = orch._fetch_via_ws_api()
        assert preserved == [cached_item]


def test_client_download_file_routes_to_session_when_non_ws_and_allows_html_file_downloads(
    monkeypatch,
):
    monkeypatch.setattr(config.settings, "UTH_USERNAME", "2251120001")
    gate = WsCapabilityGate()
    gate.record_ws_disabled("https://courses.ut.edu.vn", "enablewsdescription")
    client = MoodleClient("https://courses.ut.edu.vn", ws_gate=gate, session_store=None)
    client._sesskey = "sk_ok"
    client._session_owner = "2251120001"
    client._session_generation = 1

    class _FakeResp:
        def __init__(self, url: str, body: bytes, ct: str):
            self.status = 200
            self._url = url
            self._buf = io.BytesIO(body)
            self.headers = {"content-type": ct, "Date": "Thu, 03 Dec 2026 09:00:00 GMT"}

        def geturl(self):
            return self._url

        def read(self, n=-1):
            return self._buf.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    seen: list[str] = []

    class _Opener:
        def open(self, req, timeout=60):
            del timeout
            seen.append(req.full_url)
            if req.full_url.endswith(".html"):
                return _FakeResp(req.full_url, b"<html><p>Notes</p></html>", "text/html; charset=utf-8")
            return _FakeResp(req.full_url, b"<html>Error</html>", "text/html")

    client._html_opener = _Opener()

    # Non-WS download_file routes through session stream, strips /webservice/ & token=, rejects text/html for .pdf
    assert (
        client.download_file(
            "https://courses.ut.edu.vn/webservice/pluginfile.php/1/a.pdf?token=xyz"
        )
        is None
    )
    assert seen[-1] == "https://courses.ut.edu.vn/pluginfile.php/1/a.pdf"
    assert client.last_server_date_ts == 1_796_288_400

    # Genuine .html download with text/html MUST still succeed
    assert (
        client.download_file(
            "https://courses.ut.edu.vn/webservice/pluginfile.php/1/notes.html?token=xyz"
        )
        == b"<html><p>Notes</p></html>"
    )


def test_rev_sync_1_non_ws_blocks_orchestrator_prefetch_and_controller_post_sync_prefetch(
    monkeypatch,
):
    gate = WsCapabilityGate()
    gate.record_ws_disabled("https://courses.ut.edu.vn", "enablewsdescription")
    monkeypatch.setattr(config.settings, "UTH_USERNAME", "2251120001")
    monkeypatch.setattr(config.settings, "UTH_PASSWORD", "secret")
    monkeypatch.setattr(config.settings, "UTH_CREDENTIALS_ORIGIN", "https://courses.ut.edu.vn")
    monkeypatch.setattr(config.settings, "MOODLE_WS_TOKEN", "")

    orch = DataOrchestrator()
    orch._ws_gate = gate
    orch.client.set_ws_gate(gate)
    orch.thnn_client.set_ws_gate(gate)

    html_calls: list[str] = []
    monkeypatch.setattr(
        orch.client,
        "open_session_url",
        lambda u: html_calls.append(u) or (u, "<div id='region-main'></div>", False),
    )
    monkeypatch.setattr(
        orch.thnn_client,
        "open_session_url",
        lambda u: html_calls.append(u) or (u, "<div id='region-main'></div>", False),
    )

    courses_item = {
        "url": "https://courses.ut.edu.vn/mod/assign/view.php?id=101",
        "type": "assignment",
        "site_identity": "courses",
        "course_id": 10,
    }
    thnn_item = {
        "url": "https://thnn.ut.edu.vn/mod/quiz/view.php?id=202",
        "type": "quiz",
        "site_identity": "thnn",
        "course_id": 20,
    }

    # Builder Check #1: 0 background /mod/*/view.php calls in Non-WS mode or on THNN
    assert orch.prefetch_one_detail(courses_item) is False
    assert orch.prefetch_one_detail(thnn_item) is False
    assert orch.prefetch_all_details([courses_item, thnn_item], workers=1) == 0
    assert html_calls == []

    # Even if courses WS gate is CLOSED, THNN items are skipped in prefetch_all_details
    open_gate = WsCapabilityGate()
    orch._ws_gate = open_gate
    orch.client.set_ws_gate(open_gate)
    assert orch.prefetch_one_detail(thnn_item) is False
    assert html_calls == []

    # _warm_card_details_async returns 0 when client exists and MOODLE_WS_TOKEN is empty
    ctrl = AppController.__new__(AppController)
    warm_calls = []
    ctrl.orchestrator = SimpleNamespace(
        client=SimpleNamespace(moodle_site_origin="https://courses.ut.edu.vn", ws_gate=open_gate),
        prefetch_all_details=lambda *a, **k: warm_calls.append((a, k)) or 1,
    )
    assert (
        asyncio.run(
            ctrl._warm_card_details_async(
                [courses_item],
                threading.Event(),
            )
        )
        == 0
    )
    assert warm_calls == []


def test_rev_sync_2_redirected_open_session_url_never_corrupts_quiz_to_not_submitted():
    now_dt = datetime(2026, 12, 3, 10, 0, 0)
    curr_ts = int(datetime(2026, 12, 15, 23, 59, 0).timestamp())
    origin = "https://thnn.ut.edu.vn"
    parser_calls: list[str] = []

    def parser(html_text: str, final_url: str):
        parser_calls.append(final_url)
        return SimpleNamespace(attempts=[], final_grade="")

    def batch(calls):
        out = []
        for idx, (fn, args) in enumerate(calls):
            if fn == "core_session_time_remaining":
                out.append({"index": idx, "error": False, "data": {"userid": 55, "timeremaining": 3600}})
            elif fn == "core_course_get_enrolled_courses_by_timeline_classification":
                out.append({"index": idx, "error": False, "data": {"courses": [{"id": 7, "fullname": "EN"}], "nextoffset": 1}})
            elif fn == "core_calendar_get_action_events_by_timesort":
                out.append({"index": idx, "error": False, "data": {"events": [], "moreevents": False}})
            elif fn == "core_calendar_get_calendar_monthly_view":
                evs = (
                    [
                        {
                            "id": 9911,
                            "name": "Redirected Quiz closes",
                            "modulename": "quiz",
                            "eventtype": "close",
                            "timestart": curr_ts,
                            "timesort": curr_ts,
                            "url": f"{origin}/mod/quiz/view.php?id=8811",
                            "course": {"id": 7, "fullname": "EN"},
                        }
                    ]
                    if args["month"] == 12
                    else []
                )
                out.append({"index": idx, "error": False, "data": {"weeks": [{"days": [{"events": evs}]}]}})
        return out

    class _RedirectTransport(_FakeWebTransport):
        def open_session_url(self, url: str) -> tuple[str, str, bool]:
            self.opened_urls.append(url)
            return ("https://sso.external.example/login", "", True)

    transport = _RedirectTransport(origin, batch_handler=batch, server_date_ts=1_796_292_100)
    adapter = MoodleWebSyncAdapter(
        transport,
        "thnn",
        is_moodle_45=True,
        quiz_overview_parser=parser,
        clock=_FixedClock(now_dt),
    )

    res = adapter.fetch_site_activities(
        include_past_due=False,
        fetch_months=1,
        last_server_ts=None,
        force_full_tier2=True,
    )

    assert parser_calls == []
    assert res.activities[0]["submission_status"] == "unknown"


def test_rev_sync_3_non_monotonic_action_event_pagination_and_short_updates_since_fail_closed():
    now_dt = datetime(2026, 12, 3, 10, 0, 0)
    origin = "https://courses.ut.edu.vn"
    due_ts = int(datetime(2026, 12, 10, 23, 59, 0).timestamp())

    # Page 1 lastid=500 -> Page 2 lastid=200 (lower than 500!) -> Page 3 lastid=900
    pages = {
        0: {
            "events": [
                {
                    "id": 500,
                    "name": "Ev 500",
                    "modulename": "assign",
                    "eventtype": "due",
                    "timestart": due_ts,
                    "timesort": due_ts,
                    "url": f"{origin}/mod/assign/view.php?id=500",
                    "course": {"id": 10, "fullname": "C10"},
                    "action": {"actionable": True},
                }
            ],
            "moreevents": True,
            "lastid": 500,
        },
        500: {
            "events": [
                {
                    "id": 200,
                    "name": "Ev 200",
                    "modulename": "assign",
                    "eventtype": "due",
                    "timestart": due_ts + 60,
                    "timesort": due_ts + 60,
                    "url": f"{origin}/mod/assign/view.php?id=200",
                    "course": {"id": 20, "fullname": "C20"},
                    "action": {"actionable": True},
                }
            ],
            "moreevents": True,
            "lastid": 200,
        },
        200: {
            "events": [
                {
                    "id": 900,
                    "name": "Ev 900",
                    "modulename": "assign",
                    "eventtype": "due",
                    "timestart": due_ts + 120,
                    "timesort": due_ts + 120,
                    "url": f"{origin}/mod/assign/view.php?id=900",
                    "course": {"id": 30, "fullname": "C30"},
                    "action": {"actionable": True},
                }
            ],
            "moreevents": False,
            "lastid": 900,
        },
    }

    def batch(calls):
        out = []
        for idx, (fn, args) in enumerate(calls):
            if fn == "core_session_time_remaining":
                out.append({"index": idx, "error": False, "data": {"userid": 42, "timeremaining": 3600}})
            elif fn == "core_course_get_enrolled_courses_by_timeline_classification":
                out.append(
                    {
                        "index": idx,
                        "error": False,
                        "data": {
                            "courses": [
                                {"id": 10, "fullname": "C10"},
                                {"id": 20, "fullname": "C20"},
                                {"id": 30, "fullname": "C30"},
                            ],
                            "nextoffset": 3,
                        },
                    }
                )
            elif fn == "core_calendar_get_action_events_by_timesort":
                after_id = int(args.get("aftereventid") or 0)
                out.append({"index": idx, "error": False, "data": pages[after_id]})
            elif fn == "core_calendar_get_calendar_monthly_view":
                out.append({"index": idx, "error": False, "data": {"weeks": []}})
            elif fn == "core_course_get_updates_since":
                # Simulate truncated response: only return 1 item for 3 courses!
                if idx == 0:
                    out.append({"index": 0, "error": False, "data": {"instances": [], "warnings": []}})
        return out

    transport = _FakeWebTransport(
        origin,
        batch_handler=batch,
        html_pages={
            f"{origin}/mod/assign/index.php?id=20": (
                f"{origin}/mod/assign/index.php?id=20",
                '<div id="region-main"><table class="generaltable"><tbody>'
                '<tr><td><a href="view.php?id=200">Ev 200</a></td><td>10 Dec</td><td>Submitted for grading</td><td>-</td></tr>'
                "</tbody></table></div>",
            ),
            f"{origin}/mod/assign/index.php?id=30": (
                f"{origin}/mod/assign/index.php?id=30",
                '<div id="region-main"><table class="generaltable"><tbody>'
                '<tr><td><a href="view.php?id=900">Ev 900</a></td><td>10 Dec</td><td>Submitted for grading</td><td>10 / 10</td></tr>'
                "</tbody></table></div>",
            ),
        },
        server_date_ts=1_796_292_500,
    )
    adapter = MoodleWebSyncAdapter(transport, "courses", is_moodle_45=False, clock=_FixedClock(now_dt))

    res = adapter.fetch_site_activities(
        include_past_due=False,
        fetch_months=1,
        last_server_ts=1_796_292_000,
        force_full_tier2=False,
    )

    by_url = {a["url"]: a for a in res.activities}
    assert set(by_url) == {
        f"{origin}/mod/assign/view.php?id=500",
        f"{origin}/mod/assign/view.php?id=200",
        f"{origin}/mod/assign/view.php?id=900",
    }
    # Course 10 was pruned (instances=[]), while truncated courses 20 & 30 failed closed and hydrated!
    assert not any("id=10" in u for u in transport.opened_urls)
    assert by_url[f"{origin}/mod/assign/view.php?id=200"]["submission_status"] == "submitted"
    assert by_url[f"{origin}/mod/assign/view.php?id=900"]["submission_status"] == "graded"


def test_rev_sync_4_hostname_lookalike_per_site_force_full_tier2_and_service_batch(monkeypatch):
    # Exact hostname check rejects lookalike evilthnn.ut.edu.vn
    assert (
        DataOrchestrator._is_thnn_activity(
            {"url": "https://evilthnn.ut.edu.vn/mod/assign/view.php?id=1"}
        )
        is False
    )
    assert (
        DataOrchestrator._is_thnn_activity(
            {"url": "https://thnn.ut.edu.vn/mod/assign/view.php?id=1"}
        )
        is True
    )
    assert (
        DataOrchestrator._is_thnn_activity(
            {"url": "https://sub.thnn.ut.edu.vn/mod/assign/view.php?id=1"}
        )
        is True
    )

    # Per-site force_full_tier2: deferring thnn preserves pending thnn full reconcile
    gate = WsCapabilityGate()
    gate.record_ws_disabled("https://courses.ut.edu.vn", "enablewsdescription")
    monkeypatch.setattr(config.settings, "UTH_USERNAME", "2251120001")
    monkeypatch.setattr(config.settings, "UTH_PASSWORD", "secret")
    monkeypatch.setattr(config.settings, "UTH_CREDENTIALS_ORIGIN", "https://courses.ut.edu.vn")
    monkeypatch.setattr(config.settings, "MOODLE_WS_TOKEN", "")

    orch = DataOrchestrator()
    orch._ws_gate = gate
    orch.client.set_ws_gate(gate)
    orch.thnn_client.set_ws_gate(gate)
    orch._force_full_tier2_sites = {"courses", "thnn"}

    def _ok_batch(calls, **_kw):
        out = []
        for idx, (fn, _args) in enumerate(calls):
            if fn == "core_session_time_remaining":
                out.append({"index": idx, "error": False, "data": {"userid": 42, "timeremaining": 3600}})
            elif fn == "core_course_get_enrolled_courses_by_timeline_classification":
                out.append({"index": idx, "error": False, "data": {"courses": [], "nextoffset": 0}})
            elif fn == "core_calendar_get_action_events_by_timesort":
                out.append({"index": idx, "error": False, "data": {"events": [], "moreevents": False}})
            elif fn == "core_calendar_get_calendar_monthly_view":
                out.append({"index": idx, "error": False, "data": {"weeks": []}})
        return out

    monkeypatch.setattr(orch.client, "call_ajax_batch", _ok_batch)
    monkeypatch.setattr(orch.thnn_client, "call_ajax_batch", _ok_batch)

    thnn_lease = quiz_session_key("thnn", "2251120001")
    with acquire_quiz_session_lease(thnn_lease):
        assert orch._fetch_via_web_sync() == []
    # courses reconciled full Tier-2 -> cleared; thnn was deferred -> MUST stay pending!
    assert "courses" not in orch._force_full_tier2_sites
    assert "thnn" in orch._force_full_tier2_sites

    # MoodleService._call_ajax_data prefers call_ajax_batch when available
    batch_calls = []

    class _BatchClient:
        moodle_site_origin = "https://courses.ut.edu.vn"
        ws_gate = gate

        def call_ws_api(self, *_a, **_k):
            raise AssertionError("WS should not be called")

        def call_ajax_batch(self, calls):
            batch_calls.append(list(calls))
            return [{"index": 0, "error": False, "data": {"courses": [{"id": 1}]}}]

        def call_ajax_api(self, *_a, **_k):
            raise AssertionError("call_ajax_batch should be preferred")

    svc = MoodleService(_BatchClient().call_ws_api, client=_BatchClient())
    assert svc.get_enrolled_courses() == [{"id": 1}]
    assert len(batch_calls) == 1


def test_rev_sync_1b_perform_data_sync_skips_background_prefetch_when_non_ws(monkeypatch):
    from core.sync_coordinator import FetchOutcome

    gate = WsCapabilityGate()
    gate.record_ws_disabled("https://courses.ut.edu.vn", "enablewsdescription")
    monkeypatch.setattr(config.settings, "UTH_USERNAME", "2251120001")
    monkeypatch.setattr(config.settings, "UTH_PASSWORD", "secret")
    monkeypatch.setattr(config.settings, "UTH_CREDENTIALS_ORIGIN", "https://courses.ut.edu.vn")
    monkeypatch.setattr(config.settings, "MOODLE_WS_TOKEN", "")

    closed_prev_month_quiz = {
        "id": "8101",
        "title": "Closed Nov Quiz",
        "course": "CS",
        "course_name": "CS",
        "course_id": 10,
        "deadline": "2026-11-20 23:59:00",
        "url": "https://courses.ut.edu.vn/mod/quiz/view.php?id=4001",
        "type": "quiz",
        "urgency": "overdue",
        "source": "web_quiz_api",
        "submission_status": "unknown",
        "details": {},
        "site_identity": "courses",
    }

    async def fake_fetch_outcome(*, force_full_tier2: bool = False):
        del force_full_tier2
        return FetchOutcome.complete([closed_prev_month_quiz])

    scheduled_fns = []
    ctrl = AppController.__new__(AppController)
    ctrl._is_loading = False
    ctrl._account_epoch = 1
    ctrl._sync_generation = 1
    ctrl._prefetch_epoch = 0
    ctrl._prefetch_cancel_event = threading.Event()
    ctrl._card_detail_warm_cancel_event = None
    ctrl._data_lock = threading.Lock()
    ctrl._pending_updates = {}
    ctrl.all_data = []
    ctrl._skeleton_visible = True
    ctrl._android_background = None
    ctrl._telemetry = None
    ctrl._course_cache_store = None
    ctrl.notifier = None
    ctrl.refresh_btn = SimpleNamespace(disabled=False)
    ctrl.empty_state = SimpleNamespace(visible=False)
    ctrl.error_state = SimpleNamespace(visible=False)
    ctrl._data_cache = SimpleNamespace(
        load=lambda: ([], None),
        save_server_snapshot=lambda _data: True,
        load_snapshot=lambda: SimpleNamespace(last_successful_sync_at=None),
    )
    ctrl.orchestrator = SimpleNamespace(
        client=SimpleNamespace(
            moodle_site_origin="https://courses.ut.edu.vn",
            ws_gate=gate,
            can_access_web_session=lambda: True,
        ),
        thnn_client=SimpleNamespace(
            moodle_site_origin="https://thnn.ut.edu.vn",
            ws_gate=gate,
            can_access_web_session=lambda: True,
        ),
        is_logged_in=True,
        fetch_activity_outcome_async=fake_fetch_outcome,
        get_cached_details_snapshot=lambda: {},
        prefetch_activity_statuses=lambda *_a, **_k: pytest.fail("WS status prefetch must not run in Non-WS"),
    )
    ctrl._diag_breadcrumb = lambda *_a, **_k: None
    ctrl._set_sync_status = lambda *_a, **_k: None
    ctrl._safe_page_update = lambda *_a, **_k: None
    ctrl._clear_uth_maintenance_banner = lambda *_a, **_k: None
    ctrl._update_footer = lambda *_a, **_k: None
    ctrl._show_snackbar = lambda *_a, **_k: None
    ctrl._restore_refresh_button = lambda *_a, **_k: None
    ctrl._clear_skeletons = lambda *_a, **_k: None
    ctrl._safe_run_task = lambda fn, *a, **k: scheduled_fns.append(getattr(fn, "__name__", str(fn)))

    asyncio.run(ctrl._perform_data_sync("timer"))

    assert "_prefetch_details_async" not in scheduled_fns
    assert "_warm_card_details_async" not in scheduled_fns
