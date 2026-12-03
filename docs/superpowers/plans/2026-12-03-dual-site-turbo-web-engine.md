# Dual-Site Non-WS Turbo Web Engine + Mobile Stage A Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Restore and accelerate UTHelper across both `courses.ut.edu.vn` (Moodle 4.3 `edly`) and `thnn.ut.edu.vn` (Moodle 4.5 `edly`) under `$CFG->enablewebservices = 0` via a Pure DI non-WS Web/AJAX engine with stdlib Keep-Alive, encrypted 2-site session persistence, native streaming assignment submission, unified dual 4.3/4.5 quiz taking/review, 0ms UI offloads, `DemoSandbox` parity, and Mobile Stage A.

**Architecture:** Introduce a zero-`config`/zero-`platform_utils`/zero-`gui` Pure DI package `src/core/moodle/` whose ports mirror ADR 0006 Rust traits 1:1 (`MoodleTransportPort`, `SessionStorePort`, `WsCapabilityPort`, `SubmissionGatewayPort`, `ClockPort`). `MoodleClient` adopts a per-instance stdlib `KeepAliveHTTPSHandler` (preserving ALPN `http/1.1` + PHA), SingleFlight `login_session(stale_generation=...)`, and `QuizSessionLease`/`InteractiveWebSessionLease`, while `MoodleWebSyncAdapter`, `MoodleWebCourseProvider`, `WebSubmissionGateway`, and `parse_quiz_overview_html` unify both Moodle 4.3 and 4.5 behind `MoodleService` and `ActivityStateBus`.

**Architecture Diagram:**

```mermaid
graph TD
    subgraph "GUI & Composition Root"
        UI["Flet Views: Dashboard / Calendar / Courses / DetailView / QuizPlayerView"]
        BUS["ActivityStateBus (state_sync_bus.py)"]
        CTRL["AppController & CoursesCoordinator"]
    end

    subgraph "Pure DI Core: src/core/moodle/ (0 config / 0 platform_utils / 0 gui)"
        PORTS["ports.py (ADR 0006 1:1 Protocols)"]
        GATE["WsCapabilityGate (service-nologin.php)"]
        KA["KeepAliveHTTPSHandler (7-Point Gate + Idempotency)"]
        SESS["MoodleSessionStore (2-Site Envelope)"]
        SYNC["MoodleWebSyncAdapter (Tier-1 Batch + Tier-2 Delta)"]
        CPROV["MoodleWebCourseProvider (get_state + 4.3/4.5 HTML)"]
        SUBGW["WebSubmissionGateway (editsubmission + _MultipartStreamReader)"]
        QPARSE["quiz_overview_parser.py (4.3 Form/Table + 4.5 Cards)"]
    end

    subgraph "Legacy Adapters, Storage & Mobile Stage A"
        CLIENT["MoodleClient (SingleFlight + Anti-Kick Leases)"]
        MSERV["MoodleService (WS <-> Web Facade)"]
        CFG["config.py (update_moodle_session + _credential_epoch)"]
        DEMO["DemoSandbox (4.3/4.5 Offline Router)"]
        MOB["Mobile Stage A (clear_ws_credentials + AlarmManager/UNCalendar)"]
    end

    UI <--> BUS
    UI --> CTRL
    CTRL --> MSERV
    CTRL --> SYNC
    CTRL --> CPROV
    CTRL --> SUBGW
    CTRL --> MOB
    CTRL -.->|"DI callbacks"| CFG
    MSERV --> GATE
    SYNC --> CLIENT
    CPROV --> CLIENT
    SUBGW --> CLIENT
    SYNC --> QPARSE
    CPROV --> QPARSE
    CLIENT --> KA
    CLIENT --> SESS
    CLIENT --> GATE
    CLIENT -.->|"Demo Mode"| DEMO
    SESS -.->|"read_blob / update_moodle_session"| CFG
```

**Tech Stack:** Python 3.11–3.14 stdlib (`urllib.request`, `http.client`, `ssl`, `selectors`, `json`, `html`, `threading`, `queue`, `os`, `io`), `beautifulsoup4`, `flet`, `keyring`, `pytest`, `ruff`, Kotlin (`MoodleWsClient.kt` / `UthBackgroundSyncPlugin.kt`), Swift (`UthBackgroundSyncPlugin.swift`), Dart (`quiz_profile_storage.dart`).

