"""Authorized personal Telegram account activity source (optional Telethon).

Provides read-only, metadata-only activity polling over the official Telegram
MTProto API via the optional ``telethon`` dependency:

- ``telegram_channel``: broadcast channels only (``@username``, ``username``,
  bare ``https://t.me/<username>``, or marked ``-100<channel_id>``).
- ``telegram_sender``: matched 1-to-1 private chat incoming messages only
  (``@username``, ``username``, bare ``https://t.me/<username>``, or positive
  numeric Telegram user ID). Phone numbers, invite links, and group chats are
  rejected.

Each returned tuple is ``(stable_id, original_date_utc, public_url)``. Message
text, captions, media, and DM content are never accessed, returned, logged, or
persisted.

CLI entry points:
- ``python -m igris.tasks.telegram_account login`` (interactive TTY login)
- ``python -m igris.tasks.telegram_account status`` (non-secret availability)

Credentials are read from ``TELEGRAM_API_ID`` / ``TELEGRAM_API_HASH`` when both
are set, otherwise from ``<config_dir>/telegram_account/credentials.json``
written by ``login``. Session data is stored at
``<config_dir>/telegram_account/telegram_account.session``.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import importlib.util
import json
import os
import re
import sqlite3
import stat
import sys
import tempfile
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from igris.core.paths import get_config_dir
from igris.security.file_utils import secure_mkdir, secure_write_json

KIND_CHANNEL = "telegram_channel"
KIND_SENDER = "telegram_sender"
VALID_KINDS = frozenset({KIND_CHANNEL, KIND_SENDER})

DEFAULT_FETCH_LIMIT = 20
MAX_FETCH_LIMIT = 100

SESSION_DIR_NAME = "telegram_account"
SESSION_FILE_NAME = "telegram_account.session"
CREDENTIALS_FILE_NAME = "credentials.json"
ENV_API_ID = "TELEGRAM_API_ID"
ENV_API_HASH = "TELEGRAM_API_HASH"

_SQLITE_SIDECAR_SUFFIXES = ("-journal", "-wal", "-shm")

_MAX_TARGET_LEN = 256
_MAX_API_ID = (1 << 31) - 1
_MAX_INT64 = (1 << 63) - 1

# Telegram usernames: 4..32 chars (4-char collectible usernames allowed),
# starting with an ASCII letter, ending with an ASCII alphanumeric char, and
# containing no consecutive underscores.
_USERNAME_RE = re.compile(r"^[A-Za-z](?:[A-Za-z0-9]|_(?!_)){2,30}[A-Za-z0-9]$")
_POSITIVE_ID_RE = re.compile(r"^[1-9][0-9]{0,18}$")
_MARKED_CHANNEL_ID_RE = re.compile(r"^-100([1-9][0-9]{0,18})$")
_API_HASH_RE = re.compile(r"^[0-9a-fA-F]{32}$")

_ERROR_MESSAGES: dict[str, str] = {
    "telethon_not_installed": "Optional dependency 'telethon' is not installed.",
    "not_configured": (
        "Personal Telegram account session or API credentials are not configured."
    ),
    "invalid_credentials": "Configured Telegram API credentials are invalid.",
    "insecure_permissions": "Local Telegram account files have insecure permissions.",
    "unsafe_path": "Local Telegram account storage path is unsafe.",
    "session_unauthorized": "Local Telegram account session is not authorized.",
    "session_unavailable": "Local Telegram account session could not be opened.",
    "target_not_found": "Requested Telegram target could not be resolved.",
    "target_inaccessible": "Requested Telegram target is not accessible.",
    "target_type_mismatch": (
        "Resolved Telegram entity does not match the requested kind."
    ),
    "target_identity_mismatch": (
        "Resolved Telegram entity does not match the requested identifier."
    ),
    "rate_limited": "Telegram rate limit reached.",
    "network_error": (
        "Telegram API request failed due to a connection or timeout error."
    ),
    "rpc_error": "Telegram API rejected the request.",
    "login_failed": "Interactive Telegram login did not complete.",
    "login_cancelled": "Interactive Telegram login was cancelled.",
    "invalid_login_phone": (
        "Enter the phone number on your Telegram account in international format, "
        "including the country code."
    ),
    "login_phone_unavailable": (
        "Telegram could not use that phone number. Check that it belongs to an "
        "existing Telegram account."
    ),
    "login_code_not_sent": (
        "Telegram did not issue a login code. Check the account number and try the "
        "login command again."
    ),
    "login_code_invalid": (
        "Telegram rejected the login code. Run the login command again and use the "
        "newest code."
    ),
    "login_code_expired": (
        "The Telegram login code expired. Run the login command again for a fresh code."
    ),
    "login_password_invalid": (
        "Telegram rejected the two-step verification password. Run the login command "
        "again."
    ),
    "login_redirect_failed": (
        "Telegram redirected sign-in repeatedly. Wait briefly and run the login "
        "command again."
    ),
    "unexpected_error": "Unexpected Telegram account error.",
}

_LOGIN_RPC_ERRORS = {
    "invalid_credentials": ("ApiIdInvalidError",),
    "invalid_login_phone": ("PhoneNumberInvalidError",),
    "login_phone_unavailable": ("PhoneNumberUnoccupiedError", "PhoneNumberBannedError"),
    "login_code_invalid": ("PhoneCodeInvalidError", "PhoneCodeEmptyError"),
    "login_code_expired": (
        "PhoneCodeExpiredError",
        "PhoneCodeHashEmptyError",
        "AuthRestartError",
    ),
    "login_password_invalid": ("PasswordHashInvalidError",),
    "rate_limited": ("PhoneNumberFloodError", "PhonePasswordFloodError"),
    "login_redirect_failed": (
        "PhoneMigrateError",
        "NetworkMigrateError",
        "UserMigrateError",
    ),
}


class TelegramAccountError(RuntimeError):
    """Sanitized exception that never carries secrets, raw RPC text, or DM content."""

    def __init__(
        self,
        code: str,
        message: str | None = None,
        *,
        retry_after_seconds: int | None = None,
    ) -> None:
        self.code = code
        self.retry_after_seconds = retry_after_seconds
        super().__init__(
            message or _ERROR_MESSAGES.get(code, _ERROR_MESSAGES["unexpected_error"])
        )


@dataclass(frozen=True)
class _TelethonAPI:
    client_cls: Any
    types: Any
    errors: Any


@dataclass(frozen=True)
class _ValidatedTarget:
    kind: str
    is_numeric: bool
    lookup: str | int
    numeric_id: int | None
    username: str | None


def _storage_dir() -> Path:
    return get_config_dir() / SESSION_DIR_NAME


def _session_path() -> Path:
    return _storage_dir() / SESSION_FILE_NAME


def _credentials_path() -> Path:
    return _storage_dir() / CREDENTIALS_FILE_NAME


def _sidecar_paths(session_path: Path) -> tuple[Path, ...]:
    return tuple(
        session_path.with_name(session_path.name + suffix)
        for suffix in _SQLITE_SIDECAR_SUFFIXES
    )


def _is_positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _is_valid_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _check_existing_path(
    path: Path,
    *,
    expect_dir: bool,
    enforce_mode: bool = True,
) -> os.stat_result | None:
    """Validate an existing storage path without following symlinks."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        raise TelegramAccountError("unsafe_path") from None

    if stat.S_ISLNK(st.st_mode):
        raise TelegramAccountError("unsafe_path")
    if expect_dir:
        if not stat.S_ISDIR(st.st_mode):
            raise TelegramAccountError("unsafe_path")
    elif not stat.S_ISREG(st.st_mode):
        raise TelegramAccountError("unsafe_path")

    if enforce_mode and os.name != "nt" and (st.st_mode & 0o077):
        raise TelegramAccountError("insecure_permissions")
    return st


