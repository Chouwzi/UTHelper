import asyncio
import json
from datetime import datetime, timedelta
from pathlib import Path
import plistlib
import pytest
from types import SimpleNamespace
from unittest.mock import Mock

from core.notification_types import ActivityNotification, ScheduledReminder
from gui.macos_tray import MacTrayApp
from notifiers.macos import MacOSNotifier
from notifiers.windows import WindowsNotifier
from notifiers.desktop_content import format_class_schedule_notification
from platform_utils.autostart import AutostartState
from platform_utils.macos_autostart import LABEL, MacAutostartBackend
from platform_utils.macos_instance import MacInstanceBroker


def test_ci_screenshot_is_acknowledged_only_after_host_capture(tmp_path, monkeypatch):
    from scripts import smoke_macos_app

    request = {'screen': 'home'}
    (tmp_path / 'screen-request.json').write_text(json.dumps(request), encoding='utf-8')
    runner = Mock(side_effect=RuntimeError('capture unavailable'))
    monkeypatch.setattr(smoke_macos_app.subprocess, 'run', runner)
    captured = set()
    with pytest.raises(RuntimeError, match='capture unavailable'):
        smoke_macos_app.capture_requested_screen(tmp_path, captured)
    assert not captured
    assert not (tmp_path / 'screen-ack.json').exists()
    runner.side_effect = None
    smoke_macos_app.capture_requested_screen(tmp_path, captured)
    assert json.loads((tmp_path / 'screen-ack.json').read_text()) == request
    assert captured == {'home'}
    assert runner.call_args.args[0] == ['/usr/sbin/screencapture', '-x', str(tmp_path / 'home.png')]
    smoke_macos_app.capture_requested_screen(tmp_path, captured)
    assert runner.call_count == 2


@pytest.mark.parametrize('name', ['../../other', [], None])
def test_ci_screenshot_rejects_unknown_names(tmp_path, name):
    from scripts import smoke_macos_app

    (tmp_path / 'screen-request.json').write_text(json.dumps({'screen': name}), encoding='utf-8')
    with pytest.raises(RuntimeError, match='Invalid desktop screenshot request'):
        smoke_macos_app.capture_requested_screen(tmp_path, set())


def reminder(notification_id=42):
    return ScheduledReminder(
        activity=ActivityNotification(activity_id='activity', title='Quiz',
                                      course_id='course', course_name='Course', event_type='quiz',
                                      url='https://courses.ut.edu.vn/mod/quiz/view.php?id=1',
                                      submission_status='not_submitted',
                                      deadline=datetime.now() + timedelta(hours=2)),
        milestone=60, notification_id=notification_id,
        scheduled_at=datetime.now() + timedelta(hours=1),
    )


def notifier(tmp_path):
    center = Mock()
    center.send.return_value = True
    return MacOSNotifier(storage_dir=tmp_path, start_scheduler=False, native_center=center)


def test_schedules_survive_restart_and_reconcile_idempotently(tmp_path):
    first = notifier(tmp_path)
    activity = reminder()
    assert first.reconcile_schedules([activity]).scheduled == 1
    first.close()
    second = notifier(tmp_path)
    assert second.reconcile_schedules([activity]).scheduled == 0
    assert second.get_diagnostics()['pending_schedules'] == 1
    second.close()


def test_scheduled_delivery_records_macos_receipt_once(tmp_path):
    instance = notifier(tmp_path)
    activity = reminder()
    instance.reconcile_schedules([activity])
    value = instance._schedule_state[activity.state_key]
    instance._deliver_pending(activity.state_key, value)
    assert instance._native.send.call_count == 1
    receipt = instance.consume_delivery_receipts()
    assert receipt[0]['channel'] == 'macos'
    assert instance.consume_delivery_receipts() == []
    assert instance.get_diagnostics()['pending_schedules'] == 0
    instance.close()


def test_cancelled_schedule_never_delivers_stale_payload(tmp_path):
    instance = notifier(tmp_path)
    activity = reminder()
    instance.reconcile_schedules([activity])
    value = instance._schedule_state[activity.state_key]
    assert instance.cancel_activity('activity') == 1
    instance._deliver_pending(activity.state_key, value)
    instance._native.send.assert_not_called()
    instance.close()


