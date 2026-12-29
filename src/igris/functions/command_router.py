"""Unified deterministic command router shared by chat and task API routes.

Ensures clear script, procedure, dry-run, job, and exact-path file commands
bypass the LLM (preventing false "I only manage reminders" replies even from
stale cached clients/service workers) and report capability failures honestly.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from igris.functions.dry_run import dry_run_app_updates, dry_run_procedure
from igris.functions.file_operations import (
    create_file_exact,
    edit_file_exact,
    parse_direct_file_command,
)
from igris.functions.job_runner import JobManager
from igris.functions.rust_bridge import classify_igris_command, rust_backend_active
from igris.functions.script_procedures import ScriptProcedureStore
from igris.tasks.local_scripts import (
    DEFAULT_SCRIPTS_ROOT,
    LocalScriptRunner,
    discover_scripts,
    match_script_task,
)
from igris.tools.approval_store import ApprovalStore

_JOB_ID_RE = re.compile(r"\b([a-f0-9]{6,32})\b", re.IGNORECASE)
_LIST_SCRIPTS_FALLBACK_RE = re.compile(
    r"^(?:(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*)?(?:please\s+|kindly\s+|(?:can|could|would)\s+you\s+)?"
    r"(?:(?:list|show|discover|scan|what(?:\s+are)?)\s+(?:all\s+)?(?:my\s+)?(?:local\s+)?scripts?(?:\s+(?:and\s+)?options?)?(?:\s+in\s+[A-Za-z0-9_ .:\\-]+)?"
    r"|(?:list|show|discover|scan)\s+(?:the\s+)?options?\s+in\s+[A-Za-z0-9_ .-]+\.(?:bat|cmd|ps1))[?.!]*$",
    re.IGNORECASE,
)
_LIST_PROCS_FALLBACK_RE = re.compile(
    r"^(?:(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*)?(?:please\s+)?"
    r"(?:list|show|view|what(?:\s+are)?)\s+(?:all\s+)?(?:my\s+)?(?:saved\s+|local\s+|reviewed\s+)?(?:script\s+)?procedures?[?.!]*$",
    re.IGNORECASE,
)
_SHOW_BLOCKED_FALLBACK_RE = re.compile(
    r"^(?:(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*)?(?:please\s+)?"
    r"(?:(?:show|list|what|which)\s+(?:my\s+)?(?:websites?|sites?|urls?)\s+(?:are\s+)?blocked|(?:show|list)\s+(?:my\s+)?blocked\s+(?:websites?|sites?|urls?))[?.!]*$",
    re.IGNORECASE,
)
_DRY_RUN_FALLBACK_RE = re.compile(
    r"^(?:(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*)?(?:please\s+)?"
    r"(?:dry[- ]?run|simulate|preview|test)\s+(?:(?:the|my)\s+)?(?:app\s+updates?|updat(?:e|ing)\s+(?:all\s+(?:of\s+)?(?:my\s+)?apps?|my\s+apps?)|multifunction(?:\.bat)?\s+option\s*2)[.!?]*$",
    re.IGNORECASE,
)
_JOB_LIST_FALLBACK_RE = re.compile(
    r"^(?:(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*)?(?:please\s+)?"
    r"(?:list|show|view|check)\s+(?:all\s+)?(?:my\s+)?(?:background\s+|recent\s+)?jobs?[?.!]*$",
    re.IGNORECASE,
)
_JOB_STATUS_FALLBACK_RE = re.compile(
    r"^(?:(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*)?(?:job\s+status|status\s+of\s+job)\s+[a-f0-9]{6,32}[?.!]*$",
    re.IGNORECASE,
)
_JOB_CANCEL_FALLBACK_RE = re.compile(
    r"^(?:(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*)?(?:cancel|stop|abort)\s+job\s+[a-f0-9]{6,32}[.!?]*$",
    re.IGNORECASE,
)
_NEG_FALLBACK_RE = re.compile(
    r"\b(?:don['’]?t|do\s+not|never|not\s+to|without|what\s+if|suppose|hypothetically|how\s+(?:do|can|to)|explain|he\s+said|she\s+said|tutorial|for\s+example)\b",
    re.IGNORECASE,
)


def python_classify_fallback(text: str) -> str:
    cleaned = " ".join((text or "").strip().split())
    if not cleaned:
        return "none"
    parsed_file = parse_direct_file_command(cleaned)
    if parsed_file and not _NEG_FALLBACK_RE.search(cleaned):
        return "file_create" if parsed_file["operation"] == "create_file" else "file_edit"
    if _NEG_FALLBACK_RE.search(cleaned):
        return "blocked_or_negated"
    if _LIST_SCRIPTS_FALLBACK_RE.fullmatch(cleaned):
        return "list_scripts"
    if _LIST_PROCS_FALLBACK_RE.fullmatch(cleaned):
        return "list_procedures"
    if _SHOW_BLOCKED_FALLBACK_RE.fullmatch(cleaned):
        return "show_blocked"
    if _DRY_RUN_FALLBACK_RE.fullmatch(cleaned):
        return "dry_run_app_updates"
    if _JOB_LIST_FALLBACK_RE.fullmatch(cleaned):
        return "job_list"
    if _JOB_STATUS_FALLBACK_RE.fullmatch(cleaned):
        return "job_status"
    if _JOB_CANCEL_FALLBACK_RE.fullmatch(cleaned):
        return "job_cancel"
    return "none"


def format_inventory_reply(scripts: List[Dict[str, Any]]) -> str:
    if not scripts:
        return "No scripts found in the configured Scripts folder."
    lines = []
    for script in scripts:
        opts = ", ".join(
            f"{o['label']} [{'reviewed' if o.get('reviewed') else o.get('risk_hint', 'unreviewed')}]"
            for o in script.get("options", [])
        )
        lines.append(f"- {script['script_name']}: {opts}")
    return "\n".join(lines)


def format_procedures_reply(procedures: List[Dict[str, Any]]) -> str:
    if not procedures:
        return "No reviewed script procedures are saved."
    lines = []
    for proc in procedures:
        state = "verified" if proc.get("hash_verified") else proc.get("verification_status", "unverified")
        lines.append(
            f"- {proc['procedure_id']}: {proc['script_name']} ({proc['entrypoint_arg']}, risk={proc['risk']}, {state})"
        )
    return "\n".join(lines)


def format_jobs_reply(jobs: List[Dict[str, Any]]) -> str:
    if not jobs:
        return "No background jobs recorded yet."
    lines = []
    for job in jobs[:10]:
        lines.append(f"- {job['id']}: {job['title']} [{job['status']}] — {job['message']}")
    return "\n".join(lines)


def handle_direct_command(
    text: str,
    *,
    procedure_store: ScriptProcedureStore,
    job_manager: Optional[JobManager] = None,
    approval_store: Optional[ApprovalStore] = None,
    scripts_root: Path = DEFAULT_SCRIPTS_ROOT,
    allowed_dirs: Optional[List[str]] = None,
    params: Optional[Dict[str, str]] = None,
    approval_id: str = "",
    publish_script_fn: Optional[Callable[..., Any]] = None,
    publish_app_update_fn: Optional[Callable[..., Any]] = None,
    allow_mutation: bool = True,
    async_jobs: bool = True,
) -> Dict[str, Any]:
    """Handle clear script, procedure, dry-run, job, and file commands deterministically."""
    intent = classify_igris_command(text)
    if intent == "blocked_or_negated":
        return {"handled": False, "intent": intent}

    reviewed_opts = procedure_store.reviewed_options()
    inventory = discover_scripts(scripts_root, reviewed=reviewed_opts)

    if intent == "list_scripts":
        script_dicts = [s.to_dict() for s in inventory]
        return {
            "handled": True,
            "intent": intent,
            "status": "list_inventory",
            "rust_backend": rust_backend_active(),
            "scripts": script_dicts,
            "reply": format_inventory_reply(script_dicts),
        }

    if intent == "list_procedures":
        info = procedure_store.list_with_status()
        return {
            "handled": True,
            "intent": intent,
            "status": "list_procedures",
            "rust_backend": rust_backend_active(),
            **info,
            "reply": format_procedures_reply(info["procedures"]),
        }

    if intent == "job_list":
        jobs = job_manager.list_jobs() if job_manager is not None else []
        return {
            "handled": True,
            "intent": intent,
            "status": "job_list",
            "jobs": jobs,
            "reply": format_jobs_reply(jobs),
        }

    if intent == "job_status":
        m = _JOB_ID_RE.search(text)
        job_id = m.group(1) if m else ""
        job = job_manager.get_job(job_id) if (job_manager is not None and job_id) else None
        if job is None:
            return {
                "handled": True,
                "intent": intent,
                "status": "not_found",
                "reply": f"No background job found with id {job_id}.",
            }
        return {
            "handled": True,
            "intent": intent,
            "status": job["status"],
            "job": job,
            "reply": f"Job {job['id']} ({job['title']}): {job['status']} — {job['message']}",
        }

    if intent == "job_cancel":
        if not allow_mutation:
            return {"handled": True, "intent": intent, "status": "forbidden", "reply": "Local client header required to cancel jobs."}
        m = _JOB_ID_RE.search(text)
        job_id = m.group(1) if m else ""
        if job_manager is None or not job_id:
            return {"handled": True, "intent": intent, "status": "unavailable", "reply": "Job manager is unavailable."}
        res = job_manager.cancel_job(job_id)
        return {"handled": True, "intent": intent, **res, "reply": res["message"]}

    if intent == "dry_run_app_updates":
        proc = procedure_store.get_procedure("update_all_apps")
        if proc is None or not proc.enabled:
            return {
                "handled": True,
                "intent": intent,
                "ok": False,
                "status": "unreviewed_recipe",
                "dry_run": True,
                "reply": "Dry run rejected: reviewed procedure `update_all_apps` is absent or disabled.",
            }
        batch_path = Path(scripts_root) / proc.script_name
        expected_sha = proc.reviewed_sha256

        def _work(_cancel):
            return dry_run_app_updates(batch_path=batch_path, expected_sha256=expected_sha)

        if async_jobs and job_manager is not None:
            job = job_manager.submit_job(
                kind="script_dry_run",
                title="Dry run: update all apps",
                side_effect="safe",
                payload={"script_name": batch_path.name, "dry_run": True},
                work_fn=_work,
            )
            return {
                "handled": True,
                "intent": intent,
                "status": job["status"],
                "dry_run": True,
                "job_id": job["id"],
                "job": job,
                "reply": f"Started harmless dry run job {job['id']} (copy + fake WinGet, no real apps modified).",
            }
        res = _work(None)  # type: ignore[arg-type]
        return {"handled": True, "intent": intent, **res, "reply": res["message"]}

    if intent in {"file_create", "file_edit"}:
        parsed = parse_direct_file_command(text)
        if parsed is None:
            return {
                "handled": True,
                "intent": intent,
                "status": "invalid_command",
                "reply": "Could not parse the exact file path and content/edit. Provide quoted absolute paths.",
            }
        if parsed["operation"] == "ambiguous_file":
            return {"handled": True, "intent": intent, "status": "ambiguous_path", "reply": parsed["message"]}
        if not allow_mutation:
            return {"handled": True, "intent": intent, "status": "forbidden", "reply": "Local client header required for file mutations."}

        def _file_work(_cancel):
            if parsed["operation"] == "create_file":
                return create_file_exact(parsed["path"], parsed["content"], allowed_dirs=allowed_dirs)
            return edit_file_exact(
                parsed["path"],
                action=parsed["action"],
                old_text=parsed.get("old_text", ""),
                new_text=parsed.get("new_text", ""),
                line=parsed.get("line", ""),
                allowed_dirs=allowed_dirs,
            )

        if async_jobs and job_manager is not None:
            title = (
                f"Create file: {Path(parsed['path']).name}"
                if parsed["operation"] == "create_file"
                else f"Edit file: {Path(parsed['path']).name}"
            )
            job = job_manager.submit_job(
                kind=parsed["operation"],
                title=title,
                side_effect="file_mutation",
                payload={"path": parsed["path"], "operation": parsed["operation"]},
                work_fn=_file_work,
            )
            return {
                "handled": True,
                "intent": intent,
                "status": job["status"],
                "job_id": job["id"],
                "job": job,
                "reply": f"Accepted {title} as background job {job['id']}. Results will persist even if this tab closes.",
            }
        res = _file_work(None)  # type: ignore[arg-type]
        return {"handled": True, "intent": intent, **res, "reply": res["message"]}

    # Fall back to script task matcher (show_blocked, app_updates, reviewed aliases, unreviewed notices).
    match = match_script_task(text, inventory=inventory, reviewed=reviewed_opts, params=params)
    if match is None:
        return {"handled": False, "intent": intent}

    status = match["status"]
    if status == "list_inventory":
        return {
            "handled": True,
            "intent": "list_scripts",
            "status": "list_inventory",
            "scripts": match["scripts"],
            "reply": format_inventory_reply(match["scripts"]),
        }
    if status in {"ambiguous", "missing_params", "unreviewed"}:
        return {"handled": True, "intent": status, "status": status, "reply": match["reply"]}
    if not allow_mutation:
        return {"handled": True, "intent": intent, "status": "forbidden", "reply": "Local client header required to execute script procedures."}

    reg = match["registration"]
    publish_fn = publish_app_update_fn if reg.delegate_app_updates else publish_script_fn
    runner = LocalScriptRunner(
        root=scripts_root,
        reviewed=reviewed_opts,
        approval_store=approval_store,
        publish_fn=publish_fn,
    )
    if async_jobs and job_manager is not None and not reg.delegate_app_updates:
        job = job_manager.submit_job(
            kind="script_run",
            title=reg.label,
            side_effect=reg.risk,
            payload={"script_name": reg.script_name, "option_id": reg.option_id},
            work_fn=lambda _cancel: runner.run(
                reg.script_name,
                reg.option_id,
                params=match.get("params"),
                approval_id=approval_id,
            ),
            notify_on_complete=False,  # runner.run emits via publish_fn once
        )
        return {
            "handled": True,
            "intent": intent,
            "status": job["status"],
            "job_id": job["id"],
            "job": job,
            "reply": f"Accepted {reg.label} as background job {job['id']}. Results will persist even if this tab closes.",
        }

    result = runner.run(
        reg.script_name,
        reg.option_id,
        params=match.get("params"),
        approval_id=approval_id,
    )
    reply = result.get("message") or result.get("body") or f"Script status: {result.get('status')}."
    return {"handled": True, "intent": intent, **result, "reply": reply}


__all__ = [
    "dry_run_procedure",
    "format_inventory_reply",
    "format_jobs_reply",
    "format_procedures_reply",
    "handle_direct_command",
    "python_classify_fallback",
]
