# Windows Desktop Toast Notifications
# Requires windows-toasts library, with fallback to pystray balloon
import logging
import os
import sys
import ctypes
import threading
from datetime import datetime
from pathlib import Path, PureWindowsPath
from typing import List
from models import Assignment
from config import BASE_DIR, _USER_DATA_DIR
from core.safe_file_io import SafeFileIO
from .base import BaseNotifier
from .desktop_scheduler import DesktopReminderScheduler
from .desktop_content import format_desktop_notification, format_class_schedule_notification

logger = logging.getLogger(__name__)


def _packaged_aumid() -> str:
    """Resolve the current MSIX AUMID, or return an empty string if unpackaged."""
    if sys.platform != "win32":
        return ""
    try:
        length = ctypes.c_uint32(0)
        get_family = ctypes.windll.kernel32.GetCurrentPackageFamilyName
        result = get_family(ctypes.byref(length), None)
        # APPMODEL_ERROR_NO_PACKAGE
        if result == 15700 or length.value == 0:
            return ""
        buffer = ctypes.create_unicode_buffer(length.value)
        if get_family(ctypes.byref(length), buffer) != 0:
            return ""
        return f"{buffer.value}!UTHelper"
    except (AttributeError, OSError):
        return ""


def _get(obj, key, default=''):
    """Get attribute from both Assignment objects and dicts."""
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _safe_unlink_file(path: Path | None) -> None:
    if path is None:
        return
    try:
        if path.is_file() or path.is_symlink():
            path.unlink(missing_ok=True)
    except OSError:
        pass


def _safe_cleanup_shortcut_folder(folder: Path | None) -> None:
    if folder is None or not folder.is_dir():
        return
    try:
        for child in list(folder.iterdir()):
            if child.suffix.casefold() == ".lnk":
                _safe_unlink_file(child)
        if not any(folder.iterdir()):
            folder.rmdir()
    except OSError:
        pass


def reconcile_windows_start_menu_shortcuts(
    *,
    executable: Path,
    common_programs_dir: Path | None,
    user_programs_dir: Path,
    public_desktop_dir: Path | None = None,
    user_desktop_dir: Path | None = None,
    shortcut_writer=None,
) -> str:
    """Keep exactly one valid UTHelper Start Menu shortcut and purge legacy duplicates."""
    legacy_names = ("UTH Elearning Alert",)
    for legacy in legacy_names:
        _safe_unlink_file(user_programs_dir / f"{legacy}.lnk")
        _safe_cleanup_shortcut_folder(user_programs_dir / legacy)
        if user_desktop_dir is not None:
            _safe_unlink_file(user_desktop_dir / f"{legacy}.lnk")

    startup_dir = user_programs_dir / "Startup"
    _safe_unlink_file(startup_dir / "UTHelper.lnk")
    _safe_unlink_file(startup_dir / "UTH Elearning Alert.lnk")

    machine_shortcut = (
        common_programs_dir / "UTHelper" / "UTHelper.lnk"
        if common_programs_dir is not None
        else None
    )
    if machine_shortcut is not None and machine_shortcut.is_file():
        _safe_unlink_file(user_programs_dir / "UTHelper.lnk")
        _safe_cleanup_shortcut_folder(user_programs_dir / "UTHelper")
        if (
            public_desktop_dir is not None
            and user_desktop_dir is not None
            and (public_desktop_dir / "UTHelper.lnk").is_file()
        ):
            _safe_unlink_file(user_desktop_dir / "UTHelper.lnk")
        return "machine_shortcut_present"

    exe = Path(executable)
    win_exe = PureWindowsPath(str(executable))
    if win_exe.stem.casefold() in {"python", "pythonw"}:
        _safe_unlink_file(user_programs_dir / "UTHelper.lnk")
        return "skipped_interpreter"

    if win_exe.name.casefold() == "uthelperautostart.exe":
        sibling = exe.with_name("UTHelper.exe")
        if sibling.is_file():
            exe = sibling

    target_lnk = user_programs_dir / "UTHelper.lnk"
    if callable(shortcut_writer):
        shortcut_writer(target_lnk, exe)
    return "user_shortcut_created"


