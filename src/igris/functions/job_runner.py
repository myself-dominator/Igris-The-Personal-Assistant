"""Persistent backend-owned job manager independent of browser connections.

Accepted script, dry-run, and file jobs are stored in SQLite (``jobs.db``) with
``queued`` -> ``running`` -> terminal receipts (``completed``, ``failed``,
``cancelled``, ``timed_out``, ``dry_run_completed``, ``confirmation_required``,
``interrupted_uncertain``).

Guarantees:
- Client HTTP/SSE disconnects never cancel accepted jobs.
- Jobs left ``queued`` or ``running`` across a server restart are marked
  ``interrupted_uncertain`` — uncertain side effects are NEVER retried
  automatically.
- Explicit cancellation signals a per-job ``threading.Event`` and cleans up.
- Terminal transitions broadcast ``job_updated`` and optionally publish through
  ``PersonalService`` (persistent feed + native Windows toast + voice).
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from igris.core.paths import get_config_dir

JOBS_DB_NAME = "jobs.db"
TERMINAL_STATUSES = frozenset(
    {
        "completed",
        "dry_run_completed",
        "no_updates",
        "failed",
        "cancelled",
        "timed_out",
        "interrupted_uncertain",
        "confirmation_required",
    }
)
_SUCCESS_STATUSES = frozenset({"completed", "dry_run_completed", "no_updates"})
_NON_RETRY_TERMINAL_STATUSES = frozenset(
    {"cancelled", "timed_out", "interrupted_uncertain", "confirmation_required"}
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS background_jobs (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    status TEXT NOT NULL,
    side_effect TEXT NOT NULL DEFAULT 'safe',
    payload_json TEXT NOT NULL DEFAULT '{}',
    result_json TEXT,
    message TEXT NOT NULL DEFAULT '',
    error TEXT,
    notification_id TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_background_jobs_created ON background_jobs (created_at
    DESC);
CREATE INDEX IF NOT EXISTS idx_background_jobs_status ON background_jobs (status);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    result_raw = row["result_json"]
    payload_raw = row["payload_json"]
    return {
        "id": row["id"],
        "kind": row["kind"],
        "title": row["title"],
        "status": row["status"],
        "side_effect": row["side_effect"],
        "payload": json.loads(payload_raw) if payload_raw else {},
        "result": json.loads(result_raw) if result_raw else None,
        "message": row["message"] or "",
        "error": row["error"],
        "notification_id": row["notification_id"],
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "updated_at": row["updated_at"],
    }


class JobManager:
    """SQLite-backed job queue with detached worker threads and restart recovery."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        *,
        broadcast_fn: Optional[Callable[[str, Dict[str, Any]], None]] = None,
        notify_fn: Optional[Callable[..., Optional[Dict[str, Any]]]] = None,
    ) -> None:
        self._db_path = (
            Path(db_path) if db_path is not None else (get_config_dir() / JOBS_DB_NAME)
        )
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            str(self._db_path), check_same_thread=False, timeout=15.0
        )
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._closed = False
        self._cancel_events: Dict[str, threading.Event] = {}
        self._threads: Dict[str, threading.Thread] = {}
        self._pending: deque[str] = deque()
        self._active: set[str] = set()
        self._finished = threading.Condition(self._lock)
        self._broadcast_fn = broadcast_fn
        self._notify_fn = notify_fn
        with self._lock:
            if self._closed:
                return None
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=15000")
            self._conn.executescript(_SCHEMA)
            self._conn.commit()
        self.recover_on_startup()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._pending.clear()
            for event in self._cancel_events.values():
                event.set()
            self._finished.notify_all()
            self._conn.close()

    def _start_pending(self) -> None:
        # Called under the manager lock. Only active jobs own OS threads.
        while not self._closed and self._pending and len(self._active) < 4:
            next_id = self._pending.popleft()
            self._active.add(next_id)
            self._threads[next_id].start()

    def _emit_job(self, job: Dict[str, Any]) -> None:
        if self._broadcast_fn is None:
            return
        try:
            self._broadcast_fn("job_updated", job)
        except Exception:
            pass

    def recover_on_startup(self) -> int:
        """Mark interrupted in-flight jobs without retrying uncertain side effects."""
        now = _now_iso()
        with self._lock:
            rows = self._conn.execute(
                (
                    "SELECT id, title, side_effect FROM background_jobs WHERE status "
                    "IN ('queued', 'running')"
                )
            ).fetchall()
            if not rows:
                return 0
            for row in rows:
                msg = (
                    (
                        "Server restarted before completion; uncertain side effects "
                        "were not retried automatically."
                    )
                    if row["side_effect"] != "safe"
                    else (
                        "Server restarted before this job finished; re-run it if still "
                        "needed."
                    )
                )
                self._conn.execute(
                    """
                    UPDATE background_jobs
                    SET status = 'interrupted_uncertain',
                        message = ?,
                        finished_at = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (msg, now, now, row["id"]),
                )
            self._conn.commit()
        for row in rows:
            job = self.get_job(row["id"])
            if job is not None:
                self._emit_job(job)
        return len(rows)

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM background_jobs WHERE id = ?", (job_id,)
            ).fetchone()
        return _row_to_dict(row) if row is not None else None

    def list_jobs(self, *, limit: int = 25) -> List[Dict[str, Any]]:
        bounded = max(1, min(int(limit), 100))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM background_jobs ORDER BY created_at DESC LIMIT ?",
                (bounded,),
            ).fetchall()
        return [_row_to_dict(r) for r in rows]

    def _update_job(
        self,
        job_id: str,
        *,
        status: str,
        message: str = "",
        result: Optional[Dict[str, Any]] = None,
        error: Optional[str] = None,
        notification_id: Optional[str] = None,
        started: bool = False,
        finished: bool = False,
    ) -> Optional[Dict[str, Any]]:
        now = _now_iso()
        sets = ["status = ?", "message = ?", "updated_at = ?"]
        params: List[Any] = [status, message, now]
        if result is not None:
            sets.append("result_json = ?")
            params.append(json.dumps(result))
        if error is not None:
            sets.append("error = ?")
            params.append(error)
        if notification_id is not None:
            sets.append("notification_id = ?")
            params.append(notification_id)
        if started:
            sets.append("started_at = ?")
            params.append(now)
        if finished:
            sets.append("finished_at = ?")
            params.append(now)
        params.append(job_id)
        with self._lock:
            if self._closed:
                return None
            current = self._conn.execute(
                "SELECT status FROM background_jobs WHERE id = ?", (job_id,)
            ).fetchone()
            if not current or current["status"] in TERMINAL_STATUSES:
                return None
            self._conn.execute(
                f"UPDATE background_jobs SET {', '.join(sets)} WHERE id = ?",
                params,
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM background_jobs WHERE id = ?", (job_id,)
            ).fetchone()
        job = _row_to_dict(row) if row is not None else None
        if job is not None:
            self._emit_job(job)
        return job

    def submit_job(
        self,
        *,
        kind: str,
        title: str,
        side_effect: str = "safe",
        payload: Optional[Dict[str, Any]] = None,
        work_fn: Callable[[threading.Event], Dict[str, Any]],
        notify_on_complete: bool = True,
    ) -> Dict[str, Any]:
        """Persist a queued job and execute *work_fn* on a detached backend thread."""
        job_id = uuid.uuid4().hex[:16]
        now = _now_iso()
        cancel_event = threading.Event()
        with self._lock:
            if self._closed:
                raise RuntimeError("JobManager is closed.")
            self._conn.execute(
                """
                INSERT INTO background_jobs (id, kind, title, status, side_effect,
                    payload_json, message, created_at, updated_at)
                VALUES (?, ?, ?, 'queued', ?, ?, 'Queued in background.', ?, ?)
                """,
                (job_id, kind, title, side_effect, json.dumps(payload or {}), now, now),
            )
            self._conn.commit()
            self._cancel_events[job_id] = cancel_event

        queued = self.get_job(job_id)
        assert queued is not None
        self._emit_job(queued)

        def _already_cancelled() -> bool:
            with self._lock:
                if self._closed:
                    return True
                row = self._conn.execute(
                    "SELECT status FROM background_jobs WHERE id = ?", (job_id,)
                ).fetchone()
                return row is not None and row["status"] == "cancelled"

        def _runner() -> None:
            try:
                _execute()
            finally:
                with self._lock:
                    self._cancel_events.pop(job_id, None)
                    self._threads.pop(job_id, None)
                    self._active.discard(job_id)
                    self._finished.notify_all()
                    self._start_pending()

        def _execute() -> None:
            if cancel_event.is_set() or _already_cancelled():
                if not _already_cancelled():
                    self._update_job(
                        job_id,
                        status="cancelled",
                        message="Job cancelled before starting.",
                        finished=True,
                    )
                return

            started = self._update_job(
                job_id, status="running", message="Running in background.", started=True
            )
            if not started or cancel_event.is_set():
                return
            notif_id: Optional[str] = None
            try:
                result = work_fn(cancel_event) or {}
                if _already_cancelled():
                    return
                if cancel_event.is_set() or result.get("status") == "cancelled":
                    final_status = "cancelled"
                    message = str(result.get("message") or "Job cancelled.")
                    error = None
                else:
                    raw_status = str(result.get("status") or "").strip()
                    explicit_fail = result.get("ok") is False
                    if explicit_fail:
                        final_status = "failed"
                    elif raw_status in _SUCCESS_STATUSES:
                        final_status = raw_status
                    elif raw_status in _NON_RETRY_TERMINAL_STATUSES:
                        final_status = raw_status
                    else:
                        final_status = "failed"
                    message = str(
                        result.get("message")
                        or result.get("body")
                        or (
                            f"{title} finished ({final_status})."
                            if not raw_status or raw_status == final_status
                            else f"{title} failed ({raw_status})."
                        )
                    )
                    error = (
                        str(result.get("error") or raw_status or message)
                        if final_status == "failed"
                        else (str(result.get("error")) if result.get("error") else None)
                    )
                if (
                    notify_on_complete
                    and self._notify_fn is not None
                    and not _already_cancelled()
                ):
                    try:
                        notif = self._notify_fn(
                            title=f"{title}: {final_status.replace('_', ' ')}",
                            body=message,
                            status=final_status,
                            metadata={"job_id": job_id, "job_kind": kind, **result},
                        )
                        if isinstance(notif, dict):
                            notif_id = notif.get("id")
                    except Exception:
                        pass
                if _already_cancelled():
                    return
                self._update_job(
                    job_id,
                    status=final_status,
                    message=message,
                    result=result,
                    error=error,
                    notification_id=notif_id,
                    finished=True,
                )
            except Exception as exc:
                if _already_cancelled():
                    return
                err = f"{type(exc).__name__}: {exc}"
                if (
                    notify_on_complete
                    and self._notify_fn is not None
                    and not _already_cancelled()
                ):
                    try:
                        notif = self._notify_fn(
                            title=f"{title}: failed",
                            body=err,
                            status="failed",
                            metadata={"job_id": job_id, "job_kind": kind},
                        )
                        if isinstance(notif, dict):
                            notif_id = notif.get("id")
                    except Exception:
                        pass
                if _already_cancelled():
                    return
                self._update_job(
                    job_id,
                    status="failed",
                    message=err,
                    error=err,
                    notification_id=notif_id,
                    finished=True,
                )

        thread = threading.Thread(
            target=_runner, name=f"igris-job-{job_id[:8]}", daemon=True
        )
        with self._lock:
            if self._closed:
                return queued
            self._threads[job_id] = thread
            self._pending.append(job_id)
            self._start_pending()
        return queued

    def wait_for_job(
        self, job_id: str, timeout: float = 10.0
    ) -> Optional[Dict[str, Any]]:
        with self._finished:
            self._finished.wait_for(
                lambda: self._closed or job_id not in self._threads, timeout
            )
            if self._closed:
                return None
        return self.get_job(job_id)

    def cancel_job(self, job_id: str) -> Dict[str, Any]:
        with self._lock:
            row = self._conn.execute(
                "SELECT status FROM background_jobs WHERE id = ?", (job_id,)
            ).fetchone()
            if row is None:
                return {
                    "ok": False,
                    "status": "not_found",
                    "message": f"No job with id {job_id}.",
                }
            current_status = row["status"]
            if current_status in TERMINAL_STATUSES:
                return {
                    "ok": False,
                    "status": current_status,
                    "message": f"Job {job_id} is already {current_status}.",
                }
            ev = self._cancel_events.get(job_id)
            if ev is not None:
                ev.set()
            updated = self._update_job(
                job_id,
                status="cancelled",
                message="Cancellation requested by user.",
                finished=True,
            )
        return {
            "ok": True,
            "status": "cancelled",
            "job": updated,
            "message": f"Cancelled job {job_id}.",
        }


__all__ = ["JOBS_DB_NAME", "JobManager", "TERMINAL_STATUSES"]
