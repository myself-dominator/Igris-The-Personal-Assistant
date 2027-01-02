"""Unified deterministic command router shared by chat and task API routes.

Ensures clear script, procedure, dry-run, job, and exact-path file commands
bypass the LLM (preventing false "I only manage reminders" replies even from
stale cached clients/service workers) and report capability failures honestly.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from igris.core.app_status import igris_update_status_reply
from igris.functions.dry_run import (
    dry_run_app_updates,
    dry_run_linux_package_updates,
    dry_run_procedure,
)
from igris.functions.file_operations import (
    create_file_exact,
    edit_file_exact,
    parse_direct_file_command,
)
from igris.functions.job_runner import JobManager
from igris.functions.quick_actions import QUICK, run_quick_action
from igris.functions.rust_bridge import classify_igris_command, rust_backend_active
from igris.functions.script_procedures import ScriptProcedureStore
from igris.functions.web_blocker import (
    DEFAULT_HOSTS_PATH,
    handle_web_block_command,
    parse_web_block_request,
)
from igris.tasks.app_updates import (
    APP_UPDATE_SCOPE_SUMMARY,
    DEFAULT_BATCH_PATH,
    check_app_updates,
    get_app_update_status,
    parse_app_update_intent,
    run_msstore_app_updates,
    run_winget_app_updates,
)
from igris.tasks.linux_package_updates import (
    check_linux_package_updates,
    is_linux_package_updates_opted_in,
    run_linux_package_updates,
)
from igris.tasks.local_scripts import (
    DEFAULT_SCRIPTS_ROOT,
    MULTIFUNCTION_SHA256,
    LocalScriptRunner,
    discover_scripts,
    find_matching_scripts,
    match_script_task,
)
from igris.tasks.store import TaskStore
from igris.tools.approval_store import ApprovalStore

_JOB_ID_RE = re.compile(r"\b([a-f0-9]{6,32})\b", re.IGNORECASE)
_LIST_SCRIPTS_FALLBACK_RE = re.compile(
    r"^(?:(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*)?(?:please\s+|kindly\s+|(?:can|could|would)\s+you\s+)?"
    "(?:(?:list|show|discover|scan|what(?:\\s+are)?)\\s+(?:all\\s+)?(?:my\\s+)"
    "?(?:local\\s+)?scripts?(?:\\s+(?:and\\s+)?options?)?(?:\\s+in\\s+[A-Za-z0-9_ "
    ".:\\\\-]+)?"
    "|(?:list|show|discover|scan)\\s+(?:the\\s+)?options?\\s+in\\s+[A-Za-z0-9_ "
    ".-]+\\.(?:bat|cmd|ps1))[?.!]*$",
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
    "(?:dry[- "
    "]?run|simulate|preview|test)\\s+(?:(?:the|my)\\s+)?(?:app\\s+updates?|updat(?:e|"
    "ing)\\s+(?:all\\s+(?:of\\s+)?(?:my\\s+)?apps?|my\\s+apps?)|"
    "multifunction(?:\\.bat)?\\s+option\\s*2)[.!?]*$",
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
        return (
            "file_create" if parsed_file["operation"] == "create_file" else "file_edit"
        )
    if _NEG_FALLBACK_RE.search(cleaned):
        return "blocked_or_negated"
    if QUICK.fullmatch(cleaned):
        return "quick_action"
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
            f"{o['label']} "
            f"[{'reviewed' if o.get('reviewed') else o.get('risk_hint', 'unreviewed')}]"
            for o in script.get("options", [])
        )
        lines.append(f"- {script['script_name']}: {opts}")
    return "\n".join(lines)


def format_procedures_reply(procedures: List[Dict[str, Any]]) -> str:
    if not procedures:
        return "No reviewed script procedures are saved."
    lines = []
    for proc in procedures:
        state = (
            "verified"
            if proc.get("hash_verified")
            else proc.get("verification_status", "unverified")
        )
        lines.append(
            (
                "- "
                f"{proc['procedure_id']}"
                ": "
                f"{proc['script_name']}"
                " ("
                f"{proc['entrypoint_arg']}"
                ", risk="
                f"{proc['risk']}"
                ", "
                f"{state}"
                ")"
            )
        )
    return "\n".join(lines)


def format_jobs_reply(jobs: List[Dict[str, Any]]) -> str:
    if not jobs:
        return "No background jobs recorded yet."
    lines = []
    for job in jobs[:10]:
        lines.append(
            f"- {job['id']}: {job['title']} [{job['status']}] — {job['message']}"
        )
    return "\n".join(lines)


def handle_direct_command(
    text: str,
    *,
    procedure_store: ScriptProcedureStore,
    task_store: Optional[TaskStore] = None,
    request_id: str = "",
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
    hosts_path: Path = DEFAULT_HOSTS_PATH,
    backup_dir: Optional[Path] = None,
    is_admin_fn: Optional[Callable[[], bool]] = None,
    dns_flush_fn: Optional[Callable[[], Any]] = None,
    app_update_check_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    msstore_update_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    winget_update_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    app_update_run_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    linux_check_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    linux_dry_run_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    linux_update_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    linux_opt_in: Optional[bool] = None,
) -> Dict[str, Any]:
    "Handle clear script, app-update, web-blocking, procedure, job, and file commands."
    if reply := igris_update_status_reply(text):
        return {
            "handled": True,
            "intent": "igris_update_status",
            "status": "ok",
            "reply": reply,
        }

    intent = classify_igris_command(text)
    # Older installed Rust extensions may not know the new command family.
    if intent == "quick_action" or QUICK.fullmatch(text.strip()):
        result = run_quick_action(text, task_store, allow_mutation, request_id)
        if result is not None:
            return result
        return {"handled": False, "intent": "none"}
    if intent == "blocked_or_negated":
        return {"handled": False, "intent": intent}

    # Check app-update intents exclusively via tightened parse_app_update_intent()
    # (so stale compiled Rust regexes cannot bypass question/bare-phrase guards).
    update_kind = parse_app_update_intent(text)
    if update_kind is not None:
        if update_kind == "linux_check":
            fn = linux_check_fn or check_linux_package_updates
            if async_jobs and job_manager is not None:
                job = job_manager.submit_job(
                    kind="app_update_check",
                    title="Check Linux package updates",
                    side_effect="safe",
                    payload={"scope": "linux_check_only"},
                    work_fn=lambda _cancel: fn(),
                )
                return {
                    "handled": True,
                    "intent": "app_update_linux_check",
                    "status": job["status"],
                    "job_id": job["id"],
                    "job": job,
                    "reply": (
                        "Started read-only Linux package update check as job "
                        f"{job['id']}"
                        " (no packages will be modified)."
                    ),
                }
            res = fn()
            return {
                "handled": True,
                "intent": "app_update_linux_check",
                **res,
                "reply": res["message"],
            }

        if update_kind == "linux_dry_run":
            fn = linux_dry_run_fn or dry_run_linux_package_updates
            if async_jobs and job_manager is not None:
                job = job_manager.submit_job(
                    kind="script_dry_run",
                    title="Dry run: Linux package updates",
                    side_effect="safe",
                    payload={"scope": "linux_dry_run", "dry_run": True},
                    work_fn=lambda _cancel: fn(),
                )
                return {
                    "handled": True,
                    "intent": "app_update_linux_dry_run",
                    "status": job["status"],
                    "dry_run": True,
                    "job_id": job["id"],
                    "job": job,
                    "reply": (
                        "Started harmless Linux package update dry run as job "
                        f"{job['id']}"
                        " (no real packages modified)."
                    ),
                }
            res = fn()
            return {
                "handled": True,
                "intent": "app_update_linux_dry_run",
                **res,
                "reply": res["message"],
            }

        if update_kind == "check":
            check_fn = app_update_check_fn or check_app_updates
            if async_jobs and job_manager is not None:
                job = job_manager.submit_job(
                    kind="app_update_check",
                    title="Check app updates (WinGet)",
                    side_effect="safe",
                    payload={"scope": "winget_check_only"},
                    work_fn=lambda _cancel: check_fn(),
                )
                return {
                    "handled": True,
                    "intent": "app_update_check",
                    "status": job["status"],
                    "job_id": job["id"],
                    "job": job,
                    "reply": (
                        f"Started read-only app update check as job {job['id']} (no "
                        "apps will be modified). "
                        f"{APP_UPDATE_SCOPE_SUMMARY}"
                    ),
                }
            res = check_fn()
            return {
                "handled": True,
                "intent": "app_update_check",
                **res,
                "reply": res["message"],
            }

        if not allow_mutation:
            return {
                "handled": True,
                "intent": f"app_updates_{update_kind}",
                "status": "forbidden",
                "reply": "Local client header required to update installed apps.",
            }

        if update_kind == "linux_update":
            enabled = (
                is_linux_package_updates_opted_in()
                if linux_opt_in is None
                else bool(linux_opt_in)
            )
            fn = linux_update_fn or run_linux_package_updates
            if not enabled:
                res = fn(
                    opt_in=False,
                    approval_store=approval_store,
                    approval_id=approval_id,
                    publish_fn=publish_app_update_fn,
                )
                return {
                    "handled": True,
                    "intent": "app_updates_linux",
                    **res,
                    "reply": res["message"],
                }
            if approval_id == "" and linux_update_fn is None:
                res = fn(
                    opt_in=True,
                    approval_store=approval_store,
                    approval_id="",
                    publish_fn=publish_app_update_fn,
                )
                return {
                    "handled": True,
                    "intent": "app_updates_linux",
                    **res,
                    "reply": res["message"],
                }
            if async_jobs and job_manager is not None:
                job = job_manager.submit_job(
                    kind="app_update_linux",
                    title="Update Linux packages",
                    side_effect="installer",
                    payload={"scope": "linux_packages"},
                    work_fn=lambda _cancel: fn(
                        opt_in=True,
                        approval_store=approval_store,
                        approval_id=approval_id,
                        publish_fn=publish_app_update_fn,
                    ),
                    notify_on_complete=False,
                )
                return {
                    "handled": True,
                    "intent": "app_updates_linux",
                    "status": job["status"],
                    "job_id": job["id"],
                    "job": job,
                    "reply": (
                        "Started opt-in Linux package update job "
                        f"{job['id']}"
                        ". Verified outcome will be posted when it finishes."
                    ),
                }
            res = fn(
                opt_in=True,
                approval_store=approval_store,
                approval_id=approval_id,
                publish_fn=publish_app_update_fn,
            )
            return {
                "handled": True,
                "intent": "app_updates_linux",
                **res,
                "reply": res["message"],
            }

        if update_kind == "winget":
            fn = winget_update_fn or run_winget_app_updates
            if (
                approval_store is not None
                and not approval_id
                and winget_update_fn is None
            ):
                res = fn(
                    approval_store=approval_store,
                    approval_id="",
                    publish_fn=publish_app_update_fn,
                )
                return {
                    "handled": True,
                    "intent": "app_updates_winget",
                    **res,
                    "reply": res["message"],
                }
            if async_jobs and job_manager is not None:
                job = job_manager.submit_job(
                    kind="app_update_winget",
                    title="Update apps (WinGet)",
                    side_effect="installer",
                    payload={"scope": "winget_all"},
                    work_fn=lambda _cancel: fn(
                        approval_store=approval_store,
                        approval_id=approval_id,
                        publish_fn=publish_app_update_fn,
                    ),
                    notify_on_complete=False,
                )
                return {
                    "handled": True,
                    "intent": "app_updates_winget",
                    "status": job["status"],
                    "job_id": job["id"],
                    "job": job,
                    "reply": (
                        f"Started direct WinGet update job {job['id']}. "
                        f"{APP_UPDATE_SCOPE_SUMMARY} Verified outcome will be posted "
                        "when it finishes."
                    ),
                }
            res = fn(
                approval_store=approval_store,
                approval_id=approval_id,
                publish_fn=publish_app_update_fn,
            )
            return {
                "handled": True,
                "intent": "app_updates_winget",
                **res,
                "reply": res["message"],
            }

        if update_kind == "msstore":
            store_fn = msstore_update_fn or run_msstore_app_updates
            if (
                approval_store is not None
                and not approval_id
                and msstore_update_fn is None
            ):
                res = store_fn(
                    approval_store=approval_store,
                    approval_id="",
                    publish_fn=publish_app_update_fn,
                )
                return {
                    "handled": True,
                    "intent": "app_updates_msstore",
                    **res,
                    "reply": res["message"],
                }
            if async_jobs and job_manager is not None:
                job = job_manager.submit_job(
                    kind="app_update_msstore",
                    title="Update Microsoft Store apps (WinGet msstore)",
                    side_effect="installer",
                    payload={"scope": "winget_msstore"},
                    work_fn=lambda _cancel: store_fn(
                        approval_store=approval_store,
                        approval_id=approval_id,
                        publish_fn=publish_app_update_fn,
                    ),
                    notify_on_complete=False,
                )
                return {
                    "handled": True,
                    "intent": "app_updates_msstore",
                    "status": job["status"],
                    "job_id": job["id"],
                    "job": job,
                    "reply": (
                        f"Started Microsoft Store-scoped update as job {job['id']}. "
                        "Scope: WinGet `msstore` source only (non-WinGet Store apps "
                        "must be updated in "
                        "Microsoft Store → Library → Get updates). Outcome will be "
                        "posted when finished."
                    ),
                }
            res = store_fn(
                approval_store=approval_store,
                approval_id=approval_id,
                publish_fn=publish_app_update_fn,
            )
            return {
                "handled": True,
                "intent": "app_updates_msstore",
                **res,
                "reply": res["message"],
            }

        # Full WinGet app-update workflow: always verify procedure, fixed target, &
        # pinned SHA-256.
        proc = procedure_store.get_procedure("update_all_apps")
        if proc is None or not proc.enabled:
            return {
                "handled": True,
                "intent": "app_updates",
                "ok": False,
                "status": "unreviewed_recipe",
                "reply": (
                    "App updates cannot run because reviewed procedure "
                    "`update_all_apps` is absent or disabled."
                ),
            }
        if (
            proc.script_name.casefold() != DEFAULT_BATCH_PATH.name.casefold()
            or proc.reviewed_sha256.casefold() != MULTIFUNCTION_SHA256.casefold()
        ):
            return {
                "handled": True,
                "intent": "app_updates",
                "ok": False,
                "status": "unreviewed_change",
                "reply": (
                    "App updates blocked: `update_all_apps` no longer points to the "
                    "reviewed "
                    f"`{DEFAULT_BATCH_PATH.name}` hash."
                ),
            }
        reviewed_opts = procedure_store.reviewed_options()
        runner = LocalScriptRunner(
            root=scripts_root,
            reviewed=reviewed_opts,
            approval_store=approval_store,
            publish_fn=publish_app_update_fn,
        )
        if get_app_update_status().get("status") == "running":
            return {
                "handled": True,
                "intent": "app_updates",
                "status": "already_running",
                "started": False,
                "reply": (
                    "An app update job is already running. Check `list my jobs` or "
                    "wait for completion."
                ),
            }
        # Pre-check path, pinned hash, and entry point before spawning a background job.
        if app_update_run_fn is None:
            verify_res = runner.run(
                proc.script_name, proc.option_id, params=params, approval_id=approval_id
            )
            if verify_res.get("status") in {
                "unsafe_path",
                "unreviewed",
                "unreviewed_change",
                "missing_entrypoint",
                "failed",
                "already_running",
            }:
                return {
                    "handled": True,
                    "intent": "app_updates",
                    "ok": False
                    if verify_res.get("status") != "already_running"
                    else True,
                    **verify_res,
                    "reply": verify_res.get("message")
                    or f"App updates status: {verify_res.get('status')}.",
                }
            return {
                "handled": True,
                "intent": "app_updates",
                **verify_res,
                "reply": (
                    (
                        verify_res.get("message")
                        or (
                            "Started Multifunction.bat option 2 update check in the "
                            "background."
                        )
                    )
                    + f" {APP_UPDATE_SCOPE_SUMMARY}"
                ),
            }
        if async_jobs and job_manager is not None:
            job = job_manager.submit_job(
                kind="app_update",
                title="Update all apps (Multifunction.bat option 2)",
                side_effect="installer",
                payload={"script_name": proc.script_name, "scope": "winget_all"},
                work_fn=lambda _cancel: app_update_run_fn(
                    publish_fn=publish_app_update_fn
                ),
                notify_on_complete=False,
            )
            return {
                "handled": True,
                "intent": "app_updates",
                "status": job["status"],
                "job_id": job["id"],
                "job": job,
                "reply": (
                    f"Started app update job {job['id']} via `Multifunction.bat` "
                    "option 2. "
                    f"{APP_UPDATE_SCOPE_SUMMARY} Verified outcome will be posted "
                    "when it finishes."
                ),
            }
        res = app_update_run_fn(publish_fn=publish_app_update_fn)
        return {
            "handled": True,
            "intent": "app_updates",
            **res,
            "reply": res.get("message")
            or res.get("body")
            or f"App updates status: {res.get('status')}.",
        }

    # Website block/unblock/clarify workflow (compatible with WEB Blocking.ps1,
    # approval-gated).
    wb_parsed = parse_web_block_request(text)
    if wb_parsed is not None and wb_parsed["action"] != "list":
        if wb_parsed["action"] in {"block", "unblock"} and not allow_mutation:
            return {
                "handled": True,
                "intent": f"web_{wb_parsed['action']}",
                "status": "forbidden",
                "reply": "Local client header required for website blocking changes.",
            }
        wb_res = handle_web_block_command(
            text,
            approval_store=approval_store,
            approval_id=approval_id,
            hosts_path=hosts_path,
            backup_dir=backup_dir,
            is_admin_fn=is_admin_fn,
            dns_flush_fn=dns_flush_fn,
            scripts_root=scripts_root,
        )
        if wb_res is not None:
            return wb_res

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
        job = (
            job_manager.get_job(job_id)
            if (job_manager is not None and job_id)
            else None
        )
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
            "reply": (
                f"Job {job['id']} ({job['title']}): {job['status']} — {job['message']}"
            ),
        }

    if intent == "job_cancel":
        if not allow_mutation:
            return {
                "handled": True,
                "intent": intent,
                "status": "forbidden",
                "reply": "Local client header required to cancel jobs.",
            }
        m = _JOB_ID_RE.search(text)
        job_id = m.group(1) if m else ""
        if job_manager is None or not job_id:
            return {
                "handled": True,
                "intent": intent,
                "status": "unavailable",
                "reply": "Job manager is unavailable.",
            }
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
                "reply": (
                    "Dry run rejected: reviewed procedure `update_all_apps` is absent "
                    "or disabled."
                ),
            }
        batch_path = Path(scripts_root) / proc.script_name
        expected_sha = proc.reviewed_sha256

        def _work(_cancel):
            return dry_run_app_updates(
                batch_path=batch_path, expected_sha256=expected_sha
            )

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
                "reply": (
                    "Started harmless dry run job "
                    f"{job['id']}"
                    " (copy + fake WinGet, no real apps modified)."
                ),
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
                "reply": (
                    "Could not parse the exact file path and content/edit. Provide "
                    "quoted absolute paths."
                ),
            }
        if parsed["operation"] == "ambiguous_file":
            return {
                "handled": True,
                "intent": intent,
                "status": "ambiguous_path",
                "reply": parsed["message"],
            }
        if not allow_mutation:
            return {
                "handled": True,
                "intent": intent,
                "status": "forbidden",
                "reply": "Local client header required for file mutations.",
            }

        def _file_work(_cancel):
            if parsed["operation"] == "create_file":
                return create_file_exact(
                    parsed["path"], parsed["content"], allowed_dirs=allowed_dirs
                )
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
                "reply": (
                    "Accepted "
                    f"{title}"
                    " as background job "
                    f"{job['id']}"
                    ". Results will persist even if this tab closes."
                ),
            }
        res = _file_work(None)  # type: ignore[arg-type]
        return {"handled": True, "intent": intent, **res, "reply": res["message"]}

    reviewed_opts = procedure_store.reviewed_options()
    if intent == "list_scripts":
        inventory = discover_scripts(scripts_root, reviewed=reviewed_opts)
        script_dicts = [s.to_dict() for s in inventory]
        return {
            "handled": True,
            "intent": intent,
            "status": "list_inventory",
            "rust_backend": rust_backend_active(),
            "scripts": script_dicts,
            "reply": format_inventory_reply(script_dicts),
        }

    # Check reviewed aliases first without touching the Scripts folder on normal chat
    # turns.
    match = match_script_task(text, inventory=[], reviewed=reviewed_opts, params=params)
    if match is None:
        stripped_lead = re.sub(
            r"^(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*(?:(?:please|kindly|(?:can|could|would)\s+you)\s+)?",
            "",
            " ".join((text or "").strip().split()),
            flags=re.IGNORECASE,
        )
        # Answer read-only script discovery questions ("which script...", "find a script
        # to...").
        if re.match(
            r"^(?:find|locate|search\s+for|which|do\s+i\s+have)\b",
            stripped_lead,
            re.IGNORECASE,
        ) and re.search(r"\bscripts?\b", stripped_lead, re.IGNORECASE):
            inventory = discover_scripts(scripts_root, reviewed=reviewed_opts)
            found = find_matching_scripts(text, inventory=inventory)
            if found is not None:
                return {"handled": True, "intent": "find_script", **found}
        # Only scan disk for unreviewed discovered script options when the phrasing
        # starts with an explicit action verb matching match_script_task()'s branch 2.
        if re.match(
            r"^(?:run|execute|start|empty|clear|clean|delete|remove|wipe|download|block|unblock)\b",
            stripped_lead,
            re.IGNORECASE,
        ):
            inventory = discover_scripts(scripts_root, reviewed=reviewed_opts)
            match = match_script_task(
                text, inventory=inventory, reviewed=reviewed_opts, params=params
            )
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
        return {
            "handled": True,
            "intent": status,
            "status": status,
            "reply": match["reply"],
        }
    if not allow_mutation:
        return {
            "handled": True,
            "intent": intent,
            "status": "forbidden",
            "reply": "Local client header required to execute script procedures.",
        }

    reg = match["registration"]
    publish_fn = (
        publish_app_update_fn if reg.delegate_app_updates else publish_script_fn
    )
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
            "reply": (
                "Accepted "
                f"{reg.label}"
                " as background job "
                f"{job['id']}"
                ". Results will persist even if this tab closes."
            ),
        }

    result = runner.run(
        reg.script_name,
        reg.option_id,
        params=match.get("params"),
        approval_id=approval_id,
    )
    reply = (
        result.get("message")
        or result.get("body")
        or f"Script status: {result.get('status')}."
    )
    return {"handled": True, "intent": intent, **result, "reply": reply}


__all__ = [
    "dry_run_procedure",
    "format_inventory_reply",
    "format_jobs_reply",
    "format_procedures_reply",
    "handle_direct_command",
    "python_classify_fallback",
]
