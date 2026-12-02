"""Regression tests for Flet 0.86.5 patch hardening and duplicate-ScrollKey / concurrency crashes.

Targets production Windows 2.7.1 Sentry issues:
- UTHELPER-1D / UTHELPER-1G (Flutter.RangeError.List.removeAt)
- UTHELPER-1J (Flutter.NoSuchMethodError.Object.noSuchMethod)
- UTHELPER-1P (Flutter.RangeError.Control.applyPatch)
"""
from __future__ import annotations

import asyncio
import copy
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import flet as ft
from flet.controls.base_control import BaseControl
from flet.controls.object_patch import ObjectPatch
from flet.messaging.protocol import ClientAction, configure_encode_object_for_msgpack
from flet.messaging.session import Session
import msgpack


class _DartControlMirror:
    """Faithful Python port of Flet 0.86.5 lib/src/models/control.dart applyPatch."""

    def __init__(self, data: dict, index: dict[int, "_DartControlMirror"]):
        self.id = data.get("_i")
        self.type = data.get("_c")
        self.properties: dict = {}
        if self.id is not None:
            index[self.id] = self
        for k, v in data.items():
            self.properties[k] = self._transform(v, index)

    @classmethod
    def _transform(cls, v, index: dict[int, "_DartControlMirror"]):
        if isinstance(v, dict) and "_c" in v and "_i" in v:
            return cls(v, index)
        if isinstance(v, list):
            return [cls._transform(x, index) for x in v]
        if isinstance(v, dict):
            return {k: cls._transform(val, index) for k, val in v.items()}
        return copy.deepcopy(v)

    def apply_patch(self, patch: list, index: dict[int, "_DartControlMirror"]) -> None:
        if len(patch) < 2:
            raise RuntimeError("Patch must have >= 2 elements")
        path_index: dict[int, list] = {}

        def build_path_index(node: list, path: list) -> None:
            path_index[node[0]] = path
            if len(node) > 1 and isinstance(node[1], dict):
                for k, val in node[1].items():
                    build_path_index(val, [*path, k])

        build_path_index(patch[0], [])

        def get_patch_target(node_idx: int):
            path = path_index[node_idx]
            obj = self
            for p in path:
                if isinstance(obj, _DartControlMirror):
                    obj = obj.properties.get(p)
                elif isinstance(obj, dict):
                    obj = obj.get(p)
                elif isinstance(obj, list):
                    obj = obj[p]
                else:
                    raise AttributeError(
                        f"NoSuchMethodError(Object.noSuchMethod): {type(obj).__name__}[{p!r}]"
                    )
            return obj.properties if isinstance(obj, _DartControlMirror) else obj

        for op in patch[1:]:
            op_type = op[0]
            if op_type == 0:  # Replace
                target = get_patch_target(op[1])
                key, val = op[2], op[3]
                if isinstance(target, (list, dict)):
                    target[key] = self._transform(val, index)
                else:
                    raise AttributeError(
                        f"NoSuchMethodError(Object.noSuchMethod): {type(target).__name__}[]="
                    )
            elif op_type == 1:  # Add
                target = get_patch_target(op[1])
                idx, val = op[2], op[3]
                if isinstance(target, dict):
                    target[idx] = self._transform(val, index)
                elif isinstance(target, list):
                    if idx < 0 or idx > len(target):
                        raise IndexError(f"RangeError(List.insert): {idx} len={len(target)}")
                    target.insert(idx, self._transform(val, index))
                else:
                    raise RuntimeError(f"Add on {type(target).__name__}")
            elif op_type == 2:  # Remove
                target = get_patch_target(op[1])
                idx = op[2]
                if isinstance(target, list):
                    if idx < 0 or idx >= len(target):
                        raise IndexError(f"RangeError(List.removeAt): {idx} len={len(target)}")
                    target.pop(idx)
                elif isinstance(target, dict):
                    target.pop(idx, None)
                else:
                    raise RuntimeError(f"Remove on {type(target).__name__}")
            elif op_type == 3:  # Move
                from_target = get_patch_target(op[1])
                from_idx = op[2]
                to_target = get_patch_target(op[3])
                to_idx = op[4]
                if isinstance(from_target, list) and isinstance(to_target, list):
                    if from_idx < 0 or from_idx >= len(from_target):
                        raise IndexError(
                            f"RangeError(List.removeAt): {from_idx} len={len(from_target)}"
                        )
                    item = from_target.pop(from_idx)
                    if to_idx < 0 or to_idx > len(to_target):
                        raise IndexError(
                            f"RangeError(Control.applyPatch): {to_idx} len={len(to_target)}"
                        )
                    to_target.insert(to_idx, item)
                else:
                    raise RuntimeError("Move on non-list")


