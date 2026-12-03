"""Stdlib HTTP/1.1 Keep-Alive HTTPSHandler preserving urllib's exact TLS/ALPN fingerprint."""

from __future__ import annotations

import http.client
import json
import logging
import queue
import selectors
import socket
import threading
import time
from typing import Any, Callable, Iterable
import urllib.error
import urllib.parse
import urllib.request

logger = logging.getLogger(__name__)

# Exact allowlist of read-only Moodle AJAX methods eligible for 1 warm-socket stale retry.
IDEMPOTENT_READ_AJAX_METHODS: frozenset[str] = frozenset(
    {
        "tool_mobile_get_public_config",
        "core_get_string",
        "core_get_strings",
        "core_get_component_strings",
        "core_session_time_remaining",
        "core_course_get_enrolled_courses_by_timeline_classification",
        "core_calendar_get_action_events_by_timesort",
        "core_calendar_get_action_events_by_courses",
        "core_calendar_get_action_events_by_course",
        "core_calendar_get_calendar_monthly_view",
        "core_calendar_get_calendar_event_by_id",
        "core_courseformat_get_state",
        "core_course_get_updates_since",
        "core_course_get_module",
        "mod_forum_get_discussion_posts",
        "message_popup_get_popup_notifications",
        "message_popup_get_unread_popup_notification_count",
        "block_recentlyaccesseditems_get_recent_items",
        "core_course_get_recent_courses",
        "block_starredcourses_get_starred_courses",
    }
)

_AJAX_SERVICE_PATHS: frozenset[str] = frozenset(
    {
        "/lib/ajax/service.php",
        "/lib/ajax/service-nologin.php",
    }
)

_STALE_WARM_ERRORS = (
    http.client.RemoteDisconnected,
    ConnectionResetError,
    BrokenPipeError,
)


def is_idempotent_ajax_batch(method_names: Iterable[str]) -> bool:
    """Return True iff non-empty and 100% of methods are in ``IDEMPOTENT_READ_AJAX_METHODS``."""
    names = [str(name or "").strip() for name in method_names]
    return bool(names) and all(name in IDEMPOTENT_READ_AJAX_METHODS for name in names)


def _close_quietly(obj: Any) -> None:
    close_fn = getattr(obj, "close", None)
    if callable(close_fn):
        try:
            close_fn()
        except Exception:
            pass


def _effective_socket_timeout(timeout: Any) -> float | None:
    if timeout is socket._GLOBAL_DEFAULT_TIMEOUT:
        return socket.getdefaulttimeout()
    if timeout is None:
        return None
    return float(timeout)


