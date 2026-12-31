"""Synthetic tests for chat-independent tasks, IST briefings, approvals,
and delivery.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from igris.tasks.personal_service import (
    PersonalService,
    assess_outbound_sensitivity,
    latest_due_briefing_slot,
    next_briefing_ist,
)
from igris.tasks.store import IST, TaskStore, parse_ist_datetime
from igris.tools.approval_store import (
    STATUS_APPROVED,
    STATUS_DENIED,
    STATUS_EXECUTED,
    ApprovalStore,
)
from igris.tools.task_manage import TaskManageTool


class TestTaskStoreAndReminders(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp.name) / "tasks.db")
        self.approval_db_path = str(Path(self._tmp.name) / "approvals.db")
        self.store = TaskStore(db_path=self.db_path)
        self.approvals = ApprovalStore(db_path=self.approval_db_path)

    def tearDown(self) -> None:
        self.store.close()
        self.approvals.close()
        self._tmp.cleanup()

    def test_ist_parsing_and_persistence_across_reopen(self) -> None:
        ref = datetime(2026, 12, 21, 10, 0, tzinfo=IST)
        utc_iso = parse_ist_datetime("today 6:30 PM", now=ref)
        self.assertEqual(datetime.fromisoformat(utc_iso).astimezone(IST).hour, 18)
        self.assertEqual(datetime.fromisoformat(utc_iso).astimezone(IST).minute, 30)

        t = self.store.add_task(
            "Pay broadband bill", remind_at="today 6:30 PM", now=ref
        )
        self.store.close()

        reopened = TaskStore(db_path=self.db_path)
        try:
            active = reopened.list_active()
            self.assertEqual(len(active), 1)
            self.assertEqual(active[0]["id"], t["id"])
            self.assertEqual(active[0]["title"], "Pay broadband bill")
            self.assertIn("06:30 PM IST", active[0]["remind_at_ist"])
        finally:
            reopened.close()
            self.store = TaskStore(db_path=self.db_path)

    def test_deleted_tasks_not_recovered_and_never_auto_purged(self) -> None:
        t1 = self.store.add_task("Keep me")
        t2 = self.store.add_task("Finish me")
        t3 = self.store.add_task("Remove me")

        self.store.complete_or_delete_task(t2["id"], completed=True)
        self.store.complete_or_delete_task(t3["id"], completed=False)

        active = self.store.list_active()
        self.assertEqual([t["id"] for t in active], [t1["id"]])

        deleted = self.store.list_deleted()
        self.assertEqual({t["id"] for t in deleted}, {t2["id"], t3["id"]})
        # Deleted tasks cannot be updated/recovered into active state
        self.assertIsNone(self.store.update_task(t2["id"], title="Recovered?"))
        self.assertEqual([t["id"] for t in self.store.list_active()], [t1["id"]])

    def test_permanent_delete_requires_per_task_approval(self) -> None:
        t1 = self.store.add_task("Sensitive note")
        t2 = self.store.add_task("Another task")
        self.store.complete_or_delete_task(t1["id"], completed=True)

        with self.assertRaises(PermissionError):
            self.store.permanent_delete_task(
                t1["id"], approval_id="", approval_store=self.approvals
            )

        req1 = self.store.request_permanent_delete(
            t1["id"], approval_store=self.approvals
        )
        # Still denied while pending
        with self.assertRaises(PermissionError):
            self.store.permanent_delete_task(
                t1["id"], approval_id=req1.id, approval_store=self.approvals
            )

        # Denied cannot purge
        self.approvals.update_status(req1.id, STATUS_DENIED)
        with self.assertRaises(PermissionError):
            self.store.permanent_delete_task(
                t1["id"], approval_id=req1.id, approval_store=self.approvals
            )
        self.assertIsNotNone(self.store.get_task(t1["id"]))

        # Approve for t1 only; cannot reuse for t2
        req1_b = self.store.request_permanent_delete(
            t1["id"], approval_store=self.approvals
        )
        self.approvals.update_status(req1_b.id, STATUS_APPROVED)
        with self.assertRaises(PermissionError):
            self.store.permanent_delete_task(
                t2["id"], approval_id=req1_b.id, approval_store=self.approvals
            )

        purged = self.store.permanent_delete_task(
            t1["id"], approval_id=req1_b.id, approval_store=self.approvals
        )
        self.assertTrue(purged)
        self.assertIsNone(self.store.get_task(t1["id"]))
        self.assertIsNotNone(self.store.get_task(t2["id"]))
        self.assertEqual(self.approvals.get_action(req1_b.id).status, STATUS_EXECUTED)


class TestPersonalServiceBriefingsAndDelivery(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = TaskStore(db_path=str(Path(self._tmp.name) / "tasks.db"))
        self.approvals = ApprovalStore(
            db_path=str(Path(self._tmp.name) / "approvals.db")
        )
        self.toasts: list[tuple[str, str]] = []
        self.emails: list[tuple[str, str]] = []

    def tearDown(self) -> None:
        self.store.close()
        self.approvals.close()
        self._tmp.cleanup()

    def _make_service(self) -> PersonalService:
        return PersonalService(
            task_store=self.store,
            approval_store=self.approvals,
            toast_fn=lambda t, b: (
                self.toasts.append((t, b)) or {"enabled": True, "status": "dispatched"}
            ),
            email_fn=lambda s, b: (
                self.emails.append((s, b)) or {"enabled": True, "status": "sent"}
            ),
            email_fetcher=lambda: (
                [
                    {
                        "sender": "Calendar Bot",
                        "subject": "Synthetic weekly sync",
                        "time": "10:00 AM IST",
                    }
                ],
                "gmail",
            ),
            calendar_fetcher=lambda: (
                [{"title": "Design Review", "time": "2026-12-21 04:00 PM IST"}],
                None,
            ),
        )

    def test_briefing_slots_and_synthetic_combined_delivery(self) -> None:
        # 12:59 PM IST -> not due
        t_before = datetime(2026, 12, 21, 12, 59, tzinfo=IST)
        self.assertIsNone(latest_due_briefing_slot(t_before))
        self.assertEqual(next_briefing_ist(t_before), "2026-12-21 01:00 PM IST")

        # Add one active task (remind at 10 PM so the 9 PM briefing tick doesn't
        # fire its reminder) and one deleted task.
        self.store.add_task(
            "Submit synthetic report", remind_at="2026-12-21 22:00", now=t_before
        )
        done_t = self.store.add_task("Old completed item", now=t_before)
        self.store.complete_or_delete_task(done_t["id"], completed=True)

        svc = self._make_service()
        t_1pm = datetime(2026, 12, 21, 13, 1, tzinfo=IST)
        with patch(
            "igris.tasks.personal_service._load_smtp_config",
            return_value={
                "email": "self@example.test",
                "password": "app-pw",
                "host": "smtp.gmail.com",
                "port": 587,
                "source": "gmail_imap",
            },
        ):
            res1 = svc.tick(now=t_1pm)
            # Re-ticking in the same 1 PM slot must not duplicate
            res2 = svc.tick(now=datetime(2026, 12, 21, 13, 5, tzinfo=IST))

            self.assertIsNotNone(res1["briefing"])
            self.assertIsNone(res2["briefing"])
            self.assertEqual(len(self.toasts), 1)
            self.assertEqual(len(self.emails), 1)
            body = res1["briefing"]["body"]
            self.assertIn("Submit synthetic report", body)
            self.assertNotIn("Old completed item", body)
            self.assertIn("Design Review", body)
            self.assertIn("Synthetic weekly sync", body)

            # 9:00 PM IST fires second daily briefing
            t_9pm = datetime(2026, 12, 21, 21, 2, tzinfo=IST)
            res3 = svc.tick(now=t_9pm)
            self.assertIsNotNone(res3["briefing"])
            self.assertIn("9:00 PM IST", res3["briefing"]["title"])
            self.assertEqual(len(self.emails), 2)

    def test_reminder_fires_at_due_time_and_stays_active_until_done(self) -> None:
        base = datetime(2026, 12, 21, 14, 0, tzinfo=IST)
        task = self.store.add_task(
            "Call mentor", remind_at="2026-12-21 15:00", now=base
        )
        svc = self._make_service()

        with patch(
            "igris.tasks.personal_service._load_smtp_config",
            return_value={
                "email": "self@example.test",
                "password": "app-pw",
                "host": "smtp.gmail.com",
                "port": 587,
                "source": "gmail_imap",
            },
        ):
            # Before 3:00 PM IST: nothing fires
            early = svc.tick(now=datetime(2026, 12, 21, 14, 59, tzinfo=IST))
            self.assertEqual(early["reminders_fired"], 0)

            # At 3:00 PM IST: reminder fires across channels, task stays active
            due = svc.tick(now=datetime(2026, 12, 21, 15, 0, tzinfo=IST))
            self.assertEqual(due["reminders_fired"], 1)
            self.assertEqual(len(self.toasts), 1)
            self.assertEqual(len(self.emails), 1)
            self.assertEqual(len(self.store.list_active()), 1)

            # Subsequent poll doesn't duplicate reminder
            again = svc.tick(now=datetime(2026, 12, 21, 15, 1, tzinfo=IST))
            self.assertEqual(again["reminders_fired"], 0)

            # Marking done removes from active list
            self.store.complete_or_delete_task(task["id"], completed=True)
            self.assertEqual(len(self.store.list_active()), 0)

    def test_outbound_email_skips_when_unconfigured_and_blocks_sensitive_content(
        self,
    ) -> None:
        svc = self._make_service()
        # 1) Unconfigured email: never guesses
        with patch("igris.tasks.personal_service._load_smtp_config", return_value={}):
            n1 = svc.deliver(
                kind="reminder", title="Water plants", body="Scheduled now"
            )
            self.assertEqual(n1["channels"]["email"]["status"], "not_configured")
            self.assertEqual(len(self.emails), 0)

        # 2) Sensitive/consequential content: queued for per-action approval, not sent
        sensitive_flag, reasons = assess_outbound_sensitivity(
            "OTP code 482910 for wire transfer"
        )
        self.assertTrue(sensitive_flag)
        self.assertTrue(len(reasons) >= 1)

        with patch(
            "igris.tasks.personal_service._load_smtp_config",
            return_value={
                "email": "self@example.test",
                "password": "app-pw",
                "host": "smtp.gmail.com",
                "port": 587,
                "source": "gmail_imap",
            },
        ):
            n2 = svc.deliver(
                kind="reminder",
                title="Bank wire transfer",
                body="Confirm OTP verification code and bank account details",
            )
            self.assertEqual(n2["channels"]["email"]["status"], "approval_required")
            self.assertEqual(len(self.emails), 0)
            pending = self.approvals.list_pending()
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0].action_type, "outbound_email_approval")


class TestTaskToolAndRoutes(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp.name) / "tasks.db")
        self.approval_db_path = str(Path(self._tmp.name) / "approvals.db")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_task_manage_tool_lifecycle(self) -> None:
        tool = TaskManageTool(
            db_path=self.db_path, approval_db_path=self.approval_db_path
        )
        add_res = tool.execute(
            action="add", title="Buy groceries", remind_at="tomorrow 7 PM"
        )
        self.assertTrue(add_res.success)
        tid = add_res.metadata["task"]["id"]

        list_res = tool.execute(action="list")
        self.assertTrue(list_res.success)
        self.assertIn("Buy groceries", list_res.content)

        # Permanent delete without approval queues confirmation
        perm1 = tool.execute(action="permanent_delete", task_id=tid)
        self.assertFalse(perm1.success)
        self.assertTrue(perm1.metadata["pending_confirmation"])
        aid = perm1.metadata["approval_id"]

        # Approve and execute permanent delete
        approvals = ApprovalStore(db_path=self.approval_db_path)
        approvals.update_status(aid, STATUS_APPROVED)
        approvals.close()

        perm2 = tool.execute(action="permanent_delete", task_id=tid, approval_id=aid)
        self.assertTrue(perm2.success)
        self.assertTrue(perm2.metadata["purged"])

    def test_routes_end_to_end_with_approval_bell(self) -> None:
        from igris.server.app import create_app

        store = TaskStore(db_path=self.db_path)
        approvals = ApprovalStore(db_path=self.approval_db_path)
        svc = PersonalService(
            task_store=store,
            approval_store=approvals,
            toast_fn=lambda t, b: {"enabled": True, "status": "dispatched"},
            email_fn=lambda s, b: {"enabled": True, "status": "sent"},
        )

        class _DummyEngine:
            pass

        with patch.dict(os.environ, {"IGRIS_DISABLE_ANALYTICS": "1"}):
            app = create_app(_DummyEngine(), "qwen3.5:4b", personal_service=svc)

        client = TestClient(app)
        created = client.post(
            "/v1/tasks",
            json={"title": "Synthetic review", "remind_at": "2026-12-21 19:00"},
        )
        self.assertEqual(created.status_code, 200)
        tid = created.json()["task"]["id"]

        listed = client.get("/v1/tasks")
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.json()["count"], 1)

        done = client.post(f"/v1/tasks/{tid}/complete")
        self.assertEqual(done.status_code, 200)
        self.assertEqual(client.get("/v1/tasks").json()["count"], 0)
        self.assertEqual(
            len(client.get("/v1/tasks?include_deleted=true").json()["deleted_tasks"]), 1
        )

        # Permanent delete without approval returns 409 and queues approval
        perm_req = client.delete(f"/v1/tasks/{tid}/permanent")
        self.assertEqual(perm_req.status_code, 409)
        aid = perm_req.json()["detail"]["approval_id"]

        # Approving in ApprovalBell endpoint purges the row
        approved = client.post(f"/v1/approvals/{aid}/approve")
        self.assertEqual(approved.status_code, 200)
        self.assertTrue(approved.json()["purged"])
        self.assertEqual(
            len(client.get("/v1/tasks?include_deleted=true").json()["deleted_tasks"]), 0
        )

        email = approvals.queue_action(
            action_type="outbound_email_approval",
            description="Send a test email",
            payload={},
            permission_key="email.send",
            tier="high",
        )
        with patch(
            "igris.tasks.personal_service.execute_approved_outbound_email",
            return_value={"status": "sent"},
        ) as send:
            response = client.post(f"/v1/approvals/{email.id}/approve")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "sent")
        self.assertEqual(approvals.get_action(email.id).status, STATUS_EXECUTED)
        send.assert_called_once()

        svc.stop()
        store.close()
        approvals.close()


if __name__ == "__main__":
    unittest.main()
