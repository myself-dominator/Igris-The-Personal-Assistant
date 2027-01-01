"""Sync Igris runtime activity and coding-session runs to Automation Workbench."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

logger = logging.getLogger(__name__)

workbench_router = APIRouter(prefix="/v1/workbench", tags=["workbench"])

_MAX_RUNS_PER_PROJECT = 50
_NO_CACHE_HEADERS = {
    "Cache-Control": "no-cache, no-store, must-revalidate",
    "Pragma": "no-cache",
    "Expires": "0",
}
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}

_OUTCOME_MAP = {
    "success": "Successful",
    "successful": "Successful",
    "completed": "Successful",
    "done": "Successful",
    "ok": "Successful",
    "error": "Failed",
    "failed": "Failed",
    "failure": "Failed",
    "timeout": "Failed",
    "cancelled": "Cancelled",
    "canceled": "Cancelled",
    "stopped": "Cancelled",
}

_STREAM_LOCK = threading.Lock()
_STREAM_SUBSCRIBERS: set[Tuple[asyncio.AbstractEventLoop, asyncio.Queue[str]]] = set()

_SYNC_LOCK = threading.Lock()
_LAST_SYNC_TS = 0.0
_MIN_EVENT_SYNC_INTERVAL_S = 0.5


def default_workbench_html_path() -> Path:
    """Return the path to the user's Automation-Workbench.html file."""
    override = os.environ.get("IGRIS_WORKBENCH_HTML", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / "Documents" / "Automation-Workbench.html"


def default_feed_js_path() -> Path:
    """Return the companion JS feed path next to Automation-Workbench.html."""
    override = os.environ.get("IGRIS_WORKBENCH_FEED", "").strip()
    if override:
        return Path(override).expanduser()
    return default_workbench_html_path().parent / "automation-workbench-feed.js"


def default_session_log_path() -> Path:
    """Return the JSON store used for coding-session runs."""
    override = os.environ.get("IGRIS_WORKBENCH_SESSION_LOG", "").strip()
    if override:
        return Path(override).expanduser()
    return default_workbench_html_path().parent / ".automation-workbench-runs.json"


def _resolve_igris_home() -> Path:
    try:
        from igris.core.paths import get_config_dir

        return get_config_dir()
    except Exception:
        return Path.home() / ".igris"


def _find_repo_dir() -> Optional[Path]:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "pyproject.toml").exists() and (parent / ".git").exists():
            return parent
    return None


def _iso_from_timestamp(ts: Any) -> str:
    """Convert an epoch timestamp or ISO string into a valid ISO-8601 UTC string."""
    if isinstance(ts, str) and ts.strip():
        return ts.strip()
    try:
        val = float(ts)
        if val > 0:
            return datetime.fromtimestamp(val, tz=timezone.utc).isoformat()
    except (TypeError, ValueError):
        pass
    return datetime.now(timezone.utc).isoformat()


def _format_seconds(val: Any) -> str:
    """Format a duration into a valid non-negative numeric string or empty string."""
    if val in (None, ""):
        return ""
    try:
        num = float(val)
        if num >= 0:
            return f"{num:.2f}".rstrip("0").rstrip(".") or "0"
    except (TypeError, ValueError):
        pass
    return ""


def _normalize_outcome(raw: Any, *, has_result: bool = True) -> str:
    if isinstance(raw, str) and raw.strip():
        mapped = _OUTCOME_MAP.get(raw.strip().lower())
        if mapped:
            return mapped
    return "Successful" if has_result else "Cancelled"


def _truncate(text: Any, limit: int = 400) -> str:
    value = str(text or "").strip()
    if len(value) <= limit:
        return value
    return value[: limit - 1] + "…"


