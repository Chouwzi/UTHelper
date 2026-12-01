"""Packaged CI checks must never send telemetry or run on an ordinary Mac."""
import asyncio
import builtins
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import config
import src.main as application
from diagnostics.release_config import PublicDiagnosticsConfig
from platform_utils import macos_instance, macos_runtime_check


@pytest.fixture
def packaged_app(monkeypatch, tmp_path):
    for name in ('GITHUB_ACTIONS', 'UTHELPER_MACOS_NATIVE_CHECK', 'FLET_WEB',
                 'FLET_FORCE_WEB_SERVER', 'FLET_SERVER_PORT', '_IOS_'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delattr(sys, '_IOS_', raising=False)
    monkeypatch.setattr(sys, 'platform', 'darwin')
    monkeypatch.setattr(sys, 'argv', ['main.py'])
    monkeypatch.setattr(application, '_TEST_MODE', False)
    monkeypatch.setattr(application, '_APPDATA_DIR', tmp_path)
    monkeypatch.setattr(application, '_is_source_checkout', lambda _path: False)
    monkeypatch.setattr(application, '_is_embedded_windows_runner', lambda **_kwargs: False)
    monkeypatch.setattr(application, '_normalize_packaged_windows_cwd', Mock())
    monkeypatch.setattr(application, 'is_autostart_launch', lambda: False)
    monkeypatch.setattr(application, 'configure_logging', Mock())
    monkeypatch.setattr(application, 'configure_dependency_logging', Mock())
    monkeypatch.setattr(application, '_show_startup_screen', Mock())
    crash_screen = Mock()
    monkeypatch.setattr(application, '_show_crash_screen', crash_screen)
    result = SimpleNamespace(exit_code=None, broker=None, force_visible=True)
    monkeypatch.setattr(macos_instance, 'bootstrap_macos_instance', Mock(return_value=result))
    monkeypatch.setattr(application, 'bootstrap_windows_instance', Mock(return_value=result))
    monkeypatch.setattr(config, 'settings', SimpleNamespace(
        START_MINIMIZED=False, DEBUG_MODE=False, ANALYTICS_CONSENT='enabled',
    ))
    diagnostics, analytics = Mock(), Mock()
    monkeypatch.setattr(application, 'create_default_runtime', diagnostics)
    monkeypatch.setattr(application, 'create_default_analytics_runtime', analytics)
    public_settings = PublicDiagnosticsConfig(
        dsn='https://public@example.invalid/42', build_environment='release',
        package_format='macos_app', posthog_project_api_key='phc_' + 'a' * 32,
        posthog_host='https://us.i.posthog.com',
    )
    public_config = Mock(return_value=public_settings)
    monkeypatch.setattr(application, 'load_runtime_public_config', public_config)
    native, gui = Mock(), AsyncMock()
    monkeypatch.setattr(macos_runtime_check, 'verify_native_dependencies', native)
    monkeypatch.setattr(macos_runtime_check, 'verify_desktop_ui', gui)
    monkeypatch.setitem(sys.modules, 'gui.flet_compat', SimpleNamespace(patch_flet=lambda: None))
    composition = []

    def compose(page, **options):
        composition.append(options)
        return SimpleNamespace(page=page)

    monkeypatch.setitem(sys.modules, 'gui.compact_desktop', SimpleNamespace(main=compose))
    host_failure = []

    def run(**options):
        asyncio.run(options['main'](SimpleNamespace()))
        if host_failure:
            raise RuntimeError('synthetic host failure')

    monkeypatch.setitem(sys.modules, 'flet', SimpleNamespace(
        Page=object, run=run, AppView=SimpleNamespace(FLET_APP_HIDDEN='hidden', WEB_BROWSER='web'),
    ))
    return SimpleNamespace(
        diagnostics=diagnostics, analytics=analytics, config=public_config,
        native=native, gui=gui, crash_screen=crash_screen, composition=composition,
        host_failure=host_failure,
    )


@pytest.mark.parametrize('github', [None, 'false', 'TRUE', '1'])
def test_native_flag_on_an_ordinary_mac_cannot_run_checks_or_break_startup(packaged_app, monkeypatch, github):
    monkeypatch.setenv('UTHELPER_MACOS_NATIVE_CHECK', '1')
    if github is not None:
        monkeypatch.setenv('GITHUB_ACTIONS', github)
    assert application.main() == 0
    packaged_app.native.assert_not_called()
    packaged_app.gui.assert_not_called()
    packaged_app.crash_screen.assert_not_called()
    packaged_app.diagnostics.return_value.start.assert_called_once()
    packaged_app.analytics.return_value.start.assert_called_once()


@pytest.mark.parametrize('native_flag', [None, '0', 'true'])
def test_github_actions_alone_does_not_activate_native_checks(packaged_app, monkeypatch, native_flag):
    monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    if native_flag is not None:
        monkeypatch.setenv('UTHELPER_MACOS_NATIVE_CHECK', native_flag)
    assert application.main() == 0
    packaged_app.native.assert_not_called()
    packaged_app.gui.assert_not_called()
    packaged_app.diagnostics.assert_called_once()
    packaged_app.analytics.assert_called_once()


@pytest.mark.parametrize('environment', ['develop', 'release'])
@pytest.mark.parametrize('failure', [None, 'native', 'gui', 'host'])
def test_smoke_runs_never_create_telemetry_clients_even_for_release_errors(
    packaged_app, monkeypatch, environment, failure,
):
    monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    monkeypatch.setenv('UTHELPER_MACOS_NATIVE_CHECK', '1')
    packaged_app.config.return_value = PublicDiagnosticsConfig(
        dsn='https://public@example.invalid/42', build_environment=environment,
        package_format='macos_app', posthog_project_api_key='phc_' + 'a' * 32,
        posthog_host='https://us.i.posthog.com',
    )
    if failure == 'native':
        packaged_app.native.side_effect = RuntimeError('synthetic native failure')
    elif failure == 'gui':
        packaged_app.gui.side_effect = RuntimeError('synthetic GUI failure')
    elif failure == 'host':
        packaged_app.host_failure.append(True)
    assert application.main() == (1 if failure == 'host' else 0)
    packaged_app.native.assert_called_once()
    if failure != 'native':
        packaged_app.gui.assert_awaited_once()
    packaged_app.diagnostics.assert_not_called()
    packaged_app.analytics.assert_not_called()
    packaged_app.config.assert_not_called()
    assert packaged_app.composition == [{
        'activation_broker': None, 'force_visible': True, 'error_reporter': None,
    }]
    assert packaged_app.crash_screen.call_count == (failure is not None)


@pytest.mark.parametrize('platform_name,legacy_ios', [('win32', False), ('linux', False),
                                                   ('ios', False), ('darwin', True)])
def test_mac_smoke_flags_do_not_change_other_platform_runtimes(
    packaged_app, monkeypatch, platform_name, legacy_ios,
):
    monkeypatch.setattr(sys, 'platform', platform_name)
    if legacy_ios:
        monkeypatch.setattr(sys, '_IOS_', True, raising=False)
    monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    monkeypatch.setenv('UTHELPER_MACOS_NATIVE_CHECK', '1')
    assert application.main() == 0
    packaged_app.native.assert_not_called()
    packaged_app.gui.assert_not_called()
    packaged_app.diagnostics.assert_called_once()
    packaged_app.analytics.assert_called_once()


@pytest.mark.parametrize('check', ['native', 'gui'])
@pytest.mark.parametrize('github,native_flag', [(None, '1'), ('false', '1'), ('true', None), ('true', '0')])
def test_direct_diagnostic_calls_reject_non_ci_before_loading_native_dependencies(
    monkeypatch, check, github, native_flag,
):
    for name, value in [('GITHUB_ACTIONS', github), ('UTHELPER_MACOS_NATIVE_CHECK', native_flag)]:
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, 'platform', 'darwin')
    monkeypatch.delattr(sys, '_IOS_', raising=False)
    original_import = builtins.__import__

    def no_native_import(name, *args, **kwargs):
        assert name not in {'keyring', 'pypdfium2', 'lxml', 'pypdf', 'flet'}
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', no_native_import)
    with pytest.raises(RuntimeError, match='CI'):
        if check == 'native':
            macos_runtime_check.verify_native_dependencies()
        else:
            asyncio.run(macos_runtime_check.verify_desktop_ui(SimpleNamespace()))