def _chmod_owner_only(path: Path, mode: int = 0o600) -> None:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    except OSError:
        raise TelegramAccountError("unsafe_path") from None

    if stat.S_ISLNK(st.st_mode):
        raise TelegramAccountError("unsafe_path")
    if mode == 0o600 and not stat.S_ISREG(st.st_mode):
        raise TelegramAccountError("unsafe_path")
    try:
        os.chmod(path, mode)
    except OSError:
        raise TelegramAccountError("insecure_permissions") from None


def _is_telethon_installed() -> bool:
    if "telethon" in sys.modules:
        return sys.modules["telethon"] is not None
    try:
        return importlib.util.find_spec("telethon") is not None
    except (ImportError, ValueError):
        return False


def _import_telethon() -> _TelethonAPI:
    try:
        from telethon import TelegramClient, errors
        from telethon.tl import types
    except ImportError:
        raise TelegramAccountError("telethon_not_installed") from None
    return _TelethonAPI(client_cls=TelegramClient, types=types, errors=errors)


def _parse_api_id(raw: Any) -> int:
    if _is_positive_int(raw):
        value = int(raw)
    elif isinstance(raw, str):
        text = raw.strip()
        if not _POSITIVE_ID_RE.fullmatch(text):
            raise TelegramAccountError("invalid_credentials")
        value = int(text)
    else:
        raise TelegramAccountError("invalid_credentials")

    if value < 1 or value > _MAX_API_ID:
        raise TelegramAccountError("invalid_credentials")
    return value


