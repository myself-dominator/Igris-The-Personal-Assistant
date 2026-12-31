"""Tests for igris.functions modular units, Rust policy bridge, detached jobs,
and chat interception.
"""

from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from igris.functions import (
    IGRIS_AUMID,
    JobManager,
    ScriptProcedureStore,
    classify_igris_command,
    clear_toast_dedup_cache,
    create_file_exact,
    dry_run_app_updates,
    dry_run_procedure,
    edit_file_exact,
    handle_direct_command,
    rust_backend_active,
    send_native_toast,
    sha256_bytes_hex,
    validate_script_entrypoint_arg,
    validate_script_filename,
    validate_script_param_value,
)
from igris.server.routes import router as chat_router
from igris.server.tasks_routes import create_tasks_router
from igris.tasks.app_updates import DEFAULT_BATCH_PATH
from igris.tasks.local_scripts import (
    MULTIFUNCTION_SHA256,
    WEB_BLOCKING_LIST_FLAG,
    WEB_BLOCKING_SHA256,
)
from igris.tasks.personal_service import PersonalService
from igris.tasks.store import TaskStore
from igris.tools.approval_store import ApprovalStore


class TestRustBridgeAndProcedures(unittest.TestCase):
    def test_rust_policy_bridge_validators_and_classifier(self) -> None:
        self.assertTrue(validate_script_filename("Multifunction.bat"))
        self.assertTrue(validate_script_filename("WEB Blocking.ps1"))
        self.assertFalse(validate_script_filename("../escape.bat"))
        self.assertFalse(validate_script_filename("CON.bat"))
        self.assertTrue(validate_script_entrypoint_arg("--igris-list-blocked"))
        self.assertFalse(validate_script_entrypoint_arg("--delete-all"))
        self.assertTrue(validate_script_param_value("https://example.test/item"))
        self.assertFalse(validate_script_param_value("x & whoami"))
        self.assertEqual(
            sha256_bytes_hex(b"abc"),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
        )
        self.assertEqual(classify_igris_command("list my scripts"), "list_scripts")
        self.assertEqual(
            classify_igris_command("list my procedures"), "list_procedures"
        )
        self.assertEqual(
            classify_igris_command("show blocked websites"), "show_blocked"
        )
        self.assertEqual(
            classify_igris_command("dry run update all apps"), "dry_run_app_updates"
        )
        self.assertEqual(classify_igris_command("list jobs"), "job_list")
        self.assertEqual(
            classify_igris_command('create empty file "C:\\Temp\\empty.txt"'),
            "file_create",
        )
        self.assertEqual(
            classify_igris_command('create file "C:\\Temp\\empty.txt"'), "file_create"
        )
        self.assertEqual(
            classify_igris_command("Don't run update all apps"), "blocked_or_negated"
        )
        # Report whether native Rust wheel is active (rebuilt before live reload).
        self.assertIsInstance(rust_backend_active(), bool)

    def test_editable_procedure_store_validation_and_byte_recheck(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            scripts = tmp / "Scripts"
            scripts.mkdir()
            sample = scripts / "hello.ps1"
            sample.write_text(
                (
                    "# IGRIS-OPTION: id=say_hi | label=Say hi | arg=--igris-hi | "
                    "side_effect=safe\n"
                ),
                encoding="utf-8",
            )
            sha = sha256_bytes_hex(sample.read_bytes())

            store = ScriptProcedureStore(
                tmp / "script_procedures.json",
                default_root=scripts,
                seed_defaults=False,
            )
            created = store.upsert_procedure(
                {
                    "procedure_id": "say_hi",
                    "script_name": "hello.ps1",
                    "option_id": "say_hi",
                    "label": "Say hi",
                    "reviewed_sha256": sha,
                    "entrypoint_arg": "--igris-hi",
                    "risk": "safe",
                    "aliases": ["say hi"],
                }
            )
            self.assertTrue(store.verify_procedure_bytes(created)["ok"])

            # Mutating the script breaks verification until re-reviewed.
            sample.write_text("# modified\n", encoding="utf-8")
            check = store.verify_procedure_bytes(created)
            self.assertFalse(check["ok"])
            self.assertEqual(check["reason"], "unreviewed_change")

            # Invalid filename / flag / wrong allowed_root are rejected.
            with self.assertRaises(ValueError):
                store.upsert_procedure(
                    {**created.to_dict(), "script_name": "../bad.ps1"}
                )
            with self.assertRaises(ValueError):
                store.upsert_procedure(
                    {**created.to_dict(), "entrypoint_arg": "--force"}
                )
            with self.assertRaises(ValueError):
                store.upsert_procedure({**created.to_dict(), "allowed_root": str(tmp)})

            self.assertTrue(store.delete_procedure("say_hi"))
            self.assertIsNone(store.get_procedure("say_hi"))


class TestExactFileOperations(unittest.TestCase):
    def test_create_no_overwrite_edit_readback_and_policy_blocks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "demo.txt"
            res = create_file_exact(
                str(target), "line1\r\nline2\r\n", allowed_dirs=[str(root)]
            )
            self.assertTrue(res["ok"])
            self.assertTrue(res["readback_verified"])

            # Never overwrite existing files.
            dup = create_file_exact(str(target), "other", allowed_dirs=[str(root)])
            self.assertFalse(dup["ok"])
            self.assertEqual(dup["status"], "already_exists")

            # Preserve BOM + CRLF on precise replace / add_line / remove_line with
            # readback.
            bom_file = root / "bom.txt"
            bom_file.write_bytes(b"\xef\xbb\xbfalpha\r\nbeta\r\n")
            r_add = edit_file_exact(
                str(bom_file), action="add_line", line="gamma", allowed_dirs=[str(root)]
            )
            self.assertTrue(r_add["ok"])
            self.assertTrue(r_add["bom_preserved"])
            self.assertTrue(r_add["readback_verified"])
            self.assertEqual(
                bom_file.read_bytes(), b"\xef\xbb\xbfalpha\r\nbeta\r\ngamma\r\n"
            )

            r_rep = edit_file_exact(
                str(bom_file),
                action="replace",
                old_text="beta",
                new_text="BETA",
                allowed_dirs=[str(root)],
            )
            self.assertTrue(r_rep["ok"])
            self.assertTrue(r_rep["readback_verified"])

            r_rem = edit_file_exact(
                str(bom_file),
                action="remove_line",
                line="BETA",
                allowed_dirs=[str(root)],
            )
            self.assertTrue(r_rem["ok"])
            self.assertEqual(bom_file.read_bytes(), b"\xef\xbb\xbfalpha\r\ngamma\r\n")

            # Sensitive, relative, and outside-root paths are blocked.
            self.assertEqual(
                create_file_exact(
                    str(root / ".env"), "SECRET=1", allowed_dirs=[str(root)]
                )["status"],
                "sensitive_file",
            )
            self.assertEqual(
                create_file_exact("relative.txt", "x", allowed_dirs=[str(root)])[
                    "status"
                ],
                "ambiguous_path",
            )
            with tempfile.TemporaryDirectory() as other:
                self.assertEqual(
                    create_file_exact(
                        str(Path(other) / "out.txt"), "x", allowed_dirs=[str(root)]
                    )["status"],
                    "outside_allowed_dirs",
                )


class TestDryRunsAndNativeToast(unittest.TestCase):
    def test_app_updates_dry_run_and_web_blocking_fixture_dry_run(self) -> None:
        if DEFAULT_BATCH_PATH.is_file():
            res = dry_run_app_updates(
                batch_path=DEFAULT_BATCH_PATH, expected_sha256=MULTIFUNCTION_SHA256
            )
            self.assertTrue(res["dry_run"])
            self.assertFalse(res["modified_real_apps"])
            self.assertEqual(res["status"], "dry_run_completed")
            self.assertTrue(res["silent_flag_verified"])
            self.assertTrue(res["path_isolated_to_system32"])
            self.assertIn("fake WinGet", res["message"])

            # Absent / invalid / changed hashes must be rejected (never bypassed).
            self.assertEqual(
                dry_run_app_updates(batch_path=DEFAULT_BATCH_PATH, expected_sha256="")[
                    "status"
                ],
                "unreviewed_recipe",
            )
            self.assertEqual(
                dry_run_app_updates(
                    batch_path=DEFAULT_BATCH_PATH, expected_sha256="0" * 64
                )["status"],
                "unreviewed_change",
            )

        wb_path = DEFAULT_BATCH_PATH.parent / "WEB Blocking.ps1"
        if wb_path.is_file():
            res_wb = dry_run_procedure(
                script_name="WEB Blocking.ps1",
                option_id="show_blocked_urls",
                entrypoint_arg=WEB_BLOCKING_LIST_FLAG,
                reviewed_sha256=WEB_BLOCKING_SHA256,
                risk="safe",
                root=DEFAULT_BATCH_PATH.parent,
                fixture_hosts_content=(
                    "127.0.0.1 alpha.invalid # Web Handler by IGRIS: alpha.invalid\n"
                ),
            )
            self.assertEqual(res_wb["status"], "dry_run_completed")
            self.assertIn("alpha.invalid", res_wb["output"])

    def test_native_toast_uses_igris_aumid_dedups_and_honors_dnd(self) -> None:
        clear_toast_dedup_cache()
        fake_proc = type(
            "Proc",
            (),
            {"returncode": 0, "stdout": "SETTING=DisabledForApplication", "stderr": ""},
        )()
        with (
            patch("igris.functions.windows_toast.sys.platform", "win32"),
            patch(
                "igris.functions.windows_toast.ensure_desktop_app_identity",
                return_value={"registered": True},
            ),
            patch(
                "igris.functions.windows_toast.query_user_notification_state",
                return_value={
                    "code": 5,
                    "name": "QUNS_ACCEPTS_NOTIFICATIONS",
                    "dnd_active": False,
                },
            ),
            patch(
                "igris.functions.windows_toast.subprocess.run", return_value=fake_proc
            ) as run_mock,
        ):
            r1 = send_native_toast("Title", "Body", dedup_key="evt-1")
            r2 = send_native_toast("Title", "Body", dedup_key="evt-1")
            self.assertEqual(r1["status"], "blocked_by_windows_setting")
            self.assertEqual(r1["aumid"], IGRIS_AUMID)
            self.assertEqual(r2["status"], "suppressed_duplicate")
            self.assertIn(IGRIS_AUMID, run_mock.call_args[0][0][-1])
            self.assertNotIn(
                "Windows.SystemToast.StartupApp", run_mock.call_args[0][0][-1]
            )

        with (
            patch("igris.functions.windows_toast.sys.platform", "win32"),
            patch(
                "igris.functions.windows_toast.ensure_desktop_app_identity",
                return_value={"registered": True},
            ),
            patch(
                "igris.functions.windows_toast.query_user_notification_state",
                return_value={"code": 6, "name": "QUNS_QUIET_TIME", "dnd_active": True},
            ),
            patch("igris.functions.windows_toast.subprocess.run") as run_mock,
        ):
            r_dnd = send_native_toast("Title", "Body", dedup_key="evt-dnd")
            self.assertEqual(r_dnd["status"], "suppressed_dnd")
            run_mock.assert_not_called()


class TestDetachedJobsAndChatInterception(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.task_store = TaskStore(self.tmp / "tasks.db")
        self.approvals = ApprovalStore(self.tmp / "approvals.db")
        self.addCleanup(self.task_store.close)
        self.addCleanup(self.approvals.close)
        self.notifications: list[dict] = []
        self.svc = PersonalService(
            task_store=self.task_store,
            approval_store=self.approvals,
            toast_fn=lambda t, b: {"enabled": True, "status": "delivered_native"},
            email_fetcher=lambda: ([], "gmail"),
            calendar_fetcher=lambda: ([], None),
        )
        self.proc_store = ScriptProcedureStore(
            self.tmp / "script_procedures.json", seed_defaults=True
        )
        self.job_mgr = JobManager(
            self.tmp / "jobs.db",
            notify_fn=lambda **kw: self.svc.publish_script_result_notification(**kw),
        )
        self.addCleanup(self.job_mgr.close)

    def test_job_completes_after_client_disconnect_and_cancels_cleanly(self) -> None:
        release = threading.Event()
        job = self.job_mgr.submit_job(
            kind="fixture",
            title="Fixture slow job",
            side_effect="safe",
            work_fn=lambda cancel: (
                release.wait(2.0),
                {"status": "completed", "message": "done after disconnect"},
            )[1],
        )
        self.assertEqual(job["status"], "queued")
        # Simulate client disconnecting immediately before completion.
        release.set()
        finished = self.job_mgr.wait_for_job(job["id"], timeout=5.0)
        assert finished is not None
        self.assertEqual(finished["status"], "completed")
        self.assertIn("done after disconnect", finished["message"])
        self.assertIsNotNone(finished["notification_id"])

        # Explicit cancellation stops a waiting fixture job.
        gate = threading.Event()
        c_job = self.job_mgr.submit_job(
            kind="fixture",
            title="Fixture cancellable job",
            side_effect="safe",
            work_fn=lambda cancel: (
                cancel.wait(2.0),
                {"status": "cancelled" if cancel.is_set() else "completed"},
            )[1],
        )
        time.sleep(0.05)
        cancel_res = self.job_mgr.cancel_job(c_job["id"])
        self.assertTrue(cancel_res["ok"])
        self.assertEqual(cancel_res["status"], "cancelled")
        gate.set()

    def test_blocked_ok_false_dry_run_failed_and_unknown_statuses_surface_as_failed(
        self,
    ) -> None:
        cases = [
            {"ok": False, "status": "outside_allowed_dirs", "message": "blocked"},
            {"ok": False, "status": "completed", "message": "contradictory flag"},
            {"status": "dry_run_failed", "message": "shim exited 2"},
            {"status": "unreviewed_recipe", "message": "missing hash"},
            {"status": "mystery_unknown_status", "message": "unknown"},
            {},
        ]
        for idx, payload in enumerate(cases):
            job = self.job_mgr.submit_job(
                kind="fixture",
                title=f"Fail case {idx}",
                side_effect="safe",
                work_fn=lambda _cancel, p=payload: p,
            )
            done = self.job_mgr.wait_for_job(job["id"], timeout=5.0)
            assert done is not None
            self.assertEqual(
                done["status"], "failed", f"Expected failed for {payload}, got {done}"
            )
            self.assertTrue(done["error"])

    def test_absent_procedure_rejects_dry_run_and_empty_create_file_works(self) -> None:
        empty_store = ScriptProcedureStore(
            self.tmp / "empty_procs.json", seed_defaults=False
        )
        res = handle_direct_command(
            "dry run update all apps",
            procedure_store=empty_store,
            job_manager=self.job_mgr,
            async_jobs=False,
        )
        self.assertTrue(res["handled"])
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "unreviewed_recipe")

        empty_file = self.tmp / "zero.txt"
        r_empty = handle_direct_command(
            f'create empty file "{empty_file}"',
            procedure_store=empty_store,
            job_manager=self.job_mgr,
            allowed_dirs=[str(self.tmp)],
            async_jobs=False,
        )
        self.assertTrue(r_empty["ok"])
        self.assertEqual(empty_file.read_bytes(), b"")

        empty_file2 = self.tmp / "zero2.txt"
        r_empty2 = handle_direct_command(
            f'create file "{empty_file2}"',
            procedure_store=empty_store,
            job_manager=self.job_mgr,
            allowed_dirs=[str(self.tmp)],
            async_jobs=False,
        )
        self.assertTrue(r_empty2["ok"])
        self.assertEqual(empty_file2.read_bytes(), b"")

    def test_restart_recovery_marks_in_flight_jobs_interrupted_without_retry(
        self,
    ) -> None:
        db = self.tmp / "restart_jobs.db"
        mgr1 = JobManager(db)
        with mgr1._lock:
            mgr1._conn.execute(
                """
                INSERT INTO background_jobs (id, kind, title, status, side_effect,
                    payload_json, message, created_at, updated_at)
                VALUES ('run1', 'script_run', 'Risky op', 'running', 'installer', '{}',
                    'running', '2026-12-29T00:00:00Z', '2026-12-29T00:00:00Z')
                """
            )
            mgr1._conn.commit()
        mgr1.close()

        mgr2 = JobManager(db)
        self.addCleanup(mgr2.close)
        recovered = mgr2.get_job("run1")
        assert recovered is not None
        self.assertEqual(recovered["status"], "interrupted_uncertain")
        self.assertIn("not retried automatically", recovered["message"])

    def test_chat_completions_intercepts_scripts_dry_run_and_file_jobs_without_llm(
        self,
    ) -> None:
        app = FastAPI()
        app.state.engine = object()  # Never called when intercepted!
        app.state.agent = None
        app.state.config = type(
            "Cfg",
            (),
            {
                "agent": type("A", (), {"context_from_memory": False})(),
                "security": type("S", (), {"allowed_dirs": [str(self.tmp)]})(),
            },
        )()
        app.state.personal_service = self.svc
        app.state.procedure_store = self.proc_store
        app.state.job_manager = self.job_mgr
        app.include_router(chat_router)
        app.include_router(create_tasks_router())

        with TestClient(
            app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000)
        ) as client:
            r_list = client.post(
                "/v1/chat/completions",
                json={
                    "model": "qwen3.5:4b",
                    "stream": False,
                    "messages": [{"role": "user", "content": "list my scripts"}],
                },
            )
            self.assertEqual(r_list.status_code, 200)
            content = r_list.json()["choices"][0]["message"]["content"]
            self.assertNotIn("only manage reminders", content.lower())

            # Streaming SSE interception
            r_sse = client.post(
                "/v1/chat/completions",
                json={
                    "model": "qwen3.5:4b",
                    "stream": True,
                    "messages": [{"role": "user", "content": "list my procedures"}],
                },
            )
            self.assertEqual(r_sse.status_code, 200)
            self.assertIn("data: [DONE]", r_sse.text)
            self.assertIn("update_all_apps", r_sse.text)

            # Exact-path file create via chat -> accepted as backend job -> client
            # closes -> reopen checks receipt.
            new_file = self.tmp / "chat_created.txt"
            r_create = client.post(
                "/v1/chat/completions",
                json={
                    "model": "qwen3.5:4b",
                    "stream": False,
                    "messages": [
                        {
                            "role": "user",
                            "content": (
                                f'create file "{new_file}" with content "hello igris"'
                            ),
                        }
                    ],
                },
            )
            self.assertEqual(r_create.status_code, 200)
            reply = r_create.json()["choices"][0]["message"]["content"]
            self.assertIn("background job", reply.lower())
            # Wait briefly for detached thread, then query /v1/tasks/jobs in fresh
            # request.
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and not new_file.exists():
                time.sleep(0.05)
            self.assertTrue(new_file.exists())
            self.assertEqual(new_file.read_text(encoding="utf-8"), "hello igris")

            r_jobs = client.get("/v1/tasks/jobs")
            self.assertEqual(r_jobs.status_code, 200)
            self.assertTrue(
                any(j["status"] == "completed" for j in r_jobs.json()["jobs"])
            )

    def test_cancel_job_emits_single_event_and_suppresses_post_cancel(
        self,
    ) -> None:
        events: list[tuple[str, str]] = []
        notifs: list[dict] = []
        jm = JobManager(
            self.tmp / "cancel_race.db",
            broadcast_fn=lambda ev, p: events.append((p["id"], p["status"])),
            notify_fn=lambda **kw: (notifs.append(kw), {"id": f"n-{len(notifs)}"})[1],
        )
        self.addCleanup(jm.close)

        for should_raise in (False, True):
            events.clear()
            notifs.clear()
            started = threading.Event()
            release = threading.Event()

            def _work(_cancel, fail=should_raise):
                started.set()
                release.wait(timeout=3.0)
                if fail:
                    raise RuntimeError("boom after cancel")
                return {"ok": True, "status": "completed", "message": "late finish"}

            job = jm.submit_job(
                kind="fixture", title="Race job", side_effect="safe", work_fn=_work
            )
            self.assertTrue(started.wait(timeout=2.0))
            res = jm.cancel_job(job["id"])
            self.assertTrue(res["ok"])
            release.set()
            final = jm.wait_for_job(job["id"], timeout=3.0)
            assert final is not None
            self.assertEqual(final["status"], "cancelled")
            self.assertEqual(
                [s for jid, s in events if jid == job["id"] and s == "cancelled"],
                ["cancelled"],
            )
            self.assertEqual(len(notifs), 0)

        jm.close()
        with self.assertRaises(RuntimeError):
            jm.submit_job(
                kind="fixture",
                title="After close",
                work_fn=lambda _c: {"status": "completed"},
            )

    def test_router_skips_script_scan_for_normal_chat_and_other_intents(
        self,
    ) -> None:
        with patch(
            "igris.functions.command_router.discover_scripts", return_value=[]
        ) as scan:
            for prompt in (
                "What is 2 + 2?",
                "Write a Python function to reverse a list",
                "list my procedures",
                "list my jobs",
                f'create file "{self.tmp / "fast_note.txt"}" with content "hi"',
                "show blocked websites",
            ):
                handle_direct_command(
                    prompt,
                    procedure_store=self.proc_store,
                    job_manager=self.job_mgr,
                    allowed_dirs=[str(self.tmp)],
                    async_jobs=False,
                )
            self.assertEqual(scan.call_count, 0)

            res = handle_direct_command(
                "list my scripts",
                procedure_store=self.proc_store,
                job_manager=self.job_mgr,
            )
            self.assertTrue(res["handled"])
            self.assertEqual(scan.call_count, 1)


if __name__ == "__main__":
    unittest.main()
