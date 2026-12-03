"""TDD tests for Task 5: FD-pinned streaming multipart upload & non-redirect form submit."""

from __future__ import annotations

from email.message import Message
import http.client
import os
from pathlib import Path
import selectors
import threading
import urllib.error
import urllib.request
from typing import Any

import pytest

from config import settings
from core.client import MoodleClient
from core.moodle.keepalive_handler import KeepAliveHTTPSHandler
from core.moodle.ports import FormSubmitOutcome, MoodleTransportPort
from core.moodle.submission_web_gateway import (
    UploadCancelledError,
    _MultipartStreamReader,
)


class _FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, dt: float) -> None:
        self.now += dt


class _IdleSelector:
    def __enter__(self) -> "_IdleSelector":
        return self

    def __exit__(self, *_args: Any) -> bool:
        return False

    def register(self, *_args: Any, **_kwargs: Any) -> None:
        pass

    def select(self, timeout: float | None = None) -> list[Any]:
        del timeout
        return []


class _FakeSocket:
    def __init__(self, timeout: float | None = None) -> None:
        self.timeout = timeout
        self.closed = False
        self.sent_chunks: list[bytes] = []

    def settimeout(self, value: float | None) -> None:
        self.timeout = value

    def pending(self) -> int:
        return 0

    def sendall(self, data: bytes) -> None:
        self.sent_chunks.append(bytes(data))

    def close(self) -> None:
        self.closed = True


class _FakeHTTPResponse:
    def __init__(
        self,
        body: bytes = b"{}",
        *,
        status: int = 200,
        reason: str = "OK",
        headers: dict[str, str] | None = None,
        will_close: bool = False,
        version: int = 11,
        method: str = "POST",
    ) -> None:
        self.status = status
        self.reason = reason
        self.headers = Message()
        for k, v in (headers or {}).items():
            self.headers[k] = v
        self.will_close = will_close
        self.version = version
        self._method = method
        self._body = body
        self._pos = 0
        self._closed = False
        self.chunked = False
        self.length: int | None = len(body)

    def isclosed(self) -> bool:
        return self._closed

    def read(self, amt: int | None = None) -> bytes:
        if self._closed:
            return b""
        if amt is None or amt < 0:
            chunk = self._body[self._pos :]
            self._pos = len(self._body)
            self.length = 0
            self._closed = True
            return chunk
        chunk = self._body[self._pos : self._pos + amt]
        self._pos += len(chunk)
        self.length = max(0, len(self._body) - self._pos)
        if self._pos >= len(self._body):
            self._closed = True
        return chunk

    def close(self) -> None:
        self._closed = True


class _StreamingFakeHTTPSConnection:
    """Fake HTTPSConnection that streams file-like request bodies at blocksize chunks."""

    def __init__(
        self,
        host: str,
        *,
        timeout: float = 30.0,
        context: Any = None,
        blocksize: int = 65536,
        responses: list[_FakeHTTPResponse | Exception] | None = None,
    ) -> None:
        self.host = host
        self.timeout = timeout
        self.context = context
        self.blocksize = blocksize
        self.sock: _FakeSocket | None = _FakeSocket(timeout=timeout)
        self.closed = False
        self.requests: list[tuple[str, str, dict[str, str], bool, bytes]] = []
        self._responses = list(responses or [_FakeHTTPResponse(b'{"id": 1}')])

    def set_debuglevel(self, level: int) -> None:
        del level

    def request(
        self,
        method: str,
        url: str,
        body: Any = None,
        headers: dict[str, str] | None = None,
        *,
        encode_chunked: bool = False,
    ) -> None:
        collected = bytearray()
        if body is not None:
            if hasattr(body, "read"):
                while True:
                    chunk = body.read(self.blocksize)
                    if not chunk:
                        break
                    collected.extend(chunk)
                    if self.sock is not None:
                        self.sock.sendall(chunk)
            elif isinstance(body, (bytes, bytearray)):
                collected.extend(body)
                if self.sock is not None:
                    self.sock.sendall(bytes(body))
        self.requests.append((method, url, dict(headers or {}), encode_chunked, bytes(collected)))

    def getresponse(self) -> _FakeHTTPResponse:
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    def close(self) -> None:
        self.closed = True
        if self.sock is not None:
            self.sock.close()
            self.sock = None


