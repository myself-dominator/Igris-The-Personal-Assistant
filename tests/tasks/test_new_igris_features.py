"""Comprehensive unittest suite for YouTube watcher, FileEditTool, notification
bridge, and app updates.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import httpx

from igris.tasks import activity_watches, notification_bridge
from igris.tasks.activity_watches import (
    YOUTUBE_SUBSCRIPTIONS_COVERAGE,
    Activity,
    ActivityWatchService,
    parse_watch_request,
    parse_youtube_activity,
    parse_youtube_subscription_import,
)
from igris.tasks.app_updates import (
    DEFAULT_BATCH_PATH,
    AppUpdateRunner,
    classify_winget_result,
    get_app_update_status,
    is_app_update_request,
    start_default_app_updates_async,
)
from igris.tasks.personal_service import PersonalService, send_windows_toast
from igris.tasks.store import IST, TaskStore
from igris.tools.approval_store import (
    STATUS_APPROVED,
    STATUS_DENIED,
    STATUS_EXECUTED,
    ApprovalStore,
)
from igris.tools.file_edit import FileEditTool
from igris.tools.task_manage import TaskManageTool

CHANNEL = "UC" + "a" * 22
CHANNEL_2 = "UC" + "b" * 22


class TestYouTubeWatcherEnhancements(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = Path(self._tmp.name) / "tasks.db"
        self.approval_path = Path(self._tmp.name) / "approvals.db"

    def test_first_run_quiet_single_alert_distinct_ids_and_restart_dedup(self) -> None:
        created = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
        initial = [
            Activity(
                "vid_old_001",
                created - timedelta(minutes=5),
                "New YouTube video",
                "Older\nhttps://www.youtube.com/watch?v=vid_old_001",
            ),
            Activity(
                "vid_init_01",
                created + timedelta(seconds=5),
                "New YouTube video",
                "PostCreate\nhttps://www.youtube.com/watch?v=vid_init_01",
            ),
        ]
        same_ts = created + timedelta(minutes=2)
        later = [
            *initial,
            Activity(
                "vid_new_001",
                same_ts,
                "New YouTube video",
                "First\nhttps://www.youtube.com/watch?v=vid_new_001",
            ),
            Activity(
                "vid_new_002",
                same_ts,
                "New YouTube video",
                "Second\nhttps://www.youtube.com/watch?v=vid_new_002",
            ),
        ]
        feed_state = {"items": list(initial)}

        async def fake_fetch(target: str, resolved: dict[str, str]):
            resolved[target] = CHANNEL
            return list(feed_state["items"])

        toasts = []
        store = TaskStore(self.db_path)
        approvals = ApprovalStore(self.approval_path)
        # Set quiet hours covering current IST clock so voice is flagged suppressed.
        now_ist = datetime.now(IST)
        q_start = (now_ist - timedelta(minutes=30)).strftime("%H:%M")
        q_end = (now_ist + timedelta(minutes=30)).strftime("%H:%M")
        store.set_state(
            "personal_preferences",
            json.dumps({"quiet_start": q_start, "quiet_end": q_end}),
        )
        store.add_activity_watch("youtube", "@samplechannel", now=created)
        try:
            svc = PersonalService(
                task_store=store,
                approval_store=approvals,
                toast_fn=lambda t, b: (
                    toasts.append((t, b)) or {"enabled": True, "status": "dispatched"}
                ),
            )
            with patch.object(
                activity_watches, "_youtube_activity", side_effect=fake_fetch
            ):
                # Poll 1 seeds older upload quietly and still alerts on post-creation
                # upload once.
                svc._activity_watches.run_once(now=created + timedelta(seconds=10))
                self.assertEqual(len(toasts), 1)
                self.assertIn("vid_init_01", toasts[0][1])
                self.assertEqual(
                    store.list_activity_watches()[0]["resolved_channel_id"], CHANNEL
                )

                feed_state["items"] = list(later)
                svc._activity_watches.run_once(now=created + timedelta(minutes=3))
                self.assertEqual(len(toasts), 3)
                notifs = store.list_notifications(kind="activity")
                self.assertEqual(len(notifs), 3)
                self.assertTrue(
                    all(n["channels"]["quiet_hours"] is True for n in notifs)
                )
                self.assertTrue(
                    all(
                        n["channels"]["voice"]["status"] == "suppressed_quiet_hours"
                        for n in notifs
                    )
                )
                self.assertTrue(
                    all(
                        n["channels"]["windows_toast"]["status"] == "dispatched"
                        for n in notifs
                    )
                )

                # Adding the same channel by UC ID reuses the existing handle watch.
                reused = store.add_activity_watch(
                    "youtube", CHANNEL, now=created + timedelta(minutes=4)
                )
                self.assertEqual(reused["target"], "@samplechannel")
        finally:
            approvals.close()
            store.close()

        # Reopen after simulated restart: duplicates stay suppressed and resolved ID
        # persists.
        reopened = TaskStore(self.db_path)
        approvals2 = ApprovalStore(self.approval_path)
        try:
            svc2 = PersonalService(
                task_store=reopened,
                approval_store=approvals2,
                toast_fn=lambda t, b: (
                    toasts.append((t, b)) or {"enabled": True, "status": "dispatched"}
                ),
            )
            with patch.object(
                activity_watches, "_youtube_activity", side_effect=fake_fetch
            ):
                svc2._activity_watches.run_once(now=created + timedelta(minutes=5))
            self.assertEqual(len(toasts), 3)
            self.assertEqual(
                reopened.list_activity_watches()[0]["resolved_channel_id"], CHANNEL
            )
        finally:
            approvals2.close()
            reopened.close()

    def test_youtube_backoff_retry_after_persists_and_clears_on_success(self) -> None:
        now = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
        store = TaskStore(self.db_path)
        self.addCleanup(store.close)
        store.add_activity_watch("youtube", CHANNEL, now=now)
        delivered = []
        calls = {"count": 0}

        async def rate_limited(*_args):
            calls["count"] += 1
            req = httpx.Request("GET", "https://www.youtube.com/xml/feeds/videos.xml")
            resp = httpx.Response(429, headers={"Retry-After": "300"}, request=req)
            raise httpx.HTTPStatusError("rate limited", request=req, response=resp)

        service = ActivityWatchService(store, delivered.append)
        with patch.object(
            activity_watches, "_youtube_activity", side_effect=rate_limited
        ):
            service.run_once(now=now)
            self.assertEqual(calls["count"], 1)
            row = store.list_activity_watches()[0]
            self.assertEqual(row["error_count"], 1)
            self.assertIn("429", row["last_error"])
            self.assertIsNotNone(row["backoff_until"])

            # Still inside Retry-After window -> must NOT re-poll.
            service.run_once(now=now + timedelta(seconds=120))
            self.assertEqual(calls["count"], 1)

        async def recovered(*_args):
            calls["count"] += 1
            return []

        with patch.object(activity_watches, "_youtube_activity", side_effect=recovered):
            service.run_once(now=now + timedelta(seconds=301))
            self.assertEqual(calls["count"], 2)
            row = store.list_activity_watches()[0]
            self.assertEqual(row["error_count"], 0)
            self.assertIsNone(row["backoff_until"])
            self.assertIsNone(row["last_error"])

    def test_parse_youtube_feed_dedupes_video_id_and_rejects_doctype(self) -> None:
        xml = f"""
        <feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015">
          <entry><yt:channelId>{CHANNEL}</yt:channelId><yt:videoId>vid_abc_123</yt:videoId>
            <published>2026-12-28T10:00:00Z</published><title>One</title></entry>
          <entry><yt:channelId>{CHANNEL}</yt:channelId><yt:videoId>vid_abc_123</yt:videoId>
            <published>2026-12-28T10:00:00Z</published><title>One dup</title></entry>
          <entry><yt:channelId>{CHANNEL}</yt:channelId><yt:videoId>vid_abc_456</yt:videoId>
            <published>2026-12-28T10:00:00Z</published><title>Two</title></entry>
        </feed>""".encode()
        items = parse_youtube_activity(xml, CHANNEL)
        self.assertEqual([a.event_id for a in items], ["vid_abc_123", "vid_abc_456"])
        with self.assertRaises(ValueError):
            parse_youtube_activity(b"<!DOCTYPE foo><feed/>", CHANNEL)

    def test_subscription_import_csv_opml_plain_and_xxe_rejected(self) -> None:
        csv_text = f"Channel Id,Channel Url,Channel Title\n{CHANNEL},https://www.youtube.com/channel/{CHANNEL},One\n{CHANNEL},https://www.youtube.com/channel/{CHANNEL},Dup\nbad-id,,Bad\n"
        targets, invalid = parse_youtube_subscription_import(csv_text)
        self.assertEqual(targets, [CHANNEL])
        self.assertEqual(invalid, 1)

        opml = (
            f'<opml version="1.1"><body>'
            f'<outline xmlUrl="https://www.youtube.com/feeds/videos.xml?channel_id={CHANNEL_2}"/>'
            f'<outline xmlUrl="https://www.youtube.com/xml/feeds/videos.xml?channel_id={CHANNEL}"/>'
            f'<outline xmlUrl="https://evil.invalid/feed"/>'
            f"</body></opml>"
        )
        targets, invalid = parse_youtube_subscription_import(opml)
        self.assertEqual(targets, [CHANNEL_2, CHANNEL])
        self.assertEqual(invalid, 1)

        with self.assertRaises(ValueError):
            parse_youtube_subscription_import("<!DOCTYPE opml><opml/>")

        plain = f"@AlphaChannel\nhttps://www.youtube.com/@AlphaChannel/videos\n{CHANNEL}\nhttp://youtube.com/@insecure"
        targets, invalid = parse_youtube_subscription_import(plain)
        self.assertEqual(targets, ["@alphachannel", CHANNEL])
        self.assertEqual(invalid, 1)

    def test_natural_language_clarifies_own_channel_and_imports_subscriptions(
        self,
    ) -> None:
        self.assertEqual(
            parse_watch_request("Notify me when my youtube account uploads a video"),
            {"action": "watch_add", "watch_kind": "youtube", "target": "my account"},
        )
        self.assertEqual(
            parse_watch_request("Watch all my YouTube subscriptions"),
            {
                "action": "watch_add",
                "watch_kind": "youtube",
                "target": "all subscriptions",
            },
        )
        self.assertEqual(
            parse_watch_request("List my activity watches"), {"action": "watch_list"}
        )
        self.assertEqual(
            parse_watch_request("Stop watching @ExampleHandle"),
            {
                "action": "watch_remove_target",
                "watch_kind": "youtube",
                "target": "@examplehandle",
            },
        )
        # Negated and hypothetical phrasing must never mutate watches automatically.
        for non_action in (
            "Don't notify me when the YouTube channel @Example uploads",
            "Do not alert me about @Example on YouTube",
            "What if YouTube @Example uploads a video?",
            "How do I watch @Example on YouTube?",
        ):
            with self.subTest(non_action=non_action):
                self.assertIsNone(parse_watch_request(non_action))

        tool = TaskManageTool(db_path=str(self.db_path))
        clarify = tool.execute(
            action="watch_add", watch_kind="youtube", target="my account"
        )
        self.assertTrue(clarify.success)
        self.assertTrue(clarify.metadata["needs_clarification"])
        self.assertIn("subscriptions", clarify.content.lower())

        offer = tool.execute(
            action="watch_add", watch_kind="youtube", target="all subscriptions"
        )
        self.assertTrue(offer.success)
        self.assertTrue(offer.metadata["needs_import"])
        self.assertIn(YOUTUBE_SUBSCRIPTIONS_COVERAGE, offer.content)

        imported = tool.execute(
            action="watch_import_subscriptions",
            subscriptions_text=f"{CHANNEL}\n@ExampleHandle\n",
        )
        self.assertTrue(imported.success)
        self.assertEqual(imported.metadata["imported"], 2)
        removed = tool.execute(
            action="watch_remove", watch_kind="youtube", target="@ExampleHandle"
        )
        self.assertTrue(removed.success)

        # Sensitive import file rejected
        secret_file = Path(self._tmp.name) / ".env"
        secret_file.write_text(CHANNEL, encoding="utf-8")
        with patch(
            "igris.tools.task_manage.resolve_allowed_dirs",
            return_value=[self._tmp.name],
        ):
            blocked = tool.execute(
                action="watch_import_subscriptions", subscriptions_file=str(secret_file)
            )
        self.assertFalse(blocked.success)

    def test_send_windows_toast_uses_no_window_and_honest_status(self) -> None:
        fake_proc = type(
            "Proc",
            (),
            {"returncode": 0, "stdout": "SETTING=Enabled;SHOWN=1", "stderr": ""},
        )()
        with (
            patch("igris.functions.windows_toast.sys.platform", "win32"),
            patch(
                "igris.functions.windows_toast.ensure_desktop_app_identity",
                return_value={"registered": True},
            ),
            patch(
                "igris.functions.windows_toast.query_user_notification_state",
                return_value={
                    "code": 5,
                    "name": "QUNS_ACCEPTS_NOTIFICATIONS",
                    "dnd_active": False,
                },
            ),
            patch(
                "igris.functions.windows_toast.subprocess.run", return_value=fake_proc
            ) as run_mock,
        ):
            res = send_windows_toast(
                "Test title", "Test body", dedup_key="test-toast-no-window"
            )
        self.assertEqual(res["status"], "delivered_native")
        self.assertEqual(res["aumid"], "Igris.Desktop")
        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            self.assertEqual(
                run_mock.call_args.kwargs.get("creationflags"),
                subprocess.CREATE_NO_WINDOW,
            )


class TestScopedFileEditTool(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "workspace"
        self.root.mkdir()
        self.other = Path(self._tmp.name) / "other"
        self.other.mkdir()
        self.approvals = ApprovalStore(
            db_path=str(Path(self._tmp.name) / "approvals.db")
        )
        self.addCleanup(self.approvals.close)
        self.trash_calls: list[Path] = []

        def fake_trash(path: Path) -> tuple[bool, str]:
            self.trash_calls.append(path)
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
            return True, "Moved to synthetic trash."

        self.tool = FileEditTool(
            allowed_dirs=[str(self.root), str(self.other)],
            approval_store=self.approvals,
            trash_fn=fake_trash,
        )

    def test_preserves_utf8_bom_utf16_cp1252_and_mixed_crlf_lf(self) -> None:
        # UTF-8 with BOM + mixed CRLF/LF
        bom_file = self.root / "bom.txt"
        original_bom = b"\xef\xbb\xbfalpha\r\nbeta\ngamma\r\n"
        bom_file.write_bytes(original_bom)

        res = self.tool.execute(
            action="add_line",
            path=str(bom_file),
            line="delta",
            position="after",
            anchor="beta",
        )
        self.assertTrue(res.success, res.content)
        self.assertEqual(
            bom_file.read_bytes(), b"\xef\xbb\xbfalpha\r\nbeta\ndelta\r\ngamma\r\n"
        )

        res_rm = self.tool.execute(
            action="remove_line", path=str(bom_file), line="beta"
        )
        self.assertTrue(res_rm.success, res_rm.content)
        self.assertEqual(
            bom_file.read_bytes(), b"\xef\xbb\xbfalpha\r\ndelta\r\ngamma\r\n"
        )

        # UTF-16-LE with BOM + CRLF
        u16_file = self.root / "u16.txt"
        u16_file.write_bytes(b"\xff\xfe" + "first\r\nsecond\r\n".encode("utf-16-le"))
        res_u16 = self.tool.execute(action="add_line", path=str(u16_file), line="third")
        self.assertTrue(res_u16.success, res_u16.content)
        self.assertEqual(
            u16_file.read_bytes(),
            b"\xff\xfe" + "first\r\nsecond\r\nthird\r\n".encode("utf-16-le"),
        )

        # CP1252 without BOM + LF
        cp_file = self.root / "cp.txt"
        cp_file.write_bytes("café\nline2\n".encode("cp1252"))
        res_cp = self.tool.execute(
            action="remove_line", path=str(cp_file), line="line2"
        )
        self.assertTrue(res_cp.success, res_cp.content)
        self.assertEqual(cp_file.read_bytes(), "café\n".encode("cp1252"))

    def test_duplicate_missing_ambiguous_locked_and_no_partial_write(self) -> None:
        note = self.root / "note.txt"
        note.write_bytes(b"dup\nkeep\ndup\n")

        dup = self.tool.execute(action="add_line", path=str(note), line="dup")
        self.assertFalse(dup.success)
        self.assertEqual(dup.metadata["status"], "duplicate")

        miss = self.tool.execute(action="remove_line", path=str(note), line="absent")
        self.assertFalse(miss.success)
        self.assertEqual(miss.metadata["status"], "missing")

        amb = self.tool.execute(action="remove_line", path=str(note), line="dup")
        self.assertFalse(amb.success)
        self.assertEqual(amb.metadata["status"], "ambiguous")
        self.assertEqual(amb.metadata["lines"], [1, 3])

        occ = self.tool.execute(
            action="remove_line", path=str(note), line="dup", occurrence=2
        )
        self.assertTrue(occ.success)
        self.assertEqual(note.read_bytes(), b"dup\nkeep\n")

        # Locked file: original bytes unchanged and no .tmp left behind
        before = note.read_bytes()
        with patch(
            "igris.tools.file_edit._replace_preserving_acls",
            side_effect=PermissionError(13, "locked"),
        ):
            locked = self.tool.execute(action="add_line", path=str(note), line="extra")
        self.assertFalse(locked.success)
        self.assertEqual(locked.metadata["status"], "locked")
        self.assertEqual(note.read_bytes(), before)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

        # Concurrent modification detected before replace
        with patch(
            "igris.tools.file_edit._stat_identity",
            side_effect=[(1, 2, 10, 100), (1, 2, 11, 200)],
        ):
            conflict = self.tool.execute(
                action="add_line", path=str(note), line="extra"
            )
        self.assertFalse(conflict.success)
        self.assertEqual(conflict.metadata["status"], "conflict")
        self.assertEqual(note.read_bytes(), before)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_ambiguous_relative_target_sensitive_and_outside_paths_blocked(
        self,
    ) -> None:
        (self.root / "shared.txt").write_text("a\n", encoding="utf-8")
        (self.other / "shared.txt").write_text("b\n", encoding="utf-8")
        amb = self.tool.execute(action="add_line", path="shared.txt", line="c")
        self.assertFalse(amb.success)
        self.assertEqual(amb.metadata["status"], "ambiguous")
        self.assertEqual(len(amb.metadata["candidates"]), 2)

        env_file = self.root / ".env"
        env_file.write_text("KEY=VAL\n", encoding="utf-8")
        blocked = self.tool.execute(action="add_line", path=str(env_file), line="X=Y")
        self.assertFalse(blocked.success)

        outside = Path(self._tmp.name) / "outside.txt"
        outside.write_text("nope\n", encoding="utf-8")
        out_res = self.tool.execute(action="add_line", path=str(outside), line="hack")
        self.assertFalse(out_res.success)

    def test_child_create_and_approval_gated_reversible_remove(self) -> None:
        bad_child = self.tool.execute(
            action="create_child", path=str(self.root), child_name="../escape"
        )
        self.assertFalse(bad_child.success)
        reserved = self.tool.execute(
            action="create_child", path=str(self.root), child_name="CON.txt"
        )
        self.assertFalse(reserved.success)

        created_dir = self.tool.execute(
            action="create_child",
            path=str(self.root),
            child_name="Sub",
            child_type="folder",
        )
        self.assertTrue(created_dir.success)
        created_file = self.tool.execute(
            action="create_child",
            path=str(self.root / "Sub"),
            child_name="item.txt",
            child_type="file",
            content="hi",
        )
        self.assertTrue(created_file.success)

        # Without approval -> queued, file untouched
        req = self.tool.execute(
            action="remove_child", path=str(self.root / "Sub"), child_name="item.txt"
        )
        self.assertFalse(req.success)
        self.assertEqual(req.metadata["status"], "confirmation_required")
        approval_id = req.metadata["approval_id"]
        self.assertTrue((self.root / "Sub" / "item.txt").exists())

        # Denied approval rejected
        self.approvals.update_status(approval_id, STATUS_DENIED)
        denied = self.tool.execute(
            action="remove_child",
            path=str(self.root / "Sub"),
            child_name="item.txt",
            approval_id=approval_id,
        )
        self.assertFalse(denied.success)
        self.assertTrue((self.root / "Sub" / "item.txt").exists())

        # Fresh approved trash request cannot be reused for permanent mode
        req2 = self.tool.execute(
            action="remove_child", path=str(self.root / "Sub"), child_name="item.txt"
        )
        aid2 = req2.metadata["approval_id"]
        self.approvals.update_status(aid2, STATUS_APPROVED)
        mismatch = self.tool.execute(
            action="remove_child",
            path=str(self.root / "Sub"),
            child_name="item.txt",
            removal_mode="permanent",
            approval_id=aid2,
        )
        self.assertFalse(mismatch.success)
        self.assertTrue((self.root / "Sub" / "item.txt").exists())

        # Swapping file contents invalidates the prior approval identity.
        req_swap = self.tool.execute(
            action="remove_child", path=str(self.root / "Sub"), child_name="item.txt"
        )
        aid_swap = req_swap.metadata["approval_id"]
        self.approvals.update_status(aid_swap, STATUS_APPROVED)
        (self.root / "Sub" / "item.txt").write_text(
            "replaced content", encoding="utf-8"
        )
        swap_blocked = self.tool.execute(
            action="remove_child",
            path=str(self.root / "Sub"),
            child_name="item.txt",
            approval_id=aid_swap,
        )
        self.assertFalse(swap_blocked.success)
        self.assertEqual(swap_blocked.metadata["status"], "approval_denied")

        # Matching trash approval succeeds and records EXECUTED
        req3 = self.tool.execute(
            action="remove_child", path=str(self.root / "Sub"), child_name="item.txt"
        )
        aid3 = req3.metadata["approval_id"]
        self.approvals.update_status(aid3, STATUS_APPROVED)
        removed = self.tool.execute(
            action="remove_child",
            path=str(self.root / "Sub"),
            child_name="item.txt",
            approval_id=aid3,
        )
        self.assertTrue(removed.success)
        self.assertFalse((self.root / "Sub" / "item.txt").exists())
        self.assertEqual(self.trash_calls, [(self.root / "Sub" / "item.txt").resolve()])
        self.assertEqual(self.approvals.get_action(aid3).status, STATUS_EXECUTED)


class TestNotificationBridge(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cfg_patch = patch.object(
            notification_bridge, "get_config_dir", return_value=Path(self._tmp.name)
        )
        self.cfg_patch.start()
        self.addCleanup(self.cfg_patch.stop)
        self.store = TaskStore(Path(self._tmp.name) / "tasks.db")
        self.addCleanup(self.store.close)

    def test_classification_blocks_browsers_and_hidden_previews(self) -> None:
        self.assertEqual(
            notification_bridge.classify_and_sanitize_notification(
                app_id="5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App",
                app_name="WhatsApp",
                title="Alice Example\nSUPER SECRET MESSAGE BODY",
            ),
            ("attributable", notification_bridge.WHATSAPP_KIND, "Alice Example"),
        )
        self.assertEqual(
            notification_bridge.classify_and_sanitize_notification(
                app_id="Google.Chrome", app_name="Google Chrome", title="Alice Example"
            )[0],
            "unattributable_browser_notification",
        )
        # Spoofed non-official app package family containing 'whatsapp' must be
        # rejected.
        self.assertEqual(
            notification_bridge.classify_and_sanitize_notification(
                app_id="Evil.Fake.WhatsApp.Clone",
                app_name="WhatsApp",
                title="Alice Example",
            )[0],
            "unsupported_app",
        )
        for hidden in (
            "",
            "WhatsApp",
            "New message",
            "3 new messages",
            "Content hidden",
        ):
            self.assertEqual(
                notification_bridge.classify_and_sanitize_notification(
                    app_id="5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App",
                    app_name="WhatsApp",
                    title=hidden,
                )[0],
                "unattributable_hidden_preview",
            )

    def test_ingest_drops_message_body_dedupes_and_distinguishes_status(self) -> None:
        token = notification_bridge.ensure_bridge_token()
        self.assertTrue(notification_bridge.verify_bridge_token(token))
        self.assertFalse(notification_bridge.verify_bridge_token("wrong"))

        now = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
        self.store.add_activity_watch(
            notification_bridge.WHATSAPP_KIND,
            "Alice Example",
            now=now - timedelta(seconds=5),
        )
        published = []
        secret = "TOP_SECRET_DM_CONTENT"
        res = notification_bridge.ingest_sender_event(
            self.store,
            {
                "app_id": "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App",
                "app_name": "WhatsApp",
                "title": "Alice Example",
                "body": secret,
                "message": secret,
                "preview": secret,
                "event_id": "evt-1",
                "timestamp": now.isoformat(),
            },
            publish_fn=published.append,
            now=now,
        )
        self.assertTrue(res["alerted"])
        self.assertEqual(len(published), 1)
        stored = json.dumps(self.store.list_notifications(kind="activity"))
        self.assertNotIn(secret, stored)
        self.assertIn("From Alice Example", stored)

        # Replay deduplicated
        dup = notification_bridge.ingest_sender_event(
            self.store,
            {
                "app_id": "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App",
                "title": "Alice Example",
                "event_id": "evt-1",
                "timestamp": now.isoformat(),
            },
            publish_fn=published.append,
            now=now,
        )
        self.assertFalse(dup["alerted"])
        self.assertEqual(len(published), 1)

        # Push-only watches skipped by polling loop
        svc = ActivityWatchService(self.store, lambda _n: None)
        with patch.object(
            activity_watches,
            "fetch_telegram_activity",
            side_effect=AssertionError("Must not poll push watch"),
        ):
            svc.run_once(now=now)

        # Status distinguishes ready vs hidden preview vs denied
        ready_status = notification_bridge.get_bridge_status(
            self.store, now=now + timedelta(seconds=5)
        )
        self.assertEqual(ready_status["state"], "supported_ready")
        self.assertTrue(ready_status["delivery_supported"])
        self.assertNotIn(token, json.dumps(ready_status))

        notification_bridge.record_bridge_heartbeat(
            self.store, "permission_denied", now=now + timedelta(seconds=10)
        )
        denied_status = notification_bridge.get_bridge_status(
            self.store, now=now + timedelta(seconds=15)
        )
        self.assertEqual(denied_status["state"], "permission_denied")
        self.assertFalse(denied_status["delivery_supported"])


class TestAppUpdatesWithSyntheticBatch(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.store = TaskStore(self.dir / "tasks.db")
        self.approvals = ApprovalStore(self.dir / "approvals.db")
        self.addCleanup(self.store.close)
        self.addCleanup(self.approvals.close)
        self.toasts: list[tuple[str, str]] = []
        self.svc = PersonalService(
            task_store=self.store,
            approval_store=self.approvals,
            toast_fn=lambda t, b: (
                self.toasts.append((t, b)) or {"enabled": True, "status": "dispatched"}
            ),
        )

    def test_routing_accepts_only_plain_requests_and_exact_batch_path(self) -> None:
        self.assertTrue(is_app_update_request("update all apps"))
        self.assertTrue(is_app_update_request(f"Hey Igris, go to {DEFAULT_BATCH_PATH}"))
        self.assertTrue(is_app_update_request(f'goto "{DEFAULT_BATCH_PATH}"'))
        self.assertFalse(is_app_update_request("go to C:\\temp\\evil.bat"))
        self.assertFalse(is_app_update_request("how do I update all apps?"))

    def test_status_is_non_blocking_while_update_runs(self) -> None:
        patched = self.dir / "ok_async.bat"
        patched.write_text(
            '@echo off\nif /i "%~1"=="--igris-winget-update" exit /b 0\n',
            encoding="ascii",
        )
        entered = threading.Event()
        release = threading.Event()

        def slow_run(*, publish_fn=None, timeout_seconds=1800, _preclaimed=False):
            entered.set()
            release.wait(timeout=5)
            return {"status": "completed", "started": True}

        with patch(
            "igris.tasks.app_updates.run_default_app_updates", side_effect=slow_run
        ):
            first = start_default_app_updates_async()
            self.assertEqual(first["status"], "started")
            self.assertTrue(entered.wait(timeout=2))
            try:
                # Status call must return immediately without blocking on execution.
                status = get_app_update_status()
                self.assertEqual(status["status"], "running")
                dup = start_default_app_updates_async()
                self.assertEqual(dup["status"], "already_running")
            finally:
                release.set()
        import time

        for _ in range(50):
            if get_app_update_status().get("status") != "running":
                break
            time.sleep(0.02)
        from igris.tasks import app_updates

        app_updates._set_last_result({"status": "idle"})

    def test_classification_exit_codes(self) -> None:
        self.assertEqual(
            classify_winget_result(0, "Successfully installed\nIGRIS_WINGET_EXIT=0")[0],
            "completed",
        )
        self.assertEqual(
            classify_winget_result(
                0, "No available upgrade found.\nIGRIS_WINGET_EXIT=0"
            )[0],
            "no_updates",
        )
        self.assertEqual(
            classify_winget_result(-1978335189, "IGRIS_WINGET_EXIT=-1978335189")[0],
            "no_updates",
        )
        self.assertEqual(classify_winget_result(5, "IGRIS_WINGET_EXIT=5")[0], "failed")
        self.assertEqual(
            classify_winget_result(9009, "IGRIS_WINGET_EXIT=9009")[0], "winget_missing"
        )
        reboot = classify_winget_result(3010, "IGRIS_WINGET_EXIT=3010")
        self.assertEqual(reboot[0], "completed")
        self.assertIn("did not force a reboot", reboot[2])

    @unittest.skipUnless(
        os.name == "nt", "Batch execution test requires Windows cmd.exe"
    )
    def test_synthetic_patched_batch_with_fake_winget(self) -> None:
        self.assertTrue(
            DEFAULT_BATCH_PATH.exists(), "Expected patched Multifunction.bat"
        )
        spaced_dir = self.dir / "Batch Folder With Spaces"
        spaced_dir.mkdir()
        fake_batch = spaced_dir / "Multifunction.bat"
        shutil.copy2(DEFAULT_BATCH_PATH, fake_batch)
        fake_bin = self.dir / "fakebin"
        fake_bin.mkdir()
        args_log = self.dir / "winget_args.log"
        fake_winget = fake_bin / "winget.cmd"
        fake_winget.write_text(
            "@echo off\r\n"
            'if "%1"=="source" exit /b 0\r\n'
            'echo %* > "%FAKE_ARGS_LOG%"\r\n'
            "if defined FAKE_MSG echo %FAKE_MSG%\r\n"
            "exit /b %FAKE_RC%\r\n",
            encoding="ascii",
        )

        # Quiet hours active during synthetic check
        self.store.set_state(
            "personal_preferences",
            json.dumps({"quiet_start": "00:00", "quiet_end": "23:59"}),
        )
        for rc, msg, expected in (
            (0, "Updated synthetic app", "completed"),
            (0, "No available upgrade found.", "no_updates"),
            (5, "Access denied", "failed"),
        ):
            with self.subTest(rc=rc, msg=msg):
                env = os.environ.copy()
                env["PATH"] = str(fake_bin) + os.pathsep + env.get("PATH", "")
                env["FAKE_RC"] = str(rc)
                env["FAKE_MSG"] = msg
                env["FAKE_ARGS_LOG"] = str(args_log)
                with patch.dict(os.environ, env, clear=True):
                    runner = AppUpdateRunner(
                        batch_path=fake_batch,
                        lock_path=self.dir / "app_updates.lock",
                        timeout_seconds=15,
                        publish_fn=self.svc.publish_app_update_notification,
                    )
                    res = runner.run()
                self.assertEqual(res["status"], expected)
                self.assertEqual(res["exit_code"], rc)
                self.assertIn("--silent", args_log.read_text(encoding="ascii"))
        # Ensure backups folder was NOT created by oneshot mode.
        self.assertFalse((spaced_dir / "Multifunction-backups").exists())
        notifs = self.store.list_notifications(kind="app_update")
        self.assertEqual(len(notifs), 3)
        self.assertTrue(all(n["channels"]["quiet_hours"] is True for n in notifs))
        self.assertTrue(
            all(
                n["channels"]["voice"]["status"] == "suppressed_quiet_hours"
                for n in notifs
            )
        )

        # Missing winget path returns 9009 / winget_missing cleanly.
        env_no_winget = {
            "PATH": r"C:\Windows\System32",
            "SystemRoot": r"C:\Windows",
            "COMSPEC": r"C:\Windows\System32\cmd.exe",
        }
        with patch.dict(os.environ, env_no_winget, clear=True):
            runner = AppUpdateRunner(
                batch_path=fake_batch,
                lock_path=self.dir / "app_updates.lock",
                timeout_seconds=15,
                publish_fn=self.svc.publish_app_update_notification,
            )
            missing_res = runner.run()
        self.assertEqual(missing_res["status"], "winget_missing")
        self.assertEqual(missing_res["exit_code"], 9009)

    def test_prevents_simultaneous_runs_and_fails_closed_on_unpatched_script(
        self,
    ) -> None:
        unpatched = self.dir / "old.bat"
        unpatched.write_text("@echo off\nnet session\n", encoding="ascii")
        res = AppUpdateRunner(batch_path=unpatched, lock_path=self.dir / "u.lock").run()
        self.assertEqual(res["status"], "failed")
        self.assertFalse(res["started"])

        patched = self.dir / "ok.bat"
        patched.write_text(
            '@echo off\nif /i "%~1"=="--igris-winget-update" exit /b 0\n',
            encoding="ascii",
        )
        entered = threading.Event()
        release = threading.Event()

        def slow_exec(_cmd, _timeout):
            entered.set()
            release.wait(timeout=5)
            return 0, "ok", "", False

        holder: dict[str, object] = {}
        r1 = AppUpdateRunner(
            batch_path=patched, lock_path=self.dir / "dup.lock", exec_fn=slow_exec
        )
        t = threading.Thread(target=lambda: holder.setdefault("r1", r1.run()))
        t.start()
        self.assertTrue(entered.wait(timeout=2))
        try:
            r2 = AppUpdateRunner(
                batch_path=patched, lock_path=self.dir / "dup.lock", exec_fn=slow_exec
            ).run()
            self.assertEqual(r2["status"], "already_running")
            self.assertFalse(r2["started"])
        finally:
            release.set()
            t.join(timeout=5)
        self.assertEqual(holder["r1"]["status"], "completed")  # type: ignore[index]

    def test_app_update_route_requires_client_header_and_trusted_loopback_origin(
        self,
    ) -> None:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from igris.server.tasks_routes import create_tasks_router

        app = FastAPI()
        app.state.task_store = self.store
        app.include_router(create_tasks_router())
        with patch(
            "igris.server.tasks_routes.start_default_app_updates_async",
            return_value={"status": "started", "started": True},
        ) as mock_start:
            client = TestClient(
                app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 12345)
            )
            self.assertEqual(client.post("/v1/tasks/app-updates/run").status_code, 403)
            self.assertEqual(
                client.post(
                    "/v1/tasks/app-updates/run",
                    headers={"X-Igris-Client": "web", "Origin": "https://evil.example"},
                ).status_code,
                403,
            )
            self.assertEqual(
                client.post(
                    "/v1/tasks/app-updates/run",
                    headers={
                        "X-Igris-Client": "web",
                        "Origin": "http://127.0.0.1.evil.example",
                    },
                ).status_code,
                403,
            )
            self.assertEqual(
                client.post(
                    "/v1/tasks/app-updates/run",
                    headers={"X-Igris-Client": "web", "Sec-Fetch-Site": "cross-site"},
                ).status_code,
                403,
            )
            self.assertEqual(mock_start.call_count, 0)

            ok = client.post(
                "/v1/tasks/app-updates/run",
                headers={
                    "X-Igris-Client": "web",
                    "Origin": "http://127.0.0.1:5173",
                    "Sec-Fetch-Site": "same-site",
                },
            )
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(ok.json()["status"], "started")
            self.assertEqual(mock_start.call_count, 1)

            neg = client.post(
                "/v1/tasks/watches/command",
                json={
                    "text": "Don't notify me when the YouTube channel @Example uploads"
                },
            )
            self.assertEqual(neg.status_code, 200)
            self.assertFalse(neg.json()["handled"])


if __name__ == "__main__":
    unittest.main()
