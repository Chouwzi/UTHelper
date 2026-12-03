"""TDD tests for Task 1: Pure DI ports, KeepAliveHTTPSHandler, and WsCapabilityGate."""

from __future__ import annotations

import gzip
import http.client
import io
import json
import selectors
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from core.client import _read_html_response_bytes
from core.moodle.capability_gate import (
    AMBIGUOUS_DISABLED_TTL_SECONDS,
    DEFINITE_DISABLED_TTL_SECONDS,
    WsCapabilityGate,
    normalize_origin,
)
from core.moodle.keepalive_handler import (
    IDEMPOTENT_READ_AJAX_METHODS,
    KeepAliveHTTPSHandler,
    is_idempotent_ajax_batch,
)
from core.moodle.ports import (
    ClockPort,
    FormSubmitOutcome,
    MoodleTransportPort,
    PersistedSiteSession,
    PublicSiteConfig,
    SessionStorePort,
    SubmissionGatewayPort,
    UploadProgressEvent,
    WsCapabilityPort,
)


class _FakeClock:
    def __init__(self, epoch: float = 1_764_740_000.0, mono: float = 100.0) -> None:
        self._epoch = epoch
        self._mono = mono

    def now_epoch(self) -> float:
        return self._epoch

    def monotonic(self) -> float:
        return self._mono

    def advance(self, seconds: float) -> None:
        self._epoch += seconds
        self._mono += seconds


class _FakeSocket:
    def __init__(self, initial_timeout: float | None = None) -> None:
        self.timeouts: list[float | None] = []
        if initial_timeout is not None:
            self.timeouts.append(initial_timeout)
        self.pending_bytes = 0
        self.closed = False
        self.fail_settimeout = False

    def settimeout(self, value: float | None) -> None:
        if self.fail_settimeout:
            raise OSError("socket already closed")
        self.timeouts.append(value)

    def pending(self) -> int:
        return self.pending_bytes

    def close(self) -> None:
        self.closed = True


class _FakeHTTPResponse:
    def __init__(
        self,
        body: bytes = b"ok",
        *,
        status: int = 200,
        reason: str = "OK",
        headers: dict[str, str] | None = None,
        will_close: bool = False,
        version: int = 11,
        chunked: bool = False,
        method: str = "GET",
        require_eof_drain: bool = False,
        truncate_at: int | None = None,
        read_error: Exception | None = None,
    ) -> None:
        self.status = status
        self.reason = reason
        self.headers = Message()
        for key, val in (headers or {}).items():
            self.headers[key] = val
        self.will_close = will_close
        self.version = version
        self.chunked = chunked
        self._method = method
        self._body = body
        self._pos = 0
        self._closed = False
        self._require_eof_drain = require_eof_drain
        self._truncate_at = truncate_at
        self._read_error = read_error
        self.length: int | None = None if chunked else len(body)
        self.chunk_left: int | None = len(body) if chunked else None

    def isclosed(self) -> bool:
        return self._closed

    def info(self) -> Message:
        return self.headers

    def read(self, amt: int | None = None) -> bytes:
        if self._read_error is not None:
            raise self._read_error
        if self._closed:
            return b""
        if self._method == "HEAD":
            self._closed = True
            self.length = 0
            return b""
        end = len(self._body) if amt is None or amt < 0 else min(len(self._body), self._pos + amt)
        if self._truncate_at is not None:
            end = min(end, self._truncate_at)
        chunk = self._body[self._pos : end]
        self._pos = end
        if self._truncate_at is not None and self._pos >= self._truncate_at and not chunk:
            # Simulates unexpected EOF before Content-Length or final 0\r\n\r\n chunk.
            self._closed = True
            return b""
        if not self.chunked and self.length is not None:
            self.length = max(0, len(self._body) - self._pos)
            if self.length == 0:
                self._closed = True
        elif self.chunked:
            remaining = len(self._body) - self._pos
            if remaining > 0:
                self.chunk_left = remaining
            elif self._require_eof_drain:
                if not chunk:
                    # Consuming final 0\r\n\r\n terminator
                    self.chunk_left = None
                    self._closed = True
                else:
                    # Gzip payload finished, but 0\r\n\r\n trailer not yet drained
                    self.chunk_left = 0
            else:
                self.chunk_left = None
                self._closed = True
        return chunk

    def close(self) -> None:
        self._closed = True