def test_multipart_stream_reader_pins_fd_escapes_headers_supports_repeated_fields_and_tracks_speed(
    tmp_path: Path,
) -> None:
    payload = b"A" * 70_000 + b"B" * 70_000  # > 128 KiB -> multiple 64 KiB reads
    src = tmp_path / "report.pdf"
    src.write_bytes(payload)

    clock = _FakeClock(start=10.0)
    progress_events: list[tuple[int, int, float]] = []

    def on_progress(sent: int, total: int, speed_bps: float) -> None:
        progress_events.append((sent, total, speed_bps))

    reader = _MultipartStreamReader(
        fields=[
            ("action", "upload"),
            ("accepted_types[]", ".pdf"),
            ("accepted_types[]", ".docx"),
            ('weird\r\n"field\\', "val1"),
        ],
        file_field='repo_upload_file\r\n\x00',
        filename='Báo "cáo" \\test\r\n\x00.pdf',
        source_path=src,
        raw_bytes=None,
        content_type="application/pdf\r\nX-Injected: evil",
        cancel_event=None,
        on_progress=on_progress,
        clock=clock,
    )

    # Read in 64 KiB slices advancing clock between chunks.
    chunks: list[bytes] = []
    with reader:
        while True:
            clock.advance(0.1)
            chunk = reader.read(65536)
            if not chunk:
                break
            assert len(chunk) <= 65536
            chunks.append(chunk)

    collected = b"".join(chunks)
    assert reader.content_length == len(collected)
    assert len(chunks) >= 3  # Strictly streamed in <=64 KiB pieces
    assert b'name="accepted_types[]"\r\n\r\n.pdf\r\n' in collected
    assert b'name="accepted_types[]"\r\n\r\n.docx\r\n' in collected
    # Header injection stripped and quotes/backslashes escaped
    assert b"X-Injected" not in collected or b"\r\nX-Injected:" not in collected
    assert b'name="repo_upload_file"' in collected
    assert b'filename="B\xc3\xa1o \\"c\xc3\xa1o\\" \\\\test.pdf"' in collected
    assert b"\x00" not in collected.split(b"\r\n\r\n", 5)[0]
    assert payload in collected

    # Progress events monotonically increase and end at 100% with positive EWMA speed
    assert len(progress_events) >= 2
    assert progress_events[-1][0] == len(payload)
    assert progress_events[-1][1] == len(payload)
    assert progress_events[-1][2] > 0.0
    for prev, nxt in zip(progress_events, progress_events[1:]):
        assert nxt[0] >= prev[0]


