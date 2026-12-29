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

import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from igris.core.paths import get_config_dir

DEFAULT_BATCH_PATH = Path(r"C:\Users\yashv\Documents\Attachments\Scripts\Multifunction.bat")
ONESHOT_FLAG = "--igris-winget-update"
DEFAULT_TIMEOUT_SECONDS = 1800
LOCK_FILE_NAME = "app_updates.lock"

# Official WinGet HRESULT exit codes (unsigned & signed 32-bit representations).
_WINGET_NO_UPDATE_CODES = frozenset({0x8A15002B, -1978335189, 0x8A150014, -1978335212})
_WINGET_CANCELLED_CODES = frozenset({1223, 5, 0x8A150036, -1978335178})
_REBOOT_REQUIRED_CODES = frozenset({3010, 1641})
_WINGET_EXIT_RE = re.compile(r"(?m)^IGRIS_WINGET_EXIT=(-?\d+)\s*$")

_PLAIN_UPDATE_RE = re.compile(
    r"^(?:(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*)?"
    r"(?:please\s+|kindly\s+|(?:can|could|would)\s+you\s+)?"
    r"(?:(?:update|upgrade)\s+(?:all\s+(?:of\s+)?(?:my\s+)?apps?|my\s+apps?)"
    r"|run\s+(?:app\s+updates?|multifunction(?:\.bat)?\s+option\s*2))"
    r"[.!?]*$",
    re.IGNORECASE,
)
_BATCH_PATH_RE = re.compile(
    r"^(?:(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*)?"
    r"(?:please\s+|kindly\s+|(?:can|could|would)\s+you\s+)?"
    r"(?:go\s*to|run|open|execute)\s+['\"]?"
    r"(C:\\Users\\yashv\\Documents\\Attachments\\Scripts\\Multifunction\.bat)"
    r"['\"]?(?:\s+(?:and\s+)?(?:run\s+)?(?:option\s*2|update(?:\s+all)?(?:\s+apps)?))?"
    r"[.!?]*$",
    re.IGNORECASE,
)

# Short state lock (microseconds) is separated from execution lock so status
# polls never block while WinGet is running.
_STATE_LOCK = threading.Lock()
_EXEC_LOCK = threading.Lock()
_LAST_RESULT: Dict[str, Any] = {"status": "idle"}


def is_app_update_request(text: str) -> bool:
    """Return True only for plain app-update requests or the exact Multifunction.bat path."""
    cleaned = " ".join((text or "").strip().split())
    if not cleaned:
        return False
    return bool(_PLAIN_UPDATE_RE.fullmatch(cleaned) or _BATCH_PATH_RE.fullmatch(cleaned))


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
            "WinGet was not found on this system. Install or update Microsoft App Installer first.",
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
            "WinGet finished updating apps. A restart may be required (Igris did not force a reboot).",
            effective_rc,
        )

    if effective_rc == 0:
        detail = f"WinGet finished successfully (exit {effective_rc})."
        if snippet:
            detail += f" {snippet}"
        return ("completed", "App updates completed", detail, effective_rc)

    if effective_rc in _WINGET_CANCELLED_CODES:
        return (
            "failed",
            "App updates need attention",
            f"WinGet exited with code {effective_rc}. An installer prompt or elevation request may have been cancelled or required.",
            effective_rc,
        )

    detail = f"WinGet exited with code {effective_rc}."
    if snippet:
        detail += f" {snippet}"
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
            f"{ONESHOT_FLAG} guard. Apply deploy/windows/multifunction-winget-oneshot.patch first."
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
) -> Tuple[int, str, str, bool]:
    popen_kwargs: Dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        popen_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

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
        exec_fn: Optional[Callable[[list[str], float], Tuple[int, str, str, bool]]] = None,
        command_builder: Optional[Callable[[Path], list[str]]] = None,
    ) -> None:
        self._batch_path = Path(batch_path)
        self._lock_path = Path(lock_path) if lock_path else (get_config_dir() / LOCK_FILE_NAME)
        self._timeout_seconds = timeout_seconds
        self._publish_fn = publish_fn
        self._exec_fn = exec_fn
        self._command_builder = command_builder or _default_build_cmd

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
                    "message": "An app update job is already running in another process.",
                }

            validation_error = _validate_batch_file(self._batch_path)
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
                    rc, stdout, stderr, timed_out = self._exec_fn(cmd, self._timeout_seconds)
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
                    f"Update run exceeded {int(self._timeout_seconds)}s and was stopped. "
                    "A Windows installer prompt may have been waiting for input."
                )
                effective_rc = 124
            else:
                status, title, body, effective_rc = classify_winget_result(rc, stdout, stderr)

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
            _set_last_result({
                "status": "failed",
                "started": True,
                "exit_code": None,
                "title": "App updates failed",
                "body": f"Unexpected error: {type(exc).__name__}",
            })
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
    """Dispatch the fixed Multifunction.bat option 2 one-shot update."""
    runner = AppUpdateRunner(
        batch_path=DEFAULT_BATCH_PATH,
        timeout_seconds=timeout_seconds,
        publish_fn=publish_fn,
    )
    return runner.run(_preclaimed=_preclaimed)


def start_default_app_updates_async(
    *,
    publish_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    """Claim state atomically, then launch the fixed one-shot update in a daemon thread."""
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

    thread = threading.Thread(target=_run_claimed, name="igris-app-updates", daemon=True)
    try:
        thread.start()
    except Exception:
        _set_last_result({"status": "failed", "started": False, "body": "Could not start background thread."})
        raise
    return {
        "status": "started",
        "started": True,
        "message": "Started Multifunction.bat option 2 update check in the background. I will post the result to the Igris feed.",
    }


__all__ = [
    "AppUpdateRunner",
    "DEFAULT_BATCH_PATH",
    "DEFAULT_TIMEOUT_SECONDS",
    "ONESHOT_FLAG",
    "classify_winget_result",
    "get_app_update_status",
    "is_app_update_request",
    "run_default_app_updates",
    "start_default_app_updates_async",
]
