import os
import sys
import asyncio

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from platform_utils.background_sync import (
    AndroidBackgroundBridge,
    create_android_background_bridge,
)
from gui.app_controller import AppController


def test_zero_interval_disables_android_periodic_worker(monkeypatch):
    monkeypatch.setattr("config.settings.BACKGROUND_CHECK_ANDROID", True)
    monkeypatch.setattr("config.settings.CHECK_INTERVAL_MINUTES", 0)

    payload = AndroidBackgroundBridge.settings_payload()

    assert payload["enabled"] is False
    assert payload["interval_minutes"] == 0


def test_native_notification_bridge_is_available_on_ios(monkeypatch):
    import flet_uth_background_sync
    import platform_utils

    class FakeService:
        pass

    class FakePage:
        def __init__(self):
            self.services = []

    monkeypatch.setattr(platform_utils, "IS_ANDROID", False)
    monkeypatch.setattr(platform_utils, "IS_IOS", True)
    monkeypatch.setattr(flet_uth_background_sync, "AndroidBackgroundSync", FakeService)

    page = FakePage()
    bridge = create_android_background_bridge(page)

    assert bridge is not None
    assert bridge.available is True
    assert len(page.services) == 1


class _CredentialService:
    def __init__(self):
        self.credentials = []
        self.logout_calls = 0
        self.clear_ws_calls = 0
        self.clear_ws_modes = []
        self.configure_calls = []

    async def set_credentials(self, base_url, token):
        self.credentials.append((base_url, token))

    async def clear_ws_credentials(self, worker_mode="foreground_snapshot"):
        self.clear_ws_calls += 1
        self.clear_ws_modes.append(worker_mode)
        return {"cleared": True, "worker_mode": worker_mode}

    async def logout(self):
        self.logout_calls += 1

    async def configure(self, payload):
        self.configure_calls.append(payload)
        return {"enabled": payload["enabled"]}


@pytest.mark.parametrize(
    ("base_url", "token_origin"),
    (
        ("https://thnn.ut.edu.vn", ""),
        ("https://thnn.ut.edu.vn", "https://courses.ut.edu.vn"),
        ("https://courses.ut.edu.vn", "https://evil.example"),
    ),
)
def test_background_bridge_never_hands_off_unbound_or_cross_site_token(
    monkeypatch, base_url, token_origin
):
    service = _CredentialService()
    bridge = AndroidBackgroundBridge.__new__(AndroidBackgroundBridge)
    bridge.service = service
    monkeypatch.setattr("config.settings.MOODLE_BASE_URL", base_url)

    asyncio.run(bridge.configure("secret-token", token_origin=token_origin))

    assert service.credentials == []
    assert service.logout_calls == 1
    assert len(service.configure_calls) == 1


def test_background_bridge_hands_off_only_matching_explicit_site_token(monkeypatch):
    service = _CredentialService()
    bridge = AndroidBackgroundBridge.__new__(AndroidBackgroundBridge)
    bridge.service = service
    monkeypatch.setattr("config.settings.MOODLE_BASE_URL", "https://thnn.ut.edu.vn")

    asyncio.run(
        bridge.configure(
            "thnn-token",
            token_origin="https://thnn.ut.edu.vn",
        )
    )

    assert service.credentials == [("https://thnn.ut.edu.vn", "thnn-token")]
    assert service.logout_calls == 0
    assert service.clear_ws_calls == 0


def test_configure_without_ws_token_calls_clear_ws_credentials_not_logout(monkeypatch):
    service = _CredentialService()
    bridge = AndroidBackgroundBridge.__new__(AndroidBackgroundBridge)
    bridge.service = service
    monkeypatch.setattr("config.settings.UTH_USERNAME", "2251120001")
    monkeypatch.setattr("config.settings.MOODLE_BASE_URL", "https://courses.ut.edu.vn")
    monkeypatch.setattr("config.settings.BACKGROUND_CHECK_ANDROID", True)
    monkeypatch.setattr("config.settings.CHECK_INTERVAL_MINUTES", 60)

    asyncio.run(bridge.configure("", token_origin=""))

    assert service.credentials == []
    assert service.logout_calls == 0
    assert service.clear_ws_calls == 1
    assert service.clear_ws_modes == ["foreground_snapshot"]
    assert len(service.configure_calls) == 1
    assert service.configure_calls[0]["enabled"] is True
    assert service.configure_calls[0]["worker_mode"] == "foreground_snapshot"

    # Whitespace-only token also stays on foreground_snapshot and never calls logout().
    asyncio.run(bridge.configure("   ", token_origin="https://courses.ut.edu.vn"))
    assert service.logout_calls == 0
    assert service.clear_ws_calls == 2
    assert service.clear_ws_modes == ["foreground_snapshot", "foreground_snapshot"]


