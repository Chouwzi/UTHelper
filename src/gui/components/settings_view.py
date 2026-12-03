import os
import sys

# Patch path for direct execution / Flet preview compatibility
_project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

import flet as ft
import asyncio
import inspect
import logging
from dataclasses import replace
from urllib.parse import urlsplit
from core.demo_sandbox import is_demo_account, normalize_demo_username
from core.distribution import DistributionProfile, resolve_distribution_channel
from gui.core.flet_diff_guard import set_switcher_content
from gui.core.theme import (
    C,
    THEME_ORDER,
    THEME_PRESETS,
    apply_theme,
    refresh_semantic_control_colors,
    semantic_palette,
)
from config import settings
from config import save_settings
from core.version import APP_VERSION
import platform_utils as _pu  # live runtime capability and UI-profile detection
from gui.components.color_picker import open_color_picker

# Import settings section helpers
from gui.components.settings.account_section import (
    build_account_section,
    init_account_controls,
    refresh_demo_account_banner,
)
from gui.components.settings.display_section import init_display_controls, build_display_section
from gui.components.settings.system_section import init_system_controls, build_system_section
from gui.components.settings.privacy_section import init_privacy_controls, build_privacy_section
from gui.components.settings.urgency_section import init_urgency_controls, build_urgency_section
from gui.components.settings.theme_section import init_theme_controls, build_theme_section
from gui.components.settings.notification_section import init_notification_controls, build_notification_section
from gui.components.settings.integration_section import init_integration_controls
from gui.components.settings.debug_section import init_debug_controls, build_debug_section
from gui.components.settings.credits_section import (
    build_credits_section,
    refresh_credits_section_colors,
)
from gui.controllers.autostart_settings import (
    AutostartSettingsCoordinator,
    AutostartUiState,
)
from gui.view_models.settings_form import ClassScheduleLeadHoursError, SettingsFormSnapshot