def _wire(obj):
    raw = msgpack.packb(obj, default=configure_encode_object_for_msgpack(BaseControl))
    return msgpack.unpackb(raw, strict_map_key=False)


def _apply_to_dart(
    dart_index: dict[int, _DartControlMirror],
    ctrl: BaseControl,
) -> list[dict]:
    patch_obj, _, _ = ObjectPatch.from_diff(ctrl, ctrl, control_cls=BaseControl)
    msg = patch_obj.to_message()
    if len(msg) > 1:
        encoded = _wire(msg)
        target = dart_index.get(ctrl._i)
        assert target is not None
        target.apply_patch(encoded, dart_index)
    return patch_obj.patch


def test_duplicate_scroll_key_and_shared_control_lists_apply_safely_in_dart_after_patch_flet():
    from gui.flet_compat import patch_flet

    patch_flet()

    col = ft.Column(
        controls=[
            ft.Container(key=ft.ScrollKey("quiz-q-Thông tin"), content=ft.Text("Info 1")),
        ]
    )
    root = ft.Column(controls=[col])
    ObjectPatch.from_diff(None, root, control_cls=BaseControl)
    dart_index: dict[int, _DartControlMirror] = {}
    _DartControlMirror(_wire(root), dart_index)

    # 1 -> 2 duplicate ScrollKeys (crashed unpatched Flet 0.86.5 Control.applyPatch!)
    col.controls = [
        ft.Container(key=ft.ScrollKey("quiz-q-Thông tin"), content=ft.Text("Info 1")),
        ft.Container(key=ft.ScrollKey("quiz-q-Thông tin"), content=ft.Text("Info 2")),
    ]
    _apply_to_dart(dart_index, root)
    assert len(dart_index[col._i].properties["controls"]) == 2

    # 2 duplicates + unique -> reordered duplicates
    col.controls = [
        ft.Container(key=ft.ScrollKey("quiz-q-1"), content=ft.Text("Q1")),
        ft.Container(key=ft.ScrollKey("quiz-q-Thông tin"), content=ft.Text("Info 1")),
        ft.Container(key=ft.ScrollKey("quiz-q-Thông tin"), content=ft.Text("Info 2")),
    ]
    _apply_to_dart(dart_index, root)
    assert len(dart_index[col._i].properties["controls"]) == 3

    # Duplicate shared control instance in same list (1 -> 2 -> 1)
    shared = ft.Divider(height=1)
    col.controls = [ft.Text("A"), shared]
    _apply_to_dart(dart_index, root)
    col.controls = [ft.Text("A"), shared, ft.Text("B"), shared]
    _apply_to_dart(dart_index, root)
    assert len(dart_index[col._i].properties["controls"]) == 4
    col.controls = [shared, ft.Text("B")]
    _apply_to_dart(dart_index, root)
    assert len(dart_index[col._i].properties["controls"]) == 2


def test_unique_key_list_reconciliation_still_emits_incremental_ops_after_patch_flet():
    from gui.flet_compat import patch_flet

    patch_flet()

    c1 = ft.Container(key=ft.ScrollKey("k1"), content=ft.Text("1"))
    c2 = ft.Container(key=ft.ScrollKey("k2"), content=ft.Text("2"))
    col = ft.Column(controls=[c1, c2])
    root = ft.Column(controls=[col])
    ObjectPatch.from_diff(None, root, control_cls=BaseControl)
    dart_index: dict[int, _DartControlMirror] = {}
    _DartControlMirror(_wire(root), dart_index)

    col.controls = [c2, c1]
    ops = _apply_to_dart(dart_index, root)
    assert any(op["op"] == "move" for op in ops)
    assert [c.properties["key"]["value"] for c in dart_index[col._i].properties["controls"]] == [
        "k2",
        "k1",
    ]


