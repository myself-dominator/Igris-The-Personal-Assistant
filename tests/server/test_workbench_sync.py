"Tests for Automation Workbench feed generation, SSE, controls, and multi-project sync."

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from igris.server.workbench_sync import (  # noqa: E402
    build_workbench_feed,
    discover_artemis_state,
    get_or_create_workbench_token,
    load_session_runs,
    parse_adb_devices_output,
    record_session_run,
    render_feed_js,
    workbench_router,
    write_workbench_feed_js,
)
from igris.tools.approval_store import (  # noqa: E402
    STATUS_APPROVED,
    STATUS_DENIED,
    ApprovalStore,
)


def _seed_sqlite_dbs(home: Path) -> None:
    traces_db = home / "traces.db"
    conn = sqlite3.connect(str(traces_db))
    conn.execute(
        "CREATE TABLE traces ("
        "id INTEGER PRIMARY KEY, trace_id TEXT, query TEXT, agent TEXT, model TEXT, "
        "engine TEXT, result TEXT, outcome TEXT, feedback TEXT, started_at REAL, "
        "ended_at REAL, total_tokens INTEGER, total_latency_seconds REAL)"
    )
    conn.execute(
        "INSERT INTO traces VALUES (1, 'tr01', 'Check status', 'orchestrator', "
        "'qwen3', "
        "'local', 'All clear', 'success', NULL, 1797419582.0, 1797419584.0, 120, 2.0)"
    )
    conn.commit()
    conn.close()

    agents_db = home / "agents.db"
    aconn = sqlite3.connect(str(agents_db))
    aconn.execute(
        "CREATE TABLE managed_agents ("
        "id TEXT PRIMARY KEY, name TEXT, agent_type TEXT, status TEXT, "
        "total_runs INTEGER, total_cost REAL, updated_at REAL)"
    )
    aconn.execute(
        "CREATE TABLE agent_tasks ("
        "id TEXT PRIMARY KEY, agent_id TEXT, description TEXT, status TEXT, created_at "
        "REAL)"
    )
    aconn.execute(
        (
            "INSERT INTO managed_agents VALUES ('ag1', 'Browser Operator', "
            "'orchestrator', 'idle', 9, 0.0, 1797419600.0)"
        )
    )
    aconn.execute(
        (
            "INSERT INTO agent_tasks VALUES ('tk1', 'ag1', 'Verify page', 'completed', "
            "1797419610.0)"
        )
    )
    aconn.commit()
    aconn.close()