def test_configure_without_ws_token_legacy_plugin_is_noop_and_never_calls_logout(
    monkeypatch,
):
    class _LegacyService:
        def __init__(self):
            self.logout_calls = 0
            self.configure_calls = []

        async def set_credentials(self, base_url, token):
            raise AssertionError("set_credentials must not be called without token")

        async def logout(self):
            self.logout_calls += 1

        async def configure(self, payload):
            self.configure_calls.append(payload)
            return {"enabled": payload["enabled"]}

    service = _LegacyService()
    bridge = AndroidBackgroundBridge.__new__(AndroidBackgroundBridge)
    bridge.service = service
    monkeypatch.setattr("config.settings.UTH_USERNAME", "2251120001")
    monkeypatch.setattr("config.settings.MOODLE_BASE_URL", "https://courses.ut.edu.vn")

    asyncio.run(bridge.configure("", token_origin=""))

    assert service.logout_calls == 0
    assert len(service.configure_calls) == 1
    assert service.configure_calls[0]["worker_mode"] == "foreground_snapshot"


def test_explicit_logout_and_clear_ws_credentials_bridge_methods():
    service = _CredentialService()
    bridge = AndroidBackgroundBridge.__new__(AndroidBackgroundBridge)
    bridge.service = service

    res = asyncio.run(bridge.clear_ws_credentials(worker_mode="foreground_snapshot"))
    assert res == {"cleared": True, "worker_mode": "foreground_snapshot"}
    assert service.clear_ws_calls == 1
    assert service.logout_calls == 0

    asyncio.run(bridge.logout())
    assert service.logout_calls == 1

    # Missing service or NotImplementedError fallback fails safe without calling logout().
    empty_bridge = AndroidBackgroundBridge.__new__(AndroidBackgroundBridge)
    empty_bridge.service = None
    assert asyncio.run(empty_bridge.clear_ws_credentials()) == {}

    class _UnimplementedClearWsService:
        def __init__(self):
            self.logout_calls = 0

        async def clear_ws_credentials(self, worker_mode="foreground_snapshot"):
            raise NotImplementedError("legacy native binary")

        async def logout(self):
            self.logout_calls += 1

    legacy_native_service = _UnimplementedClearWsService()
    legacy_bridge = AndroidBackgroundBridge.__new__(AndroidBackgroundBridge)
    legacy_bridge.service = legacy_native_service
    assert asyncio.run(legacy_bridge.clear_ws_credentials()) == {}
    assert legacy_native_service.logout_calls == 0


def test_clear_ws_credentials_handles_flet_missing_plugin_runtime_error_but_reraises_other_errors(
    monkeypatch,
):
    monkeypatch.setattr("config.settings.UTH_USERNAME", "2251120001")
    monkeypatch.setattr("config.settings.MOODLE_BASE_URL", "https://courses.ut.edu.vn")
    monkeypatch.setattr("config.settings.BACKGROUND_CHECK_ANDROID", True)
    monkeypatch.setattr("config.settings.CHECK_INTERVAL_MINUTES", 60)

    class _MissingPluginNativeService:
        def __init__(self):
            self.logout_calls = 0
            self.configure_calls = []

        async def clear_ws_credentials(self, worker_mode="foreground_snapshot"):
            raise RuntimeError(
                "MissingPluginException(No implementation found for method "
                "clear_ws_credentials on channel com.uthelper/background_sync)"
            )

        async def logout(self):
            self.logout_calls += 1

        async def configure(self, payload):
            self.configure_calls.append(payload)
            return {"enabled": payload["enabled"]}

    missing_service = _MissingPluginNativeService()
    bridge = AndroidBackgroundBridge.__new__(AndroidBackgroundBridge)
    bridge.service = missing_service

    result = asyncio.run(bridge.configure("", token_origin=""))
    assert result == {"enabled": True}
    assert missing_service.logout_calls == 0
    assert len(missing_service.configure_calls) == 1
    assert missing_service.configure_calls[0]["worker_mode"] == "foreground_snapshot"

    class _ClosedSessionService:
        def __init__(self):
            self.logout_calls = 0

        async def clear_ws_credentials(self, worker_mode="foreground_snapshot"):
            raise RuntimeError("Session closed")

        async def logout(self):
            self.logout_calls += 1

        async def configure(self, payload):
            raise AssertionError("configure must not run after Session closed")

    closed_service = _ClosedSessionService()
    closed_bridge = AndroidBackgroundBridge.__new__(AndroidBackgroundBridge)
    closed_bridge.service = closed_service

    with pytest.raises(RuntimeError, match="Session closed"):
        asyncio.run(closed_bridge.configure("", token_origin=""))
    assert closed_service.logout_calls == 0