def test_multipart_stream_reader_aborts_on_zero_byte_truncation_or_cancel_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. 0-byte file rejected pre-open / at init
    empty_file = tmp_path / "empty.txt"
    empty_file.write_bytes(b"")
    with pytest.raises(ValueError, match="0-byte|empty|Empty"):
        _MultipartStreamReader(
            fields=[],
            file_field="repo_upload_file",
            filename="empty.txt",
            source_path=empty_file,
            raw_bytes=None,
            content_type="text/plain",
            cancel_event=None,
            on_progress=None,
        )

    # 2. 0-byte raw_bytes rejected
    with pytest.raises(ValueError, match="0-byte|empty|Empty"):
        _MultipartStreamReader(
            fields=[],
            file_field="repo_upload_file",
            filename="empty.txt",
            source_path=None,
            raw_bytes=b"",
            content_type="text/plain",
            cancel_event=None,
            on_progress=None,
        )

    # 3. Non-regular file (directory) rejected
    with pytest.raises(OSError):
        _MultipartStreamReader(
            fields=[],
            file_field="repo_upload_file",
            filename="dir",
            source_path=tmp_path,
            raw_bytes=None,
            content_type="application/octet-stream",
            cancel_event=None,
            on_progress=None,
        )

    # 4. Mid-read truncation raises OSError
    trunc_file = tmp_path / "trunc.bin"
    trunc_file.write_bytes(b"X" * 131072)
    reader_trunc = _MultipartStreamReader(
        fields=[("k", "v")],
        file_field="repo_upload_file",
        filename="trunc.bin",
        source_path=trunc_file,
        raw_bytes=None,
        content_type="application/octet-stream",
        cancel_event=None,
        on_progress=None,
    )
    try:
        first = reader_trunc.read(65536)
        assert len(first) == 65536
        # Truncate underlying file on disk mid-stream
        with trunc_file.open("r+b") as fh:
            fh.truncate(10)
        with pytest.raises(OSError, match="truncat"):
            while reader_trunc.read(65536):
                pass
    finally:
        reader_trunc.close()

    # 5. Mid-read growth raises OSError
    grow_file = tmp_path / "grow.bin"
    grow_file.write_bytes(b"Y" * 1000)
    reader_grow = _MultipartStreamReader(
        fields=[],
        file_field="repo_upload_file",
        filename="grow.bin",
        source_path=grow_file,
        raw_bytes=None,
        content_type="application/octet-stream",
        cancel_event=None,
        on_progress=None,
    )
    try:
        with grow_file.open("ab") as fh:
            fh.write(b"EXTRA_BYTES")
        with pytest.raises(OSError, match="grew|size"):
            while reader_grow.read(65536):
                pass
    finally:
        reader_grow.close()

    # 6. cancel_event raises UploadCancelledError & closes socket WITHOUT pooling it
    monkeypatch.setattr(selectors, "DefaultSelector", _IdleSelector)
    big_file = tmp_path / "cancel.bin"
    big_file.write_bytes(b"Z" * 200_000)
    cancel_event = threading.Event()

    created_conns: list[_StreamingFakeHTTPSConnection] = []

    def conn_factory(
        host: str, *, timeout: float, context: Any, blocksize: int
    ) -> _StreamingFakeHTTPSConnection:
        conn = _StreamingFakeHTTPSConnection(
            host,
            timeout=timeout,
            context=context,
            blocksize=blocksize,
            responses=[_FakeHTTPResponse(b'{"id": 99}')],
        )
        created_conns.append(conn)
        return conn

    def cancel_after_first_chunk(sent: int, total: int, speed: float) -> None:
        del total, speed
        if sent > 0:
            cancel_event.set()

    handler = KeepAliveHTTPSHandler(connection_factory=conn_factory)
    opener = urllib.request.build_opener(handler)

    reader_cancel = _MultipartStreamReader(
        fields=[("action", "upload")],
        file_field="repo_upload_file",
        filename="cancel.bin",
        source_path=big_file,
        raw_bytes=None,
        content_type="application/octet-stream",
        cancel_event=cancel_event,
        on_progress=cancel_after_first_chunk,
    )
    req = urllib.request.Request(
        "https://courses.ut.edu.vn/repository/repository_ajax.php?action=upload",
        data=reader_cancel,
        method="POST",
        headers={
            "Content-Type": f"multipart/form-data; boundary={reader_cancel.boundary}",
            "Content-Length": str(reader_cancel.content_length),
        },
    )
    with pytest.raises(UploadCancelledError):
        opener.open(req, timeout=60.0)
    reader_cancel.close()

    assert len(created_conns) == 1
    assert created_conns[0].closed is True
    pool_q = handler._pools.get(("courses.ut.edu.vn", 443))
    socket_pooled = pool_q is not None and not pool_q.empty()
    assert socket_pooled is False


