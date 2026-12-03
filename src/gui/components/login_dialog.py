import flet as ft
import asyncio
import inspect
import config
from config import settings, save_settings
from core.demo_sandbox import is_demo_account, normalize_demo_username
from gui.components.terms_dialog import show_terms_dialog
from gui.core.theme import C


def format_login_error_message(
    error_reason: str,
    maintenance_notice=None,
) -> str:
    """Map MoodleClient login error codes to clear, non-misleading Vietnamese messages."""
    reason = str(error_reason or "").strip().lower()
    if reason == "maintenance":
        window = str(getattr(maintenance_notice, "window_text", "") or "").strip()
        if window:
            return f"Hệ thống UTH đang bảo trì ({window}). Vui lòng thử lại sau."
        return "Hệ thống UTH đang bảo trì. Vui lòng thử lại sau."
    if reason == "quiz_session_active":
        return "Đang có bài kiểm tra (Quiz) đang mở. Hãy đóng bài kiểm tra trước khi đăng nhập lại."
    if reason == "network_error":
        return "Không thể kết nối server. Kiểm tra mạng."
    if reason == "missing_credentials":
        return "Vui lòng nhập đầy đủ MSSV và mật khẩu."
    if reason in {"server_error", "session_cookie_missing", "session_invalidated"}:
        return "Máy chủ UTH tạm thời gặp sự cố xác thực. Vui lòng thử lại sau."
    if reason == "untrusted_site":
        return "Địa chỉ máy chủ Moodle không hợp lệ."
    return "Sai mã số sinh viên hoặc mật khẩu."


