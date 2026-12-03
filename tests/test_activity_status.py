"""Tests for core.activity_status live VI + EN Moodle 4.3/4.5 status normalization."""

from __future__ import annotations

import pytest

from core.activity_status import (
    COMPLETED_SUBMISSION_STATUSES,
    extract_canonical_submission_status,
    normalize_submission_status,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # Assign not_submitted (live 4.3 VI + 4.5 EN)
        ("new", "not_submitted"),
        ("No submission", "not_submitted"),
        ("Không có bài nộp", "not_submitted"),
        ("No submissions have been made yet", "not_submitted"),
        ("Nothing has been submitted for this assignment", "not_submitted"),
        ("Không có bài nộp nào cho bài tập này", "not_submitted"),
        ("No attempt", "not_submitted"),
        ("Không làm lại", "not_submitted"),
        ("Reopened", "not_submitted"),
        ("Đã mở lại", "not_submitted"),
        ("Được mở lại", "not_submitted"),
        # Assign draft
        ("draft", "draft"),
        ("Draft (not submitted)", "draft"),
        ("Bản nháp", "draft"),
        ("Bản nháp (chưa nộp)", "draft"),
        # Assign submitted
        ("submitted", "submitted"),
        ("Submitted for grading", "submitted"),
        ("Đã nộp để chấm điểm", "submitted"),
        ("Đã nộp", "submitted"),
        # Assign graded
        ("graded", "graded"),
        ("Đã cho điểm", "graded"),
        ("Đã chấm điểm", "graded"),
        ("Đã chấm", "graded"),
        ("Released", "graded"),
        # No online submission required
        (
            "This assignment does not require you to submit anything online",
            "not_required",
        ),
        (
            "Bài tập này không yêu cầu bạn nộp bài trực tuyến",
            "not_required",
        ),
        # Quiz states (live 4.3 VI + 4.5 EN mixed locale)
        ("Finished", "submitted"),
        ("Đã xong", "submitted"),
        ("Đã hoàn thành", "submitted"),
        ("In progress", "in_progress"),
        ("inprogress", "in_progress"),
        ("Đang hoàn thiện", "in_progress"),
        ("Đang làm", "in_progress"),
        ("Overdue", "overdue"),
        ("Quá hạn", "overdue"),
        ("Never submitted", "abandoned"),
        ("Không bao giờ được nộp", "abandoned"),
        ("Đã hủy", "abandoned"),
        # Unknown stays unknown
        ("", "unknown"),
        (None, "unknown"),
        ("Completely unknown Moodle status", "unknown"),
    ],
)
def test_normalize_submission_status_handles_all_live_vi_en_strings(raw, expected):
    assert normalize_submission_status(raw) == expected


def test_extract_canonical_status_supports_vi_grading_and_quiz_states():
    graded_activity = {
        "submission_status": "unknown",
        "details": {
            "status_data": {
                "Trạng thái bài nộp": "Đã nộp để chấm điểm",
                "Trạng thái chấm điểm": "Đã cho điểm",
            }
        },
    }
    assert extract_canonical_submission_status(graded_activity) == "graded"

    finished_quiz = {
        "submission_status": "unknown",
        "details": {"status_data": {"Trạng thái": "Đã xong"}},
    }
    assert extract_canonical_submission_status(finished_quiz) == "submitted"
    assert "submitted" in COMPLETED_SUBMISSION_STATUSES
    assert "graded" in COMPLETED_SUBMISSION_STATUSES
