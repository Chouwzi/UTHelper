# ADR 0008: Dual-Site Non-WS Moodle Turbo Web Engine (4.3 & 4.5 `edly`)

- **Status:** Accepted
- **Date:** 2026-12-03
- **Extends:** ADR 0001 (Refactoring Boundaries), ADR 0002 (Activity Notification Pipeline), ADR 0006 (Rust Core & Native Portability)

## Context

Both University of Transport Ho Chi Minh City Moodle portals — `courses.ut.edu.vn` (Moodle 4.3, default locale `vi`, `edly` theme) and `thnn.ut.edu.vn` (Moodle 4.5, default locale `en`, `edly` theme) — disabled Moodle Web Services (`$CFG->enablewebservices = 0`) and return HTTP `403` on `/webservice/rest/server.php`, while keeping authenticated web sessions (`/login/index.php`, `/lib/ajax/service.php`, `/repository/repository_ajax.php`, `/repository/draftfiles_ajax.php`, `/mod/*`, `/grade/report/*`, `/pluginfile.php`) and zero-auth public config (`/lib/ajax/service-nologin.php`) active behind Cloudflare.

Prior to this decision:

- `courses.ut.edu.vn` depended heavily on REST Web Services (`MOODLE_WS_TOKEN`) for login, calendar/activity sync, course catalog, file submissions, and quiz metadata, while `thnn.ut.edu.vn` ran a separate HTML/ICS fallback.
- Standard `urllib` opened a fresh TCP/TLS handshake per request, creating high sync latency and Cloudflare overhead.
- Native submission uploads were disabled on THNN and relied on WS draft endpoints on Courses.
- Moodle 4.3 vs 4.5 DOM divergences (`mod_subsection` delegated sections, `mod_quiz/list_of_attempts` cards vs `table.quizattemptsummary`, `coursedisplay=1` section pages, missing `td.submissionstatusnew`, and live PHP `TypeError` on Moodle 4.5 `/mod/quiz/index.php`) caused silent drops or parsing drift across Vietnamese and English user locales.

## Decision

### 1. Non-WS Web/AJAX Protocol Boundary & `WsCapabilityGate`

- Adopt Moodle's authenticated web session (`MoodleSession` + `sesskey`) and batched gzip JSON-RPC (`/lib/ajax/service.php`) as the unified primary transport for both `courses.ut.edu.vn` and `thnn.ut.edu.vn` whenever Web Services are unavailable.
- Introduce `WsCapabilityGate` (`src/core/moodle/capability_gate.py`) as an O(1) per-origin circuit breaker (`CLOSED` -> `OPEN_DISABLED` -> `HALF_OPEN`) with atomic non-secret JSON persistence (`ws_capabilities.json`), 6-hour TTL for definite WS disablement (`enablewsdescription`, `servicenotavailable`, `webservicedisabled`, `webservice_path_403`), 15-minute TTL for ambiguous errors, and SingleFlight zero-credential `tool_mobile_get_public_config` recovery probes over `/lib/ajax/service-nologin.php`.
- Maintain strict session-cookie-only auth for `/pluginfile.php` downloads (rewriting legacy `/webservice/pluginfile.php` URLs and stripping `token=` query parameters).
- Persist encrypted per-origin web sessions via `MoodleSessionStore` (`src/core/moodle/session_store.py`, backed by `config.update_moodle_session` over Windows DPAPI / OS keyring / AndroidKeyStore `AppSecretVault`, schema v1, `<= 2048 B` UTF-16LE cap, never written to plaintext `settings.json`) with SingleFlight HTML login (`stale_generation` deduplication) and quiz-player session leases (`acquire_quiz_session_lease` / `release_quiz_session_lease`) so background syncs never invalidate active quiz sessions.

### 2. Stdlib `KeepAliveHTTPSHandler` (Zero New HTTP Dependencies)

