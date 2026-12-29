"""Poll explicitly selected activity sources and persist personal alerts."""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from typing import Any, Callable
from urllib.parse import parse_qs, unquote, urlsplit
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
_HTML_RESPONSE_LIMIT = 4_194_304
_MIN_BACKOFF_SECONDS = 60
_MAX_BACKOFF_SECONDS = 3600
_MAX_RETRY_AFTER_SECONDS = 21600
_PERMANENT_BACKOFF_SECONDS = 900
_PUSH_ONLY_KINDS = frozenset({"whatsapp_sender", "instagram_sender"})
_OWN_CHANNEL_PHRASES = frozenset({"", "me", "mine", "own", "my account", "my channel", "my youtube", "my youtube channel"})
_ALL_SUBSCRIPTIONS_PHRASES = frozenset({
    "all subscriptions", "subscriptions", "my subscriptions", "all my subscriptions",
    "youtube subscriptions", "all youtube subscriptions",
})
YOUTUBE_SUBSCRIPTIONS_COVERAGE = (
    "Igris polls only explicitly imported public YouTube channels via public Atom feeds "
    "(no Data API key and no account cookies). Private/hidden/deleted channels and "
    "channels you subscribe to after import are not synced automatically."
)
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


def classify_youtube_watch_target(raw_target: str) -> str:
    """Return 'own_ambiguous', 'all_subscriptions', or 'explicit'."""
    normalized = " ".join((raw_target or "").casefold().split())
    if normalized in _OWN_CHANNEL_PHRASES:
        return "own_ambiguous"
    if normalized in _ALL_SUBSCRIPTIONS_PHRASES:
        return "all_subscriptions"
    return "explicit"


def parse_youtube_subscription_import(raw_text: str) -> tuple[list[str], int]:
    """Parse Takeout subscriptions.csv, YouTube OPML, or a plain channel list."""
    text = (raw_text or "").lstrip("\ufeff").strip()
    if not text:
        return [], 0

    candidates: list[str] = []
    invalid = 0

    if text.startswith("<"):
        upper = text.upper()
        if "<!DOCTYPE" in upper or "<!ENTITY" in upper:
            raise ValueError("Invalid OPML subscriptions export.")
        try:
            root = ElementTree.fromstring(text)
        except ElementTree.ParseError as exc:
            raise ValueError("Could not parse OPML subscriptions XML.") from exc
        for outline in root.iter():
            if not outline.tag.lower().endswith("outline"):
                continue
            xml_url = outline.attrib.get("xmlUrl") or outline.attrib.get("xmlurl") or ""
            if not xml_url:
                continue
            parsed = urlsplit(xml_url.strip())
            if (
                parsed.scheme == "https"
                and parsed.netloc.lower() in {"www.youtube.com", "youtube.com"}
                and parsed.path in {"/feeds/videos.xml", "/xml/feeds/videos.xml"}
            ):
                cid = (parse_qs(parsed.query).get("channel_id") or [""])[0]
                if cid:
                    candidates.append(cid)
                    continue
            invalid += 1
    elif re.match(r"^(?:channel\s+id|channel\s+url|channel\s+title)\s*,", text, re.IGNORECASE):
        reader = csv.DictReader(io.StringIO(text))
        for row in reader:
            norm_row = {str(k or "").strip().casefold(): str(v or "").strip() for k, v in row.items()}
            cid = norm_row.get("channel id") or norm_row.get("channel url") or ""
            if cid:
                candidates.append(cid)
            elif any(norm_row.values()):
                invalid += 1
    else:
        for line in re.split(r"[\r\n,;]+", text):
            entry = line.strip()
            if not entry or entry.startswith("#"):
                continue
            candidates.append(entry)

    seen: set[str] = set()
    normalized: list[str] = []
    for candidate in candidates:
        try:
            item = normalize_watch("youtube", candidate)
        except ValueError:
            invalid += 1
            continue
        if item not in seen:
            seen.add(item)
            normalized.append(item)
    return normalized, invalid


