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
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any, Callable
from urllib.parse import parse_qs, unquote, urlsplit

import httpx
from defusedxml import ElementTree

from igris.tasks.notification_bridge import (
    _GENERIC_COUNT_RE,
    _GENERIC_HIDDEN_TITLES,
    INSTAGRAM_KIND,
    WHATSAPP_KIND,
    _sanitize_sender_label,
)
from igris.tasks.store import TaskStore
from igris.tasks.telegram_account import TelegramAccountError, fetch_telegram_activity

logger = logging.getLogger(__name__)

_CHANNEL_ID = re.compile(r"UC[A-Za-z0-9_-]{22}\Z")
_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}\Z")
_YOUTUBE_HANDLE = re.compile(r"@[\w.-]{3,30}\Z")
_TELEGRAM_HANDLE = re.compile(r"@?[A-Za-z](?:[A-Za-z0-9]|_(?!_)){2,30}[A-Za-z0-9]\Z")
_ATOM = "{http://www.w3.org/2005/Atom}"
_YT = "{http://www.youtube.com/xml/schemas/2015}"
_YOUTUBE_FEED_URL = "https://www.youtube.com/feeds/videos.xml"
_RESPONSE_LIMIT = 1_048_576
_HTML_RESPONSE_LIMIT = 4_194_304
_MIN_BACKOFF_SECONDS = 60
_MAX_BACKOFF_SECONDS = 3600
_MAX_RETRY_AFTER_SECONDS = 21600
_PERMANENT_BACKOFF_SECONDS = 900
_PUSH_ONLY_KINDS = frozenset({WHATSAPP_KIND, INSTAGRAM_KIND})
_AMBIGUOUS_SENDER_LABELS = frozenset(
    {
        "someone",
        "anyone",
        "somebody",
        "anybody",
        "everyone",
        "all",
        "me",
        "mine",
        "my messages",
        "my dms",
        "my chats",
        "messages",
        "dms",
        "chats",
        "contact",
        "user",
        "person",
    }
)
_OWN_CHANNEL_PHRASES = frozenset(
    {
        "",
        "me",
        "mine",
        "own",
        "my account",
        "my channel",
        "my youtube",
        "my youtube channel",
    }
)
_ALL_SUBSCRIPTIONS_PHRASES = frozenset(
    {
        "all subscriptions",
        "subscriptions",
        "my subscriptions",
        "all my subscriptions",
        "youtube subscriptions",
        "all youtube subscriptions",
    }
)
YOUTUBE_SUBSCRIPTIONS_COVERAGE = (
    "Igris polls only explicitly imported public YouTube channels via public Atom "
    "feeds "
    "(no Data API key and no account cookies). Private/hidden/deleted channels and "
    "channels you subscribe to after import are not synced automatically."
)
POLL_WATCH_KINDS = ("youtube", "telegram_channel", "telegram_sender")
WATCH_KINDS = (
    "youtube",
    "telegram_channel",
    "telegram_sender",
    WHATSAPP_KIND,
    INSTAGRAM_KIND,
)


@dataclass(frozen=True)
class Activity:
    event_id: str
    published_at: datetime
    title: str
    body: str
    channel_name: str = ""


def normalize_watch(kind: str, target: str) -> str:
    "Accept a provider identity, supported channel/profile URL, or exact sender label."
    if kind not in WATCH_KINDS:
        raise ValueError(
            (
                "Choose youtube, telegram_channel, telegram_sender, whatsapp_sender, "
                "or instagram_sender."
            )
        )
    target = target.strip()
    if kind in _PUSH_ONLY_KINDS:
        sender = _sanitize_sender_label(target)
        norm = sender.casefold()
        if (
            not sender
            or norm in _GENERIC_HIDDEN_TITLES
            or norm in _AMBIGUOUS_SENDER_LABELS
            or _GENERIC_COUNT_RE.fullmatch(norm)
        ):
            app = "WhatsApp" if kind == WHATSAPP_KIND else "Instagram"
            raise ValueError(
                (
                    "Provide the exact "
                    f"{app}"
                    " sender display name as shown in Windows notifications."
                )
            )
        return sender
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
    if target.lower() not in {
        "joinchat",
        "addstickers",
        "share",
    } and _TELEGRAM_HANDLE.fullmatch(target):
        return "@" + target.lstrip("@").lower()
    raise ValueError(
        "Provide a Telegram @username, profile/channel link, or numeric peer ID."
    )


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


