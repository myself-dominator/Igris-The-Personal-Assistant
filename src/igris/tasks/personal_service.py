"""Personal briefing, due-reminder scheduler, sensitivity gate, and
multi-channel delivery.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import smtplib
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from html import escape
from typing import Any, Callable, Dict, List, Optional, Tuple

from igris.security.scanner import PIIScanner, SecretScanner
from igris.tasks.store import IST, TaskStore, format_ist_datetime
from igris.tasks.windows_audio import windows_playback_is_idle
from igris.tools.approval_store import (
    TIER_HIGH,
    ApprovalStore,
    PendingAction,
)
from igris.tools.send_message_tool import _load_smtp_config

logger = logging.getLogger(__name__)

BRIEFING_HOURS_IST: Tuple[int, ...] = (13, 21)  # 1:00 PM and 9:00 PM IST
_BRIEFING_CATCHUP_MINUTES = 30
_UNACKNOWLEDGED_FOLLOWUP_MINUTES = 15
_VOICE_AUDIO_RETRY_SECONDS = 5.0
_AUDIO_LEASE_TTL_SECONDS = 45.0
_ORDINARY_DIGEST_THRESHOLD = 3
_ORDINARY_DIGEST_KINDS = frozenset({"activity", "app_update", "script_result"})
_VOICE_BACKLOG_SCAN_LIMIT = 500
_DIGEST_MAX_SOURCES = 5
_IDLE_CHECK_IN_INTERVAL = timedelta(hours=2)


def personal_preferences(store: TaskStore) -> Dict[str, Any]:
    return json.loads(store.get_state("personal_preferences", "{}") or "{}")


def speech_is_quiet(
    preferences: Dict[str, Any], now: Optional[datetime] = None
) -> bool:
    start, end = preferences.get("quiet_start"), preferences.get("quiet_end")
    if not start or not end:
        return False
    clock = (now or datetime.now(timezone.utc)).astimezone(IST).strftime("%H:%M")
    return start <= clock < end if start < end else clock >= start or clock < end


def _speech_item(source: str, text: str, *identity: Any) -> Dict[str, str]:
    key = hashlib.sha256(
        json.dumps([source, *identity], ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    return {"source": source, "text": text, "key": key}


def _update_is_muted(topics: list[str], source: str, text: str) -> bool:
    normalized = " ".join(text.casefold().split())
    return any(
        topic == source
        if topic in {"email", "calendar", "tasks"}
        else bool(re.search(rf"(?<!\w){re.escape(topic)}(?!\w)", normalized))
        for topic in topics
    )


_CONSEQUENTIAL_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    (
        "otp_or_verification_code",
        re.compile(
            (
                "\\b(?:otp|one[- "
                "]time\\s+pass(?:word|code)|verification\\s+code|2fa\\s+code)\\b"
            ),
            re.IGNORECASE,
        ),
    ),
    (
        "password_or_credential",
        re.compile(
            r"\b(?:password\s+reset|reset\s+your\s+password|client_secret|refresh_token|access_token|private\s+key|app\s+password)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "financial_or_payment",
        re.compile(
            r"\b(?:wire\s+transfer|bank\s+account|routing\s+number|cvv|card\s+number|credit\s+card|debit\s+card|ifsc|upi\s+pin|swift\s+code|tax\s+return|invoice\s+overdue)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "identity_document",
        re.compile(
            r"\b(?:aadhaar|pan\s+card|passport\s+number|social\s+security|ssn)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "legal_or_medical",
        re.compile(
            "\\b(?:confidential|attorney[- "
            "]client|subpoena|medical\\s+record|diagnosis|lab\\s+result|prescription)"
            "\\b",
            re.IGNORECASE,
        ),
    ),
)

# SSE subscriber registry (mirrors workbench_sync pattern)
_EVENT_LOCK = threading.Lock()
_EVENT_SUBSCRIBERS: set[Tuple[asyncio.AbstractEventLoop, asyncio.Queue[str]]] = set()


def subscribe_task_events(loop: asyncio.AbstractEventLoop) -> asyncio.Queue[str]:
    queue: asyncio.Queue[str] = asyncio.Queue(maxsize=64)
    with _EVENT_LOCK:
        _EVENT_SUBSCRIBERS.add((loop, queue))
    return queue


def unsubscribe_task_events(
    loop: asyncio.AbstractEventLoop, queue: asyncio.Queue[str]
) -> None:
    with _EVENT_LOCK:
        _EVENT_SUBSCRIBERS.discard((loop, queue))


def broadcast_task_event(event_name: str, payload: Dict[str, Any]) -> None:
    message = f"event: {event_name}\ndata: {json.dumps(payload)}\n\n"
    with _EVENT_LOCK:
        subscribers = list(_EVENT_SUBSCRIBERS)
    for loop, queue in subscribers:
        try:

            def _push(q: asyncio.Queue[str] = queue, msg: str = message) -> None:
                if q.full():
                    try:
                        q.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                q.put_nowait(msg)

            loop.call_soon_threadsafe(_push)
        except RuntimeError:
            unsubscribe_task_events(loop, queue)


def assess_outbound_sensitivity(
    text: str,
    *,
    allowed_emails: Optional[set[str]] = None,
) -> Tuple[bool, List[str]]:
    """Detect secrets, third-party PII, or consequential content in outbound text."""
    if not text:
        return False, []
    reasons: List[str] = []
    allowed = {e.strip().lower() for e in (allowed_emails or set()) if e.strip()}

    for scanner in (SecretScanner(), PIIScanner()):
        res = scanner.scan(text)
        for finding in res.findings:
            # Allow the user's own configured email address in From/To context if
            # present.
            if (
                finding.rule_name == "email"
                and finding.matched_text.strip().lower() in allowed
            ):
                continue
            label = f"{finding.scanner_name}:{finding.rule_name}"
            if label not in reasons:
                reasons.append(label)

    for label, pattern in _CONSEQUENTIAL_PATTERNS:
        if pattern.search(text) and label not in reasons:
            reasons.append(label)

    return bool(reasons), reasons


def send_windows_toast(
    title: str, body: str, *, dedup_key: str = "", notification_id: str = ""
) -> Dict[str, Any]:
    """Deliver a silent native banner on the supported operating systems."""
    if sys.platform == "linux":
        from igris.functions.linux_notifications import send_linux_notification

        return send_linux_notification(title, body)
    from igris.functions.windows_toast import send_native_toast

    return send_native_toast(
        title, body, dedup_key=dedup_key, notification_id=notification_id
    )


def send_self_email(
    subject: str,
    body: str,
    *,
    smtp_cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Send an email strictly to the user's own configured email address."""
    cfg = smtp_cfg if smtp_cfg is not None else _load_smtp_config()
    own_email = str(cfg.get("email") or "").strip()
    password = str(cfg.get("password") or "")
    host = str(cfg.get("host") or "").strip()
    port = int(cfg.get("port") or 587)
    if not (own_email and password and host):
        return {"enabled": False, "status": "not_configured"}

    msg = EmailMessage()
    msg["From"] = own_email
    msg["To"] = own_email
    msg["Subject"] = subject
    msg.set_content(body)
    if subject.startswith("Igris: Briefing"):
        msg.add_alternative(_briefing_html(body), subtype="html")

    with smtplib.SMTP(host, port, timeout=25) as server:
        server.ehlo()
        server.starttls()
        server.ehlo()
        server.login(own_email, password)
        server.send_message(msg)
    return {"enabled": True, "status": "sent"}