def _atomic_write_text(path: Path, content: str, *, private: bool = False) -> None:
    """Write *content* atomically via a temporary sibling file and ``os.replace``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        if private and os.name != "nt":
            os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def get_or_create_workbench_token(igris_home: Optional[Path] = None) -> str:
    """Return the local secret token written only to the local JS feed for CSRF
    protection.
    """
    home = igris_home or _resolve_igris_home()
    token_path = home / "workbench_token"
    if token_path.exists():
        try:
            existing = token_path.read_text(encoding="utf-8").strip()
            if existing:
                return existing
        except OSError:
            pass
    token = secrets.token_urlsafe(32)
    try:
        _atomic_write_text(token_path, token, private=True)
    except OSError as exc:
        logger.debug("Could not persist workbench token: %s", exc)
    return token


def _is_loopback_client(request: Request) -> bool:
    client = getattr(request, "client", None)
    host = getattr(client, "host", "") if client else ""
    return host in _LOOPBACK_HOSTS


def _workbench_cors_headers(request: Request) -> Dict[str, str]:
    """Allow local ``file://`` (Origin: null) and localhost Workbench pages onloopback
    only.
    """
    if not _is_loopback_client(request):
        return {}
    origin = request.headers.get("origin", "").strip()
    if origin == "null" or origin.startswith(("http://127.0.0.1", "http://localhost")):
        return {
            "Access-Control-Allow-Origin": origin,
            "Vary": "Origin",
        }
    return {}


async def _parse_action_body(request: Request) -> Dict[str, Any]:
    raw = await request.body()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}


def _require_workbench_auth(
    request: Request,
    body: Dict[str, Any],
    igris_home: Optional[Path] = None,
) -> None:
    if not _is_loopback_client(request):
        raise HTTPException(
            status_code=403, detail="Workbench actions require loopback access"
        )
    presented = str(
        request.headers.get("x-workbench-token") or body.get("token") or ""
    ).strip()
    expected = get_or_create_workbench_token(igris_home)
    if not presented or not secrets.compare_digest(presented, expected):
        raise HTTPException(
            status_code=403, detail="Invalid or missing workbench token"
        )


def load_session_runs(session_log_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Load persisted coding-session runs from *session_log_path*."""
    path = session_log_path or default_session_log_path()
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    runs = data.get("runs") if isinstance(data, dict) else data
    if not isinstance(runs, list):
        return []
    return [r for r in runs if isinstance(r, dict)]