class _FakeHTTPSConnection:
    def __init__(
        self,
        host: str,
        *,
        timeout: float = 15.0,
        context: Any = None,
        blocksize: int = 8192,
        responses: list[Any] | None = None,
        request_errors: list[Exception | None] | None = None,
        response_errors: list[Exception | None] | None = None,
    ) -> None:
        self.host = host
        self.timeout = timeout
        self.context = context
        self.blocksize = blocksize
        self.sock: _FakeSocket | None = _FakeSocket(initial_timeout=timeout)
        self.debuglevel = 0
        self.requests: list[tuple[str, str, Any, dict[str, str], bool]] = []
        self._responses = list(responses or [])
        self._request_errors = list(request_errors or [])
        self._response_errors = list(response_errors or [])
        self.closed = False

    def set_debuglevel(self, level: int) -> None:
        self.debuglevel = level

    def request(
        self,
        method: str,
        url: str,
        body: Any = None,
        headers: dict[str, str] | None = None,
        *,
        encode_chunked: bool = False,
    ) -> None:
        self.requests.append((method, url, body, dict(headers or {}), encode_chunked))
        if self._request_errors:
            err = self._request_errors.pop(0)
            if err is not None:
                raise err

    def getresponse(self) -> _FakeHTTPResponse:
        if self._response_errors:
            err = self._response_errors.pop(0)
            if err is not None:
                raise err
        if self._responses:
            return self._responses.pop(0)
        return _FakeHTTPResponse()

    def close(self) -> None:
        self.closed = True
        if self.sock is not None:
            self.sock.close()
            self.sock = None


class _IdleSelector:
    """Fake selectors.DefaultSelector controllable per test."""

    calls = 0
    return_events: list[Any] = []

    def __enter__(self) -> "_IdleSelector":
        type(self).calls += 1
        return self

    def __exit__(self, *_args: Any) -> bool:
        return False

    def register(self, fileobj: Any, events: int, data: Any = None) -> None:
        self._registered = (fileobj, events, data)

    def select(self, timeout: float | None = None) -> list[Any]:
        del timeout
        return list(type(self).return_events)


def test_ports_protocols_and_dtos_are_pure_stdlib(tmp_path: Path) -> None:
    session = PersistedSiteSession(
        cookie_value="sess123",
        moodle_id_cookie="mid456",
        sesskey="sk789",
        user_id=42,
        saved_at=100.0,
    )
    outcome = FormSubmitOutcome(ok=True, status=303, location="/mod/assign/view.php?id=10", redirected=True)
    progress = UploadProgressEvent(file_index=1, total_files=2, sent_bytes=65536, total_bytes=131072, speed_bps=1024.0)
    pub = PublicSiteConfig(origin="https://courses.ut.edu.vn", enable_web_services=False)

    assert session.cookie_name == "MoodleSession"
    session_repr = repr(session)
    assert "sess123" not in session_repr
    assert "mid456" not in session_repr
    assert "sk789" not in session_repr
    import core.moodle as moodle_pkg

    assert "PersistedSiteSession" in moodle_pkg.__all__
    assert outcome.redirected is True
    assert progress.sent_bytes == 65536
    assert pub.enable_web_services is False

    gate = WsCapabilityGate(state_path=tmp_path / "ws_capabilities.json", clock=_FakeClock())
    assert isinstance(gate, WsCapabilityPort)
    assert isinstance(_FakeClock(), ClockPort)
    for proto in (MoodleTransportPort, SessionStorePort, WsCapabilityPort, SubmissionGatewayPort, ClockPort):
        assert hasattr(proto, "__protocol_attrs__") or getattr(proto, "_is_protocol", False)


