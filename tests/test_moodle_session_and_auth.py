"""TDD regression tests for Task 2: encrypted 2-site session store, config epoch rollback,
hardened MoodleClient auth/SingleFlight/leases/batching, log scrubbing, and Login/Settings UI.
"""

from __future__ import annotations

import asyncio
import gzip
import io
import json
import logging
import threading
import time
import urllib.error
from email.message import Message
from http.cookiejar import Cookie
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import config
from config import settings
from core.client import MoodleClient
from core.demo_sandbox import DEMO_USER_ID, DEMO_USERNAME
from core.moodle.capability_gate import WsCapabilityGate
from core.moodle.keepalive_handler import (
    IDEMPOTENT_READ_AJAX_METHODS,
    KeepAliveHTTPSHandler,
)
from core.moodle.ports import PersistedSiteSession
from core.moodle.session_store import MoodleSessionStore
from core.moodle_sites import COURSES_MOODLE_SITE, THNN_MOODLE_SITE
from core.quiz_player import acquire_quiz_session_lease, quiz_session_key


def _make_cookie(
    name: str,
    value: str,
    domain: str = "courses.ut.edu.vn",
    *,
    secure: bool = True,
    http_only: bool = True,
    same_site: str | None = "None",
) -> Cookie:
    rest: dict[str, str | None] = {}
    if http_only:
        rest["HttpOnly"] = None
    if same_site is not None:
        rest["SameSite"] = same_site
    return Cookie(
        version=0,
        name=name,
        value=value,
        port=None,
        port_specified=False,
        domain=domain,
        domain_specified=False,
        domain_initial_dot=False,
        path="/",
        path_specified=True,
        secure=secure,
        expires=None,
        discard=True,
        comment=None,
        comment_url=None,
        rest=rest,
        rfc2109=False,
    )


class _FakeHttpResponse:
    def __init__(
        self,
        url: str,
        body: bytes,
        *,
        status: int = 200,
        content_type: str = "application/json",
        gzip_encode: bool = False,
    ) -> None:
        self._url = url
        raw = gzip.compress(body) if gzip_encode else body
        self._stream = io.BytesIO(raw)
        self.status = status
        self.headers = Message()
        self.headers["Content-Type"] = content_type
        if gzip_encode:
            self.headers["Content-Encoding"] = "gzip"
        self.headers["Content-Length"] = str(len(raw))

    def geturl(self) -> str:
        return self._url

    def info(self) -> Message:
        return self.headers

    def read(self, amt: int = -1) -> bytes:
        return self._stream.read() if amt is None or amt < 0 else self._stream.read(amt)

    def close(self) -> None:
        self._stream.close()

    def __enter__(self) -> "_FakeHttpResponse":
        return self

    def __exit__(self, *_args) -> bool:
        self.close()
        return False


# ---------------------------------------------------------------------------
# 1. config.update_moodle_session, _credential_epoch & Zero-Plaintext Guard
# ---------------------------------------------------------------------------


def test_update_moodle_session_rolls_back_all_secrets_on_credential_epoch_change(
    monkeypatch,
):
    """Red-Team #11 & Review Focus #4: password change or logout mid backend.write_all()
    must roll back ALL _SECRET_FIELDS before releasing _settings_io_lock.
    """
    vault_state: dict[str, str] = {
        key: "" for key in config._SECRET_FIELDS.values()
    }
    vault_state["password"] = "old-pw"
    write_all_calls: list[dict[str, str]] = []
    race_mode = {"kind": "password_change"}

    class _RacingNativeBackend:
        def read_secret(self, key: str) -> str:
            return vault_state.get(key, "")

        def write_secret(self, key: str, value: str) -> bool:
            vault_state[key] = value
            return True

        def snapshot_secrets(self, keys):
            return {k: vault_state.get(k, "") for k in keys}

        def restore_secrets(self, snapshot):
            vault_state.update(snapshot)
            return True

        def write_all(self, values):
            snapshot = dict(values)
            write_all_calls.append(snapshot)
            vault_state.update(snapshot)
            # Trigger race only on the first (stale-credential) write call
            if len(write_all_calls) == 1:
                if race_mode["kind"] == "password_change":
                    # Simulate UI thread rotating password + hydrating new secret mid-I/O
                    config.hydrate_secrets({"password": "new-pw", "moodle_session": ""})
                elif race_mode["kind"] == "logout":
                    # Simulate logout clearing settings + secrets mid-I/O
                    with config._settings_save_lock:
                        config.settings.UTH_USERNAME = ""
                        for attr in config._SECRET_FIELDS:
                            setattr(config.settings, attr, "")
                        config._credential_epoch += 1
            return True

    backend = _RacingNativeBackend()
    monkeypatch.setattr(config, "_secret_backend", backend)
    monkeypatch.setattr(config, "_secret_backend_factory", None)
    monkeypatch.setattr(config, "_HAS_KEYRING", False)
    monkeypatch.setattr(config.settings, "UTH_USERNAME", "2251120001")
    monkeypatch.setattr(config.settings, "UTH_PASSWORD", "old-pw")
    monkeypatch.setattr(config.settings, "MOODLE_SESSION", "")

    # Scenario A: password rotated mid backend.write_all()
    ok = config.update_moodle_session(
        lambda _old: '{"v":1,"o":"2251120001","s":{"courses":{"v":"stale_sess"}}}',
        expected_username="2251120001",
    )
    assert ok is False
    # Stale "old-pw" MUST NOT remain in vault_state; ALL _SECRET_FIELDS rolled back to current RAM state
    assert vault_state["password"] == "new-pw"
    assert vault_state["moodle_session"] == ""
    assert config.settings.MOODLE_SESSION == ""
    assert len(write_all_calls) == 2

    # Scenario B: full logout mid backend.write_all()
    write_all_calls.clear()
    race_mode["kind"] = "logout"
    monkeypatch.setattr(config.settings, "UTH_USERNAME", "2251120001")
    monkeypatch.setattr(config.settings, "UTH_PASSWORD", "new-pw")
    monkeypatch.setattr(config.settings, "MOODLE_SESSION", "")
    vault_state["password"] = "new-pw"

    ok_logout = config.update_moodle_session(
        lambda _old: '{"v":1,"o":"2251120001","s":{"courses":{"v":"zombie_sess"}}}',
        expected_username="2251120001",
    )
    assert ok_logout is False
    assert all(val == "" for val in vault_state.values())
    assert config.settings.MOODLE_SESSION == ""
    assert len(write_all_calls) == 2