def test_post_session_multipart_explicit_content_length_no_retry_and_demo_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(selectors, "DefaultSelector", _IdleSelector)
    monkeypatch.setattr(settings, "UTH_USERNAME", "2251120001")
    monkeypatch.setattr(settings, "UTH_PASSWORD", "secret")
    monkeypatch.setattr(settings, "UTH_CREDENTIALS_ORIGIN", "https://courses.ut.edu.vn")

    client = MoodleClient("https://courses.ut.edu.vn")
    client._sesskey = "sk_test_123"
    client._session_owner = "2251120001"

    created_conns: list[_StreamingFakeHTTPSConnection] = []

    def conn_factory(
        host: str, *, timeout: float, context: Any, blocksize: int
    ) -> _StreamingFakeHTTPSConnection:
        conn = _StreamingFakeHTTPSConnection(
            host,
            timeout=timeout,
            context=context,
            blocksize=blocksize,
            responses=[
                _FakeHTTPResponse(
                    b'{"url":"https://courses.ut.edu.vn/draftfile.php/1/a.pdf","id":777,"file":"a.pdf"}',
                    status=200,
                    headers={"Content-Type": "application/json"},
                )
            ],
        )
        created_conns.append(conn)
        return conn

    client._keep_alive_handler = KeepAliveHTTPSHandler(connection_factory=conn_factory)
    client._html_opener = None

    sample = tmp_path / "a.pdf"
    sample.write_bytes(b"%PDF-1.4\nhello world\n")

    res = client.post_session_multipart(
        "/repository/repository_ajax.php?action=upload",
        [("action", "upload"), ("sesskey", "sk_test_123"), ("title", "")],
        "repo_upload_file",
        "a.pdf",
        source_path=sample,
        content_type="application/pdf",
        timeout=90.0,
    )
    assert res["id"] == 777
    assert len(created_conns) == 1
    method, selector, hdrs, encode_chunked, wire_body = created_conns[0].requests[0]
    assert method == "POST"
    assert selector == "/repository/repository_ajax.php?action=upload"
    assert encode_chunked is False
    assert "Transfer-Encoding" not in hdrs
    assert int(hdrs["Content-Length"]) == len(wire_body)
    assert b"%PDF-1.4\nhello world\n" in wire_body

    # Warm socket reset on consumed stream MUST NEVER auto-retry (1 attempt only!)
    reset_conns: list[_StreamingFakeHTTPSConnection] = []

    def reset_factory(
        host: str, *, timeout: float, context: Any, blocksize: int
    ) -> _StreamingFakeHTTPSConnection:
        conn = _StreamingFakeHTTPSConnection(
            host,
            timeout=timeout,
            context=context,
            blocksize=blocksize,
            responses=[ConnectionResetError("peer reset mid-upload")],
        )
        reset_conns.append(conn)
        return conn

    ka_reset = KeepAliveHTTPSHandler(connection_factory=reset_factory)
    # Seed a warm connection into pool
    warm_conn = reset_factory("courses.ut.edu.vn", timeout=30.0, context=None, blocksize=65536)
    ka_reset._return_conn(("courses.ut.edu.vn", 443), warm_conn, ka_reset.pool_epoch)
    client._keep_alive_handler = ka_reset
    client._html_opener = None

    with pytest.raises((ConnectionResetError, urllib.error.URLError)):
        client.post_session_multipart(
            "/repository/repository_ajax.php?action=upload",
            [("action", "upload")],
            "repo_upload_file",
            "b.pdf",
            file_bytes=b"pdf-bytes",
        )
    assert len(reset_conns) == 1  # Zero retry on consumed stream!

    # Demo mode fails closed with zero network sockets
    monkeypatch.setattr(settings, "UTH_USERNAME", "uthelper_demo")
    demo_res = client.post_session_multipart(
        "/repository/repository_ajax.php?action=upload",
        [("action", "upload")],
        "repo_upload_file",
        "demo.pdf",
        raw_bytes=b"demo",
    )
    assert demo_res.get("errorcode") == "demo_read_only"