def test_borrow_updates_underlying_ssl_socket_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    _IdleSelector.calls = 0
    _IdleSelector.return_events = []
    monkeypatch.setattr(selectors, "DefaultSelector", _IdleSelector)

    created: list[_FakeHTTPSConnection] = []

    def factory(host: str, *, timeout: float, context: Any, blocksize: int) -> _FakeHTTPSConnection:
        conn = _FakeHTTPSConnection(
            host,
            timeout=timeout,
            context=context,
            blocksize=blocksize,
            responses=[_FakeHTTPResponse(b"first"), _FakeHTTPResponse(b"second")],
        )
        created.append(conn)
        return conn

    handler = KeepAliveHTTPSHandler(connection_factory=factory)
    opener = urllib.request.build_opener(handler)

    req1 = urllib.request.Request("https://courses.ut.edu.vn/my/")
    with opener.open(req1, timeout=2.5) as resp1:
        assert resp1.read() == b"first"

    assert len(created) == 1
    sock = created[0].sock
    assert sock is not None

    req2 = urllib.request.Request("https://courses.ut.edu.vn/repository/repository_ajax.php")
    with opener.open(req2, timeout=60.0) as resp2:
        assert resp2.read() == b"second"

    assert len(created) == 1
    assert created[0].timeout == 60.0
    assert sock.timeouts == [2.5, 60.0]

    # Borrowing with default timeout resets the socket timeout instead of leaving 60.0s stale.
    created[0]._responses.append(_FakeHTTPResponse(b"third"))
    with opener.open(urllib.request.Request("https://courses.ut.edu.vn/my/")) as resp_default:
        assert resp_default.read() == b"third"
    assert len(created) == 1
    assert sock.timeouts == [2.5, 60.0, socket.getdefaulttimeout()]

    # If settimeout raises OSError on a dead warm socket, borrow discards it and dials fresh.
    sock.fail_settimeout = True
    req3 = urllib.request.Request("https://courses.ut.edu.vn/my/")
    with opener.open(req3, timeout=15.0) as resp3:
        assert resp3.read() == b"first"
    assert len(created) == 2
    assert created[0].closed is True
    handler.close()


def test_chunked_gzip_drains_eof_before_pool_return(monkeypatch: pytest.MonkeyPatch) -> None:
    _IdleSelector.calls = 0
    _IdleSelector.return_events = []
    monkeypatch.setattr(selectors, "DefaultSelector", _IdleSelector)

    html_bytes = b"<html><body>Moodle 4.3 chunked gzip page</body></html>"
    gz_bytes = gzip.compress(html_bytes)

    created: list[_FakeHTTPSConnection] = []

    def factory(host: str, *, timeout: float, context: Any, blocksize: int) -> _FakeHTTPSConnection:
        conn = _FakeHTTPSConnection(
            host,
            timeout=timeout,
            context=context,
            blocksize=blocksize,
            responses=[
                _FakeHTTPResponse(
                    gz_bytes,
                    headers={"Content-Encoding": "gzip", "Content-Type": "text/html"},
                    chunked=True,
                    require_eof_drain=True,
                ),
                _FakeHTTPResponse(b"<html>second</html>"),
            ],
        )
        created.append(conn)
        return conn

    handler = KeepAliveHTTPSHandler(connection_factory=factory)
    opener = urllib.request.build_opener(handler)

    with opener.open(urllib.request.Request("https://courses.ut.edu.vn/course/view.php?id=10"), timeout=15.0) as resp:
        decoded = _read_html_response_bytes(resp, max_bytes=1024 * 1024)
        assert decoded == html_bytes
        assert resp._resp.isclosed() is True
        assert resp._resp.chunk_left is None

    # The exact same warm connection must be reused for the next request.
    with opener.open(urllib.request.Request("https://courses.ut.edu.vn/course/view.php?id=11"), timeout=15.0) as resp2:
        assert resp2.read() == b"<html>second</html>"

    assert len(created) == 1
    handler.close()