def test_update_moodle_session_syncs_ram_without_rewriting_json_or_notifying_subscribers(
    monkeypatch,
):
    saved_keyring: dict[str, str] = {}
    json_writes: list[bool] = []
    subscriber_hits: list[bool] = []

    monkeypatch.setattr(config, "_secret_backend", None)
    monkeypatch.setattr(config, "_secret_backend_factory", None)
    monkeypatch.setattr(config, "_HAS_KEYRING", True)
    monkeypatch.setattr(
        config,
        "_write_secret",
        lambda key, val: saved_keyring.__setitem__(key, val) or True,
    )
    monkeypatch.setattr(
        "core.safe_file_io.SafeFileIO.write_json_atomic",
        lambda *_a, **_k: json_writes.append(True) or True,
    )
    monkeypatch.setattr(config.settings, "UTH_USERNAME", "2251120001")
    monkeypatch.setattr(config.settings, "MOODLE_SESSION", "")

    unsub = config.subscribe_settings_saved(lambda: subscriber_hits.append(True))
    try:
        blob = '{"v":1,"o":"2251120001","s":{"courses":{"n":"MoodleSession","v":"abc123"}}}'
        assert (
            config.update_moodle_session(
                lambda _old: blob, expected_username="2251120001"
            )
            is True
        )
        assert config.settings.MOODLE_SESSION == blob
        assert saved_keyring["moodle_session"] == blob
        assert json_writes == []
        assert subscriber_hits == []

        # Mismatched username fails closed without touching storage
        assert (
            config.update_moodle_session(
                lambda _old: "bad", expected_username="other_user"
            )
            is False
        )
        assert config.settings.MOODLE_SESSION == blob
    finally:
        unsub()


def test_session_store_enforces_2048b_utf16le_and_never_writes_or_loads_plaintext_json(
    monkeypatch, tmp_path
):
    """2-site envelope fits <= 800 B UTF-16LE, preserves sibling site, rejects >2048 B UTF-16LE,
    and MOODLE_SESSION is NEVER written to or loaded from plaintext settings.json.
    """
    assert "MOODLE_SESSION" in config._NEVER_PLAINTEXT_SECRET_ATTRS

    backing = {"blob": ""}

    def _read_blob() -> str:
        return backing["blob"]

    def _update_blob(mutator, expected_username: str) -> bool:
        assert expected_username
        new_val = mutator(backing["blob"])
        if len(new_val.encode("utf-16-le")) > 2048:
            return False
        backing["blob"] = new_val
        return True

    store = MoodleSessionStore(_read_blob, _update_blob)
    courses_session = PersistedSiteSession(
        cookie_name="MoodleSession",
        cookie_value="c" * 26,
        moodle_id_cookie="m" * 44,
        sesskey="k123456789",
        user_id=12345,
        saved_at=1764740000.0,
        secure=True,
        http_only=True,
        same_site="None",
    )
    thnn_session = PersistedSiteSession(
        cookie_name="MoodleSession",
        cookie_value="t" * 26,
        moodle_id_cookie="n" * 44,
        sesskey="z987654321",
        user_id=67890,
        saved_at=1764740010.0,
        secure=True,
        http_only=True,
        same_site="Lax",
    )

    assert (
        store.save_site_session("https://courses.ut.edu.vn", "2251120001", courses_session)
        is True
    )
    assert (
        store.save_site_session("https://thnn.ut.edu.vn", "2251120001", thnn_session)
        is True
    )
    # Compact 2-site envelope with MOODLEID1_ fits well below 2048 B UTF-16LE
    utf16_bytes = len(backing["blob"].encode("utf-16-le"))
    assert utf16_bytes <= 1024

    # Verify both sites round-trip cleanly and sibling site preserved
    loaded_c = store.load_site_session("https://courses.ut.edu.vn", "2251120001")
    loaded_t = store.load_site_session("https://thnn.ut.edu.vn", "2251120001")
    assert loaded_c is not None
    assert loaded_c.cookie_value == "c" * 26
    assert loaded_c.moodle_id_cookie == "m" * 44
    assert loaded_c.sesskey == "k123456789"
    assert loaded_c.user_id == 12345
    assert loaded_c.same_site == "None"
    assert loaded_t is not None
    assert loaded_t.cookie_value == "t" * 26
    assert loaded_t.moodle_id_cookie == "n" * 44
    assert loaded_t.same_site == "Lax"

    # Repr redacts secrets
    assert ("c" * 26) not in repr(loaded_c)
    assert ("m" * 44) not in repr(loaded_c)
    assert "k123456789" not in repr(loaded_c)

    # Owner mismatch returns None
    assert store.load_site_session("https://courses.ut.edu.vn", "other_student") is None

    # >2048 B UTF-16LE is refused cleanly and preserves prior blob
    prev_blob = backing["blob"]
    oversized = PersistedSiteSession(
        cookie_name="MoodleSession",
        cookie_value="x" * 1100,  # 2200+ bytes UTF-16LE
        sesskey="sk123",
        saved_at=1764740020.0,
    )
    assert (
        store.save_site_session("https://courses.ut.edu.vn", "2251120001", oversized)
        is False
    )
    assert backing["blob"] == prev_blob

    # Clearing one site preserves sibling site
    assert store.clear_site_session("https://courses.ut.edu.vn", "2251120001") is True
    assert store.load_site_session("https://courses.ut.edu.vn", "2251120001") is None
    assert store.load_site_session("https://thnn.ut.edu.vn", "2251120001") is not None

    # Zero-plaintext JSON guarantee on save_settings() AND load_settings()
    settings_path = tmp_path / "settings.json"
    monkeypatch.setattr(config, "CONFIG_FILE", settings_path)
    monkeypatch.setattr(config, "_HAS_KEYRING", False)
    monkeypatch.setattr(config, "_secret_backend", None)
    monkeypatch.setattr(config, "_secret_backend_factory", None)
    monkeypatch.setattr(config, "_requires_native_secret_backend", lambda: False)
    monkeypatch.setattr(config.settings, "UTH_USERNAME", "2251120001")
    monkeypatch.setattr(config.settings, "UTH_PASSWORD", "")
    monkeypatch.setattr(config.settings, "MOODLE_SESSION", prev_blob)

    assert config.save_settings() is True
    written_text = settings_path.read_text(encoding="utf-8")
    assert "MOODLE_SESSION" not in written_text
    assert ("c" * 26) not in written_text

    # Injecting MOODLE_SESSION into plaintext settings.json MUST be rejected by load_settings()
    raw_json = json.loads(written_text)
    raw_json["MOODLE_SESSION"] = prev_blob
    settings_path.write_text(json.dumps(raw_json), encoding="utf-8")
    loaded_settings = config.load_settings()
    assert loaded_settings.MOODLE_SESSION == ""


# ---------------------------------------------------------------------------
# 2. MoodleClient Auth, WsCapabilityGate, userid, persist=False & KeepAlive
# ---------------------------------------------------------------------------


