"""Sync OpenJarvis, ADB, Artemis, and coding-session runs into Automation Workbench."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SRC_ROOT = _REPO_ROOT / "src"
if str(_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(_SRC_ROOT))

from openjarvis.server.workbench_sync import (  # noqa: E402
    record_session_run,
    write_workbench_feed_js,
)


def _run_and_record_frontend_tests() -> None:
    frontend_dir = _REPO_ROOT / "frontend"
    t0 = time.monotonic()
    proc = subprocess.run(
        ["npm", "test"],
        cwd=str(frontend_dir),
        capture_output=True,
        text=True,
        shell=(sys.platform == "win32"),
        check=False,
    )
    elapsed = time.monotonic() - t0
    output = (proc.stdout or "") + "\n" + (proc.stderr or "")
    match_files = re.search(r"Test Files\s+(\d+\s+passed[^\n]*)", output)
    match_tests = re.search(r"Tests\s+(\d+\s+passed[^\n]*)", output)
    summary = " · ".join(
        part for part in (
            match_files.group(1).strip() if match_files else "",
            match_tests.group(1).strip() if match_tests else "",
        ) if part
    ) or f"Exit code {proc.returncode}"
    record_session_run(
        task="Frontend vitest run",
        outcome="Successful" if proc.returncode == 0 else "Failed",
        seconds=f"{elapsed:.2f}",
        project_id="openjarvis",
        inputs="frontend/ (vitest run)",
        steps="npm test",
        notes=summary,
    )


def _run_and_record_python_tests() -> None:
    t0 = time.monotonic()
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q"],
        cwd=str(_REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    elapsed = time.monotonic() - t0
    output = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    last_line = output.splitlines()[-1] if output else f"Exit code {proc.returncode}"
    record_session_run(
        task="Python pytest suite",
        outcome="Successful" if proc.returncode == 0 else "Failed",
        seconds=f"{elapsed:.2f}",
        project_id="python",
        inputs=f"{_REPO_ROOT}",
        steps=f"{Path(sys.executable).name} -m pytest -q",
        notes=last_line[:350],
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Update Automation Workbench feed with OpenJarvis, ADB, Artemis & session runs.",
    )
    parser.add_argument("--task", help="Task name to log in the Workbench run history.")
    parser.add_argument(
        "--outcome",
        default="Successful",
        choices=["Successful", "Failed", "Cancelled"],
        help="Run outcome.",
    )
    parser.add_argument("--seconds", default="", help="Duration in seconds.")
    parser.add_argument(
        "--project",
        default="openjarvis",
        help="Target project ID (openjarvis, python, adb, artemis).",
    )
    parser.add_argument("--inputs", default="", help="Inputs or prompt summary.")
    parser.add_argument("--steps", default="", help="Commands or steps executed.")
    parser.add_argument("--notes", default="", help="Result summary notes.")
    parser.add_argument("--run-id", default=None, help="Optional deterministic run ID.")
    parser.add_argument(
        "--run-frontend-tests",
        action="store_true",
        help="Run frontend vitest suite and record the result.",
    )
    parser.add_argument(
        "--run-python-tests",
        action="store_true",
        help="Run pytest suite and record the result to Python tests.",
    )
    args = parser.parse_args(argv)

    if args.task:
        record_session_run(
            task=args.task,
            outcome=args.outcome,
            seconds=args.seconds,
            inputs=args.inputs,
            steps=args.steps,
            notes=args.notes,
            project_id=args.project,
            run_id=args.run_id,
        )

    if args.run_frontend_tests:
        _run_and_record_frontend_tests()

    if args.run_python_tests:
        _run_and_record_python_tests()

    out_path = write_workbench_feed_js(repo_dir=_REPO_ROOT, source="repo-sync")
    print(f"Synced Workbench feed: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
