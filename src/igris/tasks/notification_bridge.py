"""Sender-only Windows notification bridge ingest, classification, and status.

Supports free, sender-only alerts for WhatsApp and Instagram when the user's
own Windows session receives an attributable notification via the packaged
Windows ``UserNotificationListener`` bridge (``deploy/windows/notification-bridge``).

Privacy and safety guarantees:
- Never accepts, reads, logs, returns, or persists private message body/preview
  text. Any payload keys outside the strict sender-only allowlist are dropped.
- Never guesses a sender from hidden/redacted/generic previews or ambiguous
  browser notifications.
- Never scrapes inboxes/browsers, calls paid APIs, requests passwords, sends
  replies, or changes Windows privacy settings.
- Authenticates local loopback ingest with a random owner-only token stored in
  ``<get_config_dir()>/notification_bridge.json``.
"""

from __future__ import annotations

import hmac
import json
import os
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from igris.core.paths import get_config_dir
from igris.security.file_utils import secure_write_json
from igris.tasks.store import TaskStore

BRIDGE_CONFIG_NAME = "notification_bridge.json"
BRIDGE_TOKEN_HEADER = "X-Igris-Bridge-Token"
BRIDGE_HEARTBEAT_STALE_SECONDS = 120

WHATSAPP_KIND = "whatsapp_sender"
INSTAGRAM_KIND = "instagram_sender"
BRIDGE_KINDS = frozenset({WHATSAPP_KIND, INSTAGRAM_KIND})

ALLOWED_INGEST_KEYS = frozenset(
    {"app_id", "app_name", "title", "sender", "event_id", "timestamp"}
)
ALLOWED_STATUS_STATES = frozenset(
    {
        "supported_ready",
        "package_identity_required",
        "permission_denied",
        "permission_unspecified",
        "bridge_not_running",
        "absent_desktop_app",
        "unattributable_hidden_preview",
        "no_attributable_notifications",
    }
)

ANDROID_FALLBACK_GUIDANCE = (
    "Only if Windows desktop/web notifications are unavailable or hide sender names, "
    "consider an opt-in local Android NotificationListenerService bridge with "
    "authenticated local pairing. Do not scrape inboxes/browsers or use paid APIs."
)

_BROWSER_TOKENS = (
    "chrome",
    "msedge",
    "microsoft edge",
    "firefox",
    "brave",
    "opera",
    "vivaldi",
    "arc",
)
_WHATSAPP_AUMI_PREFIXES = (
    "5319275a.whatsappdesktop_",
    "5319275a.whatsappdesktop!",
    "5319275a.51895fa4ea97f_",  # WhatsApp Beta Store package family
)
_WHATSAPP_AUMI_EXACT = frozenset({"5319275a.whatsappdesktop", "whatsapp.desktop"})
_INSTAGRAM_AUMI_PREFIXES = (
    "facebook.instagrambeta_",
    "facebook.instagram_",
)
_INSTAGRAM_AUMI_EXACT = frozenset({"facebook.instagrambeta", "facebook.instagram"})

_WHATSAPP_DISPLAY_NAMES = frozenset({"whatsapp", "whatsapp beta", "whatsapp desktop"})
_INSTAGRAM_DISPLAY_NAMES = frozenset({"instagram", "instagram direct"})

_GENERIC_HIDDEN_TITLES = frozenset(
    {
        "",
        "whatsapp",
        "whatsapp beta",
        "whatsapp desktop",
        "instagram",
        "instagram direct",
        "new message",
        "new messages",
        "message",
        "messages",
        "unread message",
        "unread messages",
        "notification",
        "new notification",
        "new notifications",
        "you have a new message",
        "you have new messages",
        "someone sent you a message",
        "content hidden",
        "preview hidden",
        "hidden preview",
        "open to view",
        "tap to view",
        "sent you a message",
    }
)
_GENERIC_COUNT_RE = re.compile(
    r"^(?:\d+\s+(?:new\s+|unread\s+)?messages?|messages?\s+from\s+\d+\s+chats?|\d+\s+notifications?)$",
    re.IGNORECASE,
)

_MAX_SENDER_LEN = 80
_MAX_EVENT_ID_LEN = 128


def _bridge_config_path() -> Path:
    return get_config_dir() / BRIDGE_CONFIG_NAME


def _read_bridge_config() -> Dict[str, Any]:
    path = _bridge_config_path()
    if not path.exists() or path.is_symlink():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def ensure_bridge_token() -> str:
    """Load or create a random local-only bridge ingest token (0o600)."""
    data = _read_bridge_config()
    token = data.get("token")
    if isinstance(token, str) and len(token) >= 32:
        return token
    token = secrets.token_urlsafe(32)
    data["token"] = token
    data.setdefault("notify_all_senders", False)
    secure_write_json(_bridge_config_path(), data, mode=0o600)
    return token


