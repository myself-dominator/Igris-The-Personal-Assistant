"""Harmless dry-run execution helpers for local scripts and app updates.

Dry runs NEVER modify real installed apps, system hosts files, or user cleanup
targets. Every report states explicitly what was tested and its boundaries.
"""

from __future__ import annotations

import ctypes
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional

from igris.functions.rust_bridge import sha256_bytes_hex, validate_script_entrypoint_arg
from igris.tasks.app_updates import DEFAULT_BATCH_PATH
from igris.tasks.app_updates import ONESHOT_FLAG as UPDATE_ALL_FLAG
from igris.tasks.linux_package_updates import dry_run_linux_package_updates
from igris.tasks.local_scripts import (
    DEFAULT_SCRIPTS_ROOT,
    MULTIFUNCTION_SHA256,
    WEB_BLOCKING_LIST_FLAG,
    WEB_BLOCKING_SHA256,
    _is_symlink_or_reparse,
    _validate_script_path,
)


def _windows_system32() -> Path:
    """Resolve Windows System32 from the OS API without trusting os.environ."""
    if sys.platform == "win32":
        buf = ctypes.create_unicode_buffer(32768)
        length = ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf))
        if 0 < length < len(buf):
            candidate = Path(buf.value)
            if candidate.is_dir():
                return candidate
    return Path(r"C:\Windows\System32")


def _minimal_windows_env(
    system32: Path,
    *,
    temp_dir: Path,
    extra_path: Optional[Path] = None,
) -> Dict[str, str]:
    """Build a minimal allowlisted environment without cloning os.environ."""
    system_root = str(system32.parent)
    path_parts = ([str(extra_path)] if extra_path is not None else []) + [str(system32)]
    tmp_str = str(temp_dir)
    return {
        "SystemRoot": system_root,
        "WINDIR": system_root,
        "COMSPEC": str(system32 / "cmd.exe"),
        "PATHEXT": ".CMD;.BAT;.EXE",
        "PATH": ";".join(path_parts),
        "TEMP": tmp_str,
        "TMP": tmp_str,
    }


