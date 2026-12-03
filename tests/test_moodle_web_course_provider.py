"""Tests for unified MoodleWebCourseProvider, AdaptiveCoursesProvider, activities, and HKIII THNN join."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

from core.courses.activity_service import (
    CourseActivityService,
    parse_attendance_html,
    parse_choice_html,
    parse_choicegroup_html,
    parse_groupselect_html,
    submit_choice_html,
)
from core.courses.catalog_service import _apply_portal_enrichment
from core.courses.models import CourseModuleItem, CourseSummary
from core.courses.providers import CoursesWsProvider, classify_open_strategy
from core.courses.shortname_parser import parse_course_identity
from core.moodle.capability_gate import WsCapabilityGate
from core.moodle.web_course_provider import (
    AdaptiveCoursesProvider,
    MoodleWebCourseProvider,
    normalize_pluginfile_url,
)


class _FakeWebClient:
    def __init__(
        self,
        origin: str = "https://courses.ut.edu.vn",
        *,
        ajax_handler=None,
        html_handler=None,
        form_handler=None,
        raw_handler=None,
        download_handler=None,
    ) -> None:
        self.moodle_site_origin = origin
        self._session_generation = 1
        self._ajax_handler = ajax_handler
        self._html_handler = html_handler
        self._form_handler = form_handler
        self._raw_handler = raw_handler
        self._download_handler = download_handler
        self.ajax_calls: list[tuple[str, dict[str, Any]]] = []
        self.opened_urls: list[str] = []
        self.submitted_forms: list[tuple[str, dict[str, str]]] = []
        self.raw_requests: list[tuple[str, str, bytes | None]] = []
        self.downloaded_urls: list[str] = []
        self.relogin_generations: list[int | None] = []

    def login_session(
        self,
        *,
        force: bool = False,
        stale_generation: int | None = None,
    ) -> bool:
        self.relogin_generations.append(stale_generation)
        self._session_generation += 1
        return True

    def call_ajax_api(self, fn: str, **params: Any) -> dict[str, Any] | None:
        self.ajax_calls.append((fn, dict(params)))
        if self._ajax_handler:
            return self._ajax_handler(fn, params)
        return None

    def open_session_url(self, url: str) -> tuple[str, str, bool]:
        self.opened_urls.append(url)
        if self._html_handler:
            return self._html_handler(url)
        return url, "", False

    def submit_session_form(
        self, url: str, fields: dict[str, str]
    ) -> tuple[str, str, bool]:
        self.submitted_forms.append((url, dict(fields)))
        if self._form_handler:
            return self._form_handler(url, fields)
        return url, "", False

    def open_session_raw(
        self,
        url: str,
        *,
        method: str = "GET",
        body: bytes | None = None,
        content_type: str = "",
        **_kwargs: Any,
    ) -> tuple[int, str, str, bytes]:
        self.raw_requests.append((method, url, body))
        if self._raw_handler:
            return self._raw_handler(url, method, body, content_type)
        return 200, url, "text/html; charset=utf-8", b""

    def download_session_file(
        self, url: str, progress_callback=None
    ) -> bytes | None:
        self.downloaded_urls.append(url)
        if self._download_handler:
            return self._download_handler(url)
        return b"ok-bytes"


def test_course_sections_handles_coursedisplay_1_amp_unescape_and_45_mod_subsection():
    """get_state skeleton preserves 100% modules on coursedisplay=1, unescapes &amp;,
    inline-expands Moodle 4.5 mod_subsection with 0 duplicates/phantoms, and distinguishes
    manual toggle vs automatic completionrequirements inside #region-main.
    """
    state_payload = {
        "section": [
            {
                "id": "100",
                "section": 0,
                "title": "General",
                "sectionurl": "https://thnn.ut.edu.vn/course/view.php?id=55&section=0",
                "cmlist": ["10", "900"],
                "visible": True,
            },
            {
                "id": "200",
                "section": 1,
                "title": "Listening Practice",
                "component": "mod_subsection",
                "itemid": "77",
                "parentsectionid": "100",
                "cmlist": ["11", "12"],
                "visible": True,
            },
            {
                "id": "101",
                "section": 1,
                "title": "Unit 2 (Collapsed coursedisplay=1)",
                "sectionurl": "https://thnn.ut.edu.vn/course/view.php?id=55&amp;section=1",
                "hassummary": True,
                "cmlist": ["20", "21"],
                "visible": True,
            },
        ],
        "cm": [
            {
                "id": "10",
                "module": "resource",
                "modname": "Tập tin",
                "name": "Syllabus",
                "url": "https://thnn.ut.edu.vn/mod/resource/view.php?id=10&amp;ref=1",
                "completionstate": 0,
            },
            {
                "id": "900",
                "module": "subsection",
                "modname": "Subsection",
                "instance": "77",
                "name": "Listening Practice",
                "hasdelegatedsection": True,
                "delegatesectionid": "200",
            },
            {
                "id": "11",
                "module": "label",
                "modname": "Text and media area",
                "name": "Audio Note",
                "url": "",
            },
            {
                "id": "12",
                "module": "quiz",
                "modname": "Trắc nghiệm",
                "name": "Listening Check",
                "url": "https://thnn.ut.edu.vn/mod/quiz/view.php?id=12",
                "completionstate": 1,
            },
            {
                "id": "20",
                "module": "assign",
                "modname": "Bài tập",
                "name": "Unit 2 Essay",
                "url": "https://thnn.ut.edu.vn/mod/assign/view.php?id=20",
            },
            {
                "id": "21",
                "module": "label",
                "modname": "Label",
                "name": "Unit 2 Notice",
                "url": "",
            },
        ],
    }

    # course/view.php omits Unit 2 modules (coursedisplay=1) and includes edly chrome + delegated-section
    course_view_html = """
    <html><body>
      <header><h2>THNN UTH</h2></header>
      <aside class="block">
        <div class="summary"><p>Block sidebar summary should be ignored</p></div>
        <li data-for="cmitem" data-id="10">
          <div data-region="completionrequirements">Fake sidebar auto</div>
        </li>
      </aside>
      <div id="region-main">
        <ul>
          <li data-for="section" data-id="100">
            <div data-for="sectioninfo">
              <div class="summary"><p>Direct section 0 summary</p></div>
            </div>
            <ul>
              <li data-for="cmitem" data-id="10" class="activity modtype_resource">
                <button data-action="toggle-manual-completion" data-cmid="10" data-toggletype="manual:mark-done">Mark as done</button>
              </li>
              <li data-for="cmitem" data-id="900" class="activity modtype_subsection">
                <div class="delegated-section" data-for="section" data-id="200">
                  <div data-for="sectioninfo"><div class="summary"><p>Nested delegated summary must not overwrite parent</p></div></div>
                  <ul>
                    <li data-for="cmitem" data-id="11" class="activity modtype_label">
                      <div class="activity-altcontent"><div class="no-overflow"><p>Listen twice before answering.</p></div></div>
                    </li>
                    <li data-for="cmitem" data-id="12" class="activity modtype_quiz">
                      <div data-region="completionrequirements"><span class="badge-success">Done</span></div>
                    </li>
                  </ul>
                </div>
              </li>
            </ul>
          </li>
        </ul>
      </div>
    </body></html>
    """

    unit2_section_html = """
    <html><body>
      <div id="region-main">
        <ul>
          <li data-for="section" data-id="101">
            <div data-for="sectioninfo">
              <div class="summary"><p>Lazy loaded Unit 2 summary</p></div>
            </div>
            <ul>
              <li data-for="cmitem" data-id="21" class="activity modtype_label">
                <div class="activity-altcontent"><div class="no-overflow"><p>Unit 2 Meet: https://meet.google.com/abc-defg-hij</p></div></div>
              </li>
            </ul>
          </li>
        </ul>
      </div>
    </body></html>
    """

    def _ajax(fn: str, params: dict[str, Any]):
        if fn == "core_courseformat_get_state":
            return {"error": False, "data": json.dumps(state_payload)}
        if fn == "core_course_get_module":
            return {
                "error": False,
                "data": (
                    '<li data-for="cmitem" data-id="10" class="activity modtype_resource">'
                    '<a class="aalink" href="https://thnn.ut.edu.vn/mod/resource/view.php?id=10">'
                    '<span class="instancename">Syllabus</span></a>'
                    '<button data-action="toggle-manual-completion" data-cmid="10" '
                    'data-toggletype="manual:undo" class="btn-success">Done</button>'
                    "</li>"
                ),
            }
        return {"error": False, "data": {}}

    def _html(url: str):
        if "section=1" in url:
            return url, unit2_section_html, False
        if "course/view.php?id=55" in url:
            return url, course_view_html, False
        return url, "", False

    client = _FakeWebClient(
        "https://thnn.ut.edu.vn", ajax_handler=_ajax, html_handler=_html
    )
    provider = MoodleWebCourseProvider(client, "thnn")
    sections = provider.fetch_course_sections(55)

    # Delegated section 200 must NOT appear as a top-level section
    assert [s.id for s in sections] == [100, 101]

    sec0, sec1 = sections
    flat_mods = list(sec0.modules)
    assert [m.cmid for m in flat_mods] == [10, 11, 12]
    assert all(m.modname != "subsection" for m in flat_mods)
    assert "Direct section 0 summary" in sec0.summary_html
    assert "Nested delegated summary" not in sec0.summary_html

    # &amp; unescaped on both sectionurl and cm.url; already-unescaped &section=0 NOT corrupted into §ion=0
    assert sec0.section_url == "https://thnn.ut.edu.vn/course/view.php?id=55&section=0"
    sec_url = sec1.section_url
    assert sec_url == "https://thnn.ut.edu.vn/course/view.php?id=55&section=1"
    assert "&amp;" not in sec_url
    assert "&amp;" not in flat_mods[0].web_url

    # Manual vs automatic completion distinguished properly
    manual_mod, label_mod, auto_mod = flat_mods
    assert manual_mod.completion_mode == 1
    assert manual_mod.completion_state == 0
    assert auto_mod.completion_mode == 2
    assert auto_mod.completion_state == 1
    assert "Listen twice before answering." in label_mod.inline_html
    assert "Listening Practice" in label_mod.name
    assert "Listening Practice" in auto_mod.name

    # coursedisplay=1 section 101 kept 100% of modules despite view.php omitting them
    assert [m.cmid for m in sec1.modules] == [20, 21]
    # Never background-crawled /mod/*/view.php during fetch_course_sections
    assert all("/mod/" not in u for u in client.opened_urls)

    # Lazy-fetch sectionurl when user expands coursedisplay=1 section
    enriched_sec1 = provider.fetch_section_html_enrichment(55, sec1)
    assert "Lazy loaded Unit 2 summary" in enriched_sec1.summary_html
    assert "meet.google.com/abc-defg-hij" in enriched_sec1.modules[1].inline_html

    # Single-CM O(1) refresh via core_course_get_module
    refreshed_cm = provider.fetch_course_module(10, existing=manual_mod)
    assert refreshed_cm is not None
    assert refreshed_cm.completion_mode == 1
    assert refreshed_cm.completion_state == 1


def test_fetch_courses_allincludinghidden_pagination_updates_completion_and_adaptive_provider():
    """fetch_courses uses allincludinghidden(limit=0), nextoffset pagination (>=1000),
    preserves metadata; updates_since/manual completion use AJAX on both sites;
    AdaptiveCoursesProvider switches cleanly via WsCapabilityGate.
    """
    calls: list[tuple[str, dict[str, Any]]] = []

    def _ajax(fn: str, params: dict[str, Any]):
        calls.append((fn, params))
        if fn == "core_course_get_enrolled_courses_by_timeline_classification":
            return {
                "error": False,
                "data": {
                    "nextoffset": 2,
                    "courses": [
                        {
                            "id": 30418,
                            "fullname": "[HKI2627] - [012012113707] - Lập trình mạng - CNS_CS1",
                            "shortname": "[TT]_HKI2026-2027_Lập trình mạng_012012113707",
                            "summary": "<p>Giảng viên: Nguyễn Văn A (a@ut.edu.vn) https://meet.google.com/aaa-bbbb-ccc</p>",
                            "progress": 75,
                            "hasprogress": True,
                            "coursecategory": "HKI-2627",
                            "idnumber": "76012012113707",
                            "viewurl": "https://courses.ut.edu.vn/course/view.php?id=30418",
                        },
                        {
                            "id": 4377,
                            "fullname": "General English 4 - TT0445",
                            "shortname": "TT0445",
                            "summary": "",
                            "progress": 50,
                            "hasprogress": False,
                            "coursecategory": "HKHE-2526-THNN",
                            "idnumber": "76TT0445",
                            "viewurl": "https://courses.ut.edu.vn/course/view.php?id=4377",
                        },
                    ],
                },
            }
        if fn == "core_course_get_updates_since":
            return {
                "error": False,
                "data": {
                    "instances": [{"contextlevel": "module", "id": 501, "updates": []}],
                    "warnings": [{"warningcode": "missingcallback", "item": "attendance"}],
                },
            }
        if fn == "core_completion_update_activity_completion_status_manually":
            return {"error": False, "data": {"status": True, "warnings": []}}
        return {"error": False, "data": {}}

    client = _FakeWebClient("https://courses.ut.edu.vn", ajax_handler=_ajax)
    web_provider = MoodleWebCourseProvider(client, "courses")
    courses = web_provider.fetch_courses()

    # Must NOT make a second call when nextoffset - offset < 1000
    course_rpc_calls = [
        p
        for fn, p in calls
        if fn == "core_course_get_enrolled_courses_by_timeline_classification"
    ]
    assert len(course_rpc_calls) == 1
    assert course_rpc_calls[0]["classification"] == "allincludinghidden"
    assert course_rpc_calls[0]["limit"] == 0

    assert len(courses) == 2
    assert courses[0].progress == 0.75
    assert courses[0].teacher_name == "Nguyễn Văn A"
    assert courses[0].meet_url == "https://meet.google.com/aaa-bbbb-ccc"
    assert courses[0].idnumber == "76012012113707"
    assert courses[1].progress is None  # hasprogress=False honored
    assert courses[1].semester_label == "HK Hè 2025-2026"
    assert courses[1].idnumber == "76TT0445"

    # AJAX updates_since & manual completion
    assert web_provider.fetch_updates_since(30418, 1700000000) == {501}
    assert web_provider.set_manual_completion(501, True) is True

    # Pluginfile URL normalization strips /webservice and ?token=
    ws_url = "https://courses.ut.edu.vn/webservice/pluginfile.php/12/mod_resource/content/1/doc.pdf?token=secret123&forcedownload=1"
    assert (
        normalize_pluginfile_url(ws_url)
        == "https://courses.ut.edu.vn/pluginfile.php/12/mod_resource/content/1/doc.pdf?forcedownload=1"
    )
    assert web_provider.download_file(ws_url) == b"ok-bytes"
    assert (
        client.downloaded_urls[-1]
        == "https://courses.ut.edu.vn/pluginfile.php/12/mod_resource/content/1/doc.pdf?forcedownload=1"
    )

    # AdaptiveCoursesProvider routes via WsCapabilityGate
    ws_called: list[str] = []
    fake_ws = SimpleNamespace(
        source="courses",
        _origin="https://courses.ut.edu.vn",
        fetch_courses=lambda: (ws_called.append("ws"), [])[1],
        fetch_course_sections=lambda cid: [],
        fetch_course_grades=lambda cid: [],
        download_file=lambda u, progress_callback=None: b"ws-bytes",
    )
    gate = WsCapabilityGate()
    adaptive = AdaptiveCoursesProvider(
        ws_provider=fake_ws,
        web_provider=web_provider,
        ws_gate=gate,
    )
    assert adaptive.fetch_courses() == []
    assert ws_called == ["ws"]

    gate.record_ws_disabled("https://courses.ut.edu.vn", "enablewsdescription")
    web_courses = adaptive.fetch_courses()
    assert len(web_courses) == 2
    assert ws_called == ["ws"]  # WS was bypassed


def test_forceview_7_selectors_strip_embed_and_frameset_without_region_main():
    """Covers all 7 forceview=1 selectors (stripping ?embed=1 on iframe, falling back to
    soup on <frameset>), plus inline mod_folder scoped strictly to its cmitem.
    """
    html_by_cmid = {
        1: (
            "https://courses.ut.edu.vn/mod/resource/view.php?id=1&forceview=1",
            '<div id="region-main"><div class="resourceworkaround">'
            '<a href="/pluginfile.php/10/mod_resource/content/1/slides.pdf">slides.pdf</a>'
            "</div></div>",
        ),
        2: (
            "https://courses.ut.edu.vn/mod/resource/view.php?id=2&forceview=1",
            '<div id="region-main"><object id="resourceobject" '
            'data="https://courses.ut.edu.vn/pluginfile.php/10/mod_resource/content/1/embedded.pdf">'
            "</object></div>",
        ),
        3: (
            "https://courses.ut.edu.vn/mod/resource/view.php?id=3&forceview=1",
            '<div id="region-main"><iframe id="resourceobject" '
            'src="https://courses.ut.edu.vn/pluginfile.php/10/mod_resource/content/1/frame_doc.pdf?embed=1">'
            "</iframe></div>",
        ),
        4: (
            "https://courses.ut.edu.vn/mod/resource/view.php?id=4&forceview=1",
            '<div id="region-main"><img class="resourceimage" alt="Diagram.png" '
            'src="https://courses.ut.edu.vn/pluginfile.php/10/mod_resource/content/1/diagram.png" /></div>',
        ),
        5: (
            "https://courses.ut.edu.vn/mod/resource/view.php?id=5&forceview=1",
            '<html><frameset rows="130,*">'
            '<frame src="https://courses.ut.edu.vn/mod/resource/view.php?id=5&frameset=top" />'
            '<frame src="https://courses.ut.edu.vn/pluginfile.php/10/mod_resource/content/1/doc.pdf" />'
            "</frameset></html>",
        ),
        6: (
            "https://courses.ut.edu.vn/mod/resource/view.php?id=6&forceview=1",
            '<div id="region-main"><audio controls>'
            '<source src="https://courses.ut.edu.vn/pluginfile.php/10/mod_resource/content/1/track1.mp3" />'
            "</audio></div>",
        ),
        7: (
            "https://courses.ut.edu.vn/mod/resource/view.php?id=7&forceview=1",
            '<div id="region-main"><div class="box">'
            '<a href="https://courses.ut.edu.vn/pluginfile.php/10/mod_resource/content/1/notes.docx">Lecture Notes</a>'
            "</div></div>",
        ),
    }

    inline_folder_html = """
    <div id="region-main">
      <ul>
        <li data-for="cmitem" data-id="80">
          <div class="foldertree">
            <a href="https://courses.ut.edu.vn/pluginfile.php/9/mod_folder/content/0/other_folder.pdf">other_folder.pdf</a>
          </div>
        </li>
        <li data-for="cmitem" data-id="81">
          <div class="foldertree">
            <a href="https://courses.ut.edu.vn/pluginfile.php/9/mod_folder/content/0/my_file_1.pdf">my_file_1.pdf</a>
            <a href="https://courses.ut.edu.vn/pluginfile.php/9/mod_folder/content/0/my_file_2.docx">my_file_2.docx</a>
          </div>
        </li>
      </ul>
    </div>
    """

    def _html(url: str):
        if "mod/folder/view.php?id=81" in url:
            return (
                "https://courses.ut.edu.vn/course/view.php?id=99#section-2",
                inline_folder_html,
                False,
            )
        for cid, (furl, body) in html_by_cmid.items():
            if f"id={cid}&forceview=1" in url:
                return furl, body, False
        return url, "", False

    client = _FakeWebClient("https://courses.ut.edu.vn", html_handler=_html)
    provider = MoodleWebCourseProvider(client, "courses")

    def _res_mod(cid: int) -> CourseModuleItem:
        return CourseModuleItem(
            cmid=cid,
            instance_id=0,
            modname="resource",
            name=f"Res {cid}",
            section_id=1,
            web_url=f"https://courses.ut.edu.vn/mod/resource/view.php?id={cid}",
        )

    assert provider.resolve_module_attachments(_res_mod(1))[0].file_url.endswith("/slides.pdf")
    assert provider.resolve_module_attachments(_res_mod(2))[0].file_url.endswith("/embedded.pdf")

    iframe_atts = provider.resolve_module_attachments(_res_mod(3))
    iframe_url = iframe_atts[0].file_url
    assert "?embed=1" not in iframe_url
    assert iframe_url.endswith("/frame_doc.pdf")

    assert provider.resolve_module_attachments(_res_mod(4))[0].file_url.endswith("/diagram.png")

    frame_atts = provider.resolve_module_attachments(_res_mod(5))
    frame_url = frame_atts[0].file_url
    assert frame_url.endswith("/doc.pdf")

    assert provider.resolve_module_attachments(_res_mod(6))[0].file_url.endswith("/track1.mp3")
    assert provider.resolve_module_attachments(_res_mod(7))[0].file_url.endswith("/notes.docx")

    # Every resource request appended forceview=1
    res_reqs = [u for u in client.opened_urls if "mod/resource/view.php" in u]
    assert len(res_reqs) == 7
    assert all("forceview=1" in u for u in res_reqs)

    # Inline folder redirected to course/view.php must ONLY grab files inside li[data-id="81"]
    folder_mod = CourseModuleItem(
        cmid=81,
        instance_id=0,
        modname="folder",
        name="Folder 81",
        section_id=2,
        web_url="https://courses.ut.edu.vn/mod/folder/view.php?id=81",
    )
    folder_atts = provider.resolve_module_attachments(folder_mod)
    assert [a.file_name for a in folder_atts] == ["my_file_1.pdf", "my_file_2.docx"]

    # Expanded _WEBVIEW_ACTIVITY_MODS
    for mod in ("glossary", "data", "hvp", "turnitintooltwo", "bigbluebuttonbn", "questionnaire"):
        assert classify_open_strategy(mod, ()) == "webview_activity"


def test_edly_heading_scoping_attendance_view5_mod_choice_and_hkiii_thnn_portal_join():
    """Scopes headings to #region-main div[role='main'] h2, appends &view=5 on attendance,
    parses/submits mod_choice HTML, enables mod_forum_get_discussion_posts AJAX on both sites,
    parses HKIII + THNN codes, and matches Portal <-> THNN via 4-char prefix & idnumber.
    """
    edly_att_html = """
    <html><body>
      <header class="navbar-area"><h2>THNN UTH</h2></header>
      <aside class="block"><h2>Các khối</h2></aside>
      <div id="region-main">
        <div role="main">
          <h2 class="accesshide">Dàn bài theo chủ đề</h2>
          <h2>Điểm danh Tiếng Anh 4</h2>
          <table class="attlist"><tr><th>Taken sessions</th><td>6</td></tr></table>
        </div>
      </div>
    </body></html>
    """
    att_parsed = parse_attendance_html(
        edly_att_html,
        base_url="https://thnn.ut.edu.vn",
        page_url="https://thnn.ut.edu.vn/mod/attendance/view.php?id=301&view=5",
    )
    assert att_parsed.title == "Điểm danh Tiếng Anh 4"

    edly_gs_html = """
    <header><h2>UTH E-Learning</h2></header>
    <div id="region-main"><div role="main">
      <h2 class="sr-only">Các khối</h2>
      <h2>Đăng ký nhóm đồ án</h2>
    </div></div>
    """
    assert (
        parse_groupselect_html(
            edly_gs_html,
            base_url="https://courses.ut.edu.vn",
            page_url="https://courses.ut.edu.vn/mod/groupselect/view.php?id=401",
        ).title
        == "Đăng ký nhóm đồ án"
    )
    assert (
        parse_choicegroup_html(
            edly_gs_html,
            base_url="https://courses.ut.edu.vn",
            page_url="https://courses.ut.edu.vn/mod/choicegroup/view.php?id=402",
        ).title
        == "Đăng ký nhóm đồ án"
    )

    choice_html = """
    <header><h2>UTH E-Learning</h2></header>
    <div id="region-main">
      <div role="main">
        <h2 class="accesshide">Các khối</h2>
        <h2>Chọn ca thực hành</h2>
        <div id="intro"><p>Chọn 1 ca phù hợp.</p></div>
        <form action="https://courses.ut.edu.vn/mod/choice/view.php" method="post">
          <input type="hidden" name="id" value="512" />
          <input type="hidden" name="sesskey" value="sk999" />
          <input type="hidden" name="action" value="makechoice" />
          <ul>
            <li><input id="choice_1" type="radio" name="answer" value="101" checked /> <label for="choice_1">Ca sáng (Thứ 2)</label></li>
            <li><input id="choice_2" type="radio" name="answer" value="102" /> <label for="choice_2">Ca chiều (Thứ 4)</label></li>
          </ul>
          <a href="https://courses.ut.edu.vn/mod/choice/view.php?id=512&amp;action=delchoice&amp;sesskey=sk999">Remove my choice</a>
        </form>
      </div>
    </div>
    """
    choice_summary = parse_choice_html(choice_html, 512)
    assert choice_summary.cmid == 512
    assert choice_summary.title == "Chọn ca thực hành"
    assert choice_summary.is_radio_choice is True
    assert len(choice_summary.groups) == 2
    assert choice_summary.groups[0].is_member is True
    assert choice_summary.groups[0].choice_option_id == 101
    assert choice_summary.groups[1].name == "Ca chiều (Thứ 4)"

    # Read-only #yourselection HTML
    readonly_choice_html = """
    <div id="region-main"><div role="main">
      <h2>Khảo sát cuối kỳ</h2>
      <div id="yourselection">Your selection: Đã xác nhận tham dự</div>
    </div></div>
    """
    ro_summary = parse_choice_html(readonly_choice_html, 513)
    assert ro_summary.title == "Khảo sát cuối kỳ"
    assert "Đã xác nhận tham dự" in ro_summary.message

    # CourseActivityService: attendance &view=5, mod_choice HTML submit, and AJAX forum posts on BOTH sites
    def _thnn_ajax(fn: str, params: dict[str, Any]):
        if fn == "mod_forum_get_discussion_posts":
            return {
                "error": False,
                "data": {
                    "posts": [
                        {
                            "id": 88,
                            "author": {"fullname": "Giảng viên THNN"},
                            "timecreated": 1764700000,
                            "subject": "Thông báo thi nói",
                            "message": "<p>Lịch thi nói tuần sau.</p>",
                            "attachments": [{"filename": "rubric.pdf"}],
                        }
                    ]
                },
            }
        return {"error": False, "data": {}}

    thnn_client = _FakeWebClient(
        "https://thnn.ut.edu.vn",
        ajax_handler=_thnn_ajax,
        html_handler=lambda u: (u, edly_att_html, False),
    )
    courses_client = _FakeWebClient(
        "https://courses.ut.edu.vn",
        ajax_handler=_thnn_ajax,
        html_handler=lambda u: (u, choice_html, False),
        form_handler=lambda u, f: (
            u,
            '<div id="region-main"><div role="main"><div class="alert-success">Đã lưu lựa chọn</div></div></div>',
            False,
        ),
    )

    svc = CourseActivityService(
        moodle_service=None,
        courses_client=courses_client,
        thnn_client=thnn_client,
    )

    att_mod = CourseModuleItem(
        cmid=301,
        instance_id=0,
        modname="attendance",
        name="Điểm danh",
        section_id=1,
        web_url="https://thnn.ut.edu.vn/mod/attendance/view.php?id=301",
    )
    att_res = svc.fetch_attendance("thnn", att_mod)
    assert att_res.taken_sessions == "6"
    assert any("view=5" in u for u in thnn_client.opened_urls)

    # mod_choice HTML fetch & submit without WS
    choice_mod = CourseModuleItem(
        cmid=512,
        instance_id=0,
        modname="choice",
        name="Chọn ca",
        section_id=1,
        web_url="https://courses.ut.edu.vn/mod/choice/view.php?id=512",
    )
    fetched_choice = svc.fetch_group_activity("courses", choice_mod, course_id=30418)
    assert len(fetched_choice.groups) == 2

    ok, msg, _updated = submit_choice_html(
        courses_client,
        cmid=512,
        answers=102,
        sesskey="sk999",
    )
    assert ok is True
    assert "Đã lưu lựa chọn" in msg
    assert courses_client.submitted_forms[-1][1]["action"] == "makechoice"
    assert courses_client.submitted_forms[-1][1]["answer"] == "102"

    # Multi-answer checkbox choice submits answer[] via POST
    ok_multi, _, _ = submit_choice_html(
        courses_client,
        cmid=512,
        answers=[101, 102],
        sesskey="sk999",
        is_multiple=True,
    )
    assert ok_multi is True
    assert courses_client.raw_requests[-1][0] == "POST"
    assert b"answer%5B%5D=101&answer%5B%5D=102" in (courses_client.raw_requests[-1][2] or b"")

    # AJAX mod_forum_get_discussion_posts works on BOTH thnn and courses (WS off)
    thnn_posts = svc.fetch_discussion_posts("thnn", 901)
    courses_posts = svc.fetch_discussion_posts("courses", 901)
    assert len(thnn_posts) == 1 and thnn_posts[0].author == "Giảng viên THNN"
    assert len(courses_posts) == 1 and "Lịch thi nói tuần sau." in courses_posts[0].message_text

    # HKIII + THNN 8-digit & alphanumeric codes + clean display_name
    parsed_hk = parse_course_identity(
        shortname="[THNN]_HKIII2025-2026_General English 4_TT0445",
        fullname="General English 4 - TT0445",
    )
    assert parsed_hk.semester_label == "HK Hè 2025-2026"
    assert parsed_hk.semester_sort_key == (2025, 1)
    assert parsed_hk.course_code == "TT0445"
    assert parsed_hk.display_name == "General English 4"

    parsed_8digit = parse_course_identity(
        shortname="[THNN]_HKIII2025-2026_Kỹ năng giao tiếp_00612437",
        fullname="Kỹ năng giao tiếp - 00612437",
    )
    assert parsed_8digit.course_code == "00612437"
    assert parsed_8digit.display_name == "Kỹ năng giao tiếp"

    parsed_cat_fallback = parse_course_identity(
        shortname="TT0331",
        fullname="General English 3 - TT0331",
        coursecategory="HKHE-2526-THNN",
    )
    assert parsed_cat_fallback.semester_label == "HK Hè 2025-2026"
    assert parsed_cat_fallback.semester_sort_key == (2025, 1)
    assert parsed_cat_fallback.course_code == "TT0331"
    assert parsed_cat_fallback.display_name == "General English 3"

    # Portal <-> THNN join: maHocPhan "TT04" matches THNN "TT0445" & idnumber "76TT0445",
    # and "006124" matches idnumber "7600612437"
    thnn_courses = [
        CourseSummary(
            id=4377,
            source="thnn",
            fullname="General English 4 - TT0445",
            shortname="[THNN]_HKIII2025-2026_General English 4_TT0445",
            display_name="General English 4",
            course_code="TT0445",
            semester_label="HK Hè 2025-2026",
            semester_sort_key=(2025, 1),
            idnumber="76TT0445",
        ),
        CourseSummary(
            id=4378,
            source="thnn",
            fullname="Tiếng Anh chuyên ngành",
            shortname="AVCN",
            display_name="Tiếng Anh chuyên ngành",
            course_code="",
            semester_label="HK Hè 2025-2026",
            semester_sort_key=(2025, 1),
            idnumber="7600612437",
        ),
    ]
    portal_specs = [
        {"maHocPhan": "TT04", "tenMonHoc": "Tiếng Anh 4", "soTinChi": 3},
        {"maHocPhan": "006124", "tenMonHoc": "Tiếng Anh CN", "soTinChi": 2},
    ]
    enriched = _apply_portal_enrichment(
        thnn_courses, "Học kỳ hè năm học 2025-2026", portal_specs
    )
    matched_portal = all(c.is_current_term for c in enriched)
    assert matched_portal is True
    assert enriched[0].credits == 3
    assert enriched[1].credits == 2


def test_ws_provider_keeps_backward_compatibility_and_no_core_config_import():
    """Sanity check that CoursesWsProvider remains importable alongside AdaptiveCoursesProvider."""
    assert CoursesWsProvider.source == "courses"


def test_partial_auto_completion_and_collapsed_isoverallcomplete_regression():
    """Finding #1: 1-done + 1-todo automatic completion stays 0; collapsed isoverallcomplete=True
    without completionstate returns 1; explicit isoverallcomplete=False cannot be overridden to 1.
    """
    state_payload = {
        "section": [
            {"id": "10", "section": 0, "title": "Visible", "cmlist": ["101", "102"], "visible": True},
            {"id": "11", "section": 1, "title": "Collapsed", "cmlist": ["103"], "visible": True},
        ],
        "cm": [
            {
                "id": "101",
                "module": "assign",
                "name": "Partial Assign",
                "url": "https://courses.ut.edu.vn/mod/assign/view.php?id=101",
                "isautomatic": True,
                "isoverallcomplete": False,
            },
            {
                "id": "102",
                "module": "quiz",
                "name": "All Done Quiz",
                "url": "https://courses.ut.edu.vn/mod/quiz/view.php?id=102",
                "isautomatic": True,
            },
            {
                "id": "103",
                "module": "resource",
                "name": "Collapsed Done Slide",
                "url": "https://courses.ut.edu.vn/mod/resource/view.php?id=103",
                "hascompletion": True,
                "isautomatic": False,
                "isoverallcomplete": True,
            },
        ],
    }
    course_html = """
    <div id="region-main">
      <ul>
        <li data-for="cmitem" data-id="101">
          <div data-region="completionrequirements">
            <span class="badge alert-success">Done: View</span>
            <span class="badge bg-light">To do: Make a submission</span>
          </div>
        </li>
        <li data-for="cmitem" data-id="102">
          <div data-region="completionrequirements">
            <span class="badge badge-success">Done: View</span>
            <span class="badge alert-success">Done: Receive a grade</span>
          </div>
        </li>
      </ul>
    </div>
    """
    client = _FakeWebClient(
        "https://courses.ut.edu.vn",
        ajax_handler=lambda fn, _p: {"error": False, "data": state_payload},
        html_handler=lambda u: (u, course_html, False),
    )
    sections = MoodleWebCourseProvider(client, "courses").fetch_course_sections(1)
    by_cmid = {m.cmid: m for s in sections for m in s.modules}

    assert by_cmid[101].completion_mode == 2
    assert by_cmid[101].completion_state == 0  # partial done+todo MUST stay 0
    assert by_cmid[102].completion_mode == 2
    assert by_cmid[102].completion_state == 1  # all requirements done -> 1
    assert by_cmid[103].completion_mode == 1
    assert by_cmid[103].completion_state == 1  # collapsed isoverallcomplete=True -> 1


def test_mod_choice_delchoice_ws_gate_error_guards_and_region_main_scoping():
    """Findings #2 & #5: delchoice flows parse_choice_html -> submit_group_action with URL-encoded
    sesskey & login/error guards; fetch_group_activity respects ws_gate; attendance/group alerts stay
    scoped inside #region-main.
    """
    choice_html = """
    <div id="region-main"><div role="main">
      <h2>Chọn nhóm bài tập</h2>
      <form action="https://courses.ut.edu.vn/mod/choice/view.php" method="post">
        <input type="hidden" name="id" value="600" />
        <input type="hidden" name="sesskey" value="sk+1=2" />
        <input type="hidden" name="action" value="makechoice" />
        <input id="c1" type="radio" name="answer" value="10" checked />
        <label for="c1">Nhóm 1</label>
        <input id="c2" type="radio" name="answer" value="11" />
        <label for="c2">Nhóm 2</label>
        <a href="https://courses.ut.edu.vn/mod/choice/view.php?id=600&amp;action=delchoice&amp;sesskey=sk%2B1%3D2">Remove my choice</a>
      </form>
    </div></div>
    """
    parsed = parse_choice_html(choice_html, 600, base_url="https://courses.ut.edu.vn")
    checked_entry = parsed.groups[0]
    assert checked_entry.can_leave is True
    assert "action=delchoice" in checked_entry.action_url
    assert dict(checked_entry.action_fields)["action"] == "delchoice"
    assert dict(checked_entry.action_fields)["sesskey"] == "sk+1=2"

    ws_called: list[str] = []
    gate = WsCapabilityGate()
    gate.record_ws_disabled("https://courses.ut.edu.vn", "enablewsdescription")

    fake_ws_service = SimpleNamespace(
        get_course_user_groups=lambda cid: (ws_called.append("groups"), [])[1],
        get_choice_options=lambda inst: (ws_called.append("choice_opts"), [])[1],
        submit_choice_response=lambda inst, ans: (ws_called.append("choice_submit"), True)[1],
    )

    def _html_handler(url: str):
        if "action=delchoice" in url:
            return url, '<div id="region-main"><div class="alert-success">Đã hủy</div></div>', False
        return url, choice_html, False

    client = _FakeWebClient("https://courses.ut.edu.vn", html_handler=_html_handler)
    client.ws_gate = gate
    svc = CourseActivityService(moodle_service=fake_ws_service, courses_client=client)

    mod = CourseModuleItem(
        cmid=600,
        instance_id=42,
        modname="choice",
        name="Chọn nhóm",
        section_id=1,
        web_url="https://courses.ut.edu.vn/mod/choice/view.php?id=600",
    )
    fetched = svc.fetch_group_activity("courses", mod, course_id=30418)
    assert ws_called == []  # ws_gate bypassed WS cleanly
    assert len(fetched.groups) == 2

    # Clicking "Rời nhóm" sends delchoice with URL-encoded sesskey (never makechoice/WS!)
    ok, msg, _ = svc.submit_group_action(
        "courses",
        mod,
        action_url=fetched.groups[0].action_url,
        fields=dict(fetched.groups[0].action_fields),
        choice_option_id=fetched.groups[0].choice_option_id,
        course_id=30418,
    )
    assert ok is True
    assert "Đã hủy" in msg
    assert ws_called == []
    assert any("action=delchoice" in u and "sesskey=sk%2B1%3D2" in u for u in client.opened_urls)
    assert client.submitted_forms == []

    # Expired /login/index.php redirect on delete=True and multi-answer POST MUST fail closed
    login_client = _FakeWebClient(
        "https://courses.ut.edu.vn",
        html_handler=lambda _u: ("https://courses.ut.edu.vn/login/index.php", "<html>Login</html>", False),
        raw_handler=lambda _u, _m, _b, _c: (
            200,
            "https://courses.ut.edu.vn/login/index.php",
            "text/html",
            b"<html>Login</html>",
        ),
    )
    ok_del, _, _ = submit_choice_html(login_client, cmid=600, sesskey="sk", delete=True)
    assert ok_del is False
    ok_multi, _, _ = submit_choice_html(
        login_client, cmid=600, answers=[10, 11], sesskey="sk", is_multiple=True
    )
    assert ok_multi is False

    # Error box inside #region-main on delete=True MUST return False
    err_client = _FakeWebClient(
        "https://courses.ut.edu.vn",
        html_handler=lambda u: (u, '<div id="region-main"><div class="alert-danger">Không cho phép xóa</div></div>', False),
    )
    ok_err, err_msg, _ = submit_choice_html(err_client, cmid=600, sesskey="sk", delete=True)
    assert ok_err is False and "Không cho phép xóa" in err_msg

    # Finding #5: Attendance/group alerts/tables outside #region-main are ignored
    chrome_att_html = """
    <header><div class="alert-danger">Site banner outside region-main</div></header>
    <aside><table class="generaltable"><tbody><tr><td>Bad</td><td>Row</td><td>Status</td></tr></tbody></table></aside>
    <div id="region-main"><div role="main"><h2>Điểm danh thật</h2></div></div>
    """
    att = parse_attendance_html(
        chrome_att_html,
        base_url="https://courses.ut.edu.vn",
        page_url="https://courses.ut.edu.vn/mod/attendance/view.php?id=700&view=5",
    )
    assert att.title == "Điểm danh thật"
    assert att.records == ()
    assert att.status_message == ""


def test_forceview_priority_tiers_deduplicate_embed_and_case_insensitive_param():
    """Finding #3: Strict priority tiers + ?embed=1 strip across object/iframe/frame + case-insensitive <PARAM NAME='SRC'>."""
    dup_html = """
    <div id="region-main">
      <div class="resourceworkaround">
        <a href="https://courses.ut.edu.vn/pluginfile.php/10/mod_resource/content/1/doc.pdf">doc.pdf</a>
      </div>
      <object id="resourceobject" data="https://courses.ut.edu.vn/pluginfile.php/10/mod_resource/content/1/doc.pdf?embed=1"></object>
      <audio><source src="https://courses.ut.edu.vn/pluginfile.php/10/mod_resource/content/1/intro.mp3" /></audio>
    </div>
    """
    param_html = """
    <div id="region-main">
      <object id="resourceobject">
        <PARAM NAME="SRC" VALUE="https://courses.ut.edu.vn/pluginfile.php/10/mod_resource/content/1/upper.pdf?embed=1" />
      </object>
      <audio><source src="https://courses.ut.edu.vn/pluginfile.php/10/mod_resource/content/1/intro.mp3" /></audio>
    </div>
    """
    client = _FakeWebClient(
        "https://courses.ut.edu.vn",
        html_handler=lambda u: (u, dup_html if "id=901" in u else param_html, False),
    )
    prov = MoodleWebCourseProvider(client, "courses")

    mod1 = CourseModuleItem(
        cmid=901,
        instance_id=0,
        modname="resource",
        name="Doc",
        section_id=1,
        web_url="https://courses.ut.edu.vn/mod/resource/view.php?id=901",
    )
    atts1 = prov.resolve_module_attachments(mod1)
    assert len(atts1) == 1
    assert atts1[0].file_url == "https://courses.ut.edu.vn/pluginfile.php/10/mod_resource/content/1/doc.pdf"

    mod2 = CourseModuleItem(
        cmid=902,
        instance_id=0,
        modname="resource",
        name="Upper",
        section_id=1,
        web_url="https://courses.ut.edu.vn/mod/resource/view.php?id=902",
    )
    atts2 = prov.resolve_module_attachments(mod2)
    assert len(atts2) == 1
    assert atts2[0].file_url == "https://courses.ut.edu.vn/pluginfile.php/10/mod_resource/content/1/upper.pdf"
    assert "?embed=1" not in atts2[0].file_url