def test_client_can_access_web_session_vs_can_authenticate_html_session_and_demo_mode(
    monkeypatch,
):
    monkeypatch.setattr(
        "core.client._verify_demo_credentials_cached",
        lambda u, p: str(u).strip().casefold() == DEMO_USERNAME and p == "demo-test-pw",
    )
    monkeypatch.setattr(settings, "UTH_USERNAME", DEMO_USERNAME)
    monkeypatch.setattr(settings, "UTH_PASSWORD", "demo-test-pw")
    monkeypatch.setattr(settings, "UTH_CREDENTIALS_ORIGIN", "")

    courses_demo = MoodleClient("https://courses.ut.edu.vn")
    assert courses_demo.can_access_web_session() is True
    assert courses_demo.can_authenticate_html_session() is False

    # Stamped live UTH SSO works on BOTH courses and thnn
    monkeypatch.setattr(settings, "UTH_USERNAME", "2251120001")
    monkeypatch.setattr(settings, "UTH_PASSWORD", "live-pass")
    monkeypatch.setattr(settings, "UTH_CREDENTIALS_ORIGIN", "https://courses.ut.edu.vn")
    assert MoodleClient("https://courses.ut.edu.vn").can_access_web_session() is True
    assert MoodleClient("https://thnn.ut.edu.vn").can_access_web_session() is True

    # Legacy unstamped "" works ONLY on courses, never on thnn
    monkeypatch.setattr(settings, "UTH_CREDENTIALS_ORIGIN", "")
    assert MoodleClient("https://courses.ut.edu.vn").can_access_web_session() is True
    assert MoodleClient("https://thnn.ut.edu.vn").can_access_web_session() is False


def test_client_login_falls_through_to_html_session_stamps_origin_and_isolates_persist_false(
    monkeypatch,
):
    monkeypatch.setattr(settings, "UTH_USERNAME", "old_user")
    monkeypatch.setattr(settings, "UTH_PASSWORD", "old_pass")
    monkeypatch.setattr(settings, "UTH_CREDENTIALS_ORIGIN", "")
    monkeypatch.setattr(settings, "MOODLE_WS_TOKEN", "stale-ws-token")
    monkeypatch.setattr(settings, "MOODLE_WS_TOKEN_ORIGIN", "https://courses.ut.edu.vn")
    monkeypatch.setattr(settings, "MOODLE_WS_TOKEN_USERNAME", "old_user")

    save_calls: list[bool] = []
    monkeypatch.setattr(config, "save_settings", lambda: save_calls.append(True) or True)

    saved_sessions: list[tuple[str, str, PersistedSiteSession]] = []

    class _FakeSessionStore:
        def load_site_session(self, origin: str, username: str):
            return None

        def save_site_session(self, origin: str, username: str, session: PersistedSiteSession) -> bool:
            saved_sessions.append((origin, username, session))
            return True

        def clear_site_session(self, origin: str, username: str) -> bool:
            return True

        def clear_all(self, username: str) -> bool:
            return True

    gate = WsCapabilityGate(default_disabled_origins=())
    client = MoodleClient(
        "https://courses.ut.edu.vn",
        ws_gate=gate,
        session_store=_FakeSessionStore(),
    )

    ws_post_calls: list[str] = []

    def _ws_disabled_post(url: str, data: dict, timeout: float = 15):
        ws_post_calls.append(url)
        return 200, {
            "error": "Web services must be enabled in Advanced features.",
            "errorcode": "enablewsdescription",
        }

    monkeypatch.setattr(client, "_post", _ws_disabled_post)

    def _fake_open_html(path: str, *, data=None, timeout: float = 20):
        del timeout
        tls_opener = getattr(client._get_open_session_meta_local(), "html_opener", None)
        if path == "/login/index.php" and data is None:
            return (
                "https://courses.ut.edu.vn/login/index.php",
                '<form><input name="logintoken" value="tok_42"/></form>',
            )
        if path == "/login/index.php" and data is not None:
            # Put MoodleSession + MOODLEID1_ into whichever jar the opener uses
            if tls_opener is not None:
                for h in getattr(tls_opener, "handlers", ()):
                    jar = getattr(h, "cookiejar", None)
                    if jar is not None:
                        jar.set_cookie(
                            _make_cookie("MoodleSession", "sess_live_42", same_site="None")
                        )
                        jar.set_cookie(
                            _make_cookie("MOODLEID1_", "mid_token_42", http_only=False)
                        )
            return (
                "https://courses.ut.edu.vn/my/courses.php",
                '<div data-user-id="42"><script>M.cfg={"sesskey":"skLive0042"};</script></div>',
            )
        raise AssertionError(f"Unexpected HTML path: {path}")

    monkeypatch.setattr(client, "_open_html", _fake_open_html)

    # 1. persist=True: WS returns enablewsdescription -> trips gate -> falls through to HTML login
    ok = client.login("2251120042", "secret-42", force=True, persist=True)
    assert ok is True
    assert len(ws_post_calls) == 1
    assert gate.is_ws_available("https://courses.ut.edu.vn") is False
    assert settings.UTH_USERNAME == "2251120042"
    assert settings.UTH_CREDENTIALS_ORIGIN == "https://courses.ut.edu.vn"
    assert settings.MOODLE_WS_TOKEN == ""
    assert settings.MOODLE_WS_TOKEN_ORIGIN == ""
    assert settings.MOODLE_WS_TOKEN_USERNAME == ""
    assert client.userid == 42
    assert len(save_calls) == 1
    assert len(saved_sessions) == 1
    assert saved_sessions[0][0] == "https://courses.ut.edu.vn"
    assert saved_sessions[0][1] == "2251120042"
    assert saved_sessions[0][2].cookie_value == "sess_live_42"
    assert saved_sessions[0][2].moodle_id_cookie == "mid_token_42"
    assert saved_sessions[0][2].sesskey == "skLive0042"
    assert saved_sessions[0][2].user_id == 42

    # 2. persist=False: uses ephemeral CookieJar + throwaway KeepAliveHTTPSHandler closed in finally:
    #    NEVER touches WS (gate is OPEN_DISABLED), client._cookie_jar, client._sesskey, or settings!
    created_ka_handlers: list[KeepAliveHTTPSHandler] = []
    real_ka_init = KeepAliveHTTPSHandler.__init__

    def _track_ka_init(self, *args, **kwargs):
        real_ka_init(self, *args, **kwargs)
        created_ka_handlers.append(self)

    monkeypatch.setattr(KeepAliveHTTPSHandler, "__init__", _track_ka_init)

    ok_probe = client.login("probe_user", "probe_pass", force=True, persist=False)
    assert ok_probe is True
    assert len(ws_post_calls) == 1  # Zero extra WS calls!
    assert settings.UTH_USERNAME == "2251120042"
    assert client._sesskey == "skLive0042"
    assert client._session_owner == "2251120042"
    assert client.userid == 42
    assert len(created_ka_handlers) == 1
    assert created_ka_handlers[0].is_closed is True

    # 3. persist=False MUST abort with quiz_session_active if QuizSessionLease is held!
    skey = quiz_session_key(COURSES_MOODLE_SITE, "probe_user")
    lease = acquire_quiz_session_lease(skey)
    try:
        assert client.login("probe_user", "probe_pass", force=True, persist=False) is False
        assert client.last_login_error == "quiz_session_active"
    finally:
        lease.release()