def _briefing_html(body: str) -> str:
    """Style the same approved briefing text for email clients."""
    heading, *sections = body.strip().split("\n\n")
    cards = []
    for section in sections:
        label, *lines = section.splitlines()
        rows = "".join(
            f'<li style="margin:0 0 5px">{escape(line.removeprefix("- "))}</li>'
            for line in lines
        )
        cards.append(
            '<div style="margin:12px 0;padding:12px 16px;border:1px solid '
            '#cbd5e1;border-radius:8px">'
            f'<h2 style="margin:0;font-size:15px;color:#0f172a">{escape(label)}</h2>'
            f'<ul style="margin:8px 0 0;padding-left:20px">{rows}</ul></div>'
        )
    return (
        '<div style="max-width:600px;margin:auto;padding:16px;color:#334155;'
        'background:#ffffff;font:14px/1.5 Arial,sans-serif">'
        '<h1 style="margin:0 0 12px;color:#0f172a;font-size:'
        f'21px">{escape(heading)}</h1>' + "".join(cards) + "</div>"
    )


def execute_approved_outbound_email(
    action: PendingAction,
    *,
    email_fn: Callable[[str, str], Dict[str, Any]] = send_self_email,
) -> Dict[str, Any]:
    """Send a previously approved outbound email payload strictly to own address."""
    subject = str(action.payload.get("subject") or "Igris Notification")
    body = str(action.payload.get("body") or "")
    return email_fn(subject, body)


_YOUTUBE_HOSTS = frozenset({"www.youtube.com", "youtube.com", "m.youtube.com"})
_TELEGRAM_HOSTS = frozenset({"t.me", "telegram.me"})
_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
_HANDLE_RE = re.compile(r"^@[A-Za-z0-9._-]{3,30}$")
_TG_USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
_TG_RESERVED_PATHS = frozenset(
    {
        "login",
        "auth",
        "logout",
        "joinchat",
        "addlist",
        "addstickers",
        "addemoji",
        "addtheme",
        "share",
        "proxy",
        "socks",
        "iv",
        "confirmphone",
        "setlanguage",
        "contact",
        "c",
    }
)
_BLOCKED_SOURCE_PATH_SEGMENTS = frozenset(
    {
        "redirect",
        "auth",
        "oauth",
        "oauth2",
        "login",
        "signin",
        "signup",
        "logout",
        "accounts",
        "account",
        "consent",
        "attribution_link",
        "verify",
        "share",
    }
)
_BLOCKED_SOURCE_QUERY_KEYS = frozenset(
    {
        "redirect",
        "redirect_uri",
        "redirect_url",
        "url",
        "u",
        "next",
        "continue",
        "return",
        "return_to",
        "goto",
        "dest",
        "destination",
        "target",
        "q",
        "token",
        "code",
        "auth",
    }
)

_BRIEFING_TONE_PREVIEWS: Dict[str, str] = {
    "brief": "1 PM briefing: 2 unread emails, 1 event at 3 PM, 2 tasks due.",
    "conversational": (
        "Here's what's new for your 1 PM briefing: two unread emails, "
        "one calendar event at 3 PM, and two tasks still open."
    ),
    "formal": (
        "Here are your recent updates for 1:00 PM IST. You have two unread "
        "inbox emails, one scheduled event at 3:00 PM IST, and two active tasks."
    ),
}


def briefing_tone_preview(tone: Optional[str]) -> str:
    """Return a static synthetic sample phrasing for the selected briefing tone."""
    cleaned = (tone or "").strip().lower()
    return _BRIEFING_TONE_PREVIEWS.get(
        cleaned,
        "1:00 PM IST briefing: 2 unread inbox emails, 1 upcoming event, 2 tasks.",
    )


def validate_notification_source_url(raw_url: str) -> Optional[str]:
    """Allow only actual watched YouTube or Telegram HTTPS links without custom ports
    or redirect/auth paths or query keys.
    """
    from urllib.parse import parse_qs, urlsplit

    candidate = (raw_url or "").strip().rstrip(".,;!?)")
    if not candidate or any(ord(ch) < 32 or ord(ch) == 127 for ch in candidate):
        return None
    authority_match = re.match(r"^https://([^/?#]+)", candidate, re.IGNORECASE)
    if not authority_match:
        return None
    authority = authority_match.group(1)
    if "@" in authority or ":" in authority:
        return None
    try:
        parsed = urlsplit(candidate)
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme != "https" or port is not None or parsed.username:
        return None
    if parsed.password:
        return None
    segments = [part.strip().lower() for part in parsed.path.split("/") if part.strip()]
    if any(part in _BLOCKED_SOURCE_PATH_SEGMENTS for part in segments):
        return None
    query = parse_qs(parsed.query, keep_blank_values=True)
    if any(key.strip().lower() in _BLOCKED_SOURCE_QUERY_KEYS for key in query):
        return None
    host = (parsed.hostname or "").lower()
    if host == "youtu.be":
        vid = parsed.path.lstrip("/")
        if _VIDEO_ID_RE.fullmatch(vid) and set(query).issubset({"t", "si"}):
            return candidate
        return None
    if host in _YOUTUBE_HOSTS:
        if parsed.path == "/watch":
            video_ids = query.get("v") or []
            return (
                candidate
                if len(video_ids) == 1 and _VIDEO_ID_RE.fullmatch(video_ids[0])
                else None
            )
        raw_parts = [p for p in parsed.path.split("/") if p]
        if (
            len(raw_parts) == 2
            and raw_parts[0] == "shorts"
            and _VIDEO_ID_RE.fullmatch(raw_parts[1])
        ):
            return candidate
        if (
            len(raw_parts) == 2
            and raw_parts[0] == "channel"
            and _CHANNEL_ID_RE.fullmatch(raw_parts[1])
        ):
            return candidate
        if len(raw_parts) == 1 and _HANDLE_RE.fullmatch(raw_parts[0]):
            return candidate
        return None
    if host in _TELEGRAM_HOSTS:
        raw_parts = [p for p in parsed.path.split("/") if p]
        if not raw_parts or len(raw_parts) > 3:
            return None
        if raw_parts[0].lower() == "s":
            if len(raw_parts) < 2:
                return None
            username = raw_parts[1]
            post_ok = len(raw_parts) == 2 or raw_parts[2].isdigit()
        elif len(raw_parts) <= 2:
            username = raw_parts[0]
            post_ok = len(raw_parts) == 1 or raw_parts[1].isdigit()
        else:
            return None
        if (
            _TG_USERNAME_RE.fullmatch(username)
            and username.lower() not in _TG_RESERVED_PATHS
            and post_ok
        ):
            return candidate
        return None
    return None


def get_channel_status(store: Optional[TaskStore] = None) -> Dict[str, Any]:
    """Return non-secret availability of the configured delivery channels."""
    smtp_cfg = _load_smtp_config()
    email_ready = bool(
        smtp_cfg.get("email") and smtp_cfg.get("password") and smtp_cfg.get("host")
    )
    os_available, transport = sys.platform == "win32", "winrt_toast"
    if sys.platform == "linux":
        from igris.functions.linux_notifications import linux_notification_available

        os_available, transport = linux_notification_available(), "freedesktop"
    user_enabled = store.desktop_alerts_enabled() if store is not None else True
    return {
        "in_app": {"enabled": True, "transport": "sse_and_db"},
        "voice": {"enabled": True, "backend": "kokoro", "speed": 1.35},
        "windows_toast": {
            "enabled": os_available and user_enabled,
            "available": os_available,
            "user_enabled": user_enabled,
            "transport": transport,
        },
        "email": {
            "enabled": email_ready,
            "recipient_mode": "own_configured_address_only",
            "source": smtp_cfg.get("source") if email_ready else None,
        },
    }