async def _get_public_resource(
    client: httpx.AsyncClient, url: str, **kwargs: Any
) -> bytes:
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
    entries, invalid = _parse_youtube_subscription_entries(raw_text)
    return [target for target, _ in entries], invalid


def _parse_youtube_subscription_entries(
    raw_text: str,
) -> tuple[list[tuple[str, str]], int]:
    text = (raw_text or "").lstrip("\ufeff").strip()
    if not text:
        return [], 0

    candidates: list[tuple[str, str]] = []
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
                    candidates.append(
                        (
                            cid,
                            outline.attrib.get("title")
                            or outline.attrib.get("text")
                            or "",
                        )
                    )
                    continue
            invalid += 1
    elif re.match(
        r"^(?:channel\s+id|channel\s+url|channel\s+title)\s*,", text, re.IGNORECASE
    ):
        reader = csv.DictReader(io.StringIO(text))
        for row in reader:
            norm_row = {
                str(k or "").strip().casefold(): str(v or "").strip()
                for k, v in row.items()
            }
            cid = norm_row.get("channel id") or norm_row.get("channel url") or ""
            if cid:
                candidates.append((cid, norm_row.get("channel title", "")))
            elif any(norm_row.values()):
                invalid += 1
    else:
        for line in re.split(r"[\r\n,;]+", text):
            entry = line.strip()
            if not entry or entry.startswith("#"):
                continue
            candidates.append((entry, ""))

    seen: set[str] = set()
    normalized: list[tuple[str, str]] = []
    for candidate, label in candidates:
        try:
            item = normalize_watch("youtube", candidate)
        except ValueError:
            invalid += 1
            continue
        if item not in seen:
            seen.add(item)
            normalized.append((item, label))
    return normalized, invalid


def import_youtube_subscriptions(store: TaskStore, raw_text: str) -> dict[str, Any]:
    """Import public YouTube subscriptions without duplicating or unpausing
    existingwatches.
    """
    targets, invalid = _parse_youtube_subscription_entries(raw_text)
    existing_ids = {
        w["id"] for w in store.list_activity_watches() if w["kind"] == "youtube"
    }
    imported: list[dict[str, Any]] = []
    skipped = 0
    for target, label in targets:
        watch = store.add_activity_watch("youtube", target, label=label)
        if watch["id"] in existing_ids:
            skipped += 1
            continue
        existing_ids.add(watch["id"])
        imported.append(watch)
    return {
        "imported": len(imported),
        "skipped": skipped,
        "invalid": invalid,
        "watches": imported,
        "coverage": YOUTUBE_SUBSCRIPTIONS_COVERAGE,
    }


def _strip_wrapping_quotes(raw: str) -> str:
    text = raw.strip().strip(".,;!?")
    if len(text) >= 2 and (
        (text[0] == '"' and text[-1] == '"') or (text[0] == "'" and text[-1] == "'")
    ):
        text = text[1:-1].strip()
    return text


def _extract_telegram_candidate(text: str) -> str:
    url_match = re.search(
        r"https://(?:t|telegram)\.me/[^\s<>\"')]+", text, flags=re.IGNORECASE
    )
    if url_match:
        return url_match.group(0).rstrip(".,;!?")
    chan_id_match = re.search(r"(?<![\w-])(-100[1-9][0-9]{0,18})\b", text)
    if chan_id_match:
        return chan_id_match.group(1)
    handle_match = re.search(
        r"(?<![\w.])(@[A-Za-z](?:[A-Za-z0-9]|_(?!_)){2,30}[A-Za-z0-9])\b", text
    )
    if handle_match:
        return handle_match.group(1)
    num_match = re.search(r"\b([1-9][0-9]{4,18})\b", text)
    if num_match:
        return num_match.group(1)
    return ""


