"""Mac menu-bar owner matching the desktop tray lifecycle contract."""
import logging
import threading
from pathlib import Path

logger = logging.getLogger(__name__)


class MacTrayApp:
    def __init__(self, page=None, *, on_show=None, adapter_factory=None):
        self._page = page
        self._on_show = on_show
        self._adapter_factory = adapter_factory
        self._adapter = None
        self._lock = threading.RLock()
        self._ready = threading.Event()
        self._done = threading.Event()
        self._closed = False

    @property
    def is_ready(self):
        with self._lock:
            return self._ready.is_set() and not self._closed

    def setup(self, ready_timeout_seconds=3.0):
        try:
            with self._lock:
                if self._closed:
                    return False
                if self._adapter is None:
                    self._done.clear()
                    from gui.tray import _resolve_tray_icon_path
                    from platform_utils.macos_native import MacMenuBar
                    path = Path(_resolve_tray_icon_path())
                    png = path.with_suffix('.png')
                    self._adapter = (self._adapter_factory or MacMenuBar)(self, str(png if png.is_file() else path))
                    self._adapter.install(self._installed)
            self._done.wait(min(max(float(ready_timeout_seconds), 0), 3.0))
            return self.is_ready
        except Exception:
            logger.exception('macOS menu bar unavailable; keeping window accessible')
            return False

    def _installed(self, success):
        with self._lock:
            if success and not self._closed:
                self._ready.set()
                logger.info('macOS menu bar ready')
            elif self._closed and self._adapter is not None:
                self._adapter.remove(lambda: None)
            elif not success:
                # The adapter has cleaned its partial status item. Allow a
                # subsequent setup attempt instead of retaining a dead handle.
                self._adapter = None
            self._done.set()

    def show_app(self, *_args):
        if self._on_show is not None and not self._closed:
            self._on_show()

    def exit_app(self, *_args):
        if self._page is not None:
            self._page.run_task(self._page.window.destroy)
        self.close()

    def close(self, timeout_seconds=1.0):
        done = threading.Event()
        with self._lock:
            self._closed = True
            self._ready.clear()
            self._done.set()
            adapter = self._adapter
        if adapter is None:
            return True
        adapter.remove(done.set)
        return done.wait(min(max(float(timeout_seconds), 0), 1.0))

    def notify(self, title, message):
        from platform_utils.macos_native import get_notification_center
        try:
            return get_notification_center().send(title, message)
        except Exception:
            return False