def test_install_update_forwards_identity_version_signer_and_cancel():
    class FakeService:
        def __init__(self):
            self.calls = []

        async def install_update(self, *args):
            self.calls.append(("install", args))
            return {"status": "verified"}

        async def cancel_update(self):
            self.calls.append(("cancel", ()))

    bridge = AndroidBackgroundBridge.__new__(AndroidBackgroundBridge)
    bridge.service = FakeService()

    result = asyncio.run(
        bridge.install_update(
            "C:/app-cache/uthelper_update/UTHelper-2.2.0.apk",
            "ab" * 32,
            123,
            "io.github.chouwzi.uthelper",
            2_002_000,
            "cd" * 32,
        )
    )
    asyncio.run(bridge.cancel_update())

    assert result == {"status": "verified"}
    assert bridge.service.calls == [
        (
            "install",
            (
                "C:/app-cache/uthelper_update/UTHelper-2.2.0.apk",
                "ab" * 32,
                123,
                "io.github.chouwzi.uthelper",
                2_002_000,
                "cd" * 32,
            ),
        ),
        ("cancel", ()),
    ]


def test_durable_update_download_bridge_preserves_pinned_identity_and_void_cancel():
    calls = []

    class Service:
        async def start_update_download(self, *identity):
            calls.append(("start", identity))
            return {"status": "running"}

        async def get_update_download_status(self, *identity):
            calls.append(("query", identity))
            return {"status": "completed", "local_path": "/private/update.apk"}

        async def cancel_update_download(self, *identity):
            calls.append(("cancel", identity))
            return None  # The native command deliberately has no response body.

    bridge = AndroidBackgroundBridge.__new__(AndroidBackgroundBridge)
    bridge.service = Service()
    identity = ("https://github.com/Chouwzi/UTHelper/releases/download/v2.5.1/app.apk",
                "a" * 64, 100, "io.github.chouwzi.uthelper", 2_005_001, "b" * 64)
    assert asyncio.run(bridge.start_update_download(*identity)) == {"status": "running"}
    assert asyncio.run(bridge.get_update_download_status(*identity))["status"] == "completed"
    assert asyncio.run(bridge.cancel_update_download(*identity)) == {"status": "cancelled"}
    assert calls == [("start", identity), ("query", identity), ("cancel", identity)]


@pytest.mark.parametrize(
    ("base_url", "client_origin", "token_origin", "expected"),
    (
        (
            "https://thnn.ut.edu.vn",
            "https://courses.ut.edu.vn",
            "https://thnn.ut.edu.vn",
            ("", ""),
        ),
        (
            "https://courses.ut.edu.vn",
            "https://courses.ut.edu.vn",
            "https://evil.example",
            ("", ""),
        ),
        (
            "https://thnn.ut.edu.vn",
            "https://thnn.ut.edu.vn",
            "https://thnn.ut.edu.vn",
            ("thnn-token", "https://thnn.ut.edu.vn"),
        ),
    ),
)
def test_app_controller_only_exposes_token_with_exact_client_and_issuer_provenance(
    monkeypatch, base_url, client_origin, token_origin, expected
):
    controller = AppController.__new__(AppController)
    controller.orchestrator = type(
        "Orchestrator",
        (), {"client": type("Client", (), {"moodle_site_origin": client_origin})()},
    )()
    monkeypatch.setattr("config.settings.MOODLE_BASE_URL", base_url)
    monkeypatch.setattr("config.settings.MOODLE_WS_TOKEN", "thnn-token")
    monkeypatch.setattr("config.settings.MOODLE_WS_TOKEN_ORIGIN", token_origin)

    assert controller._native_background_credentials() == expected


def test_bridge_app_secret_methods_forward_and_handle_missing_service():
    class _SecretService:
        def __init__(self):
            self.stored = {"password": "pw", "empty": ""}

        async def read_app_secrets(self):
            return dict(self.stored)

        async def write_app_secrets(self, secrets):
            self.stored = dict(secrets)
            return True

        async def clear_app_secrets(self):
            self.stored.clear()
            return True

    empty_bridge = AndroidBackgroundBridge.__new__(AndroidBackgroundBridge)
    empty_bridge.service = None
    assert asyncio.run(empty_bridge.read_app_secrets()) == {}
    assert asyncio.run(empty_bridge.write_app_secrets({"password": "pw"})) is False
    assert asyncio.run(empty_bridge.clear_app_secrets()) is False

    service = _SecretService()
    bridge = AndroidBackgroundBridge.__new__(AndroidBackgroundBridge)
    bridge.service = service
    assert asyncio.run(bridge.read_app_secrets()) == {"password": "pw"}
    assert asyncio.run(bridge.write_app_secrets({"ws_token": "tok", "blank": ""})) is True
    assert service.stored == {"ws_token": "tok"}
    assert asyncio.run(bridge.clear_app_secrets()) is True
    assert service.stored == {}


