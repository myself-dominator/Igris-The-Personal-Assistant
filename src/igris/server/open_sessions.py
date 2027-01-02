"""Short-lived presence for a single Igris backend. No activity content is stored."""

from __future__ import annotations

import threading
import time
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from igris.server.chat_history import _local_access

router = APIRouter(tags=["Open sessions"])
_VISIBLE_TTL = 15
_BACKGROUND_TTL = 90
_LIMIT = 64
_init_lock = threading.Lock()


class Presence(BaseModel, extra="forbid"):
    window: UUID
    visible: bool
    platform: Literal["Windows", "macOS", "Linux", "Android", "iOS", "Other"]
    leaving: bool = False
    busy: bool = False


class SessionList:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.rows: dict[tuple[str, UUID], dict] = {}
        self.version = uuid4().hex

    def changed(self) -> None:
        with self.lock:
            self.version = uuid4().hex

    def revoke_companions(self) -> None:
        with self.lock:
            self.rows = {k: v for k, v in self.rows.items() if k[0] != "companion"}

    def pulse(self, kind: str, body: Presence) -> JSONResponse:
        key = (kind, body.window)
        with self.lock:
            now = time.monotonic()
            self.rows = {
                k: v
                for k, v in self.rows.items()
                if now - v["seen"] < (_VISIBLE_TTL if v["visible"] else _BACKGROUND_TTL)
            }
            if body.leaving:
                self.rows.pop(key, None)
                return JSONResponse({}, headers={"Cache-Control": "no-store"})
            if key not in self.rows:
                if len(self.rows) >= _LIMIT:
                    raise HTTPException(429, "Too many open sessions.")
                self.rows[key] = {"started": int(time.time()), "kind": kind}
            self.rows[key].update(
                seen=now,
                visible=body.visible,
                platform=body.platform,
                busy=body.busy and kind != "companion",
            )
            sessions = [
                {
                    "kind": row["kind"],
                    "platform": row["platform"],
                    "started": row["started"],
                    "visible": row["visible"],
                    "busy": row["busy"],
                    "age": int(now - row["seen"]),
                    "current": k == key,
                }
                for k, row in self.rows.items()
            ]
            sessions.sort(key=lambda item: (not item["current"], item["age"]))
            return JSONResponse(
                {"sessions": sessions, "version": self.version},
                headers={"Cache-Control": "no-store"},
            )


def registry(app) -> SessionList:
    with _init_lock:
        if not hasattr(app.state, "open_sessions"):
            app.state.open_sessions = SessionList()
        return app.state.open_sessions


@router.post("/v1/open-sessions")
def presence(body: Presence, request: Request) -> JSONResponse:
    _local_access(request)
    kind = request.headers["x-igris-client"]
    return registry(request.app).pulse(kind, body)


class SharedChanges:
    """Invalidate client views after successful writes without buffering streams."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] not in {"POST", "PUT", "PATCH", "DELETE"}
            or not scope["path"].startswith(("/v1/", "/api/"))
            or scope["path"].startswith(("/v1/open-sessions", "/v1/tasks/voice/"))
        ):
            await self.app(scope, receive, send)
            return

        async def forward(message: Message) -> None:
            if (
                message["type"] == "http.response.start"
                and 200 <= message["status"] < 300
            ):
                registry(scope["app"]).changed()
            await send(message)

        await self.app(scope, receive, forward)
