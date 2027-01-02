"""Schedule only safe incremental reads. Never retry a provider write here."""

from __future__ import annotations

import random
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime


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
            return max(1, int(raw))
        except (ValueError, TypeError):
            try:
                until = parsedate_to_datetime(raw)
                return max(1, (until - datetime.now(timezone.utc)).total_seconds())
            except (ValueError, TypeError, OverflowError):
                pass
    message = str(exc).lower()
    if status in (400, 401, 403, 404) or any(
        marker in message for marker in ("invalid_grant", "unauthorized", "401", "403")
    ):
        return None
    if status == 429 or "429" in message or "rate limit" in message:
        return min(3600, 60 * 2 ** min(failures - 1, 6)) + random.uniform(0, 5)
    if (
        isinstance(exc, (TimeoutError, ConnectionError))
        or status in (408, 500, 502, 503, 504)
        or any(
            word in message for word in ("timeout", "timed out", "503", "connection")
        )
    ):
        delay = (1, 2, 4, 8)[failures - 1] if failures <= 4 else 60
        return delay + random.uniform(0, delay / 4)
    return None
