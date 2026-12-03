"""TDD tests for Task 6: WebSubmissionGateway & dual-site SubmissionWorkflow."""

from __future__ import annotations

import json
from pathlib import Path
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from core.moodle.ports import FormSubmitOutcome, SubmissionGatewayPort
from core.moodle.submission_web_gateway import (
    WebSubmissionGateway,
    parse_assign_view_details,
    parse_assign_view_snapshot,
)
from core.submission_models import (
    FileMutationIntent,
    MutationOperation,
    SelectedFile,
    SubmissionSnapshot,
)
from core.use_cases.submission_workflow import (
    FinalizeSubmissionIntent,
    MutationOutcome,
    SelectedSubmissionFile,
    SubmissionErrorCode,
    SubmissionTarget,
    SubmissionWorkflow,
)


COURSES_ORIGIN = "https://courses.ut.edu.vn"
THNN_ORIGIN = "https://thnn.ut.edu.vn"


def _make_view_html(
    *,
    cmid: int = 101,
    origin: str = COURSES_ORIGIN,
    status_class: str | None = "submissionstatussubmitted",
    status_label: str = "Submitted for grading",
    files: list[tuple[str, str, str]] | None = None,
    hidefull: bool = False,
    online_text: str = "",
    team_label: str | None = None,
    timelimit_gate: bool = False,
    time_remaining: str = "",
    can_edit: bool = True,
    can_submit: bool = False,
    can_remove: bool = True,
    last_modified: str = "3 December 2026, 2:00 PM",
    previous_attempt_files: list[str] | None = None,
    intro_handout: str | None = None,
    submission_id: int = 555,
) -> str:
    file_rows = ""
    if files:
        links_html = []
        for fp, name, ts in files:
            norm_fp = fp.strip("/")
            rel = f"{norm_fp}/{name}" if norm_fp else name
            links_html.append(
                f'<div class="fileuploadsubmission">'
                f'<a href="{origin}/pluginfile.php/999/assignsubmission_file/submission_files/{submission_id}/{rel}?forcedownload=1">{name}</a>'
                f'</div>'
                f'<div class="fileuploadsubmissiontime">{ts}</div>'
            )
        joined = "".join(links_html)
        if hidefull:
            file_rows = (
                f'<tr><th>File submissions</th><td>'
                f'<div class="summary_assignsubmission_file_{submission_id}">{len(files)} files</div>'
                f'<div class="hidefull full_assignsubmission_file_{submission_id}">{joined}</div>'
                f"</td></tr>"
            )
        else:
            file_rows = (
                f'<tr><th>File submissions</th><td>'
                f'<div class="summary_assignsubmission_file_{submission_id}">{joined}</div>'
                f"</td></tr>"
            )

    onlinetext_row = ""
    if online_text:
        onlinetext_row = (
            f'<tr><th>Online text</th><td>'
            f'<div class="summary_assignsubmission_onlinetext_{submission_id}">Summary...</div>'
            f'<div class="hidefull full_assignsubmission_onlinetext_{submission_id}">{online_text}'
            f' <a href="{origin}/pluginfile.php/999/assignsubmission_onlinetext/submissions_onlinetext/{submission_id}/ref.pdf">ref.pdf</a>'
            f"</div></td></tr>"
        )

    team_row = ""
    if team_label is not None:
        team_row = f"<tr><th>{team_label}</th><td>Group A</td></tr>"

    tr_row = ""
    if time_remaining:
        tr_row = f'<tr><th>Time remaining</th><td class="timeremaining">{time_remaining}</td></tr>'

    status_td = (
        f'<td class="{status_class}">{status_label}</td>'
        if status_class is not None
        else f"<td>{status_label}</td>"
    )

    prev_html = ""
    if previous_attempt_files:
        prev_links = "".join(
            f'<a href="{origin}/pluginfile.php/999/assignsubmission_file/submission_files/111/{name}">{name}</a>'
            for name in previous_attempt_files
        )
        prev_html = f'<div class="previousattempts"><table class="submissionstatustable"><tr><td>{prev_links}</td></tr></table></div>'

    intro_html = '<div id="intro"><p>Assignment prompt</p>'
    if intro_handout:
        intro_html += (
            f'<a href="{origin}/pluginfile.php/999/mod_assign/introattachment/0/{intro_handout}">{intro_handout}</a>'
        )
    intro_html += "</div>"

    buttons = ""
    if timelimit_gate:
        buttons += (
            f'<a href="{origin}/mod/assign/view.php?id={cmid}&action=editsubmission" '
            f'class="btn btn-primary" data-confirmation="modal">Begin assignment</a>'
        )
    elif can_edit:
        buttons += (
            f'<form method="get" action="{origin}/mod/assign/view.php">'
            f'<input type="hidden" name="id" value="{cmid}">'
            f'<input type="hidden" name="action" value="editsubmission">'
            f'<button type="submit">Edit submission</button></form>'
        )
    if can_submit:
        buttons += (
            f'<form method="get" action="{origin}/mod/assign/view.php">'
            f'<input type="hidden" name="id" value="{cmid}">'
            f'<input type="hidden" name="action" value="submit">'
            f'<button type="submit">Submit assignment</button></form>'
        )
    if can_remove:
        buttons += (
            f'<form method="get" action="{origin}/mod/assign/view.php">'
            f'<input type="hidden" name="id" value="{cmid}">'
            f'<input type="hidden" name="action" value="removesubmissionconfirm">'
            f'<button type="submit">Remove submission</button></form>'
        )

    return f"""
    <html><body>
    <div id="region-main">
      <h2>Assignment 1</h2>
      {intro_html}
      <div class="submissionstatustable">
        <table class="generaltable">
          <tbody>
            {team_row}
            <tr><th>Submission status</th>{status_td}</tr>
            <tr><th>Grading status</th><td class="submissionnotgraded">Not graded</td></tr>
            {tr_row}
            <tr><th>Last modified</th><td>{last_modified}</td></tr>
            {file_rows}
            {onlinetext_row}
          </tbody>
        </table>
      </div>
      <div class="submissionlinks">{buttons}</div>
      {prev_html}
    </div>
    </body></html>
    """


def _make_editsubmission_html(
    *,
    cmid: int = 101,
    origin: str = COURSES_ORIGIN,
    itemid: int = 777001,
    sesskey: str = "sk_edit_1",
    lastmodified: int = 1764740000,
    maxbytes: str | int = "104857600",
    maxfiles: str | int = "6",
    areamaxbytes: int = -1,
    top_accepted_types: Any = None,
    filepicker_accepted_types: Any = None,
    upload_repo_id: str = "9",
    onlinetext: str | None = None,
    onlinetext_format: int = 1,
    onlinetext_itemid: int = 888001,
    statement_label: str | None = None,
    extra_unknown_input: str = "",
) -> str:
    fm_obj = {
        "client_id": "cid_999",
        "itemid": itemid,
        "maxbytes": maxbytes,
        "maxfiles": maxfiles,
        "areamaxbytes": areamaxbytes,
        "accepted_types": top_accepted_types if top_accepted_types is not None else ["document"],
        "context": {"id": 4321},
        "author": "Nguyen Van A",
        "defaultlicense": "allrightsreserved",
        "filepicker": {
            "accepted_types": (
                filepicker_accepted_types
                if filepicker_accepted_types is not None
                else [".pdf", ".docx", ".zip"]
            ),
            "repositories": {
                "3": {"id": "3", "type": "recent", "name": "Recent"},
                upload_repo_id: {"id": upload_repo_id, "type": "upload", "name": "Upload a file"},
            },
        },
    }
    onlinetext_inputs = ""
    if onlinetext is not None:
        escaped = (
            onlinetext.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )
        onlinetext_inputs = (
            f'<textarea name="onlinetext_editor[text]">{escaped}</textarea>'
            f'<input type="hidden" name="onlinetext_editor[format]" value="{onlinetext_format}">'
            f'<input type="hidden" name="onlinetext_editor[itemid]" value="{onlinetext_itemid}">'
        )
    stmt_html = ""
    if statement_label is not None:
        stmt_html = (
            f'<div id="fitem_id_submissionstatement">'
            f'<input type="checkbox" id="id_submissionstatement" name="submissionstatement" value="1">'
            f'<label for="id_submissionstatement">{statement_label}</label>'
            f"</div>"
        )
    return f"""
    <html><body>
    <div id="region-main">
      <form id="mform1" class="mform" method="post" action="{origin}/mod/assign/view.php">
        <input type="hidden" name="id" value="{cmid}">
        <input type="hidden" name="userid" value="42">
        <input type="hidden" name="action" value="savesubmission">
        <input type="hidden" name="sesskey" value="{sesskey}">
        <input type="hidden" name="lastmodified" value="{lastmodified}">
        <input type="hidden" name="_qf__mod_assign_submission_form" value="1">
        <input type="hidden" name="mform_isexpanded_id_submission" value="1">
        <input type="hidden" name="files_filemanager" value="{itemid}">
        {onlinetext_inputs}
        {stmt_html}
        {extra_unknown_input}
        <input type="submit" name="submitbutton" value="Save changes">
      </form>
      <script>
        M.form_filemanager.init(Y, {{"itemid": 111, "maxfiles": 1}});
        M.form_filemanager.init(Y, {json.dumps(fm_obj)});
      </script>
    </div>
    </body></html>
    """


