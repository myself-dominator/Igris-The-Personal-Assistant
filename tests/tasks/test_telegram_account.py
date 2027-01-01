"""Synthetic tests for the authorized personal Telegram account source."""

from __future__ import annotations

import asyncio
import io
import json
import os
import sqlite3
import stat
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from igris.tasks import telegram_account as tg

_SYNTHETIC_API_ID = "123456"
_SYNTHETIC_API_HASH = "0123456789abcdef0123456789abcdef"


class _FakeErrorBase(Exception):
    pass


class _FakeRPCError(_FakeErrorBase):
    pass


class _FakeFloodWaitError(_FakeRPCError):
    def __init__(self, seconds: int, message: str = "secret flood context") -> None:
        super().__init__(message)
        self.seconds = seconds


class _FakeSessionPasswordNeededError(_FakeRPCError):
    pass


class _FakeUsernameNotOccupiedError(_FakeRPCError):
    pass


class _FakeUsernameInvalidError(_FakeRPCError):
    pass


class _FakeChannelInvalidError(_FakeRPCError):
    pass


class _FakeChannelPrivateError(_FakeRPCError):
    pass


class _FakeChatInvalidError(_FakeRPCError):
    pass


class _FakePeerIdInvalidError(_FakeRPCError):
    pass


class _FakeUserIdInvalidError(_FakeRPCError):
    pass


class _FakeAuthKeyError(_FakeErrorBase):
    pass


class _FakeAuthKeyNotFound(_FakeErrorBase):
    pass


class _FakeAuthKeyUnregisteredError(_FakeRPCError):
    pass


class _FakeSessionRevokedError(_FakeRPCError):
    pass


class _FakeSessionExpiredError(_FakeRPCError):
    pass


class _FakeUserDeactivatedError(_FakeRPCError):
    pass


class _FakeUserDeactivatedBanError(_FakeRPCError):
    pass


class _FakeUnauthorizedError(_FakeRPCError):
    pass


class _FakeUsername:
    def __init__(self, username: str, *, active: bool = True) -> None:
        self.username = username
        self.active = active


class _FakePeerUser:
    def __init__(self, user_id: int) -> None:
        self.user_id = user_id


class _FakePeerChannel:
    def __init__(self, channel_id: int) -> None:
        self.channel_id = channel_id


class _FakeInputPeerUser:
    def __init__(self, user_id: int, access_hash: int) -> None:
        self.user_id = user_id
        self.access_hash = access_hash


class _FakeInputPeerChannel:
    def __init__(self, channel_id: int, access_hash: int) -> None:
        self.channel_id = channel_id
        self.access_hash = access_hash


class _FakeUser:
    def __init__(
        self,
        id: int,
        *,
        access_hash: int | None = 111,
        username: str | None = None,
        usernames: list[_FakeUsername] | None = None,
        is_self: bool = False,
        min: bool = False,
    ) -> None:
        self.id = id
        self.access_hash = access_hash
        self.username = username
        self.usernames = usernames
        self.is_self = is_self
        self.min = min


class _FakeChannel:
    def __init__(
        self,
        id: int,
        *,
        access_hash: int | None = 222,
        username: str | None = None,
        usernames: list[_FakeUsername] | None = None,
        broadcast: bool = True,
        megagroup: bool = False,
        min: bool = False,
    ) -> None:
        self.id = id
        self.access_hash = access_hash
        self.username = username
        self.usernames = usernames
        self.broadcast = broadcast
        self.megagroup = megagroup
        self.min = min


class _FakeChat:
    def __init__(self, id: int) -> None:
        self.id = id


class _FakeMessage:
    def __init__(
        self,
        id: int,
        *,
        date: datetime | None,
        peer_id: object,
        out: bool | None = False,
        from_id: object = None,
        sender_id: int | None = None,
        action: object = None,
        edit_date: datetime | None = None,
        trap_content: bool = False,
    ) -> None:
        self.id = id
        self.date = date
        self.peer_id = peer_id
        self.out = out
        self.from_id = from_id
        self.sender_id = sender_id
        self.action = action
        self.edit_date = edit_date
        self._trap_content = trap_content

    def _forbidden(self) -> None:
        if self._trap_content:
            raise AssertionError("Message/DM content attribute must never be accessed")
        return None

    @property
    def text(self) -> None:
        return self._forbidden()

    @property
    def raw_text(self) -> None:
        return self._forbidden()

    @property
    def message(self) -> None:
        return self._forbidden()

    @property
    def media(self) -> None:
        return self._forbidden()

    @property
    def entities(self) -> None:
        return self._forbidden()

    @property
    def reply_markup(self) -> None:
        return self._forbidden()

    @property
    def caption(self) -> None:
        return self._forbidden()

    @property
    def fwd_from(self) -> None:
        return self._forbidden()


class _FakeMessageService:
    def __init__(self, id: int, *, date: datetime, peer_id: object) -> None:
        self.id = id
        self.date = date
        self.peer_id = peer_id


