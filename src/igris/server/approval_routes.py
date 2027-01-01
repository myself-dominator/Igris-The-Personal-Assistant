"""REST endpoints for the proactive-agent approval queue."""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from igris.tools.approval_store import (
    STATUS_APPROVED,
    STATUS_DENIED,
    STATUS_EXECUTED,
    TIER_HIGH,
    ApprovalStore,
    PendingAction,
)

try:
    from fastapi import APIRouter, HTTPException, Request
except ImportError:
    raise ImportError("fastapi is required for approval routes")

logger = logging.getLogger(__name__)

router = APIRouter()

# Singleton that shares the same DB file as ProactiveAgent (WAL mode is safe)
_store: Optional[ApprovalStore] = None


def _get_store(request: Optional[Request] = None) -> ApprovalStore:
    if request is not None:
        svc = getattr(request.app.state, "personal_service", None)
        if svc is not None:
            return svc.approvals
        app_store = getattr(request.app.state, "task_approval_store", None)
        if app_store is not None:
            return app_store
    global _store
    if _store is None:
        _store = ApprovalStore()
    return _store


def _serialize(action: PendingAction) -> Dict[str, Any]:
    return {
        "id": action.id,
        "action_type": action.action_type,
        "description": action.description,
        "payload": action.payload,
        "permission_key": action.permission_key,
        "tier": action.tier,
        "status": action.status,
        "created_at": action.created_at,
        "expires_at": action.expires_at,
    }


@router.get("/v1/approvals/pending")
async def list_pending_approvals(request: Request) -> Dict[str, Any]:
    store = _get_store(request)
    store.expire_stale()
    actions = store.list_pending()
    return {"actions": [_serialize(a) for a in actions], "count": len(actions)}


@router.post("/v1/approvals/{action_id}/approve")
async def approve_action(action_id: str, request: Request) -> Dict[str, Any]:
    store = _get_store(request)
    action = store.get_action(action_id)
    if action is None:
        raise HTTPException(status_code=404, detail="Action not found")
    if action.action_type in {"winget_update", "linux_package_update"}:
        from igris.server.tasks_routes import (
            _get_job_manager,
            require_local_app_update_client,
        )
        from igris.tasks.app_updates import run_winget_app_updates
        from igris.tasks.linux_package_updates import run_linux_package_updates

        require_local_app_update_client(request)
        scope = action.payload.get("scope")
        if action.action_type == "linux_package_update" and scope == "linux_packages":
            run_update = run_linux_package_updates
            options: Dict[str, Any] = {}
            title = "Update Linux packages"
        elif action.action_type == "winget_update" and scope in {
            "winget_all",
            "winget_msstore",
        }:
            run_update = run_winget_app_updates
            options = {"source": "msstore" if scope == "winget_msstore" else None}
            title = (
                "Update Microsoft Store apps (WinGet)"
                if scope == "winget_msstore"
                else "Update apps (WinGet)"
            )
        else:
            raise HTTPException(
                status_code=400, detail="Invalid app update approval scope."
            )

        job_manager = _get_job_manager(request)
        if not store.approve_pending_action(action_id):
            raise HTTPException(
                status_code=409,
                detail="This update approval was already decided or expired.",
            )
        job = job_manager.submit_job(
            kind=f"app_update_{scope}",
            title=title,
            side_effect="installer",
            payload={"scope": scope},
            work_fn=lambda _cancel: run_update(
                approval_store=store, approval_id=action_id, **options
            ),
        )
        return {"status": job["status"], "id": action_id, "job_id": job["id"]}

    if action.action_type == "gmail_trash_message":
        import httpx
        from starlette.concurrency import run_in_threadpool

        from igris.connectors.gmail import GmailConnector
        from igris.connectors.store import KnowledgeStore
        from igris.server.tasks_routes import require_local_app_update_client

        require_local_app_update_client(request)
        account = action.payload.get("account")
        message_id = action.payload.get("message_id")
        if (
            action.tier != TIER_HIGH
            or action.permission_key != "gmail:trash"
            or not isinstance(account, str)
            or not account
            or not isinstance(message_id, str)
            or not message_id
        ):
            raise HTTPException(status_code=400, detail="Invalid Gmail Trash approval.")
        if not store.approve_pending_action(
            action_id
        ) or not store.claim_approved_action(
            action_id, action_type="gmail_trash_message", permission_key="gmail:trash"
        ):
            raise HTTPException(
                status_code=409, detail="This approval was already decided."
            )
        try:
            await run_in_threadpool(
                GmailConnector().trash_confirmed, account, message_id
            )
        except (httpx.HTTPError, RuntimeError, ValueError) as exc:
            store.update_status(action_id, "failed")
            raise HTTPException(
                status_code=502,
                detail=(
                    "Gmail Trash failed. Check the mailbox and its OAuth grant "
                    "before trying again."
                ),
            ) from exc
        try:
            with KnowledgeStore() as knowledge:
                knowledge.delete(f"gmail:{message_id}")
        except Exception:
            logger.warning(
                "Gmail Trash succeeded, but its indexed copy could not be removed."
            )
        return {"status": "executed", "id": action_id}

    store.update_status(action_id, STATUS_APPROVED)
    logger.info("Action %s approved via UI", action_id)

    if action.action_type == "task_permanent_delete":
        task_id = str(action.payload.get("task_id") or "")
        if not task_id:
            raise HTTPException(
                status_code=400, detail="Missing task_id in approval payload"
            )
        from igris.tasks.personal_service import broadcast_task_event
        from igris.tasks.store import TaskStore

        svc = getattr(request.app.state, "personal_service", None)
        task_store = (
            svc.store
            if svc is not None
            else getattr(request.app.state, "task_store", None)
        )
        owns_store = task_store is None
        if task_store is None:
            task_store = TaskStore()
        try:
            purged = task_store.permanent_delete_task(
                task_id, approval_id=action_id, approval_store=store
            )
        finally:
            if owns_store:
                task_store.close()
        broadcast_task_event(
            "tasks_updated", {"reason": "permanent_delete", "task_id": task_id}
        )
        return {
            "status": "executed",
            "id": action_id,
            "purged": purged,
            "task_id": task_id,
        }

    if action.action_type == "outbound_email_approval":
        from igris.tasks.personal_service import execute_approved_outbound_email

        result = execute_approved_outbound_email(action)
        if result.get("status") == "sent":
            store.update_status(action_id, STATUS_EXECUTED)
        return {"status": result.get("status", "approved"), "id": action_id}

    return {"status": "approved", "id": action_id}


@router.post("/v1/approvals/{action_id}/deny")
async def deny_action(action_id: str, request: Request) -> Dict[str, Any]:
    store = _get_store(request)
    action = store.get_action(action_id)
    if action is None:
        raise HTTPException(status_code=404, detail="Action not found")
    store.update_status(action_id, STATUS_DENIED)
    logger.info("Action %s denied via UI", action_id)
    return {"status": "denied", "id": action_id}


__all__ = ["router"]