def test_android_secret_backend_writes_off_loop_and_fails_closed_on_loop_thread():
    import threading
    from platform_utils.background_sync import AndroidSecretBackend

    class _VaultService:
        def __init__(self):
            self.writes = []

        async def write_app_secrets(self, secrets):
            self.writes.append(dict(secrets))
            return True

    bridge = AndroidBackgroundBridge.__new__(AndroidBackgroundBridge)
    bridge.service = _VaultService()

    loop = asyncio.new_event_loop()
    ready = threading.Event()

    def _run_loop():
        asyncio.set_event_loop(loop)
        loop.call_soon(ready.set)
        loop.run_forever()

    thread = threading.Thread(target=_run_loop, daemon=True)
    thread.start()
    assert ready.wait(timeout=2.0)
    try:
        backend = AndroidSecretBackend(loop, bridge, {"password": "init"})
        assert backend.read_secret("password") == "init"
        assert backend.write_all({"password": "updated", "ws_token": "tok"}) is True
        assert backend.read_secret("password") == "updated"
        assert bridge.service.writes == [{"password": "updated", "ws_token": "tok"}]

        async def _write_on_loop():
            return backend.write_all({"password": "blocked"})

        fut = asyncio.run_coroutine_threadsafe(_write_on_loop(), loop)
        assert fut.result(timeout=2.0) is False
        assert backend.read_secret("password") == "updated"
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=2.0)
        loop.close()


def _assert_standard_message_codec_compatible(value, path: str = "root") -> None:
    """Reject any object that Flutter's StandardMessageCodec cannot encode."""
    from datetime import date, datetime, time
    from enum import Enum

    if value is None:
        return
    if isinstance(value, Enum):
        raise RuntimeError(f"Invalid argument at {path}: Instance of '{type(value).__name__}'")
    if isinstance(value, (datetime, date, time)):
        raise RuntimeError("Invalid argument: Instance of 'DateTime'")
    if type(value) in (bool, int, float, str, bytes):
        return
    if type(value) is list:
        for idx, item in enumerate(value):
            _assert_standard_message_codec_compatible(item, f"{path}[{idx}]")
        return
    if type(value) is dict:
        for key, item in value.items():
            if type(key) is not str:
                raise RuntimeError(
                    f"Invalid map key at {path}: Instance of '{type(key).__name__}'"
                )
            _assert_standard_message_codec_compatible(item, f"{path}.{key}")
        return
    raise RuntimeError(
        f"Invalid argument at {path}: Instance of '{type(value).__name__}'"
    )


def test_import_activities_sanitizes_hot_fields_and_nested_datetimes_without_mutating_caller(
    monkeypatch,
):
    from datetime import datetime
    from gui.controllers.refresh_coordinator import build_refresh_dataset

    monkeypatch.setattr("config.settings.UTH_USERNAME", "2251120001")

    raw_items = [
        {
            "id": "quiz_101",
            "title": "Quiz Chương 3",
            "course": "Lập trình mạng",
            "course_id": 301,
            "type": "quiz",
            "url": "https://courses.ut.edu.vn/mod/quiz/view.php?id=101",
            "deadline": "2026-11-30 23:59:00",
            "urgency": "warning",
            "submission_status": "unknown",
            "details": {},
        }
    ]
    detail_cache = {
        "https://courses.ut.edu.vn/mod/quiz/view.php?id=101": {
            "submission_status": "submitted",
            "details": {
                "open_time": datetime(2026, 11, 29, 8, 0, 0),
                "description_html": "<p>secret</p>",
                "quiz_attempt_status": "finished",
                "submission_status": "submitted",
                "status_data": {"Trạng thái nộp bài": "submitted"},
                "_cached_raw_node": object(),
            },
        }
    }
    dataset = build_refresh_dataset(raw_items, detail_cache, {}, 0.0)
    assert isinstance(dataset.items[0]["_deadline_dt"], datetime)
    assert dataset.items[0]["_title_lower"] == "quiz chương 3"
    assert dataset.items[0]["_course_lower"] == "lập trình mạng"

    captured_calls = []

    class _CodecStrictService:
        async def import_activities(self, activities, authoritative=True):
            _assert_standard_message_codec_compatible(
                {"activities": activities, "authoritative": authoritative}
            )
            captured_calls.append((activities, authoritative))
            return {"imported": len(activities), "scheduled": 1, "cancelled": 0}

    bridge = AndroidBackgroundBridge.__new__(AndroidBackgroundBridge)
    bridge.service = _CodecStrictService()

    result = asyncio.run(bridge.import_activities(dataset.items, authoritative=True))
    assert result == {"imported": 1, "scheduled": 1, "cancelled": 0}
    assert len(captured_calls) == 1
    forwarded_activities, forwarded_auth = captured_calls[0]
    assert forwarded_auth is True

    # Caller's dataset items and nested details MUST NOT be mutated in place.
    caller_item = dataset.items[0]
    assert caller_item["_deadline_dt"] == datetime(2026, 11, 30, 23, 59, 0)
    assert caller_item["_title_lower"] == "quiz chương 3"
    assert caller_item["_course_lower"] == "lập trình mạng"
    assert caller_item["details"]["description_html"] == "<p>secret</p>"
    assert caller_item["details"]["open_time"] == datetime(2026, 11, 29, 8, 0, 0)

    # Forwarded MethodChannel payload drops private keys + description_html and ISO-encodes datetimes.
    sent_item = forwarded_activities[0]
    assert "_deadline_dt" not in sent_item
    assert "_title_lower" not in sent_item
    assert "_course_lower" not in sent_item
    assert "description_html" not in sent_item["details"]
    assert "_cached_raw_node" not in sent_item["details"]
    assert sent_item["details"]["open_time"] == "2026-11-29T08:00:00"
    assert sent_item["details"]["status_data"] == {"Trạng thái nộp bài": "submitted"}
    assert sent_item["details"]["quiz_attempt_status"] == "finished"
    assert sent_item["details"]["submission_status"] == "submitted"
    assert sent_item["id"] == "quiz_101"
    assert sent_item["url"] == "https://courses.ut.edu.vn/mod/quiz/view.php?id=101"


