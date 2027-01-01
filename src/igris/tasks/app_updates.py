"""Bounded, noninteractive one-shot dispatch for Multifunction.bat option 2.

Safety guarantees:
- Executes only the fixed allowlisted ``Multifunction.bat`` path with the fixed
  ``--igris-winget-update`` argument. Never runs arbitrary scripts named in chat,
  never injects menu keystrokes, and never silently elevates via UAC.
- Fails closed if the batch file is missing, symlinked, or lacks the
  noninteractive ``--igris-winget-update`` guard.
- Uses hidden execution (``CREATE_NO_WINDOW``), ``stdin=DEVNULL``, bounded
  timeout with child-tree cleanup, and both in-process and OS file locks so
  simultaneous runs are prevented.
- Publishes completion, no-updates, failure, missing-WinGet, or timeout status
  through ``PersonalService`` / ``TaskStore`` (persistent feed + quiet-hours-aware
  alert path).
"""

from __future__ import annotations

import hashlib
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from igris.core.paths import get_config_dir
from igris.tools.approval_store import TIER_HIGH, ApprovalStore

DEFAULT_BATCH_PATH = (
    Path.home() / "Documents" / "Attachments" / "Scripts" / "Multifunction.bat"
)
ONESHOT_FLAG = "--igris-winget-update"
DEFAULT_TIMEOUT_SECONDS = 1800
LOCK_FILE_NAME = "app_updates.lock"

# Official WinGet HRESULT exit codes (unsigned & signed 32-bit representations).
_WINGET_NO_UPDATE_CODES = frozenset({0x8A15002B, -1978335189, 0x8A150014, -1978335212})
_WINGET_PARTIAL_FAILURE_CODES = frozenset({0x8A15002C, -1978335188})
_WINGET_CANCELLED_CODES = frozenset({1223, 5, 0x8A150036, -1978335178})
_REBOOT_REQUIRED_CODES = frozenset({3010, 1641})
_WINGET_EXIT_RE = re.compile(r"(?m)^IGRIS_WINGET_EXIT=(-?\d+)\s*$")

