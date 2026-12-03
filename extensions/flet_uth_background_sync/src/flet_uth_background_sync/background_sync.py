"""Python facade for the native Android background synchronization service."""

from dataclasses import dataclass
from typing import Any

from flet.controls.base_control import control
from flet.controls.services.service import Service


@control("UthBackgroundSync")
@dataclass
class AndroidBackgroundSync(Service):
    """Configure and inspect the native worker without running Python in it."""

    async def configure(self, settings: dict[str, Any]) -> dict[str, Any]:
        return await self._invoke_method("configure", {"settings": settings})

    async def set_credentials(self, base_url: str, token: str) -> None:
        await self._invoke_method(
            "set_credentials", {"base_url": base_url, "token": token}
        )

    async def clear_ws_credentials(
        self, worker_mode: str = "foreground_snapshot"
    ) -> dict[str, Any] | None:
        """Clear only WS token and periodic WS worker, preserving offline alarms & cache."""
        return await self._invoke_method(
            "clear_ws_credentials", {"worker_mode": worker_mode}
        )

    async def read_app_secrets(self) -> dict[str, str]:
        raw = await self._invoke_method("read_app_secrets", timeout=5)
        if not isinstance(raw, dict):
            return {}
        return {
            str(key): str(value)
            for key, value in raw.items()
            if isinstance(key, str) and value is not None
        }

    async def write_app_secrets(self, secrets: dict[str, str]) -> bool:
        return bool(
            await self._invoke_method(
                "write_app_secrets",
                {"secrets": {str(key): str(value) for key, value in secrets.items()}},
                timeout=5,
            )
        )

    async def clear_app_secrets(self) -> bool:
        return bool(await self._invoke_method("clear_app_secrets", timeout=5))

    async def schedule_periodic(self, interval_minutes: int) -> dict[str, Any]:
        return await self._invoke_method(
            "schedule_periodic", {"interval_minutes": interval_minutes}
        )

    async def sync_now(self, force: bool = False) -> str:
        return await self._invoke_method("sync_now", {"force": force})

    async def get_cached_activities(self) -> list[dict[str, Any]]:
        return await self._invoke_method("get_cached_activities")

    async def import_activities(
        self,
        activities: list[dict[str, Any]],
        authoritative: bool = True,
    ) -> dict[str, Any]:
        """Commit a foreground Moodle fetch into the native source of truth."""
        return await self._invoke_method(
            "import_activities",
            {"activities": activities, "authoritative": authoritative},
        )

    async def schedule_class_sessions(
        self,
        sessions: list[dict[str, Any]],
        enabled: bool = True,
    ) -> dict[str, Any]:
        """Schedule local reminders derived from an already-fetched Portal snapshot."""
        return await self._invoke_method(
            "schedule_class_sessions",
            {"sessions": sessions, "enabled": enabled},
        )

    async def get_diagnostics(self) -> dict[str, Any]:
        return await self._invoke_method("get_diagnostics")

    async def reconcile_cached(self) -> dict[str, Any]:
        return await self._invoke_method("reconcile_cached")

    async def request_exact_alarm_access(self) -> bool:
        """Open Android's special-access screen after an explicit user action."""
        return await self._invoke_method("request_exact_alarm_access")

    async def show_notification(
        self,
        notification_id: int,
        title: str,
        body: str,
        payload: str = "",
    ) -> bool:
        return bool(
            await self._invoke_method(
                "show_notification",
                {
                    "notification_id": notification_id,
                    "title": title,
                    "body": body,
                    "payload": payload,
                },
            )
        )

    async def install_update(
        self,
        local_path: str,
        sha256: str,
        expected_size: int,
        expected_package_id: str,
        expected_version_code: int,
        expected_certificate_sha256: str,
    ) -> dict[str, Any]:
        return await self._invoke_method(
            "install_update",
            {
                "local_path": local_path,
                "sha256": sha256,
                "expected_size": expected_size,
                "expected_package_id": expected_package_id,
                "expected_version_code": expected_version_code,
                "expected_certificate_sha256": expected_certificate_sha256,
            },
            timeout=190,
        )

    async def start_update_download(
        self,
        url: str,
        sha256: str,
        expected_size: int,
        expected_package_id: str,
        expected_version_code: int,
        expected_certificate_sha256: str,
    ) -> dict[str, Any]:
        """Start or resume the OS-managed download for one pinned Android release."""
        return await self._invoke_method(
            "start_update_download",
            {
                "url": url,
                "sha256": sha256,
                "expected_size": expected_size,
                "expected_package_id": expected_package_id,
                "expected_version_code": expected_version_code,
                "expected_certificate_sha256": expected_certificate_sha256,
            },
            timeout=30,
        )

    async def get_update_download_status(
        self,
        url: str,
        sha256: str,
        expected_size: int,
        expected_package_id: str,
        expected_version_code: int,
        expected_certificate_sha256: str,
    ) -> dict[str, Any]:
        """Read durable progress for the same release metadata passed to start."""
        return await self._invoke_method(
            "get_update_download_status",
            {
                "url": url,
                "sha256": sha256,
                "expected_size": expected_size,
                "expected_package_id": expected_package_id,
                "expected_version_code": expected_version_code,
                "expected_certificate_sha256": expected_certificate_sha256,
            },
            timeout=30,
        )

    async def cancel_update_download(
        self,
        url: str,
        sha256: str,
        expected_size: int,
        expected_package_id: str,
        expected_version_code: int,
        expected_certificate_sha256: str,
    ) -> None:
        """Cancel the OS download and remove its app-specific cached package."""
        await self._invoke_method(
            "cancel_update_download",
            {
                "url": url,
                "sha256": sha256,
                "expected_size": expected_size,
                "expected_package_id": expected_package_id,
                "expected_version_code": expected_version_code,
                "expected_certificate_sha256": expected_certificate_sha256,
            },
            timeout=30,
        )

    async def cancel_update(self) -> None:
        await self._invoke_method("cancel_update")

    async def cancel_periodic(self) -> None:
        await self._invoke_method("cancel_periodic")

    async def logout(self) -> None:
        await self._invoke_method("logout")