def test_session_patch_control_serializes_concurrent_threads_fifo_after_patch_flet():
    from gui.flet_compat import patch_flet

    patch_flet()

    col = ft.Column(controls=[ft.Text("0"), ft.Text("1"), ft.Text("2")])
    box = ft.Container(content=None)

    wire_messages: list[tuple[int, list]] = []

    class _RecordingConn:
        loop = None
        pubsubhub = SimpleNamespace(
            subscribe=lambda *a, **kw: None,
            unsubscribe_all=lambda *a, **kw: None,
        )

        def send_message(self, message):
            if message.action == ClientAction.PATCH_CONTROL:
                body = message.body
                wire_messages.append((body.id, _wire(body.patch)))

        def dispose(self):
            pass

    conn = _RecordingConn()
    session = Session(conn)
    session.page.controls = [col, box]
    initial_page_data = _wire(session.get_page_patch())
    dart_index: dict[int, _DartControlMirror] = {}
    _DartControlMirror(initial_page_data, dart_index)

    # Inject a deterministic preemption window inside __get_update_control_patch
    # so Thread B would overtake Thread A if patch_control is not serialized.
    orig_get_patch = session._Session__get_update_control_patch
    entered_first = threading.Event()

    def _delayed_get_patch(*args, **kwargs):
        res = orig_get_patch(*args, **kwargs)
        if not entered_first.is_set():
            entered_first.set()
            time.sleep(0.08)
        return res

    session._Session__get_update_control_patch = _delayed_get_patch  # type: ignore[method-assign]

    errors: list[BaseException] = []

    def _thread_a():
        try:
            col.controls = [col.controls[0], col.controls[1]]
            box.content = ft.Column(controls=[ft.Text("initial")])
            session.patch_control(session.page)
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    def _thread_b():
        try:
            assert entered_first.wait(timeout=2.0)
            col.controls = [col.controls[0]]
            if isinstance(box.content, ft.Column) and box.content.controls:
                box.content.controls[0].value = "updated"
            session.patch_control(session.page)
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    t1 = threading.Thread(target=_thread_a)
    t2 = threading.Thread(target=_thread_b)
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    assert not errors
    assert len(wire_messages) >= 1
    for control_id, patch_payload in wire_messages:
        target = dart_index.get(control_id)
        assert target is not None
        target.apply_patch(patch_payload, dart_index)
    assert len(dart_index[col._i].properties["controls"]) == 1


def test_quiz_review_multiple_description_blocks_have_unique_scroll_keys(monkeypatch):
    from core.courses.activity_service import (
        QuizActivitySummary,
        QuizAttemptInfo,
        QuizAttemptReviewReport,
        QuizReviewQuestion,
    )
    from core.courses.models import CourseModuleItem
    from gui.components.courses.activity_views import QuizActivityView

    monkeypatch.setattr(QuizActivityView, "_load_async", lambda self: None)

    module = CourseModuleItem(
        cmid=101,
        instance_id=201,
        name="Reading Quiz",
        modname="quiz",
        section_id=1,
        url="https://courses.ut.edu.vn/mod/quiz/view.php?id=101",
    )
    summary = QuizActivitySummary(
        cmid=101,
        quiz_id=201,
        title="Reading Quiz",
        web_url=module.url,
    )
    attempt = QuizAttemptInfo(attempt_id=1, attempt_number=1, state="finished")
    report = QuizAttemptReviewReport(
        attempt_id=1,
        attempt_number=1,
        questions=(
            QuizReviewQuestion(
                display_number="Thông tin",
                slot="1",
                qtype="description",
                state_kind="neutral",
                question_text="Passage A",
            ),
            QuizReviewQuestion(
                display_number="1",
                slot="2",
                qtype="multichoice",
                state_kind="correct",
                question_text="Question 1",
            ),
            QuizReviewQuestion(
                display_number="Thông tin",
                slot="3",
                qtype="description",
                state_kind="neutral",
                question_text="Passage B",
            ),
            QuizReviewQuestion(
                display_number="2",
                slot="4",
                qtype="multichoice",
                state_kind="incorrect",
                question_text="Question 2",
            ),
        ),
        correct_count=1,
        incorrect_count=1,
    )
    svc = Mock()
    svc.fetch_quiz_summary.return_value = summary
    view = QuizActivityView(
        activity_service=svc,
        source="courses",
        course_id=10,
        module=module,
        on_close=lambda: None,
        on_open_webview=lambda _title, _url: None,
    )
    view._render_attempt_review(summary, attempt, report)

    scroll_keys: list[str] = []

    def _collect_keys(ctrl):
        if ctrl is None:
            return
        key = getattr(ctrl, "key", None)
        if isinstance(key, ft.ScrollKey):
            scroll_keys.append(str(key.value))
        content = getattr(ctrl, "content", None)
        if content is not None and not isinstance(content, (str, int, float, bool)):
            _collect_keys(content)
        for child in getattr(ctrl, "controls", None) or ():
            _collect_keys(child)

    _collect_keys(view._body_host)
    assert len(scroll_keys) == 4
    assert len(set(scroll_keys)) == 4, f"Duplicate ScrollKeys found: {scroll_keys}"
    assert "quiz-q-1" in scroll_keys
    assert "quiz-q-2" in scroll_keys