def _parse_api_hash(raw: Any) -> str:
    if not isinstance(raw, str):
        raise TelegramAccountError("invalid_credentials")
    text = raw.strip()
    if not _API_HASH_RE.fullmatch(text):
        raise TelegramAccountError("invalid_credentials")
    return text.lower()


def _load_api_credentials() -> tuple[tuple[int, str], str]:
    """Load and validate Telegram API credentials from env or config dir."""
    env_id = os.environ.get(ENV_API_ID)
    env_hash = os.environ.get(ENV_API_HASH)
    has_env_id = env_id is not None and env_id.strip() != ""
    has_env_hash = env_hash is not None and env_hash.strip() != ""

    if has_env_id or has_env_hash:
        if not (has_env_id and has_env_hash):
            raise TelegramAccountError("invalid_credentials")
        return (_parse_api_id(env_id), _parse_api_hash(env_hash)), "env"

    storage_dir = _storage_dir()
    _check_existing_path(storage_dir, expect_dir=True)
    creds_path = _credentials_path()
    if _check_existing_path(creds_path, expect_dir=False) is None:
        raise TelegramAccountError("not_configured")

    try:
        raw_text = creds_path.read_text(encoding="utf-8")
        payload = json.loads(raw_text)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        raise TelegramAccountError("invalid_credentials") from None

    if not isinstance(payload, dict):
        raise TelegramAccountError("invalid_credentials")

    api_id = _parse_api_id(payload.get("api_id"))
    api_hash = _parse_api_hash(payload.get("api_hash"))
    return (api_id, api_hash), "file"


def _parse_tme_username(text: str) -> str | None:
    parsed = urlsplit(text)
    if parsed.scheme != "https":
        return None
    if parsed.netloc.lower() != "t.me":
        return None
    if parsed.query or parsed.fragment:
        return None
    path = parsed.path
    if not path.startswith("/") or path.count("/") != 1:
        return None
    username = path[1:]
    if not _USERNAME_RE.fullmatch(username):
        return None
    return username.lower()


def _validate_target(kind: str, target: str) -> _ValidatedTarget:
    if not isinstance(kind, str) or kind not in VALID_KINDS:
        raise ValueError("Unsupported Telegram activity kind.")

    kind_label = "channel" if kind == KIND_CHANNEL else "sender"
    if not isinstance(target, str) or _has_control_chars(target):
        raise ValueError(f"Invalid Telegram {kind_label} identifier.")

    raw = target.strip()
    if not raw or len(raw) > _MAX_TARGET_LEN or any(ch.isspace() for ch in raw):
        raise ValueError(f"Invalid Telegram {kind_label} identifier.")

    if "://" in raw:
        username = _parse_tme_username(raw)
        if username is None:
            raise ValueError(f"Invalid Telegram {kind_label} identifier.")
        return _ValidatedTarget(
            kind=kind,
            is_numeric=False,
            lookup=username,
            numeric_id=None,
            username=username,
        )

    if kind == KIND_CHANNEL:
        match = _MARKED_CHANNEL_ID_RE.fullmatch(raw)
        if match is not None:
            channel_id = int(match.group(1))
            if channel_id < 1 or channel_id > _MAX_INT64:
                raise ValueError("Invalid Telegram channel identifier.")
            return _ValidatedTarget(
                kind=kind,
                is_numeric=True,
                lookup=int(raw),
                numeric_id=channel_id,
                username=None,
            )
    else:
        if _POSITIVE_ID_RE.fullmatch(raw):
            user_id = int(raw)
            if user_id < 1 or user_id > _MAX_INT64:
                raise ValueError("Invalid Telegram sender identifier.")
            return _ValidatedTarget(
                kind=kind,
                is_numeric=True,
                lookup=user_id,
                numeric_id=user_id,
                username=None,
            )

    if raw.startswith("@@"):
        raise ValueError(f"Invalid Telegram {kind_label} identifier.")
    candidate = raw[1:] if raw.startswith("@") else raw
    if not _USERNAME_RE.fullmatch(candidate):
        raise ValueError(f"Invalid Telegram {kind_label} identifier.")

    normalized = candidate.lower()
    return _ValidatedTarget(
        kind=kind,
        is_numeric=False,
        lookup=normalized,
        numeric_id=None,
        username=normalized,
    )