def _parse_target_action(
    stripped: str, verb: str, action_prefix: str
) -> dict[str, Any] | None:
    """Parse pause/resume/stop watch commands targeting a specific channel or sender."""
    # Explicit app-qualified remove/pause/resume: e.g. "pause whatsapp watch for Alice
    # Example"
    app_watch = re.fullmatch(
        rf"(?:{verb})\s+(youtube|telegram(?:\s+(?:channel|sender))?|whatsapp|instagram)\s+watch\s+(?:for\s+)?(.+?)[?.!]*",
        stripped,
        flags=re.IGNORECASE,
    )
    if app_watch:
        app_token = " ".join(app_watch.group(1).casefold().split())
        raw_target = _strip_wrapping_quotes(app_watch.group(2))
        if raw_target.casefold() in {"my", "the", "all", "watch", "channel", "sender"}:
            return None
        if app_token == "youtube":
            try:
                return {
                    "action": f"{action_prefix}_target",
                    "watch_kind": "youtube",
                    "target": normalize_watch("youtube", raw_target),
                }
            except ValueError:
                return None
        if app_token.startswith("telegram"):
            kinds = (
                ["telegram_channel"]
                if "channel" in app_token
                else ["telegram_sender"]
                if "sender" in app_token
                else ["telegram_channel", "telegram_sender"]
            )
            try:
                out: dict[str, Any] = {
                    "action": f"{action_prefix}_target",
                    "watch_kind": kinds[0],
                    "target": normalize_watch(kinds[0], raw_target),
                }
                if len(kinds) > 1:
                    out["watch_kinds"] = kinds
                return out
            except ValueError:
                return None
        push_kind = WHATSAPP_KIND if app_token == "whatsapp" else INSTAGRAM_KIND
        try:
            return {
                "action": f"{action_prefix}_target",
                "watch_kind": push_kind,
                "target": normalize_watch(push_kind, raw_target),
            }
        except ValueError:
            return None

    # App-suffixed phrasing: e.g. "pause watching Alice Example on WhatsApp"
    on_app = re.fullmatch(
        rf"(?:{verb})\s+watching\s+(.+?)\s+on\s+(youtube|telegram|whatsapp|instagram)[?.!]*",
        stripped,
        flags=re.IGNORECASE,
    )
    if on_app:
        raw_target = _strip_wrapping_quotes(on_app.group(1))
        app_token = on_app.group(2).casefold()
        if raw_target.casefold() in {"my", "the", "all", "channel", "sender"}:
            return None
        if app_token == "youtube":
            try:
                return {
                    "action": f"{action_prefix}_target",
                    "watch_kind": "youtube",
                    "target": normalize_watch("youtube", raw_target),
                }
            except ValueError:
                return None
        if app_token == "telegram":
            kinds = ["telegram_channel", "telegram_sender"]
            try:
                return {
                    "action": f"{action_prefix}_target",
                    "watch_kind": kinds[0],
                    "watch_kinds": kinds,
                    "target": normalize_watch(kinds[0], raw_target),
                }
            except ValueError:
                return None
        push_kind = WHATSAPP_KIND if app_token == "whatsapp" else INSTAGRAM_KIND
        try:
            return {
                "action": f"{action_prefix}_target",
                "watch_kind": push_kind,
                "target": normalize_watch(push_kind, raw_target),
            }
        except ValueError:
            return None

    return None


