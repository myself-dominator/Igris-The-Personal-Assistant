"""Isolated tests for Windows WinGet and opt-in Linux package update flows."""

from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from igris.functions.command_router import handle_direct_command
from igris.functions.job_runner import JobManager
from igris.functions.script_procedures import ScriptProcedureStore
from igris.server.approval_routes import router as approval_router
from igris.server.tasks_routes import create_tasks_router
from igris.tasks import app_updates
from igris.tasks.app_updates import (
    AppUpdateRunner,
    classify_winget_result,
    parse_app_update_intent,
    run_winget_app_updates,
)
from igris.tasks.linux_package_updates import (
    LINUX_OPT_IN_ENV,
    PACKAGE_MANAGERS,
    check_linux_package_updates,
    classify_linux_package_result,
    dry_run_linux_package_updates,
    is_linux_package_updates_opted_in,
    run_linux_package_updates,
)
from igris.tools.approval_store import STATUS_APPROVED, ApprovalStore


def _forbid_launch(*args, **kwargs):
    raise AssertionError(f"REAL PROCESS LAUNCH FORBIDDEN: args={args!r}")


class TestCrossPlatformAppUpdates(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.approvals = ApprovalStore(self.tmp / "approvals.db")
        self.job_mgr = JobManager(self.tmp / "jobs.db")
        self.proc_store = ScriptProcedureStore(
            self.tmp / "procs.json", default_root=self.tmp, seed_defaults=True
        )
        self.addCleanup(self.approvals.close)
        self.addCleanup(self.job_mgr.close)
        for target in ("subprocess.Popen", "subprocess.run", "os.system"):
            p = patch(target, side_effect=_forbid_launch)
            p.start()
            self.addCleanup(p.stop)
        app_updates._set_last_result({"status": "idle"})
        self.addCleanup(lambda: app_updates._set_last_result({"status": "idle"}))

    def test_winget_partial_failure_receipt_matches_real_code_and_module_error(
        self,
    ) -> None:
        stdout = (
            "Successfully verified installer hash\n"
            "Starting package install...\n"
            "Installer failed with exit code: 0x8007007e : The specified module could "
            "not be found.\n"
        )
        status, title, body, rc = classify_winget_result(-1978335188, stdout, "")
        self.assertEqual(status, "failed")
        self.assertEqual(title, "App updates finished with failures")
        self.assertEqual(rc, -1978335188)
        self.assertIn("0x8A15002C", body)
        self.assertIn("other packages may have updated", body)
        self.assertIn("0x8007007E", body)
        self.assertIn("AppX/runtime", body)

        status2, _, body2, rc2 = classify_winget_result(
            0x8A15002C, "One package failed", ""
        )
        self.assertEqual(status2, "failed")
        self.assertEqual(rc2, 0x8A15002C)
        self.assertIn("0x8A15002C", body2)

    def test_intent_parsing_for_winget_and_linux_variants(self) -> None:
        self.assertEqual(parse_app_update_intent("update winget apps"), "winget")
        self.assertEqual(
            parse_app_update_intent("upgrade all winget packages"), "winget"
        )
        self.assertEqual(parse_app_update_intent("run winget upgrade"), "winget")
        self.assertEqual(
            parse_app_update_intent("Can you run WinGet updates?"), "winget"
        )
        self.assertEqual(
            parse_app_update_intent("check linux package updates"), "linux_check"
        )
        self.assertEqual(
            parse_app_update_intent("check for linux updates?"), "linux_check"
        )
        self.assertEqual(
            parse_app_update_intent("dry run linux package updates"), "linux_dry_run"
        )
        self.assertEqual(
            parse_app_update_intent("simulate linux app updates"), "linux_dry_run"
        )
        self.assertEqual(
            parse_app_update_intent("update linux packages"), "linux_update"
        )
        self.assertEqual(
            parse_app_update_intent("upgrade all linux apps"), "linux_update"
        )

        for rejected in (
            "don't update winget apps",
            "don't update linux packages",
            "how do I update linux packages?",
            "update python packages",
            "update winget apps?",
            "update linux packages?",
        ):
            with self.subTest(rejected=rejected):
                self.assertIsNone(parse_app_update_intent(rejected))

    def test_approval_button_enqueues_single_local_winget_job(self) -> None:
        app = FastAPI()
        app.state.job_manager = self.job_mgr
        app.state.task_approval_store = self.approvals
        app.include_router(approval_router)
        headers = {"X-Igris-Client": "web"}

        with (
            patch("igris.tasks.app_updates._resolve_winget_exe", return_value="winget"),
            patch("igris.tasks.app_updates.get_config_dir", return_value=self.tmp),
            patch(
                "igris.tasks.app_updates._execute_bounded",
                return_value=(0, "", "", False),
            ) as execute,
            TestClient(
                app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000)
            ) as client,
        ):
            pending = run_winget_app_updates(approval_store=self.approvals)
            route = f"/v1/approvals/{pending['approval_id']}/approve"
            forbidden = client.post(
                route, headers={**headers, "Origin": "https://example.invalid"}
            )
            self.assertEqual(forbidden.status_code, 403)
            execute.assert_not_called()

            approved = client.post(route, headers=headers)
            self.assertEqual(approved.status_code, 200, approved.text)
            job_id = approved.json()["job_id"]
            self.assertEqual(client.post(route, headers=headers).status_code, 409)
            deadline = time.monotonic() + 3
            while (
                self.job_mgr.get_job(job_id)["status"] in {"queued", "running"}
                and time.monotonic() < deadline
            ):
                time.sleep(0.01)
            self.assertEqual(self.job_mgr.get_job(job_id)["status"], "completed")
            execute.assert_called_once()

    def test_direct_winget_approval_replay_expiry_and_shared_lock(self) -> None:
        seen: list[list[str]] = []

        def fake_exec(cmd, timeout):
            seen.append(list(cmd))
            return 0, "No available upgrade found.\n", "", False

        # Missing approval queues TIER_HIGH pending action without running WinGet.
        queued = run_winget_app_updates(
            approval_store=self.approvals,
            lock_path=self.tmp / "u.lock",
            exec_fn=fake_exec,
        )
        self.assertEqual(queued["status"], "confirmation_required")
        self.assertFalse(seen)
        aid = queued["approval_id"]
        self.assertEqual(queued["command_preview"][:3], ["winget", "upgrade", "--all"])
        self.assertIn("--silent", queued["command_preview"])
        self.assertIn("--disable-interactivity", queued["command_preview"])

        # Wrong scope (msstore) cannot reuse winget_all approval.
        self.approvals.update_status(aid, STATUS_APPROVED)
        mismatch = run_winget_app_updates(
            source="msstore",
            approval_store=self.approvals,
            approval_id=aid,
            lock_path=self.tmp / "u.lock",
            exec_fn=fake_exec,
        )
        self.assertEqual(mismatch["status"], "approval_denied")
        self.assertFalse(seen)

        # Matching approval runs once; replay is denied.
        ok = run_winget_app_updates(
            approval_store=self.approvals,
            approval_id=aid,
            lock_path=self.tmp / "u.lock",
            exec_fn=fake_exec,
        )
        self.assertEqual(ok["status"], "no_updates")
        self.assertEqual(len(seen), 1)
        replay = run_winget_app_updates(
            approval_store=self.approvals,
            approval_id=aid,
            lock_path=self.tmp / "u.lock",
            exec_fn=fake_exec,
        )
        self.assertEqual(replay["status"], "approval_denied")
        self.assertEqual(len(seen), 1)

        # Expired approval is rejected.
        q2 = run_winget_app_updates(
            approval_store=self.approvals,
            lock_path=self.tmp / "u.lock",
            exec_fn=fake_exec,
        )
        self.approvals.update_status(q2["approval_id"], STATUS_APPROVED)
        past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        self.approvals._conn.execute(
            "UPDATE pending_actions SET expires_at = ? WHERE id = ?",
            (past, q2["approval_id"]),
        )
        self.approvals._conn.commit()
        exp = run_winget_app_updates(
            approval_store=self.approvals,
            approval_id=q2["approval_id"],
            lock_path=self.tmp / "u.lock",
            exec_fn=fake_exec,
        )
        self.assertEqual(exp["status"], "approval_denied")

        # Shared lock blocks concurrent AppUpdateRunner / Linux update.
        entered, release = threading.Event(), threading.Event()

        def slow_exec(cmd, _timeout):
            entered.set()
            release.wait(timeout=5.0)
            return 0, "ok", "", False

        holder: dict[str, dict] = {}
        t = threading.Thread(
            target=lambda: holder.setdefault(
                "w",
                run_winget_app_updates(
                    lock_path=self.tmp / "shared.lock", exec_fn=slow_exec
                ),
            )
        )
        t.start()
        self.assertTrue(entered.wait(timeout=2.0))
        try:
            dup = AppUpdateRunner(
                batch_path=self.tmp / "missing.bat", lock_path=self.tmp / "shared.lock"
            ).run()
            self.assertEqual(dup["status"], "already_running")
        finally:
            release.set()
            t.join(timeout=5.0)
        self.assertEqual(holder["w"]["status"], "completed")

    def test_linux_opt_in_config_and_env(self) -> None:
        cfg = self.tmp / "config.toml"
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(LINUX_OPT_IN_ENV, None)
            self.assertFalse(is_linux_package_updates_opted_in(config_path=cfg))
            cfg.write_text("[tasks]\nlinux_package_updates = true\n", encoding="utf-8")
            self.assertTrue(is_linux_package_updates_opted_in(config_path=cfg))
        with patch.dict(os.environ, {LINUX_OPT_IN_ENV: "0"}):
            self.assertFalse(is_linux_package_updates_opted_in(config_path=cfg))
        with patch.dict(os.environ, {LINUX_OPT_IN_ENV: "1"}):
            cfg.write_text("", encoding="utf-8")
            self.assertTrue(is_linux_package_updates_opted_in(config_path=cfg))

    def test_linux_all_four_package_managers_check_and_dry_run_never_use_sudo(
        self,
    ) -> None:
        cases = (
            (
                "apt-get",
                0,
                "Inst foo [1.0] (1.1)\n1 upgraded, 0 newly installed\n",
                "completed",
                True,
            ),
            ("dnf", 100, "foo.x86_64 1.1 updates\n", "completed", True),
            ("pacman", 1, "", "no_updates", True),
            ("zypper", 0, "No updates found.\n", "no_updates", True),
        )
        for mgr, check_rc, stdout, expected_status, expected_dry_ok in cases:
            with self.subTest(mgr=mgr):
                calls: list[tuple[list[str], dict[str, str]]] = []

                def which(name: str, target=mgr):
                    return f"/usr/bin/{name}" if name == target else None

                def fake_exec(cmd, _timeout, env):
                    calls.append((list(cmd), dict(env)))
                    if mgr == "dnf" and cmd[1] == "upgrade":
                        return 1, "Operation aborted.\n", "", False
                    return check_rc, stdout, "", False

                chk = check_linux_package_updates(which_fn=which, exec_fn=fake_exec)
                self.assertEqual(chk["status"], expected_status)
                self.assertEqual(chk["package_manager"], mgr)
                self.assertNotIn("sudo", calls[0][0][0])
                self.assertEqual(calls[0][1]["PATH"], "/usr/sbin:/usr/bin:/sbin:/bin")
                if mgr == "apt-get":
                    self.assertEqual(calls[0][1]["DEBIAN_FRONTEND"], "noninteractive")

                dry = dry_run_linux_package_updates(which_fn=which, exec_fn=fake_exec)
                self.assertTrue(dry["dry_run"])
                self.assertFalse(dry["modified_real_apps"])
                self.assertEqual(
                    dry["ok"], expected_dry_ok if mgr != "pacman" else False
                )
                self.assertNotIn("sudo", " ".join(dry["command_preview"]))

        missing = check_linux_package_updates(which_fn=lambda _n: None)
        self.assertEqual(missing["status"], "package_manager_missing")

        # Verify classification of reboot-required and root error honestly.
        status, _, body, rc, reboot = classify_linux_package_result(
            PACKAGE_MANAGERS["apt-get"],
            0,
            "1 upgraded\n*** System restart required ***\n",
            "",
            check_reboot_marker=False,
        )
        self.assertEqual((status, rc, reboot), ("completed", 0, True))
        self.assertIn("did not force a reboot", body)
        err_status, _, _, _, _ = classify_linux_package_result(
            PACKAGE_MANAGERS["dnf"],
            1,
            "",
            (
                "Error: This command has to be run with superuser privileges (must be "
                "root)."
            ),
            check_reboot_marker=False,
        )
        self.assertEqual(err_status, "elevation_required")

    def test_linux_update_enforces_opt_in_approval_non_root_and_single_use(
        self,
    ) -> None:
        calls: list[list[str]] = []

        def which(name: str):
            return "/usr/bin/apt-get" if name == "apt-get" else None

        def fake_exec(cmd, _timeout, _env):
            calls.append(list(cmd))
            return 0, "1 upgraded, 0 newly installed\n", "", False

        # 1) Disabled by default (opt-in required).
        off = run_linux_package_updates(
            opt_in=False,
            approval_store=self.approvals,
            which_fn=which,
            is_root_fn=lambda: True,
            exec_fn=fake_exec,
        )
        self.assertEqual(off["status"], "opt_in_required")
        self.assertFalse(calls)

        # 2) Opted in without approval queues TIER_HIGH approval.
        q = run_linux_package_updates(
            opt_in=True,
            approval_store=self.approvals,
            which_fn=which,
            is_root_fn=lambda: False,
            exec_fn=fake_exec,
        )
        self.assertEqual(q["status"], "confirmation_required")
        aid = q["approval_id"]
        self.assertFalse(calls)
        self.assertNotIn("sudo", " ".join(q["command_preview"]))

        # 3) Non-root returns elevation_required WITHOUT burning valid approval.
        self.approvals.update_status(aid, STATUS_APPROVED)
        non_root = run_linux_package_updates(
            opt_in=True,
            approval_store=self.approvals,
            approval_id=aid,
            which_fn=which,
            is_root_fn=lambda: False,
            exec_fn=fake_exec,
        )
        self.assertEqual(non_root["status"], "elevation_required")
        self.assertIn("approval was not consumed", non_root["message"])
        self.assertFalse(calls)

        # 4) Wrong package manager cannot reuse approval.
        wrong_mgr = run_linux_package_updates(
            opt_in=True,
            approval_store=self.approvals,
            approval_id=aid,
            which_fn=lambda n: "/usr/bin/dnf" if n == "dnf" else None,
            is_root_fn=lambda: True,
            exec_fn=fake_exec,
        )
        self.assertEqual(wrong_mgr["status"], "approval_denied")
        self.assertFalse(calls)

        # 5) Root + matching approval executes once, replay denied.
        emitted: list[dict] = []
        ok = run_linux_package_updates(
            opt_in=True,
            approval_store=self.approvals,
            approval_id=aid,
            lock_path=self.tmp / "linux.lock",
            which_fn=which,
            is_root_fn=lambda: True,
            exec_fn=fake_exec,
            publish_fn=lambda **kw: emitted.append(kw) or {"id": "n1"},
        )
        self.assertEqual(ok["status"], "completed")
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(emitted), 1)
        replay = run_linux_package_updates(
            opt_in=True,
            approval_store=self.approvals,
            approval_id=aid,
            lock_path=self.tmp / "linux.lock",
            which_fn=which,
            is_root_fn=lambda: True,
            exec_fn=fake_exec,
        )
        self.assertEqual(replay["status"], "approval_denied")
        self.assertEqual(len(calls), 1)

    def test_command_router_and_api_routes_for_linux_and_winget(self) -> None:
        # Read-only Linux check and dry-run allowed even with allow_mutation=False.
        r_chk = handle_direct_command(
            "check linux package updates",
            procedure_store=self.proc_store,
            job_manager=self.job_mgr,
            allow_mutation=False,
            async_jobs=False,
            linux_check_fn=lambda: {
                "ok": True,
                "status": "no_updates",
                "message": "mock linux clean",
            },
        )
        self.assertTrue(r_chk["handled"])
        self.assertEqual(r_chk["status"], "no_updates")

        r_dry = handle_direct_command(
            "dry run linux package updates",
            procedure_store=self.proc_store,
            job_manager=self.job_mgr,
            allow_mutation=False,
            async_jobs=False,
            linux_dry_run_fn=lambda: {
                "ok": True,
                "status": "dry_run_completed",
                "dry_run": True,
                "message": "mock dry",
            },
        )
        self.assertEqual(r_dry["status"], "dry_run_completed")

        # Mutations blocked when allow_mutation=False.
        for prompt in ("update linux packages", "update winget apps"):
            blocked = handle_direct_command(
                prompt,
                procedure_store=self.proc_store,
                job_manager=self.job_mgr,
                approval_store=self.approvals,
                allow_mutation=False,
                linux_opt_in=True,
            )
            self.assertEqual(blocked["status"], "forbidden", prompt)

        # Opt-in disabled returns opt_in_required without queueing approval or
        # launching.
        r_off = handle_direct_command(
            "update linux packages",
            procedure_store=self.proc_store,
            job_manager=self.job_mgr,
            approval_store=self.approvals,
            linux_opt_in=False,
        )
        self.assertEqual(r_off["status"], "opt_in_required")

        # API route checks: status metadata, untrusted Origin 403, scope=linux dry-run,
        # scope=winget_all approval.
        app = FastAPI()
        app.state.procedure_store = self.proc_store
        app.state.job_manager = self.job_mgr
        app.state.task_approval_store = self.approvals
        app.include_router(create_tasks_router())

        with TestClient(
            app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000)
        ) as client:
            st = client.get("/v1/tasks/app-updates/status")
            self.assertEqual(st.status_code, 200)
            self.assertIn("linux_opt_in", st.json())
            self.assertIn("platform", st.json())

            bad = client.post(
                "/v1/tasks/app-updates/run?scope=linux&dry_run=true",
                headers={"X-Igris-Client": "web", "Origin": "https://evil.example"},
            )
            self.assertEqual(bad.status_code, 403)

            with patch(
                "igris.server.tasks_routes.dry_run_linux_package_updates",
                return_value={
                    "ok": True,
                    "status": "dry_run_completed",
                    "dry_run": True,
                    "modified_real_apps": False,
                    "message": "mock ok",
                },
            ):
                r_ldry = client.post(
                    "/v1/tasks/app-updates/run?scope=linux&dry_run=true",
                    headers={"X-Igris-Client": "web"},
                )
                self.assertEqual(r_ldry.status_code, 200)
                done = self.job_mgr.wait_for_job(r_ldry.json()["job_id"], timeout=5.0)
                assert done is not None
                self.assertEqual(done["status"], "dry_run_completed")

            with patch(
                "igris.tasks.app_updates._resolve_winget_exe", return_value="winget"
            ):
                r_wg = client.post(
                    "/v1/tasks/app-updates/run?scope=winget_all",
                    headers={"X-Igris-Client": "web"},
                )
            self.assertEqual(r_wg.status_code, 200)
            self.assertEqual(r_wg.json()["status"], "confirmation_required")
            self.assertTrue(r_wg.json()["approval_id"])

            r_bad_scope = client.post(
                "/v1/tasks/app-updates/run?scope=arbitrary",
                headers={"X-Igris-Client": "web"},
            )
            self.assertEqual(r_bad_scope.status_code, 400)


if __name__ == "__main__":
    unittest.main()
