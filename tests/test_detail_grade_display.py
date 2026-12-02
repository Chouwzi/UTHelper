"""Grade formatting changes presentation only, for desktop and mobile details."""
from copy import deepcopy
from types import SimpleNamespace

import flet as ft
import pytest

from gui.components.detail_view import DetailView


def status_rows(view):
    rows = {}

    def visit(control):
        if isinstance(control, ft.Row) and len(control.controls) == 2:
            label, value = control.controls
            if isinstance(label, ft.Text) and isinstance(value, ft.Text):
                rows[label.value] = value
        for child in getattr(control, 'controls', None) or []:
            visit(child)
        child = getattr(control, 'content', None)
        if child is not None and not isinstance(child, str):
            visit(child)

    visit(view._content_col)
    return rows


@pytest.mark.parametrize('width,platform', [
    (1200, ft.PagePlatform.WINDOWS),
    (390, ft.PagePlatform.ANDROID),
    (390, ft.PagePlatform.IOS),
])
@pytest.mark.parametrize('raw,expected', [
    ('7.80000', '7,8'),
    ('7,80000', '7,8'),
    ('7.80500', '7,805'),
    ('0.00000', '0'),
    ('10.00000', '10'),
    ('10', '10'),
    ('Đạt', 'Đạt'),
    ('7.80 / 10.00', '7.80 / 10.00'),
])
def test_detail_grade_is_compact_without_mutating_cached_data_or_other_fields(width, platform, raw, expected):
    page = SimpleNamespace(
        width=width, platform=platform, overlay=[],
        update=lambda: None, run_task=lambda *_args, **_kwargs: None,
    )
    view = DetailView(page, lambda: None)
    activity = {
        'url': 'https://courses.ut.edu.vn/mod/assign/view.php?id=42',
        'type': 'assignment', 'submission_status': 'graded',
        'details': {'status_data': {
            'Điểm': raw, 'Grade': raw, 'Chấm điểm': 'Đã chấm điểm',
            'Thời gian nộp': '16:36 17/11/2026',
            'Mã tham chiếu': '7.80000',
        }},
    }
    original = deepcopy(activity)
    view.update_detail(activity)
    rows = status_rows(view)
    assert rows['Điểm'].value == expected
    assert rows['Grade'].value == expected
    assert rows['Chấm điểm'].value == 'Đã chấm điểm'
    assert rows['Thời gian nộp'].value == '16:36 17/11/2026'
    assert rows['Mã tham chiếu'].value == '7.80000'
    assert rows['Điểm'].size == 12
    assert view._is_narrow() is (width < 600)
    assert activity == original