class _FakeSession:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _FakeClient:
    def __init__(
        self,
        session_path: str,
        api_id: int,
        api_hash: str,
        *,
        behavior: dict[str, object],
        **kwargs: object,
    ) -> None:
        self.session_path = session_path
        self.api_id = api_id
        self.api_hash = api_hash
        self.kwargs = kwargs
        self.behavior = behavior
        self.session = _FakeSession()
        self.calls: list[tuple[str, object]] = []
        self.authorized = bool(behavior.get("authorized", True))
        self.disconnect_calls = 0

    async def connect(self) -> None:
        self.calls.append(("connect", None))
        err = self.behavior.get("connect_error")
        if err is not None:
            raise err

    async def start(self, *args: object, **kwargs: object) -> None:
        raise AssertionError("Polling must never call client.start()")

    async def is_user_authorized(self) -> bool:
        self.calls.append(("is_user_authorized", None))
        return self.authorized

    async def get_dialogs(self, *args: object, **kwargs: object) -> None:
        raise AssertionError("Fetching activity must never list dialogs")

    async def iter_dialogs(self, *args: object, **kwargs: object) -> None:
        raise AssertionError("Fetching activity must never iterate dialogs")

    async def get_entity(self, target: object) -> object:
        self.calls.append(("get_entity", target))
        err = self.behavior.get("get_entity_error")
        if err is not None:
            raise err
        return self.behavior["entity"]

    async def get_messages(self, peer: object, *, limit: int) -> list[object]:
        self.calls.append(("get_messages", (peer, limit)))
        err = self.behavior.get("get_messages_error")
        if err is not None:
            raise err
        return list(self.behavior.get("messages", []))

    async def send_code_request(self, phone: str) -> object:
        self.calls.append(("send_code_request", phone))
        err = self.behavior.get("send_code_error")
        if err is not None:
            raise err
        if self.behavior.get("redirect_on_send") and not self.kwargs["request_retries"]:
            raise ValueError("Request was unsuccessful 1 time(s)")
        return types.SimpleNamespace(phone_code_hash="synthetic-code-hash")

    async def sign_in(
        self,
        *,
        phone: str | None = None,
        code: str | None = None,
        password: str | None = None,
        phone_code_hash: str | None = None,
    ) -> None:
        self.calls.append(("sign_in", (phone, code, password)))
        if code is not None and phone_code_hash != "synthetic-code-hash":
            raise AssertionError(
                "Sign-in must use the code challenge returned by Telegram"
            )
        if password is None and self.behavior.get("require_2fa"):
            raise _FakeSessionPasswordNeededError("2fa required")
        err = self.behavior.get("sign_in_error")
        if err is not None:
            raise err
        self.authorized = bool(self.behavior.get("authorized_after_sign_in", True))

    async def disconnect(self) -> None:
        self.disconnect_calls += 1
        self.calls.append(("disconnect", None))
        err = self.behavior.get("disconnect_error")
        if err is not None:
            raise err


def _build_fake_telethon_modules(
    behavior: dict[str, object],
) -> tuple[dict[str, types.ModuleType], list[_FakeClient]]:
    instances: list[_FakeClient] = []

    class _RecordingClient(_FakeClient):
        def __init__(
            self, session_path: str, api_id: int, api_hash: str, **kwargs: object
        ) -> None:
            super().__init__(
                session_path, api_id, api_hash, behavior=behavior, **kwargs
            )
            instances.append(self)

    telethon_mod = types.ModuleType("telethon")
    telethon_mod.TelegramClient = _RecordingClient

    errors_mod = types.ModuleType("telethon.errors")
    errors_mod.RPCError = _FakeRPCError
    errors_mod.FloodWaitError = _FakeFloodWaitError
    errors_mod.SessionPasswordNeededError = _FakeSessionPasswordNeededError
    errors_mod.UsernameNotOccupiedError = _FakeUsernameNotOccupiedError
    errors_mod.UsernameInvalidError = _FakeUsernameInvalidError
    errors_mod.ChannelInvalidError = _FakeChannelInvalidError
    errors_mod.ChannelPrivateError = _FakeChannelPrivateError
    errors_mod.ChatInvalidError = _FakeChatInvalidError
    errors_mod.PeerIdInvalidError = _FakePeerIdInvalidError
    errors_mod.UserIdInvalidError = _FakeUserIdInvalidError
    errors_mod.AuthKeyError = _FakeAuthKeyError
    errors_mod.AuthKeyNotFound = _FakeAuthKeyNotFound
    errors_mod.AuthKeyUnregisteredError = _FakeAuthKeyUnregisteredError
    errors_mod.SessionRevokedError = _FakeSessionRevokedError
    errors_mod.SessionExpiredError = _FakeSessionExpiredError
    errors_mod.UserDeactivatedError = _FakeUserDeactivatedError
    errors_mod.UserDeactivatedBanError = _FakeUserDeactivatedBanError
    errors_mod.UnauthorizedError = _FakeUnauthorizedError

    tl_mod = types.ModuleType("telethon.tl")
    tl_types_mod = types.ModuleType("telethon.tl.types")
    tl_types_mod.User = _FakeUser
    tl_types_mod.Channel = _FakeChannel
    tl_types_mod.Chat = _FakeChat
    tl_types_mod.Message = _FakeMessage
    tl_types_mod.MessageService = _FakeMessageService
    tl_types_mod.PeerUser = _FakePeerUser
    tl_types_mod.PeerChannel = _FakePeerChannel
    tl_types_mod.InputPeerUser = _FakeInputPeerUser
    tl_types_mod.InputPeerChannel = _FakeInputPeerChannel

    telethon_mod.errors = errors_mod
    telethon_mod.tl = tl_mod
    tl_mod.types = tl_types_mod

    return (
        {
            "telethon": telethon_mod,
            "telethon.errors": errors_mod,
            "telethon.tl": tl_mod,
            "telethon.tl.types": tl_types_mod,
        },
        instances,
    )


