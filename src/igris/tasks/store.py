"""SQLite-backed store for chat-independent tasks, reminders, and notifications."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from igris.core.config import DEFAULT_CONFIG_DIR
from igris.tools.approval_store import (
    STATUS_APPROVED,
    STATUS_EXECUTED,
    TIER_HIGH,
    ApprovalStore,
    PendingAction,
)

IST = ZoneInfo("Asia/Kolkata")

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS personal_tasks (
    id           TEXT PRIMARY KEY,
    title        TEXT NOT NULL,
    notes        TEXT NOT NULL DEFAULT '',
    due_at       TEXT,
    remind_at    TEXT,
    reminded_at  TEXT,
    status       TEXT NOT NULL DEFAULT 'active',
    completed_at TEXT,
    deleted_at   TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS task_notifications (
    id           TEXT PRIMARY KEY,
    kind         TEXT NOT NULL,
    title        TEXT NOT NULL,
    body         TEXT NOT NULL,
    speak_text   TEXT NOT NULL DEFAULT '',
    task_id      TEXT,
    channels_json TEXT NOT NULL DEFAULT '{}',
    created_at   TEXT NOT NULL,
    acknowledged INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS personal_state (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS heard_briefing_updates (
    fingerprint TEXT PRIMARY KEY,
    heard_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS muted_update_topics (topic TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS notification_followups (
    notification_id TEXT PRIMARY KEY, due_at TEXT NOT NULL, claimed INTEGER NOT NULL
        DEFAULT 0
);
CREATE TABLE IF NOT EXISTS personal_activity_watches (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, target TEXT NOT NULL,
    created_at TEXT NOT NULL, last_checked_at TEXT, last_error TEXT,
    baseline_at TEXT, resolved_channel_id TEXT,
    error_count INTEGER NOT NULL DEFAULT 0, backoff_until TEXT,
    paused INTEGER NOT NULL DEFAULT 0, label TEXT,
    UNIQUE (kind, target)
);
CREATE TABLE IF NOT EXISTS personal_activity_seen (
    watch_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    seen_at TEXT NOT NULL,
    PRIMARY KEY (watch_id, event_id)
);
"""

_REL_RE = re.compile(
    r"^in\s+(\d+)\s*(m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days)$",
    re.IGNORECASE,
)
_DAY_TIME_RE = re.compile(
    r"^(today|tomorrow)\s*(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?$",
    re.IGNORECASE,
)
_TIME_ONLY_RE = re.compile(
    r"^(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)$",
    re.IGNORECASE,
)
_TIME_24_RE = re.compile(r"^(?:at\s+)?(\d{1,2}):(\d{2})$")
_DATE_TIME_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})(?:\s+|T)(\d{1,2})(?::(\d{2}))?\s*(am|pm)?$",
    re.IGNORECASE,
)


def _now_utc(now: Optional[datetime] = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=IST).astimezone(timezone.utc)
    return now.astimezone(timezone.utc)


def _parse_clock(
    hour_str: str, minute_str: Optional[str], ampm: Optional[str]
) -> tuple[int, int]:
    hour = int(hour_str)
    minute = int(minute_str or 0)
    if minute < 0 or minute > 59:
        raise ValueError(f"Invalid minute: {minute}")
    if ampm:
        suffix = ampm.lower()
        if hour < 1 or hour > 12:
            raise ValueError(f"Invalid 12-hour value: {hour}")
        if suffix == "am":
            hour = 0 if hour == 12 else hour
        elif suffix == "pm":
            hour = 12 if hour == 12 else hour + 12
    elif hour < 0 or hour > 23:
        raise ValueError(f"Invalid 24-hour value: {hour}")
    return hour, minute


def parse_ist_datetime(raw: str, *, now: Optional[datetime] = None) -> str:
    """Parse an ISO-8601 or natural IST time expression into UTC ISO-8601."""
    text = (raw or "").strip()
    if not text:
        raise ValueError("Empty date/time string")

    ref_utc = _now_utc(now)
    ref_ist = ref_utc.astimezone(IST)

    # ISO-8601 (with or without explicit offset)
    iso_candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(iso_candidate)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=IST)
        return parsed.astimezone(timezone.utc).isoformat()
    except ValueError:
        pass

    normalized = re.sub(r"\s+", " ", text.replace(",", " ")).strip()
    normalized = re.sub(r"\s+IST$", "", normalized, flags=re.IGNORECASE).strip()

    m = _REL_RE.match(normalized)
    if m:
        amount = int(m.group(1))
        unit = m.group(2).lower()
        if unit.startswith("m"):
            target = ref_utc + timedelta(minutes=amount)
        elif unit.startswith("h"):
            target = ref_utc + timedelta(hours=amount)
        else:
            target = ref_utc + timedelta(days=amount)
        return target.isoformat()

    m = _DAY_TIME_RE.match(normalized)
    if m:
        day_kw = m.group(1).lower()
        hour, minute = _parse_clock(m.group(2), m.group(3), m.group(4))
        base_date = ref_ist.date() + (
            timedelta(days=1) if day_kw == "tomorrow" else timedelta(0)
        )
        target_ist = datetime(
            base_date.year, base_date.month, base_date.day, hour, minute, tzinfo=IST
        )
        return target_ist.astimezone(timezone.utc).isoformat()

    m = _DATE_TIME_RE.match(normalized)
    if m:
        date_part = datetime.strptime(m.group(1), "%Y-%m-%d").date()
        hour, minute = _parse_clock(m.group(2), m.group(3), m.group(4))
        target_ist = datetime(
            date_part.year, date_part.month, date_part.day, hour, minute, tzinfo=IST
        )
        return target_ist.astimezone(timezone.utc).isoformat()

    m = _TIME_ONLY_RE.match(normalized) or _TIME_24_RE.match(normalized)
    if m:
        ampm = m.group(3) if m.lastindex and m.lastindex >= 3 else None
        hour, minute = _parse_clock(m.group(1), m.group(2), ampm)
        target_ist = datetime(
            ref_ist.year, ref_ist.month, ref_ist.day, hour, minute, tzinfo=IST
        )
        if target_ist <= ref_ist:
            target_ist += timedelta(days=1)
        return target_ist.astimezone(timezone.utc).isoformat()

    raise ValueError(
        (
            "Unrecognized date/time '"
            f"{raw}"
            "'. Use ISO-8601 or e.g. 'today 5:30 PM', 'tomorrow 9 AM', 'in 30 "
            "minutes', or '2026-12-21 13:00'."
        )
    )


