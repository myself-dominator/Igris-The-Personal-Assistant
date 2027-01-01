"""Private chat history and assistant identity for the local Igris profile."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from typing import Iterator, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field, ValidationError
from starlette.responses import JSONResponse

from igris.core.paths import get_config_dir

router = APIRouter(prefix="/v1/chat-history", tags=["chat history"])
_LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost"}
_ORIGIN = re.compile(
    r"https?://(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]{1,5})?|tauri://localhost|https?://tauri\.localhost",
    re.I,
)
_ID = re.compile(r"[A-Za-z0-9_-]{1,80}\Z")
_RENAME = re.compile(
    r"(?:(?:hey\s+)?igris[, ]+)?(?:please )?"
    r"(?:rename (?:yourself|igris)|change (?:your|igris(?:'s)?) name|"
    r"set (?:your|the assistant's) name)\s+to\s+(.+?)\s*[.!]?",
    re.I,
)
_MAX_BODY = 8 * 1024 * 1024
_NO_CACHE = {"Cache-Control": "no-store"}
_DEFAULT_NAME = "Igris"


class ChatTurn(BaseModel, extra="allow"):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,80}$")
    role: Literal["user", "assistant"]
    content: str = Field(max_length=2 * 1024 * 1024)
    timestamp: int
    audio: dict | None = Field(default=None, exclude=True)


class ChatPatch(BaseModel):
    title: str = Field(max_length=500)
    model: str = Field(max_length=250)
    createdAt: int
    updatedAt: int
    messages: list[ChatTurn] = Field(max_length=3000)
    import_only: bool = False


def _local_access(request: Request) -> None:
    origin = request.headers.get("origin")
    fetch_site = request.headers.get("sec-fetch-site", "")
    trusted_origins = {
        f"{request.url.scheme}://{request.url.netloc}",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://[::1]:5173",
        "tauri://localhost",
        "https://tauri.localhost",
        "http://tauri.localhost",
    }
    if (
        not request.client
        or request.client.host not in _LOCAL_HOSTS
        or request.url.hostname not in _LOCAL_HOSTS
        or request.headers.get("x-igris-client") not in {"web", "desktop", "cli"}
        or (
            origin is not None
            and (_ORIGIN.fullmatch(origin) is None or origin not in trusted_origins)
        )
        or fetch_site not in {"", "same-origin", "same-site", "none", "cross-site"}
        or (fetch_site == "cross-site" and origin is None)
    ):
        raise HTTPException(403, "Chat history is available to local Igris clients.")


@contextmanager
def _database() -> Iterator[sqlite3.Connection]:
    location = get_config_dir() / "chat_history.db"
    location.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if location.is_symlink():
        raise HTTPException(503, "Chat history storage is unavailable.")
    try:
        fd = os.open(location, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
    except FileExistsError:
        pass
    else:
        os.close(fd)
    with (
        closing(
            sqlite3.connect(location.as_uri() + "?mode=rw", uri=True, timeout=5)
        ) as db,
        db,
    ):
        db.execute(
            "CREATE TABLE IF NOT EXISTS chats "
            "(id TEXT PRIMARY KEY, revision INTEGER NOT NULL UNIQUE, payload TEXT)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS profile (id INTEGER PRIMARY KEY CHECK(id = 1), "
            "name TEXT NOT NULL DEFAULT 'Igris', cleared_at INTEGER NOT NULL DEFAULT 0)"
        )
        yield db


def _response(data: dict) -> JSONResponse:
    return JSONResponse(data, headers=_NO_CACHE)


def _notify_chat_history_changed() -> None:
    from igris.tasks.personal_service import broadcast_task_event

    # Local clients fetch the revision through the private history route.
    broadcast_task_event("chat_history_changed", {})


def _next_revision(db: sqlite3.Connection) -> int:
    return db.execute("SELECT COALESCE(MAX(revision), 0) + 1 FROM chats").fetchone()[0]


def _save_row(db: sqlite3.Connection, chat_id: str, payload: str | None) -> None:
    db.execute(
        "INSERT INTO chats (id, revision, payload) VALUES (?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET revision=excluded.revision, "
        "payload=excluded.payload",
        (chat_id, _next_revision(db), payload),
    )


@router.get("")
def changes(request: Request, after: int = Query(0, ge=0)) -> JSONResponse:
    _local_access(request)
    with _database() as db:
        profile = db.execute("SELECT name FROM profile WHERE id=1").fetchone()
        cursor = db.execute(
            "SELECT id, revision, payload FROM chats WHERE revision > ? "
            "ORDER BY revision LIMIT 51",
            (after,),
        )
        data: list[dict] = []
        page_size = 0
        more = False
        for chat_id, revision, raw in cursor:
            page_size += len(raw or "")
            if len(data) == 50 or (data and page_size > _MAX_BODY):
                more = True
                break
            data.append(
                {
                    "id": chat_id,
                    "revision": revision,
                    "conversation": json.loads(raw) if raw else None,
                }
            )
    return _response(
        {
            "changes": data,
            "more": more,
            "assistant_name": profile[0] if profile else _DEFAULT_NAME,
        }
    )


def _merge(chat_id: str, patch: ChatPatch, old: str | None) -> str:
    existing = json.loads(old) if old else {}
    messages = {turn["id"]: turn for turn in existing.get("messages", [])}
    use_existing_metadata = old is not None and (
        patch.import_only or patch.updatedAt < existing["updatedAt"]
    )
    for turn in patch.messages:
        if not patch.import_only or turn.id not in messages:
            messages[turn.id] = turn.model_dump(exclude_none=True)
    return json.dumps(
        {
            "id": chat_id,
            "title": existing["title"] if use_existing_metadata else patch.title,
            "model": existing["model"] if use_existing_metadata else patch.model,
            "createdAt": existing.get("createdAt", patch.createdAt),
            "updatedAt": max(existing.get("updatedAt", 0), patch.updatedAt),
            "messages": sorted(messages.values(), key=lambda turn: turn["timestamp"]),
        },
        ensure_ascii=False,
        allow_nan=False,
    )


async def _read_patch(request: Request) -> ChatPatch:
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > _MAX_BODY:
            raise HTTPException(413, "This conversation is too large to share.")
    try:
        return ChatPatch.model_validate_json(body)
    except ValidationError as exc:
        raise HTTPException(422, "Invalid conversation data.") from exc


@router.put("/{chat_id}")
async def write_chat(chat_id: str, request: Request) -> JSONResponse:
    _local_access(request)
    if _ID.fullmatch(chat_id) is None:
        raise HTTPException(422, "Invalid conversation ID.")
    patch = await _read_patch(request)
    from starlette.concurrency import run_in_threadpool

    return await run_in_threadpool(_write_chat, chat_id, patch)


def _write_chat(chat_id: str, patch: ChatPatch) -> JSONResponse:
    with _database() as db:
        db.execute("BEGIN IMMEDIATE")
        cleared = db.execute("SELECT cleared_at FROM profile WHERE id=1").fetchone()
        row = db.execute("SELECT payload FROM chats WHERE id=?", (chat_id,)).fetchone()
        if (cleared and patch.createdAt <= cleared[0]) or (row and row[0] is None):
            return _response({"ignored": True})
        old = row[0] if row else None
        try:
            payload = _merge(chat_id, patch, old)
        except ValueError as exc:
            raise HTTPException(422, "Invalid conversation data.") from exc
        if len(payload.encode("utf-8")) > _MAX_BODY:
            raise HTTPException(413, "This conversation is too large to share.")
        if payload != old:
            _save_row(db, chat_id, payload)
    if payload != old:
        _notify_chat_history_changed()
    return _response({"saved": True})


@router.delete("/{chat_id}")
def delete_chat(chat_id: str, request: Request) -> JSONResponse:
    _local_access(request)
    if _ID.fullmatch(chat_id) is None:
        raise HTTPException(422, "Invalid conversation ID.")
    with _database() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT payload FROM chats WHERE id=?", (chat_id,)).fetchone()
        changed = row is None or row[0] is not None
        if changed:
            _save_row(db, chat_id, None)
    if changed:
        _notify_chat_history_changed()
    return _response({"deleted": True})


@router.delete("")
def clear_all(request: Request) -> JSONResponse:
    _local_access(request)
    with _database() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "INSERT INTO profile (id, cleared_at) VALUES (1, ?) "
            "ON CONFLICT(id) DO UPDATE SET cleared_at=excluded.cleared_at",
            (time.time_ns() // 1_000_000,),
        )
        for (chat_id,) in db.execute(
            "SELECT id FROM chats WHERE payload IS NOT NULL"
        ).fetchall():
            _save_row(db, chat_id, None)
    _notify_chat_history_changed()
    return _response({"deleted": True})


class RenameRequest(BaseModel):
    text: str = Field(max_length=160)


def parse_assistant_name(text: str) -> str:
    match = _RENAME.fullmatch(text.strip())
    if not match:
        raise ValueError("Say “Rename yourself to Nova”.")
    name = match[1].strip().strip("\x22\x27“”‘’")
    name = " ".join(name.split())
    allowed = all(char.isalnum() or char in " -'’" for char in name)
    if (
        not 1 <= len(name) <= 40
        or not allowed
        or not any(char.isalpha() for char in name)
    ):
        raise ValueError(
            "Use a name with 1 to 40 letters, numbers, spaces, or hyphens."
        )
    return name


@router.post("/profile/rename")
def rename_profile(body: RenameRequest, request: Request) -> JSONResponse:
    _local_access(request)
    try:
        name = parse_assistant_name(body.text)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    with _database() as db:
        db.execute(
            "INSERT INTO profile (id, name) VALUES (1, ?) "
            "ON CONFLICT(id) DO UPDATE SET name=excluded.name",
            (name,),
        )
    _notify_chat_history_changed()
    return _response({"assistant_name": name})