def test_sanitize_method_channel_payload_and_schedule_configure_bridges(monkeypatch):
    from datetime import date, datetime, time
    from enum import Enum, IntEnum
    from pydantic import BaseModel
    from platform_utils.background_sync import sanitize_method_channel_payload

    class _SampleEnum(Enum):
        READY = "ready"

    class _Priority(IntEnum):
        HIGH = 2

    class _SampleModel(BaseModel):
        title: str
        starts_at: datetime

    class _CustomToken:
        def __str__(self) -> str:
            return "custom-token"

    raw = {
        "none": None,
        "flag": True,
        "count": 7,
        "ratio": 1.5,
        "raw_bytes": b"\x00\x01",
        "dt": datetime(2026, 11, 29, 9, 30, 0),
        "day": date(2026, 11, 29),
        "clock": time(9, 30, 15),
        "enum_val": _SampleEnum.READY,
        "int_enum": _Priority.HIGH,
        "model": _SampleModel(
            title="Buổi học", starts_at=datetime(2026, 11, 29, 7, 0, 0)
        ),
        "tuple_items": (1, _SampleEnum.READY, time(13, 0, 0)),
        "frozen": frozenset({"only-item"}),
        "fallback": _CustomToken(),
        "_private": "drop-me",
        "secret_blob": "drop-explicitly",
        99: "numeric-key",
    }
    sanitized = sanitize_method_channel_payload(
        raw,
        drop_private_keys=True,
        drop_keys=frozenset({"secret_blob"}),
    )
    _assert_standard_message_codec_compatible(sanitized)
    assert "_private" in raw and "secret_blob" in raw
    assert "_private" not in sanitized
    assert "secret_blob" not in sanitized
    assert sanitized["flag"] is True and type(sanitized["flag"]) is bool
    assert sanitized["count"] == 7 and type(sanitized["count"]) is int
    assert sanitized["raw_bytes"] == b"\x00\x01"
    assert sanitized["dt"] == "2026-11-29T09:30:00"
    assert sanitized["day"] == "2026-11-29"
    assert sanitized["clock"] == "09:30:15"
    assert sanitized["enum_val"] == "ready" and type(sanitized["enum_val"]) is str
    assert sanitized["int_enum"] == 2 and type(sanitized["int_enum"]) is int
    assert sanitized["model"] == {
        "title": "Buổi học",
        "starts_at": "2026-11-29T07:00:00",
    }
    assert sanitized["tuple_items"] == [1, "ready", "13:00:00"]
    assert sanitized["frozen"] == ["only-item"]
    assert sanitized["fallback"] == "custom-token"
    assert sanitized["99"] == "numeric-key"

    monkeypatch.setattr("config.settings.UTH_USERNAME", "2251120001")
    monkeypatch.setattr("config.settings.MOODLE_BASE_URL", "https://courses.ut.edu.vn")

    recorded = []

    class _StrictBridgeService:
        async def set_credentials(self, base_url, token):
            _assert_standard_message_codec_compatible(
                {"base_url": base_url, "token": token}
            )

        async def logout(self):
            return None

        async def configure(self, payload):
            _assert_standard_message_codec_compatible(payload)
            recorded.append(("configure", payload))
            return {"enabled": True}

        async def schedule_class_sessions(self, sessions, enabled):
            _assert_standard_message_codec_compatible(
                {"sessions": sessions, "enabled": enabled}
            )
            recorded.append(("schedule", sessions, enabled))
            return {"scheduled": len(sessions), "cancelled": 0}

    bridge = AndroidBackgroundBridge.__new__(AndroidBackgroundBridge)
    bridge.service = _StrictBridgeService()
    monkeypatch.setattr(
        bridge,
        "settings_payload",
        lambda: {
            "enabled": True,
            "notify_types": ("assignment", "quiz"),
            "_cached_dt": datetime(2026, 11, 29, 10, 0, 0),
        },
    )

    asyncio.run(
        bridge.configure(
            "tok",
            token_origin="https://courses.ut.edu.vn",
        )
    )
    session_input = [
        {
            "session_key": "cls-1",
            "fire_at": datetime(2026, 11, 29, 6, 30, 0),
            "_raw_dt": datetime(2026, 11, 29, 7, 30, 0),
        }
    ]
    asyncio.run(bridge.schedule_class_sessions(session_input, enabled=1))

    assert "_raw_dt" in session_input[0]
    assert recorded[0] == (
        "configure",
        {"enabled": True, "notify_types": ["assignment", "quiz"]},
    )
    assert recorded[1] == (
        "schedule",
        [{"session_key": "cls-1", "fire_at": "2026-11-29T06:30:00"}],
        True,
    )