APP_UPDATE_SCOPE_SUMMARY = (
    "Scope: WinGet-managed packages (including Microsoft Store packages indexed by "
    "WinGet's "
    "msstore source) via Multifunction.bat option 2. Non-WinGet Microsoft Store apps, "
    "drivers, "
    "and Windows Updates are outside WinGet."
)
_PLAIN_UPDATE_RE = re.compile(
    r"^(?:(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*)?"
    r"(?:please\s+|kindly\s+|(?:can|could|would)\s+you\s+)?"
    r"(?:(?:update|upgrade)\s+(?:(?:all\s+(?:of\s+)?)?(?:my\s+)?(?:installed\s+|windows\s+|pc\s+|laptop\s+)?)?"
    r"(?:apps?|applications?|software|programs?|packages?)"
    r"|(?:update|upgrade)\s+everything\s+on\s+my\s+(?:laptop|pc|computer)"
    r"|run\s+(?:app\s+updates?|multifunction(?:\.bat)?\s+option\s*2)"
    r"|use\s+multifunction(?:\.bat)?\s+to\s+(?:update|upgrade)(?:\s+all)?(?:\s+apps?)?)"
    r"[.!]*$",
    re.IGNORECASE,
)
_POLITE_QUESTION_UPDATE_RE = re.compile(
    r"^(?:(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*)?"
    r"(?:can|could|would)\s+you\s+(?:please\s+)?"
    r"(?:(?:update|upgrade)\s+(?:(?:all\s+(?:of\s+)?)?(?:my\s+)?(?:installed\s+|windows\s+|pc\s+|laptop\s+)?)?"
    r"(?:apps?|applications?|software|programs?|packages?)"
    r"|(?:update|upgrade)\s+everything\s+on\s+my\s+(?:laptop|pc|computer)"
    r"|run\s+(?:app\s+updates?|multifunction(?:\.bat)?\s+option\s*2))\?$",
    re.IGNORECASE,
)
_CHECK_UPDATES_RE = re.compile(
    r"^(?:(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*)?"
    r"(?:please\s+|kindly\s+|(?:can|could|would)\s+you\s+)?"
    r"(?:check(?:\s+for)?|list|show)\s+(?:available\s+)?(?:app|application|software|program|winget)\s+updates?"
    r"[?.!]*$",
    re.IGNORECASE,
)
_MSSTORE_UPDATE_RE = re.compile(
    r"^(?:(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*)?"
    r"(?:please\s+|kindly\s+|(?:can|could|would)\s+you\s+)?"
    r"(?:update|upgrade)\s+(?:(?:all\s+(?:of\s+)?)?(?:my\s+)?)?(?:microsoft\s+store|ms\s*store|windows\s+store)\s+apps?"
    r"[.!]*$",
    re.IGNORECASE,
)
_WINGET_DIRECT_UPDATE_RE = re.compile(
    r"^(?:(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*)?"
    r"(?:please\s+|kindly\s+|(?:can|could|would)\s+you\s+)?"
    r"(?:(?:update|upgrade)\s+(?:(?:all\s+(?:of\s+)?)?(?:my\s+)?)?winget\s+(?:apps?|applications?|software|programs?|packages?)"
    r"|run\s+winget\s+(?:updates?|upgrade)(?:\s+--?all)?)"
    r"[.!]*$",
    re.IGNORECASE,
)
_LINUX_CHECK_RE = re.compile(
    r"^(?:(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*)?"
    r"(?:please\s+|kindly\s+|(?:can|could|would)\s+you\s+)?"
    r"(?:check(?:\s+for)?|list|show)\s+(?:available\s+)?linux\s+(?:package|app|system)?\s*updates?"
    r"[?.!]*$",
    re.IGNORECASE,
)
_LINUX_DRY_RUN_RE = re.compile(
    r"^(?:(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*)?"
    r"(?:please\s+)?"
    "(?:dry[- "
    "]?run|simulate|preview|test)\\s+(?:(?:the|my)\\s+)?linux\\s+(?:package|app)"
    "\\s+updates?"
    r"[.!]*$",
    re.IGNORECASE,
)
_LINUX_UPDATE_RE = re.compile(
    r"^(?:(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*)?"
    r"(?:please\s+|kindly\s+|(?:can|could|would)\s+you\s+)?"
    r"(?:update|upgrade)\s+(?:(?:all\s+(?:of\s+)?)?(?:my\s+)?)?linux\s+(?:packages?|apps?|applications?|software)"
    r"[.!]*$",
    re.IGNORECASE,
)
_NEGATED_OR_HOWTO_RE = re.compile(
    r"\b(?:don['’]?t|do\s+not|never|not\s+to|without|what\s+if|suppose|hypothetically|how\s+(?:do|can|to)|explain|he\s+said|she\s+said|they\s+said)\b",
    re.IGNORECASE,
)
_BATCH_PATH_RE = re.compile(
    r"^(?:(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*)?"
    r"(?:please\s+|kindly\s+|(?:can|could|would)\s+you\s+)?"
    r"(?:go\s*to|run|open|execute)\s+['\"]?"
    + re.escape(str(DEFAULT_BATCH_PATH))
    + r"['\"]?(?:\s+(?:and\s+)?(?:run\s+)?"
    r"(?:option\s*2|update(?:\s+all)?(?:\s+apps)?))?"
    r"[.!]*$",
    re.IGNORECASE,
)

# Short state lock (microseconds) is separated from execution lock so status
# polls never block while WinGet is running.
_STATE_LOCK = threading.Lock()
_EXEC_LOCK = threading.Lock()
_LAST_RESULT: Dict[str, Any] = {"status": "idle"}


