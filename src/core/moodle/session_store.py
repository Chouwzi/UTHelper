"""Pure DI 2-site encrypted Moodle session envelope codec.

Encodes/decodes the compact ``{"v":1,"o":"<user>","s":{"courses":{...},"thnn":{...}}}``
envelope stored in ``settings.MOODLE_SESSION`` (keyring / Android AppSecretVault /
iOS Keychain). Enforces the 2,048-byte UTF-16LE ceiling (safely below Windows
``CredWriteW``'s 2,560-byte cap) and never imports ``config`` or ``platform_utils``.
"""

from __future__ import annotations

import json
import math
from typing import Any, Callable

from core.moodle.capability_gate import normalize_origin
from core.moodle.ports import PersistedSiteSession

MAX_SESSION_BLOB_UTF16LE_BYTES = 2048
SCHEMA_VERSION = 1

_ORIGIN_TO_SITE_KEY: dict[str, str] = {
    "https://courses.ut.edu.vn": "courses",
    "https://thnn.ut.edu.vn": "thnn",
}

_VALID_SAME_SITE: dict[str, str] = {
    "none": "None",
    "lax": "Lax",
    "strict": "Strict",
    "": "",
}


def _has_control_or_space(value: str) -> bool:
    return any(
        ch == ";" or ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value
    )


def _normalize_username(username: object) -> str:
    if not isinstance(username, str):
        return ""
    cleaned = username.strip()
    if not cleaned or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        return ""
    return cleaned.casefold()


def _site_key_for_origin(origin: object) -> str:
    if not isinstance(origin, str):
        return ""
    norm = normalize_origin(origin)
    if not norm:
        return ""
    return _ORIGIN_TO_SITE_KEY.get(norm, norm)


def _normalize_same_site(raw: object) -> str | None:
    if raw is None:
        return ""
    if not isinstance(raw, str):
        return None
    return _VALID_SAME_SITE.get(raw.strip().casefold())