class _IsolatedConfigMixin:
    def _setup_isolated_dir(self) -> Path:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        config_dir = Path(self._tmp.name) / "igris_home"
        config_dir.mkdir(parents=True, exist_ok=True)
        cfg_patch = patch.object(tg, "get_config_dir", return_value=config_dir)
        cfg_patch.start()
        self.addCleanup(cfg_patch.stop)
        env_patch = patch.dict(os.environ, {}, clear=False)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        os.environ.pop(tg.ENV_API_ID, None)
        os.environ.pop(tg.ENV_API_HASH, None)
        return config_dir

    def _prepare_session_and_creds(
        self,
        config_dir: Path,
        *,
        write_creds: bool = True,
        write_session: bool = True,
    ) -> tuple[Path, Path]:
        storage_dir = config_dir / tg.SESSION_DIR_NAME
        storage_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        session_path = storage_dir / tg.SESSION_FILE_NAME
        creds_path = storage_dir / tg.CREDENTIALS_FILE_NAME
        if write_session:
            session_path.write_bytes(b"synthetic-session-bytes")
            os.chmod(session_path, 0o600)
        if write_creds:
            creds_path.write_text(
                json.dumps(
                    {"api_id": int(_SYNTHETIC_API_ID), "api_hash": _SYNTHETIC_API_HASH}
                ),
                encoding="utf-8",
            )
            os.chmod(creds_path, 0o600)
        return session_path, creds_path