class _KeepAliveResponseWrapper:
    """urllib-compatible response wrapper with strict 7-point Keep-Alive socket reuse gate."""

    def __init__(
        self,
        raw_resp: Any,
        conn: Any,
        handler: "KeepAliveHTTPSHandler",
        pool_key: tuple[str, int],
        url: str,
        epoch: int,
    ) -> None:
        self._resp = raw_resp
        self._conn = conn
        self._handler = handler
        self._key = pool_key
        self._url = url
        self._epoch = epoch
        self._released = False
        self._had_error = False

        self.status = raw_resp.status
        self.code = raw_resp.status
        self.reason = raw_resp.reason
        self.msg = raw_resp.reason
        self.headers = raw_resp.headers
        self.url = url
        self.fp = raw_resp

    def geturl(self) -> str:
        return self._url

    def info(self) -> Any:
        return self._resp.headers

    def getcode(self) -> int:
        return int(self.code)

    def isclosed(self) -> bool:
        return bool(self._resp.isclosed())

    def readable(self) -> bool:
        return True

    def _can_reuse(self, conn: Any) -> bool:
        """Enforce all 7 safety invariants before a connection may return to the pool."""
        # 1. Connection & live socket must still exist.
        if conn is None or getattr(conn, "sock", None) is None:
            return False
        # 2. Only 2xx/3xx statuses may reuse sockets (reject 1xx upgrades and >= 400 errors).
        r = self._resp
        try:
            status_code = int(getattr(r, "status", 500) or 500)
        except (TypeError, ValueError):
            return False
        if not (200 <= status_code < 400):
            return False
        # 3. Server must keep HTTP/1.1 connection open.
        if bool(getattr(r, "will_close", True)) or getattr(r, "version", 0) != 11:
            return False
        # 4. Response must be closed AND framing must have reached true EOF.
        if not bool(r.isclosed()):
            return False
        method = str(getattr(r, "_method", "") or "").upper()
        if method == "HEAD" or status_code in (204, 304):
            framing_complete = True
        elif bool(getattr(r, "chunked", False)):
            framing_complete = getattr(r, "chunk_left", 0) is None
        else:
            framing_complete = getattr(r, "length", None) == 0
        if not framing_complete:
            return False
        # 5. Zero read/decompression/cancellation/context exceptions observed.
        if self._had_error:
            return False
        # 6. Pool epoch must still match and handler must not be closed.
        if self._handler.is_closed or self._epoch != self._handler.pool_epoch:
            return False
        return True

    def _release(self, *, allow_reuse: bool) -> None:
        if self._released:
            return
        self._released = True
        conn = self._conn
        self._conn = None
        if allow_reuse and self._can_reuse(conn):
            self._handler._return_conn(self._key, conn, self._epoch)
        else:
            _close_quietly(conn)

    def discard_connection(self) -> None:
        """Mark response poisoned/aborted and destroy the underlying socket immediately."""
        self._had_error = True
        self._release(allow_reuse=False)

    def read(self, amt: int | None = None) -> bytes:
        try:
            data = self._resp.read() if amt is None or amt < 0 else self._resp.read(amt)
        except BaseException:
            self._had_error = True
            self._release(allow_reuse=False)
            raise
        if self._resp.isclosed():
            self._release(allow_reuse=not self._had_error)
        return data

    def readline(self, limit: int = -1) -> bytes:
        try:
            data = self._resp.readline(limit)
        except BaseException:
            self._had_error = True
            self._release(allow_reuse=False)
            raise
        if self._resp.isclosed():
            self._release(allow_reuse=not self._had_error)
        return data

    def readinto(self, b: Any) -> int:
        try:
            count = self._resp.readinto(b)
        except BaseException:
            self._had_error = True
            self._release(allow_reuse=False)
            raise
        if self._resp.isclosed():
            self._release(allow_reuse=not self._had_error)
        return count

    def close(self) -> None:
        self._release(allow_reuse=not self._had_error)
        _close_quietly(self._resp)

    def __enter__(self) -> "_KeepAliveResponseWrapper":
        return self

    def __exit__(self, exc_type: Any, _exc: Any, _tb: Any) -> bool:
        if exc_type is not None:
            self._had_error = True
        self.close()
        return False

    def __del__(self) -> None:
        # Invariant #7: garbage-collected wrappers never return sockets to the pool.
        try:
            self._had_error = True
            self._release(allow_reuse=False)
            _close_quietly(self._resp)
        except Exception:
            pass


