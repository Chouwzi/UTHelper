import gzip
import http.client
import io
import json
import os
import re
import threading
import time
import zlib
from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from http.cookiejar import Cookie, CookieJar
from html.parser import HTMLParser
from pathlib import Path
import urllib.parse
import urllib.request
import urllib.error
from dataclasses import dataclass
from email.message import Message
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Optional
from config import settings
from core.demo_sandbox import (
    DEMO_USER_ID,
    get_demo_file_bytes,
    handle_demo_ajax_call,
    handle_demo_ws_call,
    is_demo_account,
    normalize_demo_username,
    render_demo_grade_report_html,
    render_demo_session_html,
    verify_demo_credentials_cached,
)
from core.maintenance import (
    MaintenanceNotice,
    UthMaintenanceError,
    detect_uth_maintenance,
    read_bounded_error_body,
)
from core.moodle.capability_gate import (
    DEFINITE_DISABLED_REASONS,
    WsCapabilityGate,
)
from core.moodle.keepalive_handler import (
    KeepAliveHTTPSHandler,
    is_idempotent_ajax_batch,
)
from core.moodle.ports import (
    FormSubmitOutcome,
    PersistedSiteSession,
    SessionStorePort,
    WsCapabilityPort,
)
from core.moodle.session_store import MoodleSessionStore
from core.moodle.submission_web_gateway import (
    UploadCancelledError,
    _MultipartStreamReader,
)
from core.moodle.web_sync_adapter import normalize_pluginfile_url
from core.moodle_sites import (
    COURSES_MOODLE_SITE,
    MoodleSite,
    moodle_site_from_origin,
    moodle_site_from_url,
)
from core.quiz_player import (
    QuizSessionLease,
    _begin_quiz_session_login,
    _end_quiz_session_login,
    _is_quiz_session_leased,
    quiz_session_key,
)
import logging
import sys as _sys

logger = logging.getLogger(__name__)

_SECRET_QUERY_PARAM_RE = re.compile(
    r"(?i)(?:^|(?<=[^a-z0-9_])|(?<=%3f)|(?<=%26)|(?<=%3b))(sesskey|wstoken|token|logintoken|moodlesession)(=|%3d)((?:(?!%26)[^&\s'\"<>#;])+)"
)


def _scrub_url_secrets(value: object) -> str:
    """Redact sensitive Moodle query/cookie tokens (sesskey/token/wstoken/logintoken/MoodleSession) from logs."""
    return _SECRET_QUERY_PARAM_RE.sub(r"\1\2<redacted>", str(value))


@dataclass
class _InflightLogin:
    """SingleFlight coordination record for coalescing concurrent HTML logins."""

    user_norm: str
    require_sesskey: bool
    pre_gen: int
    event: threading.Event
    result: bool = False
    error: str = ""


class _MoodleHtmlFormParser(HTMLParser):
    """Collect ordinary HTML forms without retaining page text or scripts."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.forms: list[dict[str, object]] = []
        self.inputs: dict[str, str] = {}
        self._current: dict[str, object] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]):
        attributes = {name.lower(): value or "" for name, value in attrs}
        if tag.lower() == "form":
            self._current = {
                "method": attributes.get("method", "get").lower(),
                "action": attributes.get("action", ""),
                "inputs": {},
            }
            self.forms.append(self._current)
        elif tag.lower() == "input":
            name = attributes.get("name", "")
            if not name:
                return
            value = attributes.get("value", "")
            self.inputs[name] = value
            if self._current is not None:
                current_inputs = self._current["inputs"]
                if isinstance(current_inputs, dict):
                    current_inputs[name] = value

    def handle_endtag(self, tag: str):
        if tag.lower() == "form":
            self._current = None


_OPEN_SESSION_REDIRECT_STATE = threading.local()


def _headers_have_set_cookie(headers: Any) -> bool:
    if headers is None:
        return False
    if hasattr(headers, "get_all"):
        values = headers.get_all("Set-Cookie")
        if values:
            return True
    if hasattr(headers, "items"):
        for key, val in headers.items():
            if str(key).lower() == "set-cookie" and val:
                return True
    elif hasattr(headers, "get"):
        if headers.get("Set-Cookie") or headers.get("set-cookie"):
            return True
    return False


class _SameMoodleOriginRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, origin: str):
        super().__init__()
        self.origin = origin

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if _headers_have_set_cookie(headers):
            _OPEN_SESSION_REDIRECT_STATE.has_set_cookie = True
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is None:
            return None
        parsed = urllib.parse.urlsplit(redirected.full_url)
        if f"{parsed.scheme.lower()}://{parsed.netloc.lower()}" != self.origin:
            raise urllib.error.HTTPError(
                redirected.full_url, code, "Untrusted Moodle redirect", headers, fp
            )
        return redirected


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Return 3xx responses directly without following redirects (preserves 303 vs 200)."""

    def http_error_301(self, req, fp, code, msg, headers):
        del req, code, msg, headers
        return fp

    http_error_302 = http_error_303 = http_error_307 = http_error_308 = http_error_301


def _normalize_draft_filepath(filepath: str) -> str:
    """Return a Moodle draft path with exactly one leading and trailing slash."""
    parts = str(filepath or "").replace("\\", "/").strip("/")
    return f"/{parts}/" if parts else "/"


def _is_same_moodle_origin_url(url: str, origin: str) -> bool:
    """Validate an http/https URL has no control/whitespace chars and matches ``origin``."""
    if not origin or not isinstance(url, str):
        return False
    raw = url.strip()
    if not raw or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        return False
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return False
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}" == origin.rstrip("/").lower()


def _stream_bounded_response(
    response,
    write_fn: Callable[[bytes], Any],
    *,
    max_bytes: Optional[int] = None,
    progress_callback: Optional[Callable[[int, int], None]] = None,
) -> bool:
    """Stream HTTP response bytes in 64 KB chunks with size bound, gzip support, and progress callback."""
    info = response.info() if hasattr(response, "info") else None
    total_len = 0
    raw_cl_str = ""
    if info is not None:
        try:
            raw_cl = info.get("Content-Length") if hasattr(info, "get") else None
            raw_cl_str = str(raw_cl).strip() if raw_cl is not None else ""
            total_len = max(0, int(raw_cl)) if raw_cl else 0
        except (TypeError, ValueError):
            total_len = 0

    encoding = (
        str(info.get("Content-Encoding") or "").lower()
        if info and hasattr(info, "get")
        else ""
    )
    is_gzip = encoding == "gzip"

    # Stream in 64 KB chunks on real HTTPResponse / BufferedIOBase; read once on non-advancing test fakes.
    is_real_stream = isinstance(response, (http.client.HTTPResponse, io.IOBase)) or hasattr(
        getattr(response, "fp", None), "read"
    )
    if is_real_stream:
        chunk_size = 65536
        last_emit = 0.0
        raw_read = 0
        out_total = 0
        decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS) if is_gzip else None
        while True:
            to_read = (
                min(chunk_size, (max_bytes + 1) - raw_read)
                if max_bytes is not None
                else chunk_size
            )
            if to_read <= 0:
                extra = response.read(1)
                if extra:
                    logger.warning("Download exceeded max_bytes (%d)", max_bytes)
                    return False
                break
            chunk = response.read(to_read)
            if not chunk:
                break
            raw_read += len(chunk)
            if max_bytes is not None and raw_read > max_bytes:
                logger.warning("Download exceeded max_bytes (%d)", max_bytes)
                return False
            if decompressor is not None:
                try:
                    if max_bytes is not None:
                        allowed = max(0, max_bytes - out_total)
                        piece = decompressor.decompress(chunk, allowed + 1)
                        if len(piece) > allowed or decompressor.unconsumed_tail:
                            logger.warning("Gzip download exceeded max_bytes (%d)", max_bytes)
                            return False
                    else:
                        piece = decompressor.decompress(chunk)
                except zlib.error:
                    logger.warning("Corrupt gzip download stream")
                    return False
            else:
                piece = chunk
                if max_bytes is not None and out_total + len(piece) > max_bytes:
                    logger.warning("Download exceeded max_bytes (%d)", max_bytes)
                    return False
            if piece:
                write_fn(piece)
                out_total += len(piece)
            if callable(progress_callback):
                now_m = time.monotonic()
                if (now_m - last_emit) >= 0.065:
                    last_emit = now_m
                    try:
                        progress_callback(raw_read, total_len)
                    except Exception:
                        pass
        if total_len > 0 and raw_read < total_len:
            logger.warning(
                "Download truncated before Content-Length (%d < %d)",
                raw_read,
                total_len,
            )
            return False
        if decompressor is not None:
            try:
                if max_bytes is not None:
                    allowed = max(0, max_bytes - out_total)
                    tail = decompressor.flush(allowed + 1)
                    if len(tail) > allowed:
                        logger.warning("Gzip download exceeded max_bytes (%d)", max_bytes)
                        return False
                else:
                    tail = decompressor.flush()
            except zlib.error:
                logger.warning("Corrupt gzip download trailer")
                return False
            if not decompressor.eof and not (raw_read == 0 and raw_cl_str == "0"):
                logger.warning("Gzip download truncated before EOF")
                return False
            if tail:
                write_fn(tail)
                out_total += len(tail)
        if callable(progress_callback):
            try:
                progress_callback(raw_read, total_len or raw_read)
            except Exception:
                pass
        return True

    try:
        body = response.read(max_bytes + 1) if max_bytes is not None else response.read()
    except TypeError:
        body = response.read()
    if max_bytes is not None and len(body) > max_bytes:
        logger.warning("Download exceeded max_bytes (%d)", max_bytes)
        return False
    if total_len > 0 and len(body) < total_len:
        logger.warning(
            "Download truncated before Content-Length (%d < %d)",
            len(body),
            total_len,
        )
        return False
    if callable(progress_callback):
        try:
            progress_callback(len(body), total_len or len(body))
        except Exception:
            pass

    if is_gzip:
        if not body and raw_cl_str == "0":
            return True
        if max_bytes is None:
            if not body:
                logger.warning("Gzip download truncated before EOF")
                return False
            try:
                write_fn(gzip.decompress(body))
            except (EOFError, zlib.error):
                logger.warning("Truncated or corrupt gzip download")
                return False
            return True
        try:
            decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
            decompressed = decompressor.decompress(body, max_bytes + 1)
            if len(decompressed) > max_bytes or decompressor.unconsumed_tail:
                logger.warning("Gzip download exceeded max_bytes (%d)", max_bytes)
                return False
            tail = decompressor.flush()
        except zlib.error:
            logger.warning("Corrupt gzip download")
            return False
        if not decompressor.eof:
            logger.warning("Gzip download truncated before EOF")
            return False
        if len(decompressed) + len(tail) > max_bytes:
            logger.warning("Gzip download exceeded max_bytes (%d)", max_bytes)
            return False
        if decompressed:
            write_fn(decompressed)
        if tail:
            write_fn(tail)
        return True

    if body:
        write_fn(body)
    return True


def _read_bounded_response_bytes(
    response,
    *,
    max_bytes: Optional[int] = None,
    progress_callback: Optional[Callable[[int, int], None]] = None,
) -> Optional[bytes]:
    """Read HTTP response bytes in 64 KB chunks with size bound, gzip support, and progress callback."""
    buf = bytearray()
    ok = _stream_bounded_response(
        response,
        buf.extend,
        max_bytes=max_bytes,
        progress_callback=progress_callback,
    )
    return bytes(buf) if ok else None


def _read_raw_with_optional_gzip(response, max_bytes: int) -> bytes:
    """Read raw response bytes up to ``max_bytes``, transparently gunzipping if gzip-encoded."""
    info = response.info() if hasattr(response, "info") else getattr(response, "headers", None)
    encoding = (
        str(info.get("Content-Encoding") or "").strip().lower()
        if info is not None and hasattr(info, "get")
        else ""
    )
    if encoding != "gzip":
        raw = response.read(max_bytes + 1)
        return raw[:max_bytes] if len(raw) > max_bytes else raw

    decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
    out = bytearray()
    compressed_limit = max(max_bytes * 2 + 65536, 128 * 1024)
    compressed_read = 0
    chunk_size = 65536
    while len(out) < max_bytes and compressed_read < compressed_limit:
        chunk = response.read(min(chunk_size, compressed_limit - compressed_read))
        if not chunk:
            break
        compressed_read += len(chunk)
        remaining = max_bytes - len(out)
        try:
            piece = decompressor.decompress(chunk, remaining)
        except zlib.error:
            if not out:
                return chunk[:max_bytes]
            break
        if piece:
            out.extend(piece)
        if decompressor.unconsumed_tail and len(out) >= max_bytes:
            break
    if len(out) < max_bytes:
        try:
            tail = decompressor.flush(max_bytes - len(out))
            if tail:
                out.extend(tail)
        except zlib.error:
            pass
    return bytes(out[:max_bytes])


def _read_html_response_bytes(response, max_bytes: int = 2 * 1024 * 1024) -> bytes:
    """Read HTML response bytes up to ``max_bytes``, gunzipping when gzip-encoded."""
    info = (
        response.info()
        if hasattr(response, "info")
        else getattr(response, "headers", None)
    )
    encoding = (
        str(info.get("Content-Encoding") or "").strip().lower()
        if info is not None and hasattr(info, "get")
        else ""
    )
    if encoding != "gzip":
        try:
            body = response.read(max_bytes + 1)
        except TypeError:
            body = response.read()
        if len(body) > max_bytes:
            raise ValueError("Moodle web response was too large")
        return body

    decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
    out = bytearray()
    compressed_limit = max_bytes + 65536
    compressed_read = 0
    chunk_size = 65536
    while True:
        remaining_comp = compressed_limit - compressed_read
        if remaining_comp <= 0:
            extra = response.read(1)
            if extra:
                raise ValueError("Moodle web response was too large")
            break
        try:
            chunk = response.read(min(chunk_size, remaining_comp))
        except TypeError:
            chunk = response.read()
        if not chunk:
            break
        compressed_read += len(chunk)
        allowed = (max_bytes + 1) - len(out)
        try:
            piece = decompressor.decompress(chunk, allowed)
        except zlib.error:
            if not out:
                if len(chunk) > max_bytes:
                    raise ValueError("Moodle web response was too large")
                return chunk
            break
        if piece:
            out.extend(piece)
        if len(out) > max_bytes or (decompressor.unconsumed_tail and len(out) >= max_bytes):
            raise ValueError("Moodle web response was too large")
        if decompressor.eof:
            # Drain trailing HTTP chunked EOF terminator (0\r\n\r\n) so HTTPResponse.isclosed()
            # flips True and Keep-Alive can safely reuse the socket.
            try:
                response.read(1)
            except Exception:
                pass
            break
    try:
        tail = decompressor.flush((max_bytes + 1) - len(out))
        if tail:
            out.extend(tail)
    except zlib.error:
        pass
    if len(out) > max_bytes:
        raise ValueError("Moodle web response was too large")
    return bytes(out)


@dataclass(frozen=True)
class DraftFileRecord:
    """The exact identity Moodle assigned to an uploaded draft file."""

    itemid: int
    filepath: str
    filename: str

    @property
    def identity(self) -> tuple[str, str]:
        return self.filepath, self.filename


@dataclass(frozen=True)
class DraftUploadResult:
    """Structured draft upload outcome without response content or credentials."""

    record: Optional[DraftFileRecord] = None
    error_code: str = ""


def _draft_upload_error_code(payload: object) -> str:
    """Return an explicit, code-like Moodle ``errorcode`` or ``errortype``."""
    if not isinstance(payload, dict):
        return ""
    for field in ("errorcode", "errortype"):
        if field not in payload:
            continue
        value = payload[field]
        if not isinstance(value, str):
            return "moodleerror"
        raw_code = value.strip()
        if not raw_code:
            continue
        code_chars = raw_code.replace("_", "")
        return (
            raw_code
            if len(raw_code) <= 64 and code_chars.isascii() and code_chars.isalnum()
            else "moodleerror"
        )
    return ""

# Phát hiện hệ điều hành/nền tảng
_is_android = hasattr(_sys, '_ANDROID_') or 'android' in getattr(_sys, 'platform', '').lower()
_is_ios = _sys.platform == 'ios' or (
    _sys.platform == 'darwin' and os.environ.get('FLET_APP_STORAGE_DATA', '') != ''
)

if _is_android:
    _DEFAULT_UA = "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36"
elif _is_ios:
    _DEFAULT_UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
else:
    _DEFAULT_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"

# SSL: dùng urllib default trên MỌI platform
# Custom ssl.create_default_context() và raw http.client.HTTPSConnection bị Cloudflare chặn (403).
# urllib.request.urlopen giữ nguyên header/TLS chuẩn, tương thích 100% Cloudflare & Moodle.


_DEFAULT_URLLIB_URLOPEN = urllib.request.urlopen
_MAX_API_RESPONSE_BYTES = 16 * 1024 * 1024


def _close_response_quietly(resp: Any) -> None:
    close_fn = getattr(resp, "close", None)
    if callable(close_fn):
        try:
            close_fn()
        except Exception:
            pass


def _url_origin(url: str) -> str:
    parsed = urllib.parse.urlsplit(str(url or "").strip())
    if not parsed.scheme or not parsed.netloc:
        return ""
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


def _urlopen(req, timeout=15):
    """Thin wrapper around urllib.request.urlopen with origin-pinned redirects."""
    if urllib.request.urlopen is _DEFAULT_URLLIB_URLOPEN:
        target_url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
        origin = _url_origin(target_url)
        if origin:
            opener = urllib.request.build_opener(_SameMoodleOriginRedirectHandler(origin))
            resp = opener.open(req, timeout=timeout)
            geturl = getattr(resp, "geturl", None)
            final_url = str(geturl() or "") if callable(geturl) else ""
            if final_url and _url_origin(final_url) != origin:
                _close_response_quietly(resp)
                raise urllib.error.URLError("Untrusted cross-origin redirect")
            return resp
    return urllib.request.urlopen(req, timeout=timeout)


def _verify_demo_credentials_cached(
    username: str | None, password: str | None
) -> bool:
    """Delegate to the shared bounded PBKDF2 demo credential cache in `demo_sandbox`."""
    return verify_demo_credentials_cached(username, password)


def _validated_portal_api_base(raw_base: object) -> str:
    """Return normalized HTTPS UTH Portal API base URL, or empty string if untrusted."""
    if not isinstance(raw_base, str) or not raw_base or raw_base != raw_base.strip():
        return ""
    if (
        "\\" in raw_base
        or "?" in raw_base
        or "#" in raw_base
        or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in raw_base)
    ):
        return ""
    try:
        parsed = urllib.parse.urlsplit(raw_base)
        port = parsed.port
    except (TypeError, ValueError):
        return ""
    host = (parsed.hostname or "").casefold()
    if (
        parsed.scheme.lower() != "https"
        or not parsed.netloc
        or not host
        or parsed.netloc.casefold() != host
        or parsed.username is not None
        or parsed.password is not None
        or port is not None
        or parsed.query
        or parsed.fragment
        or host.startswith(".")
        or host.endswith(".")
        or ".." in host
        or not (host == "ut.edu.vn" or host.endswith(".ut.edu.vn"))
    ):
        return ""
    for label in host.split("."):
        if (
            not label
            or len(label) > 63
            or label.startswith("-")
            or label.endswith("-")
            or not all(ch.isascii() and (ch.isalnum() or ch == "-") for ch in label)
        ):
            return ""
    return raw_base.rstrip("/")


def _demo_mime_for_path(path: str) -> str:
    lower_path = (path or "").lower()
    if lower_path == "/calendar/export.php" or lower_path.endswith(".ics"):
        return "text/calendar; charset=utf-8"
    if lower_path.endswith(".pdf"):
        return "application/pdf"
    if lower_path.endswith(".zip"):
        return "application/zip"
    if lower_path.endswith(".md"):
        return "text/markdown; charset=utf-8"
    return "application/octet-stream"


class _DemoHttpResponse:
    """In-memory stdlib response double for offline Demo Mode HTML/ICS/file reads."""

    def __init__(
        self, final_url: str, body: bytes, content_type: str, status: int = 200
    ) -> None:
        self._final_url = final_url
        self._stream = io.BytesIO(body)
        self.status = status
        self.headers = Message()
        self.headers["Content-Type"] = content_type
        self.headers["Content-Length"] = str(len(body))

    def geturl(self) -> str:
        return self._final_url

    def info(self) -> Message:
        return self.headers

    def read(self, amt: int = -1) -> bytes:
        return (
            self._stream.read()
            if amt is None or amt < 0
            else self._stream.read(amt)
        )

    def close(self) -> None:
        self._stream.close()

    def __enter__(self) -> "_DemoHttpResponse":
        return self

    def __exit__(self, *_args: Any) -> bool:
        self.close()
        return False


class _DemoHtmlOpener:
    """Offline session opener resolving relative URLs against `origin` without network calls."""

    def __init__(self, origin: str) -> None:
        self.origin = origin.rstrip("/")

    def open(
        self, fullurl: Any, data: bytes | None = None, timeout: float = 20
    ) -> _DemoHttpResponse:
        del data, timeout
        raw_url = (
            fullurl.full_url
            if isinstance(fullurl, urllib.request.Request)
            else str(fullurl or "").strip()
        )
        parsed = urllib.parse.urlsplit(raw_url)
        if parsed.scheme or parsed.netloc:
            if self.origin and not _is_same_moodle_origin_url(raw_url, self.origin):
                raise urllib.error.HTTPError(
                    raw_url, 302, "Untrusted Moodle redirect", Message(), None
                )
            resolved_url = raw_url
        else:
            if not self.origin:
                raise ValueError("Moodle site origin is not configured")
            resolved_url = urllib.parse.urljoin(
                f"{self.origin}/", raw_url.lstrip("/")
            )

        if not MoodleClient._has_valid_demo_credentials():
            login_url = f"{self.origin}/login/index.php" if self.origin else resolved_url
            return _DemoHttpResponse(login_url, b"", "text/html; charset=utf-8")

        resolved_path = urllib.parse.urlsplit(resolved_url).path or "/"
        file_bytes = get_demo_file_bytes(resolved_url)
        if file_bytes is not None:
            return _DemoHttpResponse(
                resolved_url, file_bytes, _demo_mime_for_path(resolved_path)
            )
        final_url, html_or_ics, redirected = render_demo_session_html(resolved_url)
        if redirected:
            raise urllib.error.HTTPError(
                final_url, 302, "Untrusted Moodle redirect", Message(), None
            )
        ct = (
            "text/calendar; charset=utf-8"
            if urllib.parse.urlsplit(final_url).path == "/calendar/export.php"
            else "text/html; charset=utf-8"
        )
        return _DemoHttpResponse(final_url, html_or_ics.encode("utf-8"), ct)