def verify_bridge_token(candidate: Optional[str]) -> bool:
    if not isinstance(candidate, str) or not candidate:
        return False
    data = _read_bridge_config()
    expected = data.get("token")
    if not isinstance(expected, str) or len(expected) < 32:
        return False
    return hmac.compare_digest(expected, candidate)


def _sanitize_sender_label(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    # Take only the first line so a multi-line header can never carry message body.
    first_line = raw.replace("\r\n", "\n").replace("\r", "\n").split("\n", 1)[0]
    cleaned = "".join(ch for ch in first_line if ord(ch) >= 0x20 and ord(ch) != 0x7F)
    collapsed = " ".join(cleaned.split()).strip()
    return collapsed[:_MAX_SENDER_LEN]


def _classify_app(app_id: str, app_name: str) -> Tuple[Optional[str], Optional[str]]:
    combined_id = (app_id or "").strip().casefold()
    combined_name = " ".join((app_name or "").casefold().split())
    # Refuse ambiguous browser notifications instead of guessing source/sender.
    if any(tok in combined_id or tok in combined_name for tok in _BROWSER_TOKENS):
        return None, "unattributable_browser_notification"
    # Require anchored official native package identity OR exact display name
    # (when no conflicting app_id is present) so spoofed apps cannot inject alerts.
    if combined_id in _WHATSAPP_AUMI_EXACT or combined_id.startswith(
        _WHATSAPP_AUMI_PREFIXES
    ):
        return WHATSAPP_KIND, None
    if combined_id in _INSTAGRAM_AUMI_EXACT or combined_id.startswith(
        _INSTAGRAM_AUMI_PREFIXES
    ):
        return INSTAGRAM_KIND, None
    if not combined_id and combined_name in _WHATSAPP_DISPLAY_NAMES:
        return WHATSAPP_KIND, None
    if not combined_id and combined_name in _INSTAGRAM_DISPLAY_NAMES:
        return INSTAGRAM_KIND, None
    return None, "unsupported_app"


def classify_and_sanitize_notification(
    *,
    app_id: str = "",
    app_name: str = "",
    title: str = "",
) -> Tuple[str, Optional[str], Optional[str]]:
    "Return ``(status, watch_kind, sender_label)`` without inspecting message bodies."
    kind, app_err = _classify_app(app_id, app_name)
    if kind is None:
        return app_err or "unsupported_app", None, None

    sender = _sanitize_sender_label(title)
    norm = sender.casefold()
    if (
        not sender
        or norm in _GENERIC_HIDDEN_TITLES
        or _GENERIC_COUNT_RE.fullmatch(norm)
    ):
        return "unattributable_hidden_preview", kind, None

    return "attributable", kind, sender


def _parse_event_timestamp(raw: Any) -> datetime:
    if isinstance(raw, str) and raw.strip():
        candidate = raw.strip().replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(candidate)
            if dt.tzinfo is None or dt.utcoffset() is None:
                return dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def _extract_allowlisted_payload(payload: Any) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    # Strictly ignore body/text/message/preview or any unexpected keys.
    return {key: payload[key] for key in ALLOWED_INGEST_KEYS if key in payload}


def record_bridge_heartbeat(
    store: TaskStore,
    state: str,
    *,
    detail: str = "",
    apps_seen: Optional[list[str]] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Persist non-secret Windows bridge availability state in ``TaskStore``."""
    safe_state = state if state in ALLOWED_STATUS_STATES else "bridge_not_running"
    safe_apps = [app for app in (apps_seen or []) if app in {"whatsapp", "instagram"}]
    record = {
        "state": safe_state,
        "detail": _sanitize_sender_label(detail)[:160],
        "apps_seen": sorted(set(safe_apps)),
        "updated_at": (now or datetime.now(timezone.utc))
        .astimezone(timezone.utc)
        .isoformat(),
    }
    store.set_state("notification_bridge_state", json.dumps(record))
    return record


def get_bridge_status(
    store: TaskStore, *, now: Optional[datetime] = None
) -> Dict[str, Any]:
    """Return non-secret bridge capability, consent, and delivery status."""
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    config = _read_bridge_config()
    token_configured = (
        isinstance(config.get("token"), str) and len(config.get("token", "")) >= 32
    )
    notify_all = bool(config.get("notify_all_senders", False))

    raw_state = store.get_state("notification_bridge_state", "") or ""
    heartbeat: Dict[str, Any] = {}
    if raw_state:
        try:
            parsed = json.loads(raw_state)
            if isinstance(parsed, dict):
                heartbeat = parsed
        except json.JSONDecodeError:
            heartbeat = {}

    state = str(heartbeat.get("state") or "")
    updated_raw = str(heartbeat.get("updated_at") or "")
    fresh = False
    if updated_raw:
        try:
            updated_dt = datetime.fromisoformat(updated_raw.replace("Z", "+00:00"))
            if updated_dt.tzinfo is None:
                updated_dt = updated_dt.replace(tzinfo=timezone.utc)
            fresh = (
                current - updated_dt
            ).total_seconds() <= BRIDGE_HEARTBEAT_STALE_SECONDS
        except ValueError:
            fresh = False

    if os.name != "nt" and not heartbeat:
        effective = "package_identity_required"
        detail = "Windows UserNotificationListener is only available on Windows."
    elif not heartbeat or (state == "supported_ready" and not fresh):
        effective = "bridge_not_running"
        detail = (
            "Packaged Windows notification bridge is not currently reporting. "
            "Register the sparse package in deploy/windows/notification-bridge and "
            "grant consent once."
        )
    else:
        effective = state if state in ALLOWED_STATUS_STATES else "bridge_not_running"
        detail = str(heartbeat.get("detail") or "")

    watches = [w for w in store.list_activity_watches() if w["kind"] in BRIDGE_KINDS]
    return {
        "platform": os.name,
        "bridge_token_configured": token_configured,
        "notify_all_senders": notify_all,
        "state": effective,
        "heartbeat_fresh": fresh,
        "detail": detail,
        "apps_seen": heartbeat.get("apps_seen") or [],
        "watched_senders_count": len(watches),
        "updated_at": updated_raw or None,
        "delivery_supported": effective == "supported_ready" and fresh,
        "message_content_stored": False,
        "android_fallback_note": ANDROID_FALLBACK_GUIDANCE,
    }


def ingest_sender_event(
    store: TaskStore,
    payload: Any,
    *,
    publish_fn: Optional[Callable[[Dict[str, Any]], None]] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Validate, sanitize, deduplicate, and optionally alert on a sender-only event."""
    clean = _extract_allowlisted_payload(payload)
    raw_title = clean.get("sender") if "sender" in clean else clean.get("title", "")
    classification, kind, sender = classify_and_sanitize_notification(
        app_id=str(clean.get("app_id") or ""),
        app_name=str(clean.get("app_name") or ""),
        title=str(raw_title or ""),
    )
    if classification == "unattributable_hidden_preview" and kind is not None:
        record_bridge_heartbeat(
            store,
            "unattributable_hidden_preview",
            detail="Notification arrived without an attributable sender preview.",
            apps_seen=["whatsapp" if kind == WHATSAPP_KIND else "instagram"],
            now=now,
        )
        return {
            "accepted": False,
            "status": "unattributable_hidden_preview",
            "alerted": False,
        }
    if classification != "attributable" or kind is None or sender is None:
        return {"accepted": False, "status": classification, "alerted": False}

    event_id_raw = str(clean.get("event_id") or "").strip()
    if (
        not event_id_raw
        or len(event_id_raw) > _MAX_EVENT_ID_LEN
        or any(ord(ch) < 0x20 for ch in event_id_raw)
    ):
        return {"accepted": False, "status": "invalid_event_id", "alerted": False}

    published_at = _parse_event_timestamp(clean.get("timestamp"))
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    app_label = "whatsapp" if kind == WHATSAPP_KIND else "instagram"
    record_bridge_heartbeat(
        store,
        "supported_ready",
        detail="Receiving attributable sender-only notifications.",
        apps_seen=[app_label],
        now=current,
    )

    # Match saved sender watches strictly by exact normalized sender label.
    norm_sender = sender.casefold()
    matches = [
        w
        for w in store.list_activity_watches()
        if w["kind"] == kind
        and " ".join(str(w["target"]).casefold().split()) == norm_sender
    ]
    watch = matches[0] if matches else None

    if watch is not None and watch.get("paused"):
        return {
            "accepted": True,
            "status": "paused",
            "source": app_label,
            "alerted": False,
        }

    if watch is None:
        config = _read_bridge_config()
        if not config.get("notify_all_senders", False):
            return {
                "accepted": True,
                "status": "sender_not_watched",
                "source": app_label,
                "alerted": False,
            }
        # Only when user explicitly opted in to all senders for this app.
        watch = store.add_activity_watch(kind, sender, now=published_at)

    title = "New WhatsApp message" if kind == WHATSAPP_KIND else "New Instagram message"
    body = f"From {sender}"
    notification = store.record_activity_notification(
        watch["id"],
        event_id_raw,
        published_at,
        title,
        body,
        now=current,
    )
    if notification is None:
        return {
            "accepted": True,
            "status": "duplicate_or_before_watch",
            "source": app_label,
            "alerted": False,
        }
    if publish_fn is not None:
        publish_fn(notification)
    return {
        "accepted": True,
        "status": "alerted",
        "source": app_label,
        "alerted": True,
        "notification_id": notification["id"],
    }


__all__ = [
    "ANDROID_FALLBACK_GUIDANCE",
    "BRIDGE_CONFIG_NAME",
    "BRIDGE_KINDS",
    "BRIDGE_TOKEN_HEADER",
    "INSTAGRAM_KIND",
    "WHATSAPP_KIND",
    "classify_and_sanitize_notification",
    "ensure_bridge_token",
    "get_bridge_status",
    "ingest_sender_event",
    "record_bridge_heartbeat",
    "verify_bridge_token",
]
