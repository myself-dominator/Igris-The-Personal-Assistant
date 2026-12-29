"""REST + SSE routes for persistent tasks, reminders, and 1 PM / 9 PM IST briefings."""

from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from igris.tasks.activity_watches import (
    YOUTUBE_SUBSCRIPTIONS_COVERAGE,
    classify_youtube_watch_target,
    normalize_watch,
    parse_watch_request,
    parse_youtube_subscription_import,
)
from igris.tasks.app_updates import (
    get_app_update_status,
    start_default_app_updates_async,
)
from igris.functions.command_router import handle_direct_command
from igris.functions.dry_run import dry_run_app_updates, dry_run_procedure
from igris.functions.file_operations import create_file_exact, edit_file_exact
from igris.functions.job_runner import JobManager
from igris.functions.rust_bridge import rust_backend_active
from igris.functions.script_procedures import ScriptProcedureStore
from igris.tasks.local_scripts import (
    LocalScriptRunner,
    discover_scripts,
    get_local_script_status,
)
from igris.tasks.notification_bridge import (
    BRIDGE_TOKEN_HEADER,
    ensure_bridge_token,
    get_bridge_status,
    ingest_sender_event,
    record_bridge_heartbeat,
    verify_bridge_token,
)
from igris.tasks.personal_service import (
    broadcast_task_event,
    get_channel_status,
    next_briefing_ist,
    personal_preferences,
    subscribe_task_events,
    unsubscribe_task_events,
)
from igris.tasks.store import TaskStore
from igris.tools.approval_store import ApprovalStore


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


class WatchCreateRequest(BaseModel):
    kind: str
    target: str = ""


class WatchCommandRequest(BaseModel):
    text: str


class WatchImportRequest(BaseModel):
    subscriptions_text: str


class BridgeHeartbeatRequest(BaseModel):
    state: str
    detail: str = ""
    apps_seen: Optional[list[str]] = None


class ScriptCommandRequest(BaseModel):
    text: str
    params: Optional[Dict[str, str]] = None
    approval_id: str = ""


class ScriptRunRequest(BaseModel):
    script_name: str
    option_id: str
    params: Optional[Dict[str, str]] = None
    approval_id: str = ""
    dry_run: bool = False


class ScriptProcedureRequest(BaseModel):
    procedure_id: Optional[str] = None
    script_name: str
    option_id: str
    label: str
    reviewed_sha256: str
    entrypoint_arg: str
    risk: str = "safe"
    aliases: list[str] = []
    required_params: list[str] = []
    param_validators: Dict[str, str] = {}
    allowed_root: Optional[str] = None
    dry_run_supported: bool = True
    delegate_app_updates: bool = False
    enabled: bool = True
    notes: str = ""


class ScriptDryRunRequest(BaseModel):
    script_name: Optional[str] = None
    option_id: Optional[str] = None
    procedure_id: Optional[str] = None


class FileCreateRequest(BaseModel):
    path: str
    content: str
    encoding: str = "utf-8"
    sync: bool = False


class FileEditRequest(BaseModel):
    path: str
    action: Literal["replace", "add_line", "remove_line"] = "replace"
    old_text: str = ""
    new_text: str = ""
    line: str = ""
    sync: bool = False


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


def _get_procedure_store(request: Request) -> ScriptProcedureStore:
    store = getattr(request.app.state, "procedure_store", None)
    if store is None:
        store = ScriptProcedureStore()
        request.app.state.procedure_store = store
    return store


def _get_job_manager(request: Request) -> JobManager:
    mgr = getattr(request.app.state, "job_manager", None)
    if mgr is None:
        svc = getattr(request.app.state, "personal_service", None)
        mgr = JobManager(
            broadcast_fn=broadcast_task_event,
            notify_fn=svc.publish_script_result_notification if svc is not None else None,
        )
        request.app.state.job_manager = mgr
    return mgr