def test_reconcile_activity_schedules_swallows_mobile_bridge_session_closed_without_unhandled_report(
    monkeypatch, caplog
):
    import logging
    from types import SimpleNamespace

    monkeypatch.setattr("config.settings.UTH_USERNAME", "2251120001")

    scheduled = []
    reported = []

    class _ClosingBridge:
        available = True

        def __init__(self):
            self.calls = []

        async def import_activities(self, activities, *, authoritative=True):
            self.calls.append((activities, authoritative))
            raise RuntimeError("Session closed")

    bridge = _ClosingBridge()
    controller = AppController.__new__(AppController)
    controller.page = SimpleNamespace(
        session=SimpleNamespace(connection=object()),
        run_task=lambda handler, *args, **kwargs: scheduled.append(
            (handler, args, kwargs)
        )
        or object(),
    )
    controller._unhandled_error_reporter = reported.append
    controller._android_background = bridge
    controller.notifier = None

    snapshot = [{"id": "101", "url": "https://courses.ut.edu.vn/mod/assign/view.php?id=101"}]
    with caplog.at_level(logging.WARNING, logger="gui.app_controller"):
        controller._reconcile_activity_schedules_for_snapshot(
            snapshot, changed_activity_ids=["101"]
        )
        assert len(scheduled) == 1
        handler, args, kwargs = scheduled[0]
        asyncio.run(handler(*args, **kwargs))

    assert bridge.calls == [(snapshot, True)]
    assert reported == []
    assert "Mobile native snapshot reconcile skipped" in caplog.text


def test_closed_session_page_update_is_guarded_in_footer_cards_and_prefetch(monkeypatch):
    import threading
    from types import SimpleNamespace
    import gui.app_controller as app_controller_module
    from core.today_schedule import ScheduleLoadStatus, TodayScheduleViewState

    class _DummyPageWithoutSession:
        def __init__(self):
            self.update_calls = 0

        def update(self):
            self.update_calls += 1

    class _DestroyedSessionPage:
        def __init__(self):
            self.update_attempts = 0

        @property
        def session(self):
            raise RuntimeError("An attempt to fetch destroyed session.")

        def update(self):
            self.update_attempts += 1
            _ = self.session

    def _build_dashboard_controller(page_obj):
        ctrl = AppController.__new__(AppController)
        ctrl.page = page_obj
        ctrl._data_lock = threading.Lock()
        ctrl._cards_lock = threading.Lock()
        ctrl._prefetch_cancel_event = threading.Event()
        ctrl._is_loading = False
        ctrl._skeleton_visible = False
        ctrl.active_urgency = "all"
        ctrl.active_type = "all"
        ctrl.active_course = "all"
        ctrl.active_search = ""
        ctrl.all_data = [
            {
                "id": "assign_1",
                "title": "Bài tập 1",
                "course": "Mạng máy tính",
                "type": "assignment",
                "url": "https://courses.ut.edu.vn/mod/assign/view.php?id=1",
                "deadline": "2026-12-05 23:59:00",
                "urgency": "safe",
                "submission_status": "unknown",
                "details": {},
            }
        ]
        ctrl._pending_updates = {}
        ctrl.active_cards = []
        ctrl._reusable_cards = []
        ctrl._today_schedule_state = TodayScheduleViewState(ScheduleLoadStatus.IDLE)
        ctrl._init_footer_and_filters()
        ctrl._init_banner_and_states()
        return ctrl

    monkeypatch.setattr("config.settings.UTH_USERNAME", "2251120001")
    monkeypatch.setattr("config.settings.MOODLE_WS_TOKEN", "live-token")
    monkeypatch.setattr(app_controller_module.platform_utils, "IS_MOBILE", False)

    # 1. Existing DummyPage test doubles without `.session` MUST still receive page.update().
    healthy_page = _DummyPageWithoutSession()
    healthy_ctrl = _build_dashboard_controller(healthy_page)
    healthy_ctrl._update_footer()
    healthy_ctrl._render_cards_only()
    assert healthy_page.update_calls == 2

    # 2. Destroyed Flet session raising RuntimeError on page.update() and page.session MUST NOT crash.
    destroyed_page = _DestroyedSessionPage()
    closed_ctrl = _build_dashboard_controller(destroyed_page)
    closed_ctrl._data_cache = SimpleNamespace(save_local_activities=lambda _items: True)
    closed_ctrl.orchestrator = SimpleNamespace(
        prefetch_activity_statuses=lambda *_args: {
            "https://courses.ut.edu.vn/mod/assign/view.php?id=1": {
                "submission_status": "submitted",
                "details": {"status_data": {"Trạng thái nộp bài": "submitted"}},
            }
        }
    )

    closed_ctrl._update_footer()
    closed_ctrl._render_cards_only()
    asyncio.run(closed_ctrl._prefetch_details_async(list(closed_ctrl.all_data)))
    assert destroyed_page.update_attempts == 3