def parse_app_update_intent(text: str) -> Optional[str]:
    """Classify app-update intent into a deterministic scope or ``None``."""
    cleaned = " ".join((text or "").strip().split())
    if not cleaned or _NEGATED_OR_HOWTO_RE.search(cleaned):
        return None
    if _LINUX_CHECK_RE.fullmatch(cleaned):
        return "linux_check"
    if _LINUX_DRY_RUN_RE.fullmatch(cleaned):
        return "linux_dry_run"
    if _LINUX_UPDATE_RE.fullmatch(cleaned):
        return "linux_update"
    if _CHECK_UPDATES_RE.fullmatch(cleaned):
        return "check"
    if _MSSTORE_UPDATE_RE.fullmatch(cleaned):
        return "msstore"
    winget_text = cleaned
    if cleaned.endswith("?") and re.search(
        r"\b(?:can|could|would)\s+you\s+", cleaned, re.I
    ):
        winget_text = cleaned[:-1]
    if _WINGET_DIRECT_UPDATE_RE.fullmatch(winget_text):
        return "winget"
    if (
        _PLAIN_UPDATE_RE.fullmatch(cleaned)
        or _POLITE_QUESTION_UPDATE_RE.fullmatch(cleaned)
        or _BATCH_PATH_RE.fullmatch(cleaned)
    ):
        return "all"
    return None


def is_app_update_request(text: str) -> bool:
    """Return True for full app-update requests or the exact Multifunction.bat path."""
    return parse_app_update_intent(text) == "all"


def _resolve_winget_exe() -> Optional[str]:
    import shutil

    found = shutil.which("winget")
    if found:
        return found
    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        candidate = Path(local_app) / "Microsoft" / "WindowsApps" / "winget.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def check_app_updates(
    *,
    timeout_seconds: float = 120.0,
    exec_fn: Optional[Callable[[list[str], float], Tuple[int, str, str, bool]]] = None,
) -> Dict[str, Any]:
    """Perform a read-only update check without modifying installed apps."""
    if exec_fn is None and sys.platform.startswith("linux"):
        from igris.tasks.linux_package_updates import check_linux_package_updates

        return check_linux_package_updates(timeout_seconds=timeout_seconds)
    winget = _resolve_winget_exe() if exec_fn is None else "winget"
    if not winget:
        return {
            "ok": False,
            "status": "winget_missing",
            "scope": "winget_check_only",
            "message": (
                "WinGet was not found on this system. Install or update Microsoft App "
                "Installer to check app updates."
            ),
        }
    cmd = [winget, "upgrade", "--accept-source-agreements", "--disable-interactivity"]
    if exec_fn is not None:
        rc, stdout, stderr, timed_out = exec_fn(cmd, timeout_seconds)
    else:
        rc, stdout, stderr, timed_out = _execute_bounded(
            cmd, timeout_seconds=timeout_seconds
        )
    if timed_out:
        return {
            "ok": False,
            "status": "timed_out",
            "scope": "winget_check_only",
            "message": (
                "Read-only WinGet update check timed out after "
                f"{int(timeout_seconds)}"
                "s. No apps were modified."
            ),
        }
    status, title, body, effective_rc = classify_winget_result(rc, stdout, stderr)
    if status == "completed":
        listing = _truncate_summary(stdout, limit=500)
        message = (
            "Read-only WinGet update check finished (no apps were modified). "
            f"{listing or body}\n"
            f"{APP_UPDATE_SCOPE_SUMMARY}"
        )
        return {
            "ok": True,
            "status": "completed",
            "exit_code": effective_rc,
            "scope": "winget_check_only",
            "message": message,
        }
    return {
        "ok": status == "no_updates",
        "status": status,
        "exit_code": effective_rc,
        "scope": "winget_check_only",
        "message": f"{body} (No apps were modified.)\n{APP_UPDATE_SCOPE_SUMMARY}",
    }


def _winget_approval_key(scope: str, cmd: list[str]) -> str:
    digest = hashlib.sha256(f"{scope}|{'|'.join(cmd)}".encode("utf-8")).hexdigest()[:16]
    return f"winget_update:{scope}:{digest}"


