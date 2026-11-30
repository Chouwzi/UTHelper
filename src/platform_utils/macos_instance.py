"""Single desktop owner with harmless show-window handoff for macOS."""
import os
from pathlib import Path
from types import SimpleNamespace
import threading

from filelock import FileLock, Timeout


class MacInstanceBroker:
    def __init__(self, directory, *, adapter_factory=None):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.pending = self.directory / 'instance.show'
        path = self.directory / 'instance.lock'
        if path.is_symlink():
            raise OSError('Refusing a symlink instance lock')
        self.lock = FileLock(path, timeout=0, mode=0o600, thread_local=False)
        self._adapter_factory = adapter_factory
        self._adapter = None
        self._closed = False
        self._mutex = threading.RLock()

    def acquire(self):
        try:
            self.lock.acquire()
            return True
        except Timeout:
            return False

    def request_existing_show(self):
        fd = os.open(self.pending, os.O_CREAT | os.O_WRONLY | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        os.close(fd)
        from platform_utils.macos_native import notify_existing_instance
        notify_existing_instance()

    def bind_show_handler(self, handler):
        from platform_utils.macos_native import MacShowObserver

        def show():
            with self._mutex:
                if self._closed:
                    return
                self.pending.unlink(missing_ok=True)
            handler()

        with self._mutex:
            if self._closed:
                return
            self._adapter = (self._adapter_factory or MacShowObserver)(show, self.pending)
            self._adapter.start()

    def close(self, timeout_seconds=1.0):
        with self._mutex:
            if self._closed:
                return
            self._closed = True
            if self._adapter is not None:
                self._adapter.close()
            self.lock.release()


def bootstrap_macos_instance(directory, *, autostart_launch=False):
    broker = MacInstanceBroker(directory)
    if broker.acquire():
        return SimpleNamespace(exit_code=None, broker=broker, force_visible=not autostart_launch)
    if not autostart_launch:
        broker.request_existing_show()
    return SimpleNamespace(exit_code=0, broker=None, force_visible=False)
