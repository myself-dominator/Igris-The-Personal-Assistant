"""Poll explicitly selected activity sources and persist personal alerts."""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from html.parser import HTMLParser
from typing import Any, Callable
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree

import httpx

from igris.tasks.store import TaskStore
from igris.tasks.telegram_account import TelegramAccountError, fetch_telegram_activity

logger = logging.getLogger(__name__)

_CHANNEL_ID = re.compile(r"UC[A-Za-z0-9_-]{22}\Z")
_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}\Z")
_YOUTUBE_HANDLE = re.compile(r"@[\w.-]{3,30}\Z")
_TELEGRAM_HANDLE = re.compile(r"@?[A-Za-z](?:[A-Za-z0-9]|_(?!_)){2,30}[A-Za-z0-9]\Z")
_ATOM = "{http://www.w3.org/2005/Atom}"
_YT = "{http://www.youtube.com/xml/schemas/2015}"
_RESPONSE_LIMIT = 1_048_576
WATCH_KINDS = ("youtube", "telegram_channel", "telegram_sender")


@dataclass(frozen=True)
class Activity:
    event_id: str
    published_at: datetime
    title: str
    body: str


def normalize_watch(kind: str, target: str) -> str:
    """Accept a provider identity or a supported channel/profile URL."""
    if kind not in WATCH_KINDS:
        raise ValueError("Choose youtube, telegram_channel, or telegram_sender.")
    target = target.strip()
    if "://" in target:
        url = urlsplit(target)
        parts = unquote(url.path).strip("/").split("/")
        allowed = (
            {"youtube.com", "www.youtube.com", "m.youtube.com"}
            if kind == "youtube"
            else {"t.me", "telegram.me"}
        )
        if url.scheme != "https" or url.netloc.lower() not in allowed:
            raise ValueError("Use an HTTPS link from the selected service.")
        if kind == "youtube" and len(parts) >= 2 and parts[0] == "channel":
            target = parts[1]
        elif kind == "telegram_channel" and len(parts) >= 2 and parts[0] == "s":
            target = parts[1]
        else:
            target = parts[0]

    if kind == "youtube":
        if _CHANNEL_ID.fullmatch(target):
            return target
        if _YOUTUBE_HANDLE.fullmatch(target):
            return target.casefold()
        raise ValueError("Provide a YouTube channel ID, @handle, or a channel link.")

    if kind == "telegram_sender" and re.fullmatch(r"[1-9][0-9]{0,18}", target):
        return target
    if kind == "telegram_channel" and re.fullmatch(r"-100[1-9][0-9]{0,18}", target):
        return target
    if target.lower() not in {"joinchat", "addstickers", "share"} and _TELEGRAM_HANDLE.fullmatch(target):
        return "@" + target.lstrip("@").lower()
    raise ValueError("Provide a Telegram @username, profile/channel link, or numeric peer ID.")