def _validate_limit(limit: int) -> int:
    if not _is_positive_int(limit) or limit > MAX_FETCH_LIMIT:
        raise ValueError("Invalid fetch limit.")
    return limit


def _normalize_utc(value: Any) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iter_active_usernames(entity: Any) -> Iterable[str]:
    primary = getattr(entity, "username", None)
    if isinstance(primary, str) and primary:
        yield primary
    extra = getattr(entity, "usernames", None)
    if extra is None or isinstance(extra, (str, bytes)):
        return
    try:
        iterator = iter(extra)
    except TypeError:
        return
    for item in iterator:
        if not bool(getattr(item, "active", False)):
            continue
        uname = getattr(item, "username", None)
        if isinstance(uname, str) and uname:
            yield uname


def _entity_matches_username(entity: Any, expected_lower: str) -> bool:
    return any(
        uname.casefold() == expected_lower for uname in _iter_active_usernames(entity)
    )


def _public_channel_username(entity: Any) -> str:
    for uname in _iter_active_usernames(entity):
        if _USERNAME_RE.fullmatch(uname):
            return uname
    return ""


def _error_types(errors_mod: Any, *names: str) -> tuple[type[BaseException], ...]:
    found: list[type[BaseException]] = []
    for name in names:
        candidate = getattr(errors_mod, name, None)
        if isinstance(candidate, type) and issubclass(candidate, BaseException):
            found.append(candidate)
    return tuple(found)


def _sanitize_exception(
    exc: BaseException, errors_mod: Any, *, login_step: str | None = None
) -> TelegramAccountError:
    if isinstance(exc, TelegramAccountError):
        return exc

    flood_types = _error_types(errors_mod, "FloodWaitError")
    if flood_types and isinstance(exc, flood_types):
        raw_seconds = getattr(exc, "seconds", None)
        wait_seconds = (
            raw_seconds if _is_valid_int(raw_seconds) and raw_seconds >= 0 else None
        )
        message = (
            f"Telegram rate limit reached; retry after {wait_seconds}s."
            if wait_seconds is not None
            else _ERROR_MESSAGES["rate_limited"]
        )
        return TelegramAccountError(
            "rate_limited", message, retry_after_seconds=wait_seconds
        )

    private_types = _error_types(errors_mod, "ChannelPrivateError")
    if private_types and isinstance(exc, private_types):
        return TelegramAccountError("target_inaccessible")

    not_found_types = _error_types(
        errors_mod,
        "UsernameNotOccupiedError",
        "UsernameInvalidError",
        "ChannelInvalidError",
        "ChatInvalidError",
        "PeerIdInvalidError",
        "UserIdInvalidError",
    )
    if login_step is not None:
        for code, names in _LOGIN_RPC_ERRORS.items():
            if isinstance(exc, _error_types(errors_mod, *names)):
                return TelegramAccountError(code)
        if isinstance(exc, ValueError):
            return TelegramAccountError(
                {
                    "connect": "network_error",
                    "send_code": "login_code_not_sent",
                    "verify_code": "login_code_invalid",
                    "verify_password": "login_password_invalid",
                }.get(login_step, "login_failed")
            )
    elif isinstance(exc, ValueError) or isinstance(exc, not_found_types):
        return TelegramAccountError("target_not_found")

    auth_types = _error_types(
        errors_mod,
        "AuthKeyError",
        "AuthKeyNotFound",
        "AuthKeyUnregisteredError",
        "SessionRevokedError",
        "SessionExpiredError",
        "UserDeactivatedError",
        "UserDeactivatedBanError",
        "UnauthorizedError",
    )
    if auth_types and isinstance(exc, auth_types):
        return TelegramAccountError("session_unauthorized")

    if isinstance(exc, sqlite3.Error):
        return TelegramAccountError("session_unavailable")

    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, ConnectionError)):
        return TelegramAccountError("network_error")

    if isinstance(exc, OSError):
        return TelegramAccountError("session_unavailable")

    rpc_types = _error_types(errors_mod, "RPCError")
    if rpc_types and isinstance(exc, rpc_types):
        return TelegramAccountError("rpc_error")

    return TelegramAccountError("unexpected_error")


