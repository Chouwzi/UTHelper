"""Pure DI Moodle Web submission gateway & FD-pinned 64 KiB streaming multipart upload.

Strictly zero imports from ``config``, ``platform_utils``, ``gui``, or ``core.ws_functions``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import io
import os
from pathlib import Path
import stat
import threading
import time
import uuid


_STREAM_CHUNK_SIZE = 65536
_PROGRESS_MIN_BYTES = 65536
_PROGRESS_MIN_INTERVAL_S = 0.05
_EWMA_ALPHA = 0.3


class UploadCancelledError(RuntimeError):
    """Raised when a streaming multipart upload is cancelled via ``cancel_event``."""


def _escape_multipart_param(value: str) -> str:
    """Sanitize and escape an RFC-7578 ``Content-Disposition`` parameter value."""
    cleaned = str(value or "").replace("\r", "").replace("\n", "").replace("\x00", "")
    return cleaned.replace("\\", "\\\\").replace('"', '\\"')


def _sanitize_header_value(value: str, default: str = "application/octet-stream") -> str:
    """Strip CR/LF/NUL from a MIME header value to prevent header injection."""
    cleaned = str(value or "").replace("\r", "").replace("\n", "").replace("\x00", "").strip()
    return cleaned or default


class _MultipartStreamReader(io.RawIOBase):
    """FD-pinned ``O(64 KiB)`` streaming ``multipart/form-data`` reader.

    - Opens ``source_path`` once (``O_NOFOLLOW`` where available, plus ``lstat`` symlink
      check on platforms without ``O_NOFOLLOW``) and verifies ``S_ISREG`` and ``st_size > 0``
      via ``os.fstat(fd)``.
    - Reads strictly from the pinned descriptor and aborts immediately with ``OSError`` if
      the underlying file truncates or grows mid-transfer (preventing ``Content-Length``
      framing desynchronization).
    - Supports repeated fields (e.g. ``accepted_types[]``) via ``Sequence[tuple[str, str]]``.
    - Checks ``cancel_event`` before every chunk, raising ``UploadCancelledError`` immediately.
    - Reports EWMA ``speed_bps`` progress throttled to ``>= 64 KiB`` or ``>= 50ms``.
    """

    def __init__(
        self,
        fields: Sequence[tuple[str, str]] | Mapping[str, str],
        file_field: str,
        filename: str,
        source_path: Path | str | None = None,
        raw_bytes: bytes | None = None,
        content_type: str = "application/octet-stream",
        cancel_event: threading.Event | None = None,
        on_progress: Callable[[int, int, float], None] | None = None,
        *,
        boundary: str | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        super().__init__()
        if (source_path is None) == (raw_bytes is None):
            raise ValueError("Provide exactly one of source_path or raw_bytes")

        self._cancel_event = cancel_event
        self._on_progress = on_progress
        self._clock = clock or time.monotonic
        self._fd: int | None = None
        self._raw_bytes: bytes | None = None
        self._raw_pos: int = 0
        self._file_size: int = 0
        self._file_bytes_sent: int = 0
        self._closed_reader: bool = False

        if raw_bytes is not None:
            payload = bytes(raw_bytes)
            if len(payload) <= 0:
                raise ValueError("Empty (0-byte) file cannot be uploaded to Moodle")
            self._raw_bytes = payload
            self._file_size = len(payload)
        else:
            assert source_path is not None
            path_str = os.fspath(source_path)
            if not hasattr(os, "O_NOFOLLOW"):
                lst = os.lstat(path_str)
                if stat.S_ISLNK(lst.st_mode):
                    raise OSError("Refusing to follow symbolic link for upload")
            flags = (
                os.O_RDONLY
                | getattr(os, "O_BINARY", 0)
                | getattr(os, "O_NOFOLLOW", 0)
            )
            fd = os.open(path_str, flags)
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    raise OSError("Upload source is not a regular file")
                if st.st_size <= 0:
                    raise ValueError("Empty (0-byte) file cannot be uploaded to Moodle")
                self._file_size = int(st.st_size)
                self._fd = fd
            except BaseException:
                try:
                    os.close(fd)
                except OSError:
                    pass
                raise

        raw_boundary = boundary or f"----UTHelperFormBoundary{uuid.uuid4().hex}"
        clean_boundary = (
            str(raw_boundary).replace("\r", "").replace("\n", "").replace("\x00", "").strip()
            or f"----UTHelperFormBoundary{uuid.uuid4().hex}"
        )
        self.boundary: str = clean_boundary

        field_pairs: Sequence[tuple[str, str]]
        if isinstance(fields, Mapping):
            field_pairs = list(fields.items())
        else:
            field_pairs = list(fields)

        prefix_chunks: list[bytes] = []
        for key, val in field_pairs:
            esc_key = _escape_multipart_param(key)
            val_str = str(val if val is not None else "")
            prefix_chunks.append(
                (
                    f"--{self.boundary}\r\n"
                    f'Content-Disposition: form-data; name="{esc_key}"\r\n'
                    f"\r\n"
                    f"{val_str}\r\n"
                ).encode("utf-8")
            )

        esc_file_field = _escape_multipart_param(file_field)
        esc_filename = _escape_multipart_param(filename)
        clean_ct = _sanitize_header_value(content_type)
        prefix_chunks.append(
            (
                f"--{self.boundary}\r\n"
                f'Content-Disposition: form-data; name="{esc_file_field}"; filename="{esc_filename}"\r\n'
                f"Content-Type: {clean_ct}\r\n"
                f"\r\n"
            ).encode("utf-8")
        )

        self._prefix: bytes = b"".join(prefix_chunks)
        self._prefix_pos: int = 0
        self._suffix: bytes = f"\r\n--{self.boundary}--\r\n".encode("utf-8")
        self._suffix_pos: int = 0
        self._stage: int = 0  # 0=prefix, 1=file payload, 2=suffix, 3=done

        self.content_length: int = len(self._prefix) + self._file_size + len(self._suffix)

        now = float(self._clock())
        self._start_time: float = now
        self._last_progress_time: float = now
        self._last_progress_bytes: int = 0
        self._ewma_speed_bps: float = 0.0

    def readable(self) -> bool:
        return True

    def _check_cancelled(self) -> None:
        if self._cancel_event is not None and self._cancel_event.is_set():
            self.close()
            raise UploadCancelledError("Upload cancelled by user")

    def _close_fd(self) -> None:
        fd = self._fd
        self._fd = None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    def _emit_progress(self, *, force: bool = False) -> None:
        cb = self._on_progress
        if cb is None:
            return
        now = float(self._clock())
        dt = now - self._last_progress_time
        bytes_since_last = self._file_bytes_sent - self._last_progress_bytes
        if not force and bytes_since_last < _PROGRESS_MIN_BYTES and dt < _PROGRESS_MIN_INTERVAL_S:
            return
        if dt > 1e-6 and bytes_since_last > 0:
            instant_bps = bytes_since_last / dt
            if self._ewma_speed_bps <= 0.0:
                self._ewma_speed_bps = instant_bps
            else:
                self._ewma_speed_bps = (
                    _EWMA_ALPHA * instant_bps
                    + (1.0 - _EWMA_ALPHA) * self._ewma_speed_bps
                )
        elif self._ewma_speed_bps <= 0.0 and self._file_bytes_sent > 0:
            elapsed = max(now - self._start_time, 1e-6)
            self._ewma_speed_bps = self._file_bytes_sent / elapsed
        self._last_progress_time = now
        self._last_progress_bytes = self._file_bytes_sent
        try:
            cb(self._file_bytes_sent, self._file_size, self._ewma_speed_bps)
        except UploadCancelledError:
            self.close()
            raise
        except Exception:
            pass

    def read(self, size: int | None = -1) -> bytes:
        if self._closed_reader:
            return b""
        if size is None or size < 0:
            parts: list[bytes] = []
            while True:
                piece = self.read(_STREAM_CHUNK_SIZE)
                if not piece:
                    break
                parts.append(piece)
            return b"".join(parts)
        if size == 0:
            self._check_cancelled()
            return b""
        if self._stage >= 3:
            return b""

        self._check_cancelled()
        out = bytearray()
        remaining = int(size)

        while remaining > 0 and self._stage < 3:
            self._check_cancelled()
            if self._stage == 0:
                avail = len(self._prefix) - self._prefix_pos
                if avail <= 0:
                    self._stage = 1
                    continue
                take = min(remaining, avail)
                out.extend(self._prefix[self._prefix_pos : self._prefix_pos + take])
                self._prefix_pos += take
                remaining -= take
                if self._prefix_pos >= len(self._prefix):
                    self._stage = 1
            elif self._stage == 1:
                left = self._file_size - self._file_bytes_sent
                if left <= 0:
                    self._stage = 2
                    continue
                take = min(remaining, left)
                if self._raw_bytes is not None:
                    chunk = self._raw_bytes[self._raw_pos : self._raw_pos + take]
                    self._raw_pos += len(chunk)
                else:
                    if self._fd is None:
                        self.close()
                        raise OSError("Upload file descriptor closed prematurely")
                    chunk = os.read(self._fd, take)
                    if not chunk:
                        self.close()
                        raise OSError(
                            f"File truncated during upload: expected {self._file_size} bytes, "
                            f"read {self._file_bytes_sent}"
                        )
                out.extend(chunk)
                self._file_bytes_sent += len(chunk)
                remaining -= len(chunk)
                is_done = self._file_bytes_sent >= self._file_size
                if is_done:
                    if self._fd is not None:
                        extra = os.read(self._fd, 1)
                        if extra:
                            self.close()
                            raise OSError(
                                f"File grew during upload beyond {self._file_size} bytes"
                            )
                        self._close_fd()
                    self._stage = 2
                self._emit_progress(force=is_done)
            elif self._stage == 2:
                avail = len(self._suffix) - self._suffix_pos
                if avail <= 0:
                    self._stage = 3
                    break
                take = min(remaining, avail)
                out.extend(self._suffix[self._suffix_pos : self._suffix_pos + take])
                self._suffix_pos += take
                remaining -= take
                if self._suffix_pos >= len(self._suffix):
                    self._stage = 3

        return bytes(out)

    def readinto(self, b: bytearray | memoryview) -> int:  # type: ignore[override]
        data = self.read(len(b))
        n = len(data)
        b[:n] = data
        return n

    def close(self) -> None:
        self._closed_reader = True
        self._close_fd()
        if not self.closed:
            super().close()