def _parse_envelope(raw_blob: object, expected_owner: str) -> dict[str, dict[str, Any]]:
    """Return validated ``sites`` dict for ``expected_owner`` or empty dict if absent/mismatched."""
    if not isinstance(raw_blob, str) or not raw_blob.strip():
        return {}
    try:
        parsed = json.loads(raw_blob)
    except (ValueError, TypeError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    if parsed.get("v") != SCHEMA_VERSION:
        return {}
    owner = _normalize_username(parsed.get("o"))
    if not owner or owner != expected_owner:
        return {}
    sites = parsed.get("s")
    if not isinstance(sites, dict):
        return {}
    clean_sites: dict[str, dict[str, Any]] = {}
    for key, val in sites.items():
        if isinstance(key, str) and key and isinstance(val, dict):
            clean_sites[key] = dict(val)
    return clean_sites


def _encode_site_entry(session: PersistedSiteSession) -> dict[str, Any] | None:
    if not isinstance(session, PersistedSiteSession):
        return None
    cookie_name = str(session.cookie_name or "").strip()
    cookie_value = str(session.cookie_value or "")
    moodle_id = str(session.moodle_id_cookie or "")
    sesskey = str(session.sesskey or "")
    if not cookie_name or _has_control_or_space(cookie_name):
        return None
    if not cookie_value or _has_control_or_space(cookie_value):
        return None
    if moodle_id and _has_control_or_space(moodle_id):
        return None
    if sesskey and _has_control_or_space(sesskey):
        return None
    same_site = _normalize_same_site(session.same_site)
    if same_site is None:
        return None

    saved_at_raw = session.saved_at
    if isinstance(saved_at_raw, bool) or not isinstance(saved_at_raw, (int, float)):
        return None
    if not math.isfinite(float(saved_at_raw)) or float(saved_at_raw) < 0.0:
        return None
    saved_ts = int(saved_at_raw)

    user_id = session.user_id
    if user_id is not None:
        if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
            return None

    entry: dict[str, Any] = {
        "n": cookie_name,
        "v": cookie_value,
        "k": sesskey,
        "t": saved_ts,
        "sec": 1 if session.secure else 0,
        "ho": 1 if session.http_only else 0,
        "ss": same_site,
    }
    if moodle_id:
        entry["mid"] = moodle_id
    if user_id is not None:
        entry["u"] = user_id
    return entry


def _decode_site_entry(entry: dict[str, Any]) -> PersistedSiteSession | None:
    cookie_name = entry.get("n", "MoodleSession")
    cookie_value = entry.get("v", "")
    moodle_id = entry.get("mid", "")
    sesskey = entry.get("k", "")
    if not isinstance(cookie_name, str) or not cookie_name or _has_control_or_space(cookie_name):
        return None
    if not isinstance(cookie_value, str) or not cookie_value or _has_control_or_space(cookie_value):
        return None
    if not isinstance(moodle_id, str) or (moodle_id and _has_control_or_space(moodle_id)):
        return None
    if not isinstance(sesskey, str) or (sesskey and _has_control_or_space(sesskey)):
        return None

    raw_uid = entry.get("u")
    user_id: int | None
    if raw_uid is None:
        user_id = None
    elif isinstance(raw_uid, bool) or not isinstance(raw_uid, int) or raw_uid <= 0:
        return None
    else:
        user_id = raw_uid

    raw_ts = entry.get("t", 0)
    if isinstance(raw_ts, bool) or not isinstance(raw_ts, (int, float)):
        return None
    if not math.isfinite(float(raw_ts)) or float(raw_ts) < 0.0:
        return None

    same_site = _normalize_same_site(entry.get("ss", "Lax"))
    if same_site is None:
        return None

    return PersistedSiteSession(
        cookie_name=cookie_name,
        cookie_value=cookie_value,
        moodle_id_cookie=moodle_id,
        sesskey=sesskey,
        user_id=user_id,
        saved_at=float(raw_ts),
        secure=bool(entry.get("sec", 1)),
        http_only=bool(entry.get("ho", 1)),
        same_site=same_site,
    )


class MoodleSessionStore:
    """Compact 2-site session envelope store implementing ``SessionStorePort``."""

    SCHEMA_VERSION = SCHEMA_VERSION
    MAX_UTF16LE_BYTES = MAX_SESSION_BLOB_UTF16LE_BYTES

    def __init__(
        self,
        read_blob: Callable[[], str],
        update_blob: Callable[[Callable[[str], str], str], bool],
    ) -> None:
        if not callable(read_blob) or not callable(update_blob):
            raise TypeError("read_blob and update_blob must be callable")
        self._read_blob = read_blob
        self._update_blob = update_blob

    def load_site_session(
        self, origin: str, username: str
    ) -> PersistedSiteSession | None:
        site_key = _site_key_for_origin(origin)
        owner = _normalize_username(username)
        if not site_key or not owner:
            return None
        try:
            raw_blob = self._read_blob()
        except Exception:
            return None
        sites = _parse_envelope(raw_blob, owner)
        entry = sites.get(site_key)
        if not isinstance(entry, dict):
            return None
        return _decode_site_entry(entry)

    def save_site_session(
        self, origin: str, username: str, session: PersistedSiteSession
    ) -> bool:
        site_key = _site_key_for_origin(origin)
        owner = _normalize_username(username)
        if not site_key or not owner:
            return False
        encoded_entry = _encode_site_entry(session)
        if encoded_entry is None:
            return False

        rejected = False

        def _mutator(old_blob: str) -> str:
            nonlocal rejected
            sites = _parse_envelope(old_blob, owner)
            sites[site_key] = encoded_entry
            envelope = {
                "v": SCHEMA_VERSION,
                "o": owner,
                "s": sites,
            }
            serialized = json.dumps(
                envelope,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            )
            if len(serialized.encode("utf-16-le")) > self.MAX_UTF16LE_BYTES:
                rejected = True
                return old_blob
            return serialized

        try:
            ok = bool(self._update_blob(_mutator, owner))
        except Exception:
            return False
        if rejected:
            return False
        return ok

    def clear_site_session(self, origin: str, username: str) -> bool:
        site_key = _site_key_for_origin(origin)
        owner = _normalize_username(username)
        if not site_key or not owner:
            return False

        def _mutator(old_blob: str) -> str:
            sites = _parse_envelope(old_blob, owner)
            sites.pop(site_key, None)
            if not sites:
                return ""
            envelope = {
                "v": SCHEMA_VERSION,
                "o": owner,
                "s": sites,
            }
            return json.dumps(
                envelope,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            )

        try:
            return bool(self._update_blob(_mutator, owner))
        except Exception:
            return False

    def clear_all(self, username: str) -> bool:
        owner = _normalize_username(username)
        if not owner:
            return False
        try:
            return bool(self._update_blob(lambda _old: "", owner))
        except Exception:
            return False