def _claim_winget_approval(
    *,
    approval_store: ApprovalStore,
    approval_id: str,
    scope: str,
    cmd: list[str],
    description: str,
) -> Optional[Dict[str, Any]]:
    """Enforce single-use TIER_HIGH approval bound to scope and exact argv."""
    perm_key = _winget_approval_key(scope, cmd)
    if not approval_id:
        pending = approval_store.queue_action(
            action_type="winget_update",
            description=description,
            payload={"scope": scope, "argv": cmd},
            permission_key=perm_key,
            tier=TIER_HIGH,
            ttl_hours=1,
        )
        return {
            "ok": False,
            "status": "confirmation_required",
            "started": False,
            "approval_id": pending.id,
            "scope": scope,
            "command_preview": cmd,
            "message": (
                "Approval required ("
                f"{pending.id}"
                ") before running WinGet upgrade ("
                f"{scope}"
                ")."
            ),
        }
    claimed = approval_store.claim_approved_action(
        approval_id,
        action_type="winget_update",
        permission_key=perm_key,
    )
    if claimed is None:
        return {
            "ok": False,
            "status": "approval_denied",
            "started": False,
            "scope": scope,
            "message": (
                "Approval ID is missing, unapproved, expired, already used, or does "
                "not match this WinGet request."
            ),
        }
    return None


