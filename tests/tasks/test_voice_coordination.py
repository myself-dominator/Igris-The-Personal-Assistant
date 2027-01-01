"""Focused unit tests for build 1.27.33.5 voice coordination.

Covers:
- Bounded source-count digest played exactly once (including busy retry &
  preservation of individual inbox rows, suppression, and one-time follow-ups).
- Server-owned audio lease mutual exclusion across chat, notification,
  check-in, and background voice, plus TTL expiry and HTTP endpoints.
- Opt-in important-only media session pause/resume with isolated mocks only.
- Linux notification idle-aware checks with mocked pactl / paplay.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from igris.functions import linux_notifications
from igris.server.tasks_routes import create_tasks_router
from igris.tasks.media_session import (
    _WINDOWS_ACTION_PS,
    MediaSessionController,
    _list_linux_mpris_sessions,
    _resolve_powershell,
    _windows_action_env,
    classify_media_session,
)
from igris.tasks.personal_service import PersonalService
from igris.tasks.store import IST, TaskStore
from igris.tools.approval_store import ApprovalStore


class TestVoiceCoordinationAndLease(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = TaskStore(Path(self._tmp.name) / "tasks.db")
        self.approvals = ApprovalStore(Path(self._tmp.name) / "approvals.db")
        self.addCleanup(self.store.close)
        self.addCleanup(self.approvals.close)
        self.svc = PersonalService(
            task_store=self.store,
            approval_store=self.approvals,
            toast_fn=lambda _t, _b: {"enabled": True, "status": "dispatched"},
            email_fetcher=lambda: ([], "gmail"),
            calendar_fetcher=lambda: ([], None),
        )

    def test_audio_lease_serializes_callers_expires_and_rejects_wrong_token(
        self,
    ) -> None:
        now = datetime.now(timezone.utc) + timedelta(minutes=1)
        chat_lease = self.svc.acquire_audio_lease(
            "chat", "tab-a", ttl_seconds=45, now=now
        )
        self.assertIsNotNone(chat_lease)
        assert chat_lease is not None

        # Different browser tab / Tauri window cannot overlap.
        self.assertIsNone(
            self.svc.acquire_audio_lease("chat", "tab-b", ttl_seconds=45, now=now)
        )
        self.assertIsNone(
            self.svc.acquire_audio_lease("check_in", "tab-b", ttl_seconds=45, now=now)
        )

        # Notification claim and background worker cannot overlap chat.
        notif = self.store.record_notification(
            kind="activity",
            title="New YouTube video",
            body="Clip",
            speak_text="New video.",
            channels={"source_app": "YouTube"},
            now=now,
        )
        self.assertIsNone(self.svc.claim_voice(notif["id"]))
        with (
            patch(
                "igris.tasks.personal_service.windows_playback_is_idle",
                return_value=True,
            ),
            patch.object(self.svc, "_play_windows_item") as play,
        ):
            self.assertEqual(self.svc._play_pending_windows_voice(now=now), 0)
            play.assert_not_called()

        # Wrong token cannot release or renew.
        self.assertFalse(self.svc.release_audio_lease("wrong-token"))
        self.assertIsNone(self.svc.renew_audio_lease("wrong-token", now=now))

        # Renew extends TTL.
        renewed = self.svc.renew_audio_lease(
            chat_lease["token"], ttl_seconds=45, now=now + timedelta(seconds=30)
        )
        self.assertIsNotNone(renewed)
        self.assertIsNone(
            self.svc.acquire_audio_lease(
                "chat", "tab-b", ttl_seconds=45, now=now + timedelta(seconds=50)
            )
        )

        # Expired lease is automatically reclaimed.
        other = self.svc.acquire_audio_lease(
            "chat", "tab-b", ttl_seconds=45, now=now + timedelta(seconds=80)
        )
        self.assertIsNotNone(other)
        assert other is not None
        self.assertTrue(self.svc.release_audio_lease(other["token"]))

        # Background notification can now play once.
        with (
            patch(
                "igris.tasks.personal_service.windows_playback_is_idle",
                return_value=True,
            ),
            patch.object(self.svc, "_play_windows_item", return_value=True) as play,
        ):
            self.assertEqual(
                self.svc._play_pending_windows_voice(now=now + timedelta(seconds=85)),
                1,
            )
            play.assert_called_once()

    def test_lease_routes_and_media_pref_round_trip(self) -> None:
        app = FastAPI()
        app.state.personal_service = self.svc
        app.include_router(create_tasks_router())
        client = TestClient(app)

        first = client.post(
            "/v1/tasks/voice/lease", json={"owner": "chat", "client_id": "tab-1"}
        )
        self.assertEqual(first.status_code, 200)
        token = first.json()["token"]

        second = client.post(
            "/v1/tasks/voice/lease", json={"owner": "chat", "client_id": "tab-2"}
        )
        self.assertEqual(second.status_code, 409)

        renew = client.post("/v1/tasks/voice/lease/renew", json={"token": token})
        self.assertEqual(renew.status_code, 200)

        release = client.post("/v1/tasks/voice/lease/release", json={"token": token})
        self.assertEqual(release.status_code, 200)
        self.assertTrue(release.json()["ok"])

        third = client.post(
            "/v1/tasks/voice/lease", json={"owner": "check_in", "client_id": "tab-2"}
        )
        self.assertEqual(third.status_code, 200)
        client.post(
            "/v1/tasks/voice/lease/release", json={"token": third.json()["token"]}
        )

        # Opt-in preference defaults unset/off and persists cleanly.
        saved = client.put(
            "/v1/tasks/preferences",
            json={"pause_media_for_important_alerts": True},
        )
        self.assertEqual(saved.status_code, 200)
        self.assertTrue(saved.json()["pause_media_for_important_alerts"])
        fetched = client.get("/v1/tasks/preferences")
        self.assertTrue(fetched.json()["pause_media_for_important_alerts"])

    def test_digest_caps_sources_retries_when_busy_and_keeps_followup_individual(
        self,
    ) -> None:
        now = datetime(2026, 12, 31, 14, 0, tzinfo=IST)
        for idx, source in enumerate(
            ("YouTube", "Telegram", "WhatsApp", "Instagram", "WinGet", "Scripts", "X")
        ):
            self.store.record_notification(
                kind="activity",
                title=f"Alert {idx}",
                body=f"Item {idx}",
                speak_text=f"Item {idx}",
                channels={"source_app": source, "important": source == "Telegram"},
                now=now + timedelta(seconds=idx),
            )
        # Suppressed quiet-hours item must stay excluded.
        self.store.record_notification(
            kind="activity",
            title="Quiet alert",
            body="Quiet",
            speak_text="Quiet",
            channels={
                "source_app": "YouTube",
                "voice": {"enabled": True, "status": "suppressed_quiet_hours"},
            },
            now=now + timedelta(seconds=10),
        )

        # If playback fails mid-check, none of the bundled items are marked heard.
        with (
            patch(
                "igris.tasks.personal_service.windows_playback_is_idle",
                return_value=True,
            ),
            patch.object(self.svc, "_play_windows_item", return_value=False),
        ):
            self.assertEqual(
                self.svc._play_pending_windows_voice(now=now + timedelta(seconds=20)),
                0,
            )

        spoken: list[str] = []
        with (
            patch(
                "igris.tasks.personal_service.windows_playback_is_idle",
                return_value=True,
            ),
            patch.object(
                self.svc,
                "_play_windows_item",
                side_effect=lambda text, _vid: spoken.append(text) or True,
            ),
        ):
            self.assertEqual(
                self.svc._play_pending_windows_voice(now=now + timedelta(seconds=25)),
                1,
            )
            self.assertEqual(
                self.svc._play_pending_windows_voice(now=now + timedelta(seconds=35)),
                0,
            )

        self.assertEqual(len(spoken), 1)
        self.assertIn("You have 7 unread updates:", spoken[0])
        self.assertIn("3 from other sources", spoken[0])
        self.assertEqual(len(self.store.list_notifications(limit=20)), 8)

    def test_opt_in_media_pause_only_for_important_and_resumes_exact_session(
        self,
    ) -> None:
        now = datetime(2026, 12, 31, 16, 0, tzinfo=IST)
        paused_log: list[str] = []
        resumed_log: list[str] = []
        state = {"playing": True}

        def list_sessions():
            return [
                {
                    "id": "Spotify.exe",
                    "status": "Playing" if state["playing"] else "Paused",
                },
                {"id": "UnknownPlayer.exe", "status": "Paused"},
            ]

        def pause_session(sid: str) -> bool:
            paused_log.append(sid)
            state["playing"] = False
            return True

        def resume_session(sid: str) -> bool:
            resumed_log.append(sid)
            state["playing"] = True
            return True

        controller = MediaSessionController(
            list_fn=list_sessions,
            pause_fn=pause_session,
            resume_fn=resume_session,
        )
        svc = PersonalService(
            task_store=self.store,
            approval_store=self.approvals,
            toast_fn=lambda _t, _b: {"enabled": True, "status": "dispatched"},
            media_controller=controller,
        )

        # Important alert while pref is OFF (default) must NOT touch media.
        notif = self.store.record_notification(
            kind="reminder",
            title="Meeting",
            body="Start now",
            speak_text="Meeting starts now.",
            channels={"source_app": "Igris", "important": True},
            now=now,
        )
        with patch(
            "igris.tasks.personal_service.windows_playback_is_idle",
            return_value=False,
        ):
            self.assertEqual(svc._play_pending_windows_voice(now=now), 0)
        self.assertEqual(paused_log, [])
        self.assertEqual(resumed_log, [])

        # Enable opt-in preference -> non-important ordinary alert still does NOT pause.
        self.store.set_state(
            "personal_preferences",
            json.dumps({"pause_media_for_important_alerts": True}),
        )
        self.store.acknowledge_notification(notif["id"])
        self.store.record_notification(
            kind="activity",
            title="Upload",
            body="Video",
            speak_text="New video.",
            channels={"source_app": "YouTube", "important": False},
            now=now + timedelta(seconds=5),
        )
        with patch(
            "igris.tasks.personal_service.windows_playback_is_idle",
            return_value=False,
        ):
            self.assertEqual(
                svc._play_pending_windows_voice(now=now + timedelta(seconds=6)), 0
            )
        self.assertEqual(paused_log, [])

        # Important alert pauses Spotify, plays, and resumes Spotify even on error.
        self.store.record_notification(
            kind="reminder",
            title="Urgent",
            body="Check now",
            speak_text="Urgent reminder.",
            channels={"source_app": "Igris", "important": True},
            now=now + timedelta(seconds=10),
        )
        with (
            patch(
                "igris.tasks.personal_service.windows_playback_is_idle",
                side_effect=[False, True],
            ),
            patch.object(svc, "_play_windows_item", side_effect=RuntimeError("boom")),
        ):
            with self.assertRaises(RuntimeError):
                svc._play_pending_windows_voice(now=now + timedelta(seconds=11))
        self.assertEqual(paused_log, ["Spotify.exe"])
        self.assertEqual(resumed_log, ["Spotify.exe"])

    def test_media_classifier_and_call_protection(self) -> None:
        self.assertEqual(classify_media_session("Spotify.exe"), "allowed_media")
        self.assertEqual(
            classify_media_session("org.mpris.MediaPlayer2.vlc"), "allowed_media"
        )
        self.assertEqual(classify_media_session("ms-teams.exe"), "call_excluded")
        self.assertEqual(
            classify_media_session("Zoom Meetings - Spotify"), "call_excluded"
        )
        # Browsers and browser-owned MPRIS processes are excluded.
        for label in (
            "chrome.exe",
            "msedge.exe",
            "org.mpris.MediaPlayer2.firefox.instance_1_2",
            "Brave Browser",
            "Arc.exe",
            "zen.exe",
        ):
            self.assertEqual(classify_media_session(label), "call_excluded", label)
        self.assertEqual(
            classify_media_session("org.mpris.MediaPlayer2.vlc", process="firefox"),
            "call_excluded",
        )
        # Short denylist tokens must not trigger inside unrelated words.
        self.assertEqual(classify_media_session("Spotify Search"), "allowed_media")
        self.assertEqual(classify_media_session("SomeCustomApp.exe"), "unknown")

        paused: list[str] = []
        controller = MediaSessionController(
            list_fn=lambda: [
                {"id": "Spotify.exe", "status": "Playing"},
                {"id": "Discord.exe", "status": "Playing"},
            ],
            pause_fn=lambda sid: paused.append(sid) or True,
            resume_fn=lambda _sid: True,
        )
        self.assertEqual(controller.pause_supported_playing(), [])
        self.assertEqual(paused, [])

        # Resume refuses sessions Igris never paused and non-whitelisted IDs.
        resumed = controller.resume_sessions(["Discord.exe", "Spotify.exe"])
        self.assertEqual(resumed, [])

    def test_windows_action_script_never_interpolates_session_ids(self) -> None:
        hostile_id = "Spotify$(Write-Host pwned);'`\"$env:USERPROFILE"
        env = _windows_action_env(hostile_id, "Pause", "a" * 64)
        self.assertNotIn(hostile_id, _WINDOWS_ACTION_PS)
        self.assertNotIn("pwned", _WINDOWS_ACTION_PS)
        self.assertIn("IGRIS_MEDIA_TARGET_B64", _WINDOWS_ACTION_PS)
        self.assertEqual(env["IGRIS_MEDIA_ACTION"], "Pause")
        self.assertEqual(env["IGRIS_MEDIA_EXPECT_FP"], "a" * 64)
        with self.assertRaises(ValueError):
            _windows_action_env("Spotify.exe", "Stop")  # type: ignore[arg-type]

    def test_resolve_powershell_rejects_untrusted_system_root(self) -> None:
        with (
            patch.dict("os.environ", {"SystemRoot": r"C:\EvilDir"}, clear=False),
            patch(
                "igris.tasks.media_session.os.path.isfile",
                side_effect=lambda p: (
                    p == r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
                ),
            ),
        ):
            self.assertEqual(
                _resolve_powershell(),
                r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
            )
        with (
            patch.dict("os.environ", {"SystemRoot": r"D:\Windows"}, clear=False),
            patch(
                "igris.tasks.media_session.os.path.isfile",
                side_effect=lambda p: (
                    p == r"D:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
                ),
            ),
        ):
            self.assertEqual(
                _resolve_powershell(),
                r"D:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
            )

    def test_duplicate_unsupported_and_changed_sessions_fail_closed(self) -> None:
        fp_a = "1" * 64
        fp_b = "2" * 64
        sessions = [
            {"id": "Spotify.exe", "status": "Playing", "fingerprint": fp_a},
            {"id": "Spotify.exe", "status": "Paused", "fingerprint": fp_b},
            {
                "id": "vlc.exe",
                "status": "Playing",
                "pause_enabled": False,
                "fingerprint": fp_a,
            },
            {
                "id": "mpv.exe",
                "status": "Playing",
                "pause_enabled": True,
                "fingerprint": "",
            },
        ]
        paused: list[str] = []
        resumed: list[str] = []
        controller = MediaSessionController(
            list_fn=lambda: sessions,
            pause_fn=lambda sid: paused.append(sid) or True,
            resume_fn=lambda sid: resumed.append(sid) or True,
        )
        self.assertEqual(controller.pause_supported_playing(), [])
        self.assertEqual(paused, [])

        # Unique supported session pauses, then refuses resume if changed or unpaused.
        sessions[:] = [
            {
                "id": "vlc.exe",
                "status": "Playing",
                "pause_enabled": True,
                "play_enabled": True,
                "fingerprint": fp_a,
                "owner": ":1.10",
                "pid": 100,
            }
        ]
        self.assertEqual(controller.pause_supported_playing(), ["vlc.exe"])
        sessions[0]["status"] = "Paused"
        sessions[0]["fingerprint"] = fp_b
        self.assertEqual(controller.resume_sessions(["vlc.exe"]), [])
        self.assertEqual(resumed, [])

        # Also refuses resume when already playing or when D-Bus owner/pid changes.
        sessions[0]["status"] = "Playing"
        sessions[0]["fingerprint"] = fp_a
        self.assertEqual(controller.pause_supported_playing(), ["vlc.exe"])
        sessions[0]["status"] = "Paused"
        sessions[0]["owner"] = ":1.99"
        self.assertEqual(controller.resume_sessions(["vlc.exe"]), [])
        self.assertEqual(resumed, [])

    def test_linux_mpris_skips_activatable_and_captures_process_and_controls(
        self,
    ) -> None:
        list_out = json.dumps(
            [
                {
                    "name": "org.mpris.MediaPlayer2.vlc",
                    "pid": None,
                    "process": None,
                    "connection": "(activatable)",
                },
                {
                    "name": "org.mpris.MediaPlayer2.spotify",
                    "pid": 4242,
                    "process": "spotify",
                    "connection": ":1.42",
                },
            ]
        ).encode()

        def fake_run(cmd, **_kwargs):
            if cmd[3] == "list":
                return MagicMock(stdout=list_out)
            prop = cmd[-1]
            data_map = {
                "PlaybackStatus": "Playing",
                "CanPause": True,
                "CanPlay": True,
                "Metadata": {
                    "mpris:trackid": {"type": "o", "data": "/t/1"},
                    "xesam:title": {"type": "s", "data": "Song"},
                    "xesam:artist": {"type": "as", "data": ["Artist"]},
                    "xesam:album": {"type": "s", "data": "Album"},
                },
            }
            return MagicMock(stdout=json.dumps({"data": data_map[prop]}).encode())

        with (
            patch(
                "igris.tasks.media_session.shutil.which", return_value="/usr/bin/busctl"
            ),
            patch("igris.tasks.media_session.subprocess.run", side_effect=fake_run),
        ):
            found = _list_linux_mpris_sessions()

        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["id"], "org.mpris.MediaPlayer2.spotify")
        self.assertEqual(found[0]["owner"], ":1.42")
        self.assertEqual(found[0]["pid"], 4242)
        self.assertEqual(found[0]["process"], "spotify")
        self.assertTrue(found[0]["pause_enabled"])
        self.assertTrue(found[0]["play_enabled"])
        self.assertEqual(len(found[0]["fingerprint"]), 64)


class TestLinuxNotificationIdleAwareness(unittest.TestCase):
    def test_idle_check_requires_pactl_and_all_corked(self) -> None:
        with patch(
            "igris.functions.linux_notifications.shutil.which", return_value=None
        ):
            self.assertFalse(linux_notifications.linux_playback_is_idle())

        with (
            patch(
                "igris.functions.linux_notifications.shutil.which",
                return_value="/usr/bin/pactl",
            ),
            patch(
                "igris.functions.linux_notifications.subprocess.run",
                return_value=MagicMock(
                    stdout=json.dumps([{"corked": True}, {"corked": True}]).encode()
                ),
            ),
        ):
            self.assertTrue(linux_notifications.linux_playback_is_idle())

        with (
            patch(
                "igris.functions.linux_notifications.shutil.which",
                return_value="/usr/bin/pactl",
            ),
            patch(
                "igris.functions.linux_notifications.subprocess.run",
                return_value=MagicMock(stdout=json.dumps([{"corked": False}]).encode()),
            ),
        ):
            self.assertFalse(linux_notifications.linux_playback_is_idle())

        with (
            patch(
                "igris.functions.linux_notifications.shutil.which",
                return_value="/usr/bin/pactl",
            ),
            patch(
                "igris.functions.linux_notifications.subprocess.run",
                return_value=MagicMock(stdout=b"{invalid"),
            ),
        ):
            self.assertFalse(linux_notifications.linux_playback_is_idle())

    def test_play_linux_notification_rechecks_idle_before_paplay(self) -> None:
        with (
            patch(
                "igris.functions.linux_notifications.shutil.which",
                return_value="/usr/bin/paplay",
            ),
            patch(
                "igris.functions.linux_notifications._pulse_idle",
                return_value=False,
            ),
            patch("igris.functions.linux_notifications.subprocess.run") as run,
        ):
            self.assertFalse(linux_notifications.play_linux_notification(b"RIFF"))
            run.assert_not_called()
