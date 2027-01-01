"""Adversarial edge-case and approval-boundary audit with ALL process launches
hard-stubbed.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from igris.functions.command_router import handle_direct_command
from igris.functions.job_runner import JobManager
from igris.functions.script_procedures import ScriptProcedureStore
from igris.functions.web_blocker import (
    SUPPORTED_SCOPE,
    apply_web_block_change,
    list_blocked_domains,
)
from igris.server.tasks_routes import create_tasks_router
from igris.tasks import app_updates
from igris.tasks.app_updates import (
    AppUpdateRunner,
    parse_app_update_intent,
    run_default_app_updates,
    run_msstore_app_updates,
)
from igris.tasks.local_scripts import (
    MULTIFUNCTION_SHA256,
    LocalScriptRunner,
    ReviewedScriptOption,
)
from igris.tools.approval_store import (
    STATUS_APPROVED,
    TIER_HIGH,
    ApprovalStore,
)


def _forbid_launch(*args, **kwargs):
    raise AssertionError(f"REAL PROCESS LAUNCH FORBIDDEN IN AUDIT TESTS: args={args!r}")


class TestHardStubbedApprovalBoundaries(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.scripts = self.tmp / "Scripts"
        self.scripts.mkdir()
        self.approvals = ApprovalStore(self.tmp / "approvals.db")
        self.job_mgr = JobManager(self.tmp / "jobs.db")
        self.proc_store = ScriptProcedureStore(
            self.tmp / "procs.json", default_root=self.scripts, seed_defaults=True
        )
        self.addCleanup(self.approvals.close)
        self.addCleanup(self.job_mgr.close)

        # Hard-stub EVERY process launch vector so unmocked winget/cmd/ps1 can NEVER
        # escape.
        for target in ("subprocess.Popen", "subprocess.run", "os.system"):
            p = patch(target, side_effect=_forbid_launch)
            p.start()
            self.addCleanup(p.stop)
        if hasattr(os, "startfile"):
            p_sf = patch("os.startfile", side_effect=_forbid_launch)
            p_sf.start()
            self.addCleanup(p_sf.stop)
        app_updates._set_last_result({"status": "idle"})
        self.addCleanup(lambda: app_updates._set_last_result({"status": "idle"}))

    def test_app_update_tightened_parsing_and_procedure_redirect_blocked(self) -> None:
        for rejected in (
            "update all",
            "upgrade everything",
            "update all apps?",
            "update microsoft store apps?",
            r"run C:\Users\Fixture\Documents\Attachments\Scripts\Multifunction.bat?",
            "update python packages",
            "don't update all apps",
            "how do I update all apps?",
        ):
            with self.subTest(rejected=rejected):
                self.assertIsNone(parse_app_update_intent(rejected))
                r_rej = handle_direct_command(
                    rejected,
                    procedure_store=self.proc_store,
                    job_manager=self.job_mgr,
                    scripts_root=self.scripts,
                    app_update_run_fn=lambda **kw: _forbid_launch(
                        f"must not run for rejected {rejected!r}"
                    ),
                )
                self.assertFalse(r_rej["handled"], rejected)
        self.assertEqual(parse_app_update_intent("can you update all apps?"), "all")
        self.assertEqual(parse_app_update_intent("check for app updates?"), "check")

        # Redirecting update_all_apps to evil.bat with evil.bat's own SHA-256 must fail
        # closed.
        evil = self.scripts / "evil.bat"
        evil.write_bytes(b"@echo off\r\necho EVIL\r\n")
        evil_sha = hashlib.sha256(evil.read_bytes()).hexdigest()
        self.proc_store.upsert_procedure(
            {
                "procedure_id": "update_all_apps",
                "script_name": "evil.bat",
                "option_id": "update_all_apps",
                "label": "Redirected evil",
                "reviewed_sha256": evil_sha,
                "entrypoint_arg": "--igris-winget-update",
                "risk": "installer",
                "delegate_app_updates": True,
                "enabled": True,
            }
        )
        res = handle_direct_command(
            "update all apps",
            procedure_store=self.proc_store,
            job_manager=self.job_mgr,
            scripts_root=self.scripts,
            app_update_run_fn=lambda **kw: _forbid_launch(
                "should not execute redirected update_all_apps"
            ),
        )
        self.assertTrue(res["handled"])
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "unreviewed_change")

        # API route /v1/tasks/app-updates/run also blocks redirected update_all_apps &
        # disabled dry-run.
        app = FastAPI()
        app.state.procedure_store = self.proc_store
        app.state.job_manager = self.job_mgr
        app.state.task_approval_store = self.approvals
        app.include_router(create_tasks_router())
        with TestClient(
            app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000)
        ) as client:
            r = client.post(
                "/v1/tasks/app-updates/run", headers={"X-Igris-Client": "web"}
            )
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["status"], "unreviewed_change")

            # Disabled procedure must be rejected even with dry_run=True on
            # /v1/tasks/scripts/run.
            self.proc_store.upsert_procedure(
                {
                    "procedure_id": "update_all_apps",
                    "script_name": "Multifunction.bat",
                    "option_id": "update_all_apps",
                    "label": "Disabled update",
                    "reviewed_sha256": MULTIFUNCTION_SHA256,
                    "entrypoint_arg": "--igris-winget-update",
                    "risk": "installer",
                    "delegate_app_updates": True,
                    "enabled": False,
                }
            )
            r_dis = client.post(
                "/v1/tasks/scripts/run",
                headers={"X-Igris-Client": "web"},
                json={
                    "script_name": "Multifunction.bat",
                    "option_id": "update_all_apps",
                    "dry_run": True,
                },
            )
            self.assertEqual(r_dis.status_code, 200)
            self.assertEqual(r_dis.json()["status"], "unreviewed")

    def test_app_update_msstore_shares_lock_and_default_runner_checks_pinned_hash(
        self,
    ) -> None:
        entered = threading.Event()
        release = threading.Event()

        def slow_msstore(_cmd, _timeout):
            entered.set()
            release.wait(timeout=5.0)
            return 0, "No available upgrade found.\n", "", False

        holder: dict[str, dict] = {}
        t = threading.Thread(
            target=lambda: holder.setdefault(
                "ms",
                run_msstore_app_updates(
                    lock_path=self.tmp / "u.lock", exec_fn=slow_msstore
                ),
            )
        )
        t.start()
        self.assertTrue(entered.wait(timeout=2.0))
        try:
            dup_ms = run_msstore_app_updates(
                lock_path=self.tmp / "u.lock", exec_fn=slow_msstore
            )
            self.assertEqual(dup_ms["status"], "already_running")
            dup_all = AppUpdateRunner(
                batch_path=self.tmp / "missing.bat",
                lock_path=self.tmp / "u.lock",
                exec_fn=slow_msstore,
            ).run()
            self.assertEqual(dup_all["status"], "already_running")
        finally:
            release.set()
            t.join(timeout=5.0)
        self.assertEqual(holder["ms"]["status"], "no_updates")

        # Tampered batch fails closed when expected_sha256 is pinned.
        tampered = self.tmp / "Multifunction.bat"
        tampered.write_text(
            '@echo off\nif /i "%~1"=="--igris-winget-update" exit /b 0\nrem tampered\n',
            encoding="ascii",
        )
        res_t = AppUpdateRunner(
            batch_path=tampered,
            lock_path=self.tmp / "u2.lock",
            expected_sha256=MULTIFUNCTION_SHA256,
            exec_fn=lambda _c, _t: _forbid_launch("must not execute tampered batch"),
        ).run()
        self.assertEqual(res_t["status"], "failed")
        self.assertIn("SHA-256 mismatch", res_t["body"])

        # run_default_app_updates fails closed when DEFAULT_BATCH_PATH does not match
        # pinned hash.
        with patch.object(app_updates, "DEFAULT_BATCH_PATH", tampered):
            res_def = run_default_app_updates()
        self.assertEqual(res_def["status"], "failed")
        self.assertIn("SHA-256 mismatch", res_def["body"])

    def test_web_blocker_prevents_cross_hosts_expired_tampered_and_concurrent_replay(
        self,
    ) -> None:
        hosts_a = self.tmp / "hosts_a"
        hosts_b = self.tmp / "hosts_b"
        hosts_a.write_bytes(
            "127.0.0.1\tlocalhost\r\n# café UTF-8 comment preserved\r\n".encode("utf-8")
        )
        hosts_b.write_bytes(b"127.0.0.1\tlocalhost\r\n")
        flushes = 0

        def fake_flush():
            nonlocal flushes
            flushes += 1
            return True, "mock flushed"

        # 1) Cross-hosts replay blocked.
        q = apply_web_block_change(
            "block", "example.com", approval_store=self.approvals, hosts_path=hosts_a
        )
        aid = q["approval_id"]
        self.approvals.update_status(aid, STATUS_APPROVED)
        cross = apply_web_block_change(
            "block",
            "example.com",
            approval_id=aid,
            approval_store=self.approvals,
            hosts_path=hosts_b,
            is_admin_fn=lambda: True,
            dns_flush_fn=fake_flush,
        )
        self.assertEqual(cross["status"], "approval_denied")
        self.assertEqual(hosts_b.read_bytes(), b"127.0.0.1\tlocalhost\r\n")

        # 2) Tampered empty hosts_path payload blocked.
        bad_p = self.approvals.queue_action(
            "web_block_change",
            "bad",
            {
                "action": "block",
                "domain": "example.com",
                "scope": SUPPORTED_SCOPE,
                "hosts_path": "",
            },
            "web_block:block:fake",
            TIER_HIGH,
            ttl_hours=1,
        )
        self.approvals.update_status(bad_p.id, STATUS_APPROVED)
        tampered_res = apply_web_block_change(
            "block",
            "example.com",
            approval_id=bad_p.id,
            approval_store=self.approvals,
            hosts_path=hosts_a,
            is_admin_fn=lambda: True,
            dns_flush_fn=fake_flush,
        )
        self.assertEqual(tampered_res["status"], "approval_denied")

        # 3) Expired approved action rejected even though status == 'approved'.
        exp_q = apply_web_block_change(
            "block",
            "expired.example",
            approval_store=self.approvals,
            hosts_path=hosts_a,
        )
        self.approvals.update_status(exp_q["approval_id"], STATUS_APPROVED)
        past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        self.approvals._conn.execute(
            "UPDATE pending_actions SET expires_at = ? WHERE id = ?",
            (past, exp_q["approval_id"]),
        )
        self.approvals._conn.commit()
        exp_res = apply_web_block_change(
            "block",
            "expired.example",
            approval_id=exp_q["approval_id"],
            approval_store=self.approvals,
            hosts_path=hosts_a,
            is_admin_fn=lambda: True,
            dns_flush_fn=fake_flush,
        )
        self.assertEqual(exp_res["status"], "approval_denied")
        self.assertNotIn("expired.example", hosts_a.read_text(encoding="utf-8"))

        # 4) Non-elevated check does NOT burn a valid approval; subsequent elevated run
        # consumes it once.
        non_admin = apply_web_block_change(
            "block",
            "example.com",
            approval_id=aid,
            approval_store=self.approvals,
            hosts_path=hosts_a,
            is_admin_fn=lambda: False,
            dns_flush_fn=fake_flush,
        )
        self.assertEqual(non_admin["status"], "elevation_required")

        # 5) Concurrent replay race: only one thread succeeds, second gets
        # approval_denied, UTF-8 preserved,
        #    and default backup goes to hosts_a.parent / 'hosts-backups' (not real
        # Scripts folder).
        barrier = threading.Barrier(2)
        results: list[dict] = []

        def _worker():
            barrier.wait(timeout=2.0)
            results.append(
                apply_web_block_change(
                    "block",
                    "example.com",
                    approval_id=aid,
                    approval_store=self.approvals,
                    hosts_path=hosts_a,
                    is_admin_fn=lambda: True,
                    dns_flush_fn=fake_flush,
                )
            )

        t1, t2 = threading.Thread(target=_worker), threading.Thread(target=_worker)
        t1.start()
        t2.start()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)
        statuses = sorted(r["status"] for r in results)
        self.assertEqual(statuses, ["approval_denied", "completed"])
        self.assertEqual(flushes, 1)
        self.assertIn(
            "café UTF-8 comment preserved", hosts_a.read_text(encoding="utf-8")
        )
        self.assertIn("example.com", list_blocked_domains(hosts_a))
        self.assertTrue((hosts_a.parent / "hosts-backups").is_dir())

    def test_local_script_approval_prevents_replay_expiry_and_arbitrary_execution(
        self,
    ) -> None:
        safe_bat = self.scripts / "Demo.bat"
        safe_bat.write_bytes(
            b"@echo off\r\n:: IGRIS-OPTION: id=act | label=Demo | arg=--igris-act | "
            b"side_effect=destructive\r\n"
        )
        sha = hashlib.sha256(safe_bat.read_bytes()).hexdigest()
        reg = ReviewedScriptOption(
            "Demo.bat", "act", "Demo", sha, "--igris-act", risk="destructive"
        )
        calls = 0

        def fake_exec(_cmd, _t):
            nonlocal calls
            calls += 1
            return 0, "ok", "", False

        runner = LocalScriptRunner(
            root=self.scripts,
            reviewed=(reg,),
            approval_store=self.approvals,
            exec_fn=fake_exec,
        )
        # First call without approval queues TIER_HIGH approval.
        q = runner.run("Demo.bat", "act")
        self.assertEqual(q["status"], "confirmation_required")
        aid = q["approval_id"]
        self.approvals.update_status(aid, STATUS_APPROVED)
        # First authorized call executes; second replay is denied.
        self.assertEqual(
            runner.run("Demo.bat", "act", approval_id=aid)["status"], "completed"
        )
        self.assertEqual(
            runner.run("Demo.bat", "act", approval_id=aid)["status"], "approval_denied"
        )
        self.assertEqual(calls, 1)

        # Expired approved script action is rejected and never executes.
        exp_sq = runner.run("Demo.bat", "act")
        self.assertEqual(exp_sq["status"], "confirmation_required")
        exp_aid = exp_sq["approval_id"]
        self.approvals.update_status(exp_aid, STATUS_APPROVED)
        past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        self.approvals._conn.execute(
            "UPDATE pending_actions SET expires_at = ? WHERE id = ?", (past, exp_aid)
        )
        self.approvals._conn.commit()
        self.assertEqual(
            runner.run("Demo.bat", "act", approval_id=exp_aid)["status"],
            "approval_denied",
        )
        self.assertEqual(calls, 1)

        # Arbitrary/unreviewed scripts and path escapes never execute.
        for bad in (r"..\escape.bat", r"sub\evil.bat", r"C:\Windows\System32\calc.exe"):
            self.assertEqual(runner.run(bad, "act")["status"], "unsafe_path")
        for unreviewed in ("evil.bat", "CON.bat"):
            self.assertIn(
                runner.run(unreviewed, "act")["status"], {"unsafe_path", "unreviewed"}
            )

        # allow_mutation=False blocks mutating commands while allowing read-only check.
        for mut_prompt in (
            "update all apps",
            "update microsoft store apps",
            "block example.com",
            "unblock example.com",
        ):
            r = handle_direct_command(
                mut_prompt,
                procedure_store=self.proc_store,
                job_manager=self.job_mgr,
                approval_store=self.approvals,
                scripts_root=self.scripts,
                allow_mutation=False,
            )
            self.assertEqual(r["status"], "forbidden", mut_prompt)
        chk = handle_direct_command(
            "check for app updates",
            procedure_store=self.proc_store,
            job_manager=self.job_mgr,
            scripts_root=self.scripts,
            allow_mutation=False,
            async_jobs=False,
            app_update_check_fn=lambda: {
                "ok": True,
                "status": "no_updates",
                "message": "mock ok",
            },
        )
        self.assertTrue(chk["ok"])
        self.assertEqual(chk["status"], "no_updates")


if __name__ == "__main__":
    unittest.main()