def _safe_connector_docs(
    connector_id: str,
    *,
    since: datetime,
    limit: int = 8,
    unread_inbox: bool = False,
) -> Tuple[List[Any], Optional[str]]:
    import igris.connectors  # noqa: F401
    from igris.core.registry import ConnectorRegistry

    if not ConnectorRegistry.contains(connector_id):
        return [], f"{connector_id}:not_registered"
    try:
        conn = ConnectorRegistry.get(connector_id)()
        if not conn.is_connected():
            return [], f"{connector_id}:not_connected"
        docs: List[Any] = []
        options = {}
        if unread_inbox:
            options = (
                {"query_extra": "in:inbox is:unread"}
                if connector_id == "gmail"
                else {"unread_only": True}
            )
        stream = conn.sync(since=since, **options)
        try:
            for doc in stream:
                if unread_inbox:
                    if _is_igris_notification(getattr(doc, "title", "") or ""):
                        continue
                    labels = (getattr(doc, "metadata", {}) or {}).get("labels")
                    if (
                        connector_id == "gmail"
                        and labels is not None
                        and not {"INBOX", "UNREAD"}.issubset(labels)
                    ):
                        continue
                docs.append(doc)
                if len(docs) >= limit:
                    break
        finally:
            close = getattr(stream, "close", None)
            if close is not None:
                close()
        return docs, None
    except Exception as exc:
        logger.warning("Briefing collection failed for %s: %s", connector_id, exc)
        return [], f"{connector_id}:{type(exc).__name__}"


def _is_igris_notification(subject: str) -> bool:
    return bool(
        re.match(
            r"^\s*(?:Igris|OpenJarvis):\s*(?:Briefing\b|Reminder:)",
            subject,
            re.IGNORECASE,
        )
    )


def _short_sender(raw_author: str) -> str:
    text = (raw_author or "").strip()
    if not text:
        return "Unknown"
    if "<" in text:
        display = text.split("<", 1)[0].strip().strip('"').strip("'")
        if display:
            return display
    return text.split("@", 1)[0]


def collect_briefing_summary(
    task_store: TaskStore,
    *,
    now: Optional[datetime] = None,
    email_fetcher: Optional[Callable[[], Tuple[List[Dict[str, str]], str]]] = None,
    calendar_fetcher: Optional[
        Callable[[], Tuple[List[Dict[str, str]], Optional[str]]]
    ] = None,
) -> Dict[str, Any]:
    """Build briefing sections from emails, calendar, and active remaining tasks."""
    now_utc = now.astimezone(timezone.utc) if now else datetime.now(timezone.utc)
    now_ist = now_utc.astimezone(IST)
    since_email = now_utc - timedelta(hours=24)

    # 1. Emails (prefer Gmail REST connector; fall back to gmail_imap only if
    # unavailable)
    email_items: List[Dict[str, str]] = []
    email_source = "gmail"
    email_err: Optional[str] = None
    if email_fetcher is not None:
        email_items, email_source = email_fetcher()
    else:
        docs, err = _safe_connector_docs(
            "gmail", since=since_email, limit=8, unread_inbox=True
        )
        if err is not None:
            imap_docs, imap_err = _safe_connector_docs(
                "gmail_imap", since=since_email, limit=8, unread_inbox=True
            )
            if imap_err is None:
                docs = imap_docs
                email_source = "gmail_imap"
            else:
                email_err = f"{err}; {imap_err}"
        for d in docs:
            metadata = getattr(d, "metadata", {}) or {}
            email_items.append(
                {
                    "id": metadata.get("rfc_message_id")
                    or (
                        metadata.get("message_id")
                        if email_source == "gmail_imap"
                        else None
                    ),
                    "sender": _short_sender(getattr(d, "author", "")),
                    "subject": (getattr(d, "title", "") or "(No subject)").strip()[
                        :100
                    ],
                    "time": format_ist_datetime(
                        d.timestamp.isoformat() if getattr(d, "timestamp", None) else ""
                    ),
                }
            )

    # 2. Upcoming calendar events (next 24h)
    cal_items: List[Dict[str, str]] = []
    cal_err: Optional[str] = None
    if calendar_fetcher is not None:
        cal_items, cal_err = calendar_fetcher()
    else:
        docs, cal_err = _safe_connector_docs("gcalendar", since=now_utc, limit=8)
        window_end = now_utc + timedelta(hours=24)
        for d in docs:
            ts = getattr(d, "timestamp", None)
            if ts is not None:
                ts_utc = (
                    ts.replace(tzinfo=timezone.utc)
                    if ts.tzinfo is None
                    else ts.astimezone(timezone.utc)
                )
                if ts_utc < now_utc or ts_utc > window_end:
                    continue
            cal_items.append(
                {
                    "id": getattr(d, "doc_id", None),
                    "title": (getattr(d, "title", "") or "(Untitled event)").strip()[
                        :100
                    ],
                    "time": format_ist_datetime(ts.isoformat() if ts else ""),
                }
            )

    topics = task_store.muted_update_topics()
    email_items = [
        item
        for item in email_items
        if not _is_igris_notification(item["subject"])
        and not _update_is_muted(
            topics,
            "email",
            f"{item['sender']} {item['subject']}",
        )
    ]
    cal_items = [
        item
        for item in cal_items
        if not _update_is_muted(topics, "calendar", item["title"])
    ]
    active_tasks = [
        task
        for task in task_store.list_active()
        if not _update_is_muted(
            topics,
            "tasks",
            task["title"],
        )
    ]

    slot_label = "1:00 PM IST" if now_ist.hour < 17 else "9:00 PM IST"
    title = f"Briefing ({slot_label})"

    lines: List[str] = [
        f"Igris briefing · {now_ist.strftime('%d %b %Y')} · {slot_label}"
    ]

    def add_section(label: str, entries: List[str], limit: int, empty: str) -> None:
        lines.extend(("", label))
        lines.extend(
            f"- {' '.join(entry.split())}" for entry in (entries[:limit] or [empty])
        )
        if len(entries) > limit:
            lines.append(f"- {len(entries) - limit} more in this briefing window.")

    if "email" not in topics:
        email_lines = [
            f"{item['sender']} — {item['subject']}"
            + (f" ({item['time']})" if item.get("time") else "")
            for item in email_items
        ]
        add_section(
            "Unread inbox · last 24 hours",
            email_lines,
            5,
            "Gmail unavailable. Check the Gmail connection."
            if email_err
            else "No unread inbox mail.",
        )

    if "calendar" not in topics:
        calendar_lines = [
            f"{item['title']}" + (f" ({item['time']})" if item.get("time") else "")
            for item in cal_items
        ]
        add_section(
            "Calendar · next 24 hours",
            calendar_lines,
            5,
            "Google Calendar unavailable. Check the Calendar connection."
            if cal_err
            else "No upcoming events.",
        )

    if "tasks" not in topics:
        task_lines = []
        for task in active_tasks:
            dates = [
                f"{label} {task[key]}"
                for label, key in (("due", "due_at_ist"), ("reminder", "remind_at_ist"))
                if task.get(key)
            ]
            task_lines.append(
                task["title"] + (f" ({' · '.join(dates)})" if dates else "")
            )
        add_section("Pending tasks", task_lines, 5, "No pending tasks.")

    body = "\n".join(lines)
    speech_items = (
        [
            _speech_item(
                "email",
                f"Email from {item['sender']}. {item['subject']}.",
                item.get("id") or (item["sender"], item["subject"], item.get("time")),
            )
            for item in email_items
        ]
        + [
            _speech_item(
                "calendar",
                f"Calendar event. {item['title']}. {item.get('time', '')}",
                item.get("id"),
                item["title"],
                item.get("time"),
            )
            for item in cal_items
        ]
        + [
            _speech_item(
                "tasks",
                f"Task. {task['title']}."
                + (f" Due {task['due_at_ist']}." if task["due_at_ist"] else ""),
                task["id"],
                task["title"],
                task.get("due_at"),
            )
            for task in active_tasks
        ]
    )
    speak_parts = [f"Here is your {slot_label} briefing."]
    for source, count, label in (
        ("email", len(email_items), "unread inbox emails"),
        ("calendar", len(cal_items), "upcoming calendar events"),
        ("tasks", len(active_tasks), "remaining tasks"),
    ):
        if source not in topics:
            unavailable = {"email": email_err, "calendar": cal_err}.get(source)
            speak_parts.append(
                f"{source.capitalize()} unavailable."
                if unavailable
                else f"{count} {label}."
            )
    if active_tasks:
        speak_parts.append("Top task: " + active_tasks[0]["title"] + ".")
    speak_text = " ".join(speak_parts)

    return {
        "title": title,
        "body": body,
        "speak_text": speak_text,
        "speech_items": speech_items,
        "counts": {
            "emails": len(email_items),
            "calendar": len(cal_items),
            "tasks": len(active_tasks),
        },
        "sources": {
            "email": email_source,
            "calendar": "gcalendar",
            "tasks": "tasks.db",
        },
    }