class TestTelegramValidation(unittest.TestCase):
    def test_valid_channel_and_sender_targets(self) -> None:
        ch_user = tg._validate_target(tg.KIND_CHANNEL, "@Example_News")
        self.assertEqual(
            (ch_user.is_numeric, ch_user.lookup, ch_user.username),
            (False, "example_news", "example_news"),
        )

        ch_bare = tg._validate_target(tg.KIND_CHANNEL, "news")
        self.assertEqual((ch_bare.is_numeric, ch_bare.lookup), (False, "news"))

        ch_url = tg._validate_target(tg.KIND_CHANNEL, "https://t.me/Example_News")
        self.assertEqual((ch_url.is_numeric, ch_url.username), (False, "example_news"))

        ch_id = tg._validate_target(tg.KIND_CHANNEL, "-1001234567890")
        self.assertEqual(
            (ch_id.is_numeric, ch_id.lookup, ch_id.numeric_id),
            (True, -1001234567890, 1234567890),
        )

        snd_user = tg._validate_target(tg.KIND_SENDER, "@Alice_01")
        self.assertEqual((snd_user.is_numeric, snd_user.username), (False, "alice_01"))

        snd_url = tg._validate_target(tg.KIND_SENDER, "https://t.me/Alice_01")
        self.assertEqual((snd_url.is_numeric, snd_url.username), (False, "alice_01"))

        snd_id = tg._validate_target(tg.KIND_SENDER, "987654321")
        self.assertEqual(
            (snd_id.is_numeric, snd_id.lookup, snd_id.numeric_id),
            (True, 987654321, 987654321),
        )

    def test_invalid_kinds_targets_and_limits_are_rejected_without_echo(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            tg._validate_target("telegram_group", "secret_target")
        self.assertNotIn("secret_target", str(ctx.exception))

        bad_channel_targets = [
            "",
            "   ",
            "123456789",
            "-123456",
            "-1000",
            "+15551234567",
            "@@alice",
            "abc",
            "1abcde",
            "_abcde",
            "abcde_",
            "abc__def",
            "a" * 33,
            "bad\nname",
            "bad name",
            "http://t.me/example_news",
            "https://t.me/+invitehash",
            "https://t.me/joinchat/abcdef",
            "https://t.me/s/example_news",
            "https://t.me/c/123456/7",
            "https://t.me/example_news/42",
            "https://t.me/example_news?start=1",
            "https://t.me/example_news#frag",
            "https://t.me:443/example_news",
            "https://evil.example/example_news",
        ]
        for raw in bad_channel_targets:
            with self.subTest(kind=tg.KIND_CHANNEL, raw=raw):
                with self.assertRaises(ValueError) as exc_ctx:
                    tg._validate_target(tg.KIND_CHANNEL, raw)
                if raw.strip():
                    self.assertNotIn(raw.strip(), str(exc_ctx.exception))

        bad_sender_targets = [
            "",
            "0",
            "012345",
            "-1001234567890",
            "-12345",
            "+15551234567",
            "@@alice",
            "ab",
            "a" * 33,
            "https://t.me/+invitehash",
            "https://t.me/alice_01/1",
            "https://t.me/alice_01?q=1",
            str(1 << 63),
        ]
        for raw in bad_sender_targets:
            with self.subTest(kind=tg.KIND_SENDER, raw=raw):
                with self.assertRaises(ValueError):
                    tg._validate_target(tg.KIND_SENDER, raw)

        for bad_limit in (0, -1, True, False, tg.MAX_FETCH_LIMIT + 1, "5"):
            with self.subTest(limit=bad_limit):
                with self.assertRaises(ValueError):
                    tg._validate_limit(bad_limit)  # type: ignore[arg-type]


class TestTelegramFetchActivity(_IsolatedConfigMixin, unittest.IsolatedAsyncioTestCase):
    async def test_missing_telethon_raises_sanitized_error(self) -> None:
        config_dir = self._setup_isolated_dir()
        self._prepare_session_and_creds(config_dir)
        with patch.dict(sys.modules, {"telethon": None}):
            with self.assertRaises(tg.TelegramAccountError) as ctx:
                await tg.fetch_telegram_activity(tg.KIND_CHANNEL, "@example_news")
        self.assertEqual(ctx.exception.code, "telethon_not_installed")

    async def test_missing_session_fails_without_creating_files(self) -> None:
        config_dir = self._setup_isolated_dir()
        modules, instances = _build_fake_telethon_modules({})
        with patch.dict(sys.modules, modules):
            with self.assertRaises(tg.TelegramAccountError) as ctx:
                await tg.fetch_telegram_activity(tg.KIND_CHANNEL, "@example_news")
        self.assertEqual(ctx.exception.code, "not_configured")
        self.assertFalse((config_dir / tg.SESSION_DIR_NAME).exists())
        self.assertEqual(instances, [])

    async def test_channel_fetch_disables_retries_disconnects_and_filters_strictly(
        self,
    ) -> None:
        config_dir = self._setup_isolated_dir()
        self._prepare_session_and_creds(config_dir)
        t1 = datetime(
            2026, 12, 20, 12, 0, tzinfo=timezone(timedelta(hours=5, minutes=30))
        )
        t2 = datetime(2026, 12, 20, 10, 0)  # naive -> normalized to UTC
        t3 = datetime(2026, 12, 20, 11, 0, tzinfo=timezone.utc)
        later_edit = datetime(2026, 12, 28, 0, 0, tzinfo=timezone.utc)

        entity = _FakeChannel(
            777, access_hash=555, username="Example_News", broadcast=True
        )
        messages = [
            _FakeMessage(
                10,
                date=t1,
                edit_date=later_edit,
                peer_id=_FakePeerChannel(777),
                out=True,
                trap_content=True,
            ),
            _FakeMessage(
                10, date=t1, peer_id=_FakePeerChannel(777), trap_content=True
            ),  # duplicate
            _FakeMessage(11, date=t2, peer_id=_FakePeerChannel(777), trap_content=True),
            _FakeMessage(
                12, date=t3, peer_id=_FakePeerChannel(999), trap_content=True
            ),  # wrong channel
            _FakeMessage(
                13, date=t3, peer_id=_FakePeerUser(777), trap_content=True
            ),  # wrong peer type
            _FakeMessage(
                14, date=t3, peer_id=_FakePeerChannel(777), action=object()
            ),  # action msg
            _FakeMessage(
                15, date=None, peer_id=_FakePeerChannel(777)
            ),  # missing original date
            _FakeMessageService(
                16, date=t3, peer_id=_FakePeerChannel(777)
            ),  # service msg
        ]
        modules, instances = _build_fake_telethon_modules(
            {"entity": entity, "messages": messages}
        )
        with patch.dict(sys.modules, modules):
            items = await tg.fetch_telegram_activity(
                tg.KIND_CHANNEL, "@example_news", limit=15
            )

        self.assertEqual(len(instances), 1)
        client = instances[0]
        self.assertEqual(client.kwargs["connection_retries"], 0)
        self.assertEqual(client.kwargs["request_retries"], 0)
        self.assertEqual(client.kwargs["retry_delay"], 0)
        self.assertIs(client.kwargs["auto_reconnect"], False)
        self.assertEqual(client.kwargs["flood_sleep_threshold"], 0)
        self.assertIs(client.kwargs["receive_updates"], False)
        self.assertIs(client.kwargs["catch_up"], False)
        self.assertEqual(client.disconnect_calls, 1)
        self.assertTrue(client.session.closed)

        self.assertEqual(client.calls[0], ("connect", None))
        self.assertEqual(client.calls[1], ("is_user_authorized", None))
        self.assertEqual(client.calls[2], ("get_entity", "example_news"))
        peer, limit = client.calls[3][1]  # type: ignore[misc]
        self.assertIsInstance(peer, _FakeInputPeerChannel)
        self.assertEqual((peer.channel_id, peer.access_hash, limit), (777, 555, 15))

        self.assertEqual(
            items,
            [
                (
                    "telegram_channel:777:11",
                    datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc),
                    "https://t.me/Example_News/11",
                ),
                (
                    "telegram_channel:777:10",
                    datetime(2026, 12, 20, 6, 30, tzinfo=timezone.utc),
                    "https://t.me/Example_News/10",
                ),
            ],
        )

    async def test_private_channel_by_marked_id_omits_public_url(self) -> None:
        config_dir = self._setup_isolated_dir()
        self._prepare_session_and_creds(config_dir)
        ts = datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc)
        entity = _FakeChannel(
            4242,
            access_hash=888,
            username=None,
            usernames=[_FakeUsername("inactive_name", active=False)],
            broadcast=True,
        )
        messages = [
            _FakeMessage(5, date=ts, peer_id=_FakePeerChannel(4242), trap_content=True)
        ]
        modules, instances = _build_fake_telethon_modules(
            {"entity": entity, "messages": messages}
        )
        with patch.dict(sys.modules, modules):
            items = await tg.fetch_telegram_activity(tg.KIND_CHANNEL, "-1004242")

        lookup = instances[0].calls[2][1]
        self.assertIsInstance(lookup, _FakePeerChannel)
        self.assertEqual(lookup.channel_id, 4242)
        self.assertEqual(items, [("telegram_channel:4242:5", ts, "")])

    async def test_channel_collectible_active_username_matches_and_builds_url(
        self,
    ) -> None:
        config_dir = self._setup_isolated_dir()
        self._prepare_session_and_creds(config_dir)
        ts = datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc)
        entity = _FakeChannel(
            5151,
            access_hash=999,
            username=None,
            usernames=[
                _FakeUsername("OldName", active=False),
                _FakeUsername("FreshNews", active=True),
            ],
            broadcast=True,
        )
        messages = [
            _FakeMessage(7, date=ts, peer_id=_FakePeerChannel(5151), trap_content=True)
        ]
        modules, _ = _build_fake_telethon_modules(
            {"entity": entity, "messages": messages}
        )
        with patch.dict(sys.modules, modules):
            items = await tg.fetch_telegram_activity(tg.KIND_CHANNEL, "@freshnews")

        self.assertEqual(
            items, [("telegram_channel:5151:7", ts, "https://t.me/FreshNews/7")]
        )

    async def test_sender_fetch_keeps_incoming_private_peers_without_content(
        self,
    ) -> None:
        config_dir = self._setup_isolated_dir()
        self._prepare_session_and_creds(config_dir)
        t_old = datetime(2026, 12, 22, 8, 0, tzinfo=timezone.utc)
        t_new = datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc)
        entity = _FakeUser(321, access_hash=654, username="Alice_One")

        messages = [
            _FakeMessage(
                1,
                date=t_old,
                peer_id=_FakePeerUser(321),
                out=False,
                from_id=None,
                sender_id=321,
                trap_content=True,
            ),
            _FakeMessage(
                2,
                date=t_new,
                peer_id=_FakePeerUser(321),
                out=False,
                from_id=_FakePeerUser(321),
                sender_id=321,
                trap_content=True,
            ),
            _FakeMessage(
                3,
                date=t_new,
                peer_id=_FakePeerUser(321),
                out=True,
                from_id=_FakePeerUser(111),
                trap_content=True,
            ),
            _FakeMessage(
                4,
                date=t_new,
                peer_id=_FakePeerUser(321),
                out=None,
                from_id=_FakePeerUser(321),
                trap_content=True,
            ),
            _FakeMessage(
                5,
                date=t_new,
                peer_id=_FakePeerUser(999),
                out=False,
                from_id=_FakePeerUser(321),
                trap_content=True,
            ),
            _FakeMessage(
                6,
                date=t_new,
                peer_id=_FakePeerChannel(321),
                out=False,
                from_id=_FakePeerUser(321),
                trap_content=True,
            ),
            _FakeMessage(
                7,
                date=t_new,
                peer_id=_FakePeerUser(321),
                out=False,
                from_id=_FakePeerUser(999),
                trap_content=True,
            ),
            _FakeMessage(
                8,
                date=t_new,
                peer_id=_FakePeerUser(321),
                out=False,
                from_id=None,
                sender_id=999,
                trap_content=True,
            ),
            _FakeMessage(
                9,
                date=t_new,
                peer_id=_FakePeerUser(321),
                out=False,
                from_id=_FakePeerChannel(321),
                trap_content=True,
            ),
            _FakeMessage(
                10,
                date=t_new,
                peer_id=_FakePeerUser(321),
                out=False,
                from_id=_FakePeerUser(321),
                action=object(),
                trap_content=True,
            ),
            _FakeMessage(
                11,
                date=None,
                peer_id=_FakePeerUser(321),
                out=False,
                from_id=_FakePeerUser(321),
                trap_content=True,
            ),
            _FakeMessageService(12, date=t_new, peer_id=_FakePeerUser(321)),
        ]
        modules, instances = _build_fake_telethon_modules(
            {"entity": entity, "messages": messages}
        )
        with patch.dict(sys.modules, modules):
            items = await tg.fetch_telegram_activity(tg.KIND_SENDER, "@alice_one")

        client = instances[0]
        self.assertEqual(client.disconnect_calls, 1)
        self.assertTrue(client.session.closed)
        peer, limit = client.calls[3][1]  # type: ignore[misc]
        self.assertIsInstance(peer, _FakeInputPeerUser)
        self.assertEqual(
            (peer.user_id, peer.access_hash, limit), (321, 654, tg.DEFAULT_FETCH_LIMIT)
        )

        self.assertEqual(
            items,
            [
                ("telegram_sender:321:2", t_new, ""),
                ("telegram_sender:321:1", t_old, ""),
            ],
        )

    async def test_entity_type_and_identity_mismatches_disconnect_cleanly(self) -> None:
        config_dir = self._setup_isolated_dir()
        self._prepare_session_and_creds(config_dir)
        bad_cases = [
            (
                tg.KIND_CHANNEL,
                "@example_news",
                _FakeUser(10, username="example_news"),
                "target_type_mismatch",
            ),
            (tg.KIND_CHANNEL, "@example_news", _FakeChat(10), "target_type_mismatch"),
            (
                tg.KIND_CHANNEL,
                "@example_news",
                _FakeChannel(10, username="example_news", broadcast=False),
                "target_type_mismatch",
            ),
            (
                tg.KIND_CHANNEL,
                "@example_news",
                _FakeChannel(
                    10, username="example_news", broadcast=True, megagroup=True
                ),
                "target_type_mismatch",
            ),
            (
                tg.KIND_CHANNEL,
                "@example_news",
                _FakeChannel(10, username="other_news", broadcast=True),
                "target_identity_mismatch",
            ),
            (
                tg.KIND_CHANNEL,
                "-10010",
                _FakeChannel(11, broadcast=True),
                "target_identity_mismatch",
            ),
            (
                tg.KIND_CHANNEL,
                "@example_news",
                _FakeChannel(10, username="example_news", min=True),
                "target_identity_mismatch",
            ),
            (
                tg.KIND_CHANNEL,
                "@example_news",
                _FakeChannel(10, username="example_news", access_hash=None),
                "target_identity_mismatch",
            ),
            (
                tg.KIND_SENDER,
                "@alice_one",
                _FakeChannel(10, username="alice_one", broadcast=True),
                "target_type_mismatch",
            ),
            (
                tg.KIND_SENDER,
                "@alice_one",
                _FakeUser(10, username="alice_one", is_self=True),
                "target_type_mismatch",
            ),
            (
                tg.KIND_SENDER,
                "@alice_one",
                _FakeUser(10, username="other_user"),
                "target_identity_mismatch",
            ),
            (tg.KIND_SENDER, "10", _FakeUser(11), "target_identity_mismatch"),
            (
                tg.KIND_SENDER,
                "@alice_one",
                _FakeUser(10, username="alice_one", min=True),
                "target_identity_mismatch",
            ),
            (
                tg.KIND_SENDER,
                "@alice_one",
                _FakeUser(10, username="alice_one", access_hash=None),
                "target_identity_mismatch",
            ),
        ]
        for kind, target, entity, expected_code in bad_cases:
            with self.subTest(kind=kind, target=target, expected_code=expected_code):
                modules, instances = _build_fake_telethon_modules({"entity": entity})
                with patch.dict(sys.modules, modules):
                    with self.assertRaises(tg.TelegramAccountError) as ctx:
                        await tg.fetch_telegram_activity(kind, target)
                self.assertEqual(ctx.exception.code, expected_code)
                self.assertEqual(instances[0].disconnect_calls, 1)
                self.assertTrue(instances[0].session.closed)

    async def test_unauthorized_session_and_sanitized_errors_always_disconnect(
        self,
    ) -> None:
        config_dir = self._setup_isolated_dir()
        self._prepare_session_and_creds(config_dir)

        modules, instances = _build_fake_telethon_modules({"authorized": False})
        with patch.dict(sys.modules, modules):
            with self.assertRaises(tg.TelegramAccountError) as ctx:
                await tg.fetch_telegram_activity(tg.KIND_CHANNEL, "@example_news")
        self.assertEqual(ctx.exception.code, "session_unauthorized")
        self.assertEqual(instances[0].disconnect_calls, 1)

        secret = "SUPER_SECRET_PHONE_OR_DM_TEXT"
        error_cases = [
            (_FakeFloodWaitError(42, secret), "rate_limited", 42),
            (_FakeChannelPrivateError(secret), "target_inaccessible", None),
            (_FakeUsernameNotOccupiedError(secret), "target_not_found", None),
            (_FakeSessionRevokedError(secret), "session_unauthorized", None),
            (_FakeRPCError(secret), "rpc_error", None),
            (TimeoutError(secret), "network_error", None),
            (ConnectionError(secret), "network_error", None),
            (sqlite3.OperationalError(secret), "session_unavailable", None),
            (RuntimeError(secret), "unexpected_error", None),
        ]
        for raw_err, expected_code, expected_wait in error_cases:
            with self.subTest(err=type(raw_err).__name__):
                modules, instances = _build_fake_telethon_modules(
                    {
                        "entity": _FakeChannel(10, username="example_news"),
                        "get_messages_error": raw_err,
                        "disconnect_error": RuntimeError("disconnect leak"),
                    }
                )
                with patch.dict(sys.modules, modules):
                    with self.assertRaises(tg.TelegramAccountError) as ctx:
                        await tg.fetch_telegram_activity(
                            tg.KIND_CHANNEL, "@example_news"
                        )
                self.assertEqual(ctx.exception.code, expected_code)
                self.assertEqual(ctx.exception.retry_after_seconds, expected_wait)
                self.assertNotIn(secret, str(ctx.exception))
                self.assertNotIn("disconnect leak", str(ctx.exception))
                self.assertIsNone(ctx.exception.__cause__)
                self.assertEqual(instances[0].disconnect_calls, 1)
                self.assertTrue(instances[0].session.closed)

    async def test_cancellation_still_disconnects_and_propagates(self) -> None:
        config_dir = self._setup_isolated_dir()
        self._prepare_session_and_creds(config_dir)
        modules, instances = _build_fake_telethon_modules(
            {
                "entity": _FakeChannel(10, username="example_news"),
                "get_messages_error": asyncio.CancelledError(),
            }
        )
        with patch.dict(sys.modules, modules):
            with self.assertRaises(asyncio.CancelledError):
                await tg.fetch_telegram_activity(tg.KIND_CHANNEL, "@example_news")
        self.assertEqual(instances[0].disconnect_calls, 1)
        self.assertTrue(instances[0].session.closed)


