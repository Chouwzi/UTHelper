"""Failure-path regressions for Mac native adapters and desktop reminders."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from notifiers.macos import MacOSNotifier
from platform_utils.autostart import AutostartState
from platform_utils import macos_native
from platform_utils.macos_autostart import MacAutostartBackend


@pytest.mark.parametrize('damaged', [None, [], 'invalid record', 42, {'scheduled_at': 'broken'}])
def test_one_damaged_cached_reminder_does_not_block_valid_delivery(tmp_path, damaged):
    valid = {'activity_id': 'quiz', 'scheduled_at': (datetime.now() - timedelta(seconds=1)).isoformat(),
             'deadline': (datetime.now() + timedelta(hours=1)).isoformat(), 'title': 'Quiz'}
    path = tmp_path / 'macos_notification_schedules.json'
    path.write_text(json.dumps({'broken': damaged, 'good': valid}), encoding='utf-8')
    native = Mock()
    native.send.return_value = True
    notifier = MacOSNotifier(storage_dir=tmp_path, start_scheduler=False, native_center=native)
    try:
        # Cancellation can happen immediately on logout, before a worker runs.
        assert notifier.cancel_activity('unrelated') == 0
        key, payload, due = notifier._next_pending_locked()
        assert key == 'good' and due <= datetime.now()
        notifier._deliver_pending(key, payload)
        native.send.assert_called_once()
        assert notifier.get_diagnostics()['pending_schedules'] == 0
        assert notifier.consume_delivery_receipts()[0]['channel'] == 'macos'
    finally:
        notifier.close()


def test_cache_repair_write_failure_keeps_scheduler_initialized(tmp_path, monkeypatch):
    from core.safe_file_io import SafeFileIO
    path = tmp_path / 'macos_notification_schedules.json'
    path.write_text(json.dumps({'broken': None}), encoding='utf-8')
    monkeypatch.setattr(SafeFileIO, 'write_json_atomic', lambda *_args: False)
    notifier = MacOSNotifier(storage_dir=tmp_path, start_scheduler=False, native_center=Mock())
    assert notifier.get_diagnostics()['pending_schedules'] == 0
    assert notifier.get_diagnostics()['last_schedule_error']
    notifier.close()


def test_menu_setup_can_recover_after_an_initial_install_failure():
    from gui.macos_tray import MacTrayApp
    adapters = []

    class RecoveringMenu:
        def __init__(self, owner, path):
            adapters.append(self)

        def install(self, callback):
            callback(len(adapters) > 1)

        def remove(self, callback):
            callback()

    tray = MacTrayApp(adapter_factory=RecoveringMenu)
    assert not tray.setup()
    assert tray.setup()
    assert tray.close()


def test_offset_reminders_can_be_compared_and_delivered_with_local_dates(tmp_path):
    now = datetime.now(timezone.utc)
    native = Mock()
    native.send.return_value = True
    notifier = MacOSNotifier(storage_dir=tmp_path, start_scheduler=False, native_center=native)
    try:
        notifier._schedule_state = {
            'local': {'scheduled_at': (datetime.now() + timedelta(hours=2)).isoformat()},
            'offset': {'scheduled_at': (now - timedelta(seconds=1)).isoformat(),
                       'deadline': (now + timedelta(hours=1)).isoformat(), 'title': 'Quiz'},
        }
        key, payload, due = notifier._next_pending_locked()
        assert key == 'offset' and due <= datetime.now()
        notifier._deliver_pending(key, payload)
        native.send.assert_called_once()
        assert notifier.get_diagnostics()['pending_schedules'] == 1
    finally:
        notifier.close()


def test_autostart_does_not_claim_enabled_when_launchctl_cannot_read_gui_domain(tmp_path):
    import plistlib
    bundle = tmp_path / 'UTHelper.app'
    executable = bundle / 'Contents/MacOS/UTHelper'
    executable.parent.mkdir(parents=True)
    executable.touch()
    (bundle / 'Contents/Info.plist').write_bytes(plistlib.dumps({'CFBundleExecutable': 'UTHelper'}))
    runner = Mock(return_value=SimpleNamespace(stdout='', returncode=0))
    backend = MacAutostartBackend(bundle_path=bundle, agents_dir=tmp_path / 'agents', runner=runner, uid=501)
    assert asyncio.run(backend.set_enabled(True)).enabled
    runner.return_value = SimpleNamespace(stdout='', returncode=1)
    assert asyncio.run(backend.get_status()).state is AutostartState.ERROR


@pytest.fixture
def notification_delegate(monkeypatch):
    class NSObject:
        def __init_subclass__(cls, **kwargs):
            pass

    workspace = Mock()
    monkeypatch.setitem(sys.modules, 'objc', SimpleNamespace(protocolNamed=lambda name: name))
    monkeypatch.setitem(sys.modules, 'Foundation', SimpleNamespace(
        NSObject=NSObject, NSURL=SimpleNamespace(URLWithString_=lambda url: url)))
    monkeypatch.setitem(sys.modules, 'AppKit', SimpleNamespace(
        NSWorkspace=SimpleNamespace(sharedWorkspace=lambda: workspace)))
    monkeypatch.setitem(sys.modules, 'UserNotifications', SimpleNamespace())
    queued = []
    monkeypatch.setattr(macos_native, '_on_main', queued.append)
    macos_native._notification_delegate_class.cache_clear()
    yield macos_native._notification_delegate_class()(), queued, workspace
    macos_native._notification_delegate_class.cache_clear()


def respond(delegate, user_info, completed):
    content = SimpleNamespace(userInfo=lambda: user_info)
    request = SimpleNamespace(content=lambda: content)
    notification = SimpleNamespace(request=lambda: request)
    response = SimpleNamespace(notification=lambda: notification)
    delegate.userNotificationCenter_didReceiveNotificationResponse_withCompletionHandler_(None, response, completed)


def test_notification_click_dispatches_ui_work_before_returning_to_system(notification_delegate):
    delegate, queued, workspace = notification_delegate
    completed = Mock()
    url = 'https://courses.ut.edu.vn/mod/quiz/view.php?id=42'
    respond(delegate, {'url': url}, completed)
    completed.assert_called_once_with()
    workspace.openURL_.assert_not_called()
    assert len(queued) == 1
    queued.pop()()
    workspace.openURL_.assert_called_once_with(url)


@pytest.mark.parametrize('user_info', [None, {}, {'url': 'https://untrusted.example/test'}])
def test_invalid_notification_payload_always_completes_without_opening_browser(notification_delegate, user_info):
    delegate, queued, workspace = notification_delegate
    completed = Mock()
    respond(delegate, user_info, completed)
    completed.assert_called_once_with()
    assert not queued
    workspace.openURL_.assert_not_called()


def test_partial_menu_installation_removes_status_item(notification_delegate, monkeypatch):
    status_bar = Mock()
    status_bar.statusItemWithLength_.return_value.setMenu_.side_effect = RuntimeError('menu unavailable')
    kit = sys.modules['AppKit']
    kit.NSStatusBar = SimpleNamespace(systemStatusBar=lambda: status_bar)
    kit.NSVariableStatusItemLength = -1
    kit.NSMenu, kit.NSMenuItem, kit.NSImage = Mock(), Mock(), Mock()
    monkeypatch.setattr(macos_native, '_menu_target_class', Mock(return_value=Mock()))
    monkeypatch.setattr(macos_native, '_on_main', lambda callback: callback())
    menu = macos_native.MacMenuBar(Mock(), 'icon.png')
    completed = Mock()
    menu.install(completed)
    completed.assert_called_once_with(False)
    status_bar.removeStatusItem_.assert_called_once_with(status_bar.statusItemWithLength_.return_value)
    assert menu.item is None and menu.target is None


@pytest.mark.parametrize(
    ('platform_name', 'environ', 'expected'),
    [
        ('darwin', {'UTHELPER_MACOS_NATIVE_CHECK': '1'}, False),
        ('darwin', {'UTHELPER_MACOS_NATIVE_CHECK': '1', 'GITHUB_ACTIONS': 'false'}, False),
        ('darwin', {'GITHUB_ACTIONS': 'true'}, False),
        ('win32', {'UTHELPER_MACOS_NATIVE_CHECK': '1', 'GITHUB_ACTIONS': 'true'}, False),
        ('darwin', {'UTHELPER_MACOS_NATIVE_CHECK': '1', 'GITHUB_ACTIONS': 'true'}, True),
    ],
)
def test_macos_ci_native_check_requires_github_actions_and_flag(platform_name, environ, expected):
    import src.main as application

    assert application._is_macos_ci_native_check(
        platform_name=platform_name,
        environ=environ,
    ) is expected


def test_verify_native_dependencies_refuses_keychain_access_outside_github_actions(monkeypatch):
    monkeypatch.delenv('GITHUB_ACTIONS', raising=False)
    keyring = pytest.importorskip('keyring')
    write = Mock(side_effect=AssertionError('Keychain must not be touched outside CI'))
    monkeypatch.setattr(keyring, 'set_password', write)
    from platform_utils.macos_runtime_check import verify_native_dependencies

    with pytest.raises(RuntimeError, match='CI'):
        verify_native_dependencies()
    write.assert_not_called()


def test_macos_ci_smoke_suppresses_sentry_and_posthog_bootstrap(monkeypatch):
    import src.main as application
    import flet as ft

    monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    monkeypatch.setenv('UTHELPER_MACOS_NATIVE_CHECK', '1')
    monkeypatch.setattr(sys, 'platform', 'darwin')
    monkeypatch.setattr(sys, '_IOS_', False, raising=False)
    monkeypatch.setattr(application, '_TEST_MODE', False)
    monkeypatch.setattr(application, '_is_source_checkout', lambda _path: False)
    monkeypatch.setattr(application, '_exit_main_process', lambda code: None)

    sentry_factory = Mock(side_effect=AssertionError('Sentry must be suppressed during macOS CI smoke'))
    posthog_factory = Mock(side_effect=AssertionError('PostHog must be suppressed during macOS CI smoke'))
    monkeypatch.setattr(application, 'create_default_runtime', sentry_factory)
    monkeypatch.setattr(application, 'create_default_analytics_runtime', posthog_factory)
    monkeypatch.setattr(
        'platform_utils.macos_instance.bootstrap_macos_instance',
        lambda *_args, **_kwargs: SimpleNamespace(exit_code=None, broker=None, force_visible=True),
    )
    monkeypatch.setattr(ft, 'run', lambda *args, **kwargs: None)

    application.main()

    sentry_factory.assert_not_called()
    posthog_factory.assert_not_called()
