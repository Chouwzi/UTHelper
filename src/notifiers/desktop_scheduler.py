"""Durable desktop reminder scheduling shared by Windows and macOS.

Platform adapters own notification presentation. This worker owns persistence,
retry, cancellation and delivery receipts, independently of network polling.
"""
from datetime import datetime, timedelta
import logging
from pathlib import Path
import threading

from config import _USER_DATA_DIR
from core.notification_types import ScheduleResult, ScheduledReminder
from core.safe_file_io import SafeFileIO

logger = logging.getLogger(__name__)


class DesktopReminderScheduler:
    _SCHEDULE_RETRY_MINUTES = 5
    _scheduler_channel = "windows"

    def reconcile_class_schedule_reminders(self, reminders) -> ScheduleResult:
        """Replace class reminders without disturbing deadline reminders."""
        self._ensure_schedule_runtime()
        desired: dict[str, dict] = {}
        for reminder in reminders:
            session = reminder.session
            key = f"class_schedule:{reminder.reminder_id}"
            desired[key] = {
                "kind": "class_schedule",
                "reminder_id": reminder.reminder_id,
                "subject": session.subject,
                "course_code": session.course_code,
                "room": session.room,
                "campus": session.campus,
                "note": session.note,
                "delivery_mode": reminder.delivery_mode,
                "lead_hours": reminder.lead_hours,
                "class_start_at": session.start_at.isoformat(),
                "scheduled_at": reminder.scheduled_at.isoformat(),
                "retry_at": "",
            }

        with self._schedule_condition:
            previous = self._schedule_state
            existing_class = {
                key: value
                for key, value in previous.items()
                if key.startswith("class_schedule:")
            }
            deadline_items = {
                key: value
                for key, value in previous.items()
                if not key.startswith("class_schedule:")
            }
            result = ScheduleResult(desired=len(desired))
            result.cancelled = sum(
                1 for key, value in existing_class.items()
                if key not in desired or not self._same_schedule(value, desired.get(key))
            )
            result.scheduled = sum(
                1 for key, value in desired.items()
                if key not in existing_class or not self._same_schedule(existing_class.get(key), value)
            )
            for key, value in desired.items():
                old_value = existing_class.get(key)
                if self._same_schedule(old_value, value) and old_value:
                    value["retry_at"] = old_value.get("retry_at", "")
            self._schedule_state = {**deadline_items, **desired}
            try:
                self._save_schedule_state_locked()
                self.last_schedule_error = ""
            except Exception as exc:
                result.failed += 1
                result.errors.append(str(exc))
                self.last_schedule_error = str(exc)
                logger.warning("Cannot persist desktop class reminders: %s", exc)
            self._schedule_condition.notify_all()

        self._start_schedule_worker()
        return result

    def reconcile_schedules(
        self, reminders: list[ScheduledReminder]
    ) -> ScheduleResult:
        """Persist reminders and wake the tray-owned desktop scheduler.

        desktop does not expose the same AlarmManager API as Android through
        the current Flet adapter.  The autostart/tray process therefore owns a
        durable, non-network scheduler and delivers reminders at their known
        deadline milestones without waiting for the next Moodle poll.
        """
        self._ensure_schedule_runtime()
        result = ScheduleResult(desired=len(reminders))
        desired = {
            reminder.state_key: self._serialize_reminder(reminder)
            for reminder in reminders
        }

        with self._schedule_condition:
            previous = self._schedule_state
            previous_deadlines = {
                key: value
                for key, value in previous.items()
                if not key.startswith("class_schedule:")
            }
            class_items = {
                key: value
                for key, value in previous.items()
                if key.startswith("class_schedule:")
            }
            result.cancelled = sum(
                1
                for key, value in previous_deadlines.items()
                if key not in desired or not self._same_schedule(value, desired.get(key))
            )
            result.scheduled = sum(
                1
                for key, value in desired.items()
                if key not in previous_deadlines or not self._same_schedule(previous_deadlines.get(key), value)
            )

            # Preserve retry metadata only when the actual reminder is unchanged.
            for key, value in desired.items():
                old_value = previous_deadlines.get(key)
                if self._same_schedule(old_value, value) and old_value:
                    value["retry_at"] = old_value.get("retry_at", "")
            # Deadline reconciliation must not delete class-schedule reminders.
            self._schedule_state = {**class_items, **desired}
            try:
                self._save_schedule_state_locked()
                self.last_schedule_error = ""
            except Exception as exc:
                result.failed += 1
                result.errors.append(str(exc))
                self.last_schedule_error = str(exc)
                logger.warning("Cannot persist desktop reminder schedules: %s", exc)
            self._schedule_condition.notify_all()

        self._start_schedule_worker()
        return result

    def cancel_activity(self, activity_id: str) -> int:
        """Cancel all pending desktop reminders for one Moodle activity."""
        self._ensure_schedule_runtime()
        with self._schedule_condition:
            matching = [
                key
                for key, value in self._schedule_state.items()
                if str(value.get("activity_id", "")) == str(activity_id)
            ]
            for key in matching:
                self._schedule_state.pop(key, None)
            if matching:
                self._save_schedule_state_locked()
                self._schedule_condition.notify_all()
            return len(matching)

    def get_diagnostics(self) -> dict:
        """Return scheduler diagnostics without exposing mutable state."""
        self._ensure_schedule_runtime()
        with self._schedule_condition:
            return {
                "pending_schedules": len(self._schedule_state),
                "scheduler_running": bool(
                    self._scheduler_thread and self._scheduler_thread.is_alive()
                ),
                "scheduled_delivered": self.scheduled_delivered,
                "last_scheduled_delivery_at": self.last_scheduled_delivery_at,
                "last_schedule_error": self.last_schedule_error,
                "last_toast_error": self.last_error,
                "is_packaged": self.is_packaged,
                "aumid": self.aumid,
            }

    def consume_delivery_receipts(self) -> list[dict]:
        """Return native scheduled-toast receipts exactly once."""
        self._ensure_schedule_runtime()
        with self._schedule_condition:
            receipts = SafeFileIO.read_json_safe(self._receipt_path, list)
            if receipts:
                SafeFileIO.write_json_atomic(self._receipt_path, [])
            return [item for item in receipts if isinstance(item, dict)]

    def close(self) -> None:
        """Stop the in-process scheduler during an orderly tray shutdown."""
        self._ensure_schedule_runtime()
        with self._schedule_condition:
            self._scheduler_stopping = True
            self._scheduler_enabled = False
            self._schedule_condition.notify_all()
        thread = self._scheduler_thread
        if thread and thread is not threading.current_thread():
            thread.join(timeout=1)
        with self._schedule_condition:
            if self._scheduler_thread is thread and (thread is None or not thread.is_alive()):
                self._scheduler_thread = None

    def _ensure_schedule_runtime(self) -> None:
        """Initialize scheduler fields for tests constructing via ``__new__``."""
        if hasattr(self, "_schedule_condition"):
            return
        self.last_schedule_error = ""
        self.last_scheduled_delivery_at = ""
        self.scheduled_delivered = 0
        directory = Path(getattr(self, '_schedule_storage_dir', _USER_DATA_DIR))
        self._schedule_state_path = directory / f"{self._scheduler_channel}_notification_schedules.json"
        self._receipt_path = directory / f"{self._scheduler_channel}_notification_receipts.json"
        self._class_receipt_path = directory / f"{self._scheduler_channel}_class_schedule_receipts.json"
        self._schedule_condition = threading.Condition(threading.RLock())
        cached = SafeFileIO.read_json_safe(
            self._schedule_state_path, dict
        )
        # Validate nested records as well as the JSON root: a damaged entry
        # must not break cancellation or stop all other account reminders.
        self._schedule_state = {
            key: value for key, value in cached.items()
            if isinstance(value, dict) and self._parse_iso(value.get('scheduled_at')) is not None
        }
        self._scheduler_stopping = False
        self._scheduler_thread = None
        self._scheduler_enabled = True
        if len(self._schedule_state) != len(cached):
            try:
                self._save_schedule_state_locked()
            except OSError:
                # Keep the valid in-memory records even if a read-only/full
                # disk prevents cache repair. Initialization must still finish.
                self.last_schedule_error = 'Cannot persist repaired reminder cache'
                logger.warning(self.last_schedule_error)

    def _start_schedule_worker(self) -> None:
        self._ensure_schedule_runtime()
        with self._schedule_condition:
            if not self._scheduler_enabled:
                return
            if self._scheduler_thread and self._scheduler_thread.is_alive():
                return
            self._scheduler_stopping = False
            self._scheduler_thread = threading.Thread(
                target=self._schedule_worker,
                daemon=True,
                name=f"{self._scheduler_channel}-reminder-scheduler",
            )
            self._scheduler_thread.start()

    def _schedule_worker(self) -> None:
        try:
            while True:
                with self._schedule_condition:
                    if self._scheduler_stopping:
                        return
                    key, value, due_at = self._next_pending_locked()
                    if key is None or value is None or due_at is None:
                        self._schedule_condition.wait()
                        continue
                    wait_seconds = (due_at - datetime.now()).total_seconds()
                    if wait_seconds > 0:
                        self._schedule_condition.wait(timeout=wait_seconds)
                        continue
                self._deliver_pending(key, value)
        except Exception as exc:
            self.last_schedule_error = str(exc)
            logger.exception("Desktop reminder scheduler stopped unexpectedly")

    def _next_pending_locked(self) -> tuple[str | None, dict | None, datetime | None]:
        next_item: tuple[str, dict, datetime] | None = None
        invalid: list[str] = []
        for key, value in self._schedule_state.items():
            raw_due = value.get("retry_at") or value.get("scheduled_at")
            due_at = self._parse_iso(raw_due)
            if due_at is None:
                invalid.append(key)
                continue
            if next_item is None or due_at < next_item[2]:
                next_item = (key, value, due_at)
        for key in invalid:
            self._schedule_state.pop(key, None)
        if invalid:
            self._save_schedule_state_locked()
        return next_item or (None, None, None)

    def _deliver_pending(self, key: str, value: dict) -> None:
        with self._schedule_condition:
            if self._scheduler_stopping or self._schedule_state.get(key) != value:
                return
        now = datetime.now()
        is_class = value.get("kind") == "class_schedule"
        deadline = self._parse_iso(
            value.get("class_start_at") if is_class else value.get("deadline")
        )
        if deadline is not None and deadline <= now:
            self._remove_schedule_if_current(key, value)
            return

        delivered = (
            self.notify_class_schedule_reminder(value)
            if is_class
            else self.notify([self._scheduled_activity(value)]) is True
        )
        with self._schedule_condition:
            if self._schedule_state.get(key) != value:
                return
            if delivered:
                self._schedule_state.pop(key, None)
                self.scheduled_delivered += 1
                self.last_scheduled_delivery_at = now.isoformat()
                self.last_schedule_error = ""
                receipt_path = self._receipt_path
                if is_class:
                    receipt_path = (
                        getattr(self, "_class_receipt_path", None)
                        or self._receipt_path
                    )
                receipts = SafeFileIO.read_json_safe(receipt_path, list)
                receipts.append(
                    {
                        "activity_key": value.get("activity_key", value.get("reminder_id", "")),
                        "deadline_revision": value.get("deadline_revision", ""),
                        "milestone": value.get(
                            "milestone",
                            f"class_schedule_{value.get('lead_hours', 1)}h" if is_class else None,
                        ),
                        "channel": self._scheduler_channel,
                        "delivered_at": now.isoformat(),
                    }
                )
                SafeFileIO.write_json_atomic(receipt_path, receipts[-500:])
            else:
                retry_at = now + timedelta(minutes=self._SCHEDULE_RETRY_MINUTES)
                if deadline is not None and retry_at >= deadline:
                    self._schedule_state.pop(key, None)
                else:
                    value["retry_at"] = retry_at.isoformat()
                    self.last_schedule_error = self.last_error or "toast delivery failed"
            self._save_schedule_state_locked()
            self._schedule_condition.notify_all()

    def _remove_schedule_if_current(self, key: str, value: dict) -> None:
        with self._schedule_condition:
            if self._schedule_state.get(key) == value:
                self._schedule_state.pop(key, None)
                self._save_schedule_state_locked()

    def _save_schedule_state_locked(self) -> None:
        if not SafeFileIO.write_json_atomic(
            self._schedule_state_path, self._schedule_state
        ):
            raise OSError("atomic desktop schedule state write failed")

    @staticmethod
    def _same_schedule(left: dict | None, right: dict | None) -> bool:
        if not left or not right:
            return False
        ignored = {"retry_at"}
        return {
            key: value for key, value in left.items() if key not in ignored
        } == {
            key: value for key, value in right.items() if key not in ignored
        }

    @staticmethod
    def _serialize_reminder(reminder: ScheduledReminder) -> dict:
        activity = reminder.activity
        return {
            "activity_id": activity.activity_id,
            "activity_key": activity.key,
            "title": activity.title,
            "course_name": activity.course_name,
            "event_type": activity.event_type,
            "deadline": activity.deadline.isoformat() if activity.deadline else "",
            "url": activity.url,
            "milestone": reminder.milestone,
            "scheduled_at": reminder.scheduled_at.isoformat(),
            "revision": activity.revision,
            "deadline_revision": activity.deadline_revision,
            "retry_at": "",
        }

    @staticmethod
    def _scheduled_activity(value: dict) -> dict:
        return {
            "id": value.get("activity_id", ""),
            "title": value.get("title", "Hoạt động sắp đến hạn"),
            "course_name": value.get("course_name", ""),
            "event_type": value.get("event_type", "other"),
            "deadline": value.get("deadline", ""),
            "url": value.get("url", ""),
            "urgency": "critical",
        }

    @staticmethod
    def _parse_iso(value) -> datetime | None:
        try:
            parsed = datetime.fromisoformat(str(value)) if value else None
            # The worker compares against datetime.now(). Preserve the instant
            # when older/imported records carry an explicit UTC offset.
            if parsed is not None and parsed.tzinfo is not None:
                parsed = parsed.astimezone().replace(tzinfo=None)
            return parsed
        except (TypeError, ValueError, OverflowError, OSError):
            return None
