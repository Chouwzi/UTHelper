"""macOS desktop notifications while the application is running."""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Mapping

from notifiers.base import BaseNotifier
from notifiers.desktop_scheduler import DesktopReminderScheduler

logger = logging.getLogger(__name__)

# Values are argv, not interpolated AppleScript, so course names cannot become
# commands. macOS handles the notification permission for the sending app.
_NOTIFICATION_SCRIPT = (
    "on run argv\n"
    "display notification (item 2 of argv) with title (item 1 of argv)\n"
    "end run"
)


def _field(item, name: str) -> str:
    value = item.get(name, "") if isinstance(item, Mapping) else getattr(item, name, "")
    return str(value or "")


class MacOSNotifier(DesktopReminderScheduler, BaseNotifier):
    """Deliver alerts using the built-in macOS notification service."""

    channel_name = "macos"
    backend_name = "macos_notification_center"
    _scheduler_channel = 'macos'

    def __init__(self, *, storage_dir=None, start_scheduler=True, native_center=None):
        if storage_dir is not None:
            self._schedule_storage_dir = storage_dir
        self._ensure_schedule_runtime()
        self._scheduler_enabled = False
        self._start_on_setup = start_scheduler
        self.last_error = ''
        self.is_packaged = True
        self.aumid = 'io.github.chouwzi.uthelper'
        self._native = native_center
        self._native_failed = False

    def setup(self, page=None):
        try:
            if self._native is None:
                from platform_utils.macos_native import get_notification_center
                self._native = get_notification_center()
            self._native.request_permission()
        except Exception:
            self._native_failed = True
            self.last_error = 'macOS notification center unavailable'
            logger.warning(self.last_error, exc_info=True)
        self._scheduler_enabled = self._start_on_setup
        self._start_schedule_worker()

    def notify_class_schedule_reminder(self, value):
        subject = str(value.get('subject') or 'Buổi học sắp bắt đầu')
        start = self._parse_iso(value.get('class_start_at'))
        body = ' · '.join(str(item) for item in (
            start.strftime('%H:%M') if start else '', value.get('room', ''),
            value.get('campus', ''), value.get('note', ''),
        ) if item)
        return self.notify([{'title': subject, 'body': body}])

    def notify(self, assignments) -> bool:
        success = True
        for item in assignments:
            title = _field(item, "title") or "UTHelper"
            body = _field(item, "body") or _field(item, "course_name") or _field(item, "course")
            remaining = _field(item, "remaining")
            if remaining and not _field(item, "body"):
                body = f"{body} · Còn {remaining}" if body else f"Còn {remaining}"
            if self._native is not None:
                try:
                    delivered = self._native.send(title, body, _field(item, 'url')) is True
                    self.last_error = '' if delivered else 'Notification permission or delivery unavailable'
                    success = delivered and success
                except Exception:
                    self.last_error = 'Native notification delivery failed'
                    logger.warning(self.last_error, exc_info=True)
                    success = False
                continue
            if self._native_failed:
                success = False
                continue
            try:
                result = subprocess.run(
                    ["/usr/bin/osascript", "-e", _NOTIFICATION_SCRIPT, "--", title, body],
                    check=False,
                    capture_output=True,
                    timeout=10,
                )
                if result.returncode:
                    logger.warning("macOS notification command failed: %s", result.returncode)
                    success = False
            except (OSError, subprocess.TimeoutExpired):
                logger.warning("Cannot send macOS notification", exc_info=True)
                success = False
        return success