def test_userid_extraction_supports_m403_m405_mcfg_and_ajax_fallback(monkeypatch):
    # Direct HTML extraction patterns
    assert MoodleClient._extract_userid_from_html('<div data-user-id="42"></div>') == 42
    assert MoodleClient._extract_userid_from_html('<div data-userid="777"></div>') == 777
    assert MoodleClient._extract_userid_from_html('<script>M.cfg={"userId":901};</script>') == 901
    # Guest / unauthenticated IDs (0 and 1) MUST be ignored
    assert MoodleClient._extract_userid_from_html('<div data-user-id="0"></div>') is None
    assert MoodleClient._extract_userid_from_html('<div data-userid="1"></div>') is None

    # Fallback to core_session_time_remaining when HTML omits userid
    monkeypatch.setattr(settings, "UTH_USERNAME", "2251120099")
    monkeypatch.setattr(settings, "UTH_PASSWORD", "pw99")
    monkeypatch.setattr(config, "save_settings", lambda: True)
    gate = WsCapabilityGate(default_disabled_origins=frozenset({"https://courses.ut.edu.vn"}))
    client = MoodleClient("https://courses.ut.edu.vn", ws_gate=gate)

    def _open_without_uid(path: str, *, data=None, timeout: float = 20):
        del timeout
        tls_opener = getattr(client._get_open_session_meta_local(), "html_opener", None)
        if path == "/login/index.php" and data is None:
            return ("https://courses.ut.edu.vn/login/index.php", '<input name="logintoken" value="lt"/>')
        if path == "/login/index.php" and data is not None:
            for h in getattr(tls_opener, "handlers", ()):
                jar = getattr(h, "cookiejar", None)
                if jar is not None:
                    jar.set_cookie(_make_cookie("MoodleSession", "sess_99"))
            return ("https://courses.ut.edu.vn/my/", '"sesskey":"skFallback99"')
        raise AssertionError(path)

    monkeypatch.setattr(client, "_open_html", _open_without_uid)
    monkeypatch.setattr(
        client,
        "call_ajax_api",
        lambda fn, **_kw: {"error": False, "data": {"userid": 555, "timeremaining": 3600}}
        if fn == "core_session_time_remaining"
        else None,
    )

    assert client.login("2251120099", "pw99", force=True, persist=True) is True
    assert client.userid == 555


def test_client_keepalive_handler_mounted_and_reset_on_clear_account_switch_and_close(
    monkeypatch,
):
    monkeypatch.setattr(settings, "UTH_USERNAME", "user_a")
    client = MoodleClient("https://courses.ut.edu.vn", use_keep_alive=True)
    opener = client._ensure_html_opener()

    ka_handlers = [
        h for h in getattr(opener, "handlers", ()) if isinstance(h, KeepAliveHTTPSHandler)
    ]
    assert len(ka_handlers) == 1
    ka = ka_handlers[0]
    assert any(
        k.lower() == "user-agent" for k, _ in getattr(opener, "addheaders", ())
    )

    epoch0 = ka.pool_epoch
    client.clear_session()
    assert ka.pool_epoch == epoch0 + 1

    client._session_owner = "user_a"
    monkeypatch.setattr(settings, "UTH_USERNAME", "user_b")
    client._reset_session_if_account_changed()
    assert ka.pool_epoch == epoch0 + 2

    client.close()
    assert ka.is_closed is True


# ---------------------------------------------------------------------------
# 3. SingleFlight login_session & Anti-Kick Leases
# ---------------------------------------------------------------------------