- Retain Python's stdlib `urllib` + `http.client` stack per repository constraints (no `httpx`/`requests`/`curl_cffi` swap) and implement `KeepAliveHTTPSHandler` (`src/core/moodle/keepalive_handler.py`) for HTTP/1.1 TLS connection reuse behind Cloudflare.
- Preserve Cloudflare TLS fingerprint compatibility via stdlib `_create_https_context(11)`, which preserves `post_handshake_auth=True` and explicit ALPN `['http/1.1']` (with Python 3.11+ fallback), TLS 1.2/1.3, and full Chrome `User-Agent`.
- Enforce a 7-condition connection poison guard before returning sockets to the per-origin LIFO pool (`status < 400`, full body/chunked EOF drained including gzip trailer, `not will_close`, HTTP/1.1, `pool_epoch` match, `selectors.DefaultSelector` readability check with zero stale buffered bytes, `settimeout` update on borrow).
- Restrict automatic stale-socket retry strictly to idempotent GET/HEAD and 100% allow-listed read-only AJAX batches (`IDEMPOTENT_READ_AJAX_METHODS`); mutation POSTs and timeouts never auto-retry.

### 3. Pure Dependency-Injected `src/core/moodle/` Package (ADR 0006 Rust Portability)

- Isolate all new Moodle web protocol engines inside `src/core/moodle/` (`ports.py`, `capability_gate.py`, `keepalive_handler.py`, `session_store.py`, `web_sync_adapter.py`, `web_course_provider.py`, `submission_web_gateway.py`, `quiz_overview_parser.py`).
- Enforce AST import boundaries in `tests/test_architecture_boundaries.py`: modules in `src/core/moodle/` must never import `config`, `platform_utils`, `gui`, `analytics`, `diagnostics`, or `core.ws_functions`, depending strictly on `Protocol` ports (`MoodleTransportPort`, `SessionStorePort`, `WsCapabilityPort`, `SubmissionGatewayPort`, `ClockPort`). This preserves a clean FFI seam for future Rust/Tauri core extraction under ADR 0006.

### 4. Dual-Site Tier-1/Tier-2 Sync & Dual 4.3/4.5 `edly` + Dual-Locale Parsers

- **Unified Sync (`MoodleWebSyncAdapter`)**: Execute a single gzip Tier-1 AJAX batch (`core_session_time_remaining`, `core_course_get_enrolled_courses_by_timeline_classification(allincludinghidden, limit=0)`, `core_calendar_get_action_events_by_timesort`, and `core_calendar_get_calendar_monthly_view` across months `[-1, 0, +1..+N]`), followed by delta-pruned Tier-2 hydration (`core_course_get_updates_since` using `server_date - 60s`). Never invoke `/mod/quiz/index.php` on Moodle 4.5 (`thnn.ut.edu.vn`) due to server-side PHP `TypeError` on graded quizzes; hydrate 4.5 quizzes via `/mod/quiz/view.php?id=<cmid>`.
- **Unified Courses (`MoodleWebCourseProvider`)**: Build authoritative course trees from `core_courseformat_get_state`, recursively flattening Moodle 4.5 `mod_subsection` delegated sections without dropping nested modules or leaking them as top-level sections, enriching inline `mod_label` / section summaries / manual & automatic completion from `/course/view.php` scoped strictly to `#region-main`, handling `coursedisplay=1` section pages, and resolving resources with `&forceview=1` + iframe `embed=1` stripping.
- **Dual-Version Quiz & Gradebook Parsers (`quiz_overview_parser.py`, `course_grade_scraper.py`, `grade_monitor.py`)**: Parse both Moodle 4.5 `mod_quiz/list_of_attempts` (`div.card` + `table.quizreviewsummary`, re-ordered ascending) and Moodle 4.3 `table.quizattemptsummary` (supporting Vietnamese `"Làm lại"` / `"Đã xong"` and POST `<form action*="review.php">`). Scope gradebook parsing to `#region-main`, prefer `div.courseitem` / `th.baggb` over legacy `tr` heuristics when `row_<id>` exists, parse `/grade/report/overview/index.php` (`table#overview-grade`, skipping `tr.emptyrow`), migrate `GradeMonitor` to site-scoped dual-origin keys (`courses` + `thnn`), and redact Portal JWT tokens from any debug logs.

### 5. Zero-Data-Loss `WebSubmissionGateway` & Streaming Multipart Uploads

