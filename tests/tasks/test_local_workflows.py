"""Real SQLite, synthetic provider responses and no external writes."""

import json
import threading
from datetime import datetime
from types import SimpleNamespace

import pytest

from igris.connectors.retry import retry_state, sync_delay
from igris.engine.tool_contracts import apply_format, parse_plan, plan_schema
from igris.functions.job_runner import JobManager
from igris.functions.quick_actions import quick_action
from igris.tasks.personal_service import PersonalService
from igris.tasks.store import IST, TaskStore
from igris.tools.approval_store import ApprovalStore


def test_quick_actions_are_local_and_replay_safe(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    try:
        assert "locally" in quick_action("add task private", store, False)
        assert quick_action("don't add task one", store, True) is None
        assert quick_action("explain how to set timer", store, True) is None
        assert "Nothing" in quick_action("add task lab and send mail", store, True)
        assert not store.list_active()
        for _ in range(2):
            assert "Added" in quick_action("Add task Lab", store, True, "receipt")
        assert len(store.list_active()) == 1
        assert "Rescheduled" in quick_action(
            "reschedule task Lab to tomorrow 9 am", store, True
        )
        assert "Timer set" in quick_action("Set a timer for 10 seconds", store, True)
        assert 0 < store.next_reminder_delay(20) <= 10
        assert "Saved" in quick_action("Save note Lab: first", store, True)
        assert "already" in quick_action("Save note lab: second", store, True)
        assert quick_action("Open note LAB", store, True) == "first"
    finally:
        store.close()
    reopened = TaskStore(tmp_path / "tasks.db")
    try:
        quick_action("Add task Lab", reopened, True, "receipt")
        assert len(reopened.list_active()) == 2
        assert reopened.read_note("lab") == "first"
    finally:
        reopened.close()


def test_tool_plan_is_closed_and_uses_requested_schema():
    tools = [
        {
            "function": {
                "name": "read_note",
                "parameters": {
                    "type": "object",
                    "properties": {"title": {"type": "string"}},
                    "required": ["title"],
                },
            }
        }
    ]
    schema = plan_schema(tools)
    payload = {}
    apply_format(payload, {"type": "json_schema", "json_schema": {"schema": schema}})
    assert payload["format"] == schema
    for args in ({}, {"title": 3}, {"title": "X", "approved": True}):
        with pytest.raises(ValueError):
            parse_plan(json.dumps({"tool": "read_note", "args": args}), tools)
    with pytest.raises(ValueError):
        parse_plan('{"tool":"other","args":{}}', tools)
    assert parse_plan('{"answer":"Which note?"}', tools)["content"] == "Which note?"
    plan = parse_plan('{"tool":"read_note","args":{"title":"Lab"}}', tools)
    assert plan["tool_calls"][0]["function"]["arguments"] == {"title": "Lab"}


def test_sync_respects_provider_retry_window():
    exc = RuntimeError("quota")
    exc.response = SimpleNamespace(status_code=429, headers={"Retry-After": "180"})
    assert sync_delay(exc, 1) == 180
    assert sync_delay(RuntimeError("invalid_grant"), 1) is None
    assert sync_delay(TimeoutError(), 5) >= 60


def test_retry_survives_restart_without_retaining_error_text(tmp_path):
    path = tmp_path / "sync_state.db"
    state = {"failures": 2, "retry_after": 2000000000, "error": "private details"}
    retry_state("gmail", state, path=path)
    assert retry_state("gmail", path=path)["next_poll"] == 2000000000
    assert retry_state("gcalendar", path=path) == {}
    assert b"private details" not in path.read_bytes()
    retry_state("gmail", {"failures": 3}, path=path)
    assert retry_state("gmail", path=path)["next_poll"] == float("inf")
    retry_state("gmail", {}, path=path)
    assert retry_state("gmail", path=path) == {}


def test_jobs_have_a_concurrency_cap_and_cancel_queued_work(tmp_path):
    manager = JobManager(tmp_path / "jobs.db")
    gate = threading.Event()
    started = [threading.Event() for _ in range(5)]

    def work(index):
        def run(cancel):
            started[index].set()
            gate.wait(5)
            return {"status": "completed"}

        return run

    try:
        jobs = [
            manager.submit_job(kind="fixture", title="local", work_fn=work(i))
            for i in range(5)
        ]
        assert all(event.wait(2) for event in started[:4])
        assert not started[4].is_set()
        manager.cancel_job(jobs[4]["id"])
        gate.set()
        for job in jobs:
            manager.wait_for_job(job["id"])
        assert not started[4].is_set()
        assert manager.get_job(jobs[4]["id"])["status"] == "cancelled"
    finally:
        gate.set()
        manager.close()


def test_timer_and_task_while_scheduled_inbox_is_blocked(tmp_path):
    gate = threading.Event()
    entered = threading.Event()
    calls = []

    def slow_mail():
        calls.append(1)
        entered.set()
        gate.wait(5)
        return [], ""

    now = datetime(2026, 12, 21, 13, 0, tzinfo=IST)
    path = tmp_path / "tasks.db"
    store = TaskStore(path)
    approvals = ApprovalStore(db_path=str(tmp_path / "approvals.db"))
    service = PersonalService(
        task_store=store,
        approval_store=approvals,
        email_fetcher=slow_mail,
        calendar_fetcher=lambda: ([], None),
        email_fn=lambda *_: {"status": "fixture"},
        toast_fn=lambda *_: {"status": "fixture"},
    )
    command = "Set a ten-minute timer and add lab report to my tasks."
    try:
        service.tick(now=now, background=True)
        assert entered.wait(2)
        assert "Added" in quick_action(command, store, True, "first")
        assert "Nothing" in quick_action(
            "Set a timer for 4 min and add task lab and send mail", store, True
        )
        assert len(store.list_active()) == 2
        service.tick(now=now, background=True)
        assert calls == [1]
        assert not gate.is_set()
        gate.set()
        service._briefing_thread.join(timeout=4)
        assert not service._briefing_thread.is_alive()
        assert store.get_state("last_briefing_slot") == now.isoformat()
        assert not service.tick(now=now)["briefing"]
        assert calls == [1]
    finally:
        gate.set()
        service.stop()
        store.close()
        approvals.close()
    reopened = TaskStore(path)
    try:
        assert "Added" in quick_action(command, reopened, True, "first")
        assert len(reopened.list_active()) == 2
        assert not reopened.record_notification(
            kind="briefing",
            title="retry",
            body="duplicate",
            briefing_slot=now.isoformat(),
        )
    finally:
        reopened.close()
