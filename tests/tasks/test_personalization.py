from __future__ import annotations

import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from igris.tasks.personal_service import (
    PersonalService,
    _safe_connector_docs,
    collect_briefing_summary,
    personal_preferences,
    send_self_email,
    speech_is_quiet,
)
from igris.tasks.store import IST, TaskStore
from igris.tools.task_manage import TaskManageTool


class PersonalizationTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "tasks.db"
        self.store = TaskStore(self.path)
        self.addCleanup(self.store.close)

    def test_briefing_email_has_plain_and_escaped_html_sections(self):
        now = datetime(2026, 12, 25, 21, tzinfo=IST)
        summary = collect_briefing_summary(
            self.store,
            now=now,
            email_fetcher=lambda: (
                [
                    {
                        "sender": "Example",
                        "subject": "Igris: Reminder: previous notice",
                    },
                    {
                        "sender": "Example",
                        "subject": "OpenJarvis: Reminder: legacy notice",
                    },
                    {
                        "sender": "Example",
                        "subject": "OpenJarvis: Briefing (9:00 PM IST)",
                    },
                    {"sender": "Example", "subject": "<b>Open item</b>"},
                ],
                "gmail",
            ),
            calendar_fetcher=lambda: ([], "gcalendar:GoogleAuthError"),
        )
        self.assertNotIn("previous notice", summary["body"])
        self.assertNotIn("legacy notice", summary["body"])
        self.assertNotIn("OpenJarvis: Briefing", summary["body"])
        self.assertNotIn("GoogleAuthError", summary["body"])
        self.assertIn("Google Calendar unavailable", summary["body"])
        self.assertNotIn("###", summary["body"])
        with patch("igris.tasks.personal_service.smtplib.SMTP") as smtp:
            send_self_email(
                "Igris: " + summary["title"],
                summary["body"],
                smtp_cfg={
                    "email": "self@example.test",
                    "password": "synthetic",
                    "host": "example.test",
                },
            )
        message = smtp.return_value.__enter__.return_value.send_message.call_args.args[
            0
        ]
        self.assertEqual(
            message.get_body(preferencelist=("plain",)).get_content().strip(),
            summary["body"],
        )
        html = message.get_body(preferencelist=("html",)).get_content()
        self.assertIn("<h2 ", html)
        self.assertIn("&lt;b&gt;Open item&lt;/b&gt;", html)
        self.assertNotIn("<b>Open item</b>", html)

    def test_briefing_queries_only_unread_inbox_and_checks_fetched_labels(self):
        now = datetime(2026, 12, 25, 21, tzinfo=IST)
        read = SimpleNamespace(title="Read mail", metadata={"labels": ["INBOX"]})
        unread = SimpleNamespace(
            title="Unread mail", metadata={"labels": ["INBOX", "UNREAD"]}
        )
        automated = SimpleNamespace(
            title="Igris: Briefing (1:00 PM IST)",
            metadata={"labels": ["INBOX", "UNREAD"]},
        )
        legacy_automated = SimpleNamespace(
            title="OpenJarvis: Briefing (9:00 PM IST)",
            metadata={"labels": ["INBOX", "UNREAD"]},
        )
        connector = Mock()
        connector.sync.return_value = iter([read, automated, legacy_automated, unread])
        with (
            patch("igris.core.registry.ConnectorRegistry.contains", return_value=True),
            patch(
                "igris.core.registry.ConnectorRegistry.get",
                return_value=lambda: connector,
            ),
        ):
            docs, err = _safe_connector_docs(
                "gmail", since=now, limit=1, unread_inbox=True
            )
        connector.sync.assert_called_once_with(
            since=now, query_extra="in:inbox is:unread"
        )
        self.assertIsNone(err)
        self.assertEqual(docs, [unread])

    def test_imap_briefing_searches_unseen_without_changing_sync_default(self):
        from igris.connectors.gmail_imap import GmailIMAPConnector

        now = datetime(2026, 12, 25, 21, tzinfo=IST)
        conn = GmailIMAPConnector()
        imap = Mock(_igris_uidvalidity="1")
        imap.uid.return_value = ("OK", [b""])
        with (
            patch.object(
                conn,
                "_resolve_credentials",
                return_value=("self@example.test", "synthetic"),
            ),
            patch.object(conn, "_open_imap", return_value=imap),
        ):
            self.assertEqual(list(conn.sync(since=now, unread_only=True)), [])
            self.assertEqual(list(conn.sync(since=now)), [])
        self.assertEqual(
            imap.uid.call_args_list[0].args[:4], ("SEARCH", None, "UNSEEN", "SINCE")
        )
        self.assertEqual(imap.uid.call_args_list[1].args, ("SEARCH", None, "ALL"))

    def test_daily_reminder_advances_to_tomorrow_and_keeps_task_active(self):
        now = datetime(2026, 12, 21, 13, 0, tzinfo=IST)
        task = self.store.add_task("Synthetic task", remind_daily_at="13:30", now=now)
        self.assertEqual(self.store.get_due_reminders(now=now), [])
        due = now.replace(minute=30)
        self.assertEqual(len(self.store.get_due_reminders(now=due)), 1)
        self.store.mark_reminded(task["id"], now=due, expected_at=task["remind_at"])
        self.assertEqual(self.store.get_due_reminders(now=due), [])
        self.assertEqual(
            self.store.list_active()[0]["remind_at_ist"], "2026-12-22 01:30 PM IST"
        )
        self.assertEqual(len(self.store.get_due_reminders(now=due.replace(day=22))), 1)
        cleared = self.store.update_task(task["id"], remind_daily_at="")
        self.assertIsNone(cleared["remind_at"])

    def test_quiet_hours_wrap_midnight_and_preferences_can_be_forgotten(self):
        self.assertEqual(personal_preferences(self.store), {})
        prefs = {
            "quiet_start": "22:00",
            "quiet_end": "07:00",
            "first_priority": "calendar",
        }
        self.store.set_state("personal_preferences", json.dumps(prefs))
        self.assertTrue(speech_is_quiet(prefs, datetime(2026, 12, 21, 23, tzinfo=IST)))
        self.assertTrue(speech_is_quiet(prefs, datetime(2026, 12, 21, 6, tzinfo=IST)))
        self.assertFalse(speech_is_quiet(prefs, datetime(2026, 12, 21, 7, tzinfo=IST)))
        reopened = TaskStore(self.path)
        try:
            self.assertEqual(personal_preferences(reopened), prefs)
        finally:
            reopened.close()
        self.store.set_state("personal_preferences", "{}")
        self.assertEqual(personal_preferences(self.store), {})

    def test_login_and_scheduled_briefings_share_completed_speech_history(self):
        self.store.add_task("Synthetic task")
        self.store.set_state(
            "personal_preferences",
            json.dumps(
                {
                    "first_priority": "calendar",
                    "tone": "formal",
                    "voice_id": "bf_emma",
                }
            ),
        )
        calendar = [{"id": "event1", "title": "Synthetic event", "time": "3 PM"}]
        email = [{"id": "email1", "sender": "Example", "subject": "Synthetic email"}]
        toast, mail = Mock(return_value={"status": "delivered"}), Mock()
        svc = PersonalService(
            task_store=self.store,
            approval_store=Mock(),
            toast_fn=toast,
            email_fn=mail,
            email_fetcher=lambda: (email, "gmail"),
            calendar_fetcher=lambda: (calendar, None),
        )
        login = svc.login_briefing()
        self.assertIsNotNone(login)
        toast.assert_not_called()
        mail.assert_not_called()
        first = svc.claim_voice(login["id"])
        self.assertEqual(
            [item["source"] for item in first["items"]], ["calendar", "email", "tasks"]
        )
        self.assertEqual(first["voice_id"], "bf_emma")
        self.assertIsNone(svc.claim_voice(login["id"]))
        svc.finish_voice(first["token"], first["items"][0]["key"])
        svc.finish_voice(first["token"])

        scheduled = svc.run_briefing(send_email=False)
        self.assertEqual(scheduled["channels"]["email"]["status"], "skipped")
        rest = svc.claim_voice(scheduled["id"])
        self.assertEqual([item["source"] for item in rest["items"]], ["email", "tasks"])
        for item in rest["items"]:
            svc.finish_voice(rest["token"], item["key"])
        svc.finish_voice(rest["token"])
        self.assertIsNone(svc.login_briefing())
        calendar[0]["time"] = "4 PM"
        changed = svc.claim_voice(svc.login_briefing()["id"])
        self.assertEqual([item["source"] for item in changed["items"]], ["calendar"])

    def test_muted_topic_stays_out_of_briefings_but_explicit_reminder_still_fires(self):
        now = datetime(2026, 12, 22, 12, tzinfo=IST)
        tool = TaskManageTool(db_path=str(self.path))
        self.assertTrue(
            tool.execute(action="mute_updates", topic="Project Cedar").success
        )
        self.assertTrue(tool.execute(action="mute_updates", topic="email").success)
        self.store.add_task("Project Cedar", remind_at="today 12 PM", now=now)
        toast = Mock(return_value={"status": "dispatched"})
        svc = PersonalService(
            task_store=self.store,
            approval_store=Mock(),
            toast_fn=toast,
            email_fetcher=lambda: (
                [{"sender": "Example", "subject": "Other mail"}],
                "gmail",
            ),
            calendar_fetcher=lambda: (
                [{"title": "Project Cedar"}, {"title": "Math class"}],
                None,
            ),
        )
        briefing = svc.run_briefing(now=now, send_email=False)
        self.assertNotIn("Project Cedar", briefing["body"])
        self.assertNotIn("Other mail", briefing["body"])
        self.assertIn("Math class", svc.login_briefing()["body"])
        with patch("igris.tasks.personal_service._load_smtp_config", return_value={}):
            sent = svc.run_due_reminders(now=now)
        self.assertEqual(sent[0]["title"], "Reminder: Project Cedar")

    def test_unseen_reminders_repeat_once_after_restart_and_seen_reminders_stop(self):
        now = datetime(2026, 12, 22, 12, tzinfo=IST)
        toast = Mock(return_value={"status": "dispatched"})
        mail = Mock()
        svc = PersonalService(
            task_store=self.store, approval_store=Mock(), toast_fn=toast, email_fn=mail
        )
        self.store.add_task("Repeat me", remind_at="today 12 PM", now=now)
        self.store.add_task("Already seen", remind_at="today 12 PM", now=now)
        self.store.add_task("Completed", remind_at="today 12 PM", now=now)
        with patch("igris.tasks.personal_service._load_smtp_config", return_value={}):
            sent = {item["title"]: item for item in svc.run_due_reminders(now=now)}
        self.store.acknowledge_notification(sent["Reminder: Already seen"]["id"])
        self.store.complete_or_delete_task(
            sent["Reminder: Completed"]["task_id"], completed=True
        )
        toast.reset_mock()
        reopened = TaskStore(self.path)
        self.addCleanup(reopened.close)
        svc = PersonalService(
            task_store=reopened, approval_store=Mock(), toast_fn=toast, email_fn=mail
        )
        self.assertEqual(svc.run_due_followups(now=now + timedelta(minutes=14)), 0)
        self.assertEqual(svc.run_due_followups(now=now + timedelta(minutes=15)), 1)
        toast.assert_called_once_with(
            "Reminder: Repeat me", sent["Reminder: Repeat me"]["body"]
        )
        rows = {item["title"]: item for item in reopened.list_notifications()}
        self.assertIsNotNone(rows["Reminder: Repeat me"]["followup_at"])
        self.assertIsNone(rows["Reminder: Already seen"]["followup_at"])
        self.assertIsNone(rows["Reminder: Completed"]["followup_at"])
        self.assertEqual(svc.run_due_followups(now=now + timedelta(minutes=30)), 0)
        mail.assert_not_called()

    def test_briefing_followup_rechecks_muted_topics_and_does_not_replay_heard_speech(
        self,
    ):
        now = datetime(2026, 12, 22, 13, tzinfo=IST)
        toast = Mock(return_value={"status": "dispatched"})
        svc = PersonalService(
            task_store=self.store,
            approval_store=Mock(),
            toast_fn=toast,
            email_fetcher=lambda: ([], "gmail"),
            calendar_fetcher=lambda: (
                [{"title": "Project Cedar"}, {"title": "Math class"}],
                None,
            ),
        )
        summary = svc.run_briefing(now=now, send_email=False)
        playback = svc.claim_voice(summary["id"])
        for item in playback["items"]:
            svc.finish_voice(playback["token"], item["key"])
        svc.finish_voice(playback["token"])
        self.store.set_update_topic_muted("Project Cedar", True)
        toast.reset_mock()
        self.assertEqual(svc.run_due_followups(now=now + timedelta(minutes=15)), 1)
        self.assertIn("Math class", toast.call_args.args[1])
        self.assertNotIn("Project Cedar", toast.call_args.args[1])
        followup = svc.claim_voice(summary["id"])
        self.assertEqual(len(followup["items"]), 1)
        self.assertIn("still unread", followup["items"][0]["text"])
        svc.finish_voice(followup["token"], followup["items"][0]["key"])
        svc.finish_voice(followup["token"])
        self.assertIsNone(svc.claim_voice(summary["id"]))

    def test_windows_voice_recovers_missed_browser_delivery_once_per_notification(self):
        now = datetime(2026, 12, 22, 13, tzinfo=IST)
        svc = PersonalService(
            task_store=self.store,
            approval_store=Mock(),
            toast_fn=Mock(return_value={}),
            email_fetcher=lambda: ([], "gmail"),
            calendar_fetcher=lambda: ([], None),
        )
        notif = svc.run_briefing(now=now, send_email=False)
        with (
            patch("igris.tasks.personal_service.windows_playback_is_idle") as idle,
            patch.object(svc, "_play_windows_item") as play,
        ):
            idle.return_value = False
            svc._play_pending_windows_voice(now=now)
            play.assert_not_called()
            idle.return_value = True
            svc._play_pending_windows_voice(now=now + timedelta(seconds=1))
            svc._play_pending_windows_voice(now=now + timedelta(seconds=2))
            play.assert_called_once_with(
                "Your scheduled Igris briefing is ready.", None
            )
            self.assertEqual(svc.run_due_followups(now=now + timedelta(minutes=15)), 1)
            svc._play_pending_windows_voice(now=now + timedelta(minutes=15))
            self.assertEqual(play.call_count, 2)
            self.assertIn("still unread", play.call_args.args[0])
            self.store.acknowledge_notification(notif["id"])
            self.assertEqual(
                self.store.recent_voice_notifications(now=now + timedelta(minutes=16)),
                [],
            )

    def test_background_worker_wakes_before_optional_smtp(self):
        waiting = threading.Event()
        played = threading.Event()
        toast = Mock(return_value={"status": "synthetic"})
        order = []

        def send_email(subject, body):
            toast.assert_called_once()
            self.assertTrue(played.wait(2))
            order.append("email")
            return {"status": "synthetic"}

        svc = PersonalService(
            task_store=self.store,
            approval_store=Mock(),
            toast_fn=toast,
            email_fn=send_email,
            poll_interval=60,
        )
        original_wait = svc._voice_wake.wait

        def wait_for_signal(timeout):
            waiting.set()
            return original_wait(timeout)

        def play(text, voice_id):
            order.append(text)
            played.set()
            return True

        worker = threading.Thread(target=svc._run_windows_voice, daemon=True)
        with (
            patch.object(svc._voice_wake, "wait", side_effect=wait_for_signal),
            patch.object(svc, "_play_windows_item", side_effect=play),
            patch(
                "igris.tasks.personal_service.windows_playback_is_idle",
                return_value=True,
            ),
            patch(
                "igris.tasks.personal_service._load_smtp_config",
                return_value={"email": "self@example.test"},
            ),
        ):
            worker.start()
            try:
                self.assertTrue(waiting.wait(2))
                sent = svc.deliver(
                    kind="reminder",
                    title="Sample",
                    body="Ready",
                    speak_text="Sample is ready.",
                )
                self.assertEqual(order, ["Igris. Sample is ready.", "email"])
                self.assertEqual(sent["channels"]["email"], {"status": "synthetic"})
            finally:
                svc._stop_event.set()
                svc._voice_wake.set()
                worker.join(2)
        self.assertFalse(worker.is_alive())

    def test_idle_check_in_requires_idle_audio_and_respects_quiet_hours_and_cooldown(
        self,
    ):
        now = datetime(2026, 12, 22, 12, tzinfo=IST)
        svc = PersonalService(task_store=self.store, approval_store=Mock())
        self.store.set_state(
            "personal_preferences",
            json.dumps(
                {
                    "quiet_start": "22:00",
                    "quiet_end": "07:00",
                    "voice_id": "bf_emma",
                }
            ),
        )
        with patch(
            "igris.tasks.personal_service.windows_playback_is_idle", return_value=False
        ) as probe:
            self.assertIsNone(svc.claim_idle_check_in(now=now.replace(hour=23)))
            probe.assert_not_called()
            self.assertIsNone(svc.claim_idle_check_in(now=now))
            probe.return_value = True
            self.assertEqual(
                svc.claim_idle_check_in(now=now),
                {
                    "text": "Can I help with anything?",
                    "voice_id": "bf_emma",
                },
            )
            self.assertIsNone(svc.claim_idle_check_in(now=now + timedelta(minutes=119)))
            self.assertIsNotNone(svc.claim_idle_check_in(now=now + timedelta(hours=2)))
            self.store.set_state(
                "personal_preferences", json.dumps({"idle_check_ins": False})
            )
            self.assertIsNone(svc.claim_idle_check_in(now=now + timedelta(hours=4)))