def format_ist_datetime(iso_str: Optional[str]) -> str:
    """Format a UTC ISO-8601 timestamp as a readable IST string."""
    if not iso_str:
        return ""
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        local_dt = dt.astimezone(IST)
        return local_dt.strftime("%Y-%m-%d %I:%M %p IST")
    except ValueError:
        return str(iso_str)


class TaskStore:
    """Persistent SQLite store for user tasks, reminders, and notifications.

    Tasks are stored independently of chat sessions. Marking a task done or
    deleted removes it from the active list with no recovery back to active.
    Rows are never automatically purged; permanent deletion requires an
    approved ``TIER_HIGH`` action in :class:`ApprovalStore`.
    """

    def __init__(self, db_path: str | Path = "") -> None:
        resolved = Path(db_path) if db_path else (DEFAULT_CONFIG_DIR / "tasks.db")
        resolved.parent.mkdir(parents=True, exist_ok=True)
        self._db_path = str(resolved)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            self._db_path, timeout=30.0, check_same_thread=False
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout=15000")
        mode = self._conn.execute("PRAGMA journal_mode").fetchone()
        if not mode or str(mode[0]).lower() != "wal":
            self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA_SQL)
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            columns = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(personal_tasks)")
            }
            if "remind_daily_at" not in columns:
                self._conn.execute(
                    "ALTER TABLE personal_tasks ADD COLUMN remind_daily_at TEXT"
                )
            if "request_id" not in columns:
                self._conn.execute(
                    "ALTER TABLE personal_tasks ADD COLUMN request_id TEXT"
                )
            self._conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS task_request "
                "ON personal_tasks(request_id) WHERE request_id IS NOT NULL"
            )
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS local_notes "
                "(title_key TEXT PRIMARY KEY, title TEXT NOT NULL, "
                "content TEXT NOT NULL)"
            )
            self.reminders_changed = threading.Event()
            watch_columns = {
                row["name"]
                for row in self._conn.execute(
                    "PRAGMA table_info(personal_activity_watches)"
                )
            }
            for col_name, col_def in (
                ("baseline_at", "TEXT"),
                ("resolved_channel_id", "TEXT"),
                ("error_count", "INTEGER NOT NULL DEFAULT 0"),
                ("backoff_until", "TEXT"),
                ("paused", "INTEGER NOT NULL DEFAULT 0"),
                ("label", "TEXT"),
            ):
                if col_name not in watch_columns:
                    self._conn.execute(
                        (
                            "ALTER TABLE personal_activity_watches ADD COLUMN "
                            f"{col_name}"
                            " "
                            f"{col_def}"
                        )
                    )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @staticmethod
    def _row_to_task(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d.pop("request_id", None)
        d["due_at_ist"] = format_ist_datetime(d.get("due_at"))
        d["remind_at_ist"] = format_ist_datetime(d.get("remind_at"))
        return d

    @staticmethod
    def _row_to_notif(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        raw_ch = d.pop("channels_json", "{}")
        try:
            d["channels"] = json.loads(raw_ch) if raw_ch else {}
        except (TypeError, json.JSONDecodeError):
            d["channels"] = {}
        d["acknowledged"] = bool(d.get("acknowledged"))
        d["created_at_ist"] = format_ist_datetime(d.get("created_at"))
        return d

    @staticmethod
    def _row_to_watch(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["paused"] = bool(d.get("paused"))
        return d

    def add_activity_watch(
        self,
        kind: str,
        target: str,
        *,
        now: Optional[datetime] = None,
        label: str = "",
    ) -> Dict[str, Any]:
        label = " ".join(label.split())[:160]
        with self._lock, self._conn:
            if kind == "youtube":
                # Reuse an existing watch when the same UC channel ID was already
                # resolved from a @handle.
                existing_resolved = self._conn.execute(
                    """SELECT * FROM personal_activity_watches
                       WHERE kind = 'youtube' AND (target = ? OR resolved_channel_id =
                           ?)
                       ORDER BY created_at, id LIMIT 1""",
                    (target, target),
                ).fetchone()
                if existing_resolved is not None:
                    watch = self._row_to_watch(existing_resolved)
                    if label and not watch["label"]:
                        self._conn.execute(
                            (
                                "UPDATE personal_activity_watches SET label = ? WHERE "
                                "id = ?"
                            ),
                            (label, watch["id"]),
                        )
                        watch["label"] = label
                    return watch
            elif kind in {"whatsapp_sender", "instagram_sender"}:
                norm_target = " ".join(str(target).casefold().split())
                candidates = self._conn.execute(
                    (
                        "SELECT * FROM personal_activity_watches WHERE kind = ? ORDER "
                        "BY created_at, id"
                    ),
                    (kind,),
                ).fetchall()
                for candidate in candidates:
                    if (
                        " ".join(str(candidate["target"]).casefold().split())
                        == norm_target
                    ):
                        return self._row_to_watch(candidate)
            self._conn.execute(
                """INSERT INTO personal_activity_watches (id, kind, target, created_at,
                    paused, label)
                   VALUES (?, ?, ?, ?, 0, ?) ON CONFLICT(kind, target) DO NOTHING""",
                (
                    uuid.uuid4().hex[:12],
                    kind,
                    target,
                    _now_utc(now).isoformat(),
                    label or None,
                ),
            )
            row = self._conn.execute(
                "SELECT * FROM personal_activity_watches WHERE kind = ? AND target = ?",
                (kind, target),
            ).fetchone()
            return self._row_to_watch(row)

    def get_activity_watch(self, watch_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM personal_activity_watches WHERE id = ?", (watch_id,)
            ).fetchone()
        return self._row_to_watch(row) if row is not None else None

    def list_activity_watches(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM personal_activity_watches ORDER BY created_at, id"
            ).fetchall()
        return [self._row_to_watch(row) for row in rows]

    def find_activity_watches_by_target(
        self, target: str, *, kinds: List[str] | tuple[str, ...]
    ) -> List[Dict[str, Any]]:
        """Match saved watches by target (or resolved YouTube channel ID /
        normalizedsender).
        """
        if not kinds:
            return []
        norm_text = " ".join(str(target).casefold().split())
        matches: List[Dict[str, Any]] = []
        for watch in self.list_activity_watches():
            if watch["kind"] not in kinds:
                continue
            w_target = str(watch["target"])
            if watch["kind"] == "youtube":
                resolved = str(watch.get("resolved_channel_id") or "")
                if w_target.casefold() == norm_text or (
                    resolved and resolved.casefold() == norm_text
                ):
                    matches.append(watch)
            elif watch["kind"] in {"whatsapp_sender", "instagram_sender"}:
                if " ".join(w_target.casefold().split()) == norm_text:
                    matches.append(watch)
            elif w_target.casefold() == norm_text:
                matches.append(watch)
        return matches

    def set_activity_watch_paused(
        self, watch_id: str, paused: bool
    ) -> Optional[Dict[str, Any]]:
        """Pause or resume one watch while preserving baselines, resolved IDs, andseen
        history.
        """
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE personal_activity_watches SET paused = ? WHERE id = ?",
                (1 if paused else 0, watch_id),
            )
            if cur.rowcount != 1:
                return None
            row = self._conn.execute(
                "SELECT * FROM personal_activity_watches WHERE id = ?", (watch_id,)
            ).fetchone()
        return self._row_to_watch(row) if row is not None else None

    def set_activity_watches_paused(
        self, paused: bool, *, kinds: Optional[List[str] | tuple[str, ...]] = None
    ) -> int:
        """Pause or resume all watches or a specific source group without alteringseen
        history.
        """
        flag = 1 if paused else 0
        with self._lock, self._conn:
            if kinds:
                placeholders = ",".join("?" for _ in kinds)
                cur = self._conn.execute(
                    (
                        "UPDATE personal_activity_watches SET paused = ? WHERE kind IN "
                        "("
                        f"{placeholders}"
                        ")"
                    ),
                    (flag, *kinds),
                )
            else:
                cur = self._conn.execute(
                    "UPDATE personal_activity_watches SET paused = ?",
                    (flag,),
                )
            return int(cur.rowcount)

    def remove_activity_watch(self, watch_id: str) -> bool:
        with self._lock, self._conn:
            self._conn.execute(
                "DELETE FROM personal_activity_seen WHERE watch_id = ?", (watch_id,)
            )
            return (
                self._conn.execute(
                    "DELETE FROM personal_activity_watches WHERE id = ?", (watch_id,)
                ).rowcount
                == 1
            )

    def mark_activity_watch(
        self,
        watch_id: str,
        *,
        error: Optional[str] = None,
        backoff_until: Optional[datetime] = None,
        error_count: Optional[int] = None,
        now: Optional[datetime] = None,
    ) -> None:
        checked_at = _now_utc(now).isoformat()
        with self._lock, self._conn:
            if error is None:
                self._conn.execute(
                    """UPDATE personal_activity_watches
                       SET last_checked_at = ?, last_error = NULL, error_count = 0,
                           backoff_until = NULL
                       WHERE id = ?""",
                    (checked_at, watch_id),
                )
            else:
                backoff_iso = (
                    _now_utc(backoff_until).isoformat()
                    if backoff_until is not None
                    else None
                )
                if error_count is None:
                    self._conn.execute(
                        """UPDATE personal_activity_watches
                           SET last_checked_at = ?, last_error = ?, error_count =
                               error_count + 1, backoff_until = ?
                           WHERE id = ?""",
                        (checked_at, error, backoff_iso, watch_id),
                    )
                else:
                    self._conn.execute(
                        """UPDATE personal_activity_watches
                           SET last_checked_at = ?, last_error = ?, error_count = ?,
                               backoff_until = ?
                           WHERE id = ?""",
                        (
                            checked_at,
                            error,
                            max(0, int(error_count)),
                            backoff_iso,
                            watch_id,
                        ),
                    )

    def set_activity_watch_resolved_id(
        self, watch_id: str, resolved_channel_id: str
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                (
                    "UPDATE personal_activity_watches SET resolved_channel_id = ? "
                    "WHERE id = ?"
                ),
                (resolved_channel_id, watch_id),
            )

    def baseline_activity_watch(
        self,
        watch_id: str,
        event_ids: List[str],
        *,
        now: Optional[datetime] = None,
        dedup_scope: Optional[str] = None,
    ) -> None:
        """Mark older initial upload IDs seen silently so first-run polling skips
        pre-existing uploads.
        """
        stamp = _now_utc(now).isoformat()
        scope = dedup_scope or watch_id
        with self._lock, self._conn:
            self._conn.executemany(
                (
                    "INSERT OR IGNORE INTO personal_activity_seen (watch_id, event_id, "
                    "seen_at) VALUES (?, ?, ?)"
                ),
                ((scope, eid, stamp) for eid in event_ids if eid),
            )
            self._conn.execute(
                (
                    "UPDATE personal_activity_watches SET baseline_at = "
                    "COALESCE(baseline_at, ?) WHERE id = ?"
                ),
                (stamp, watch_id),
            )

    def record_activity_notification(
        self,
        watch_id: str,
        event_id: str,
        published_at: datetime,
        title: str,
        body: str,
        *,
        now: Optional[datetime] = None,
        quiet_hours: bool = False,
        require_after_created: bool = True,
        dedup_scope: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Persist a deduplicated activity alert keyed by canonical scope (or
        watch_id) and event_id.
        """
        if not event_id or published_at.utcoffset() is None:
            return None
        stamp = _now_utc(now).isoformat()
        published_iso = _now_utc(published_at).isoformat()
        scope = dedup_scope or watch_id
        notif_id = uuid.uuid5(
            uuid.NAMESPACE_URL, f"igris:activity:{scope}:{event_id}"
        ).hex
        voice_info: Dict[str, Any] = {"enabled": True, "backend": "kokoro"}
        if quiet_hours:
            voice_info["status"] = "suppressed_quiet_hours"
        channels = {
            "in_app": {"enabled": True, "status": "delivered"},
            "voice": voice_info,
            "windows_toast": {"enabled": True, "status": "pending"},
            "email": {"enabled": False, "status": "skipped"},
            "quiet_hours": bool(quiet_hours),
        }
        with self._lock, self._conn:
            watch_row = self._conn.execute(
                (
                    "SELECT created_at, kind, paused FROM personal_activity_watches "
                    "WHERE id = ?"
                ),
                (watch_id,),
            ).fetchone()
            if watch_row is None or bool(watch_row["paused"]):
                return None
            if require_after_created and watch_row["created_at"] > published_iso:
                return None
            seen_cur = self._conn.execute(
                (
                    "INSERT OR IGNORE INTO personal_activity_seen (watch_id, event_id, "
                    "seen_at) VALUES (?, ?, ?)"
                ),
                (scope, event_id, stamp),
            )
            if seen_cur.rowcount != 1:
                return None
            source = {
                "youtube": "YouTube",
                "telegram_channel": "Telegram",
                "telegram_sender": "Telegram",
                "whatsapp_sender": "WhatsApp",
                "instagram_sender": "Instagram",
            }.get(watch_row["kind"], "Igris")
            important = watch_row["kind"] in {
                "telegram_sender",
                "whatsapp_sender",
                "instagram_sender",
            }
            channels.update(source_app=source, important=important)
            inserted = self._conn.execute(
                """INSERT INTO task_notifications
                       (id, kind, title, body, speak_text, channels_json, created_at)
                   VALUES (?, 'activity', ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO NOTHING""",
                (
                    notif_id,
                    title,
                    body,
                    f"{title}. {body.splitlines()[0]}",
                    json.dumps(channels),
                    stamp,
                ),
            )
            if inserted.rowcount != 1:
                return None
            if important:
                self._schedule_followup(notif_id, _now_utc(now), 15)
        return self.notification(notif_id)

    def record_notification_toast(
        self, notification: Dict[str, Any], toast: Dict[str, Any]
    ) -> None:
        self.record_notification_channels(notification, {"windows_toast": toast})

    def record_notification_channels(
        self, notification: Dict[str, Any], updates: Dict[str, Any]
    ) -> None:
        with self._lock, self._conn:
            current = self._conn.execute(
                "SELECT channels_json FROM task_notifications WHERE id = ?",
                (notification["id"],),
            ).fetchone()
            if current is None:
                return
            stored_channels = json.loads(current["channels_json"] or "{}")
            channels = {**stored_channels, **updates}
            notification["channels"] = channels
            self._conn.execute(
                "UPDATE task_notifications SET channels_json = ? WHERE id = ?",
                (json.dumps(channels), notification["id"]),
            )

    def create_note(self, title: str, content: str) -> bool:
        with self._lock, self._conn:
            cursor = self._conn.execute(
                "INSERT OR IGNORE INTO local_notes VALUES (?, ?, ?)",
                (title.casefold(), title, content),
            )
            return cursor.rowcount == 1

    def read_note(self, title: str) -> Optional[str]:
        with self._lock:
            row = self._conn.execute(
                "SELECT content FROM local_notes WHERE title_key = ?",
                (title.casefold(),),
            ).fetchone()
            return row[0] if row else None

    def next_reminder_delay(self, limit: float) -> float:
        with self._lock:
            due = self._conn.execute(
                "SELECT MIN(remind_at) FROM personal_tasks WHERE status='active' "
                "AND deleted_at IS NULL AND reminded_at IS NULL"
            ).fetchone()[0]
        if not due:
            return limit
        seconds = (datetime.fromisoformat(due) - _now_utc()).total_seconds()
        return min(limit, max(0.05, seconds))

    def add_task(
        self,
        title: str,
        *,
        request_id: str = "",
        notes: str = "",
        due_at: Optional[str] = None,
        remind_at: Optional[str] = None,
        remind_daily_at: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Create and persist an active task independent of chat sessions."""
        clean_title = (title or "").strip()
        if not clean_title:
            raise ValueError("Task title is required.")
        now_iso = _now_utc(now).isoformat()
        due_iso = parse_ist_datetime(due_at, now=now) if due_at else None
        if remind_daily_at and remind_at:
            raise ValueError("Choose either a daily or a one-time reminder.")
        daily = self._daily_time(remind_daily_at)
        remind_iso = (
            parse_ist_datetime(daily or remind_at, now=now)
            if daily or remind_at
            else due_iso
        )
        task_id = uuid.uuid4().hex[:12]

        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            if request_id:
                prior = self._conn.execute(
                    "SELECT * FROM personal_tasks WHERE request_id = ?", (request_id,)
                ).fetchone()
                if prior:
                    if prior["title"] != clean_title:
                        raise ValueError("This request ID belongs to a different task.")
                    return self._row_to_task(prior)
            self._conn.execute(
                """
                INSERT INTO personal_tasks
                    (id, title, notes, due_at, remind_at, reminded_at,
                     status, completed_at, deleted_at, created_at, updated_at,
                         remind_daily_at, request_id)
                VALUES (?, ?, ?, ?, ?, NULL, 'active', NULL, NULL, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    clean_title,
                    (notes or "").strip(),
                    due_iso,
                    remind_iso,
                    now_iso,
                    now_iso,
                    daily,
                    request_id or None,
                ),
            )
            self._conn.commit()
            self.reminders_changed.set()
            row = self._conn.execute(
                "SELECT * FROM personal_tasks WHERE id = ?", (task_id,)
            ).fetchone()
        assert row is not None
        return self._row_to_task(row)

    def add_timer_with_task(
        self, timer_title: str, end: datetime, title: str, request_id: str
    ) -> Dict[str, Any]:
        """One receipt for a local timer and task. Both inserts succeed or neither."""
        stamp = _now_utc().isoformat()
        timer_id = uuid.uuid4().hex[:12]
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            for idx, label in enumerate((timer_title, title)):
                key = f"pair:{idx}:{request_id}" if request_id else None
                if key:
                    prior = self._conn.execute(
                        "SELECT * FROM personal_tasks WHERE request_id = ?", (key,)
                    ).fetchone()
                    if prior:
                        if prior["title"] != label:
                            raise ValueError("Request already used for another action.")
                        if not idx:
                            timer_id = prior["id"]
                        continue
                self._conn.execute(
                    "INSERT INTO personal_tasks "
                    "(id, title, remind_at, created_at, updated_at, request_id) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        uuid.uuid4().hex[:12] if idx else timer_id,
                        label,
                        None if idx else end.isoformat(),
                        stamp,
                        stamp,
                        key,
                    ),
                )
            timer = self.get_task(timer_id)
            if not timer:
                raise ValueError("Check your task list before retrying.")
        self.reminders_changed.set()
        return timer

    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM personal_tasks WHERE id = ?", (task_id,)
            ).fetchone()
        return self._row_to_task(row) if row is not None else None

    def list_active(self) -> List[Dict[str, Any]]:
        """Return only remaining active tasks (never deleted/completed tasks)."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM personal_tasks
                WHERE status = 'active' AND deleted_at IS NULL
                ORDER BY COALESCE(remind_at, due_at, created_at) ASC
                """
            ).fetchall()
        return [self._row_to_task(r) for r in rows]

    def list_deleted(self) -> List[Dict[str, Any]]:
        """Return deleted tasks retained without auto-purge (non-recoverable)."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM personal_tasks
                WHERE status != 'active' OR deleted_at IS NOT NULL
                ORDER BY COALESCE(deleted_at, updated_at) DESC
                """
            ).fetchall()
        return [self._row_to_task(r) for r in rows]

    def update_task(
        self,
        task_id: str,
        *,
        title: Optional[str] = None,
        notes: Optional[str] = None,
        due_at: Optional[str] = None,
        remind_at: Optional[str] = None,
        remind_daily_at: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        """Update an active task's fields or reminder schedule."""
        with self._lock:
            row = self._conn.execute(
                (
                    "SELECT * FROM personal_tasks WHERE id = ? AND status = 'active' "
                    "AND deleted_at IS NULL"
                ),
                (task_id,),
            ).fetchone()
            if row is None:
                return None
            self.reminders_changed.set()
            current = dict(row)
            if remind_at and remind_daily_at:
                raise ValueError("Choose either a daily or a one-time reminder.")
            daily = current["remind_daily_at"]
            if remind_daily_at is not None or remind_at is not None:
                daily = self._daily_time(remind_daily_at)
            new_title = title.strip() if title and title.strip() else current["title"]
            new_notes = notes.strip() if notes is not None else current["notes"]
            new_due = (
                parse_ist_datetime(due_at, now=now)
                if due_at is not None
                else current["due_at"]
            )
            new_remind = (
                parse_ist_datetime(remind_at, now=now)
                if remind_at is not None
                else current["remind_at"]
            )
            if daily and remind_daily_at is not None:
                new_remind = parse_ist_datetime(daily, now=now)
            elif remind_daily_at == "" and remind_at is None:
                new_remind = None
            reminded_at = (
                None
                if remind_at is not None or remind_daily_at is not None
                else current["reminded_at"]
            )
            now_iso = _now_utc(now).isoformat()
            self._conn.execute(
                """
                UPDATE personal_tasks
                SET title = ?, notes = ?, due_at = ?, remind_at = ?, reminded_at = ?,
                    updated_at = ?, remind_daily_at = ?
                WHERE id = ?
                """,
                (
                    new_title,
                    new_notes,
                    new_due,
                    new_remind,
                    reminded_at,
                    now_iso,
                    daily,
                    task_id,
                ),
            )
            self._conn.commit()
            updated = self._conn.execute(
                "SELECT * FROM personal_tasks WHERE id = ?", (task_id,)
            ).fetchone()
        return self._row_to_task(updated) if updated is not None else None

    def complete_or_delete_task(
        self,
        task_id: str,
        *,
        completed: bool = True,
        now: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        """Remove a task from the active list permanently (no recovery to active,
        noauto-purge).
        """
        now_iso = _now_utc(now).isoformat()
        with self._lock:
            row = self._conn.execute(
                (
                    "SELECT * FROM personal_tasks WHERE id = ? AND status = 'active' "
                    "AND deleted_at IS NULL"
                ),
                (task_id,),
            ).fetchone()
            if row is None:
                return None
            completed_at = now_iso if completed else row["completed_at"]
            self._conn.execute(
                """
                UPDATE personal_tasks
                SET status = 'deleted', completed_at = ?, deleted_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (completed_at, now_iso, now_iso, task_id),
            )
            self._conn.commit()
            updated = self._conn.execute(
                "SELECT * FROM personal_tasks WHERE id = ?", (task_id,)
            ).fetchone()
        return self._row_to_task(updated) if updated is not None else None

    def get_due_reminders(
        self, *, now: Optional[datetime] = None
    ) -> List[Dict[str, Any]]:
        """Return active tasks whose remind_at is due and not yet reminded."""
        now_iso = _now_utc(now).isoformat()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM personal_tasks
                WHERE status = 'active' AND deleted_at IS NULL
                  AND remind_at IS NOT NULL AND remind_at <= ?
                  AND reminded_at IS NULL
                ORDER BY remind_at ASC
                """,
                (now_iso,),
            ).fetchall()
        return [self._row_to_task(r) for r in rows]

    @staticmethod
    def _daily_time(value: Optional[str]) -> Optional[str]:
        if not value:
            return None
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
            raise ValueError("Enter the daily reminder time as HH:MM in IST.")
        return value

    def mark_reminded(
        self,
        task_id: str,
        *,
        now: Optional[datetime] = None,
        expected_at: Optional[str] = None,
    ) -> None:
        now_iso = _now_utc(now).isoformat()
        with self._lock:
            row = self._conn.execute(
                (
                    "SELECT remind_at, remind_daily_at FROM personal_tasks WHERE id = "
                    "? AND status = 'active'"
                ),
                (task_id,),
            ).fetchone()
            if row is None or (
                expected_at is not None and expected_at != row["remind_at"]
            ):
                return
            daily = row["remind_daily_at"]
            next_at = parse_ist_datetime(daily, now=now) if daily else row["remind_at"]
            self._conn.execute(
                "UPDATE personal_tasks SET remind_at = ?, reminded_at = ? WHERE id = ?",
                (next_at, None if daily else now_iso, task_id),
            )
            self._conn.commit()

    def request_permanent_delete(
        self,
        task_id: str,
        *,
        approval_store: Optional[ApprovalStore] = None,
    ) -> PendingAction:
        """Queue a per-task TIER_HIGH approval before permanent row deletion."""
        task = self.get_task(task_id)
        if task is None:
            raise KeyError(f"Task '{task_id}' not found")
        store = approval_store or ApprovalStore()
        owns_store = approval_store is None
        try:
            return store.queue_action(
                action_type="task_permanent_delete",
                description=(
                    "Permanently purge task '"
                    f"{task['title']}"
                    "' ("
                    f"{task_id}"
                    ") from tasks.db"
                ),
                payload={
                    "task_id": task_id,
                    "title": task["title"],
                    "status": task["status"],
                },
                permission_key=f"task_permanent_delete:{task_id}",
                tier=TIER_HIGH,
                ttl_hours=1,
            )
        finally:
            if owns_store:
                store.close()

    def permanent_delete_task(
        self,
        task_id: str,
        *,
        approval_id: str,
        approval_store: Optional[ApprovalStore] = None,
    ) -> bool:
        """Permanently purge a task row only after explicit per-task approval."""
        if not approval_id:
            raise PermissionError(
                "Per-task approval_id is required for permanent deletion."
            )
        store = approval_store or ApprovalStore()
        owns_store = approval_store is None
        try:
            action = store.get_action(approval_id)
            if action is None:
                raise PermissionError(f"Approval '{approval_id}' not found.")
            if action.action_type != "task_permanent_delete":
                raise PermissionError(
                    "Approval type does not match task_permanent_delete."
                )
            if action.permission_key != f"task_permanent_delete:{task_id}":
                raise PermissionError("Approval does not match the specified task.")
            if action.status != STATUS_APPROVED:
                raise PermissionError(
                    f"Approval '{approval_id}' is '{action.status}', not 'approved'."
                )

            with self._lock:
                cur = self._conn.execute(
                    "DELETE FROM personal_tasks WHERE id = ?", (task_id,)
                )
                self._conn.commit()
                deleted = cur.rowcount > 0
            store.update_status(approval_id, STATUS_EXECUTED)
            return deleted
        finally:
            if owns_store:
                store.close()

    def record_notification(
        self,
        *,
        kind: str,
        title: str,
        body: str,
        speak_text: str = "",
        task_id: Optional[str] = None,
        channels: Optional[Dict[str, Any]] = None,
        followup_minutes: Optional[int] = None,
        briefing_slot: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        notif_id = uuid.uuid4().hex[:12]
        timestamp = _now_utc(now)
        now_iso = timestamp.isoformat()
        channels = {**(channels or {}), "important": followup_minutes is not None}
        if followup_minutes is not None:
            channels["voice_priority"] = True
        with self._lock, self._conn:
            if briefing_slot:
                claim = self._conn.execute(
                    "INSERT INTO personal_state(key, value) "
                    "VALUES ('last_briefing_slot', ?) ON CONFLICT(key) DO UPDATE "
                    "SET value = excluded.value "
                    "WHERE personal_state.value < excluded.value",
                    (briefing_slot,),
                )
                if not claim.rowcount:
                    return {}
            self._conn.execute(
                """
                INSERT INTO task_notifications
                    (id, kind, title, body, speak_text, task_id, channels_json,
                        created_at, acknowledged)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    notif_id,
                    kind,
                    title,
                    body,
                    speak_text or f"{title}. {body}",
                    task_id,
                    json.dumps(channels),
                    now_iso,
                ),
            )
            if followup_minutes is not None:
                self._schedule_followup(notif_id, timestamp, followup_minutes)
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM task_notifications WHERE id = ?", (notif_id,)
            ).fetchone()
        assert row is not None
        return self._row_to_notif(row)

    def _schedule_followup(
        self, notif_id: str, created_at: datetime, minutes: int
    ) -> None:
        self._conn.execute(
            (
                "INSERT OR IGNORE INTO notification_followups (notification_id, "
                "due_at) VALUES (?, ?)"
            ),
            (notif_id, (created_at + timedelta(minutes=minutes)).isoformat()),
        )

    def mark_notification_important(self, notif_id: str) -> bool:
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT channels_json, created_at FROM task_notifications WHERE id = ?",
                (notif_id,),
            ).fetchone()
            if row is None:
                return False
            channels = json.loads(row["channels_json"] or "{}")
            channels["important"] = True
            channels["voice_priority"] = True
            self._conn.execute(
                "UPDATE task_notifications SET channels_json = ? WHERE id = ?",
                (json.dumps(channels), notif_id),
            )
            self._schedule_followup(
                notif_id, datetime.fromisoformat(row["created_at"]), 15
            )
        return True

    def list_notifications(
        self,
        *,
        kind: Optional[str] = None,
        limit: int = 20,
        before: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        with self._lock:
            query = """SELECT n.*, CASE WHEN f.claimed THEN f.due_at END AS followup_at
                       FROM task_notifications n LEFT JOIN notification_followups f
                       ON n.id = f.notification_id"""
            filters, parameters = [], []
            if kind:
                filters.append("n.kind = ?")
                parameters.append(kind)
            if before:
                filters.append(
                    (
                        "(n.created_at, n.id) < (SELECT created_at, id FROM "
                        "task_notifications WHERE id = ?)"
                    )
                )
                parameters.append(before)
            if filters:
                query += " WHERE " + " AND ".join(filters)
            rows = self._conn.execute(
                query + " ORDER BY n.created_at DESC, n.id DESC LIMIT ?",
                (*parameters, limit),
            ).fetchall()
        return [self._row_to_notif(r) for r in rows]

    def notification(self, notif_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                """SELECT n.*, COALESCE(f.claimed, 0) AS followup_claimed,
                          t.status AS task_status
                   FROM task_notifications n LEFT JOIN notification_followups f ON n.id
                       = f.notification_id
                   LEFT JOIN personal_tasks t ON t.id = n.task_id
                   WHERE n.id = ?""",
                (notif_id,),
            ).fetchone()
        return self._row_to_notif(row) if row is not None else None

    def recent_voice_notifications(
        self, *, now: datetime, since: Optional[datetime] = None, limit: int = 25
    ) -> List[str]:
        """Find unread, unheard deliveries eligible for background playback.

        Filters out already-heard notifications before applying *limit* so a
        burst of 20+ unacknowledged alerts can never hide newer items.
        """
        import hashlib

        now = _now_utc(now)
        followup_start = now - timedelta(days=1)
        # Keep alerts from this worker eligible through a long audio session.
        # Retain the startup cutoff and bound the backlog like follow-ups.
        window_start = (
            max(followup_start, _now_utc(since))
            if since is not None
            else now - timedelta(minutes=10)
        )
        with self._lock:
            rows = self._conn.execute(
                """SELECT n.id, n.kind, n.speak_text, n.channels_json,
                          COALESCE(f.claimed, 0) AS followup_claimed,
                          CASE WHEN f.claimed THEN f.due_at ELSE n.created_at END AS
                              sent_at
                   FROM task_notifications n
                   LEFT JOIN notification_followups f ON n.id = f.notification_id
                   LEFT JOIN personal_tasks t ON t.id = n.task_id
                   WHERE n.kind IN ('reminder', 'briefing', 'login_briefing',
                       'activity', 'app_update', 'script_result')
                     AND n.acknowledged = 0
                     AND (n.task_id IS NULL OR t.status = 'active')
                     AND ((COALESCE(f.claimed, 0) = 0 AND n.created_at BETWEEN ? AND ?)
                          OR (f.claimed = 1 AND f.due_at BETWEEN ? AND ?))
                   ORDER BY sent_at DESC, n.id LIMIT 500""",
                (
                    window_start.isoformat(),
                    now.isoformat(),
                    followup_start.isoformat(),
                    now.isoformat(),
                ),
            ).fetchall()
            heard_keys = {
                r[0]
                for r in self._conn.execute(
                    "SELECT fingerprint FROM heard_briefing_updates"
                ).fetchall()
            }

        eligible: List[str] = []
        for row in reversed(rows):
            if len(eligible) >= limit:
                break
            try:
                channels = json.loads(row["channels_json"] or "{}")
            except (TypeError, json.JSONDecodeError):
                channels = {}
            voice = channels.get("voice") or {}
            if voice.get("enabled") is False or (
                voice.get("status") == "suppressed_quiet_hours"
                and not row["followup_claimed"]
            ):
                continue
            updates = voice.get("updates")
            if isinstance(updates, list):
                item_keys = [
                    str(u.get("key") or "")
                    for u in updates
                    if isinstance(u, dict) and u.get("key")
                ]
                if item_keys and all(k in heard_keys for k in item_keys):
                    # Follow-up nudge on unread briefing has its own key; let
                    # claim_voice decide.
                    if not (row["kind"] == "briefing" and row["followup_claimed"]):
                        continue
                    followup_key = hashlib.sha256(
                        json.dumps(
                            ["notification", row["id"], "followup"], ensure_ascii=False
                        ).encode("utf-8")
                    ).hexdigest()
                    if followup_key in heard_keys:
                        continue
            else:
                identity = (
                    (row["id"], "followup") if row["followup_claimed"] else (row["id"],)
                )
                key = hashlib.sha256(
                    json.dumps(["notification", *identity], ensure_ascii=False).encode(
                        "utf-8"
                    )
                ).hexdigest()
                if key in heard_keys:
                    continue
            eligible.append(row["id"])
        return eligible

    def unheard(self, items: list[dict[str, str]]) -> list[dict[str, str]]:
        with self._lock:
            return [
                item
                for item in items
                if self._conn.execute(
                    "SELECT 1 FROM heard_briefing_updates WHERE fingerprint = ?",
                    (item["key"],),
                ).fetchone()
                is None
            ]

    def record_heard(self, keys: list[str]) -> None:
        now = _now_utc().isoformat()
        with self._lock, self._conn:
            self._conn.executemany(
                "INSERT OR IGNORE INTO heard_briefing_updates VALUES (?, ?)",
                ((key, now) for key in keys),
            )

    def acknowledge_notification(self, notif_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE task_notifications SET acknowledged = 1 WHERE id = ?",
                (notif_id,),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def acknowledge_all_notifications(self) -> int:
        """Atomically mark every unread notification seen without deleting rows."""
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            cur = self._conn.execute(
                "UPDATE task_notifications SET acknowledged = 1 WHERE acknowledged = 0"
            )
            return cur.rowcount

    def briefing_schedule(self) -> Dict[str, Any]:
        """Return the saved IST briefing schedule, defaulting to 13:00 and 21:00."""
        import re

        default_times = ["13:00", "21:00"]
        raw = self.get_state("briefing_schedule")
        if not raw:
            return {"enabled": True, "times": default_times, "timezone": "IST"}
        try:
            data = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            return {"enabled": True, "times": default_times, "timezone": "IST"}
        if not isinstance(data, dict):
            return {"enabled": True, "times": default_times, "timezone": "IST"}
        enabled = bool(data.get("enabled", True))
        raw_times = data.get("times")
        cleaned: List[str] = []
        if isinstance(raw_times, list):
            for entry in raw_times:
                if isinstance(entry, str) and re.fullmatch(
                    r"(?:[01]\d|2[0-3]):[0-5]\d", entry.strip()
                ):
                    cleaned.append(entry.strip())
        unique_sorted = sorted(set(cleaned))[:6]
        return {
            "enabled": enabled,
            "times": unique_sorted or default_times,
            "timezone": "IST",
        }

    def set_briefing_schedule(
        self, *, enabled: bool, times: List[str]
    ) -> Dict[str, Any]:
        """Validate and persist daily IST briefing times independently of prefs."""
        import re

        clock_re = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
        cleaned: List[str] = []
        for entry in times:
            text = str(entry).strip()
            if not clock_re.fullmatch(text):
                raise ValueError("Use 24-hour HH:MM times in IST.")
            cleaned.append(text)
        unique_sorted = sorted(set(cleaned))
        if not unique_sorted or len(unique_sorted) > 6:
            raise ValueError("Choose between 1 and 6 distinct daily briefing times.")
        payload = {
            "enabled": bool(enabled),
            "times": unique_sorted,
            "timezone": "IST",
        }
        self.set_state("briefing_schedule", json.dumps(payload))
        return payload

    def desktop_alerts_enabled(self) -> bool:
        """Return whether OS desktop alerts are enabled (defaults to True)."""
        raw = self.get_state("desktop_alerts_enabled")
        if raw is None:
            return True
        return raw.strip().lower() not in {"0", "false", "no", "off"}

    def set_desktop_alerts_enabled(self, enabled: bool) -> bool:
        """Persist the desktop alerts toggle independently of voice preferences."""
        flag = bool(enabled)
        self.set_state("desktop_alerts_enabled", "1" if flag else "0")
        return flag

    def claim_due_followups(
        self, *, now: Optional[datetime] = None
    ) -> List[Dict[str, Any]]:
        """Claim at most one repeat per unread notification across service restarts."""
        limit = _now_utc(now)
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            rows = self._conn.execute(
                """SELECT n.* FROM notification_followups f JOIN task_notifications n
                   ON n.id = f.notification_id LEFT JOIN personal_tasks t ON t.id =
                       n.task_id
                   WHERE f.claimed = 0 AND f.due_at <= ? AND n.acknowledged = 0
                     AND (n.task_id IS NULL OR t.status = 'active')
                   ORDER BY f.due_at LIMIT 20""",
                (limit.isoformat(),),
            ).fetchall()
            self._conn.executemany(
                (
                    "UPDATE notification_followups SET claimed = 1, due_at = ? WHERE "
                    "notification_id = ?"
                ),
                ((limit.isoformat(), row["id"]) for row in rows),
            )
        return [
            {**self._row_to_notif(row), "followup_at": limit.isoformat()}
            for row in rows
        ]

    def muted_update_topics(self) -> list[str]:
        with self._lock:
            return [
                row[0]
                for row in self._conn.execute(
                    "SELECT topic FROM muted_update_topics ORDER BY topic"
                )
            ]

    def set_update_topic_muted(self, topic: str, muted: bool) -> str:
        topic = " ".join(topic.casefold().split())
        topic = {
            "emails": "email",
            "gmail": "email",
            "events": "calendar",
            "task": "tasks",
        }.get(topic, topic)
        if not topic or len(topic) > 150:
            raise ValueError("Specify a source or a short topic to mute or unmute.")
        with self._lock, self._conn:
            if muted:
                self._conn.execute(
                    "INSERT OR IGNORE INTO muted_update_topics VALUES (?)", (topic,)
                )
            else:
                self._conn.execute(
                    "DELETE FROM muted_update_topics WHERE topic = ?", (topic,)
                )
        return topic

    def get_state(self, key: str, default: Optional[str] = None) -> Optional[str]:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM personal_state WHERE key = ?", (key,)
            ).fetchone()
        return str(row["value"]) if row is not None else default

    def set_state(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO personal_state (key, value) VALUES (?, ?)",
                (key, value),
            )
            self._conn.commit()


__all__ = [
    "IST",
    "TaskStore",
    "format_ist_datetime",
    "parse_ist_datetime",
]