def test_denied_notification_retries_without_recording_delivery(tmp_path):
    instance = notifier(tmp_path)
    instance._native.send.return_value = False
    activity = reminder()
    instance.reconcile_schedules([activity])
    instance._deliver_pending(activity.state_key, instance._schedule_state[activity.state_key])
    assert instance._schedule_state[activity.state_key]['retry_at']
    assert instance.consume_delivery_receipts() == []
    instance.close()


def bundle(tmp_path):
    app = tmp_path / 'Applications with spaces/UTHelper.app'
    (app / 'Contents/MacOS').mkdir(parents=True)
    (app / 'Contents/MacOS/UTHelper').touch()
    (app / 'Contents/Info.plist').write_bytes(plistlib.dumps({'CFBundleExecutable': 'UTHelper'}))
    return app


def test_autostart_enable_readback_disable_preserves_running_app(tmp_path):
    runner = Mock(return_value=SimpleNamespace(stdout='', returncode=0))
    backend = MacAutostartBackend(bundle_path=bundle(tmp_path), agents_dir=tmp_path / 'agents', runner=runner, uid=501)
    assert asyncio.run(backend.get_status()).state is AutostartState.DISABLED
    assert asyncio.run(backend.set_enabled(True)).enabled
    registration = plistlib.loads(backend.path.read_bytes())
    assert Path(registration['ProgramArguments'][0]).parts[-4:] == ('UTHelper.app', 'Contents', 'MacOS', 'UTHelper')
    assert registration['EnvironmentVariables']['UTHELPER_AUTOSTART'] == '1'
    assert asyncio.run(backend.set_enabled(False)).state is AutostartState.DISABLED
    assert not backend.path.exists()
    assert not any(call.args[0][1] == 'bootout' for call in runner.call_args_list)


def test_autostart_respects_user_disabling_login_item(tmp_path):
    runner = Mock(return_value=SimpleNamespace(stdout='', returncode=0))
    backend = MacAutostartBackend(bundle_path=bundle(tmp_path), agents_dir=tmp_path / 'agents', runner=runner, uid=501)
    assert asyncio.run(backend.set_enabled(True)).enabled
    runner.return_value.stdout = f'"{LABEL}" => true'
    assert asyncio.run(backend.set_enabled(True)).state is AutostartState.DISABLED_BY_USER


def test_autostart_detects_application_moved(tmp_path):
    runner = Mock(return_value=SimpleNamespace(stdout='', returncode=0))
    app = bundle(tmp_path)
    backend = MacAutostartBackend(bundle_path=app, agents_dir=tmp_path / 'agents', runner=runner, uid=501)
    asyncio.run(backend.set_enabled(True))
    moved = tmp_path / 'UTHelper.app'
    app.rename(moved)
    backend.bundle_path = moved
    assert asyncio.run(backend.get_status()).state is AutostartState.DISABLED
    assert asyncio.run(backend.set_enabled(True)).enabled


class MenuAdapter:
    def __init__(self, owner, path):
        self.owner, self.path = owner, path
        self.install_callback = None
        self.removed = 0

    def install(self, callback):
        self.install_callback = callback
        callback(True)

    def remove(self, callback):
        self.removed += 1
        callback()


def test_menu_opens_window_and_close_prevents_resurrection():
    opened = Mock()
    tray = MacTrayApp(on_show=opened, adapter_factory=MenuAdapter)
    assert tray.setup()
    tray.show_app()
    opened.assert_called_once()
    assert tray.close()
    tray._installed(True)
    assert not tray.is_ready
    assert not tray.setup()


def test_menu_quit_destroys_window_and_removes_icon():
    page = SimpleNamespace(run_task=Mock(), window=SimpleNamespace(destroy=Mock()))
    tray = MacTrayApp(page, adapter_factory=MenuAdapter)
    assert tray.setup()
    tray.exit_app()
    page.run_task.assert_called_once_with(page.window.destroy)
    assert not tray.is_ready