def _get_allowed_dirs(request: Request) -> Optional[list[str]]:
    cfg = getattr(request.app.state, "config", None)
    sec = getattr(cfg, "security", None) if cfg is not None else None
    dirs = list(getattr(sec, "allowed_dirs", None) or []) if sec is not None else []
    return dirs or None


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

    @router.post("/v1/tasks/watches/command")
    async def run_watch_command(body: WatchCommandRequest, request: Request) -> Dict[str, Any]:
        parsed = parse_watch_request(body.text)
        if parsed is None:
            return {"handled": False}
        store = _get_task_store(request)
        action = parsed["action"]
        if action == "watch_list":
            watches = store.list_activity_watches()
            lines = [
                f"- {w['id']}: {w['kind']} {w['target']}"
                + (f" — {w['last_error']}" if w.get("last_error") else "")
                for w in watches
            ]
            return {
                "handled": True,
                "watches": watches,
                "reply": "\n".join(lines) or "No activity watches are saved.",
            }
        if action == "watch_remove":
            wid = parsed["watch_id"]
            removed = store.remove_activity_watch(wid)
            return {
                "handled": True,
                "removed": removed,
                "reply": f"Removed activity watch {wid}." if removed else f"No activity watch found with ID {wid}.",
            }
        if action == "watch_remove_target":
            kind, target = parsed["watch_kind"], parsed["target"]
            match = next((w for w in store.list_activity_watches() if w["kind"] == kind and w["target"] == target), None)
            removed = bool(match) and store.remove_activity_watch(match["id"])
            return {
                "handled": True,
                "removed": removed,
                "reply": f"Stopped watching {target}." if removed else f"No {kind} watch found for {target}.",
            }
        if action == "watch_clarify":
            return {
                "handled": True,
                "needs_clarification": True,
                "reply": (
                    "Provide a valid public YouTube @handle, UC... channel ID, or HTTPS channel URL. "
                    f"{YOUTUBE_SUBSCRIPTIONS_COVERAGE}"
                ),
            }
        kind, raw_target = parsed["watch_kind"], parsed["target"]
        if kind == "youtube":
            target_class = classify_youtube_watch_target(raw_target)
            if target_class == "own_ambiguous":
                return {
                    "handled": True,
                    "needs_clarification": True,
                    "reply": (
                        "Which YouTube channel should I watch (@handle, UC... channel ID, or HTTPS channel URL), "
                        "or do you want to watch all of your subscriptions? "
                        f"{YOUTUBE_SUBSCRIPTIONS_COVERAGE}"
                    ),
                }
            if target_class == "all_subscriptions":
                return {
                    "handled": True,
                    "needs_import": True,
                    "reply": (
                        "Import your subscriptions using a Google Takeout subscriptions.csv, YouTube OPML export, "
                        "or a pasted list of public channels (POST /v1/tasks/watches/import or ask me to import them). "
                        f"{YOUTUBE_SUBSCRIPTIONS_COVERAGE}"
                    ),
                }
        target = normalize_watch(kind, raw_target)
        watch = store.add_activity_watch(kind, target)
        return {
            "handled": True,
            "watch": watch,
            "reply": (
                f"Saved {kind} watch for {target} (id={watch['id']}). "
                "Existing uploads will be baselined silently on the first poll."
            ),
        }

    @router.get("/v1/tasks/watches")
    async def list_watches(request: Request) -> Dict[str, Any]:
        return {"watches": _get_task_store(request).list_activity_watches()}

    @router.post("/v1/tasks/watches")
    async def create_watch(body: WatchCreateRequest, request: Request) -> Dict[str, Any]:
        try:
            target = normalize_watch(body.kind, body.target)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        watch = _get_task_store(request).add_activity_watch(body.kind, target)
        return {"watch": watch}

    @router.post("/v1/tasks/watches/import")
    async def import_watches(body: WatchImportRequest, request: Request) -> Dict[str, Any]:
        try:
            targets, invalid = parse_youtube_subscription_import(body.subscriptions_text)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        store = _get_task_store(request)
        existing = {w["target"] for w in store.list_activity_watches() if w["kind"] == "youtube"}
        imported = []
        skipped = 0
        for target in targets:
            if target in existing:
                skipped += 1
                continue
            imported.append(store.add_activity_watch("youtube", target))
        return {
            "imported": len(imported),
            "skipped": skipped,
            "invalid": invalid,
            "watches": imported,
            "coverage": YOUTUBE_SUBSCRIPTIONS_COVERAGE,
        }

    @router.delete("/v1/tasks/watches/{watch_id}")
    async def delete_watch(watch_id: str, request: Request) -> Dict[str, Any]:
        if not _get_task_store(request).remove_activity_watch(watch_id):
            raise HTTPException(status_code=404, detail="Activity watch not found")
        return {"removed": True, "id": watch_id}

    @router.get("/v1/tasks/app-updates/status")
    async def app_updates_status() -> Dict[str, Any]:
        return get_app_update_status()

    def require_local_app_update_client(request: Request) -> None:
        if not is_loopback(request):
            raise HTTPException(status_code=403, detail="App updates can only be triggered locally.")
        client_tag = (request.headers.get("x-igris-client") or "").strip().lower()
        if client_tag not in {"web", "desktop", "cli"}:
            raise HTTPException(status_code=403, detail="Missing or invalid X-Igris-Client header.")
        sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
        if sec_fetch_site and sec_fetch_site not in {"same-origin", "same-site", "none"}:
            raise HTTPException(status_code=403, detail="Cross-site app update requests are blocked.")
        origin = request.headers.get("origin")
        if origin is not None:
            origin_clean = origin.strip().lower()
            trusted_origin = bool(
                re.fullmatch(
                    r"https?://(?:127\.0\.0\.1|localhost|\[::1\])(?::\d{1,5})?|tauri://localhost|https://tauri\.localhost",
                    origin_clean,
                )
            )
            if not trusted_origin:
                raise HTTPException(status_code=403, detail="Untrusted browser Origin for app updates.")

    @router.post("/v1/tasks/app-updates/run")
    async def app_updates_run(request: Request, dry_run: bool = False) -> Dict[str, Any]:
        require_local_app_update_client(request)
        svc = getattr(request.app.state, "personal_service", None)
        publish_fn = svc.publish_app_update_notification if svc is not None else None
        if dry_run:
            proc_store = _get_procedure_store(request)
            proc = proc_store.get_procedure("update_all_apps")
            if proc is None or not proc.enabled:
                return {
                    "ok": False,
                    "status": "unreviewed_recipe",
                    "started": False,
                    "dry_run": True,
                    "message": "Dry run rejected: reviewed procedure `update_all_apps` is absent or disabled.",
                }
            job = _get_job_manager(request).submit_job(
                kind="script_dry_run",
                title="Dry run: update all apps",
                side_effect="safe",
                payload={"dry_run": True},
                work_fn=lambda _cancel: dry_run_app_updates(
                    batch_path=Path(proc.allowed_root) / proc.script_name,
                    expected_sha256=proc.reviewed_sha256,
                ),
            )
            return {"status": job["status"], "started": True, "dry_run": True, "job_id": job["id"], "job": job}
        return start_default_app_updates_async(publish_fn=publish_fn)

    @router.get("/v1/tasks/scripts")
    async def list_local_scripts(request: Request) -> Dict[str, Any]:
        proc_store = _get_procedure_store(request)
        info = proc_store.list_with_status()
        return {
            **info,
            "rust_backend_active": rust_backend_active(),
            "recent_jobs": _get_job_manager(request).list_jobs(limit=10),
            "last_result": get_local_script_status(),
        }

    @router.get("/v1/tasks/scripts/procedures")
    async def list_script_procedures(request: Request) -> Dict[str, Any]:
        return _get_procedure_store(request).list_with_status()

    @router.post("/v1/tasks/scripts/procedures")
    async def upsert_script_procedure(body: ScriptProcedureRequest, request: Request) -> Dict[str, Any]:
        require_local_app_update_client(request)
        try:
            proc = _get_procedure_store(request).upsert_procedure(body.model_dump(exclude_none=True))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"ok": True, "procedure": proc.to_dict()}

    @router.delete("/v1/tasks/scripts/procedures/{procedure_id}")
    async def delete_script_procedure(procedure_id: str, request: Request) -> Dict[str, Any]:
        require_local_app_update_client(request)
        removed = _get_procedure_store(request).delete_procedure(procedure_id)
        if not removed:
            raise HTTPException(status_code=404, detail="Script procedure not found.")
        return {"ok": True, "removed": True, "procedure_id": procedure_id}

    @router.post("/v1/tasks/scripts/dry-run")
    async def run_script_dry_run(body: ScriptDryRunRequest, request: Request) -> Dict[str, Any]:
        require_local_app_update_client(request)
        proc_store = _get_procedure_store(request)
        proc = (
            proc_store.get_procedure(body.procedure_id)
            if body.procedure_id
            else next(
                (
                    p
                    for p in proc_store.list_procedures()
                    if body.script_name
                    and body.option_id
                    and p.script_name.casefold() == body.script_name.casefold()
                    and p.option_id.casefold() == body.option_id.casefold()
                ),
                None,
            )
        )
        if proc is None or not proc.enabled:
            return {
                "ok": False,
                "status": "unreviewed_recipe",
                "started": False,
                "dry_run": True,
                "message": "Dry run rejected: matching enabled reviewed procedure was not found.",
            }
        return await asyncio.to_thread(
            dry_run_procedure,
            script_name=proc.script_name,
            option_id=proc.option_id,
            entrypoint_arg=proc.entrypoint_arg,
            reviewed_sha256=proc.reviewed_sha256,
            risk=proc.risk,
            root=proc.allowed_root,
        )

    @router.post("/v1/tasks/scripts/command")
    async def run_script_command(body: ScriptCommandRequest, request: Request) -> Dict[str, Any]:
        svc = getattr(request.app.state, "personal_service", None)
        client_tag = (request.headers.get("x-igris-client") or "").strip().lower()
        allow_mut = False
        if is_loopback(request) and client_tag in {"web", "desktop", "cli"}:
            try:
                require_local_app_update_client(request)
                allow_mut = True
            except HTTPException:
                allow_mut = False
        return await asyncio.to_thread(
            handle_direct_command,
            body.text,
            procedure_store=_get_procedure_store(request),
            job_manager=_get_job_manager(request),
            approval_store=_get_approval_store(request),
            allowed_dirs=_get_allowed_dirs(request),
            params=body.params,
            approval_id=body.approval_id,
            publish_script_fn=svc.publish_script_result_notification if svc is not None else None,
            publish_app_update_fn=svc.publish_app_update_notification if svc is not None else None,
            allow_mutation=allow_mut,
            async_jobs=True,
        )

    @router.post("/v1/tasks/scripts/run")
    async def run_reviewed_script(body: ScriptRunRequest, request: Request) -> Dict[str, Any]:
        require_local_app_update_client(request)
        proc_store = _get_procedure_store(request)
        if body.dry_run:
            proc = next(
                (
                    p
                    for p in proc_store.list_procedures()
                    if p.script_name.casefold() == body.script_name.casefold()
                    and p.option_id.casefold() == body.option_id.casefold()
                ),
                None,
            )
            if proc is None:
                return {"status": "unreviewed", "started": False, "dry_run": True, "message": "Procedure not found in reviewed store."}
            return await asyncio.to_thread(
                dry_run_procedure,
                script_name=proc.script_name,
                option_id=proc.option_id,
                entrypoint_arg=proc.entrypoint_arg,
                reviewed_sha256=proc.reviewed_sha256,
                risk=proc.risk,
                root=proc.allowed_root,
            )
        svc = getattr(request.app.state, "personal_service", None)
        publish_fn = svc.publish_script_result_notification if svc is not None else None
        reviewed_opts = proc_store.reviewed_options()
        runner = LocalScriptRunner(
            reviewed=reviewed_opts,
            approval_store=_get_approval_store(request),
            publish_fn=publish_fn,
        )
        job = _get_job_manager(request).submit_job(
            kind="script_run",
            title=f"{body.script_name}:{body.option_id}",
            side_effect="reviewed_script",
            payload={"script_name": body.script_name, "option_id": body.option_id},
            work_fn=lambda _cancel: runner.run(
                body.script_name,
                body.option_id,
                params=body.params,
                approval_id=body.approval_id,
            ),
            notify_on_complete=False,
        )
        return {"started": True, "status": job["status"], "job_id": job["id"], "job": job}

    @router.get("/v1/tasks/jobs")
    async def list_background_jobs(request: Request, limit: int = 25) -> Dict[str, Any]:
        return {"jobs": _get_job_manager(request).list_jobs(limit=limit)}

    @router.get("/v1/tasks/jobs/{job_id}")
    async def get_background_job(job_id: str, request: Request) -> Dict[str, Any]:
        job = _get_job_manager(request).get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found.")
        return {"job": job}

    @router.post("/v1/tasks/jobs/{job_id}/cancel")
    async def cancel_background_job(job_id: str, request: Request) -> Dict[str, Any]:
        require_local_app_update_client(request)
        res = _get_job_manager(request).cancel_job(job_id)
        if res.get("status") == "not_found":
            raise HTTPException(status_code=404, detail=res["message"])
        return res

    @router.post("/v1/tasks/files/create")
    async def api_create_file_exact(body: FileCreateRequest, request: Request) -> Dict[str, Any]:
        require_local_app_update_client(request)
        allowed_dirs = _get_allowed_dirs(request)
        if body.sync:
            return await asyncio.to_thread(
                create_file_exact, body.path, body.content, allowed_dirs=allowed_dirs, encoding=body.encoding
            )
        job = _get_job_manager(request).submit_job(
            kind="create_file",
            title=f"Create file: {body.path.split('\\')[-1].split('/')[-1]}",
            side_effect="file_mutation",
            payload={"path": body.path},
            work_fn=lambda _cancel: create_file_exact(
                body.path, body.content, allowed_dirs=allowed_dirs, encoding=body.encoding
            ),
        )
        return {"started": True, "status": job["status"], "job_id": job["id"], "job": job}

    @router.post("/v1/tasks/files/edit")
    async def api_edit_file_exact(body: FileEditRequest, request: Request) -> Dict[str, Any]:
        require_local_app_update_client(request)
        allowed_dirs = _get_allowed_dirs(request)
        if body.sync:
            return await asyncio.to_thread(
                edit_file_exact,
                body.path,
                action=body.action,
                old_text=body.old_text,
                new_text=body.new_text,
                line=body.line,
                allowed_dirs=allowed_dirs,
            )
        job = _get_job_manager(request).submit_job(
            kind="edit_file",
            title=f"Edit file: {body.path.split('\\')[-1].split('/')[-1]}",
            side_effect="file_mutation",
            payload={"path": body.path, "action": body.action},
            work_fn=lambda _cancel: edit_file_exact(
                body.path,
                action=body.action,
                old_text=body.old_text,
                new_text=body.new_text,
                line=body.line,
                allowed_dirs=allowed_dirs,
            ),
        )
        return {"started": True, "status": job["status"], "job_id": job["id"], "job": job}

    def require_bridge_token(request: Request) -> None:
        if (
            not is_loopback(request)
            or request.headers.get("origin") is not None
            or request.headers.get("sec-fetch-site") is not None
        ):
            raise HTTPException(status_code=403, detail="Loopback bridge client required.")
        if not verify_bridge_token(request.headers.get(BRIDGE_TOKEN_HEADER)):
            raise HTTPException(status_code=403, detail="Invalid notification bridge token.")

    @router.get("/v1/tasks/notifications/bridge/status")
    async def bridge_status(request: Request) -> Dict[str, Any]:
        if is_loopback(request):
            ensure_bridge_token()
        return get_bridge_status(_get_task_store(request))

    @router.post("/v1/tasks/notifications/bridge/heartbeat")
    async def bridge_heartbeat(body: BridgeHeartbeatRequest, request: Request) -> Dict[str, Any]:
        require_bridge_token(request)
        record = record_bridge_heartbeat(
            _get_task_store(request),
            body.state,
            detail=body.detail,
            apps_seen=body.apps_seen,
        )
        return {"ok": True, "state": record["state"]}

    @router.post("/v1/tasks/notifications/bridge/ingest")
    async def bridge_ingest(request: Request) -> Dict[str, Any]:
        require_bridge_token(request)
        try:
            payload = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.")
        svc = getattr(request.app.state, "personal_service", None)
        publish_fn = svc._publish_activity_notification if svc is not None else None
        return ingest_sender_event(_get_task_store(request), payload, publish_fn=publish_fn)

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