def test_singleflight_login_session_coalesces_four_concurrent_expired_workers(
    monkeypatch,
):
    monkeypatch.setattr(settings, "UTH_USERNAME", "2251120001")
    monkeypatch.setattr(settings, "UTH_PASSWORD", "pw-singleflight")
    client = MoodleClient("https://courses.ut.edu.vn")
    client._session_generation = 1
    client._sesskey = "expired_sk"
    client._session_owner = "2251120001"
    client._cookie_jar.set_cookie(_make_cookie("MoodleSession", "expired_cookie"))

    login_post_count = 0
    post_lock = threading.Lock()

    def _fake_open_html(path: str, *, data=None, timeout: float = 20):
        nonlocal login_post_count
        del timeout
        tls_opener = getattr(client._get_open_session_meta_local(), "html_opener", None)
        if path == "/login/index.php" and data is None:
            return (
                "https://courses.ut.edu.vn/login/index.php",
                '<form><input name="logintoken" value="sf_tok"/></form>',
            )
        if path == "/login/index.php" and data is not None:
            with post_lock:
                login_post_count += 1
            time.sleep(0.08)
            for h in getattr(tls_opener, "handlers", ()):
                jar = getattr(h, "cookiejar", None)
                if jar is not None:
                    jar.set_cookie(_make_cookie("MoodleSession", "fresh_sf_cookie"))
            return ("https://courses.ut.edu.vn/my/", '"sesskey":"freshSfSk"')
        raise AssertionError(path)

    monkeypatch.setattr(client, "_open_html", _fake_open_html)

    barrier = threading.Barrier(4)
    results: list[bool] = []
    res_lock = threading.Lock()

    def _worker():
        barrier.wait()
        ok = client.login_session(stale_generation=1)
        with res_lock:
            results.append(ok)

    threads = [threading.Thread(target=_worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)

    assert results == [True, True, True, True]
    assert login_post_count == 1
    assert client._sesskey == "freshSfSk"

    # A 5th late caller still passing stale_generation=1 ALSO does 0 extra logins
    assert client.login_session(stale_generation=1) is True
    assert login_post_count == 1


def test_quiz_lease_guards_sesskey_clearing_and_interactive_lease_and_hook(monkeypatch):
    monkeypatch.setattr(settings, "UTH_USERNAME", "2251120001")
    monkeypatch.setattr(settings, "UTH_PASSWORD", "pw-lease")
    client = MoodleClient("https://courses.ut.edu.vn")
    client._sesskey = "live_quiz_sk"
    client._session_owner = "2251120001"
    client._cookie_jar.set_cookie(_make_cookie("MoodleSession", "live_quiz_cookie"))

    # Mock opener returning requirelogin error for call_ajax_api
    fake_opener = SimpleNamespace(
        open=lambda req, timeout=20: _FakeHttpResponse(
            req.full_url,
            json.dumps(
                [{"error": True, "exception": {"errorcode": "requireloginerror", "message": "Expired"}}]
            ).encode("utf-8"),
        )
    )
    client._html_opener = fake_opener

    skey = quiz_session_key(COURSES_MOODLE_SITE, "2251120001")
    lease = acquire_quiz_session_lease(skey)
    try:
        resp = client.call_ajax_api("core_session_time_remaining")
        assert isinstance(resp, dict) and resp.get("error") is True
        # MUST NOT clear _sesskey while QuizSessionLease is active!
        assert client._sesskey == "live_quiz_sk"

        # fetch_grade_report_html login redirect also MUST NOT clear _sesskey while leased!
        monkeypatch.setattr(
            client,
            "_open_html",
            lambda _path, **_kw: ("https://courses.ut.edu.vn/login/index.php", "<form/>"),
        )
        assert client.fetch_grade_report_html(101) is None
        assert client._sesskey == "live_quiz_sk"
    finally:
        lease.release()

    # InteractiveWebSessionLease refcount
    assert client.has_interactive_web_lease is False
    with client.acquire_interactive_web_lease():
        assert client.has_interactive_web_lease is True
        with client.acquire_interactive_web_lease():
            assert client.has_interactive_web_lease is True
        assert client.has_interactive_web_lease is True
    assert client.has_interactive_web_lease is False

    # on_session_refreshed hook fires on fresh login_session and unsubscribes cleanly
    refreshed: list[str] = []
    unsub = client.on_session_refreshed(refreshed.append)

    def _fresh_login_html(path: str, *, data=None, timeout: float = 20):
        del timeout
        tls_opener = getattr(client._get_open_session_meta_local(), "html_opener", None)
        if path == "/login/index.php" and data is None:
            return ("https://courses.ut.edu.vn/login/index.php", '<input name="logintoken" value="lt"/>')
        if path == "/login/index.php" and data is not None:
            for h in getattr(tls_opener, "handlers", ()):
                jar = getattr(h, "cookiejar", None)
                if jar is not None:
                    jar.set_cookie(_make_cookie("MoodleSession", "new_hook_cookie"))
            return ("https://courses.ut.edu.vn/my/", '"sesskey":"hookSk1"')
        raise AssertionError(path)

    monkeypatch.setattr(client, "_open_html", _fresh_login_html)
    assert client.login_session(force=True) is True
    assert refreshed == ["https://courses.ut.edu.vn"]

    unsub()
    assert client.login_session(force=True) is True
    assert refreshed == ["https://courses.ut.edu.vn"]


# ---------------------------------------------------------------------------
# 4. call_ajax_batch: Gzip, Mid-Batch Truncation Replay, sessionipnomatch2, Idempotency
# ---------------------------------------------------------------------------


def test_call_ajax_batch_sends_gzip_replays_mid_batch_truncation_and_handles_sessionipnomatch2(
    monkeypatch,
):
    monkeypatch.setattr(settings, "UTH_USERNAME", "2251120001")
    monkeypatch.setattr(settings, "UTH_PASSWORD", "pw-batch")
    client = MoodleClient("https://courses.ut.edu.vn")
    client._sesskey = "sk_batch_1"
    client._session_owner = "2251120001"
    client._cookie_jar.set_cookie(_make_cookie("MoodleSession", "batch_cookie_1"))

    seen_requests: list[tuple[str, dict[str, str], list[dict], bool]] = []
    call_step = {"n": 0}

    class _BatchFakeOpener:
        def open(self, req, timeout=20):
            del timeout
            headers = {k: v for k, v in req.header_items()}
            payload = json.loads(req.data.decode("utf-8"))
            idemp = bool(getattr(req, "_idempotent_keepalive_retry", False))
            seen_requests.append((req.full_url, headers, payload, idemp))
            call_step["n"] += 1
            step = call_step["n"]
            if step == 1:
                # Simulate Moodle break; truncation at index 2 (returns 3 items for 5-item batch)
                resp_data = [
                    {"index": 0, "error": False, "data": {"n": 0}},
                    {"index": 1, "error": False, "data": {"n": 1}},
                    {"index": 2, "error": True, "exception": {"errorcode": "dmlreadexception", "message": "fail2"}},
                ]
                return _FakeHttpResponse(
                    req.full_url,
                    json.dumps(resp_data).encode("utf-8"),
                    gzip_encode=True,
                )
            if step == 2:
                # Replay of remaining indices 3..4 sent as 0-based 0..1!
                assert [item["index"] for item in payload] == [0, 1]
                resp_data = [
                    {"index": 0, "error": False, "data": {"n": 3}},
                    {"index": 1, "error": False, "data": {"n": 4}},
                ]
                return _FakeHttpResponse(
                    req.full_url,
                    json.dumps(resp_data).encode("utf-8"),
                    gzip_encode=True,
                )
            if step == 3:
                # Simulate sessionipnomatch2 on IP switch
                resp_data = [
                    {
                        "index": 0,
                        "error": True,
                        "exception": {"errorcode": "sessionipnomatch2", "message": "IP changed"},
                    }
                ]
                return _FakeHttpResponse(
                    req.full_url, json.dumps(resp_data).encode("utf-8")
                )
            # Step 4: after SingleFlight relogin, succeeds
            resp_data = [{"index": 0, "error": False, "data": {"userid": 42, "timeremaining": 3600}}]
            return _FakeHttpResponse(
                req.full_url, json.dumps(resp_data).encode("utf-8"), gzip_encode=True
            )

    client._html_opener = _BatchFakeOpener()

    batch_calls = [
        ("core_session_time_remaining", {}),
        ("core_course_get_enrolled_courses_by_timeline_classification", {"classification": "allincludinghidden", "limit": 0, "offset": 0}),
        ("core_calendar_get_calendar_monthly_view", {"year": 2026, "month": 11}),
        ("core_calendar_get_calendar_monthly_view", {"year": 2026, "month": 12}),
        ("core_calendar_get_calendar_monthly_view", {"year": 2027, "month": 1}),
    ]
    assert all(m in IDEMPOTENT_READ_AJAX_METHODS for m, _ in batch_calls)

    results = client.call_ajax_batch(batch_calls)
    assert len(results) == 5
    assert [r["index"] for r in results] == [0, 1, 2, 3, 4]
    assert results[0]["data"] == {"n": 0}
    assert results[1]["data"] == {"n": 1}
    assert results[2]["error"] is True
    assert results[3]["data"] == {"n": 3}
    assert results[4]["data"] == {"n": 4}

    # Verify gzip header, omitted nosessionupdate=1, and _idempotent_keepalive_retry=True
    url0, headers0, payload0, idemp0 = seen_requests[0]
    assert headers0.get("Accept-encoding") == "gzip" or headers0.get("Accept-Encoding") == "gzip"
    assert "nosessionupdate=1" not in url0
    assert [item["index"] for item in payload0] == [0, 1, 2, 3, 4]
    assert idemp0 is True

    # Test sessionipnomatch2 triggers SingleFlight relogin once and retries cleanly
    relogin_calls: list[int | None] = []

    def _fake_relogin(*, force=False, stale_generation=None, **_kw):
        relogin_calls.append(stale_generation)
        client._sesskey = "sk_batch_2"
        client._session_generation += 1
        client._cookie_jar.set_cookie(_make_cookie("MoodleSession", "batch_cookie_2"))
        return True

    monkeypatch.setattr(client, "login_session", _fake_relogin)
    ip_res = client.call_ajax_batch([("core_session_time_remaining", {})])
    assert len(relogin_calls) == 1
    assert ip_res[0]["error"] is False
    assert ip_res[0]["data"]["userid"] == 42

    # Non-idempotent write RPC MUST set _idempotent_keepalive_retry = False
    seen_requests.clear()
    call_step["n"] = 10  # hits step 4 branch (returns OK)
    client.call_ajax_batch(
        [
            ("core_session_time_remaining", {}),
            ("core_completion_update_activity_completion_status_manually", {"cmid": 1, "completed": True}),
        ]
    )
    assert seen_requests[-1][3] is False


def test_call_ajax_batch_demo_mode_is_completely_offline(monkeypatch):
    monkeypatch.setattr(
        "core.client._verify_demo_credentials_cached",
        lambda u, p: str(u).strip().casefold() == DEMO_USERNAME and p == "demo-batch-pw",
    )
    monkeypatch.setattr(settings, "UTH_USERNAME", DEMO_USERNAME)
    monkeypatch.setattr(settings, "UTH_PASSWORD", "demo-batch-pw")

    client = MoodleClient("https://courses.ut.edu.vn")
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("Network forbidden in Demo Mode")),
    )
    res = client.call_ajax_batch([("core_session_time_remaining", {})])
    assert len(res) == 1
    assert res[0]["index"] == 0
    assert res[0].get("error") is False