def test_autostart_rejects_executable_escape(tmp_path):
    app = bundle(tmp_path)
    (app / 'Contents/Info.plist').write_bytes(plistlib.dumps({'CFBundleExecutable': '../elsewhere'}))
    backend = MacAutostartBackend(bundle_path=app, agents_dir=tmp_path / 'agents', uid=501)
    assert asyncio.run(backend.set_enabled(True)).state is AutostartState.ERROR
    assert not backend.path.exists()


def test_instance_lock_survives_duplicate_and_releases_from_shutdown_thread(tmp_path):
    import threading
    first, second = MacInstanceBroker(tmp_path), MacInstanceBroker(tmp_path)
    assert first.acquire()
    assert not second.acquire()
    thread = threading.Thread(target=first.close)
    thread.start()
    thread.join(timeout=2)
    assert second.acquire()
    second.close()


def test_duplicate_request_before_ui_ready_is_not_lost(tmp_path, monkeypatch):
    monkeypatch.setattr('platform_utils.macos_native.notify_existing_instance', Mock())
    opened = Mock()

    class Observer:
        def __init__(self, callback, pending):
            self.callback, self.pending = callback, pending

        def start(self):
            if self.pending.exists():
                self.callback()

        def close(self):
            pass

    first = MacInstanceBroker(tmp_path, adapter_factory=Observer)
    second = MacInstanceBroker(tmp_path)
    assert first.acquire()
    assert not second.acquire()
    second.request_existing_show()
    first.bind_show_handler(opened)
    opened.assert_called_once()
    assert not first.pending.exists()
    first.close()


def test_activity_notification_content_matches_windows(tmp_path):
    windows = WindowsNotifier.__new__(WindowsNotifier)
    windows._show_toast = Mock(return_value=True)
    mac = notifier(tmp_path)
    assignments = [
        {'title': 'Quiz', 'course_name': 'Course', 'event_type': 'quiz', 'urgency': 'critical'},
        {'title': 'Assignment', 'course_name': 'Course', 'event_type': 'assign', 'urgency': 'warning'},
    ]
    assert windows.notify(assignments)
    assert mac.notify(assignments)
    assert mac._native.send.call_args.args[:2] == windows._show_toast.call_args.args[:2]
    mac.close()


def test_class_notification_keeps_mode_and_lead_time(tmp_path):
    mac = notifier(tmp_path)
    value = {'subject': 'Course', 'class_start_at': '2026-12-10T09:00:00',
             'lead_hours': 2, 'delivery_mode': 'online', 'room': 'Room', 'note': 'Note'}
    assert mac.notify_class_schedule_reminder(value)
    assert mac._native.send.call_args.args[:2] == format_class_schedule_notification(value)
    assert '2 giờ' in mac._native.send.call_args.args[1]
    mac.close()


def test_grade_notification_batch_matches_windows(tmp_path):
    windows = WindowsNotifier.__new__(WindowsNotifier)
    windows._show_toast = Mock(return_value=True)
    mac = notifier(tmp_path)
    changes = [SimpleNamespace(is_grade_alert=True, item_name='Quiz', old_grade='5', new_grade='8')
               for _ in range(2)]
    assert windows.notify(changes)
    assert mac.notify(changes)
    assert mac._native.send.call_args.args[:2] == windows._show_toast.call_args.args[:2]
    mac.close()


@pytest.mark.parametrize('readback', ['synthetic-check-value', 'wrong-value'])
def test_packaged_dependency_check_always_deletes_synthetic_keychain_entry(monkeypatch, readback):
    pytest.importorskip('pypdfium2')
    pytest.importorskip('lxml')
    keyring = pytest.importorskip('keyring')
    write = Mock()
    delete = Mock()
    monkeypatch.setattr(keyring, 'set_password', write)
    monkeypatch.setattr(keyring, 'get_password', lambda *_args: readback)
    monkeypatch.setattr(keyring, 'delete_password', delete)
    from platform_utils import macos_runtime_check
    monkeypatch.setattr(macos_runtime_check, '_require_ci_account', lambda: None)
    verify_native_dependencies = macos_runtime_check.verify_native_dependencies
    if readback == 'wrong-value':
        with pytest.raises(RuntimeError, match='Keychain read-back'):
            verify_native_dependencies()
    else:
        verify_native_dependencies()
    assert delete.call_args.args == write.call_args.args[:2]