class _FakeWebTransport:
    """In-memory MoodleTransportPort fake simulating Moodle 4.3/4.5 assignment web flows."""

    def __init__(self, origin: str = COURSES_ORIGIN) -> None:
        self.moodle_site_origin = origin
        self.is_demo_mode = False
        self.view_html = ""
        self.edit_html = ""
        self.confirm_html = ""
        self.remove_confirm_html = ""
        self.draft_files: list[dict[str, Any]] = []
        self.editsubmission_calls = 0
        self.download_calls = 0
        self.upload_calls: list[dict[str, Any]] = []
        self.draft_ajax_calls: list[tuple[str, dict[str, list[str]]]] = []
        self.form_posts: list[tuple[str, dict[str, str]]] = []
        self.deletetmpfile_calls: list[dict[str, list[str]]] = []
        self.next_upload_event: dict[str, Any] | None = None
        self.save_outcome_override: FormSubmitOutcome | None = None
        self.confirm_outcome_override: FormSubmitOutcome | None = None
        self.remove_outcome_override: FormSubmitOutcome | None = None
        self.on_save_success: Any = None
        self.on_confirm_success: Any = None
        self.on_remove_success: Any = None
        self.save_delay_s: float = 0.0
        self._active_mutations = 0
        self.max_concurrent_mutations = 0

    def can_access_web_session(self) -> bool:
        return True

    def open_session_url(self, url: str) -> tuple[str, str, bool]:
        full = url if url.startswith("https://") else f"{self.moodle_site_origin}{url}"
        qs = parse_qs(urlsplit(full).query)
        action = (qs.get("action") or [""])[0]
        if action == "editsubmission":
            self.editsubmission_calls += 1
            return full, self.edit_html, False
        if action == "submit":
            return full, self.confirm_html, False
        if action == "removesubmissionconfirm":
            return full, self.remove_confirm_html, False
        return full, self.view_html, False

    def open_session_raw(
        self,
        url: str,
        *,
        method: str = "GET",
        body: bytes | None = None,
        content_type: str = "",
        accept: str = "*/*",
        max_bytes: int = 8 * 1024 * 1024,
        timeout: int = 20,
    ) -> tuple[int, str, str, bytes]:
        del content_type, accept, max_bytes, timeout
        full = url if url.startswith("https://") else f"{self.moodle_site_origin}{url}"
        parsed = urlsplit(full)
        form = parse_qs((body or b"").decode("utf-8")) if body else {}
        action = (parse_qs(parsed.query).get("action") or form.get("action") or [""])[0]

        if parsed.path == "/repository/repository_ajax.php" and action == "deletetmpfile":
            self.deletetmpfile_calls.append(form)
            return 200, full, "application/json", b'{"status":"ok"}'

        if parsed.path == "/repository/draftfiles_ajax.php":
            self.draft_ajax_calls.append((action, form))
            if action == "list":
                req_fp = (form.get("filepath") or ["/"])[0]
                matched = [f for f in self.draft_files if f["filepath"] == req_fp]
                # Also emit folder entries for nested paths if requested at "/"
                subfolders: set[str] = set()
                if req_fp == "/":
                    for f in self.draft_files:
                        if f["filepath"] != "/":
                            top = f["filepath"].strip("/").split("/")[0]
                            subfolders.add(top)
                entries = list(matched)
                for folder in sorted(subfolders):
                    entries.append(
                        {
                            "filename": folder,
                            "filepath": f"/{folder}/",
                            "type": "folder",
                            "size": None,
                            "filesize": "",
                            "children": [],
                        }
                    )
                payload = {"list": entries, "filecount": len(self.draft_files)}
                return 200, full, "application/json", json.dumps(payload).encode("utf-8")
            if action == "deleteselected":
                selected = json.loads((form.get("selected") or ["[]"])[0])
                to_del = {(s["filepath"], s["filename"]) for s in selected}
                self.draft_files = [
                    f for f in self.draft_files if (f["filepath"], f["filename"]) not in to_del
                ]
                return 200, full, "application/json", b'{"filepath":"/"}'
            if action == "delete":
                fp = (form.get("filepath") or ["/"])[0]
                fn = (form.get("filename") or [""])[0]
                self.draft_files = [
                    f for f in self.draft_files if (f["filepath"], f["filename"]) != (fp, fn)
                ]
                return 200, full, "application/json", b'{"filepath":"/"}'
            if action == "mkdir":
                return 200, full, "application/json", b'{"filepath":"/"}'
            if action == "updatefile":
                old_fp = (form.get("filepath") or ["/"])[0]
                old_fn = (form.get("filename") or [""])[0]
                new_fp = (form.get("newfilepath") or [old_fp])[0]
                new_fn = (form.get("newfilename") or [old_fn])[0]
                for f in self.draft_files:
                    if f["filepath"] == old_fp and f["filename"] == old_fn:
                        f["filepath"] = new_fp
                        f["filename"] = new_fn
                return 200, full, "application/json", b'{"filepath":"/"}'
        return 404, full, "text/plain", b"not found"

    def post_session_multipart(
        self,
        url: str,
        fields: Any,
        file_field: str,
        filename: str,
        *,
        source_path: Path | None = None,
        raw_bytes: bytes | None = None,
        file_bytes: bytes | None = None,
        content_type: str = "application/octet-stream",
        cancel_event: threading.Event | None = None,
        on_progress: Any = None,
        timeout: float = 120.0,
    ) -> dict[str, Any]:
        del url, file_field, content_type, cancel_event, timeout
        data = raw_bytes if raw_bytes is not None else file_bytes
        if data is None and source_path is not None:
            data = Path(source_path).read_bytes()
        size = len(data or b"")
        field_list = list(fields)
        field_map = dict(field_list)
        self.upload_calls.append(
            {
                "filename": filename,
                "size": size,
                "fields": field_list,
                "field_map": field_map,
            }
        )
        if callable(on_progress):
            on_progress(size, size, 1_000_000.0)
        if self.next_upload_event is not None:
            ev = self.next_upload_event
            self.next_upload_event = None
            return ev
        savepath = field_map.get("savepath", "/")
        self.draft_files = [
            f
            for f in self.draft_files
            if not (f["filepath"] == savepath and f["filename"] == filename)
        ]
        self.draft_files.append(
            {
                "filename": filename,
                "filepath": savepath,
                "size": size,
                "filesize": f"{size / 1024:.1f} KB",
                "type": "zip" if filename.endswith(".zip") else "file",
                "datemodified": 1764740100,
                "datecreated": 1764740100,
            }
        )
        return {"id": 777001, "file": filename, "url": f"{self.moodle_site_origin}/draftfile.php/{filename}"}

    def post_session_form_no_redirect(
        self,
        url: str,
        form_data: Any = None,
        *,
        fields: Any = None,
        timeout: float = 30.0,
    ) -> FormSubmitOutcome:
        del timeout
        pairs = list(form_data if form_data is not None else (fields or ()))
        fmap = {str(k): str(v) for k, v in pairs}
        self._active_mutations += 1
        self.max_concurrent_mutations = max(
            self.max_concurrent_mutations, self._active_mutations
        )
        try:
            if self.save_delay_s > 0:
                time.sleep(self.save_delay_s)
            self.form_posts.append((url, fmap))
            action = fmap.get("action", "")
            cmid = fmap.get("id", "101")
            if action == "savesubmission":
                if self.save_outcome_override is not None:
                    out = self.save_outcome_override
                    self.save_outcome_override = None
                    return out
                if callable(self.on_save_success):
                    self.on_save_success(fmap)
                return FormSubmitOutcome(
                    ok=True,
                    status=303,
                    location=f"{self.moodle_site_origin}/mod/assign/view.php?id={cmid}",
                    final_url=f"{self.moodle_site_origin}/mod/assign/view.php?id={cmid}",
                    redirected=True,
                )
            if action == "confirmsubmit":
                if self.confirm_outcome_override is not None:
                    out = self.confirm_outcome_override
                    self.confirm_outcome_override = None
                    return out
                if callable(self.on_confirm_success):
                    self.on_confirm_success(fmap)
                return FormSubmitOutcome(
                    ok=True,
                    status=303,
                    location=f"{self.moodle_site_origin}/mod/assign/view.php?id={cmid}",
                    final_url=f"{self.moodle_site_origin}/mod/assign/view.php?id={cmid}",
                    redirected=True,
                )
            if action == "removesubmission":
                if self.remove_outcome_override is not None:
                    out = self.remove_outcome_override
                    self.remove_outcome_override = None
                    return out
                if callable(self.on_remove_success):
                    self.on_remove_success(fmap)
                return FormSubmitOutcome(
                    ok=True,
                    status=303,
                    location=f"{self.moodle_site_origin}/mod/assign/view.php?id={cmid}",
                    final_url=f"{self.moodle_site_origin}/mod/assign/view.php?id={cmid}",
                    redirected=True,
                )
            return FormSubmitOutcome(ok=False, status=200, html="<form id='mform1'>bad</form>", redirected=False)
        finally:
            self._active_mutations -= 1

    def download_session_file(self, url: str, **_kwargs: Any) -> bytes | None:
        del url
        self.download_calls += 1
        return b"downloaded"

    def download_file(self, url: str, **_kwargs: Any) -> bytes | None:
        del url
        self.download_calls += 1
        return b"downloaded"

    def call_ws_api(self, *_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("WS API must not be called in WebSubmissionGateway mode")


def test_view_snapshot_parses_6_plus_hidefull_files_absent_submissionstatusnew_and_team_row() -> None:
    six_files = [("/", f"file_{i}.pdf", f"3 Dec 2026, 10:0{i}") for i in range(1, 7)]
    html = _make_view_html(
        cmid=447463,
        status_class=None,  # Moodle omits submissionstatusnew
        status_label="No submissions have been made yet",
        files=six_files,
        hidefull=True,
        online_text="<p>My essay body</p>",
        team_label="Nhóm",
        previous_attempt_files=["old_attempt.pdf"],
        intro_handout="teacher_handout.pdf",
    )
    snap = parse_assign_view_snapshot(html, f"{COURSES_ORIGIN}/mod/assign/view.php?id=447463", 447463)

    assert len(snap.remote_files) == 6
    assert snap.raw_status == "new"
    assert snap.team_submission is True
    assert snap.has_exact_file_sizes is False
    assert snap.submission_id == 555
    assert snap.online_text.startswith("<p>My essay body</p>")
    assert "Summary..." not in snap.online_text
    names = {f.name for f in snap.remote_files}
    assert "old_attempt.pdf" not in names
    assert "teacher_handout.pdf" not in names
    assert "ref.pdf" not in names

    # English 4.5 "Group" row also sets team_submission=True
    html_en = _make_view_html(
        cmid=164518,
        origin=THNN_ORIGIN,
        team_label="Group",
    )
    snap_en = parse_assign_view_snapshot(html_en, f"{THNN_ORIGIN}/mod/assign/view.php?id=164518", 164518)
    assert snap_en.team_submission is True

    # Handout is still returned by parse_assign_view_details (for DetailView description handouts)
    details = parse_assign_view_details(html, f"{COURSES_ORIGIN}/mod/assign/view.php?id=447463", 447463)
    assert any(a["filename"] == "teacher_handout.pdf" for a in details["intro_attachments"])
    assert details["prefetched_snapshot"].fingerprint == snap.fingerprint

    # view_revision detects same-filename overwrite when timestamp text changes
    six_files_updated = [("/", f"file_{i}.pdf", f"3 Dec 2026, 11:0{i}") for i in range(1, 7)]
    html2 = _make_view_html(
        cmid=447463,
        status_class=None,
        status_label="No submissions have been made yet",
        files=six_files_updated,
        hidefull=True,
        team_label="Nhóm",
    )
    snap2 = parse_assign_view_snapshot(html2, f"{COURSES_ORIGIN}/mod/assign/view.php?id=447463", 447463)
    assert snap2.view_revision != snap.view_revision
    assert snap2.fingerprint != snap.fingerprint


def test_unstarted_timed_assignment_fails_closed_without_calling_editsubmission() -> None:
    transport = _FakeWebTransport(COURSES_ORIGIN)
    transport.view_html = _make_view_html(
        cmid=901,
        status_class=None,
        status_label="No submissions have been made yet",
        timelimit_gate=True,
        can_edit=True,
        can_remove=False,
    )
    gw = WebSubmissionGateway(transport, COURSES_ORIGIN)
    assert isinstance(gw, SubmissionGatewayPort)
    wf = SubmissionWorkflow(transport, gateway=gw, site_origin=COURSES_ORIGIN)

    snap_res = wf.load_snapshot(SubmissionTarget(f"{COURSES_ORIGIN}/mod/assign/view.php?id=901", None))
    assert snap_res.ok is True and snap_res.snapshot is not None
    assert snap_res.snapshot.has_timelimit_gate is True

    result = wf.mutate_files(
        SubmissionTarget(f"{COURSES_ORIGIN}/mod/assign/view.php?id=901", None),
        FileMutationIntent(
            operation=MutationOperation.ADD,
            selected_files=(SelectedFile("hw.pdf", 5),),
        ),
        selected_files=(SelectedSubmissionFile("hw.pdf", b"hello"),),
    )
    assert result.ok is False
    assert result.issue is not None
    assert result.issue.code == SubmissionErrorCode.UNSUPPORTED_OPERATION
    assert transport.editsubmission_calls == 0


def test_started_timed_assignment_allows_native_upload() -> None:
    transport = _FakeWebTransport(COURSES_ORIGIN)
    transport.view_html = _make_view_html(
        cmid=902,
        status_class=None,
        status_label="No submissions have been made yet",
        timelimit_gate=False,
        time_remaining="29 mins 40 secs",
        can_edit=True,
    )
    transport.edit_html = _make_editsubmission_html(cmid=902)

    def after_save(_fmap: dict[str, str]) -> None:
        transport.view_html = _make_view_html(
            cmid=902,
            status_class="submissionstatussubmitted",
            files=[("/", "hw.pdf", "3 Dec 2026, 10:15")],
            timelimit_gate=False,
            time_remaining="28 mins 10 secs",
            can_edit=True,
        )

    transport.on_save_success = after_save
    gw = WebSubmissionGateway(transport, COURSES_ORIGIN)
    wf = SubmissionWorkflow(transport, gateway=gw, site_origin=COURSES_ORIGIN)

    result = wf.mutate_files(
        SubmissionTarget(f"{COURSES_ORIGIN}/mod/assign/view.php?id=902", None),
        FileMutationIntent(
            operation=MutationOperation.ADD,
            selected_files=(SelectedFile("hw.pdf", 5),),
        ),
        selected_files=(SelectedSubmissionFile("hw.pdf", b"hello"),),
    )
    assert result.ok is True
    assert result.snapshot is not None
    assert result.snapshot.has_timelimit_gate is False
    assert result.snapshot.time_remaining_text == "28 mins 10 secs"
    assert transport.editsubmission_calls == 1


def test_editsubmission_preserves_onlinetext_uses_filepicker_accepted_types_and_rejects_unknown_plugin() -> None:
    full_essay = "<p>Paragraph 1 &amp; <strong>full untruncated essay</strong> " + ("x" * 2000) + "</p>"
    transport = _FakeWebTransport(COURSES_ORIGIN)
    transport.view_html = _make_view_html(
        cmid=105,
        status_class="submissionstatussubmitted",
        files=[("/", "existing.pdf", "3 Dec 2026, 09:00")],
        online_text="<p>Paragraph 1 ...</p>",
    )
    transport.draft_files = [
        {
            "filename": "existing.pdf",
            "filepath": "/",
            "size": 1024,
            "filesize": "1 KB",
            "type": "file",
            "datemodified": 1764740000,
            "datecreated": 1764740000,
        }
    ]
    transport.edit_html = _make_editsubmission_html(
        cmid=105,
        maxbytes="104857600",
        maxfiles="6",
        top_accepted_types=["document"],
        filepicker_accepted_types=[".pdf", ".docx"],
        upload_repo_id="9",
        onlinetext=full_essay,
        onlinetext_format=1,
        onlinetext_itemid=888001,
    )

    def after_save(_fmap: dict[str, str]) -> None:
        transport.view_html = _make_view_html(
            cmid=105,
            status_class="submissionstatussubmitted",
            files=[
                ("/", "existing.pdf", "3 Dec 2026, 09:00"),
                ("/", "new.pdf", "3 Dec 2026, 10:00"),
            ],
            online_text=full_essay,
        )

    transport.on_save_success = after_save
    gw = WebSubmissionGateway(transport, COURSES_ORIGIN)
    wf = SubmissionWorkflow(transport, gateway=gw, site_origin=COURSES_ORIGIN)

    res = wf.mutate_files(
        SubmissionTarget(f"{COURSES_ORIGIN}/mod/assign/view.php?id=105", None),
        FileMutationIntent(
            operation=MutationOperation.ADD,
            selected_files=(SelectedFile("new.pdf", 8),),
        ),
        selected_files=(SelectedSubmissionFile("new.pdf", b"%PDF-new"),),
    )
    assert res.ok is True
    assert len(transport.upload_calls) == 1
    up = transport.upload_calls[0]
    assert up["field_map"]["repo_id"] == "9"  # Dynamic upload repo_id
    assert up["field_map"]["title"] == ""  # Empty title preserves complex extensions
    accepted_sent = [v for k, v in up["fields"] if k == "accepted_types[]"]
    assert accepted_sent == [".pdf", ".docx"]  # From obj["filepicker"]["accepted_types"]
    assert "document" not in accepted_sent
    saved_form = transport.form_posts[-1][1]
    assert saved_form["onlinetext_editor[text]"] == full_essay
    assert saved_form["onlinetext_editor[format]"] == "1"
    assert saved_form["onlinetext_editor[itemid]"] == "888001"

    # Unknown plugin (e.g. Turnitin) fails closed with UNSUPPORTED_OPERATION before uploading!
    transport_turnitin = _FakeWebTransport(COURSES_ORIGIN)
    transport_turnitin.view_html = _make_view_html(cmid=106, status_class=None, status_label="No submission")
    transport_turnitin.edit_html = _make_editsubmission_html(
        cmid=106,
        extra_unknown_input='<input type="hidden" name="turnitin_eula_accepted" value="0">',
    )
    gw2 = WebSubmissionGateway(transport_turnitin, COURSES_ORIGIN)
    wf2 = SubmissionWorkflow(transport_turnitin, gateway=gw2, site_origin=COURSES_ORIGIN)
    turnitin_result = wf2.mutate_files(
        SubmissionTarget(f"{COURSES_ORIGIN}/mod/assign/view.php?id=106", None),
        FileMutationIntent(
            operation=MutationOperation.ADD,
            selected_files=(SelectedFile("a.pdf", 4),),
        ),
        selected_files=(SelectedSubmissionFile("a.pdf", b"abcd"),),
    )
    assert turnitin_result.ok is False
    assert turnitin_result.issue is not None
    assert turnitin_result.issue.code == SubmissionErrorCode.UNSUPPORTED_OPERATION
    assert transport_turnitin.upload_calls == []


def test_in_place_draft_mutations_last_file_remove_and_http_200_rejection() -> None:
    transport = _FakeWebTransport(THNN_ORIGIN)
    transport.view_html = _make_view_html(
        cmid=202,
        origin=THNN_ORIGIN,
        status_class="submissionstatusdraft",
        files=[("/", "bundle.zip", "3 Dec 2026, 09:00")],
        can_edit=True,
        can_submit=True,
        can_remove=True,
    )
    # Note: type == "zip" (NOT "file"!) and filesize == "1.2 MB" formatted string, size == 1200000 int
    transport.draft_files = [
        {
            "filename": "bundle.zip",
            "filepath": "/",
            "size": 1_200_000,
            "filesize": "1.2 MB",
            "type": "zip",
            "datemodified": 1764740000,
            "datecreated": 1764740000,
        }
    ]
    transport.edit_html = _make_editsubmission_html(cmid=202, origin=THNN_ORIGIN)
    transport.confirm_html = f"""
    <div id="region-main">
      <form class="mform" method="post" action="{THNN_ORIGIN}/mod/assign/view.php">
        <input type="hidden" name="id" value="202">
        <input type="hidden" name="userid" value="42">
        <input type="hidden" name="action" value="confirmsubmit">
        <input type="hidden" name="sesskey" value="sk_edit_1">
        <input type="hidden" name="_qf__mod_assign_confirm_submission_form" value="1">
        <input type="checkbox" id="id_submissionstatement" name="submissionstatement" value="1">
        <label for="id_submissionstatement">This assignment is my own work.</label>
      </form>
    </div>
    """
    transport.remove_confirm_html = f"""
    <div id="region-main">
      <form method="post" action="{THNN_ORIGIN}/mod/assign/view.php">
        <input type="hidden" name="id" value="202">
        <input type="hidden" name="action" value="removesubmission">
        <input type="hidden" name="userid" value="42">
        <input type="hidden" name="sesskey" value="sk_edit_1">
      </form>
    </div>
    """
    gw = WebSubmissionGateway(transport, THNN_ORIGIN)
    wf = SubmissionWorkflow(transport, gateway=gw, site_origin=THNN_ORIGIN)
    tgt = SubmissionTarget(f"{THNN_ORIGIN}/mod/assign/view.php?id=202", None)

    # 1. ADD triggers fileexists -> MUST call deletetmpfile & return DUPLICATE_FILENAME with 0 kept downloads
    transport.next_upload_event = {
        "event": "fileexists",
        "newfile": {"newfilepath": "/", "newfilename": "extra.pdf"},
    }
    dup_res = wf.mutate_files(
        tgt,
        FileMutationIntent(
            operation=MutationOperation.ADD,
            selected_files=(SelectedFile("extra.pdf", 4),),
        ),
        selected_files=(SelectedSubmissionFile("extra.pdf", b"1234"),),
    )
    assert dup_res.ok is False
    assert dup_res.issue is not None
    assert dup_res.issue.code == SubmissionErrorCode.DUPLICATE_FILENAME
    assert len(transport.deletetmpfile_calls) == 1
    assert transport.download_calls == 0

    # 2. ADD + finalize=True on drafts=1 with statement required -> saves draft, returns STATEMENT_NOT_ACCEPTED partial=True!
    def after_add_save(_fmap: dict[str, str]) -> None:
        transport.view_html = _make_view_html(
            cmid=202,
            origin=THNN_ORIGIN,
            status_class="submissionstatusdraft",
            files=[
                ("/", "bundle.zip", "3 Dec 2026, 09:00"),
                ("/", "extra.pdf", "3 Dec 2026, 10:00"),
            ],
            can_edit=True,
            can_submit=True,
            can_remove=True,
        )

    transport.on_save_success = after_add_save
    stmt_res = wf.mutate_files(
        tgt,
        FileMutationIntent(
            operation=MutationOperation.ADD,
            selected_files=(SelectedFile("extra.pdf", 4),),
            finalize=True,
            accept_statement=False,
        ),
        selected_files=(SelectedSubmissionFile("extra.pdf", b"1234"),),
    )
    assert stmt_res.ok is False
    assert stmt_res.partial is True
    assert stmt_res.issue is not None
    assert stmt_res.issue.code == SubmissionErrorCode.STATEMENT_NOT_ACCEPTED
    assert "own work" in stmt_res.issue.statement_text
    assert transport.download_calls == 0  # Kept bundle.zip was NEVER downloaded!

    # 3. Finalize uses action=confirmsubmit (NOT submitforgrading) + _qf__mod_assign_confirm_submission_form=1
    def after_confirm(_fmap: dict[str, str]) -> None:
        transport.view_html = _make_view_html(
            cmid=202,
            origin=THNN_ORIGIN,
            status_class="submissionstatussubmitted",
            files=[
                ("/", "bundle.zip", "3 Dec 2026, 09:00"),
                ("/", "extra.pdf", "3 Dec 2026, 10:00"),
            ],
            can_edit=True,
            can_submit=False,
            can_remove=True,
        )

    transport.on_confirm_success = after_confirm
    fin_res = wf.finalize_submission(
        tgt,
        FinalizeSubmissionIntent(
            accept_statement=True,
            expected_fingerprint=stmt_res.snapshot.fingerprint if stmt_res.snapshot else "",
        ),
    )
    assert fin_res.ok is True
    assert fin_res.outcome == MutationOutcome.SUBMITTED_FOR_GRADING
    confirm_post = transport.form_posts[-1][1]
    assert confirm_post["action"] == "confirmsubmit"
    assert confirm_post["_qf__mod_assign_confirm_submission_form"] == "1"
    assert confirm_post["submissionstatement"] == "1"

    # 4. RENAME into subfolder uses mkdir + updatefile without newauthor/newlicense
    def after_rename(_fmap: dict[str, str]) -> None:
        transport.view_html = _make_view_html(
            cmid=202,
            origin=THNN_ORIGIN,
            status_class="submissionstatussubmitted",
            files=[
                ("/", "bundle.zip", "3 Dec 2026, 09:00"),
                ("/sub/", "renamed.pdf", "3 Dec 2026, 10:05"),
            ],
            can_edit=True,
            can_remove=True,
        )

    transport.on_save_success = after_rename
    ren_res = wf.mutate_files(
        tgt,
        FileMutationIntent(
            operation=MutationOperation.RENAME,
            rename_identity=("/", "extra.pdf"),
            new_name="renamed.pdf",
            new_filepath="/sub/",
        ),
    )
    assert ren_res.ok is True
    ajax_actions = [a for a, _ in transport.draft_ajax_calls]
    assert "mkdir" in ajax_actions
    assert "updatefile" in ajax_actions
    update_forms = [f for a, f in transport.draft_ajax_calls if a == "updatefile"]
    assert "newauthor" not in update_forms[-1]
    assert "newlicense" not in update_forms[-1]

    # 5. Partial REMOVE uses deleteselected
    def after_partial_remove(_fmap: dict[str, str]) -> None:
        transport.view_html = _make_view_html(
            cmid=202,
            origin=THNN_ORIGIN,
            status_class="submissionstatussubmitted",
            files=[("/", "bundle.zip", "3 Dec 2026, 09:00")],
            can_edit=True,
            can_remove=True,
        )

    transport.on_save_success = after_partial_remove
    rem_part = wf.mutate_files(
        tgt,
        FileMutationIntent(
            operation=MutationOperation.REMOVE,
            remove_identities=(("/sub/", "renamed.pdf"),),
        ),
    )
    assert rem_part.ok is True
    assert any(a == "deleteselected" for a, _ in transport.draft_ajax_calls)

    # 6. HTTP 200 form re-render with submissionmodified -> STALE_SNAPSHOT
    transport.save_outcome_override = FormSubmitOutcome(
        ok=False,
        status=200,
        html='<form id="mform1"><div class="invalid-feedback">submissionmodified</div></form>',
        error_code="form_rerendered",
        redirected=False,
    )
    stale_res = wf.mutate_files(
        tgt,
        FileMutationIntent(
            operation=MutationOperation.REPLACE,
            selected_files=(SelectedFile("fresh.pdf", 4),),
        ),
        selected_files=(SelectedSubmissionFile("fresh.pdf", b"data"),),
    )
    assert stale_res.ok is False
    assert stale_res.issue is not None
    assert stale_res.issue.code == SubmissionErrorCode.STALE_SNAPSHOT

    # 7. Last-file REMOVE with empty online_text routes directly to removesubmission
    transport.view_html = _make_view_html(
        cmid=202,
        origin=THNN_ORIGIN,
        status_class="submissionstatussubmitted",
        files=[("/", "bundle.zip", "3 Dec 2026, 09:00")],
        can_edit=True,
        can_remove=True,
    )

    def after_remove_all(_fmap: dict[str, str]) -> None:
        transport.draft_files = []
        transport.view_html = _make_view_html(
            cmid=202,
            origin=THNN_ORIGIN,
            status_class=None,
            status_label="No submissions have been made yet",
            files=[],
            can_edit=True,
            can_remove=False,
        )

    transport.on_remove_success = after_remove_all
    rem_last = wf.mutate_files(
        tgt,
        FileMutationIntent(
            operation=MutationOperation.REMOVE,
            remove_identities=(("/", "bundle.zip"),),
        ),
    )
    assert rem_last.ok is True
    assert rem_last.outcome == MutationOutcome.SUBMISSION_REMOVED
    assert transport.form_posts[-1][1]["action"] == "removesubmission"


def test_shared_per_origin_cmid_lock_serializes_concurrent_workflows() -> None:
    transport = _FakeWebTransport(COURSES_ORIGIN)
    transport.save_delay_s = 0.08
    transport.view_html = _make_view_html(cmid=303, status_class=None, status_label="No submission")
    transport.edit_html = _make_editsubmission_html(cmid=303)

    def after_save(_fmap: dict[str, str]) -> None:
        transport.view_html = _make_view_html(
            cmid=303,
            status_class="submissionstatussubmitted",
            files=[(f["filepath"], f["filename"], "3 Dec 2026") for f in transport.draft_files],
        )

    transport.on_save_success = after_save
    # Two separate SubmissionWorkflow instances (e.g. Dashboard DetailView & Courses PaneAssignmentView)
    wf1 = SubmissionWorkflow(transport, gateway=WebSubmissionGateway(transport, COURSES_ORIGIN), site_origin=COURSES_ORIGIN)
    wf2 = SubmissionWorkflow(transport, gateway=WebSubmissionGateway(transport, COURSES_ORIGIN), site_origin=COURSES_ORIGIN)
    tgt = SubmissionTarget(f"{COURSES_ORIGIN}/mod/assign/view.php?id=303", None)

    results: list[Any] = []

    def run_add(wf: SubmissionWorkflow, fname: str) -> None:
        results.append(
            wf.mutate_files(
                tgt,
                FileMutationIntent(
                    operation=MutationOperation.ADD,
                    selected_files=(SelectedFile(fname, 4),),
                ),
                selected_files=(SelectedSubmissionFile(fname, b"body"),),
            )
        )

    t1 = threading.Thread(target=run_add, args=(wf1, "one.pdf"))
    t2 = threading.Thread(target=run_add, args=(wf2, "two.pdf"))
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    assert len(results) == 2
    assert all(r.ok for r in results)
    assert transport.max_concurrent_mutations == 1


def test_data_orchestrator_fetch_full_details_attaches_prefetched_snapshot_single_get(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from config import settings
    from core.data_orchestrator import DataOrchestrator

    monkeypatch.setattr(settings, "MOODLE_WS_TOKEN", "")
    monkeypatch.setattr(settings, "UTH_USERNAME", "2251120001")
    monkeypatch.setattr(settings, "UTH_PASSWORD", "secret")
    monkeypatch.setattr(settings, "UTH_CREDENTIALS_ORIGIN", COURSES_ORIGIN)

    orch = DataOrchestrator.__new__(DataOrchestrator)
    orch._detail_lock = threading.Lock()
    orch._detail_cache = {}
    orch._detail_inflight = {}
    orch._detail_cache_generation = 1
    orch._sync_account_scope = lambda: None
    orch._get_cached_detail = lambda _url: None
    cached_store: dict[str, dict[str, Any]] = {}
    orch._set_cached_detail = lambda url, data, _gen: cached_store.__setitem__(url, data)

    get_calls: list[str] = []
    thnn_html = _make_view_html(
        cmid=808,
        origin=THNN_ORIGIN,
        status_class="submissionstatusdraft",
        files=[("/", "essay.docx", "3 Dec 2026")],
        can_edit=True,
        can_submit=True,
        intro_handout="rubric.pdf",
    )

    class _FakeSiteClient:
        def __init__(self, origin: str, html: str) -> None:
            self.moodle_site_origin = origin
            self._html = html

        def can_access_web_session(self) -> bool:
            return True

        def open_session_url(self, url: str) -> tuple[str, str, bool]:
            get_calls.append(url)
            return url, self._html, False

    orch.client = _FakeSiteClient(COURSES_ORIGIN, _make_view_html(cmid=707, origin=COURSES_ORIGIN))
    orch.thnn_client = _FakeSiteClient(THNN_ORIGIN, thnn_html)
    orch.moodle_service = None

    act = {
        "name": "THNN Essay",
        "type": "assignment",
        "site_identity": "thnn",
        "url": f"{THNN_ORIGIN}/mod/assign/view.php?id=808",
        "course_id": 50,
    }
    enriched = orch.fetch_full_details(act)

    assert len(get_calls) == 1
    snap = enriched["details"].get("prefetched_snapshot")
    assert isinstance(snap, SubmissionSnapshot)
    assert snap.raw_status == "draft"
    assert snap.submission_drafts is True
    assert snap.remote_names == ("essay.docx",)
    assert enriched["submission_status"] == "draft"
    assert any(a["filename"] == "rubric.pdf" for a in enriched["details"].get("intro_attachments", []))


def test_drafts_zero_statement_blocks_before_upload_and_team_and_demo_fail_closed(
    tmp_path: Path,
) -> None:
    from core.data_cache import DataCache

    # 1. drafts=0 with statement checkbox on editsubmission -> partial=False, 0 bytes uploaded!
    transport = _FakeWebTransport(COURSES_ORIGIN)
    transport.view_html = _make_view_html(
        cmid=401,
        status_class=None,
        status_label="No submissions have been made yet",
        can_edit=True,
        can_submit=False,
    )
    transport.edit_html = _make_editsubmission_html(
        cmid=401,
        statement_label="Tôi cam kết bài làm này là của riêng tôi.",
    )
    wf = SubmissionWorkflow(
        transport,
        gateway=WebSubmissionGateway(transport, COURSES_ORIGIN),
        site_origin=COURSES_ORIGIN,
    )
    res = wf.mutate_files(
        SubmissionTarget(f"{COURSES_ORIGIN}/mod/assign/view.php?id=401", None),
        FileMutationIntent(
            operation=MutationOperation.ADD,
            selected_files=(SelectedFile("lab.pdf", 4),),
            accept_statement=False,
        ),
        selected_files=(SelectedSubmissionFile("lab.pdf", b"data"),),
    )
    assert res.ok is False
    assert res.partial is False
    assert res.issue is not None
    assert res.issue.code == SubmissionErrorCode.STATEMENT_NOT_ACCEPTED
    assert "cam kết" in res.issue.statement_text
    assert transport.upload_calls == []

    # 2. team_submission=True fails closed with 0 GET editsubmission calls
    team_t = _FakeWebTransport(THNN_ORIGIN)
    team_t.view_html = _make_view_html(cmid=402, origin=THNN_ORIGIN, team_label="Group")
    team_wf = SubmissionWorkflow(
        team_t, gateway=WebSubmissionGateway(team_t, THNN_ORIGIN), site_origin=THNN_ORIGIN
    )
    team_res = team_wf.mutate_files(
        SubmissionTarget(f"{THNN_ORIGIN}/mod/assign/view.php?id=402", None),
        FileMutationIntent(
            operation=MutationOperation.ADD,
            selected_files=(SelectedFile("team.pdf", 4),),
        ),
        selected_files=(SelectedSubmissionFile("team.pdf", b"data"),),
    )
    assert team_res.ok is False
    assert team_res.issue is not None
    assert team_res.issue.code == SubmissionErrorCode.UNSUPPORTED_OPERATION
    assert team_t.editsubmission_calls == 0

    # 3. Demo mode fails closed with DEMO_READ_ONLY and 0 GET editsubmission calls
    demo_t = _FakeWebTransport(COURSES_ORIGIN)
    demo_t.is_demo_mode = True
    demo_t.view_html = _make_view_html(cmid=403, status_class=None, status_label="No submission")
    demo_wf = SubmissionWorkflow(
        demo_t, gateway=WebSubmissionGateway(demo_t, COURSES_ORIGIN), site_origin=COURSES_ORIGIN
    )
    demo_res = demo_wf.mutate_files(
        SubmissionTarget(f"{COURSES_ORIGIN}/mod/assign/view.php?id=403", None),
        FileMutationIntent(
            operation=MutationOperation.ADD,
            selected_files=(SelectedFile("demo.pdf", 4),),
        ),
        selected_files=(SelectedSubmissionFile("demo.pdf", b"data"),),
    )
    assert demo_res.ok is False
    assert demo_res.issue is not None
    assert demo_res.issue.code == SubmissionErrorCode.DEMO_READ_ONLY
    assert demo_t.editsubmission_calls == 0

    # 4. DataCache cleanly strips non-JSON prefetched_snapshot when persisting activities
    cache = DataCache(cache_dir=tmp_path, namespace="test_acct")
    snap = parse_assign_view_snapshot(transport.view_html, f"{COURSES_ORIGIN}/mod/assign/view.php?id=401", 401)
    saved = cache.save_local_activities(
        [
            {
                "name": "Lab 1",
                "url": f"{COURSES_ORIGIN}/mod/assign/view.php?id=401",
                "details": {"description_html": "<p>ok</p>", "prefetched_snapshot": snap},
            }
        ]
    )
    assert saved is True
    loaded_acts, _ = cache.load()
    assert len(loaded_acts) == 1
    assert "prefetched_snapshot" not in loaded_acts[0]["details"]


def test_review_finding1_team_recheck_on_editsubmission_header_colon_and_strict_itemid() -> None:
    # 1a. Header normalization strips trailing colon and extra whitespace ("  Nhóm : ")
    html_colon = _make_view_html(cmid=501, team_label="  Nhóm : ")
    snap_colon = parse_assign_view_snapshot(html_colon, f"{COURSES_ORIGIN}/mod/assign/view.php?id=501", 501)
    assert snap_colon.team_submission is True

    # 1b. Team submission detected on editsubmission even if view.php omitted Group row
    transport = _FakeWebTransport(COURSES_ORIGIN)
    transport.view_html = _make_view_html(cmid=502, status_class=None, status_label="No submission")
    transport.edit_html = _make_editsubmission_html(
        cmid=502,
        statement_label="Bài làm này được nộp cho cả nhóm.",
    )
    gw = WebSubmissionGateway(transport, COURSES_ORIGIN)
    wf = SubmissionWorkflow(transport, gateway=gw, site_origin=COURSES_ORIGIN)
    res_team = wf.mutate_files(
        SubmissionTarget(f"{COURSES_ORIGIN}/mod/assign/view.php?id=502", None),
        FileMutationIntent(
            operation=MutationOperation.ADD,
            selected_files=(SelectedFile("a.pdf", 4),),
            accept_statement=True,
        ),
        selected_files=(SelectedSubmissionFile("a.pdf", b"data"),),
    )
    assert res_team.ok is False
    assert res_team.issue is not None
    assert res_team.issue.code == SubmissionErrorCode.UNSUPPORTED_OPERATION
    assert transport.upload_calls == []

    # 1c. Mismatched M.form_filemanager.init itemid fails closed (no fallback_obj!)
    transport_mismatch = _FakeWebTransport(COURSES_ORIGIN)
    transport_mismatch.view_html = _make_view_html(cmid=503, status_class=None, status_label="No submission")
    transport_mismatch.edit_html = f"""
    <div id="region-main">
      <form id="mform1" class="mform" method="post" action="{COURSES_ORIGIN}/mod/assign/view.php">
        <input type="hidden" name="id" value="503">
        <input type="hidden" name="userid" value="42">
        <input type="hidden" name="action" value="savesubmission">
        <input type="hidden" name="sesskey" value="sk503">
        <input type="hidden" name="lastmodified" value="1764740000">
        <input type="hidden" name="files_filemanager" value="777001">
      </form>
      <script>
        M.form_filemanager.init(Y, {{"itemid": 111, "maxfiles": 1, "filepicker": {{"repositories": {{"5": {{"id": "5", "type": "upload"}}}}}}}});
      </script>
    </div>
    """
    gw_m = WebSubmissionGateway(transport_mismatch, COURSES_ORIGIN)
    wf_m = SubmissionWorkflow(transport_mismatch, gateway=gw_m, site_origin=COURSES_ORIGIN)
    res_m = wf_m.mutate_files(
        SubmissionTarget(f"{COURSES_ORIGIN}/mod/assign/view.php?id=503", None),
        FileMutationIntent(
            operation=MutationOperation.ADD,
            selected_files=(SelectedFile("a.pdf", 4),),
        ),
        selected_files=(SelectedSubmissionFile("a.pdf", b"data"),),
    )
    assert res_m.ok is False
    assert res_m.issue is not None
    assert res_m.issue.code == SubmissionErrorCode.UNSUPPORTED_OPERATION


def test_review_finding2_live_http200_stale_hidden_statement_zero_and_client_remove(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from config import settings
    from core.client import MoodleClient
    from core.moodle.submission_web_gateway import _classify_form_rerender_error

    # 2a. Live Moodle 4.3/4.5 localized stale messages + id_error_lastmodified
    for html_snippet in (
        '<div id="id_error_lastmodified">Error</div>',
        "<p>Your existing submission data was changed</p>",
        "<p>Dữ liệu bài nộp đã bị chỉnh sửa bởi người khác</p>",
        "<p>Submission has been modified by somebody else</p>",
    ):
        assert _classify_form_rerender_error(html_snippet) == "stale_snapshot"

    # 2b. Strip hidden ("submissionstatement", "0") before appending ("submissionstatement", "1")
    #     and preserve stale_snapshot / statement_not_accepted on confirm_submit!
    transport = _FakeWebTransport(COURSES_ORIGIN)
    transport.view_html = _make_view_html(
        cmid=504,
        status_class="submissionstatusdraft",
        files=[("/", "a.pdf", "3 Dec 2026")],
        can_edit=True,
        can_submit=True,
    )
    transport.confirm_html = f"""
    <div id="region-main">
      <form class="mform" method="post" action="{COURSES_ORIGIN}/mod/assign/view.php">
        <input type="hidden" name="id" value="504">
        <input type="hidden" name="userid" value="42">
        <input type="hidden" name="action" value="confirmsubmit">
        <input type="hidden" name="sesskey" value="sk504">
        <input type="hidden" name="_qf__mod_assign_confirm_submission_form" value="1">
        <input type="hidden" name="submissionstatement" value="0">
        <input type="checkbox" id="id_submissionstatement" name="submissionstatement" value="1">
        <label for="id_submissionstatement">Cam kết gốc Moodle</label>
      </form>
    </div>
    """
    seen_raw_pairs: list[list[tuple[str, str]]] = []
    orig_post = transport.post_session_form_no_redirect

    def spy_post(url: str, form_data: Any = None, **kw: Any) -> FormSubmitOutcome:
        pairs = list(form_data or ())
        seen_raw_pairs.append(pairs)
        return orig_post(url, pairs, **kw)

    transport.post_session_form_no_redirect = spy_post  # type: ignore[method-assign]
    gw = WebSubmissionGateway(transport, COURSES_ORIGIN)
    wf = SubmissionWorkflow(transport, gateway=gw, site_origin=COURSES_ORIGIN)

    # Confirm returns HTTP 200 with id_error_lastmodified -> STALE_SNAPSHOT!
    transport.confirm_outcome_override = FormSubmitOutcome(
        ok=False,
        status=200,
        html='<form id="mform1_xyz"><div id="id_error_lastmodified">modified</div></form>',
        error_code="form_rerendered",
        redirected=False,
    )
    stale_fin = wf.finalize_submission(
        SubmissionTarget(f"{COURSES_ORIGIN}/mod/assign/view.php?id=504", None),
        FinalizeSubmissionIntent(accept_statement=True),
    )
    assert stale_fin.ok is False
    assert stale_fin.issue is not None
    assert stale_fin.issue.code == SubmissionErrorCode.STALE_SNAPSHOT
    # Hidden ("submissionstatement", "0") was stripped before sending ("submissionstatement", "1")
    stmt_pairs = [v for k, v in seen_raw_pairs[-1] if k == "submissionstatement"]
    assert stmt_pairs == ["1"]

    # Confirm returns HTTP 200 with id_error_submissionstatement -> STATEMENT_NOT_ACCEPTED with text
    transport.confirm_outcome_override = FormSubmitOutcome(
        ok=False,
        status=200,
        html='<form id="mform1_xyz"><div id="id_error_submissionstatement">required</div></form>',
        error_code="form_rerendered",
        redirected=False,
    )
    stmt_fin = wf.finalize_submission(
        SubmissionTarget(f"{COURSES_ORIGIN}/mod/assign/view.php?id=504", None),
        FinalizeSubmissionIntent(accept_statement=True),
    )
    assert stmt_fin.ok is False
    assert stmt_fin.issue is not None
    assert stmt_fin.issue.code == SubmissionErrorCode.STATEMENT_NOT_ACCEPTED
    assert "Cam kết gốc Moodle" in stmt_fin.issue.statement_text

    # 2c. MoodleClient.remove_assignment_submission rejects mform1_<suffix> and removesubmissionconfirm URL
    monkeypatch.setattr(settings, "UTH_USERNAME", "student_c2")
    monkeypatch.setattr(settings, "UTH_PASSWORD", "pw-c2")
    monkeypatch.setattr(settings, "UTH_CREDENTIALS_ORIGIN", COURSES_ORIGIN)
    client = MoodleClient(COURSES_ORIGIN)
    client._sesskey = "sk_c2"
    client._session_owner = "student_c2"
    from http.cookiejar import Cookie

    client._cookie_jar.set_cookie(
        Cookie(0, "MoodleSession", "v", None, False, "courses.ut.edu.vn", False, False, "/", True, True, None, True, None, None, {}, False)
    )

    confirm_form = (
        '<form method="post" action="/mod/assign/view.php">'
        '<input name="id" value="55"><input name="action" value="removesubmission">'
        '<input name="userid" value="42"><input name="sesskey" value="sk_c2"></form>'
    )
    monkeypatch.setattr(
        client,
        "_open_html",
        lambda path, *, data=None, timeout=20: (
            (f"{COURSES_ORIGIN}/mod/assign/view.php?id=55&action=removesubmissionconfirm", confirm_form)
            if data is None
            else (f"{COURSES_ORIGIN}/mod/assign/view.php?id=55", '<form id="mform1_random99">err</form>')
        ),
    )
    assert client.remove_assignment_submission(55, expected_user_id=42) is False

    monkeypatch.setattr(
        client,
        "_open_html",
        lambda path, *, data=None, timeout=20: (
            (f"{COURSES_ORIGIN}/mod/assign/view.php?id=55&action=removesubmissionconfirm", confirm_form)
            if data is None
            else (f"{COURSES_ORIGIN}/mod/assign/view.php?id=55&action=removesubmissionconfirm", "<html>still confirm</html>")
        ),
    )
    assert client.remove_assignment_submission(55, expected_user_id=42) is False


def test_review_finding3_known_dirs_skips_duplicate_mkdir_on_existing_and_batch_subfolders() -> None:
    transport = _FakeWebTransport(COURSES_ORIGIN)
    transport.view_html = _make_view_html(
        cmid=505,
        status_class="submissionstatussubmitted",
        files=[("/docs/", "existing.pdf", "3 Dec 2026")],
    )
    transport.draft_files = [
        {
            "filename": "existing.pdf",
            "filepath": "/docs/",
            "size": 100,
            "filesize": "100 B",
            "type": "file",
            "datemodified": 1764740000,
            "datecreated": 1764740000,
        }
    ]
    transport.edit_html = _make_editsubmission_html(cmid=505)

    # Simulate live Moodle rejecting mkdir on an already-existing folder!
    created_dirs: set[str] = {"/", "/docs/"}
    orig_raw = transport.open_session_raw

    def strict_mkdir_raw(url: str, **kw: Any) -> tuple[int, str, str, bytes]:
        if "draftfiles_ajax.php" in url and "action=mkdir" in url:
            form = parse_qs((kw.get("body") or b"").decode("utf-8"))
            parent = (form.get("filepath") or ["/"])[0]
            dirname = (form.get("newdirname") or [""])[0]
            full_dir = f"{parent.rstrip('/')}/{dirname}/"
            if full_dir in created_dirs:
                return 200, url, "application/json", b'{"error":"Folder already exists"}'
            created_dirs.add(full_dir)
        return orig_raw(url, **kw)

    transport.open_session_raw = strict_mkdir_raw  # type: ignore[method-assign]

    def after_save(_fmap: dict[str, str]) -> None:
        transport.view_html = _make_view_html(
            cmid=505,
            status_class="submissionstatussubmitted",
            files=[
                ("/docs/", "existing.pdf", "3 Dec 2026"),
                ("/docs/", "added_existing_dir.pdf", "3 Dec 2026"),
                ("/newdir/", "one.pdf", "3 Dec 2026"),
                ("/newdir/", "two.pdf", "3 Dec 2026"),
            ],
        )

    transport.on_save_success = after_save
    gw = WebSubmissionGateway(transport, COURSES_ORIGIN)
    wf = SubmissionWorkflow(transport, gateway=gw, site_origin=COURSES_ORIGIN)

    res = wf.mutate_files(
        SubmissionTarget(f"{COURSES_ORIGIN}/mod/assign/view.php?id=505", None),
        FileMutationIntent(
            operation=MutationOperation.ADD,
            selected_files=(
                SelectedFile("added_existing_dir.pdf", 4, filepath="/docs/"),
                SelectedFile("one.pdf", 4, filepath="/newdir/"),
                SelectedFile("two.pdf", 4, filepath="/newdir/"),
            ),
        ),
        selected_files=(
            SelectedSubmissionFile("added_existing_dir.pdf", b"1111", filepath="/docs/"),
            SelectedSubmissionFile("one.pdf", b"2222", filepath="/newdir/"),
            SelectedSubmissionFile("two.pdf", b"3333", filepath="/newdir/"),
        ),
    )
    assert res.ok is True
    mkdir_calls = [f for a, f in transport.draft_ajax_calls if a == "mkdir"]
    assert len(mkdir_calls) == 1
    assert mkdir_calls[0]["newdirname"] == ["newdir"]


def test_review_finding4_desktop_ws_upload_reads_source_path_when_bytes_empty(
    tmp_path: Path,
) -> None:
    from tests.test_submission_workflow import workflow_fixture

    disk_file = tmp_path / "desktop_ws.pdf"
    disk_file.write_bytes(b"%PDF-disk")

    wf, client, _service = workflow_fixture()
    res = wf.mutate_files(
        SubmissionTarget(f"{COURSES_ORIGIN}/mod/assign/view.php?id=123", 456),
        FileMutationIntent(
            operation=MutationOperation.ADD,
            selected_files=(
                SelectedFile("desktop_ws.pdf", 9, source_path=str(disk_file)),
            ),
        ),
        selected_files=(
            SelectedSubmissionFile(
                name="desktop_ws.pdf",
                bytes=b"",
                filepath="/",
                source_path=disk_file,
            ),
        ),
    )
    assert res.ok is True
    assert any(
        u.name == "desktop_ws.pdf" and u.content == b"%PDF-disk" for u in client.uploads
    )


def test_review_finding6_intro_actions_ignored_empty_html_onlinetext_and_demo_draft_403() -> None:
    # 6a. Action link inside #intro or for another cmid MUST NOT trigger has_timelimit_gate / can_edit;
    #     <form action=".../mod/assign/view.php?id=601&action=editsubmission"> without hidden action works!
    html_intro_trap = f"""
    <div id="region-main">
      <div id="intro">
        <a href="{COURSES_ORIGIN}/mod/assign/view.php?id=601&action=editsubmission" class="btn">Fake intro btn</a>
      </div>
      <div class="submissionstatustable">
        <table><tr><th>Submission status</th><td>No submission</td></tr>
        <tr><th>Online text</th><td><div class="full_assignsubmission_onlinetext_9"><div class="no-overflow"><p><br></p></div></div></td></tr>
        </table>
      </div>
      <a href="{COURSES_ORIGIN}/mod/assign/view.php?id=999&action=editsubmission" class="btn">Other cmid</a>
      <a href="{COURSES_ORIGIN}/course/view.php?id=601&action=submit" class="btn">Non-assign view.php</a>
      <form method="get" action="{COURSES_ORIGIN}/mod/assign/view.php?id=601&action=editsubmission">
        <button type="submit">Edit</button>
      </form>
    </div>
    """
    snap = parse_assign_view_snapshot(html_intro_trap, f"{COURSES_ORIGIN}/mod/assign/view.php?id=601", 601)
    assert snap.has_timelimit_gate is False
    assert snap.can_edit is True
    assert snap.can_submit is False
    assert snap.online_text == ""  # Empty HTML wrapper treated as empty!

    # 6b. _post_draftfiles_ajax maps HTTP 403 + b"Demo mode is read-only" -> demo_read_only
    class _Demo403Transport(_FakeWebTransport):
        def open_session_raw(self, url: str, **_kw: Any) -> tuple[int, str, str, bytes]:
            return 403, url, "text/plain", b"Demo mode is read-only"

    demo_t = _Demo403Transport(COURSES_ORIGIN)
    demo_t.view_html = _make_view_html(cmid=602, status_class=None, status_label="No submission")
    demo_t.edit_html = _make_editsubmission_html(cmid=602)
    gw_demo = WebSubmissionGateway(demo_t, COURSES_ORIGIN)
    wf_demo = SubmissionWorkflow(demo_t, gateway=gw_demo, site_origin=COURSES_ORIGIN)
    res_demo = wf_demo.mutate_files(
        SubmissionTarget(f"{COURSES_ORIGIN}/mod/assign/view.php?id=602", None),
        FileMutationIntent(
            operation=MutationOperation.ADD,
            selected_files=(SelectedFile("x.pdf", 4),),
        ),
        selected_files=(SelectedSubmissionFile("x.pdf", b"1234"),),
    )
    assert res_demo.ok is False
    assert res_demo.issue is not None
    assert res_demo.issue.code == SubmissionErrorCode.DEMO_READ_ONLY


def test_assign_view_status_data_dedupes_and_excludes_file_and_due_blobs_en_and_vi(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import config
    from core.data_orchestrator import DataOrchestrator
    from core.moodle.web_sync_adapter import parse_activity_detail_html
    from core.moodle.capability_gate import WsCapabilityGate

    en_url = f"{COURSES_ORIGIN}/mod/assign/view.php?id=701"
    en_html = f"""
    <div id="region-main">
      <div data-region="activity-dates">
        <div><strong>Opened:</strong> Wednesday, 3 December 2025, 12:00 AM</div>
        <div><strong>Due:</strong> Thursday, 3 December 2026, 9:07 AM</div>
      </div>
      <div id="intro"><p>Nộp báo cáo đồ án cuối kỳ.</p></div>
      <div class="submissionstatustable">
        <table class="generaltable"><tbody>
          <tr><th>Submission status</th><td class="submissionstatussubmitted">Submitted for grading</td></tr>
          <tr><th>Grading status</th><td class="submissionnotgraded">Not graded</td></tr>
          <tr><th>Time remaining</th><td class="timeremaining">Assignment was submitted 3 hours 6 mins early</td></tr>
          <tr><th>Last modified</th><td>Thursday, 3 December 2026, 6:01 AM</td></tr>
          <tr><th>File submissions</th><td>
            <div class="summary_assignsubmission_file_701">
              <div class="fileuploadsubmission">
                <a href="{COURSES_ORIGIN}/pluginfile.php/10/assignsubmission_file/submission_files/701/Link%20repo%20d%E1%BB%B1%20%C3%A1n.txt">Link repo dự án.txt</a>
              </div>
              <div class="fileuploadsubmissiontime">3 December 2026, 6:01 AM</div>
              <div class="fileuploadsubmission">
                <a href="{COURSES_ORIGIN}/pluginfile.php/10/assignsubmission_file/submission_files/701/UTHelper-Bao-cao-tong-ket-cuoi-ky.pdf">UTHelper-Bao-cao-tong-ket-cuoi-ky.pdf</a>
              </div>
              <div class="fileuploadsubmissiontime">3 December 2026, 5:59 AM</div>
            </div>
          </td></tr>
          <tr><th>Online text</th><td><div class="summary_assignsubmission_onlinetext_701"><p>Summary text</p></div></td></tr>
          <tr><th>Submission comments</th><td><div class="comment-ctrl"><a class="comment-link">Comments (0)</a></div></td></tr>
        </tbody></table>
      </div>
    </div>
    """

    vi_url = f"{COURSES_ORIGIN}/mod/assign/view.php?id=702"
    vi_html = f"""
    <div id="region-main">
      <div class="activity-dates">
        <div><strong>Đã mở:</strong> Thứ Tư, 3 Tháng 12 2025, 12:00 AM</div>
        <div><strong>Đến hạn:</strong> Chủ Nhật, 24 Tháng 1 2027, 11:59 PM</div>
      </div>
      <div id="intro"><p>Bài tập tuần 10.</p></div>
      <div class="submissionstatustable">
        <table class="generaltable"><tbody>
          <tr><th>Trạng thái bài nộp</th><td>Không có bài nộp</td></tr>
          <tr><th>Trạng thái chấm điểm</th><td class="submissionnotgraded">Chưa chấm điểm</td></tr>
          <tr><th>Lần sửa đổi cuối</th><td>-</td></tr>
          <tr><th>Tệp tin đã nộp</th><td>
            <div class="summary_assignsubmission_file_702">
              <div class="fileuploadsubmission">
                <a href="{COURSES_ORIGIN}/pluginfile.php/10/assignsubmission_file/submission_files/702/Bai_lam.pdf">Bai_lam.pdf</a>
              </div>
              <div class="fileuploadsubmissiontime">3 Tháng 12 2026, 6:01 AM</div>
            </div>
          </td></tr>
          <tr><th>Văn bản trực tuyến</th><td><div class="summary_assignsubmission_onlinetext_702"><p>Nội dung</p></div></td></tr>
          <tr><th>Nhận xét bài nộp</th><td><div class="comment-ctrl">Bình luận (0)</div></td></tr>
        </tbody></table>
      </div>
    </div>
    """

    # 1. Direct parse_assign_view_details (EN + VI)
    en_assign = parse_assign_view_details(en_html, en_url, 701)
    assert "Submission status" not in en_assign["status_data"]
    assert en_assign["status_data"]["Trạng thái nộp bài"] == "Submitted for grading"
    assert "File submissions" not in en_assign["status_data"]
    assert "Online text" not in en_assign["status_data"]
    assert "Submission comments" not in en_assign["status_data"]
    assert [f.name for f in en_assign["prefetched_snapshot"].remote_files] == [
        "Link repo dự án.txt",
        "UTHelper-Bao-cao-tong-ket-cuoi-ky.pdf",
    ]

    vi_assign = parse_assign_view_details(vi_html, vi_url, 702)
    assert "Trạng thái bài nộp" not in vi_assign["status_data"]
    assert vi_assign["status_data"]["Trạng thái nộp bài"] == "Không có bài nộp"
    assert "Tệp tin đã nộp" not in vi_assign["status_data"]
    assert "Văn bản trực tuyến" not in vi_assign["status_data"]
    assert "Nhận xét bài nộp" not in vi_assign["status_data"]
    assert [f.name for f in vi_assign["prefetched_snapshot"].remote_files] == [
        "Bai_lam.pdf"
    ]

    # 2. Direct parse_activity_detail_html (EN + VI)
    en_detail = parse_activity_detail_html(en_html, en_url, "assign")
    assert "Due" not in en_detail["status_data"]
    assert "Submission status" not in en_detail["status_data"]
    assert en_detail["status_data"]["Trạng thái nộp bài"] == "Submitted for grading"
    assert "File submissions" not in en_detail["status_data"]
    assert en_detail["open_time"] == "Wednesday, 3 December 2025, 12:00 AM"

    vi_detail = parse_activity_detail_html(vi_html, vi_url, "assign")
    assert "Đến hạn" not in vi_detail["status_data"]
    assert "Trạng thái bài nộp" not in vi_detail["status_data"]
    assert vi_detail["status_data"]["Trạng thái nộp bài"] == "Không có bài nộp"
    assert "Tệp tin đã nộp" not in vi_detail["status_data"]
    assert vi_detail["open_time"] == "Thứ Tư, 3 Tháng 12 2025, 12:00 AM"

    # 3. Full DataOrchestrator._fetch_detail_via_html starting from pre-populated Tier-2 cache
    orch = DataOrchestrator()
    gate = WsCapabilityGate()
    gate.record_ws_disabled(COURSES_ORIGIN, "enablewsdescription")
    orch.client.set_ws_gate(gate)
    monkeypatch.setattr(config.settings, "UTH_USERNAME", "2251120001")
    monkeypatch.setattr(config.settings, "UTH_PASSWORD", "secret")
    monkeypatch.setattr(config.settings, "UTH_CREDENTIALS_ORIGIN", COURSES_ORIGIN)
    monkeypatch.setattr(config.settings, "MOODLE_WS_TOKEN", "")
    monkeypatch.setattr(
        orch.client,
        "open_session_url",
        lambda u: (en_url, en_html, False) if "701" in u else (vi_url, vi_html, False),
    )

    merged_en = orch.fetch_full_details(
        {
            "id": "701",
            "cmid": 701,
            "url": en_url,
            "type": "assignment",
            "course_id": 10,
            "site_identity": "courses",
            "submission_status": "not_submitted",
            "details": {
                "status_data": {
                    "Trạng thái nộp bài": "No submissions have been made yet",
                    "Trạng thái chấm điểm": "Chưa chấm điểm",
                }
            },
        },
        force_refresh=True,
    )
    en_sdata = merged_en["details"]["status_data"]
    assert en_sdata["Trạng thái nộp bài"] == "Submitted for grading"
    assert "Submission status" not in en_sdata
    assert "Due" not in en_sdata
    assert "File submissions" not in en_sdata
    # Fresh EN "Grading status" replaces stale VI "Trạng thái chấm điểm" rather than duplicating
    assert "Trạng thái chấm điểm" not in en_sdata
    assert en_sdata.get("Grading status") == "Not graded"

    merged_vi = orch.fetch_full_details(
        {
            "id": "702",
            "cmid": 702,
            "url": vi_url,
            "type": "assignment",
            "course_id": 10,
            "site_identity": "courses",
            "submission_status": "not_submitted",
            "details": {
                "status_data": {
                    "Trạng thái nộp bài": "Chưa nộp",
                    "Grading status": "Not graded",
                }
            },
        },
        force_refresh=True,
    )
    vi_sdata = merged_vi["details"]["status_data"]
    assert vi_sdata["Trạng thái nộp bài"] == "Không có bài nộp"
    assert "Trạng thái bài nộp" not in vi_sdata
    assert "Đến hạn" not in vi_sdata
    assert "Tệp tin đã nộp" not in vi_sdata
    assert "Grading status" not in vi_sdata
    assert vi_sdata.get("Trạng thái chấm điểm") == "Chưa chấm điểm"
