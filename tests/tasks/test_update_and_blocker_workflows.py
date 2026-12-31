"Isolated mock tests for app-update routing, website blocking, and script discovery."

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from igris import __build_version__
from igris.functions.command_router import handle_direct_command
from igris.functions.job_runner import JobManager
from igris.functions.script_procedures import ScriptProcedureStore
from igris.functions.web_blocker import (
    MARKER_PREFIX,
    SUPPORTED_SCOPE,
    apply_web_block_change,
    find_web_blocker_scripts,
    list_blocked_domains,
    normalize_block_domain,
    parse_web_block_request,
)
from igris.learning.routing.task_router import classify_task
from igris.server.routes import router as chat_router
from igris.server.tasks_routes import create_tasks_router
from igris.tasks.app_updates import (
    check_app_updates,
    is_app_update_request,
    parse_app_update_intent,
    run_msstore_app_updates,
)
from igris.tasks.local_scripts import DEFAULT_SCRIPTS_ROOT
from igris.tools.approval_store import STATUS_APPROVED, STATUS_DENIED, ApprovalStore


class TestAppUpdateWorkflowsAndRouting(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.proc_store = ScriptProcedureStore(
            self.tmp / "procs.json", seed_defaults=True
        )
        self.approvals = ApprovalStore(self.tmp / "approvals.db")
        self.job_mgr = JobManager(self.tmp / "jobs.db")
        self.addCleanup(self.approvals.close)
        self.addCleanup(self.job_mgr.close)

    def test_app_update_phrasing_variants_and_negations(self) -> None:
        for text in (
            "update all apps",
            "upgrade all my apps",
            "update installed apps",
            "update my installed apps",
            "update all software",
            "update all programs",
            "update all windows apps",
            "update apps",
            "update everything on my laptop",
            "run Multifunction.bat option 2",
            "use Multifunction.bat to update apps",
        ):
            with self.subTest(text=text):
                self.assertEqual(parse_app_update_intent(text), "all")
                self.assertTrue(is_app_update_request(text))

        self.assertEqual(parse_app_update_intent("check for app updates"), "check")
        self.assertEqual(
            parse_app_update_intent("update microsoft store apps"), "msstore"
        )
        self.assertFalse(is_app_update_request("update microsoft store apps"))
        for non_cmd in (
            "don't update all apps",
            "how do I update all apps?",
            "explain Multifunction.bat option 2",
            "update me about Gmail",
        ):
            with self.subTest(non_cmd=non_cmd):
                self.assertIsNone(parse_app_update_intent(non_cmd))

    def test_igris_status_bypasses_package_updates_and_model_calls(self) -> None:
        text = "whats update about igris app?"
        app = FastAPI()
        app.state.procedure_store = self.proc_store
        app.state.job_manager = self.job_mgr
        app.state.task_approval_store = self.approvals
        app.include_router(chat_router)
        app.include_router(create_tasks_router())

        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            direct = client.post("/v1/tasks/scripts/command", json={"text": text})
            self.assertEqual(direct.status_code, 200)
            self.assertEqual(direct.json()["intent"], "igris_update_status")
            self.assertIn(f"Igris build {__build_version__}", direct.json()["reply"])
            self.assertNotIn("job_id", direct.json())

            prompt = {
                "model": "auto",
                "messages": [
                    {"role": "user", "content": "What is new in Android?"},
                    {"role": "assistant", "content": "Which Android release?"},
                    {"role": "user", "content": text},
                ],
            }
            chat = client.post("/v1/chat/completions", json=prompt)
            self.assertEqual(chat.status_code, 200)
            self.assertEqual(
                chat.json()["choices"][0]["message"]["content"], direct.json()["reply"]
            )

            streamed = client.post(
                "/v1/chat/completions", json={**prompt, "stream": True}
            )
            self.assertEqual(streamed.status_code, 200)
            self.assertIn(f"Igris build {__build_version__}", streamed.text)
            self.assertIn("data: [DONE]", streamed.text)

    def test_check_and_msstore_updates_use_scoped_mocked_winget_commands(self) -> None:
        seen_cmds: list[list[str]] = []

        def fake_exec(cmd, timeout):
            seen_cmds.append(list(cmd))
            if "--source" in cmd:
                return 0, "Successfully installed 1 package\n", "", False
            return 0, "Name Id Available\nDemoApp Demo.App 2.0\n", "", False

        chk = check_app_updates(exec_fn=fake_exec)
        self.assertTrue(chk["ok"])
        self.assertEqual(chk["scope"], "winget_check_only")
        self.assertEqual(seen_cmds[0][1], "upgrade")
        self.assertNotIn("--all", seen_cmds[0])
        self.assertIn("no apps were modified", chk["message"].lower())

        store_res = run_msstore_app_updates(exec_fn=fake_exec)
        self.assertTrue(store_res["ok"])
        self.assertEqual(store_res["scope"], "winget_msstore")
        self.assertIn("--source", seen_cmds[1])
        self.assertIn("msstore", seen_cmds[1])
        self.assertIn("--silent", seen_cmds[1])
        self.assertIn("non-winget", store_res["message"].lower())

        # Routed through handle_direct_command cleanly with injected mocks.
        res_chk = handle_direct_command(
            "check for app updates",
            procedure_store=self.proc_store,
            job_manager=self.job_mgr,
            async_jobs=False,
            app_update_check_fn=lambda: chk,
        )
        self.assertTrue(res_chk["handled"])
        self.assertEqual(res_chk["intent"], "app_update_check")

        res_ms = handle_direct_command(
            "update microsoft store apps",
            procedure_store=self.proc_store,
            job_manager=self.job_mgr,
            async_jobs=False,
            msstore_update_fn=lambda **kw: store_res,
        )
        self.assertTrue(res_ms["handled"])
        self.assertEqual(res_ms["intent"], "app_updates_msstore")

    def test_app_update_fails_honestly_when_recipe_disabled_and_never_falls_through(
        self,
    ) -> None:
        empty_store = ScriptProcedureStore(self.tmp / "empty.json", seed_defaults=False)
        for prompt in (
            "update all apps",
            "upgrade all my apps",
            "run Multifunction.bat option 2",
        ):
            res = handle_direct_command(
                prompt,
                procedure_store=empty_store,
                job_manager=self.job_mgr,
                async_jobs=False,
            )
            self.assertTrue(res["handled"])
            self.assertFalse(res["ok"])
            self.assertEqual(res["status"], "unreviewed_recipe")

        # With default store + injected runner, tracks job in JobManager & states scope.
        res_ok = handle_direct_command(
            "upgrade all my apps",
            procedure_store=self.proc_store,
            job_manager=self.job_mgr,
            async_jobs=True,
            app_update_run_fn=lambda **kw: {
                "status": "no_updates",
                "started": True,
                "message": "Up to date.",
            },
        )
        self.assertTrue(res_ok["handled"])
        self.assertIn("WinGet", res_ok["reply"])
        done = self.job_mgr.wait_for_job(res_ok["job_id"], timeout=5.0)
        assert done is not None
        self.assertEqual(done["status"], "no_updates")


class TestWebBlockerWorkflow(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.hosts = self.tmp / "hosts"
        self.hosts.write_text(
            "127.0.0.1\tlocalhost\r\n"
            "127.0.0.1\tlegacy.example\t# CodexSiteBlocker: legacy.example\r\n",
            encoding="ascii",
        )
        self.backups = self.tmp / "hosts-backups"
        self.approvals = ApprovalStore(self.tmp / "approvals.db")
        self.proc_store = ScriptProcedureStore(
            self.tmp / "procs.json", seed_defaults=True
        )
        self.job_mgr = JobManager(self.tmp / "jobs.db")
        self.addCleanup(self.approvals.close)
        self.addCleanup(self.job_mgr.close)
        self.flushed = 0

    def _fake_flush(self):
        self.flushed += 1
        return True, "Mock DNS flushed."

    def test_domain_normalization_and_parsing(self) -> None:
        self.assertEqual(
            normalize_block_domain("https://www.YouTube.com/watch?v=1"), "youtube.com"
        )
        self.assertEqual(
            normalize_block_domain("example.com in hosts file"), "example.com"
        )
        for bad in ("localhost", "127.0.0.1", "192.168.1.1", "intranet", "igris", ""):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                normalize_block_domain(bad)

        self.assertEqual(
            parse_web_block_request("block this website")["action"], "clarify"
        )
        self.assertEqual(
            parse_web_block_request("unblock this website")["action"], "clarify"
        )
        self.assertEqual(
            parse_web_block_request("block youtube.com")["domain"], "youtube.com"
        )
        self.assertEqual(
            parse_web_block_request("use WebBlocker.ps1 to block example.com")[
                "domain"
            ],
            "example.com",
        )
        self.assertEqual(
            parse_web_block_request("block example.com only in chrome")["action"],
            "unsupported_scope",
        )
        for non_cmd in (
            "don't block youtube.com",
            "how do I block a website?",
            'he said "block youtube.com"',
            "explain what WEB Blocking.ps1 does",
        ):
            with self.subTest(non_cmd=non_cmd):
                self.assertIsNone(parse_web_block_request(non_cmd))

    def test_approval_gating_elevation_idempotency_backup_and_unblock(self) -> None:
        before = self.hosts.read_bytes()

        # 1) Missing site asks for domain and scope without modifying hosts.
        clarify = handle_direct_command(
            "block this website",
            procedure_store=self.proc_store,
            approval_store=self.approvals,
            hosts_path=self.hosts,
            backup_dir=self.backups,
        )
        self.assertTrue(clarify["handled"])
        self.assertTrue(clarify["needs_clarification"])
        self.assertIn("domain", clarify["reply"].lower())
        self.assertIn("scope", clarify["reply"].lower())
        self.assertEqual(self.hosts.read_bytes(), before)

        # 2) Explicit domain without approval queues TIER_HIGH approval and writes
        # nothing.
        queued = handle_direct_command(
            "block youtube.com",
            procedure_store=self.proc_store,
            approval_store=self.approvals,
            hosts_path=self.hosts,
            backup_dir=self.backups,
            is_admin_fn=lambda: True,
            dns_flush_fn=self._fake_flush,
        )
        self.assertEqual(queued["status"], "confirmation_required")
        self.assertEqual(self.hosts.read_bytes(), before)
        self.assertEqual(self.flushed, 0)
        aid = queued["approval_id"]

        # 3) Mismatched domain / denied approval cannot modify hosts.
        wrong_domain = apply_web_block_change(
            "block",
            "evil.example",
            approval_id=aid,
            approval_store=self.approvals,
            hosts_path=self.hosts,
            backup_dir=self.backups,
            is_admin_fn=lambda: True,
            dns_flush_fn=self._fake_flush,
        )
        self.assertEqual(wrong_domain["status"], "approval_denied")
        self.assertEqual(self.hosts.read_bytes(), before)

        # 4) Non-elevated process returns elevation_required honestly even after
        # approval.
        self.approvals.update_status(aid, STATUS_APPROVED)
        non_admin = apply_web_block_change(
            "block",
            "youtube.com",
            approval_id=aid,
            approval_store=self.approvals,
            hosts_path=self.hosts,
            backup_dir=self.backups,
            is_admin_fn=lambda: False,
            dns_flush_fn=self._fake_flush,
        )
        self.assertEqual(non_admin["status"], "elevation_required")
        self.assertEqual(self.hosts.read_bytes(), before)

        # 5) Elevated + approved writes backup + exact WEB Blocking.ps1 marker +
        # verifies readback + flushes mock DNS.
        blocked = apply_web_block_change(
            "block",
            "youtube.com",
            approval_id=aid,
            approval_store=self.approvals,
            hosts_path=self.hosts,
            backup_dir=self.backups,
            is_admin_fn=lambda: True,
            dns_flush_fn=self._fake_flush,
        )
        self.assertEqual(blocked["status"], "completed")
        self.assertTrue(blocked["readback_verified"])
        self.assertTrue(Path(blocked["backup_path"]).is_file())
        self.assertIn("youtube.com", list_blocked_domains(self.hosts))
        self.assertIn(MARKER_PREFIX, self.hosts.read_text(encoding="ascii"))
        self.assertEqual(self.flushed, 1)

        # 6) Duplicate block is idempotent (never toggles off!).
        dup_q = apply_web_block_change(
            "block", "youtube.com", approval_store=self.approvals, hosts_path=self.hosts
        )
        self.approvals.update_status(dup_q["approval_id"], STATUS_APPROVED)
        dup_res = apply_web_block_change(
            "block",
            "youtube.com",
            approval_id=dup_q["approval_id"],
            approval_store=self.approvals,
            hosts_path=self.hosts,
            backup_dir=self.backups,
            is_admin_fn=lambda: True,
            dns_flush_fn=self._fake_flush,
        )
        self.assertEqual(dup_res["status"], "already_blocked")
        self.assertIn("youtube.com", list_blocked_domains(self.hosts))

        # 7) Explicit unblock removes both new and legacy markers while preserving
        # localhost.
        ub_q = apply_web_block_change(
            "unblock",
            "legacy.example",
            approval_store=self.approvals,
            hosts_path=self.hosts,
        )
        self.approvals.update_status(ub_q["approval_id"], STATUS_APPROVED)
        ub_res = apply_web_block_change(
            "unblock",
            "legacy.example",
            approval_id=ub_q["approval_id"],
            approval_store=self.approvals,
            hosts_path=self.hosts,
            backup_dir=self.backups,
            is_admin_fn=lambda: True,
            dns_flush_fn=self._fake_flush,
        )
        self.assertEqual(ub_res["status"], "completed")
        self.assertNotIn("legacy.example", list_blocked_domains(self.hosts))
        self.assertIn("youtube.com", list_blocked_domains(self.hosts))
        self.assertIn("localhost", self.hosts.read_text(encoding="ascii"))

    def test_script_discovery_and_task_router_do_not_misroute_to_browser(self) -> None:
        for prompt in (
            "block youtube.com",
            "unblock youtube.com",
            "use WebBlocker.ps1 to block example.com",
            "download this youtube video https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        ):
            self.assertNotEqual(classify_task(prompt)[1], "browser", prompt)

        if DEFAULT_SCRIPTS_ROOT.is_dir():
            wb_scripts = find_web_blocker_scripts(DEFAULT_SCRIPTS_ROOT)
            self.assertTrue(
                any("WEB Blocking.ps1" == s["script_name"] for s in wb_scripts)
            )

            find_wb = handle_direct_command(
                "find a script to block websites",
                procedure_store=self.proc_store,
                scripts_root=DEFAULT_SCRIPTS_ROOT,
            )
            self.assertTrue(find_wb["handled"])
            self.assertEqual(find_wb["status"], "script_matches")
            self.assertIn("WEB Blocking.ps1", find_wb["reply"])

            find_upd = handle_direct_command(
                "which script updates my apps",
                procedure_store=self.proc_store,
                scripts_root=DEFAULT_SCRIPTS_ROOT,
            )
            self.assertTrue(find_upd["handled"])
            self.assertIn("Multifunction.bat", find_upd["reply"])

            unrev_dl = handle_direct_command(
                "download this youtube video https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                procedure_store=self.proc_store,
                scripts_root=DEFAULT_SCRIPTS_ROOT,
            )
            self.assertTrue(unrev_dl["handled"])
            self.assertEqual(unrev_dl["status"], "unreviewed")
            self.assertIn("YT Video Downloader.bat", unrev_dl["reply"])

    def test_web_blocker_api_route_and_chat_interception_never_call_llm(self) -> None:
        app = FastAPI()
        app.state.engine = object()  # Never called when intercepted.
        app.state.agent = None
        app.state.config = type(
            "Cfg",
            (),
            {
                "agent": type("A", (), {"context_from_memory": False})(),
                "security": type("S", (), {"allowed_dirs": [str(self.tmp)]})(),
            },
        )()
        app.state.procedure_store = self.proc_store
        app.state.job_manager = self.job_mgr
        app.state.task_approval_store = self.approvals
        app.include_router(chat_router)
        app.include_router(create_tasks_router())

        with TestClient(
            app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000)
        ) as client:
            r_bad_origin = client.post(
                "/v1/tasks/web-blocker/apply",
                headers={"X-Igris-Client": "web", "Origin": "https://evil.example"},
                json={
                    "action": "block",
                    "domain": "example.com",
                    "scope": SUPPORTED_SCOPE,
                },
            )
            self.assertEqual(r_bad_origin.status_code, 403)

            r_clarify = client.post(
                "/v1/chat/completions",
                json={
                    "model": "qwen3.5:4b",
                    "stream": False,
                    "messages": [{"role": "user", "content": "block this website"}],
                },
            )
            self.assertEqual(r_clarify.status_code, 200)
            self.assertIn(
                "scope", r_clarify.json()["choices"][0]["message"]["content"].lower()
            )

            # Denied approval via API cannot touch system hosts file.
            r_queue = client.post(
                "/v1/tasks/web-blocker/apply",
                headers={"X-Igris-Client": "web"},
                json={
                    "action": "block",
                    "domain": "example.com",
                    "scope": SUPPORTED_SCOPE,
                },
            )
            self.assertEqual(r_queue.status_code, 200)
            aid = r_queue.json()["approval_id"]
            self.approvals.update_status(aid, STATUS_DENIED)
            r_denied = client.post(
                "/v1/tasks/web-blocker/apply",
                headers={"X-Igris-Client": "web"},
                json={
                    "action": "block",
                    "domain": "example.com",
                    "scope": SUPPORTED_SCOPE,
                    "approval_id": aid,
                },
            )
            self.assertEqual(r_denied.status_code, 200)
            self.assertEqual(r_denied.json()["status"], "approval_denied")

            # Read-only mock check via chat endpoint skips LLM.
            with patch(
                "igris.functions.command_router.check_app_updates",
                return_value={
                    "ok": True,
                    "status": "no_updates",
                    "message": "Mock up to date.",
                },
            ):
                r_upd = client.post(
                    "/v1/chat/completions",
                    json={
                        "model": "qwen3.5:4b",
                        "stream": False,
                        "messages": [
                            {"role": "user", "content": "check for app updates"}
                        ],
                    },
                )
                self.assertEqual(r_upd.status_code, 200)
                self.assertIn(
                    "job", r_upd.json()["choices"][0]["message"]["content"].lower()
                )


if __name__ == "__main__":
    unittest.main()
