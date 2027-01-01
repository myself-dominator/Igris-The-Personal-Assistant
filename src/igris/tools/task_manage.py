"""Chat-independent persistent task and reminder management tool."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from igris.core.registry import ToolRegistry
from igris.core.types import ToolResult
from igris.security.file_policy import is_sensitive_file
from igris.tasks.activity_watches import (
    WATCH_KINDS,
    YOUTUBE_SUBSCRIPTIONS_COVERAGE,
    classify_youtube_watch_target,
    import_youtube_subscriptions,
    normalize_watch,
)
from igris.tasks.personal_service import broadcast_task_event
from igris.tasks.store import TaskStore
from igris.tools._paths import resolve_allowed_dirs
from igris.tools._stubs import BaseTool, ToolSpec

_MAX_SUBSCRIPTION_IMPORT_BYTES = 2_097_152


def _broadcast_watch_update(reason: str, watch_id: str | None = None) -> None:
    payload: dict[str, Any] = {"reason": reason}
    if watch_id:
        payload["watch_id"] = watch_id
    broadcast_task_event("tasks_updated", payload)


def _resolve_active_task(
    store: TaskStore, task_id: str, title: str
) -> tuple[Optional[dict[str, Any]], str]:
    if task_id:
        task = store.get_task(task_id)
        if (
            task is None
            or task.get("status") != "active"
            or task.get("deleted_at") is not None
        ):
            return None, f"Active task '{task_id}' not found."
        return task, ""

    needle = (title or "").strip().lower()
    if not needle:
        return None, "Provide 'task_id' or 'title' to identify the task."

    active = store.list_active()
    exact = [t for t in active if t["title"].strip().lower() == needle]
    if len(exact) == 1:
        return exact[0], ""
    partial = [t for t in active if needle in t["title"].strip().lower()]
    if len(partial) == 1:
        return partial[0], ""
    if len(partial) > 1:
        opts = ", ".join(f"{t['title']} ({t['id']})" for t in partial[:5])
        return None, f"Multiple matching tasks found: {opts}. Pass 'task_id'."
    return None, f"No active task matching '{title}'."


@ToolRegistry.register("task_manage")
class TaskManageTool(BaseTool):
    "Manage persistent personal tasks and IST reminders stored independently of chats."

    tool_id = "task_manage"
    is_local = True

    def __init__(self, db_path: str = "", approval_db_path: str = "") -> None:
        self._db_path = db_path
        self._approval_db_path = approval_db_path

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="task_manage",
            description=(
                "Create, list, update, complete, or permanently purge persistent "
                "personal tasks "
                "and timed reminders (stored independently of chats in Asia/Kolkata "
                "IST). "
                "Use mute_updates or unmute_updates to change automatic briefing "
                "preferences without deleting tasks or canceling explicit reminders. "
                "Use watch_add, watch_list, watch_pause, watch_resume, watch_remove, "
                "or watch_import_subscriptions for new YouTube videos, Telegram "
                "channel posts, personal Telegram messages from a specific sender, or "
                "sender-only WhatsApp/Instagram Windows notification alerts. "
                "Completed or deleted tasks are removed from the active list without "
                "recovery; "
                "permanent purge requires explicit per-task approval."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "add",
                            "list",
                            "complete",
                            "delete",
                            "update",
                            "permanent_delete",
                            "mute_updates",
                            "unmute_updates",
                            "list_muted_updates",
                            "watch_add",
                            "watch_list",
                            "watch_pause",
                            "watch_resume",
                            "watch_remove",
                            "watch_import_subscriptions",
                        ],
                        "description": (
                            "Operation to perform on persistent tasks or activity "
                            "watches."
                        ),
                    },
                    "watch_kind": {
                        "type": "string",
                        "enum": list(WATCH_KINDS),
                        "description": (
                            "Source and event type for watch_add or watch_remove by "
                            "target."
                        ),
                    },
                    "target": {
                        "type": "string",
                        "description": (
                            "YouTube channel, Telegram channel/sender "
                            "URL/@username/provider ID, or exact WhatsApp/Instagram "
                            "sender display name for watch operations."
                        ),
                    },
                    "watch_id": {
                        "type": "string",
                        "description": (
                            "Watch ID returned by watch_add or watch_list. Optional "
                            "for watch_remove when watch_kind and target are provided."
                        ),
                    },
                    "subscriptions_text": {
                        "type": "string",
                        "description": (
                            "Google Takeout subscriptions.csv text, YouTube OPML XML, "
                            "or a newline-separated list of public YouTube channels "
                            "for watch_import_subscriptions."
                        ),
                    },
                    "subscriptions_file": {
                        "type": "string",
                        "description": (
                            "Path to a local Takeout subscriptions.csv, OPML XML, or "
                            "plain text channel list for watch_import_subscriptions."
                        ),
                    },
                    "task_id": {
                        "type": "string",
                        "description": (
                            "Task ID (required for permanent_delete; optional when "
                            "title uniquely matches)."
                        ),
                    },
                    "title": {
                        "type": "string",
                        "description": "Task or reminder text.",
                    },
                    "topic": {
                        "type": "string",
                        "description": (
                            "Automatic update source (email, calendar, tasks) or "
                            "specific topic, subject phrase, or sender. Required for "
                            "mute_updates and unmute_updates."
                        ),
                    },
                    "remind_at": {
                        "type": "string",
                        "description": (
                            "Reminder time in IST (e.g. 'today 6 PM', 'tomorrow 9:30 "
                            "AM', 'in 30 minutes', or ISO-8601)."
                        ),
                    },
                    "remind_daily_at": {
                        "type": "string",
                        "description": (
                            "Daily reminder at HH:MM in IST. Use instead of remind_at "
                            "for recurring reminders. An empty string on update clears "
                            "recurrence."
                        ),
                    },
                    "due_at": {
                        "type": "string",
                        "description": "Optional due time in IST or ISO-8601.",
                    },
                    "notes": {
                        "type": "string",
                        "description": "Optional short note.",
                    },
                    "approval_id": {
                        "type": "string",
                        "description": "Approved confirmation ID for permanent_delete.",
                    },
                },
                "required": ["action"],
            },
            category="productivity",
        )

    def execute(self, **params: Any) -> ToolResult:
        action = str(params.get("action") or "list").strip().lower()
        if action == "done":
            action = "complete"
        task_id = str(params.get("task_id") or "").strip()
        title = str(params.get("title") or "").strip()
        remind_at = params.get("remind_at")
        due_at = params.get("due_at")
        notes = params.get("notes")
        approval_id = str(params.get("approval_id") or "").strip()

        store = TaskStore(db_path=self._db_path)
        approval_store = None
        try:
            if action == "watch_add":
                kind = str(params.get("watch_kind") or "")
                raw_target = str(params.get("target") or "")
                if kind == "youtube":
                    target_class = classify_youtube_watch_target(raw_target)
                    if target_class == "own_ambiguous":
                        return ToolResult(
                            tool_name=self.tool_id,
                            success=True,
                            metadata={"needs_clarification": True, "kind": "youtube"},
                            content=(
                                "Which YouTube channel should I watch (provide its "
                                "@handle, UC... channel ID, or HTTPS channel URL), "
                                "or do you want to watch all of your subscriptions? I "
                                "never assume a channel or read account cookies. "
                                f"{YOUTUBE_SUBSCRIPTIONS_COVERAGE}"
                            ),
                        )
                    if target_class == "all_subscriptions":
                        return ToolResult(
                            tool_name=self.tool_id,
                            success=True,
                            metadata={"needs_import": True, "kind": "youtube"},
                            content=(
                                "To watch all subscriptions without cookies or a Data "
                                "API key, import them with "
                                "watch_import_subscriptions using a Google Takeout "
                                "subscriptions.csv, YouTube OPML export, "
                                "or a pasted list of public @handles, UC... channel "
                                "IDs, or HTTPS channel URLs. "
                                f"{YOUTUBE_SUBSCRIPTIONS_COVERAGE}"
                            ),
                        )
                target = normalize_watch(kind, raw_target)
                existed_ids = {w["id"] for w in store.list_activity_watches()}
                watch = store.add_activity_watch(kind, target)
                created = watch["id"] not in existed_ids
                _broadcast_watch_update(
                    "watch_added" if created else "watch_reused", watch["id"]
                )
                if not created and watch.get("paused"):
                    return ToolResult(
                        tool_name=self.tool_id,
                        success=True,
                        metadata={"watch": watch, "created": False},
                        content=(
                            f"A {kind} watch for {watch['target']} already exists "
                            f"(id={watch['id']}) and is currently paused. "
                            "Use watch_resume or its checkbox in Tracking to re-"
                            "enable it."
                        ),
                    )
                detail = (
                    " Telegram requires a locally signed-in personal account."
                    if kind.startswith("telegram_")
                    else (
                        " Sender-only via the Windows notification bridge; message "
                        "content is never stored."
                    )
                    if kind in {"whatsapp_sender", "instagram_sender"}
                    else (
                        " Existing uploads will be baselined silently on the first "
                        "poll."
                    )
                )
                verb = "Saved" if created else "Already watching"
                return ToolResult(
                    tool_name=self.tool_id,
                    success=True,
                    metadata={"watch": watch, "created": created},
                    content=(
                        f"{verb}"
                        " "
                        f"{kind}"
                        " watch for "
                        f"{watch['target']}"
                        " (id="
                        f"{watch['id']}"
                        ")."
                        f"{detail}"
                    ),
                )
            if action == "watch_import_subscriptions":
                raw_text = str(params.get("subscriptions_text") or "")
                sub_file = str(params.get("subscriptions_file") or "").strip()
                if sub_file:
                    candidate = Path(sub_file).expanduser()
                    allowed_dirs = [
                        Path(d).expanduser().resolve()
                        for d in resolve_allowed_dirs(None)
                    ]
                    if is_sensitive_file(candidate):
                        return ToolResult(
                            tool_name=self.tool_id,
                            success=False,
                            content=f"Access denied: {sub_file} is a sensitive file.",
                        )
                    resolved_file = candidate.resolve()
                    if allowed_dirs and not any(
                        resolved_file == d or resolved_file.is_relative_to(d)
                        for d in allowed_dirs
                    ):
                        return ToolResult(
                            tool_name=self.tool_id,
                            success=False,
                            content=(
                                "Access denied: "
                                f"{sub_file}"
                                " is outside allowed directories."
                            ),
                        )
                    if (
                        not resolved_file.is_file()
                        or resolved_file.stat().st_size > _MAX_SUBSCRIPTION_IMPORT_BYTES
                    ):
                        return ToolResult(
                            tool_name=self.tool_id,
                            success=False,
                            content=(
                                "Subscriptions file was not found or exceeded the 2 MB "
                                "limit."
                            ),
                        )
                    raw_text = resolved_file.read_text(
                        encoding="utf-8", errors="replace"
                    )
                result = import_youtube_subscriptions(store, raw_text)
                if not result["watches"] and result["skipped"] == 0:
                    return ToolResult(
                        tool_name=self.tool_id,
                        success=False,
                        metadata={
                            "imported": 0,
                            "skipped": 0,
                            "invalid": result["invalid"],
                        },
                        content=(
                            "No valid public YouTube channels found to import. Provide "
                            "a Google Takeout "
                            "subscriptions.csv, OPML XML export, or channel "
                            "IDs/@handles/HTTPS links."
                        ),
                    )
                if result["imported"] > 0:
                    _broadcast_watch_update("watches_imported")
                return ToolResult(
                    tool_name=self.tool_id,
                    success=True,
                    metadata=result,
                    content=(
                        f"Imported {result['imported']} YouTube channel(s) "
                        f"({result['skipped']} already watched, {result['invalid']} "
                        "invalid skipped). "
                        "First poll baselines existing uploads quietly. "
                        f"{YOUTUBE_SUBSCRIPTIONS_COVERAGE}"
                    ),
                )
            if action == "watch_list":
                watches = store.list_activity_watches()
                lines = [
                    f"{watch['id']}: {watch['kind']} {watch['target']}"
                    + (" [paused]" if watch.get("paused") else "")
                    + (f" — {watch['last_error']}" if watch["last_error"] else "")
                    for watch in watches
                ]
                return ToolResult(
                    tool_name=self.tool_id,
                    success=True,
                    metadata={"watches": watches},
                    content="\n".join(lines) or "No activity watches are saved.",
                )
            if action in {"watch_pause", "watch_resume"}:
                paused = action == "watch_pause"
                watch_id = str(params.get("watch_id") or "").strip()
                if not watch_id:
                    kind = str(params.get("watch_kind") or "")
                    raw_target = str(params.get("target") or "")
                    if kind and raw_target:
                        norm = normalize_watch(kind, raw_target)
                        matches = store.find_activity_watches_by_target(
                            norm, kinds=[kind]
                        )
                        if len(matches) == 1:
                            watch_id = matches[0]["id"]
                updated = (
                    store.set_activity_watch_paused(watch_id, paused)
                    if watch_id
                    else None
                )
                if updated is None:
                    return ToolResult(
                        tool_name=self.tool_id,
                        success=False,
                        content="No watch with that ID or target. List watches first.",
                    )
                _broadcast_watch_update("watch_updated", updated["id"])
                state_word = "Paused" if paused else "Resumed"
                note = (
                    " Baselines, resolved IDs, and seen history are preserved."
                    if paused
                    else ""
                )
                return ToolResult(
                    tool_name=self.tool_id,
                    success=True,
                    metadata={"watch": updated},
                    content=(
                        f"{state_word}"
                        " "
                        f"{updated['kind']}"
                        " watch for "
                        f"{updated['target']}"
                        " (id="
                        f"{updated['id']}"
                        ")."
                        f"{note}"
                    ),
                )
            if action == "watch_remove":
                watch_id = str(params.get("watch_id") or "").strip()
                if not watch_id:
                    kind = str(params.get("watch_kind") or "")
                    raw_target = str(params.get("target") or "")
                    if kind and raw_target:
                        norm = normalize_watch(kind, raw_target)
                        matches = store.find_activity_watches_by_target(
                            norm, kinds=[kind]
                        )
                        if len(matches) == 1:
                            watch_id = matches[0]["id"]
                removed = bool(watch_id) and store.remove_activity_watch(watch_id)
                if removed:
                    _broadcast_watch_update("watch_removed", watch_id)
                return ToolResult(
                    tool_name=self.tool_id,
                    success=removed,
                    content=f"Removed activity watch {watch_id}."
                    if removed
                    else "No watch with that ID or target. List watches first.",
                )
            if action == "list_muted_updates":
                topics = store.muted_update_topics()
                return ToolResult(
                    tool_name=self.tool_id,
                    success=True,
                    metadata={"topics": topics},
                    content="Muted updates: " + ", ".join(topics)
                    if topics
                    else "No updates are muted.",
                )
            if action in {"mute_updates", "unmute_updates"}:
                muted = action == "mute_updates"
                topic = store.set_update_topic_muted(
                    str(params.get("topic") or ""), muted
                )
                return ToolResult(
                    tool_name=self.tool_id,
                    success=True,
                    metadata={"topic": topic, "muted": muted},
                    content=(
                        f"{'Muted' if muted else 'Unmuted'}"
                        " automatic updates about '"
                        f"{topic}"
                        "'."
                    ),
                )
            if action == "add":
                task = store.add_task(
                    title,
                    notes=str(notes or ""),
                    due_at=str(due_at) if due_at else None,
                    remind_at=str(remind_at) if remind_at else None,
                    remind_daily_at=params.get("remind_daily_at"),
                )
                when = (
                    f" at {task['remind_at_ist']}" if task.get("remind_at_ist") else ""
                )
                return ToolResult(
                    tool_name="task_manage",
                    content=f"Saved task '{task['title']}' (id={task['id']}){when}.",
                    success=True,
                    metadata={"task": task},
                )

            if action == "list":
                active = store.list_active()
                if not active:
                    return ToolResult(
                        tool_name="task_manage",
                        content="No remaining active tasks.",
                        success=True,
                        metadata={"tasks": []},
                    )
                lines = []
                for t in active:
                    when = (
                        f" — remind {t['remind_at_ist']}"
                        if t.get("remind_at_ist")
                        else ""
                    )
                    lines.append(f"- [{t['id']}] {t['title']}{when}")
                return ToolResult(
                    tool_name="task_manage",
                    content="\n".join(lines),
                    success=True,
                    metadata={"tasks": active},
                )

            if action in ("complete", "delete"):
                target, err = _resolve_active_task(store, task_id, title)
                if target is None:
                    return ToolResult(
                        tool_name="task_manage", content=err, success=False
                    )
                removed = store.complete_or_delete_task(
                    target["id"], completed=(action == "complete")
                )
                verb = "Completed and removed" if action == "complete" else "Deleted"
                return ToolResult(
                    tool_name="task_manage",
                    content=(
                        f"{verb}"
                        " '"
                        f"{target['title']}"
                        "' ("
                        f"{target['id']}"
                        ") from active tasks."
                    ),
                    success=removed is not None,
                    metadata={"task": removed},
                )

            if action == "update":
                target, err = _resolve_active_task(
                    store, task_id, title if not task_id else ""
                )
                if target is None:
                    return ToolResult(
                        tool_name="task_manage", content=err, success=False
                    )
                updated = store.update_task(
                    target["id"],
                    title=title if (task_id and title) else None,
                    notes=str(notes) if notes is not None else None,
                    due_at=str(due_at) if due_at is not None else None,
                    remind_at=str(remind_at) if remind_at is not None else None,
                    remind_daily_at=params.get("remind_daily_at"),
                )
                if updated is None:
                    return ToolResult(
                        tool_name="task_manage",
                        content="Task not found or not active.",
                        success=False,
                    )
                when = (
                    f" ({updated['remind_at_ist']})"
                    if updated.get("remind_at_ist")
                    else ""
                )
                return ToolResult(
                    tool_name="task_manage",
                    content=f"Updated '{updated['title']}' ({updated['id']}){when}.",
                    success=True,
                    metadata={"task": updated},
                )

            if action == "permanent_delete":
                if not task_id:
                    return ToolResult(
                        tool_name="task_manage",
                        content="Exact 'task_id' is required for permanent deletion.",
                        success=False,
                    )
                from igris.tools.approval_store import ApprovalStore

                approval_store = (
                    ApprovalStore(db_path=self._approval_db_path)
                    if self._approval_db_path
                    else ApprovalStore()
                )
                if not approval_id:
                    pending = store.request_permanent_delete(
                        task_id, approval_store=approval_store
                    )
                    return ToolResult(
                        tool_name="task_manage",
                        content=(
                            "Confirmation required before permanently deleting task "
                            f"{task_id}. "
                            f"Approve action {pending.id} in the Approvals bell."
                        ),
                        success=False,
                        metadata={
                            "pending_confirmation": True,
                            "approval_id": pending.id,
                            "task_id": task_id,
                        },
                    )
                purged = store.permanent_delete_task(
                    task_id, approval_id=approval_id, approval_store=approval_store
                )
                return ToolResult(
                    tool_name="task_manage",
                    content=f"Permanently deleted task {task_id}."
                    if purged
                    else f"Task {task_id} not found.",
                    success=purged,
                    metadata={"purged": purged, "task_id": task_id},
                )

            return ToolResult(
                tool_name="task_manage",
                content=f"Unsupported action '{action}'.",
                success=False,
            )
        except (ValueError, KeyError, PermissionError) as exc:
            return ToolResult(tool_name="task_manage", content=str(exc), success=False)
        finally:
            store.close()
            if approval_store is not None:
                approval_store.close()


__all__ = ["TaskManageTool"]