class KeepAliveHTTPSHandler(urllib.request.HTTPSHandler):
    """Per-client stdlib ``HTTPSHandler`` with thread-safe HTTP/1.1 Keep-Alive pooling.

    Inherits ``HTTPSHandler(context=None)`` to preserve ``http.client._create_https_context(11)``
    (ALPN ``['http/1.1']`` + TLS 1.3 PHA) and ``AbstractHTTPHandler.do_request_`` verbatim.
    """

    def __init__(
        self,
        *,
        debuglevel: int = 0,
        context: Any = None,
        check_hostname: bool | None = None,
        max_per_host: int = 4,
        idle_ttl: float = 25.0,
        blocksize: int = 65536,
        use_keep_alive: bool = True,
        connection_factory: Callable[..., Any] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        super().__init__(
            debuglevel=debuglevel,
            context=context,
            check_hostname=check_hostname,
        )
        # Python 3.11 leaves HTTPSHandler._context=None when context=None; populate explicitly
        # via http.client._create_https_context(11) so ALPN ['http/1.1'] + PHA are always set.
        if self._context is None:
            self._context = http.client._create_https_context(
                http.client.HTTPSConnection._http_vsn
            )
            if check_hostname is not None:
                self._context.check_hostname = check_hostname
        self._pools: dict[tuple[str, int], queue.LifoQueue[tuple[float, Any]]] = {}
        self._lock = threading.Lock()
        self._pool_epoch: int = 0
        self._closed: bool = False
        self._max_per_host = max(1, int(max_per_host))
        self._idle_ttl = max(0.0, float(idle_ttl))
        self._blocksize = max(8192, int(blocksize))
        self._use_keep_alive = bool(use_keep_alive)
        self._connection_factory = connection_factory or http.client.HTTPSConnection
        self._clock = clock or time.monotonic

    @property
    def pool_epoch(self) -> int:
        with self._lock:
            return self._pool_epoch

    @property
    def is_closed(self) -> bool:
        with self._lock:
            return self._closed

    def _drain_pools(self, pools: dict[tuple[str, int], queue.LifoQueue[tuple[float, Any]]]) -> None:
        for q in pools.values():
            while True:
                try:
                    _, conn = q.get_nowait()
                except queue.Empty:
                    break
                _close_quietly(conn)

    def reset_pool(self) -> None:
        """Increment ``pool_epoch`` and close every idle pooled socket (e.g. account switch)."""
        with self._lock:
            self._pool_epoch += 1
            old_pools = self._pools
            self._pools = {}
        self._drain_pools(old_pools)

    def close(self) -> None:
        """Permanently close the handler and all idle pooled sockets."""
        with self._lock:
            self._closed = True
            self._pool_epoch += 1
            old_pools = self._pools
            self._pools = {}
        self._drain_pools(old_pools)

    def _is_sock_idle_healthy(self, conn: Any) -> bool:
        sock = getattr(conn, "sock", None)
        if sock is None:
            return False
        pending_fn = getattr(sock, "pending", None)
        if callable(pending_fn):
            try:
                if pending_fn() > 0:
                    return False
            except Exception:
                return False
        try:
            with selectors.DefaultSelector() as sel:
                sel.register(sock, selectors.EVENT_READ)
                events = sel.select(timeout=0.0)
                return not events
        except (OSError, ValueError, KeyError):
            return False

    def _borrow_conn(
        self,
        pool_key: tuple[str, int],
        host_header: str,
        timeout: Any,
        *,
        force_fresh: bool = False,
    ) -> tuple[Any, bool, int]:
        with self._lock:
            epoch = self._pool_epoch
            q = None if force_fresh else self._pools.get(pool_key)
        now = float(self._clock())
        sock_timeout = _effective_socket_timeout(timeout)

        if q is not None:
            while True:
                try:
                    ts, conn = q.get_nowait()
                except queue.Empty:
                    break
                if (now - ts) < self._idle_ttl and self._is_sock_idle_healthy(conn):
                    sock = getattr(conn, "sock", None)
                    if sock is not None:
                        try:
                            conn.timeout = timeout
                            sock.settimeout(sock_timeout)
                        except OSError:
                            _close_quietly(conn)
                            continue
                        return conn, True, epoch
                _close_quietly(conn)

        fresh = self._connection_factory(
            host_header,
            timeout=timeout,
            context=self._context,
            blocksize=self._blocksize,
        )
        return fresh, False, epoch

    def _return_conn(self, pool_key: tuple[str, int], conn: Any, epoch: int) -> None:
        with self._lock:
            if self._closed or epoch != self._pool_epoch:
                should_close = True
                q = None
            else:
                should_close = False
                q = self._pools.setdefault(
                    pool_key,
                    queue.LifoQueue(maxsize=self._max_per_host),
                )
        if should_close or q is None:
            _close_quietly(conn)
            return
        try:
            q.put_nowait((float(self._clock()), conn))
        except queue.Full:
            _close_quietly(conn)

    @staticmethod
    def _extract_ajax_methods_from_request(req: urllib.request.Request) -> list[str] | None:
        body = req.data
        if not isinstance(body, (bytes, bytearray)):
            return None
        try:
            parsed = json.loads(bytes(body))
        except (ValueError, TypeError):
            return None
        if not isinstance(parsed, list) or not parsed:
            return None
        methods: list[str] = []
        for item in parsed:
            if not isinstance(item, dict):
                return None
            name = item.get("methodname")
            if not isinstance(name, str) or not name.strip():
                return None
            methods.append(name.strip())
        return methods

    def _is_retryable_on_stale_warm_socket(self, req: urllib.request.Request) -> bool:
        body = req.data
        if body is not None and not isinstance(body, (bytes, bytearray)):
            return False
        method = req.get_method().upper()
        if method in {"GET", "HEAD"}:
            return True
        if method == "POST" and getattr(req, "_idempotent_keepalive_retry", False) is True:
            path = urllib.parse.urlsplit(req.full_url).path
            if path not in _AJAX_SERVICE_PATHS:
                return False
            methods = self._extract_ajax_methods_from_request(req)
            if not methods:
                return False
            return is_idempotent_ajax_batch(methods)
        return False

    def https_open(self, req: urllib.request.Request) -> Any:
        if (
            not self._use_keep_alive
            or req.has_proxy()
            or getattr(req, "_tunnel_host", None)
        ):
            return super().https_open(req)

        host = req.host
        if not host:
            raise urllib.error.URLError("no host given")

        parsed = urllib.parse.urlsplit(req.full_url)
        pool_key = ((parsed.hostname or host).lower(), parsed.port or 443)

        headers = dict(req.unredirected_hdrs)
        headers.update({k: v for k, v in req.headers.items() if k not in headers})
        headers["Connection"] = "keep-alive"
        headers = {name.title(): val for name, val in headers.items()}

        encode_chunked = req.has_header("Transfer-encoding")
        method = req.get_method()

        req_timeout = getattr(req, "timeout", socket._GLOBAL_DEFAULT_TIMEOUT)
        for attempt in range(2):
            conn, was_warm, epoch = self._borrow_conn(
                pool_key,
                host,
                req_timeout,
                force_fresh=(attempt > 0),
            )
            if hasattr(conn, "set_debuglevel"):
                conn.set_debuglevel(self._debuglevel)

            in_request_phase = True
            try:
                conn.request(
                    method,
                    req.selector,
                    req.data,
                    headers,
                    encode_chunked=encode_chunked,
                )
                in_request_phase = False
                raw_resp = conn.getresponse()
            except TimeoutError as err:
                _close_quietly(conn)
                if in_request_phase:
                    raise urllib.error.URLError(err) from err
                raise
            except _STALE_WARM_ERRORS as err:
                _close_quietly(conn)
                if (
                    attempt == 0
                    and was_warm
                    and self._is_retryable_on_stale_warm_socket(req)
                ):
                    continue
                if in_request_phase and isinstance(err, OSError):
                    raise urllib.error.URLError(err) from err
                raise
            except OSError as err:
                _close_quietly(conn)
                if in_request_phase:
                    raise urllib.error.URLError(err) from err
                raise
            except BaseException:
                _close_quietly(conn)
                raise

            return _KeepAliveResponseWrapper(
                raw_resp,
                conn,
                self,
                pool_key,
                req.get_full_url(),
                epoch,
            )

        raise urllib.error.URLError("Keep-Alive request exhausted retries")