def _extract_push_sender(stripped: str, app_name: str) -> str:
    app_re = re.escape(app_name)
    patterns = (
        rf"(?:when|if)\s+(.+?)\s+(?:messages?|sends?(?:\s+(?:me\s+)?a\s+message)?|texts?|dms?|writes?)(?:\s+me)?(?:\s+(?:in|on)\s+(?:my\s+)?{app_re}(?:\s+inbox)?)?",
        rf"(?:add|create|set)\s+(?:an?\s+)?{app_re}\s+(?:sender\s+)?(?:activity\s+)?watch\s+(?:for\s+)?(.+?)$",
        rf"\bwatch\s+(.+?)\s+on\s+{app_re}(?:\s+for\s+(?:new\s+)?(?:messages?|dms?))?$",
    )
    for pattern in patterns:
        match = re.search(pattern, stripped, flags=re.IGNORECASE)
        if not match:
            continue
        candidate = _strip_wrapping_quotes(match.group(1))
        candidate = re.sub(
            rf"^(?:on|in)\s+{app_re}[,:\s]+", "", candidate, flags=re.IGNORECASE
        ).strip()
        candidate = re.sub(
            r"^(?:sender|contact|user|from)\s+", "", candidate, flags=re.IGNORECASE
        ).strip()
        candidate = re.sub(
            r"\s+(?:on|in)\s+(?:my\s+)?(?:whatsapp|instagram)(?:\s+inbox)?$",
            "",
            candidate,
            flags=re.IGNORECASE,
        ).strip()
        candidate = _strip_wrapping_quotes(candidate)
        if candidate:
            return candidate
    return ""