class WindowsNotifier(DesktopReminderScheduler, BaseNotifier):
    _SCHEDULE_RETRY_MINUTES = 5

    def __init__(self, tray_app=None, *, start_scheduler: bool = True):
        self.tray_app = tray_app
        self.app_id = "UTHelper"
        self.aumid = _packaged_aumid() or "UTHelper.App"
        self.is_packaged = self.aumid != "UTHelper.App"
        self.last_error = ""
        self.last_schedule_error = ""
        self.last_scheduled_delivery_at = ""
        self.scheduled_delivered = 0
        self._schedule_state_path = Path(_USER_DATA_DIR) / "windows_notification_schedules.json"
        self._receipt_path = Path(_USER_DATA_DIR) / "windows_notification_receipts.json"
        # Class-schedule receipts live apart from deadline receipts so they
        # never enter the activity delivery cache keyed by activity URL.
        self._class_receipt_path = Path(_USER_DATA_DIR) / "windows_class_schedule_receipts.json"
        self._schedule_condition = threading.Condition(threading.RLock())
        self._schedule_state: dict[str, dict] = SafeFileIO.read_json_safe(
            self._schedule_state_path, dict
        )
        self._scheduler_stopping = False
        self._scheduler_thread: threading.Thread | None = None
        self._scheduler_enabled = start_scheduler
        self._icon_path = os.path.abspath(os.path.join(BASE_DIR, "src", "assets", "icon.ico"))
        if not os.path.exists(self._icon_path):
            self._icon_path = os.path.abspath(os.path.join(BASE_DIR, "assets", "icon.ico"))
            if not os.path.exists(self._icon_path):
                self._icon_path = os.path.abspath(os.path.join(BASE_DIR, "src", "assets", "icon.png"))

        if not self.is_packaged:
            try:
                self._ensure_shortcut()
            except Exception as exc:
                logger.warning("Shortcut AUMID setup failed: %r", exc)

        if self._scheduler_enabled:
            self._start_schedule_worker()

    def _ensure_shortcut(self):
        """
        Đồng bộ Shortcut Start Menu và gắn AppUserModelID chuẩn cho Windows 10/11,
        đồng thời dọn trùng lặp lối tắt per-user khi đã cài MSI per-machine.
        """
        if os.environ.get("UTH_TEST_MODE") == "1" or "pytest" in sys.modules:
            return
        try:
            import pythoncom
            import win32com.client
            import win32com.propsys.propsys as propsys
            import win32com.propsys.pscon as pscon
            from win32com.shell import shellcon
            from platform_utils.autostart import get_current_process_executable

            appdata = os.environ.get("APPDATA")
            if not appdata:
                return

            user_programs = (
                Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
            )
            program_data = os.environ.get("ProgramData")
            common_programs = (
                Path(program_data)
                / "Microsoft"
                / "Windows"
                / "Start Menu"
                / "Programs"
                if program_data
                else None
            )
            public_dir = os.environ.get("PUBLIC")
            public_desktop = Path(public_dir) / "Desktop" if public_dir else None
            user_profile = os.environ.get("USERPROFILE")
            user_desktop = Path(user_profile) / "Desktop" if user_profile else None

            def _write_shortcut_with_aumid(shortcut_path: Path, target_exe: Path) -> None:
                shortcut_path.parent.mkdir(parents=True, exist_ok=True)
                wsh_shell = win32com.client.Dispatch("WScript.Shell")
                shortcut = wsh_shell.CreateShortcut(str(shortcut_path))
                shortcut.TargetPath = str(target_exe)
                shortcut.WorkingDirectory = str(target_exe.parent)
                shortcut.IconLocation = self._icon_path
                shortcut.Save()

                props = propsys.SHGetPropertyStoreFromParsingName(
                    str(shortcut_path),
                    None,
                    shellcon.GPS_READWRITE,
                    propsys.IID_IPropertyStore,
                )
                prop_variant = propsys.PROPVARIANTType(
                    self.aumid, pythoncom.VT_LPWSTR
                )
                props.SetValue(pscon.PKEY_AppUserModel_ID, prop_variant)
                props.Commit()

            reconcile_windows_start_menu_shortcuts(
                executable=get_current_process_executable(),
                common_programs_dir=common_programs,
                user_programs_dir=user_programs,
                public_desktop_dir=public_desktop,
                user_desktop_dir=user_desktop,
                shortcut_writer=_write_shortcut_with_aumid,
            )
        except Exception as e:
            logger.warning("Shortcut AUMID setup failed: %r", e)

    def notify(self, assignments: List[Assignment]):
        if not assignments:
            return True
        title, body, url = format_desktop_notification(assignments)
        return self._show_toast(title, body, url)

    def _show_toast(self, title: str, msg: str, launch_url) -> bool:
        try:
            from windows_toasts import InteractableWindowsToaster, Toast

            toaster = InteractableWindowsToaster(self.app_id, notifierAUMID=self.aumid)
            toast = Toast()
            toast.text_fields = [title, msg]
            if launch_url and launch_url.startswith(("https://", "http://")):
                toast.launch_action = launch_url

            toaster.show_toast(toast)
            logger.info(f"[Windows] Đã gửi thông báo: {msg}")
            self.last_error = ""
            return True
        except Exception as e:
            self.last_error = str(e)
            logger.warning(f"windows-toasts lỗi, dùng tray mặc định: {e}")
            if self.tray_app:
                try:
                    if self.tray_app.notify(title, msg):
                        self.last_error = ""
                        return True
                except Exception:
                    logger.warning("Windows tray notification failed", exc_info=True)
            logger.info("THÔNG BÁO (Log): %s", title)
            return False

    def notify_class_schedule_reminder(self, value: dict) -> bool:
        title, body = format_class_schedule_notification(value)

        try:
            from windows_toasts import InteractableWindowsToaster, Toast

            toaster = InteractableWindowsToaster(
                self.app_id, notifierAUMID=self.aumid
            )
            toast = Toast()
            toast.text_fields = [title, body]
            toaster.show_toast(toast)
            self.last_error = ""
            return True
        except Exception as exc:
            self.last_error = str(exc)
            logger.warning("Windows class reminder toast failed: %s", exc)
            if self.tray_app:
                try:
                    if self.tray_app.notify(title, body):
                        self.last_error = ""
                        return True
                except Exception:
                    logger.warning("Windows tray class reminder failed", exc_info=True)
            return False


    def _schedule_worker(self) -> None:
        pythoncom = None
        try:
            try:
                import pythoncom as _pythoncom

                pythoncom = _pythoncom
                pythoncom.CoInitialize()
            except ImportError:
                pass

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
            logger.exception("Windows reminder scheduler stopped unexpectedly")
        finally:
            if pythoncom is not None:
                pythoncom.CoUninitialize()
