from __future__ import annotations

import subprocess
from unittest.mock import patch

from core.distribution import DistributionChannel, resolve_distribution_channel
from notifiers.macos import MacOSNotifier, _NOTIFICATION_SCRIPT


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
        assert args == ['/usr/bin/osascript', '-e', _NOTIFICATION_SCRIPT,
                        '" & do shell script "bad', 'hello']


def test_notification_failure_and_timeout():
    with patch('notifiers.macos.subprocess.run') as run:
        run.return_value.returncode = 1
        assert not MacOSNotifier().notify([{'title': 'test'}])
        run.side_effect = subprocess.TimeoutExpired('osascript', 10)
        assert not MacOSNotifier().notify([{'title': 'test'}])