def test_post_session_form_no_redirect_distinguishes_303_from_http_200_form_rerender(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(selectors, "DefaultSelector", _IdleSelector)
    monkeypatch.setattr(settings, "UTH_USERNAME", "2251120001")
    monkeypatch.setattr(settings, "UTH_PASSWORD", "secret")
    monkeypatch.setattr(settings, "UTH_CREDENTIALS_ORIGIN", "https://courses.ut.edu.vn")

    client = MoodleClient("https://courses.ut.edu.vn")
    client._sesskey = "sk_form_999"
    client._session_owner = "2251120001"

    responses: list[_FakeHTTPResponse] = [
        _FakeHTTPResponse(
            b"",
            status=303,
            reason="See Other",
            headers={
                "Location": "https://courses.ut.edu.vn/mod/assign/view.php?id=10",
                "Content-Type": "text/html; charset=utf-8",
            },
        ),
        _FakeHTTPResponse(
            b'<html><body><form id="mform1" class="mform"><div class="invalid-feedback">submissionmodified</div></form></body></html>',
            status=200,
            reason="OK",
            headers={"Content-Type": "text/html; charset=utf-8"},
        ),
        _FakeHTTPResponse(
            b"",
            status=303,
            reason="See Other",
            headers={"Location": "https://attacker.invalid/steal"},
        ),
    ]
    created_conns: list[_StreamingFakeHTTPSConnection] = []

    def conn_factory(
        host: str, *, timeout: float, context: Any, blocksize: int
    ) -> _StreamingFakeHTTPSConnection:
        conn = _StreamingFakeHTTPSConnection(
            host,
            timeout=timeout,
            context=context,
            blocksize=blocksize,
            responses=responses,
        )
        created_conns.append(conn)
        return conn

    client._keep_alive_handler = KeepAliveHTTPSHandler(connection_factory=conn_factory)
    client._html_opener = None

    outcome_303 = client.post_session_form_no_redirect(
        "/mod/assign/view.php",
        [("id", "10"), ("action", "savesubmission"), ("sesskey", "sk_form_999")],
    )
    assert isinstance(outcome_303, FormSubmitOutcome)
    assert outcome_303.ok is True
    assert outcome_303.status == 303
    assert outcome_303.status_code == 303
    assert outcome_303.redirected is True
    assert outcome_303.is_redirect_303 is True
    assert outcome_303.location == "https://courses.ut.edu.vn/mod/assign/view.php?id=10"

    outcome_200 = client.post_session_form_no_redirect(
        "/mod/assign/view.php",
        [("id", "10"), ("action", "savesubmission"), ("sesskey", "sk_form_999")],
    )
    assert outcome_200.ok is False
    assert outcome_200.status == 200
    assert outcome_200.status_code == 200
    assert outcome_200.redirected is False
    assert outcome_200.is_redirect_303 is False
    assert "mform1" in outcome_200.html
    assert outcome_200.body_html == outcome_200.html

    # Keep-Alive socket was reused across both requests!
    assert len(created_conns) == 1

    # Off-origin 303 rejected
    outcome_off = client.post_session_form_no_redirect(
        "/mod/assign/view.php",
        [("id", "10"), ("action", "savesubmission")],
    )
    assert outcome_off.ok is False
    assert outcome_off.error_code == "off_origin_redirect"

    # Demo mode fails closed offline
    monkeypatch.setattr(settings, "UTH_USERNAME", "uthelper_demo")
    demo_out = client.post_session_form_no_redirect(
        "/mod/assign/view.php",
        [("id", "10"), ("action", "savesubmission")],
    )
    assert demo_out.ok is False
    assert demo_out.error_code == "demo_read_only"
    assert demo_out.is_redirect_303 is False
    assert isinstance(client, MoodleTransportPort)


def test_multipart_reader_opens_source_path_exactly_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "pinned.bin"
    target.write_bytes(b"1234567890" * 1000)

    real_open = os.open
    open_calls: list[str] = []

    def tracking_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        open_calls.append(os.fspath(path))
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", tracking_open)
    reader = _MultipartStreamReader(
        fields=[("k", "v")],
        file_field="repo_upload_file",
        filename="pinned.bin",
        source_path=target,
    )
    with reader:
        data = reader.read()
    assert len(open_calls) == 1
    assert len(data) == reader.content_length
