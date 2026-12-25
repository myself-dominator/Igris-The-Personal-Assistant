from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from openjarvis.tasks.personal_service import PersonalService, personal_preferences, speech_is_quiet
from openjarvis.tasks.store import IST, TaskStore
from openjarvis.tools.task_manage import TaskManageTool


class PersonalizationTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "tasks.db"
        self.store = TaskStore(self.path)
        self.addCleanup(self.store.close)

    def test_daily_reminder_advances_to_tomorrow_and_keeps_task_active(self):
        now = datetime(2026, 12, 21, 13, 0, tzinfo=IST)
        task = self.store.add_task("Synthetic task", remind_daily_at="13:30", now=now)
        self.assertEqual(self.store.get_due_reminders(now=now), [])
        due = now.replace(minute=30)
        self.assertEqual(len(self.store.get_due_reminders(now=due)), 1)
        self.store.mark_reminded(task["id"], now=due, expected_at=task["remind_at"])
        self.assertEqual(self.store.get_due_reminders(now=due), [])
        self.assertEqual(self.store.list_active()[0]["remind_at_ist"], "2026-12-22 01:30 PM IST")
        self.assertEqual(len(self.store.get_due_reminders(now=due.replace(day=22))), 1)
        cleared = self.store.update_task(task["id"], remind_daily_at="")
        self.assertIsNone(cleared["remind_at"])

    def test_quiet_hours_wrap_midnight_and_preferences_can_be_forgotten(self):
        self.assertEqual(personal_preferences(self.store), {})
        prefs = {"quiet_start": "22:00", "quiet_end": "07:00", "first_priority": "calendar"}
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
        self.store.set_state("personal_preferences", json.dumps({
            "first_priority": "calendar", "tone": "formal", "voice_id": "bf_emma",
        }))
        calendar = [{"id": "event1", "title": "Synthetic event", "time": "3 PM"}]
        email = [{"id": "email1", "sender": "Example", "subject": "Synthetic email"}]
        toast, mail = Mock(return_value={"status": "delivered"}), Mock()
        svc = PersonalService(
            task_store=self.store, approval_store=Mock(),
            toast_fn=toast, email_fn=mail,
            email_fetcher=lambda: (email, "gmail"),
            calendar_fetcher=lambda: (calendar, None),
        )
        login = svc.login_briefing()
        self.assertIsNotNone(login)
        toast.assert_not_called()
        mail.assert_not_called()
        first = svc.claim_voice(login["id"])
        self.assertEqual([item["source"] for item in first["items"]], ["calendar", "email", "tasks"])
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
        self.assertTrue(tool.execute(action="mute_updates", topic="Project Cedar").success)
        self.assertTrue(tool.execute(action="mute_updates", topic="email").success)
        self.store.add_task("Project Cedar", remind_at="today 12 PM", now=now)
        toast = Mock(return_value={"status": "dispatched"})
        svc = PersonalService(
            task_store=self.store, approval_store=Mock(), toast_fn=toast,
            email_fetcher=lambda: ([{"sender": "Example", "subject": "Other mail"}], "gmail"),
            calendar_fetcher=lambda: ([{"title": "Project Cedar"}, {"title": "Math class"}], None),
        )
        briefing = svc.run_briefing(now=now, send_email=False)
        self.assertNotIn("Project Cedar", briefing["body"])
        self.assertNotIn("Other mail", briefing["body"])
        self.assertIn("Math class", svc.login_briefing()["body"])
        with patch("openjarvis.tasks.personal_service._load_smtp_config", return_value={}):
            sent = svc.run_due_reminders(now=now)
        self.assertEqual(sent[0]["title"], "Reminder: Project Cedar")

    def test_unseen_reminders_repeat_once_after_restart_and_seen_reminders_stop(self):
        now = datetime(2026, 12, 22, 12, tzinfo=IST)
        toast = Mock(return_value={"status": "dispatched"})
        mail = Mock()
        svc = PersonalService(task_store=self.store, approval_store=Mock(), toast_fn=toast, email_fn=mail)
        self.store.add_task("Repeat me", remind_at="today 12 PM", now=now)
        self.store.add_task("Already seen", remind_at="today 12 PM", now=now)
        self.store.add_task("Completed", remind_at="today 12 PM", now=now)
        with patch("openjarvis.tasks.personal_service._load_smtp_config", return_value={}):
            sent = {item["title"]: item for item in svc.run_due_reminders(now=now)}
        self.store.acknowledge_notification(sent["Reminder: Already seen"]["id"])
        self.store.complete_or_delete_task(sent["Reminder: Completed"]["task_id"], completed=True)
        toast.reset_mock()
        reopened = TaskStore(self.path)
        self.addCleanup(reopened.close)
        svc = PersonalService(task_store=reopened, approval_store=Mock(), toast_fn=toast, email_fn=mail)
        self.assertEqual(svc.run_due_followups(now=now + timedelta(minutes=14)), 0)
        self.assertEqual(svc.run_due_followups(now=now + timedelta(minutes=15)), 1)
        toast.assert_called_once_with("Reminder: Repeat me", sent["Reminder: Repeat me"]["body"])
        rows = {item["title"]: item for item in reopened.list_notifications()}
        self.assertIsNotNone(rows["Reminder: Repeat me"]["followup_at"])
        self.assertIsNone(rows["Reminder: Already seen"]["followup_at"])
        self.assertIsNone(rows["Reminder: Completed"]["followup_at"])
        self.assertEqual(svc.run_due_followups(now=now + timedelta(minutes=30)), 0)
        mail.assert_not_called()

    def test_briefing_followup_rechecks_muted_topics_and_does_not_replay_heard_speech(self):
        now = datetime(2026, 12, 22, 13, tzinfo=IST)
        toast = Mock(return_value={"status": "dispatched"})
        svc = PersonalService(
            task_store=self.store, approval_store=Mock(), toast_fn=toast,
            email_fetcher=lambda: ([], "gmail"),
            calendar_fetcher=lambda: ([{"title": "Project Cedar"}, {"title": "Math class"}], None),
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
            task_store=self.store, approval_store=Mock(), toast_fn=Mock(return_value={}),
            email_fetcher=lambda: ([], "gmail"), calendar_fetcher=lambda: ([], None),
        )
        notif = svc.run_briefing(now=now, send_email=False)
        with (
            patch("openjarvis.tasks.personal_service.windows_playback_is_idle") as idle,
            patch.object(svc, "_play_windows_item") as play,
        ):
            svc._play_pending_windows_voice(now=now + timedelta(seconds=19))
            play.assert_not_called()
            idle.return_value = False
            svc._play_pending_windows_voice(now=now + timedelta(seconds=20))
            play.assert_not_called()
            idle.return_value = True
            svc._play_pending_windows_voice(now=now + timedelta(seconds=21))
            svc._play_pending_windows_voice(now=now + timedelta(seconds=22))
            play.assert_called_once_with("Your scheduled Igris briefing is ready.", None)
            self.assertEqual(svc.run_due_followups(now=now + timedelta(minutes=15)), 1)
            svc._play_pending_windows_voice(now=now + timedelta(minutes=15, seconds=20))
            self.assertEqual(play.call_count, 2)
            self.assertIn("still unread", play.call_args.args[0])
            self.store.acknowledge_notification(notif["id"])
            self.assertEqual(self.store.recent_voice_notifications(now=now + timedelta(minutes=16)), [])

    def test_idle_check_in_requires_idle_audio_and_respects_quiet_hours_and_cooldown(self):
        now = datetime(2026, 12, 22, 12, tzinfo=IST)
        svc = PersonalService(task_store=self.store, approval_store=Mock())
        self.store.set_state("personal_preferences", json.dumps({
            "quiet_start": "22:00", "quiet_end": "07:00", "voice_id": "bf_emma",
        }))
        with patch("openjarvis.tasks.personal_service.windows_playback_is_idle", return_value=False) as probe:
            self.assertIsNone(svc.claim_idle_check_in(now=now.replace(hour=23)))
            probe.assert_not_called()
            self.assertIsNone(svc.claim_idle_check_in(now=now))
            probe.return_value = True
            self.assertEqual(svc.claim_idle_check_in(now=now), {
                "text": "Can I help with anything?", "voice_id": "bf_emma",
            })
            self.assertIsNone(svc.claim_idle_check_in(now=now + timedelta(minutes=119)))
            self.assertIsNotNone(svc.claim_idle_check_in(now=now + timedelta(hours=2)))
            self.store.set_state("personal_preferences", json.dumps({"idle_check_ins": False}))
            self.assertIsNone(svc.claim_idle_check_in(now=now + timedelta(hours=4)))