async def show_login_dialog(
    page: ft.Page,
    orchestrator,
    on_success_callback,
    *,
    allow_cancel: bool = False,
    on_before_auth=None,
):
    """
    Component hiển thị hộp thoại đăng nhập ban đầu nếu chưa có thông tin username/password.
    Tách biệt khỏi AppController để đảm bảo SRP.
    """
    # --- Error banner (hidden by default) ---
    _error_icon = ft.Icon(ft.Icons.ERROR_OUTLINE_ROUNDED, size=14, color=C.CRITICAL)
    _error_msg = ft.Text("", size=12, color=C.CRITICAL, expand=True)
    error_banner = ft.Container(
        content=ft.Row(controls=[_error_icon, _error_msg], spacing=8,
                       vertical_alignment=ft.CrossAxisAlignment.CENTER),
        bgcolor=ft.Colors.with_opacity(0.08, C.CRITICAL),
        padding=ft.Padding.symmetric(horizontal=12, vertical=8),
        border_radius=8,
        border=ft.Border.all(1, ft.Colors.with_opacity(0.25, C.CRITICAL)),
        visible=False,
    )

    def _show_error(msg: str):
        _error_msg.value = msg
        error_banner.visible = True
        page.update()

    def _hide_error():
        error_banner.visible = False

    # --- Input fields with prefix icons ---
    username_field = ft.TextField(
        label="Mã số sinh viên (MSSV)",
        prefix_icon=ft.Icons.BADGE_OUTLINED,
        border_radius=10, border_color=C.BORDER, focused_border_color=C.ACCENT,
        bgcolor=C.SURFACE, text_size=14, height=52, autofocus=True,
        color=C.TEXT_PRIMARY,
        label_style=ft.TextStyle(size=13, color=C.TEXT_SECONDARY),
        cursor_color=C.ACCENT,
    )
    password_field = ft.TextField(
        label="Mật khẩu",
        prefix_icon=ft.Icons.LOCK_OUTLINE_ROUNDED,
        password=True, can_reveal_password=True,
        border_radius=10, border_color=C.BORDER, focused_border_color=C.ACCENT,
        bgcolor=C.SURFACE, text_size=14, height=52,
        color=C.TEXT_PRIMARY,
        label_style=ft.TextStyle(size=13, color=C.TEXT_SECONDARY),
        cursor_color=C.ACCENT,
    )

    # --- Login button ---
    btn_login = ft.Container(
        content=ft.Row(
            controls=[
                ft.Icon(ft.Icons.LOGIN_ROUNDED, size=18, color=C.ON_ACCENT),
                ft.Text("Đăng nhập", size=14, color=C.ON_ACCENT,
                        weight=ft.FontWeight.W_600),
            ],
            spacing=8, alignment=ft.MainAxisAlignment.CENTER,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        bgcolor=C.ACCENT,
        padding=ft.Padding.symmetric(vertical=13),
        border_radius=10,
        ink=True,
        alignment=ft.Alignment(0, 0),
    )

    loading_bar = ft.ProgressBar(color=C.ACCENT, bgcolor=C.SURFACE, visible=False)
    cancel_button = ft.TextButton("Hủy") if allow_cancel else None

    def on_cancel(_event):
        try:
            page.pop_dialog()
        except (AttributeError, TypeError):
            dlg.open = False
        page.update()

    if cancel_button is not None:
        cancel_button.on_click = on_cancel

    async def on_login_click(e):
        # --- Validation with field highlighting ---
        has_error = False
        if not username_field.value or not username_field.value.strip():
            username_field.border_color = C.CRITICAL
            has_error = True
        else:
            username_field.border_color = C.BORDER

        if not password_field.value or not password_field.value.strip():
            password_field.border_color = C.CRITICAL
            has_error = True
        else:
            password_field.border_color = C.BORDER

        if has_error:
            _show_error("Vui lòng nhập đầy đủ thông tin đăng nhập")
            return

        # --- Loading state ---
        _hide_error()
        btn_login.content = ft.Row(
            controls=[
                ft.ProgressRing(width=16, height=16, stroke_width=2, color=C.ON_ACCENT),
                ft.Text("Đang đăng nhập...", size=14, color=C.ON_ACCENT,
                        weight=ft.FontWeight.W_500),
            ],
            spacing=8, alignment=ft.MainAxisAlignment.CENTER,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        btn_login.disabled = True
        username_field.disabled = True
        password_field.disabled = True
        if cancel_button is not None:
            cancel_button.disabled = True
        loading_bar.visible = True
        page.update()

        raw_username = username_field.value.strip()
        canonical_username = (
            normalize_demo_username(raw_username)
            if is_demo_account(raw_username)
            else raw_username
        )

        # Red-Team #13: Snapshot previous owners BEFORE on_before_auth() clears
        # in-memory client sessions, then invalidate active WebViews and wipe
        # prior account's session, Keep-Alive pool & persisted secrets BEFORE
        # authenticating the new account so credentials/cookies never cross-contaminate.
        prev_user = str(getattr(settings, "UTH_USERNAME", "") or "").strip()
        client_owner = str(
            getattr(getattr(orchestrator, "client", None), "_session_owner", "") or ""
        ).strip()
        thnn_owner = str(
            getattr(getattr(orchestrator, "thnn_client", None), "_session_owner", "")
            or ""
        ).strip()
        switching_account = bool(
            (prev_user and prev_user.casefold() != canonical_username.casefold())
            or (client_owner and client_owner.casefold() != canonical_username.casefold())
            or (thnn_owner and thnn_owner.casefold() != canonical_username.casefold())
        )

        if callable(on_before_auth):
            try:
                pre_res = on_before_auth()
                if inspect.isawaitable(pre_res):
                    await pre_res
            except Exception:
                pass

        if switching_account:
            for client_attr in ("client", "thnn_client"):
                client_obj = getattr(orchestrator, client_attr, None)
                if client_obj is None:
                    continue
                clear_sess = getattr(client_obj, "clear_session", None)
                if callable(clear_sess):
                    try:
                        clear_sess()
                    except Exception:
                        pass
                reset_pool = getattr(client_obj, "_reset_keep_alive_pool", None)
                if callable(reset_pool):
                    try:
                        reset_pool()
                    except Exception:
                        pass
                else:
                    ka = getattr(client_obj, "_keep_alive_handler", None)
                    ka_reset = getattr(ka, "reset_pool", None)
                    if callable(ka_reset):
                        try:
                            ka_reset()
                        except Exception:
                            pass
            clear_secrets_fn = getattr(config, "clear_persisted_secrets", None)
            if callable(clear_secrets_fn):
                try:
                    await asyncio.to_thread(clear_secrets_fn)
                except Exception:
                    pass

        success = await asyncio.to_thread(
            orchestrator.client.login, canonical_username,
            password_field.value, True
        )

        if success:
            username_field.value = canonical_username
            settings.UTH_USERNAME = canonical_username
            settings.UTH_PASSWORD = password_field.value
            orchestrator.is_logged_in = True
            await asyncio.to_thread(save_settings)

            # Success feedback
            btn_login.content = ft.Row(
                controls=[
                    ft.Icon(ft.Icons.CHECK_CIRCLE_ROUNDED, size=18, color=C.ON_SAFE),
                    ft.Text("Đăng nhập thành công!", size=14, color=C.ON_SAFE,
                            weight=ft.FontWeight.W_600),
                ],
                spacing=8, alignment=ft.MainAxisAlignment.CENTER,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
            btn_login.bgcolor = C.SAFE
            loading_bar.visible = False
            page.update()
            await asyncio.sleep(0.7)

            # Dismiss dialog - Flet 0.82+: page.pop_dialog()
            try:
                page.pop_dialog()
            except (AttributeError, TypeError):
                # Fallback for older Flet: dlg.open = False
                dlg.open = False
            page.update()
            page.run_task(on_success_callback)
        else:
            # --- Reset to input state ---
            btn_login.content = ft.Row(
                controls=[
                    ft.Icon(ft.Icons.LOGIN_ROUNDED, size=18, color=C.ON_ACCENT),
                    ft.Text("Đăng nhập", size=14, color=C.ON_ACCENT,
                            weight=ft.FontWeight.W_600),
                ],
                spacing=8, alignment=ft.MainAxisAlignment.CENTER,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
            btn_login.bgcolor = C.ACCENT
            btn_login.disabled = False
            username_field.disabled = False
            password_field.disabled = False
            if cancel_button is not None:
                cancel_button.disabled = False
            loading_bar.visible = False
            # UX: Specific error messages based on failure reason
            error_reason = getattr(orchestrator.client, '_last_login_error', '')
            maint_notice = getattr(orchestrator.client, 'last_maintenance_notice', None)
            error_msg = format_login_error_message(
                error_reason, maintenance_notice=maint_notice
            )
            _show_error(error_msg)

    # --- Auto-clear error on typing ---
    def _on_field_change(e):
        if error_banner.visible:
            _hide_error()
        # Reset border color on typing
        e.control.border_color = C.BORDER
        e.control.update()

    username_field.on_change = _on_field_change
    password_field.on_change = _on_field_change

    async def on_user_submit(e):
        await password_field.focus()

    username_field.on_submit = on_user_submit
    password_field.on_submit = on_login_click
    btn_login.on_click = on_login_click

    # --- Dialog layout ---
    dlg = ft.AlertDialog(
        modal=True,
        shape=ft.RoundedRectangleBorder(radius=16),
        bgcolor=C.BG,
        content=ft.Container(
            width=min(360, page.width - 32) if (page.width and page.width > 200) else 360,
            content=ft.Column([
                # Header - Icon + Title
                ft.Container(
                    content=ft.Icon(ft.Icons.SCHOOL_ROUNDED, size=44, color=C.ACCENT),
                    alignment=ft.Alignment(0, 0),
                    padding=ft.Padding.only(top=8, bottom=4),
                ),
                ft.Text("Đăng nhập UTH", size=20, weight=ft.FontWeight.BOLD,
                         color=C.TEXT_PRIMARY, text_align=ft.TextAlign.CENTER),
                ft.Text("Hệ thống quản lý hoạt động Elearning",
                         size=12, color=C.TEXT_SECONDARY,
                         text_align=ft.TextAlign.CENTER),

                ft.Container(height=12),

                # Error banner
                error_banner,

                # Form fields
                username_field,
                ft.Container(height=2),
                password_field,

                ft.Container(height=4),
                loading_bar,
                ft.Container(height=4),

                # Login button
                btn_login,

                ft.Container(height=8),

                # Security note & pre-login Terms / Privacy link
                ft.Container(
                    content=ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.SHIELD_OUTLINED, size=12, color=C.TEXT_SECONDARY),
                            ft.Text("Dữ liệu tài khoản được mã hóa và chỉ lưu trữ cục bộ.",
                                    size=11, color=C.TEXT_SECONDARY),
                        ],
                        spacing=6, alignment=ft.MainAxisAlignment.CENTER,
                    ),
                ),
                ft.Semantics(
                    content=ft.GestureDetector(
                        content=ft.Container(
                            content=ft.Row(
                                controls=[
                                    ft.Icon(
                                        ft.Icons.DESCRIPTION_OUTLINED,
                                        size=12,
                                        color=C.ACCENT,
                                    ),
                                    ft.Text(
                                        "Điều khoản & Quyền riêng tư",
                                        size=11,
                                        weight=ft.FontWeight.W_500,
                                        color=C.ACCENT,
                                        text_align=ft.TextAlign.CENTER,
                                    ),
                                ],
                                spacing=4,
                                tight=True,
                                alignment=ft.MainAxisAlignment.CENTER,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                            padding=ft.Padding.symmetric(horizontal=8, vertical=2),
                            alignment=ft.Alignment(0, 0),
                        ),
                        on_tap=lambda _event: show_terms_dialog(page),
                        mouse_cursor=ft.MouseCursor.CLICK,
                    ),
                    button=True,
                    label="Điều khoản & Quyền riêng tư",
                    on_tap_hint_text="Mở Điều khoản sử dụng và quyền riêng tư",
                ),
            ], tight=True, spacing=4, horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
            padding=ft.Padding.only(top=8, bottom=4),
        ),
        content_padding=24,
        actions=[cancel_button] if cancel_button is not None else [],
        actions_alignment=ft.MainAxisAlignment.END,
    )

    # Open dialog - Flet 0.82+: page.show_dialog()
    try:
        page.show_dialog(dlg)
    except (AttributeError, TypeError):
        # Fallback for older Flet
        try:
            page.overlay.append(dlg)
            dlg.open = True
        except (AttributeError, TypeError):
            page.dialog = dlg
            dlg.open = True
    page.update()