def parse_watch_request(text: str) -> dict[str, Any] | None:
    """Deterministically parse plain natural-language watch add/list/pause/resume/remove
    requests.
    """
    cleaned = " ".join((text or "").strip().split())
    if not cleaned:
        return None
    stripped = re.sub(
        r"^(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    stripped = re.sub(
        r"^(?:please|kindly|(?:can|could|would)\s+you)\s+",
        "",
        stripped,
        flags=re.IGNORECASE,
    ).strip()

    if re.fullmatch(
        r"(?:list|show|view)(?:\s+all)?(?:\s+my)?(?:\s+(?:youtube|telegram|whatsapp|instagram|activity|tracking))?\s+(?:watches|tracking(?:\s+targets)?)[?.!]*",
        stripped,
        flags=re.IGNORECASE,
    ):
        return {"action": "watch_list"}

    pause_id = re.fullmatch(
        r"(pause|resume|unpause)(?:\s+(?:the|my))?(?:\s+(?:youtube|telegram|whatsapp|instagram|activity))?\s+watch\s+([a-f0-9]{6,32})[?.!]*",
        stripped,
        flags=re.IGNORECASE,
    )
    if pause_id:
        op = (
            "watch_pause" if pause_id.group(1).casefold() == "pause" else "watch_resume"
        )
        return {"action": op, "watch_id": pause_id.group(2)}

    remove_id = re.fullmatch(
        r"(?:remove|delete|stop|cancel)(?:\s+(?:the|my))?(?:\s+activity)?\s+watch\s+([a-f0-9]{6,32})[?.!]*",
        stripped,
        flags=re.IGNORECASE,
    )
    if remove_id:
        return {"action": "watch_remove", "watch_id": remove_id.group(1)}

    for verb_re, action_prefix in (
        (r"pause", "watch_pause"),
        (r"resume|unpause", "watch_resume"),
        (r"stop|remove|delete|cancel", "watch_remove"),
    ):
        targeted = _parse_target_action(stripped, verb_re, action_prefix)
        if targeted is not None:
            return targeted

    bare_pause_resume = re.fullmatch(
        r"(pause|resume|unpause)\s+watching\s+(\S+)[?.!]*",
        stripped,
        flags=re.IGNORECASE,
    )
    if bare_pause_resume:
        op = (
            "watch_pause_target"
            if bare_pause_resume.group(1).casefold() == "pause"
            else "watch_resume_target"
        )
        raw_target = _strip_wrapping_quotes(bare_pause_resume.group(2))
        if raw_target.casefold() in {
            "youtube",
            "telegram",
            "whatsapp",
            "instagram",
            "my",
            "the",
            "watch",
            "all",
        }:
            return None
        try:
            if (
                "t.me/" in raw_target.casefold()
                or "telegram.me/" in raw_target.casefold()
            ):
                return {
                    "action": op,
                    "watch_kind": "telegram_channel",
                    "watch_kinds": ["telegram_channel", "telegram_sender"],
                    "target": normalize_watch("telegram_channel", raw_target),
                }
            return {
                "action": op,
                "watch_kind": "youtube",
                "target": normalize_watch("youtube", raw_target),
            }
        except ValueError:
            return None

    stop_yt = re.search(
        r"^(?:stop\s+watching|unwatch|remove\s+youtube\s+watch\s+(?:for\s+)?)\s*(\S+)[?.!]*$",
        stripped,
        flags=re.IGNORECASE,
    )
    if stop_yt:
        raw_target = _strip_wrapping_quotes(stop_yt.group(1))
        if raw_target.casefold() in {
            "youtube",
            "telegram",
            "whatsapp",
            "instagram",
            "my",
            "the",
            "watch",
            "all",
        }:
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

    if stripped.endswith("?"):
        return None

    is_watch_intent = bool(
        re.search(
            r"^(?:(?:please|kindly)\s+)?(?:notify|alert|ping|tell|let|update)\s+me\b"
            r"|\bon\s+telegram\b.*\b(?:notify|alert|ping|tell|let|update)\s+me\b"
            r"|\b(?:add|create|set)\s+(?:an?\s+)?(?:(?:youtube|telegram|whatsapp|instagram)(?:\s+(?:channel|sender))?\s+)?(?:activity\s+)?watch\b"
            r"|\bwatch\s+(?:@[\w.-]{3,30}|https://(?:www\.|m\.)?youtube\.com/|https://(?:t|telegram)\.me/|UC[A-Za-z0-9_-]{22}|my\s+(?:youtube\s+)?(?:account|channel|subscriptions)\b|all\s+(?:my\s+)?(?:youtube\s+)?subscriptions\b)"
            r"|\bwatch\s+.+\s+on\s+(?:telegram|whatsapp|instagram)\b",
            stripped,
            flags=re.IGNORECASE,
        )
    )
    if not is_watch_intent:
        return None

    mentions_youtube = bool(
        re.search(
            r"\byoutube\b|youtu\.be|youtube\.com|\buploads?\b|\bsubscriptions?\b",
            stripped,
            flags=re.IGNORECASE,
        )
    )
    mentions_telegram = bool(
        re.search(
            r"\btelegram\b|https://(?:t|telegram)\.me/", stripped, flags=re.IGNORECASE
        )
    )
    mentions_whatsapp = bool(re.search(r"\bwhatsapp\b", stripped, flags=re.IGNORECASE))
    mentions_instagram = bool(
        re.search(r"\binstagram\b", stripped, flags=re.IGNORECASE)
    )

    source_count = sum(
        (mentions_youtube, mentions_telegram, mentions_whatsapp, mentions_instagram)
    )
    if source_count != 1:
        return None

    if mentions_telegram:
        candidate = _extract_telegram_candidate(stripped)
        if not candidate:
            return {"action": "watch_clarify", "watch_kind": "telegram"}
        is_channel_cue = bool(
            re.search(r"\b(?:posts?|channel)\b", stripped, flags=re.IGNORECASE)
            or candidate.startswith("-100")
            or "t.me/s/" in candidate.casefold()
            or "telegram.me/s/" in candidate.casefold()
        )
        is_sender_cue = bool(
            re.search(
                r"\b(?:messages?|dms?|texts?|inbox|sender|direct\s+messages?)\b",
                stripped,
                flags=re.IGNORECASE,
            )
            and not candidate.startswith("-100")
        )
        if is_channel_cue and not is_sender_cue:
            tg_kind = "telegram_channel"
        elif is_sender_cue and not is_channel_cue:
            tg_kind = "telegram_sender"
        else:
            return {"action": "watch_clarify", "watch_kind": "telegram"}
        try:
            return {
                "action": "watch_add",
                "watch_kind": tg_kind,
                "target": normalize_watch(tg_kind, candidate),
            }
        except ValueError:
            return {"action": "watch_clarify", "watch_kind": tg_kind}

    if mentions_whatsapp:
        candidate = _extract_push_sender(stripped, "whatsapp")
        if not candidate:
            return {"action": "watch_clarify", "watch_kind": WHATSAPP_KIND}
        try:
            return {
                "action": "watch_add",
                "watch_kind": WHATSAPP_KIND,
                "target": normalize_watch(WHATSAPP_KIND, candidate),
            }
        except ValueError:
            return {"action": "watch_clarify", "watch_kind": WHATSAPP_KIND}

    if mentions_instagram:
        candidate = _extract_push_sender(stripped, "instagram")
        if not candidate:
            return {"action": "watch_clarify", "watch_kind": INSTAGRAM_KIND}
        try:
            return {
                "action": "watch_add",
                "watch_kind": INSTAGRAM_KIND,
                "target": normalize_watch(INSTAGRAM_KIND, candidate),
            }
        except ValueError:
            return {"action": "watch_clarify", "watch_kind": INSTAGRAM_KIND}

    if re.search(
        r"\b(?:all\s+(?:my\s+)?)?(?:youtube\s+)?subscriptions\b",
        stripped,
        flags=re.IGNORECASE,
    ):
        return {
            "action": "watch_add",
            "watch_kind": "youtube",
            "target": "all subscriptions",
        }

    url_match = re.search(
        r"https://(?:www\.|m\.)?youtube\.com/[^\s<>\"')]+",
        stripped,
        flags=re.IGNORECASE,
    )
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

    if re.search(
        r"\bmy\s+(?:account|channel|youtube(?:\s+(?:account|channel))?)\b",
        stripped,
        flags=re.IGNORECASE,
    ):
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
    author = feed.findtext(f"{_ATOM}author/{_ATOM}name") or ""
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
        channel_name = entry.findtext(f"{_ATOM}author/{_ATOM}name") or author
        output.append(
            Activity(
                video_id,
                published,
                "New YouTube video",
                f"{title}\n{link}",
                channel_name,
            )
        )
    return output