def test_optimistic_persisted_session_hydration_runs_ajax_at_zero_login_rtt(monkeypatch):
    monkeypatch.setattr(settings, "UTH_USERNAME", "2251120077")
    monkeypatch.setattr(settings, "UTH_PASSWORD", "pw-hydrate")

    persisted = PersistedSiteSession(
        cookie_name="MoodleSession",
        cookie_value="persisted_cookie_77",
        moodle_id_cookie="persisted_mid_77",
        sesskey="persistedSk77",
        user_id=77,
        saved_at=time.time(),
        secure=True,
        http_only=True,
        same_site="None",
    )

    class _StubStore:
        def load_site_session(self, origin: str, username: str):
            return persisted if origin == "https://courses.ut.edu.vn" else None

        def save_site_session(self, origin: str, username: str, session: PersistedSiteSession) -> bool:
            return True

        def clear_site_session(self, origin: str, username: str) -> bool:
            return True

        def clear_all(self, username: str) -> bool:
            return True

    client = MoodleClient("https://courses.ut.edu.vn", session_store=_StubStore())
    monkeypatch.setattr(
        client,
        "login_session",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("Must not login on valid hydrated session")),
    )
    client._html_opener = SimpleNamespace(
        open=lambda req, timeout=20: _FakeHttpResponse(
            req.full_url,
            json.dumps([{"index": 0, "error": False, "data": {"userid": 77, "timeremaining": 3500}}]).encode("utf-8"),
        )
    )

    res = client.call_ajax_batch([("core_session_time_remaining", {})])
    assert res[0]["error"] is False
    assert client.userid == 77
    cookies = {c["name"]: c["value"] for c in client.get_session_cookies(ensure_login=False)}
    assert cookies["MoodleSession"] == "persisted_cookie_77"
    assert cookies["MOODLEID1_"] == "persisted_mid_77"


# ---------------------------------------------------------------------------
# 5. remove_assignment_submission Warm Reuse & Secret Log Scrubbing
# ---------------------------------------------------------------------------


def test_remove_submission_reuses_warm_session_and_logs_strip_sesskey_and_token(
    monkeypatch, caplog
):
    monkeypatch.setattr(settings, "UTH_USERNAME", "student_warm")
    monkeypatch.setattr(settings, "UTH_PASSWORD", "pw-warm")
    monkeypatch.setattr(settings, "UTH_CREDENTIALS_ORIGIN", "https://courses.ut.edu.vn")

    # Works on THNN too via can_access_web_session()!
    client = MoodleClient(THNN_MOODLE_SITE.origin)
    client._sesskey = "secretSk999"
    client._session_owner = "student_warm"
    client._cookie_jar.set_cookie(
        _make_cookie("MoodleSession", "warm_thnn_cookie", domain="thnn.ut.edu.vn")
    )

    login_post_count = 0
    seen_paths: list[tuple[str, str]] = []

    def _fake_open_html(path: str, *, data=None, timeout: float = 20):
        nonlocal login_post_count
        del timeout
        method = "POST" if data is not None else "GET"
        seen_paths.append((method, path))
        if "/login/index.php" in path and method == "POST":
            login_post_count += 1
        if "removesubmissionconfirm" in path:
            return (
                f"{THNN_MOODLE_SITE.origin}/mod/assign/view.php?id=55&action=removesubmissionconfirm",
                '<form method="post" action="/mod/assign/view.php">'
                '<input name="id" value="55">'
                '<input name="action" value="removesubmission">'
                '<input name="userid" value="42">'
                '<input name="sesskey" value="secretSk999">'
                "</form>",
            )
        return (f"{THNN_MOODLE_SITE.origin}/mod/assign/view.php?id=55", "<html>removed</html>")

    monkeypatch.setattr(client, "_open_html", _fake_open_html)

    assert client.remove_assignment_submission(55, expected_user_id=42) is True
    assert login_post_count == 0
    assert all("/login/index.php" not in p for _, p in seen_paths)

    # Log scrubbing: HTTPError & generic exception URLs containing sesskey= and token= MUST be redacted
    def _failing_opener_open(req, timeout=20):
        del timeout
        raise urllib.error.HTTPError(
            f"{THNN_MOODLE_SITE.origin}/lib/ajax/service.php?sesskey=secretSk999&token=secretTok777",
            500,
            "Server Error",
            Message(),
            io.BytesIO(b"err"),
        )

    client._html_opener = SimpleNamespace(open=_failing_opener_open)
    with caplog.at_level(logging.ERROR, logger="core.client"):
        assert client.call_ajax_api("core_session_time_remaining") is None

    log_output = caplog.text
    assert "secretSk999" not in log_output
    assert "secretTok777" not in log_output


# ---------------------------------------------------------------------------
# 6. Login Dialog Error Clarity & SettingsView Session-Aware Auth
# ---------------------------------------------------------------------------


def test_login_dialog_maps_distinct_error_messages():
    from gui.components.login_dialog import format_login_error_message

    maint_msg = format_login_error_message("maintenance")
    quiz_msg = format_login_error_message("quiz_session_active")
    net_msg = format_login_error_message("network_error")
    missing_msg = format_login_error_message("missing_credentials")
    srv_msg = format_login_error_message("server_error")
    invalid_msg = format_login_error_message("invalid_credentials")

    assert "bảo trì" in maint_msg.lower()
    assert "sai mã số sinh viên" not in maint_msg.lower()
    assert "quiz" in quiz_msg.lower() or "kiểm tra" in quiz_msg.lower()
    assert "sai mã số sinh viên" not in quiz_msg.lower()
    assert "kết nối" in net_msg.lower()
    assert "nhập đầy đủ" in missing_msg.lower()
    assert "sai mã số sinh viên" not in srv_msg.lower()
    assert "sai mã số sinh viên" in invalid_msg.lower()


