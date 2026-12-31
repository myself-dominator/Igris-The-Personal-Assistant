"""Tests for background voice across all update kinds, local script
discovery/runner, and WhatsApp/Instagram bridge.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from igris.server.tasks_routes import create_tasks_router
from igris.tasks import local_scripts, notification_bridge
from igris.tasks.local_scripts import (
    DEFAULT_SCRIPTS_ROOT,
    LocalScriptRunner,
    ReviewedScriptOption,
    discover_scripts,
    match_script_task,
)
from igris.tasks.personal_service import PersonalService
from igris.tasks.store import IST, TaskStore
from igris.tools.approval_store import STATUS_APPROVED, STATUS_DENIED, ApprovalStore


class TestBackgroundVoiceAllUpdates(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = TaskStore(Path(self._tmp.name) / "tasks.db")
        self.approvals = ApprovalStore(Path(self._tmp.name) / "approvals.db")
        self.addCleanup(self.store.close)
        self.addCleanup(self.approvals.close)
        self.toasts: list[tuple[str, str]] = []
        self.svc = PersonalService(
            task_store=self.store,
            approval_store=self.approvals,
            toast_fn=lambda t, b: (
                self.toasts.append((t, b)) or {"enabled": True, "status": "dispatched"}
            ),
            email_fetcher=lambda: ([], "gmail"),
            calendar_fetcher=lambda: ([], None),
        )

    def test_one_digest_for_backlog_and_separate_important_alert(self) -> None:
        now = datetime(2026, 12, 29, 13, 0, tzinfo=IST)
        for index in range(30):
            self.store.record_notification(
                kind="activity",
                title="Queued update",
                body="Update",
                speak_text="Details stay in the inbox.",
                channels={"source_app": "Telegram"},
                now=now + timedelta(seconds=index),
            )
        self.store.record_notification(
            kind="activity",
            title="Important alert",
            body="Important",
            speak_text="Important alert.",
            channels={"source_app": "Telegram"},
            followup_minutes=15,
            now=now + timedelta(seconds=31),
        )
        with (
            patch(
                "igris.tasks.personal_service.windows_playback_is_idle",
                return_value=True,
            ),
            patch.object(self.svc, "_play_windows_item", return_value=True) as play,
        ):
            self.assertEqual(
                self.svc._play_pending_windows_voice(now=now + timedelta(minutes=1)), 2
            )
            self.assertEqual(
                self.svc._play_pending_windows_voice(now=now + timedelta(minutes=2)), 0
            )

        messages = [call.args[0] for call in play.call_args_list]
        self.assertIn("30 unread updates", messages[0])
        self.assertIn("Important alert.", messages[1])
        self.assertEqual(
            sum(
                not row["acknowledged"]
                for row in self.store.list_notifications(limit=50)
            ),
            31,
        )

    def test_speaks_all_update_kinds_once(
        self,
    ) -> None:
        now = datetime(2026, 12, 29, 13, 0, tzinfo=IST)
        # Activity watches: Telegram, YouTube, WhatsApp, Instagram
        tg_watch = self.store.add_activity_watch(
            "telegram_sender", "@alice", now=now - timedelta(minutes=1)
        )
        yt_watch = self.store.add_activity_watch(
            "youtube", "UC" + "x" * 22, now=now - timedelta(minutes=1)
        )
        wa_watch = self.store.add_activity_watch(
            "whatsapp_sender", "Alice", now=now - timedelta(minutes=1)
        )
        ig_watch = self.store.add_activity_watch(
            "instagram_sender", "Bob", now=now - timedelta(minutes=1)
        )

        self.store.record_activity_notification(
            tg_watch["id"], "tg1", now, "New Telegram message", "From @alice", now=now
        )
        self.store.record_activity_notification(
            yt_watch["id"],
            "yt1",
            now,
            "New YouTube video",
            "Launch clip\nhttps://youtu.be/yt1",
            now=now,
        )
        self.store.record_activity_notification(
            wa_watch["id"], "wa1", now, "New WhatsApp message", "From Alice", now=now
        )
        self.store.record_activity_notification(
            ig_watch["id"], "ig1", now, "New Instagram message", "From Bob", now=now
        )
        self.svc.publish_script_result_notification(
            title="Script completed: Check status",
            body="ok",
            status="completed",
            now=now,
        )
        self.svc.publish_app_update_notification(
            title="App updates: up to date", body="none", status="no_updates", now=now
        )
        task = self.store.add_task("Drink water", remind_at="today 1:00 PM", now=now)
        with patch("igris.tasks.personal_service._load_smtp_config", return_value={}):
            self.svc.run_due_reminders(now=now)
        self.svc.run_briefing(now=now, send_email=False)

        # All automatic announcements wait while another app is playing audio.
        spoken_busy: list[str] = []
        with (
            patch(
                "igris.tasks.personal_service.windows_playback_is_idle",
                return_value=False,
            ),
            patch.object(
                self.svc,
                "_play_windows_item",
                side_effect=lambda txt, _vid: spoken_busy.append(txt),
            ),
        ):
            count_busy = self.svc._play_pending_windows_voice(
                now=now + timedelta(seconds=25), max_items=10
            )
            self.assertEqual(count_busy, 0)
            self.assertEqual(
                self.store.get_state("last_voice_wait_reason"), "audio_busy_or_unknown"
            )

        # When audio becomes idle, each deferred update speaks once.
        spoken_idle: list[str] = []
        with (
            patch(
                "igris.tasks.personal_service.windows_playback_is_idle",
                return_value=True,
            ),
            patch.object(
                self.svc,
                "_play_windows_item",
                side_effect=lambda txt, _vid: spoken_idle.append(txt),
            ),
        ):
            count1 = self.svc._play_pending_windows_voice(
                now=now + timedelta(seconds=30), max_items=10
            )
            count2 = self.svc._play_pending_windows_voice(
                now=now + timedelta(seconds=50), max_items=10
            )

        # 6 ordinary updates collapse into 1 bounded source-count digest;
        # the reminder and briefing remain individual utterances.
        self.assertEqual(count1, 3)
        self.assertEqual(count2, 0)
        self.assertEqual(len(self.store.list_notifications(kind="activity")), 4)
        self.assertEqual(len(self.store.list_notifications(kind="script_result")), 1)
        self.assertEqual(len(self.store.list_notifications(kind="app_update")), 1)
        joined = "\n".join(spoken_busy + spoken_idle)
        for expected in (
            "You have 6 unread updates:",
            "1 from Instagram",
            "1 from Scripts",
            "1 from Telegram",
            "1 from WhatsApp",
            "2 from other sources",
            "Open the bell to review each item.",
            "Reminder: Drink water.",
            "Task. Drink water.",
        ):
            self.assertIn(expected, joined)
        self.assertIsNotNone(task["id"])

    def test_busy_audio_defers_alerts_and_bursts_are_not_hidden(self) -> None:
        now = datetime(2026, 12, 29, 15, 0, tzinfo=IST)
        watch = self.store.add_activity_watch(
            "telegram_sender", "@bob", now=now - timedelta(minutes=2)
        )
        self.store.record_activity_notification(
            watch["id"], "defer-1", now, "New Telegram message", "From @bob", now=now
        )
        with (
            patch(
                "igris.tasks.personal_service.windows_playback_is_idle",
                return_value=False,
            ),
            patch.object(self.svc, "_play_windows_item") as play,
        ):
            self.assertEqual(
                self.svc._play_pending_windows_voice(now=now + timedelta(seconds=25)), 0
            )
            play.assert_not_called()
            self.assertEqual(
                self.store.get_state("last_voice_wait_reason"), "audio_busy_or_unknown"
            )

        # 2. Burst regression: 25 unacknowledged activity rows where #1..#20 are already
        # heard;
        # #21..#25 must NOT be hidden by LIMIT 20, and #25 must still speak.
        self.store.set_state("personal_preferences", "{}")
        ids: list[str] = []
        for idx in range(25):
            notif = self.store.record_activity_notification(
                watch["id"],
                f"burst-{idx}",
                now + timedelta(seconds=idx),
                "New Telegram message",
                f"From @sender{idx}",
                now=now + timedelta(seconds=idx),
            )
            assert notif is not None
            ids.append(notif["id"])
        for nid in ids[:20]:
            c = self.svc.claim_voice(nid)
            assert c is not None
            self.svc.finish_voice(c["token"], c["items"][0]["key"])
            self.svc.finish_voice(c["token"])

        spoken: list[str] = []
        with (
            patch(
                "igris.tasks.personal_service.windows_playback_is_idle",
                return_value=True,
            ),
            patch.object(
                self.svc,
                "_play_windows_item",
                side_effect=lambda txt, _vid: spoken.append(txt),
            ),
        ):
            count1 = self.svc._play_pending_windows_voice(
                now=now + timedelta(minutes=2), max_items=25
            )
            count2 = self.svc._play_pending_windows_voice(
                now=now + timedelta(minutes=3), max_items=25
            )
        self.assertEqual(count1, 1)
        self.assertEqual(count2, 0)
        self.assertEqual(
            spoken,
            [
                "You have 6 unread updates: 6 from Telegram. "
                "Open the bell to review each item."
            ],
        )
        # All individual inbox entries stay preserved in SQLite.
        self.assertEqual(len(self.store.list_notifications(limit=50)), 26)

    def test_busy_speaker_retains_unheard_update_until_idle_after_ten_minutes(
        self,
    ) -> None:
        now = datetime(2026, 12, 29, 15, 0, tzinfo=IST)
        self.svc._voice_floor = now - timedelta(seconds=1)
        self.store.record_notification(
            kind="activity",
            title="New YouTube upload",
            body="New video",
            speak_text="New video from the fixture channel.",
            channels={"source_app": "YouTube"},
            now=now,
        )
        with (
            patch(
                "igris.tasks.personal_service.windows_playback_is_idle",
                side_effect=[False, True],
            ) as idle,
            patch.object(self.svc, "_play_windows_item", return_value=True) as play,
        ):
            self.assertEqual(
                self.svc._play_pending_windows_voice(now=now + timedelta(minutes=11)), 0
            )
            play.assert_not_called()
            self.assertEqual(
                self.svc._play_pending_windows_voice(now=now + timedelta(minutes=12)), 1
            )
            self.assertEqual(
                self.svc._play_pending_windows_voice(now=now + timedelta(minutes=13)), 0
            )
            self.assertEqual(idle.call_count, 2)
            play.assert_called_once_with(
                "YouTube. New video from the fixture channel.", None
            )

    def test_prevents_double_speak_stale_replay_and_quiet_burst(
        self,
    ) -> None:
        now = datetime(2026, 12, 29, 14, 0, tzinfo=IST)
        # Pre-startup stale alert must be skipped when _voice_floor is set.
        stale = self.store.record_notification(
            kind="activity",
            title="Old Telegram",
            body="From @old",
            speak_text="Old alert",
            now=now - timedelta(minutes=2),
        )
        self.svc._voice_floor = now

        # Browser claims and finishes a fresh alert first -> Windows skips.
        fresh_browser = self.store.record_notification(
            kind="activity",
            title="New Telegram message",
            body="From @one",
            speak_text="From one",
            now=now,
        )
        claim = self.svc.claim_voice(fresh_browser["id"])
        assert claim is not None
        self.svc.finish_voice(claim["token"], claim["items"][0]["key"])
        self.svc.finish_voice(claim["token"])

        # Quiet-hours-suppressed alert stays silent even after quiet hours end.
        self.store.set_state(
            "personal_preferences",
            json.dumps({"quiet_start": "14:00", "quiet_end": "14:05"}),
        )
        quiet_notif = self.svc.publish_script_result_notification(
            title="Script completed: Quiet",
            body="done",
            status="completed",
            now=now + timedelta(seconds=5),
        )
        self.assertEqual(
            quiet_notif["channels"]["voice"]["status"], "suppressed_quiet_hours"
        )

        # Fresh alert for Windows only -> spoken once, then browser claim returns None.
        fresh_win = self.store.record_notification(
            kind="activity",
            title="New Telegram message",
            body="From @two",
            speak_text="From two",
            now=now + timedelta(seconds=10),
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
                side_effect=lambda txt, _vid: spoken.append(txt),
            ),
        ):
            self.svc._play_pending_windows_voice(
                now=now + timedelta(minutes=6), max_items=10
            )

        self.assertEqual(spoken, ["Igris. From two"])
        self.assertIsNone(self.svc.claim_voice(fresh_win["id"]))
        self.assertIsNotNone(stale["id"])

    def test_unseen_important_sender_waits_15m_then_announces_once(
        self,
    ) -> None:
        now = datetime(2026, 12, 29, 15, 0, tzinfo=IST)
        watch = self.store.add_activity_watch("telegram_sender", "@fixture", now=now)
        unread = self.store.record_activity_notification(
            watch["id"], "first", now, "Message", "From fixture", now=now
        )
        seen = self.store.record_activity_notification(
            watch["id"], "second", now, "Message", "From seen", now=now
        )
        assert unread is not None and seen is not None
        self.assertTrue(unread["channels"]["important"])
        self.store.acknowledge_notification(seen["id"])
        self.assertEqual(self.svc.run_due_followups(now=now + timedelta(minutes=14)), 0)
        self.assertEqual(self.svc.run_due_followups(now=now + timedelta(minutes=15)), 1)
        self.svc._voice_floor = now + timedelta(minutes=16)
        with (
            patch(
                "igris.tasks.personal_service.windows_playback_is_idle",
                return_value=False,
            ),
            patch.object(self.svc, "_play_windows_item") as play,
        ):
            self.assertEqual(
                self.svc._play_pending_windows_voice(now=now + timedelta(minutes=17)), 0
            )
            play.assert_not_called()
        with (
            patch(
                "igris.tasks.personal_service.windows_playback_is_idle",
                return_value=True,
            ),
            patch.object(self.svc, "_play_windows_item") as play,
        ):
            self.assertEqual(
                self.svc._play_pending_windows_voice(now=now + timedelta(minutes=18)), 1
            )
            self.assertEqual(
                self.svc._play_pending_windows_voice(now=now + timedelta(minutes=19)), 0
            )
            play.assert_called_once()
            self.assertIn("Telegram", play.call_args.args[0])
            self.assertIn("Still unread", play.call_args.args[0])


class TestLocalScriptDiscoveryAndRunner(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "Scripts"
        self.root.mkdir()
        self.approvals = ApprovalStore(Path(self._tmp.name) / "approvals.db")
        self.addCleanup(self.approvals.close)
        self.store = TaskStore(Path(self._tmp.name) / "tasks.db")
        self.addCleanup(self.store.close)
        self.svc = PersonalService(
            task_store=self.store,
            approval_store=self.approvals,
            toast_fn=lambda _t, _b: {"enabled": True, "status": "dispatched"},
        )

    def test_real_scripts_folder_static_discovery_only_multifunction_option2_reviewed(
        self,
    ) -> None:
        if not DEFAULT_SCRIPTS_ROOT.is_dir():
            self.skipTest("Scripts folder not present")
        scripts = discover_scripts(DEFAULT_SCRIPTS_ROOT)
        names = {s.script_name for s in scripts}
        self.assertIn("Multifunction.bat", names)
        self.assertIn("WEB Blocking.ps1", names)
        reviewed = sorted(
            (s.script_name, o.option_id)
            for s in scripts
            for o in s.options
            if o.reviewed or o.executable
        )
        # Only Multifunction.bat option 2 and read-only WEB Blocking.ps1 option 2 are
        # reviewed.
        self.assertEqual(
            reviewed,
            [
                ("Multifunction.bat", "update_all_apps"),
                ("WEB Blocking.ps1", "show_blocked_urls"),
            ],
        )
        # Unreviewed option match refuses execution.
        hit = match_script_task("Empty User TEMP", inventory=scripts)
        self.assertIsNotNone(hit)
        self.assertEqual(hit["status"], "unreviewed")
        # WEB Blocking block/unblock stays outside auto execution.
        self.assertIsNone(match_script_task("block example.test", inventory=scripts))
        # Ordinary chat phrase without 'script' matches read-only show_blocked_urls.
        wb_hit = match_script_task("show blocked websites", inventory=scripts)
        self.assertIsNotNone(wb_hit)
        self.assertEqual(wb_hit["status"], "matched")
        self.assertEqual(wb_hit["registration"].option_id, "show_blocked_urls")
        # Arbitrary prose, quotes, explanations, and negations must never execute.
        for prose in (
            "I documented update all apps in the guide",
            'He said "update all apps"',
            "What does show blocked websites mean?",
            "Don't update all apps",
        ):
            with self.subTest(prose=prose):
                self.assertIsNone(match_script_task(prose, inventory=scripts))

    @unittest.skipUnless(os.name == "nt", "PowerShell fixture test requires Windows")
    def test_web_blocking_headless_list_uses_fixture_hosts_without_modifying_system(
        self,
    ) -> None:
        import shutil
        import subprocess

        real_ps1 = DEFAULT_SCRIPTS_ROOT / "WEB Blocking.ps1"
        if not real_ps1.is_file():
            self.skipTest("WEB Blocking.ps1 not present")
        ps_copy = self.root / "WEB Blocking.ps1"
        shutil.copy2(real_ps1, ps_copy)
        fixture_hosts = self.root / "hosts.fixture"
        fixture_hosts.write_text(
            "127.0.0.1\tblocked-demo.test\t# Web Handler by IGRIS: blocked-demo.test\n"
            "127.0.0.1\tunrelated.test\t# unrelated comment\n",
            encoding="ascii",
        )
        before = fixture_hosts.read_bytes()
        proc = subprocess.run(
            [
                r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-WindowStyle",
                "Hidden",
                "-File",
                str(ps_copy),
                "--igris-list-blocked",
                "--hosts-file",
                str(fixture_hosts),
            ],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("https://blocked-demo.test", proc.stdout)
        self.assertIn("https://www.blocked-demo.test", proc.stdout)
        self.assertNotIn("unrelated.test", proc.stdout)
        self.assertEqual(fixture_hosts.read_bytes(), before)
        self.assertFalse((self.root / "WEB Blocking-backups").exists())

    def test_delegate_update_verifies_pinned_hash_before_delegating(self) -> None:
        fake_mf = self.root / "Multifunction.bat"
        fake_mf.write_text("@echo off\r\nrem tampered\r\n", encoding="ascii")
        runner = LocalScriptRunner(root=self.root, approval_store=self.approvals)
        with patch(
            "igris.tasks.local_scripts.start_default_app_updates_async"
        ) as delegate:
            res = runner.run("Multifunction.bat", "update_all_apps")
        self.assertEqual(res["status"], "unreviewed_change")
        delegate.assert_not_called()

    @unittest.skipUnless(
        os.name == "nt", "Synthetic batch execution requires Windows cmd.exe"
    )
    def test_tagged_scripts_safe_fail_approval_hash_and_outside_root(
        self,
    ) -> None:
        script_file = self.root / "DemoTools.bat"
        content = (
            "@echo off\r\n"
            ":: IGRIS-OPTION: id=say_ok | label=Synthetic health check | "
            "arg=--igris-ok | side_effect=safe\r\n"
            ":: IGRIS-OPTION: id=say_fail | label=Synthetic failure check | "
            "arg=--igris-fail | side_effect=safe\r\n"
            ":: IGRIS-OPTION: id=risky_wipe | label=Synthetic wipe demo | "
            "arg=--igris-wipe | side_effect=destructive | params=target\r\n"
            'if /i "%~1"=="--igris-ok" (echo SYNTHETIC_OK & exit /b 0)\r\n'
            'if /i "%~1"=="--igris-fail" (echo SYNTHETIC_ERR 1>&2 & exit /b 7)\r\n'
            'if /i "%~1"=="--igris-wipe" (echo WIPED %~3 & exit /b 0)\r\n'
            "echo 1. Unreviewed menu item\r\n"
        )
        script_file.write_bytes(content.encode("utf-8"))
        sha = hashlib.sha256(script_file.read_bytes()).hexdigest()

        reviewed = (
            ReviewedScriptOption(
                script_name="DemoTools.bat",
                option_id="say_ok",
                label="Synthetic health check",
                reviewed_sha256=sha,
                entrypoint_arg="--igris-ok",
                risk="safe",
                aliases=("synthetic health check",),
            ),
            ReviewedScriptOption(
                script_name="DemoTools.bat",
                option_id="say_fail",
                label="Synthetic failure check",
                reviewed_sha256=sha,
                entrypoint_arg="--igris-fail",
                risk="safe",
                aliases=("synthetic failure check",),
            ),
            ReviewedScriptOption(
                script_name="DemoTools.bat",
                option_id="risky_wipe",
                label="Synthetic wipe demo",
                reviewed_sha256=sha,
                entrypoint_arg="--igris-wipe",
                risk="destructive",
                aliases=("synthetic wipe demo",),
                required_params=("target",),
                param_validators={"target": r"^[a-z0-9_-]+$"},
            ),
        )
        inv = discover_scripts(self.root, reviewed=reviewed)
        self.assertEqual(len(inv), 1)
        self.assertEqual(sum(1 for o in inv[0].options if o.reviewed), 3)
        self.assertTrue(
            any(o.option_id == "option_1" and not o.reviewed for o in inv[0].options)
        )

        runner = LocalScriptRunner(
            root=self.root,
            reviewed=reviewed,
            approval_store=self.approvals,
            lock_path=Path(self._tmp.name) / "scripts.lock",
            timeout_seconds=10,
            publish_fn=self.svc.publish_script_result_notification,
        )

        # Safe option succeeds and emits persistent script_result alert.
        ok = runner.run("DemoTools.bat", "say_ok")
        self.assertEqual(ok["status"], "completed")
        self.assertEqual(ok["exit_code"], 0)

        # Failure option reports exit 7 cleanly.
        fail = runner.run("DemoTools.bat", "say_fail")
        self.assertEqual(fail["status"], "failed")
        self.assertEqual(fail["exit_code"], 7)

        # Unreviewed option label is blocked.
        self.assertEqual(
            runner.run("DemoTools.bat", "option_1")["status"], "unreviewed"
        )

        # Destructive option: missing param, injection rejected, approval required,
        # denied, approved.
        self.assertEqual(
            match_script_task(
                "Run synthetic wipe demo", inventory=inv, reviewed=reviewed
            )["status"],
            "missing_params",
        )
        self.assertEqual(
            runner.run("DemoTools.bat", "risky_wipe", params={"target": "a&calc"})[
                "status"
            ],
            "missing_params",
        )
        req = runner.run("DemoTools.bat", "risky_wipe", params={"target": "demo1"})
        self.assertEqual(req["status"], "confirmation_required")
        aid = req["approval_id"]
        self.approvals.update_status(aid, STATUS_DENIED)
        self.assertEqual(
            runner.run(
                "DemoTools.bat",
                "risky_wipe",
                params={"target": "demo1"},
                approval_id=aid,
            )["status"],
            "approval_denied",
        )
        req2 = runner.run("DemoTools.bat", "risky_wipe", params={"target": "demo1"})
        aid2 = req2["approval_id"]
        self.approvals.update_status(aid2, STATUS_APPROVED)
        # Wrong param digest cannot reuse approval.
        self.assertEqual(
            runner.run(
                "DemoTools.bat",
                "risky_wipe",
                params={"target": "demo2"},
                approval_id=aid2,
            )["status"],
            "approval_denied",
        )
        done = runner.run(
            "DemoTools.bat", "risky_wipe", params={"target": "demo1"}, approval_id=aid2
        )
        self.assertEqual(done["status"], "completed")

        # Ambiguous reviewed labels ask instead of guessing.
        amb_reviewed = (
            ReviewedScriptOption(
                "A.bat",
                "clean_a",
                "Check alpha report",
                sha,
                "--igris-a",
                aliases=("check report",),
            ),
            ReviewedScriptOption(
                "B.bat",
                "clean_b",
                "Check beta report",
                sha,
                "--igris-b",
                aliases=("check report",),
            ),
        )
        amb = match_script_task("check report", inventory=inv, reviewed=amb_reviewed)
        self.assertIsNotNone(amb)
        self.assertEqual(amb["status"], "ambiguous")

        # Outside root blocked.
        self.assertEqual(
            runner.run("..\\outside.bat", "say_ok")["status"], "unsafe_path"
        )

        # Reparse/symlink blocked.
        with patch.object(local_scripts, "_is_symlink_or_reparse", return_value=True):
            self.assertEqual(
                runner.run("DemoTools.bat", "say_ok")["status"], "unsafe_path"
            )

        # Modified bytes since review blocked.
        script_file.write_bytes((content + "\r\nrem changed\r\n").encode("utf-8"))
        self.assertEqual(
            runner.run("DemoTools.bat", "say_ok")["status"], "unreviewed_change"
        )

        self.assertEqual(len(self.store.list_notifications(kind="script_result")), 3)


class TestWhatsAppInstagramBridgeEndToEnd(unittest.TestCase):
    def test_authenticated_ingest_persistence_hidden_duplicate_and_background_voice(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as d:
            cfg_dir = Path(d)
            store = TaskStore(cfg_dir / "tasks.db")
            approvals = ApprovalStore(cfg_dir / "approvals.db")
            toasts: list[tuple[str, str]] = []
            svc = PersonalService(
                task_store=store,
                approval_store=approvals,
                toast_fn=lambda t, b: (
                    toasts.append((t, b)) or {"enabled": True, "status": "dispatched"}
                ),
            )
            app = FastAPI()
            app.state.personal_service = svc
            app.include_router(create_tasks_router())

            now = datetime.now(timezone.utc)
            store.add_activity_watch(
                "whatsapp_sender", "Alice Example", now=now - timedelta(seconds=5)
            )
            store.add_activity_watch(
                "instagram_sender", "Bob Example", now=now - timedelta(seconds=5)
            )

            try:
                with patch.object(
                    notification_bridge, "get_config_dir", return_value=cfg_dir
                ):
                    token = notification_bridge.ensure_bridge_token()
                    client = TestClient(
                        app,
                        base_url="http://127.0.0.1:8000",
                        client=("127.0.0.1", 12345),
                    )

                    # Unauthenticated & browser Origin rejected
                    self.assertEqual(
                        client.post(
                            "/v1/tasks/notifications/bridge/ingest", json={}
                        ).status_code,
                        403,
                    )
                    self.assertEqual(
                        client.post(
                            "/v1/tasks/notifications/bridge/ingest",
                            headers={
                                "X-Igris-Bridge-Token": token,
                                "Origin": "https://evil.example",
                            },
                            json={},
                        ).status_code,
                        403,
                    )

                    headers = {"X-Igris-Bridge-Token": token}
                    secret = "PRIVATE_MESSAGE_NEVER_PERSISTED"

                    # Hidden sender preview rejected without alert
                    hidden = client.post(
                        "/v1/tasks/notifications/bridge/ingest",
                        headers=headers,
                        json={
                            "app_id": "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App",
                            "app_name": "WhatsApp",
                            "title": "2 new messages",
                            "body": secret,
                            "event_id": "wa-hidden-1",
                            "timestamp": now.isoformat(),
                        },
                    )
                    self.assertEqual(hidden.status_code, 200)
                    self.assertEqual(
                        hidden.json()["status"], "unattributable_hidden_preview"
                    )
                    self.assertFalse(hidden.json()["alerted"])

                    # Real-shaped synthetic WhatsApp and Instagram sender events
                    wa = client.post(
                        "/v1/tasks/notifications/bridge/ingest",
                        headers=headers,
                        json={
                            "app_id": "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App",
                            "app_name": "WhatsApp",
                            "title": "Alice Example",
                            "body": secret,
                            "message": secret,
                            "preview": secret,
                            "event_id": "wa-1",
                            "timestamp": now.isoformat(),
                        },
                    )
                    self.assertEqual(wa.json()["status"], "alerted")

                    wa_dup = client.post(
                        "/v1/tasks/notifications/bridge/ingest",
                        headers=headers,
                        json={
                            "app_id": "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App",
                            "app_name": "WhatsApp",
                            "title": "Alice Example",
                            "event_id": "wa-1",
                            "timestamp": now.isoformat(),
                        },
                    )
                    self.assertFalse(wa_dup.json()["alerted"])

                    ig = client.post(
                        "/v1/tasks/notifications/bridge/ingest",
                        headers=headers,
                        json={
                            "app_id": "Facebook.InstagramBeta_8xx8rvfyw5nnt!App",
                            "app_name": "Instagram",
                            "title": "Bob Example",
                            "body": secret,
                            "event_id": "ig-1",
                            "timestamp": now.isoformat(),
                        },
                    )
                    self.assertEqual(ig.json()["status"], "alerted")

                    # Confirm zero private message text stored
                    all_rows = json.dumps(store.list_notifications(kind="activity"))
                    self.assertNotIn(secret, all_rows)
                    self.assertEqual(len(store.list_notifications(kind="activity")), 2)

                    # Confirm both flow through background Windows voice consumer once
                    # each
                    spoken: list[str] = []
                    with (
                        patch(
                            "igris.tasks.personal_service.windows_playback_is_idle",
                            return_value=True,
                        ),
                        patch.object(
                            svc,
                            "_play_windows_item",
                            side_effect=lambda txt, _vid: spoken.append(txt),
                        ),
                    ):
                        count = svc._play_pending_windows_voice(
                            now=now + timedelta(seconds=25), max_items=10
                        )
                        count_again = svc._play_pending_windows_voice(
                            now=now + timedelta(seconds=45), max_items=10
                        )
                    self.assertEqual(count, 2)
                    self.assertEqual(count_again, 0)
                    self.assertIn("New WhatsApp message. From Alice Example", spoken)
                    self.assertIn("New Instagram message. From Bob Example", spoken)
            finally:
                approvals.close()
                store.close()


if __name__ == "__main__":
    unittest.main()
