"""Schedule only safe incremental reads. Never retry a provider write here."""

from __future__ import annotations

import logging
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def retry_state(
    connector: str, state: dict[str, Any] | None = None, *, path: Path | None = None
) -> dict[str, Any]:
    """Read or replace one source's retry deadline. Never store provider messages."""
    if path is None:
        from igris.core.config import DEFAULT_CONFIG_DIR

        path = DEFAULT_CONFIG_DIR / "sync_state.db"
    if not path.exists() and not (state or {}).get("failures"):
        return {}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=0.25)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS sync_retry ("
                "source TEXT PRIMARY KEY, failures INTEGER, deadline REAL)"
            )
            if state is None:
                row = db.execute(
                    "SELECT failures, deadline FROM sync_retry WHERE source = ?",
                    (connector,),
                ).fetchone()
                if row:
                    return {
                        "failures": row[0],
                        "retry_after": row[1],
                        "next_poll": row[1] or float("inf"),
                        "state": "error",
                        "error": "Sync paused. Check the source and retry.",
                    }
            elif state.get("failures"):
                db.execute(
                    "INSERT OR REPLACE INTO sync_retry VALUES (?, ?, ?)",
                    (connector, state["failures"], state.get("retry_after", 0)),
                )
            else:
                db.execute("DELETE FROM sync_retry WHERE source = ?", (connector,))
    except (OSError, sqlite3.Error):
        logger.warning("Retry history unavailable for %s", connector)
    return {}


def sync_delay(exc: Exception, failures: int) -> float | None:
    response = getattr(exc, "response", None)
    if response is None:
        response = getattr(exc, "resp", None)
    status = getattr(response, "status_code", None) or getattr(response, "status", None)
    headers = getattr(response, "headers", None) or (
        response if isinstance(response, dict) else {}
    )
    raw = headers.get("Retry-After") or headers.get("retry-after")
    if raw:
        try:
            seconds = int(raw)
            # Defer out-of-range deadlines to manual review.
            if seconds > 315_360_000:
                return None
            return max(1, seconds)
        except (ValueError, TypeError):
            try:
                until = parsedate_to_datetime(raw)
                seconds = (until - datetime.now(timezone.utc)).total_seconds()
                return max(1, seconds) if seconds <= 315_360_000 else None
            except (ValueError, TypeError, OverflowError):
                pass
    message = str(exc).lower()
    if status in (400, 401, 403, 404) or any(
        marker in message for marker in ("invalid_grant", "unauthorized", "401", "403")
    ):
        return None
    if status == 429 or "429" in message or "rate limit" in message:
        base = min(3600, 60 * 2 ** min(failures - 1, 6))
        return base + secrets.randbelow(5001) / 1000
    if (
        isinstance(exc, (TimeoutError, ConnectionError))
        or status in (408, 500, 502, 503, 504)
        or any(
            word in message for word in ("timeout", "timed out", "503", "connection")
        )
    ):
        delay = (1, 2, 4, 8)[failures - 1] if failures <= 4 else 60
        return delay + secrets.randbelow(delay * 250 + 1) / 1000
    return None
