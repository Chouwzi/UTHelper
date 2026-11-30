"""macOS desktop notifications while the application is running."""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Mapping

from notifiers.base import BaseNotifier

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


class MacOSNotifier(BaseNotifier):
    """Deliver alerts using the built-in macOS notification service."""

    channel_name = "macos"
    backend_name = "macos_notification_center"

    def notify(self, assignments) -> bool:
        success = True
        for item in assignments:
            title = _field(item, "title") or "UTHelper"
            body = _field(item, "body") or _field(item, "course_name") or _field(item, "course")
            remaining = _field(item, "remaining")
            if remaining and not _field(item, "body"):
                body = f"{body} · Còn {remaining}" if body else f"Còn {remaining}"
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
