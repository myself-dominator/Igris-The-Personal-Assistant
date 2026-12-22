"""REST + SSE routes for persistent tasks, reminders, and 1 PM / 9 PM IST briefings."""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from openjarvis.tasks.personal_service import (
    broadcast_task_event,
    get_channel_status,
    next_briefing_ist,
    personal_preferences,
    subscribe_task_events,
    unsubscribe_task_events,
)
from openjarvis.tasks.store import TaskStore
from openjarvis.tools.approval_store import ApprovalStore


class TaskCreateRequest(BaseModel):
    title: str
    notes: str = ""
    due_at: Optional[str] = None
    remind_at: Optional[str] = None
    remind_daily_at: Optional[str] = None


class TaskUpdateRequest(BaseModel):
    title: Optional[str] = None
    notes: Optional[str] = None
    due_at: Optional[str] = None
    remind_at: Optional[str] = None
    remind_daily_at: Optional[str] = None


class PersonalPreferencesRequest(BaseModel):
    idle_check_ins: Optional[bool] = None
    voice_id: Optional[str] = None
    tone: Optional[Literal["brief", "conversational", "formal"]] = None
    first_priority: Optional[Literal["email", "calendar", "tasks"]] = None
    quiet_start: Optional[str] = None
    quiet_end: Optional[str] = None


class VoiceProgressRequest(BaseModel):
    token: str
    key: Optional[str] = None


def _personal_service(request: Request):
    service = getattr(request.app.state, "personal_service", None)
    if service is None:
        raise HTTPException(status_code=503, detail="The personal notifications service is unavailable.")
    return service


def _get_task_store(request: Request) -> TaskStore:
    svc = getattr(request.app.state, "personal_service", None)
    if svc is not None:
        return svc.store
    store = getattr(request.app.state, "task_store", None)
    if store is None:
        store = TaskStore()
        request.app.state.task_store = store
    return store


def _get_approval_store(request: Request) -> ApprovalStore:
    svc = getattr(request.app.state, "personal_service", None)
    if svc is not None:
        return svc.approvals
    store = getattr(request.app.state, "task_approval_store", None)
    if store is None:
        store = ApprovalStore()
        request.app.state.task_approval_store = store
    return store


