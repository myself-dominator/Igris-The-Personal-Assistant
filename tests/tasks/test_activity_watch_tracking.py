"""Synthetic tests for activity watch grouping, checkboxes, pause/resume, and
existing-data preservation.
"""

from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from igris.server.tasks_routes import create_tasks_router
from igris.tasks import activity_watches, notification_bridge
from igris.tasks.activity_watches import (
    Activity,
    ActivityWatchService,
    import_youtube_subscriptions,
    normalize_watch,
    parse_watch_request,
)
from igris.tasks.store import TaskStore
from igris.tools.task_manage import TaskManageTool

CHANNEL_1 = "UC" + "c" * 22
CHANNEL_2 = "UC" + "d" * 22


class TestActivityWatchTracking(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.db_path = self.dir / "tasks.db"
        self.cfg_patch = patch.object(
            notification_bridge, "get_config_dir", return_value=self.dir
        )
        self.cfg_patch.start()
        self.addCleanup(self.cfg_patch.stop)

    def test_telegram_delivers_while_a_youtube_feed_is_blocked(self) -> None:
        store = TaskStore(self.db_path)
        self.addCleanup(store.close)
        created = datetime.now(timezone.utc) - timedelta(minutes=1)
        store.add_activity_watch("youtube", CHANNEL_1, now=created)
        store.add_activity_watch("telegram_channel", "@fixture", now=created)
        youtube_started = threading.Event()
        release_youtube = threading.Event()
        delivered = threading.Event()
        notifications = []

        async def youtube(target, resolved):
            youtube_started.set()
            release_youtube.wait(3)
            return []

        async def telegram(kind, target):
            if not youtube_started.wait(2):
                return []
            return [
                Activity(
                    "fixture:1", datetime.now(timezone.utc), "Telegram post", "Fixture"
                )
            ]

        def publish(notification):
            notifications.append(notification)
            delivered.set()

        service = ActivityWatchService(store, publish)
        with (
            patch.object(activity_watches, "_youtube_activity", side_effect=youtube),
            patch.object(activity_watches, "_telegram_activity", side_effect=telegram),
        ):
            service.start()
            try:
                self.assertTrue(delivered.wait(2))
                self.assertEqual(notifications[0]["title"], "Telegram post")
                self.assertFalse(release_youtube.is_set())
            finally:
                release_youtube.set()
                self.assertTrue(service.stop(3))

    def test_takeout_title_fills_a_saved_label_without_unpausing_the_watch(
        self,
    ) -> None:
        store = TaskStore(self.db_path)
        self.addCleanup(store.close)
        saved = store.add_activity_watch("youtube", CHANNEL_1)
        store.set_activity_watch_paused(saved["id"], True)
        csv_text = (
            "Channel ID,Channel URL,Channel Title\n"
            f'{CHANNEL_1},https://www.youtube.com/channel/{CHANNEL_1},"Cedar, Media"\n'
            f"{CHANNEL_2},https://www.youtube.com/channel/{CHANNEL_2},Fixture "
            "Learning\n"
        )
        summary = import_youtube_subscriptions(store, csv_text)
        self.assertEqual((summary["imported"], summary["skipped"]), (1, 1))
        self.assertEqual(summary["watches"][0]["label"], "Fixture Learning")
        original = store.get_activity_watch(saved["id"])
        self.assertEqual(original["label"], "Cedar, Media")
        self.assertTrue(original["paused"])

    def _seed_legacy_schema_db(self) -> dict[str, str]:
        """Create a pre-pause tasks.db matching the existing live schema."""
        conn = sqlite3.connect(self.db_path)
        try:
            conn.executescript(
                """
                CREATE TABLE personal_activity_watches (
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, target TEXT NOT NULL,
                    created_at TEXT NOT NULL, last_checked_at TEXT, last_error TEXT,
                    baseline_at TEXT, resolved_channel_id TEXT,
                    error_count INTEGER NOT NULL DEFAULT 0, backoff_until TEXT,
                    UNIQUE (kind, target)
                );
                CREATE TABLE personal_activity_seen (
                    watch_id TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    seen_at TEXT NOT NULL,
                    PRIMARY KEY (watch_id, event_id)
                );
                CREATE TABLE muted_update_topics (topic TEXT PRIMARY KEY);
                """
            )
            now_iso = "2026-12-28T10:00:00+00:00"
            backoff_iso = "2026-12-29T18:00:00+00:00"
            conn.execute(
                """INSERT INTO personal_activity_watches
                   (id, kind, target, created_at, last_checked_at, last_error,
                       baseline_at, resolved_channel_id, error_count, backoff_until)
                   VALUES (
                       ?, 'youtube', '@importedchan', ?, ?, 'HTTP 429', ?, ?, 2, ?
                   )""",
                ("ytlegacy0001", now_iso, now_iso, now_iso, CHANNEL_1, backoff_iso),
            )
            for idx in range(1, 4):
                conn.execute(
                    """INSERT INTO personal_activity_watches
                       (id, kind, target, created_at) VALUES (?, 'telegram_channel', ?,
                           ?)""",
                    (f"tglegacy000{idx}", f"@channel{idx}", now_iso),
                )
            conn.execute(
                (
                    "INSERT INTO personal_activity_seen (watch_id, event_id, seen_at) "
                    "VALUES (?, ?, ?)"
                ),
                (f"youtube:{CHANNEL_1}", "vid_seen_01", now_iso),
            )
            conn.execute(
                (
                    "INSERT INTO personal_activity_seen (watch_id, event_id, seen_at) "
                    "VALUES (?, ?, ?)"
                ),
                ("tglegacy0001", "telegram_channel:1:10", now_iso),
            )
            conn.execute(
                "INSERT INTO muted_update_topics (topic) VALUES ('newsletter')"
            )
            conn.commit()
        finally:
            conn.close()
        return {"yt_id": "ytlegacy0001", "tg_id": "tglegacy0001"}

    def test_migration_preserves_existing_subscriptions_baselines_seen_and_muted_topics(
        self,
    ) -> None:
        ids = self._seed_legacy_schema_db()
        store = TaskStore(self.db_path)
        try:
            watches = store.list_activity_watches()
            self.assertEqual(len(watches), 4)
            yt = store.get_activity_watch(ids["yt_id"])
            assert yt is not None
            self.assertFalse(yt["paused"])
            self.assertEqual(yt["resolved_channel_id"], CHANNEL_1)
            self.assertEqual(yt["baseline_at"], "2026-12-28T10:00:00+00:00")
            self.assertEqual(yt["error_count"], 2)
            self.assertEqual(yt["backoff_until"], "2026-12-29T18:00:00+00:00")
            self.assertEqual(store.muted_update_topics(), ["newsletter"])

            # Pause, reopen DB, confirm paused state and seen/baseline survive restart.
            paused = store.set_activity_watch_paused(ids["yt_id"], True)
            assert paused is not None and paused["paused"] is True
        finally:
            store.close()

        reopened = TaskStore(self.db_path)
        try:
            yt2 = reopened.get_activity_watch(ids["yt_id"])
            assert yt2 is not None
            self.assertTrue(yt2["paused"])
            self.assertEqual(yt2["resolved_channel_id"], CHANNEL_1)
            self.assertEqual(yt2["baseline_at"], "2026-12-28T10:00:00+00:00")
            self.assertEqual(yt2["error_count"], 2)
            self.assertEqual(yt2["backoff_until"], "2026-12-29T18:00:00+00:00")
            # Re-importing CSV containing resolved UC ID must skip and preserve
            # paused=True.
            csv_text = (
                "Channel Id,Channel Url,Channel Title\n"
                f"{CHANNEL_1},https://www.youtube.com/channel/{CHANNEL_1},Imported\n"
                f"{CHANNEL_2},https://www.youtube.com/channel/{CHANNEL_2},Second\n"
            )
            res = import_youtube_subscriptions(reopened, csv_text)
            self.assertEqual(res["imported"], 1)
            self.assertEqual(res["skipped"], 1)
            self.assertEqual(res["invalid"], 0)
            self.assertTrue(reopened.get_activity_watch(ids["yt_id"])["paused"])  # type: ignore[index]
            # Re-adding by UC ID reuses paused handle watch without unpausing.
            reused = reopened.add_activity_watch("youtube", CHANNEL_1)
            self.assertEqual(reused["id"], ids["yt_id"])
            self.assertTrue(reused["paused"])
        finally:
            reopened.close()

        # Verify seen rows survived untouched.
        raw = sqlite3.connect(self.db_path)
        try:
            seen_rows = set(
                raw.execute(
                    "SELECT watch_id, event_id FROM personal_activity_seen"
                ).fetchall()
            )
        finally:
            raw.close()
        self.assertIn((f"youtube:{CHANNEL_1}", "vid_seen_01"), seen_rows)
        self.assertIn(("tglegacy0001", "telegram_channel:1:10"), seen_rows)

    def test_youtube_pause_and_resume_skip_polling_preserve_dedup_and_guard_inflight(
        self,
    ) -> None:
        created = datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)
        store = TaskStore(self.db_path)
        self.addCleanup(store.close)
        watch = store.add_activity_watch("youtube", "@alpha", now=created)
        delivered: list[dict] = []
        calls = {"count": 0}
        videos = [
            Activity(
                "vid_old_001",
                created - timedelta(minutes=10),
                "New YouTube video",
                "Old\nhttps://www.youtube.com/watch?v=vid_old_001",
            ),
            Activity(
                "vid_new_001",
                created + timedelta(minutes=1),
                "New YouTube video",
                "First\nhttps://www.youtube.com/watch?v=vid_new_001",
            ),
        ]

        async def fake_yt(target: str, resolved: dict[str, str]):
            calls["count"] += 1
            resolved[target] = CHANNEL_1
            return list(videos)

        svc = ActivityWatchService(store, delivered.append)
        with patch.object(activity_watches, "_youtube_activity", side_effect=fake_yt):
            svc.run_once(now=created + timedelta(minutes=2))
            self.assertEqual(calls["count"], 1)
            self.assertEqual(len(delivered), 1)
            baseline_before = store.get_activity_watch(watch["id"])["baseline_at"]  # type: ignore[index]

            # Pause: next poll must NOT call YouTube and must NOT notify new uploads.
            store.set_activity_watch_paused(watch["id"], True)
            videos.append(
                Activity(
                    "vid_new_002",
                    created + timedelta(minutes=3),
                    "New YouTube video",
                    "WhilePaused\nhttps://www.youtube.com/watch?v=vid_new_002",
                )
            )
            svc.run_once(now=created + timedelta(minutes=4))
            self.assertEqual(calls["count"], 1)
            self.assertEqual(len(delivered), 1)

            # Direct record_activity_notification while paused must also fail closed.
            blocked = store.record_activity_notification(
                watch["id"],
                "vid_direct_1",
                created + timedelta(minutes=5),
                "New YouTube video",
                "Blocked",
                dedup_scope=f"youtube:{CHANNEL_1}",
            )
            self.assertIsNone(blocked)

            # Resume: baseline preserved, vid_new_001 NOT re-alerted, vid_new_002
            # alerted once.
            store.set_activity_watch_paused(watch["id"], False)
            svc.run_once(now=created + timedelta(minutes=6))
            self.assertEqual(calls["count"], 2)
            self.assertEqual(len(delivered), 2)
            self.assertIn("vid_new_002", delivered[1]["body"])
            self.assertEqual(
                store.get_activity_watch(watch["id"])["baseline_at"], baseline_before
            )  # type: ignore[index]

        # Mid-poll pause race: pause occurs while fetch is in flight -> no alert or
        # state overwrite.
        store.set_activity_watch_paused(watch["id"], True)
        race_watch = store.add_activity_watch("youtube", "@racechan", now=created)

        async def pausing_fetch(target: str, resolved: dict[str, str]):
            resolved[target] = CHANNEL_2
            store.set_activity_watch_paused(race_watch["id"], True)
            return [
                Activity(
                    "vid_race_01",
                    created + timedelta(minutes=10),
                    "New YouTube video",
                    "Race",
                )
            ]

        with patch.object(
            activity_watches, "_youtube_activity", side_effect=pausing_fetch
        ):
            svc.run_once(now=created + timedelta(minutes=11))
        self.assertEqual(len(delivered), 2)
        after_race = store.get_activity_watch(race_watch["id"])
        assert after_race is not None
        self.assertTrue(after_race["paused"])
        self.assertIsNone(after_race["baseline_at"])
        self.assertIsNone(after_race["last_checked_at"])

    def test_telegram_whatsapp_instagram_pause_resume_and_body_suppression(
        self,
    ) -> None:
        now = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
        store = TaskStore(self.db_path)
        self.addCleanup(store.close)
        tg = store.add_activity_watch(
            "telegram_channel", "@newschan", now=now - timedelta(minutes=5)
        )
        wa = store.add_activity_watch(
            "whatsapp_sender",
            normalize_watch("whatsapp_sender", "Alice Example"),
            now=now - timedelta(minutes=5),
        )
        ig = store.add_activity_watch(
            "instagram_sender",
            normalize_watch("instagram_sender", "Bob Example"),
            now=now - timedelta(minutes=5),
        )

        # Case-insensitive sender reuse preserves paused state.
        store.set_activity_watch_paused(wa["id"], True)
        reused_wa = store.add_activity_watch(
            "whatsapp_sender", "  alice   example  ", now=now
        )
        self.assertEqual(reused_wa["id"], wa["id"])
        self.assertTrue(reused_wa["paused"])

        # Enable notify_all_senders and verify paused watch still returns 'paused'
        # without duplicating.
        cfg_path = self.dir / notification_bridge.BRIDGE_CONFIG_NAME
        cfg_path.write_text(
            json.dumps({"token": "t" * 40, "notify_all_senders": True}),
            encoding="utf-8",
        )
        published: list[dict] = []
        paused_res = notification_bridge.ingest_sender_event(
            store,
            {
                "app_id": "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App",
                "title": "Alice Example",
                "body": "SECRET_WA_TEXT",
                "event_id": "wa-evt-1",
                "timestamp": now.isoformat(),
            },
            publish_fn=published.append,
            now=now,
        )
        self.assertEqual(paused_res["status"], "paused")
        self.assertFalse(paused_res["alerted"])
        self.assertEqual(len(published), 0)

        # Resume WhatsApp -> alerts once with sender-only payload (no body stored).
        store.set_activity_watch_paused(wa["id"], False)
        active_res = notification_bridge.ingest_sender_event(
            store,
            {
                "app_id": "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App",
                "title": "Alice Example",
                "body": "SECRET_WA_TEXT",
                "event_id": "wa-evt-1",
                "timestamp": now.isoformat(),
            },
            publish_fn=published.append,
            now=now,
        )
        self.assertTrue(active_res["alerted"])
        self.assertNotIn(
            "SECRET_WA_TEXT", json.dumps(store.list_notifications(kind="activity"))
        )

        # Instagram pause/resume.
        store.set_activity_watch_paused(ig["id"], True)
        ig_paused = notification_bridge.ingest_sender_event(
            store,
            {
                "app_id": "Facebook.InstagramBeta_8xx8rvfyw5nnt!App",
                "title": "Bob Example",
                "event_id": "ig-evt-1",
                "timestamp": now.isoformat(),
            },
            publish_fn=published.append,
            now=now,
        )
        self.assertEqual(ig_paused["status"], "paused")
        self.assertFalse(ig_paused["alerted"])

        # Telegram polling skips paused watch, then delivers after resume.
        tg_calls = {"count": 0}

        async def fake_tg(kind: str, target: str):
            tg_calls["count"] += 1
            return [("telegram_channel:99:1", now, "https://t.me/newschan/1")]

        svc = ActivityWatchService(store, published.append)
        store.set_activity_watch_paused(tg["id"], True)
        with patch.object(
            activity_watches, "fetch_telegram_activity", side_effect=fake_tg
        ):
            svc.run_once(now=now)
            self.assertEqual(tg_calls["count"], 0)
            store.set_activity_watch_paused(tg["id"], False)
            svc.run_once(now=now)
            self.assertEqual(tg_calls["count"], 1)
            svc.run_once(now=now)
            self.assertEqual(tg_calls["count"], 2)
        # Only 1 WA + 1 TG alert total (TG deduplicated across second poll).
        self.assertEqual(len(published), 2)

    def test_chat_watch_commands_routes_and_google_capability_boundaries(self) -> None:
        # Parser sanity: supported sources + pause/resume + strict rejections.
        self.assertEqual(
            parse_watch_request("Notify me when @newschan posts on Telegram"),
            {
                "action": "watch_add",
                "watch_kind": "telegram_channel",
                "target": "@newschan",
            },
        )
        self.assertEqual(
            parse_watch_request("Notify me when @alice sends me messages on Telegram"),
            {
                "action": "watch_add",
                "watch_kind": "telegram_sender",
                "target": "@alice",
            },
        )
        self.assertEqual(
            parse_watch_request(
                "On Telegram if @example posts an update then update me"
            ),
            {
                "action": "watch_add",
                "watch_kind": "telegram_channel",
                "target": "@example",
            },
        )
        self.assertEqual(
            parse_watch_request("Notify me when Alice Example messages me on WhatsApp"),
            {
                "action": "watch_add",
                "watch_kind": "whatsapp_sender",
                "target": "Alice Example",
            },
        )
        self.assertEqual(
            parse_watch_request("Notify me when Bob Example DMs me on Instagram"),
            {
                "action": "watch_add",
                "watch_kind": "instagram_sender",
                "target": "Bob Example",
            },
        )
        self.assertEqual(
            parse_watch_request("Watch @ambiguous on Telegram"),
            {"action": "watch_clarify", "watch_kind": "telegram"},
        )
        self.assertEqual(
            parse_watch_request("Notify me when someone messages me on WhatsApp"),
            {"action": "watch_clarify", "watch_kind": "whatsapp_sender"},
        )
        for ignored in (
            "Open YouTube and watch this video",
            "Open WhatsApp and message Alice",
            "Send a Telegram message to @alice",
            "Don't notify me when Alice messages me on WhatsApp",
            "How do I watch @example on Telegram?",
            "Notify me when Alice messages me on WhatsApp?",
            "Remind me to message Alice on WhatsApp at 6 PM",
        ):
            self.assertIsNone(parse_watch_request(ignored), f"Should ignore: {ignored}")

        # End-to-end FastAPI test against isolated TaskStore.
        store = TaskStore(self.db_path)
        self.addCleanup(store.close)
        store.set_update_topic_muted("custom-topic", True)
        broadcasts: list[tuple[str, dict]] = []

        app = FastAPI()
        app.state.task_store = store
        app.include_router(create_tasks_router())
        client = TestClient(app)

        fake_tg_status = {
            "telethon_installed": False,
            "session_present": False,
            "credentials_configured": False,
            "credentials_source": "none",
            "permissions_ok": True,
            "available": False,
            "status": "telethon_not_installed",
        }
        with (
            patch(
                "igris.server.tasks_routes.broadcast_task_event",
                side_effect=lambda e, p: broadcasts.append((e, p)),
            ),
            patch(
                "igris.server.tasks_routes.get_telegram_account_status",
                return_value=fake_tg_status,
            ),
        ):
            # Chat commands create rows visible via GET /v1/tasks/watches.
            r_yt = client.post(
                "/v1/tasks/watches/command",
                json={"text": f"Notify me when {CHANNEL_1} uploads on YouTube"},
            )
            self.assertEqual(r_yt.status_code, 200)
            yt_watch = r_yt.json()["watch"]
            r_tg = client.post(
                "/v1/tasks/watches/command",
                json={"text": "Notify me when @newschan posts on Telegram"},
            )
            tg_watch = r_tg.json()["watch"]
            r_wa = client.post(
                "/v1/tasks/watches/command",
                json={"text": "Notify me when Alice Example messages me on WhatsApp"},
            )
            wa_watch = r_wa.json()["watch"]
            r_ig = client.post(
                "/v1/tasks/watches/command",
                json={"text": "Notify me when Bob Example messages me on Instagram"},
            )
            ig_watch = r_ig.json()["watch"]

            listing = client.get("/v1/tasks/watches").json()
            ids = {w["id"] for w in listing["watches"]}
            self.assertEqual(
                ids, {yt_watch["id"], tg_watch["id"], wa_watch["id"], ig_watch["id"]}
            )
            self.assertEqual(len(broadcasts), 4)

            # Honest source metadata: Gmail & Calendar briefing-only, Drive neither.
            sources = listing["sources"]
            self.assertFalse(sources["gmail"]["live_tracking_supported"])
            self.assertTrue(sources["gmail"]["briefing_supported"])
            self.assertTrue(sources["gmail"]["briefing_enabled"])
            self.assertFalse(sources["gcalendar"]["live_tracking_supported"])
            self.assertTrue(sources["gcalendar"]["briefing_supported"])
            self.assertFalse(sources["gdrive"]["live_tracking_supported"])
            self.assertFalse(sources["gdrive"]["briefing_supported"])
            self.assertEqual(sources["telegram"]["status"], "telethon_not_installed")
            self.assertTrue(sources["whatsapp"]["sender_only"])
            self.assertTrue(sources["instagram"]["sender_only"])

            # Pause via chat command updates exact same visible row; re-adding does NOT
            # unpause.
            pause_cmd = client.post(
                "/v1/tasks/watches/command",
                json={"text": "Pause watching Alice Example on WhatsApp"},
            ).json()
            self.assertTrue(pause_cmd["updated"])
            self.assertTrue(pause_cmd["watch"]["paused"])
            readd = client.post(
                "/v1/tasks/watches/command",
                json={"text": "Notify me when Alice Example messages me on WhatsApp"},
            ).json()
            self.assertFalse(readd["created"])
            self.assertTrue(readd["watch"]["paused"])
            self.assertIn("currently paused", readd["reply"])

            # Resume via PATCH checkbox route.
            patched = client.patch(
                f"/v1/tasks/watches/{wa_watch['id']}", json={"paused": False}
            )
            self.assertEqual(patched.status_code, 200)
            self.assertFalse(patched.json()["watch"]["paused"])
            self.assertEqual(
                client.patch(
                    "/v1/tasks/watches/missingid", json={"paused": True}
                ).status_code,
                404,
            )

            # Bulk pause YouTube only leaves Telegram/WA/IG active.
            self.assertEqual(
                client.post(
                    "/v1/tasks/watches/bulk-state",
                    json={"paused": True, "kinds": ["bogus"]},
                ).status_code,
                400,
            )
            bulk = client.post(
                "/v1/tasks/watches/bulk-state",
                json={"paused": True, "kinds": ["youtube"]},
            )
            self.assertEqual(bulk.json()["updated"], 1)
            by_id = {
                w["id"]: w for w in client.get("/v1/tasks/watches").json()["watches"]
            }
            self.assertTrue(by_id[yt_watch["id"]]["paused"])
            self.assertFalse(by_id[tg_watch["id"]]["paused"])
            self.assertFalse(by_id[wa_watch["id"]]["paused"])
            self.assertFalse(by_id[ig_watch["id"]]["paused"])

            # Briefing-only toggles preserve unrelated muted topics and reject Drive.
            self.assertEqual(
                client.put(
                    "/v1/tasks/watches/briefing-sources",
                    json={"source": "gdrive", "enabled": True},
                ).status_code,
                422,
            )
            toggled = client.put(
                "/v1/tasks/watches/briefing-sources",
                json={"source": "email", "enabled": False},
            )
            self.assertEqual(toggled.status_code, 200)
            self.assertFalse(toggled.json()["sources"]["gmail"]["briefing_enabled"])
            self.assertEqual(
                set(store.muted_update_topics()), {"custom-topic", "email"}
            )

            # Delete watch cleanly.
            self.assertEqual(
                client.delete(f"/v1/tasks/watches/{ig_watch['id']}").status_code, 200
            )
            self.assertNotIn(
                ig_watch["id"],
                {w["id"] for w in client.get("/v1/tasks/watches").json()["watches"]},
            )

    def test_task_manage_supports_all_kinds_and_pause_resume(self) -> None:
        tool = TaskManageTool(db_path=str(self.db_path))
        added = tool.execute(
            action="watch_add", watch_kind="whatsapp_sender", target="Alice Example"
        )
        self.assertTrue(added.success)
        wid = added.metadata["watch"]["id"]
        paused = tool.execute(action="watch_pause", watch_id=wid)
        self.assertTrue(paused.success)
        self.assertTrue(paused.metadata["watch"]["paused"])
        listed = tool.execute(action="watch_list")
        self.assertIn("[paused]", listed.content)
        resumed = tool.execute(
            action="watch_resume", watch_kind="whatsapp_sender", target="alice example"
        )
        self.assertTrue(resumed.success)
        self.assertFalse(resumed.metadata["watch"]["paused"])
        with self.assertRaises(ValueError):
            normalize_watch("whatsapp_sender", "3 new messages")


if __name__ == "__main__":
    unittest.main()