class SettingsView(ft.Container):
    def __init__(self, page: ft.Page, orchestrator, on_close, on_saved=None, on_test_tray=None, on_test_mobile=None, on_test_tele=None, on_test_discord=None, on_test_mail=None, on_theme_preview=None, autostart_coordinator=None, on_check_update=None, on_update_action=None, on_cancel_update=None, distribution_profile: DistributionProfile | None = None, on_open_store_url=None, on_logout=None, on_account_login=None, controller=None, on_analytics_consent_changed=None, on_reset_analytics=None):
        super().__init__()
        self._init_variables(page, orchestrator, on_close, on_saved, on_test_tray, on_test_mobile, on_test_tele, on_test_discord, on_test_mail, on_theme_preview, autostart_coordinator, on_check_update, on_update_action, on_cancel_update, distribution_profile, on_open_store_url, on_logout, on_account_login, controller=controller, on_analytics_consent_changed=on_analytics_consent_changed, on_reset_analytics=on_reset_analytics)
        self._init_controls()
        self._init_layout()
        self._rendered_palette = semantic_palette()

    def _get_distribution_profile(self) -> DistributionProfile:
        profile = getattr(self, "_distribution_profile", None)
        if profile is not None:
            return profile
        return resolve_distribution_channel()

    def _init_variables(self, page, orchestrator, on_close, on_saved, on_test_tray, on_test_mobile, on_test_tele, on_test_discord, on_test_mail, on_theme_preview, autostart_coordinator, on_check_update, on_update_action, on_cancel_update, distribution_profile=None, on_open_store_url=None, on_logout=None, on_account_login=None, controller=None, on_analytics_consent_changed=None, on_reset_analytics=None):
        self._page    = page
        self._orchestrator = orchestrator
        self._controller = controller
        self._on_close_cb = on_close
        self._on_saved = on_saved
        self.on_save = on_saved
        self.on_logout = on_logout
        self.on_account_login = on_account_login
        self._on_analytics_consent_changed = on_analytics_consent_changed
        self.on_analytics_consent_changed = on_analytics_consent_changed
        self._on_reset_analytics = on_reset_analytics
        self.on_reset_analytics = on_reset_analytics
        self._on_test_tray = on_test_tray
        self._on_test_mobile = on_test_mobile
        self._on_test_tele = on_test_tele
        self._on_test_discord = on_test_discord
        self._on_test_mail = on_test_mail
        self._on_theme_preview = on_theme_preview
        self._on_check_update = on_check_update
        self._on_update_action = on_update_action
        self._on_cancel_update = on_cancel_update
        self._distribution_profile = (
            distribution_profile
            if distribution_profile is not None
            else resolve_distribution_channel()
        )
        self._on_open_store_url = on_open_store_url
        self.visible  = False
        self.expand   = True
        self.bgcolor  = C.BG
        self._selected_theme = getattr(settings, 'THEME', 'steel_light')
        self._original_theme = self._selected_theme  # For revert on discard
        self._themed_texts = []  # Track ft.Text instances for live theme refresh (early init)
        self._hint_containers = []
        self._tiles = []
        self._tile_bodies = {}
        self._section_containers = []
        self._autostart_coordinator = autostart_coordinator
        self._loading = False
        self._load_generation = 0
        self._baseline_snapshot = None
        self._current_screen = "hub"
        self._active_category_id = None
        self._category_cards = {}
        self._category_icons = {}
        self._category_titles = {}
        self._category_subtitles = {}
        if self._autostart_coordinator is None and not _pu.IS_MOBILE:
            from platform_utils.autostart import create_autostart_service

            self._autostart_coordinator = AutostartSettingsCoordinator(
                create_autostart_service()
            )

    def _init_controls(self):
        self._save_status = ft.Text("", size=12, color=C.SAFE, text_align=ft.TextAlign.CENTER)
        self._unsaved_dot = ft.Container(
            width=8, height=8, border_radius=4,
            bgcolor=C.CRITICAL, visible=False,
        )
        profile = self._get_distribution_profile()
        version_label = (
            f"UTHelper v{APP_VERSION}"
            if profile.supports_github_self_update
            else f"UTHelper v{APP_VERSION} · {profile.store_display_name}"
        )
        self._hub_title = ft.Text("Cài đặt", size=16, weight=ft.FontWeight.W_700, color=C.TEXT_PRIMARY, text_align=ft.TextAlign.CENTER, expand=True)
        self._hub_version = ft.Text(version_label, size=11, color=C.TEXT_SECONDARY, text_align=ft.TextAlign.CENTER)
        self._title_text = self._hub_title
        self._version_text = self._hub_version

        self._back_icon = ft.Icon(ft.Icons.ARROW_BACK_ROUNDED, size=18, color=C.TEXT_SECONDARY)
        self._back_text = ft.Text("Quay lại", size=13, color=C.TEXT_SECONDARY)
        self._back_btn = ft.TextButton(
            content=ft.Row(controls=[
                self._back_icon,
                self._back_text,
                self._unsaved_dot,
            ], spacing=4, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            on_click=self._handle_back,
            style=ft.ButtonStyle(
                color=C.TEXT_SECONDARY,
                overlay_color=ft.Colors.with_opacity(0.1, C.TEXT_SECONDARY),
                padding=ft.Padding.symmetric(horizontal=8, vertical=10),
            )
        )

        self._detail_back_btn = ft.IconButton(
            icon=ft.Icons.ARROW_BACK_ROUNDED,
            icon_size=20,
            icon_color=C.TEXT_SECONDARY,
            on_click=lambda _: self._navigate_to_hub(),
            tooltip="Quay lại",
        )
        self._detail_title = ft.Text("", size=16, weight=ft.FontWeight.W_700, color=C.TEXT_PRIMARY, text_align=ft.TextAlign.CENTER)
        self._detail_subtitle = ft.Text("", size=11, color=C.TEXT_SECONDARY, text_align=ft.TextAlign.CENTER)

        self._save_icon = ft.Icon(
            ft.Icons.SAVE_ROUNDED, size=16, color=C.ON_ACCENT
        )
        self._save_text = ft.Text(
            "Lưu thay đổi",
            size=13,
            color=C.ON_ACCENT,
            weight=ft.FontWeight.BOLD,
        )
        self._save_btn = ft.Container(
            content=ft.Row(
                controls=[
                    self._save_icon,
                    self._save_text,
                ],
                spacing=6, alignment=ft.MainAxisAlignment.CENTER,
            ),
            bgcolor=C.ACCENT,
            padding=ft.Padding.symmetric(vertical=12),
            border_radius=10,
            on_click=self._save,
            ink=True,
            alignment=ft.Alignment(0, 0),
        )
        self._saving = False

        # Call extracted control initializers
        init_account_controls(self)
        init_display_controls(self)
        init_system_controls(self)
        self._update_status_text = ft.Text(
            "",
            size=11,
            color=C.TEXT_SECONDARY,
            visible=False,
        )
        self._update_progress = ft.ProgressBar(
            value=0,
            width=260,
            height=3,
            color=C.UPDATE,
            bgcolor=C.BORDER,
            visible=False,
        )
        self._update_action_btn = ft.Button(
            "",
            visible=False,
            bgcolor=C.SURFACE,
            color=C.TEXT_PRIMARY,
            style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=8)),
            on_click=self._handle_update_action,
        )
        self._update_cancel_btn = ft.TextButton(
            "Hủy tải",
            visible=False,
            style=ft.ButtonStyle(color=C.TEXT_SECONDARY),
            on_click=self._handle_cancel_update,
        )
        self._update_action_row = ft.Row(
            [self._update_action_btn, self._update_cancel_btn],
            spacing=8,
            visible=False,
        )
        self._update_status_group = ft.Column(
            [self._update_status_text, self._update_progress, self._update_action_row],
            spacing=4,
            tight=True,
            visible=False,
        )
        init_privacy_controls(self)
        init_urgency_controls(self)
        init_theme_controls(self)
        init_notification_controls(self)
        init_integration_controls(self)
        init_debug_controls(self)

    def _init_debug_panel(self):
        _notif_section_label = ft.Text("Kiểm thử kênh thông báo", size=12, weight=ft.FontWeight.W_600, color=C.TEXT_SECONDARY)
        _tray_btn = ft.Button("Windows Tray", icon=ft.Icons.DESKTOP_WINDOWS_ROUNDED, on_click=lambda e: self._do_test_tray(), bgcolor=C.SURFACE, color=C.TEXT_PRIMARY)
        _mobile_btn = ft.Button("Mobile", icon=ft.Icons.PHONE_ANDROID_ROUNDED, on_click=lambda e: self._do_test_mobile(), bgcolor=C.SURFACE, color=C.ACCENT)
        _notif_buttons = ft.Row([
            *([_tray_btn] if not _pu.IS_MOBILE else [_mobile_btn]),
            ft.Button("Telegram", icon=ft.Icons.TELEGRAM_ROUNDED, on_click=lambda e: self._do_test_tele(), bgcolor=C.SURFACE, color=C.TEXT_PRIMARY),
            ft.Button("Discord", icon=ft.Icons.DISCORD_ROUNDED, on_click=lambda e: self._do_test_discord(), bgcolor=C.SURFACE, color=C.TEXT_PRIMARY),
            ft.Button("Gmail", icon=ft.Icons.EMAIL_ROUNDED, on_click=lambda e: self._do_test_mail(), bgcolor=C.SURFACE, color=C.TEXT_PRIMARY),
            ft.Button("Gửi tất cả", icon=ft.Icons.CAMPAIGN_ROUNDED, on_click=lambda e: self._do_test_broadcast(), bgcolor=C.SURFACE, color=C.CRITICAL),
        ], wrap=True, spacing=6)

        _sys_section_label = ft.Text("Chẩn đoán hệ thống", size=12, weight=ft.FontWeight.W_600, color=C.TEXT_SECONDARY)
        self._debug_info_text = ft.Text("", size=11, color=C.TEXT_SECONDARY, selectable=True)
        _sys_buttons = ft.Row([
            ft.Button("Thông tin thiết bị", icon=ft.Icons.INFO_OUTLINE_ROUNDED, on_click=lambda e: self._do_show_device_info(), bgcolor=C.SURFACE, color=C.TEXT_PRIMARY),
            ft.Button("Kết nối Moodle", icon=ft.Icons.CLOUD_SYNC_ROUNDED, on_click=lambda e: self._do_test_moodle_connection(), bgcolor=C.SURFACE, color=C.ACCENT),
            ft.Button("Ping Moodle", icon=ft.Icons.SPEED_ROUNDED, on_click=lambda e: self._do_test_latency(), bgcolor=C.SURFACE, color=C.ACCENT),
            ft.Button("Notifiers", icon=ft.Icons.LIST_ALT_ROUNDED, on_click=lambda e: self._do_show_notifiers(), bgcolor=C.SURFACE, color=C.TEXT_PRIMARY),
            ft.Button("DND Status", icon=ft.Icons.DO_NOT_DISTURB_ROUNDED, on_click=lambda e: self._do_check_dnd(), bgcolor=C.SURFACE, color=C.TEXT_PRIMARY),
        ], wrap=True, spacing=6)

        _cache_section_label = ft.Text("Bộ nhớ đệm & dữ liệu", size=12, weight=ft.FontWeight.W_600, color=C.TEXT_SECONDARY)
        self._debug_cache_stats = ft.Text("", size=10, color=C.TEXT_SECONDARY, selectable=True)
        _cache_buttons = ft.Row([
            ft.Button("Thống kê cache", icon=ft.Icons.ANALYTICS_ROUNDED, on_click=lambda e: self._do_show_cache_stats(), bgcolor=C.SURFACE, color=C.TEXT_PRIMARY),
            ft.Button("Xóa cache thông báo", icon=ft.Icons.NOTIFICATIONS_OFF_ROUNDED, on_click=lambda e: self._do_clear_notif_cache(), bgcolor=C.SURFACE, color=C.WARNING),
            ft.Button("Xóa lịch sử", icon=ft.Icons.DELETE_SWEEP_ROUNDED, on_click=lambda e: self._do_clear_notif_history(), bgcolor=C.SURFACE, color=C.WARNING),
            ft.Button("Xóa cache offline", icon=ft.Icons.CACHED_ROUNDED, on_click=lambda e: self._do_clear_data_cache(), bgcolor=C.SURFACE, color=C.WARNING),
        ], wrap=True, spacing=6)

        _history_section_label = ft.Text("Lịch sử thông báo đã gửi", size=12, weight=ft.FontWeight.W_600, color=C.TEXT_SECONDARY)
        self._debug_history_text = ft.Text("", size=10, color=C.TEXT_SECONDARY, selectable=True, max_lines=15)
        _history_buttons = ft.Row([
            ft.Button("Xem gần đây", icon=ft.Icons.HISTORY_ROUNDED, on_click=lambda e: self._do_show_notif_history(), bgcolor=C.SURFACE, color=C.TEXT_PRIMARY),
        ], wrap=True, spacing=6)

        _bg_section_label = ft.Text("Lịch thông báo activity (Android)", size=12, weight=ft.FontWeight.W_600, color=C.TEXT_SECONDARY)
        self._debug_scheduler_status = ft.Text("", size=11, color=C.TEXT_SECONDARY, selectable=True)
        _bg_buttons = ft.Row([
            ft.Button("Trạng thái", icon=ft.Icons.QUERY_STATS_ROUNDED, on_click=lambda e: self._do_show_scheduler_status(), bgcolor=C.SURFACE, color=C.TEXT_PRIMARY),
        ], wrap=True, spacing=6)

        _mobile_section_label = ft.Text("Kiểm thử Mobile", size=12, weight=ft.FontWeight.W_600, color=C.TEXT_SECONDARY)
        self._debug_mobile_text = ft.Text("", size=11, color=C.TEXT_SECONDARY, selectable=True)
        _mobile_test_buttons = ft.Row([
            ft.Button("Quyền thông báo", icon=ft.Icons.NOTIFICATIONS_ACTIVE_ROUNDED, on_click=lambda e: self._do_check_notif_permission(), bgcolor=C.SURFACE, color=C.ACCENT),
            ft.Button("Notif Critical", icon=ft.Icons.ERROR_ROUNDED, on_click=lambda e: self._do_mock_mobile_notif("critical"), bgcolor=C.SURFACE, color=C.CRITICAL),
            ft.Button("Notif Warning", icon=ft.Icons.WARNING_ROUNDED, on_click=lambda e: self._do_mock_mobile_notif("warning"), bgcolor=C.SURFACE, color=C.WARNING),
            ft.Button("Notif Safe", icon=ft.Icons.CHECK_CIRCLE_ROUNDED, on_click=lambda e: self._do_mock_mobile_notif("safe"), bgcolor=C.SURFACE, color=C.SAFE),
        ], wrap=True, spacing=6)
        _mobile_test_buttons2 = ft.Row([
            ft.Button("Backend Info", icon=ft.Icons.INFO_ROUNDED, on_click=lambda e: self._do_show_mobile_backend(), bgcolor=C.SURFACE, color=C.TEXT_PRIMARY),
            ft.Button("Rung thiết bị", icon=ft.Icons.VIBRATION_ROUNDED, on_click=lambda e: self._do_test_vibration(), bgcolor=C.SURFACE, color=C.ACCENT),
            ft.Button("Pin & tối ưu", icon=ft.Icons.BATTERY_SAVER_ROUNDED, on_click=lambda e: self._do_check_battery_opt(), bgcolor=C.SURFACE, color=C.WARNING),
            ft.Button("Multi Notif (x3)", icon=ft.Icons.DYNAMIC_FEED_ROUNDED, on_click=lambda e: self._do_mock_multi_notif(), bgcolor=C.SURFACE, color=C.ACCENT),
        ], wrap=True, spacing=6)

        _update_section_label = ft.Text("Kiểm tra cập nhật", size=12, weight=ft.FontWeight.W_600, color=C.TEXT_SECONDARY)
        self._debug_update_text = ft.Text("", size=11, color=C.TEXT_SECONDARY, selectable=True)
        _update_buttons = ft.Row([
            ft.Button("Force check update", icon=ft.Icons.SYSTEM_UPDATE_ROUNDED, on_click=lambda e: self._do_force_check_update(), bgcolor=C.SURFACE, color=C.ACCENT),
        ], wrap=True, spacing=6)

        _action_section_label = ft.Text("Hành động nhanh", size=12, weight=ft.FontWeight.W_600, color=C.TEXT_SECONDARY)
        _action_buttons = ft.Row([
            ft.Button("Force Refresh", icon=ft.Icons.REFRESH_ROUNDED, on_click=lambda e: self._do_force_refresh(), bgcolor=C.SURFACE, color=C.ACCENT),
            ft.Button("Reset Settings", icon=ft.Icons.RESTART_ALT_ROUNDED, on_click=lambda e: self._do_reset_settings(), bgcolor=C.SURFACE, color=C.CRITICAL),
        ], wrap=True, spacing=6)

        _debug_sections = [
            ft.Text("Công cụ gỡ lỗi nâng cao", color=C.CRITICAL, weight=ft.FontWeight.BOLD, size=14),
            ft.Divider(height=1, color=C.BORDER),
            _notif_section_label,
            self._mock_type_drp,
            _notif_buttons,
            ft.Divider(height=1, color=C.BORDER),
            _sys_section_label,
            _sys_buttons,
            self._debug_info_text,
            ft.Divider(height=1, color=C.BORDER),
            _cache_section_label,
            _cache_buttons,
            self._debug_cache_stats,
            ft.Divider(height=1, color=C.BORDER),
            _history_section_label,
            _history_buttons,
            self._debug_history_text,
        ]

        if _pu.IS_MOBILE:
            _debug_sections.extend([
                ft.Divider(height=1, color=C.BORDER),
                _bg_section_label,
                _bg_buttons,
                self._debug_scheduler_status,
                ft.Divider(height=1, color=C.BORDER),
                _mobile_section_label,
                _mobile_test_buttons,
                _mobile_test_buttons2,
                self._debug_mobile_text,
            ])

        if self._get_distribution_profile().supports_github_self_update:
            _debug_sections.extend([
                ft.Divider(height=1, color=C.BORDER),
                _update_section_label,
                _update_buttons,
                self._debug_update_text,
            ])
        _debug_sections.extend([
            ft.Divider(height=1, color=C.BORDER),
            _action_section_label,
            _action_buttons,
        ])

        self._test_panel = ft.Container(
            content=ft.Column(_debug_sections, spacing=8, scroll=ft.ScrollMode.AUTO),
            visible=settings.DEBUG_MODE,
            padding=12, border=ft.Border.all(1, C.CRITICAL), border_radius=10, margin=ft.Margin.only(top=10)
        )

    def _init_layout(self):
        profile = self._get_distribution_profile()
        is_win32 = sys.platform == "win32"
        system_subtitle = (
            "Khởi động · Cập nhật"
            if is_win32 and profile.supports_github_self_update
            else "Đồng bộ · Cập nhật"
        )
        if profile.supports_github_self_update:
            system_desc = (
                "Khởi động cùng Windows và cập nhật"
                if is_win32
                else "Cấu hình hệ thống, đồng bộ nền và cập nhật"
            )
        else:
            system_desc = "Cấu hình hệ thống và đồng bộ dữ liệu"
        self._category_defs = [
            ("account", ft.Icons.PERSON_ROUNDED, "Tài khoản", "Đăng nhập UTH", "Thông tin tài khoản và kết nối e-learning"),
            ("display", ft.Icons.VISIBILITY_ROUNDED, "Hiển thị", "Bộ lọc · Cửa sổ", "Tùy chỉnh hiển thị bài tập trên màn hình"),
            ("notification", ft.Icons.NOTIFICATIONS_ROUNDED, "Thông báo", "Nhắc nhở · Kênh gửi", "Cấu hình chế độ, mốc nhắc và kênh gửi"),
            ("urgency", ft.Icons.ACCESS_TIME_ROUNDED, "Cảnh báo", "Mốc thời gian · Mức độ", "Ngưỡng thời gian phân loại khẩn cấp"),
            ("theme", ft.Icons.PALETTE_ROUNDED, "Giao diện", "Chủ đề · Màu sắc", "Giao diện màu sắc và chủ đề ứng dụng"),
            ("system", ft.Icons.SETTINGS_ROUNDED, "Hệ thống", system_subtitle, system_desc),
            ("privacy", ft.Icons.SHIELD_ROUNDED, "Riêng tư", "Dữ liệu · Quyền riêng tư", "Chẩn đoán, phân tích ẩn danh và chính sách dữ liệu"),
            ("debug", ft.Icons.BUILD_ROUNDED, "Nâng cao", "Hiệu năng · Gỡ lỗi", "Hiệu năng tải và công cụ gỡ lỗi"),
        ]

        cards = []
        for cat_id, icon, title, subtitle, _ in self._category_defs:
            icon_ctrl = ft.Icon(icon, size=22, color=C.ACCENT)
            icon_bg = ft.Container(
                content=icon_ctrl,
                width=42,
                height=42,
                bgcolor=ft.Colors.with_opacity(0.10, C.ACCENT),
                border_radius=12,
                alignment=ft.Alignment(0, 0),
            )
            t_ctrl = ft.Text(title, size=13.5, weight=ft.FontWeight.W_600, color=C.TEXT_PRIMARY, text_align=ft.TextAlign.CENTER)

            self._category_icons[cat_id] = (icon_ctrl, icon_bg)
            self._category_titles[cat_id] = t_ctrl

            card = ft.Container(
                content=ft.Column(
                    controls=[
                        icon_bg,
                        t_ctrl,
                    ],
                    spacing=10,
                    alignment=ft.MainAxisAlignment.CENTER,
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                bgcolor=C.SURFACE,
                border=ft.Border.all(1, C.BORDER),
                border_radius=14,
                padding=ft.Padding.symmetric(vertical=14, horizontal=10),
                height=96,
                expand=True,
                ink=True,
                on_click=lambda _, cid=cat_id: self._navigate_to_detail(cid),
            )
            self._category_cards[cat_id] = card
            cards.append(card)

        grid_rows = []
        for i in range(0, len(cards), 2):
            grid_rows.append(ft.Row(controls=cards[i:i+2], spacing=10))

        hub_header = ft.Row(
            controls=[
                ft.IconButton(
                    icon=ft.Icons.ARROW_BACK_ROUNDED,
                    icon_size=20,
                    icon_color=C.TEXT_SECONDARY,
                    on_click=self._handle_back,
                    tooltip="Quay lại",
                ),
                self._hub_title,
                ft.Container(
                    content=self._unsaved_dot,
                    width=40,
                    alignment=ft.Alignment(0, 0),
                ),
            ],
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self._hub_grid_col = ft.Column(
            controls=grid_rows,
            spacing=10,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
        )

        self._credits_entry_icon = ft.Icon(
            ft.Icons.INFO_OUTLINE_ROUNDED,
            size=14,
            color=C.TEXT_SECONDARY,
        )
        self._credits_entry_sep = ft.Text(
            "·",
            size=11,
            color=C.TEXT_SECONDARY,
        )
        self._credits_entry_label = ft.Text(
            "Giới thiệu",
            size=11,
            weight=ft.FontWeight.W_500,
            color=C.ACCENT,
        )
        self._credits_entry_chevron = ft.Icon(
            ft.Icons.CHEVRON_RIGHT_ROUNDED,
            size=15,
            color=C.TEXT_SECONDARY,
        )
        self._credits_entry_pill = ft.Container(
            content=ft.Semantics(
                content=ft.Row(
                    controls=[
                        ft.Row(
                            controls=[self._credits_entry_icon, self._hub_version],
                            spacing=6,
                            tight=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        self._credits_entry_sep,
                        ft.Row(
                            controls=[
                                self._credits_entry_label,
                                self._credits_entry_chevron,
                            ],
                            spacing=2,
                            tight=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    ],
                    spacing=6,
                    run_spacing=2,
                    wrap=True,
                    tight=True,
                    alignment=ft.MainAxisAlignment.CENTER,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                button=True,
                label="Giới thiệu và tác giả UTHelper",
                on_tap_hint_text="Mở trang thông tin tác giả và đóng góp",
            ),
            bgcolor=C.SURFACE,
            border=ft.Border.all(1, ft.Colors.with_opacity(0.55, C.BORDER)),
            border_radius=10,
            padding=ft.Padding.symmetric(horizontal=12, vertical=7),
            ink=True,
            on_click=lambda _: self._navigate_to_detail("credits"),
        )

        version_footer = ft.Container(
            content=self._credits_entry_pill,
            alignment=ft.Alignment(0, 0),
            padding=ft.Padding.only(top=8, bottom=4),
        )

        self._hub_container = ft.Column(
            controls=[
                ft.Container(content=hub_header, padding=ft.Padding.only(top=6, bottom=2, left=2, right=2)),
                ft.Divider(height=12, color=C.BORDER),
                ft.Container(content=self._hub_grid_col, expand=True, padding=ft.Padding.symmetric(horizontal=4)),
                version_footer,
            ],
            spacing=4,
            expand=True,
        )

        detail_header = ft.Row(
            controls=[
                self._detail_back_btn,
                ft.Column(
                    controls=[
                        self._detail_title,
                        self._detail_subtitle,
                    ],
                    spacing=1,
                    expand=True,
                    alignment=ft.MainAxisAlignment.CENTER,
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Container(width=40),
            ],
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self._detail_content_holder = ft.Column(
            controls=[],
            spacing=10,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
        )

        self._sticky_footer = ft.Container(
            content=ft.Column(
                controls=[
                    self._save_btn,
                    self._save_status,
                ],
                spacing=4,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            bgcolor=C.BG,
            padding=ft.Padding.symmetric(horizontal=12, vertical=8),
            border=ft.Border.only(
                top=ft.BorderSide(
                    1.0, ft.Colors.with_opacity(0.19, C.TEXT_SECONDARY)
                )
            ),
        )

        self._detail_container = ft.Column(
            controls=[
                ft.Container(content=detail_header, padding=ft.Padding.only(top=6, bottom=2, left=2, right=2)),
                ft.Divider(height=12, color=C.BORDER),
                ft.Container(content=self._detail_content_holder, expand=True, padding=ft.Padding.symmetric(horizontal=8)),
                self._sticky_footer,
            ],
            spacing=6,
            expand=True,
        )

        self._view_switcher = ft.AnimatedSwitcher(
            content=self._hub_container,
            transition=ft.AnimatedSwitcherTransition.FADE,
            duration=150,
            reverse_duration=150,
            expand=True,
        )

        self.content = ft.Container(
            content=self._view_switcher,
            padding=ft.Padding.symmetric(horizontal=12, vertical=8),
            expand=True,
        )

    def _navigate_to_detail(self, cat_id: str):
        self._active_category_id = cat_id
        self._current_screen = cat_id

        # Update title and subtitle
        if cat_id == "credits":
            self._detail_title.value = "Giới thiệu"
            self._detail_subtitle.value = (
                f"UTHelper v{APP_VERSION} - Thông tin dự án"
            )
        else:
            for cid, _, title, _, desc in self._category_defs:
                if cid == cat_id:
                    self._detail_title.value = title
                    self._detail_subtitle.value = desc
                    break

        # Build section controls
        if cat_id == "account":
            detail_ctrl = build_account_section(self)
            self._sticky_footer.visible = False
        elif cat_id == "credits":
            detail_ctrl = build_credits_section(self)
            self._sticky_footer.visible = False
        else:
            self._sticky_footer.visible = True
            if cat_id == "display":
                detail_ctrl = build_display_section(self)
            elif cat_id == "notification":
                detail_ctrl = build_notification_section(self)
            elif cat_id == "urgency":
                detail_ctrl = build_urgency_section(self)
            elif cat_id == "theme":
                detail_ctrl = build_theme_section(self)
            elif cat_id == "system":
                detail_ctrl = build_system_section(self)
            elif cat_id == "privacy":
                detail_ctrl = build_privacy_section(self)
            elif cat_id == "debug":
                detail_ctrl = build_debug_section(self)
            else:
                detail_ctrl = ft.Container()

        self._detail_content_holder.controls = [detail_ctrl]
        set_switcher_content(self._view_switcher, self._detail_container)
        self._save_status.value = ""
        self._update_save_button_state()
        self.update()

    def _handle_open_store_url(self, _event=None) -> bool:
        profile = self._get_distribution_profile()
        url = profile.store_url
        if not url:
            return False
        fallback = getattr(profile, "store_fallback_url", None)
        callback = getattr(self, "_on_open_store_url", None)
        if callable(callback):
            return bool(callback(url, fallback))
        return self._launch_external_store_url(url, fallback)

    def _launch_external_store_url(
        self,
        url: str,
        fallback_url: str | None = None,
    ) -> bool:
        allowed_schemes = {"market", "ms-windows-store", "https"}
        if urlsplit(url).scheme.lower() not in allowed_schemes:
            return False
        safe_fallback = (
            fallback_url
            if fallback_url and urlsplit(fallback_url).scheme.lower() == "https"
            else None
        )
        page = getattr(self, "_page", None)
        run_task = getattr(page, "run_task", None)
        if not callable(run_task):
            return False

        async def _open() -> None:
            async def _launch_single(target: str) -> None:
                try:
                    await ft.UrlLauncher().launch_url(
                        target,
                        mode=ft.LaunchMode.EXTERNAL_APPLICATION,
                    )
                    return
                except RuntimeError as exc:
                    if "must be added to the page first" not in str(exc):
                        raise
                    launch_fn = getattr(page, "launch_url", None)
                    if (
                        not callable(launch_fn)
                        or getattr(launch_fn, "__func__", None) is ft.Page.launch_url
                    ):
                        raise
                    await launch_fn(target)

            try:
                await _launch_single(url)
            except Exception:
                if safe_fallback:
                    try:
                        await _launch_single(safe_fallback)
                    except Exception:
                        logging.getLogger(__name__).warning(
                            "Failed to launch store fallback URL",
                            exc_info=True,
                        )
                else:
                    logging.getLogger(__name__).warning(
                        "Failed to launch store URL",
                        exc_info=True,
                    )

        run_task(_open)
        return True

    def _handle_update_action(self, _event=None) -> None:
        if not self._get_distribution_profile().supports_github_self_update:
            return
        if self._on_update_action:
            self._on_update_action()

    def _handle_cancel_update(self, _event=None) -> None:
        if not self._get_distribution_profile().supports_github_self_update:
            return
        if self._on_cancel_update:
            self._on_cancel_update()

    def set_update_status(
        self,
        message: str,
        *,
        progress: float | None = None,
        show_progress: bool = False,
        action_label: str | None = None,
        can_cancel: bool = False,
        color=None,
    ) -> None:
        """Show update progress and actions while the settings page is open."""
        if not self._get_distribution_profile().supports_github_self_update:
            return
        self._update_status_text.value = message
        self._update_status_text.visible = bool(message)
        self._update_status_text.color = color or C.TEXT_SECONDARY
        self._update_progress.visible = bool(show_progress)
        self._update_progress.value = (
            min(1.0, max(0.0, progress)) if progress is not None else None
        )
        self._update_action_btn.content = action_label or ""
        self._update_action_btn.visible = bool(action_label)
        self._update_cancel_btn.visible = bool(can_cancel)
        self._update_action_row.visible = bool(action_label or can_cancel)
        self._update_status_group.visible = bool(
            message or show_progress or action_label or can_cancel
        )
        debug_text = getattr(self, "_debug_update_text", None)
        if debug_text is not None:
            debug_text.value = message
            debug_text.color = color or C.TEXT_SECONDARY
        try:
            self.update()
        except Exception:
            logging.getLogger(__name__).debug(
                "Update status UI refresh skipped", exc_info=True
            )

    def _navigate_to_hub(self):
        self._active_category_id = None
        self._current_screen = "hub"
        set_switcher_content(self._view_switcher, self._hub_container)
        self._save_status.value = ""
        if hasattr(self, '_unsaved_dot'):
            self._unsaved_dot.visible = self.has_changes()
        self.update()

    def _build_hint(self, text: str) -> ft.Container:
        txt = ft.Text(text, size=11, color=C.TEXT_SECONDARY)
        c = ft.Container(content=txt, padding=ft.Padding.only(left=4))
        self._hint_containers.append((c, txt))
        return c

    def _build_setting_group(self, title: str, subtitle: str, controls: list, default_open: bool = False, icon = None) -> ft.Container:
        leading_icon = ft.Icon(icon, size=20, color=C.ACCENT) if icon else None
        body = ft.Container(
            content=ft.Column(
                controls,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            padding=10,
        )

        def on_change(event):
            raw = getattr(event, "data", None)
            if isinstance(raw, str):
                expanded = raw.strip().lower() == "true"
            else:
                expanded = bool(getattr(event.control, "expanded", False))
            event.control.controls = [body] if expanded else []
            event.control.update()

        tile = ft.ExpansionTile(
            title=ft.Text(title, size=14, weight=ft.FontWeight.BOLD, color=C.TEXT_PRIMARY),
            subtitle=ft.Text(subtitle, size=12, color=C.TEXT_SECONDARY) if subtitle else None,
            leading=leading_icon,
            controls=[body] if default_open else [],
            collapsed_text_color=C.TEXT_PRIMARY,
            text_color=C.ACCENT,
            shape=ft.RoundedRectangleBorder(radius=10),
            collapsed_shape=ft.RoundedRectangleBorder(radius=10),
            expanded=default_open,
            maintain_state=False,
            on_change=on_change,
        )
        self._tiles.append(tile)
        self._tile_bodies[id(tile)] = body
        container = ft.Container(
            content=tile,
            bgcolor=C.SURFACE,
            border_radius=10,
            border=ft.Border.all(1, C.BORDER),
            padding=0,
            margin=ft.Margin.only(bottom=3),
            clip_behavior=ft.ClipBehavior.HARD_EDGE
        )
        self._section_containers.append(container)
        return container

    def _collapse_setting_groups(self) -> None:
        for tile in getattr(self, "_tiles", []):
            tile.expanded = False
            tile.controls = []

    def _build_color_field(self, label_text: str, default_color: str):
        tb = ft.TextField(
            value=default_color, width=90, text_size=12, height=36,
            border_color=C.BORDER, focused_border_color=C.ACCENT,
            color=C.TEXT_PRIMARY, bgcolor=C.BG, content_padding=6
        )
        box = ft.Container(
            width=24, height=24, bgcolor=default_color, border_radius=4,
            border=ft.Border.all(1, C.BORDER_STRONG), ink=True
        )
        
        def _on_box_click(e):
            open_color_picker(self._page, box, label_text, tb)
            
        box_click = ft.GestureDetector(
            content=box,
            on_tap=_on_box_click,
            mouse_cursor=ft.MouseCursor.CLICK
        )

        def _on_change(e):
            box.bgcolor = tb.value
            box.update()
            if hasattr(self, "_on_form_field_change"):
                self._on_form_field_change()
        tb.on_change = _on_change
        tb._swatch_box = box
        label_txt = ft.Text(label_text, size=13, color=C.TEXT_PRIMARY, expand=True)
        self._themed_texts.append(label_txt)
        return tb, ft.Row([label_txt, box_click, tb], spacing=10, tight=True)

    def _handle_profile_select(self, profile_key: str):
        def handler(e):
            _PROFILES = {
                "quiet": {"icon": ft.Icons.NOTIFICATIONS_OFF_OUTLINED, "label": "Yên tĩnh", "desc": "Chỉ deadline gấp", "milestones": [1440, 60], "dnd": True, "dnd_start": 22, "dnd_end": 8},
                "balanced": {"icon": ft.Icons.NOTIFICATIONS_OUTLINED, "label": "Cân bằng", "desc": "Mặc định", "milestones": [4320, 1440, 180, 60, 30, 5], "dnd": True, "dnd_start": 22, "dnd_end": 7},
                "exam_week": {"icon": ft.Icons.LOCAL_FIRE_DEPARTMENT_OUTLINED, "label": "Theo sát", "desc": "Không bỏ lỡ gì", "milestones": [4320, 1440, 360, 180, 60, 30, 5], "dnd": False, "dnd_start": 22, "dnd_end": 7},
            }
            self._current_profile = profile_key
            prof = _PROFILES[profile_key]
            # Auto-apply profile settings
            self._sw_dnd_enable.value = prof["dnd"]
            self._dnd_start_field.value = str(prof["dnd_start"])
            self._dnd_end_field.value = str(prof["dnd_end"])
            # Update milestone chips
            for h, chip in self._milestone_chips.items():
                chip.selected = h in prof["milestones"]
                chip.selected_color = C.ACCENT
                chip.bgcolor = C.SURFACE
                chip.check_color = C.ON_ACCENT
                lbl = getattr(chip, "label", None)
                if lbl and hasattr(lbl, "color"):
                    lbl.color = C.ON_ACCENT if getattr(chip, "selected", False) else C.TEXT_PRIMARY
            self._milestones_field.value = ", ".join(str(h) for h in sorted(prof["milestones"], reverse=True))
            active_count = sum(1 for h in prof["milestones"] if h in self._milestone_chips)
            self._milestone_summary.value = (
                f"Bạn sẽ nhận {active_count} lần nhắc cho mỗi deadline"
                if active_count else "Không có mốc nhắc nhở nào"
            )
            # Update card styles
            for k, card in self._profile_cards.items():
                is_sel = (k == profile_key)
                card.border = ft.Border.all(2, C.ACCENT) if is_sel else ft.Border.all(1, C.BORDER)
                card.bgcolor = (
                    ft.Colors.with_opacity(0.08, C.ACCENT)
                    if is_sel
                    else C.SURFACE
                )
            self._update_profile_summary()
            self._update_dnd_summary()
            if hasattr(self, "_on_form_field_change"):
                self._on_form_field_change()
            self.update()
        return handler


    def _handle_class_schedule_toggle(self, _event) -> None:
        self._on_form_field_change()

    def _handle_class_schedule_lead_toggle(self, hours: int):
        def handler(event):
            chip = self._class_schedule_lead_chips[hours]
            if getattr(event, "control", None) is not chip:
                chip.selected = bool(
                    getattr(getattr(event, "control", None), "selected", chip.selected)
                )
            chip.check_color = C.ON_ACCENT
            chip.selected_color = C.ACCENT
            chip.bgcolor = C.SURFACE
            label = getattr(chip, "label", None)
            if label is not None and hasattr(label, "color"):
                label.color = C.ON_ACCENT if chip.selected else C.TEXT_PRIMARY
            update_chip = getattr(chip, "update", None)
            if callable(update_chip):
                update_chip()
            active = sorted(
                value for value, item in self._class_schedule_lead_chips.items()
                if bool(getattr(item, "selected", False))
            )
            self._class_schedule_lead_field.value = ", ".join(str(value) for value in active)
            if hasattr(self, "_on_form_field_change"):
                self._on_form_field_change()
            self._class_schedule_lead_field.update()
        return handler

    def _handle_milestone_toggle(self, minutes: int):
        def handler(e):
            # Flet's Chip.on_select updates ``selected`` before this callback.
            # Flipping it again makes the chip appear impossible to toggle.
            chip = self._milestone_chips[minutes]
            if getattr(e, "control", None) is not chip:
                chip.selected = bool(getattr(getattr(e, "control", None), "selected", chip.selected))
            chip.check_color = C.ON_ACCENT
            chip.selected_color = C.ACCENT
            chip.bgcolor = C.SURFACE
            lbl = getattr(chip, "label", None)
            if lbl and hasattr(lbl, "color"):
                lbl.color = C.ON_ACCENT if getattr(chip, "selected", False) else C.TEXT_PRIMARY
            update_chip = getattr(chip, "update", None)
            if callable(update_chip):
                update_chip()
            # Sync to hidden field
            active = sorted([h for h, c in self._milestone_chips.items() if c.selected], reverse=True)
            self._milestones_field.value = ", ".join(str(h) for h in active)
            active_count = len(active)
            self._milestone_summary.value = (
                f"Bạn sẽ nhận {active_count} lần nhắc cho mỗi deadline"
                if active_count else "Không có mốc nhắc nhở nào"
            )
            if hasattr(self, "_on_form_field_change"):
                self._on_form_field_change()
            self.update()
        return handler

    def _update_drp_options(self):
        self._known_courses = set()
        if hasattr(self, '_orchestrator'):
            cache = (
                self._orchestrator.get_cached_details_snapshot()
                if hasattr(self._orchestrator, "get_cached_details_snapshot")
                else getattr(self._orchestrator, "_detail_cache", {})
            )
            for cached in cache.values():
                c = cached.get('course')
                if c:
                    from gui.core.utils import clean_course_name
                    c_name = clean_course_name(c)
                    if c_name: self._known_courses.add(c_name)

        current = [x.strip() for x in self._muted_courses_field.value.split(",") if x.strip()]
        if hasattr(self, "_muted_count_text"):
            self._muted_count_text.value = f"{len(current)} môn"

        if getattr(self, '_known_courses', None):
            def make_toggle(course):
                def _on_check(e):
                    curr = [x.strip() for x in self._muted_courses_field.value.split(",") if x.strip()]
                    if e.control.value and course not in curr:
                        curr.append(course)
                    elif not e.control.value and course in curr:
                        curr.remove(course)
                    self._muted_courses_field.value = ", ".join(curr)
                    if hasattr(self, "_muted_count_text"):
                        self._muted_count_text.value = f"{len(curr)} môn"
                    if hasattr(self, "_on_form_field_change"):
                        self._on_form_field_change()
                    self._muted_courses_field.update()
                    if hasattr(self, "_muted_count_text"):
                        try:
                            self._muted_count_text.update()
                        except Exception:
                            pass
                return ft.Checkbox(label=course, value=(course in current), on_change=_on_check, fill_color=C.ACCENT)
            
            self._muted_courses_list.controls = [make_toggle(c) for c in sorted(list(self._known_courses))]
            self._muted_courses_drp.visible = True
        else:
            self._muted_courses_drp.visible = False

    # Helper: themed label with tracked reference

    def _make_themed_label(self, text: str) -> "ft.Text":
        """Create a themed label text and track it for live refresh."""
        t = ft.Text(text, weight=ft.FontWeight.BOLD, color=C.TEXT_PRIMARY, size=13)
        self._themed_texts.append(t)
        return t

    # Notification Profile & DND Summary Helpers

    def _update_profile_summary(self):
        """Update the profile summary text based on current profile selection."""
        _labels = {"quiet": "Yên tĩnh", "balanced": "Cân bằng", "exam_week": "Tuần thi"}
        _descs = {
            "quiet": "Chỉ nhắc deadline gấp (1 ngày và 1 giờ trước)",
            "balanced": "Nhắc 3 ngày, 1 ngày, 3 giờ, 1 giờ, 30 phút và 5 phút trước deadline",
            "exam_week": "Nhắc 3 ngày, 1 ngày, 6 giờ, 3 giờ, 1 giờ, 30 phút và 5 phút trước deadline",
        }
        profile = getattr(self, '_current_profile', 'balanced')
        self._profile_summary.value = _descs.get(profile, "")

    def _update_dnd_summary(self):
        """Update DND summary text based on current toggle and time values."""
        try:
            enabled = bool(getattr(self._sw_dnd_enable, "value", False))
            if hasattr(self, "_dnd_time_row"):
                self._dnd_time_row.visible = enabled
            start = int(self._dnd_start_field.value or "22")
            end = int(self._dnd_end_field.value or "7")
            if not enabled:
                self._dnd_summary.value = "Thông báo hoạt động 24/7"
            else:
                # Calculate quiet hours
                if start > end:
                    hours = (24 - start) + end
                elif start < end:
                    hours = end - start
                else:
                    hours = 24
                self._dnd_summary.value = f"Yên tĩnh {hours} tiếng mỗi đêm (từ {start}:00 đến {end}:00)"
        except (ValueError, AttributeError):
            self._dnd_summary.value = ""

    # Theme Selector Builder

    def _build_theme_selector(self):
        """Build a scrollable row of theme preview cards."""
        cards = []
        for key in THEME_ORDER:
            preset = THEME_PRESETS[key]
            is_sel = (key == self._selected_theme)
            card = self._make_theme_card(key, preset, is_sel)
            cards.append(card)

        return ft.Container(
            content=ft.Row(
                controls=cards,
                spacing=10,
                scroll=ft.ScrollMode.AUTO,
            ),
            padding=ft.Padding.only(top=4, bottom=4),
        )

    def _make_theme_card(self, key: str, preset: dict, selected: bool):
        """Create a single theme preview card."""
        border_col = (
            preset["accent"]
            if selected
            else ft.Colors.with_opacity(0.50, preset["border"])
        )
        border_w = 2.5 if selected else 1

        # Color strip: 5 small color dots showing the palette
        dots = ft.Row(
            controls=[
                ft.Container(width=10, height=10, border_radius=5, bgcolor=preset["bg"]),
                ft.Container(width=10, height=10, border_radius=5, bgcolor=preset["surface"]),
                ft.Container(width=10, height=10, border_radius=5, bgcolor=preset["accent"]),
                ft.Container(width=10, height=10, border_radius=5, bgcolor=preset["critical"]),
                ft.Container(width=10, height=10, border_radius=5, bgcolor=preset["safe"]),
            ],
            spacing=4,
            alignment=ft.MainAxisAlignment.CENTER,
        )

        # Selected indicator
        check_icon = ft.Icon(
            ft.Icons.CHECK_CIRCLE_ROUNDED,
            size=16,
            color=preset["accent"],
            visible=selected,
        )

        label = ft.Text(
            preset["label"],
            size=11,
            weight=ft.FontWeight.BOLD if selected else ft.FontWeight.NORMAL,
            color=preset["text_primary"],
            text_align=ft.TextAlign.CENTER,
        )
        sublabel = ft.Text(
            preset["description"],
            size=9,
            color=preset["text_secondary"],
            text_align=ft.TextAlign.CENTER,
        )

        card_content = ft.Column(
            controls=[
                ft.Row([check_icon], alignment=ft.MainAxisAlignment.END),
                # Gradient preview strip
                ft.Container(
                    width=90, height=28,
                    border_radius=6,
                    gradient=ft.LinearGradient(
                        begin=ft.Alignment(-1, 0),
                        end=ft.Alignment(1, 0),
                        colors=[preset["bg"], preset["surface"], preset["accent"]],
                    ),
                ),
                dots,
                label,
                sublabel,
            ],
            spacing=3,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        )

        def _select(e, theme_key=key):
            self._on_theme_select(theme_key)

        return ft.Container(
            content=card_content,
            width=115,
            padding=ft.Padding.all(8),
            border_radius=12,
            bgcolor=preset["surface"],
            border=ft.Border.all(border_w, border_col),
            on_click=_select,
            ink=True,
            animate=ft.Animation(200, ft.AnimationCurve.EASE_OUT),
        )

    def _on_theme_select(self, theme_key: str):
        """Handle theme card selection - applies IMMEDIATELY for live preview."""
        import logging
        log = logging.getLogger("UTHelper.settings")
        log.info(f"[THEME] _on_theme_select called: {theme_key}")
        try:
            self._selected_theme = theme_key
            self._apply_theme_colors(theme_key)
            # Apply theme globally RIGHT NOW for instant preview
            apply_theme(theme_key)
            log.info(f"[THEME] After apply_theme: TEXT_PRIMARY={C.TEXT_PRIMARY}, TEXT_SECONDARY={C.TEXT_SECONDARY}")
            # Sync Flet's page.theme ColorScheme
            from gui.core.theme import set_page_theme
            set_page_theme(self._page, theme_name=theme_key)
            # Update settings view own colors
            self.bgcolor = C.BG
            # Refresh all section containers with new theme colors
            self._refresh_section_colors()
            log.info(f"[THEME] After _refresh_section_colors: _back_text.color={getattr(self._back_text, 'color', '?')}, _title_text.color={getattr(self._title_text, 'color', '?')}")
            log.info(f"[THEME] themed_texts={len(self._themed_texts)}, hint_containers={len(self._hint_containers)}, tiles={len(self._tiles)}")
            # Notify app_controller to refresh entire UI (dashboard, header, footer, cards)
            if self._on_theme_preview:
                self._on_theme_preview()
            # Preview cards visualize their own immutable presets. Restore them
            # after every external theme callback so no broader repaint can tint
            # the swatches with the active application palette.
            self._rebuild_theme_cards()
            # Sync dirty indicator and unlock/lock Save button based on baseline diff
            changed = self.has_changes()
            if hasattr(self, '_unsaved_dot'):
                self._unsaved_dot.visible = changed
            if hasattr(self, "_update_save_button_state") and callable(
                getattr(self, "_update_save_button_state")
            ):
                self._update_save_button_state()
            # Force full page repaint
            self._page.update()
            log.info("[THEME] page.update() completed successfully")
        except Exception as exc:
            log.error(f"[THEME] EXCEPTION in _on_theme_select: {exc}", exc_info=True)

    def _refresh_section_colors(self):
        """Update ALL settings controls with current C values for live theme preview.

        Covers: section containers, expansion tiles, text fields, switches,
        save button, sticky footer, back button, test login, etc.
        """
        current_palette = semantic_palette()
        detached_controls = [
            value
            for value in vars(self).values()
            if isinstance(value, ft.BaseControl)
        ]
        theme_preview_cards = []
        theme_preview_row = getattr(
            getattr(self, "_theme_cards_row", None), "content", None
        )
        if isinstance(theme_preview_row, ft.Row):
            theme_preview_cards = list(theme_preview_row.controls)
        refresh_semantic_control_colors(
            [
                self,
                *getattr(self, "_tile_bodies", {}).values(),
                *detached_controls,
            ],
            getattr(self, "_rendered_palette", current_palette),
            current_palette,
            excluded_roots=theme_preview_cards,
        )
        self._rendered_palette = current_palette
        self.bgcolor = C.BG

        # Section containers (bg + border)
        for container in getattr(self, '_section_containers', []):
            container.bgcolor = C.SURFACE
            container.border = ft.Border.all(1, C.BORDER)
            try:
                container.update()
            except Exception:
                import logging as _fb_log
                _fb_log.getLogger(__name__).debug("Ignored exception", exc_info=True)

        terms_entry = getattr(self, "_terms_policy_entry", None)
        if terms_entry is not None:
            terms_entry.bgcolor = C.BG
            terms_entry.border = ft.Border.all(1, C.BORDER)

        # Expansion tiles (title text + icon colors)
        for tile in getattr(self, '_tiles', []):
            tile.collapsed_text_color = C.TEXT_PRIMARY
            tile.text_color = C.ACCENT
            tile.icon_color = C.ACCENT
            tile.collapsed_icon_color = C.TEXT_SECONDARY
            if tile.leading:
                tile.leading.color = C.ACCENT
            try:
                tile.update()
            except Exception:
                import logging as _fb_log
                _fb_log.getLogger(__name__).debug("Ignored exception", exc_info=True)

        # ALL text fields - update border, focus, text, bg colors
        _all_fields = [
            '_username_field', '_password_field',
            '_interval_field', '_fetch_months_field',
            '_critical_hours_field', '_warning_hours_field',
            '_opening_soon_hours_field', '_notify_min_field', '_workers_field',
            '_gmail_addr_field', '_gmail_pw_field',
            '_discord_wh_field', '_tel_token_field', '_tel_chat_field',
            '_dnd_start_field', '_dnd_end_field',
            '_milestones_field', '_muted_courses_field',
            '_c_tb_critical', '_c_tb_warning', '_c_tb_safe',
            '_c_tb_quiz', '_c_tb_ass', '_c_tb_att', '_c_tb_open', '_c_tb_other',
        ]
        for fname in _all_fields:
            field = getattr(self, fname, None)
            if field and isinstance(field, ft.TextField):
                field.border_color = C.BORDER
                field.focused_border_color = C.ACCENT
                field.color = C.TEXT_PRIMARY
                field.bgcolor = C.BG
                field.label_style = ft.TextStyle(size=13, color=C.TEXT_SECONDARY)

        # Dropdowns
        for dropdown_name in (
            '_mock_type_drp',
            '_dd_crash_reporting_consent',
            '_dd_analytics_consent',
        ):
            dropdown = getattr(self, dropdown_name, None)
            if dropdown:
                dropdown.border_color = C.BORDER
                dropdown.focused_border_color = C.ACCENT
                dropdown.color = C.TEXT_PRIMARY
                dropdown.bgcolor = C.BG

        # ALL switches - update active_color + label text style
        _all_switches = [
            '_sw_always_on_top', '_sw_submitted', '_sw_graded',
            '_sw_start_with_windows', '_sw_start_minimized', '_sw_minimize_to_tray',
            '_sw_auto_update', '_sw_bg_check',
            '_sw_email', '_sw_discord', '_sw_telegram',
            '_sw_dnd_enable', '_sw_ignore_sub', '_sw_debug',
            '_sw_class_schedule',
        ]
        for sname in _all_switches:
            sw = getattr(self, sname, None)
            if sw and isinstance(sw, ft.Switch):
                # _sw_debug uses C.CRITICAL as active_color
                if sname != '_sw_debug':
                    sw.active_color = C.ACCENT
                sw.label_text_style = ft.TextStyle(color=C.TEXT_PRIMARY, size=13)
        # Save button state
        self._update_save_button_state()
        if hasattr(self, '_save_btn'):
            try:
                self._save_btn.update()
            except Exception:
                import logging as _fb_log
                _fb_log.getLogger(__name__).debug("Ignored exception", exc_info=True)

        # Sticky footer
        if hasattr(self, '_sticky_footer'):
            self._sticky_footer.bgcolor = C.BG
            self._sticky_footer.border = ft.Border.only(
                top=ft.BorderSide(
                    1.5, ft.Colors.with_opacity(0.19, C.TEXT_SECONDARY)
                )
            )
            try:
                self._sticky_footer.update()
            except Exception:
                import logging as _fb_log
                _fb_log.getLogger(__name__).debug("Ignored exception", exc_info=True)

        # Test login button
        if hasattr(self, '_test_login_btn'):
            self._test_login_btn.style = ft.ButtonStyle(
                color=C.ON_ACCENT,
                bgcolor=C.ACCENT,
                shape=ft.RoundedRectangleBorder(radius=10),
                padding=12,
                animation_duration=300,
            )

        # Loading bar
        if hasattr(self, '_test_loading_bar'):
            self._test_loading_bar.color = C.ACCENT
            self._test_loading_bar.bgcolor = C.SURFACE
        refresh_demo_account_banner(self)

        # Reset button
        if hasattr(self, 'btn_reset'):
            self.btn_reset.style = ft.ButtonStyle(color=C.TEXT_SECONDARY)

        # Back button (icon + text + style)
        if hasattr(self, '_back_icon'):
            self._back_icon.color = C.TEXT_SECONDARY
        if hasattr(self, '_back_text'):
            self._back_text.color = C.TEXT_SECONDARY
        if hasattr(self, '_back_btn'):
            self._back_btn.style = ft.ButtonStyle(
                color=C.TEXT_SECONDARY,
                shape=ft.RoundedRectangleBorder(radius=8),
                padding=ft.Padding.symmetric(horizontal=8, vertical=4),
            )

        # Header texts
        if hasattr(self, '_title_text'):
            self._title_text.color = C.TEXT_PRIMARY
        if hasattr(self, '_version_text'):
            self._version_text.color = C.TEXT_SECONDARY
        if hasattr(self, '_header_divider'):
            self._header_divider.color = C.BORDER

        # Unsaved dot
        if hasattr(self, '_unsaved_dot'):
            self._unsaved_dot.bgcolor = C.CRITICAL

        # All themed sub-labels (section titles like "Mức độ", "Chọn Theme")
        for txt in getattr(self, '_themed_texts', []):
            txt.color = C.TEXT_PRIMARY

        # All hint containers (description texts)
        for _container, txt in getattr(self, '_hint_containers', []):
            txt.color = C.TEXT_SECONDARY

        # Profile cards (notification presets)
        for k, card in getattr(self, '_profile_cards', {}).items():
            is_sel = (k == getattr(self, '_current_profile', 'balanced'))
            card.border = ft.Border.all(2, C.ACCENT) if is_sel else ft.Border.all(1, C.BORDER)
            card.bgcolor = (
                ft.Colors.with_opacity(0.08, C.ACCENT)
                if is_sel
                else C.SURFACE
            )
            col = card.content
            if col and hasattr(col, 'controls') and len(col.controls) >= 3:
                col.controls[0].color = C.ACCENT if is_sel else C.TEXT_SECONDARY  # icon
                col.controls[1].color = C.TEXT_PRIMARY  # label
                col.controls[2].color = C.TEXT_SECONDARY  # desc

        # Deadline and class schedule chips use fixed high-contrast states.
        for chip_group in (
            getattr(self, "_milestone_chips", {}),
            getattr(self, "_class_schedule_lead_chips", {}),
        ):
            for chip in chip_group.values():
                chip.selected_color = C.ACCENT
                chip.check_color = C.ON_ACCENT
                chip.bgcolor = C.SURFACE
                lbl = getattr(chip, "label", None)
                if lbl and hasattr(lbl, "color"):
                    lbl.color = C.ON_ACCENT if getattr(chip, "selected", False) else C.TEXT_PRIMARY

        for checkbox in getattr(self, '_notify_type_checks', {}).values():
            checkbox.fill_color = {ft.ControlState.SELECTED: C.ACCENT}
            checkbox.check_color = C.ON_ACCENT
            if checkbox.label_style:
                checkbox.label_style.color = C.TEXT_PRIMARY

        # Summary texts retained for the original notification settings.
        for attr in ('_profile_summary', '_dnd_summary', '_milestone_summary'):
            txt = getattr(self, attr, None)
            if txt:
                txt.color = C.TEXT_SECONDARY

        # Expansion tile title + subtitle texts (deep access)
        for tile in getattr(self, '_tiles', []):
            if tile.title and hasattr(tile.title, 'color'):
                tile.title.color = C.TEXT_PRIMARY
            if tile.subtitle and hasattr(tile.subtitle, 'color'):
                tile.subtitle.color = C.TEXT_SECONDARY

        # Hub category cards
        for cat_id, card in getattr(self, '_category_cards', {}).items():
            card.bgcolor = C.SURFACE
            card.border = ft.Border.all(1, C.BORDER)
            if cat_id in getattr(self, '_category_icons', {}):
                icon_ctrl, icon_bg = self._category_icons[cat_id]
                icon_ctrl.color = C.ACCENT
                icon_bg.bgcolor = ft.Colors.with_opacity(0.1, C.ACCENT)
            if cat_id in getattr(self, '_category_titles', {}):
                self._category_titles[cat_id].color = C.TEXT_PRIMARY
            if cat_id in getattr(self, '_category_subtitles', {}):
                self._category_subtitles[cat_id].color = C.TEXT_SECONDARY

        # Detail view headers
        if hasattr(self, '_detail_title'):
            self._detail_title.color = C.TEXT_PRIMARY
        if hasattr(self, '_detail_subtitle'):
            self._detail_subtitle.color = C.TEXT_SECONDARY
        if hasattr(self, '_detail_back_btn'):
            self._detail_back_btn.icon_color = C.TEXT_SECONDARY
        if hasattr(self, '_hub_title'):
            self._hub_title.color = C.TEXT_PRIMARY
        if hasattr(self, '_hub_version'):
            self._hub_version.color = C.TEXT_SECONDARY
        credits_pill = getattr(self, "_credits_entry_pill", None)
        if credits_pill is not None:
            credits_pill.bgcolor = C.SURFACE
            credits_pill.border = ft.Border.all(
                1, ft.Colors.with_opacity(0.55, C.BORDER)
            )
        credits_icon = getattr(self, "_credits_entry_icon", None)
        if credits_icon is not None:
            credits_icon.color = C.TEXT_SECONDARY
        credits_sep = getattr(self, "_credits_entry_sep", None)
        if credits_sep is not None:
            credits_sep.color = C.TEXT_SECONDARY
        credits_label = getattr(self, "_credits_entry_label", None)
        if credits_label is not None:
            credits_label.color = C.ACCENT
        credits_chevron = getattr(self, "_credits_entry_chevron", None)
        if credits_chevron is not None:
            credits_chevron.color = C.TEXT_SECONDARY
        system_version = getattr(self, "_system_version_text", None)
        if system_version is not None:
            system_version.color = C.TEXT_SECONDARY
        refresh_credits_section_colors(self)
        store_info = getattr(self, "_store_update_info_text", None)
        if store_info is not None:
            store_info.color = C.TEXT_PRIMARY
        store_btn = getattr(self, "_store_link_btn", None)
        if store_btn is not None:
            store_btn.bgcolor = C.SURFACE
            store_btn.color = C.TEXT_PRIMARY

    def _update_save_button_state(self):
        """Update save button appearance and disabled state based on dirty state machine."""
        if not hasattr(self, "_save_btn") or not hasattr(self, "_save_text") or not hasattr(self, "_save_icon"):
            return

        if getattr(self, "_saving", False):
            self._save_btn.disabled = True
            self._save_text.value = "Đang lưu..."
            self._save_icon.name = ft.Icons.HOURGLASS_TOP_ROUNDED
            self._save_btn.bgcolor = ft.Colors.with_opacity(0.4, C.ACCENT)
            self._save_text.color = C.ON_ACCENT
            self._save_icon.color = C.ON_ACCENT
            self._save_btn.opacity = 0.8
        elif self.has_changes():
            self._save_btn.disabled = False
            self._save_text.value = "Lưu thay đổi"
            self._save_icon.name = ft.Icons.SAVE_ROUNDED
            self._save_btn.bgcolor = C.ACCENT
            self._save_text.color = C.ON_ACCENT
            self._save_icon.color = C.ON_ACCENT
            self._save_btn.opacity = 1.0
        else:
            self._save_btn.disabled = True
            self._save_text.value = "Đã lưu"
            self._save_icon.name = ft.Icons.CHECK_ROUNDED
            self._save_btn.bgcolor = C.SURFACE
            self._save_text.color = C.TEXT_SECONDARY
            self._save_icon.color = C.TEXT_SECONDARY
            self._save_btn.opacity = 0.85

    def _on_form_field_change(self, e=None):
        """Callback whenever any setting input changes value."""
        changed = self.has_changes()
        if hasattr(self, "_unsaved_dot"):
            self._unsaved_dot.visible = changed
        self._update_save_button_state()
        try:
            self._save_btn.update()
            if hasattr(self, "_unsaved_dot"):
                self._unsaved_dot.update()
        except Exception:
            pass

    def _sync_color_swatch_boxes(self) -> None:
        """Keep color preview squares aligned with programmatic TextField updates."""
        for attr in (
            "_c_tb_critical",
            "_c_tb_warning",
            "_c_tb_safe",
            "_c_tb_quiz",
            "_c_tb_ass",
            "_c_tb_att",
            "_c_tb_open",
            "_c_tb_other",
        ):
            tb = getattr(self, attr, None)
            box = getattr(tb, "_swatch_box", None) if tb is not None else None
            if box is not None:
                box.bgcolor = tb.value

    def _apply_theme_colors(self, theme_key: str):
        """Fill color text fields from preset values."""
        preset = THEME_PRESETS.get(theme_key, THEME_PRESETS["steel_light"])
        self._c_tb_critical.value = preset["critical"]
        self._c_tb_warning.value = preset["warning"]
        self._c_tb_safe.value = preset["safe"]
        self._c_tb_quiz.value = preset["quiz"]
        self._c_tb_ass.value = preset["assignment"]
        self._c_tb_att.value = preset["attendance"]
        self._c_tb_open.value = preset["open"]
        self._c_tb_other.value = preset["other"]
        SettingsView._sync_color_swatch_boxes(self)

    def _rebuild_theme_cards(self):
        """Restore preset previews and update selection state in place."""
        row_ctrl = self._theme_cards_row.content
        if isinstance(row_ctrl, ft.Row) and len(row_ctrl.controls) == len(THEME_ORDER):
            for i, key in enumerate(THEME_ORDER):
                preset = THEME_PRESETS[key]
                selected = (key == self._selected_theme)
                card = row_ctrl.controls[i]
                
                # Update border
                border_col = (
                    preset["accent"]
                    if selected
                    else ft.Colors.with_opacity(0.50, preset["border"])
                )
                border_w = 2.5 if selected else 1
                card.bgcolor = preset["surface"]
                card.border = ft.Border.all(border_w, border_col)

                try:
                    content = card.content.controls
                    check_icon = content[0].controls[0]
                    preview_strip = content[1]
                    dots = content[2].controls
                    label = content[3]
                    sublabel = content[4]

                    check_icon.color = preset["accent"]
                    check_icon.visible = selected
                    preview_strip.gradient = ft.LinearGradient(
                        begin=ft.Alignment(-1, 0),
                        end=ft.Alignment(1, 0),
                        colors=[preset["bg"], preset["surface"], preset["accent"]],
                    )
                    for dot, color in zip(
                        dots,
                        (
                            preset["bg"],
                            preset["surface"],
                            preset["accent"],
                            preset["critical"],
                            preset["safe"],
                        ),
                        strict=True,
                    ):
                        dot.bgcolor = color
                    label.color = preset["text_primary"]
                    label.weight = ft.FontWeight.BOLD if selected else ft.FontWeight.NORMAL
                    sublabel.color = preset["text_secondary"]
                except Exception:
                    import logging as _fb_log
                    _fb_log.getLogger(__name__).debug("Ignored exception", exc_info=True)
            try:
                row_ctrl.update()
            except Exception:
                import logging as _fb_log
                _fb_log.getLogger(__name__).debug("Ignored exception", exc_info=True)
        else:
            # Fallback if row or length mismatch
            new_row = self._build_theme_selector()
            self._theme_cards_row.content = new_row.content
            try:
                self._theme_cards_row.update()
            except Exception:
                import logging as _fb_log
                _fb_log.getLogger(__name__).debug("Ignored exception", exc_info=True)


    async def _handle_reset_defaults(self, e):
        # Reset theme to default light preset
        self._selected_theme = "steel_light"
        self._apply_theme_colors("steel_light")
        # Apply theme live preview
        apply_theme("steel_light")
        from gui.core.theme import set_page_theme
        set_page_theme(self._page, theme_name="steel_light")
        self.bgcolor = C.BG
        self._refresh_section_colors()
        if self._on_theme_preview:
            self._on_theme_preview()
        self._rebuild_theme_cards()
        
        self._critical_hours_field.value = "24"
        self._warning_hours_field.value = "72"
        self._opening_soon_hours_field.value = "72"
        self._interval_field.value = "60"
        self._fetch_months_field.value = "1"
        self._notify_min_field.value = "30"
        
        # Reset notification profile to balanced
        self._current_profile = "balanced"
        for k, card in self._profile_cards.items():
            is_sel = (k == "balanced")
            card.border = ft.Border.all(2, C.ACCENT) if is_sel else ft.Border.all(1, C.BORDER)
            card.bgcolor = (
                ft.Colors.with_opacity(0.08, C.ACCENT)
                if is_sel
                else C.SURFACE
            )
        # Reset milestone chips to canonical minute-based defaults.
        _default_milestones = [4320, 1440, 180, 60, 30, 5]
        for h, chip in self._milestone_chips.items():
            chip.selected = h in _default_milestones
            chip.selected_color = C.ACCENT
            chip.bgcolor = C.SURFACE
            chip.check_color = C.ON_ACCENT
            lbl = getattr(chip, "label", None)
            if lbl and hasattr(lbl, "color"):
                lbl.color = C.ON_ACCENT if getattr(chip, "selected", False) else C.TEXT_PRIMARY
        self._milestones_field.value = "4320, 1440, 180, 60, 30, 5"
        self._milestone_summary.value = "Bạn sẽ nhận 6 lần nhắc cho mỗi deadline"
        self._sw_class_schedule.value = False
        for hours, chip in self._class_schedule_lead_chips.items():
            chip.selected = hours == 1
            chip.selected_color = C.ACCENT
            chip.bgcolor = C.SURFACE
            chip.check_color = C.ON_ACCENT
            label = getattr(chip, "label", None)
            if label is not None and hasattr(label, "color"):
                label.color = C.ON_ACCENT if chip.selected else C.TEXT_PRIMARY
        self._class_schedule_lead_field.value = "1"
        # Reset DND
        self._sw_dnd_enable.value = False
        self._dnd_start_field.value = "22"
        self._dnd_end_field.value = "7"
        self._update_profile_summary()
        self._update_dnd_summary()
        if hasattr(self, "_unsaved_dot"):
            self._unsaved_dot.visible = self.has_changes()
        if hasattr(self, "_update_save_button_state") and callable(
            getattr(self, "_update_save_button_state")
        ):
            self._update_save_button_state()

        self.update()

    _reset_to_defaults = _handle_reset_defaults

    async def _notify_analytics_consent_async(self, consent: str) -> None:
        """Notify optional controller/callback seams when analytics consent is saved."""
        callbacks = []
        direct_cb = getattr(self, "on_analytics_consent_changed", None) or getattr(
            self, "_on_analytics_consent_changed", None
        )
        if callable(direct_cb):
            callbacks.append(direct_cb)
        controller = getattr(self, "_controller", None)
        ctrl_cb = getattr(controller, "apply_analytics_consent", None)
        if callable(ctrl_cb) and ctrl_cb not in callbacks:
            callbacks.append(ctrl_cb)
        for callback in callbacks:
            try:
                res = callback(consent)
                if inspect.isawaitable(res):
                    await res
            except Exception:
                logging.getLogger(__name__).warning(
                    "settings_analytics_consent_callback_failed"
                )

    async def _notify_analytics_reset_async(self) -> None:
        """Notify optional controller/callback seams to wipe local analytics state on reset."""
        callbacks = []
        direct_cb = getattr(self, "on_reset_analytics", None) or getattr(
            self, "_on_reset_analytics", None
        )
        if callable(direct_cb):
            callbacks.append(direct_cb)
        controller = getattr(self, "_controller", None)
        ctrl_cb = getattr(controller, "reset_analytics_state", None)
        if callable(ctrl_cb) and ctrl_cb not in callbacks:
            callbacks.append(ctrl_cb)
        for callback in callbacks:
            try:
                res = callback()
                if inspect.isawaitable(res):
                    await res
            except Exception:
                logging.getLogger(__name__).warning(
                    "settings_analytics_reset_callback_failed"
                )

    async def _handle_test_login(self, e):
        raw_user = self._username_field.value or ""
        user = (
            normalize_demo_username(raw_user)
            if is_demo_account(raw_user)
            else raw_user.strip()
        )
        pwd = self._password_field.value or ""
        if not user or not pwd.strip():
            self._test_login_status.value = "Vui lòng nhập đủ MSSV và Mật khẩu!"
            self._test_login_status.color = C.CRITICAL
            if hasattr(self, "_test_login_status_icon"):
                self._test_login_status_icon.name = ft.Icons.ERROR_OUTLINE_ROUNDED
                self._test_login_status_icon.color = C.CRITICAL
                self._test_login_status_icon.visible = True
            self._safe_update(self)
            return

        self._test_login_btn.disabled = True
        if hasattr(self, "_logout_btn"):
            self._logout_btn.disabled = True
        self._username_field.disabled = True
        self._password_field.disabled = True
        self._test_login_btn.text = "Đang kiểm tra..."
        self._test_login_btn.icon = ft.Icons.HOURGLASS_TOP_ROUNDED
        self._test_loading_bar.visible = True
        self._test_login_status.value = ""
        if hasattr(self, "_test_login_status_icon"):
            self._test_login_status_icon.visible = False
        self._safe_update(self)

        try:
            login_fn = self._orchestrator.client.login
            supports_persist = False
            try:
                sig = inspect.signature(login_fn)
                supports_persist = "persist" in sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD
                    for p in sig.parameters.values()
                )
            except (TypeError, ValueError):
                supports_persist = False

            if supports_persist:
                success = await asyncio.to_thread(
                    login_fn,
                    username=user,
                    password=pwd,
                    force=True,
                    persist=False,
                )
            else:
                success = await asyncio.to_thread(
                    login_fn,
                    username=user,
                    password=pwd,
                    force=True,
                )

            if success:
                self._username_field.value = user
                self._password_field.value = pwd
                if self._baseline_snapshot is not None:
                    self._baseline_snapshot = replace(
                        self._baseline_snapshot,
                        uth_username=user,
                        uth_password=pwd,
                    )
                refresh_demo_account_banner(self, user)
                account_cb = getattr(self, "on_account_login", None)
                if callable(account_cb):
                    cb_res = account_cb(user, pwd)
                    if inspect.isawaitable(cb_res):
                        await cb_res
                else:
                    prev_user = str(getattr(settings, "UTH_USERNAME", "") or "").strip()
                    client_obj = getattr(self._orchestrator, "client", None)
                    settings.UTH_USERNAME = user
                    settings.UTH_PASSWORD = pwd
                    if is_demo_account(user):
                        settings.MOODLE_WS_TOKEN = ""
                        settings.MOODLE_WS_TOKEN_ORIGIN = ""
                        settings.MOODLE_WS_TOKEN_USERNAME = ""
                        settings.MOODLE_SESSION = ""
                        if prev_user.casefold() != user.strip().casefold() and callable(
                            getattr(client_obj, "clear_session", None)
                        ):
                            client_obj.clear_session()
                    elif supports_persist:
                        client_origin = str(
                            getattr(
                                client_obj,
                                "moodle_site_origin",
                                "",
                            )
                            or ""
                        ).strip()
                        if client_origin:
                            settings.UTH_CREDENTIALS_ORIGIN = client_origin
                        else:
                            settings.UTH_CREDENTIALS_ORIGIN = ""
                        raw_owner = getattr(settings, "MOODLE_WS_TOKEN_USERNAME", "")
                        token_owner = (
                            raw_owner.strip() if isinstance(raw_owner, str) else ""
                        )
                        clean_user = user.strip()
                        account_changed = prev_user.casefold() != clean_user.casefold()
                        if account_changed:
                            settings.MOODLE_SESSION = ""
                            if callable(getattr(client_obj, "clear_session", None)):
                                client_obj.clear_session()
                        if (
                            account_changed
                            or not token_owner
                            or token_owner.casefold() != clean_user.casefold()
                        ):
                            settings.MOODLE_WS_TOKEN = ""
                            settings.MOODLE_WS_TOKEN_ORIGIN = ""
                            settings.MOODLE_WS_TOKEN_USERNAME = ""
                    can_web_session = bool(
                        callable(getattr(client_obj, "can_access_web_session", None))
                        and client_obj.can_access_web_session()
                    )
                    has_persisted_auth = (
                        is_demo_account(user)
                        or not supports_persist
                        or bool(str(getattr(settings, "MOODLE_WS_TOKEN", "") or "").strip())
                        or bool(
                            str(getattr(settings, "UTH_CREDENTIALS_ORIGIN", "") or "").strip()
                        )
                        or can_web_session
                    )
                    if self._orchestrator is not None:
                        self._orchestrator.is_logged_in = has_persisted_auth
                    await asyncio.to_thread(save_settings)
                    legacy_cb = getattr(self, "on_save", None) or getattr(
                        self, "_on_saved", None
                    )
                    if callable(legacy_cb):
                        cb_res = legacy_cb()
                        if inspect.isawaitable(cb_res):
                            await cb_res
                    if self._orchestrator is not None and has_persisted_auth:
                        self._orchestrator.is_logged_in = True
                if hasattr(self, "_unsaved_dot"):
                    self._unsaved_dot.visible = self.has_changes()
                if hasattr(self, "_update_save_button_state") and callable(
                    getattr(self, "_update_save_button_state")
                ):
                    self._update_save_button_state()
                self._test_login_status.value = "Đã kết nối với hệ thống UTH"
                self._test_login_status.color = C.SAFE
                if hasattr(self, "_test_login_status_icon"):
                    self._test_login_status_icon.name = ft.Icons.CHECK_CIRCLE_ROUNDED
                    self._test_login_status_icon.color = C.SAFE
                    self._test_login_status_icon.visible = True
            else:
                client_obj = getattr(self._orchestrator, "client", None)
                err_reason = str(
                    getattr(client_obj, "_last_login_error", "") or ""
                ).strip().lower()
                if err_reason in {
                    "maintenance",
                    "quiz_session_active",
                    "network_error",
                    "server_error",
                }:
                    from gui.components.login_dialog import format_login_error_message

                    self._test_login_status.value = format_login_error_message(
                        err_reason,
                        maintenance_notice=getattr(
                            client_obj, "last_maintenance_notice", None
                        ),
                    )
                else:
                    self._test_login_status.value = (
                        "Đăng nhập thất bại. Kiểm tra lại thông tin!"
                    )
                self._test_login_status.color = C.CRITICAL
                if hasattr(self, "_test_login_status_icon"):
                    self._test_login_status_icon.name = ft.Icons.ERROR_OUTLINE_ROUNDED
                    self._test_login_status_icon.color = C.CRITICAL
                    self._test_login_status_icon.visible = True
        except Exception as ex:
            self._test_login_status.value = f"Lỗi kết nối: {str(ex)}"
            self._test_login_status.color = C.CRITICAL
            if hasattr(self, "_test_login_status_icon"):
                self._test_login_status_icon.name = ft.Icons.ERROR_OUTLINE_ROUNDED
                self._test_login_status_icon.color = C.CRITICAL
                self._test_login_status_icon.visible = True
        finally:
            self._test_login_btn.disabled = False
            if hasattr(self, "_logout_btn"):
                self._logout_btn.disabled = False
            self._username_field.disabled = False
            self._password_field.disabled = False
            self._test_login_btn.text = "Kiểm tra kết nối"
            self._test_login_btn.icon = ft.Icons.WIFI_FIND_ROUNDED
            self._test_loading_bar.visible = False
            self._safe_update(self)

    async def _handle_logout(self, _e=None):
        if hasattr(self, "_logout_btn"):
            self._logout_btn.disabled = True
        self._test_login_btn.disabled = True
        try:
            self._username_field.value = ""
            self._password_field.value = ""
            if self._baseline_snapshot is not None:
                self._baseline_snapshot = replace(
                    self._baseline_snapshot,
                    uth_username="",
                    uth_password="",
                )
            refresh_demo_account_banner(self, "")
            logout_cb = getattr(self, "on_logout", None)
            if callable(logout_cb):
                cb_res = logout_cb()
                if inspect.isawaitable(cb_res):
                    await cb_res
            else:
                settings.UTH_USERNAME = ""
                settings.UTH_PASSWORD = ""
                settings.UTH_CREDENTIALS_ORIGIN = ""
                settings.MOODLE_WS_TOKEN = ""
                settings.MOODLE_WS_TOKEN_ORIGIN = ""
                settings.MOODLE_WS_TOKEN_USERNAME = ""
                settings.MOODLE_SESSION = ""
                client = getattr(self._orchestrator, "client", None)
                clear_fn = getattr(client, "clear_session", None)
                if callable(clear_fn):
                    clear_fn()
                if self._orchestrator is not None:
                    self._orchestrator.is_logged_in = False
                await asyncio.to_thread(save_settings)
                legacy_cb = getattr(self, "on_save", None) or getattr(
                    self, "_on_saved", None
                )
                if callable(legacy_cb):
                    cb_res = legacy_cb()
                    if inspect.isawaitable(cb_res):
                        await cb_res
            if hasattr(self, "_unsaved_dot"):
                self._unsaved_dot.visible = self.has_changes()
            self._test_login_status.value = "Đã đăng xuất và xóa thông tin đăng nhập."
            self._test_login_status.color = C.SAFE
            if hasattr(self, "_test_login_status_icon"):
                self._test_login_status_icon.name = ft.Icons.CHECK_CIRCLE_ROUNDED
                self._test_login_status_icon.color = C.SAFE
                self._test_login_status_icon.visible = True
        except Exception as ex:
            self._test_login_status.value = f"Lỗi đăng xuất: {ex}"
            self._test_login_status.color = C.CRITICAL
            if hasattr(self, "_test_login_status_icon"):
                self._test_login_status_icon.name = ft.Icons.ERROR_OUTLINE_ROUNDED
                self._test_login_status_icon.color = C.CRITICAL
                self._test_login_status_icon.visible = True
        finally:
            if hasattr(self, "_logout_btn"):
                self._logout_btn.disabled = False
            self._test_login_btn.disabled = False
            self._safe_update(self)

    def _marshal_ui(self, fn):
        """Marshal worker-thread control mutations onto the Flet event loop when active."""
        page = getattr(self, "_page", None)
        if page is None:
            try:
                page = self.page
            except Exception:
                page = None
        if page is not None:
            try:
                loop = getattr(page, "loop", None)
            except Exception:
                return
            if isinstance(loop, asyncio.AbstractEventLoop):
                if loop.is_closed():
                    return
                try:
                    running_loop = asyncio.get_running_loop()
                except RuntimeError:
                    running_loop = None
                if running_loop is loop:
                    fn()
                    return
                if loop.is_running():
                    try:
                        loop.call_soon_threadsafe(fn)
                    except RuntimeError:
                        pass
                return
        fn()



    def _safe_update(self, *controls):
        """Update controls only if they are already attached to the page."""
        for c in controls:
            try:
                c.update()
            except (RuntimeError, Exception):
                pass  # Control not on page yet - will render on next page.update()

    def _toggle_integration_ui(self):
        self._gmail_addr_field.visible = self._sw_email.value
        self._gmail_pw_field.visible = self._sw_email.value
        self._discord_wh_field.visible = self._sw_discord.value
        self._safe_update(self._gmail_addr_field, self._gmail_pw_field, self._discord_wh_field)

    def _toggle_telegram_ui(self):
        v = self._sw_telegram.value
        self._tel_token_field.visible = v
        self._tel_chat_field.visible = v
        self._safe_update(self._tel_token_field, self._tel_chat_field)

    def _toggle_bg_check_ui(self):
        # The Android capability toggle no longer owns a separate interval.
        # CHECK_INTERVAL_MINUTES is the sole schedule source on every platform.
        return None

    def _toggle_debug_ui(self):
        self._test_panel.visible = self._sw_debug.value
        self._safe_update(self._test_panel)
        
    def _do_test_tray(self):
        t = getattr(self, '_mock_type_drp', ft.Dropdown(value='critical')).value
        if self._on_test_tray: self._on_test_tray(t)

    def _do_test_mobile(self):
        t = getattr(self, '_mock_type_drp', ft.Dropdown(value='critical')).value
        if hasattr(self, '_on_test_mobile') and self._on_test_mobile: self._on_test_mobile(t)

    def _block_external_test_in_demo_mode(self) -> bool:
        if not is_demo_account(getattr(settings, "UTH_USERNAME", "")):
            return False
        debug_text = getattr(self, "_debug_info_text", None)
        if debug_text is not None:
            debug_text.value = (
                "Phiên xem thử (Demo) đang hoạt động ngoại tuyến (Sandbox) · "
                "Không gửi thông báo thử nghiệm ra kênh ngoài."
            )
            debug_text.color = C.WARNING
            self._safe_update(debug_text)
        return True

    def _do_test_tele(self):
        if self._block_external_test_in_demo_mode():
            return
        t = getattr(self, '_mock_type_drp', ft.Dropdown(value='critical')).value
        if hasattr(self, '_on_test_tele') and self._on_test_tele: self._on_test_tele(t)

    def _do_test_discord(self):
        if self._block_external_test_in_demo_mode():
            return
        t = getattr(self, '_mock_type_drp', ft.Dropdown(value='critical')).value
        if hasattr(self, '_on_test_discord') and self._on_test_discord: self._on_test_discord(t)

    def _do_test_mail(self):
        if self._block_external_test_in_demo_mode():
            return
        t = getattr(self, '_mock_type_drp', ft.Dropdown(value='critical')).value
        if hasattr(self, '_on_test_mail') and self._on_test_mail: self._on_test_mail(t)

    # System diagnostics
    def _do_show_device_info(self):
        """Show device/platform info for debugging."""
        import sys
        import platform as pf
        from platform_utils import (
            IS_ANDROID,
            IS_IOS,
            IS_MOBILE,
            IS_WINDOWS,
            UI_PLATFORM,
            UI_PLATFORM_OVERRIDE,
        )
        try:
            import flet as ft_info
            flet_ver = getattr(ft_info, '__version__', 'unknown')
        except Exception:
            flet_ver = 'unknown'

        from config import settings as cfg
        lines = [
            f"Python: {sys.version.split()[0]}",
            f"Platform: {pf.system()} {pf.release()} ({pf.machine()})",
            f"Flet: {flet_ver}",
            f"Flags: Android={IS_ANDROID}, iOS={IS_IOS}, Mobile={IS_MOBILE}, Windows={IS_WINDOWS}",
            f"UI profile: {UI_PLATFORM} (override={UI_PLATFORM_OVERRIDE or 'none'})",
            f"Channel: {self._get_distribution_profile().channel.value}",
            f"App: v{APP_VERSION}",
            f"Notifiers: {len(getattr(self._orchestrator, 'notifier', object()).notifiers) if hasattr(self._orchestrator, 'notifier') else '?'} registered",
            f"BG Check: {'ON' if cfg.BACKGROUND_CHECK_ANDROID else 'OFF'} (every {cfg.CHECK_INTERVAL_MINUTES}m)",
            f"DND: {'ON' if cfg.NOTIFY_DND_ENABLE else 'OFF'} ({cfg.NOTIFY_DND_START}h-{cfg.NOTIFY_DND_END}h)",
        ]
        android_diag = getattr(
            self._orchestrator, "android_background_diagnostics", None
        )
        if isinstance(android_diag, dict):
            lines.extend(
                [
                    f"Worker: {android_diag.get('worker_backend', 'unknown')}",
                    f"Worker state: {android_diag.get('worker_state', 'unknown')}",
                    f"Stop reason: {android_diag.get('worker_stop_reason', '0')}",
                    f"Last sync: {android_diag.get('last_success_at', 'never')}",
                    f"Activities: {android_diag.get('activity_count', '0')}",
                    f"Pending reminders: {android_diag.get('pending_reminders', '0')}",
                    f"Exact alarm: {'YES' if android_diag.get('exact_alarm_allowed') else 'NO'}",
                    f"Token: {android_diag.get('token_status', 'unknown')}",
                    f"Worker error: {android_diag.get('last_error', '') or 'none'}",
                ]
            )
        self._debug_info_text.value = "\n".join(lines)
        self._debug_info_text.update()

    def _do_test_moodle_connection(self):
        """Quick Moodle API connectivity test."""
        if is_demo_account(settings.UTH_USERNAME):
            self._debug_info_text.value = (
                "Phiên xem thử (Demo) đang hoạt động ngoại tuyến (Sandbox) · "
                "Không gửi yêu cầu mạng tới máy chủ Moodle."
            )
            self._debug_info_text.color = C.SAFE
            self._safe_update(self._debug_info_text)
            return
        import threading
        self._debug_info_text.value = "Đang kiểm tra kết nối Moodle..."
        self._debug_info_text.color = C.TEXT_SECONDARY
        self._safe_update(self._debug_info_text)

        def _worker():
            try:
                client_obj = self._orchestrator.client
                ok = client_obj.login(force=True)
                if ok:
                    ws_token = str(getattr(settings, "MOODLE_WS_TOKEN", "") or "").strip()
                    last_mode = str(getattr(client_obj, "_last_auth_mode", "") or "").strip().lower()
                    if last_mode == "ws" or (ws_token and last_mode != "web_session"):
                        auth_mode = "Web Services (WS)"
                    else:
                        auth_mode = "Web Session (AJAX/HTML)"
                    uid = (
                        getattr(client_obj, "userid", None)
                        or getattr(client_obj, "user_id", None)
                        or getattr(self._orchestrator, "_userid_cache", None)
                        or "?"
                    )
                    result = f"Kết nối Moodle OK\nChế độ: {auth_mode}\nUser ID: {uid}"
                    color = C.SAFE
                else:
                    err_reason = str(
                        getattr(client_obj, "_last_login_error", "") or ""
                    ).strip().lower()
                    if err_reason in {
                        "maintenance",
                        "quiz_session_active",
                        "network_error",
                        "server_error",
                    }:
                        from gui.components.login_dialog import (
                            format_login_error_message,
                        )

                        result = format_login_error_message(
                            err_reason,
                            maintenance_notice=getattr(
                                client_obj, "last_maintenance_notice", None
                            ),
                        )
                    else:
                        result = "Đăng nhập Moodle thất bại!"
                    color = C.CRITICAL
            except Exception as ex:
                result = f"Lỗi kết nối: {ex}"
                color = C.CRITICAL

            def _apply():
                self._debug_info_text.value = result
                self._debug_info_text.color = color
                try:
                    self._debug_info_text.update()
                except Exception:
                    import logging as _fb_log
                    _fb_log.getLogger(__name__).debug("Ignored exception", exc_info=True)

            self._marshal_ui(_apply)

        threading.Thread(target=_worker, daemon=True).start()

    # Cache management
    def _do_clear_notif_cache(self):
        """Clear notification milestone cache (forces re-notification)."""
        try:
            from config import _USER_DATA_DIR
            for pattern in ("notifications_cache*.json", "notifications_cache*.lock"):
                for cache_path in _USER_DATA_DIR.glob(pattern):
                    if cache_path.is_file():
                        try:
                            cache_path.unlink(missing_ok=True)
                        except OSError:
                            pass
            self._debug_info_text.value = "Cache thông báo đã xóa. Tất cả milestones sẽ được gửi lại."
            self._debug_info_text.color = C.SAFE
        except Exception as ex:
            self._debug_info_text.value = f"Lỗi xóa cache: {ex}"
            self._debug_info_text.color = C.CRITICAL
        try:
            self._debug_info_text.update()
        except Exception:
            pass

    def _do_clear_notif_history(self):
        """Clear notification history log."""
        try:
            from core.notification_history import NotificationHistory
            history = NotificationHistory()
            count = len(history.get_all())
            history.clear()
            self._debug_info_text.value = f"Đã xóa {count} mục lịch sử thông báo."
            self._debug_info_text.color = C.SAFE
        except Exception as ex:
            self._debug_info_text.value = f"Lỗi xóa lịch sử: {ex}"
            self._debug_info_text.color = C.CRITICAL
        self._debug_info_text.update()

    def _do_clear_data_cache(self):
        """Clear offline activities, courses catalog, and document preview caches."""
        try:
            from config import _USER_DATA_DIR
            from core.courses.preview_cache import PreviewFileCache
            from core.data_cache import DataCache

            cache = DataCache()
            cache.clear()
            preview_cache = PreviewFileCache(
                cache_dir=_USER_DATA_DIR / "preview_cache"
            )
            preview_cache.clear()
            for subdir_name in ("external", "rendered_pdf"):
                subdir = preview_cache.cache_dir / subdir_name
                if subdir.is_dir():
                    for item in subdir.iterdir():
                        if item.is_file():
                            try:
                                item.unlink(missing_ok=True)
                            except OSError:
                                pass
            for pattern in (
                "activities_cache*.json",
                "activities_cache*.lock",
                "courses_catalog_*.json",
                "course_tree_*.json",
                "courses_cache_*.json",
                "courses_catalog_*.lock",
                "course_tree_*.lock",
                "courses_cache_*.lock",
            ):
                for path in _USER_DATA_DIR.glob(pattern):
                    if path.is_file():
                        try:
                            path.unlink(missing_ok=True)
                        except OSError:
                            pass
            self._debug_info_text.value = "Cache offline đã xóa. Dữ liệu sẽ được tải lại từ Moodle."
            self._debug_info_text.color = C.SAFE
        except Exception as ex:
            self._debug_info_text.value = f"Lỗi xóa data cache: {ex}"
            self._debug_info_text.color = C.CRITICAL
        try:
            self._debug_info_text.update()
        except Exception:
            pass

    def _do_show_notif_history(self):
        """Show recent notification history entries."""
        try:
            from core.notification_history import NotificationHistory
            history = NotificationHistory()
            entries = history.get_all()
            if not entries:
                self._debug_history_text.value = "Chưa có thông báo nào được gửi."
                self._debug_history_text.color = C.TEXT_SECONDARY
            else:
                lines = []
                for i, e in enumerate(entries[:10]):  # Show last 10
                    sent = e.get("sent_at", "?")[:16].replace("T", " ")
                    title = e.get("title", "?")[:40]
                    channels = ", ".join(e.get("channels", []))
                    lines.append(f"{i+1}. [{sent}] {title}\n   Qua: {channels}")
                self._debug_history_text.value = "\n".join(lines)
                if len(entries) > 10:
                    self._debug_history_text.value += f"\n... và {len(entries) - 10} mục khác"
                self._debug_history_text.color = C.TEXT_PRIMARY
        except Exception as ex:
            self._debug_history_text.value = f"Lỗi đọc lịch sử: {ex}"
            self._debug_history_text.color = C.CRITICAL
        self._debug_history_text.update()

    def _do_show_scheduler_status(self):
        """Show activity-notification pipeline diagnostics."""
        try:
            notifier = getattr(self._orchestrator, "notifier", None)
            diagnostics = notifier.get_diagnostics() if notifier else None
            backend_names = ", ".join(diagnostics.backend_names) if diagnostics else "None"
            lines = [
                f"Backends: {backend_names}",
                f"Activity fetch cuối: {diagnostics.last_fetch_at or 'chưa có'}",
                f"Đã đọc / phù hợp: {diagnostics.activities_seen} / {diagnostics.activities_matched}",
                f"Đã gửi / bỏ qua: {diagnostics.delivered} / {diagnostics.skipped}",
                f"Đã schedule / hủy: {diagnostics.scheduled} / {diagnostics.cancelled}",
                f"Đang chờ native schedule: {diagnostics.pending_schedules}",
                f"Native schedule đã phát: {diagnostics.scheduled_delivered}",
                "Lần native schedule phát gần nhất: "
                f"{diagnostics.last_scheduled_delivery_at or 'chưa có'}",
                f"Lỗi gần nhất: {diagnostics.last_error or 'không có'}",
            ]
            self._debug_scheduler_status.value = "\n".join(lines)
            self._debug_scheduler_status.color = (
                C.WARNING if diagnostics.last_error else C.SAFE
            )
        except Exception as ex:
            self._debug_scheduler_status.value = f"Lỗi: {ex}"
            self._debug_scheduler_status.color = C.CRITICAL
        self._debug_scheduler_status.update()

    # Mobile-specific test handlers
    def _do_check_notif_permission(self):
        """Check notification permission status on mobile."""
        async def _check():
            try:
                import platform_utils as pu
                lines = [f"Platform: {'Android' if pu.IS_ANDROID else 'iOS' if pu.IS_IOS else 'Desktop'}"]

                # Try to get notifier and check permission
                notifier = getattr(self._orchestrator, 'notifier', None)
                if notifier:
                    mgr = notifier
                    mobile_n = None
                    for n in getattr(mgr, 'notifiers', []):
                        if hasattr(n, 'backend_name'):
                            mobile_n = n
                            break
                    if mobile_n:
                        lines.append(f"Backend: {mobile_n.backend_name}")
                        if hasattr(mobile_n, '_android_notif') and mobile_n._android_notif:
                            lines.append("✅ Android notification backend active")
                            if hasattr(mobile_n._android_notif, 'are_notifications_enabled'):
                                enabled = mobile_n._android_notif.are_notifications_enabled()
                                lines.append(f"Notifications enabled: {'✅ YES' if enabled else '❌ NO'}")
                        elif hasattr(mobile_n, '_notifier') and mobile_n._notifier:
                            lines.append("✅ flet_notifications backend active")
                        else:
                            lines.append("⚠️ No notification backend available (log-only mode)")
                    else:
                        lines.append("⚠️ No MobileNotifier found in registered notifiers")
                else:
                    lines.append("❌ NotificationManager not available")

                self._debug_mobile_text.value = "\n".join(lines)
                self._debug_mobile_text.color = C.SAFE if "✅" in lines[-1] else C.WARNING
            except Exception as ex:
                self._debug_mobile_text.value = f"Lỗi kiểm tra quyền: {ex}"
                self._debug_mobile_text.color = C.CRITICAL
            self._debug_mobile_text.update()
        self._page.run_task(_check)

    def _do_mock_mobile_notif(self, urgency="critical"):
        """Send a mock mobile notification with specified urgency."""
        titles = {
            "critical": "⚠️ BÀI TẬP SẮP HẾT HẠN",
            "warning": "📋 Nhắc nhở deadline",
            "safe": "✅ Kiểm tra hoàn tất",
        }
        bodies = {
            "critical": "Lập trình Python - Còn 2 giờ | Test mock notification",
            "warning": "Cơ sở dữ liệu - Còn 48 giờ | Test mock notification",
            "safe": "Tất cả bài tập đều đã nộp đúng hạn | Test mock notification",
        }
        title = titles.get(urgency, titles["critical"])
        body = bodies.get(urgency, bodies["critical"])

        async def _send():
            try:
                notifier = getattr(self._orchestrator, 'notifier', None)
                mobile_n = next(
                    (
                        n
                        for n in getattr(notifier, 'notifiers', [])
                        if hasattr(n, 'backend_name')
                    ),
                    None,
                ) if notifier else None
                if mobile_n:
                    mock = [{"title": title, "course_name": body, "remaining": ""}]
                    result = await mobile_n.notify(mock)
                    self._debug_mobile_text.value = f"Mock [{urgency}] → {'✅ Đã gửi' if result else '❌ Thất bại'}\n{title}\n{body}"
                    self._debug_mobile_text.color = C.SAFE if result else C.CRITICAL
                else:
                    self._debug_mobile_text.value = "⚠️ Không tìm thấy MobileNotifier"
                    self._debug_mobile_text.color = C.WARNING
            except Exception as ex:
                self._debug_mobile_text.value = f"Lỗi gửi mock: {ex}"
                self._debug_mobile_text.color = C.CRITICAL
            self._debug_mobile_text.update()
        self._page.run_task(_send)

    def _do_show_mobile_backend(self):
        """Show detailed mobile notification backend info."""
        try:
            import platform_utils as pu
            import sys
            lines = [
                f"Platform: {'Android' if pu.IS_ANDROID else 'iOS' if pu.IS_IOS else 'Other'}",
                f"sys.platform: {sys.platform}",
                f"IS_MOBILE: {pu.IS_MOBILE}",
                f"IS_ANDROID: {pu.IS_ANDROID}",
                f"IS_IOS: {pu.IS_IOS}",
            ]

            # Check available packages
            for pkg in ['flet_android_notifications', 'flet_notifications']:
                try:
                    mod = __import__(pkg)
                    ver = getattr(mod, '__version__', 'installed')
                    lines.append(f"📦 {pkg}: {ver}")
                except ImportError:
                    lines.append(f"❌ {pkg}: not installed")

            # Notifier info
            notifier = getattr(self._orchestrator, 'notifier', None)
            if notifier:
                for n in getattr(notifier, 'notifiers', []):
                    cls_name = type(n).__name__
                    backend = getattr(n, 'backend_name', 'N/A')
                    lines.append(f"Notifier: {cls_name} (backend={backend})")

            self._debug_mobile_text.value = "\n".join(lines)
            self._debug_mobile_text.color = C.TEXT_PRIMARY
        except Exception as ex:
            self._debug_mobile_text.value = f"Lỗi: {ex}"
            self._debug_mobile_text.color = C.CRITICAL
        self._debug_mobile_text.update()

    def _do_test_vibration(self):
        """Test device vibration (Android only)."""
        try:
            import platform_utils as pu
            if pu.IS_ANDROID:
                try:
                    from jnius import autoclass
                    Context = autoclass('android.content.Context')
                    PythonActivity = autoclass('org.kivy.android.PythonActivity')
                    vibrator = PythonActivity.mActivity.getSystemService(Context.VIBRATOR_SERVICE)
                    if vibrator and vibrator.hasVibrator():
                        vibrator.vibrate(500)  # 500ms
                        self._debug_mobile_text.value = "✅ Đã rung thiết bị (500ms)"
                        self._debug_mobile_text.color = C.SAFE
                    else:
                        self._debug_mobile_text.value = "⚠️ Thiết bị không hỗ trợ rung"
                        self._debug_mobile_text.color = C.WARNING
                except ImportError:
                    # Try Flet's haptic feedback
                    try:
                        from flet import HapticFeedback
                        self._page.haptic_feedback(HapticFeedback.MEDIUM_IMPACT)
                        self._debug_mobile_text.value = "✅ Đã gửi haptic feedback (Flet)"
                        self._debug_mobile_text.color = C.SAFE
                    except Exception:
                        self._debug_mobile_text.value = "⚠️ Không thể rung (thiếu jnius và Flet haptic)"
                        self._debug_mobile_text.color = C.WARNING
            elif pu.IS_IOS:
                try:
                    self._page.haptic_feedback("medium")
                    self._debug_mobile_text.value = "✅ Đã gửi haptic feedback (iOS)"
                    self._debug_mobile_text.color = C.SAFE
                except Exception:
                    self._debug_mobile_text.value = "⚠️ Haptic feedback không khả dụng trên iOS"
                    self._debug_mobile_text.color = C.WARNING
            else:
                self._debug_mobile_text.value = "ℹ️ Vibration chỉ hỗ trợ trên Android/iOS"
                self._debug_mobile_text.color = C.TEXT_SECONDARY
        except Exception as ex:
            self._debug_mobile_text.value = f"Lỗi vibration: {ex}"
            self._debug_mobile_text.color = C.CRITICAL
        self._debug_mobile_text.update()

    def _do_check_battery_opt(self):
        """Check battery optimization / power saving status (Android)."""
        try:
            import platform_utils as pu
            lines = []

            if pu.IS_ANDROID:
                try:
                    from jnius import autoclass
                    Context = autoclass('android.content.Context')
                    PythonActivity = autoclass('org.kivy.android.PythonActivity')
                    pm = PythonActivity.mActivity.getSystemService(Context.POWER_SERVICE)
                    pkg = PythonActivity.mActivity.getPackageName()
                    ignored = pm.isIgnoringBatteryOptimizations(pkg)
                    lines.append(f"Package: {pkg}")
                    lines.append(f"Battery optimization: {'❌ BẬT (app bị giới hạn)' if not ignored else '✅ TẮT (app không bị giới hạn)'}")
                    if not ignored:
                        lines.append("⚠️ Background check có thể bị delay bởi Doze mode")
                        lines.append("Vào: Cài đặt → Pin → Tối ưu pin → UTHelper → Không tối ưu")
                except ImportError:
                    lines.append("⚠️ Không thể kiểm tra (thiếu jnius)")
                    lines.append("Background check dựa vào AlarmManager")
            elif pu.IS_IOS:
                lines.append("iOS: Không có battery optimization API")
                lines.append("Background App Refresh cần được bật trong Settings")
            else:
                lines.append("Desktop: Không áp dụng battery optimization")

            # Show scheduler status
            try:
                from config import settings as cfg
                lines.append(f"\nBackground check: {'BẬT' if cfg.BACKGROUND_CHECK_ANDROID else 'TẮT'}")
                lines.append(f"Interval: {cfg.CHECK_INTERVAL_MINUTES} phút")
            except Exception:
                import logging as _fb_log
                _fb_log.getLogger(__name__).debug("Ignored exception", exc_info=True)

            self._debug_mobile_text.value = "\n".join(lines)
            self._debug_mobile_text.color = C.TEXT_PRIMARY
        except Exception as ex:
            self._debug_mobile_text.value = f"Lỗi kiểm tra pin: {ex}"
            self._debug_mobile_text.color = C.CRITICAL
        self._debug_mobile_text.update()

    def _do_mock_multi_notif(self):
        """Send 3 mock notifications in sequence to test batching."""
        async def _send():
            try:
                notifier = getattr(self._orchestrator, 'notifier', None)
                mobile_n = next(
                    (
                        n
                        for n in getattr(notifier, 'notifiers', [])
                        if hasattr(n, 'backend_name')
                    ),
                    None,
                ) if notifier else None
                if not mobile_n:
                    self._debug_mobile_text.value = "⚠️ Không tìm thấy MobileNotifier"
                    self._debug_mobile_text.color = C.WARNING
                else:
                    mock_data = [
                        {"title": "📝 Bài tập Lập trình", "course_name": "Lập trình Python", "remaining": "2 giờ"},
                        {"title": "📋 Quiz Cơ sở dữ liệu", "course_name": "Cơ sở dữ liệu", "remaining": "1 ngày"},
                        {"title": "✋ Điểm danh Toán rời rạc", "course_name": "Toán rời rạc", "remaining": "30 phút"},
                    ]
                    result = await mobile_n.notify(mock_data)
                    self._debug_mobile_text.value = f"Multi-notif (x3): {'✅ Đã gửi' if result else '❌ Thất bại'}\n" + "\n".join(
                        [f"  • {m['title']} - Còn {m['remaining']}" for m in mock_data]
                    )
                    self._debug_mobile_text.color = C.SAFE if result else C.CRITICAL
            except Exception as ex:
                self._debug_mobile_text.value = f"Lỗi multi-notif: {ex}"
                self._debug_mobile_text.color = C.CRITICAL
            self._debug_mobile_text.update()
        self._page.run_task(_send)

    # Update checker
    def _handle_check_update(self, _event):
        if not self._get_distribution_profile().supports_github_self_update:
            return
        if self._on_check_update:
            self._on_check_update()

    def _do_force_check_update(self):
        """Force check for app updates."""
        if not self._get_distribution_profile().supports_github_self_update:
            return
        debug_text = getattr(self, "_debug_update_text", None)
        if debug_text is not None:
            debug_text.value = "Đang kiểm tra cập nhật..."
            debug_text.color = C.TEXT_SECONDARY
            try:
                debug_text.update()
            except Exception:
                logging.getLogger(__name__).debug(
                    "Debug update text refresh skipped", exc_info=True
                )
        if self._on_check_update:
            self._on_check_update()
            return
        import threading

        def _worker():
            try:
                from core.update_checker import check_for_update
                has_update, version, url, asset = check_for_update(APP_VERSION)
                if has_update:
                    result = f"Phiên bản mới: v{version}\nURL: {url}\nAsset: {asset or 'N/A'}"
                    color = C.ACCENT
                else:
                    result = f"Đang dùng phiên bản mới nhất (v{APP_VERSION})."
                    color = C.SAFE
            except Exception as ex:
                result = f"Lỗi kiểm tra: {ex}"
                color = C.CRITICAL

            def _apply_upd():
                self._debug_update_text.value = result
                self._debug_update_text.color = color
                try:
                    self._debug_update_text.update()
                except Exception:
                    import logging as _fb_log
                    _fb_log.getLogger(__name__).debug("Ignored exception", exc_info=True)

            self._marshal_ui(_apply_upd)

        threading.Thread(target=_worker, daemon=True, name="debug-update").start()

    # Broadcast all channels
    def _do_test_broadcast(self):
        """Send mock notification to ALL registered channels simultaneously."""
        if self._block_external_test_in_demo_mode():
            return
        t = getattr(self, '_mock_type_drp', ft.Dropdown(value='critical')).value
        sent = []
        if self._on_test_tray and not _pu.IS_MOBILE:
            try:
                self._on_test_tray(t); sent.append("Windows Tray")
            except Exception:
                import logging as _fb_log
                _fb_log.getLogger(__name__).debug("Ignored exception", exc_info=True)
        if hasattr(self, '_on_test_mobile') and self._on_test_mobile and _pu.IS_MOBILE:
            try:
                self._on_test_mobile(t); sent.append("Mobile")
            except Exception:
                import logging as _fb_log
                _fb_log.getLogger(__name__).debug("Ignored exception", exc_info=True)
        for name, cb in [("Telegram", "_on_test_tele"), ("Discord", "_on_test_discord"), ("Gmail", "_on_test_mail")]:
            fn = getattr(self, cb, None)
            if fn:
                try:
                    fn(t); sent.append(name)
                except Exception:
                    import logging as _fb_log
                    _fb_log.getLogger(__name__).debug("Ignored exception", exc_info=True)
        self._debug_info_text.value = f"Broadcast [{t}] tới: {', '.join(sent) or 'Không có kênh nào'}"
        self._debug_info_text.color = C.SAFE if sent else C.WARNING
        self._safe_update(self._debug_info_text)

    # Network latency test
    def _do_test_latency(self):
        """Ping Moodle server and measure response time."""
        if is_demo_account(settings.UTH_USERNAME):
            self._debug_info_text.value = (
                "Phiên xem thử (Demo) sử dụng dữ liệu mẫu ngoại tuyến · "
                "Bỏ qua ping máy chủ Moodle."
            )
            self._debug_info_text.color = C.SAFE
            self._safe_update(self._debug_info_text)
            return
        import threading
        self._debug_info_text.value = "Đang ping Moodle..."
        self._debug_info_text.color = C.TEXT_SECONDARY
        self._safe_update(self._debug_info_text)

        def _ping():
            import time, urllib.request
            url = settings.MOODLE_BASE_URL.rstrip("/")
            results = []
            for _ in range(3):
                try:
                    start = time.perf_counter()
                    req = urllib.request.Request(url, method="HEAD")
                    req.add_header("User-Agent", "UTHelper/ping")
                    urllib.request.urlopen(req, timeout=10)
                    results.append((time.perf_counter() - start) * 1000)
                except Exception:
                    results.append(None)

            valid = [r for r in results if r is not None]
            if valid:
                avg = sum(valid) / len(valid)
                detail = " | ".join([f"{r:.0f}ms" if r else "FAIL" for r in results])
                result = f"Ping {url}\n{detail}\nTB: {avg:.0f}ms ({len(valid)}/3 OK)"
                color = C.SAFE if avg < 1000 else C.WARNING
            else:
                result = f"Không thể kết nối {url}"
                color = C.CRITICAL
            def _apply_ping():
                self._debug_info_text.value = result
                self._debug_info_text.color = color
                try:
                    self._debug_info_text.update()
                except Exception:
                    pass

            self._marshal_ui(_apply_ping)

        threading.Thread(target=_ping, daemon=True, name="debug-ping").start()

    # Show registered notifiers
    def _do_show_notifiers(self):
        """Show all registered notification channels and their status."""
        try:
            mgr = getattr(self._orchestrator, 'notifier', None)
            if not mgr or not hasattr(mgr, 'notifiers'):
                self._debug_info_text.value = "NotificationManager chưa khởi tạo."
                self._debug_info_text.color = C.WARNING
            else:
                ns = mgr.notifiers
                if not ns:
                    lines = ["Không có notifier nào đăng ký."]
                else:
                    lines = [f"{len(ns)} kênh đã đăng ký:"]
                    for i, n in enumerate(ns, 1):
                        cls = n.__class__.__name__
                        extra = f" ({n.backend_name})" if hasattr(n, 'backend_name') else ""
                        lines.append(f"  {i}. {cls}{extra}")
                self._debug_info_text.value = "\n".join(lines)
                self._debug_info_text.color = C.SAFE if ns else C.WARNING
        except Exception as ex:
            self._debug_info_text.value = f"Lỗi: {ex}"
            self._debug_info_text.color = C.CRITICAL
        self._debug_info_text.update()

    # DND status check
    def _do_check_dnd(self):
        """Check current Do Not Disturb status."""
        from datetime import datetime
        now = datetime.now()
        enabled = settings.NOTIFY_DND_ENABLE
        s, e = settings.NOTIFY_DND_START, settings.NOTIFY_DND_END
        h = now.hour
        if not enabled:
            is_active = False
        elif s == e:
            is_active = True
        elif s > e:
            is_active = h >= s or h < e
        else:
            is_active = s <= h < e

        lines = [
            f"DND: {'BẬT' if enabled else 'TẮT'}",
            f"Khung giờ: {s}:00 – {e}:00",
            f"Hiện tại: {now.strftime('%H:%M')}",
            f"Trạng thái: {'ĐANG IM LẶNG' if (enabled and is_active) else 'Bình thường'}",
        ]
        self._debug_info_text.value = "\n".join(lines)
        self._debug_info_text.color = C.WARNING if (enabled and is_active) else C.SAFE
        self._debug_info_text.update()

    # Cache statistics
    def _do_show_cache_stats(self):
        """Show cache sizes and statistics."""
        import os
        from pathlib import Path
        from config import _USER_DATA_DIR
        from core.courses.preview_cache import PreviewFileCache
        from core.safe_file_io import SafeFileIO

        def _safe_file_size(p: Path) -> int:
            try:
                return p.stat().st_size
            except OSError:
                return 0

        stats = []
        for label, pattern in [
            ("Cache thông báo", "notifications_cache*.json"),
            ("Lịch sử thông báo", "notification_history.json"),
            ("Cache offline", "activities_cache*.json"),
        ]:
            matched = sorted(p for p in _USER_DATA_DIR.glob(pattern) if p.is_file())
            if matched:
                total_size = sum(_safe_file_size(p) for p in matched)
                total_count = 0
                count_ok = True
                for path in matched:
                    try:
                        data = SafeFileIO.read_json_safe(path, dict)
                        if isinstance(data, dict):
                            acts = data.get("activities")
                            total_count += len(acts) if isinstance(acts, list) else len(data)
                        elif isinstance(data, list):
                            total_count += len(data)
                        else:
                            count_ok = False
                    except Exception:
                        count_ok = False
                if len(matched) == 1 and count_ok:
                    stats.append(f"{label}: {total_count} mục ({total_size:,} B)")
                elif count_ok:
                    stats.append(
                        f"{label}: {len(matched)} tệp · {total_count} mục ({total_size:,} B)"
                    )
                else:
                    stats.append(f"{label}: {len(matched)} tệp ({total_size:,} B)")
            else:
                stats.append(f"{label}: trống")

        preview_cache = PreviewFileCache(cache_dir=_USER_DATA_DIR / "preview_cache")
        preview_files = [
            p
            for p in preview_cache.cache_dir.rglob("*")
            if p.is_file() and not p.name.startswith(".tmp.")
        ]
        if preview_files:
            preview_size = sum(_safe_file_size(p) for p in preview_files)
            stats.append(
                f"Cache xem trước tài liệu: {len(preview_files)} tệp ({preview_size:,} B)"
            )
        else:
            stats.append("Cache xem trước tài liệu: trống")

        course_cache_files: list[Path] = []
        seen_course_paths: set[Path] = set()
        for pattern in ("courses_catalog_*.json", "course_tree_*.json", "courses_cache_*.json"):
            for p in _USER_DATA_DIR.glob(pattern):
                if p.is_file() and p not in seen_course_paths:
                    seen_course_paths.add(p)
                    course_cache_files.append(p)
        if course_cache_files:
            course_size = sum(_safe_file_size(p) for p in course_cache_files)
            stats.append(
                f"Cache môn học: {len(course_cache_files)} tệp ({course_size:,} B)"
            )
        else:
            stats.append("Cache môn học: trống")

        detail = self._orchestrator.get_cached_details_snapshot() if hasattr(self._orchestrator, 'get_cached_details_snapshot') else {}
        stats.append(f"Detail cache (RAM): {len(detail)} mục")
        sp = _USER_DATA_DIR / "settings.json"
        if sp.exists():
            stats.append(f"Settings: {os.path.getsize(str(sp)):,} B")
        self._debug_cache_stats.value = "\n".join(stats)
        self._debug_cache_stats.color = C.TEXT_PRIMARY
        try:
            self._debug_cache_stats.update()
        except Exception:
            pass

    # Force data refresh
    def _do_force_refresh(self):
        """Trigger immediate data reload from Moodle."""
        async def _refresh():
            self._debug_info_text.value = "Đang tải lại dữ liệu..."
            self._debug_info_text.color = C.TEXT_SECONDARY
            self._debug_info_text.update()
            try:
                import time
                start = time.perf_counter()
                acts = await self._orchestrator.get_latest_activities_async()
                elapsed = time.perf_counter() - start
                self._debug_info_text.value = f"Tải xong {len(acts) if acts else 0} hoạt động trong {elapsed:.1f}s"
                self._debug_info_text.color = C.SAFE
            except Exception as ex:
                self._debug_info_text.value = f"Lỗi: {ex}"
                self._debug_info_text.color = C.CRITICAL
            self._debug_info_text.update()
        self._page.run_task(_refresh)

    # Reset settings
    def _do_reset_settings(self):
        """Reset all settings to factory defaults (with confirmation dialog)."""
        async def _confirm():
            confirmed = [False]
            def _yes(e):
                confirmed[0] = True; dlg.open = False; self._page.update()
            def _no(e):
                dlg.open = False; self._page.update()

            dlg = ft.AlertDialog(
                modal=True,
                title=ft.Text("Xác nhận Reset"),
                content=ft.Text("Đặt lại TẤT CẢ cài đặt về mặc định?\nThao tác không thể hoàn tác."),
                actions=[
                    ft.TextButton("Hủy", on_click=_no),
                    ft.TextButton("Reset", on_click=_yes, style=ft.ButtonStyle(color=C.CRITICAL)),
                ],
            )
            self._page.overlay.append(dlg)
            dlg.open = True
            self._page.update()

            import asyncio
            for _ in range(300):
                await asyncio.sleep(0.1)
                if not dlg.open:
                    break
            if dlg in self._page.overlay:
                self._page.overlay.remove(dlg)

            if confirmed[0]:
                try:
                    from config import _USER_DATA_DIR, clear_persisted_secrets
                    import os
                    clear_persisted_secrets()
                    sp = _USER_DATA_DIR / "settings.json"
                    if sp.exists():
                        os.remove(str(sp))
                    await SettingsView._notify_analytics_reset_async(self)
                    self._debug_info_text.value = "Settings đã reset. Khởi động lại app để áp dụng."
                    self._debug_info_text.color = C.SAFE
                except Exception as ex:
                    self._debug_info_text.value = f"Lỗi reset: {ex}"
                    self._debug_info_text.color = C.CRITICAL
                try:
                    self._debug_info_text.update()
                except Exception:
                    pass
        self._page.run_task(_confirm)

    def _sync_autostart_dependency(self):
        """Keep the visibility preference scoped to an enabled autostart state."""
        enabled = bool(self._sw_start_with_windows.value)
        self._sw_start_minimized.disabled = not enabled
        if hasattr(self, "_sw_start_minimized_container"):
            self._sw_start_minimized_container.visible = enabled

    def _on_autostart_toggle(self, _event):
        self._sync_autostart_dependency()
        self._autostart_status.value = ""
        self._autostart_status.visible = False
        if hasattr(self, "_on_form_field_change"):
            self._on_form_field_change()
        try:
            if hasattr(self, "_sw_start_minimized_container"):
                self._sw_start_minimized_container.update()
            self._sw_start_minimized.update()
            self._autostart_status.update()
        except Exception:
            logging.getLogger(__name__).debug(
                "Autostart controls are not mounted yet", exc_info=True
            )

    def _apply_autostart_ui(self, result):
        self._sw_start_with_windows.value = result.enabled
        self._sw_start_with_windows.disabled = not result.editable
        self._sync_autostart_dependency()
        self._autostart_status.value = result.message
        self._autostart_status.color = C.SAFE if result.success else C.WARNING
        self._autostart_status.visible = bool(result.message)

    async def _load_autostart_state(
        self, generation: int
    ) -> AutostartUiState | None:
        if self._autostart_coordinator is None:
            return None
        try:
            result = await asyncio.wait_for(
                self._autostart_coordinator.load(), timeout=2.0
            )
        except asyncio.TimeoutError:
            result = AutostartUiState(
                enabled=False,
                editable=False,
                success=False,
                message=(
                    "Không thể xác nhận trạng thái Khởi động cùng Windows. "
                    "Vui lòng thử lại."
                ),
                confirmed=False,
            )
        except Exception:
            # Keep this diagnostic deliberately free of adapter/native error text.
            logging.getLogger(__name__).warning(
                "settings_autostart_load_failed"
            )
            result = AutostartUiState(
                enabled=False,
                editable=False,
                success=False,
                message=(
                    "Không thể xác nhận trạng thái Khởi động cùng Windows. "
                    "Vui lòng thử lại."
                ),
                confirmed=False,
            )
        if generation != self._load_generation:
            return None
        return result

    def _capture_form_snapshot(self) -> SettingsFormSnapshot:
        """Map controls to the canonical form model in exactly one place."""
        raw_username = self._username_field.value
        normalized_username = (
            normalize_demo_username(raw_username)
            if is_demo_account(raw_username)
            else raw_username
        )
        return SettingsFormSnapshot.from_form_values(
            {
                "theme": self._selected_theme,
                "color_critical": self._c_tb_critical.value,
                "color_warning": self._c_tb_warning.value,
                "color_safe": self._c_tb_safe.value,
                "color_quiz": self._c_tb_quiz.value,
                "color_assignment": self._c_tb_ass.value,
                "color_attendance": self._c_tb_att.value,
                "color_open": self._c_tb_open.value,
                "color_other": self._c_tb_other.value,
                "uth_username": normalized_username,
                "uth_password": self._password_field.value,
                "always_on_top": self._sw_always_on_top.value,
                "include_submitted": self._sw_submitted.value,
                "include_graded": self._sw_graded.value,
                "start_with_windows": self._sw_start_with_windows.value,
                "start_minimized": self._sw_start_minimized.value,
                "minimize_to_tray": self._sw_minimize_to_tray.value,
                "auto_update_enabled": self._sw_auto_update.value,
                "crash_reporting_consent": self._dd_crash_reporting_consent.value,
                "analytics_consent": (
                    self._dd_analytics_consent.value
                    if hasattr(self, "_dd_analytics_consent")
                    else "enabled"
                ),
                "background_check_android": self._sw_bg_check.value,
                "enable_gmail": self._sw_email.value,
                "gmail_address": self._gmail_addr_field.value,
                "gmail_app_password": self._gmail_pw_field.value,
                "enable_discord": self._sw_discord.value,
                "discord_webhook_url": self._discord_wh_field.value,
                "enable_telegram": self._sw_telegram.value,
                "telegram_bot_token": self._tel_token_field.value,
                "telegram_chat_id": self._tel_chat_field.value,
                "debug_mode": self._sw_debug.value,
                "check_interval_minutes": self._interval_field.value,
                "fetch_months": self._fetch_months_field.value,
                "urgency_critical_hours": self._critical_hours_field.value,
                "urgency_warning_hours": self._warning_hours_field.value,
                "opening_soon_hours": self._opening_soon_hours_field.value,
                "prefetch_workers": self._workers_field.value,
                "notify_dnd_enable": self._sw_dnd_enable.value,
                "notify_dnd_start": self._dnd_start_field.value,
                "notify_dnd_end": self._dnd_end_field.value,
                "notify_ignore_submitted": self._sw_ignore_sub.value,
                "notification_profile": self._current_profile,
                "notify_types": [
                    key for key, control in self._notify_type_checks.items()
                    if control.value
                ],
                "notify_milestones_minutes": self._milestones_field.value,
                "notify_class_schedule_enabled": self._sw_class_schedule.value,
                "notify_class_schedule_lead_hours": self._class_schedule_lead_field.value,
                "notify_muted_courses": self._muted_courses_field.value,
            }
        )

    def _apply_snapshot_to_controls(self, snapshot: SettingsFormSnapshot) -> None:
        """Map the canonical form model to controls and all derived UI state."""
        self._selected_theme = snapshot.theme
        self._c_tb_critical.value = snapshot.color_critical
        self._c_tb_warning.value = snapshot.color_warning
        self._c_tb_safe.value = snapshot.color_safe
        self._c_tb_quiz.value = snapshot.color_quiz
        self._c_tb_ass.value = snapshot.color_assignment
        self._c_tb_att.value = snapshot.color_attendance
        self._c_tb_open.value = snapshot.color_open
        self._c_tb_other.value = snapshot.color_other
        SettingsView._sync_color_swatch_boxes(self)
        self._username_field.value = snapshot.uth_username
        self._password_field.value = snapshot.uth_password
        refresh_demo_account_banner(self, snapshot.uth_username)
        self._sw_always_on_top.value = snapshot.always_on_top
        self._sw_submitted.value = snapshot.include_submitted
        self._sw_graded.value = snapshot.include_graded
        self._sw_start_with_windows.value = snapshot.start_with_windows
        self._sw_start_minimized.value = snapshot.start_minimized
        self._sw_minimize_to_tray.value = snapshot.minimize_to_tray
        self._sw_auto_update.value = snapshot.auto_update_enabled
        if snapshot.crash_reporting_consent == "not_asked":
            dd_options = getattr(self._dd_crash_reporting_consent, "options", None)
            if isinstance(dd_options, list) and not any(
                getattr(opt, "key", None) == "not_asked" for opt in dd_options
            ):
                dd_options.insert(
                    0,
                    ft.dropdown.Option("not_asked", "Chưa chọn (đang tắt)"),
                )
        self._dd_crash_reporting_consent.value = snapshot.crash_reporting_consent
        dd_analytics = getattr(self, "_dd_analytics_consent", None)
        if dd_analytics is not None:
            if snapshot.analytics_consent == "not_asked":
                dd_analytics_options = getattr(dd_analytics, "options", None)
                if isinstance(dd_analytics_options, list) and not any(
                    getattr(opt, "key", None) == "not_asked"
                    for opt in dd_analytics_options
                ):
                    dd_analytics_options.insert(
                        0,
                        ft.dropdown.Option("not_asked", "Chưa chọn (đang tắt)"),
                    )
            dd_analytics.value = snapshot.analytics_consent
        self._sw_bg_check.value = snapshot.background_check_android
        self._sw_email.value = snapshot.enable_gmail
        self._gmail_addr_field.value = snapshot.gmail_address
        self._gmail_pw_field.value = snapshot.gmail_app_password
        self._sw_discord.value = snapshot.enable_discord
        self._discord_wh_field.value = snapshot.discord_webhook_url
        self._sw_telegram.value = snapshot.enable_telegram
        self._tel_token_field.value = snapshot.telegram_bot_token
        self._tel_chat_field.value = snapshot.telegram_chat_id
        self._sw_debug.value = snapshot.debug_mode
        self._interval_field.value = str(snapshot.check_interval_minutes)
        self._fetch_months_field.value = str(snapshot.fetch_months)
        self._critical_hours_field.value = str(snapshot.urgency_critical_hours)
        self._warning_hours_field.value = str(snapshot.urgency_warning_hours)
        self._opening_soon_hours_field.value = str(snapshot.opening_soon_hours)
        self._workers_field.value = str(snapshot.prefetch_workers)
        self._sw_dnd_enable.value = snapshot.notify_dnd_enable
        self._dnd_start_field.value = str(snapshot.notify_dnd_start)
        self._dnd_end_field.value = str(snapshot.notify_dnd_end)
        self._sw_ignore_sub.value = snapshot.notify_ignore_submitted
        self._current_profile = snapshot.notification_profile
        for key, control in self._notify_type_checks.items():
            control.value = key in snapshot.notify_types
        self._milestones_field.value = ", ".join(
            str(value) for value in snapshot.notify_milestones_minutes
        )
        for minutes, chip in self._milestone_chips.items():
            chip.selected = minutes in snapshot.notify_milestones_minutes
            chip.selected_color = C.ACCENT
            chip.bgcolor = C.SURFACE
            chip.check_color = C.ON_ACCENT
            lbl = getattr(chip, "label", None)
            if lbl and hasattr(lbl, "color"):
                lbl.color = C.ON_ACCENT if getattr(chip, "selected", False) else C.TEXT_PRIMARY
        active_count = sum(
            minutes in snapshot.notify_milestones_minutes
            for minutes in self._milestone_chips
        )
        self._milestone_summary.value = (
            f"Bạn sẽ nhận {active_count} lần nhắc cho mỗi deadline"
            if active_count else "Không có mốc nhắc nhở nào"
        )
        self._sw_class_schedule.value = snapshot.notify_class_schedule_enabled
        for hours, chip in self._class_schedule_lead_chips.items():
            chip.selected = hours in snapshot.notify_class_schedule_lead_hours
            chip.selected_color = C.ACCENT
            chip.bgcolor = C.SURFACE
            chip.check_color = C.ON_ACCENT
            label = getattr(chip, "label", None)
            if label is not None and hasattr(label, "color"):
                label.color = C.ON_ACCENT if chip.selected else C.TEXT_PRIMARY
        self._class_schedule_lead_field.value = ", ".join(
            str(hours) for hours in snapshot.notify_class_schedule_lead_hours
        )
        self._muted_courses_field.value = ", ".join(snapshot.notify_muted_courses)
        for key, card in self._profile_cards.items():
            selected = key == snapshot.notification_profile
            card.border = (
                ft.Border.all(2, C.ACCENT)
                if selected
                else ft.Border.all(1, C.BORDER)
            )
            card.bgcolor = (
                ft.Colors.with_opacity(0.08, C.ACCENT)
                if selected
                else C.SURFACE
            )

        self._rebuild_theme_cards()
        self._sync_autostart_dependency()
        self._toggle_bg_check_ui()
        self._toggle_integration_ui()
        self._toggle_telegram_ui()
        self._toggle_debug_ui()
        self._update_profile_summary()
        self._update_dnd_summary()
        if hasattr(self, "_muted_count_text"):
            self._muted_count_text.value = f"{len(snapshot.notify_muted_courses)} môn"
        from gui.components.settings.urgency_section import validate_urgency_thresholds
        validate_urgency_thresholds(self)
        if hasattr(self, "_update_save_button_state") and callable(getattr(self, "_update_save_button_state")):
            self._update_save_button_state()

    def _persist_snapshot_to_settings(self, snapshot: SettingsFormSnapshot) -> bool:
        """Persist a complete snapshot and restore in-memory state on failure."""
        previous = SettingsFormSnapshot.from_settings(settings)
        had_ws_token_username = hasattr(settings, "MOODLE_WS_TOKEN_USERNAME")
        previous_provenance = {
            "UTH_CREDENTIALS_ORIGIN": getattr(settings, "UTH_CREDENTIALS_ORIGIN", ""),
            "MOODLE_WS_TOKEN": getattr(settings, "MOODLE_WS_TOKEN", ""),
            "MOODLE_WS_TOKEN_ORIGIN": getattr(settings, "MOODLE_WS_TOKEN_ORIGIN", ""),
        }
        if had_ws_token_username:
            previous_provenance["MOODLE_WS_TOKEN_USERNAME"] = getattr(
                settings, "MOODLE_WS_TOKEN_USERNAME", ""
            )
        credentials_changed = (
            snapshot.uth_username != previous.uth_username
            or snapshot.uth_password != previous.uth_password
        )
        for name, value in snapshot.to_settings_values().items():
            setattr(settings, name, value)
        if credentials_changed:
            settings.UTH_CREDENTIALS_ORIGIN = ""
            settings.MOODLE_WS_TOKEN = ""
            settings.MOODLE_WS_TOKEN_ORIGIN = ""
            if had_ws_token_username:
                settings.MOODLE_WS_TOKEN_USERNAME = ""
        try:
            if save_settings():
                return True
        except Exception:
            logging.getLogger(__name__).warning(
                "Settings persistence raised unexpectedly", exc_info=True
            )
        for name, value in previous.to_settings_values().items():
            setattr(settings, name, value)
        for name, value in previous_provenance.items():
            setattr(settings, name, value)
        return False

    async def load_current_settings(self) -> None:
        self._load_generation += 1
        generation = self._load_generation
        self._loading = True
        snapshot = SettingsFormSnapshot.from_settings(settings)
        try:
            self._collapse_setting_groups()
            if hasattr(self, "_view_switcher") and hasattr(self, "_hub_container"):
                set_switcher_content(self._view_switcher, self._hub_container)
                self._current_screen = "hub"
                self._active_category_id = None

            self._test_login_status.value = ""
            if hasattr(self, "_test_login_status_icon"):
                self._test_login_status_icon.visible = False
            self._test_login_btn.text = "Kiểm tra kết nối"
            self._test_login_btn.icon = ft.Icons.WIFI_FIND_ROUNDED
            self._test_loading_bar.visible = False
            if hasattr(self, '_unsaved_dot'):
                self._unsaved_dot.visible = False

            self._original_theme = snapshot.theme
            self._apply_snapshot_to_controls(snapshot)
            if getattr(self, "_rendered_palette", None) != semantic_palette():
                self._refresh_section_colors()

            self._known_courses = set()
            if hasattr(self, '_orchestrator'):
                cache = (
                    self._orchestrator.get_cached_details_snapshot()
                    if hasattr(self._orchestrator, "get_cached_details_snapshot")
                    else getattr(self._orchestrator, "_detail_cache", {})
                )
                for cached in cache.values():
                    course = cached.get('course')
                    if course:
                        from gui.core.utils import clean_course_name
                        course_name = clean_course_name(course)
                        if course_name:
                            self._known_courses.add(course_name)
            self._update_drp_options()

            self._save_status.value = ""
            self._baseline_snapshot = snapshot
            if hasattr(self, "_update_save_button_state") and callable(getattr(self, "_update_save_button_state")):
                self._update_save_button_state()
            if self._autostart_coordinator is not None:
                self._sw_start_with_windows.disabled = True
                self._autostart_status.value = "Đang kiểm tra trạng thái Windows..."
                self._autostart_status.color = C.TEXT_SECONDARY
                self._autostart_status.visible = True
            else:
                self._autostart_status.value = ""
                self._autostart_status.visible = False
            self.update()

            autostart = await self._load_autostart_state(generation)
            if generation != self._load_generation:
                return

            if autostart is not None:
                display_state = autostart
                if autostart.confirmed:
                    self._baseline_snapshot = replace(
                        snapshot,
                        start_with_windows=autostart.enabled,
                    )
                else:
                    display_state = replace(
                        autostart,
                        enabled=snapshot.start_with_windows,
                    )
                self._apply_autostart_ui(display_state)
                self.update()
        finally:
            if generation == self._load_generation:
                self._loading = False

    def cancel_pending_load(self) -> None:
        self._load_generation += 1
        self._loading = False

    def has_changes(self):
        if self._baseline_snapshot is None:
            return False
        try:
            return self._capture_form_snapshot() != self._baseline_snapshot
        except ValueError:
            # Invalid form input is necessarily unsaved. Do not include supplied
            # values in diagnostics; Back must still offer the safe discard path.
            return True

    def _discard_and_close(self, on_closed=None) -> None:
        """Restore the complete persisted baseline before closing Settings."""
        if self._baseline_snapshot is not None:
            baseline = self._baseline_snapshot
            self._apply_snapshot_to_controls(baseline)
            self._original_theme = baseline.theme
            apply_theme(baseline.theme)
            from gui.core.theme import set_page_theme

            set_page_theme(self._page, theme_name=baseline.theme)
            if self._on_theme_preview:
                self._on_theme_preview()
            if hasattr(self, "_unsaved_dot"):
                self._unsaved_dot.visible = False
            if hasattr(self, "_save_status"):
                self._save_status.value = ""
            if hasattr(self, "_update_save_button_state") and callable(
                getattr(self, "_update_save_button_state")
            ):
                self._update_save_button_state()
            self.update()
        close_cb = on_closed if callable(on_closed) else self._on_close_cb
        close_cb()

    async def request_close(self, on_closed=None) -> None:
        """Guard leaving Settings (Back button or tab switch) when unsaved edits exist."""
        await SettingsView._handle_back(self, None, on_closed=on_closed)

    async def _handle_back(self, e, on_closed=None):
        import logging
        _log = logging.getLogger("settings.dialog")
        _log.debug(
            "Settings Back requested; screen=%s has_changes=%s",
            getattr(self, "_current_screen", "hub"),
            self.has_changes(),
        )
        if on_closed is None and getattr(self, "_current_screen", "hub") != "hub":
            self._navigate_to_hub()
            return
        close_cb = on_closed if callable(on_closed) else self._on_close_cb
        if self._loading and not self.has_changes():
            self.cancel_pending_load()
            close_cb()
            return
        if self.has_changes():
            def close_dlg(e):
                _log.debug("Settings discard dialog cancelled")
                self._page.pop_dialog()
                self._page.update()

            def discard_and_close(e):
                _log.debug("Settings changes discarded")
                self._page.pop_dialog()
                if on_closed is None:
                    self._discard_and_close()
                else:
                    SettingsView._discard_and_close(self, on_closed=on_closed)

            def save_and_close(e):
                _log.debug("Settings save requested from Back dialog")
                self._page.pop_dialog()
                if on_closed is None:
                    self._page.run_task(self._save_and_close_if_valid, e)
                else:
                    self._page.run_task(
                        SettingsView._save_and_close_if_valid,
                        self,
                        e,
                        on_closed,
                    )

            confirm_dlg = ft.AlertDialog(
                title=ft.Row(controls=[
                    ft.Icon(ft.Icons.WARNING_AMBER_ROUNDED, size=20, color=C.WARNING),
                    ft.Text("Chưa lưu cài đặt", size=16, weight=ft.FontWeight.BOLD, color=C.TEXT_PRIMARY),
                ], spacing=8),
                content=ft.Text("Bạn có thay đổi chưa lưu. Bạn muốn lưu lại không?",
                                size=13, color=C.TEXT_SECONDARY),
                actions=[
                    ft.TextButton("Hủy", on_click=close_dlg,
                                  style=ft.ButtonStyle(color=C.TEXT_SECONDARY)),
                    ft.TextButton("Bỏ thay đổi", on_click=discard_and_close,
                                  style=ft.ButtonStyle(color=C.CRITICAL)),
                    ft.TextButton("Lưu", on_click=save_and_close,
                                  style=ft.ButtonStyle(color=C.ACCENT)),
                ],
                actions_alignment=ft.MainAxisAlignment.END,
                shape=ft.RoundedRectangleBorder(radius=12),
                bgcolor=C.BG,
            )
            self._page.show_dialog(confirm_dlg)
            _log.debug("Settings discard dialog opened")
        else:
            close_cb()

    async def _save_and_close_if_valid(self, e, on_closed=None) -> bool:
        """Close Settings only after validation and persistence succeed."""
        if not await self._save(e):
            return False
        close_cb = on_closed if callable(on_closed) else self._on_close_cb
        close_cb()
        return True

    async def _save(self, e) -> bool:
        if getattr(self, "_saving", False):
            return False

        from gui.components.settings.urgency_section import validate_urgency_thresholds
        if not validate_urgency_thresholds(self):
            self._save_status.value = "Lỗi: Ngưỡng 'Sắp tới' phải lớn hơn ngưỡng 'Cấp bách'."
            self._save_status.color = C.CRITICAL
            self.update()
            return False

        self._saving = True
        if hasattr(self, "_update_save_button_state") and callable(getattr(self, "_update_save_button_state")):
            self._update_save_button_state()
        try:
            self.update()
        except Exception:
            pass

        try:
            requested = self._capture_form_snapshot()
            baseline = self._baseline_snapshot
            if baseline is None:
                raise RuntimeError("Settings baseline is unavailable")

            persisted = requested
            autostart_ok = True
            autostart_may_need_compensation = False
            if (
                not _pu.IS_MOBILE
                and requested.start_with_windows != baseline.start_with_windows
            ):
                mutation_attempted = self._autostart_coordinator is not None
                mutation_uncertain = False
                compensation_attempted = False
                if self._autostart_coordinator is None:
                    result = AutostartUiState(
                        enabled=baseline.start_with_windows,
                        editable=False,
                        success=False,
                        message="Khởi động cùng Windows không khả dụng.",
                        confirmed=False,
                    )
                else:
                    try:
                        result = await asyncio.wait_for(
                            self._autostart_coordinator.change(
                                requested.start_with_windows
                            ),
                            timeout=2.0,
                        )
                    except asyncio.TimeoutError:
                        mutation_uncertain = True
                        result = AutostartUiState(
                            enabled=baseline.start_with_windows,
                            editable=False,
                            success=False,
                            message=(
                                "Thay đổi Khởi động cùng Windows đã quá thời gian. "
                                "Chưa thể xác nhận trạng thái; vui lòng thử lại."
                            ),
                            confirmed=False,
                        )
                    except Exception:
                        mutation_uncertain = True
                        logging.getLogger(__name__).warning(
                            "settings_autostart_change_failed"
                        )
                        result = AutostartUiState(
                            enabled=baseline.start_with_windows,
                            editable=False,
                            success=False,
                            message=(
                                "Không thể xác nhận thay đổi Khởi động cùng "
                                "Windows; vui lòng thử lại."
                            ),
                            confirmed=False,
                        )

                    if not result.confirmed:
                        mutation_uncertain = True
                        uncertainty_warning = result.message or (
                            "Không thể xác nhận thay đổi Khởi động cùng "
                            "Windows; vui lòng thử lại."
                        )
                        try:
                            readback = await asyncio.wait_for(
                                self._autostart_coordinator.load(),
                                timeout=2.0,
                            )
                        except asyncio.TimeoutError:
                            readback = AutostartUiState(
                                enabled=baseline.start_with_windows,
                                editable=False,
                                success=False,
                                message=uncertainty_warning,
                                confirmed=False,
                            )
                        except Exception:
                            logging.getLogger(__name__).warning(
                                "settings_autostart_readback_failed"
                            )
                            readback = AutostartUiState(
                                enabled=baseline.start_with_windows,
                                editable=False,
                                success=False,
                                message=uncertainty_warning,
                                confirmed=False,
                            )

                        if (
                            readback.confirmed
                            and readback.enabled == requested.start_with_windows
                        ):
                            result = readback
                            mutation_uncertain = False
                        else:
                            compensation_attempted = True
                            try:
                                compensation = await asyncio.wait_for(
                                    self._autostart_coordinator.change(
                                        baseline.start_with_windows
                                    ),
                                    timeout=2.0,
                                )
                            except asyncio.TimeoutError:
                                compensation = AutostartUiState(
                                    enabled=baseline.start_with_windows,
                                    editable=False,
                                    success=False,
                                    message="",
                                    confirmed=False,
                                )
                            except Exception:
                                logging.getLogger(__name__).warning(
                                    "settings_autostart_compensation_failed"
                                )
                                compensation = AutostartUiState(
                                    enabled=baseline.start_with_windows,
                                    editable=False,
                                    success=False,
                                    message="",
                                    confirmed=False,
                                )

                            mutation_uncertain = not compensation.confirmed
                            if compensation.confirmed:
                                result = replace(
                                    compensation,
                                    success=False,
                                    message=uncertainty_warning,
                                )
                            else:
                                result = AutostartUiState(
                                    enabled=baseline.start_with_windows,
                                    editable=False,
                                    success=False,
                                    message=(
                                        f"{uncertainty_warning} Không thể xác "
                                        "nhận trạng thái sau khôi phục; vui lòng "
                                        "thử lại."
                                    ),
                                    confirmed=False,
                                )

                actual = (
                    result.enabled
                    if result.confirmed
                    else baseline.start_with_windows
                )
                persisted = replace(
                    requested,
                    start_with_windows=actual,
                )
                autostart_ok = (
                    result.confirmed
                    and actual == requested.start_with_windows
                    and not compensation_attempted
                )
                autostart_may_need_compensation = (
                    mutation_attempted
                    and (
                        mutation_uncertain
                        or actual != baseline.start_with_windows
                    )
                )
                display_result = result
                if not result.confirmed:
                    display_result = replace(result, enabled=actual)
                self._apply_autostart_ui(display_result)

            if not await asyncio.to_thread(self._persist_snapshot_to_settings, persisted):
                autostart_restored = True
                if (
                    autostart_may_need_compensation
                    and self._autostart_coordinator is not None
                ):
                    try:
                        restored = await asyncio.wait_for(
                            self._autostart_coordinator.change(
                                baseline.start_with_windows
                            ),
                            timeout=2.0,
                        )
                        autostart_restored = (
                            restored.confirmed
                            and restored.enabled == baseline.start_with_windows
                        )
                        self._apply_autostart_ui(restored)
                    except asyncio.TimeoutError:
                        autostart_restored = False
                    except Exception:
                        logging.getLogger(__name__).warning(
                            "settings_autostart_rollback_failed"
                        )
                        autostart_restored = False
                if autostart_restored:
                    self._save_status.value = (
                        "Lỗi: Không thể lưu cài đặt. Vui lòng thử lại."
                    )
                else:
                    self._save_status.value = (
                        "Lỗi: Không thể lưu và chưa thể khôi phục Khởi động cùng "
                        "Windows. Vui lòng kiểm tra lại trong Task Manager."
                    )
                self._save_status.color = C.CRITICAL
                self.update()
                return False

            self._apply_snapshot_to_controls(persisted)
            self._original_theme = persisted.theme
            self._baseline_snapshot = persisted

            if autostart_ok:
                self._save_status.value = "Đã lưu cài đặt thành công"
                self._save_status.color = C.SAFE
            else:
                warning = self._autostart_status.value or (
                    "Khởi động cùng Windows chưa đạt trạng thái đã yêu cầu."
                )
                self._save_status.value = (
                    f"Đã lưu các cài đặt khác. {warning}"
                )
                self._save_status.color = C.WARNING
            if hasattr(self, '_unsaved_dot'):
                self._unsaved_dot.visible = False
            
            if not _pu.IS_MOBILE:
                self._page.window.always_on_top = persisted.always_on_top
            self.update()

            if persisted.analytics_consent != baseline.analytics_consent:
                await SettingsView._notify_analytics_consent_async(
                    self, persisted.analytics_consent
                )
            if self._on_saved:
                self._on_saved()
            return autostart_ok
        except ClassScheduleLeadHoursError:
            # Distinct from numeric input errors: the user enabled class
            # reminders but deselected every lead-hour chip.
            self._save_status.value = (
                "Lỗi: Vui lòng chọn ít nhất 1 mốc nhắc trước giờ học (1, 2 hoặc 3 giờ)!"
            )
            self._save_status.color = C.CRITICAL
            self.update()
            return False
        except ValueError:
            self._save_status.value = "Lỗi: Vui lòng nhập số hợp lệ!"
            self._save_status.color = C.CRITICAL
            self.update()
            return False
        except Exception:
            logging.getLogger(__name__).warning("settings_save_failed")
            self._save_status.value = "Lỗi không xác định khi lưu cài đặt."
            self._save_status.color = C.CRITICAL
            self.update()
            return False
        finally:
            self._saving = False
            if hasattr(self, "_update_save_button_state") and callable(getattr(self, "_update_save_button_state")):
                self._update_save_button_state()
            try:
                self.update()
            except Exception:
                pass

def main(page: ft.Page):
    """Stub main function to support Flet Preview on this file directly."""
    # Apply compatibility shims if running directly
    try:
        from gui.flet_compat import patch_flet
        patch_flet()
    except Exception:
        import logging as _fb_log
        _fb_log.getLogger(__name__).debug("Ignored exception", exc_info=True)
    from gui.app_controller import AppController
    AppController(page)

if __name__ == "__main__":
    ft.run(main=main, assets_dir=os.path.join(_project_root, "assets"))
