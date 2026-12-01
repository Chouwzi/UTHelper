"""Opt-in CI diagnostics executed inside the packaged Python runtime.

No real account is used. Keychain test entries are deleted on completion and
the PDF is synthetic and never saved to the user's filesystem.
"""
import logging
import asyncio
import io
import os
import inspect
import threading
import json
from pathlib import Path
from uuid import uuid4

from platform_utils.macos_ci import is_macos_ci_smoke

logger = logging.getLogger(__name__)


def _require_ci_account():
    if not is_macos_ci_smoke():
        raise RuntimeError('Native diagnostics require an opted-in macOS CI run')
    from config import settings
    if settings.UTH_USERNAME:
        raise RuntimeError('GUI diagnostics require a fresh, disposable CI account')
    return settings


def _walk(control, seen=None):
    seen = set() if seen is None else seen
    if control is None or id(control) in seen:
        return
    seen.add(id(control))
    yield control
    for name in ('content', 'title', 'controls', 'actions', 'leading', 'trailing'):
        value = getattr(control, name, None)
        for child in value if isinstance(value, (list, tuple)) else [value]:
            if child is not None and not isinstance(child, (str, int, float, bool)):
                yield from _walk(child, seen)


async def _wait_until(predicate, timeout=30):
    async def poll():
        while True:
            result = predicate()
            if inspect.isawaitable(result):
                result = await result
            if result:
                return result
            await asyncio.sleep(0.1)
    return await asyncio.wait_for(poll(), timeout=timeout)


def _native_window_visible():
    from platform_utils.macos_native import _on_main
    done = threading.Event()
    result = []

    def inspect_windows():
        from AppKit import NSApplication
        result.append(any(window.title() == 'UTHelper' and window.isVisible()
                          for window in NSApplication.sharedApplication().windows()))
        done.set()

    _on_main(inspect_windows)
    if not done.wait(3):
        raise TimeoutError('Cocoa window inspection timed out')
    return bool(result and result[0])