def parse_briefing_times(
    times: Optional[List[str]] = None,
) -> Tuple[Tuple[int, int], ...]:
    """Parse HH:MM briefing slots, falling back to BRIEFING_HOURS_IST."""
    if not times:
        return tuple((hour, 0) for hour in BRIEFING_HOURS_IST)
    parsed: List[Tuple[int, int]] = []
    for entry in times:
        text = str(entry).strip()
        if re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", text):
            hour_str, minute_str = text.split(":", 1)
            parsed.append((int(hour_str), int(minute_str)))
    return tuple(sorted(set(parsed))) or tuple((hour, 0) for hour in BRIEFING_HOURS_IST)


def latest_due_briefing_slot(
    now: Optional[datetime] = None,
    *,
    times: Optional[List[str]] = None,
    enabled: bool = True,
) -> Optional[datetime]:
    """Return the IST slot datetime if a scheduled briefing slot is currently due."""
    if not enabled:
        return None
    now_utc = now.astimezone(timezone.utc) if now else datetime.now(timezone.utc)
    now_ist = now_utc.astimezone(IST)
    for hour, minute in reversed(parse_briefing_times(times)):
        slot = datetime(
            now_ist.year, now_ist.month, now_ist.day, hour, minute, tzinfo=IST
        )
        if slot <= now_ist <= slot + timedelta(minutes=_BRIEFING_CATCHUP_MINUTES):
            return slot
    return None


def next_briefing_ist(
    now: Optional[datetime] = None,
    *,
    times: Optional[List[str]] = None,
    enabled: bool = True,
) -> str:
    """Return the next scheduled IST briefing time (or 'Paused' when disabled)."""
    if not enabled:
        return "Paused"
    now_utc = now.astimezone(timezone.utc) if now else datetime.now(timezone.utc)
    now_ist = now_utc.astimezone(IST)
    slots = parse_briefing_times(times)
    candidates: List[datetime] = []
    for day_offset in (0, 1):
        d = now_ist.date() + timedelta(days=day_offset)
        for hour, minute in slots:
            slot = datetime(d.year, d.month, d.day, hour, minute, tzinfo=IST)
            if slot > now_ist:
                candidates.append(slot)
    nxt = min(candidates)
    return nxt.strftime("%Y-%m-%d %I:%M %p IST")