def test_perform_data_sync_closed_session_preserves_cancelled_error_and_committed_data(
    monkeypatch,
):
    import threading
    from types import SimpleNamespace
    import gui.app_controller as app_controller_module

    FetchOutcome = app_controller_module.FetchOutcome

    monkeypatch.setattr("config.settings.UTH_USERNAME", "2251120001")
    monkeypatch.setattr("config.settings.MOODLE_WS_TOKEN", "live-token")
    monkeypatch.setattr("config.settings.MOODLE_WS_TOKEN_USERNAME", "2251120001")
    monkeypatch.setattr(app_controller_module.platform_utils, "IS_MOBILE", False)

    class _SwitchableSessionPage:
        def __init__(self):
            self.destroyed = False
            self.update_calls = 0

        @property
        def session(self):
            if self.destroyed:
                raise RuntimeError("An attempt to fetch destroyed session.")
            return SimpleNamespace(connection=object())

        def update(self):
            self.update_calls += 1
            if self.destroyed:
                raise RuntimeError("An attempt to fetch destroyed session.")

    def _make_sync_controller(page_obj, orchestrator_obj, cache_obj):
        ctrl = AppController.__new__(AppController)
        ctrl.page = page_obj
        ctrl.orchestrator = orchestrator_obj
        ctrl._data_cache = cache_obj
        ctrl._data_lock = threading.Lock()
        ctrl._cards_lock = threading.Lock()
        ctrl._prefetch_cancel_event = threading.Event()
        ctrl._is_loading = False
        ctrl._skeleton_visible = True
        ctrl._account_epoch = 0
        ctrl._sync_generation = 0
        ctrl.all_data = []
        ctrl._pending_updates = {}
        ctrl.refresh_btn = SimpleNamespace(disabled=False)
        ctrl.empty_state = SimpleNamespace(visible=False)
        ctrl.error_state = SimpleNamespace(visible=False)
        ctrl.error_text = SimpleNamespace(value="")
        ctrl._diag_breadcrumb = lambda *_a, **_kw: None
        ctrl._set_sync_status = lambda *_a, **_kw: None
        ctrl._clear_uth_maintenance_banner = lambda **_kw: None
        ctrl._update_footer = lambda **_kw: ctrl._safe_page_update()
        ctrl._android_background = None
        ctrl.notifier = None
        return ctrl

    # 1. CancelledError during sync when session closes MUST NOT be replaced by RuntimeError in finally.
    cancel_page = _SwitchableSessionPage()

    class _CancellingOrchestrator:
        is_logged_in = True

        async def fetch_activity_outcome_async(self):
            cancel_page.destroyed = True
            raise asyncio.CancelledError()

    cancel_cache = SimpleNamespace(
        load=lambda: ([], None),
        save_server_snapshot=lambda _items: True,
        load_snapshot=lambda: SimpleNamespace(last_successful_sync_at="2026-11-29T10:00:00"),
        record_failed_attempt=lambda _err: (_ for _ in ()).throw(
            AssertionError("record_failed_attempt must not run on CancelledError")
        ),
    )
    cancel_ctrl = _make_sync_controller(
        cancel_page, _CancellingOrchestrator(), cancel_cache
    )
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(cancel_ctrl._perform_data_sync("manual"))
    assert cancel_ctrl._is_loading is False
    assert cancel_ctrl.refresh_btn.disabled is False

    # 2. Session destroyed right before post-commit page.update() MUST NOT jump to except Exception and wipe all_data.
    commit_page = _SwitchableSessionPage()
    failed_attempts = []
    fetched_items = [
        {
            "id": "101",
            "title": "Bài tập lớn",
            "course": "Lập trình mạng",
            "type": "assignment",
            "url": "https://courses.ut.edu.vn/mod/assign/view.php?id=101",
            "deadline": "2026-12-05 23:59:00",
            "urgency": "safe",
            "submission_status": "not_submitted",
            "details": {},
        }
    ]

    class _SuccessOrchestrator:
        is_logged_in = True

        async def fetch_activity_outcome_async(self):
            return FetchOutcome.complete(fetched_items)

        def get_cached_details_snapshot(self):
            return {}

    def _load_snapshot_then_destroy():
        commit_page.destroyed = True
        return SimpleNamespace(last_successful_sync_at="2026-11-29T10:00:00")

    commit_cache = SimpleNamespace(
        load=lambda: ([], None),
        save_server_snapshot=lambda _items: True,
        load_snapshot=_load_snapshot_then_destroy,
        record_failed_attempt=failed_attempts.append,
    )
    commit_ctrl = _make_sync_controller(
        commit_page, _SuccessOrchestrator(), commit_cache
    )
    asyncio.run(commit_ctrl._perform_data_sync("manual"))
    assert failed_attempts == []
    assert len(commit_ctrl.all_data) == 1
    assert commit_ctrl.all_data[0]["id"] == "101"
    assert commit_ctrl._is_loading is False