def dry_run_app_updates(
    *,
    batch_path: Path = DEFAULT_BATCH_PATH,
    expected_sha256: str,
    timeout_seconds: float = 30.0,
) -> Dict[str, Any]:
    """Run a temporary copy of Multifunction.bat option 2 against a fake WinGet shim.

    Honest boundary: copies only the exact hash-verified bytes into an isolated
    temp directory with spaces, limits child PATH strictly to that temp dir plus
    System32, and executes a fake winget.cmd shim. Zero real apps are modified.
    """
    if (
        not expected_sha256
        or not isinstance(expected_sha256, str)
        or len(expected_sha256.strip()) != 64
    ):
        return {
            "ok": False,
            "status": "unreviewed_recipe",
            "dry_run": True,
            "modified_real_apps": False,
            "message": "Dry run rejected: reviewed SHA-256 hash is missing or invalid.",
        }
    expected = expected_sha256.strip().casefold()
    source = Path(batch_path)
    if _is_symlink_or_reparse(source) or not source.is_file():
        return {
            "ok": False,
            "status": "dry_run_failed",
            "dry_run": True,
            "modified_real_apps": False,
            "message": f"Dry run could not read {source}. No real apps were modified.",
        }
    raw = source.read_bytes()
    actual_sha = sha256_bytes_hex(raw)
    if actual_sha != expected:
        return {
            "ok": False,
            "status": "unreviewed_change",
            "dry_run": True,
            "modified_real_apps": False,
            "sha256": actual_sha,
            "message": (
                f"Dry run stopped: {source.name} changed since it was reviewed "
                f"(expected {expected[:12]}, got {actual_sha[:12]}). No real apps "
                "were modified."
            ),
        }
    if (
        expected != MULTIFUNCTION_SHA256
        or source.name.casefold() != DEFAULT_BATCH_PATH.name.casefold()
    ):
        return {
            "ok": False,
            "status": "unreviewed_recipe",
            "dry_run": True,
            "modified_real_apps": False,
            "message": (
                "The fake WinGet test requires the built-in reviewed Multifunction.bat "
                "recipe."
            ),
        }
    if (
        UPDATE_ALL_FLAG.casefold()
        not in raw.decode("utf-8", errors="replace").casefold()
    ):
        return {
            "ok": False,
            "status": "missing_entrypoint",
            "dry_run": True,
            "modified_real_apps": False,
            "message": (
                "Dry run stopped: "
                f"{source.name}"
                " lacks "
                f"{UPDATE_ALL_FLAG}"
                ". No real apps were modified."
            ),
        }

    with tempfile.TemporaryDirectory(prefix="igris dry run ") as tmpdir:
        tmp = Path(tmpdir)
        copied = tmp / source.name
        # Write the exact verified bytes (no second read / TOCTOU window).
        copied.write_bytes(raw)
        args_log = tmp / "fake-winget-args.txt"
        fake_winget = tmp / "winget.cmd"
        fake_winget.write_text(
            "@echo off\r\n"
            f'echo %*>>"{args_log}"\r\n'
            "echo No applicable update found.\r\n"
            "exit /b 0\r\n",
            encoding="ascii",
        )
        system32 = _windows_system32()
        cmd_exe = system32 / "cmd.exe"
        # Restrict child environment strictly to an allowlisted dict and System32 + fake
        # WinGet dir.
        env = _minimal_windows_env(system32, temp_dir=tmp, extra_path=tmp)
        proc = subprocess.run(
            [str(cmd_exe), "/d", "/c", str(copied), UPDATE_ALL_FLAG],
            cwd=str(tmp),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        captured_args = (
            args_log.read_text(encoding="utf-8", errors="replace").strip()
            if args_log.exists()
            else ""
        )
        calls = [line.casefold().split() for line in captured_args.splitlines()]
        upgrade_call = next(
            (call for call in calls if call[:2] == ["upgrade", "--all"]), []
        )
        silent_seen = "--silent" in upgrade_call
        ok = proc.returncode == 0 and ["source", "update"] in calls and silent_seen
        status = "dry_run_completed" if ok else "dry_run_failed"
        message = (
            (
                "Dry run completed (verified bytes copy + fake WinGet shim, "
                "System32-only PATH, zero real apps modified): "
            )
            if ok
            else (
                "Dry run failed (verified bytes copy + fake WinGet shim, System32-only "
                "PATH, zero real apps modified): "
            )
        ) + (
            f"{source.name} {UPDATE_ALL_FLAG} exited {proc.returncode}, "
            f"fake WinGet called with `{captured_args or 'none'}`"
            + (", --silent verified." if silent_seen else ", --silent not observed.")
        )
        return {
            "ok": ok,
            "status": status,
            "dry_run": True,
            "modified_real_apps": False,
            "exit_code": int(proc.returncode),
            "fake_winget_args": captured_args,
            "silent_flag_verified": silent_seen,
            "path_isolated_to_system32": True,
            "sha256": actual_sha,
            "boundary": (
                "Wrote exact verified bytes to a temporary directory with spaces and "
                "restricted child PATH "
                "to that directory plus System32 with a fake winget.cmd shim. Real "
                "packages were untouched."
            ),
            "message": message,
        }


def dry_run_procedure(
    *,
    script_name: str,
    option_id: str,
    entrypoint_arg: str,
    reviewed_sha256: str,
    risk: str,
    root: Path = DEFAULT_SCRIPTS_ROOT,
    fixture_hosts_content: Optional[str] = None,
    timeout_seconds: float = 30.0,
) -> Dict[str, Any]:
    """Validate a reviewed script procedure without mutating system state."""
    if (
        not reviewed_sha256
        or not isinstance(reviewed_sha256, str)
        or len(reviewed_sha256.strip()) != 64
    ):
        return {
            "ok": False,
            "status": "unreviewed_recipe",
            "dry_run": True,
            "message": "Dry run rejected: reviewed SHA-256 hash is missing or invalid.",
        }
    expected_sha = reviewed_sha256.strip().casefold()
    if (
        script_name.casefold() == DEFAULT_BATCH_PATH.name.casefold()
        and entrypoint_arg == UPDATE_ALL_FLAG
    ):
        return dry_run_app_updates(
            batch_path=Path(root) / script_name, expected_sha256=expected_sha
        )

    if not validate_script_entrypoint_arg(entrypoint_arg):
        return {
            "ok": False,
            "status": "dry_run_failed",
            "dry_run": True,
            "message": f"Invalid entry point flag: {entrypoint_arg}",
        }
    validated = _validate_script_path(Path(root), Path(root) / script_name)
    if validated is None:
        return {
            "ok": False,
            "status": "unsafe_path",
            "dry_run": True,
            "message": (
                "Script path is missing, symlinked/reparse, or outside the configured "
                "scripts root."
            ),
        }
    raw = validated.read_bytes()
    actual_sha = sha256_bytes_hex(raw)
    hash_ok = actual_sha == expected_sha
    entry_ok = (
        entrypoint_arg.casefold() in raw.decode("utf-8", errors="replace").casefold()
    )

    if not hash_ok or not entry_ok:
        return {
            "ok": False,
            "status": "unreviewed_change" if not hash_ok else "missing_entrypoint",
            "dry_run": True,
            "hash_matches": hash_ok,
            "entrypoint_present": entry_ok,
            "message": (
                f"Dry run stopped for {script_name}:{option_id} — "
                f"hash_matches={hash_ok}, entrypoint_present={entry_ok}."
            ),
        }

    if entrypoint_arg == WEB_BLOCKING_LIST_FLAG and fixture_hosts_content is not None:
        if (
            expected_sha != WEB_BLOCKING_SHA256
            or validated.name.casefold() != "web blocking.ps1"
        ):
            return {
                "ok": False,
                "status": "unreviewed_recipe",
                "dry_run": True,
                "message": (
                    "The hosts fixture test requires the built-in reviewed WEB "
                    "Blocking.ps1 recipe."
                ),
            }
        with tempfile.TemporaryDirectory(prefix="igris-hosts-dryrun-") as tmpdir:
            tmp = Path(tmpdir)
            copied = tmp / validated.name
            # Write the exact verified bytes (no second read / TOCTOU window).
            copied.write_bytes(raw)
            fixture = tmp / "hosts.fixture"
            fixture.write_text(fixture_hosts_content, encoding="utf-8")
            system32 = _windows_system32()
            ps = system32 / "WindowsPowerShell" / "v1.0" / "powershell.exe"
            env = _minimal_windows_env(system32, temp_dir=tmp)
            proc = subprocess.run(
                [
                    str(ps),
                    "-NoProfile",
                    "-NonInteractive",
                    "-WindowStyle",
                    "Hidden",
                    "-File",
                    str(copied),
                    WEB_BLOCKING_LIST_FLAG,
                    "--hosts-file",
                    str(fixture),
                ],
                cwd=str(tmp),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_seconds,
                shell=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            ok = proc.returncode == 0
            return {
                "ok": ok,
                "status": "dry_run_completed" if ok else "dry_run_failed",
                "dry_run": True,
                "exit_code": int(proc.returncode),
                "output": (proc.stdout or "").strip(),
                "boundary": (
                    "Wrote exact verified bytes to a temp copy and ran against a "
                    "disposable fixture hosts file. System hosts was untouched."
                ),
                "message": (
                    "Dry run "
                    f"{'completed' if ok else 'failed'}"
                    " for "
                    f"{script_name}"
                    ":"
                    f"{option_id}"
                    " (fixture hosts, exit "
                    f"{proc.returncode}"
                    ")."
                ),
            }

    return {
        "ok": True,
        "status": "dry_run_completed",
        "dry_run": True,
        "hash_matches": True,
        "entrypoint_present": True,
        "requires_approval": risk != "safe",
        "boundary": (
            "Static verification only (path, reparse check, SHA-256, and entry-point "
            "presence). Script was not executed."
        ),
        "message": (
            f"Dry run passed for {script_name}:{option_id} "
            f"(risk={risk}, hash verified, entry point `{entrypoint_arg}` present; "
            "not executed)."
        ),
    }


__all__ = ["dry_run_app_updates", "dry_run_linux_package_updates", "dry_run_procedure"]