class PersonalService:
    """Coordinates reminders, twice-daily IST briefings, and combined delivery."""

    def __init__(
        self,
        *,
        task_store: Optional[TaskStore] = None,
        approval_store: Optional[ApprovalStore] = None,
        bus: Any = None,
        toast_fn: Callable[[str, str], Dict[str, Any]] = send_windows_toast,
        email_fn: Callable[[str, str], Dict[str, Any]] = send_self_email,
        email_fetcher: Optional[Callable[[], Tuple[List[Dict[str, str]], str]]] = None,
        calendar_fetcher: Optional[
            Callable[[], Tuple[List[Dict[str, str]], Optional[str]]]
        ] = None,
        poll_interval: float = 20.0,
        windows_voice: bool = False,
        default_voice: str = "",
        tts_backend: str = "kokoro",
        voicestudio_url: str = "",
        voicestudio_model: str = "",
        media_controller: Any = None,
    ) -> None:
        self._store = task_store or TaskStore()
        self._owns_store = task_store is None
        self._approvals = approval_store or ApprovalStore()
        self._owns_approvals = approval_store is None
        self._bus = bus
        self._toast_fn = toast_fn
        self._email_fn = email_fn
        self._email_fetcher = email_fetcher
        self._calendar_fetcher = calendar_fetcher
        self._poll_interval = poll_interval
        self._stop_event = threading.Event()
        self._voice_wake = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._voice_thread: Optional[threading.Thread] = None
        self._background_voice = windows_voice and sys.platform in {"win32", "linux"}
        self._default_voice = default_voice
        self._tts_backend = (tts_backend or "kokoro").strip() or "kokoro"
        self._voicestudio_url = voicestudio_url
        self._voicestudio_model = voicestudio_model
        self._native_tts: Any = None
        self._voicestudio_tts: Any = None
        self._media_controller = media_controller
        self._lock = threading.RLock()
        self._tick_lock = threading.Lock()
        self._briefing_thread: Optional[threading.Thread] = None
        self._voice_claim: Optional[Dict[str, Any]] = None
        self._check_in_lock = threading.Lock()
        self._voice_floor: Optional[datetime] = None
        self._last_voice_wait_log = 0.0
        self._voice_waiting_for_audio = False
        from igris.tasks.activity_watches import ActivityWatchService

        self._activity_watches = ActivityWatchService(
            self._store, self._publish_activity_notification
        )

    def claim_idle_check_in(
        self, *, now: Optional[datetime] = None
    ) -> Optional[Dict[str, str]]:
        """Grant an occasional local prompt when Windows can confirm idle audio."""
        with self._check_in_lock:
            now = now or datetime.now(timezone.utc)
            prefs = personal_preferences(self._store)
            if prefs.get("idle_check_ins") is False or speech_is_quiet(prefs, now):
                return None
            last = self._store.get_state("last_idle_check_in")
            if last and now - datetime.fromisoformat(last) < _IDLE_CHECK_IN_INTERVAL:
                return None
            if not windows_playback_is_idle():
                return None
            with self._lock:
                self._evict_expired_voice_claim(now)
                if self._voice_claim is not None:
                    return None
                self._store.set_state("last_idle_check_in", now.isoformat())
            return {
                "text": "Can I help with anything?",
                "voice_id": prefs.get("voice_id") or "",
            }

    def _evict_expired_voice_claim(self, now: datetime) -> None:
        if (
            self._voice_claim
            and self._voice_claim["owner"] != "windows_voice"
            and self._voice_claim["expires"] <= now
        ):
            self._voice_claim = None

    def acquire_audio_lease(
        self,
        owner: str,
        client_id: str,
        *,
        ttl_seconds: float = _AUDIO_LEASE_TTL_SECONDS,
        now: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        """Acquire the server-owned speech lease shared by chat, tabs, and alerts."""
        current_now = now or datetime.now(timezone.utc)
        expires = current_now + timedelta(seconds=max(5.0, float(ttl_seconds)))
        clean_owner = (owner or "chat").strip() or "chat"
        clean_client = (client_id or "").strip()
        with self._lock:
            self._evict_expired_voice_claim(current_now)
            existing = self._voice_claim
            if existing is not None:
                same_caller = (
                    clean_client
                    and existing.get("client_id") == clean_client
                    and existing.get("owner") == clean_owner
                )
                if not same_caller:
                    return None
                existing["expires"] = expires
                return {
                    "token": existing["token"],
                    "owner": existing["owner"],
                    "client_id": existing["client_id"],
                    "expires_at": expires.isoformat(),
                    "ttl_seconds": max(5.0, float(ttl_seconds)),
                }
            token = uuid.uuid4().hex
            self._voice_claim = {
                "token": token,
                "owner": clean_owner,
                "client_id": clean_client,
                "expires": expires,
                "keys": set(),
            }
            return {
                "token": token,
                "owner": clean_owner,
                "client_id": clean_client,
                "expires_at": expires.isoformat(),
                "ttl_seconds": max(5.0, float(ttl_seconds)),
            }

    def renew_audio_lease(
        self,
        token: str,
        *,
        ttl_seconds: float = _AUDIO_LEASE_TTL_SECONDS,
        now: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        """Extend an active server-owned audio lease matching *token*."""
        current_now = now or datetime.now(timezone.utc)
        expires = current_now + timedelta(seconds=max(5.0, float(ttl_seconds)))
        with self._lock:
            self._evict_expired_voice_claim(current_now)
            claim = self._voice_claim
            if not claim or token != claim["token"]:
                return None
            claim["expires"] = expires
            return {
                "token": claim["token"],
                "owner": claim["owner"],
                "client_id": claim["client_id"],
                "expires_at": expires.isoformat(),
                "ttl_seconds": max(5.0, float(ttl_seconds)),
            }

    def release_audio_lease(self, token: str) -> bool:
        """Release the server-owned audio lease if held by *token*."""
        with self._lock:
            claim = self._voice_claim
            if not claim or token != claim["token"]:
                return False
            self._voice_claim = None
        self._voice_wake.set()
        return True

    def _get_media_controller(self) -> Any:
        if self._media_controller is None:
            from igris.tasks.media_session import MediaSessionController

            self._media_controller = MediaSessionController()
        return self._media_controller

    def login_briefing(self) -> Optional[Dict[str, Any]]:
        """Prepare a local voice briefing without initiating email or toast delivery."""
        if speech_is_quiet(personal_preferences(self._store)):
            return None
        summary = collect_briefing_summary(
            self._store,
            email_fetcher=self._email_fetcher,
            calendar_fetcher=self._calendar_fetcher,
        )
        items = self._store.unheard(summary["speech_items"])
        if not items:
            return None
        notification = self._store.record_notification(
            kind="login_briefing",
            title="Sign-in briefing",
            body="\n".join(item["text"] for item in items),
            speak_text="Sign-in briefing.",
            channels={
                "voice": {"enabled": True, "updates": items},
                "source_app": "Igris",
            },
            followup_minutes=_UNACKNOWLEDGED_FOLLOWUP_MINUTES,
        )
        self._voice_wake.set()
        return notification

    def _eligible_voice_items(
        self,
        notif_id: str,
        preferences: Dict[str, Any],
        now: datetime,
        *,
        manual: bool = False,
    ) -> Optional[Tuple[Dict[str, Any], List[Dict[str, str]]]]:
        notification = self._store.notification(notif_id)
        if not notification or (
            not manual
            and (
                notification["acknowledged"]
                or (
                    notification["task_id"]
                    and notification.get("task_status") != "active"
                )
            )
        ):
            return None
        voice = notification["channels"].get("voice", {})
        if not manual and (
            voice.get("enabled") is False
            or (
                voice.get("status") == "suppressed_quiet_hours"
                and not notification.get("followup_claimed")
            )
        ):
            return None
        items = voice.get("updates")
        if items is None:
            identity = (
                (notif_id, "followup")
                if notification.get("followup_claimed")
                else (notif_id,)
            )
            source = notification["channels"].get("source_app") or "Igris"
            text = notification["speak_text"]
            if source.casefold() not in text.casefold():
                text = f"{source}. {text}"
            if notification.get("followup_claimed") and not manual:
                text = f"Still unread. {text}"
            items = [_speech_item("notification", text, *identity)]
        elif notification["kind"] != "reminder":
            topics = self._store.muted_update_topics()
            items = [
                item
                for item in items
                if not _update_is_muted(topics, item["source"], item["text"])
            ]
            if notification["kind"] == "briefing" and not {
                "email",
                "calendar",
                "tasks",
            }.issubset(topics):
                if notification.get("followup_claimed") and not manual:
                    items = [
                        *items,
                        _speech_item(
                            "notification",
                            "Your Igris briefing is still unread.",
                            notif_id,
                            "followup",
                        ),
                    ]
                elif not items:
                    items = [
                        _speech_item(
                            "notification",
                            "Your scheduled Igris briefing is ready.",
                            notif_id,
                        )
                    ]
        unheard = self._store.unheard(items)
        items = list(
            {
                item["key"]: item for item in (unheard or (items if manual else []))
            }.values()
        )
        if not items:
            return None
        priority = preferences.get("first_priority")
        items.sort(key=lambda item: item["source"] != priority)
        return notification, items

    @staticmethod
    def _digest_source_label(notification: Dict[str, Any]) -> str:
        source = str(notification["channels"].get("source_app") or "").strip()
        if notification["kind"] == "script_result" and source in {"", "Igris"}:
            return "Scripts"
        if notification["kind"] == "app_update" and source in {"", "Igris"}:
            return "App updates"
        return source or "Igris"

    @classmethod
    def _format_ordinary_digest(cls, notifications: List[Dict[str, Any]]) -> str:
        counts: Dict[str, int] = {}
        for notification in notifications:
            label = cls._digest_source_label(notification)
            counts[label] = counts.get(label, 0) + 1
        ordered = sorted(counts.items(), key=lambda pair: (-pair[1], pair[0].lower()))
        if len(ordered) > _DIGEST_MAX_SOURCES:
            shown = ordered[: _DIGEST_MAX_SOURCES - 1]
            other_total = sum(count for _, count in ordered[_DIGEST_MAX_SOURCES - 1 :])
            parts = [f"{count} from {label}" for label, count in shown]
            parts.append(f"{other_total} from other sources")
        else:
            parts = [f"{count} from {label}" for label, count in ordered]
        if len(parts) == 1:
            summary = parts[0]
        elif len(parts) == 2:
            summary = f"{parts[0]} and {parts[1]}"
        else:
            summary = ", ".join(parts[:-1]) + f", and {parts[-1]}"
        total = len(notifications)
        return (
            f"You have {total} unread updates: {summary}. "
            "Open the bell to review each item."
        )

    def _claim_ordinary_digest(
        self, notif_ids: List[str], *, now: datetime
    ) -> Optional[Dict[str, Any]]:
        with self._lock:
            preferences = personal_preferences(self._store)
            if speech_is_quiet(preferences, now):
                return None
            lease_now = datetime.now(timezone.utc)
            self._evict_expired_voice_claim(lease_now)
            if self._voice_claim is not None:
                return None
            selected: List[Dict[str, Any]] = []
            keys: List[str] = []
            seen_keys: set[str] = set()
            for notif_id in notif_ids:
                eligible = self._eligible_voice_items(notif_id, preferences, now)
                if eligible is None:
                    continue
                notification, items = eligible
                if not self._is_ordinary_voice_notification(notification):
                    continue
                selected.append(notification)
                for item in items:
                    if item["key"] not in seen_keys:
                        seen_keys.add(item["key"])
                        keys.append(item["key"])
            if len(selected) < _ORDINARY_DIGEST_THRESHOLD or not keys:
                return None
            token = uuid.uuid4().hex
            lease_now = datetime.now(timezone.utc)
            self._voice_claim = {
                "token": token,
                "owner": "windows_voice",
                "client_id": "",
                "expires": lease_now + timedelta(seconds=_AUDIO_LEASE_TTL_SECONDS),
                "keys": set(keys),
            }
            return {
                "token": token,
                "text": self._format_ordinary_digest(selected),
                "voice_id": preferences.get("voice_id"),
            }

    @staticmethod
    def _is_ordinary_voice_notification(notification: Dict[str, Any]) -> bool:
        return notification["kind"] in _ORDINARY_DIGEST_KINDS and not notification[
            "channels"
        ].get("voice_priority")

    def _record_heard_digest(self, token: str) -> None:
        with self._lock:
            claim = self._voice_claim
            if claim and claim["token"] == token:
                self._store.record_heard(list(claim["keys"]))

    def claim_voice(
        self,
        notif_id: str,
        *,
        manual: bool = False,
        background: bool = False,
        client_id: str = "",
    ) -> Optional[Dict[str, Any]]:
        """Serialize automatic playback across browser tabs and background workers."""
        with self._lock:
            now = datetime.now(timezone.utc)
            preferences = personal_preferences(self._store)
            if not manual and speech_is_quiet(preferences, now):
                return None
            if self._background_voice and not manual and not background:
                # One background worker owns automatic speech and checks system audio.
                return None
            self._evict_expired_voice_claim(now)
            if self._voice_claim is not None:
                return None
            eligible = self._eligible_voice_items(
                notif_id, preferences, now, manual=manual
            )
            if eligible is None:
                return None
            notification, items = eligible
            token = uuid.uuid4().hex
            self._voice_claim = {
                "token": token,
                "owner": "windows_voice" if background else "notification",
                "client_id": (client_id or "").strip(),
                "expires": now + timedelta(seconds=_AUDIO_LEASE_TTL_SECONDS),
                "keys": {item["key"] for item in items},
            }
            tone = preferences.get("tone")
            opening = {
                "conversational": "Here's what's new.",
                "formal": "Here are your recent updates.",
            }
            for index, item in enumerate(items):
                label = {
                    "email": "Email",
                    "calendar": "Google Calendar",
                    "tasks": "Igris",
                }.get(item["source"])
                if label and label.casefold() not in item["text"].casefold():
                    items[index] = {**item, "text": f"{label}. {item['text']}"}
            if notification["kind"] != "reminder" and tone in opening:
                items[0] = {**items[0], "text": f"{opening[tone]} {items[0]['text']}"}
            return {
                "token": token,
                "items": items,
                "voice_id": preferences.get("voice_id"),
                "important": bool(
                    notification.get("followup_claimed")
                    or notification["channels"].get("important")
                    or notification["kind"] == "reminder"
                ),
            }

    def finish_voice(self, token: str, key: Optional[str] = None) -> bool:
        release = False
        with self._lock:
            now = datetime.now(timezone.utc)
            self._evict_expired_voice_claim(now)
            claim = self._voice_claim
            if not claim or token != claim["token"]:
                return False
            if key is None:
                self._voice_claim = None
                release = True
            elif key not in claim["keys"]:
                return False
            else:
                self._store.record_heard([key])
                claim["keys"].remove(key)
                claim["expires"] = now + timedelta(seconds=_AUDIO_LEASE_TTL_SECONDS)
        if release:
            self._voice_wake.set()
        return True

    @property
    def store(self) -> TaskStore:
        return self._store

    @property
    def approvals(self) -> ApprovalStore:
        return self._approvals

    def _show_notification(
        self, notification: Dict[str, Any], *, followup: bool = False
    ) -> Dict[str, Any]:
        if not self._store.desktop_alerts_enabled():
            return {"enabled": False, "status": "disabled_by_user"}
        try:
            if self._toast_fn is send_windows_toast:
                return send_windows_toast(
                    notification["title"],
                    notification["body"],
                    notification_id=notification["id"],
                    dedup_key=f"{notification['id']}:{int(followup)}",
                )
            return self._toast_fn(notification["title"], notification["body"])
        except Exception:
            logger.warning("Desktop notification dispatch failed", exc_info=True)
            return {"enabled": True, "status": "error"}

    def deliver(
        self,
        *,
        kind: str,
        title: str,
        body: str,
        speak_text: str = "",
        task_id: Optional[str] = None,
        now: Optional[datetime] = None,
        send_email: bool = True,
        speech_items: Optional[List[Dict[str, str]]] = None,
        source_app: str = "Igris",
        important: bool = False,
        outcome: Optional[Dict[str, Any]] = None,
        briefing_slot: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Deliver a reminder or briefing across all enabled channels safely."""
        voice_payload = speak_text or f"{title}. {body}"
        channels: Dict[str, Any] = {
            "in_app": {"enabled": True, "status": "delivered"},
            "voice": {"enabled": True, "backend": "kokoro", "speed": 1.35},
            "source_app": source_app,
            "quiet_hours": speech_is_quiet(personal_preferences(self._store), now),
        }
        if outcome is not None:
            channels[kind] = outcome
        if channels["quiet_hours"]:
            channels["voice"]["status"] = "suppressed_quiet_hours"
        if speech_items is not None:
            channels["voice"]["updates"] = speech_items

        if send_email:
            channels["email"] = {"enabled": True, "status": "pending"}
        else:
            channels["email"] = {"enabled": False, "status": "skipped"}

        notif = self._store.record_notification(
            kind=kind,
            title=title,
            body=body,
            speak_text=voice_payload,
            task_id=task_id,
            channels=channels,
            briefing_slot=briefing_slot,
            followup_minutes=_UNACKNOWLEDGED_FOLLOWUP_MINUTES
            if important or kind in {"reminder", "briefing"}
            else None,
            now=now,
        )
        if not notif:
            return {}
        self._publish_notification(notif)
        if kind in {"reminder", "briefing"}:
            broadcast_task_event("tasks_updated", {"reason": kind, "task_id": task_id})

        if send_email:
            smtp_cfg = _load_smtp_config()
            own_email = str(smtp_cfg.get("email") or "").strip()
            if not own_email:
                channels["email"] = {"enabled": False, "status": "not_configured"}
            else:
                sensitive, reasons = assess_outbound_sensitivity(
                    f"{title}\n{body}",
                    allowed_emails={own_email},
                )
                if sensitive:
                    digest_hash = hashlib.sha256(
                        f"{title}\n{body}".encode("utf-8")
                    ).hexdigest()[:12]
                    pending = self._approvals.queue_action(
                        action_type="outbound_email_approval",
                        description=(
                            "Approve outbound "
                            f"{kind}"
                            " email containing flagged content ("
                            f"{', '.join(reasons)}"
                            ")"
                        ),
                        payload={
                            "subject": f"Igris: {title}",
                            "body": body,
                            "reasons": reasons,
                        },
                        permission_key=f"outbound_email:{digest_hash}",
                        tier=TIER_HIGH,
                        ttl_hours=6,
                    )
                    channels["email"] = {
                        "enabled": True,
                        "status": "approval_required",
                        "approval_id": pending.id,
                        "reasons": reasons,
                    }
                else:
                    try:
                        channels["email"] = self._email_fn(f"Igris: {title}", body)
                    except Exception as exc:
                        logger.warning("Self-email delivery failed: %s", exc)
                        channels["email"] = {
                            "enabled": True,
                            "status": "error",
                            "error": type(exc).__name__,
                        }

            self._store.record_notification_channels(
                notif, {"email": channels["email"]}
            )
            broadcast_task_event("tasks_updated", {"reason": "notification_email"})
        return notif

    def _publish_activity_notification(self, notification: Dict[str, Any]) -> None:
        channels = notification["channels"]
        quiet = speech_is_quiet(personal_preferences(self._store))
        updates: Dict[str, Any] = {"quiet_hours": quiet}
        if quiet:
            updates["voice"] = {
                **(channels.get("voice") or {}),
                "status": "suppressed_quiet_hours",
            }
        self._store.record_notification_channels(notification, updates)
        self._publish_notification(notification)

    def _publish_notification(self, notification: Dict[str, Any]) -> None:
        self._voice_wake.set()
        self._store.record_notification_toast(
            notification, self._show_notification(notification)
        )
        broadcast_task_event("personal_notification", notification)

    def publish_app_update_notification(
        self,
        *,
        title: str,
        body: str,
        status: str,
        speak_text: str = "",
        metadata: Optional[Dict[str, Any]] = None,
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Publish an app-update outcome through the persistent feed with
        quiet-hoursawareness.
        """
        return self.deliver(
            kind="app_update",
            title=title,
            body=body,
            speak_text=speak_text,
            now=now,
            send_email=False,
            source_app="WinGet",
            important=status
            in {"failed", "partial", "timed_out", "confirmation_required"},
            outcome={"status": status, **(metadata or {})},
        )

    def publish_script_result_notification(
        self,
        *,
        title: str,
        body: str,
        status: str,
        speak_text: str = "",
        metadata: Optional[Dict[str, Any]] = None,
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        "Publish a reviewed local script run outcome through the persistent alert path."
        return self.deliver(
            kind="script_result",
            title=title,
            body=body,
            speak_text=speak_text or title,
            now=now,
            send_email=False,
            important=status in {"failed", "timed_out", "confirmation_required"},
            outcome={"status": status, **(metadata or {})},
        )

    def run_due_reminders(
        self, *, now: Optional[datetime] = None
    ) -> List[Dict[str, Any]]:
        """Fire combined delivery for any active tasks whose remind_at is due."""
        due = self._store.get_due_reminders(now=now)
        sent: List[Dict[str, Any]] = []
        for task in due:
            when = task.get("remind_at_ist") or "now"
            title = f"Reminder: {task['title']}"
            body = f"Scheduled for {when}." + (
                f" Notes: {task['notes']}" if task.get("notes") else ""
            )
            speak = f"Reminder: {task['title']}."
            notif = self.deliver(
                kind="reminder",
                title=title,
                body=body,
                speak_text=speak,
                task_id=task["id"],
                now=now,
            )
            self._store.mark_reminded(
                task["id"], now=now, expected_at=task["remind_at"]
            )
            sent.append(notif)
        return sent

    def run_due_followups(self, *, now: Optional[datetime] = None) -> int:
        count = 0
        topics = self._store.muted_update_topics()
        for notification in self._store.claim_due_followups(now=now):
            current = self._store.notification(notification["id"])
            if not current or current["acknowledged"]:
                continue
            if notification["kind"] in {"briefing", "login_briefing"}:
                items = notification["channels"]["voice"].get("updates", [])
                items = [
                    item
                    for item in items
                    if not _update_is_muted(topics, item["source"], item["text"])
                ]
                if not items and (
                    notification["kind"] != "briefing"
                    or {"email", "calendar", "tasks"}.issubset(topics)
                ):
                    continue
                notification["body"] = (
                    "\n".join(item["text"] for item in items)
                    or "Your briefing is still unread."
                )
                notification["channels"]["voice"]["updates"] = items
            self._voice_wake.set()
            notification["channels"]["windows_toast"] = self._show_notification(
                notification, followup=True
            )
            broadcast_task_event("personal_notification", notification)
            count += 1
        return count

    def run_briefing(
        self,
        *,
        now: Optional[datetime] = None,
        slot_key: Optional[str] = None,
        send_email: bool = True,
        cancel: Optional[threading.Event] = None,
    ) -> Dict[str, Any]:
        """Collect emails, calendar, and active tasks, then deliver the briefing."""
        summary = collect_briefing_summary(
            self._store,
            now=now,
            email_fetcher=self._email_fetcher,
            calendar_fetcher=self._calendar_fetcher,
        )
        if cancel is not None and cancel.is_set():
            return {}
        notif = self.deliver(
            kind="briefing",
            briefing_slot=slot_key,
            title=summary["title"],
            body=summary["body"],
            speak_text=summary["speak_text"],
            now=now,
            send_email=send_email,
            speech_items=summary["speech_items"],
        )
        return notif

    def _start_briefing(self, slot: str, now: Optional[datetime]) -> None:
        """Called under the tick lock. Keep slow providers off the reminder path."""
        if self._briefing_thread and self._briefing_thread.is_alive():
            return

        def collect() -> None:
            try:
                self.run_briefing(now=now, slot_key=slot, cancel=self._stop_event)
            except Exception:
                logger.warning("Scheduled briefing failed. Check Notifications.")

        self._briefing_thread = threading.Thread(
            target=collect, name="igris-scheduled-briefing", daemon=True
        )
        self._briefing_thread.start()

    def tick(
        self, *, now: Optional[datetime] = None, background: bool = False
    ) -> Dict[str, Any]:
        """Run one poll cycle: due reminders + configured IST briefing slots."""
        with self._tick_lock:
            reminders = self.run_due_reminders(now=now)
            followups = self.run_due_followups(now=now)
            briefing = None
            schedule = self._store.briefing_schedule()
            slot = latest_due_briefing_slot(
                now=now,
                times=schedule["times"],
                enabled=schedule["enabled"],
            )
            if slot is not None:
                slot_key = slot.isoformat()
                if (self._store.get_state("last_briefing_slot") or "") < slot_key:
                    if background:
                        self._start_briefing(slot_key, now)
                    else:
                        briefing = self.run_briefing(now=now, slot_key=slot_key)
            return {
                "reminders_fired": len(reminders),
                "followups_fired": followups,
                "briefing": briefing,
            }

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._voice_wake.clear()
        # Capture the cutoff before the producers can persist their first alert.
        self._voice_floor = datetime.now(timezone.utc)
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="personal-briefing-scheduler"
        )
        self._thread.start()
        self._activity_watches.start()
        if self._background_voice:
            self._voice_thread = threading.Thread(
                target=self._run_windows_voice,
                daemon=True,
                name="personal-briefing-voice",
            )
            self._voice_thread.start()
        logger.info("Personal reminder & briefing scheduler started (1 PM & 9 PM IST)")

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        self._store.reminders_changed.set()
        self._voice_wake.set()
        activity_stopped = self._activity_watches.stop(timeout)
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None
        if self._voice_thread is not None:
            self._voice_thread.join(timeout=timeout)
            if self._voice_thread.is_alive():
                return
            self._voice_thread = None
        if self._briefing_thread is not None:
            self._briefing_thread.join(timeout=timeout)
            if self._briefing_thread.is_alive():
                return
            self._briefing_thread = None
        if not activity_stopped:
            return
        if self._owns_store:
            try:
                self._store.close()
            except Exception:
                pass
        if self._owns_approvals:
            try:
                self._approvals.close()
            except Exception:
                pass

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            self._store.reminders_changed.clear()
            try:
                self.tick(background=True)
                delay = self._store.next_reminder_delay(self._poll_interval)
            except Exception:
                logger.exception("Personal scheduler tick failed")
                delay = self._poll_interval
            if not self._stop_event.is_set():
                self._store.reminders_changed.wait(delay)

    def _play_windows_item(self, text: str, voice_id: Optional[str]) -> bool:
        from igris.speech.kokoro_tts import KokoroTTSBackend

        result = None
        kokoro_voice = voice_id or self._default_voice or "bm_george"
        if self._tts_backend == "voicestudio":
            try:
                from igris.speech.voicestudio_tts import VoiceStudioTTSBackend

                if self._voicestudio_tts is None:
                    self._voicestudio_tts = VoiceStudioTTSBackend(
                        base_url=self._voicestudio_url,
                        model=self._voicestudio_model,
                    )
                if self._voicestudio_tts.health():
                    result = self._voicestudio_tts.synthesize(
                        text,
                        voice_id=voice_id or self._default_voice or "My Voice",
                        speed=1.35,
                        output_format="wav",
                    )
            except Exception as exc:
                logger.debug(
                    (
                        "VoiceStudio background playback failed; falling back to "
                        "Kokoro: %s"
                    ),
                    exc,
                )
            # Never leak a VoiceStudio profile name/ID into Kokoro on fallback.
            kokoro_voice = "bm_george"

        if result is None:
            if self._native_tts is None:
                self._native_tts = KokoroTTSBackend(max_cached_pipelines=1)
            result = self._native_tts.synthesize(
                text,
                voice_id=kokoro_voice,
                speed=1.35,
                output_format="wav",
            )
        if self._stop_event.is_set():
            return False
        if sys.platform == "linux":
            from igris.functions.linux_notifications import play_linux_notification

            return play_linux_notification(result.audio)
        import winsound

        if not windows_playback_is_idle():
            return False
        winsound.PlaySound(result.audio, winsound.SND_MEMORY | winsound.SND_NODEFAULT)
        return True

    def _play_pending_windows_voice(self, *, now: datetime, max_items: int = 25) -> int:
        self._voice_waiting_for_audio = False
        pending = self._store.recent_voice_notifications(
            now=now, since=self._voice_floor, limit=_VOICE_BACKLOG_SCAN_LIMIT
        )
        if not pending:
            return 0
        prefs = personal_preferences(self._store)
        if speech_is_quiet(prefs, now):
            return 0
        pause_media = prefs.get("pause_media_for_important_alerts") is True

        # Separate ordinary announcements eligible for a single bounded digest
        # from individual items (reminders, briefings, and one-time follow-ups).
        ordinary_ids: List[str] = []
        individual_ids: List[str] = []
        for notif_id in pending:
            notif = self._store.notification(notif_id)
            if not notif:
                continue
            if self._is_ordinary_voice_notification(notif):
                ordinary_ids.append(notif_id)
            else:
                individual_ids.append(notif_id)

        use_digest = len(ordinary_ids) >= _ORDINARY_DIGEST_THRESHOLD
        ordered_individual = individual_ids if use_digest else pending

        spoken = 0
        audio_idle = windows_playback_is_idle()
        deferred = 0 if audio_idle else len(pending)

        if audio_idle and use_digest and not self._stop_event.is_set():
            digest = self._claim_ordinary_digest(ordinary_ids, now=now)
            if digest is not None:
                try:
                    if (
                        self._play_windows_item(digest["text"], digest["voice_id"])
                        is False
                    ):
                        deferred += 1
                        audio_idle = False
                    elif not self._stop_event.is_set():
                        self._record_heard_digest(digest["token"])
                        spoken += 1
                finally:
                    self.finish_voice(digest["token"])

        for notif_id in ordered_individual:
            if spoken >= max_items or self._stop_event.is_set():
                break
            notif = self._store.notification(notif_id)
            interrupt_media = bool(
                not audio_idle
                and pause_media
                and notif
                and (
                    notif.get("followup_claimed")
                    or notif["channels"].get("important")
                    or notif["kind"] == "reminder"
                )
            )
            if not audio_idle and not interrupt_media:
                continue
            playback = self.claim_voice(notif_id, background=True)
            if playback is None:
                continue
            paused_sessions: List[str] = []
            try:
                if interrupt_media:
                    paused_sessions = (
                        self._get_media_controller().pause_supported_playing()
                    )
                    if not paused_sessions or not windows_playback_is_idle():
                        continue
                for item in playback["items"]:
                    current = self._store.notification(notif_id)
                    if (
                        self._stop_event.is_set()
                        or not current
                        or current["acknowledged"]
                        or (
                            current["task_id"]
                            and current.get("task_status") != "active"
                        )
                    ):
                        break
                    if (
                        self._play_windows_item(item["text"], playback["voice_id"])
                        is False
                    ):
                        deferred += 1
                        if not paused_sessions:
                            audio_idle = False
                        break
                    if not self._stop_event.is_set():
                        self.finish_voice(playback["token"], item["key"])
                        spoken += 1
                else:
                    if paused_sessions and deferred > 0:
                        deferred -= 1
            finally:
                try:
                    if paused_sessions:
                        self._get_media_controller().resume_sessions(paused_sessions)
                finally:
                    self.finish_voice(playback["token"])

        self._voice_waiting_for_audio = bool(deferred)
        if deferred:
            reason = "audio_busy_or_unknown"
            if self._store.get_state("last_voice_wait_reason") != reason:
                self._store.set_state("last_voice_wait_reason", reason)
            monotonic = time.monotonic()
            if monotonic - self._last_voice_wait_log >= 120.0:
                self._last_voice_wait_log = monotonic
                logger.info(
                    (
                        "Pending background voice alerts (%d) deferred until system "
                        "audio is idle"
                    ),
                    deferred,
                )
        elif spoken and self._store.get_state("last_voice_wait_reason"):
            self._store.set_state("last_voice_wait_reason", "")
        return spoken

    def _run_windows_voice(self) -> None:
        while not self._stop_event.is_set():
            self._voice_wake.clear()
            if self._stop_event.is_set():
                break
            try:
                self._play_pending_windows_voice(now=datetime.now(timezone.utc))
            except Exception as exc:
                logger.warning(
                    "Local briefing audio could not play: %s", type(exc).__name__
                )
            wait = self._poll_interval
            if self._voice_waiting_for_audio:
                wait = min(wait, _VOICE_AUDIO_RETRY_SECONDS)
            self._voice_wake.wait(wait)


__all__ = [
    "BRIEFING_HOURS_IST",
    "PersonalService",
    "assess_outbound_sensitivity",
    "broadcast_task_event",
    "collect_briefing_summary",
    "execute_approved_outbound_email",
    "get_channel_status",
    "latest_due_briefing_slot",
    "next_briefing_ist",
    "send_self_email",
    "send_windows_toast",
    "subscribe_task_events",
    "unsubscribe_task_events",
]