def record_session_run(
    *,
    task: str,
    outcome: str = "Successful",
    seconds: Any = "",
    inputs: str = "",
    steps: str = "",
    notes: str = "",
    project_id: str = "igris",
    run_id: Optional[str] = None,
    when: Optional[str] = None,
    session_log_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Append or update a coding-session run and persist the session log."""
    path = session_log_path or default_session_log_path()
    existing = load_session_runs(path)
    entry: Dict[str, Any] = {
        "id": run_id or f"session-{uuid.uuid4().hex[:10]}",
        "project_id": project_id or "igris",
        "task": _truncate(task, 100) or "Coding session update",
        "outcome": _normalize_outcome(outcome),
        "when": _iso_from_timestamp(when),
        "seconds": _format_seconds(seconds),
        "inputs": str(inputs or ""),
        "steps": str(steps or ""),
        "notes": str(notes or ""),
    }
    updated = [entry] + [r for r in existing if r.get("id") != entry["id"]]
    updated = updated[:_MAX_RUNS_PER_PROJECT]
    _atomic_write_text(path, json.dumps({"version": 1, "runs": updated}, indent=2))
    return entry


def _read_sqlite_traces(db_path: Path, limit: int = 20) -> List[Dict[str, Any]]:
    if not db_path.exists():
        return []
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=1.0)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT trace_id, query, agent, model, engine, result, outcome, "
                "started_at, ended_at, total_tokens, total_latency_seconds "
                "FROM traces ORDER BY started_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()
    except sqlite3.Error:
        return []


def _read_sqlite_agents(
    db_path: Path,
) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    if not db_path.exists():
        return [], []
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=1.0)
        conn.row_factory = sqlite3.Row
        try:
            agents = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, name, agent_type, status, total_runs, total_cost, "
                    "updated_at "
                    "FROM managed_agents ORDER BY updated_at DESC"
                ).fetchall()
            ]
            tasks = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, agent_id, description, status, created_at "
                    "FROM agent_tasks ORDER BY created_at DESC LIMIT 20"
                ).fetchall()
            ]
            return agents, tasks
        finally:
            conn.close()
    except sqlite3.Error:
        return [], []


def _read_pending_approvals(db_path: Path) -> List[Dict[str, Any]]:
    if not db_path.exists():
        return []
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=1.0)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT id, action_type, description, permission_key, tier, status, "
                "created_at "
                "FROM pending_actions WHERE status = 'pending' ORDER BY created_at "
                "DESC LIMIT 20"
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()
    except sqlite3.Error:
        return []


def _git_repo_summary(repo_dir: Optional[Path]) -> Dict[str, Any]:
    if repo_dir is None or not (repo_dir / ".git").exists():
        return {"branch": "", "changed": [], "recent_commits": []}

    def _run_git(args: List[str]) -> str:
        try:
            proc = subprocess.run(
                ["git", *args],
                cwd=str(repo_dir),
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            return proc.stdout.strip() if proc.returncode == 0 else ""
        except (OSError, subprocess.SubprocessError):
            return ""

    branch = _run_git(["rev-parse", "--abbrev-ref", "HEAD"])
    status_raw = _run_git(["status", "--short"])
    changed = [line.strip() for line in status_raw.splitlines() if line.strip()]
    log_raw = _run_git(["log", "-n", "5", "--pretty=format:%h %s"])
    commits = [line.strip() for line in log_raw.splitlines() if line.strip()]
    return {"branch": branch, "changed": changed, "recent_commits": commits}


def _find_adb_executable() -> Optional[str]:
    on_path = shutil.which("adb")
    if on_path:
        return on_path
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        if local_app_data:
            candidate = (
                Path(local_app_data) / "Android" / "Sdk" / "platform-tools" / "adb.exe"
            )
            if candidate.exists():
                return str(candidate)
    return None


def parse_adb_devices_output(raw: str) -> List[Dict[str, Any]]:
    """Parse ``adb devices -l`` stdout into structured device descriptors."""
    devices: List[Dict[str, Any]] = []
    for line in raw.splitlines():
        stripped = line.strip()
        if (
            not stripped
            or stripped.startswith("List of devices")
            or stripped.startswith("*")
        ):
            continue
        parts = stripped.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        model = ""
        for token in parts[2:]:
            if token.startswith("model:"):
                model = token.split(":", 1)[1].replace("_", " ")
                break
        devices.append(
            {
                "serial": serial,
                "state": state,
                "model": model,
                "wireless": ":" in serial,
            }
        )
    return devices


def discover_adb_devices(
    *, check_adb: bool = True
) -> tuple[bool, List[Dict[str, Any]]]:
    """Probe connected ADB devices safely with a short timeout."""
    if not check_adb:
        return False, []
    exe = _find_adb_executable()
    if not exe:
        return False, []
    try:
        proc = subprocess.run(
            [exe, "devices", "-l"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        if proc.returncode != 0:
            return True, []
        return True, parse_adb_devices_output(proc.stdout)
    except (OSError, subprocess.SubprocessError):
        return True, []


def discover_artemis_state(artemis_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Inspect ``~/.artemis`` (or ``IGRIS_ARTEMIS_DIR``) for env & recent traces."""
    env_dir = os.environ.get("IGRIS_ARTEMIS_DIR", "").strip()
    root = artemis_dir or (
        Path(env_dir).expanduser() if env_dir else Path.home() / ".artemis"
    )
    if not root.exists():
        return {"exists": False, "env_ready": False, "runs": [], "summary": ""}

    env_ready = (root / ".artemis_env").exists() or (root / ".env").exists()
    runs: List[Dict[str, Any]] = []
    candidates: List[Path] = []
    for sub in ("traces", "logs", "runs"):
        subdir = root / sub
        if subdir.is_dir():
            candidates.extend(
                p
                for p in subdir.iterdir()
                if p.is_file() and p.suffix.lower() in (".json", ".jsonl", ".log")
            )
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    for item in candidates[:10]:
        stat = item.stat()
        outcome = "Successful"
        notes = f"Artifact: {item.name}"
        if item.suffix.lower() == ".json":
            try:
                parsed = json.loads(item.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    raw_out = parsed.get("outcome") or parsed.get("status")
                    if raw_out:
                        outcome = _normalize_outcome(raw_out)
                    summary = (
                        parsed.get("summary")
                        or parsed.get("goal")
                        or parsed.get("error")
                    )
                    if summary:
                        notes = _truncate(summary, 350)
            except (OSError, json.JSONDecodeError):
                pass
        runs.append(
            {
                "id": f"oj-artemis-{item.stem}",
                "task": _truncate(f"Artemis trace: {item.stem}", 100),
                "outcome": outcome,
                "when": _iso_from_timestamp(stat.st_mtime),
                "seconds": "",
                "inputs": str(item),
                "steps": f"Artemis dir: {root}",
                "notes": notes,
            }
        )

    summary_parts = [f"Artemis root: {root}"]
    if env_ready:
        summary_parts.append("env file present")
    if runs:
        summary_parts.append(f"{len(runs)} trace file(s) detected")
    else:
        summary_parts.append("no local trace artifacts yet")
    return {
        "exists": True,
        "env_ready": env_ready,
        "runs": runs,
        "summary": " · ".join(summary_parts),
    }


def _trace_to_run(trace: Any) -> Dict[str, Any]:
    if isinstance(trace, dict):
        trace_id = trace.get("trace_id") or uuid.uuid4().hex[:8]
        query = trace.get("query") or "Igris run"
        agent = trace.get("agent") or "orchestrator"
        model = trace.get("model") or ""
        result = trace.get("result") or ""
        outcome = trace.get("outcome")
        started_at = trace.get("started_at")
        latency = trace.get("total_latency_seconds")
        tokens = trace.get("total_tokens")
    else:
        trace_id = getattr(trace, "trace_id", "") or uuid.uuid4().hex[:8]
        query = getattr(trace, "query", "") or "Igris run"
        agent = getattr(trace, "agent", "") or "orchestrator"
        model = getattr(trace, "model", "") or ""
        result = getattr(trace, "result", "") or ""
        outcome = getattr(trace, "outcome", None)
        started_at = getattr(trace, "started_at", None)
        latency = getattr(trace, "total_latency_seconds", None)
        tokens = getattr(trace, "total_tokens", None)

    step_parts = [f"Agent: {agent}"]
    if model:
        step_parts.append(f"Model: {model}")
    if tokens:
        step_parts.append(f"Tokens: {tokens}")

    return {
        "id": f"oj-trace-{trace_id}",
        "task": _truncate(f"Chat / Agent: {query}", 100),
        "outcome": _normalize_outcome(outcome, has_result=bool(result)),
        "when": _iso_from_timestamp(started_at),
        "seconds": _format_seconds(latency),
        "inputs": _truncate(query, 350),
        "steps": " · ".join(step_parts),
        "notes": _truncate(result, 450),
    }


def _task_to_run(task: Dict[str, Any], agent_names: Dict[str, str]) -> Dict[str, Any]:
    task_id = task.get("id") or uuid.uuid4().hex[:8]
    agent_id = task.get("agent_id", "")
    agent_label = agent_names.get(agent_id, agent_id or "Managed Agent")
    desc = task.get("description") or "Managed agent task"
    status = str(task.get("status") or "pending").lower()
    outcome = (
        "Failed"
        if status in ("failed", "error")
        else "Cancelled"
        if status in ("cancelled", "canceled")
        else "Successful"
    )
    return {
        "id": f"oj-task-{task_id}",
        "task": _truncate(f"{agent_label}: {desc}", 100),
        "outcome": outcome,
        "when": _iso_from_timestamp(task.get("created_at")),
        "seconds": "",
        "inputs": _truncate(desc, 350),
        "steps": f"Managed agent: {agent_label} (status: {status})",
        "notes": "",
    }


def _dedupe_runs(runs: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    by_id: Dict[str, Dict[str, Any]] = {}
    for run in runs:
        rid = str(run.get("id") or "")
        if not rid:
            continue
        by_id[rid] = {
            "id": rid,
            "task": _truncate(run.get("task") or "Run", 100),
            "outcome": _normalize_outcome(run.get("outcome")),
            "when": _iso_from_timestamp(run.get("when")),
            "seconds": _format_seconds(run.get("seconds")),
            "inputs": str(run.get("inputs") or ""),
            "steps": str(run.get("steps") or ""),
            "notes": str(run.get("notes") or ""),
        }
    ordered = sorted(
        by_id.values(),
        key=lambda item: (item["when"], item["id"]),
        reverse=True,
    )
    return ordered[:_MAX_RUNS_PER_PROJECT]


def build_workbench_feed(
    *,
    app_state: Any = None,
    igris_home: Optional[Path] = None,
    session_log_path: Optional[Path] = None,
    repo_dir: Optional[Path] = None,
    artemis_dir: Optional[Path] = None,
    check_adb: Optional[bool] = None,
    source: str = "sync",
) -> Dict[str, Any]:
    "Build the Automation Workbench sync payload from Igris + session + device state."
    home = igris_home or _resolve_igris_home()
    run_adb = (
        ("PYTEST_CURRENT_TEST" not in os.environ) if check_adb is None else check_adb
    )

    # 1. Traces
    traces: List[Any] = []
    trace_store = (
        getattr(app_state, "trace_store", None) if app_state is not None else None
    )
    if trace_store is not None:
        try:
            traces = list(trace_store.list_traces(limit=20))
        except Exception:
            traces = []
    if not traces:
        traces = _read_sqlite_traces(home / "traces.db", limit=20)

    # 2. Managed agents & tasks
    agents: List[Dict[str, Any]] = []
    tasks: List[Dict[str, Any]] = []
    agent_mgr = (
        getattr(app_state, "agent_manager", None) if app_state is not None else None
    )
    if agent_mgr is not None:
        try:
            agents = list(agent_mgr.list_agents())
            for ag in agents:
                ag_id = ag.get("id") or ag.get("agent_id") or ""
                if ag_id:
                    tasks.extend(agent_mgr.list_tasks(ag_id))
        except Exception:
            agents, tasks = [], []
    if not agents:
        agents, tasks = _read_sqlite_agents(home / "agents.db")

    agent_names = {
        (ag.get("id") or ag.get("agent_id") or ""): (
            ag.get("name") or ag.get("agent_type") or "Agent"
        )
        for ag in agents
    }

    # 3. Pending approvals
    approvals = _read_pending_approvals(home / "approvals.db")

    # 4. Coding-session runs
    session_runs = load_session_runs(session_log_path)
    oj_session_runs = [
        r for r in session_runs if r.get("project_id", "igris") == "igris"
    ]
    py_session_runs = [r for r in session_runs if r.get("project_id") == "python"]
    artemis_session_runs = [r for r in session_runs if r.get("project_id") == "artemis"]
    adb_session_runs = [r for r in session_runs if r.get("project_id") == "adb"]

    # 5. Repo state
    resolved_repo = repo_dir if repo_dir is not None else _find_repo_dir()
    repo_info = _git_repo_summary(resolved_repo)

    # 6. ADB & Artemis state
    adb_available, adb_devices = discover_adb_devices(check_adb=run_adb)
    artemis_info = discover_artemis_state(artemis_dir=artemis_dir)

    trace_runs = [_trace_to_run(t) for t in traces]
    task_runs = [_task_to_run(t, agent_names) for t in tasks]
    merged_oj_runs = _dedupe_runs([*oj_session_runs, *trace_runs, *task_runs])

    agent_summary = ", ".join(
        (
            f"{ag.get('name', ag.get('id', 'Agent'))}"
            " ("
            f"{ag.get('status', 'idle')}"
            ", "
            f"{ag.get('total_runs', 0)}"
            " runs)"
        )
        for ag in agents
    )
    changed_files = repo_info["changed"]
    recent_commits = repo_info["recent_commits"]

    inputs_lines = []
    if resolved_repo is not None:
        branch = repo_info["branch"] or "main"
        inputs_lines.append(f"Workspace: {resolved_repo} (branch: {branch})")
    if agent_summary:
        inputs_lines.append(f"Agents: {agent_summary}")
    if changed_files:
        preview = ", ".join(changed_files[:10])
        extra = f" (+{len(changed_files) - 10} more)" if len(changed_files) > 10 else ""
        inputs_lines.append(f"Working changes ({len(changed_files)}): {preview}{extra}")

    oj_status = "Active"
    if any(str(ag.get("status", "")).lower() in ("error", "blocked") for ag in agents):
        oj_status = "Blocked"

    benchmarks_parts = [
        f"Traces recorded: {len(traces)}",
        f"Managed agents: {len(agents)}",
        f"Pending approvals: {len(approvals)}",
        f"Session updates: {len(oj_session_runs)}",
    ]
    if recent_commits:
        benchmarks_parts.append(f"Latest commit: {recent_commits[0]}")

    next_text = (
        f"{len(approvals)} approval(s) waiting for review."
        if approvals
        else (
            f"Review/commit {len(changed_files)} modified workspace file(s)."
            if changed_files
            else "Ready for next Igris agent run or workspace task."
        )
    )

    projects: List[Dict[str, Any]] = [
        {
            "id": "igris",
            "icon": "OJ",
            "name": "Igris",
            "status": oj_status,
            "description": (
                "Live Igris app, agent runs, approvals, and coding-session activity."
            ),
            "inputs": "\n".join(inputs_lines)
            or "Igris API (http://127.0.0.1:8000) & Frontend (http://localhost:5173).",
            "steps": (
                "Frontend: npm run build && npm test\nBackend: "
                ".venv\\Scripts\\python.exe -m pytest\nSync: "
                ".venv\\Scripts\\python.exe scripts/sync_workbench.py"
            ),
            "benchmarks": " · ".join(benchmarks_parts),
            "next": next_text,
            "runs": merged_oj_runs,
        }
    ]

    # Python tests project
    if py_session_runs:
        latest_py = sorted(
            py_session_runs, key=lambda r: r.get("when", ""), reverse=True
        )[0]
        projects.append(
            {
                "id": "python",
                "icon": "PY",
                "name": "Python tests",
                "status": "Blocked"
                if latest_py.get("outcome") == "Failed"
                else "Active",
                "description": "Test commands, results, and timing.",
                "benchmarks": latest_py.get("notes") or latest_py.get("task") or "",
                "next": "Run pytest or backend verification after server changes.",
                "runs": _dedupe_runs(py_session_runs),
            }
        )

    # ADB project (sync when adb ran or session ADB runs exist)
    if adb_available or adb_session_runs:
        has_bad_adb = any(
            d["state"] in ("unauthorized", "offline") for d in adb_devices
        )
        ready_adb = [d for d in adb_devices if d["state"] == "device"]
        if adb_devices:
            dev_desc = ", ".join(
                (
                    f"{d['model'] or d['serial']}"
                    " ["
                    f"{d['state']}"
                    f"{', wireless' if d['wireless'] else ''}"
                    "]"
                )
                for d in adb_devices
            )
            wireless_text = f"Detected ({len(adb_devices)}): {dev_desc}"
        elif adb_available:
            wireless_text = (
                "No ADB devices currently attached (checked via adb devices -l)."
            )
        else:
            wireless_text = "ADB status synced from session runs."
        projects.append(
            {
                "id": "adb",
                "icon": "AD",
                "name": "scrcpy / ADB wireless",
                "status": "Blocked" if has_bad_adb else "Active",
                "description": "Wireless connection and device control tools.",
                "wireless": wireless_text,
                "next": (
                    "Authorize or reconnect offline ADB device."
                    if has_bad_adb
                    else (
                        f"Ready on {len(ready_adb)} device(s)."
                        if ready_adb
                        else "Connect device over USB or pair wireless ADB."
                    )
                ),
                "runs": _dedupe_runs(adb_session_runs),
            }
        )

    # Artemis project
    if artemis_info["exists"] or artemis_session_runs:
        projects.append(
            {
                "id": "artemis",
                "icon": "AR",
                "name": "Artemis",
                "status": "Active",
                "description": "Task memory, trace recordings, and repeat runs.",
                "inputs": artemis_info["summary"]
                or "Task prompt, model settings, and trace folder.",
                "runs": _dedupe_runs([*artemis_session_runs, *artemis_info["runs"]]),
            }
        )

    serialized_agents = [
        {
            "id": ag.get("id") or ag.get("agent_id") or "",
            "name": ag.get("name") or ag.get("agent_type") or "Agent",
            "agent_type": ag.get("agent_type") or "",
            "status": ag.get("status") or "idle",
            "total_runs": int(ag.get("total_runs") or 0),
        }
        for ag in agents
    ]
    serialized_approvals = [
        {
            "id": ap.get("id") or "",
            "action_type": ap.get("action_type") or "",
            "description": ap.get("description") or "",
            "tier": ap.get("tier") or "medium",
            "created_at": ap.get("created_at") or "",
        }
        for ap in approvals
    ]

    return {
        "version": 1,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "source": source,
        "projects": projects,
        "igris": {
            "agents": serialized_agents,
            "approvals": serialized_approvals,
            "adbDevices": adb_devices,
            "changedFiles": changed_files[:20],
            "recentCommits": recent_commits,
            "traceCount": len(traces),
        },
    }


def render_feed_js(
    feed: Dict[str, Any],
    *,
    global_name: str = "__WORKBENCH_FEED__",
    callback: str = "__applyWorkbenchFeed",
    action_token: str = "",
) -> str:
    "Serialize *feed* into a browser-safe script that works on ``file://`` and HTTP."
    payload = json.dumps(feed, ensure_ascii=False)
    token_line = (
        f"window.__WORKBENCH_ACTION_TOKEN__ = {json.dumps(action_token)};\n"
        if action_token
        else ""
    )
    return (
        f"{token_line}"
        f"window.{global_name} = {payload};\n"
        f"if (typeof window.{callback} === 'function') {{\n"
        f"  window.{callback}(window.{global_name});\n"
        f"}}\n"
    )


def notify_workbench_subscribers(feed: Dict[str, Any]) -> None:
    """Push *feed* immediately to all active SSE ``/v1/workbench/stream`` clients."""
    payload = json.dumps(feed, ensure_ascii=False)
    with _STREAM_LOCK:
        subscribers = list(_STREAM_SUBSCRIBERS)
    for loop, queue in subscribers:
        try:
            loop.call_soon_threadsafe(_enqueue_latest, queue, payload)
        except RuntimeError:
            pass


def _enqueue_latest(queue: asyncio.Queue[str], payload: str) -> None:
    if queue.full():
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            pass
    try:
        queue.put_nowait(payload)
    except asyncio.QueueFull:
        pass


def write_workbench_feed_js(
    *,
    app_state: Any = None,
    feed_path: Optional[Path] = None,
    igris_home: Optional[Path] = None,
    session_log_path: Optional[Path] = None,
    repo_dir: Optional[Path] = None,
    artemis_dir: Optional[Path] = None,
    check_adb: Optional[bool] = None,
    source: str = "sync",
    push_stream: bool = True,
) -> Path:
    """Build the current Workbench feed and write it atomically to disk."""
    home = igris_home or _resolve_igris_home()
    target = feed_path or default_feed_js_path()
    feed = build_workbench_feed(
        app_state=app_state,
        igris_home=home,
        session_log_path=session_log_path,
        repo_dir=repo_dir,
        artemis_dir=artemis_dir,
        check_adb=check_adb,
        source=source,
    )
    token = get_or_create_workbench_token(home)
    _atomic_write_text(target, render_feed_js(feed, action_token=token))
    if push_stream:
        notify_workbench_subscribers(feed)
    return target


def attach_workbench_bus_sync(app: Any) -> None:
    """Subscribe to Igris EventBus completions to keep the Workbench feed & SSE live.

    Skipped automatically during pytest runs and whenever ``Automation-Workbench.html``
    is not present on disk.
    """
    if "PYTEST_CURRENT_TEST" in os.environ:
        return
    html_path = default_workbench_html_path()
    if not html_path.exists():
        return

    app_state = getattr(app, "state", None)
    feed_path = default_feed_js_path()

    def _sync_now(trigger: str) -> None:
        global _LAST_SYNC_TS
        now = time.monotonic()
        with _SYNC_LOCK:
            if (
                now - _LAST_SYNC_TS < _MIN_EVENT_SYNC_INTERVAL_S
                and trigger != "startup"
            ):
                return
            _LAST_SYNC_TS = now
            try:
                write_workbench_feed_js(
                    app_state=app_state,
                    feed_path=feed_path,
                    source=f"igris:{trigger}",
                    push_stream=True,
                )
            except Exception as exc:
                logger.debug("Workbench feed sync skipped: %s", exc)

    threading.Thread(
        target=_sync_now,
        args=("startup",),
        daemon=True,
        name="workbench-sync-startup",
    ).start()

    bus = getattr(app_state, "bus", None)
    if bus is None:
        return

    try:
        from igris.core.events import EventType

        watched = (
            EventType.TRACE_COMPLETE,
            EventType.CHAT_EXCHANGE_COMPLETED,
            EventType.AGENT_TICK_START,
            EventType.AGENT_TICK_END,
            EventType.AGENT_TICK_ERROR,
            EventType.SCHEDULER_TASK_END,
        )
        for ev_type in watched:
            bus.subscribe(
                ev_type,
                lambda _ev, name=ev_type.value: threading.Thread(
                    target=_sync_now,
                    args=(name,),
                    daemon=True,
                    name="workbench-sync-event",
                ).start(),
            )
    except Exception as exc:
        logger.debug("Workbench bus subscription skipped: %s", exc)


@workbench_router.get("/feed")
async def get_workbench_feed(request: Request):
    """Return the current Automation Workbench sync payload as JSON."""
    feed = build_workbench_feed(app_state=request.app.state, source="igris-live")
    return JSONResponse(
        content=feed,
        headers={**_NO_CACHE_HEADERS, **_workbench_cors_headers(request)},
    )


@workbench_router.get("/feed.js")
async def get_workbench_feed_js(request: Request):
    """Return the current Automation Workbench sync payload as executable JS."""
    feed = build_workbench_feed(app_state=request.app.state, source="igris-live")
    script = render_feed_js(
        feed,
        global_name="__IGRIS_LIVE_FEED__",
        callback="__applyWorkbenchFeed",
    )
    return Response(
        content=script,
        media_type="application/javascript",
        headers={**_NO_CACHE_HEADERS, **_workbench_cors_headers(request)},
    )


@workbench_router.get("/stream")
async def get_workbench_stream(request: Request, once: bool = False):
    """Stream real-time Workbench feed updates via Server-Sent Events (SSE)."""
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[str] = asyncio.Queue(maxsize=8)
    sub = (loop, queue)
    with _STREAM_LOCK:
        _STREAM_SUBSCRIBERS.add(sub)

    async def _event_gen():
        try:
            initial = build_workbench_feed(
                app_state=request.app.state,
                source="igris-live",
            )
            yield f"event: feed\ndata: {json.dumps(initial, ensure_ascii=False)}\n\n"
            if once:
                return
            while True:
                if await request.is_disconnected():
                    break
                try:
                    payload = await asyncio.wait_for(queue.get(), timeout=20.0)
                    yield f"event: feed\ndata: {payload}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            with _STREAM_LOCK:
                _STREAM_SUBSCRIBERS.discard(sub)

    return StreamingResponse(
        _event_gen(),
        media_type="text/event-stream",
        headers={
            **_NO_CACHE_HEADERS,
            "X-Accel-Buffering": "no",
            **_workbench_cors_headers(request),
        },
    )


@workbench_router.post("/sync")
async def post_workbench_sync(request: Request):
    """Trigger an immediate Workbench sync (including ADB/Artemis/Igris)."""
    body = await _parse_action_body(request)
    _require_workbench_auth(request, body)

    feed = build_workbench_feed(app_state=request.app.state, source="igris-live")
    if (
        "PYTEST_CURRENT_TEST" not in os.environ
        and default_workbench_html_path().exists()
    ):
        token = get_or_create_workbench_token()
        _atomic_write_text(
            default_feed_js_path(),
            render_feed_js(feed, action_token=token),
        )
    notify_workbench_subscribers(feed)
    return JSONResponse(
        content={"ok": True, "feed": feed},
        headers={**_NO_CACHE_HEADERS, **_workbench_cors_headers(request)},
    )


@workbench_router.post("/agents/{agent_id}/run")
async def post_workbench_run_agent(agent_id: str, request: Request):
    """Trigger a managed agent run (optionally creating a task) from Automation
    Workbench.
    """
    body = await _parse_action_body(request)
    _require_workbench_auth(request, body)

    app_state = request.app.state
    manager = getattr(app_state, "agent_manager", None)
    if manager is None:
        from igris.agents.manager import AgentManager

        manager = AgentManager(db_path=str(_resolve_igris_home() / "agents.db"))

    agent = manager.get_agent(agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")
    if agent.get("status") == "archived":
        raise HTTPException(status_code=400, detail="Agent is archived")

    description = str(body.get("description") or "").strip()
    created_task = None
    if description:
        created_task = manager.create_task(agent_id, description=description)

    if agent.get("status") in ("error", "needs_attention"):
        manager.update_agent(agent_id, status="idle")

    try:
        manager.start_tick(agent_id)
    except ValueError:
        raise HTTPException(status_code=409, detail="Agent is already running")

    def _run_tick() -> None:
        try:
            from igris.agents.executor import AgentExecutor
            from igris.server.agent_manager_routes import (
                _get_runtime_event_bus,
                _make_lightweight_system,
            )

            executor = AgentExecutor(
                manager=manager,
                event_bus=_get_runtime_event_bus(app_state),
                trace_store=getattr(app_state, "trace_store", None),
            )
            system = _make_lightweight_system(
                getattr(app_state, "engine", None),
                getattr(app_state, "model", ""),
                getattr(app_state, "config", None),
                app_state,
            )
            executor.set_system(system)
            executor.execute_tick(agent_id, lock_already_held=True)
        except Exception as exc:
            logger.error("Workbench agent run failed for %s: %s", agent_id, exc)
            try:
                manager.end_tick(agent_id)
            except Exception:
                pass
            manager.update_agent(agent_id, status="error")
            manager.update_summary_memory(agent_id, f"ERROR: {exc}")
        finally:
            feed_after = build_workbench_feed(app_state=app_state, source="igris-live")
            notify_workbench_subscribers(feed_after)

    from igris.server.agent_manager_routes import _start_managed_worker

    _start_managed_worker(
        app_state,
        _run_tick,
        name=f"workbench-agent-run-{agent_id}",
    )

    feed_now = build_workbench_feed(app_state=app_state, source="igris-live")
    notify_workbench_subscribers(feed_now)
    return JSONResponse(
        content={
            "ok": True,
            "status": "running",
            "agent_id": agent_id,
            "task": created_task,
        },
        headers={**_NO_CACHE_HEADERS, **_workbench_cors_headers(request)},
    )


@workbench_router.post("/approvals/{action_id}/{decision}")
async def post_workbench_approval(action_id: str, decision: str, request: Request):
    """Approve or deny a pending Igris action from Automation Workbench."""
    body = await _parse_action_body(request)
    _require_workbench_auth(request, body)

    if decision not in ("approve", "deny"):
        raise HTTPException(status_code=400, detail="Decision must be approve or deny")

    from igris.tools.approval_store import (
        STATUS_APPROVED,
        STATUS_DENIED,
        ApprovalStore,
    )

    home = _resolve_igris_home()
    store = ApprovalStore(db_path=str(home / "approvals.db"))
    try:
        action = store.get_action(action_id)
        if action is None:
            raise HTTPException(status_code=404, detail="Approval action not found")
        next_status = STATUS_APPROVED if decision == "approve" else STATUS_DENIED
        store.update_status(action_id, next_status)
    finally:
        store.close()

    feed = build_workbench_feed(app_state=request.app.state, source="igris-live")
    if (
        "PYTEST_CURRENT_TEST" not in os.environ
        and default_workbench_html_path().exists()
    ):
        token = get_or_create_workbench_token(home)
        _atomic_write_text(
            default_feed_js_path(),
            render_feed_js(feed, action_token=token),
        )
    notify_workbench_subscribers(feed)
    return JSONResponse(
        content={"ok": True, "id": action_id, "status": next_status, "feed": feed},
        headers={**_NO_CACHE_HEADERS, **_workbench_cors_headers(request)},
    )