def _parse_retry_after(header_value: str | None) -> int | None:
    if not header_value:
        return None
    raw = header_value.strip()
    try:
        if raw.isascii() and raw.isdigit():
            seconds = int(raw)
        else:
            expires = parsedate_to_datetime(raw)
            if expires.utcoffset() is None:
                return None
            seconds = int((expires - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return None
    return max(_MIN_BACKOFF_SECONDS, min(seconds, _MAX_RETRY_AFTER_SECONDS))


def _compute_youtube_backoff(
    exc: BaseException, prior_error_count: int
) -> tuple[int, str]:
    next_count = max(0, prior_error_count) + 1
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        retry_after = _parse_retry_after(exc.response.headers.get("Retry-After"))
        if status == 429:
            wait = retry_after or min(
                _MIN_BACKOFF_SECONDS * (2 ** min(next_count, 6)), _MAX_BACKOFF_SECONDS
            )
            return (
                wait,
                f"YouTube rate-limited polling (HTTP 429). Retrying after {wait}s.",
            )
        if 500 <= status <= 599:
            wait = retry_after or min(
                _MIN_BACKOFF_SECONDS * (2 ** min(next_count, 6)), _MAX_BACKOFF_SECONDS
            )
            return (
                wait,
                (
                    "YouTube feed temporarily unavailable (HTTP "
                    f"{status}"
                    "). Retrying after "
                    f"{wait}"
                    "s."
                ),
            )
        if status == 404:
            return (
                _PERMANENT_BACKOFF_SECONDS,
                (
                    "YouTube channel or feed was not found (HTTP 404). Verify the "
                    "channel ID or @handle."
                ),
            )
        return (
            _PERMANENT_BACKOFF_SECONDS,
            f"YouTube feed rejected the request (HTTP {status}).",
        )
    if isinstance(exc, (httpx.TimeoutException, asyncio.TimeoutError)):
        wait = min(
            _MIN_BACKOFF_SECONDS * (2 ** min(next_count, 6)), _MAX_BACKOFF_SECONDS
        )
        return wait, f"YouTube feed timed out. Retrying after {wait}s."
    if isinstance(exc, httpx.RequestError):
        wait = min(
            _MIN_BACKOFF_SECONDS * (2 ** min(next_count, 6)), _MAX_BACKOFF_SECONDS
        )
        return (
            wait,
            (
                "YouTube connection failed ("
                f"{type(exc).__name__}"
                "). Retrying after "
                f"{wait}"
                "s."
            ),
        )
    return (
        _PERMANENT_BACKOFF_SECONDS,
        f"{type(exc).__name__}. Check the YouTube channel ID and connection.",
    )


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
    async with httpx.AsyncClient(
        timeout=8, follow_redirects=False, headers=headers
    ) as client:
        channel = resolved.get(target, target)
        if not _CHANNEL_ID.fullmatch(channel):
            channel = resolved[target] = await _resolve_handle_channel_id(
                client, target
            )
        try:
            feed = await _get_public_resource(
                client, _YOUTUBE_FEED_URL, params={"channel_id": channel}
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 503 or _parse_retry_after(
                exc.response.headers.get("Retry-After")
            ):
                raise
            try:
                # A channel's public uploads playlist uses the same ID with a UU prefix.
                feed = await _get_public_resource(
                    client,
                    _YOUTUBE_FEED_URL,
                    params={"playlist_id": "UU" + channel[2:]},
                )
                return parse_youtube_activity(feed, channel)
            except httpx.HTTPStatusError as alternate:
                if alternate.response.status_code == 429 or _parse_retry_after(
                    alternate.response.headers.get("Retry-After")
                ):
                    raise
                raise exc from None
            except (httpx.RequestError, ValueError, ElementTree.ParseError):
                raise exc from None
    return parse_youtube_activity(feed, channel)


async def _telegram_activity(kind: str, target: str) -> list[Activity]:
    items = await fetch_telegram_activity(kind, target)
    title = (
        "New Telegram message"
        if kind == "telegram_sender"
        else "New Telegram channel post"
    )
    label = "From" if kind == "telegram_sender" else "Channel"
    activities = []
    for event_id, published_at, url in items:
        body = f"{label} {target}"
        if kind == "telegram_channel" and re.fullmatch(
            r"https://t\.me/[A-Za-z0-9_]+/[0-9]+", url or ""
        ):
            body += f"\n{url}"
        activities.append(Activity(str(event_id), published_at, title, body))
    return activities


class ActivityWatchService:
    """Poll outside the reminder thread and notify only after durable deduplication."""

    def __init__(
        self,
        store: TaskStore,
        on_notification: Callable[[dict[str, Any]], None],
        *,
        interval: float = 60,
        telegram_interval: float = 15,
    ) -> None:
        self._store = store
        self._on_notification = on_notification
        self._interval = interval
        self._telegram_interval = telegram_interval
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._youtube_ids: dict[str, str] = {}
        self._telegram_backoff_until = 0.0

    def start(self) -> None:
        if any(thread.is_alive() for thread in self._threads):
            return
        self._stop.clear()
        self._threads = [
            threading.Thread(
                target=self._loop,
                args=(source, interval),
                name=f"igris-watch-{source}",
                daemon=True,
            )
            for source, interval in (
                ("youtube", self._interval),
                ("telegram", self._telegram_interval),
            )
        ]
        for thread in self._threads:
            thread.start()

    def stop(self, timeout: float) -> bool:
        self._stop.set()
        deadline = time.monotonic() + timeout
        for thread in self._threads:
            thread.join(max(0, deadline - time.monotonic()))
        self._threads = [thread for thread in self._threads if thread.is_alive()]
        return not self._threads

    def run_once(
        self, *, now: datetime | None = None, source: str | None = None
    ) -> None:
        current = now or datetime.now(timezone.utc)
        polled_youtube_channels: set[str] = set()
        for watch in self._store.list_activity_watches():
            if self._stop.is_set():
                return
            if watch.get("paused"):
                continue
            kind, target = watch["kind"], watch["target"]
            if kind in _PUSH_ONLY_KINDS:
                continue
            if (
                source is not None
                and kind != source
                and not kind.startswith(f"{source}_")
            ):
                continue
            backoff_raw = watch.get("backoff_until")
            if backoff_raw:
                try:
                    backoff_dt = datetime.fromisoformat(
                        str(backoff_raw).replace("Z", "+00:00")
                    )
                    if backoff_dt.tzinfo is None:
                        backoff_dt = backoff_dt.replace(tzinfo=timezone.utc)
                    if current < backoff_dt:
                        continue
                except ValueError:
                    pass
            if kind != "youtube" and time.monotonic() < self._telegram_backoff_until:
                continue
            if (
                kind == "youtube"
                and watch.get("resolved_channel_id")
                and target not in self._youtube_ids
            ):
                resolved_cached = str(watch["resolved_channel_id"])
                if _CHANNEL_ID.fullmatch(resolved_cached):
                    self._youtube_ids[target] = resolved_cached
            if kind == "youtube":
                known_channel = (
                    target
                    if _CHANNEL_ID.fullmatch(target)
                    else self._youtube_ids.get(target)
                )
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
                current_watch = self._store.get_activity_watch(watch["id"])
                if current_watch is None or current_watch.get("paused"):
                    continue
                if exc.retry_after_seconds:
                    self._telegram_backoff_until = (
                        time.monotonic() + exc.retry_after_seconds
                    )
                backoff_until = (
                    current + timedelta(seconds=exc.retry_after_seconds)
                    if exc.retry_after_seconds
                    else current + timedelta(seconds=_MIN_BACKOFF_SECONDS)
                )
                self._store.mark_activity_watch(
                    watch["id"],
                    error=str(exc),
                    backoff_until=backoff_until,
                    now=current,
                )
                continue
            except Exception as exc:
                current_watch = self._store.get_activity_watch(watch["id"])
                if current_watch is None or current_watch.get("paused"):
                    continue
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
                    hint = (
                        "Check the signed-in Telegram account and access to this peer."
                    )
                    self._store.mark_activity_watch(
                        watch["id"],
                        error=f"{type(exc).__name__}. {hint}",
                        backoff_until=current + timedelta(seconds=_MIN_BACKOFF_SECONDS),
                        now=current,
                    )
                continue

            current_watch = self._store.get_activity_watch(watch["id"])
            if current_watch is None or current_watch.get("paused"):
                continue

            dedup_scope: str | None = None
            if kind == "youtube":
                resolved_id = (
                    target
                    if _CHANNEL_ID.fullmatch(target)
                    else self._youtube_ids.get(target)
                )
                if resolved_id:
                    polled_youtube_channels.add(resolved_id)
                    dedup_scope = f"youtube:{resolved_id}"
                    if resolved_id != watch.get("resolved_channel_id"):
                        self._store.set_activity_watch_resolved_id(
                            watch["id"], resolved_id
                        )
                if not watch.get("baseline_at"):
                    # Seed only uploads published before watch creation; still
                    # deliver uploads published at/after watch creation exactly once.
                    try:
                        created_dt = datetime.fromisoformat(
                            str(watch["created_at"]).replace("Z", "+00:00")
                        )
                        if created_dt.tzinfo is None:
                            created_dt = created_dt.replace(tzinfo=timezone.utc)
                    except (KeyError, ValueError):
                        created_dt = current
                    older_ids = [
                        event.event_id
                        for event in activities
                        if event.published_at.astimezone(timezone.utc)
                        < created_dt.astimezone(timezone.utc)
                    ]
                    self._store.baseline_activity_watch(
                        watch["id"], older_ids, now=current, dedup_scope=dedup_scope
                    )

            for event in sorted(
                activities,
                key=lambda item: (item.published_at.timestamp(), item.event_id),
            ):
                if self._stop.is_set():
                    return
                title = event.title
                if kind == "youtube":
                    channel_name = (
                        " ".join(event.channel_name.split())[:120]
                        or " ".join(str(current_watch.get("label") or "").split())[:120]
                        or target
                    )
                    title = f"YouTube · {channel_name}"
                notification = self._store.record_activity_notification(
                    watch["id"],
                    event.event_id,
                    event.published_at,
                    title,
                    event.body,
                    now=now,
                    dedup_scope=dedup_scope,
                )
                if notification is not None:
                    self._on_notification(notification)
            self._store.mark_activity_watch(watch["id"], now=current)

    def _loop(self, source: str, interval: float) -> None:
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                self.run_once(source=source)
            except Exception:
                logger.exception("Personal %s activity watch tick failed", source)
            self._stop.wait(max(1.0, interval - (time.monotonic() - started)))