def test_settings_view_session_auth_persisted_flag_and_connection_test_redacts_secrets(
    monkeypatch,
):
    import gui.components.settings_view as settings_view_module
    from gui.components.settings_view import SettingsView

    monkeypatch.setattr(settings, "UTH_USERNAME", "old_student")
    monkeypatch.setattr(settings, "UTH_PASSWORD", "old_pw")
    monkeypatch.setattr(settings, "UTH_CREDENTIALS_ORIGIN", "")
    monkeypatch.setattr(settings, "MOODLE_WS_TOKEN", "")
    monkeypatch.setattr(settings, "MOODLE_WS_TOKEN_ORIGIN", "")
    monkeypatch.setattr(settings, "MOODLE_WS_TOKEN_USERNAME", "")
    monkeypatch.setattr(settings_view_module, "save_settings", lambda: True)

    fake_client = SimpleNamespace(
        moodle_site_origin="https://courses.ut.edu.vn",
        userid=42,
        user_id=42,
        _sesskey="SUPER_SECRET_SESSKEY",
        _last_auth_mode="web_session",
        _last_login_error="",
        can_access_web_session=lambda: True,
        login=lambda username=None, password=None, force=False, persist=True: True,
    )
    orchestrator = SimpleNamespace(
        client=fake_client,
        is_logged_in=False,
        _userid_cache=None,
        get_cached_details_snapshot=lambda: {},
    )
    view = SettingsView.__new__(SettingsView)
    view._orchestrator = orchestrator
    view._username_field = SimpleNamespace(value="2251120042", disabled=False)
    view._password_field = SimpleNamespace(value="real-pw", disabled=False)
    view._test_login_btn = SimpleNamespace(disabled=False, text="", icon=None)
    view._test_loading_bar = SimpleNamespace(visible=False)
    view._test_login_status = SimpleNamespace(value="", color=None)
    view._baseline_snapshot = None
    view._demo_account_banner = SimpleNamespace(visible=False)
    view._safe_update = lambda *_a, **_k: None
    view._debug_info_text = SimpleNamespace(value="", color=None, update=Mock())
    done_event = threading.Event()

    def _sync_marshal(fn):
        fn()
        done_event.set()

    view._marshal_ui = _sync_marshal

    # 1. _handle_test_login under Non-WS (MOODLE_WS_TOKEN == "") marks logged in & stamps origin
    asyncio.run(view._handle_test_login(None))
    assert settings.UTH_USERNAME == "2251120042"
    assert settings.UTH_CREDENTIALS_ORIGIN == "https://courses.ut.edu.vn"
    assert orchestrator.is_logged_in is True

    # 2. _do_test_moodle_connection succeeds in Web Session mode and NEVER exposes sesskey/cookies
    view._do_test_moodle_connection()
    assert done_event.wait(timeout=3.0)
    output = view._debug_info_text.value
    assert "Kết nối Moodle OK" in output
    assert "Web Session" in output
    assert "42" in output
    assert "SUPER_SECRET_SESSKEY" not in output


# ---------------------------------------------------------------------------
# 7. Stage 1 Red-Team Regression Guards (#74 Findings #1-#4)
# ---------------------------------------------------------------------------


def test_explicit_wrong_password_never_bypasses_auth_or_overwrites_stored_password(
    monkeypatch,
):
    """Finding #1: client.login(active_user, 'WRONG_PW', force=False, persist=True)
    must verify against Moodle, return False, and never overwrite settings.UTH_PASSWORD.
    """
    monkeypatch.setattr(settings, "UTH_USERNAME", "student_active")
    monkeypatch.setattr(settings, "UTH_PASSWORD", "correct-pw")
    monkeypatch.setattr(settings, "UTH_CREDENTIALS_ORIGIN", "https://courses.ut.edu.vn")

    save_calls: list[bool] = []
    monkeypatch.setattr(config, "save_settings", lambda: save_calls.append(True) or True)

    gate = WsCapabilityGate(
        default_disabled_origins=frozenset({"https://courses.ut.edu.vn"})
    )
    client = MoodleClient("https://courses.ut.edu.vn", ws_gate=gate)
    client._sesskey = "alreadyActiveSk1"
    client._session_owner = "student_active"
    client._cookie_jar.set_cookie(_make_cookie("MoodleSession", "active_sess_cookie"))

    login_posts: list[dict[str, str]] = []

    def _reject_wrong_pw(path: str, *, data=None, timeout: float = 20):
        del timeout
        if path == "/login/index.php" and data is None:
            return (
                "https://courses.ut.edu.vn/login/index.php",
                '<form><input name="logintoken" value="lt_auth"/></form>',
            )
        if path == "/login/index.php" and data is not None:
            login_posts.append(dict(data))
            if data.get("password") == "correct-pw":
                return (
                    "https://courses.ut.edu.vn/my/",
                    '"sesskey":"verifiedSk2"',
                )
            return (
                "https://courses.ut.edu.vn/login/index.php",
                "<form>Invalid login</form>",
            )
        raise AssertionError(path)

    monkeypatch.setattr(client, "_open_html", _reject_wrong_pw)

    ok = client.login("student_active", "WRONG_PW", force=False, persist=True)
    assert ok is False
    assert len(login_posts) == 1
    assert login_posts[0]["password"] == "WRONG_PW"
    assert settings.UTH_PASSWORD == "correct-pw"
    assert save_calls == []

    # Direct login_session(active_user, 'WRONG_PW', force=False) also cannot short-circuit
    client._sesskey = "alreadyActiveSk1"
    client._session_owner = "student_active"
    client._cookie_jar.set_cookie(_make_cookie("MoodleSession", "active_sess_cookie"))
    assert client.login_session("student_active", "WRONG_PW", force=False) is False
    assert len(login_posts) == 2


def test_account_switch_clears_stale_moodle_session_before_save_settings(monkeypatch):
    """Finding #2: switching user_A -> user_B must clear settings.MOODLE_SESSION
    before save_settings() runs in both MoodleClient.login() and SettingsView._handle_test_login().
    """
    import gui.components.settings_view as settings_view_module
    from gui.components.settings_view import SettingsView

    # Part A: MoodleClient.login(persist=True) switching user_A -> user_B
    monkeypatch.setattr(settings, "UTH_USERNAME", "user_A")
    monkeypatch.setattr(settings, "UTH_PASSWORD", "pw_A")
    monkeypatch.setattr(settings, "MOODLE_SESSION", '{"v":1,"o":"user_a","s":{"courses":{"v":"staleA"}}}')

    session_at_save: list[str] = []
    monkeypatch.setattr(
        config,
        "save_settings",
        lambda: session_at_save.append(settings.MOODLE_SESSION) or True,
    )

    gate = WsCapabilityGate(
        default_disabled_origins=frozenset({"https://courses.ut.edu.vn"})
    )
    client = MoodleClient("https://courses.ut.edu.vn", ws_gate=gate)

    def _login_user_b(path: str, *, data=None, timeout: float = 20):
        del timeout
        tls_opener = getattr(client._get_open_session_meta_local(), "html_opener", None)
        if path == "/login/index.php" and data is None:
            return (
                "https://courses.ut.edu.vn/login/index.php",
                '<form><input name="logintoken" value="ltB"/></form>',
            )
        if path == "/login/index.php" and data is not None:
            for h in getattr(tls_opener, "handlers", ()):
                jar = getattr(h, "cookiejar", None)
                if jar is not None:
                    jar.set_cookie(_make_cookie("MoodleSession", "fresh_B_cookie"))
            return (
                "https://courses.ut.edu.vn/my/",
                '<div data-user-id="88">"sesskey":"skUserB88"</div>',
            )
        raise AssertionError(path)

    monkeypatch.setattr(client, "_open_html", _login_user_b)
    assert client.login("user_B", "pw_B", force=True, persist=True) is True
    assert session_at_save == [""]
    assert settings.UTH_USERNAME == "user_B"

    # Part B: SettingsView._handle_test_login() fallback switching user_A -> user_B
    monkeypatch.setattr(settings, "UTH_USERNAME", "user_A")
    monkeypatch.setattr(settings, "UTH_PASSWORD", "pw_A")
    monkeypatch.setattr(settings, "MOODLE_SESSION", '{"v":1,"o":"user_a","s":{"courses":{"v":"staleA"}}}')
    view_session_at_save: list[str] = []
    monkeypatch.setattr(
        settings_view_module,
        "save_settings",
        lambda: view_session_at_save.append(settings.MOODLE_SESSION) or True,
    )
    clear_session_mock = Mock()
    fake_client = SimpleNamespace(
        moodle_site_origin="https://courses.ut.edu.vn",
        can_access_web_session=lambda: True,
        clear_session=clear_session_mock,
        login=lambda username=None, password=None, force=False, persist=True: True,
    )
    view = SettingsView.__new__(SettingsView)
    view._orchestrator = SimpleNamespace(
        client=fake_client,
        is_logged_in=False,
        get_cached_details_snapshot=lambda: {},
    )
    view._username_field = SimpleNamespace(value="user_B", disabled=False)
    view._password_field = SimpleNamespace(value="pw_B", disabled=False)
    view._test_login_btn = SimpleNamespace(disabled=False, text="", icon=None)
    view._test_loading_bar = SimpleNamespace(visible=False)
    view._test_login_status = SimpleNamespace(value="", color=None)
    view._baseline_snapshot = None
    view._demo_account_banner = SimpleNamespace(visible=False)
    view._safe_update = lambda *_a, **_k: None

    asyncio.run(view._handle_test_login(None))
    assert view_session_at_save == [""]
    clear_session_mock.assert_called_once_with()