def run_winget_app_updates(
    *,
    source: Optional[str] = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    lock_path: Optional[Path] = None,
    approval_store: Optional[ApprovalStore] = None,
    approval_id: str = "",
    exec_fn: Optional[Callable[[list[str], float], Tuple[int, str, str, bool]]] = None,
    publish_fn: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Run direct WinGet upgrade (all or ``msstore``) with locking, approval, andhonest
    receipts.
    """
    if source is not None and source != "msstore":
        return {
            "ok": False,
            "status": "unsupported_source",
            "started": False,
            "scope": "winget_invalid",
            "message": f"Unsupported WinGet source filter: {source!r}.",
        }
    scope = "winget_msstore" if source == "msstore" else "winget_all"
    winget = _resolve_winget_exe() if exec_fn is None else "winget"
    if not winget:
        res = {
            "ok": False,
            "status": "winget_missing",
            "started": False,
            "scope": scope,
            "message": (
                (
                    "WinGet was not found on this system, so packages could not be "
                    "updated automatically. "
                )
                + (
                    "Open Microsoft Store → Library → Get updates."
                    if scope == "winget_msstore"
                    else "Install or update Microsoft App Installer first."
                )
            ),
        }
        _set_last_result(res)
        return res

    cmd = [winget, "upgrade", "--all"]
    if source == "msstore":
        cmd.extend(["--source", "msstore"])
    cmd.extend(
        [
            "--accept-package-agreements",
            "--accept-source-agreements",
            "--disable-interactivity",
            "--silent",
        ]
    )

    if approval_store is not None:
        gate = _claim_winget_approval(
            approval_store=approval_store,
            approval_id=approval_id,
            scope=scope,
            cmd=cmd,
            description=(
                (
                    "Approve WinGet Microsoft Store update (`winget upgrade --all "
                    "--source msstore --silent`)"
                )
                if scope == "winget_msstore"
                else "Approve WinGet update-all (`winget upgrade --all --silent`)"
            ),
        )
        if gate is not None:
            return gate

    if not _EXEC_LOCK.acquire(blocking=False):
        return {
            "ok": False,
            "status": "already_running",
            "started": False,
            "scope": scope,
            "message": "An app update job is already running.",
        }
    lock_handle = None
    try:
        resolved_lock = (
            Path(lock_path) if lock_path else (get_config_dir() / LOCK_FILE_NAME)
        )
        lock_handle = _acquire_file_lock(resolved_lock)
        if lock_handle is None:
            return {
                "ok": False,
                "status": "already_running",
                "started": False,
                "scope": scope,
                "message": "An app update job is already running in another process.",
            }

        _set_last_result({"status": "running", "started": True, "scope": scope})
        start = time.monotonic()
        if exec_fn is not None:
            rc, stdout, stderr, timed_out = exec_fn(cmd, timeout_seconds)
        else:
            rc, stdout, stderr, timed_out = _execute_bounded(
                cmd, timeout_seconds=timeout_seconds
            )
        duration = round(time.monotonic() - start, 2)
        scope_note = (
            "Scope: WinGet `msstore` source only. Non-WinGet Microsoft Store apps must "
            "be updated in "
            "Microsoft Store → Library → Get updates."
            if scope == "winget_msstore"
            else (
                "Scope: WinGet-managed apps, including supported Microsoft Store "
                "entries. Windows Update and drivers are separate."
            )
        )
        if timed_out:
            status = "timed_out"
            title = (
                "Microsoft Store updates timed out"
                if scope == "winget_msstore"
                else "App updates timed out"
            )
            effective_rc = 124
            body = (
                "WinGet update exceeded "
                f"{int(timeout_seconds)}"
                "s and was stopped. "
                f"{scope_note}"
            )
        else:
            status, title, body, effective_rc = classify_winget_result(
                rc, stdout, stderr
            )
            body = f"{body} {scope_note}"
        if publish_fn is not None:
            publish_fn(
                title=title,
                body=body,
                status=status,
                speak_text=title,
                metadata={
                    "scope": scope,
                    "exit_code": effective_rc,
                    "duration_seconds": duration,
                },
            )
        result = {
            "ok": status in {"completed", "no_updates"},
            "status": status,
            "started": True,
            "exit_code": effective_rc,
            "scope": scope,
            "duration_seconds": duration,
            "title": title,
            "message": body,
        }
        _set_last_result(result)
        return result
    finally:
        _release_file_lock(lock_handle)
        _EXEC_LOCK.release()


def run_msstore_app_updates(
    *,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    lock_path: Optional[Path] = None,
    approval_store: Optional[ApprovalStore] = None,
    approval_id: str = "",
    exec_fn: Optional[Callable[[list[str], float], Tuple[int, str, str, bool]]] = None,
    publish_fn: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Update only WinGet's ``msstore`` source with the same lock as full updates."""
    return run_winget_app_updates(
        source="msstore",
        timeout_seconds=timeout_seconds,
        lock_path=lock_path,
        approval_store=approval_store,
        approval_id=approval_id,
        exec_fn=exec_fn,
        publish_fn=publish_fn,
    )


def _truncate_summary(text: str, *, limit: int = 320) -> str:
    lines = [" ".join(line.split()) for line in (text or "").splitlines()]
    non_empty = [line for line in lines if line and not line.startswith("IGRIS_")]
    if not non_empty:
        return ""
    summary = " | ".join(non_empty[-3:])
    return summary[:limit]


def _extract_effective_exit_code(returncode: int, stdout: str) -> int:
    match = None
    for match in _WINGET_EXIT_RE.finditer(stdout or ""):
        pass
    if match is not None:
        try:
            return int(match.group(1))
        except ValueError:
            pass
    return int(returncode)


def classify_winget_result(
    returncode: int,
    stdout: str = "",
    stderr: str = "",
) -> Tuple[str, str, str, int]:
    """Return ``(status, title, body, effective_exit_code)`` for a batch run."""
    effective_rc = _extract_effective_exit_code(returncode, stdout)
    combined = f"{stdout}\n{stderr}".casefold()
    snippet = _truncate_summary(stderr or stdout)

    if effective_rc == 9009:
        return (
            "winget_missing",
            "App updates failed: WinGet missing",
            (
                "WinGet was not found on this system. Install or update Microsoft App "
                "Installer first."
            ),
            effective_rc,
        )

    if effective_rc in _WINGET_NO_UPDATE_CODES or (
        effective_rc == 0
        and any(
            phrase in combined
            for phrase in (
                "no available upgrade",
                "no applicable update",
                "no installed package found",
            )
        )
    ):
        return (
            "no_updates",
            "App updates: up to date",
            "WinGet checked installed apps and found no applicable updates.",
            effective_rc,
        )

    if effective_rc in _REBOOT_REQUIRED_CODES:
        return (
            "completed",
            "App updates completed",
            (
                "WinGet finished updating apps. A restart may be required (Igris did "
                "not force a reboot)."
            ),
            effective_rc,
        )

    if effective_rc == 0:
        detail = f"WinGet finished successfully (exit {effective_rc})."
        if snippet:
            detail += f" {snippet}"
        return ("completed", "App updates completed", detail, effective_rc)

    if effective_rc in _WINGET_PARTIAL_FAILURE_CODES:
        detail = (
            "WinGet finished with one or more package failures (0x8A15002C / "
            f"{effective_rc}); "
            "other packages may have updated."
        )
        if snippet:
            detail += f" {snippet}"
        if "0x8007007e" in combined:
            detail += (
                " At least one installer reported 0x8007007E (module not found); check "
                "Windows AppX/runtime health before retrying."
            )
        return ("failed", "App updates finished with failures", detail, effective_rc)

    if effective_rc in _WINGET_CANCELLED_CODES:
        return (
            "failed",
            "App updates need attention",
            (
                "WinGet exited with code "
                f"{effective_rc}"
                ". An installer prompt or elevation request may have been cancelled or "
                "required."
            ),
            effective_rc,
        )

    detail = f"WinGet exited with code {effective_rc}."
    if snippet:
        detail += f" {snippet}"
    if "0x8007007e" in combined:
        detail += (
            " An installer reported 0x8007007E (module not found); check Windows "
            "AppX/runtime health before retrying."
        )
    return ("failed", "App updates failed", detail, effective_rc)


def _acquire_file_lock(lock_path: Path):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(lock_path, "a+b")
    try:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def _release_file_lock(handle: Any) -> None:
    if handle is None:
        return
    try:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        try:
            handle.close()
        except OSError:
            pass


def _kill_process_tree(pid: int) -> None:
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    elif hasattr(os, "killpg") and hasattr(signal, "SIGKILL"):
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            pass


def _validate_batch_file(batch_path: Path) -> Optional[str]:
    if batch_path.is_symlink():
        return "Refusing to run a symlinked batch file."
    if not batch_path.is_file():
        return f"Update script not found: {batch_path}"
    try:
        text = batch_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return f"Could not read update script: {exc}"
    if ONESHOT_FLAG.casefold() not in text.casefold():
        return (
            "Update script does not yet contain the noninteractive "
            f"{ONESHOT_FLAG} guard. Apply deploy/windows/multifunction-winget-"
            "oneshot.patch first."
        )
    return None


def _default_build_cmd(batch_path: Path) -> list[str]:
    if os.name == "nt":
        cmd_exe = os.path.join(
            os.environ.get("SystemRoot", r"C:\Windows"),
            "System32",
            "cmd.exe",
        )
        return [cmd_exe, "/d", "/c", str(batch_path), ONESHOT_FLAG]
    comspec = os.environ.get("COMSPEC", "cmd.exe")
    return [comspec, "/d", "/c", str(batch_path), ONESHOT_FLAG]


def _execute_bounded(
    cmd: str | list[str],
    *,
    timeout_seconds: float,
    env: Optional[Dict[str, str]] = None,
) -> Tuple[int, str, str, bool]:
    popen_kwargs: Dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if env is not None:
        popen_kwargs["env"] = env
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        popen_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    elif os.name == "posix":
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(cmd, **popen_kwargs)
    try:
        stdout, stderr = proc.communicate(timeout=timeout_seconds)
        return int(proc.returncode or 0), stdout or "", stderr or "", False
    except subprocess.TimeoutExpired:
        _kill_process_tree(proc.pid)
        try:
            proc.kill()
        except OSError:
            pass
        try:
            stdout, stderr = proc.communicate(timeout=5)
        except (OSError, subprocess.SubprocessError):
            stdout, stderr = "", ""
        return 124, stdout or "", stderr or "", True


def _set_last_result(payload: Dict[str, Any]) -> None:
    global _LAST_RESULT
    with _STATE_LOCK:
        _LAST_RESULT = dict(payload)


def get_app_update_status() -> Dict[str, Any]:
    with _STATE_LOCK:
        return dict(_LAST_RESULT)


class AppUpdateRunner:
    """Runs one-shot WinGet updates safely with locking and feed notifications."""

    def __init__(
        self,
        *,
        batch_path: Path = DEFAULT_BATCH_PATH,
        lock_path: Optional[Path] = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        publish_fn: Optional[Callable[..., Dict[str, Any]]] = None,
        exec_fn: Optional[
            Callable[[list[str], float], Tuple[int, str, str, bool]]
        ] = None,
        command_builder: Optional[Callable[[Path], list[str]]] = None,
        expected_sha256: Optional[str] = None,
    ) -> None:
        self._batch_path = Path(batch_path)
        self._lock_path = (
            Path(lock_path) if lock_path else (get_config_dir() / LOCK_FILE_NAME)
        )
        self._timeout_seconds = timeout_seconds
        self._publish_fn = publish_fn
        self._exec_fn = exec_fn
        self._command_builder = command_builder or _default_build_cmd
        self._expected_sha256 = (
            expected_sha256.strip().casefold() if expected_sha256 else None
        )

    def _emit(
        self,
        *,
        title: str,
        body: str,
        status: str,
        exit_code: Optional[int],
        duration_seconds: float,
    ) -> Optional[Dict[str, Any]]:
        if self._publish_fn is None:
            return None
        return self._publish_fn(
            title=title,
            body=body,
            status=status,
            speak_text=title,
            metadata={
                "exit_code": exit_code,
                "duration_seconds": round(duration_seconds, 2),
                "script": str(self._batch_path),
            },
        )

    def run(self, *, _preclaimed: bool = False) -> Dict[str, Any]:
        if not _EXEC_LOCK.acquire(blocking=False):
            return {
                "status": "already_running",
                "started": False,
                "message": "An app update job is already running.",
            }
        lock_handle = None
        try:
            lock_handle = _acquire_file_lock(self._lock_path)
            if lock_handle is None:
                if _preclaimed:
                    _set_last_result({"status": "already_running", "started": False})
                return {
                    "status": "already_running",
                    "started": False,
                    "message": (
                        "An app update job is already running in another process."
                    ),
                }

            validation_error = _validate_batch_file(self._batch_path)
            if validation_error is None and self._expected_sha256:
                import hashlib

                try:
                    actual_sha = hashlib.sha256(
                        self._batch_path.read_bytes()
                    ).hexdigest()
                except OSError as exc:
                    validation_error = f"Could not verify update script hash: {exc}"
                else:
                    if actual_sha != self._expected_sha256:
                        validation_error = (
                            f"{self._batch_path.name} changed since it was reviewed "
                            "(pinned SHA-256 mismatch); re-review before executing."
                        )
            if validation_error is not None:
                result = {
                    "status": "failed",
                    "started": False,
                    "exit_code": None,
                    "title": "App updates unavailable",
                    "body": validation_error,
                }
                _set_last_result(result)
                self._emit(
                    title=result["title"],
                    body=result["body"],
                    status="failed",
                    exit_code=None,
                    duration_seconds=0.0,
                )
                return result

            _set_last_result({"status": "running", "started": True})
            start = time.monotonic()
            cmd = self._command_builder(self._batch_path)
            try:
                if self._exec_fn is not None:
                    rc, stdout, stderr, timed_out = self._exec_fn(
                        cmd, self._timeout_seconds
                    )
                else:
                    rc, stdout, stderr, timed_out = _execute_bounded(
                        cmd, timeout_seconds=self._timeout_seconds
                    )
            except OSError as exc:
                duration = time.monotonic() - start
                result = {
                    "status": "failed",
                    "started": True,
                    "exit_code": None,
                    "title": "App updates failed",
                    "body": f"Could not launch update script: {exc}",
                    "duration_seconds": round(duration, 2),
                }
                _set_last_result(result)
                self._emit(
                    title=result["title"],
                    body=result["body"],
                    status="failed",
                    exit_code=None,
                    duration_seconds=duration,
                )
                return result

            duration = time.monotonic() - start
            if timed_out:
                status = "timed_out"
                title = "App updates timed out"
                body = (
                    f"Update run exceeded {int(self._timeout_seconds)}s and was "
                    "stopped. "
                    "A Windows installer prompt may have been waiting for input."
                )
                effective_rc = 124
            else:
                status, title, body, effective_rc = classify_winget_result(
                    rc, stdout, stderr
                )

            notif = self._emit(
                title=title,
                body=body,
                status=status,
                exit_code=effective_rc,
                duration_seconds=duration,
            )
            result = {
                "status": status,
                "started": True,
                "exit_code": effective_rc,
                "title": title,
                "body": body,
                "duration_seconds": round(duration, 2),
                "notification_id": notif["id"] if isinstance(notif, dict) else None,
            }
            _set_last_result(result)
            return result
        except Exception as exc:
            _set_last_result(
                {
                    "status": "failed",
                    "started": True,
                    "exit_code": None,
                    "title": "App updates failed",
                    "body": f"Unexpected error: {type(exc).__name__}",
                }
            )
            raise
        finally:
            _release_file_lock(lock_handle)
            _EXEC_LOCK.release()


def run_default_app_updates(
    *,
    publish_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    _preclaimed: bool = False,
) -> Dict[str, Any]:
    """Dispatch the fixed, hash-pinned Multifunction.bat option 2 one-shot update."""
    from igris.tasks.local_scripts import MULTIFUNCTION_SHA256

    runner = AppUpdateRunner(
        batch_path=DEFAULT_BATCH_PATH,
        timeout_seconds=timeout_seconds,
        publish_fn=publish_fn,
        expected_sha256=MULTIFUNCTION_SHA256,
    )
    return runner.run(_preclaimed=_preclaimed)


def start_default_app_updates_async(
    *,
    publish_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    "Claim state atomically, then launch the fixed one-shot update in a daemon thread."
    with _STATE_LOCK:
        if _LAST_RESULT.get("status") == "running" or _EXEC_LOCK.locked():
            return {
                "status": "already_running",
                "started": False,
                "message": "An app update job is already running.",
            }
        _LAST_RESULT.clear()
        _LAST_RESULT.update({"status": "running", "started": True})

    def _run_claimed() -> None:
        try:
            run_default_app_updates(
                publish_fn=publish_fn,
                timeout_seconds=timeout_seconds,
                _preclaimed=True,
            )
        except Exception:
            pass

    thread = threading.Thread(
        target=_run_claimed, name="igris-app-updates", daemon=True
    )
    try:
        thread.start()
    except Exception:
        _set_last_result(
            {
                "status": "failed",
                "started": False,
                "body": "Could not start background thread.",
            }
        )
        raise
    return {
        "status": "started",
        "started": True,
        "message": (
            "Started Multifunction.bat option 2 update check in the background. I will "
            "post the result to the Igris feed."
        ),
    }


__all__ = [
    "APP_UPDATE_SCOPE_SUMMARY",
    "AppUpdateRunner",
    "DEFAULT_BATCH_PATH",
    "DEFAULT_TIMEOUT_SECONDS",
    "ONESHOT_FLAG",
    "check_app_updates",
    "classify_winget_result",
    "get_app_update_status",
    "is_app_update_request",
    "parse_app_update_intent",
    "run_default_app_updates",
    "run_msstore_app_updates",
    "run_winget_app_updates",
    "start_default_app_updates_async",
]