def parse_watch_request(text: str) -> dict[str, Any] | None:
    """Deterministically parse plain natural-language watch add/list/remove requests."""
    cleaned = " ".join((text or "").strip().split())
    if not cleaned:
        return None
    stripped = re.sub(
        r"^(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*", "", cleaned, flags=re.IGNORECASE
    )
    stripped = re.sub(r"^(?:please|kindly|(?:can|could|would)\s+you)\s+", "", stripped, flags=re.IGNORECASE).strip()

    if re.fullmatch(
        r"(?:list|show|view)(?:\s+all)?(?:\s+my)?(?:\s+(?:youtube|telegram|activity))?\s+watches[?.!]*",
        stripped,
        flags=re.IGNORECASE,
    ):
        return {"action": "watch_list"}

    remove_id = re.fullmatch(
        r"(?:remove|delete|stop|cancel)(?:\s+(?:the|my))?(?:\s+activity)?\s+watch\s+([a-f0-9]{6,32})[?.!]*",
        stripped,
        flags=re.IGNORECASE,
    )
    if remove_id:
        return {"action": "watch_remove", "watch_id": remove_id.group(1)}

    stop_yt = re.search(
        r"^(?:stop\s+watching|unwatch|remove\s+youtube\s+watch\s+(?:for\s+)?)\s*(\S+)[?.!]*$",
        stripped,
        flags=re.IGNORECASE,
    )
    if stop_yt:
        raw_target = stop_yt.group(1).strip(".,;!?")
        if raw_target.casefold() in {"youtube", "my", "the", "watch", "all"}:
            return None
        try:
            return {
                "action": "watch_remove_target",
                "watch_kind": "youtube",
                "target": normalize_watch("youtube", raw_target),
            }
        except ValueError:
            return None

    # Exclude negated, hypothetical, or instructional questions from automatic mutation.
    if re.search(
        r"\b(?:don['’]?t|do\s+not|never|not\s+to|no\s+longer|without|stop\s+(?:notifying|alerting|pinging|updating)|"
        r"what\s+if|suppose|hypothetically|maybe|might|could\s+i|should\s+i|would\s+you|how\s+(?:do|can|to)|for\s+example)\b",
        stripped,
        flags=re.IGNORECASE,
    ):
        return None

    is_watch_intent = bool(
        re.search(
            r"^(?:(?:please|kindly)\s+)?(?:notify|alert|ping|tell|let|update)\s+me\b"
            r"|\b(?:add|create|set)\s+(?:an?\s+)?(?:activity\s+)?watch\b"
            r"|\bwatch\s+(?:@[\w.-]{3,30}|https://(?:www\.|m\.)?youtube\.com/|UC[A-Za-z0-9_-]{22}|my\s+(?:youtube\s+)?(?:account|channel|subscriptions)\b|all\s+(?:my\s+)?(?:youtube\s+)?subscriptions\b)",
            stripped,
            flags=re.IGNORECASE,
        )
    )
    mentions_youtube = bool(
        re.search(r"\byoutube\b|youtu\.be|youtube\.com|\buploads?\b|\bsubscriptions?\b", stripped, flags=re.IGNORECASE)
    )
    if not (is_watch_intent and mentions_youtube):
        return None
    if stripped.endswith("?"):
        return None

    if re.search(r"\b(?:all\s+(?:my\s+)?)?(?:youtube\s+)?subscriptions\b", stripped, flags=re.IGNORECASE):
        return {"action": "watch_add", "watch_kind": "youtube", "target": "all subscriptions"}

    url_match = re.search(r"https://(?:www\.|m\.)?youtube\.com/[^\s<>\"')]+", stripped, flags=re.IGNORECASE)
    cid_match = re.search(r"\b(UC[A-Za-z0-9_-]{22})\b", stripped)
    handle_match = re.search(r"(?<![\w.])(@[\w.-]{3,30})\b", stripped)
    candidate = (
        url_match.group(0).rstrip(".,;!?")
        if url_match
        else cid_match.group(1)
        if cid_match
        else handle_match.group(1).rstrip(".,;!?")
        if handle_match
        else ""
    )
    if candidate:
        try:
            return {
                "action": "watch_add",
                "watch_kind": "youtube",
                "target": normalize_watch("youtube", candidate),
            }
        except ValueError:
            return {"action": "watch_clarify", "watch_kind": "youtube"}

    if re.search(r"\bmy\s+(?:account|channel|youtube(?:\s+(?:account|channel))?)\b", stripped, flags=re.IGNORECASE):
        return {"action": "watch_add", "watch_kind": "youtube", "target": "my account"}

    return None


