"""Tests for build 1.27.33.6 notification center, schedule, and controls."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from igris.server.tasks_routes import create_tasks_router
from igris.tasks.personal_service import (
    PersonalService,
    briefing_tone_preview,
    get_channel_status,
    latest_due_briefing_slot,
    next_briefing_ist,
    validate_notification_source_url,
)
from igris.tasks.store import IST, TaskStore
from igris.tools.approval_store import ApprovalStore


class TestNotificationCenter127336(unittest.TestCase):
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
        self.app = FastAPI()
        self.app.state.personal_service = self.svc
        self.app.include_router(create_tasks_router())
        self.client = TestClient(
            self.app,
            base_url="http://127.0.0.1:8000",
            client=("127.0.0.1", 50000),
        )

    def test_ack_all_is_atomic_authenticated_and_preserves_rows(self) -> None:
        now = datetime(2026, 12, 31, 14, 0, tzinfo=IST)
        for idx in range(3):
            self.store.record_notification(
                kind="activity",
                title=f"Alert {idx}",
                body=f"Body {idx}",
                now=now,
            )

        # Missing X-Igris-Client or untrusted Origin must be rejected.
        self.assertEqual(
            self.client.post("/v1/tasks/notifications/ack-all").status_code, 403
        )
        self.assertEqual(
            self.client.post(
                "/v1/tasks/notifications/ack-all",
                headers={
                    "X-Igris-Client": "web",
                    "Origin": "https://evil.example.com",
                },
            ).status_code,
            403,
        )

        ok = self.client.post(
            "/v1/tasks/notifications/ack-all",
            headers={
                "X-Igris-Client": "desktop",
                "Origin": "http://tauri.localhost",
                "Sec-Fetch-Site": "cross-site",
            },
        )
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json(), {"status": "acknowledged", "count": 3})

        # Second call marks 0; all 3 DB rows remain preserved.
        rows = self.store.list_notifications(limit=10)
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(r["acknowledged"] for r in rows))
        again = self.client.post(
            "/v1/tasks/notifications/ack-all",
            headers={"X-Igris-Client": "web"},
        )
        self.assertEqual(again.json()["count"], 0)

    def test_cross_site_request_requires_exact_desktop_origin_and_client(self) -> None:
        path = "/v1/tasks/notifications/ack-all"
        for client, origin in (
            ("desktop", "http://tauri.localhost.evil.example"),
            ("desktop", "http://tauri.localhost:8080"),
            ("web", "http://tauri.localhost"),
            ("cli", "http://tauri.localhost"),
            ("desktop", "http://localhost:5173"),
        ):
            with self.subTest(client=client, origin=origin):
                response = self.client.post(
                    path,
                    headers={
                        "X-Igris-Client": client,
                        "Origin": origin,
                        "Sec-Fetch-Site": "cross-site",
                    },
                )
                self.assertEqual(response.status_code, 403)

    def test_briefing_schedule_defaults_persistence_and_tick_compatibility(
        self,
    ) -> None:
        self.store.set_state(
            "personal_preferences",
            json.dumps(
                {"tone": "formal", "quiet_start": "23:00", "quiet_end": "06:00"}
            ),
        )
        default = self.client.get("/v1/tasks/briefing-schedule")
        self.assertEqual(default.status_code, 200)
        self.assertEqual(default.json()["enabled"], True)
        self.assertEqual(default.json()["times"], ["13:00", "21:00"])

        # Reject invalid time or missing client header.
        self.assertEqual(
            self.client.put(
                "/v1/tasks/briefing-schedule",
                json={"enabled": True, "times": ["08:30"]},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.put(
                "/v1/tasks/briefing-schedule",
                json={"enabled": True, "times": ["25:99"]},
                headers={"X-Igris-Client": "desktop"},
            ).status_code,
            400,
        )

        saved = self.client.put(
            "/v1/tasks/briefing-schedule",
            json={"enabled": True, "times": ["19:45", "08:30", "08:30"]},
            headers={"X-Igris-Client": "desktop"},
        )
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json()["times"], ["08:30", "19:45"])

        # Voice/tone preferences stay intact in their own key.
        prefs = json.loads(self.store.get_state("personal_preferences") or "{}")
        self.assertEqual(prefs["tone"], "formal")

        morning = datetime(2026, 12, 31, 8, 35, tzinfo=IST)
        self.assertIsNotNone(
            latest_due_briefing_slot(morning, times=["08:30", "19:45"], enabled=True)
        )
        self.assertEqual(
            next_briefing_ist(
                datetime(2026, 12, 31, 9, 0, tzinfo=IST),
                times=["08:30", "19:45"],
                enabled=True,
            ),
            "2026-12-31 07:45 PM IST",
        )
        res = self.svc.tick(now=morning)
        self.assertIsNotNone(res["briefing"])

        # Paused schedule skips briefings without clearing saved times.
        paused = self.client.put(
            "/v1/tasks/briefing-schedule",
            json={"enabled": False, "times": ["08:30", "19:45"]},
            headers={"X-Igris-Client": "web"},
        )
        self.assertEqual(paused.status_code, 200)
        self.assertEqual(paused.json()["next_briefing_ist"], "Paused")
        self.assertEqual(paused.json()["times"], ["08:30", "19:45"])
        self.assertIsNone(
            self.svc.tick(now=datetime(2026, 12, 31, 19, 50, tzinfo=IST))["briefing"]
        )

    def test_desktop_alerts_toggle_controls_toast_dispatch_and_channel_status(
        self,
    ) -> None:
        self.assertTrue(self.store.desktop_alerts_enabled())
        off = self.client.put(
            "/v1/tasks/channels/desktop-alerts",
            json={"enabled": False},
            headers={"X-Igris-Client": "desktop"},
        )
        self.assertEqual(off.status_code, 200)
        self.assertFalse(off.json()["enabled"])
        self.assertFalse(get_channel_status(self.store)["windows_toast"]["enabled"])
        self.assertFalse(
            get_channel_status(self.store)["windows_toast"]["user_enabled"]
        )

        notif = self.store.record_notification(
            kind="reminder", title="Quiet test", body="No toast"
        )
        result = self.svc._show_notification(notif)
        self.assertEqual(result, {"enabled": False, "status": "disabled_by_user"})
        self.assertEqual(self.toasts, [])

        on = self.client.put(
            "/v1/tasks/channels/desktop-alerts",
            json={"enabled": True},
            headers={"X-Igris-Client": "web"},
        )
        self.assertEqual(on.status_code, 200)
        self.assertTrue(on.json()["enabled"])
        self.svc._show_notification(notif)
        self.assertEqual(len(self.toasts), 1)

    def test_source_url_validation_and_tone_preview(self) -> None:
        self.assertEqual(
            validate_notification_source_url(
                "https://www.youtube.com/watch?v=abc123DEF45"
            ),
            "https://www.youtube.com/watch?v=abc123DEF45",
        )
        self.assertEqual(
            validate_notification_source_url("https://t.me/channel_name/42"),
            "https://t.me/channel_name/42",
        )
        for bad in (
            "http://youtu.be/abc123DEF45",
            "https://youtu.be:8443/abc123DEF45",
            "https://www.youtube.com:443/watch?v=abc123DEF45",
            "https://www.youtube.com/redirect?q=https://attacker.example.com",
            "https://www.youtube.com/watch?v=abc123DEF45&continue=https://evil.test",
            "https://www.youtube.com/signin",
            "https://t.me/share/url?url=https://attacker.example.com",
            "https://t.me/login",
            "https://www.instagram.com/some_user",
            "https://mail.google.com/mail/u/0/#inbox",
            "https://attacker.example.com/123",
            "javascript:alert(1)",
        ):
            self.assertIsNone(validate_notification_source_url(bad), bad)

        for tone in ("brief", "conversational", "formal"):
            resp = self.client.get(f"/v1/tasks/preferences/tone-preview?tone={tone}")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.json()["sample"], briefing_tone_preview(tone))
