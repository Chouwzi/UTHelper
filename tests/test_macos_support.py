from __future__ import annotations

import subprocess
import sys
from unittest.mock import patch

import pytest

from core.distribution import DistributionChannel, resolve_distribution_channel
from notifiers.macos import MacOSNotifier, _NOTIFICATION_SCRIPT


def test_macos_packages_pdf_renderer_and_native_quiz():
    from pathlib import Path
    import tomllib

    metadata = tomllib.loads((Path(__file__).resolve().parents[1] / 'pyproject.toml').read_text(encoding='utf-8'))
    dependencies = metadata['tool']['flet']['macos']['dependencies']
    assert any(item.startswith('pypdfium2>=') for item in dependencies)
    assert any(item.startswith('keyring>=') for item in dependencies)
    assert any(item.startswith('flet-uth-quiz==') for item in dependencies)


def test_macos_quiz_uses_native_player_and_web_still_falls_back(monkeypatch):
    from types import SimpleNamespace
    import platform_utils
    from gui.components.quiz_player_view import _native_runtime_supported

    for name in ('IS_WINDOWS', 'IS_ANDROID', 'IS_IOS'):
        monkeypatch.setattr(platform_utils, name, False)
    monkeypatch.setattr(platform_utils, 'IS_MACOS', True)
    monkeypatch.setattr('platform_utils.quiz_client_bootstrap._source_quiz_client_ready', None)
    assert _native_runtime_supported(SimpleNamespace(web=False))
    assert not _native_runtime_supported(SimpleNamespace(web=True))


def test_macos_logs_share_settings_location_after_app_relocation(tmp_path):
    import src.main as application

    expected = tmp_path / 'Library/Application Support/UTHelper'
    assert application._resolve_appdata_dir(
        platform_name='darwin', home_dir=tmp_path,
        environ={'FLET_APP_STORAGE_DATA': '/temporary/build/path'},
    ) == expected


def test_macos_distribution_disables_windows_updater(tmp_path):
    profile = resolve_distribution_channel(config_path=tmp_path / 'missing', is_windows=False,
                                           is_android=False, is_ios=False, is_macos=True)
    assert profile.channel is DistributionChannel.MACOS
    assert not profile.supports_github_self_update


def test_notification_values_are_arguments_not_applescript():
    with patch('notifiers.macos.subprocess.run') as run:
        run.return_value.returncode = 0
        assert MacOSNotifier().notify([{'title': '" & do shell script "bad', 'body': 'hello'}])
        args = run.call_args.args[0]
        assert args == ['/usr/bin/osascript', '-e', _NOTIFICATION_SCRIPT, '--',
                        '" & do shell script "bad', 'hello']


def test_notification_title_cannot_be_an_osascript_option():
    with patch('notifiers.macos.subprocess.run') as run:
        run.return_value.returncode = 0
        assert MacOSNotifier().notify([{'title': '-e', 'body': 'plain text'}])
        assert run.call_args.args[0][-3:] == ['--', '-e', 'plain text']


@pytest.mark.skipif(sys.platform != 'darwin', reason='Requires native AppleScript')
def test_native_osascript_preserves_leading_dash_argument():
    result = subprocess.run(
        ['/usr/bin/osascript', '-e', 'on run argv\nreturn item 1 of argv\nend run', '--', '-e'],
        capture_output=True, text=True, check=True, timeout=10,
    )
    assert result.stdout.strip() == '-e'


def test_notification_failure_and_timeout():
    with patch('notifiers.macos.subprocess.run') as run:
        run.return_value.returncode = 1
        assert not MacOSNotifier().notify([{'title': 'test'}])
        run.side_effect = subprocess.TimeoutExpired('osascript', 10)
        assert not MacOSNotifier().notify([{'title': 'test'}])
