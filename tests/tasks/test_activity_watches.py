import asyncio
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from igris.tasks import activity_watches
from igris.tasks.activity_watches import (
    Activity,
    ActivityWatchService,
    normalize_watch,
    parse_youtube_activity,
)
from igris.tasks.personal_service import PersonalService
from igris.tasks.store import TaskStore
from igris.tools.approval_store import ApprovalStore
from igris.tools.task_manage import TaskManageTool

CHANNEL = "UC" + "x" * 22
VIDEO = "klmnpqr_123"


def test_youtube_feed_uses_public_video_identity_and_publish_time():
    data = f"""
    <feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015">
      <entry>
        <yt:channelId>{CHANNEL}</yt:channelId><yt:videoId>{VIDEO}</yt:videoId>
        <published>2026-12-28T10:10:00Z</published><updated>2026-12-28T11:00:00Z</updated>
        <author><name>Example Channel</name></author>
        <title>A new video</title><link href="https://unrelated.invalid/video"/>
      </entry>
      <entry>
        <yt:channelId>another-channel</yt:channelId><yt:videoId>{VIDEO}</yt:videoId>
        <published>2026-12-28T10:10:00Z</published>
      </entry>
    </feed>""".encode()
    events = parse_youtube_activity(data, CHANNEL)
    assert events == [
        Activity(
            VIDEO,
            datetime(2026, 12, 28, 10, 10, tzinfo=timezone.utc),
            "New YouTube video",
            f"A new video\nhttps://www.youtube.com/watch?v={VIDEO}",
            "Example Channel",
        )
    ]


@pytest.mark.parametrize("retry_after", [None, "300"])
def test_youtube_falls_back_to_public_uploads_playlist_without_overriding_retry_after(
    monkeypatch, retry_after
):
    requests = []

    async def public_resource(_client, url, *, params):
        requests.append(params)
        if "channel_id" in params:
            request = httpx.Request("GET", url)
            headers = {"Retry-After": retry_after} if retry_after else {}
            response = httpx.Response(503, request=request, headers=headers)
            response.raise_for_status()
        return f"""
        <feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015">
          <author><name>Fallback Channel</name></author>
          <entry><yt:channelId>{CHANNEL}</yt:channelId><yt:videoId>{VIDEO}</yt:videoId>
            <published>2026-12-28T10:10:00Z</published><title>New upload</title>
          </entry>
        </feed>""".encode()

    monkeypatch.setattr(activity_watches, "_get_public_resource", public_resource)
    if retry_after:
        with pytest.raises(httpx.HTTPStatusError) as exc:
            asyncio.run(activity_watches._youtube_activity(CHANNEL, {}))
        assert activity_watches._compute_youtube_backoff(exc.value, 0)[0] == 300
        assert requests == [{"channel_id": CHANNEL}]
    else:
        events = asyncio.run(activity_watches._youtube_activity(CHANNEL, {}))
        assert events[0].channel_name == "Fallback Channel"
        assert requests == [
            {"channel_id": CHANNEL},
            {"playlist_id": "UU" + CHANNEL[2:]},
        ]


@pytest.mark.parametrize(
    "kind,target,normalized",
    [
        ("youtube", f"https://www.youtube.com/channel/{CHANNEL}/videos", CHANNEL),
        ("youtube", "https://youtube.com/@Example/videos", "@example"),
        ("telegram_sender", "https://t.me/ExactSender", "@exactsender"),
        ("telegram_channel", "https://t.me/s/ExactChannel/23", "@exactchannel"),
    ],
)
def test_watch_targets_are_normalized(kind, target, normalized):
    assert normalize_watch(kind, target) == normalized


def test_untrusted_source_url_is_rejected():
    with pytest.raises(ValueError, match="selected service"):
        normalize_watch("youtube", "https://www.youtube.com.evil.invalid/@example")


def test_chat_can_save_list_and_remove_independent_watches(tmp_path):
    tool = TaskManageTool(db_path=str(tmp_path / "tasks.db"))
    added = tool.execute(
        action="watch_add", watch_kind="telegram_sender", target="@ExampleSender"
    )
    assert added.success
    watch = added.metadata["watch"]
    repeated = tool.execute(
        action="watch_add", watch_kind="telegram_sender", target="examplesender"
    )
    assert repeated.metadata["watch"]["id"] == watch["id"]
    assert tool.execute(action="watch_list").metadata["watches"] == [watch]
    assert tool.execute(action="watch_remove", watch_id=watch["id"]).success
    assert tool.execute(action="watch_list").metadata["watches"] == []


def test_older_events_and_repeated_polls_are_suppressed_after_restart(
    tmp_path, monkeypatch
):
    created = datetime.now(timezone.utc)
    updates = [
        Activity("old", created - timedelta(minutes=5), "Old", "Previous video"),
        Activity("new", created + timedelta(minutes=1), "New", "Fresh video"),
    ]

    async def snapshot(*_args):
        return updates

    monkeypatch.setattr(activity_watches, "_youtube_activity", snapshot)
    path = tmp_path / "tasks.db"
    store = TaskStore(path)
    store.add_activity_watch("youtube", CHANNEL, now=created, label="Takeout Channel")
    delivered = []
    ActivityWatchService(store, delivered.append).run_once()
    store.close()

    store = TaskStore(path)
    try:
        ActivityWatchService(store, delivered.append).run_once()
        assert len(delivered) == 1
        notification = store.list_notifications(kind="activity")[0]
        assert notification["body"] == "Fresh video"
        assert notification["title"] == "YouTube · Takeout Channel"
        assert store.list_activity_watches()[0]["last_error"] is None
    finally:
        store.close()


def test_personal_telegram_activity_fires_local_alert_without_email_or_message_body(
    tmp_path, monkeypatch
):
    from igris.tasks import personal_service

    async def inbox(kind, target):
        assert (kind, target) == ("telegram_sender", "@exactsender")
        return [("message:5", datetime.now(timezone.utc), "")]

    monkeypatch.setattr(activity_watches, "fetch_telegram_activity", inbox)
    events = []
    monkeypatch.setattr(
        personal_service,
        "broadcast_task_event",
        lambda name, data: events.append((name, data)),
    )
    store = TaskStore(tmp_path / "tasks.db")
    approvals = ApprovalStore(tmp_path / "approvals.db")
    toasts = []

    def toast(title, body):
        toasts.append((title, body))
        return {"enabled": True, "status": "delivered"}

    def no_email(*_args):
        pytest.fail("A watched activity must not be emailed automatically.")

    service = PersonalService(
        task_store=store, approval_store=approvals, toast_fn=toast, email_fn=no_email
    )
    try:
        store.add_activity_watch(
            "telegram_sender",
            "@exactsender",
            now=datetime.now(timezone.utc) - timedelta(seconds=1),
        )
        service._activity_watches.run_once()
        service._activity_watches.run_once()
        assert toasts == [("New Telegram message", "From @exactsender")]
        assert len(events) == 1
        assert events[0][0] == "personal_notification"
        assert events[0][1]["channels"]["email"]["status"] == "skipped"
        assert (
            store.list_notifications(kind="activity")[0]["channels"]["windows_toast"][
                "status"
            ]
            == "delivered"
        )
    finally:
        approvals.close()
        store.close()