**Spec:** [2026-12-03-dual-site-turbo-web-engine-design.md](file:///e:/Projects/UTH-Elearning-Alert/docs/superpowers/specs/2026-12-03-dual-site-turbo-web-engine-design.md)

## Global Constraints

- Zero new third-party runtime dependencies; keep HTTP on stdlib `urllib.request` / `http.client` (`KeepAliveHTTPSHandler` with `use_keep_alive=False` escape hatch).
- Pass [test_architecture_boundaries.py](file:///e:/Projects/UTH-Elearning-Alert/tests/test_architecture_boundaries.py) strictly: `src/core/` never imports `gui`, `analytics`, or `diagnostics`; `core.ws_functions` is imported ONLY by `core.moodle_service`; **zero** new `core.*` modules import `config` or `platform_utils`.
- Never persist `MOODLE_SESSION` in plaintext `settings.json` (save OR load); enforce `len(blob.encode("utf-16-le")) <= 2048` for Windows `CredWriteW` (`CRED_MAX_CREDENTIAL_BLOB_SIZE = 2560`).
- Never print, log, or persist secrets/PII (`MoodleSession`, `MOODLEID1_`, `sesskey`, WS tokens, Portal 544-char `?token=` JWT, or `core_course_get_enrolled_users_by_cmid`).
- Same-origin authenticated Moodle HTML/AJAX runs at `max_workers=1` on warm Keep-Alive (`$CFG->enable_read_only_sessions` OFF); cross-origin (`courses || thnn || portal`) runs 3-way parallel; `/pluginfile.php` and `repository_ajax.php` uploads run `max_workers=2-3`.
- Never background-crawl `/mod/*/view.php` (including `resource`/`url`/`assign`/`quiz`) when WS is disabled; `view.php` is strictly on-demand (Builder Check #1).
- Never commit directly to `main` or `develop`; work on `fix/moodle-web-session-turbo` (branched off `develop` `b79d527`), and keep untracked `.stitch/`, `UTHelper_DIFFERENTIAL_REVIEW_*.md`, and `reports/` unstaged.

## Review Focus

1. **Mixed `forcelang="en"` + `lang="vi"` and `<form method="post" action=".../mod/quiz/review.php">` on live `courses` 4.3:** `parse_quiz_overview_html` MUST extract `(attempt, cmid)` from both `<a>` and `<form>` across mixed-locale pages (`Làm lại`, `Đã xong`, `Không được phép`) and sort 4.5 reversed cards ascending -> pinned in **Task 8**.
2. **Unstarted Moodle 4.3 timed assignment (`has_timelimit_gate=True`) vs already-started (`has_timelimit_gate=False`):** Opening or attempting native mutation on an unstarted timed assignment MUST fail closed (`UNSUPPORTED_OPERATION`) with **0** `GET editsubmission` requests so Moodle 4.3 never stamps `timestarted`, while an already-started timed assignment allows native mutation -> pinned in **Task 6**.
3. **Two-phase `STATEMENT_NOT_ACCEPTED` (`partial=True`) when `submissiondrafts=1`:** After draft save succeeds and `GET action=submit` requires pledge consent, the UI MUST clear `_selected_files` and submit `FinalizeSubmissionIntent(accept_statement=True)` (never re-dispatching `FileMutationIntent` which would trigger `STALE_SNAPSHOT`/`DUPLICATE_FILENAME`) -> pinned in **Task 7**.
4. **Mid-I/O credential mutation racing `config.update_moodle_session()`:** If the user changes password or logs out while `backend.write_all()` is in flight, `_credential_epoch` mismatch MUST roll back **all `_SECRET_FIELDS`** before releasing `_settings_io_lock` so an old `UTH_PASSWORD` cannot overwrite `AppSecretVault` -> pinned in **Task 2**.
5. **Keep-Alive socket timeout staleness, chunked+gzip trailing EOF, and non-idempotent `TimeoutError`:** Borrowing a `2.5s` probe socket for a `60s` upload MUST call `conn.sock.settimeout(60)`, chunked+gzip responses MUST drain `response.read(1) == b""` before returning to pool, and `TimeoutError` or mutation `POST` MUST NEVER auto-retry -> pinned in **Task 1**.

---

## Slice 1: Core Recovery, Speed & Mobile Stage A (Tasks 1–4)

### Task 1: Pure DI `src/core/moodle/` Foundation (`ports`, `capability_gate`, `keepalive_handler`) & `maintenance.py` Root Probe

**Files:**
- Create: [src/core/moodle/__init__.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/moodle/__init__.py)
- Create: [src/core/moodle/ports.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/moodle/ports.py)
- Create: [src/core/moodle/capability_gate.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/moodle/capability_gate.py)
- Create: [src/core/moodle/keepalive_handler.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/moodle/keepalive_handler.py)
- Modify: [src/core/maintenance.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/maintenance.py#L46-L55)
- Modify: [src/core/client.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/client.py#L382-L445) and [src/core/client.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/client.py#L752-L766)
- Test: [tests/test_moodle_keepalive_and_gate.py](file:///e:/Projects/UTH-Elearning-Alert/tests/test_moodle_keepalive_and_gate.py), [tests/test_uth_maintenance.py](file:///e:/Projects/UTH-Elearning-Alert/tests/test_uth_maintenance.py)

**Interfaces:**
- Consumes: `core.maintenance.detect_uth_maintenance`, `core.client._urlopen` (non-recursive root probe), Python stdlib `urllib.request.HTTPSHandler`, `selectors.DefaultSelector`.
- Produces:
  - `core.moodle.ports`: `MoodleTransportPort`, `SessionStorePort`, `WsCapabilityPort`, `SubmissionGatewayPort`, `ClockPort`, `PersistedSiteSession`, `FormSubmitOutcome`, `UploadProgressEvent`.
  - `core.moodle.capability_gate`: `WsCapabilityGate(state_path: Path | None, clock: ClockPort | None = None)` with `is_ws_available(origin: str) -> bool`, `record_ws_disabled(origin: str, reason: str, ttl_seconds: float = 21600.0) -> None`, `record_ws_enabled(origin: str) -> None`, `probe_public_config(origin: str, post_nologin: Callable[[str, list[dict]], list[dict] | None]) -> PublicSiteConfig | None`.
  - `core.moodle.keepalive_handler`: `IDEMPOTENT_READ_AJAX_METHODS: frozenset[str]`, `KeepAliveHTTPSHandler(urllib.request.HTTPSHandler)` with `reset_pool() -> None`, `close() -> None`, `pool_epoch: int`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_moodle_keepalive_and_gate.py` and `tests/test_uth_maintenance.py`:
```python
def test_borrow_updates_underlying_ssl_socket_timeout():
    # Borrow warm conn created with timeout=2.5 for a 60.0s request -> conn.sock.settimeout(60.0) called
    assert sock.timeouts == [2.5, 60.0]

def test_chunked_gzip_drains_eof_before_pool_return():
    # _read_html_response_bytes consumes trailing 0\r\n\r\n via response.read(1) == b"" so r.isclosed() is True
    assert wrapper._can_reuse(conn) is True

def test_can_reuse_rejects_http_400_and_epoch_mismatch_and_uses_default_selector(monkeypatch):
    # HTTP >=400 closes socket; reset_pool() increments pool_epoch preventing reuse; uses selectors.DefaultSelector
    assert closed_on_400 is True and pooled_after_reset == 0

def test_timeout_error_and_mutation_post_never_retry():
    # TimeoutError on warm GET -> 0 retries; ConnectionResetError on non-allowlisted POST -> 0 retries
    # ConnectionResetError on warm GET or IDEMPOTENT_READ_AJAX_METHODS batch -> exactly 1 retry on cold socket
    assert timeout_attempts == 1 and mutation_attempts == 1 and idempotent_ajax_attempts == 2

def test_ws_capability_gate_trips_and_probes_tool_mobile_get_public_config(tmp_path):
    # thnn defaults OPEN_DISABLED; courses trips 6h on enablewsdescription; HALF_OPEN calls service-nologin.php
    assert gate.is_ws_available("https://thnn.ut.edu.vn") is False
    assert gate.is_ws_available("https://courses.ut.edu.vn") is False

def test_maintenance_passive_jsd_detected_but_subpath_403_verified_against_login_root(monkeypatch):
    # 01h00-04h00 HTML + passive cdn-cgi/challenge-platform/scripts/jsd/main.js -> detected
    # Active _cf_chl_opt or cdn-cgi/challenge-platform/h/ -> None
    # Subpath /webservice/rest/server.php 403 when GET /login/index.php returns 200 -> NOT maintenance (cached 30s)
    assert notice_real is not None and notice_active_cf is None and subpath_notice is None
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_moodle_keepalive_and_gate.py tests/test_uth_maintenance.py -q`
Expected: FAIL (`ModuleNotFoundError: No module named 'core.moodle'` and maintenance assertions failing).

- [ ] **Step 3: Implement `ports.py`, `capability_gate.py`, `keepalive_handler.py`, and `maintenance.py` root probe**

1. Create `src/core/moodle/ports.py` with the 5 `Protocol` classes + immutable DTOs (`PersistedSiteSession`, `FormSubmitOutcome`, `UploadProgressEvent`) — strictly stdlib imports only.
2. Create `src/core/moodle/capability_gate.py`:
   - States `CLOSED` / `OPEN_DISABLED` / `HALF_OPEN` per normalized origin (`thnn.ut.edu.vn` defaults `OPEN_DISABLED`).
   - TTL `21600s` (6h) on `enablewsdescription`/`servicenotavailable`/`webservicedisabled`/path-scoped `/webservice/*` 403; `900s` (15m) on ambiguous 403; persisted atomically to `state_path` (`ws_capabilities.json`).
   - SingleFlight `HALF_OPEN` probe calling `tool_mobile_get_public_config` via `POST {origin}/lib/ajax/service-nologin.php` returning `enablewebservices` + `maintenanceenabled`.
3. Create `src/core/moodle/keepalive_handler.py`:
   - Subclass `urllib.request.HTTPSHandler` calling `super().__init__(context=None)` (caches 1 `_create_https_context(11)` with ALPN `['http/1.1']` + PHA; delegates proxy/tunnel requests to `super().https_open(req)`).
   - Pool `queue.LifoQueue(maxsize=4)` per `(host, port)`, `HTTPSConnection(..., blocksize=65536)`, `idle_ttl=25.0s`, idle check via `selectors.DefaultSelector()` + `sock.pending() == 0`, borrow timeout update `conn.timeout = timeout; conn.sock.settimeout(timeout)`.
   - Enforce all 7 `_can_reuse()` conditions (`conn.sock`, `status < 400`, `not will_close and version == 11`, `isclosed()` + framing EOF, 0 exceptions/cancel, `_epoch == handler._pool_epoch`, `__del__` closes unconditionally) and exact `IDEMPOTENT_READ_AJAX_METHODS` allowlist from Spec §5.1C (never retrying `TimeoutError`, `io.IOBase` streams, or mutations).
4. Update `src/core/maintenance.py:46-52`:
   ```diff
   -    "cdn-cgi/challenge-platform",
   +    "cdn-cgi/challenge-platform/h/",
   +    "orchestrate/chl_page",
   ```
5. Update `src/core/client.py:435-436` (`_read_html_response_bytes`) to drain `response.read(1)` after `decompressor.eof`, and `client.py:752-766` (`_inspect_http_error_for_maintenance`) with non-recursive `_confirm_site_wide_maintenance()` (`GET {origin}/login/index.php` via `_urlopen`, `timeout=5s`, `64 KB` cap, `threading.local()._in_maint_probe`, SingleFlight TTL 30s up / 15s maintenance; `/webservice/*` 403 never promotes directly).

- [ ] **Step 4: Run tests and boundary check to verify pass**

Run: `python -m pytest tests/test_moodle_keepalive_and_gate.py tests/test_uth_maintenance.py tests/test_architecture_boundaries.py -q`
Expected: PASS (0 boundary violations).

- [ ] **Step 5: Commit**

```bash
git add src/core/moodle/__init__.py src/core/moodle/ports.py src/core/moodle/capability_gate.py src/core/moodle/keepalive_handler.py src/core/maintenance.py src/core/client.py tests/test_moodle_keepalive_and_gate.py tests/test_uth_maintenance.py
git commit -m "feat(moodle): add pure DI ports, WsCapabilityGate, KeepAliveHTTPSHandler, and root maintenance probe"
```

---

### Task 2: Encrypted 2-Site Session Store (`session_store.py`, `config.update_moodle_session`) & Hardened `MoodleClient` Auth/Leases/Batch

**Files:**
- Create: [src/core/moodle/session_store.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/moodle/session_store.py)
- Modify: [src/config.py](file:///e:/Projects/UTH-Elearning-Alert/src/config.py#L116-L120), [src/config.py](file:///e:/Projects/UTH-Elearning-Alert/src/config.py#L275-L290), [src/config.py](file:///e:/Projects/UTH-Elearning-Alert/src/config.py#L589-L765)
- Modify: [src/core/client.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/client.py#L913-L990), [src/core/client.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/client.py#L1723-L2160), [src/core/client.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/client.py#L2604-L2675), [src/core/client.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/client.py#L3167-L3295)
- Modify: [src/gui/components/login_dialog.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/components/login_dialog.py#L136-L200)
- Modify: [src/gui/components/settings_view.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/components/settings_view.py#L1744-L1865) and [src/gui/components/settings_view.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/components/settings_view.py#L2110-L2145)
- Test: [tests/test_moodle_session_and_auth.py](file:///e:/Projects/UTH-Elearning-Alert/tests/test_moodle_session_and_auth.py)

**Interfaces:**
- Consumes: `KeepAliveHTTPSHandler`, `WsCapabilityGate`, `SessionStorePort`, `PersistedSiteSession`, `IDEMPOTENT_READ_AJAX_METHODS` from Task 1.
- Produces:
  - `config.update_moodle_session(mutator: Callable[[str], str], *, expected_username: str) -> bool` + `_NEVER_PLAINTEXT_SECRET_ATTRS = frozenset({"MOODLE_SESSION"})` + monotonic `_credential_epoch`.
  - `core.moodle.session_store.MoodleSessionStore(read_blob, update_blob)` implementing `SessionStorePort` (2-site JSON envelope with `n`, `v`, `mid` [`MOODLEID1_`], `k`, `u`, `t`, `sec`, `ho`, `ss`, enforcing `<= 2048` B UTF-16LE).
  - `MoodleClient.can_access_web_session() -> bool`, `MoodleClient.login_session(..., stale_generation: int | None = None) -> bool`, `MoodleClient.call_ajax_batch(calls: Sequence[tuple[str, dict[str, Any]]], *, timeout: float = 20.0, allow_retry_on_session_expiry: bool = True) -> list[dict[str, Any]]`, `MoodleClient.acquire_interactive_web_lease() -> AbstractContextManager[None]`, `MoodleClient.on_session_refreshed(callback)`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_moodle_session_and_auth.py`:
```python
def test_update_moodle_session_rolls_back_all_secrets_on_credential_epoch_change(monkeypatch):
    # Simulate password change / logout mid backend.write_all() -> rolls back ALL _SECRET_FIELDS before releasing _settings_io_lock
    assert ok is False and vault_state["uth_password"] == "new-pw"

def test_session_store_enforces_2048b_utf16le_and_never_writes_or_loads_plaintext_json(tmp_path):
    # 2-site envelope with MOODLEID1_ fits <= 800 B UTF-16LE; >2048 B refused; save_settings/load_settings ignore MOODLE_SESSION in JSON
    assert store.save_site_session(...) is True and "MOODLE_SESSION" not in settings_json_text

def test_client_login_falls_through_to_html_session_stamps_origin_and_isolates_persist_false():
    # enablewsdescription trips WsCapabilityGate -> login_session() stamps UTH_CREDENTIALS_ORIGIN, extracts data-user-id="42"
    # persist=False uses ephemeral CookieJar + throwaway KeepAliveHTTPSHandler closed in finally: and respects QuizSessionLease
    assert ok is True and settings.UTH_CREDENTIALS_ORIGIN == "https://courses.ut.edu.vn" and client.userid == 42

def test_singleflight_login_session_coalesces_four_concurrent_expired_workers():
    # 4 threads hit expiry at gen=1 and call login_session(stale_generation=1) -> exactly 1 POST /login/index.php
    assert login_post_count == 1

def test_call_ajax_batch_sends_gzip_replays_mid_batch_truncation_and_handles_sessionipnomatch2():
    # 5-call batch truncated at index 2 (error=True) -> isolates index 2, replays indices 3..4; sessionipnomatch2 relogins once
    assert len(results) == 5 and sent_headers["Accept-Encoding"] == "gzip"

def test_remove_submission_reuses_warm_session_and_logs_strip_sesskey_and_token():
    # No isolated_jar second login (0 extra POST /login/index.php); exception logs scrub sesskey= and token=
    assert login_post_count == 0 and "secret_sk" not in log_output
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_moodle_session_and_auth.py -q`
Expected: FAIL (`ImportError` / missing methods).

- [ ] **Step 3: Implement `session_store.py`, `config.update_moodle_session`, `MoodleClient` auth/batch/leases, and Login/Settings dialogs**

1. In `src/config.py`:
   - Add `_NEVER_PLAINTEXT_SECRET_ATTRS = frozenset({"MOODLE_SESSION"})` (skip in `save_settings()` JSON fallback AND reject loading from plaintext JSON in `load_settings()`).
   - Add monotonic `_credential_epoch` incremented on credential changes in `save_settings()` and in `clear_persisted_secrets()`.
   - Implement `update_moodle_session(mutator, *, expected_username)` following exact lock order `_settings_io_lock -> _settings_save_lock` (Spec §5.1B) with full `_SECRET_FIELDS` rollback on `_credential_epoch` mismatch.
2. Create `src/core/moodle/session_store.py` (`MoodleSessionStore`) encoding compact 2-site JSON (`{"v":1,"o":"...","s":{"courses":{...},"thnn":{...}}}` including `"mid"` for `MOODLEID1_` and `"ss"` for `SameSite`), enforcing `len(blob.encode("utf-16-le")) <= 2048`.
3. In `src/core/client.py`:
   - Mount per-instance `KeepAliveHTTPSHandler` (with `use_keep_alive=True` option) on `_ensure_html_opener()`; call `ka_handler.reset_pool()` on `clear_session()`, account change, and `close()`.
   - Add `can_access_web_session() -> bool` (True in Demo Mode with valid demo creds, else `can_authenticate_html_session() or _stored_credentials_match_site()`), keeping `can_authenticate_html_session() == False` in Demo Mode.
   - Upgrade `login(username, password, force=False, persist=True)`: Demo flow unchanged; consult `WsCapabilityGate`; on `enablewsdescription`/403 trip gate and fall through to `login_session()`; on `persist=True` stamp `UTH_CREDENTIALS_ORIGIN = self.moodle_site_origin`, clear stale `MOODLE_WS_TOKEN*`, extract `userid` via `data-user-?id="(\d+)"` / `M.cfg.userId` (fallback `core_session_time_remaining`), persist via `SessionStorePort`; on `persist=False` isolate ephemeral `CookieJar` + throwaway `KeepAliveHTTPSHandler` closed in `finally:` and abort with `quiz_session_active` if leased.
   - Add SingleFlight `stale_generation: int | None = None` coalescing inside `login_session()`, update all `force=True` callers (`client.py:1221,1445,1679,2152,3094`), treat `sessionipnomatch2` as session-expired, omit `?nosessionupdate=1` on regular AJAX, and guard `_sesskey` clearing at `client.py:2064,2148` under `_is_quiz_session_leased`.
   - Add `InteractiveWebSessionLease` refcount + `session_refreshed` hook; remove `isolated_jar` second login in `remove_assignment_submission()` (`client.py:3206`); scrub `sesskey=`/`token=` from logs (`client.py:1943,2085,2090`).
   - Add `"Accept-Encoding": "gzip"` to `call_ajax_api()` (`:2009-2014`) and implement `call_ajax_batch()` (0-based `index: 0..N-1`, Demo Mode intercept, `_idempotent_keepalive_retry` only when 100% methods are in `IDEMPOTENT_READ_AJAX_METHODS`, mid-batch truncation isolation + replay for indices `len(resp)..N-1`).
4. Update `src/gui/components/login_dialog.py:190-198` (distinct messages for `maintenance`, `quiz_session_active`, `network_error`, `invalid_credentials`) and `src/gui/components/settings_view.py:1788,1841-1845,2127` (`has_persisted_auth` checks session auth / `UTH_CREDENTIALS_ORIGIN`, not `MOODLE_WS_TOKEN`).

- [ ] **Step 4: Run tests to verify pass**

Run: `python -m pytest tests/test_moodle_session_and_auth.py tests/test_architecture_boundaries.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/core/moodle/session_store.py src/config.py src/core/client.py src/gui/components/login_dialog.py src/gui/components/settings_view.py tests/test_moodle_session_and_auth.py
git commit -m "feat(auth): add encrypted 2-site session store, SingleFlight HTML login, leases, and gzip AJAX batching"
```

---

### Task 3: Unified Tier-1/Tier-2 Sync (`web_sync_adapter.py`), `/pluginfile.php` & Secondary Bugs (`windows.py:596`, THNN UA)

**Files:**
- Create: [src/core/moodle/web_sync_adapter.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/moodle/web_sync_adapter.py)
- Modify: [src/core/data_orchestrator.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/data_orchestrator.py#L487-L925) and [src/core/data_orchestrator.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/data_orchestrator.py#L1304-L1638)
- Modify: [src/core/sync_coordinator.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/sync_coordinator.py)
- Modify: [src/core/moodle_service.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/moodle_service.py)
- Modify: [src/core/activity_status.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/activity_status.py#L23-L80)
- Modify: [src/core/notification_types.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/notification_types.py#L39-L55)
- Modify: [src/gui/controllers/refresh_coordinator.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/controllers/refresh_coordinator.py#L64-L105)
- Modify: [src/core/client.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/client.py#L975-L990) and [src/core/client.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/client.py#L3011-L3165)
- Modify: [src/gui/core/utils.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/core/utils.py#L612-L775)
- Modify: [src/notifiers/windows.py](file:///e:/Projects/UTH-Elearning-Alert/src/notifiers/windows.py#L590-L605)
- Modify: [src/gui/app_controller.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/app_controller.py#L5937-L5963) and [src/gui/app_controller.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/app_controller.py#L6640-L6646)
- Test: [tests/test_moodle_web_sync_adapter.py](file:///e:/Projects/UTH-Elearning-Alert/tests/test_moodle_web_sync_adapter.py), [tests/test_description_image_cache.py](file:///e:/Projects/UTH-Elearning-Alert/tests/test_description_image_cache.py)

**Interfaces:**
- Consumes: `MoodleClient.call_ajax_batch`, `MoodleClient.open_session_url`, `MoodleClient.download_session_file`, `WsCapabilityGate`, `MoodleTransportPort` (Tasks 1–2).
- Produces:
  - `core.moodle.web_sync_adapter.MoodleWebSyncAdapter(transport: MoodleTransportPort, site_identity: str, is_moodle_45: bool, quiz_overview_parser: Callable[[str, str], Any] | None = None)` with `fetch_site_activities(*, include_past_due: bool, fetch_months: int, last_server_ts: int | None, force_full_tier2: bool) -> SiteSyncResult`, `normalize_pluginfile_url(url: str) -> str`.
  - `AppController.can_fetch_activity_detail() -> bool` vs `AppController.should_background_prefetch_details() -> bool` (Builder Check #1).

- [ ] **Step 1: Write the failing tests**

In `tests/test_moodle_web_sync_adapter.py`:
```python
def test_tier1_batch_starts_both_timesort_and_monthly_at_month_minus_1_and_filters_events():
    # Verifies timesortfrom == month_minus_1_start_ts, limit=0 allincludinghidden, dedup by int(event["id"]),
    # uses event["url"] (not viewurl), quiz:open mapped to open_time only, late_allowed from action.actionable=True
    assert assign_nov29["late_status"] == "late_allowed" and "quiz_open_only" not in deadline_ids

def test_tier2_updates_since_uses_server_date_minus_60s_and_skips_thnn_quiz_index():
    # filter=['configuration','completion','gradeitems'], ignores missingcallback warning;
    # on thnn (4.5) 0 calls to /mod/quiz/index.php; on courses (4.3) urljoin(final_url, "view.php?id=...") works;
    # closed month_-1 quizzes with blank grade are NOT crawled via quiz/view.php when include_past_due=False
    assert "/mod/quiz/index.php" not in thnn_urls and closed_prev_month_quiz_view_calls == 0

def test_non_ws_disables_background_detail_prefetch_and_normalizes_pluginfile_and_clamps_windows_wait():
    # should_background_prefetch_details() is False when ws_gate OPEN_DISABLED; can_fetch_activity_detail() is True;
    # /webservice/pluginfile.php/...?token=abc -> /pluginfile.php/...; text/html rejected for .pdf;
    # windows scheduler clamps timeout <= min(3600.0, threading.TIMEOUT_MAX / 2.0)
    assert ctrl.should_background_prefetch_details() is False and ctrl.can_fetch_activity_detail() is True
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_moodle_web_sync_adapter.py -q`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `web_sync_adapter.py`, wire `DataOrchestrator` + `MoodleService`, fix `/pluginfile.php` & 2 secondary bugs**

1. Create `src/core/moodle/web_sync_adapter.py`:
   - Tier-1 single gzip batch (`core_session_time_remaining`, `allincludinghidden(limit=0)` paginated via `nextoffset`, `action_events_by_timesort` from `month_minus_1_start_ts`, `calendar_monthly_view(courseid=1)` across `[month_-1 .. month_+fetch_months]`). Deduplicate by `int(event["id"])`, use `event["url"]`, drop `not modulename` and `eventtype == "gradingdue"`, map `quiz:open` as open indicator only, map `groupselect:due` & `googlemeet:googlemeet_event`. Never call `core_course_get_enrolled_users_by_cmid`.
   - Tier-2 delta pruning via `core_course_get_updates_since` (`filter=["configuration", "completion", "gradeitems"]`, `$since = server Date - 60s`, ignore `missingcallback`, force full Tier-2 every 15m / manual refresh / post-submit).
   - `GET /mod/assign/index.php?id=<cid>` (anchor cell `a[href*="mod/assign/view.php?id="]`, upgrade non-empty/non-dash grade to `graded`, fallback `assign/view.php` on `unknown`).
   - Quiz Tier-2: skip `/mod/quiz/index.php` on `thnn` (4.5 fatal `TypeError`); on `courses` (4.3) apply `urljoin(final_url, href)` and never classify empty grade cell as `not_submitted`; scope `GET /mod/quiz/view.php` fallback strictly to `[month_0 .. month_+fetch_months]`, `action_events`, or `include_past_due=True` (Builder Check #3), using injected `quiz_overview_parser` when supplied (wired to full `parse_quiz_overview_html` in Task 8) or a lightweight Slice-1 status-only detector (`table.quizattemptsummary` / `table.quizreviewsummary` finished/in-progress/grade check).
2. Wire `DataOrchestrator` (`data_orchestrator.py`) and `ActivitySyncCoordinator` (`sync_coordinator.py`): replace `_fetch_via_ws_api` WS abort & `_fetch_thnn_activities` ICS scraper with parallel `courses || thnn` `MoodleWebSyncAdapter` (deferring both sites and `ActivitySyncCoordinator.can_sync_provider` timer refreshes under `QuizSessionLease`); route `fetch_full_details` on-demand via HTML `view.php` (parsing `intro`, `dates`, `status`, and `#intro` `mod_assign/introattachment` links; Task 6 attaches `details["prefetched_snapshot"]`); add `MoodleService` dual-backend routing via `WsCapabilityGate`.
3. Update `src/core/activity_status.py:23-80` (all verified live VI+EN assign/quiz status strings from Spec §5.3C & §5.5), `src/core/notification_types.py:39-55` (add Web/AJAX source tags), and `src/gui/controllers/refresh_coordinator.py:90-100` (replace exact `"ws_api"` check with unverified action-event source frozenset).
4. Split `AppController._has_detail_prefetch_credentials` (`app_controller.py:5937-5963`) into `can_fetch_activity_detail()` vs `should_background_prefetch_details()` (`False` when Non-WS, Builder Check #1), and fix `app_controller.py:6640-6646` (check session credentials, not `MOODLE_WS_TOKEN`).
5. Normalize `/webservice/pluginfile.php/` -> `/pluginfile.php/` (strip `token=`) and add `text/html` binary guard in `client.py:3011-3165`; update `src/gui/core/utils.py:612-775` (`pre_cache_description_images`) to accept both `courses` & `thnn` via `download_session_file(..., max_bytes=8*1024*1024)`; set defense-in-depth `opener.addheaders = [("User-Agent", _DEFAULT_UA)]` in `client.py:980,1855`; clamp wait timeout at `src/notifiers/windows.py:596` to `min(wait_seconds, min(3600.0, float(threading.TIMEOUT_MAX) / 2.0))`.

- [ ] **Step 4: Run tests to verify pass**

Run: `python -m pytest tests/test_moodle_web_sync_adapter.py tests/test_description_image_cache.py tests/test_activity_status.py tests/test_architecture_boundaries.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/core/moodle/web_sync_adapter.py src/core/data_orchestrator.py src/core/sync_coordinator.py src/core/moodle_service.py src/core/activity_status.py src/core/notification_types.py src/gui/controllers/refresh_coordinator.py src/core/client.py src/gui/core/utils.py src/notifiers/windows.py src/gui/app_controller.py tests/test_moodle_web_sync_adapter.py tests/test_description_image_cache.py
git commit -m "feat(sync): add unified dual-site Tier-1/Tier-2 web sync, pluginfile session downloads, and secondary bugfixes"
```

---

### Task 4: Mobile Stage A (`background_sync.py` `clear_ws_credentials`, `MoodleWsClient.kt` Non-Retryable 403, iOS Source Tags)

**Files:**
- Modify: [src/platform_utils/background_sync.py](file:///e:/Projects/UTH-Elearning-Alert/src/platform_utils/background_sync.py#L149-L185)
- Modify: [extensions/flet_uth_background_sync/flutter/flet_uth_background_sync/android/src/main/kotlin/com/uthelper/backgroundsync/network/MoodleWsClient.kt](file:///e:/Projects/UTH-Elearning-Alert/extensions/flet_uth_background_sync/flutter/flet_uth_background_sync/android/src/main/kotlin/com/uthelper/backgroundsync/network/MoodleWsClient.kt#L264-L305)
- Modify: [extensions/flet_uth_background_sync/flutter/flet_uth_background_sync/android/src/main/kotlin/com/uthelper/backgroundsync/worker/MoodleSyncWorker.kt](file:///e:/Projects/UTH-Elearning-Alert/extensions/flet_uth_background_sync/flutter/flet_uth_background_sync/android/src/main/kotlin/com/uthelper/backgroundsync/worker/MoodleSyncWorker.kt#L115-L135)
- Modify: [extensions/flet_uth_background_sync/flutter/flet_uth_background_sync/android/src/main/kotlin/com/uthelper/backgroundsync/UthBackgroundSyncPlugin.kt](file:///e:/Projects/UTH-Elearning-Alert/extensions/flet_uth_background_sync/flutter/flet_uth_background_sync/android/src/main/kotlin/com/uthelper/backgroundsync/UthBackgroundSyncPlugin.kt)
- Modify: [extensions/flet_uth_background_sync/flutter/flet_uth_background_sync/ios/Classes/UthBackgroundSyncPlugin.swift](file:///e:/Projects/UTH-Elearning-Alert/extensions/flet_uth_background_sync/flutter/flet_uth_background_sync/ios/Classes/UthBackgroundSyncPlugin.swift#L190-L225) and [UthBackgroundSyncPlugin.swift](file:///e:/Projects/UTH-Elearning-Alert/extensions/flet_uth_background_sync/flutter/flet_uth_background_sync/ios/Classes/UthBackgroundSyncPlugin.swift#L530-L545)
- Test: [tests/test_background_sync_bridge.py](file:///e:/Projects/UTH-Elearning-Alert/tests/test_background_sync_bridge.py), [MoodleWsClientTest.kt](file:///e:/Projects/UTH-Elearning-Alert/extensions/flet_uth_background_sync/flutter/flet_uth_background_sync/android/src/test/kotlin/com/uthelper/backgroundsync/network/MoodleWsClientTest.kt)

**Interfaces:**
- Consumes: `UthBackgroundSync` MethodChannel bridge (`background_sync.py`).
- Produces: `AndroidBackgroundBridge.configure()` calling `clear_ws_credentials(worker_mode="foreground_snapshot")` when `MOODLE_WS_TOKEN == ""` (preserving alarms & Room DB & iOS `receiptsKey`), while explicit `logout()` continues wiping all storage/alarms; `MoodleWsClient.kt` `WsDisabledException` (non-retryable in `MoodleSyncWorker.kt`).

- [ ] **Step 1: Write the failing tests**

In `tests/test_background_sync_bridge.py` and `MoodleWsClientTest.kt`:
```python
async def test_configure_without_ws_token_calls_clear_ws_credentials_not_logout():
    # Empty MOODLE_WS_TOKEN -> calls clear_ws_credentials(worker_mode="foreground_snapshot"), NEVER logout()
    assert service.logout_calls == 0 and service.clear_ws_calls == 1
```
In `MoodleWsClientTest.kt`: assert HTTP 403 HTML and `{"errorcode":"enablewsdescription"}` throw `WsDisabledException` (non-retryable in `MoodleSyncWorker`), not `JSONException`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_background_sync_bridge.py -q`
Expected: FAIL (`service.logout_calls == 1`).

- [ ] **Step 3: Implement Mobile Stage A across Python bridge, Kotlin, and Swift**

1. In `src/platform_utils/background_sync.py:163-176`: replace `await self.service.logout()` on empty `MOODLE_WS_TOKEN` with `await self.service.clear_ws_credentials(worker_mode="foreground_snapshot")` (fallback no-op if legacy plugin lacks method; NEVER call `logout()` here).
2. In `UthBackgroundSyncPlugin.kt` & `UthBackgroundSyncPlugin.swift`: implement `clear_ws_credentials` handler clearing only WS token & cancelling periodic WS `WorkManager` while keeping Room DB, `AlarmManager`, `receiptsKey`, and `UNCalendarNotificationTrigger` intact; extend Swift `_coursesSources` (`:533`) with `"ajax_api"`, `"web_assign_api"`, `"web_quiz_api"`.
3. In `MoodleWsClient.kt:264-303`: check HTTP 403 / non-JSON `Content-Type` / `enablewsdescription` / `servicenotavailable` BEFORE `JSONObject(text)` and throw `WsDisabledException`; catch in `MoodleSyncWorker.kt:120-128` returning `Result.failure()` instead of `Result.retry()`.

- [ ] **Step 4: Run tests to verify pass**

Run: `python -m pytest tests/test_background_sync_bridge.py -q` (plus Gradle unit test `./gradlew testDebugUnitTest` if Android JDK available)
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/platform_utils/background_sync.py extensions/flet_uth_background_sync/ tests/test_background_sync_bridge.py
git commit -m "fix(mobile): preserve offline alarms under Stage A foreground_snapshot and fail-fast on WS 403"
```

---

## Slice 2: Native Assignment Submission on BOTH `Courses` & `THNN` (Tasks 5–7)

### Task 5: FD-Pinned Streaming `_MultipartStreamReader` & Non-Redirect Form Submit (`MoodleClient`)

**Files:**
- Create: [src/core/moodle/submission_web_gateway.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/moodle/submission_web_gateway.py) (streaming reader + exceptions first)
- Modify: [src/core/client.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/client.py#L2313-L2365)
- Test: [tests/test_moodle_streaming_upload.py](file:///e:/Projects/UTH-Elearning-Alert/tests/test_moodle_streaming_upload.py)

**Interfaces:**
- Consumes: `KeepAliveHTTPSHandler` (`blocksize=65536`, exception closes socket), `UploadProgressEvent`, `FormSubmitOutcome` (Task 1).
- Produces:
  - `core.moodle.submission_web_gateway.UploadCancelledError(RuntimeError)`
  - `core.moodle.submission_web_gateway._MultipartStreamReader(fields: Sequence[tuple[str, str]], file_field: str, filename: str, source_path: Path | None, raw_bytes: bytes | None, content_type: str, cancel_event: threading.Event | None, on_progress: Callable[[int, int, float], None] | None)` exposing `.boundary`, `.content_length`, `.read(size: int) -> bytes`, `.close()`.
  - `MoodleClient.post_session_multipart(url: str, fields: Sequence[tuple[str, str]], file_field: str, filename: str, *, source_path: Path | None = None, raw_bytes: bytes | None = None, content_type: str = "application/octet-stream", cancel_event: threading.Event | None = None, on_progress: Callable[[int, int, float], None] | None = None, timeout: float = 120.0) -> dict[str, Any]`.
  - `MoodleClient.post_session_form_no_redirect(url: str, form_data: Sequence[tuple[str, str]], *, timeout: float = 30.0) -> FormSubmitOutcome` (returns `status_code`, `location`, `body_html`, `is_redirect_303`).

- [ ] **Step 1: Write the failing tests**

In `tests/test_moodle_streaming_upload.py`:
```python
def test_multipart_stream_reader_pins_fd_escapes_headers_supports_repeated_fields_and_tracks_speed(tmp_path):
    # Supports repeated ("accepted_types[]", ".pdf"), escapes \r\n\x00/"/\ in filename, Content-Length exact, O(64KB) reads
    assert reader.content_length == len(collected) and b'name="accepted_types[]"' in collected

def test_multipart_stream_reader_aborts_on_zero_byte_truncation_or_cancel_event(tmp_path):
    # 0-byte rejected pre-open; mid-read truncation raises OSError; cancel_event raises UploadCancelledError & closes socket (not pooled)
    assert socket_pooled is False

def test_post_session_form_no_redirect_distinguishes_303_from_http_200_form_rerender():
    # 303 -> /mod/assign/view.php?id=10 -> is_redirect_303=True; HTTP 200 with #mform1 -> is_redirect_303=False
    assert outcome_303.is_redirect_303 is True and outcome_200.is_redirect_303 is False
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_moodle_streaming_upload.py -q`
Expected: FAIL (`ImportError`).

- [ ] **Step 3: Implement `_MultipartStreamReader`, `post_session_multipart`, and `post_session_form_no_redirect`**

1. In `src/core/moodle/submission_web_gateway.py`: implement `_MultipartStreamReader` opening `source_path` once (`os.open` with `getattr(os, "O_NOFOLLOW", 0)`, `os.fstat(fd)` verifying `S_ISREG` and `st_size > 0`), reading strictly from that `fd`, aborting immediately if actual bytes `<` or `>` `st_size`, stripping `\r\n\x00` and escaping `"`/`\`, checking `cancel_event` before every chunk, and throttling EWMA `speed_bps` progress callbacks at `>= 64 KB` or `>= 50ms`.
2. In `src/core/client.py`:
   - Add `post_session_multipart(...)` using `_ensure_html_opener()` with explicit `Content-Length: reader.content_length` (`encode_chunked=False`), failing closed in Demo Mode, never retrying consumed streams, and closing `reader` in `finally:`.
   - Add `post_session_form_no_redirect(...)` using a non-redirecting opener sharing `_cookie_jar` + `ka_handler` (returning raw 303/302 `Location` vs 200 HTML body directly, failing closed in Demo Mode).

- [ ] **Step 4: Run tests to verify pass**

Run: `python -m pytest tests/test_moodle_streaming_upload.py tests/test_architecture_boundaries.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/core/moodle/submission_web_gateway.py src/core/client.py tests/test_moodle_streaming_upload.py
git commit -m "feat(submission): add FD-pinned 64KB streaming multipart upload and explicit 303 form submit"
```

---

### Task 6: `WebSubmissionGateway` & Dual-Site `SubmissionWorkflow` (All Pillar-1 Red-Team Invariants)

**Files:**
- Modify: [src/core/moodle/submission_web_gateway.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/moodle/submission_web_gateway.py)
- Modify: [src/core/submission_models.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/submission_models.py#L74-L150)
- Modify: [src/core/use_cases/submission_workflow.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/use_cases/submission_workflow.py#L39-L55) and [src/core/use_cases/submission_workflow.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/use_cases/submission_workflow.py#L229-L1110)
- Modify: [src/core/data_orchestrator.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/data_orchestrator.py#L1304-L1395)
- Test: [tests/test_moodle_web_submission_gateway.py](file:///e:/Projects/UTH-Elearning-Alert/tests/test_moodle_web_submission_gateway.py)

**Interfaces:**
- Consumes: `MoodleClient` session/streaming/no-redirect methods (Task 5), `SubmissionSnapshot`, `FileMutationIntent`, `FinalizeSubmissionIntent`, `SubmissionGatewayPort`.
- Produces:
  - `SubmissionSnapshot` new optional fields (defaults preserving backward compatibility): `has_exact_file_sizes: bool = True`, `view_revision: str = ""`, `has_timelimit_gate: bool = False`, `time_remaining_text: str = ""`, `can_remove: bool = False`.
  - `SelectedSubmissionFile(name: str, bytes: bytes = b"", filepath: str = "/", source_path: Path | None = None)`.
  - `core.moodle.submission_web_gateway.WebSubmissionGateway(transport: MoodleTransportPort, origin: str)` implementing `SubmissionGatewayPort` + `parse_assign_view_snapshot(html: str, base_url: str, cmid: int) -> SubmissionSnapshot`.
  - `SubmissionWorkflow(client, ..., gateway: SubmissionGatewayPort | None = None)` with shared per-`(origin, cmid)` lock and `on_progress`/`cancel_event` passthrough.

- [ ] **Step 1: Write the failing tests**

In `tests/test_moodle_web_submission_gateway.py`:
```python
def test_view_snapshot_parses_6_plus_hidefull_files_absent_submissionstatusnew_and_team_row():
    # Reads .full_assignsubmission_file_<sid> (6 files), ignores .previousattempts & onlinetext links,
    # treats absent submissionstatus* class as raw_status="new", detects Group/Nhóm -> team_submission=True
    assert len(snap.remote_files) == 6 and snap.raw_status == "new" and snap.team_submission is True

def test_unstarted_timed_assignment_fails_closed_without_calling_editsubmission():
    # view.php has <a href*="action=editsubmission" class="btn"> -> has_timelimit_gate=True -> UNSUPPORTED_OPERATION, 0 GET editsubmission
    assert result.issue.code == SubmissionErrorCode.UNSUPPORTED_OPERATION and editsubmission_calls == 0

def test_started_timed_assignment_allows_native_upload():
    # view.php has <form method="get"><input name="action" value="editsubmission"> + .timeremaining -> has_timelimit_gate=False -> succeeds
    assert result.ok is True and result.snapshot.time_remaining_text != ""

def test_editsubmission_preserves_onlinetext_uses_filepicker_accepted_types_and_rejects_unknown_plugin():
    # json.JSONDecoder().raw_decode extracts str maxbytes/maxfiles -> int, obj["filepicker"]["accepted_types"], dynamic repo_id="5";
    # POST savesubmission carries exact untruncated onlinetext_editor[text|format|itemid]; unknown Turnitin field -> UNSUPPORTED_OPERATION
    assert saved_form["onlinetext_editor[text]"] == full_essay and turnitin_result.issue.code == SubmissionErrorCode.UNSUPPORTED_OPERATION

def test_in_place_draft_mutations_last_file_remove_and_http_200_rejection():
    # ADD uploads only new file (0 downloads of kept files), calls deletetmpfile on event=="fileexists";
    # REMOVE/REPLACE use draftfiles_ajax (int size, type != "folder", deleteselected); RENAME uses mkdir+updatefile;
    # last-file REMOVE with empty onlinetext routes to removesubmission; HTTP 200 submissionmodified -> STALE_SNAPSHOT;
    # finalize uses action=confirmsubmit (NOT submitforgrading)
    assert kept_downloads == 0 and removed_via_form is True and stale_res.issue.code == SubmissionErrorCode.STALE_SNAPSHOT
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_moodle_web_submission_gateway.py -q`
Expected: FAIL (`ImportError` / missing methods).

- [ ] **Step 3: Implement `WebSubmissionGateway` and integrate into `SubmissionWorkflow`**

1. Extend `SubmissionSnapshot` (`submission_models.py:74-148`) with `has_exact_file_sizes`, `view_revision` (hashed into `fingerprint` when `submission_modified_time == 0`), `has_timelimit_gate`, `time_remaining_text`, `can_remove`.
2. Complete `src/core/moodle/submission_web_gateway.py`:
   - `parse_assign_view_snapshot`: scope to `#region-main` + `.submissionstatustable` (excluding `.previousattempts`), read `.full_assignsubmission_file_<sid>` (fallback `.summary_*`) filtered to `/assignsubmission_file/submission_files/`, read `.full_assignsubmission_onlinetext_<sid>` (fallback `.summary_*`), detect `team_submission` (`Group`/`Nhóm`), detect `has_timelimit_gate` (`a[href*="action=editsubmission"].btn`), detect `can_edit`/`can_submit`/`can_remove` from `action=` forms.
   - `open_edit_context`: extract `form.mform` hidden inputs (`lastmodified`, `files_filemanager`, `onlinetext_editor[text|format|itemid]`, `submissionstatement`), fail closed on unknown submission plugin inputs, parse `M.form_filemanager.init(Y, ...)` via `json.JSONDecoder().raw_decode` matched by `itemid`, `int()` cast `maxbytes`/`maxfiles`, read `obj["filepicker"]["accepted_types"]`, resolve `upload` `repo_id` dynamically.
   - Draft ops (`draftfiles_ajax.php` `list`/`delete`/`deleteselected`/`mkdir`/`updatefile` using int `size` & `type != "folder"`; `repository_ajax.php` `upload` with `title=""`, `overwrite=1` on `REPLACE` only, `deletetmpfile` on `fileexists`).
   - Mutations (`savesubmission`, `confirmsubmit` [`_qf__mod_assign_confirm_submission_form=1`], `removesubmission`): enforce explicit HTTP `303`/`302` -> `/mod/assign/view.php?id=<cmid>` via `post_session_form_no_redirect()`, rejecting HTTP 200 form re-renders (`submissionmodified` -> `STALE_SNAPSHOT`).
3. Update `SubmissionWorkflow` (`submission_workflow.py`):
   - Inject `SubmissionGatewayPort` (use `WebSubmissionGateway` when WS disabled), enforce shared per-`(origin, cmid)` `threading.Lock` on `client`, check `can_access_web_session()`, keep `DEMO_READ_ONLY` guard before any gateway write.
   - Reject `has_timelimit_gate=True` and `team_submission=True` with `UNSUPPORTED_OPERATION` before `open_edit_context()`.
   - Route both `CLEAR` and last-file `REMOVE` (when `not plan and not online_text.strip()`) to `_remove_submission_verify()`.
   - Two-layer verify: pre-POST `draftfiles_ajax?action=list` exact `(filepath, name, size)` + post-POST `view.php` exact `(filepath, name)` (update `_files_match` at `:1096` to compare `(filepath, name)` when `not snapshot.has_exact_file_sizes`).
   - Emit `STATEMENT_NOT_ACCEPTED` with scraped statement label text (`partial=False` on `drafts=0` before upload; `partial=True` with saved draft snapshot on `drafts=1` before `confirmsubmit`).
4. Update `DataOrchestrator.fetch_full_details()` (`data_orchestrator.py:1304-1395`) to attach `details["prefetched_snapshot"] = parse_assign_view_snapshot(html, url, cmid)` from the single `GET /mod/assign/view.php?id=<cmid>` response (ready for Task 7 zero-flicker consumption).

- [ ] **Step 4: Run tests to verify pass**

Run: `python -m pytest tests/test_moodle_web_submission_gateway.py tests/test_submission_workflow.py tests/test_architecture_boundaries.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/core/moodle/submission_web_gateway.py src/core/submission_models.py src/core/use_cases/submission_workflow.py src/core/data_orchestrator.py tests/test_moodle_web_submission_gateway.py
git commit -m "feat(submission): implement WebSubmissionGateway and dual-site SubmissionWorkflow with Pillar-1 invariants"
```

---

### Task 7: Unified Submission UI (`DetailView`, `PaneAssignmentView`, `AppController`, `submitted_files_table.py`)

**Files:**
- Modify: [src/gui/components/detail_view.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/components/detail_view.py#L495-L525), [detail_view.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/components/detail_view.py#L825-L835), [detail_view.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/components/detail_view.py#L1390-L1470), [detail_view.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/components/detail_view.py#L2055-L2585)
- Modify: [src/gui/components/detail/submitted_files_table.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/components/detail/submitted_files_table.py#L5-L60)
- Modify: [src/gui/app_controller.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/app_controller.py#L2258-L2285) and [app_controller.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/app_controller.py#L3690-L3710)
- Modify: [src/gui/controllers/courses_coordinator.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/controllers/courses_coordinator.py#L560-L645)
- Modify: [src/gui/components/courses/activity_views.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/components/courses/activity_views.py#L2347-L2544)
- Test: [tests/test_submission_ui_dual_site.py](file:///e:/Projects/UTH-Elearning-Alert/tests/test_submission_ui_dual_site.py)

**Interfaces:**
- Consumes: `WebSubmissionGateway`, `SubmissionWorkflow` (`on_progress`, `cancel_event`, `partial`), `MoodleClient.can_access_web_session()` (Tasks 2, 5–6).
- Produces: Dynamic site-routed `DetailView` & `PaneAssignmentView` supporting native submission on both `courses` & `thnn`, 2-phase `STATEMENT_NOT_ACCEPTED` handler, streaming progress/cancel UI, and amber draft warning UX.

- [ ] **Step 1: Write the failing tests**

In `tests/test_submission_ui_dual_site.py`:
```python
def test_thnn_assignment_enabled_in_detail_view_and_workflow_factory():
    # _submission_workflow_factory accepts both orchestrator.client and orchestrator.thnn_client;
    # DetailView does NOT hide submitted files for site_identity == "thnn"
    assert wf_thnn is not None and view_allows_native_thnn is True

def test_drafts_enabled_statement_required_partial_true_finalizes_without_reupload():
    # When mutate_files(..., finalize=True) returns STATEMENT_NOT_ACCEPTED + partial=True:
    # _selected_files is cleared immediately, and modal confirm dispatches finalize_submission(accept_statement=True)
    assert view._selected_files == [] and dispatched_intent_type is FinalizeSubmissionIntent

def test_prefetched_snapshot_eliminates_second_get_and_timelimit_gate_shows_webview_cta():
    # update_detail consumes details["prefetched_snapshot"] synchronously (0 _async_load_submitted_files GETs);
    # has_timelimit_gate=True hides native picker and shows exact WebView CTA copy
    assert async_load_calls == 0 and "Mở trên WebView để bắt đầu tính giờ" in cta_text
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_submission_ui_dual_site.py -q`
Expected: FAIL (THNN hard-blocked / missing `partial=True` dispatch).

- [ ] **Step 3: Unify `DetailView`, `PaneAssignmentView`, `AppController`, and `submitted_files_table.py`**

1. Remove `site_identity == "thnn"` block (`detail_view.py:1392`), switch `_client_matches_native_submission_site` (`:498`) to `can_access_web_session()`, route Dashboard `DetailView` `get_client` dynamically by item URL/site (`app_controller.py:3693`), and update `_submission_workflow_factory` (`app_controller.py:2258-2278`) to accept both `orchestrator.client` and `orchestrator.thnn_client` injecting `WebSubmissionGateway` when WS is off.
2. Wire `get_account_epoch=self._resolve_account_epoch` and `on_open_external=self._launch_url_safe` in `courses_coordinator.py:572-581`, and consume `details["prefetched_snapshot"]` synchronously in `DetailView.update_detail` (eliminating double-GET flicker).
3. Update `FilePicker.pick_files(..., with_data=bool(platform_utils.IS_MOBILE or getattr(self._page, "web", False)))` (`detail_view.py:2068`), wire 2-phase progress bar (`%` + `MB/s` + `"Hủy"` button disabled once `POST savesubmission` begins), and replace obsolete copy (`detail_view.py:827-830,2175-2178`) with `"Chỉ tải lên file mới; file đã nộp trước đó được giữ nguyên trên Moodle."`.
4. Implement Draft & Consent State Machine in `DetailView`: persistent amber `_draft_warning_banner` (`C.WARNING`) when `submission_drafts and raw_status == "draft"`, color `DRAFT_SAVED` with `C.WARNING`, hide standalone `_finalize_btn` when `_selected_files` non-empty (showing `"Tải lên & Nộp chính thức"` + `"Chỉ lưu bản nháp"`), handle `STATEMENT_NOT_ACCEPTED` (`partial=True` clears `_selected_files` and dispatches `FinalizeSubmissionIntent(accept_statement=True, expected_fingerprint=result.snapshot.fingerprint)`; `partial=False` re-dispatches `FileMutationIntent`), and render WebView-only CTA when `has_timelimit_gate=True` (Builder Check #2).
5. In `src/gui/components/detail/submitted_files_table.py:5-60`: show `"—"` when `size <= 0`, hide `"Ngày tạo"` when `timecreated <= 0`, and add per-file Xem/Tải button routed through `client.download_session_file()`.

- [ ] **Step 4: Run tests to verify pass**

Run: `python -m pytest tests/test_submission_ui_dual_site.py tests/test_submission_presenter.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/gui/components/detail_view.py src/gui/components/detail/submitted_files_table.py src/gui/app_controller.py src/gui/controllers/courses_coordinator.py src/gui/components/courses/activity_views.py tests/test_submission_ui_dual_site.py
git commit -m "feat(gui): enable dual-site native submission UX with streaming progress, draft safety, and 2-phase consent"
```

---

## Slice 3: Dual 4.3/4.5 Quiz, Unified Courses & Gradebooks (Tasks 8–10)

### Task 8: Unified Dual 4.3/4.5 Quiz Overview/Review (`quiz_overview_parser.py`, `quiz_entry.py`, `QuizActivityView`, `DetailView`)

**Files:**
- Create: [src/core/moodle/quiz_overview_parser.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/moodle/quiz_overview_parser.py)
- Modify: [src/core/courses/activity_service.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/courses/activity_service.py#L927-L985) and [activity_service.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/courses/activity_service.py#L1648-L1835)
- Modify: [src/core/data_orchestrator.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/data_orchestrator.py#L1304-L1638)
- Modify: [src/core/quiz_entry.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/quiz_entry.py#L69-L390)
- Modify: [src/gui/app_controller.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/app_controller.py#L3662-L3680) and [app_controller.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/app_controller.py#L6894-L7015)
- Modify: [src/gui/components/courses/activity_views.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/components/courses/activity_views.py#L1785-L1860)
- Modify: [src/gui/components/detail_view.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/components/detail_view.py#L1474-L1535)
- Modify: [src/gui/components/quiz_player_view.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/components/quiz_player_view.py#L676-L745)
- Test: [tests/test_moodle_quiz_dual_version.py](file:///e:/Projects/UTH-Elearning-Alert/tests/test_moodle_quiz_dual_version.py)

**Interfaces:**
- Consumes: `core.activity_status.normalize_submission_status` (Task 3), `MoodleClient.open_session_url`.
- Produces:
  - `core.moodle.quiz_overview_parser.parse_quiz_overview_html(html: str, base_url: str) -> ParsedQuizOverview` (used by `CourseActivityService`, `MoodleWebSyncAdapter` Tier-2, `DataOrchestrator`, and `_on_quiz_player_closed`).
  - `QuizActivityView.apply_summary(summary: QuizActivitySummary) -> None`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_moodle_quiz_dual_version.py`:
```python
def test_parse_quiz_overview_43_post_form_and_mixed_locale():
    # Live courses 4.3: 5-col "Làm lại" + <form method="post" action=".../review.php"> (0 <a> links);
    # 4-col single-attempt omitting Attempt col; .noreviewmessage -> review_permitted=False;
    # mixed EN+VI .quizinfo with SEB/password detection
    assert ov.attempts[0].review_url.endswith("/mod/quiz/review.php?attempt=5611371&cmid=779484&showall=1")
    assert single_ov.attempts[0].state == "finished" and no_rev.attempts[0].review_permitted is False

def test_parse_quiz_overview_45_reversed_cards_multi_grade_and_decimal_comma():
    # Moodle 4.5 div.card list_of_attempts emitted newest-first (Attempt 2, Attempt 1) -> sorted [1, 2];
    # Duration/Status keys + comma decimals "8,75" + multi-grade marks rows (last scaled grade picked)
    assert [a.attempt_number for a in ov45.attempts] == [1, 2] and ov45.attempts[-1].grade_value == 8.75

def test_quiz_entry_vi_phrases_and_honestycheck_checkbox_preflight():
    # Recognizes "Mật khẩu chưa đúng", "Không cho phép nhiều lần thử", "Bài trắc nghiệm kết thúc",
    # captures <input type="checkbox" name="honestycheck"> in #mod_quiz_preflight_form
    assert parsed.requires_checkboxes == ("honestycheck",) and wrong_pw is True

def test_guarded_open_quiz_activity_routes_thnn_and_post_close_does_single_get():
    # target (QuizLaunchTarget) arg0 extracts site_kind="thnn"; _on_quiz_player_closed runs 1 GET + apply_summary (0 overlay.reload)
    assert routed_site == "thnn" and get_count == 1
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_moodle_quiz_dual_version.py -q`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `quiz_overview_parser.py` and update Quiz entry/review/UI**

1. Create `src/core/moodle/quiz_overview_parser.py` implementing dual 4.5 (`div.card` + `table.quizreviewsummary`, sorted ascending by `attempt_number`, last scaled grade row) and 4.3 (`table.quizattemptsummary` header-mapped with `"Làm lại"`, omitted Attempt col support, extracting `(attempt, cmid)` from BOTH `a[href*='review.php']` and `form[action*='review.php']`, `.noreviewmessage`), scoped to `#region-main`, handling EN+VI states (`'Đã xong'`, `'Đang hoàn thiện'`, `'Không bao giờ được nộp'`), `.statedetails`, `,` -> `.`, and `.quizinfo` SEB/password detection.
2. Wire `parse_quiz_overview_html` into `CourseActivityService.fetch_quiz_activity` (both `courses` & `thnn`), `MoodleWebSyncAdapter(..., quiz_overview_parser=parse_quiz_overview_html)` (replacing Slice-1 lightweight fallback), and `DataOrchestrator.fetch_full_details`.
3. Upgrade `parse_quiz_review_html_page` (`activity_service.py:927-985,1796-1835`): use scraped `attempt.review_url` (`&cmid=...&showall=1`), pass real `attempt_number`/`state_label`, support 4.5 `'Duration'`/`'Không trả lời'`/`'Hoàn thành'`, surface `<audio>`/`<img>`/Cloze/MathJax media hint for WebView fallback.
4. Update `src/core/quiz_entry.py`: add live VI phrases (`'mật khẩu chưa đúng'`, `'không cho phép nhiều lần thử'`, `'bài trắc nghiệm kết thúc'`, `'thực hiện bài trắc nghiệm'`, `'làm lại bài trắc nghiệm'`, `'tiếp tục lần làm bài'`), capture `<input type="checkbox">` in `_OverviewParser` (wired into `QuizPlayerView._show_entry_prompt` `:676-745`), and parse `.invalid-feedback`/`.error` on HTTP 200 `startattempt.php`.
5. Fix `_guarded_open_quiz_activity` (`app_controller.py:3662-3679`) to inspect `target.url` / `q_args[0]`, replace `_on_quiz_player_closed` (`:6894-7015`) double-GET with 1 GET -> `QuizActivityView.apply_summary(summary)`, update `QuizActivityView` (`activity_views.py:1789-1855`) to use `normalize_submission_status` + disable `"Chưa cho phép xem lại"` when `not review_url`, and add native `"Xem lại bài làm"` button to Dashboard `DetailView` (`detail_view.py:1474-1535`).

- [ ] **Step 4: Run tests to verify pass**

Run: `python -m pytest tests/test_moodle_quiz_dual_version.py tests/test_quiz_entry.py tests/test_architecture_boundaries.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/core/moodle/quiz_overview_parser.py src/core/courses/activity_service.py src/core/data_orchestrator.py src/core/quiz_entry.py src/gui/app_controller.py src/gui/components/courses/activity_views.py src/gui/components/detail_view.py src/gui/components/quiz_player_view.py tests/test_moodle_quiz_dual_version.py
git commit -m "feat(quiz): unify dual Moodle 4.3/4.5 quiz overview, review, VI preflight, and 1-GET post-close sync"
```

---

### Task 9: Unified `MoodleWebCourseProvider` (`coursedisplay=1`, `mod_subsection`, `forceview=1`, `mod_choice`, `HKIII` THNN Join)

**Files:**
- Create: [src/core/moodle/web_course_provider.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/moodle/web_course_provider.py)
- Modify: [src/core/courses/providers.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/courses/providers.py#L105-L125) and [providers.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/courses/providers.py#L308-L918)
- Modify: [src/core/courses/activity_service.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/courses/activity_service.py#L991-L1010), [activity_service.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/courses/activity_service.py#L1392-L1630), [activity_service.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/courses/activity_service.py#L1927-L1965)
- Modify: [src/core/courses/shortname_parser.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/courses/shortname_parser.py#L15-L70)
- Modify: [src/core/courses/catalog_service.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/courses/catalog_service.py#L135-L160)
- Modify: [src/gui/app_controller.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/app_controller.py#L3775-L3785)
- Test: [tests/test_moodle_web_course_provider.py](file:///e:/Projects/UTH-Elearning-Alert/tests/test_moodle_web_course_provider.py)

**Interfaces:**
- Consumes: `MoodleTransportPort`, `WsCapabilityPort`, `normalize_pluginfile_url` (Tasks 1–3).
- Produces:
  - `core.moodle.web_course_provider.MoodleWebCourseProvider(client, source: str)` and `AdaptiveCoursesProvider(ws_provider, web_provider, ws_gate)` implementing `CourseCatalogProvider`.
  - `activity_service.parse_choice_html(html: str, cmid: int)` + `submit_choice_html(...)`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_moodle_web_course_provider.py`:
```python
def test_course_sections_handles_coursedisplay_1_amp_unescape_and_45_mod_subsection():
    # get_state skeleton keeps 100% modules when view.php omits 70%; sectionurl "&amp;" unescaped;
    # 4.5 delegated mod_subsection expanded inline (0 duplicates, 0 phantom subsection module);
    # distinguishes toggle-manual-completion vs div[data-region="completionrequirements"]
    assert [m.cmid for m in flat_mods] == [10, 11, 12] and "&amp;" not in sec_url and manual_mod.completion_mode == 1

def test_forceview_7_selectors_strip_embed_and_frameset_without_region_main():
    # Covers .resourceworkaround, object#resourceobject, iframe#resourceobject (strips ?embed=1),
    # img.resourceimage, <frameset><frame>, source[src], fallback a[href*='pluginfile.php']
    assert "?embed=1" not in iframe_url and frame_url.endswith("/doc.pdf")

def test_edly_heading_scoping_attendance_view5_mod_choice_and_hkiii_thnn_portal_join():
    # Scopes headings to div[role="main"] h2 (ignores edly navbar <h2>sitename</h2> & "Các khối");
    # attendance appends &view=5; mod_choice parses/submits form; HKIII2025-2026 -> ("HK Hè", (2025, 1));
    # Portal maHocPhan "TT04" matches THNN "TT0445" / idnumber "76TT0445"
    assert parsed_hk.semester_label == "HK Hè" and matched_portal is True
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_moodle_web_course_provider.py -q`
Expected: FAIL (`ModuleNotFoundError` / `HKIII` returns `"Khác"`).

- [ ] **Step 3: Implement `MoodleWebCourseProvider`, activity fixes, and `HKIII` Portal↔THNN join**

1. Create `src/core/moodle/web_course_provider.py` (`MoodleWebCourseProvider` + `AdaptiveCoursesProvider`):
   - `fetch_courses()` via `allincludinghidden(limit=0)` (paginating by `nextoffset`, preserving `summary`, `progress`, `hasprogress`, `coursecategory`, `idnumber`, teacher/Meet metadata).
   - `fetch_course_sections()` using `core_courseformat_get_state` as authoritative skeleton (`html.unescape()` on `sectionurl` and `cm.url`, inline-expanding 4.5 `mod_subsection` delegated sections) merged with `course/view.php` (scoped to `#region-main`, reading `button[data-action="toggle-manual-completion"]`, `div[data-region="completionrequirements"]`, `.activity-altcontent` + `.no-overflow`, skipping `.delegated-section` double-counting, lazy-fetching `sectionurl` on `coursedisplay=1` section expand, plus `core_course_get_module` single-CM refresh).
   - `fetch_updates_since()` & `set_manual_completion()` via `/lib/ajax/service.php` on BOTH sites.
   - `resolve_module_attachments()` strictly on click via `GET /mod/resource/view.php?id=<cmid>&forceview=1` scanning all 7 selectors from Spec §5.3E (stripping `?embed=1`, falling back to `soup` for `<frameset>`), and inline `mod_folder` scoped to `li[data-for="cmitem"][data-id="<cmid>"]`.
2. Update `src/core/courses/providers.py:105-120`: add `glossary`, `data`, `hvp`, `turnitintooltwo`, `bigbluebuttonbn`, `questionnaire` to `_WEBVIEW_ACTIVITY_MODS`; wire `AdaptiveCoursesProvider` in `app_controller.py:3775-3785`.
3. Update `src/core/courses/activity_service.py`: scope headings to `#region-main` `div[role="main"] h2` (skipping `.sr-only`/`.accesshide`), append `&view=5` in `fetch_attendance` (`:1392`), add `parse_choice_html()` + `POST /mod/choice/view.php` (`action=makechoice`, `answer`/`answer[]`, `sesskey`) (`:1508-1630`), and enable `mod_forum_get_discussion_posts` AJAX on BOTH sites (`:1927-1965`).
4. Update `src/core/courses/shortname_parser.py:15-70` (`HK(?:I{1,3}|H|HE|3)`, `"HKIII": 1`, `"HKIII": "HK Hè"`, `coursecategory` fallback, 8-digit & alphanumeric THNN codes `TT0445`/`00612437`, clean `display_name` trailing code) and `src/core/courses/catalog_service.py:135-160` (`c_code.startswith(p_code)` for `len(p_code) >= 4` + `idnumber` `<idDot><maHocPhan>` match).

- [ ] **Step 4: Run tests to verify pass**

Run: `python -m pytest tests/test_moodle_web_course_provider.py tests/test_courses_providers.py tests/test_shortname_parser.py tests/test_architecture_boundaries.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/core/moodle/web_course_provider.py src/core/courses/providers.py src/core/courses/activity_service.py src/core/courses/shortname_parser.py src/core/courses/catalog_service.py src/gui/app_controller.py tests/test_moodle_web_course_provider.py
git commit -m "feat(courses): add unified MoodleWebCourseProvider with coursedisplay=1, mod_subsection, forceview=1, and THNN HKIII matching"
```

---

### Task 10: Unified Gradebook Parsers, Dual-Site `GradeMonitor` Migration & Portal JWT Redaction

**Files:**
- Modify: [src/core/course_grade_scraper.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/course_grade_scraper.py#L20-L110)
- Modify: [src/core/courses/providers.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/courses/providers.py#L810-L875)
- Modify: [src/gui/components/courses/grade_rows.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/components/courses/grade_rows.py#L15-L35)
- Modify: [src/core/course_grades_service.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/course_grades_service.py#L67-L120)
- Modify: [src/core/grade_monitor.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/grade_monitor.py#L50-L190)
- Modify: [src/core/data_orchestrator.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/data_orchestrator.py#L454-L470)
- Modify: [src/core/today_schedule.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/today_schedule.py#L39-L100)
- Test: [tests/test_moodle_grades_and_jwt_redaction.py](file:///e:/Projects/UTH-Elearning-Alert/tests/test_moodle_grades_and_jwt_redaction.py)

**Interfaces:**
- Consumes: `MoodleClient.open_session_url`, `MoodleClient.call_ajax_api` (Tasks 1–2).
- Produces:
  - `course_grade_scraper.parse_course_grade_report(html: str, course_id: int = 0) -> CourseGradeReport` (shared by `MoodleWebCourseProvider.fetch_course_grades` and `CourseGradeMonitor`).
  - `course_grade_scraper.parse_overview_grade_report(html: str) -> list[OverviewCourseGrade]`.
  - `GradeMonitor` dual-site snapshot keys `"{site_id}:{course_id}"` with silent legacy numeric migration `"<course_id>" -> "courses:<course_id>"` (Builder Check #4).
  - `today_schedule.sanitize_portal_link(url: str) -> str` stripping `?token=...` JWT.

- [ ] **Step 1: Write the failing tests**

In `tests/test_moodle_grades_and_jwt_redaction.py`:
```python
def test_user_grade_parser_handles_45_grade_analysis_th_baggb_and_datesubmitted():
    # Strips "Grade analysis"/"Phân tích điểm" action menu from td.column-grade; classifies div.courseitem/categoryitem/item
    # + th.baggb/baggt; skips <thead> and th.category rows without th[id^="row_"]; ignores datesubmitted/gradingerror; "," -> "."
    assert total_row.is_course_total is True and graded_row.grade == 6.5 and hidden_date_row.grade is None

def test_overview_grade_parser_and_dual_site_grade_monitor_migration_emits_zero_false_alerts(tmp_path):
    # Matches /course/user.php?mode=grade&id=30418 and /grade/report/user/index.php?id=4377, skips tr.emptyrow;
    # Legacy snapshot {"30418": {"Course total": "8.5"}} migrates to "courses:30418" with 0 GradeChange alerts on unchanged reload
    assert changes_after_migration == [] and "courses:30418" in monitor._snapshot and "thnn:4377" in monitor._snapshot

def test_class_session_repr_and_sanitizer_strip_544_char_portal_jwt():
    # repr(session) hides link & meeting_url; sanitize_portal_link removes ?token=eyJ... preserving idnumber
    assert "eyJhbGci" not in repr(session) and "token=" not in sanitize_portal_link(raw_url)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_moodle_grades_and_jwt_redaction.py -q`
Expected: FAIL (`ImportError` / `"Grade analysis"` pollutes float / JWT leaks in `repr`).

- [ ] **Step 3: Unify Gradebook Parsers, upgrade `GradeMonitor`, and redact Portal JWT**

1. Update `src/core/course_grade_scraper.py` (shared parser): iterate strictly `table.user-grade tbody tr` requiring `th[id^="row_"]` (`^row_(\d+)_\d+$`), classify via `div.courseitem`/`div.categoryitem`/`div.item` (fallback `th` `baggb`/`baggt`/`level1`), extract clean title from `.rowtitle`/`a.gradeitemheader`, strip `.action-menu, .moodle-actionmenu, .gradestatus, .accesshide, .sr-only, .visually-hidden` from `td.column-grade`, treat `datesubmitted`/`.gradingerror` as ungraded, normalize `,` -> `.`. Add `parse_overview_grade_report(html)` scoped to `table#overview-grade` (skipping `tr.emptyrow`, matching both `course/user.php` and `grade/report/user`).
2. Wire `MoodleWebCourseProvider.fetch_course_grades` (`providers.py:810-875`) to the shared parser; add `'tổng khóa học'` to `src/gui/components/courses/grade_rows.py:20-26`; update `src/core/course_grades_service.py:70` to fetch `"inprogress"` courses via AJAX.
3. Upgrade `GradeMonitor` (`src/core/grade_monitor.py`) and `DataOrchestrator.check_grade_changes()` (`data_orchestrator.py:454-470`) to poll `/grade/report/overview/index.php` on **both** `courses` and `thnn` (respecting each site's `QuizSessionLease`/`InteractiveWebSessionLease`), storing keys as `"{site_id}:{course_id}"` and migrating bare numeric `"<cid>" -> "courses:<cid>"` in `_load_snapshot()` silently (Builder Check #4).
4. In `src/core/today_schedule.py:52-53`: mark `link` and `meeting_url` `field(default="", repr=False)` and add `sanitize_portal_link(url)` stripping `?token=` before any logging/caching/telemetry/UI copy (Red-Team #12).

- [ ] **Step 4: Run tests to verify pass**

Run: `python -m pytest tests/test_moodle_grades_and_jwt_redaction.py tests/test_grade_monitor.py tests/test_today_schedule.py tests/test_architecture_boundaries.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/core/course_grade_scraper.py src/core/courses/providers.py src/gui/components/courses/grade_rows.py src/core/course_grades_service.py src/core/grade_monitor.py src/core/data_orchestrator.py src/core/today_schedule.py tests/test_moodle_grades_and_jwt_redaction.py
git commit -m "feat(grades): unify 4.3/4.5 gradebook parsers, add dual-site GradeMonitor migration, and redact Portal JWT"
```

---

## Slice 4: 0ms UX Smoothness, `ActivityStateBus`, Complete Wipe, `DemoSandbox` & Verification Gate (Tasks 11–12)

### Task 11: `ActivityStateBus`, Cross-Warming, 6 UI-Thread Offloads, `late_allowed` Copy & Complete Logout/Account-Switch Wipe

**Files:**
- Create: [src/gui/controllers/state_sync_bus.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/controllers/state_sync_bus.py)
- Modify: [src/gui/app_controller.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/app_controller.py#L1410-L1495), [app_controller.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/app_controller.py#L1869-L1895), [app_controller.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/app_controller.py#L5595-L5775), [app_controller.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/app_controller.py#L6320-L6420), [app_controller.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/app_controller.py#L8399-L8560)
- Modify: [src/gui/controllers/refresh_coordinator.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/controllers/refresh_coordinator.py#L190-L210)
- Modify: [src/gui/controllers/courses_coordinator.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/controllers/courses_coordinator.py#L943-L960) and [courses_coordinator.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/controllers/courses_coordinator.py#L1102-L1140)
- Modify: [src/gui/view_models/courses_state.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/view_models/courses_state.py#L145-L265)
- Modify: [src/gui/components/courses/courses_tab_view.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/components/courses/courses_tab_view.py#L700-L730) and [courses_tab_view.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/components/courses/courses_tab_view.py#L940-L980)
- Modify: [src/gui/components/detail_view.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/components/detail_view.py#L995-L1230), [detail_view.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/components/detail_view.py#L1546-L1565), [detail_view.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/components/detail_view.py#L1735-L1745)
- Modify: [src/gui/components/activity_card.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/components/activity_card.py#L280-L360)
- Modify: [src/gui/components/calendar_view.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/components/calendar_view.py#L2616-L2640)
- Modify: [src/gui/core/utils.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/core/utils.py#L196-L260)
- Modify: [src/gui/components/quiz_player_view.py](file:///e:/Projects/UTH-Elearning-Alert/src/gui/components/quiz_player_view.py#L1684-L1710)
- Modify: [extensions/flet_uth_quiz/flutter/flet_uth_quiz/lib/src/quiz_profile_storage.dart](file:///e:/Projects/UTH-Elearning-Alert/extensions/flet_uth_quiz/flutter/flet_uth_quiz/lib/src/quiz_profile_storage.dart#L250-L275)
- Modify: [src/core/data_cache.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/data_cache.py), [src/core/courses/cache_store.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/courses/cache_store.py), [src/core/courses/catalog_service.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/courses/catalog_service.py#L415-L435)
- Test: [tests/test_activity_state_bus_and_wipe.py](file:///e:/Projects/UTH-Elearning-Alert/tests/test_activity_state_bus_and_wipe.py)

**Interfaces:**
- Consumes: `config.clear_persisted_secrets`, `KeepAliveHTTPSHandler.reset_pool`, `CourseCatalogService`, `CourseCacheStore` (Tasks 1–10).
- Produces:
  - `gui.controllers.state_sync_bus.ActivityStateBus.publish_activity_changed(*, site_identity: str, cmid: int, course_id: int | None, url: str, status: str, details_patch: dict[str, Any] | None, account_epoch: int) -> None`.
  - `CourseCatalogService.ingest_catalog_from_sync(source: str, summaries: Sequence[CourseSummary], synced_at: float, *, generation: int) -> bool` and `patch_module_completion_local(source: str, course_id: int, cmid: int, completed: bool, *, generation: int) -> bool`.
  - `QuizPlayerView.clear_persisted_sessions(*, force: bool = False) -> bool` + Dart `UthQuizSessionCleaner.clearSessions({bool force = false})`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_activity_state_bus_and_wipe.py`:
```python
def test_state_bus_propagates_all_statuses_invalidates_undated_and_rejects_stale_epoch():
    # not_submitted/draft/submitted propagate to Dashboard, Calendar, Courses tree progress, and Notifications;
    # undated assignment not in all_data STILL invalidates orchestrator detail cache; stale account_epoch is ignored
    assert invalidated_urls == [undated_url] and stale_applied is False

def test_late_allowed_without_cutoff_renders_clean_copy_and_no_empty_progress_bar():
    # get_card_countdown returns ("Cho phép nộp muộn", False, C.WARNING, None); calendar mini-card uses get_card_countdown
    label, overdue, color, prog = get_card_countdown(late_item)
    assert label == "Cho phép nộp muộn" and overdue is False and prog is None

def test_logout_and_account_switch_wipe_keyring_pool_and_force_webview_purge():
    # Logout calls config.clear_persisted_secrets(), ka_handler.reset_pool(), clear_persisted_sessions(force=True);
    # Account switch A -> B preserves freshly authenticated B session (_session_owner == "B") while wiping A secrets/pool
    assert cleared_secrets == 1 and pool_resets >= 1 and forced_webview_purge is True
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_activity_state_bus_and_wipe.py -q`
Expected: FAIL (`ModuleNotFoundError` / `"Còn nộp muộn"` returned).

- [ ] **Step 3: Implement `ActivityStateBus`, 6 UI offloads, `late_allowed` polish, and complete wipe**

1. Create `src/gui/controllers/state_sync_bus.py` implementing `ActivityStateBus.publish_activity_changed(...)` gated by `account_epoch` & `cache.generation`: always invalidates detail cache, fans out ALL statuses to Dashboard (`_pending_updates`, off-thread `save_local_activities`, alarm reconciliation), Calendar (`patch_activity_status` / `_calendar_dirty`), Courses (`patch_module_completion_local` + recompute `progress`), and Grades (invalidate on `graded`).
2. Wire bidirectional cache cross-warming (`ingest_catalog_from_sync` Dashboard -> Courses; generalize `apply_cached_thnn_completions` -> `apply_cached_course_completions` for both sites; share `SingleFlight` grade cache).
3. Apply all 6 UI-thread offloads from Spec §5.6B (`@functools.lru_cache(maxsize=512)` on `extract_readable_html_and_links` + off-thread pre-warm; precompute `details["description_markdown"]` inside `asyncio.to_thread`; offload `record_recent`; return `has_portal` from `load_cached_catalog`; RAM-only `peek_cached_*()` on `CourseCacheStore`; return `saved_at` directly from `data_cache.save_server_snapshot`), enable Skeleton/SWR in `DetailView` & `CoursesTabView`, and remove `if course.source != "courses": return` at `courses_coordinator.py:947`.
4. Update `late_allowed` copy across `gui/core/utils.py:242-245`, `activity_card.py:287,306-355`, `detail_view.py:995-1012,1546-1559`, and `calendar_view.py:2626`.
5. Implement Red-Team #13 complete wipe: call `config.clear_persisted_secrets()` in `_handle_logout_async` (`app_controller.py:1869-1889`), invalidate webviews & prior sessions BEFORE authenticating new user (`login_dialog.py:136-170`, `app_controller.py:1412,1485`) while keeping `_session_owner == new_username` intact, call `ka_handler.reset_pool()`, and add `force=True` on `clear_persisted_sessions` (`quiz_player_view.py:1684`, `quiz_profile_storage.dart:253`).

- [ ] **Step 4: Run tests to verify pass**

Run: `python -m pytest tests/test_activity_state_bus_and_wipe.py tests/test_architecture_boundaries.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/gui/controllers/state_sync_bus.py src/gui/app_controller.py src/gui/controllers/refresh_coordinator.py src/gui/controllers/courses_coordinator.py src/gui/view_models/courses_state.py src/gui/components/courses/courses_tab_view.py src/gui/components/detail_view.py src/gui/components/activity_card.py src/gui/components/calendar_view.py src/gui/core/utils.py src/gui/components/quiz_player_view.py extensions/flet_uth_quiz/flutter/flet_uth_quiz/lib/src/quiz_profile_storage.dart src/core/data_cache.py src/core/courses/cache_store.py src/core/courses/catalog_service.py tests/test_activity_state_bus_and_wipe.py
git commit -m "feat(ux): add ActivityStateBus, 6 UI-thread offloads, late_allowed copy, and complete logout/account-switch wipe"
```

---

### Task 12: `DemoSandbox` 4.3/4.5 Parity, ADR 0008, `refactoring-log.md` & Final Verification Gate

**Files:**
- Create: [docs/adr/0008-dual-site-non-ws-web-engine.md](file:///e:/Projects/UTH-Elearning-Alert/docs/adr/0008-dual-site-non-ws-web-engine.md)
- Modify: [src/core/demo/moodle_router.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/demo/moodle_router.py#L432-L474)
- Modify: [src/core/demo/moodle_html.py](file:///e:/Projects/UTH-Elearning-Alert/src/core/demo/moodle_html.py#L124-L259)
- Modify: [docs/architecture/refactoring-log.md](file:///e:/Projects/UTH-Elearning-Alert/docs/architecture/refactoring-log.md)
- Test: [tests/test_demo_service_seams.py](file:///e:/Projects/UTH-Elearning-Alert/tests/test_demo_service_seams.py), [tests/test_demo_gui_guards.py](file:///e:/Projects/UTH-Elearning-Alert/tests/test_demo_gui_guards.py)

**Interfaces:**
- Consumes: All Slice 1–4 non-WS adapters (`call_ajax_batch`, `MoodleWebSyncAdapter`, `MoodleWebCourseProvider`, `WebSubmissionGateway`, `parse_quiz_overview_html`).
- Produces: 100% offline `DemoSandbox` parity across both `COURSES_ORIGIN` (4.3) and `THNN_ORIGIN` (4.5), ADR 0008, and updated `refactoring-log.md`.

- [ ] **Step 1: Write the failing DemoSandbox 4.3/4.5 parity tests**

In `tests/test_demo_service_seams.py`:
```python
def test_demo_sandbox_serves_dual_origin_ajax_batch_and_realistic_43_45_html_offline():
    # 0 outbound sockets; call_ajax_batch works for COURSES_ORIGIN & THNN_ORIGIN;
    # /mod/assign/view.php omits td.submissionstatusnew; /grade/report/overview/index.php uses /course/user.php + tr.emptyrow;
    # THNN quiz 2002 renders 4.5 list_of_attempts cards newest-first; all write mutations return DEMO_READ_ONLY
    assert len(courses_events) > 0 and len(thnn_attempts) >= 1 and write_res.issue.code == SubmissionErrorCode.DEMO_READ_ONLY
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_demo_service_seams.py tests/test_demo_gui_guards.py -q`
Expected: FAIL (missing `COURSES_ORIGIN` AJAX routes and 4.3/4.5 HTML templates).

- [ ] **Step 3: Implement `DemoSandbox` 4.3/4.5 fixtures, ADR 0008, and `refactoring-log.md`**

1. Extend `src/core/demo/moodle_router.py:432-474` (`handle_ajax_call`) origin-aware for BOTH `COURSES_ORIGIN` and `THNN_ORIGIN`: `core_session_time_remaining`, `allincludinghidden`, `core_courseformat_get_state` (`101/102/103` + `201`), `action_events_by_timesort`, `calendar_monthly_view`, `core_course_get_updates_since`, `message_popup_get_popup_notifications`, `mod_forum_get_discussion_posts`.
2. Extend `src/core/demo/moodle_html.py:124-259` (`render_session_html`) with realistic 4.3 & 4.5 DOM fixtures matching Spec §5.6C (no `td.submissionstatusnew`, `table#overview-grade` `/course/user.php?mode=grade&id=...` + `tr.emptyrow`, 4.3 `table.quizattemptsummary` with `<form action*="review.php">` for Courses `105`, 4.5 newest-first `list_of_attempts` cards for THNN `2002`, `/course/view.php`, `/mod/assign/{index,view}.php`, `/mod/quiz/{index,view,review}.php`, `/mod/resource/view.php?forceview=1`, `/mod/page/view.php`, `/mod/forum/view.php`, `/grade/report/user/index.php`).
3. Write `docs/adr/0008-dual-site-non-ws-web-engine.md` documenting the non-WS protocol boundary, stdlib `KeepAliveHTTPSHandler` Cloudflare proof, Pure DI `src/core/moodle/` ADR 0006 alignment, and Mobile Stage A decision; append completion entry to `docs/architecture/refactoring-log.md`.

- [ ] **Step 4: Run full verification gate (pytest, ruff, boundaries, Demo, live 50-req soak)**

Run:
```powershell
python -m pytest tests -q --tb=short
ruff check src tests
```
And run the opt-in 50-request live Cloudflare soak test (`0` HTTP 403s across `GET`/`POST`/JSON/multipart/`303` on both `courses` & `thnn`) plus manual Flet desktop UI smoke test per `.agents/AGENTS.md`.
Expected: 100% PASS, 0 Ruff errors, 0 Cloudflare 403s.

- [ ] **Step 5: Commit**

```bash
git add src/core/demo/moodle_router.py src/core/demo/moodle_html.py docs/adr/0008-dual-site-non-ws-web-engine.md docs/architecture/refactoring-log.md tests/test_demo_service_seams.py
git commit -m "feat(demo,docs): add 4.3/4.5 DemoSandbox parity, ADR 0008, and refactoring-log update"
```