class TestWorkbenchSync:
    def test_record_and_load_session_runs(self, tmp_path: Path):
        log_path = tmp_path / "runs.json"
        recorded = record_session_run(
            task="Frontend build and vitest",
            outcome="Successful",
            seconds=1.31,
            inputs="SystemPanel.tsx",
            steps="npm run build; npm test",
            notes="28 test files, 169 tests passed",
            run_id="run-1",
            session_log_path=log_path,
        )
        assert recorded["id"] == "run-1"
        assert recorded["seconds"] == "1.31"

        loaded = load_session_runs(log_path)
        assert len(loaded) == 1
        assert loaded[0]["task"] == "Frontend build and vitest"

    def test_parse_adb_devices_and_artemis_discovery(self, tmp_path: Path):
        raw = (
            "List of devices attached\n"
            "192.168.1.25:5555\tdevice product:husky model:Pixel_8 transport_id:2\n"
            "emulator-5554\tunauthorized\n"
        )
        devices = parse_adb_devices_output(raw)
        assert len(devices) == 2
        assert devices[0]["wireless"] is True
        assert devices[0]["model"] == "Pixel 8"
        assert devices[1]["state"] == "unauthorized"

        artemis_dir = tmp_path / ".artemis"
        (artemis_dir / "traces").mkdir(parents=True)
        (artemis_dir / ".artemis_env").write_text("KEY=1\n", encoding="utf-8")
        (artemis_dir / "traces" / "run_42.json").write_text(
            json.dumps({"outcome": "success", "summary": "Verified login flow"}),
            encoding="utf-8",
        )
        artemis = discover_artemis_state(artemis_dir)
        assert artemis["exists"] is True
        assert artemis["env_ready"] is True
        assert len(artemis["runs"]) == 1
        assert artemis["runs"][0]["outcome"] == "Successful"
        assert "Verified login flow" in artemis["runs"][0]["notes"]

    def test_build_workbench_feed_combines_projects_and_approvals(self, tmp_path: Path):
        home = tmp_path / "oj_home"
        home.mkdir()
        _seed_sqlite_dbs(home)

        astore = ApprovalStore(db_path=str(home / "approvals.db"))
        try:
            queued = astore.queue_action(
                action_type="email_send",
                description="Send daily summary",
                payload={"to": "user@example.com"},
                permission_key="email_send:example.com",
                tier="medium",
            )
        finally:
            astore.close()

        artemis_dir = tmp_path / ".artemis"
        artemis_dir.mkdir()
        (artemis_dir / ".artemis_env").write_text("OK=1\n", encoding="utf-8")

        log_path = tmp_path / "runs.json"
        record_session_run(
            task="Add AnalogClock",
            outcome="Successful",
            seconds="1.3",
            project_id="igris",
            run_id="sess-1",
            session_log_path=log_path,
        )
        record_session_run(
            task="Run pytest suite",
            outcome="Successful",
            seconds="2.5",
            project_id="python",
            run_id="py-1",
            session_log_path=log_path,
        )
        record_session_run(
            task="ADB wireless check",
            outcome="Successful",
            project_id="adb",
            run_id="adb-1",
            session_log_path=log_path,
        )

        feed = build_workbench_feed(
            igris_home=home,
            session_log_path=log_path,
            artemis_dir=artemis_dir,
            check_adb=False,
            source="test",
        )
        assert feed["version"] == 1
        by_id = {p["id"]: p for p in feed["projects"]}
        assert {"igris", "python", "adb", "artemis"} <= set(by_id.keys())
        assert len(feed["igris"]["agents"]) == 1
        assert len(feed["igris"]["approvals"]) == 1
        assert feed["igris"]["approvals"][0]["id"] == queued.id

    def test_write_workbench_feed_js_embeds_action_token(self, tmp_path: Path):
        home = tmp_path / "oj_home"
        home.mkdir()
        out_js = tmp_path / "automation-workbench-feed.js"
        log_path = tmp_path / "runs.json"

        written = write_workbench_feed_js(
            feed_path=out_js,
            igris_home=home,
            session_log_path=log_path,
            check_adb=False,
            source="unit-test",
            push_stream=False,
        )
        text = written.read_text(encoding="utf-8")
        assert "window.__WORKBENCH_ACTION_TOKEN__" in text
        assert "window.__WORKBENCH_FEED__" in text
        assert "__applyWorkbenchFeed" in text

    def test_workbench_routes_cors_and_two_way_actions(
        self, tmp_path: Path, monkeypatch
    ):
        home = tmp_path / "oj_home"
        home.mkdir()
        _seed_sqlite_dbs(home)
        astore = ApprovalStore(db_path=str(home / "approvals.db"))
        try:
            queued = astore.queue_action(
                action_type="file_delete",
                description="Clean temp file",
                payload={},
                permission_key="file_delete:tmp",
                tier="high",
            )
        finally:
            astore.close()

        monkeypatch.setenv("IGRIS_HOME", str(home))
        monkeypatch.setenv("IGRIS_WORKBENCH_SESSION_LOG", str(tmp_path / "runs.json"))
        monkeypatch.setenv("IGRIS_WORKBENCH_HTML", str(tmp_path / "missing.html"))
        token = get_or_create_workbench_token(home)

        app = FastAPI()
        app.state = SimpleNamespace()
        app.include_router(workbench_router)
        app.add_middleware(
            CORSMiddleware,
            allow_origins=["http://localhost:5173"],
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
        client = TestClient(app)

        # GET feed with file:// Origin: null succeeds with Origin: null CORS header and
        # no token leak
        res_json = client.get("/v1/workbench/feed", headers={"Origin": "null"})
        assert res_json.status_code == 200
        assert res_json.headers.get("access-control-allow-origin") == "null"
        assert "actionToken" not in res_json.text

        # GET SSE stream emits initial feed event with Origin: null CORS header
        res_sse = client.get(
            "/v1/workbench/stream?once=true", headers={"Origin": "null"}
        )
        assert res_sse.status_code == 200
        assert res_sse.headers.get("access-control-allow-origin") == "null"
        assert "text/event-stream" in res_sse.headers.get("content-type", "")
        assert "event: feed\n" in res_sse.text

        # POST sync without token is rejected
        res_denied = client.post(
            "/v1/workbench/sync",
            headers={"Origin": "null", "Content-Type": "text/plain"},
            content=json.dumps({"token": "wrong"}),
        )
        assert res_denied.status_code == 403

        # POST sync with valid local token succeeds
        res_sync = client.post(
            "/v1/workbench/sync",
            headers={"Origin": "null", "Content-Type": "text/plain"},
            content=json.dumps({"token": token}),
        )
        assert res_sync.status_code == 200
        assert res_sync.json()["ok"] is True

        # POST approval approve updates ApprovalStore
        res_approve = client.post(
            f"/v1/workbench/approvals/{queued.id}/approve",
            headers={"Origin": "null", "Content-Type": "text/plain"},
            content=json.dumps({"token": token}),
        )
        assert res_approve.status_code == 200
        assert res_approve.json()["status"] == STATUS_APPROVED

        # Verify persisted status
        verify_store = ApprovalStore(db_path=str(home / "approvals.db"))
        try:
            assert verify_store.get_action(queued.id).status == STATUS_APPROVED
            verify_store.update_status(queued.id, STATUS_DENIED)
            assert verify_store.get_action(queued.id).status == STATUS_DENIED
        finally:
            verify_store.close()

    def test_render_feed_js_uses_custom_globals(self):
        script = render_feed_js(
            {"version": 1, "projects": []},
            global_name="__CUSTOM__",
            callback="__cb",
        )
        assert "window.__CUSTOM__ = " in script
        assert "window.__cb(window.__CUSTOM__);" in script