def _build_client(
    api: _TelethonAPI,
    session_path: Path,
    api_id: int,
    api_hash: str,
    *,
    login: bool = False,
) -> Any:
    return api.client_cls(
        str(session_path),
        api_id,
        api_hash,
        connection_retries=0,
        # The sign-in RPC may need to be sent again after Telegram moves it to another
        # DC.
        request_retries=2 if login else 0,
        raise_last_call_error=login,
        retry_delay=0,
        auto_reconnect=False,
        flood_sleep_threshold=0,
        receive_updates=False,
        catch_up=False,
    )


async def _safe_disconnect(client: Any) -> None:
    if client is None:
        return
    try:
        await client.disconnect()
    except Exception:
        pass
    finally:
        session = getattr(client, "session", None)
        close = getattr(session, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass


def _resolve_lookup_ref(validated: _ValidatedTarget, tl_types: Any) -> Any:
    if not validated.is_numeric:
        return validated.lookup
    if validated.kind == KIND_CHANNEL:
        peer_cls = getattr(tl_types, "PeerChannel", None)
        return (
            peer_cls(validated.numeric_id) if callable(peer_cls) else validated.lookup
        )
    peer_cls = getattr(tl_types, "PeerUser", None)
    return peer_cls(validated.numeric_id) if callable(peer_cls) else validated.lookup


def _validate_and_build_peer(
    entity: Any,
    validated: _ValidatedTarget,
    tl_types: Any,
) -> tuple[int, Any, str]:
    if validated.kind == KIND_CHANNEL:
        if not isinstance(entity, tl_types.Channel):
            raise TelegramAccountError("target_type_mismatch")
        if not bool(getattr(entity, "broadcast", False)) or bool(
            getattr(entity, "megagroup", False)
        ):
            raise TelegramAccountError("target_type_mismatch")
        if bool(getattr(entity, "min", False)):
            raise TelegramAccountError("target_identity_mismatch")

        channel_id = getattr(entity, "id", None)
        if not _is_positive_int(channel_id):
            raise TelegramAccountError("target_identity_mismatch")
        if validated.is_numeric:
            if channel_id != validated.numeric_id:
                raise TelegramAccountError("target_identity_mismatch")
        elif validated.username is None or not _entity_matches_username(
            entity, validated.username
        ):
            raise TelegramAccountError("target_identity_mismatch")

        access_hash = getattr(entity, "access_hash", None)
        if not _is_valid_int(access_hash):
            raise TelegramAccountError("target_identity_mismatch")

        peer = tl_types.InputPeerChannel(channel_id, access_hash)
        public_username = _public_channel_username(entity)
        return channel_id, peer, public_username

    if not isinstance(entity, tl_types.User):
        raise TelegramAccountError("target_type_mismatch")
    if bool(getattr(entity, "is_self", False)):
        raise TelegramAccountError("target_type_mismatch")
    if bool(getattr(entity, "min", False)):
        raise TelegramAccountError("target_identity_mismatch")

    user_id = getattr(entity, "id", None)
    if not _is_positive_int(user_id):
        raise TelegramAccountError("target_identity_mismatch")
    if validated.is_numeric:
        if user_id != validated.numeric_id:
            raise TelegramAccountError("target_identity_mismatch")
    elif validated.username is None or not _entity_matches_username(
        entity, validated.username
    ):
        raise TelegramAccountError("target_identity_mismatch")

    access_hash = getattr(entity, "access_hash", None)
    if not _is_valid_int(access_hash):
        raise TelegramAccountError("target_identity_mismatch")

    peer = tl_types.InputPeerUser(user_id, access_hash)
    return user_id, peer, ""


def _extract_activity(
    messages: Any,
    validated: _ValidatedTarget,
    entity_id: int,
    public_username: str,
    tl_types: Any,
) -> list[tuple[str, datetime, str]]:
    """Extract only metadata tuples; never touch message text, media, or DM content."""
    results_by_id: dict[str, tuple[str, datetime, str]] = {}

    for msg in messages or ():
        if not isinstance(msg, tl_types.Message):
            continue
        if getattr(msg, "action", None) is not None:
            continue

        msg_id = getattr(msg, "id", None)
        if not _is_positive_int(msg_id):
            continue

        peer_id = getattr(msg, "peer_id", None)
        if validated.kind == KIND_CHANNEL:
            if not isinstance(peer_id, tl_types.PeerChannel):
                continue
            if getattr(peer_id, "channel_id", None) != entity_id:
                continue
            url = f"https://t.me/{public_username}/{msg_id}" if public_username else ""
        else:
            # Fail closed: require explicitly incoming message in the matched
            # private chat by that exact peer.
            if getattr(msg, "out", None) is not False:
                continue
            if not isinstance(peer_id, tl_types.PeerUser):
                continue
            if getattr(peer_id, "user_id", None) != entity_id:
                continue

            from_id = getattr(msg, "from_id", None)
            if from_id is not None:
                if not isinstance(from_id, tl_types.PeerUser):
                    continue
                if getattr(from_id, "user_id", None) != entity_id:
                    continue

            sender_id = getattr(msg, "sender_id", None)
            if sender_id is not None:
                if not _is_positive_int(sender_id) or sender_id != entity_id:
                    continue

            url = ""

        original_date = _normalize_utc(getattr(msg, "date", None))
        if original_date is None:
            continue

        stable_id = f"{validated.kind}:{entity_id}:{msg_id}"
        if stable_id not in results_by_id:
            results_by_id[stable_id] = (stable_id, original_date, url)

    return sorted(
        results_by_id.values(), key=lambda item: (item[1], item[0]), reverse=True
    )


def _check_session_paths_for_fetch() -> Path:
    storage_dir = _storage_dir()
    _check_existing_path(storage_dir, expect_dir=True)
    session_path = _session_path()
    st = _check_existing_path(session_path, expect_dir=False)
    for sidecar in _sidecar_paths(session_path):
        _check_existing_path(sidecar, expect_dir=False)
    if st is None or st.st_size <= 0:
        raise TelegramAccountError("not_configured")
    return session_path


def _secure_session_files(session_path: Path) -> None:
    for candidate in (session_path, *_sidecar_paths(session_path)):
        try:
            _chmod_owner_only(candidate, 0o600)
        except TelegramAccountError:
            pass


async def fetch_telegram_activity(
    kind: str,
    target: str,
    *,
    limit: int = DEFAULT_FETCH_LIMIT,
) -> list[tuple[str, datetime, str]]:
    """Fetch metadata-only activity from an authorized personal Telegram account.

    Returns a newest-first list of ``(stable_id, original_date_utc, public_url)``
    tuples. For ``telegram_sender``, only incoming messages from that exact
    private peer chat are included and ``public_url`` is always ``""``.
    """
    validated = _validate_target(kind, target)
    checked_limit = _validate_limit(limit)

    api = _import_telethon()
    session_path = _check_session_paths_for_fetch()
    (api_id, api_hash), _source = _load_api_credentials()

    client: Any = None
    try:
        client = _build_client(api, session_path, api_id, api_hash)
        await client.connect()
        if not await client.is_user_authorized():
            raise TelegramAccountError("session_unauthorized")

        lookup_ref = _resolve_lookup_ref(validated, api.types)
        entity = await client.get_entity(lookup_ref)
        entity_id, peer, public_username = _validate_and_build_peer(
            entity, validated, api.types
        )
        messages = await client.get_messages(peer, limit=checked_limit)
        return _extract_activity(
            messages, validated, entity_id, public_username, api.types
        )
    except asyncio.CancelledError:
        raise
    except TelegramAccountError:
        raise
    except Exception as exc:
        raise _sanitize_exception(exc, api.errors) from None
    finally:
        await _safe_disconnect(client)
        _secure_session_files(session_path)


def get_telegram_account_status() -> dict[str, Any]:
    """Report non-secret local availability without opening the session or network."""
    telethon_installed = _is_telethon_installed()
    storage_dir = _storage_dir()
    session_path = _session_path()
    creds_path = _credentials_path()

    permissions_ok = True
    path_error: str | None = None
    session_present = False
    credentials_configured = False
    credentials_source = "none"

    try:
        _check_existing_path(storage_dir, expect_dir=True)
        session_st = _check_existing_path(session_path, expect_dir=False)
        for sidecar in _sidecar_paths(session_path):
            _check_existing_path(sidecar, expect_dir=False)
        session_present = session_st is not None and session_st.st_size > 0
        _check_existing_path(creds_path, expect_dir=False)
    except TelegramAccountError as exc:
        permissions_ok = False
        path_error = exc.code

    if path_error is None:
        try:
            _creds, credentials_source = _load_api_credentials()
            credentials_configured = True
        except TelegramAccountError as exc:
            if exc.code == "not_configured":
                credentials_source = "none"
            elif exc.code == "invalid_credentials":
                credentials_source = "invalid"
            else:
                permissions_ok = False
                path_error = exc.code

    if path_error is not None:
        status = path_error
    elif not telethon_installed:
        status = "telethon_not_installed"
    elif credentials_source == "invalid":
        status = "invalid_credentials"
    elif not credentials_configured or not session_present:
        status = "not_configured"
    else:
        status = "ready"

    available = status == "ready"
    return {
        "telethon_installed": telethon_installed,
        "session_present": session_present,
        "credentials_configured": credentials_configured,
        "credentials_source": credentials_source,
        "permissions_ok": permissions_ok,
        "available": available,
        "status": status,
    }


def _create_private_temp_session(storage_dir: Path) -> Path:
    fd, tmp_name = tempfile.mkstemp(
        prefix=".telegram_account.",
        suffix=".session",
        dir=str(storage_dir),
    )
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
    finally:
        os.close(fd)
    tmp_path = Path(tmp_name)
    _chmod_owner_only(tmp_path, 0o600)
    return tmp_path


def _unlink_if_regular(path: Path) -> None:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    except OSError:
        return
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _cleanup_temp_session(tmp_session: Path) -> None:
    for sidecar in _sidecar_paths(tmp_session):
        _unlink_if_regular(sidecar)
    _unlink_if_regular(tmp_session)


def _finalize_temp_session(
    tmp_session: Path,
    session_path: Path,
    creds_path: Path,
    api_id: int,
    api_hash: str,
) -> None:
    wal_path = tmp_session.with_name(tmp_session.name + "-wal")
    wal_st = _check_existing_path(wal_path, expect_dir=False, enforce_mode=False)
    if wal_st is not None and wal_st.st_size > 0:
        raise TelegramAccountError("login_failed")

    for sidecar in _sidecar_paths(tmp_session):
        _unlink_if_regular(sidecar)

    _check_existing_path(session_path, expect_dir=False, enforce_mode=False)
    for sidecar in _sidecar_paths(session_path):
        _check_existing_path(sidecar, expect_dir=False, enforce_mode=False)
    _check_existing_path(creds_path, expect_dir=False, enforce_mode=False)

    secure_write_json(creds_path, {"api_id": api_id, "api_hash": api_hash}, mode=0o600)

    for sidecar in _sidecar_paths(session_path):
        _unlink_if_regular(sidecar)

    os.replace(tmp_session, session_path)
    _chmod_owner_only(session_path, 0o600)


def _prompt_non_empty(
    prompt_fn: Callable[[str], str],
    label: str,
    *,
    strip: bool = True,
    max_len: int = 128,
) -> str:
    raw = prompt_fn(label)
    if not isinstance(raw, str):
        raise TelegramAccountError("login_failed")
    value = raw.strip() if strip else raw
    if not value or len(value) > max_len or "\x00" in value:
        raise TelegramAccountError("login_failed")
    if strip and _has_control_chars(value):
        raise TelegramAccountError("login_failed")
    return value


def _login_phone(value: str) -> str:
    phone = re.sub(r"[\s()-]", "", value)
    if not re.fullmatch(r"\+?[1-9][0-9]{4,14}", phone):
        raise TelegramAccountError("invalid_login_phone")
    return "+" + phone.lstrip("+")


async def interactive_login(
    *,
    input_fn: Callable[[str], str] | None = None,
    secret_input_fn: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Interactively authorize a personal Telegram session in ``get_config_dir()``.

    Uses ``TELEGRAM_API_ID`` / ``TELEGRAM_API_HASH`` when both are set, else
    prompts locally. Authenticates into a private temporary session file and
    atomically replaces the target session only after authorization succeeds.
    """
    if input_fn is None and secret_input_fn is None:
        if not sys.stdin or not sys.stdin.isatty():
            raise TelegramAccountError(
                "login_failed", "Interactive Telegram login requires a TTY."
            )

    prompt_plain = input_fn or input
    prompt_secret = secret_input_fn or getpass.getpass

    api = _import_telethon()

    storage_dir = _storage_dir()
    _check_existing_path(storage_dir, expect_dir=True, enforce_mode=False)
    secure_mkdir(storage_dir, mode=0o700)
    _check_existing_path(storage_dir, expect_dir=True)

    session_path = _session_path()
    creds_path = _credentials_path()
    _check_existing_path(session_path, expect_dir=False, enforce_mode=False)
    for sidecar in _sidecar_paths(session_path):
        _check_existing_path(sidecar, expect_dir=False, enforce_mode=False)
    _check_existing_path(creds_path, expect_dir=False, enforce_mode=False)

    env_id = os.environ.get(ENV_API_ID)
    env_hash = os.environ.get(ENV_API_HASH)
    has_env_id = env_id is not None and env_id.strip() != ""
    has_env_hash = env_hash is not None and env_hash.strip() != ""

    try:
        if has_env_id or has_env_hash:
            if not (has_env_id and has_env_hash):
                raise TelegramAccountError("invalid_credentials")
            api_id = _parse_api_id(env_id)
            api_hash = _parse_api_hash(env_hash)
        else:
            api_id = _parse_api_id(
                _prompt_non_empty(prompt_plain, "Telegram API ID: ", max_len=32)
            )
            api_hash = _parse_api_hash(
                _prompt_non_empty(prompt_secret, "Telegram API hash: ", max_len=64)
            )

        phone = _login_phone(
            _prompt_non_empty(
                prompt_plain,
                "Telegram phone number (e.g. +91 followed by your number): ",
                max_len=32,
            )
        )
    except (KeyboardInterrupt, EOFError):
        raise TelegramAccountError("login_cancelled") from None

    tmp_session = _create_private_temp_session(storage_dir)
    client: Any = None
    committed = False
    password_needed_types = _error_types(api.errors, "SessionPasswordNeededError")
    login_step = "connect"

    try:
        client = _build_client(api, tmp_session, api_id, api_hash, login=True)
        await client.connect()
        login_step = "send_code"
        sent_code = await client.send_code_request(phone)
        phone_code_hash = getattr(sent_code, "phone_code_hash", None)
        if not phone_code_hash:
            raise TelegramAccountError("login_code_not_sent")
        code = _prompt_non_empty(prompt_secret, "Telegram login code: ", max_len=32)

        login_step = "verify_code"
        try:
            await client.sign_in(
                phone=phone, code=code, phone_code_hash=phone_code_hash
            )
        except Exception as exc:
            if password_needed_types and isinstance(exc, password_needed_types):
                login_step = "verify_password"
                password = _prompt_non_empty(
                    prompt_secret,
                    "Telegram 2FA password: ",
                    strip=False,
                    max_len=256,
                )
                await client.sign_in(password=password)
            else:
                raise

        login_step = "finish"
        if not await client.is_user_authorized():
            raise TelegramAccountError("login_failed")

        await _safe_disconnect(client)
        client = None

        _finalize_temp_session(tmp_session, session_path, creds_path, api_id, api_hash)
        committed = True
        return {
            "status": "authorized",
            "credentials_saved": True,
            "session_saved": True,
        }
    except asyncio.CancelledError:
        raise
    except (KeyboardInterrupt, EOFError):
        raise TelegramAccountError("login_cancelled") from None
    except TelegramAccountError:
        raise
    except Exception as exc:
        raise _sanitize_exception(exc, api.errors, login_step=login_step) from None
    finally:
        await _safe_disconnect(client)
        if not committed:
            _cleanup_temp_session(tmp_session)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m igris.tasks.telegram_account",
        description=(
            "Manage the authorized personal Telegram account session for Igris."
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser(
        "login", help="Create or replace the authorized local Telegram session."
    )
    subparsers.add_parser(
        "status", help="Report local Telegram session availability without secrets."
    )

    args = parser.parse_args(argv)
    if args.command == "status":
        print(json.dumps(get_telegram_account_status(), indent=2, sort_keys=True))
        return 0

    try:
        asyncio.run(interactive_login())
    except TelegramAccountError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print(_ERROR_MESSAGES["login_cancelled"], file=sys.stderr)
        return 130

    print("Telegram account session authorized.")
    return 0


__all__ = [
    "DEFAULT_FETCH_LIMIT",
    "ENV_API_HASH",
    "ENV_API_ID",
    "KIND_CHANNEL",
    "KIND_SENDER",
    "MAX_FETCH_LIMIT",
    "TelegramAccountError",
    "fetch_telegram_activity",
    "get_telegram_account_status",
    "interactive_login",
    "main",
]


if __name__ == "__main__":
    raise SystemExit(main())