class TestTelegramStatusAndLogin(
    _IsolatedConfigMixin, unittest.IsolatedAsyncioTestCase
):
    def test_status_reports_availability_without_secrets(self) -> None:
        config_dir = self._setup_isolated_dir()
        modules, _ = _build_fake_telethon_modules({})
        with patch.dict(sys.modules, modules):
            unconfigured = tg.get_telegram_account_status()
        self.assertEqual(
            unconfigured,
            {
                "telethon_installed": True,
                "session_present": False,
                "credentials_configured": False,
                "credentials_source": "none",
                "permissions_ok": True,
                "available": False,
                "status": "not_configured",
            },
        )

        # Partial env vars fail closed
        os.environ[tg.ENV_API_ID] = _SYNTHETIC_API_ID
        with patch.dict(sys.modules, modules):
            partial = tg.get_telegram_account_status()
        self.assertEqual(partial["status"], "invalid_credentials")
        self.assertEqual(partial["credentials_source"], "invalid")
        self.assertFalse(partial["available"])
        self.assertNotIn(_SYNTHETIC_API_ID, json.dumps(partial))

        # Ready via file credentials
        os.environ.pop(tg.ENV_API_ID, None)
        self._prepare_session_and_creds(config_dir)
        with patch.dict(sys.modules, modules):
            ready = tg.get_telegram_account_status()
        self.assertTrue(ready["available"])
        self.assertEqual(ready["credentials_source"], "file")
        self.assertEqual(ready["status"], "ready")
        serialized = json.dumps(ready)
        self.assertNotIn(_SYNTHETIC_API_ID, serialized)
        self.assertNotIn(_SYNTHETIC_API_HASH, serialized)

        # Ready via env credentials (takes precedence over file)
        os.environ[tg.ENV_API_ID] = _SYNTHETIC_API_ID
        os.environ[tg.ENV_API_HASH] = _SYNTHETIC_API_HASH
        with patch.dict(sys.modules, modules):
            env_ready = tg.get_telegram_account_status()
        self.assertTrue(env_ready["available"])
        self.assertEqual(env_ready["credentials_source"], "env")
        self.assertEqual(env_ready["status"], "ready")
        self.assertNotIn(_SYNTHETIC_API_ID, json.dumps(env_ready))
        self.assertNotIn(_SYNTHETIC_API_HASH, json.dumps(env_ready))
        os.environ.pop(tg.ENV_API_ID, None)
        os.environ.pop(tg.ENV_API_HASH, None)

        # Missing telethon reported cleanly
        with patch.dict(sys.modules, {"telethon": None}):
            missing = tg.get_telegram_account_status()
        self.assertFalse(missing["telethon_installed"])
        self.assertFalse(missing["available"])
        self.assertEqual(missing["status"], "telethon_not_installed")

    def test_posix_permissions_and_symlinks_rejected(self) -> None:
        config_dir = self._setup_isolated_dir()
        session_path, _ = self._prepare_session_and_creds(config_dir)
        real_lstat = os.lstat

        def _symlink_lstat(path: Path) -> os.stat_result:
            st = real_lstat(path)
            if Path(path) == session_path:
                return os.stat_result((stat.S_IFLNK | 0o777, *st[1:]))
            return st

        with patch.object(tg.os, "lstat", side_effect=_symlink_lstat):
            status = tg.get_telegram_account_status()
        self.assertEqual(status["status"], "unsafe_path")
        self.assertFalse(status["permissions_ok"])
        self.assertFalse(status["available"])

        def _world_readable_lstat(path: Path) -> os.stat_result:
            st = real_lstat(path)
            if Path(path) == session_path:
                return os.stat_result((stat.S_IFREG | 0o644, *st[1:]))
            return st

        with (
            patch.object(tg.os, "name", "posix"),
            patch.object(tg.os, "lstat", side_effect=_world_readable_lstat),
        ):
            status = tg.get_telegram_account_status()
        self.assertEqual(status["status"], "insecure_permissions")
        self.assertFalse(status["permissions_ok"])
        self.assertFalse(status["available"])

    async def test_interactive_login_requires_tty_without_injected_prompts(
        self,
    ) -> None:
        self._setup_isolated_dir()
        fake_stdin = io.StringIO("")
        with patch.object(sys, "stdin", fake_stdin):
            with self.assertRaises(tg.TelegramAccountError) as ctx:
                await tg.interactive_login()
        self.assertEqual(ctx.exception.code, "login_failed")

    async def test_interactive_login_2fa_saves_session_without_leaking(
        self,
    ) -> None:
        config_dir = self._setup_isolated_dir()
        modules, instances = _build_fake_telethon_modules(
            {"require_2fa": True, "redirect_on_send": True}
        )
        plain_answers = iter([_SYNTHETIC_API_ID, "+1 (555) 000-0001"])
        secret_answers = iter(
            [_SYNTHETIC_API_HASH, "12345", "correct horse battery staple"]
        )

        with patch.dict(sys.modules, modules):
            result = await tg.interactive_login(
                input_fn=lambda _prompt: next(plain_answers),
                secret_input_fn=lambda _prompt: next(secret_answers),
            )

        self.assertEqual(
            result,
            {"status": "authorized", "credentials_saved": True, "session_saved": True},
        )
        serialized = json.dumps(result)
        for sensitive in (
            _SYNTHETIC_API_ID,
            _SYNTHETIC_API_HASH,
            "+15550000001",
            "12345",
            "correct horse",
        ):
            self.assertNotIn(sensitive, serialized)

        storage_dir = config_dir / tg.SESSION_DIR_NAME
        self.assertTrue((storage_dir / tg.SESSION_FILE_NAME).exists())
        creds = json.loads(
            (storage_dir / tg.CREDENTIALS_FILE_NAME).read_text(encoding="utf-8")
        )
        self.assertEqual(
            creds, {"api_id": int(_SYNTHETIC_API_ID), "api_hash": _SYNTHETIC_API_HASH}
        )
        self.assertEqual(list(storage_dir.glob(".telegram_account.*.session")), [])
        self.assertEqual(instances[0].disconnect_calls, 1)
        self.assertTrue(instances[0].session.closed)
        self.assertEqual(instances[0].kwargs["connection_retries"], 0)
        self.assertEqual(instances[0].kwargs["request_retries"], 2)
        self.assertTrue(instances[0].kwargs["raise_last_call_error"])
        self.assertEqual(instances[0].kwargs["flood_sleep_threshold"], 0)
        self.assertIn(("send_code_request", "+15550000001"), instances[0].calls)

    async def test_login_code_request_failures_use_stage_specific_safe_messages(
        self,
    ) -> None:
        config_dir = self._setup_isolated_dir()
        for phone, expected_error in [
            ("not-a-number", "invalid_login_phone"),
            ("+15550000001", "login_code_not_sent"),
        ]:
            with self.subTest(expected_error):
                modules, instances = _build_fake_telethon_modules(
                    {"send_code_error": ValueError("sensitive provider details")}
                )
                answers = iter([_SYNTHETIC_API_ID, phone])
                with patch.dict(sys.modules, modules):
                    with self.assertRaises(tg.TelegramAccountError) as ctx:
                        await tg.interactive_login(
                            input_fn=lambda _prompt: next(answers),
                            secret_input_fn=lambda _prompt: _SYNTHETIC_API_HASH,
                        )
                self.assertEqual(ctx.exception.code, expected_error)
                self.assertNotIn("sensitive provider details", str(ctx.exception))
                storage = config_dir / tg.SESSION_DIR_NAME
                self.assertFalse((storage / tg.SESSION_FILE_NAME).exists())
                self.assertEqual(list(storage.glob(".telegram_account.*.session")), [])
                if instances:
                    self.assertEqual(instances[0].disconnect_calls, 1)

    async def test_failed_login_cleans_temp_session_and_preserves_existing_session(
        self,
    ) -> None:
        config_dir = self._setup_isolated_dir()
        session_path, _ = self._prepare_session_and_creds(config_dir)
        original = session_path.read_bytes()
        modules, instances = _build_fake_telethon_modules(
            {"sign_in_error": _FakeRPCError("secret login error")}
        )
        plain_answers = iter([_SYNTHETIC_API_ID, "+15550000001"])
        secret_answers = iter([_SYNTHETIC_API_HASH, "99999"])

        with patch.dict(sys.modules, modules):
            with self.assertRaises(tg.TelegramAccountError) as ctx:
                await tg.interactive_login(
                    input_fn=lambda _prompt: next(plain_answers),
                    secret_input_fn=lambda _prompt: next(secret_answers),
                )
        self.assertEqual(ctx.exception.code, "rpc_error")
        self.assertNotIn("secret login error", str(ctx.exception))
        self.assertEqual(session_path.read_bytes(), original)
        self.assertEqual(
            list(
                (config_dir / tg.SESSION_DIR_NAME).glob(".telegram_account.*.session")
            ),
            [],
        )
        self.assertEqual(instances[0].disconnect_calls, 1)
        self.assertTrue(instances[0].session.closed)

    async def test_finalize_rejects_non_empty_wal_sidecar(self) -> None:
        config_dir = self._setup_isolated_dir()
        storage_dir = config_dir / tg.SESSION_DIR_NAME
        storage_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp_session = storage_dir / ".telegram_account.test.session"
        tmp_session.write_bytes(b"temp-session")
        wal_path = tmp_session.with_name(tmp_session.name + "-wal")
        wal_path.write_bytes(b"uncheckpointed")

        with self.assertRaises(tg.TelegramAccountError) as ctx:
            tg._finalize_temp_session(
                tmp_session,
                storage_dir / tg.SESSION_FILE_NAME,
                storage_dir / tg.CREDENTIALS_FILE_NAME,
                int(_SYNTHETIC_API_ID),
                _SYNTHETIC_API_HASH,
            )
        self.assertEqual(ctx.exception.code, "login_failed")
        self.assertFalse((storage_dir / tg.SESSION_FILE_NAME).exists())

    def test_cli_status_and_login_error_handling(self) -> None:
        config_dir = self._setup_isolated_dir()
        self._prepare_session_and_creds(config_dir)
        modules, _ = _build_fake_telethon_modules({})

        stdout = io.StringIO()
        with patch.dict(sys.modules, modules), redirect_stdout(stdout):
            code = tg.main(["status"])
        self.assertEqual(code, 0)
        payload = json.loads(stdout.getvalue())
        self.assertTrue(payload["available"])
        self.assertNotIn(_SYNTHETIC_API_ID, stdout.getvalue())
        self.assertNotIn(_SYNTHETIC_API_HASH, stdout.getvalue())

        stderr = io.StringIO()
        with (
            patch.object(
                tg,
                "interactive_login",
                side_effect=tg.TelegramAccountError("login_failed"),
            ),
            redirect_stderr(stderr),
        ):
            code = tg.main(["login"])
        self.assertEqual(code, 1)
        self.assertIn("Interactive Telegram login did not complete.", stderr.getvalue())

        stderr = io.StringIO()
        with (
            patch.object(tg, "interactive_login", side_effect=KeyboardInterrupt()),
            redirect_stderr(stderr),
        ):
            code = tg.main(["login"])
        self.assertEqual(code, 130)
        self.assertIn("cancelled", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