def test_sanitize_method_channel_payload_handles_cycles_dag_buffers_and_non_finite_floats():
    from datetime import datetime
    from platform_utils.background_sync import sanitize_method_channel_payload

    cyclic_dict: dict = {"name": "loop"}
    cyclic_dict["self"] = cyclic_dict
    cyclic_list: list = ["head"]
    cyclic_list.append(cyclic_list)
    cyclic_dict["items"] = cyclic_list

    sanitized_cycle = sanitize_method_channel_payload(cyclic_dict)
    _assert_standard_message_codec_compatible(sanitized_cycle)
    assert sanitized_cycle == {
        "name": "loop",
        "self": None,
        "items": ["head", None],
    }

    shared_leaf = {"tag": "reused", "at": datetime(2026, 11, 29, 8, 0, 0)}
    dag = {"first": shared_leaf, "second": shared_leaf, "pair": [shared_leaf, shared_leaf]}
    sanitized_dag = sanitize_method_channel_payload(dag)
    _assert_standard_message_codec_compatible(sanitized_dag)
    expected_leaf = {"tag": "reused", "at": "2026-11-29T08:00:00"}
    assert sanitized_dag == {
        "first": expected_leaf,
        "second": expected_leaf,
        "pair": [expected_leaf, expected_leaf],
    }

    edge_values = {
        "ba": bytearray(b"\xde\xad"),
        "mv": memoryview(b"\xbe\xef"),
        "nan": float("nan"),
        "pos_inf": float("inf"),
        "neg_inf": float("-inf"),
        "zero": 0.0,
        "finite": 1.5,
    }
    sanitized_edges = sanitize_method_channel_payload(edge_values)
    _assert_standard_message_codec_compatible(sanitized_edges)
    assert type(sanitized_edges["ba"]) is bytes and sanitized_edges["ba"] == b"\xde\xad"
    assert type(sanitized_edges["mv"]) is bytes and sanitized_edges["mv"] == b"\xbe\xef"
    assert sanitized_edges["nan"] is None
    assert sanitized_edges["pos_inf"] is None
    assert sanitized_edges["neg_inf"] is None
    assert sanitized_edges["zero"] == 0.0
    assert sanitized_edges["finite"] == 1.5


def test_safe_page_helpers_suppress_only_closed_session_runtime_errors():
    from types import SimpleNamespace

    ctrl = AppController.__new__(AppController)

    for closed_msg in (
        "An attempt to fetch destroyed session.",
        "Session closed",
        "Event loop is closed",
        "cannot schedule new futures after shutdown",
    ):
        ctrl.page = SimpleNamespace(
            update=lambda m=closed_msg: (_ for _ in ()).throw(RuntimeError(m))
        )
        assert ctrl._safe_page_update() is False

    ctrl.page = SimpleNamespace(
        update=lambda: (_ for _ in ()).throw(RuntimeError("unexpected layout bug"))
    )
    with pytest.raises(RuntimeError, match="unexpected layout bug"):
        ctrl._safe_page_update()

    class _BuggySessionPage:
        @property
        def session(self):
            raise RuntimeError("unexpected session property bug")

    ctrl.page = _BuggySessionPage()
    with pytest.raises(RuntimeError, match="unexpected session property bug"):
        ctrl._safe_run_task(asyncio.sleep, 0)
    with pytest.raises(RuntimeError, match="unexpected session property bug"):
        ctrl._run_page_task(asyncio.sleep, 0)


