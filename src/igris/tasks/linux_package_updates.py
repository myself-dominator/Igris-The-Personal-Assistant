"""Opt-in, reviewed Linux package-manager update helpers.

Supports read-only checks, native simulate/dry-run previews, and approval-gated
updates for ``apt-get``, ``dnf``, ``pacman``, and ``zypper``.

Safety guarantees:
- Opt-in only: mutating updates stay disabled unless ``opt_in=True``,
  ``IGRIS_LINUX_PACKAGE_UPDATES=1``, or ``[tasks] linux_package_updates = true``
  is explicitly set in ``config.toml``.
- Never uses ``sudo``, ``pkexec``, ``su``, or ``shell=True``. Non-root update
  requests return ``elevation_required`` honestly without consuming a valid
  approval.
- Mutating updates require single-use ``TIER_HIGH`` approval in
  ``ApprovalStore`` bound to the detected manager and fixed argv digest.
- Shares the ``app_updates.lock`` OS file lock and execution mutex with Windows
  app updates, runs with ``stdin=DEVNULL``, a minimal sanitized environment,
  bounded timeout, and process-group cleanup.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from igris.core.paths import get_config_dir
from igris.tools.approval_store import TIER_HIGH, ApprovalStore

try:
    import tomllib
except ImportError:  # pragma: no cover - Python <3.11 fallback not needed on CI
    tomllib = None  # type: ignore[assignment]

LINUX_OPT_IN_ENV = "IGRIS_LINUX_PACKAGE_UPDATES"
_DEFAULT_SYSTEM_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
_SUPPORTED_ORDER = ("apt-get", "dnf", "pacman", "zypper")
_REBOOT_MARKER = Path("/var/run/reboot-required")
_TRUTHY = frozenset({"1", "true", "yes", "on"})


@dataclass(frozen=True)
class LinuxPackageManagerSpec:
    name: str
    binary: str
    check_args: Tuple[str, ...]
    dry_run_args: Tuple[str, ...]
    upgrade_args: Tuple[str, ...]
    extra_env: Tuple[Tuple[str, str], ...] = ()
    check_updates_exit_codes: Tuple[int, ...] = (0,)
    check_no_updates_exit_codes: Tuple[int, ...] = ()


PACKAGE_MANAGERS: Dict[str, LinuxPackageManagerSpec] = {
    "apt-get": LinuxPackageManagerSpec(
        name="apt-get",
        binary="apt-get",
        check_args=("-s", "upgrade"),
        dry_run_args=("-s", "upgrade"),
        upgrade_args=(
            "upgrade",
            "-y",
            "-o",
            "Dpkg::Options::=--force-confdef",
            "-o",
            "Dpkg::Options::=--force-confold",
        ),
        extra_env=(("DEBIAN_FRONTEND", "noninteractive"), ("NEEDRESTART_MODE", "l")),
    ),
    "dnf": LinuxPackageManagerSpec(
        name="dnf",
        binary="dnf",
        check_args=("check-update", "--assumeno"),
        dry_run_args=("upgrade", "--assumeno"),
        upgrade_args=("upgrade", "-y"),
        check_updates_exit_codes=(100,),
        check_no_updates_exit_codes=(0,),
    ),
    "pacman": LinuxPackageManagerSpec(
        name="pacman",
        binary="pacman",
        check_args=("-Qu",),
        dry_run_args=("-Sup",),
        upgrade_args=("-Syu", "--noconfirm"),
        check_updates_exit_codes=(0,),
        check_no_updates_exit_codes=(1,),
    ),
    "zypper": LinuxPackageManagerSpec(
        name="zypper",
        binary="zypper",
        check_args=("--non-interactive", "list-updates"),
        dry_run_args=("--non-interactive", "update", "--dry-run"),
        upgrade_args=("--non-interactive", "update"),
    ),
}

ExecFn = Callable[[List[str], float, Dict[str, str]], Tuple[int, str, str, bool]]


def _minimal_linux_env(spec: LinuxPackageManagerSpec) -> Dict[str, str]:
    env = {
        "PATH": _DEFAULT_SYSTEM_PATH,
        "LC_ALL": "C",
        "LANG": "C",
    }
    for key, value in spec.extra_env:
        env[key] = value
    return env


def _is_root_default() -> bool:
    geteuid = getattr(os, "geteuid", None)
    return bool(geteuid() == 0) if callable(geteuid) else False


def is_linux_package_updates_opted_in(*, config_path: Optional[Path] = None) -> bool:
    """Return True only when Linux package updates were explicitly enabled."""
    env_val = (os.environ.get(LINUX_OPT_IN_ENV) or "").strip().casefold()
    if env_val in _TRUTHY:
        return True
    if env_val in {"0", "false", "no", "off"}:
        return False
    cfg_file = (
        Path(config_path)
        if config_path is not None
        else (get_config_dir() / "config.toml")
    )
    if tomllib is None or not cfg_file.is_file():
        return False
    try:
        data = tomllib.loads(cfg_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    tasks_cfg = data.get("tasks") if isinstance(data, dict) else None
    return bool(
        isinstance(tasks_cfg, dict) and tasks_cfg.get("linux_package_updates") is True
    )


def detect_linux_package_manager(
    *,
    which_fn: Optional[Callable[[str], Optional[str]]] = None,
) -> Optional[Tuple[LinuxPackageManagerSpec, str]]:
    """Detect the first available supported Linux package manager."""
    resolver = which_fn or (
        lambda binary: shutil.which(binary, path=_DEFAULT_SYSTEM_PATH)
    )
    for name in _SUPPORTED_ORDER:
        spec = PACKAGE_MANAGERS[name]
        found = resolver(spec.binary)
        if found:
            return spec, found
    return None


def _truncate_lines(text: str, *, limit: int = 360) -> str:
    lines = [" ".join(line.split()) for line in (text or "").splitlines()]
    non_empty = [line for line in lines if line]
    if not non_empty:
        return ""
    return " | ".join(non_empty[-4:])[:limit]


def _argv_digest(manager_name: str, argv: List[str]) -> str:
    payload = f"{manager_name}|{'|'.join(argv)}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _looks_like_no_updates(
    spec: LinuxPackageManagerSpec, stdout: str, stderr: str
) -> bool:
    combined = f"{stdout}\n{stderr}".casefold()
    if spec.name == "apt-get":
        return "0 upgraded, 0 newly installed" in combined
    if spec.name == "dnf":
        return "nothing to do" in combined
    if spec.name == "pacman":
        return "there is nothing to do" in combined
    if spec.name == "zypper":
        return "no updates found" in combined or "nothing to do" in combined
    return False


def _detect_reboot_required(
    stdout: str, stderr: str, *, check_marker: bool = True
) -> bool:
    combined = f"{stdout}\n{stderr}".casefold()
    if any(
        hint in combined
        for hint in (
            "reboot required",
            "system restart required",
            "restart is required",
        )
    ):
        return True
    if check_marker and sys.platform.startswith("linux"):
        try:
            return _REBOOT_MARKER.exists()
        except OSError:
            return False
    return False


def classify_linux_package_result(
    spec: LinuxPackageManagerSpec,
    returncode: int,
    stdout: str = "",
    stderr: str = "",
    *,
    is_check: bool = False,
    check_reboot_marker: bool = True,
) -> Tuple[str, str, str, int, bool]:
    """Return ``(status, title, body, exit_code, reboot_required)`` honestly."""
    rc = int(returncode)
    snippet = _truncate_lines(stderr or stdout)
    reboot_required = (not is_check) and _detect_reboot_required(
        stdout, stderr, check_marker=check_reboot_marker
    )

    if is_check:
        if rc in spec.check_no_updates_exit_codes or (
            rc == 0 and _looks_like_no_updates(spec, stdout, stderr)
        ):
            return (
                "no_updates",
                f"Linux updates ({spec.name}): up to date",
                (
                    f"{spec.name}"
                    " read-only check found no available package upgrades using local "
                    "metadata."
                ),
                rc,
                False,
            )
        if rc in spec.check_updates_exit_codes:
            detail = (
                f"{spec.name} read-only check completed (no packages were modified)."
            )
            if snippet:
                detail += f" {snippet}"
            return (
                "completed",
                f"Linux updates available ({spec.name})",
                detail,
                rc,
                False,
            )
        detail = f"{spec.name} read-only check exited with code {rc}."
        if snippet:
            detail += f" {snippet}"
        return ("failed", f"Linux update check failed ({spec.name})", detail, rc, False)

    if rc == 0 and _looks_like_no_updates(spec, stdout, stderr):
        return (
            "no_updates",
            f"Linux updates ({spec.name}): up to date",
            f"{spec.name} reported no packages needing upgrades.",
            rc,
            reboot_required,
        )
    if rc == 0:
        detail = f"{spec.name} finished updating packages (exit 0)."
        if snippet:
            detail += f" {snippet}"
        if reboot_required:
            detail += " A reboot may be required (Igris did not force a reboot)."
        return (
            "completed",
            f"Linux updates completed ({spec.name})",
            detail,
            rc,
            reboot_required,
        )

    combined_low = f"{stdout}\n{stderr}".casefold()
    if any(
        marker in combined_low
        for marker in (
            "permission denied",
            "are you root",
            "requires root",
            "must be root",
            "root privileges",
        )
    ):
        return (
            "elevation_required",
            f"Linux updates need root ({spec.name})",
            (
                f"{spec.name}"
                " requires root privileges (Igris never runs sudo or pkexec "
                "automatically)."
            ),
            rc,
            False,
        )

    detail = f"{spec.name} exited with code {rc}."
    if snippet:
        detail += f" {snippet}"
    return (
        "failed",
        f"Linux updates failed ({spec.name})",
        detail,
        rc,
        reboot_required,
    )


def _run_exec(
    cmd: List[str],
    timeout_seconds: float,
    env: Dict[str, str],
    exec_fn: Optional[ExecFn],
) -> Tuple[int, str, str, bool]:
    if exec_fn is not None:
        return exec_fn(cmd, timeout_seconds, env)
    from igris.tasks.app_updates import _execute_bounded

    return _execute_bounded(cmd, timeout_seconds=timeout_seconds, env=env)


def check_linux_package_updates(
    *,
    timeout_seconds: float = 120.0,
    which_fn: Optional[Callable[[str], Optional[str]]] = None,
    exec_fn: Optional[ExecFn] = None,
) -> Dict[str, Any]:
    """Perform a read-only Linux package update check without modifying packages."""
    detected = detect_linux_package_manager(which_fn=which_fn)
    if detected is None:
        return {
            "ok": False,
            "status": "package_manager_missing",
            "scope": "linux_check_only",
            "message": (
                "No supported Linux package manager (apt-get, dnf, pacman, zypper) "
                "was found on PATH."
            ),
        }
    spec, binary = detected
    cmd = [binary, *spec.check_args]
    env = _minimal_linux_env(spec)
    rc, stdout, stderr, timed_out = _run_exec(cmd, timeout_seconds, env, exec_fn)
    if timed_out:
        return {
            "ok": False,
            "status": "timed_out",
            "scope": "linux_check_only",
            "package_manager": spec.name,
            "command_preview": cmd,
            "message": (
                "Read-only "
                f"{spec.name}"
                " update check timed out after "
                f"{int(timeout_seconds)}"
                "s. No packages were modified."
            ),
        }
    status, title, body, effective_rc, _ = classify_linux_package_result(
        spec, rc, stdout, stderr, is_check=True, check_reboot_marker=False
    )
    cache_note = (
        "Note: read-only check does not refresh remote package indexes or use root."
        if spec.name in {"apt-get", "pacman"}
        else "Note: read-only check does not install packages or use root."
    )
    return {
        "ok": status in {"completed", "no_updates"},
        "status": status,
        "exit_code": effective_rc,
        "scope": "linux_check_only",
        "package_manager": spec.name,
        "command_preview": cmd,
        "title": title,
        "message": f"{body} {cache_note}",
    }


def dry_run_linux_package_updates(
    *,
    timeout_seconds: float = 60.0,
    which_fn: Optional[Callable[[str], Optional[str]]] = None,
    exec_fn: Optional[ExecFn] = None,
) -> Dict[str, Any]:
    """Run a Linux package manager's native simulate/dry-run upgrade without
    modifyingpackages.
    """
    detected = detect_linux_package_manager(which_fn=which_fn)
    if detected is None:
        return {
            "ok": False,
            "status": "package_manager_missing",
            "dry_run": True,
            "modified_real_apps": False,
            "scope": "linux_dry_run",
            "message": (
                "No supported Linux package manager (apt-get, dnf, pacman, zypper) was "
                "found on PATH. "
                "No packages were modified."
            ),
        }
    spec, binary = detected
    cmd = [binary, *spec.dry_run_args]
    env = _minimal_linux_env(spec)
    rc, stdout, stderr, timed_out = _run_exec(cmd, timeout_seconds, env, exec_fn)
    if timed_out:
        return {
            "ok": False,
            "status": "timed_out",
            "dry_run": True,
            "modified_real_apps": False,
            "scope": "linux_dry_run",
            "package_manager": spec.name,
            "command_preview": cmd,
            "message": (
                f"{spec.name}"
                " dry run timed out after "
                f"{int(timeout_seconds)}"
                "s. No real packages were modified."
            ),
        }
    # For `dnf upgrade --assumeno`, exit code 1 means "aborted at prompt because updates
    # exist".
    summary = _truncate_lines(stdout or stderr)
    dnf_simulated_updates = (
        spec.name == "dnf"
        and rc == 1
        and "operation aborted" in f"{stdout}\n{stderr}".casefold()
    )
    ok = rc == 0 or dnf_simulated_updates
    status = "dry_run_completed" if ok else "dry_run_failed"
    detail = f"{spec.name} simulate/dry-run exited {rc}" + (
        f". {summary}" if summary else "."
    )
    return {
        "ok": ok,
        "status": status,
        "dry_run": True,
        "modified_real_apps": False,
        "exit_code": int(rc),
        "scope": "linux_dry_run",
        "package_manager": spec.name,
        "command_preview": cmd,
        "boundary": (
            f"Executed `{' '.join(cmd)}` with a sanitized environment and no root/"
            "sudo. "
            "No real packages were installed, upgraded, or removed."
        ),
        "message": (
            "Dry run "
            f"{'completed' if ok else 'failed'}"
            " (no real packages modified): "
            f"{detail}"
        ),
    }


def run_linux_package_updates(
    *,
    opt_in: Optional[bool] = None,
    approval_store: Optional[ApprovalStore] = None,
    approval_id: str = "",
    timeout_seconds: float = 1800.0,
    lock_path: Optional[Path] = None,
    config_path: Optional[Path] = None,
    which_fn: Optional[Callable[[str], Optional[str]]] = None,
    is_root_fn: Optional[Callable[[], bool]] = None,
    exec_fn: Optional[ExecFn] = None,
    publish_fn: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Run opt-in, approval-gated Linux package upgrades without silent elevation."""
    from igris.tasks import app_updates

    enabled = (
        is_linux_package_updates_opted_in(config_path=config_path)
        if opt_in is None
        else bool(opt_in)
    )
    if not enabled:
        return {
            "ok": False,
            "status": "opt_in_required",
            "started": False,
            "scope": "linux_packages",
            "message": (
                "Linux package updates are disabled by default (opt-in only). "
                f"Set {LINUX_OPT_IN_ENV}=1 or `[tasks] linux_package_updates = true` "
                "in config.toml to enable."
            ),
        }

    detected = detect_linux_package_manager(which_fn=which_fn)
    if detected is None:
        return {
            "ok": False,
            "status": "package_manager_missing",
            "started": False,
            "scope": "linux_packages",
            "message": (
                "No supported Linux package manager (apt-get, dnf, pacman, zypper) was "
                "found on PATH."
            ),
        }
    spec, binary = detected
    cmd = [binary, *spec.upgrade_args]
    argv_digest = _argv_digest(spec.name, cmd)
    perm_key = f"linux_package_update:{spec.name}:{argv_digest}"

    store = approval_store or ApprovalStore()
    owns_store = approval_store is None
    try:
        if not approval_id:
            pending = store.queue_action(
                action_type="linux_package_update",
                description=(
                    "Approve Linux package upgrade via "
                    f"{spec.name}"
                    " ("
                    f"{' '.join(spec.upgrade_args)}"
                    ")"
                ),
                payload={
                    "package_manager": spec.name,
                    "scope": "linux_packages",
                    "argv": cmd,
                    "argv_digest": argv_digest,
                },
                permission_key=perm_key,
                tier=TIER_HIGH,
                ttl_hours=1,
            )
            return {
                "ok": False,
                "status": "confirmation_required",
                "started": False,
                "approval_id": pending.id,
                "scope": "linux_packages",
                "package_manager": spec.name,
                "command_preview": cmd,
                "message": (
                    f"Approval required ({pending.id}) before running Linux package "
                    "upgrade: "
                    f"`{' '.join(cmd)}`. Igris never runs sudo or pkexec automatically."
                ),
            }

        # Check root BEFORE consuming the approval so a non-root check never burns it.
        check_root = is_root_fn or _is_root_default
        if not check_root():
            return {
                "ok": False,
                "status": "elevation_required",
                "started": False,
                "scope": "linux_packages",
                "package_manager": spec.name,
                "command_preview": cmd,
                "message": (
                    f"Linux package upgrades via {spec.name} require running as root. "
                    "Igris never calls sudo, pkexec, or su silently; your approval was "
                    "not consumed."
                ),
            }

        claimed = store.claim_approved_action(
            approval_id,
            action_type="linux_package_update",
            permission_key=perm_key,
        )
        if claimed is None:
            return {
                "ok": False,
                "status": "approval_denied",
                "started": False,
                "scope": "linux_packages",
                "package_manager": spec.name,
                "message": (
                    "Approval ID is missing, unapproved, expired, already used, or "
                    "does not match this package manager."
                ),
            }
    finally:
        if owns_store:
            store.close()

    if not app_updates._EXEC_LOCK.acquire(blocking=False):
        return {
            "ok": False,
            "status": "already_running",
            "started": False,
            "scope": "linux_packages",
            "package_manager": spec.name,
            "message": "An app update job is already running.",
        }
    lock_handle = None
    try:
        resolved_lock = (
            Path(lock_path)
            if lock_path
            else (get_config_dir() / app_updates.LOCK_FILE_NAME)
        )
        lock_handle = app_updates._acquire_file_lock(resolved_lock)
        if lock_handle is None:
            return {
                "ok": False,
                "status": "already_running",
                "started": False,
                "scope": "linux_packages",
                "package_manager": spec.name,
                "message": "An app update job is already running in another process.",
            }

        env = _minimal_linux_env(spec)
        app_updates._set_last_result(
            {
                "status": "running",
                "started": True,
                "scope": "linux_packages",
                "package_manager": spec.name,
            }
        )
        start = time.monotonic()
        rc, stdout, stderr, timed_out = _run_exec(cmd, timeout_seconds, env, exec_fn)
        duration = round(time.monotonic() - start, 2)
        if timed_out:
            status = "timed_out"
            title = f"Linux updates timed out ({spec.name})"
            body = (
                f"{spec.name}"
                " upgrade exceeded "
                f"{int(timeout_seconds)}"
                "s and its process group was stopped."
            )
            effective_rc = 124
            reboot_required = False
        else:
            status, title, body, effective_rc, reboot_required = (
                classify_linux_package_result(
                    spec,
                    rc,
                    stdout,
                    stderr,
                    is_check=False,
                    check_reboot_marker=exec_fn is None,
                )
            )

        if publish_fn is not None:
            publish_fn(
                title=title,
                body=body,
                status=status,
                speak_text=title,
                metadata={
                    "scope": "linux_packages",
                    "package_manager": spec.name,
                    "exit_code": effective_rc,
                    "duration_seconds": duration,
                    "reboot_required": reboot_required,
                },
            )
        result = {
            "ok": status in {"completed", "no_updates"},
            "status": status,
            "started": True,
            "exit_code": effective_rc,
            "scope": "linux_packages",
            "package_manager": spec.name,
            "duration_seconds": duration,
            "reboot_required": reboot_required,
            "title": title,
            "message": body,
        }
        app_updates._set_last_result(result)
        return result
    finally:
        app_updates._release_file_lock(lock_handle)
        app_updates._EXEC_LOCK.release()


__all__ = [
    "LINUX_OPT_IN_ENV",
    "LinuxPackageManagerSpec",
    "PACKAGE_MANAGERS",
    "check_linux_package_updates",
    "classify_linux_package_result",
    "detect_linux_package_manager",
    "dry_run_linux_package_updates",
    "is_linux_package_updates_opted_in",
    "run_linux_package_updates",
]