def create_tasks_router() -> APIRouter:
    router = APIRouter(tags=["tasks", "briefings"])
    shortcut_listeners: dict[asyncio.Queue[int], str] = {}

    def is_loopback(request: Request) -> bool:
        hosts = {"127.0.0.1", "::1", "localhost"}
        return bool(request.client and request.client.host in hosts and request.url.hostname in hosts)

    def require_local_hotkey_helper(request: Request) -> None:
        if (not is_loopback(request)
                or request.headers.get("origin") is not None
                or request.headers.get("sec-fetch-site") is not None
                or request.headers.get("x-igris-hotkey") != "windows"):
            raise HTTPException(status_code=403, detail="The Windows hotkey helper is required.")

    @router.get("/v1/tasks/voice/shortcut/events")
    async def voice_shortcut_events(request: Request, shortcut: str) -> StreamingResponse:
        if not is_loopback(request):
            raise HTTPException(status_code=403, detail="The browser must be connected locally.")
        if not re.fullmatch(r"(?:(?:Ctrl|Alt|Shift|Super)\+){1,4}(?:[A-Z0-9]|F(?:[1-9]|1[0-2]))", shortcut):
            raise HTTPException(status_code=400, detail="Invalid voice shortcut.")
        queue: asyncio.Queue[int] = asyncio.Queue(maxsize=1)

        async def events():
            shortcut_listeners[queue] = shortcut
            try:
                yield ": connected\n\n"
                while not await request.is_disconnected():
                    try:
                        pressed_at = await asyncio.wait_for(queue.get(), timeout=15)
                        yield f"data: {pressed_at}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                shortcut_listeners.pop(queue, None)

        return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    @router.get("/v1/tasks/voice/shortcut/native")
    async def configured_voice_shortcut(request: Request) -> Dict[str, Any]:
        require_local_hotkey_helper(request)
        queue = next(reversed(shortcut_listeners), None)
        return {"shortcut": shortcut_listeners.get(queue) if queue is not None else None}

    @router.post("/v1/tasks/voice/shortcut/native")
    async def trigger_voice_shortcut(request: Request, shortcut: str) -> Dict[str, bool]:
        require_local_hotkey_helper(request)
        queue = next(reversed(shortcut_listeners), None)
        if queue is None or shortcut_listeners[queue] != shortcut or queue.full():
            return {"delivered": False}
        queue.put_nowait(int(time.time() * 1000))
        return {"delivered": True}

    @router.get("/v1/tasks/preferences")
    def get_preferences(request: Request) -> Dict[str, Any]:
        return personal_preferences(_get_task_store(request))

    @router.put("/v1/tasks/preferences")
    def save_preferences(body: PersonalPreferencesRequest, request: Request) -> Dict[str, Any]:
        prefs = body.model_dump(exclude_none=True)
        voice = prefs.get("voice_id")
        if voice is not None and not re.fullmatch(r"[a-zA-Z0-9_.-]{1,100}", voice):
            raise HTTPException(status_code=400, detail="Enter a valid voice ID from your speech backend.")
        start, end = prefs.get("quiet_start"), prefs.get("quiet_end")
        if start is not None or end is not None:
            clock = r"(?:[01]\d|2[0-3]):[0-5]\d"
            if not (start and end and start != end and re.fullmatch(clock, start) and re.fullmatch(clock, end)):
                raise HTTPException(status_code=400, detail="Choose distinct quiet-hour start and end times in IST.")
        _get_task_store(request).set_state("personal_preferences", json.dumps(prefs))
        return prefs

    @router.post("/v1/tasks/voice/login")
    def login_voice(request: Request) -> Dict[str, Any]:
        svc = _personal_service(request)
        notification = svc.login_briefing()
        return {"playback": svc.claim_voice(notification["id"]) if notification else None}

    @router.post("/v1/tasks/voice/check-in")
    def idle_check_in(request: Request) -> Dict[str, Any]:
        return {"prompt": _personal_service(request).claim_idle_check_in()}

    @router.post("/v1/tasks/voice/progress")
    def voice_progress(body: VoiceProgressRequest, request: Request) -> Dict[str, bool]:
        if not _personal_service(request).finish_voice(body.token, body.key):
            raise HTTPException(status_code=409, detail="The playback session has expired.")
        return {"ok": True}

    @router.post("/v1/tasks/notifications/{notif_id}/voice")
    def notification_voice(notif_id: str, request: Request, manual: bool = False) -> Dict[str, Any]:
        return {"playback": _personal_service(request).claim_voice(notif_id, manual=manual)}

    @router.get("/v1/tasks")
    async def list_tasks(request: Request, include_deleted: bool = False) -> Dict[str, Any]:
        store = _get_task_store(request)
        active = store.list_active()
        out: Dict[str, Any] = {
            "tasks": active,
            "count": len(active),
            "next_briefing_ist": next_briefing_ist(),
            "channels": get_channel_status(),
        }
        if include_deleted:
            out["deleted_tasks"] = store.list_deleted()
        return out

    @router.post("/v1/tasks")
    async def create_task(body: TaskCreateRequest, request: Request) -> Dict[str, Any]:
        store = _get_task_store(request)
        try:
            task = store.add_task(
                body.title,
                notes=body.notes,
                due_at=body.due_at,
                remind_at=body.remind_at,
                remind_daily_at=body.remind_daily_at,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        broadcast_task_event("tasks_updated", {"reason": "created", "task_id": task["id"]})
        return {"task": task}

    @router.patch("/v1/tasks/{task_id}")
    async def update_task(task_id: str, body: TaskUpdateRequest, request: Request) -> Dict[str, Any]:
        store = _get_task_store(request)
        try:
            updated = store.update_task(
                task_id,
                title=body.title,
                notes=body.notes,
                due_at=body.due_at,
                remind_at=body.remind_at,
                remind_daily_at=body.remind_daily_at,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if updated is None:
            raise HTTPException(status_code=404, detail="Active task not found")
        broadcast_task_event("tasks_updated", {"reason": "updated", "task_id": task_id})
        return {"task": updated}

    @router.post("/v1/tasks/{task_id}/complete")
    async def complete_task(task_id: str, request: Request) -> Dict[str, Any]:
        store = _get_task_store(request)
        removed = store.complete_or_delete_task(task_id, completed=True)
        if removed is None:
            raise HTTPException(status_code=404, detail="Active task not found")
        broadcast_task_event("tasks_updated", {"reason": "completed", "task_id": task_id})
        return {"status": "deleted", "task": removed}

    @router.delete("/v1/tasks/{task_id}")
    async def soft_delete_task(task_id: str, request: Request) -> Dict[str, Any]:
        store = _get_task_store(request)
        removed = store.complete_or_delete_task(task_id, completed=False)
        if removed is None:
            raise HTTPException(status_code=404, detail="Active task not found")
        broadcast_task_event("tasks_updated", {"reason": "deleted", "task_id": task_id})
        return {"status": "deleted", "task": removed}

    @router.post("/v1/tasks/{task_id}/permanent-request")
    async def request_permanent_delete(task_id: str, request: Request) -> Dict[str, Any]:
        store = _get_task_store(request)
        approvals = _get_approval_store(request)
        try:
            action = store.request_permanent_delete(task_id, approval_store=approvals)
        except KeyError:
            raise HTTPException(status_code=404, detail="Task not found")
        return {
            "status": "confirmation_required",
            "approval_id": action.id,
            "task_id": task_id,
        }

    @router.delete("/v1/tasks/{task_id}/permanent")
    async def permanent_delete_task(
        task_id: str,
        request: Request,
        approval_id: str = "",
    ) -> Dict[str, Any]:
        store = _get_task_store(request)
        approvals = _get_approval_store(request)
        if not approval_id:
            try:
                action = store.request_permanent_delete(task_id, approval_store=approvals)
            except KeyError:
                raise HTTPException(status_code=404, detail="Task not found")
            raise HTTPException(
                status_code=409,
                detail={
                    "status": "confirmation_required",
                    "approval_id": action.id,
                    "task_id": task_id,
                },
            )
        try:
            purged = store.permanent_delete_task(
                task_id, approval_id=approval_id, approval_store=approvals
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        if not purged:
            raise HTTPException(status_code=404, detail="Task not found")
        broadcast_task_event("tasks_updated", {"reason": "permanent_delete", "task_id": task_id})
        return {"status": "purged", "task_id": task_id}

    @router.get("/v1/tasks/notifications")
    async def list_notifications(
        request: Request,
        kind: Optional[str] = None,
        limit: int = 20,
    ) -> Dict[str, Any]:
        store = _get_task_store(request)
        notifs = store.list_notifications(kind=kind, limit=limit)
        return {
            "notifications": notifs,
            "next_briefing_ist": next_briefing_ist(),
            "channels": get_channel_status(),
        }

    @router.post("/v1/tasks/notifications/{notif_id}/ack")
    async def acknowledge_notification(notif_id: str, request: Request) -> Dict[str, Any]:
        store = _get_task_store(request)
        ok = store.acknowledge_notification(notif_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Notification not found")
        return {"status": "acknowledged", "id": notif_id}

    @router.get("/v1/tasks/events")
    async def stream_task_events(request: Request) -> StreamingResponse:
        loop = asyncio.get_running_loop()
        queue = subscribe_task_events(loop)

        async def _gen():
            try:
                yield "event: connected\ndata: {}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        msg = await asyncio.wait_for(queue.get(), timeout=25.0)
                        yield msg
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                unsubscribe_task_events(loop, queue)

        return StreamingResponse(
            _gen(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    return router


__all__ = ["create_tasks_router"]