def test_document_reader_deduplicates_scroll_keys_and_drops_fallback_on_closed_loop():
    from core.courses.document_converter import (
        ConvertedDocument,
        DocumentOutlineItem,
        DocxRichBlock,
    )
    from gui.components.courses.document_reader_view import DocumentReaderView

    converted_md = ConvertedDocument(
        kind="markdown",
        title="dup.md",
        markdown_text="# Intro\n\nBody 1\n\n# Intro\n\nBody 2",
        outline=[
            DocumentOutlineItem(title="Intro", level=1, anchor_id="sec-dup"),
            DocumentOutlineItem(title="Intro", level=1, anchor_id="sec-dup"),
        ],
    )
    reader_md = DocumentReaderView(
        file_name="dup.md",
        data=b"# Intro",
        kind="markdown",
        preview_server=Mock(),
        on_close=lambda: None,
        on_save=lambda _n, _d: None,
        on_open_external=lambda _n, _d: None,
        preconverted=converted_md,
    )
    md_body = reader_md._build_body()

    converted_docx = ConvertedDocument(
        kind="docx",
        title="dup.docx",
        docx_blocks=(
            DocxRichBlock(kind="heading", text="H1", level=1, anchor_id="dup-h"),
            DocxRichBlock(kind="paragraph", text="P1", anchor_id="dup-h"),
            DocxRichBlock(kind="heading", text="H2", level=1, anchor_id="dup-h"),
        ),
        outline=[
            DocumentOutlineItem(title="H1", level=1, anchor_id="dup-h"),
            DocumentOutlineItem(title="H2", level=1, anchor_id="dup-h"),
        ],
    )
    reader_docx = DocumentReaderView(
        file_name="dup.docx",
        data=b"PK",
        kind="docx",
        preview_server=Mock(),
        on_close=lambda: None,
        on_save=lambda _n, _d: None,
        on_open_external=lambda _n, _d: None,
        preconverted=converted_docx,
    )
    docx_body = reader_docx._build_body()

    def _collect_keys(ctrl):
        keys: list[str] = []
        if ctrl is None:
            return keys
        key = getattr(ctrl, "key", None)
        if isinstance(key, ft.ScrollKey):
            keys.append(str(key.value))
        content = getattr(ctrl, "content", None)
        if content is not None and not isinstance(content, (str, int, float, bool)):
            keys.extend(_collect_keys(content))
        for child in getattr(ctrl, "controls", None) or ():
            keys.extend(_collect_keys(child))
        return keys

    md_keys = _collect_keys(md_body)
    assert len(md_keys) == len(set(md_keys)), f"Duplicate Markdown ScrollKeys: {md_keys}"
    docx_keys = _collect_keys(docx_body)
    assert len(docx_keys) == len(set(docx_keys)), f"Duplicate DOCX ScrollKeys: {docx_keys}"

    # Verify _fallback_from_webview does NOT run off-loop when page.loop is closed.
    closed_loop = asyncio.new_event_loop()
    closed_loop.close()
    fake_page = SimpleNamespace(
        loop=closed_loop,
        run_task=Mock(side_effect=RuntimeError("loop closed")),
    )
    reader_md._get_page = lambda: fake_page  # type: ignore[method-assign]
    reader_md._webview_failed = False
    reader_md._fallback_from_webview("viewer_timeout")
    assert reader_md._webview_failed is False