def test_can_reuse_rejects_http_400_and_epoch_mismatch_and_uses_default_selector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _IdleSelector.calls = 0
    _IdleSelector.return_events = []
    monkeypatch.setattr(selectors, "DefaultSelector", _IdleSelector)

    def _forbid_select(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("select.select must not be called; use selectors.DefaultSelector")

    import select as _select_mod

    monkeypatch.setattr(_select_mod, "select", _forbid_select)

    created: list[_FakeHTTPSConnection] = []
    queued_responses = [
        _FakeHTTPResponse(b"Forbidden body", status=403, reason="Forbidden"),
        _FakeHTTPResponse(b"in-flight before reset", status=200),
        _FakeHTTPResponse(b"post-reset fresh", status=200),
    ]

    def factory(host: str, *, timeout: float, context: Any, blocksize: int) -> _FakeHTTPSConnection:
        conn = _FakeHTTPSConnection(
            host,
            timeout=timeout,
            context=context,
            blocksize=blocksize,
            responses=[queued_responses.pop(0)],
        )
        created.append(conn)
        return conn

    handler = KeepAliveHTTPSHandler(connection_factory=factory)
    opener = urllib.request.build_opener(handler)

    # 1. HTTP >= 400 closes socket unconditionally (never pooled).
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        opener.open(urllib.request.Request("https://courses.ut.edu.vn/blocked"), timeout=10.0)
    exc_info.value.close()
    assert created[0].closed is True
    assert sum(q.qsize() for q in handler._pools.values()) == 0

    # 2. reset_pool() increments pool_epoch so an in-flight response cannot return its socket to the pool.
    epoch_before = handler.pool_epoch
    resp_inflight = opener.open(urllib.request.Request("https://courses.ut.edu.vn/my/"), timeout=10.0)
    handler.reset_pool()
    assert handler.pool_epoch == epoch_before + 1
    assert resp_inflight.read() == b"in-flight before reset"
    resp_inflight.close()
    assert created[1].closed is True
    assert sum(q.qsize() for q in handler._pools.values()) == 0

    # 3. Subsequent request dials fresh socket, and idle check uses DefaultSelector.
    with opener.open(urllib.request.Request("https://courses.ut.edu.vn/my/"), timeout=10.0) as resp_new:
        assert resp_new.read() == b"post-reset fresh"
    assert sum(q.qsize() for q in handler._pools.values()) == 1

    # Simulate readable idle socket (e.g. server FIN/RST) -> selector discards before sending 1 byte.
    _IdleSelector.return_events = [(object(), selectors.EVENT_READ)]
    queued_responses.append(_FakeHTTPResponse(b"fresh after fin", status=200))
    with opener.open(urllib.request.Request("https://courses.ut.edu.vn/my/"), timeout=10.0) as resp_after_fin:
        assert resp_after_fin.read() == b"fresh after fin"
    assert _IdleSelector.calls >= 1
    assert created[2].closed is True
    assert len(created) == 4
    handler.close()


def test_timeout_error_and_mutation_post_never_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    _IdleSelector.calls = 0
    _IdleSelector.return_events = []
    monkeypatch.setattr(selectors, "DefaultSelector", _IdleSelector)

    def _run_case(
        req: urllib.request.Request,
        warm_err: Exception,
    ) -> tuple[int, bytes | None, Exception | None]:
        attempts = 0

        def factory(host: str, *, timeout: float, context: Any, blocksize: int) -> _FakeHTTPSConnection:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                # Seed warm connection on request #0, then fail on request #1.
                return _FakeHTTPSConnection(
                    host,
                    timeout=timeout,
                    context=context,
                    blocksize=blocksize,
                    responses=[_FakeHTTPResponse(b"seed")],
                    response_errors=[None, warm_err],
                )
            return _FakeHTTPSConnection(
                host,
                timeout=timeout,
                context=context,
                blocksize=blocksize,
                responses=[_FakeHTTPResponse(b"recovered")],
            )

        handler = KeepAliveHTTPSHandler(connection_factory=factory)
        opener = urllib.request.build_opener(handler)
        try:
            with opener.open(urllib.request.Request("https://courses.ut.edu.vn/seed"), timeout=10.0) as seed:
                assert seed.read() == b"seed"
            attempts_before = attempts
            # Next call reuses warm connection; count total attempts on the target request.
            target_calls = 0
            orig_factory = handler._connection_factory

            def counting_factory(*args: Any, **kwargs: Any) -> _FakeHTTPSConnection:
                nonlocal target_calls
                target_calls += 1
                return orig_factory(*args, **kwargs)

            handler._connection_factory = counting_factory
            try:
                with opener.open(req, timeout=10.0) as resp:
                    return 1 + target_calls, resp.read(), None
            except Exception as exc:
                return 1 + target_calls, None, exc
            finally:
                assert attempts_before == 1
        finally:
            handler.close()

    # 1. TimeoutError on warm GET -> NEVER retries (1 attempt total).
    t_attempts, _, t_exc = _run_case(
        urllib.request.Request("https://courses.ut.edu.vn/my/"),
        TimeoutError("timed out"),
    )
    assert t_attempts == 1
    assert isinstance(t_exc, (TimeoutError, urllib.error.URLError))

    # 2. ConnectionResetError on mutation POST -> NEVER retries (1 attempt total).
    mut_req = urllib.request.Request(
        "https://courses.ut.edu.vn/mod/assign/view.php",
        data=b"action=savesubmission&id=1",
        method="POST",
    )
    m_attempts, _, m_exc = _run_case(mut_req, ConnectionResetError("reset"))
    assert m_attempts == 1
    assert m_exc is not None

    # 3. AJAX POST containing a non-allowlisted mutation -> NEVER retries even if flag mistakenly set!
    bad_ajax_payload = json.dumps(
        [{"index": 0, "methodname": "core_completion_update_activity_completion_status_manually", "args": {}}]
    ).encode("utf-8")
    bad_ajax_req = urllib.request.Request(
        "https://courses.ut.edu.vn/lib/ajax/service.php?sesskey=abc",
        data=bad_ajax_payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    bad_ajax_req._idempotent_keepalive_retry = True  # type: ignore[attr-defined]
    b_attempts, _, b_exc = _run_case(bad_ajax_req, http.client.RemoteDisconnected("closed"))
    assert b_attempts == 1
    assert b_exc is not None

    # 4. Warm GET with ConnectionResetError -> retries EXACTLY ONCE on fresh cold socket (2 attempts).
    g_attempts, g_body, g_exc = _run_case(
        urllib.request.Request("https://courses.ut.edu.vn/course/view.php?id=5"),
        ConnectionResetError("reset"),
    )
    assert g_attempts == 2
    assert g_exc is None
    assert g_body == b"recovered"

    # 5. Warm POST /lib/ajax/service.php with 100% allowlisted IDEMPOTENT_READ_AJAX_METHODS -> retries ONCE (2 attempts).
    good_ajax_payload = json.dumps(
        [
            {"index": 0, "methodname": "core_session_time_remaining", "args": {}},
            {"index": 1, "methodname": "core_course_get_updates_since", "args": {"courseid": 10, "since": 0}},
        ]
    ).encode("utf-8")
    good_ajax_req = urllib.request.Request(
        "https://courses.ut.edu.vn/lib/ajax/service.php?sesskey=abc",
        data=good_ajax_payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    good_ajax_req._idempotent_keepalive_retry = True  # type: ignore[attr-defined]
    a_attempts, a_body, a_exc = _run_case(good_ajax_req, http.client.RemoteDisconnected("closed"))
    assert a_attempts == 2
    assert a_exc is None
    assert a_body == b"recovered"

    # 6. io.IOBase streaming body -> NEVER retries.
    stream_req = urllib.request.Request(
        "https://courses.ut.edu.vn/lib/ajax/service.php?sesskey=abc",
        data=io.BytesIO(good_ajax_payload),
        headers={"Content-Type": "application/json", "Content-Length": str(len(good_ajax_payload))},
        method="POST",
    )
    stream_req._idempotent_keepalive_retry = True  # type: ignore[attr-defined]
    s_attempts, _, s_exc = _run_case(stream_req, BrokenPipeError("broken"))
    assert s_attempts == 1
    assert s_exc is not None

    assert "tool_mobile_get_public_config" in IDEMPOTENT_READ_AJAX_METHODS
    assert "core_completion_update_activity_completion_status_manually" not in IDEMPOTENT_READ_AJAX_METHODS
    assert is_idempotent_ajax_batch(["core_session_time_remaining", "core_courseformat_get_state"]) is True
    assert is_idempotent_ajax_batch(["core_session_time_remaining", "mod_assign_save_submission"]) is False
    assert is_idempotent_ajax_batch([]) is False


def test_keepalive_handler_preserves_stdlib_ssl_context_headers_and_64k_blocksize(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _IdleSelector.calls = 0
    _IdleSelector.return_events = []
    monkeypatch.setattr(selectors, "DefaultSelector", _IdleSelector)

    created: list[_FakeHTTPSConnection] = []

    def factory(host: str, *, timeout: float, context: Any, blocksize: int) -> _FakeHTTPSConnection:
        conn = _FakeHTTPSConnection(
            host,
            timeout=timeout,
            context=context,
            blocksize=blocksize,
            responses=[_FakeHTTPResponse(b"ok")],
        )
        created.append(conn)
        return conn

    handler = KeepAliveHTTPSHandler(connection_factory=factory)
    assert handler._debuglevel == 0
    assert isinstance(handler._context, ssl.SSLContext)
    assert handler._context.verify_mode == ssl.CERT_REQUIRED
    assert handler._context.check_hostname is True

    opener = urllib.request.build_opener(handler)
    req = urllib.request.Request(
        "https://courses.ut.edu.vn/login/index.php",
        data=b"username=a&password=b",
        headers={"User-Agent": "TestUA", "Accept-Encoding": "gzip"},
        method="POST",
    )
    with opener.open(req, timeout=15.0) as resp:
        assert resp.read() == b"ok"

    assert len(created) == 1
    assert created[0].blocksize == 65536
    _, _, _, sent_headers, _ = created[0].requests[0]
    assert sent_headers["Content-Type"] == "application/x-www-form-urlencoded"
    assert sent_headers["User-Agent"] == "TestUA"
    assert sent_headers["Accept-Encoding"] == "gzip"
    assert sent_headers["Connection"] == "keep-alive"
    handler.close()


def test_ws_capability_gate_trips_and_probes_tool_mobile_get_public_config(tmp_path: Path) -> None:
    clock = _FakeClock()
    state_file = tmp_path / "ws_capabilities.json"
    gate = WsCapabilityGate(state_path=state_file, clock=clock)

    assert normalize_origin("https://COURSES.UT.EDU.VN/my/?x=1") == "https://courses.ut.edu.vn"
    # THNN defaults to OPEN_DISABLED; Courses starts CLOSED.
    assert gate.is_ws_available("https://thnn.ut.edu.vn") is False
    assert gate.is_ws_available("https://courses.ut.edu.vn") is True

    # Definite WS-disabled error trips 6h TTL and persists non-secret metadata.
    gate.record_ws_disabled("https://courses.ut.edu.vn", "enablewsdescription")
    assert gate.is_ws_available("https://courses.ut.edu.vn") is False
    assert gate.should_probe_half_open("https://courses.ut.edu.vn") is False
    assert state_file.exists()

    # Reload from disk preserves OPEN_DISABLED state.
    reloaded = WsCapabilityGate(state_path=state_file, clock=clock)
    assert reloaded.is_ws_available("https://courses.ut.edu.vn") is False

    # Ambiguous 403 uses 15m TTL.
    reloaded.record_ws_disabled("https://other.ut.edu.vn", "ambiguous_403")
    assert reloaded.is_ws_available("https://other.ut.edu.vn") is False
    clock.advance(AMBIGUOUS_DISABLED_TTL_SECONDS + 1.0)
    assert reloaded.should_probe_half_open("https://other.ut.edu.vn") is True
    assert reloaded.should_probe_half_open("https://courses.ut.edu.vn") is False

    # Advance past 6h TTL -> courses enters HALF_OPEN.
    clock.advance(DEFINITE_DISABLED_TTL_SECONDS)
    assert reloaded.is_ws_available("https://courses.ut.edu.vn") is False
    assert reloaded.should_probe_half_open("https://courses.ut.edu.vn") is True

    # SingleFlight HALF_OPEN probe calls tool_mobile_get_public_config on service-nologin.php.
    probe_calls: list[tuple[str, list[dict[str, Any]]]] = []
    barrier = threading.Barrier(2)

    def post_nologin_disabled(url: str, payload: list[dict[str, Any]]) -> list[dict[str, Any]]:
        probe_calls.append((url, payload))
        time.sleep(0.05)
        return [
            {
                "error": False,
                "data": {
                    "enablewebservices": 0,
                    "enablemobilewebservice": 0,
                    "maintenanceenabled": 0,
                    "sitename": "UTH Courses",
                    "lang": "vi",
                },
            }
        ]

    results: list[PublicSiteConfig | None] = []

    def worker() -> None:
        barrier.wait()
        results.append(reloaded.probe_public_config("https://courses.ut.edu.vn", post_nologin_disabled))

    t1 = threading.Thread(target=worker)
    t2 = threading.Thread(target=worker)
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    assert len(probe_calls) == 1
    assert probe_calls[0][0].startswith("https://courses.ut.edu.vn/lib/ajax/service-nologin.php")
    assert probe_calls[0][1] == [{"index": 0, "methodname": "tool_mobile_get_public_config", "args": {}}]
    assert len(results) == 2
    assert all(r is not None and r.enable_web_services is False for r in results)
    assert reloaded.is_ws_available("https://courses.ut.edu.vn") is False
    assert reloaded.should_probe_half_open("https://courses.ut.edu.vn") is False

    # When server later re-enables web services, probe restores CLOSED state.
    clock.advance(DEFINITE_DISABLED_TTL_SECONDS + 1.0)
    pub_enabled = reloaded.probe_public_config(
        "https://courses.ut.edu.vn",
        lambda _url, _payload: [{"error": False, "data": {"enablewebservices": 1, "maintenanceenabled": 0}}],
    )
    assert pub_enabled is not None and pub_enabled.enable_web_services is True
    assert reloaded.is_ws_available("https://courses.ut.edu.vn") is True


def test_warm_retry_forces_fresh_cold_socket_even_with_two_dead_pooled_sockets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _IdleSelector.calls = 0
    _IdleSelector.return_events = []
    monkeypatch.setattr(selectors, "DefaultSelector", _IdleSelector)

    created: list[_FakeHTTPSConnection] = []

    def factory(host: str, *, timeout: float, context: Any, blocksize: int) -> _FakeHTTPSConnection:
        conn = _FakeHTTPSConnection(
            host,
            timeout=timeout,
            context=context,
            blocksize=blocksize,
            responses=[_FakeHTTPResponse(b"fresh-cold-ok")],
        )
        created.append(conn)
        return conn

    handler = KeepAliveHTTPSHandler(connection_factory=factory)
    pool_key = ("courses.ut.edu.vn", 443)
    dead_warm_1 = _FakeHTTPSConnection(
        "courses.ut.edu.vn",
        response_errors=[http.client.RemoteDisconnected("stale #1")],
    )
    dead_warm_2 = _FakeHTTPSConnection(
        "courses.ut.edu.vn",
        response_errors=[http.client.RemoteDisconnected("stale #2")],
    )
    # Seed 2 dead warm sockets in the pool (simulating mass expiry after sleep/wake or Wi-Fi roam).
    handler._return_conn(pool_key, dead_warm_2, handler.pool_epoch)
    handler._return_conn(pool_key, dead_warm_1, handler.pool_epoch)

    opener = urllib.request.build_opener(handler)
    with opener.open(urllib.request.Request("https://courses.ut.edu.vn/my/"), timeout=10.0) as resp:
        assert resp.read() == b"fresh-cold-ok"

    # Attempt 0 hit dead_warm_1; Attempt 1 MUST dial fresh cold socket (NOT dead_warm_2).
    assert dead_warm_1.closed is True
    assert len(dead_warm_2.requests) == 0
    assert len(created) == 1
    handler.close()


def test_can_reuse_rejects_1xx_status_and_capability_gate_rejects_userinfo_and_nan(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _IdleSelector.calls = 0
    _IdleSelector.return_events = []
    monkeypatch.setattr(selectors, "DefaultSelector", _IdleSelector)

    # 1. Keep-Alive rejects 1xx statuses (e.g. 101 Switching Protocols).
    conn_101 = _FakeHTTPSConnection(
        "courses.ut.edu.vn",
        responses=[_FakeHTTPResponse(b"", status=101, reason="Switching Protocols")],
    )
    handler = KeepAliveHTTPSHandler(connection_factory=lambda *a, **kw: conn_101)
    resp_101 = handler.https_open(urllib.request.Request("https://courses.ut.edu.vn/ws"))
    resp_101.read()
    resp_101.close()
    assert conn_101.closed is True
    assert sum(q.qsize() for q in handler._pools.values()) == 0
    handler.close()

    # 2. normalize_origin rejects userinfo, invalid ports, and control chars; strips default ports.
    assert normalize_origin("https://user:secret@courses.ut.edu.vn/login") == ""
    assert normalize_origin("https://courses.ut.edu.vn:99999/") == ""
    assert normalize_origin("https://courses.ut.edu.vn:bad/") == ""
    assert normalize_origin("https://COURSES.UT.EDU.VN:443/my/") == "https://courses.ut.edu.vn"
    assert normalize_origin("https://courses.ut.edu.vn:8443/my/") == "https://courses.ut.edu.vn:8443"

    # 3. Corrupt ws_capabilities.json with Infinity/NaN retry_after_epoch must be ignored (not brick WS forever).
    corrupt_state = tmp_path / "ws_capabilities.json"
    corrupt_state.write_text(
        '{"version":1,"entries":{"https://courses.ut.edu.vn":'
        '{"state":"OPEN_DISABLED","reason":"x","updated_at":1.0,"retry_after_epoch":Infinity}}}',
        encoding="utf-8",
    )
    gate = WsCapabilityGate(state_path=corrupt_state, clock=_FakeClock())
    assert gate.is_ws_available("https://courses.ut.edu.vn") is True