- Implement `WebSubmissionGateway` (`src/core/moodle/submission_web_gateway.py`) and wire dual-site `SubmissionWorkflow` for both `courses` and `thnn` with non-negotiable data-safety invariants:
  - Always scrape authoritative `editsubmission` context (`draft_itemid`, `sesskey`, `lastmodified`, `ctx_id`, `client_id`, `maxbytes`, `maxfiles`, `areamaxbytes`, `accepted_types`, `M.form_filemanager.init` JSON) before mutating.
  - Detect unsubmitted state even when `td.submissionstatusnew` is absent (matching Moodle `mod/assign/renderer.php`), exclude `.previousattempts` tables, preserve hidden `onlinetext` editor fields, and enforce explicit two-phase submission statement consent.
  - Stream uploads in `O(64 KiB)` chunks via FD-pinned `_MultipartStreamReader` (verifying `O_NOFOLLOW`/`lstat` + `S_ISREG` + exact `Content-Length`, aborting on mid-stream truncation/growth or `cancel_event`, emitting throttled EWMA progress).
  - Submit forms via `post_session_form_no_redirect` to distinguish Moodle HTTP `303`/`302` success from HTTP `200` validation failure / stale `lastmodified`, then verify exact-set convergence on a fresh server snapshot.

### 6. Mobile Stage A, ActivityStateBus, Complete Wipe & DemoSandbox Parity

- **Mobile Background Sync (Stage A)**: Preserve offline scheduled alarms under `foreground_snapshot` mode whenever Web Services are unavailable, fail-fast on HTTP `403` WS paths in `MoodleWsClient.kt` while retaining `429`/`408` as retryable, and avoid shipping a second native web-session login/cookie stack on mobile until evaluated separately.
- **UI Freshness & Complete Account Wipe**: Introduce `ActivityStateBus` (`src/gui/controllers/state_sync_bus.py`) for instant cross-tab state propagation across Home/Calendar/Courses/Detail, offload heavy I/O from the Flet UI thread, surface clear `late_allowed` copy, and guarantee complete cross-site session/cache/storage wipe (`config.clear_persisted_secrets`, `config.update_moodle_session`, `MoodleSessionStore`, `KeepAliveHTTPSHandler.reset_pool`, `WsCapabilityGate`, `WebView`/quiz storage) on logout and account switch.
- **DemoSandbox Parity (`uthelper_demo`)**: Extend offline `src/core/demo/moodle_router.py` and `src/core/demo/moodle_html.py` so both `courses.ut.edu.vn` (4.3) and `thnn.ut.edu.vn` (4.5) serve all 8 AJAX RPCs (`limit=0` unlimited slicing), realistic 4.3/4.5 HTML (including 4.5 newest-first quiz cards, `div.courseitem` grades, `table#overview-grade`, and no `td.submissionstatusnew` on unsubmitted assignments), while failing closed (`DEMO_READ_ONLY` / `demo_read_only`) on every write path with zero outbound sockets.

## Consequences

### Positive

- Full feature parity (sync, courses, attachments, gradebook, quiz review/entry, and native file submission) on both `courses.ut.edu.vn` and `thnn.ut.edu.vn` with `$CFG->enablewebservices = 0` and zero `MOODLE_WS_TOKEN`.
- Significant latency reduction via single-batch gzip AJAX and HTTP/1.1 TLS keep-alive socket reuse without leaving stdlib `urllib` or degrading Cloudflare compatibility.
- Resilient against Moodle 4.3 vs 4.5 DOM differences, `edly` theme wrappers, `mod_subsection` delegated sections, and Vietnamese/English locale switching.
- Strict ADR 0006 portability boundary inside `src/core/moodle/` verified automatically by AST architecture tests.

### Trade-offs & Mitigations

- HTML/AJAX contracts depend on Moodle 4.3/4.5 markup conventions; mitigated by `#region-main` scoping, structural CSS/attribute selectors over text matching, dual-locale normalization, and comprehensive unit/integration test suites covering both versions and locales.
- Mobile background polling does not perform headless HTML form login in Stage A; mitigated by preserving cached/foreground-imported deadlines and local offline notifications cleanly until a dedicated Stage B decision is warranted.

## References

- Design specification (archived): [2026-12-03-dual-site-turbo-web-engine-design.md](../archive/designs/2026-12-03-dual-site-turbo-web-engine-design.md)
- Implementation plan (archived): [2026-12-03-dual-site-turbo-web-engine.md](../archive/implementation-plans/2026-12-03-dual-site-turbo-web-engine.md)
- Core package: `src/core/moodle/`
- Architecture boundary enforcement: `tests/test_architecture_boundaries.py`
- Refactoring history: [refactoring-log.md](../architecture/refactoring-log.md)