def test_remove_assignment_submission_returns_false_on_expired_or_confirm_post_redirect(
    monkeypatch,
):
    """Finding #3: remove_assignment_submission must not return True if Moodle redirects
    the confirm POST to /login/index.php or leaves action=removesubmissionconfirm.
    """
    monkeypatch.setattr(settings, "UTH_USERNAME", "student_rm")
    monkeypatch.setattr(settings, "UTH_PASSWORD", "pw-rm")
    monkeypatch.setattr(settings, "UTH_CREDENTIALS_ORIGIN", "https://courses.ut.edu.vn")

    client = MoodleClient(COURSES_MOODLE_SITE.origin)
    client._sesskey = "rmSk12345"
    client._session_owner = "student_rm"
    client._cookie_jar.set_cookie(_make_cookie("MoodleSession", "rm_cookie"))

    confirm_html = (
        '<form method="post" action="/mod/assign/view.php">'
        '<input name="id" value="55">'
        '<input name="action" value="removesubmission">'
        '<input name="userid" value="42">'
        '<input name="sesskey" value="rmSk12345">'
        "</form>"
    )
    post_outcome = {"url": f"{COURSES_MOODLE_SITE.origin}/login/index.php", "html": "<form/>"}

    def _fake_open_html(path: str, *, data=None, timeout: float = 20):
        del timeout
        if data is None and "removesubmissionconfirm" in path:
            return (f"{COURSES_MOODLE_SITE.origin}{path}", confirm_html)
        return (post_outcome["url"], post_outcome["html"])

    monkeypatch.setattr(client, "_open_html", _fake_open_html)

    # POST redirected to /login/index.php -> False
    assert client.remove_assignment_submission(55, expected_user_id=42) is False

    # POST stayed on removesubmissionconfirm -> False
    post_outcome["url"] = (
        f"{COURSES_MOODLE_SITE.origin}/mod/assign/view.php?id=55&action=removesubmissionconfirm"
    )
    assert client.remove_assignment_submission(55, expected_user_id=42) is False


def test_optimistic_hydration_cold_call_ajax_api_foreign_origin_and_extended_scrubbing(
    monkeypatch, caplog
):
    """Finding #4: cold call_ajax_api hydrates at 0 login RTT; session_store rejects foreign
    origins; _scrub_url_secrets redacts MoodleSession and %3d-encoded tokens + debug logs.
    """
    from core.client import _scrub_url_secrets

    # 4b: foreign origin rejected by MoodleSessionStore
    backing = {"blob": ""}
    store = MoodleSessionStore(
        lambda: backing["blob"],
        lambda mut, _u: backing.__setitem__("blob", mut(backing["blob"])) or True,
    )
    foreign_sess = PersistedSiteSession(
        cookie_name="MoodleSession",
        cookie_value="evil_val",
        sesskey="evilSk",
        saved_at=1764740000.0,
    )
    assert (
        store.save_site_session("https://evil.example.com", "2251120001", foreign_sess)
        is False
    )
    assert store.load_site_session("https://evil.example.com", "2251120001") is None
    assert backing["blob"] == ""

    # 4a: cold call_ajax_api hydrates from SessionStorePort with 0 login_session() calls
    monkeypatch.setattr(settings, "UTH_USERNAME", "2251120088")
    monkeypatch.setattr(settings, "UTH_PASSWORD", "pw-cold-ajax")
    persisted = PersistedSiteSession(
        cookie_name="MoodleSession",
        cookie_value="cold_ajax_cookie_88",
        sesskey="coldAjaxSk88",
        user_id=88,
        saved_at=time.time(),
    )
    assert (
        store.save_site_session("https://courses.ut.edu.vn", "2251120088", persisted)
        is True
    )
    client = MoodleClient("https://courses.ut.edu.vn", session_store=store)
    monkeypatch.setattr(
        client,
        "login_session",
        lambda *_a, **_k: (_ for _ in ()).throw(
            AssertionError("Cold call_ajax_api must not login when persisted session exists")
        ),
    )
    client._html_opener = SimpleNamespace(
        open=lambda req, timeout=20: _FakeHttpResponse(
            req.full_url,
            json.dumps(
                [
                    {
                        "index": 0,
                        "error": True,
                        "exception": {
                            "errorcode": "requireloginerror",
                            "message": "bad MoodleSession=leakCookie88 wantsurl=x%3Fsesskey%3DleakSk88%26ok%3D1",
                        },
                        "message": "token%3DleakTok88",
                    }
                ]
            ).encode("utf-8"),
        )
    )

    # 4c: debug log from call_ajax_api session error scrubs MoodleSession & %3D tokens
    with caplog.at_level(logging.DEBUG, logger="core.client"):
        resp = client.call_ajax_api("core_session_time_remaining")
    assert isinstance(resp, dict) and resp.get("error") is True
    assert "leakCookie88" not in caplog.text
    assert "leakSk88" not in caplog.text
    assert "leakTok88" not in caplog.text

    scrubbed = _scrub_url_secrets(
        "Cookie: MoodleSession=abc123; url=https://courses.ut.edu.vn/x?wantsurl=a%3Fsesskey%3DmySk99%26token%3DmyTok77"
    )
    assert "abc123" not in scrubbed
    assert "mySk99" not in scrubbed
    assert "myTok77" not in scrubbed
    assert "%26" in scrubbed