class _YouTubeChannelMetadata(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.channel_id: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        data = dict(attrs)
        if tag == "meta" and data.get("itemprop") == "channelId":
            candidate = data.get("content") or ""
        elif tag == "link" and data.get("rel") == "canonical":
            link = data.get("href") or ""
            candidate = link.removeprefix("https://www.youtube.com/channel/")
        else:
            return
        if _CHANNEL_ID.fullmatch(candidate):
            self.channel_id = candidate


async def _get_public_resource(client: httpx.AsyncClient, url: str, **kwargs: Any) -> bytes:
    data = bytearray()
    async with client.stream("GET", url, **kwargs) as response:
        response.raise_for_status()
        async for chunk in response.aiter_bytes():
            data.extend(chunk)
            if len(data) > _RESPONSE_LIMIT:
                raise ValueError("Source response exceeded the size limit.")
    return bytes(data)


def parse_youtube_activity(data: bytes, channel: str) -> list[Activity]:
    if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        raise ValueError("Invalid YouTube feed.")
    feed = ElementTree.fromstring(data)
    if feed.tag != _ATOM + "feed":
        raise ValueError("Invalid YouTube feed.")
    output = []
    for entry in feed.findall(_ATOM + "entry"):
        if entry.findtext(_YT + "channelId") != channel:
            continue
        video_id = entry.findtext(_YT + "videoId") or ""
        if not _VIDEO_ID.fullmatch(video_id):
            continue
        try:
            published = datetime.fromisoformat(
                (entry.findtext(_ATOM + "published") or "").replace("Z", "+00:00")
            )
        except ValueError:
            continue
        if published.utcoffset() is None:
            continue
        title = " ".join((entry.findtext(_ATOM + "title") or "New video").split())[:180]
        link = f"https://www.youtube.com/watch?v={video_id}"
        output.append(Activity(video_id, published, "New YouTube video", f"{title}\n{link}"))
    return output


async def _youtube_activity(target: str, resolved: dict[str, str]) -> list[Activity]:
    async with httpx.AsyncClient(timeout=8, follow_redirects=False) as client:
        channel = resolved.get(target, target)
        if not _CHANNEL_ID.fullmatch(channel):
            metadata = _YouTubeChannelMetadata()
            page = await _get_public_resource(client, f"https://www.youtube.com/{target}")
            metadata.feed(page.decode("utf-8"))
            if not metadata.channel_id:
                raise ValueError("Could not resolve the YouTube handle. Use the channel ID.")
            channel = resolved[target] = metadata.channel_id
        feed = await _get_public_resource(
            client, "https://www.youtube.com/xml/feeds/videos.xml", params={"channel_id": channel}
        )
    return parse_youtube_activity(feed, channel)


async def _telegram_activity(kind: str, target: str) -> list[Activity]:
    items = await fetch_telegram_activity(kind, target)
    title = "New Telegram message" if kind == "telegram_sender" else "New Telegram channel post"
    label = "From" if kind == "telegram_sender" else "Channel"
    activities = []
    for event_id, published_at, url in items:
        body = f"{label} {target}"
        if kind == "telegram_channel" and re.fullmatch(r"https://t\.me/[A-Za-z0-9_]+/[0-9]+", url or ""):
            body += f"\n{url}"
        activities.append(Activity(str(event_id), published_at, title, body))
    return activities


class ActivityWatchService:
    """Poll outside the reminder thread and notify only after durable deduplication."""

    def __init__(
        self, store: TaskStore, on_notification: Callable[[dict[str, Any]], None], *, interval: float = 60
    ) -> None:
        self._store = store
        self._on_notification = on_notification
        self._interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._youtube_ids: dict[str, str] = {}
        self._telegram_backoff_until = 0.0

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="igris-activity-watches", daemon=True)
        self._thread.start()

    def stop(self, timeout: float) -> bool:
        self._stop.set()
        if self._thread is None:
            return True
        self._thread.join(timeout)
        if self._thread.is_alive():
            return False
        self._thread = None
        return True

    def run_once(self) -> None:
        for watch in self._store.list_activity_watches():
            if self._stop.is_set():
                return
            kind, target = watch["kind"], watch["target"]
            if kind != "youtube" and time.monotonic() < self._telegram_backoff_until:
                continue
            fetch = (
                _youtube_activity(target, self._youtube_ids)
                if kind == "youtube"
                else _telegram_activity(kind, target)
            )
            try:
                activities = asyncio.run(asyncio.wait_for(fetch, timeout=18))
            except TelegramAccountError as exc:
                if exc.retry_after_seconds:
                    self._telegram_backoff_until = time.monotonic() + exc.retry_after_seconds
                self._store.mark_activity_watch(watch["id"], error=str(exc))
                continue
            except Exception as exc:
                hint = (
                    "Check the YouTube channel ID and connection."
                    if kind == "youtube"
                    else "Check the signed-in Telegram account and access to this peer."
                )
                self._store.mark_activity_watch(watch["id"], error=f"{type(exc).__name__}. {hint}")
                continue

            for event in sorted(activities, key=lambda item: item.published_at.timestamp()):
                if self._stop.is_set():
                    return
                notification = self._store.record_activity_notification(
                    watch["id"], event.event_id, event.published_at, event.title, event.body
                )
                if notification is not None:
                    self._on_notification(notification)
            self._store.mark_activity_watch(watch["id"])

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception:
                logger.exception("Personal activity watch tick failed")
            self._stop.wait(self._interval)