def parse_youtube_activity(data: bytes, channel: str) -> list[Activity]:
    if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        raise ValueError("Invalid YouTube feed.")
    feed = ElementTree.fromstring(data)
    if feed.tag != _ATOM + "feed":
        raise ValueError("Invalid YouTube feed.")
    output: list[Activity] = []
    seen_ids: set[str] = set()
    for entry in feed.findall(_ATOM + "entry"):
        if entry.findtext(_YT + "channelId") != channel:
            continue
        video_id = entry.findtext(_YT + "videoId") or ""
        if not _VIDEO_ID.fullmatch(video_id) or video_id in seen_ids:
            continue
        try:
            published = datetime.fromisoformat(
                (entry.findtext(_ATOM + "published") or "").replace("Z", "+00:00")
            )
        except ValueError:
            continue
        if published.utcoffset() is None:
            continue
        seen_ids.add(video_id)
        title = " ".join((entry.findtext(_ATOM + "title") or "New video").split())[:180]
        link = f"https://www.youtube.com/watch?v={video_id}"
        output.append(Activity(video_id, published, "New YouTube video", f"{title}\n{link}"))
    return output


def _parse_retry_after(header_value: str | None) -> int | None:
    if not header_value:
        return None
    raw = header_value.strip()
    if raw.isdigit():
        return max(_MIN_BACKOFF_SECONDS, min(int(raw), _MAX_RETRY_AFTER_SECONDS))
    return None


def _compute_youtube_backoff(exc: BaseException, prior_error_count: int) -> tuple[int, str]:
    next_count = max(0, prior_error_count) + 1
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        retry_after = _parse_retry_after(exc.response.headers.get("Retry-After"))
        if status == 429:
            wait = retry_after or min(_MIN_BACKOFF_SECONDS * (2 ** min(next_count, 6)), _MAX_BACKOFF_SECONDS)
            return wait, f"YouTube rate-limited polling (HTTP 429). Retrying after {wait}s."
        if 500 <= status <= 599:
            wait = retry_after or min(_MIN_BACKOFF_SECONDS * (2 ** min(next_count, 6)), _MAX_BACKOFF_SECONDS)
            return wait, f"YouTube feed temporarily unavailable (HTTP {status}). Retrying after {wait}s."
        if status == 404:
            return _PERMANENT_BACKOFF_SECONDS, "YouTube channel or feed was not found (HTTP 404). Verify the channel ID or @handle."
        return _PERMANENT_BACKOFF_SECONDS, f"YouTube feed rejected the request (HTTP {status})."
    if isinstance(exc, (httpx.TimeoutException, asyncio.TimeoutError)):
        wait = min(_MIN_BACKOFF_SECONDS * (2 ** min(next_count, 6)), _MAX_BACKOFF_SECONDS)
        return wait, f"YouTube feed timed out. Retrying after {wait}s."
    if isinstance(exc, httpx.RequestError):
        wait = min(_MIN_BACKOFF_SECONDS * (2 ** min(next_count, 6)), _MAX_BACKOFF_SECONDS)
        return wait, f"YouTube connection failed ({type(exc).__name__}). Retrying after {wait}s."
    return _PERMANENT_BACKOFF_SECONDS, f"{type(exc).__name__}. Check the YouTube channel ID and connection."


async def _resolve_handle_channel_id(client: httpx.AsyncClient, target: str) -> str:
    metadata = _YouTubeChannelMetadata()
    total = 0
    async with client.stream("GET", f"https://www.youtube.com/{target}") as response:
        response.raise_for_status()
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            if total > _HTML_RESPONSE_LIMIT:
                break
            metadata.feed(chunk.decode("utf-8", errors="replace"))
            if metadata.channel_id:
                return metadata.channel_id
    if not metadata.channel_id:
        raise ValueError("Could not resolve the YouTube handle. Use the channel ID.")
    return metadata.channel_id