class MoodleClient:
    """HTTP client dùng urllib.request (stdlib) - zero dependency, mọi platform.
    
    Cloudflare KHÔNG chặn urllib (đã test).
    Chạy trên Desktop, iOS, Android mà không cần cài thêm gì.
    """
    
    # Giới hạn tần suất gọi API ở phía Client (Moodle không tự động bóp băng thông từ server-side)
    _MIN_INTERVAL = 0.05  # 50ms = tối đa 20 req/s (trước đây là 200ms - gây lãng phí 1.6s cho mỗi chu kỳ quét)
    _LIVE_SESSION_PROBE_TIMEOUT = 2.5

    def __init__(
        self,
        base_url: str | None = None,
        *,
        ws_gate: WsCapabilityPort | None = None,
        session_store: SessionStorePort | None = None,
        use_keep_alive: bool = True,
    ):
        self._moodle_site: MoodleSite | None = moodle_site_from_origin(
            base_url if base_url is not None else settings.MOODLE_BASE_URL
        )
        self._ws_gate: WsCapabilityPort = (
            ws_gate if ws_gate is not None else WsCapabilityGate()
        )
        if session_store is not None:
            self._session_store: SessionStorePort | None = session_store
        elif os.environ.get("UTH_TEST_MODE") == "1":
            self._session_store = None
        else:
            from config import read_moodle_session_blob, update_moodle_session

            self._session_store = MoodleSessionStore(
                read_moodle_session_blob,
                lambda mutator, expected_username: update_moodle_session(
                    mutator, expected_username=expected_username
                ),
            )
        self._use_keep_alive: bool = bool(use_keep_alive)
        self._keep_alive_handler: KeepAliveHTTPSHandler | None = None
        self._last_login_error = ""
        self._last_auth_mode = ""
        self._portal_token: str = ""   # JWT lấy từ portal API - thời hạn khoảng 30 ngày
        self._portal_token_username: str = ""
        self._cached_user_id: Optional[int] = None
        self._cached_user_id_username: Optional[str] = None
        self._last_call_time: float = 0.0  # Nhãn thời gian đơn điệu (monotonic)
        self._cookie_jar = CookieJar()
        self._sesskey = ""
        self._session_owner = ""
        self._session_authenticated_at: float = 0.0
        self._session_generation: int = 0
        self._persisted_session_loaded_for: str = ""
        self._inflight_login: _InflightLogin | None = None
        self._interactive_web_lease_count: int = 0
        self._session_refreshed_callbacks: list[Callable[[str], None]] = []
        self._html_opener = None
        self._no_redirect_opener = None
        self._no_redirect_opener_key: tuple[int, int] | None = None
        self._session_lock = threading.RLock()
        self._login_lock = threading.Lock()
        self._ws_token_lock = threading.Lock()
        self._throttle_lock = threading.Lock()
        self._open_session_meta_local = threading.local()
        self._last_server_date_ts: Optional[int] = None
        self.last_grade_report_error = ""
        self.last_maintenance_notice: Optional[MaintenanceNotice] = None

    @property
    def last_server_date_ts(self) -> Optional[int]:
        """Return most recent Unix timestamp parsed from Moodle HTTP ``Date`` header."""
        val = getattr(self, "_last_server_date_ts", None)
        if isinstance(val, int) and not isinstance(val, bool) and val > 0:
            return val
        return None

    def _record_server_date_from_headers(self, headers: Any) -> None:
        if headers is None or not hasattr(headers, "get"):
            return
        raw_date = headers.get("Date") or headers.get("date")
        if not raw_date:
            return
        try:
            parsed = parsedate_to_datetime(str(raw_date).strip())
            ts = int(parsed.timestamp())
            if ts > 0:
                self._last_server_date_ts = ts
        except (TypeError, ValueError, OverflowError, OSError):
            pass

    @staticmethod
    def _extract_response_content_type(headers: Any) -> str:
        if headers is None:
            return ""
        if hasattr(headers, "get"):
            val = headers.get("Content-Type") or headers.get("content-type")
            if val:
                return str(val)
        if hasattr(headers, "get_content_type"):
            try:
                return str(headers.get_content_type() or "")
            except Exception:
                return ""
        return ""

    @staticmethod
    def _is_html_response_rejected_for_download(url: str, content_type: str) -> bool:
        """Reject ``text/html`` responses when downloading non-HTML files (e.g. ``.pdf``/images)."""
        mime = str(content_type or "").split(";", 1)[0].strip().casefold()
        if mime not in {"text/html", "application/xhtml+xml"}:
            return False
        try:
            path = urllib.parse.unquote(urllib.parse.urlsplit(str(url or "")).path).casefold()
        except ValueError:
            path = ""
        if path.endswith((".html", ".htm", ".xhtml")):
            return False
        return True

    @property
    def ws_gate(self) -> WsCapabilityPort:
        gate = getattr(self, "_ws_gate", None)
        if gate is None:
            gate = WsCapabilityGate()
            self._ws_gate = gate
        return gate

    def set_ws_gate(self, gate: WsCapabilityPort) -> None:
        self._ws_gate = gate

    def set_session_store(self, store: SessionStorePort | None) -> None:
        self._session_store = store

    @property
    def userid(self) -> Optional[int]:
        """Return cached Moodle user ID for the active account if known."""
        if self._is_demo_mode():
            if not self.moodle_site_origin or not self._has_valid_demo_credentials():
                return None
            return DEMO_USER_ID
        active_user = self._clean_setting_str("UTH_USERNAME").casefold()
        with self._get_lock("_session_lock", reentrant=True):
            cached_id = getattr(self, "_cached_user_id", None)
            cached_owner = getattr(self, "_cached_user_id_username", None)
            if (
                isinstance(cached_id, int)
                and not isinstance(cached_id, bool)
                and cached_id > 1
                and (not active_user or cached_owner == active_user)
            ):
                return cached_id
            return None

    @property
    def user_id(self) -> Optional[int]:
        return self.userid

    def _maintenance_source(self, url: str = "") -> str:
        probe = f"{url} {self.moodle_site_origin}".lower()
        if "portal" in probe:
            return "portal"
        if "thnn" in probe:
            return "thnn"
        if "courses" in probe or "elearning" in probe:
            return "courses"
        return "uth"

    def _record_maintenance(self, notice: MaintenanceNotice) -> MaintenanceNotice:
        self.last_maintenance_notice = notice
        self._record_session_login_error("maintenance")
        return notice

    _MAINT_ROOT_PATHS = frozenset({"", "/", "/login/index.php"})
    _MAINT_PROBE_UP_TTL = 30.0
    _MAINT_PROBE_DOWN_TTL = 15.0
    _MAINT_PROBE_TIMEOUT = 5.0
    _MAINT_PROBE_MAX_BYTES = 65536

    def _get_maint_probe_state(
        self,
    ) -> tuple[
        threading.Lock,
        dict[str, tuple[float, Optional[MaintenanceNotice]]],
        dict[str, threading.Event],
    ]:
        lock = self._get_lock("_maint_probe_lock")
        cache = getattr(self, "_maint_probe_cache", None)
        if cache is None:
            cache = {}
            self._maint_probe_cache = cache
        inflight = getattr(self, "_maint_probe_inflight", None)
        if inflight is None:
            inflight = {}
            self._maint_probe_inflight = inflight
        return lock, cache, inflight

    @classmethod
    def _is_maintenance_root_path(cls, url: str) -> bool:
        raw = str(url or "").strip()
        if not raw:
            return True
        parsed = urllib.parse.urlsplit(raw)
        return parsed.path in cls._MAINT_ROOT_PATHS

    def _confirm_site_wide_maintenance(self, origin: str) -> Optional[MaintenanceNotice]:
        """Verify a subpath 403 against ``GET {origin}/login/index.php`` without recursion."""
        norm_origin = _url_origin(origin)
        if not norm_origin or self._is_demo_mode():
            return None
        if moodle_site_from_origin(norm_origin) is None:
            return None
        configured_origin = self.moodle_site_origin
        if configured_origin and norm_origin != configured_origin:
            return None

        meta = self._get_open_session_meta_local()
        if getattr(meta, "_in_maint_probe", False):
            return None

        lock, cache, inflight = self._get_maint_probe_state()
        now = time.monotonic()
        owned_event: threading.Event | None = None
        wait_event: threading.Event | None = None
        with lock:
            cached = cache.get(norm_origin)
            if cached is not None and now < cached[0]:
                return cached[1]
            wait_event = inflight.get(norm_origin)
            if wait_event is None:
                owned_event = threading.Event()
                inflight[norm_origin] = owned_event

        if wait_event is not None:
            wait_event.wait()
            with lock:
                cached = cache.get(norm_origin)
                if cached is not None and time.monotonic() < cached[0]:
                    return cached[1]
            return None

        assert owned_event is not None
        probe_url = f"{norm_origin}/login/index.php"
        probe_req = urllib.request.Request(
            probe_url,
            headers={
                "User-Agent": _DEFAULT_UA,
                "Accept": "text/html",
                "Accept-Encoding": "gzip",
            },
            method="GET",
        )
        confirmed: Optional[MaintenanceNotice] = None
        should_cache = False
        cache_ttl = self._MAINT_PROBE_UP_TTL
        meta._in_maint_probe = True
        try:
            resp = None
            try:
                resp = _urlopen(probe_req, timeout=self._MAINT_PROBE_TIMEOUT)
                probe_status = int(getattr(resp, "status", 200) or 200)
                probe_body, probe_ct = read_bounded_error_body(
                    resp, max_bytes=self._MAINT_PROBE_MAX_BYTES
                )
            finally:
                if resp is not None:
                    _close_response_quietly(resp)
            detected = detect_uth_maintenance(
                status=probe_status,
                body=probe_body,
                content_type=probe_ct,
                source=self._maintenance_source(probe_url),
            )
            if detected is not None:
                confirmed = detected
                cache_ttl = self._MAINT_PROBE_DOWN_TTL
            should_cache = True
        except urllib.error.HTTPError as probe_exc:
            try:
                probe_body, probe_ct = read_bounded_error_body(
                    probe_exc, max_bytes=self._MAINT_PROBE_MAX_BYTES
                )
            finally:
                _close_response_quietly(probe_exc)
            if probe_exc.code in (403, 502, 503):
                detected = detect_uth_maintenance(
                    status=int(probe_exc.code),
                    body=probe_body,
                    content_type=probe_ct,
                    source=self._maintenance_source(probe_url),
                )
                if detected is not None:
                    confirmed = detected
                    cache_ttl = self._MAINT_PROBE_DOWN_TTL
            should_cache = True
        except Exception:
            # Fail-safe on timeout/network failure: never fabricate maintenance from a subpath 403.
            confirmed = None
            should_cache = False
        finally:
            meta._in_maint_probe = False
            with lock:
                if should_cache:
                    cache[norm_origin] = (time.monotonic() + cache_ttl, confirmed)
                if inflight.get(norm_origin) is owned_event:
                    inflight.pop(norm_origin, None)
                owned_event.set()
        return confirmed

    def _clear_maintenance(self) -> None:
        self.last_maintenance_notice = None
        origin = self.moodle_site_origin
        if origin:
            lock, cache, _ = self._get_maint_probe_state()
            with lock:
                cached = cache.get(origin)
                if cached is not None and cached[1] is not None:
                    cache.pop(origin, None)

    def _confirm_subpath_maintenance_if_needed(
        self,
        *,
        status: int,
        notice: MaintenanceNotice,
        url: str,
    ) -> Optional[MaintenanceNotice]:
        if status != 403 or self._is_maintenance_root_path(url):
            return self._record_maintenance(notice)
        origin = _url_origin(url) or self.moodle_site_origin
        if not origin or moodle_site_from_origin(origin) is None:
            return None
        configured_origin = self.moodle_site_origin
        if configured_origin and origin != configured_origin:
            return None
        confirmed = self._confirm_site_wide_maintenance(origin)
        if confirmed is not None:
            return self._record_maintenance(confirmed)
        return None

    def _inspect_http_error_for_maintenance(
        self, exc: urllib.error.HTTPError, url: str = ""
    ) -> Optional[MaintenanceNotice]:
        if exc.code not in (403, 502, 503):
            return None
        err_body, err_ct = read_bounded_error_body(exc)
        target_url = (
            url
            or str(getattr(exc, "url", "") or getattr(exc, "filename", "") or "")
        )
        notice = detect_uth_maintenance(
            status=exc.code,
            body=err_body,
            content_type=err_ct,
            source=self._maintenance_source(target_url),
        )
        if notice is None:
            return None
        return self._confirm_subpath_maintenance_if_needed(
            status=int(exc.code),
            notice=notice,
            url=target_url,
        )

    def _inspect_payload_for_maintenance(
        self,
        *,
        status: int,
        body: Optional[bytes],
        content_type: str = "",
        url: str = "",
    ) -> Optional[MaintenanceNotice]:
        if body:
            notice = detect_uth_maintenance(
                status=status,
                body=body[:65536],
                content_type=content_type,
                source=self._maintenance_source(url),
            )
            if notice is not None:
                return self._confirm_subpath_maintenance_if_needed(
                    status=int(status),
                    notice=notice,
                    url=url,
                )
        if 200 <= status < 400:
            self._clear_maintenance()
        return None

    def _get_lock(self, attr_name: str, *, reentrant: bool = False):
        lock = getattr(self, attr_name, None)
        if lock is None:
            lock = threading.RLock() if reentrant else threading.Lock()
            setattr(self, attr_name, lock)
        return lock

    def _get_open_session_meta_local(self) -> threading.local:
        meta = getattr(self, "_open_session_meta_local", None)
        if meta is None:
            meta = threading.local()
            self._open_session_meta_local = meta
        return meta

    def pop_last_open_session_has_set_cookie(self) -> bool:
        """Return and clear whether the current thread's last ``open_session_raw`` saw ``Set-Cookie``."""
        meta = self._get_open_session_meta_local()
        value = bool(getattr(meta, "has_set_cookie", False))
        meta.has_set_cookie = False
        return value

    def _record_session_login_error(self, code: str) -> None:
        self._last_login_error = code
        self._get_open_session_meta_local().session_login_error = code

    def get_last_cookie_export_error(self) -> str:
        """Return the current thread's last HTML login error observed during ``get_session_cookies``."""
        return str(
            getattr(self._get_open_session_meta_local(), "last_cookie_export_error", "")
            or ""
        )

    def _get_keep_alive_handler(self) -> KeepAliveHTTPSHandler:
        with self._get_lock("_session_lock", reentrant=True):
            ka = getattr(self, "_keep_alive_handler", None)
            if ka is None or ka.is_closed:
                ka = KeepAliveHTTPSHandler(
                    use_keep_alive=bool(getattr(self, "_use_keep_alive", True))
                )
                self._keep_alive_handler = ka
            return ka

    def _reset_keep_alive_pool(self) -> None:
        ka = getattr(self, "_keep_alive_handler", None)
        if ka is not None:
            try:
                ka.reset_pool()
            except Exception:
                pass

    def _is_active_quiz_session_leased(self, username: str | None = None) -> bool:
        if self._moodle_site is None:
            return False
        user = (
            username
            if username is not None
            else (getattr(self, "_session_owner", "") or getattr(settings, "UTH_USERNAME", ""))
        )
        user_str = str(user or "").strip()
        if not user_str:
            return False
        try:
            skey = quiz_session_key(self._moodle_site, user_str)
        except ValueError:
            return False
        return _is_quiz_session_leased(skey)

    @property
    def has_interactive_web_lease(self) -> bool:
        """Whether an interactive Moodle WebView currently shares this client's session."""
        with self._get_lock("_session_lock", reentrant=True):
            return int(getattr(self, "_interactive_web_lease_count", 0)) > 0

    def acquire_interactive_web_lease(self) -> AbstractContextManager[None]:
        """Refcounted soft lease indicating an interactive Moodle WebView is open."""
        @contextmanager
        def _lease():
            released = False
            with self._get_lock("_session_lock", reentrant=True):
                self._interactive_web_lease_count = (
                    int(getattr(self, "_interactive_web_lease_count", 0)) + 1
                )
            try:
                yield
            finally:
                if not released:
                    released = True
                    with self._get_lock("_session_lock", reentrant=True):
                        cur = int(getattr(self, "_interactive_web_lease_count", 0))
                        self._interactive_web_lease_count = max(0, cur - 1)

        return _lease()

    def on_session_refreshed(
        self, callback: Callable[[str], None]
    ) -> Callable[[], None]:
        """Subscribe to fresh HTML session authentications; returns idempotent unsubscribe."""
        if not callable(callback):
            raise TypeError("session_refreshed callback must be callable")
        with self._get_lock("_session_lock", reentrant=True):
            callbacks = getattr(self, "_session_refreshed_callbacks", None)
            if callbacks is None:
                callbacks = []
                self._session_refreshed_callbacks = callbacks
            if callback not in callbacks:
                callbacks.append(callback)

        def _unsubscribe() -> None:
            with self._get_lock("_session_lock", reentrant=True):
                cbs = getattr(self, "_session_refreshed_callbacks", None)
                if cbs is not None:
                    try:
                        cbs.remove(callback)
                    except ValueError:
                        pass

        return _unsubscribe

    def _notify_session_refreshed(self) -> None:
        origin = self.moodle_site_origin
        with self._get_lock("_session_lock", reentrant=True):
            callbacks = tuple(getattr(self, "_session_refreshed_callbacks", ()) or ())
        for cb in callbacks:
            try:
                cb(origin)
            except Exception as exc:
                logger.debug(
                    "session_refreshed subscriber failed (%s)", type(exc).__name__
                )

    def _relogin_for_stale_generation(
        self,
        stale_generation: int,
        *,
        require_sesskey: bool = True,
    ) -> bool:
        """Invoke SingleFlight re-login for ``stale_generation``, preserving mock compatibility."""
        if getattr(self.login_session, "__func__", None) is MoodleClient.login_session:
            return bool(
                self.login_session(
                    force=True,
                    stale_generation=stale_generation,
                    require_sesskey=require_sesskey,
                )
            )
        try:
            return bool(
                self.login_session(force=True, stale_generation=stale_generation)
            )
        except TypeError:
            return bool(self.login_session(force=True))

    def _extract_persisted_site_session(self) -> PersistedSiteSession | None:
        """Build a ``PersistedSiteSession`` from the current cookie jar and sesskey."""
        site_host = (
            urllib.parse.urlsplit(self.moodle_site_origin).hostname or ""
        ).casefold()
        if not site_host:
            return None
        ms_cookie = None
        mid_value = ""
        for cookie in list(self._cookie_jar):
            if not cookie.name or not cookie.value:
                continue
            cookie_domain = (
                str(getattr(cookie, "domain", "") or "")
                .strip()
                .lstrip(".")
                .casefold()
            )
            if cookie_domain and cookie_domain != site_host:
                continue
            lower_name = cookie.name.casefold()
            if lower_name == "moodlesession":
                ms_cookie = cookie
            elif cookie.name.upper().startswith("MOODLEID1_"):
                mid_value = str(cookie.value)
        if ms_cookie is None:
            return None
        rest = getattr(ms_cookie, "_rest", None) or {}
        http_only = any(str(k).casefold() == "httponly" for k in rest.keys())
        same_site = ""
        for key, val in rest.items():
            if str(key).casefold() == "samesite":
                same_site = str(val).strip() if val is not None else ""
                break
        cached_uid = getattr(self, "_cached_user_id", None)
        uid = (
            cached_uid
            if isinstance(cached_uid, int)
            and not isinstance(cached_uid, bool)
            and cached_uid > 1
            else None
        )
        return PersistedSiteSession(
            cookie_name=str(ms_cookie.name),
            cookie_value=str(ms_cookie.value),
            moodle_id_cookie=mid_value,
            sesskey=str(self._sesskey or ""),
            user_id=uid,
            saved_at=time.time(),
            secure=bool(ms_cookie.secure),
            http_only=http_only,
            same_site=same_site,
        )

    def _persist_current_session(self, username: str) -> bool:
        store = getattr(self, "_session_store", None)
        if store is None or self._is_demo_mode() or not self.moodle_site_origin:
            return False
        clean_user = str(username or "").strip()
        if not clean_user or is_demo_account(clean_user):
            return False
        with self._get_lock("_session_lock", reentrant=True):
            snapshot = self._extract_persisted_site_session()
        if snapshot is None:
            return False
        try:
            return bool(
                store.save_site_session(self.moodle_site_origin, clean_user, snapshot)
            )
        except Exception as exc:
            logger.debug(
                "Persisting Moodle site session failed (%s)", type(exc).__name__
            )
            return False

    def hydrate_persisted_session(self, username: str | None = None) -> bool:
        """Optimistically restore persisted Moodle cookies/sesskey/userid into RAM (0 RTT)."""
        store = getattr(self, "_session_store", None)
        if store is None or self._is_demo_mode() or not self.moodle_site_origin:
            return False
        site_host = (
            urllib.parse.urlsplit(self.moodle_site_origin).hostname or ""
        ).casefold()
        if not site_host:
            return False
        active_user = str(
            username if username is not None else getattr(settings, "UTH_USERNAME", "") or ""
        ).strip()
        if not active_user or is_demo_account(active_user):
            return False
        active_norm = active_user.casefold()

        with self._get_lock("_session_lock", reentrant=True):
            self._reset_session_if_account_changed(active_user)
            if (
                self._sesskey
                and self._has_moodle_session_cookie()
                and self._session_owner.strip().casefold() == active_norm
            ):
                return True
            start_gen = int(getattr(self, "_session_generation", 0))

        try:
            persisted = store.load_site_session(self.moodle_site_origin, active_user)
        except Exception:
            return False
        if persisted is None or not persisted.cookie_value:
            return False

        rest: dict[str, str | None] = {}
        if persisted.http_only:
            rest["HttpOnly"] = None
        if persisted.same_site:
            rest["SameSite"] = persisted.same_site
        ms_cookie = Cookie(
            version=0,
            name=persisted.cookie_name or "MoodleSession",
            value=persisted.cookie_value,
            port=None,
            port_specified=False,
            domain=site_host,
            domain_specified=False,
            domain_initial_dot=False,
            path="/",
            path_specified=True,
            secure=bool(persisted.secure),
            expires=None,
            discard=True,
            comment=None,
            comment_url=None,
            rest=rest,
            rfc2109=False,
        )
        mid_cookie: Cookie | None = None
        if persisted.moodle_id_cookie:
            mid_cookie = Cookie(
                version=0,
                name="MOODLEID1_",
                value=persisted.moodle_id_cookie,
                port=None,
                port_specified=False,
                domain=site_host,
                domain_specified=False,
                domain_initial_dot=False,
                path="/",
                path_specified=True,
                secure=bool(persisted.secure),
                expires=None,
                discard=True,
                comment=None,
                comment_url=None,
                rest={},
                rfc2109=False,
            )

        with self._get_lock("_session_lock", reentrant=True):
            if int(getattr(self, "_session_generation", 0)) != start_gen:
                return False
            current_norm = self._clean_setting_str("UTH_USERNAME").casefold()
            if current_norm and current_norm != active_norm:
                return False
            if self._sesskey and self._has_moodle_session_cookie():
                return True
            self._cookie_jar.set_cookie(ms_cookie)
            if mid_cookie is not None:
                self._cookie_jar.set_cookie(mid_cookie)
            self._sesskey = str(persisted.sesskey or "")
            self._session_owner = active_user
            self._session_authenticated_at = 0.0
            self._persisted_session_loaded_for = active_norm
            if persisted.user_id is not None and persisted.user_id > 1:
                self._cached_user_id = persisted.user_id
                self._cached_user_id_username = active_norm
            return True

    def _maybe_hydrate_persisted_session(
        self, *, require_sesskey: bool = True
    ) -> bool:
        """Attempt 0-RTT optimistic hydration from SessionStorePort once per account."""
        if self._is_demo_mode() or getattr(self, "_session_store", None) is None:
            return False
        active_norm = self._clean_setting_str("UTH_USERNAME").casefold()
        if not active_norm:
            return False
        should_hydrate = False
        with self._get_lock("_session_lock", reentrant=True):
            self._reset_session_if_account_changed()
            already_ready = bool(
                self._has_moodle_session_cookie()
                and (self._sesskey if require_sesskey else True)
            )
            if (
                not already_ready
                and getattr(self, "_persisted_session_loaded_for", "") != active_norm
            ):
                self._persisted_session_loaded_for = active_norm
                should_hydrate = True
        if not should_hydrate:
            return False
        return self.hydrate_persisted_session()

    def clear_session(self) -> None:
        """Clear HTML cookies, sesskey, portal token, cached userid, and owning username.

        Swaps ``_cookie_jar`` and resets ``_html_opener`` and Keep-Alive pool under
        ``_session_lock`` so any in-flight opener holds only a detached jar and this
        call stays instant.
        """
        with self._get_lock("_session_lock", reentrant=True):
            self._reset_keep_alive_pool()
            self._cookie_jar = CookieJar()
            self._html_opener = None
            self._sesskey = ""
            self._session_owner = ""
            self._session_authenticated_at = 0.0
            self._persisted_session_loaded_for = ""
            self._session_generation = int(getattr(self, "_session_generation", 0)) + 1
            self._portal_token = ""
            self._portal_token_username = ""
            self._cached_user_id = None
            self._cached_user_id_username = None

    def _reset_session_if_account_changed(self, username: str | None = None) -> None:
        """Drop stale HTML session cookies/sesskey/identity when the active account changes."""
        active_user = str(
            username if username is not None else getattr(settings, "UTH_USERNAME", "") or ""
        )
        active_norm = active_user.strip().casefold()
        with self._get_lock("_session_lock", reentrant=True):
            owner_changed = bool(
                self._session_owner
                and self._session_owner.strip().casefold() != active_norm
            )
            portal_owner = getattr(self, "_portal_token_username", "")
            uid_owner = getattr(self, "_cached_user_id_username", None)
            if owner_changed:
                self._reset_keep_alive_pool()
                self._cookie_jar = CookieJar()
                self._html_opener = None
                self._sesskey = ""
                self._session_owner = ""
                self._session_authenticated_at = 0.0
                self._persisted_session_loaded_for = ""
                self._session_generation = int(getattr(self, "_session_generation", 0)) + 1
            if portal_owner and portal_owner != active_norm:
                self._portal_token = ""
                self._portal_token_username = ""
            if uid_owner is not None and uid_owner != active_norm:
                self._cached_user_id = None
                self._cached_user_id_username = None

    @staticmethod
    def _is_demo_mode() -> bool:
        return is_demo_account(getattr(settings, "UTH_USERNAME", ""))

    @property
    def is_demo_mode(self) -> bool:
        return self._is_demo_mode()

    @staticmethod
    def _has_valid_demo_credentials() -> bool:
        return _verify_demo_credentials_cached(
            getattr(settings, "UTH_USERNAME", ""),
            getattr(settings, "UTH_PASSWORD", ""),
        )

    @property
    def moodle_site_origin(self) -> str:
        """The immutable trusted origin this client was configured to use."""
        return self._moodle_site.origin if self._moodle_site else ""

    @staticmethod
    def _clean_setting_str(attr: str) -> str:
        raw = getattr(settings, attr, "")
        return raw.strip() if isinstance(raw, str) else ""

    def _cached_ws_token_matches_active_account(
        self, *, backfill_owner: bool = False
    ) -> bool:
        """Return True if cached MOODLE_WS_TOKEN matches site origin and active username."""
        token = self._clean_setting_str("MOODLE_WS_TOKEN")
        if not token or not self.moodle_site_origin:
            return False
        if self._clean_setting_str("MOODLE_WS_TOKEN_ORIGIN") != self.moodle_site_origin:
            return False
        active_user = self._clean_setting_str("UTH_USERNAME")
        if not active_user or is_demo_account(active_user):
            return False
        token_owner = self._clean_setting_str("MOODLE_WS_TOKEN_USERNAME")
        if token_owner:
            return token_owner.casefold() == active_user.casefold()
        if backfill_owner:
            try:
                settings.MOODLE_WS_TOKEN_USERNAME = active_user
            except Exception:
                pass
        return True

    @property
    def has_site_credentials(self) -> bool:
        """Whether this client can authenticate only to its configured site."""
        if self._is_demo_mode():
            return self._moodle_site is not None and self._has_valid_demo_credentials()
        return bool(
            self._cached_ws_token_matches_active_account()
            or self._stored_credentials_match_site()
        )

    def _stored_credentials_match_site(self) -> bool:
        """Keep exactly unstamped legacy credentials on courses, never on THNN."""
        if (
            not self.moodle_site_origin
            or not settings.UTH_USERNAME
            or not settings.UTH_PASSWORD
        ):
            return False
        credential_site = moodle_site_from_origin(
            settings.UTH_CREDENTIALS_ORIGIN
        )
        if credential_site is not None:
            return credential_site.origin == self.moodle_site_origin
        return (
            settings.UTH_CREDENTIALS_ORIGIN == ""
            and self.moodle_site_origin == COURSES_MOODLE_SITE.origin
        )

    def can_authenticate_html_session(self) -> bool:
        """Whether stored UTH SSO credentials may authenticate an HTML WebView session.

        Requires a trusted Moodle site origin, non-demo non-empty credentials, and an
        explicitly stamped ``UTH_CREDENTIALS_ORIGIN`` matching a trusted UTH Moodle site
        (never unstamped ``""``). Unlike ``_get_ws_token()``, verified UTH SSO credentials
        work across ``courses`` and ``thnn`` HTML login forms.
        """
        if self._is_demo_mode() or not self.moodle_site_origin:
            return False
        username = str(getattr(settings, "UTH_USERNAME", "") or "").strip()
        password = str(getattr(settings, "UTH_PASSWORD", "") or "")
        if not username or not password.strip():
            return False
        credential_site = moodle_site_from_origin(
            getattr(settings, "UTH_CREDENTIALS_ORIGIN", "")
        )
        return credential_site is not None

    def can_access_web_session(self) -> bool:
        """Whether this client may access Moodle web/AJAX sessions (including Demo Mode).

        Keeps ``can_authenticate_html_session() == False`` in Demo Mode while permitting
        offline Demo web reads and live UTH SSO / legacy site-matched web sessions.
        """
        if self._is_demo_mode():
            return self._moodle_site is not None and self._has_valid_demo_credentials()
        return bool(
            self.can_authenticate_html_session()
            or self._stored_credentials_match_site()
        )

    def _throttle(self):
        """Ensure minimum interval between API calls across concurrent threads."""
        with self._get_lock("_throttle_lock"):
            now = time.monotonic()
            last_call = float(getattr(self, "_last_call_time", 0.0))
            next_allowed = last_call + self._MIN_INTERVAL
            if now < next_allowed:
                sleep_for = next_allowed - now
                self._last_call_time = next_allowed
            else:
                sleep_for = 0.0
                self._last_call_time = now
        if sleep_for > 0:
            time.sleep(sleep_for)

    def _ensure_html_opener(self):
        if self._is_demo_mode():
            return _DemoHtmlOpener(self.moodle_site_origin)
        with self._get_lock("_session_lock", reentrant=True):
            if self._html_opener is None:
                ka_handler = self._get_keep_alive_handler()
                opener = urllib.request.build_opener(
                    ka_handler,
                    urllib.request.HTTPCookieProcessor(self._cookie_jar),
                    _SameMoodleOriginRedirectHandler(self.moodle_site_origin),
                )
                if hasattr(opener, "addheaders"):
                    opener.addheaders = [("User-Agent", _DEFAULT_UA)]
                self._html_opener = opener
            return self._html_opener

    def _ensure_no_redirect_opener(self):
        with self._get_lock("_session_lock", reentrant=True):
            ka_handler = self._get_keep_alive_handler()
            key = (id(self._cookie_jar), id(ka_handler))
            opener = getattr(self, "_no_redirect_opener", None)
            if opener is None or getattr(self, "_no_redirect_opener_key", None) != key:
                opener = urllib.request.build_opener(
                    ka_handler,
                    urllib.request.HTTPCookieProcessor(self._cookie_jar),
                    _NoRedirectHandler(),
                )
                if hasattr(opener, "addheaders"):
                    opener.addheaders = [("User-Agent", _DEFAULT_UA)]
                self._no_redirect_opener = opener
                self._no_redirect_opener_key = key
            return opener

    def _open_html(
        self,
        path: str,
        *,
        data: dict[str, str] | None = None,
        timeout: float = 20,
    ) -> tuple[str, str]:
        tls_opener = getattr(self._get_open_session_meta_local(), "html_opener", None)
        opener = tls_opener if tls_opener is not None else self._ensure_html_opener()
        origin = self.moodle_site_origin
        url = urllib.parse.urljoin(f"{origin}/", path.lstrip("/"))
        encoded = urllib.parse.urlencode(data).encode() if data is not None else None
        request = urllib.request.Request(
            url,
            data=encoded,
            method="POST" if data is not None else "GET",
            headers={
                "User-Agent": _DEFAULT_UA,
                "Accept": "text/html",
                "Accept-Encoding": "gzip",
            },
        )
        try:
            with opener.open(request, timeout=timeout) as response:
                status = int(getattr(response, "status", 200) or 200)
                final_url = response.geturl()
                parsed = urllib.parse.urlsplit(final_url)
                final_origin = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
                if final_origin != origin:
                    raise ValueError("Moodle web response changed origin")
                resp_headers = getattr(response, "headers", None)
                self._record_server_date_from_headers(resp_headers)
                resp_ct = (
                    str(resp_headers.get("Content-Type") or "")
                    if resp_headers is not None and hasattr(resp_headers, "get")
                    else ""
                )
                body = _read_html_response_bytes(response, max_bytes=2 * 1024 * 1024)
        except urllib.error.HTTPError as exc:
            notice = self._inspect_http_error_for_maintenance(exc, url)
            if notice is not None:
                _close_response_quietly(exc)
                raise UthMaintenanceError(notice) from exc
            raise
        notice = self._inspect_payload_for_maintenance(
            status=status,
            body=body,
            content_type=resp_ct,
            url=final_url,
        )
        if notice is not None:
            raise UthMaintenanceError(notice)
        return final_url, body.decode("utf-8", errors="replace")

    def get_sesskey(self) -> str:
        """Return current authenticated Moodle session ``sesskey`` if available."""
        with self._get_lock("_session_lock", reentrant=True):
            self._reset_session_if_account_changed()
            return self._sesskey or ""

    @staticmethod
    def _is_ajax_session_error(resp: Any) -> bool:
        """Return whether a Moodle AJAX response dict signals an expired/invalid session."""
        if not isinstance(resp, dict) or not resp.get("error"):
            return False
        exc_info = resp.get("exception")
        exc_text = ""
        if isinstance(exc_info, dict):
            exc_text = (
                f"{exc_info.get('errorcode') or ''} {exc_info.get('message') or ''}"
            )
        elif exc_info:
            exc_text = str(exc_info)
        err_text = (
            f"{resp.get('errorcode') or ''} {resp.get('message') or ''} {exc_text}"
        ).lower()
        return any(
            marker in err_text
            for marker in (
                "requirelogin",
                "requireslogin",
                "invalidsesskey",
                "sesskey",
                "sessionipnomatch",
            )
        )

    @staticmethod
    def _is_html_session_expired(final_url: str, html_text: str = "") -> bool:
        if urllib.parse.urlsplit(str(final_url or "")).path.endswith("/login/index.php"):
            return True
        if isinstance(html_text, str) and "sessionipnomatch" in html_text.lower():
            return True
        return False

    def ensure_live_session(
        self,
        *,
        max_idle_seconds: float = 900.0,
        probe_timeout: float = _LIVE_SESSION_PROBE_TIMEOUT,
    ) -> bool:
        """Verify the Moodle HTML cookie session is still alive without holding ``_session_lock`` across HTTP."""
        if self._is_demo_mode() or not self.moodle_site_origin:
            return False

        self._maybe_hydrate_persisted_session(require_sesskey=True)

        with self._get_lock("_session_lock", reentrant=True):
            self._reset_session_if_account_changed()
            entry_user = (
                str(getattr(settings, "UTH_USERNAME", "") or "").strip().casefold()
            )
            sesskey = self._sesskey
            has_cookie = self._has_moodle_session_cookie()
            auth_at = float(getattr(self, "_session_authenticated_at", 0.0) or 0.0)
            owner = str(getattr(self, "_session_owner", "") or "").strip().casefold()
            gen = int(getattr(self, "_session_generation", 0))

        if (
            bool(entry_user)
            and has_cookie
            and auth_at > 0.0
            and (time.monotonic() - auth_at) < max_idle_seconds
            and (not owner or owner == entry_user)
        ):
            return True
        if not sesskey or not has_cookie:
            return bool(
                self._relogin_for_stale_generation(gen)
                if sesskey
                else self.login_session()
            )

        budget = min(self._LIVE_SESSION_PROBE_TIMEOUT, max(0.1, float(probe_timeout)))
        probe_start = time.perf_counter()

        meta = self._get_open_session_meta_local()
        prev_ajax_timeout = getattr(meta, "ajax_timeout", None)
        prev_no_auto_login = getattr(meta, "ajax_no_auto_login", False)
        prev_expected_gen = getattr(meta, "ajax_expected_gen", None)
        meta.ajax_timeout = budget
        meta.ajax_no_auto_login = True
        meta.ajax_expected_gen = gen
        try:
            resp = self.call_ajax_api("core_session_time_remaining")
        except Exception as exc:
            logger.debug("Session liveness AJAX probe failed (%s)", type(exc).__name__)
            resp = None
        finally:
            meta.ajax_timeout = prev_ajax_timeout
            meta.ajax_no_auto_login = prev_no_auto_login
            meta.ajax_expected_gen = prev_expected_gen

        probe_state = (
            "maintenance"
            if getattr(self, "last_maintenance_notice", None) is not None
            else "fallback"
        )
        if isinstance(resp, dict) and not resp.get("error"):
            data = resp.get("data")
            if (
                isinstance(data, dict)
                and "userid" in data
                and data.get("userid") is not None
            ):
                try:
                    userid = int(data["userid"])
                    remaining = int(data.get("timeremaining") or 0)
                except (TypeError, ValueError):
                    userid = -1
                    remaining = -1
                if userid > 0 and remaining > 60:
                    probe_state = "alive"
                elif userid == 0 or (userid > 0 and remaining <= 60):
                    probe_state = "expired"
        elif self._is_ajax_session_error(resp):
            probe_state = "expired"

        if probe_state == "fallback":
            with self._get_lock("_session_lock", reentrant=True):
                self._reset_session_if_account_changed()
                pre_html_user = (
                    str(getattr(settings, "UTH_USERNAME", "") or "").strip().casefold()
                )
                pre_html_gen = int(getattr(self, "_session_generation", 0))
                pre_html_sesskey = self._sesskey
                pre_html_has_cookie = self._has_moodle_session_cookie()
                if pre_html_user != entry_user or not pre_html_user:
                    return False
                if pre_html_gen != gen:
                    return bool(pre_html_sesskey and pre_html_has_cookie)
                if not pre_html_sesskey or not pre_html_has_cookie:
                    probe_state = "expired"
                    probe_opener = None
                else:
                    probe_opener = self._ensure_html_opener()

            if probe_state == "fallback":
                elapsed = max(0.0, time.perf_counter() - probe_start)
                remaining_budget = budget - elapsed
                if remaining_budget <= 0.05:
                    probe_state = "network_error"
                else:
                    prev_tls_opener = getattr(meta, "html_opener", None)
                    meta.html_opener = probe_opener
                    try:
                        final_url, _ = self._open_html("/my/", timeout=remaining_budget)
                    except UthMaintenanceError:
                        probe_state = "maintenance"
                    except urllib.error.HTTPError as exc:
                        try:
                            logger.debug(
                                "Session liveness HTML probe failed (HTTPError %s)",
                                getattr(exc, "code", "?"),
                            )
                        finally:
                            exc.close()
                        probe_state = "network_error"
                    except Exception as exc:
                        logger.debug(
                            "Session liveness HTML probe failed (%s)",
                            type(exc).__name__,
                        )
                        probe_state = "network_error"
                    else:
                        if urllib.parse.urlsplit(final_url).path.endswith(
                            "/login/index.php"
                        ):
                            probe_state = "expired"
                        else:
                            probe_state = "alive"
                    finally:
                        meta.html_opener = prev_tls_opener

        with self._get_lock("_session_lock", reentrant=True):
            self._reset_session_if_account_changed()
            current_user = (
                str(getattr(settings, "UTH_USERNAME", "") or "").strip().casefold()
            )
            current_gen = int(getattr(self, "_session_generation", 0))
            if current_user != entry_user or not current_user:
                return False
            if current_gen != gen:
                return bool(self._sesskey and self._has_moodle_session_cookie())
            if probe_state == "alive":
                if self._sesskey and self._has_moodle_session_cookie():
                    self._session_authenticated_at = time.monotonic()
                    return True
                return False
            if probe_state == "maintenance":
                return False
            if probe_state == "network_error":
                return self._has_moodle_session_cookie()

        return bool(self._relogin_for_stale_generation(gen))

    def get_session_cookies(
        self,
        *,
        ensure_login: bool = True,
        verify_live: bool = False,
        force_relogin: bool = False,
    ) -> list[dict[str, Any]]:
        """Return host-only cookie dicts from this client's cookie jar for WebView injection."""
        site_host = (
            urllib.parse.urlsplit(self.moodle_site_origin).hostname or ""
        ).casefold()
        if not site_host or self._is_demo_mode():
            return []

        meta = self._get_open_session_meta_local()
        meta.last_cookie_export_error = ""
        if ensure_login and not force_relogin:
            self._maybe_hydrate_persisted_session(require_sesskey=False)
        action = "none"
        had_sesskey = False
        prev_shared_err = ""
        with self._get_lock("_session_lock", reentrant=True):
            self._reset_session_if_account_changed()
            entry_user = (
                str(getattr(settings, "UTH_USERNAME", "") or "").strip().casefold()
            )
            had_sesskey = bool(self._sesskey)
            has_cookie = self._has_moodle_session_cookie()
            auth_at = float(getattr(self, "_session_authenticated_at", 0.0) or 0.0)
            owner = str(getattr(self, "_session_owner", "") or "").strip().casefold()
            cookie_fresh = bool(
                entry_user
                and has_cookie
                and auth_at > 0.0
                and (time.monotonic() - auth_at) < 900.0
                and (not owner or owner == entry_user)
            )
            prev_shared_err = self._last_login_error
            if force_relogin:
                action = "force"
            elif ensure_login and verify_live:
                action = "none" if cookie_fresh else "verify_live"
            elif ensure_login and not cookie_fresh and (not had_sesskey or not has_cookie):
                action = "login"

        if action != "none":
            meta.session_login_error = None

        auth_ok = True
        if action == "force":
            try:
                auth_ok = bool(self.login_session(force=True))
            except Exception as exc:
                logger.warning(
                    "Forced session login before cookie export failed (%s)",
                    type(exc).__name__,
                )
                return []
        elif action == "verify_live":
            try:
                if (
                    not had_sesskey
                    and not has_cookie
                    and getattr(self.login_session, "__func__", None)
                    is MoodleClient.login_session
                ):
                    auth_ok = bool(self.login_session(require_sesskey=False))
                else:
                    auth_ok = bool(self.ensure_live_session())
            except Exception as exc:
                logger.warning(
                    "Session liveness check before cookie export failed (%s)",
                    type(exc).__name__,
                )
                auth_ok = False
        elif action == "login":
            try:
                if (
                    not had_sesskey
                    and getattr(self.login_session, "__func__", None)
                    is MoodleClient.login_session
                ):
                    auth_ok = bool(self.login_session(require_sesskey=False))
                else:
                    auth_ok = bool(
                        self.login_session(force=True)
                        if had_sesskey
                        else self.login_session()
                    )
            except Exception as exc:
                logger.warning(
                    "Session login before cookie export failed (%s)",
                    type(exc).__name__,
                )
                auth_ok = False

        call_err = ""
        if action != "none":
            tls_err = getattr(meta, "session_login_error", None)
            if isinstance(tls_err, str):
                call_err = tls_err
            elif self._last_login_error != prev_shared_err:
                call_err = self._last_login_error
            meta.last_cookie_export_error = call_err

        with self._get_lock("_session_lock", reentrant=True):
            self._reset_session_if_account_changed()
            if self._is_demo_mode():
                return []
            current_user = (
                str(getattr(settings, "UTH_USERNAME", "") or "").strip().casefold()
            )
            if action != "none" and current_user != entry_user:
                return []
            if not auth_ok and not (
                call_err == "quiz_session_active"
                and self._has_moodle_session_cookie()
            ):
                return []

            cookies: list[dict[str, Any]] = []
            for cookie in list(self._cookie_jar):
                if not cookie.name or cookie.value is None:
                    continue
                cookie_domain = (
                    str(getattr(cookie, "domain", "") or "")
                    .strip()
                    .lstrip(".")
                    .casefold()
                )
                if cookie_domain != site_host:
                    continue
                rest = getattr(cookie, "_rest", None) or {}
                http_only = any(str(k).casefold() == "httponly" for k in rest.keys())
                same_site: str | None = None
                for key, val in rest.items():
                    if str(key).casefold() == "samesite":
                        text = str(val).strip() if val is not None else ""
                        same_site = text or None
                        break
                cookies.append(
                    {
                        "name": cookie.name,
                        "value": cookie.value,
                        "domain": site_host,
                        "domain_specified": False,
                        "path": cookie.path or "/",
                        "secure": bool(cookie.secure),
                        "expires": cookie.expires,
                        "httpOnly": http_only,
                        "sameSite": same_site,
                    }
                )
            return cookies

    def _resolve_same_origin_path(self, url: str) -> str:
        origin = self.moodle_site_origin
        if not origin:
            raise ValueError("Moodle site origin is not configured")
        raw = str(url or "").strip()
        if not raw or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in raw):
            raise ValueError("Invalid session URL")
        parsed = urllib.parse.urlsplit(raw)
        if parsed.scheme or parsed.netloc:
            if not _is_same_moodle_origin_url(raw, origin):
                raise ValueError("URL origin does not match Moodle site origin")
            return f"{parsed.path}?{parsed.query}" if parsed.query else (parsed.path or "/")
        resolved = urllib.parse.urljoin(f"{origin}/", raw.lstrip("/"))
        rp = urllib.parse.urlsplit(resolved)
        return f"{rp.path}?{rp.query}" if rp.query else (rp.path or "/")

    def submit_session_form(
        self,
        url: str,
        fields: dict[str, str],
        *,
        form_timeout: int = 20,
    ) -> tuple[str, str, bool]:
        """Submit a same-origin Moodle web form over authenticated session with retry."""
        path = self._resolve_same_origin_path(url)
        if self._is_demo_mode():
            raise RuntimeError("Demo mode is read-only")
        self._maybe_hydrate_persisted_session(require_sesskey=True)
        with self._get_lock("_session_lock", reentrant=True):
            self._reset_session_if_account_changed()
            needs_login = not self._sesskey

        if needs_login and not self.login_session():
            raise RuntimeError("Moodle session login failed")

        post_fields = {str(k): str(v) for k, v in (fields or {}).items()}
        for attempt in range(2):
            with self._get_lock("_session_lock", reentrant=True):
                self._reset_session_if_account_changed()
                gen = int(getattr(self, "_session_generation", 0))
                owner = str(getattr(self, "_session_owner", "") or "")
                if "sesskey" in post_fields and self._sesskey:
                    post_fields["sesskey"] = self._sesskey
            try:
                final_url, html_text = self._open_html(
                    path, data=post_fields, timeout=form_timeout
                )
            except urllib.error.HTTPError as exc:
                try:
                    reason_text = f"{getattr(exc, 'msg', '')} {getattr(exc, 'reason', '')}"
                    redirect_target = str(
                        getattr(exc, "filename", "") or getattr(exc, "url", "") or ""
                    )
                    if "Untrusted Moodle redirect" in reason_text and redirect_target:
                        return redirect_target, "", True
                    raise
                finally:
                    exc.close()
            with self._get_lock("_session_lock", reentrant=True):
                current_gen = int(getattr(self, "_session_generation", 0))
                current_owner = str(getattr(self, "_session_owner", "") or "")
                if current_gen != gen and (
                    not self._sesskey or (owner and current_owner != owner)
                ):
                    raise RuntimeError("Moodle session expired")
            if self._is_html_session_expired(final_url, html_text):
                with self._get_lock("_session_lock", reentrant=True):
                    if int(getattr(self, "_session_generation", 0)) == gen:
                        self._session_authenticated_at = 0.0
                if attempt == 0:
                    if not self._relogin_for_stale_generation(gen):
                        raise RuntimeError("Moodle session re-login failed")
                    continue
                raise RuntimeError("Moodle session expired")
            with self._get_lock("_session_lock", reentrant=True):
                if int(getattr(self, "_session_generation", 0)) == gen and self._sesskey:
                    self._session_authenticated_at = time.monotonic()
            return final_url, html_text, False
        raise RuntimeError("Moodle session expired")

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
        """Fetch raw response bytes for same-origin Moodle resources with auto-login recovery."""
        path = self._resolve_same_origin_path(url)
        origin = self.moodle_site_origin
        req_method = (method or "GET").upper()
        target_url = urllib.parse.urljoin(f"{origin}/", path.lstrip("/"))
        if self._is_demo_mode():
            meta = self._get_open_session_meta_local()
            meta.has_set_cookie = False
            if not self._has_valid_demo_credentials():
                self._last_login_error = "invalid_credentials"
                raise RuntimeError("Moodle session login failed")
            if req_method not in {"GET", "HEAD"}:
                return (
                    403,
                    target_url,
                    "text/plain; charset=utf-8",
                    b"Demo mode is read-only",
                )
            demo_bytes = get_demo_file_bytes(target_url)
            if demo_bytes is not None:
                ct = _demo_mime_for_path(urllib.parse.urlsplit(target_url).path)
                payload = b"" if req_method == "HEAD" else demo_bytes[:max_bytes]
                return 200, target_url, ct, payload
            final_url, html_text, redirected = render_demo_session_html(target_url)
            if redirected:
                return 302, final_url, "text/plain", b""
            ct = (
                "text/calendar; charset=utf-8"
                if urllib.parse.urlsplit(final_url).path == "/calendar/export.php"
                else "text/html; charset=utf-8"
            )
            raw = html_text.encode("utf-8")[:max_bytes]
            return 200, final_url, ct, (b"" if req_method == "HEAD" else raw)
        headers: dict[str, str] = {
            "User-Agent": _DEFAULT_UA,
            "Accept": accept,
            "Accept-Encoding": "gzip",
        }
        if body is not None and content_type:
            headers["Content-Type"] = content_type

        if not path.startswith("/login/index.php"):
            self._maybe_hydrate_persisted_session(require_sesskey=True)

        with self._get_lock("_session_lock", reentrant=True):
            self._reset_session_if_account_changed()
            needs_login = bool(not self._sesskey and not path.startswith("/login/index.php"))
        if needs_login:
            self.login_session()
        with self._get_lock("_session_lock", reentrant=True):
            opener = self._ensure_html_opener()
            gen = int(getattr(self, "_session_generation", 0))
            owner = str(getattr(self, "_session_owner", "") or "")

        meta = self._get_open_session_meta_local()
        meta.has_set_cookie = False

        for attempt in range(2):
            request = urllib.request.Request(
                target_url,
                data=body if req_method == "POST" else None,
                method=req_method,
                headers=headers,
            )
            _OPEN_SESSION_REDIRECT_STATE.has_set_cookie = False
            attempt_has_set_cookie = False
            try:
                with opener.open(request, timeout=timeout) as response:
                    status = int(getattr(response, "status", 200) or 200)
                    final_url = response.geturl()
                    resp_headers = getattr(response, "headers", None)
                    if resp_headers is None and hasattr(response, "info"):
                        resp_headers = response.info()
                    self._record_server_date_from_headers(resp_headers)
                    attempt_has_set_cookie = bool(
                        getattr(_OPEN_SESSION_REDIRECT_STATE, "has_set_cookie", False)
                        or _headers_have_set_cookie(resp_headers)
                    )
                    resp_ct = str(
                        response.headers.get("Content-Type", "application/octet-stream")
                    )
                    raw = _read_raw_with_optional_gzip(response, max_bytes)
            except urllib.error.HTTPError as exc:
                try:
                    attempt_has_set_cookie = bool(
                        getattr(_OPEN_SESSION_REDIRECT_STATE, "has_set_cookie", False)
                        or _headers_have_set_cookie(getattr(exc, "headers", None))
                    )
                    meta.has_set_cookie = attempt_has_set_cookie
                    reason_text = f"{getattr(exc, 'msg', '')} {getattr(exc, 'reason', '')}"
                    redirect_target = str(
                        getattr(exc, "filename", "") or getattr(exc, "url", "") or ""
                    )
                    if "Untrusted Moodle redirect" in reason_text and redirect_target:
                        return 302, redirect_target, "text/plain", b""
                    err_ct = str(
                        exc.headers.get("Content-Type", "text/html; charset=utf-8")
                        if exc.headers
                        else "text/html; charset=utf-8"
                    )
                    err_body = _read_raw_with_optional_gzip(
                        exc, min(max_bytes, 512 * 1024)
                    )
                    maint_notice = detect_uth_maintenance(
                        status=int(exc.code),
                        body=err_body[:65536],
                        content_type=err_ct,
                        source=self._maintenance_source(target_url),
                    )
                    if maint_notice is not None:
                        self._confirm_subpath_maintenance_if_needed(
                            status=int(exc.code),
                            notice=maint_notice,
                            url=str(exc.geturl() or target_url),
                        )
                    return int(exc.code), str(exc.geturl() or target_url), err_ct, err_body
                finally:
                    exc.close()
            finally:
                _OPEN_SESSION_REDIRECT_STATE.has_set_cookie = False

            parsed = urllib.parse.urlsplit(final_url)
            final_origin = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
            if final_origin != origin:
                raise ValueError("Moodle response changed origin")
            if status in (403, 502, 503) or "html" in resp_ct.lower():
                self._inspect_payload_for_maintenance(
                    status=status,
                    body=raw,
                    content_type=resp_ct,
                    url=final_url,
                )
            elif 200 <= status < 400:
                self._clear_maintenance()
            if parsed.path.endswith("/login/index.php") and not path.startswith("/login/index.php"):
                with self._get_lock("_session_lock", reentrant=True):
                    if int(getattr(self, "_session_generation", 0)) == gen:
                        self._session_authenticated_at = 0.0
                if attempt == 0:
                    need_relogin = False
                    with self._get_lock("_session_lock", reentrant=True):
                        current_gen = int(getattr(self, "_session_generation", 0))
                        current_owner = str(getattr(self, "_session_owner", "") or "")
                        if current_gen != gen:
                            if not self._sesskey or (owner and current_owner != owner):
                                raise RuntimeError("Moodle session expired")
                            gen = current_gen
                            owner = current_owner
                            opener = self._ensure_html_opener()
                        else:
                            need_relogin = True
                    if need_relogin:
                        if not self._relogin_for_stale_generation(gen):
                            raise RuntimeError("Moodle session expired")
                        with self._get_lock("_session_lock", reentrant=True):
                            gen = int(getattr(self, "_session_generation", 0))
                            owner = str(getattr(self, "_session_owner", "") or "")
                            opener = self._ensure_html_opener()
                    continue
                raise RuntimeError("Moodle session expired")

            with self._get_lock("_session_lock", reentrant=True):
                current_gen = int(getattr(self, "_session_generation", 0))
                current_owner = str(getattr(self, "_session_owner", "") or "")
                if current_gen != gen and (
                    not self._sesskey or (owner and current_owner != owner)
                ):
                    raise RuntimeError("Moodle session expired")
                if self._sesskey and not parsed.path.endswith("/login/index.php"):
                    self._session_authenticated_at = time.monotonic()
            meta.has_set_cookie = attempt_has_set_cookie
            return status, final_url, resp_ct, raw

        raise RuntimeError("Moodle session expired")

    def open_session_url(self, url: str) -> tuple[str, str, bool]:
        """Open a same-origin Moodle web page using cookie session, recovering once on expiry."""
        path = self._resolve_same_origin_path(url)
        if self._is_demo_mode():
            if not self._has_valid_demo_credentials():
                self._last_login_error = "invalid_credentials"
                raise RuntimeError("Moodle session login failed")
            resolved_url = urllib.parse.urljoin(f"{self.moodle_site_origin}/", path.lstrip("/"))
            return render_demo_session_html(resolved_url)
        self._maybe_hydrate_persisted_session(require_sesskey=True)
        with self._get_lock("_session_lock", reentrant=True):
            self._reset_session_if_account_changed()
            needs_login = not self._sesskey

        if needs_login and not self.login_session():
            raise RuntimeError("Moodle session login failed")

        for attempt in range(2):
            with self._get_lock("_session_lock", reentrant=True):
                self._reset_session_if_account_changed()
                gen = int(getattr(self, "_session_generation", 0))
                owner = str(getattr(self, "_session_owner", "") or "")
            try:
                final_url, html_text = self._open_html(path)
            except urllib.error.HTTPError as exc:
                try:
                    reason_text = f"{getattr(exc, 'msg', '')} {getattr(exc, 'reason', '')}"
                    redirect_target = str(
                        getattr(exc, "filename", "") or getattr(exc, "url", "") or ""
                    )
                    if "Untrusted Moodle redirect" in reason_text and redirect_target:
                        return redirect_target, "", True
                    raise
                finally:
                    exc.close()
            with self._get_lock("_session_lock", reentrant=True):
                current_gen = int(getattr(self, "_session_generation", 0))
                current_owner = str(getattr(self, "_session_owner", "") or "")
                if current_gen != gen and (
                    not self._sesskey or (owner and current_owner != owner)
                ):
                    raise RuntimeError("Moodle session expired")
            if self._is_html_session_expired(final_url, html_text):
                with self._get_lock("_session_lock", reentrant=True):
                    if int(getattr(self, "_session_generation", 0)) == gen:
                        self._session_authenticated_at = 0.0
                if attempt == 0:
                    if not self._relogin_for_stale_generation(gen):
                        raise RuntimeError("Moodle session re-login failed")
                    continue
                raise RuntimeError("Moodle session expired")
            with self._get_lock("_session_lock", reentrant=True):
                if int(getattr(self, "_session_generation", 0)) == gen and self._sesskey:
                    self._session_authenticated_at = time.monotonic()
            return final_url, html_text, False
        raise RuntimeError("Moodle session expired")

    def post_session_multipart(
        self,
        url: str,
        fields: Sequence[tuple[str, str]],
        file_field: str,
        filename: str,
        *,
        source_path: Path | str | None = None,
        raw_bytes: bytes | None = None,
        file_bytes: bytes | None = None,
        content_type: str = "application/octet-stream",
        cancel_event: threading.Event | None = None,
        on_progress: Callable[[int, int, float], None] | None = None,
        timeout: float = 120.0,
    ) -> dict[str, Any]:
        """Stream a same-origin multipart upload over the warm authenticated session.

        Uses FD-pinned ``_MultipartStreamReader`` with explicit ``Content-Length``
        (``encode_chunked=False``), fails closed in Demo Mode, never retries a consumed
        stream, and always closes ``reader`` in ``finally``.
        """
        if self._is_demo_mode():
            return {"error": "Demo mode is read-only", "errorcode": "demo_read_only"}
        if raw_bytes is not None and file_bytes is not None:
            raise ValueError("Provide either raw_bytes or file_bytes, not both")
        payload_bytes = raw_bytes if raw_bytes is not None else file_bytes

        path = self._resolve_same_origin_path(url)
        origin = self.moodle_site_origin
        if not origin:
            return {"error": "Untrusted Moodle origin", "errorcode": "untrusted_site"}

        if cancel_event is not None and cancel_event.is_set():
            raise UploadCancelledError("Upload cancelled by user")

        with self._get_lock("_session_lock", reentrant=True):
            self._reset_session_if_account_changed()
            needs_login = not self._sesskey
        if needs_login and not self.login_session():
            return {
                "error": "Moodle session login failed",
                "errorcode": "servicerequireslogin",
            }

        with self._get_lock("_session_lock", reentrant=True):
            self._reset_session_if_account_changed()
            if not self._sesskey:
                return {
                    "error": "Moodle session login failed",
                    "errorcode": "servicerequireslogin",
                }
            gen = int(getattr(self, "_session_generation", 0))
            opener = self._ensure_html_opener()

        full_url = urllib.parse.urljoin(f"{origin}/", path.lstrip("/"))
        reader = _MultipartStreamReader(
            fields=fields,
            file_field=file_field,
            filename=filename,
            source_path=source_path,
            raw_bytes=payload_bytes,
            content_type=content_type,
            cancel_event=cancel_event,
            on_progress=on_progress,
        )
        try:
            request = urllib.request.Request(
                full_url,
                data=reader,
                method="POST",
                headers={
                    "User-Agent": _DEFAULT_UA,
                    "Content-Type": f"multipart/form-data; boundary={reader.boundary}",
                    "Content-Length": str(reader.content_length),
                    "Accept": "application/json, */*",
                    "Accept-Encoding": "gzip",
                    "X-Requested-With": "XMLHttpRequest",
                },
            )
            try:
                with opener.open(request, timeout=timeout) as response:
                    status = int(getattr(response, "status", 200) or 200)
                    final_url = response.geturl()
                    parsed_url = urllib.parse.urlsplit(final_url)
                    final_origin = (
                        f"{parsed_url.scheme.lower()}://{parsed_url.netloc.lower()}"
                    )
                    if final_origin != origin:
                        return {
                            "error": "Moodle upload response changed origin",
                            "errorcode": "off_origin_redirect",
                        }
                    resp_headers = (
                        response.info()
                        if hasattr(response, "info")
                        else getattr(response, "headers", None)
                    )
                    resp_ct = (
                        str(resp_headers.get("Content-Type") or "")
                        if resp_headers is not None and hasattr(resp_headers, "get")
                        else ""
                    )
                    raw_body = _read_html_response_bytes(
                        response, max_bytes=_MAX_API_RESPONSE_BYTES
                    )
            except UploadCancelledError:
                raise
            except urllib.error.HTTPError as exc:
                try:
                    notice = self._inspect_http_error_for_maintenance(exc, full_url)
                    if notice is not None:
                        raise UthMaintenanceError(notice) from exc
                    return {
                        "error": f"HTTP {exc.code}",
                        "errorcode": f"http_{exc.code}",
                        "http_status": int(exc.code),
                    }
                finally:
                    _close_response_quietly(exc)

            notice = self._inspect_payload_for_maintenance(
                status=status,
                body=raw_body,
                content_type=resp_ct,
                url=final_url,
            )
            if notice is not None:
                raise UthMaintenanceError(notice)

            body_text = raw_body.decode("utf-8", errors="replace")
            if self._is_html_session_expired(final_url, body_text):
                return {
                    "error": "Moodle session expired",
                    "errorcode": "servicerequireslogin",
                }
            try:
                parsed = json.loads(body_text)
            except (json.JSONDecodeError, ValueError):
                return {
                    "error": "Invalid JSON response from upload endpoint",
                    "errorcode": "invalidresponse",
                    "http_status": status,
                }
            if not isinstance(parsed, dict):
                return {
                    "error": "Unexpected upload JSON structure",
                    "errorcode": "invalidresponse",
                    "http_status": status,
                }
            if not self._is_ajax_session_error(parsed):
                with self._get_lock("_session_lock", reentrant=True):
                    if int(getattr(self, "_session_generation", 0)) == gen and self._sesskey:
                        self._session_authenticated_at = time.monotonic()
            return parsed
        finally:
            reader.close()

    def post_session_form_no_redirect(
        self,
        url: str,
        form_data: Mapping[str, str] | Sequence[tuple[str, str]] | None = None,
        *,
        fields: Mapping[str, str] | Sequence[tuple[str, str]] | None = None,
        timeout: float = 30.0,
    ) -> FormSubmitOutcome:
        """POST a Moodle form without auto-following 3xx redirects.

        Distinguishes Moodle's explicit HTTP 303/302 redirect on mutation success from an
        HTTP 200 form re-render (validation failure / stale ``lastmodified``). Fails closed
        in Demo Mode and never auto-retries mutation POSTs.
        """
        if self._is_demo_mode():
            return FormSubmitOutcome(
                ok=False,
                status=403,
                error_code="demo_read_only",
                redirected=False,
            )

        data_source = form_data if form_data is not None else fields
        if data_source is None:
            pairs: list[tuple[str, str]] = []
        elif isinstance(data_source, Mapping):
            pairs = [(str(k), str(v)) for k, v in data_source.items()]
        else:
            pairs = [(str(k), str(v)) for k, v in data_source]

        path = self._resolve_same_origin_path(url)
        origin = self.moodle_site_origin
        if not origin:
            return FormSubmitOutcome(
                ok=False,
                status=0,
                error_code="untrusted_site",
                redirected=False,
            )

        with self._get_lock("_session_lock", reentrant=True):
            self._reset_session_if_account_changed()
            needs_login = not self._sesskey
        if needs_login and not self.login_session():
            return FormSubmitOutcome(
                ok=False,
                status=401,
                error_code="login_failed",
                redirected=False,
            )

        with self._get_lock("_session_lock", reentrant=True):
            self._reset_session_if_account_changed()
            if not self._sesskey:
                return FormSubmitOutcome(
                    ok=False,
                    status=401,
                    error_code="login_failed",
                    redirected=False,
                )
            gen = int(getattr(self, "_session_generation", 0))
            opener = self._ensure_no_redirect_opener()

        full_url = urllib.parse.urljoin(f"{origin}/", path.lstrip("/"))
        encoded = urllib.parse.urlencode(pairs).encode("utf-8")
        request = urllib.request.Request(
            full_url,
            data=encoded,
            method="POST",
            headers={
                "User-Agent": _DEFAULT_UA,
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "text/html,application/xhtml+xml,*/*",
                "Accept-Encoding": "gzip",
            },
        )
        try:
            with opener.open(request, timeout=timeout) as response:
                status = int(getattr(response, "status", 200) or 200)
                resp_headers = (
                    response.info()
                    if hasattr(response, "info")
                    else getattr(response, "headers", None)
                )
                location = (
                    str(resp_headers.get("Location") or "").strip()
                    if resp_headers is not None and hasattr(resp_headers, "get")
                    else ""
                )
                resp_ct = (
                    str(resp_headers.get("Content-Type") or "")
                    if resp_headers is not None and hasattr(resp_headers, "get")
                    else ""
                )
                raw_body = _read_html_response_bytes(response, max_bytes=2 * 1024 * 1024)
        except urllib.error.HTTPError as exc:
            try:
                notice = self._inspect_http_error_for_maintenance(exc, full_url)
                if notice is not None:
                    raise UthMaintenanceError(notice) from exc
                err_body, _ = read_bounded_error_body(exc, max_bytes=256 * 1024)
                return FormSubmitOutcome(
                    ok=False,
                    status=int(exc.code),
                    location="",
                    final_url=full_url,
                    html=err_body.decode("utf-8", errors="replace"),
                    error_code=f"http_{exc.code}",
                    redirected=False,
                )
            finally:
                _close_response_quietly(exc)

        notice = self._inspect_payload_for_maintenance(
            status=status,
            body=raw_body,
            content_type=resp_ct,
            url=full_url,
        )
        if notice is not None:
            raise UthMaintenanceError(notice)

        body_html = raw_body.decode("utf-8", errors="replace")
        is_redirect = status in (301, 302, 303, 307, 308) and bool(location)
        if is_redirect:
            resolved_loc = urllib.parse.urljoin(full_url, location)
            if not _is_same_moodle_origin_url(resolved_loc, origin):
                return FormSubmitOutcome(
                    ok=False,
                    status=status,
                    location=location,
                    final_url=resolved_loc,
                    html=body_html,
                    error_code="off_origin_redirect",
                    redirected=True,
                )
            if urllib.parse.urlsplit(resolved_loc).path.endswith("/login/index.php"):
                return FormSubmitOutcome(
                    ok=False,
                    status=status,
                    location=location,
                    final_url=resolved_loc,
                    html=body_html,
                    error_code="session_expired",
                    redirected=True,
                )
            with self._get_lock("_session_lock", reentrant=True):
                if int(getattr(self, "_session_generation", 0)) == gen and self._sesskey:
                    self._session_authenticated_at = time.monotonic()
            return FormSubmitOutcome(
                ok=status in (302, 303),
                status=status,
                location=location,
                final_url=resolved_loc,
                html=body_html,
                error_code="" if status in (302, 303) else f"http_{status}",
                redirected=True,
            )

        session_expired = self._is_html_session_expired(full_url, body_html)
        return FormSubmitOutcome(
            ok=False,
            status=status,
            location=location,
            final_url=full_url,
            html=body_html,
            error_code="session_expired" if session_expired else "form_rerendered",
            redirected=False,
        )

    @staticmethod
    def _extract_sesskey_from_html(html: str) -> str:
        """Extract Moodle ``sesskey`` from page HTML without extra network requests."""
        if not isinstance(html, str) or not html:
            return ""
        match = re.search(r'"sesskey":"([a-zA-Z0-9]+)"', html)
        if match:
            return match.group(1)
        match2 = re.search(r"sesskey=([a-zA-Z0-9]+)", html)
        if match2:
            return match2.group(1)
        return ""

    @staticmethod
    def _extract_userid_from_html(html: str) -> Optional[int]:
        """Extract authenticated Moodle ``userid`` (> 1) from HTML without extra requests.

        Matches Moodle 4.3 ``edly`` hyphenated ``data-user-id="..."``, Moodle 4.5
        ``data-userid="..."``, and ``M.cfg`` ``"userId":<n>`` / ``M.cfg.userId=<n>``.
        """
        if not isinstance(html, str) or not html:
            return None
        for pattern in (
            r'\bdata-user-?id\s*=\s*["\'](\d+)["\']',
            r'"userId"\s*:\s*(\d+)',
            r'\bM\.cfg\.userId\s*=\s*(\d+)',
        ):
            match = re.search(pattern, html)
            if match:
                try:
                    uid = int(match.group(1))
                except (TypeError, ValueError):
                    continue
                if uid > 1:
                    return uid
        return None

    def _has_moodle_session_cookie(self) -> bool:
        site_host = (
            urllib.parse.urlsplit(self.moodle_site_origin).hostname or ""
        ).casefold()
        with self._get_lock("_session_lock", reentrant=True):
            return any(
                getattr(cookie, "name", "").casefold() == "moodlesession"
                and bool(getattr(cookie, "value", ""))
                and (
                    not site_host
                    or str(getattr(cookie, "domain", "") or "")
                    .strip()
                    .lstrip(".")
                    .casefold()
                    == site_host
                )
                for cookie in list(self._cookie_jar)
            )

    def _verify_html_login_isolated(self, username: str, password: str) -> bool:
        """Verify credentials via HTML login using an ephemeral CookieJar & KeepAlive handler.

        Strictly never mutates ``self._cookie_jar``, ``self._sesskey``, ``self._session_owner``,
        ``self._cached_user_id``, ``self._html_opener``, ``self._session_store``, or global
        ``settings``. Respects ``QuizSessionLease`` so probing never kicks an active exam.
        """
        clean_user = str(username or "").strip()
        clean_pwd = str(password or "")
        if not self.moodle_site_origin:
            self._record_session_login_error("untrusted_site")
            return False
        if not clean_user or not clean_pwd:
            self._record_session_login_error("missing_credentials")
            return False
        try:
            session_key = quiz_session_key(self._moodle_site, clean_user)
        except ValueError:
            self._record_session_login_error("invalid_credentials")
            return False

        if _is_quiz_session_leased(session_key) or not _begin_quiz_session_login(session_key):
            self._record_session_login_error("quiz_session_active")
            return False

        temp_jar = CookieJar()
        temp_ka = KeepAliveHTTPSHandler(
            use_keep_alive=bool(getattr(self, "_use_keep_alive", True))
        )
        temp_opener = urllib.request.build_opener(
            temp_ka,
            urllib.request.HTTPCookieProcessor(temp_jar),
            _SameMoodleOriginRedirectHandler(self.moodle_site_origin),
        )
        if hasattr(temp_opener, "addheaders"):
            temp_opener.addheaders = [("User-Agent", _DEFAULT_UA)]

        meta = self._get_open_session_meta_local()
        prev_tls_opener = getattr(meta, "html_opener", None)
        meta.html_opener = temp_opener
        try:
            _, login_page = self._open_html("/login/index.php")
            parsed_login = _MoodleHtmlFormParser()
            parsed_login.feed(login_page)
            login_token = parsed_login.inputs.get("logintoken", "")
            if not login_token:
                self._record_session_login_error("server_error")
                return False

            final_url, post_html = self._open_html(
                "/login/index.php",
                data={
                    "anchor": "",
                    "logintoken": login_token,
                    "username": clean_user,
                    "password": clean_pwd,
                },
            )
            if urllib.parse.urlsplit(final_url).path.endswith("/login/index.php"):
                self._record_session_login_error("invalid_credentials")
                return False

            sesskey = self._extract_sesskey_from_html(post_html)
            has_cookie = any(
                getattr(c, "name", "").casefold() == "moodlesession"
                and bool(getattr(c, "value", ""))
                for c in list(temp_jar)
            )
            if not sesskey and not has_cookie:
                _, dashboard_page = self._open_html("/my/")
                sesskey = self._extract_sesskey_from_html(dashboard_page)
                has_cookie = any(
                    getattr(c, "name", "").casefold() == "moodlesession"
                    and bool(getattr(c, "value", ""))
                    for c in list(temp_jar)
                )
            if sesskey or has_cookie:
                self._record_session_login_error("")
                return True
            self._record_session_login_error("server_error")
            return False
        except UthMaintenanceError as e:
            self._record_maintenance(e.notice)
            return False
        except Exception as e:
            logger.warning(
                "Isolated HTML credential verification failed (%s): %s",
                type(e).__name__,
                _scrub_url_secrets(e),
            )
            self._record_session_login_error("network_error")
            return False
        finally:
            meta.html_opener = prev_tls_opener
            try:
                temp_ka.close()
            except Exception:
                pass
            _end_quiz_session_login(session_key)

    def login_session(
        self,
        username: str = None,
        password: str = None,
        force: bool = False,
        *,
        quiz_lease: QuizSessionLease | None = None,
        require_sesskey: bool = True,
        stale_generation: int | None = None,
        _persist_to_store: bool = True,
    ) -> bool:
        """Đăng nhập bằng form HTML để lấy MoodleSession và sesskey (SingleFlight + non-blocking clear_session)."""
        active_raw = str(getattr(settings, "UTH_USERNAME", "") or "")
        active_norm = normalize_demo_username(active_raw).casefold()
        if username is not None and (
            not isinstance(username, str) or not username.strip()
        ):
            self._record_session_login_error("invalid_credentials")
            return False
        if password is not None and (
            not isinstance(password, str) or password == ""
        ):
            if username is None or (
                bool(active_norm)
                and normalize_demo_username(username).casefold() == active_norm
            ):
                with self._get_lock("_session_lock", reentrant=True):
                    self._cookie_jar = CookieJar()
                    self._html_opener = None
                    self._sesskey = ""
                    self._session_owner = ""
                    self._session_authenticated_at = 0.0
                    self._session_generation = (
                        int(getattr(self, "_session_generation", 0)) + 1
                    )
            self._record_session_login_error("invalid_credentials")
            return False

        eff_user = active_raw if username is None else username
        target_norm = normalize_demo_username(eff_user).casefold()
        if password is None:
            if username is not None and (
                not active_norm or target_norm != active_norm
            ):
                self._record_session_login_error("invalid_credentials")
                return False
            eff_pwd = getattr(settings, "UTH_PASSWORD", "")
        else:
            eff_pwd = password

        if is_demo_account(eff_user):
            with self._get_lock("_session_lock", reentrant=True):
                canonical = normalize_demo_username(eff_user)
                is_mismatched_probe = (
                    username is not None
                    and bool(active_norm)
                    and canonical.casefold() != active_norm
                )
                if not is_mismatched_probe:
                    self._reset_session_if_account_changed(canonical)
                if not self.moodle_site_origin or not _verify_demo_credentials_cached(
                    eff_user, eff_pwd
                ):
                    if not is_mismatched_probe:
                        self._cookie_jar = CookieJar()
                        self._html_opener = None
                        self._sesskey = ""
                        self._session_owner = ""
                        self._session_authenticated_at = 0.0
                        self._session_generation = (
                            int(getattr(self, "_session_generation", 0)) + 1
                        )
                    self._record_session_login_error("invalid_credentials")
                    return False
                if username is None or (
                    bool(active_norm) and canonical.casefold() == active_norm
                ):
                    settings.MOODLE_WS_TOKEN = ""
                    settings.MOODLE_WS_TOKEN_ORIGIN = ""
                    settings.MOODLE_WS_TOKEN_USERNAME = ""
                if not is_mismatched_probe:
                    self._cookie_jar = CookieJar()
                    self._html_opener = None
                    self._sesskey = "demoSessKey2026"
                    self._session_owner = canonical
                    self._session_authenticated_at = 0.0
                    self._session_generation = (
                        int(getattr(self, "_session_generation", 0)) + 1
                    )
                self._record_session_login_error("")
                return True

        explicit_password_supplied = password is not None
        stored_password = str(getattr(settings, "UTH_PASSWORD", "") or "")
        username = str(eff_user or "").strip()
        password = str(eff_pwd or "")
        norm_user = username.casefold()
        must_verify_explicit = bool(
            explicit_password_supplied
            and (password != stored_password or norm_user != active_norm)
        )

        def _is_session_already_fresh_for_stale() -> bool:
            if must_verify_explicit or stale_generation is None or quiz_lease is not None:
                return False
            cur_gen = int(getattr(self, "_session_generation", 0))
            if cur_gen <= stale_generation:
                return False
            owner = str(getattr(self, "_session_owner", "") or "").strip().casefold()
            if owner and owner != norm_user:
                return False
            has_cookie = self._has_moodle_session_cookie()
            return bool(has_cookie and (self._sesskey if require_sesskey else True))

        # SingleFlight fast-path: coalesce concurrent callers waiting on an in-flight login
        # or short-circuit if another thread already refreshed past ``stale_generation``.
        # Never bypass verification when an explicit password differs from stored credentials.
        wait_flight: _InflightLogin | None = None
        with self._get_lock("_session_lock", reentrant=True):
            self._reset_session_if_account_changed(username)
            if _is_session_already_fresh_for_stale():
                self._record_session_login_error("")
                return True
            if (
                not must_verify_explicit
                and not force
                and stale_generation is None
                and self._sesskey
                and quiz_lease is None
            ):
                self._record_session_login_error("")
                return True
            existing_flight = getattr(self, "_inflight_login", None)
            if (
                not must_verify_explicit
                and existing_flight is not None
                and quiz_lease is None
                and existing_flight.user_norm == norm_user
                and (existing_flight.require_sesskey or not require_sesskey)
                and (
                    (
                        stale_generation is not None
                        and existing_flight.pre_gen >= stale_generation
                    )
                    or (not force and stale_generation is None)
                )
            ):
                wait_flight = existing_flight

        if wait_flight is not None:
            wait_flight.event.wait()
            if wait_flight.result:
                with self._get_lock("_session_lock", reentrant=True):
                    owner = str(getattr(self, "_session_owner", "") or "").strip().casefold()
                    still_valid = bool(
                        (not owner or owner == norm_user)
                        and (self._sesskey if require_sesskey else self._has_moodle_session_cookie())
                    )
                if still_valid:
                    self._record_session_login_error("")
                    return True
                self._record_session_login_error("session_invalidated")
                return False
            self._record_session_login_error(wait_flight.error or "network_error")
            return False

        did_authenticate = False
        with self._get_lock("_login_lock"):
            flight: _InflightLogin | None = None
            with self._get_lock("_session_lock", reentrant=True):
                self._reset_session_if_account_changed(username)

                if _is_session_already_fresh_for_stale():
                    self._record_session_login_error("")
                    return True

                if (
                    not must_verify_explicit
                    and not force
                    and stale_generation is None
                    and self._sesskey
                    and quiz_lease is None
                ):
                    self._record_session_login_error("")
                    return True

                if not self.moodle_site_origin or not username or not password:
                    self._record_session_login_error("invalid_credentials")
                    return False

                try:
                    session_key = quiz_session_key(self._moodle_site, username)
                except ValueError:
                    self._record_session_login_error("invalid_credentials")
                    return False
                if quiz_lease is not None and (
                    quiz_lease.session_key != session_key or not quiz_lease.is_active
                ):
                    self._record_session_login_error("quiz_session_lease_invalid")
                    return False

                if not _begin_quiz_session_login(session_key, lease=quiz_lease):
                    # Leave the existing cookie jar and sesskey intact while a quiz
                    # player holds this account/site session.
                    self._record_session_login_error("quiz_session_active")
                    return False

                pre_gen = int(getattr(self, "_session_generation", 0))
                flight = _InflightLogin(
                    user_norm=norm_user,
                    require_sesskey=require_sesskey,
                    pre_gen=pre_gen,
                    event=threading.Event(),
                )
                self._inflight_login = flight

                self._cookie_jar = CookieJar()
                self._html_opener = None
                self._sesskey = ""
                self._session_owner = ""
                self._session_authenticated_at = 0.0
                self._session_generation = pre_gen + 1
                start_gen = self._session_generation

            authenticated = False
            flight_error = ""
            login_jar = CookieJar()
            ka_handler = self._get_keep_alive_handler()
            login_opener = urllib.request.build_opener(
                ka_handler,
                urllib.request.HTTPCookieProcessor(login_jar),
                _SameMoodleOriginRedirectHandler(self.moodle_site_origin),
            )
            if hasattr(login_opener, "addheaders"):
                login_opener.addheaders = [("User-Agent", _DEFAULT_UA)]
            meta = self._get_open_session_meta_local()
            prev_tls_opener = getattr(meta, "html_opener", None)
            meta.html_opener = login_opener
            try:
                _, login_page = self._open_html("/login/index.php")
                parsed_login = _MoodleHtmlFormParser()
                parsed_login.feed(login_page)
                login_token = parsed_login.inputs.get("logintoken", "")
                if not login_token:
                    logger.error("Không tìm thấy logintoken trên trang đăng nhập.")
                    flight_error = "server_error"
                    self._record_session_login_error(flight_error)
                    return False

                final_url, post_html = self._open_html(
                    "/login/index.php",
                    data={
                        "anchor": "",
                        "logintoken": login_token,
                        "username": username,
                        "password": password,
                    },
                )
                if urllib.parse.urlsplit(final_url).path.endswith("/login/index.php"):
                    logger.warning("Đăng nhập session thất bại (sai tài khoản hoặc lỗi Moodle).")
                    flight_error = "invalid_credentials"
                    self._record_session_login_error(flight_error)
                    return False

                sesskey = self._extract_sesskey_from_html(post_html)
                extracted_uid = self._extract_userid_from_html(post_html)
                dashboard_page = ""
                if not sesskey and require_sesskey:
                    # Lấy trang Dashboard để trích xuất sesskey khi POST redirect chưa có sẵn
                    _, dashboard_page = self._open_html("/my/")
                    sesskey = self._extract_sesskey_from_html(dashboard_page)
                    if extracted_uid is None:
                        extracted_uid = self._extract_userid_from_html(dashboard_page)

                with self._get_lock("_session_lock", reentrant=True):
                    if int(getattr(self, "_session_generation", 0)) != start_gen:
                        flight_error = "session_invalidated"
                        self._record_session_login_error(flight_error)
                        return False

                    if len(login_jar) > 0:
                        self._cookie_jar = login_jar
                        self._html_opener = login_opener

                    if extracted_uid is not None and extracted_uid > 1:
                        self._cached_user_id = extracted_uid
                        self._cached_user_id_username = norm_user

                    if sesskey:
                        self._sesskey = sesskey
                        self._session_owner = str(username)
                        self._session_authenticated_at = time.monotonic()
                        self._record_session_login_error("")
                        self._session_generation += 1
                        authenticated = True
                        did_authenticate = True
                    elif not require_sesskey and self._has_moodle_session_cookie():
                        self._sesskey = ""
                        self._session_owner = str(username)
                        self._session_authenticated_at = time.monotonic()
                        self._record_session_login_error("")
                        self._session_generation += 1
                        authenticated = True
                        did_authenticate = True
                    else:
                        self._cookie_jar = CookieJar()
                        self._html_opener = None
                        self._session_authenticated_at = 0.0
                        if not require_sesskey:
                            flight_error = "session_cookie_missing"
                            self._record_session_login_error(flight_error)
                            return False
                        logger.error("Không trích xuất được sesskey sau khi login.")
                        flight_error = "server_error"
                        self._record_session_login_error(flight_error)
                        return False

            except UthMaintenanceError as e:
                logger.warning(
                    "Moodle HTML session login deferred due to maintenance (%s)",
                    e.notice.window_text or "maintenance",
                )
                flight_error = "maintenance"
                self._record_maintenance(e.notice)
                return False
            except Exception as e:
                if quiz_lease is not None:
                    logger.warning(
                        "Quiz HTML session login failed (%s)", type(e).__name__
                    )
                else:
                    logger.error("Lỗi login_session: %s", _scrub_url_secrets(e))
                flight_error = "network_error"
                self._record_session_login_error(flight_error)
                return False
            finally:
                meta.html_opener = prev_tls_opener
                with self._get_lock("_session_lock", reentrant=True):
                    if not authenticated and int(getattr(self, "_session_generation", 0)) == start_gen:
                        self._cookie_jar = CookieJar()
                        self._html_opener = None
                        self._sesskey = ""
                        self._session_owner = ""
                        self._session_authenticated_at = 0.0
                    if flight is not None:
                        flight.result = authenticated
                        flight.error = "" if authenticated else flight_error
                        if getattr(self, "_inflight_login", None) is flight:
                            self._inflight_login = None
                if flight is not None:
                    flight.event.set()
                _end_quiz_session_login(session_key)

        if did_authenticate:
            if _persist_to_store:
                self._persist_current_session(username)
            self._notify_session_refreshed()
            return True
        return False

    def call_ajax_api(self, function: str, **params) -> Optional[dict]:
        """Gọi Moodle AJAX service. Trả về None nếu lỗi hoặc HTTP fail."""
        if self._is_demo_mode():
            if not self.moodle_site_origin:
                self._last_login_error = "untrusted_site"
                return None
            if not self._has_valid_demo_credentials():
                self._last_login_error = "invalid_credentials"
                return None
            return handle_demo_ajax_call(
                function, params, site_origin=self.moodle_site_origin
            )
        meta = self._get_open_session_meta_local()
        no_auto_login = bool(getattr(meta, "ajax_no_auto_login", False))
        expected_gen = getattr(meta, "ajax_expected_gen", None)

        if not no_auto_login and expected_gen is None:
            self._maybe_hydrate_persisted_session(require_sesskey=True)

        with self._get_lock("_session_lock", reentrant=True):
            self._reset_session_if_account_changed()
            current_gen = int(getattr(self, "_session_generation", 0))
            if expected_gen is not None and current_gen != expected_gen:
                return None
            needs_login = not self._sesskey
            if needs_login and no_auto_login:
                return None

        if needs_login and not self.login_session():
            return None

        with self._get_lock("_session_lock", reentrant=True):
            current_gen = int(getattr(self, "_session_generation", 0))
            if expected_gen is not None and current_gen != expected_gen:
                return None
            sesskey = self._sesskey
            gen = current_gen
            opener = self._ensure_html_opener()
        if not sesskey:
            return None

        origin = self.moodle_site_origin
        url = f"{origin}/lib/ajax/service.php?sesskey={sesskey}&info={function}"
        
        payload = [{
            "index": 0,
            "methodname": function,
            "args": params
        }]
        raw_body = json.dumps(payload).encode("utf-8")
        
        request = urllib.request.Request(
            url,
            data=raw_body,
            headers={
                "User-Agent": _DEFAULT_UA,
                "Content-Type": "application/json",
                "Accept": "application/json, text/javascript, */*; q=0.01",
                "Accept-Encoding": "gzip",
                "X-Requested-With": "XMLHttpRequest",
            },
            method="POST",
        )
        request._idempotent_keepalive_retry = is_idempotent_ajax_batch((function,))

        req_timeout = getattr(
            self._get_open_session_meta_local(), "ajax_timeout", None
        ) or 20
        try:
            with opener.open(request, timeout=req_timeout) as response:
                status = int(getattr(response, "status", 200) or 200)
                resp_headers = getattr(response, "headers", None)
                self._record_server_date_from_headers(resp_headers)
                resp_ct = (
                    str(resp_headers.get("Content-Type") or "")
                    if resp_headers is not None and hasattr(resp_headers, "get")
                    else ""
                )
                body = _read_bounded_response_bytes(
                    response, max_bytes=_MAX_API_RESPONSE_BYTES
                )
                if body is None:
                    logger.error("AJAX response vượt quá giới hạn kích thước.")
                    return None
                try:
                    data = json.loads(body)
                except ValueError:
                    self._inspect_payload_for_maintenance(
                        status=status,
                        body=body,
                        content_type=resp_ct,
                        url=url,
                    )
                    logger.error("AJAX response không phải JSON.")
                    return None

                if isinstance(data, list) and len(data) > 0:
                    resp = data[0]
                    if isinstance(resp, dict) and resp.get("error"):
                        self._inspect_payload_for_maintenance(
                            status=status,
                            body=body,
                            content_type="application/json",
                            url=url,
                        )
                        if self._is_ajax_session_error(resp):
                            logger.debug(
                                "AJAX API session error (%s): %s - %s",
                                function,
                                _scrub_url_secrets(resp.get("exception")),
                                _scrub_url_secrets(resp.get("message")),
                            )
                            with self._get_lock("_session_lock", reentrant=True):
                                if (
                                    int(getattr(self, "_session_generation", 0)) == gen
                                    and not self._is_active_quiz_session_leased()
                                ):
                                    self._sesskey = ""
                                    self._session_authenticated_at = 0.0
                        else:
                            logger.error(
                                "AJAX API error: %s - %s",
                                _scrub_url_secrets(resp.get("exception")),
                                _scrub_url_secrets(resp.get("message")),
                            )
                    elif isinstance(resp, dict):
                        self._clear_maintenance()
                        with self._get_lock("_session_lock", reentrant=True):
                            if (
                                int(getattr(self, "_session_generation", 0)) == gen
                                and self._sesskey
                            ):
                                self._session_authenticated_at = time.monotonic()
                    return resp
                return None
        except urllib.error.HTTPError as e:
            try:
                self._inspect_http_error_for_maintenance(e, url)
                logger.error(
                    "Lỗi call_ajax_api (HTTP %s): %s",
                    e.code,
                    _scrub_url_secrets(e),
                )
            finally:
                _close_response_quietly(e)
            return None
        except Exception as e:
            logger.error("Lỗi call_ajax_api: %s", _scrub_url_secrets(e))
            return None

    def call_ajax_batch(
        self,
        calls: Sequence[tuple[str, dict[str, Any]]],
        *,
        timeout: float = 20.0,
        allow_retry_on_session_expiry: bool = True,
    ) -> list[dict[str, Any]]:
        """Execute a sequential batch of Moodle AJAX RPCs over one gzip POST.

        Handles Demo Mode completely offline, sets ``_idempotent_keepalive_retry``
        strictly when 100% of methods are in ``IDEMPOTENT_READ_AJAX_METHODS``,
        isolates mid-batch Moodle ``break;`` truncations and replays remaining
        indices ``len(resp)..N-1``, and recovers once from expired sessions
        (including ``sessionipnomatch2``) via SingleFlight ``stale_generation``.
        """
        normalized_calls = [
            (str(methodname), dict(args or {})) for methodname, args in (calls or ())
        ]
        total_calls = len(normalized_calls)
        if total_calls == 0:
            return []

        if self._is_demo_mode():
            if not self.moodle_site_origin:
                self._last_login_error = "untrusted_site"
                return [
                    {
                        "index": i,
                        "error": True,
                        "errorcode": "untrusted_site",
                        "message": "Untrusted Moodle site",
                    }
                    for i in range(total_calls)
                ]
            if not self._has_valid_demo_credentials():
                self._last_login_error = "invalid_credentials"
                return [
                    {
                        "index": i,
                        "error": True,
                        "errorcode": "invalid_credentials",
                        "message": "Invalid demo credentials",
                    }
                    for i in range(total_calls)
                ]
            demo_out: list[dict[str, Any]] = []
            for idx, (fn_name, fn_args) in enumerate(normalized_calls):
                res = handle_demo_ajax_call(
                    fn_name, fn_args, site_origin=self.moodle_site_origin
                )
                if isinstance(res, dict):
                    item = dict(res)
                    item["index"] = idx
                    demo_out.append(item)
                else:
                    demo_out.append(
                        {
                            "index": idx,
                            "error": True,
                            "errorcode": "invalidresponse",
                            "message": "Empty demo AJAX response",
                        }
                    )
            return demo_out

        origin = self.moodle_site_origin
        if not origin:
            self._last_login_error = "untrusted_site"
            return [
                {
                    "index": i,
                    "error": True,
                    "errorcode": "untrusted_site",
                    "message": "Moodle site origin is not configured",
                }
                for i in range(total_calls)
            ]

        self._maybe_hydrate_persisted_session(require_sesskey=True)

        with self._get_lock("_session_lock", reentrant=True):
            self._reset_session_if_account_changed()
            needs_login = not self._sesskey
        if needs_login and not self.login_session():
            err_code = self._last_login_error or "login_failed"
            return [
                {
                    "index": i,
                    "error": True,
                    "errorcode": err_code,
                    "message": "Moodle session login failed",
                }
                for i in range(total_calls)
            ]

        results: list[dict[str, Any] | None] = [None] * total_calls
        cursor = 0
        retried_session = False
        rounds = 0
        max_rounds = total_calls + 2

        while cursor < total_calls and rounds < max_rounds:
            rounds += 1
            with self._get_lock("_session_lock", reentrant=True):
                sesskey = self._sesskey
                gen = int(getattr(self, "_session_generation", 0))
                opener = self._ensure_html_opener()
            if not sesskey:
                break

            slice_calls = normalized_calls[cursor:]
            method_names = [m for m, _ in slice_calls]
            payload = [
                {"index": idx, "methodname": fn_name, "args": fn_args}
                for idx, (fn_name, fn_args) in enumerate(slice_calls)
            ]
            raw_body = json.dumps(payload).encode("utf-8")
            info_raw = (
                method_names[0]
                if len(method_names) == 1
                else f"{method_names[0]}_batch"
            )
            info_tag = urllib.parse.quote(info_raw, safe="_-")
            url = f"{origin}/lib/ajax/service.php?sesskey={sesskey}&info={info_tag}"
            request = urllib.request.Request(
                url,
                data=raw_body,
                headers={
                    "User-Agent": _DEFAULT_UA,
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/javascript, */*; q=0.01",
                    "Accept-Encoding": "gzip",
                    "X-Requested-With": "XMLHttpRequest",
                },
                method="POST",
            )
            request._idempotent_keepalive_retry = is_idempotent_ajax_batch(method_names)

            wire_data: Any = None
            status = 200
            body_bytes: bytes | None = None
            try:
                with opener.open(request, timeout=timeout) as response:
                    final_url = (
                        str(response.geturl() or "")
                        if hasattr(response, "geturl")
                        else ""
                    )
                    if final_url and not _is_same_moodle_origin_url(final_url, origin):
                        logger.warning("AJAX batch response changed origin")
                        break
                    status = int(getattr(response, "status", 200) or 200)
                    resp_headers = getattr(response, "headers", None)
                    self._record_server_date_from_headers(resp_headers)
                    resp_ct = (
                        str(resp_headers.get("Content-Type") or "")
                        if resp_headers is not None and hasattr(resp_headers, "get")
                        else ""
                    )
                    body_bytes = _read_bounded_response_bytes(
                        response, max_bytes=_MAX_API_RESPONSE_BYTES
                    )
                    if body_bytes is None:
                        logger.error("AJAX batch response vượt quá giới hạn kích thước.")
                        break
                    try:
                        wire_data = json.loads(body_bytes)
                    except ValueError:
                        self._inspect_payload_for_maintenance(
                            status=status,
                            body=body_bytes,
                            content_type=resp_ct,
                            url=url,
                        )
                        logger.error("AJAX batch response không phải JSON.")
                        break
            except urllib.error.HTTPError as e:
                try:
                    self._inspect_http_error_for_maintenance(e, url)
                    logger.error(
                        "Lỗi call_ajax_batch (HTTP %s): %s",
                        e.code,
                        _scrub_url_secrets(e),
                    )
                finally:
                    _close_response_quietly(e)
                break
            except Exception as e:
                logger.error("Lỗi call_ajax_batch: %s", _scrub_url_secrets(e))
                break

            if not isinstance(wire_data, list) or len(wire_data) == 0:
                break

            items = wire_data[: len(slice_calls)]
            session_err_idx: int | None = None
            any_error = False
            for j, entry in enumerate(items):
                if isinstance(entry, dict) and entry.get("error"):
                    any_error = True
                    if self._is_ajax_session_error(entry):
                        session_err_idx = j
                        break

            if any_error and body_bytes is not None:
                self._inspect_payload_for_maintenance(
                    status=status,
                    body=body_bytes,
                    content_type="application/json",
                    url=url,
                )

            if session_err_idx is not None:
                # Preserve any items that succeeded prior to the session error.
                for j in range(session_err_idx):
                    prev_entry = items[j]
                    if isinstance(prev_entry, dict):
                        mapped = dict(prev_entry)
                        mapped["index"] = cursor + j
                        results[cursor + j] = mapped
                with self._get_lock("_session_lock", reentrant=True):
                    if (
                        int(getattr(self, "_session_generation", 0)) == gen
                        and not self._is_active_quiz_session_leased()
                    ):
                        self._sesskey = ""
                        self._session_authenticated_at = 0.0
                if allow_retry_on_session_expiry and not retried_session:
                    retried_session = True
                    if self._relogin_for_stale_generation(gen):
                        cursor += session_err_idx
                        continue
                err_item = items[session_err_idx]
                mapped_err = (
                    dict(err_item)
                    if isinstance(err_item, dict)
                    else {
                        "error": True,
                        "errorcode": "session_expired",
                        "message": "Moodle session expired",
                    }
                )
                mapped_err["index"] = cursor + session_err_idx
                results[cursor + session_err_idx] = mapped_err
                break

            for j, entry in enumerate(items):
                if isinstance(entry, dict):
                    mapped = dict(entry)
                    mapped["index"] = cursor + j
                    results[cursor + j] = mapped
                else:
                    results[cursor + j] = {
                        "index": cursor + j,
                        "error": True,
                        "errorcode": "invalidresponse",
                        "message": "Invalid AJAX batch item",
                    }

            if not any_error:
                self._clear_maintenance()
                with self._get_lock("_session_lock", reentrant=True):
                    if (
                        int(getattr(self, "_session_generation", 0)) == gen
                        and self._sesskey
                    ):
                        self._session_authenticated_at = time.monotonic()

            # Advance past all returned items (including any isolated error item
            # where Moodle executed ``break;``), replaying ``cursor..total_calls-1``.
            cursor += len(items)

        final_results: list[dict[str, Any]] = []
        for idx, entry in enumerate(results):
            if entry is not None:
                final_results.append(entry)
            else:
                final_results.append(
                    {
                        "index": idx,
                        "error": True,
                        "errorcode": "batch_incomplete",
                        "message": "AJAX batch did not return a result for this call",
                    }
                )
        return final_results

    def fetch_grade_report_html(self, course_id: int) -> Optional[str]:
        """Tải HTML /grade/report/user/index.php?id=<course_id> bằng session đăng nhập.

        Trả None nếu lỗi; lý do nằm ở ``last_grade_report_error``.
        """
        if self._is_demo_mode():
            self.last_grade_report_error = ""
            if not self.moodle_site_origin:
                self.last_grade_report_error = "untrusted_site"
                return None
            if not self._has_valid_demo_credentials():
                self._last_login_error = "invalid_credentials"
                self.last_grade_report_error = "login_session:invalid_credentials"
                return None
            return render_demo_grade_report_html(
                int(course_id), site_origin=self.moodle_site_origin
            )
        path = f"/grade/report/user/index.php?id={int(course_id)}"
        self.last_grade_report_error = ""
        self._maybe_hydrate_persisted_session(require_sesskey=True)
        for attempt in range(2):
            with self._get_lock("_session_lock", reentrant=True):
                self._reset_session_if_account_changed()
                needs_login = not self._sesskey
            if needs_login and not self.login_session():
                self.last_grade_report_error = (
                    f"login_session:{self._last_login_error or 'failed'}"
                )
                logger.warning(
                    "Grade report: đăng nhập session thất bại (%s)",
                    self._last_login_error,
                )
                return None
            with self._get_lock("_session_lock", reentrant=True):
                gen = int(getattr(self, "_session_generation", 0))
                owner = str(getattr(self, "_session_owner", "") or "")
            try:
                final_url, body = self._open_html(path)
            except UthMaintenanceError:
                self.last_grade_report_error = "maintenance"
                return None
            except Exception as exc:
                scrubbed = _scrub_url_secrets(exc)
                self.last_grade_report_error = f"http:{type(exc).__name__}:{scrubbed}"
                logger.warning("Không tải được grade report môn %s: %s", course_id, scrubbed)
                return None
            with self._get_lock("_session_lock", reentrant=True):
                current_gen = int(getattr(self, "_session_generation", 0))
                current_owner = str(getattr(self, "_session_owner", "") or "")
                if current_gen != gen and (
                    not self._sesskey or (owner and current_owner != owner)
                ):
                    self.last_grade_report_error = "session_expired"
                    return None
            if self._is_html_session_expired(final_url, body):
                # Session hết hạn -> đăng nhập lại một lần (nhưng không xóa sesskey khi quiz đang lease)
                with self._get_lock("_session_lock", reentrant=True):
                    if (
                        int(getattr(self, "_session_generation", 0)) == gen
                        and not self._is_active_quiz_session_leased()
                    ):
                        self._sesskey = ""
                        self._session_authenticated_at = 0.0
                if attempt == 0 and self._relogin_for_stale_generation(gen):
                    continue
                self.last_grade_report_error = "session_expired"
                return None
            with self._get_lock("_session_lock", reentrant=True):
                if int(getattr(self, "_session_generation", 0)) == gen and self._sesskey:
                    self._session_authenticated_at = time.monotonic()
            return body
        return None

    def close(self):
        """Đóng và giải phóng pool Keep-Alive HTTPS của client này."""
        with self._get_lock("_session_lock", reentrant=True):
            ka = getattr(self, "_keep_alive_handler", None)
            self._keep_alive_handler = None
            self._html_opener = None
            self._no_redirect_opener = None
            self._no_redirect_opener_key = None
        if ka is not None:
            try:
                ka.close()
            except Exception:
                pass

    # Low-level HTTP helpers

    def _post(self, url: str, data: dict, timeout: float = 15) -> tuple:
        """POST form-encoded data. Returns (status, parsed_json_or_None)."""
        import random
        encoded = urllib.parse.urlencode(data).encode('utf-8')
        req = urllib.request.Request(url, data=encoded, method='POST')
        req.add_header('User-Agent', _DEFAULT_UA)
        req.add_header('Accept', 'application/json, */*')
        req.add_header('Accept-Language', 'en-US,en;q=0.9,vi;q=0.8')
        req.add_header('Accept-Encoding', 'gzip')
        
        max_attempts = 3
        for attempt in range(max_attempts):
            self._throttle()
            resp = None
            try:
                resp = _urlopen(req, timeout=timeout)
                status = int(getattr(resp, "status", 200) or 200)
                resp_info = resp.info() if hasattr(resp, "info") else getattr(resp, "headers", None)
                resp_ct = (
                    str(resp_info.get("Content-Type") or "")
                    if resp_info is not None and hasattr(resp_info, "get")
                    else ""
                )
                body = _read_bounded_response_bytes(resp, max_bytes=_MAX_API_RESPONSE_BYTES)
                if body is None:
                    return status, None
                try:
                    parsed_json = json.loads(body)
                except (json.JSONDecodeError, ValueError):
                    self._inspect_payload_for_maintenance(
                        status=status,
                        body=body,
                        content_type=resp_ct,
                        url=url,
                    )
                    return status, None
                self._inspect_payload_for_maintenance(
                    status=status,
                    body=body,
                    content_type="application/json",
                    url=url,
                )
                return status, parsed_json
            except urllib.error.HTTPError as e:
                code = e.code
                maint_notice = self._inspect_http_error_for_maintenance(e, url)
                _close_response_quietly(e)
                if maint_notice is not None:
                    logger.warning("HTTP %d (UTH maintenance) từ POST %s", code, url.split('?')[0])
                    return code, None
                if code >= 500 and attempt < max_attempts - 1:
                    backoff = random.uniform(0, min(15.0, 0.5 * (2 ** attempt)))
                    logger.warning(
                        "POST %s trả về HTTP %d. Đang thử lại sau %.2fs...",
                        url.split('?')[0], code, backoff
                    )
                    time.sleep(backoff)
                    continue
                logger.warning("HTTP %d từ POST %s", code, url.split('?')[0])
                return code, None
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                is_timeout = isinstance(e, TimeoutError) or "time" in str(e).lower()
                if attempt < max_attempts - 1:
                    backoff = random.uniform(0, min(15.0, 0.5 * (2 ** attempt)))
                    logger.warning(
                        "POST %s thất bại ở lần thử %d (%s): %s. Đang thử lại sau %.2fs...",
                        url.split('?')[0], attempt + 1, "Timeout" if is_timeout else "NetworkError", _scrub_url_secrets(e), backoff
                    )
                    time.sleep(backoff)
                    continue
                else:
                    logger.error("POST %s thất bại sau %d lần thử: %s", url.split('?')[0], max_attempts, _scrub_url_secrets(e))
                    raise e
            finally:
                if resp is not None:
                    _close_response_quietly(resp)

    def _post_json(self, url: str, data: dict, timeout: float = 15) -> tuple:
        """POST JSON body. Returns (status, parsed_json_or_None)."""
        import random
        body = json.dumps(data).encode('utf-8')
        req = urllib.request.Request(url, data=body, method='POST')
        req.add_header('User-Agent', _DEFAULT_UA)
        req.add_header('Content-Type', 'application/json')
        req.add_header('Accept', 'application/json')
        req.add_header('Accept-Encoding', 'gzip')
        
        max_attempts = 3
        for attempt in range(max_attempts):
            self._throttle()
            resp = None
            try:
                resp = _urlopen(req, timeout=timeout)
                status = int(getattr(resp, "status", 200) or 200)
                resp_info = resp.info() if hasattr(resp, "info") else getattr(resp, "headers", None)
                resp_ct = (
                    str(resp_info.get("Content-Type") or "")
                    if resp_info is not None and hasattr(resp_info, "get")
                    else ""
                )
                resp_body = _read_bounded_response_bytes(resp, max_bytes=_MAX_API_RESPONSE_BYTES)
                if resp_body is None:
                    return status, None
                try:
                    parsed_json = json.loads(resp_body)
                except (json.JSONDecodeError, ValueError):
                    self._inspect_payload_for_maintenance(
                        status=status,
                        body=resp_body,
                        content_type=resp_ct,
                        url=url,
                    )
                    return status, None
                self._inspect_payload_for_maintenance(
                    status=status,
                    body=resp_body,
                    content_type="application/json",
                    url=url,
                )
                return status, parsed_json
            except urllib.error.HTTPError as e:
                code = e.code
                maint_notice = self._inspect_http_error_for_maintenance(e, url)
                _close_response_quietly(e)
                if maint_notice is not None:
                    logger.warning("HTTP %d (UTH maintenance) from POST-JSON %s", code, url.split('?')[0])
                    return code, None
                if code >= 500 and attempt < max_attempts - 1:
                    backoff = random.uniform(0, min(15.0, 0.5 * (2 ** attempt)))
                    time.sleep(backoff)
                    continue
                logger.warning("HTTP %d from POST-JSON %s", code, url.split('?')[0])
                return code, None
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                if attempt < max_attempts - 1:
                    backoff = random.uniform(0, min(15.0, 0.5 * (2 ** attempt)))
                    time.sleep(backoff)
                    continue
                else:
                    logger.error("POST-JSON %s failed: %s", url.split('?')[0], _scrub_url_secrets(e))
                    raise e
            finally:
                if resp is not None:
                    _close_response_quietly(resp)

    def _post_multipart(self, url: str, fields: dict, files: dict, timeout: float = 60) -> tuple:
        """POST multipart/form-data (cho upload file). Returns (status, parsed_json_or_None)."""
        import uuid
        import random
        boundary = uuid.uuid4().hex
        
        body_parts = []
        # Các trường biểu mẫu (form fields)
        for key, val in fields.items():
            body_parts.append(
                f'--{boundary}\r\n'
                f'Content-Disposition: form-data; name="{key}"\r\n\r\n'
                f'{val}\r\n'
            )
        # Các trường tệp tin (file fields)
        for field_name, (filename, file_bytes) in files.items():
            body_parts.append(
                f'--{boundary}\r\n'
                f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
                f'Content-Type: application/octet-stream\r\n\r\n'
            )
        body_parts.append(f'--{boundary}--\r\n')
        
        # Dựng thân yêu cầu dạng nhị phân (binary body)
        body = b''
        file_items = list(files.items())
        file_idx = 0
        for i, part in enumerate(body_parts):
            body += part.encode('utf-8')
            # Chèn dữ liệu byte của tệp ngay sau phần đầu (header) của mỗi phần tệp
            if i < len(body_parts) - 1 and 'filename=' in part:
                _, (_, file_bytes) = file_items[file_idx]
                body += file_bytes + b'\r\n'
                file_idx += 1
        
        req = urllib.request.Request(url, data=body, method='POST')
        req.add_header('User-Agent', _DEFAULT_UA)
        req.add_header('Content-Type', f'multipart/form-data; boundary={boundary}')
        req.add_header('Accept-Encoding', 'gzip')
        
        max_attempts = 2  # Kích thước tệp lớn, giảm số lần thử lại (retry)
        for attempt in range(max_attempts):
            self._throttle()
            resp = None
            try:
                resp = _urlopen(req, timeout=timeout)
                status = int(getattr(resp, "status", 200) or 200)
                resp_info = resp.info() if hasattr(resp, "info") else getattr(resp, "headers", None)
                resp_ct = (
                    str(resp_info.get("Content-Type") or "")
                    if resp_info is not None and hasattr(resp_info, "get")
                    else ""
                )
                resp_body = _read_bounded_response_bytes(resp, max_bytes=_MAX_API_RESPONSE_BYTES)
                if resp_body is None:
                    return status, None
                try:
                    parsed_json = json.loads(resp_body)
                except (json.JSONDecodeError, ValueError):
                    self._inspect_payload_for_maintenance(
                        status=status,
                        body=resp_body,
                        content_type=resp_ct,
                        url=url,
                    )
                    return status, None
                self._inspect_payload_for_maintenance(
                    status=status,
                    body=resp_body,
                    content_type="application/json",
                    url=url,
                )
                return status, parsed_json
            except urllib.error.HTTPError as e:
                code = e.code
                maint_notice = self._inspect_http_error_for_maintenance(e, url)
                _close_response_quietly(e)
                if maint_notice is not None:
                    logger.warning("HTTP %d (UTH maintenance) from POST-MP %s", code, url.split('?')[0])
                    return code, None
                if code >= 500 and attempt < max_attempts - 1:
                    backoff = random.uniform(0, min(10.0, 1.0 * (2 ** attempt)))
                    time.sleep(backoff)
                    continue
                logger.warning("HTTP %d from POST-MP %s", code, url.split('?')[0])
                return code, None
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                if attempt < max_attempts - 1:
                    backoff = random.uniform(0, min(10.0, 1.0 * (2 ** attempt)))
                    time.sleep(backoff)
                    continue
                else:
                    logger.error("POST-MP %s failed: %s", url.split('?')[0], _scrub_url_secrets(e))
                    raise e
            finally:
                if resp is not None:
                    _close_response_quietly(resp)

    def _get(self, url: str, timeout: float = 15) -> tuple:
        """GET request. Returns (status, raw_bytes)."""
        req = urllib.request.Request(url)
        req.add_header('User-Agent', _DEFAULT_UA)
        req.add_header('Accept-Encoding', 'gzip')
        
        resp = None
        try:
            resp = _urlopen(req, timeout=timeout)
            status = int(getattr(resp, "status", 200) or 200)
            resp_info = resp.info() if hasattr(resp, "info") else getattr(resp, "headers", None)
            resp_ct = (
                str(resp_info.get("Content-Type") or "")
                if resp_info is not None and hasattr(resp_info, "get")
                else ""
            )
            body = _read_bounded_response_bytes(resp, max_bytes=_MAX_API_RESPONSE_BYTES)
            if status in (403, 502, 503) or "html" in resp_ct.lower():
                self._inspect_payload_for_maintenance(
                    status=status,
                    body=body,
                    content_type=resp_ct,
                    url=url,
                )
            elif 200 <= status < 400:
                self._clear_maintenance()
            return status, body
        except urllib.error.HTTPError as e:
            code = e.code
            self._inspect_http_error_for_maintenance(e, url)
            _close_response_quietly(e)
            logger.warning("HTTP %d from GET %s", code, url.split('?')[0])
            return code, None
        finally:
            if resp is not None:
                _close_response_quietly(resp)


    # Web Services API (Dựa trên Token, không lưu trạng thái/stateless)

    def _get_ws_token(
        self,
        username: str = None,
        password: str = None,
        force: bool = False,
        *,
        persist: bool = True,
    ) -> str:
        """Lấy Web Services token từ Moodle.
        
        Token này stateless, không ảnh hưởng browser session.
        Valid rất lâu (~30 ngày), cache trong settings khi ``persist=True``.
        """
        if not self.moodle_site_origin:
            logger.warning("Moodle site is not explicitly trusted or configured.")
            self._last_login_error = "untrusted_site"
            return ""

        with self._get_lock("_ws_token_lock"):
            credentials_are_explicit = username is not None or password is not None
            probe_user = (
                username
                if credentials_are_explicit
                else getattr(settings, "UTH_USERNAME", "")
            )
            probe_pwd = (
                password
                if credentials_are_explicit
                else getattr(settings, "UTH_PASSWORD", "")
            )
            if is_demo_account(probe_user):
                valid_demo = _verify_demo_credentials_cached(probe_user, probe_pwd)
                self._last_login_error = "" if valid_demo else "invalid_credentials"
                if persist:
                    active_norm = (
                        str(getattr(settings, "UTH_USERNAME", "") or "")
                        .strip()
                        .casefold()
                    )
                    target_norm = normalize_demo_username(probe_user).casefold()
                    if not credentials_are_explicit or (
                        bool(active_norm) and target_norm == active_norm
                    ):
                        settings.MOODLE_WS_TOKEN = ""
                        settings.MOODLE_WS_TOKEN_ORIGIN = ""
                        settings.MOODLE_WS_TOKEN_USERNAME = ""
                return ""

            # Reuse only a token whose issuing Moodle origin and owning account match.
            if (
                persist
                and not force
                and not credentials_are_explicit
                and self._cached_ws_token_matches_active_account(backfill_owner=True)
            ):
                return settings.MOODLE_WS_TOKEN

            if credentials_are_explicit:
                user = username or ""
                pwd = password or ""
            elif self._stored_credentials_match_site():
                user = settings.UTH_USERNAME
                pwd = settings.UTH_PASSWORD
            else:
                logger.warning("Stored credentials are not verified for this Moodle site.")
                self._last_login_error = "credentials_site_mismatch"
                return ""

            if not user or not pwd:
                logger.warning("Chưa có thông tin đăng nhập để lấy WS token.")
                self._last_login_error = "missing_credentials"
                return ""

            with self._get_lock("_session_lock", reentrant=True):
                start_gen = int(getattr(self, "_session_generation", 0))
                start_active_norm = self._clean_setting_str("UTH_USERNAME").casefold()

            try:
                status, data = self._post(
                    f"{self.moodle_site_origin}/login/token.php",
                    {'username': user, 'password': pwd, 'service': 'moodle_mobile_app'},
                    timeout=15
                )

                if data and 'token' in data:
                    token_val = str(data['token'] or "")
                    if not token_val:
                        self._last_login_error = "server_error"
                        return ""
                    should_save = False
                    with self._get_lock("_session_lock", reentrant=True):
                        current_gen = int(getattr(self, "_session_generation", 0))
                        current_active_raw = self._clean_setting_str("UTH_USERNAME")
                        current_active_norm = current_active_raw.casefold()
                        session_valid = current_gen == start_gen
                        if session_valid:
                            if not credentials_are_explicit:
                                session_valid = (
                                    bool(current_active_norm)
                                    and not is_demo_account(current_active_raw)
                                    and current_active_norm == user.strip().casefold()
                                )
                            elif persist:
                                session_valid = current_active_norm == start_active_norm
                        if not session_valid:
                            logger.info(
                                "Discarding in-flight WS token: session or active account changed."
                            )
                            return ""
                        if persist:
                            if credentials_are_explicit:
                                settings.UTH_USERNAME = user
                                settings.UTH_PASSWORD = pwd
                            settings.UTH_CREDENTIALS_ORIGIN = self.moodle_site_origin
                            settings.MOODLE_WS_TOKEN = token_val
                            settings.MOODLE_WS_TOKEN_ORIGIN = self.moodle_site_origin
                            settings.MOODLE_WS_TOKEN_USERNAME = user.strip()
                            should_save = True
                    if should_save:
                        from config import save_settings
                        save_settings()
                    logger.info("Lấy WS API token thành công.")
                    self._last_login_error = ""
                    return token_val
                elif data:
                    error = data.get('error', 'Unknown error')
                    errorcode = str(data.get('errorcode') or '').strip().lower()
                    logger.warning(
                        "Không lấy được WS token (%s): %s",
                        errorcode or "unknown",
                        _scrub_url_secrets(error),
                    )
                    if (
                        getattr(self, "last_maintenance_notice", None) is not None
                        or errorcode == 'sitemaintenance'
                    ):
                        self._last_login_error = "maintenance"
                    elif errorcode in DEFINITE_DISABLED_REASONS:
                        self.ws_gate.record_ws_disabled(self.moodle_site_origin, errorcode)
                        self._last_login_error = "ws_disabled"
                    elif 'invalidlogin' in errorcode:
                        self._last_login_error = "invalid_credentials"
                    else:
                        self._last_login_error = "server_error"
                    return ""
                else:
                    if getattr(self, "last_maintenance_notice", None) is not None:
                        logger.warning("Không lấy được WS token do hệ thống UTH đang bảo trì.")
                        self._last_login_error = "maintenance"
                        return ""
                    if status == 403:
                        self.ws_gate.record_ws_disabled(
                            self.moodle_site_origin, "webservice_path_403"
                        )
                        self._last_login_error = "ws_disabled"
                        return ""
                    logger.error("Response không phải JSON khi lấy WS token.")
                    self._last_login_error = "server_error"
                    return ""
            except UthMaintenanceError as e:
                self._record_maintenance(e.notice)
                return ""
            except Exception as e:
                logger.error("Lỗi khi lấy WS token: %s", _scrub_url_secrets(e))
                self._last_login_error = "network_error"
                return ""

    def login(
        self,
        username: str = None,
        password: str = None,
        force: bool = False,
        persist: bool = True,
    ) -> bool:
        """Đăng nhập UTH Moodle (WS token khi mở, tự động chuyển sang Web Session khi WS tắt).

        Khi ``persist=False``, chỉ kiểm chứng thông tin đăng nhập (dùng ``CookieJar`` và
        ``KeepAliveHTTPSHandler`` tách biệt ở chế độ Web Session) mà không ghi đè
        session trong RAM, ``settings`` toàn cục, hay gọi ``save_settings()``.
        """
        if persist:
            with self._get_lock("_session_lock", reentrant=True):
                self._portal_token = ""
                self._portal_token_username = ""
                self._cached_user_id = None
                self._cached_user_id_username = None

        credentials_are_explicit = username is not None or password is not None
        eff_user = (
            username
            if credentials_are_explicit
            else getattr(settings, "UTH_USERNAME", "")
        )
        eff_pwd = (
            password
            if credentials_are_explicit
            else getattr(settings, "UTH_PASSWORD", "")
        )
        if is_demo_account(eff_user):
            if not self.moodle_site_origin:
                self._last_login_error = "untrusted_site"
                return False
            if not _verify_demo_credentials_cached(eff_user, eff_pwd):
                self._last_login_error = "invalid_credentials"
                return False
            if persist:
                if credentials_are_explicit:
                    settings.UTH_USERNAME = normalize_demo_username(eff_user)
                    settings.UTH_PASSWORD = str(eff_pwd)
                    settings.UTH_CREDENTIALS_ORIGIN = self.moodle_site_origin
                settings.MOODLE_WS_TOKEN = ""
                settings.MOODLE_WS_TOKEN_ORIGIN = ""
                settings.MOODLE_WS_TOKEN_USERNAME = ""
            self._last_login_error = ""
            self._last_auth_mode = "demo"
            return True

        if not self.moodle_site_origin:
            self._last_login_error = "untrusted_site"
            return False

        ws_available = self.ws_gate.is_ws_available(self.moodle_site_origin)
        if ws_available:
            prev_ws_token = getattr(settings, "MOODLE_WS_TOKEN", "")
            prev_ws_origin = getattr(settings, "MOODLE_WS_TOKEN_ORIGIN", "")
            prev_ws_owner = getattr(settings, "MOODLE_WS_TOKEN_USERNAME", "")
            if force and persist:
                settings.MOODLE_WS_TOKEN = ""
                settings.MOODLE_WS_TOKEN_ORIGIN = ""
                settings.MOODLE_WS_TOKEN_USERNAME = ""
            token = self._get_ws_token(username, password, force=force, persist=persist)
            if token:
                self.ws_gate.record_ws_enabled(self.moodle_site_origin)
                self._last_auth_mode = "ws"
                return True
            if (
                force
                and persist
                and self._last_login_error == "maintenance"
                and prev_ws_token
            ):
                settings.MOODLE_WS_TOKEN = prev_ws_token
                settings.MOODLE_WS_TOKEN_ORIGIN = prev_ws_origin
                settings.MOODLE_WS_TOKEN_USERNAME = prev_ws_owner
            if (
                self._last_login_error != "ws_disabled"
                and self.ws_gate.is_ws_available(self.moodle_site_origin)
            ):
                return False

        # WS is disabled (either already OPEN_DISABLED or just tripped): authenticate via HTML session.
        if not credentials_are_explicit and not self.can_access_web_session():
            self._last_login_error = "credentials_site_mismatch"
            return False

        clean_user = str(eff_user or "").strip()
        clean_pwd = str(eff_pwd or "")
        if not clean_user or not clean_pwd:
            self._last_login_error = "missing_credentials"
            return False

        if not persist:
            return self._verify_html_login_isolated(clean_user, clean_pwd)

        start_active_norm = self._clean_setting_str("UTH_USERNAME").casefold()
        session_ok = self.login_session(
            username=clean_user,
            password=clean_pwd,
            force=bool(force or credentials_are_explicit),
            _persist_to_store=False,
        )
        if not session_ok:
            return False

        clean_norm = clean_user.casefold()
        with self._get_lock("_session_lock", reentrant=True):
            current_active_raw = self._clean_setting_str("UTH_USERNAME")
            current_active_norm = current_active_raw.casefold()
            owner_norm = str(getattr(self, "_session_owner", "") or "").strip().casefold()
            session_still_valid = bool(owner_norm == clean_norm)
            if session_still_valid:
                if not credentials_are_explicit:
                    session_still_valid = (
                        bool(current_active_norm)
                        and not is_demo_account(current_active_raw)
                        and current_active_norm == clean_norm
                    )
                else:
                    session_still_valid = current_active_norm == start_active_norm
            if not session_still_valid:
                self._last_login_error = "session_invalidated"
                return False
            post_login_gen = int(getattr(self, "_session_generation", 0))
            if credentials_are_explicit:
                settings.UTH_USERNAME = clean_user
                settings.UTH_PASSWORD = clean_pwd
            if start_active_norm != clean_norm:
                settings.MOODLE_SESSION = ""
            settings.UTH_CREDENTIALS_ORIGIN = self.moodle_site_origin
            settings.MOODLE_WS_TOKEN = ""
            settings.MOODLE_WS_TOKEN_ORIGIN = ""
            settings.MOODLE_WS_TOKEN_USERNAME = ""
            need_uid_fallback = self._cached_user_id is None

        if need_uid_fallback:
            try:
                probe_resp = self.call_ajax_api("core_session_time_remaining")
                if isinstance(probe_resp, dict) and not probe_resp.get("error"):
                    probe_data = probe_resp.get("data")
                    if isinstance(probe_data, dict) and probe_data.get("userid") is not None:
                        uid_val = int(probe_data["userid"])
                        if uid_val > 1:
                            with self._get_lock("_session_lock", reentrant=True):
                                if (
                                    int(getattr(self, "_session_generation", 0))
                                    == post_login_gen
                                    and self._clean_setting_str("UTH_USERNAME").casefold()
                                    == clean_norm
                                ):
                                    self._cached_user_id = uid_val
                                    self._cached_user_id_username = clean_norm
            except Exception as exc:
                logger.debug(
                    "Fallback userid probe after HTML login failed (%s)",
                    type(exc).__name__,
                )

        with self._get_lock("_session_lock", reentrant=True):
            if (
                int(getattr(self, "_session_generation", 0)) != post_login_gen
                or self._clean_setting_str("UTH_USERNAME").casefold() != clean_norm
            ):
                self._last_login_error = "session_invalidated"
                return False

        from config import save_settings

        save_settings()
        self._persist_current_session(clean_user)
        self._last_auth_mode = "web_session"
        self._last_login_error = ""
        return True

    def call_ws_api(self, function: str, **params) -> Optional[dict]:
        """Gọi Moodle Web Services REST API.
        
        Args:
            function: Tên WS function (vd: core_calendar_get_action_events_by_timesort)
            **params: Tham số cho function
            
        Returns:
            JSON response dict, hoặc None nếu lỗi.
        """
        if self._is_demo_mode():
            if not self.moodle_site_origin:
                self._last_login_error = "untrusted_site"
                return None
            if not self._has_valid_demo_credentials():
                self._last_login_error = "invalid_credentials"
                return None
            result = handle_demo_ws_call(
                function,
                params,
                site_origin=self.moodle_site_origin,
            )
            if isinstance(result, dict) and "exception" in result:
                return None
            return result

        if not self.moodle_site_origin or not self.ws_gate.is_ws_available(
            self.moodle_site_origin
        ):
            return None

        with self._get_lock("_session_lock", reentrant=True):
            start_gen = int(getattr(self, "_session_generation", 0))
            start_user_norm = self._clean_setting_str("UTH_USERNAME").casefold()

        token = self._get_ws_token()
        if not token:
            return None
        
        request_params = {
            'wstoken': token,
            'wsfunction': function,
            'moodlewsrestformat': 'json',
        }
        request_params.update(params)
        
        try:
            status, result = self._post(
                f"{self.moodle_site_origin}/webservice/rest/server.php",
                request_params,
                timeout=20
            )
            
            if result is None:
                if (
                    status == 403
                    and getattr(self, "last_maintenance_notice", None) is None
                ):
                    self.ws_gate.record_ws_disabled(
                        self.moodle_site_origin, "webservice_path_403"
                    )
                logger.error(f"WS API [{function}] trả về response không phải JSON (status={status}).")
                return None
            
            # Kiểm tra xem token hết hạn hoặc không hợp lệ
            if isinstance(result, dict) and result.get('errorcode') in ('invalidtoken', 'accessexception'):
                logger.warning(
                    "WS token hết hạn hoặc không hợp lệ: %s",
                    _scrub_url_secrets(result.get('error', '')),
                )
                # Chỉ cho phép làm mới và gọi lại nếu phiên và tài khoản hiện hành không đổi
                with self._get_lock("_session_lock", reentrant=True):
                    cur_gen = int(getattr(self, "_session_generation", 0))
                    cur_user_raw = self._clean_setting_str("UTH_USERNAME")
                    cur_user_norm = cur_user_raw.casefold()
                    can_retry = (
                        cur_gen == start_gen
                        and bool(cur_user_norm)
                        and not is_demo_account(cur_user_raw)
                        and cur_user_norm == start_user_norm
                    )
                    if can_retry and getattr(settings, "MOODLE_WS_TOKEN", "") in ("", token):
                        settings.MOODLE_WS_TOKEN = ""
                        settings.MOODLE_WS_TOKEN_ORIGIN = ""
                        settings.MOODLE_WS_TOKEN_USERNAME = ""
                if not can_retry:
                    logger.info(
                        "Aborting WS API [%s] invalidtoken retry: session or active account changed.",
                        function,
                    )
                    return None
                token = self._get_ws_token(force=True)
                if token:
                    with self._get_lock("_session_lock", reentrant=True):
                        still_same_session = (
                            int(getattr(self, "_session_generation", 0)) == start_gen
                            and self._clean_setting_str("UTH_USERNAME").casefold()
                            == start_user_norm
                        )
                    if not still_same_session:
                        return None
                    request_params['wstoken'] = token
                    status, result = self._post(
                        f"{self.moodle_site_origin}/webservice/rest/server.php",
                        request_params,
                        timeout=20
                    )
                    if result is None:
                        logger.error(f"WS API [{function}] retry trả về response không phải JSON (status={status}).")
                        return None
                else:
                    return None
            
            # Kiểm tra các lỗi khác từ phía hệ thống
            if isinstance(result, dict) and 'exception' in result:
                errorcode = str(result.get('errorcode') or '').strip().lower()
                message = result.get('message', result.get('error', 'Unknown'))
                if errorcode in DEFINITE_DISABLED_REASONS:
                    self.ws_gate.record_ws_disabled(self.moodle_site_origin, errorcode)
                # Các lỗi xác thực dữ liệu phía server (data validation) không thể thực hiện lại (non-retryable)
                if errorcode == 'invalidresponse':
                    logger.warning("WS API [%s]: Server data validation (non-retryable): %s", function, _scrub_url_secrets(message))
                else:
                    logger.error("WS API error [%s] (%s): %s", function, errorcode, _scrub_url_secrets(message))
                return None
            
            return result
        except Exception as e:
            logger.error("Lỗi khi gọi WS API [%s]: %s", function, _scrub_url_secrets(e))
            return None



    # Async Web Services API (Bất đồng bộ/non-blocking)

    async def call_ws_api_async(self, function: str, **params) -> Optional[dict]:
        """Gọi Moodle WS API bất đồng bộ.
        
        Dùng asyncio.to_thread() để chạy sync call_ws_api trong thread pool.
        Vẫn non-blocking từ event loop perspective.
        """
        import asyncio
        return await asyncio.to_thread(self.call_ws_api, function, **params)


    def get_user_id(self, *, refresh: bool = False) -> Optional[int]:
        """Lấy Moodle user ID từ WS hoặc AJAX core_session_time_remaining (cached theo tài khoản)."""
        if self._is_demo_mode():
            if not self.moodle_site_origin or not self._has_valid_demo_credentials():
                return None
            return DEMO_USER_ID
        active_user = str(getattr(settings, "UTH_USERNAME", "") or "").strip().casefold()
        with self._get_lock("_session_lock", reentrant=True):
            cached_id = getattr(self, "_cached_user_id", None)
            cached_owner = getattr(self, "_cached_user_id_username", None)
            gen = int(getattr(self, "_session_generation", 0))
            if not refresh and cached_id and (cached_owner is None or cached_owner == active_user):
                return cached_id
        try:
            uid: Optional[int] = None
            if self.moodle_site_origin and self.ws_gate.is_ws_available(
                self.moodle_site_origin
            ):
                result = self.call_ws_api('core_webservice_get_site_info')
                if result and 'userid' in result:
                    uid = int(result['userid'])
            if uid is None and (
                not self.moodle_site_origin
                or not self.ws_gate.is_ws_available(self.moodle_site_origin)
            ):
                ajax_resp = self.call_ajax_api("core_session_time_remaining")
                if isinstance(ajax_resp, dict) and not ajax_resp.get("error"):
                    data = ajax_resp.get("data")
                    if isinstance(data, dict) and data.get("userid") is not None:
                        candidate = int(data["userid"])
                        if candidate > 1:
                            uid = candidate
            if uid is not None:
                with self._get_lock("_session_lock", reentrant=True):
                    current_user = str(getattr(settings, "UTH_USERNAME", "") or "").strip().casefold()
                    if (
                        int(getattr(self, "_session_generation", 0)) == gen
                        and current_user == active_user
                    ):
                        self._cached_user_id = uid
                        self._cached_user_id_username = active_user
                return uid
        except Exception as e:
            logger.error("Lỗi khi lấy user ID: %s", _scrub_url_secrets(e))
        return None

    def upload_draft_file_result(
        self,
        filename: str,
        file_bytes: bytes,
        itemid: int = 0,
        filepath: str = "/",
    ) -> DraftUploadResult:
        """Upload a file and return its identity or a sanitized Moodle error code."""
        if self._is_demo_mode():
            return DraftUploadResult(error_code="demo_read_only")
        token = self._get_ws_token()
        if not token:
            logger.error("Không có WS token để upload file.")
            return DraftUploadResult(error_code="missingtoken")

        form_data = {
            'token': token,
            'itemid': str(itemid),
            'filearea': 'draft',
            'filepath': _normalize_draft_filepath(filepath),
        }

        try:
            status, result = self._post_multipart(
                f"{self.moodle_site_origin}/webservice/upload.php",
                fields=form_data,
                files={'file': (filename, file_bytes)},
                timeout=60.0,
            )
        except Exception as e:
            logger.error("Lỗi upload file '%s': %s", filename, _scrub_url_secrets(e))
            return DraftUploadResult(error_code="transporterror")

        if not 200 <= status < 300:
            logger.warning("Draft upload failed with HTTP status %d", status)
            return DraftUploadResult(error_code="httpstatus")
        if isinstance(result, dict):
            return DraftUploadResult(
                error_code=_draft_upload_error_code(result) or "invalidresponse"
            )
        if not isinstance(result, list) or not result or not isinstance(result[0], dict):
            logger.warning("Draft upload returned an unexpected response shape")
            return DraftUploadResult(error_code="invalidresponse")

        uploaded = result[0]
        error_code = _draft_upload_error_code(uploaded)
        if error_code:
            return DraftUploadResult(error_code=error_code)
        raw_itemid = uploaded.get("itemid")
        server_filename = uploaded.get("filename")
        server_filepath = uploaded.get("filepath")
        if isinstance(raw_itemid, bool) or not isinstance(server_filename, str) or not server_filename or not isinstance(server_filepath, str):
            logger.warning("Draft upload response did not include a valid file identity")
            return DraftUploadResult(error_code="invalidresponse")
        try:
            server_itemid = int(raw_itemid)
        except (TypeError, ValueError):
            logger.warning("Draft upload response did not include a valid item ID")
            return DraftUploadResult(error_code="invalidresponse")
        if server_itemid <= 0:
            logger.warning("Draft upload response contained a non-positive item ID")
            return DraftUploadResult(error_code="invalidresponse")
        return DraftUploadResult(
            record=DraftFileRecord(
                itemid=server_itemid,
                filepath=_normalize_draft_filepath(server_filepath),
                filename=server_filename,
            )
        )

    def upload_draft_file_record(
        self,
        filename: str,
        file_bytes: bytes,
        itemid: int = 0,
        filepath: str = "/",
    ) -> Optional[DraftFileRecord]:
        """Compatibility wrapper returning only the server-confirmed identity."""
        return self.upload_draft_file_result(
            filename, file_bytes, itemid, filepath
        ).record

    def upload_draft_file(self, filename: str, file_bytes: bytes,
                          itemid: int = 0,
                          author: str = None,
                          license_key: str = None) -> Optional[int]:
        """Compatibility wrapper returning only the Moodle draft item ID."""
        record = self.upload_draft_file_record(filename, file_bytes, itemid, "/")
        return record.itemid if record else None

    def _download_demo_stream(
        self,
        url: str,
        write_fn: Callable[[bytes], Any],
        *,
        max_bytes: int = 100 * 1024 * 1024,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ) -> bool:
        origin = self.moodle_site_origin
        if not _is_same_moodle_origin_url(url, origin):
            logger.warning("Blocked off-origin or unsafe demo download URL")
            return False
        if not self._has_valid_demo_credentials():
            return False
        payload = get_demo_file_bytes(url.strip())
        if payload is None:
            payload = get_demo_file_bytes(normalize_pluginfile_url(url.strip()))
        if payload is None:
            return False
        if max_bytes is not None and len(payload) > max_bytes:
            logger.warning("Demo download exceeded max_bytes (%d)", max_bytes)
            return False
        if payload:
            write_fn(payload)
        if callable(progress_callback):
            try:
                progress_callback(len(payload), len(payload))
            except Exception:
                pass
        return True

    def _download_ws_stream(
        self,
        url: str,
        write_fn: Callable[[bytes], Any],
        *,
        max_bytes: int = 100 * 1024 * 1024,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ) -> bool:
        if self._is_demo_mode():
            return self._download_demo_stream(
                url,
                write_fn,
                max_bytes=max_bytes,
                progress_callback=progress_callback,
            )
        origin = self.moodle_site_origin
        if not _is_same_moodle_origin_url(url, origin):
            logger.warning("Blocked off-origin or unsafe WS download URL")
            return False

        if not self.ws_gate.is_ws_available(origin):
            return self._download_session_stream(
                url,
                write_fn,
                max_bytes=max_bytes,
                progress_callback=progress_callback,
            )

        token = self._get_ws_token()
        if not token:
            if not self.ws_gate.is_ws_available(origin):
                return self._download_session_stream(
                    url,
                    write_fn,
                    max_bytes=max_bytes,
                    progress_callback=progress_callback,
                )
            return False

        parts = urllib.parse.urlsplit(url.strip())
        token_param = f"token={urllib.parse.quote(token, safe='')}"
        query = f"{parts.query}&{token_param}" if parts.query else token_param
        authed_url = urllib.parse.urlunsplit(
            (parts.scheme, parts.netloc, parts.path, query, "")
        )

        opener = urllib.request.build_opener(_SameMoodleOriginRedirectHandler(origin))
        if hasattr(opener, "addheaders"):
            opener.addheaders = [("User-Agent", _DEFAULT_UA)]
        request = urllib.request.Request(
            authed_url,
            headers={"User-Agent": _DEFAULT_UA, "Accept-Encoding": "gzip"},
        )
        try:
            with opener.open(request, timeout=60) as response:
                final_url = response.geturl()
                if not _is_same_moodle_origin_url(final_url, origin):
                    logger.warning("Download response changed origin")
                    return False
                status = getattr(response, "status", 200)
                if status != 200:
                    logger.error(
                        "Download failed (HTTP %d): %s",
                        status,
                        _scrub_url_secrets(url),
                    )
                    return False
                resp_headers = getattr(response, "headers", None)
                self._record_server_date_from_headers(resp_headers)
                resp_ct = self._extract_response_content_type(resp_headers)
                if self._is_html_response_rejected_for_download(url, resp_ct):
                    logger.warning(
                        "Rejected text/html payload for binary download: %s",
                        _scrub_url_secrets(url),
                    )
                    return False
                return _stream_bounded_response(
                    response,
                    write_fn,
                    max_bytes=max_bytes,
                    progress_callback=progress_callback,
                )
        except urllib.error.HTTPError as e:
            try:
                self._inspect_http_error_for_maintenance(e, url)
                logger.error(
                    "Download failed (HTTP %d): %s",
                    e.code,
                    _scrub_url_secrets(url),
                )
            finally:
                e.close()
        except Exception as e:
            logger.error("Download error: %s", _scrub_url_secrets(e))
        return False

    def download_file_to_path(
        self,
        url: str,
        dest_stream: Any,
        *,
        max_bytes: int = 100 * 1024 * 1024,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ) -> bool:
        """Stream a Moodle file directly into ``dest_stream``."""
        return self._download_ws_stream(
            url,
            dest_stream.write,
            max_bytes=max_bytes,
            progress_callback=progress_callback,
        )

    def download_file(
        self,
        url: str,
        *,
        max_bytes: int = 100 * 1024 * 1024,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ) -> Optional[bytes]:
        """Tải file từ Moodle server trên đúng origin tin cậy."""
        buf = bytearray()
        ok = self._download_ws_stream(
            url,
            buf.extend,
            max_bytes=max_bytes,
            progress_callback=progress_callback,
        )
        return bytes(buf) if ok else None

    def _download_session_stream(
        self,
        url: str,
        write_fn: Callable[[bytes], Any],
        *,
        max_bytes: int = 100 * 1024 * 1024,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ) -> bool:
        if self._is_demo_mode():
            return self._download_demo_stream(
                url,
                write_fn,
                max_bytes=max_bytes,
                progress_callback=progress_callback,
            )
        origin = self.moodle_site_origin
        if not _is_same_moodle_origin_url(url, origin):
            logger.warning("Blocked off-origin or unsafe session download URL")
            return False

        target_url = normalize_pluginfile_url(url.strip())
        if not target_url or not _is_same_moodle_origin_url(target_url, origin):
            logger.warning("Blocked normalized off-origin session download URL")
            return False

        try:
            self._maybe_hydrate_persisted_session(require_sesskey=True)
            with self._get_lock("_session_lock", reentrant=True):
                self._reset_session_if_account_changed()
                needs_login = not self._sesskey
            if needs_login and not self.login_session():
                return False
            with self._get_lock("_session_lock", reentrant=True):
                self._reset_session_if_account_changed()
                if not self._sesskey:
                    return False
                opener = self._ensure_html_opener()
                gen = int(getattr(self, "_session_generation", 0))

            for attempt in range(2):
                request = urllib.request.Request(
                    target_url,
                    headers={"User-Agent": _DEFAULT_UA, "Accept-Encoding": "gzip"},
                )
                with opener.open(request, timeout=60) as response:
                    final_url = response.geturl()
                    if not _is_same_moodle_origin_url(final_url, origin):
                        logger.warning("Session download response changed origin")
                        return False
                    if urllib.parse.urlsplit(final_url).path.endswith("/login/index.php"):
                        with self._get_lock("_session_lock", reentrant=True):
                            same_gen = int(getattr(self, "_session_generation", 0)) == gen
                            if same_gen:
                                self._session_authenticated_at = 0.0
                        if attempt == 0 and same_gen:
                            if not self._relogin_for_stale_generation(gen):
                                return False
                            with self._get_lock("_session_lock", reentrant=True):
                                self._reset_session_if_account_changed()
                                if not self._sesskey:
                                    return False
                                opener = self._ensure_html_opener()
                                gen = int(getattr(self, "_session_generation", 0))
                            continue
                        return False
                    status = getattr(response, "status", 200)
                    if status != 200:
                        logger.error(
                            "Session download failed (HTTP %d): %s",
                            status,
                            _scrub_url_secrets(target_url),
                        )
                        return False
                    resp_headers = getattr(response, "headers", None)
                    self._record_server_date_from_headers(resp_headers)
                    resp_ct = self._extract_response_content_type(resp_headers)
                    if self._is_html_response_rejected_for_download(target_url, resp_ct):
                        logger.warning(
                            "Rejected text/html payload for session binary download: %s",
                            _scrub_url_secrets(target_url),
                        )
                        return False
                    ok = _stream_bounded_response(
                        response,
                        write_fn,
                        max_bytes=max_bytes,
                        progress_callback=progress_callback,
                    )
                    if not ok:
                        return False
                    with self._get_lock("_session_lock", reentrant=True):
                        if int(getattr(self, "_session_generation", 0)) != gen:
                            return False
                        if self._sesskey and not urllib.parse.urlsplit(
                            final_url
                        ).path.endswith("/login/index.php"):
                            self._session_authenticated_at = time.monotonic()
                    return True
        except urllib.error.HTTPError as e:
            try:
                self._inspect_http_error_for_maintenance(e, target_url)
                logger.error(
                    "Session download failed (HTTP %d): %s",
                    e.code,
                    _scrub_url_secrets(target_url),
                )
            finally:
                e.close()
        except Exception as e:
            logger.error("Session download error: %s", _scrub_url_secrets(e))
        return False

    def download_session_file_to_path(
        self,
        url: str,
        dest_stream: Any,
        *,
        max_bytes: int = 100 * 1024 * 1024,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ) -> bool:
        """Stream a cookie-session-authenticated file directly into ``dest_stream``."""
        return self._download_session_stream(
            url,
            dest_stream.write,
            max_bytes=max_bytes,
            progress_callback=progress_callback,
        )

    def download_session_file(
        self,
        url: str,
        *,
        max_bytes: int = 100 * 1024 * 1024,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ) -> Optional[bytes]:
        """Download a same-origin Moodle file authenticated by cookie session."""
        buf = bytearray()
        ok = self._download_session_stream(
            url,
            buf.extend,
            max_bytes=max_bytes,
            progress_callback=progress_callback,
        )
        return bytes(buf) if ok else None

    def remove_assignment_submission(
        self,
        cmid: int,
        *,
        expected_user_id: int,
        before_commit: Callable[[], bool] | None = None,
    ) -> bool:
        """Remove all submission-plugin data through Moodle's confirmed web action.

        Reuses this client's warm authenticated session (zero second isolated login
        that would kick active sessions under ``$CFG->limitconcurrentlogins = 1``)
        while strictly respecting ``QuizSessionLease``.
        """
        if self._is_demo_mode():
            return False
        if (
            isinstance(cmid, bool)
            or not isinstance(cmid, int)
            or cmid <= 0
            or isinstance(expected_user_id, bool)
            or not isinstance(expected_user_id, int)
            or expected_user_id <= 0
            or not self.can_access_web_session()
        ):
            return False

        origin = self.moodle_site_origin
        username = settings.UTH_USERNAME
        password = settings.UTH_PASSWORD
        if not origin or not username or not password:
            return False

        try:
            session_key = quiz_session_key(self._moodle_site, username)
        except ValueError:
            return False

        if _is_quiz_session_leased(session_key):
            self._record_session_login_error("quiz_session_active")
            return False

        self._maybe_hydrate_persisted_session(require_sesskey=False)

        clean_norm = str(username).strip().casefold()
        with self._get_lock("_session_lock", reentrant=True):
            self._reset_session_if_account_changed(username)
            has_warm = bool(
                self._has_moodle_session_cookie()
                and (
                    not self._session_owner
                    or self._session_owner.strip().casefold() == clean_norm
                )
            )
            start_gen = int(getattr(self, "_session_generation", 0))

        if not has_warm:
            if not self.login_session(require_sesskey=False):
                return False
            with self._get_lock("_session_lock", reentrant=True):
                start_gen = int(getattr(self, "_session_generation", 0))

        try:
            query = urllib.parse.urlencode(
                {"id": cmid, "action": "removesubmissionconfirm"}
            )
            confirmation_page = ""
            for attempt in range(2):
                final_url, confirmation_page = self._open_html(
                    f"/mod/assign/view.php?{query}"
                )
                if self._is_html_session_expired(final_url, confirmation_page):
                    if attempt == 0 and self._relogin_for_stale_generation(
                        start_gen, require_sesskey=False
                    ):
                        with self._get_lock("_session_lock", reentrant=True):
                            start_gen = int(getattr(self, "_session_generation", 0))
                        continue
                    return False
                break

            parsed_confirmation = _MoodleHtmlFormParser()
            parsed_confirmation.feed(confirmation_page)
            remove_fields: dict[str, str] | None = None
            remove_action = ""
            for form in parsed_confirmation.forms:
                inputs = form.get("inputs")
                if (
                    form.get("method") == "post"
                    and isinstance(inputs, dict)
                    and inputs.get("id") == str(cmid)
                    and inputs.get("action") == "removesubmission"
                    and str(inputs.get("userid", "")).isdigit()
                    and str(inputs.get("sesskey", "")).isalnum()
                ):
                    remove_fields = {
                        key: str(inputs[key])
                        for key in ("id", "action", "userid", "sesskey")
                    }
                    remove_action = str(form.get("action", ""))
                    break
            if remove_fields is None:
                return False
            if int(remove_fields["userid"]) != expected_user_id:
                return False

            action_url = urllib.parse.urljoin(
                f"{origin}/mod/assign/view.php", remove_action
            )
            parsed_action = urllib.parse.urlsplit(action_url)
            if (
                f"{parsed_action.scheme.lower()}://{parsed_action.netloc.lower()}" != origin
                or parsed_action.path != "/mod/assign/view.php"
                or parsed_action.query
                or parsed_action.fragment
            ):
                return False
            with self._get_lock("_session_lock", reentrant=True):
                if (
                    int(getattr(self, "_session_generation", 0)) != start_gen
                    or settings.UTH_USERNAME != username
                ):
                    return False
            if before_commit is not None and not before_commit():
                return False
            post_url, post_html = self._open_html(action_url, data=remove_fields)
            if self._is_html_session_expired(post_url, post_html):
                return False
            low_html = (post_html or "").casefold()
            if any(
                marker in low_html
                for marker in (
                    'id="mform1',
                    "invalid-feedback",
                    "alert-danger",
                    "id_error_",
                    'value="removesubmission"',
                )
            ):
                return False
            parsed_post = urllib.parse.urlsplit(post_url)
            if parsed_post.path != "/mod/assign/view.php":
                return False
            post_actions = [
                str(val or "").strip().lower()
                for key, val in urllib.parse.parse_qsl(
                    parsed_post.query, keep_blank_values=True
                )
                if key == "action"
            ]
            if "removesubmissionconfirm" in post_actions:
                return False
            return True
        except Exception as exc:
            logger.warning(
                "Moodle web submission removal failed (%s)", type(exc).__name__
            )
            return False

    def delete_draft_file(self, draftitemid: int, filepath: str, filename: str) -> bool:
        """Xóa một file cụ thể từ draft area."""
        if self._is_demo_mode():
            return False
        try:
            result = self.call_ws_api(
                'core_files_delete_draft_files',
                draftitemid=draftitemid,
                **{
                    'files[0][filepath]': filepath,
                    'files[0][filename]': filename,
                }
            )
        except Exception as e:
            logger.error("Lỗi xóa file '%s' từ draft %d: %s", filename, draftitemid, _scrub_url_secrets(e))
            return False

        if isinstance(result, dict) and 'parentpaths' in result:
            logger.info("Đã xóa file '%s' từ draft %d", filename, draftitemid)
            return True
        
        if isinstance(result, dict) and 'exception' in result:
            logger.error("Xóa file lỗi: %s", _scrub_url_secrets(result.get('message', '')))
        return False

    def get_portal_token(self, username: str = None, password: str = None) -> str:
        """Lấy JWT token từ Portal UTH (dùng cho autologin deep-link), ràng buộc theo username."""
        if moodle_site_from_origin(self.moodle_site_origin) is None:
            return ""
        portal_base = _validated_portal_api_base(
            getattr(settings, "PORTAL_API_BASE", "")
        )
        if not portal_base:
            return ""
        user = username if username is not None else settings.UTH_USERNAME
        if is_demo_account(user):
            return ""
        pwd = password if password is not None else settings.UTH_PASSWORD
        owner = str(user or "").strip().casefold()
        if not owner or not pwd:
            return ""
        with self._get_lock("_session_lock", reentrant=True):
            cached_token = getattr(self, "_portal_token", "")
            cached_owner = getattr(self, "_portal_token_username", "")
            gen = int(getattr(self, "_session_generation", 0))
            if cached_token and cached_owner == owner:
                return cached_token
        try:
            status, data = self._post_json(
                f"{portal_base}/user/login",
                {"username": user, "password": pwd},
                timeout=10,
            )
            if data and data.get("success") and data.get("token"):
                token = str(data["token"])
                with self._get_lock("_session_lock", reentrant=True):
                    if int(getattr(self, "_session_generation", 0)) == gen:
                        self._portal_token = token
                        self._portal_token_username = owner
                logger.info("Lấy Portal JWT token thành công.")
                return token
            elif data:
                logger.warning(
                    "Portal login không thành công: %s",
                    _scrub_url_secrets(data.get('message')),
                )
        except Exception as e:
            logger.error("Lỗi khi lấy Portal token: %s", _scrub_url_secrets(e))
        return ""

    def build_autologin_url(self, activity_url: str = "", username: str = None, password: str = None) -> str:
        """Tạo URL autologin dẫn thẳng tới activity/course."""
        configured_site = moodle_site_from_origin(
            getattr(settings, "MOODLE_BASE_URL", "")
        )
        client_site = moodle_site_from_origin(self.moodle_site_origin)
        if configured_site is None or client_site is None or configured_site != client_site:
            return ""
        if activity_url is not None and not isinstance(activity_url, str):
            return ""
        clean_activity_url = activity_url or ""
        if clean_activity_url:
            if (
                clean_activity_url != clean_activity_url.strip()
                or "\\" in clean_activity_url
                or any(
                    ch.isspace() or ord(ch) < 32 or ord(ch) == 127
                    for ch in clean_activity_url
                )
                or moodle_site_from_url(clean_activity_url) != configured_site
            ):
                return ""
        token = self.get_portal_token(username, password)
        if not token:
            return clean_activity_url
        safe_token = urllib.parse.quote(token, safe="")
        if clean_activity_url:
            return (
                f"{configured_site.origin}/login/index.php"
                f"?token={safe_token}"
                f"&wantsurl={urllib.parse.quote(clean_activity_url, safe='')}"
            )
        return f"{configured_site.origin}/login/index.php?token={safe_token}"

    @property
    def last_login_error(self) -> str:
        return getattr(self, '_last_login_error', '')