async def verify_desktop_ui(controller):
    """Drive real controls on a disposable runner, using the offline demo."""
    settings = _require_ci_account()
    if any(getattr(controller, name, None) is not None for name in (
        '_diagnostic_recorder', '_unhandled_error_reporter', '_analytics_runtime',
    )):
        raise RuntimeError('CI diagnostics must not have telemetry runtimes')
    import flet as ft
    import pypdf
    import config
    from core.demo_sandbox import DEMO_USERNAME, is_demo_account, is_demo_credentials
    from gui.core.theme import C, THEME_PRESETS
    from platform_utils.autostart import create_autostart_service

    page = controller.page

    async def capture(name):
        page.update()
        await asyncio.sleep(0.3)
        directory = Path(os.environ['UTHELPER_MACOS_EVIDENCE_DIR'])
        request = directory / 'screen-request.json'
        temporary = request.with_suffix('.tmp')
        temporary.write_text(json.dumps({'screen': name}), encoding='utf-8')
        temporary.replace(request)

        def acknowledged():
            path = directory / 'screen-ack.json'
            try:
                return json.loads(path.read_text(encoding='utf-8')) == {'screen': name}
            except (FileNotFoundError, json.JSONDecodeError):
                return False

        # Capture from the runner/Terminal context, not from the app's TCC
        # identity. UTHelper itself must never request Screen Recording access.
        await _wait_until(acknowledged, timeout=30)

    def login_dialog():
        for dialog in reversed(page._dialogs.controls):
            fields = [item for item in _walk(dialog) if isinstance(item, ft.TextField)]
            if dialog.open and any(field.password for field in fields):
                return dialog
        return None

    original_theme = settings.THEME
    original_minimize = settings.MINIMIZE_TO_TRAY
    demo_started = False
    phase = 'login'
    try:
        dialog = await _wait_until(login_dialog)
        controls = list(_walk(dialog))
        fields = [item for item in controls if isinstance(item, ft.TextField)]
        username = next(item for item in fields if not item.password)
        password = next(item for item in fields if item.password)
        button = next(item for item in controls if isinstance(item, ft.Container)
                      and callable(item.on_click)
                      and any(isinstance(text, ft.Text) and text.value == 'Đăng nhập' for text in _walk(item)))
        await button.on_click(None)
        if username.border_color != C.CRITICAL or settings.UTH_USERNAME:
            raise RuntimeError('Login validation did not reject empty credentials')
        username.value = DEMO_USERNAME
        password.value = 'UTH-' + 'Review-2026!'
        page.update()
        demo_started = True
        await button.on_click(None)
        await _wait_until(lambda: is_demo_account(settings.UTH_USERNAME)
                          and controller._settings_identity[0] == DEMO_USERNAME
                          and not controller._is_loading and bool(controller.all_data), timeout=60)
        persisted = await asyncio.to_thread(config.load_settings)
        if not is_demo_credentials(persisted.UTH_USERNAME, persisted.UTH_PASSWORD):
            raise RuntimeError('Demo login did not persist through the native secret backend')
        logger.info('macOS UI check: demo login and refresh passed')
        phase = 'capture home'
        page.window.width = 960
        page.window.height = 660
        page.window.left = 32
        page.window.top = 48
        page.update()
        await asyncio.sleep(0.3)
        await capture('home')

        for destination, attribute in [('courses', 'courses_view'), ('calendar', 'calendar_view'),
                                       ('grades', 'grade_overview_view'), ('settings', 'settings_view')]:
            phase = destination
            await controller._navigate_destination(destination)
            if not getattr(controller, attribute).visible:
                raise RuntimeError(f'Desktop destination did not open: {destination}')
            page.update()
            await asyncio.sleep(0.2)
            await capture(destination)
        if not controller.grade_overview_view._semesters:
            raise RuntimeError('Academic grades did not load for the demo account')
        logger.info('macOS UI check: courses, calendar, grades and settings passed')

        old_bg = C.BG
        phase = 'themes'
        alternative = next(key for key in THEME_PRESETS if THEME_PRESETS[key]['bg'] != old_bg)
        controller.settings_view._on_theme_select(alternative)
        if C.BG == old_bg:
            raise RuntimeError('Theme preview did not update the application')
        await capture('dark-theme')
        controller.settings_view._on_theme_select(original_theme)
        if C.BG != old_bg:
            raise RuntimeError('Theme preview could not restore the original theme')

        autostart = create_autostart_service()
        phase = 'autostart'
        if (await autostart.set_enabled(False)).enabled:
            raise RuntimeError('Mac autostart could not be disabled')
        if not (await autostart.set_enabled(True)).enabled:
            raise RuntimeError('Mac autostart could not be restored')
        logger.info('macOS UI check: themes and autostart toggle passed')

        await controller._navigate_destination('courses')
        phase = 'PDF viewer'
        writer = pypdf.PdfWriter()
        writer.add_blank_page(width=96, height=96)
        payload = io.BytesIO()
        writer.write(payload)
        controller._courses_coordinator._open_entry_reader('CI synthetic.pdf', payload.getvalue(), 'pdf')
        page.update()
        reader = controller.courses_view._overlays[-1]
        logger.info('macOS PDF check: backend=%s', getattr(reader._embedded_host, 'backend', 'unavailable'))
        await _wait_until(lambda: reader._viewer_ready_received or reader._webview_failed)
        if not reader._viewer_ready_received:
            raise RuntimeError('Native PDF viewer did not finish its ready handshake')
        await capture('pdf-viewer')
        reader._toggle_reader_mode()
        if not reader._dark_reader:
            raise RuntimeError('PDF reader did not change its reading theme')
        await capture('pdf-dark')
        reader._toggle_reader_mode()
        controller.courses_view.pop_overlay()
        phase = 'native quiz'
        from flet_uth_quiz import UthQuizPlayer

        ready = asyncio.Event()
        errors = []

        def quiz_ready(event):
            ready.set()

        def quiz_error(event):
            errors.append(True)

        # require_session prevents any navigation to the school server until
        # bootstrap_session is called. Only create/clean the real WKWebView.
        player = UthQuizPlayer(
            url='https://courses.ut.edu.vn/mod/quiz/view.php?id=1',
            session_key='0' * 64, require_session=True,
            on_ready=quiz_ready, on_error=quiz_error,
        )
        controller.courses_view.push_overlay(ft.Container(
            content=player, expand=True, left=0, right=0, top=0, bottom=0,
        ))
        page.update()
        await _wait_until(lambda: ready.is_set() or errors)
        if errors:
            raise RuntimeError('Native quiz WebView could not initialize')
        await capture('quiz-ready')
        controller.courses_view.pop_overlay()
        page.update()
        if not await controller.quiz_player_view.clear_persisted_sessions():
            raise RuntimeError('Native quiz session cleanup failed')
        logger.info('macOS UI check: native quiz readiness and cleanup passed')
        await controller._navigate_destination('home')
        logger.info('macOS UI check: native PDF viewer passed')

        settings.MINIMIZE_TO_TRAY = True
        phase = 'window hide and restore'
        if not controller._is_tray_available():
            raise RuntimeError('Menu-bar owner was lost before window close')
        await controller._handle_window_close_request()

        async def hidden():
            return not await asyncio.to_thread(_native_window_visible)

        await _wait_until(hidden, timeout=10)
        await capture('background')

        async def visible():
            return await asyncio.to_thread(_native_window_visible)

        # The host reopens the installed .app through LaunchServices after the
        # background capture. This is distinct from menu-bar or broker restore.
        phase = 'Finder/Dock reopen'
        await _wait_until(visible, timeout=10)
        await capture('dock-restored')
        logger.info('macOS UI check: Finder/Dock reopen passed')
        await controller._handle_window_close_request()
        await _wait_until(hidden, timeout=10)
        phase = 'menu-bar restore'
        controller.tray.show_app()
        await _wait_until(visible, timeout=10)
        await capture('restored')
        settings.MINIMIZE_TO_TRAY = original_minimize
        logger.info('macOS UI check: close-to-menu and window restoration passed')
    except Exception as exc:
        logger.error('macOS UI diagnostic failed at %s (%s)', phase, type(exc).__name__)
        raise
    finally:
        settings.MINIMIZE_TO_TRAY = original_minimize
        if demo_started and is_demo_account(settings.UTH_USERNAME):
            await controller._handle_logout_async()
    persisted = await asyncio.to_thread(config.load_settings)
    if persisted.UTH_USERNAME or persisted.UTH_PASSWORD or controller.all_data:
        raise RuntimeError('Logout did not clear account data and native credentials')
    from gui.components.activity_card import ActivityCard
    if (any(isinstance(control, ActivityCard) for control in _walk(controller.cards_column))
            or controller._reusable_cards or controller._sync_status.state != 'idle'):
        raise RuntimeError('Logout left old activity cards on the dashboard')
    backends = [backend for backend in controller.notifier.notifiers
                if getattr(backend, 'channel_name', '') == 'macos']
    if len(backends) != 1 or not backends[0].get_diagnostics()['scheduler_running']:
        raise RuntimeError('Native scheduler was lost during the account lifecycle')
    if backends[0].get_diagnostics()['pending_schedules']:
        raise RuntimeError('Logout left account-owned reminder schedules behind')
    await _wait_until(login_dialog)
    await capture('logged-out')
    logger.info('macOS demo desktop workflow checks passed')


def verify_native_dependencies():
    _require_ci_account()
    import keyring
    import pypdfium2 as pdf
    from lxml import etree

    document = pdf.PdfDocument.new()
    page = bitmap = image = None
    try:
        page = document.new_page(32, 32)
        bitmap = page.render(scale=1)
        image = bitmap.to_pil()
        if image.size != (32, 32):
            raise RuntimeError('Native PDF rendering returned the wrong bitmap')
    finally:
        for value in (image, bitmap, page, document):
            if value is not None:
                value.close()
    if etree.fromstring(b'<document/>').tag != 'document':
        raise RuntimeError('Native HTML/XML parser failed')
    account = uuid4().hex
    service = 'UTHelper.CI.NativeCheck'
    stored = False
    try:
        keyring.set_password(service, account, 'synthetic-check-value')
        stored = True
        if keyring.get_password(service, account) != 'synthetic-check-value':
            raise RuntimeError('Native Keychain read-back failed')
    finally:
        if stored:
            keyring.delete_password(service, account)
    logger.info('macOS packaged PDF, HTML parser and Keychain checks passed')