async def _youtube_activity(target: str, resolved: dict[str, str]) -> list[Activity]:
    headers = {"User-Agent": "IgrisActivityWatch/1.0 (+public-atom-feed)"}
    async with httpx.AsyncClient(timeout=8, follow_redirects=False, headers=headers) as client:
        channel = resolved.get(target, target)
        if not _CHANNEL_ID.fullmatch(channel):
            channel = resolved[target] = await _resolve_handle_channel_id(client, target)
        feed = await _get_public_resource(
            client, "https://www.youtube.com/feeds/videos.xml", params={"channel_id": channel}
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

    def run_once(self, *, now: datetime | None = None) -> None:
        current = now or datetime.now(timezone.utc)
        polled_youtube_channels: set[str] = set()
        for watch in self._store.list_activity_watches():
            if self._stop.is_set():
                return
            kind, target = watch["kind"], watch["target"]
            if kind in _PUSH_ONLY_KINDS:
                continue
            backoff_raw = watch.get("backoff_until")
            if backoff_raw:
                try:
                    backoff_dt = datetime.fromisoformat(str(backoff_raw).replace("Z", "+00:00"))
                    if backoff_dt.tzinfo is None:
                        backoff_dt = backoff_dt.replace(tzinfo=timezone.utc)
                    if current < backoff_dt:
                        continue
                except ValueError:
                    pass
            if kind != "youtube" and time.monotonic() < self._telegram_backoff_until:
                continue
            if kind == "youtube" and watch.get("resolved_channel_id") and target not in self._youtube_ids:
                resolved_cached = str(watch["resolved_channel_id"])
                if _CHANNEL_ID.fullmatch(resolved_cached):
                    self._youtube_ids[target] = resolved_cached
            if kind == "youtube":
                known_channel = target if _CHANNEL_ID.fullmatch(target) else self._youtube_ids.get(target)
                if known_channel and known_channel in polled_youtube_channels:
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
                backoff_until = (
                    current + timedelta(seconds=exc.retry_after_seconds)
                    if exc.retry_after_seconds
                    else current + timedelta(seconds=_MIN_BACKOFF_SECONDS)
                )
                self._store.mark_activity_watch(
                    watch["id"], error=str(exc), backoff_until=backoff_until, now=current
                )
                continue
            except Exception as exc:
                if kind == "youtube":
                    prior_errors = int(watch.get("error_count") or 0)
                    wait_seconds, message = _compute_youtube_backoff(exc, prior_errors)
                    self._store.mark_activity_watch(
                        watch["id"],
                        error=message,
                        backoff_until=current + timedelta(seconds=wait_seconds),
                        now=current,
                    )
                else:
                    hint = "Check the signed-in Telegram account and access to this peer."
                    self._store.mark_activity_watch(
                        watch["id"],
                        error=f"{type(exc).__name__}. {hint}",
                        backoff_until=current + timedelta(seconds=_MIN_BACKOFF_SECONDS),
                        now=current,
                    )
                continue

            dedup_scope: str | None = None
            if kind == "youtube":
                resolved_id = (
                    target if _CHANNEL_ID.fullmatch(target) else self._youtube_ids.get(target)
                )
                if resolved_id:
                    polled_youtube_channels.add(resolved_id)
                    dedup_scope = f"youtube:{resolved_id}"
                    if resolved_id != watch.get("resolved_channel_id"):
                        self._store.set_activity_watch_resolved_id(watch["id"], resolved_id)
                if not watch.get("baseline_at"):
                    # Seed only uploads published before watch creation; still
                    # deliver uploads published at/after watch creation exactly once.
                    try:
                        created_dt = datetime.fromisoformat(str(watch["created_at"]).replace("Z", "+00:00"))
                        if created_dt.tzinfo is None:
                            created_dt = created_dt.replace(tzinfo=timezone.utc)
                    except (KeyError, ValueError):
                        created_dt = current
                    older_ids = [
                        event.event_id
                        for event in activities
                        if event.published_at.astimezone(timezone.utc) < created_dt.astimezone(timezone.utc)
                    ]
                    self._store.baseline_activity_watch(
                        watch["id"], older_ids, now=current, dedup_scope=dedup_scope
                    )

            for event in sorted(activities, key=lambda item: (item.published_at.timestamp(), item.event_id)):
                if self._stop.is_set():
                    return
                notification = self._store.record_activity_notification(
                    watch["id"],
                    event.event_id,
                    event.published_at,
                    event.title,
                    event.body,
                    now=current,
                    dedup_scope=dedup_scope,
                )
                if notification is not None:
                    self._on_notification(notification)
            self._store.mark_activity_watch(watch["id"], now=current)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception:
                logger.exception("Personal activity watch tick failed")
            self._stop.wait(self._interval)
