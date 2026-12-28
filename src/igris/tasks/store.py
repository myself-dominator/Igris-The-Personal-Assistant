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
    notification_id TEXT PRIMARY KEY, due_at TEXT NOT NULL, claimed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS personal_activity_watches (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, target TEXT NOT NULL,
    created_at TEXT NOT NULL, last_checked_at TEXT, last_error TEXT,
    UNIQUE (kind, target)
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


def _parse_clock(hour_str: str, minute_str: Optional[str], ampm: Optional[str]) -> tuple[int, int]:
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
        base_date = ref_ist.date() + (timedelta(days=1) if day_kw == "tomorrow" else timedelta(0))
        target_ist = datetime(base_date.year, base_date.month, base_date.day, hour, minute, tzinfo=IST)
        return target_ist.astimezone(timezone.utc).isoformat()

    m = _DATE_TIME_RE.match(normalized)
    if m:
        date_part = datetime.strptime(m.group(1), "%Y-%m-%d").date()
        hour, minute = _parse_clock(m.group(2), m.group(3), m.group(4))
        target_ist = datetime(date_part.year, date_part.month, date_part.day, hour, minute, tzinfo=IST)
        return target_ist.astimezone(timezone.utc).isoformat()

    m = _TIME_ONLY_RE.match(normalized) or _TIME_24_RE.match(normalized)
    if m:
        ampm = m.group(3) if m.lastindex and m.lastindex >= 3 else None
        hour, minute = _parse_clock(m.group(1), m.group(2), ampm)
        target_ist = datetime(ref_ist.year, ref_ist.month, ref_ist.day, hour, minute, tzinfo=IST)
        if target_ist <= ref_ist:
            target_ist += timedelta(days=1)
        return target_ist.astimezone(timezone.utc).isoformat()

    raise ValueError(
        f"Unrecognized date/time '{raw}'. Use ISO-8601 or e.g. 'today 5:30 PM', 'tomorrow 9 AM', 'in 30 minutes', or '2026-12-21 13:00'."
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
        self._conn = sqlite3.connect(self._db_path, timeout=30.0, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout=15000")
        mode = self._conn.execute("PRAGMA journal_mode").fetchone()
        if not mode or str(mode[0]).lower() != "wal":
            self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA_SQL)
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(personal_tasks)")}
            if "remind_daily_at" not in columns:
                self._conn.execute("ALTER TABLE personal_tasks ADD COLUMN remind_daily_at TEXT")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @staticmethod
    def _row_to_task(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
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

    def add_activity_watch(self, kind: str, target: str, *, now: Optional[datetime] = None) -> Dict[str, Any]:
        with self._lock, self._conn:
            self._conn.execute(
                """INSERT INTO personal_activity_watches (id, kind, target, created_at)
                   VALUES (?, ?, ?, ?) ON CONFLICT(kind, target) DO NOTHING""",
                (uuid.uuid4().hex[:12], kind, target, _now_utc(now).isoformat()),
            )
            row = self._conn.execute(
                "SELECT * FROM personal_activity_watches WHERE kind = ? AND target = ?", (kind, target)
            ).fetchone()
            return dict(row)

    def list_activity_watches(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM personal_activity_watches ORDER BY created_at, id"
            ).fetchall()
        return [dict(row) for row in rows]

    def remove_activity_watch(self, watch_id: str) -> bool:
        with self._lock, self._conn:
            return self._conn.execute(
                "DELETE FROM personal_activity_watches WHERE id = ?", (watch_id,)
            ).rowcount == 1

    def mark_activity_watch(self, watch_id: str, *, error: Optional[str] = None) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE personal_activity_watches SET last_checked_at = ?, last_error = ? WHERE id = ?",
                (_now_utc().isoformat(), error, watch_id),
            )

    def record_activity_notification(
        self, watch_id: str, event_id: str, published_at: datetime, title: str, body: str
    ) -> Optional[Dict[str, Any]]:
        """Use the persistent notification key to suppress old and duplicate events."""
        if not event_id or published_at.utcoffset() is None:
            return None
        notif_id = uuid.uuid5(uuid.NAMESPACE_URL, f"igris:activity:{watch_id}:{event_id}").hex
        channels = {
            "in_app": {"enabled": True, "status": "delivered"},
            "voice": {"enabled": True, "backend": "kokoro"},
            "windows_toast": {"enabled": True, "status": "pending"},
            "email": {"enabled": False, "status": "skipped"},
        }
        with self._lock, self._conn:
            inserted = self._conn.execute(
                """INSERT INTO task_notifications
                       (id, kind, title, body, speak_text, channels_json, created_at)
                   SELECT ?, 'activity', ?, ?, ?, ?, ?
                   FROM personal_activity_watches WHERE id = ? AND created_at <= ?
                   ON CONFLICT(id) DO NOTHING""",
                (
                    notif_id, title, body, f"{title}. {body.splitlines()[0]}", json.dumps(channels),
                    _now_utc().isoformat(), watch_id, _now_utc(published_at).isoformat(),
                ),
            )
            if inserted.rowcount != 1:
                return None
        return self.notification(notif_id)

    def record_activity_toast(self, notification: Dict[str, Any], toast: Dict[str, Any]) -> None:
        notification["channels"]["windows_toast"] = toast
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE task_notifications SET channels_json = ? WHERE id = ? AND kind = 'activity'",
                (json.dumps(notification["channels"]), notification["id"]),
            )

    def add_task(
        self,
        title: str,
        *,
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
        remind_iso = parse_ist_datetime(daily or remind_at, now=now) if daily or remind_at else due_iso
        task_id = uuid.uuid4().hex[:12]

        with self._lock:
            self._conn.execute(
                """
                INSERT INTO personal_tasks
                    (id, title, notes, due_at, remind_at, reminded_at,
                     status, completed_at, deleted_at, created_at, updated_at, remind_daily_at)
                VALUES (?, ?, ?, ?, ?, NULL, 'active', NULL, NULL, ?, ?, ?)
                """,
                (task_id, clean_title, (notes or "").strip(), due_iso, remind_iso, now_iso, now_iso, daily),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM personal_tasks WHERE id = ?", (task_id,)
            ).fetchone()
        assert row is not None
        return self._row_to_task(row)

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
                "SELECT * FROM personal_tasks WHERE id = ? AND status = 'active' AND deleted_at IS NULL",
                (task_id,),
            ).fetchone()
            if row is None:
                return None
            current = dict(row)
            if remind_at and remind_daily_at:
                raise ValueError("Choose either a daily or a one-time reminder.")
            daily = current["remind_daily_at"]
            if remind_daily_at is not None or remind_at is not None:
                daily = self._daily_time(remind_daily_at)
            new_title = title.strip() if title and title.strip() else current["title"]
            new_notes = notes.strip() if notes is not None else current["notes"]
            new_due = parse_ist_datetime(due_at, now=now) if due_at is not None else current["due_at"]
            new_remind = (
                parse_ist_datetime(remind_at, now=now)
                if remind_at is not None
                else current["remind_at"]
            )
            if daily and remind_daily_at is not None:
                new_remind = parse_ist_datetime(daily, now=now)
            elif remind_daily_at == "" and remind_at is None:
                new_remind = None
            reminded_at = None if remind_at is not None or remind_daily_at is not None else current["reminded_at"]
            now_iso = _now_utc(now).isoformat()
            self._conn.execute(
                """
                UPDATE personal_tasks
                SET title = ?, notes = ?, due_at = ?, remind_at = ?, reminded_at = ?, updated_at = ?, remind_daily_at = ?
                WHERE id = ?
                """,
                (new_title, new_notes, new_due, new_remind, reminded_at, now_iso, daily, task_id),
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
        """Remove a task from the active list permanently (no recovery to active, no auto-purge)."""
        now_iso = _now_utc(now).isoformat()
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM personal_tasks WHERE id = ? AND status = 'active' AND deleted_at IS NULL",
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

    def get_due_reminders(self, *, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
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
        self, task_id: str, *, now: Optional[datetime] = None, expected_at: Optional[str] = None,
    ) -> None:
        now_iso = _now_utc(now).isoformat()
        with self._lock:
            row = self._conn.execute(
                "SELECT remind_at, remind_daily_at FROM personal_tasks WHERE id = ? AND status = 'active'",
                (task_id,),
            ).fetchone()
            if row is None or (expected_at is not None and expected_at != row["remind_at"]):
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
                description=f"Permanently purge task '{task['title']}' ({task_id}) from tasks.db",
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
            raise PermissionError("Per-task approval_id is required for permanent deletion.")
        store = approval_store or ApprovalStore()
        owns_store = approval_store is None
        try:
            action = store.get_action(approval_id)
            if action is None:
                raise PermissionError(f"Approval '{approval_id}' not found.")
            if action.action_type != "task_permanent_delete":
                raise PermissionError("Approval type does not match task_permanent_delete.")
            if action.permission_key != f"task_permanent_delete:{task_id}":
                raise PermissionError("Approval does not match the specified task.")
            if action.status != STATUS_APPROVED:
                raise PermissionError(f"Approval '{approval_id}' is '{action.status}', not 'approved'.")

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
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        notif_id = uuid.uuid4().hex[:12]
        timestamp = _now_utc(now)
        now_iso = timestamp.isoformat()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO task_notifications
                    (id, kind, title, body, speak_text, task_id, channels_json, created_at, acknowledged)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    notif_id,
                    kind,
                    title,
                    body,
                    speak_text or f"{title}. {body}",
                    task_id,
                    json.dumps(channels or {}),
                    now_iso,
                ),
            )
            if followup_minutes is not None:
                self._conn.execute(
                    "INSERT INTO notification_followups (notification_id, due_at) VALUES (?, ?)",
                    (notif_id, (timestamp + timedelta(minutes=followup_minutes)).isoformat()),
                )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM task_notifications WHERE id = ?", (notif_id,)
            ).fetchone()
        assert row is not None
        return self._row_to_notif(row)

    def list_notifications(self, *, kind: Optional[str] = None, limit: int = 20) -> List[Dict[str, Any]]:
        with self._lock:
            query = """SELECT n.*, CASE WHEN f.claimed THEN f.due_at END AS followup_at
                       FROM task_notifications n LEFT JOIN notification_followups f
                       ON n.id = f.notification_id"""
            if kind:
                rows = self._conn.execute(
                    query + " WHERE n.kind = ? ORDER BY n.created_at DESC LIMIT ?",
                    (kind, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    query + " ORDER BY n.created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [self._row_to_notif(r) for r in rows]

    def notification(self, notif_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                """SELECT n.*, COALESCE(f.claimed, 0) AS followup_claimed,
                          t.status AS task_status
                   FROM task_notifications n LEFT JOIN notification_followups f ON n.id = f.notification_id
                   LEFT JOIN personal_tasks t ON t.id = n.task_id
                   WHERE n.id = ?""", (notif_id,),
            ).fetchone()
        return self._row_to_notif(row) if row is not None else None

    def recent_voice_notifications(self, *, now: datetime) -> List[str]:
        """Find unread scheduled deliveries that have had time to reach the browser."""
        now = _now_utc(now)
        with self._lock:
            rows = self._conn.execute(
                """SELECT n.id, CASE WHEN f.claimed THEN f.due_at ELSE n.created_at END AS sent_at
                   FROM task_notifications n
                   LEFT JOIN notification_followups f ON n.id = f.notification_id
                   LEFT JOIN personal_tasks t ON t.id = n.task_id
                   WHERE n.kind IN ('reminder', 'briefing', 'activity') AND n.acknowledged = 0
                     AND (n.task_id IS NULL OR t.status = 'active')
                     AND (CASE WHEN f.claimed THEN f.due_at ELSE n.created_at END) BETWEEN ? AND ?
                   ORDER BY sent_at, n.id LIMIT 20""",
                ((now - timedelta(minutes=10)).isoformat(), (now - timedelta(seconds=20)).isoformat()),
            ).fetchall()
        return [row["id"] for row in rows]

    def unheard(self, items: list[dict[str, str]]) -> list[dict[str, str]]:
        with self._lock:
            return [
                item for item in items
                if self._conn.execute(
                    "SELECT 1 FROM heard_briefing_updates WHERE fingerprint = ?", (item["key"],),
                ).fetchone() is None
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

    def claim_due_followups(self, *, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
        """Claim at most one repeat per unread notification across service restarts."""
        limit = _now_utc(now)
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            rows = self._conn.execute(
                """SELECT n.* FROM notification_followups f JOIN task_notifications n
                   ON n.id = f.notification_id LEFT JOIN personal_tasks t ON t.id = n.task_id
                   WHERE f.claimed = 0 AND f.due_at <= ? AND n.acknowledged = 0
                     AND (n.task_id IS NULL OR t.status = 'active')
                   ORDER BY f.due_at LIMIT 20""", (limit.isoformat(),),
            ).fetchall()
            self._conn.executemany(
                "UPDATE notification_followups SET claimed = 1, due_at = ? WHERE notification_id = ?",
                ((limit.isoformat(), row["id"]) for row in rows),
            )
        return [{**self._row_to_notif(row), "followup_at": limit.isoformat()} for row in rows]

    def muted_update_topics(self) -> list[str]:
        with self._lock:
            return [row[0] for row in self._conn.execute("SELECT topic FROM muted_update_topics ORDER BY topic")]

    def set_update_topic_muted(self, topic: str, muted: bool) -> str:
        topic = " ".join(topic.casefold().split())
        topic = {"emails": "email", "gmail": "email", "events": "calendar", "task": "tasks"}.get(topic, topic)
        if not topic or len(topic) > 150:
            raise ValueError("Specify a source or a short topic to mute or unmute.")
        with self._lock, self._conn:
            if muted:
                self._conn.execute("INSERT OR IGNORE INTO muted_update_topics VALUES (?)", (topic,))
            else:
                self._conn.execute("DELETE FROM muted_update_topics WHERE topic = ?", (topic,))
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