@pytest.mark.parametrize('check', ['native', 'gui'])
def test_ci_checks_reject_existing_accounts_before_native_work(monkeypatch, check):
    monkeypatch.setattr(sys, 'platform', 'darwin')
    monkeypatch.delattr(sys, '_IOS_', raising=False)
    monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    monkeypatch.setenv('UTHELPER_MACOS_NATIVE_CHECK', '1')
    monkeypatch.setattr(config, 'settings', SimpleNamespace(UTH_USERNAME='existing-account'))
    with pytest.raises(RuntimeError, match='fresh, disposable CI account'):
        if check == 'native':
            macos_runtime_check.verify_native_dependencies()
        else:
            asyncio.run(macos_runtime_check.verify_desktop_ui(SimpleNamespace()))


@pytest.mark.parametrize('attribute', ['_diagnostic_recorder', '_unhandled_error_reporter', '_analytics_runtime'])
def test_real_ui_driver_rejects_telemetry_connections(monkeypatch, attribute):
    monkeypatch.setattr(macos_runtime_check, '_require_ci_account', lambda: SimpleNamespace())
    controller = SimpleNamespace(**{attribute: object()})
    with pytest.raises(RuntimeError, match='must not have telemetry runtimes'):
        asyncio.run(macos_runtime_check.verify_desktop_ui(controller))


def test_smoke_launcher_refuses_non_ci_before_mounting_or_starting_any_app(monkeypatch):
    from scripts import smoke_macos_app
    monkeypatch.setattr(sys, 'platform', 'darwin')
    monkeypatch.delenv('GITHUB_ACTIONS', raising=False)
    run, start = Mock(), Mock()
    monkeypatch.setattr(smoke_macos_app.subprocess, 'run', run)
    monkeypatch.setattr(smoke_macos_app.subprocess, 'Popen', start)
    with pytest.raises(SystemExit, match='GitHub Actions'):
        smoke_macos_app.main()
    run.assert_not_called()
    start.assert_not_called()
