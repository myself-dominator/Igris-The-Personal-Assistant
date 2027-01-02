"""Pair a read-only mobile companion with this Igris backend."""

from __future__ import annotations

import hashlib
import ipaddress
import os
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from starlette.responses import FileResponse, JSONResponse

from igris.core.paths import get_config_dir
from igris.server.auth_middleware import _api_keys_match
from igris.server.open_sessions import Presence, registry
from igris.server.tasks_routes import _get_task_store

router = APIRouter(prefix="/companion", tags=["companion"])
_ASSETS = Path(__file__).with_name("companion_ui")
_COOKIE = "__Secure-igris-companion"
_CODE_SECONDS = 300
_SESSION_SECONDS = 30 * 86400
_PRIVATE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


class PairingRequest(BaseModel):
    code: str = Field(min_length=16, max_length=16, pattern=r"^[A-Za-z0-9_-]+$")


def _is_pc(request: Request) -> bool:
    try:
        local_peer = (
            request.client is not None
            and ipaddress.ip_address(request.client.host).is_loopback
        )
    except ValueError:
        return False
    return local_peer and request.url.hostname in {"localhost", "127.0.0.1", "::1"}


def _same_origin(request: Request) -> None:
    if request.headers.get("origin") != f"{request.url.scheme}://{request.url.netloc}":
        raise HTTPException(403, "Open the companion page on the same server first.")


def _pc_action(request: Request) -> None:
    if not _is_pc(request):
        raise HTTPException(403, "Pairing must be managed on the Igris PC.")
    _same_origin(request)
    _require_pc_key(request)


def _require_pc_key(request: Request) -> None:
    expected = getattr(request.app.state, "api_key", "")
    if expected:
        scheme, _, presented = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not _api_keys_match(presented, expected):
            raise HTTPException(
                401, "Set the local server key in Igris Settings first."
            )


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _open_store(*, create: bool = False) -> sqlite3.Connection:
    path = get_config_dir() / "companion.db"
    if path.is_symlink():
        raise HTTPException(503, "The pairing store path is unavailable.")
    if create:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(descriptor)
    if not path.is_file():
        raise HTTPException(401, "Create a pairing code on the PC first.")
    connection = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)
    if create:
        with connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS code (id INTEGER PRIMARY KEY CHECK (id = "
                "1),"
                " digest TEXT NOT NULL, expires INTEGER NOT NULL)"
            )
            connection.execute(
                (
                    "CREATE TABLE IF NOT EXISTS device (digest TEXT PRIMARY KEY, "
                    "expires INTEGER NOT NULL)"
                )
            )
    return connection


@router.get("", include_in_schema=False)
def companion_page() -> FileResponse:
    return FileResponse(_ASSETS / "index.html", headers=_PRIVATE)


@router.get("/client.js", include_in_schema=False)
def companion_script() -> FileResponse:
    return FileResponse(_ASSETS / "client.js", media_type="text/javascript")


def _is_paired(request: Request) -> bool:
    token = request.cookies.get(_COOKIE)
    if not token or request.url.scheme != "https":
        return False
    try:
        with closing(_open_store()) as connection:
            return (
                connection.execute(
                    "SELECT 1 FROM device WHERE digest = ? AND expires > ?",
                    (_digest(token), int(time.time())),
                ).fetchone()
                is not None
            )
    except HTTPException:
        return False


@router.get("/session")
def companion_session(request: Request) -> JSONResponse:
    return JSONResponse(
        {
            "pc": _is_pc(request),
            "paired": _is_paired(request),
            "https": request.url.scheme == "https",
        },
        headers=_PRIVATE,
    )


@router.post("/code")
def create_code(request: Request) -> JSONResponse:
    _pc_action(request)
    code = secrets.token_urlsafe(12)
    expires = int(time.time()) + _CODE_SECONDS
    with closing(_open_store(create=True)) as connection, connection:
        connection.execute(
            "INSERT OR REPLACE INTO code (id, digest, expires) VALUES (1, ?, ?)",
            (_digest(code), expires),
        )
    return JSONResponse({"code": code, "expires_in": _CODE_SECONDS}, headers=_PRIVATE)


@router.post("/redeem")
def redeem_code(body: PairingRequest, request: Request) -> JSONResponse:
    _same_origin(request)
    if request.url.scheme != "https":
        raise HTTPException(403, "Pair the phone through a private HTTPS connection.")
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    with closing(_open_store()) as connection, connection:
        consumed = connection.execute(
            "DELETE FROM code WHERE id = 1 AND digest = ? AND expires > ?",
            (_digest(body.code), now),
        ).rowcount
        if consumed != 1:
            raise HTTPException(401, "This code is invalid, expired, or already used.")
        connection.execute("DELETE FROM device WHERE expires <= ?", (now,))
        connection.execute(
            "INSERT INTO device (digest, expires) VALUES (?, ?)",
            (_digest(token), now + _SESSION_SECONDS),
        )

    response = JSONResponse({"paired": True}, headers=_PRIVATE)
    response.set_cookie(
        _COOKIE,
        token,
        path="/companion",
        secure=True,
        httponly=True,
        samesite="strict",
        max_age=_SESSION_SECONDS,
    )
    return response


@router.post("/revoke")
def revoke_devices(request: Request) -> JSONResponse:
    _pc_action(request)
    with closing(_open_store(create=True)) as connection, connection:
        connection.execute("DELETE FROM code")
        connection.execute("DELETE FROM device")
    registry(request.app).revoke_companions()
    return JSONResponse({"revoked": True}, headers=_PRIVATE)


@router.post("/presence")
def companion_presence(body: Presence, request: Request) -> JSONResponse:
    _same_origin(request)
    if _is_pc(request):
        _require_pc_key(request)
        kind = "companion-pc"
    elif _is_paired(request):
        kind = "companion"
    else:
        raise HTTPException(401, "Pair this device first.")
    return registry(request.app).pulse(kind, body)


@router.get("/activity")
def companion_activity(request: Request) -> JSONResponse:
    if _is_pc(request):
        _require_pc_key(request)
    elif not _is_paired(request):
        raise HTTPException(401, "Pair this device to see Igris activity.")
    store = _get_task_store(request)
    manager = getattr(request.app.state, "job_manager", None)
    return JSONResponse(
        {
            "tasks": [
                {"title": item["title"], "status": item["status"]}
                for item in store.list_active()[:15]
            ],
            "notifications": [
                {
                    "title": item["title"],
                    "kind": item["kind"],
                    "created_at": item["created_at"],
                }
                for item in store.list_notifications(limit=15)
            ],
            "jobs": [
                {"title": item["title"], "status": item["status"]}
                for item in (manager.list_jobs(limit=10) if manager is not None else [])
            ],
        },
        headers=_PRIVATE,
    )
