"""Tests for desktop multi-step orchestration & history isolation helpers."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest

from igris.core.types import Message, Role, ToolCall
from igris.server.agent_manager_routes import (
    _await_tool_approval,
    _bounded_desktop_context,
    _build_desktop_guardrail,
    _calendar_action_url,
    _calendar_save_attempted,
    _desktop_change_needs_observation,
    _desktop_reply,
    _extract_calendar_date,
    _extract_goal_steps,
    _is_consequential_desktop_action,
    _is_desktop_followup,
    _replay_history_messages,
    _requested_windows_app,
    _resolve_direct_open_url,
    _stream_managed_agent,
    _youtube_search_url,
)
from igris.tools.approval_store import (
    STATUS_APPROVED,
    STATUS_DENIED,
    STATUS_EXECUTED,
    STATUS_EXPIRED,
    ApprovalStore,
)


class TestDesktopOrchestration(unittest.TestCase):
    def test_observation_must_follow_change_in_the_affected_window(self):
        def receipt(action, status, window):
            return {
                "tool": "windows_desktop",
                "success": True,
                "result": json.dumps(
                    {"action": action, "status": status, "window": window}
                ),
            }

        calls = [
            receipt("inspect", "observed", "Notepad"),
            receipt("send_keys", "invoked", "Notepad"),
            receipt("open_app", "verified", "Calculator"),
            receipt("inspect", "observed", "Calculator"),
        ]
        self.assertTrue(_desktop_change_needs_observation(calls))
        calls.append(receipt("inspect", "observed", "NOTEPAD"))
        self.assertFalse(_desktop_change_needs_observation(calls))

    def test_consequential_shortcuts_use_the_explicit_target(self):
        self.assertIsNotNone(
            _is_consequential_desktop_action(
                "windows_desktop",
                {"action": "send_keys", "keys": "+{DELETE}", "window": "Explorer"},
            )
        )
        self.assertIsNotNone(
            _is_consequential_desktop_action(
                "windows_desktop",
                {"action": "send_keys", "keys": "ctrl+enter", "window": "Gmail"},
                "Notepad",
            )
        )
        self.assertIsNone(
            _is_consequential_desktop_action(
                "windows_desktop",
                {"action": "send_keys", "keys": "enter", "window": "Calculator"},
            )
        )

    def test_long_run_keeps_goal_and_current_tool_pair_with_compact_history(self):
        goal = Message(
            role=Role.USER,
            content="Read both folders, save their counts, and verify the report.",
        )
        original = [Message(role=Role.SYSTEM, content="Use tools."), goal]
        messages = list(original)
        receipts = []
        for index in range(12):
            call_id = f"call-{index}"
            args = json.dumps({"action": "inspect", "window": f"Window {index}"})
            messages.extend(
                [
                    Message(
                        role=Role.ASSISTANT,
                        tool_calls=[ToolCall(call_id, "windows_desktop", args)],
                    ),
                    Message(
                        role=Role.TOOL,
                        tool_call_id=call_id,
                        content="Observed controls " * 200,
                    ),
                ]
            )
            receipts.append(
                {
                    "tool": "windows_desktop",
                    "arguments": args,
                    "success": True,
                    "result": '{"status":"observed"}',
                }
            )
        latest_observation = messages[-1]
        latest_observation.content = "New visible controls " * 700
        messages.append(Message(role=Role.USER, content="Verify the requested result."))

        compact = _bounded_desktop_context(messages, original, receipts)
        self.assertEqual(compact.count(goal), 1)
        self.assertLess(len(compact), len(messages))
        self.assertIn("Window 11", compact[2].text)
        self.assertEqual(compact[-3].tool_calls[0].id, compact[-2].tool_call_id)
        self.assertIs(compact[-2], latest_observation)
        surviving_calls = {call.id for msg in compact for call in msg.tool_calls or []}
        self.assertTrue(
            all(
                msg.tool_call_id in surviving_calls
                for msg in compact
                if msg.role == Role.TOOL
            )
        )

    def test_unrelated_desktop_tasks_do_not_inherit_youtube_history(self):
        self.assertFalse(
            _is_desktop_followup("open notepad and make file names igris_notes.txt")
        )
        self.assertFalse(
            _is_desktop_followup("create a file todo.txt and write today news")
        )
        self.assertFalse(_is_desktop_followup("open calculator"))
        self.assertFalse(_is_desktop_followup("also open Paint"))
        self.assertFalse(_is_desktop_followup("open Obsidian"))
        self.assertFalse(_is_desktop_followup("launch ChatGPT"))
        self.assertFalse(
            _is_desktop_followup(
                (
                    "open youtube again by same process and search for bbs then play "
                    "latest story time video"
                )
            )
        )
        # Short direct follow-ups referencing the active window still inherit context.
        self.assertTrue(_is_desktop_followup("make it full screen"))
        self.assertTrue(_is_desktop_followup("like that video"))
        self.assertTrue(_is_desktop_followup("pause it"))

    def test_guardrail_keeps_youtube_rules_scoped_to_youtube_tasks(self):
        notepad_guard = _build_desktop_guardrail(
            "open notepad and make file names igris_notes.txt"
        )
        self.assertIn("file_write", notepad_guard)
        self.assertNotIn("YouTube", notepad_guard)
        self.assertNotIn("video-title", notepad_guard)

        yt_guard = _build_desktop_guardrail(
            "open youtube and play latest video then like it"
        )
        self.assertIn("YouTube", yt_guard)
        self.assertIn("Full screen", yt_guard)

    def test_direct_open_skips_multi_step_instructions(self):
        self.assertEqual(
            _resolve_direct_open_url("open youtube"), "https://www.youtube.com"
        )
        self.assertEqual(
            _resolve_direct_open_url("open youtube and make a summary note"),
            "",
        )
        self.assertEqual(
            _resolve_direct_open_url("open github, then check issues"),
            "",
        )

    def test_youtube_search_url_handles_natural_multistep_prompts(self):
        url1 = _youtube_search_url(
            (
                "open youtube search for story time of bbs then open the latest video "
                "then like the video then make full screen for that video"
            )
        )
        self.assertEqual(
            url1,
            "https://www.youtube.com/results?search_query=story+time+of+bbs&sp=CAI%3D",
        )
        url2 = _youtube_search_url(
            (
                "open youtube and search for bbs and play latest story time of it and "
                "like the video"
            )
        )
        self.assertEqual(
            url2,
            "https://www.youtube.com/results?search_query=bbs+story+time&sp=CAI%3D",
        )
        self.assertEqual(_youtube_search_url("open youtube and summarize the feed"), "")
        self.assertFalse(_is_desktop_followup("open youtube and make it full screen"))
        self.assertTrue(_is_desktop_followup("tell folders in it not subfolders"))
        self.assertTrue(
            _is_desktop_followup("now play that video and make it full screen")
        )

    def test_desktop_reply_hides_recovered_errors_and_keeps_summary(self):
        reply = _desktop_reply(
            [
                {
                    "tool": "windows_desktop",
                    "arguments": json.dumps(
                        {"action": "open_app", "application": "youtube"}
                    ),
                    "success": False,
                    "result": "Unsupported launch target 'youtube'",
                },
                {
                    "tool": "windows_desktop",
                    "arguments": json.dumps(
                        {"action": "open_url", "url": "https://www.youtube.com"}
                    ),
                    "success": True,
                    "result": json.dumps(
                        {
                            "action": "open_url",
                            "status": "verified",
                            "url": "https://www.youtube.com",
                        }
                    ),
                },
                {
                    "tool": "windows_desktop",
                    "arguments": json.dumps({"action": "inspect", "window": "YouTube"}),
                    "success": False,
                    "result": (
                        "Use the exact title of one visible window from list_windows."
                    ),
                },
                {
                    "tool": "windows_desktop",
                    "arguments": json.dumps(
                        {"action": "inspect", "window": "YouTube - Google Chrome"}
                    ),
                    "success": True,
                    "result": json.dumps(
                        {
                            "action": "inspect",
                            "status": "observed",
                            "window": "YouTube - Google Chrome",
                            "controls": [],
                        }
                    ),
                },
                {
                    "tool": "windows_desktop",
                    "arguments": json.dumps(
                        {"action": "invoke", "control_name": "Full screen (f)"}
                    ),
                    "success": True,
                    "result": json.dumps(
                        {
                            "action": "invoke",
                            "status": "invoked",
                            "window": "YouTube - Google Chrome",
                            "control": "Full screen (f)",
                        }
                    ),
                },
                {
                    "tool": "windows_desktop",
                    "arguments": json.dumps(
                        {"action": "invoke", "control_name": "like this video"}
                    ),
                    "success": False,
                    "result": (
                        "Inspect the window and use a unique, visible control name or "
                        "ID."
                    ),
                },
                {
                    "tool": "windows_desktop",
                    "arguments": json.dumps(
                        {"action": "inspect", "window": "YouTube - Google Chrome"}
                    ),
                    "success": True,
                    "result": json.dumps(
                        {
                            "action": "inspect",
                            "status": "observed",
                            "window": "YouTube - Google Chrome",
                            "controls": [],
                        }
                    ),
                },
            ],
            "Opened the video and switched to full screen.",
        )
        self.assertNotIn("failed", reply.lower())
        self.assertIn("Opened the video and switched to full screen.", reply)

    def test_replay_history_messages_truncates_large_tool_outputs(self):
        history = [
            {
                "id": "m2",
                "direction": "agent_to_user",
                "content": "Done",
                "tool_calls": [
                    {
                        "tool": "shell_exec",
                        "arguments": '{"command": "dir"}',
                        "result": "X" * 5000,
                    }
                ],
            },
            {"id": "m1", "direction": "user_to_agent", "content": "list files"},
        ]
        replayed = _replay_history_messages(
            history, exclude_id="current", max_tool_result_chars=200
        )
        tool_msgs = [m for m in replayed if m.role.value == "tool"]
        self.assertEqual(len(tool_msgs), 1)
        self.assertLess(len(tool_msgs[0].content), 300)
        self.assertIn("truncated", tool_msgs[0].content)

    def test_desktop_reply_and_guardrail_include_click_scroll_and_screenshot(self):
        guard = _build_desktop_guardrail("click the search button and type hello")
        self.assertIn("screenshot", guard)
        self.assertIn("double_click", guard)

        reply = _desktop_reply(
            [
                {
                    "tool": "windows_desktop",
                    "arguments": json.dumps({"action": "click", "x": 200, "y": 300}),
                    "success": True,
                    "result": json.dumps(
                        {
                            "action": "click",
                            "status": "invoked",
                            "x": 200,
                            "y": 300,
                            "control": "Search",
                            "window": "Settings",
                        }
                    ),
                },
                {
                    "tool": "windows_desktop",
                    "arguments": json.dumps({"action": "scroll", "direction": "down"}),
                    "success": True,
                    "result": json.dumps(
                        {
                            "action": "scroll",
                            "status": "invoked",
                            "direction": "down",
                            "window": "Settings",
                        }
                    ),
                },
            ]
        )
        self.assertIn("Clicked “Search” at (200, 300) in “Settings”.", reply)
        self.assertIn("Scrolled down in “Settings”.", reply)

    def test_desktop_reply_reports_file_write_focus_and_send_keys(self):
        reply = _desktop_reply(
            [
                {
                    "tool": "file_write",
                    "success": True,
                    "result": (
                        "Successfully wrote to "
                        "C:\\Users\\yashv\\Desktop\\igris_notes.txt"
                    ),
                },
                {
                    "tool": "windows_desktop",
                    "success": True,
                    "result": json.dumps(
                        {
                            "action": "open_app",
                            "status": "verified",
                            "application": "notepad",
                            "window": "igris_notes.txt - Notepad",
                        }
                    ),
                },
                {
                    "tool": "windows_desktop",
                    "success": True,
                    "result": json.dumps(
                        {
                            "action": "send_keys",
                            "status": "invoked",
                            "window": "igris_notes.txt - Notepad",
                            "keys": "ctrl+s",
                        }
                    ),
                },
            ],
            "Would you like me to add anything else to igris_notes.txt?",
        )
        self.assertIn("Successfully wrote to", reply)
        self.assertIn("notepad is visible", reply)
        self.assertIn("Sent keys (ctrl+s)", reply)
        self.assertIn("Would you like me to add anything else", reply)

    def test_guardrail_defaults_saves_to_documents_and_requires_command_approval(self):
        guard = _build_desktop_guardrail("open notepad and make file igris_notes.txt")
        self.assertIn("~/Documents", guard)
        self.assertIn("shell_exec", guard)
        self.assertIn("think", guard)
        self.assertIn("interrupted_by_user", guard)

    def test_desktop_reply_reports_user_interruption_pause(self):
        reply = _desktop_reply(
            [
                {
                    "tool": "windows_desktop",
                    "success": True,
                    "result": json.dumps(
                        {
                            "action": "click",
                            "status": "interrupted_by_user",
                            "x": 358,
                            "y": 430,
                        }
                    ),
                }
            ],
        )
        self.assertIn("Paused when you used the mouse/keyboard", reply)
        self.assertNotIn("Clicked", reply)

    def test_await_tool_approval_respects_approve_deny_and_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "approvals.db")

            def _decide(target_status: str):
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline:
                    decider = ApprovalStore(db_path=db_path)
                    try:
                        pending = decider.list_pending()
                        if pending:
                            decider.update_status(pending[0].id, target_status)
                            return
                    finally:
                        decider.close()
                    time.sleep(0.02)

            t1 = threading.Thread(target=_decide, args=(STATUS_APPROVED,), daemon=True)
            t1.start()
            ok = _await_tool_approval(
                "Run dir?",
                agent_id="a1",
                db_path=db_path,
                timeout_seconds=3.0,
                poll_interval=0.02,
            )
            t1.join(timeout=1.0)
            self.assertTrue(ok)

            verifier = ApprovalStore(db_path=db_path)
            try:
                rows = verifier._conn.execute(
                    "SELECT status FROM pending_actions"
                ).fetchall()
                self.assertEqual(rows[0][0], STATUS_EXECUTED)
            finally:
                verifier.close()

            t2 = threading.Thread(target=_decide, args=(STATUS_DENIED,), daemon=True)
            t2.start()
            denied = _await_tool_approval(
                "Run rm?",
                agent_id="a1",
                db_path=db_path,
                timeout_seconds=3.0,
                poll_interval=0.02,
            )
            t2.join(timeout=1.0)
            self.assertFalse(denied)

            timed_out = _await_tool_approval(
                "Run slow?",
                agent_id="a1",
                db_path=db_path,
                timeout_seconds=0.05,
                poll_interval=0.01,
            )
            self.assertFalse(timed_out)
            verifier2 = ApprovalStore(db_path=db_path)
            try:
                rows2 = verifier2._conn.execute(
                    (
                        "SELECT status FROM pending_actions ORDER BY created_at DESC "
                        "LIMIT 1"
                    )
                ).fetchall()
                self.assertEqual(rows2[0][0], STATUS_EXPIRED)
            finally:
                verifier2.close()

    def test_goal_driven_app_launch_and_consequential_action_checks(self):
        self.assertEqual(_requested_windows_app("open ChatGPT"), ("chatgpt", False))
        self.assertEqual(
            _requested_windows_app("open ChatGPT and ask what 2+2 is"),
            ("chatgpt", True),
        )
        self.assertEqual(_requested_windows_app("launch Obsidian"), ("Obsidian", False))
        self.assertEqual(
            _requested_windows_app("open notepad and make file notes.txt"), ("", False)
        )
        self.assertEqual(_requested_windows_app("open ChatGPT in browser"), ("", False))
        self.assertEqual(_requested_windows_app("open chatgpt.com"), ("", False))

        steps = _extract_goal_steps("open ChatGPT, type hello and press enter")
        self.assertEqual(steps, ["open ChatGPT", "type hello", "press enter"])

        self.assertIsNotNone(
            _is_consequential_desktop_action(
                "windows_desktop", {"action": "click", "control_name": "Delete account"}
            )
        )
        self.assertIsNotNone(
            _is_consequential_desktop_action(
                "windows_desktop",
                {"action": "invoke", "control_name": "Send"},
                active_window="Gmail - Chrome",
            )
        )
        self.assertIsNone(
            _is_consequential_desktop_action(
                "windows_desktop",
                {"action": "invoke", "control_name": "Send"},
                active_window="ChatGPT",
            )
        )
        self.assertIsNone(
            _is_consequential_desktop_action(
                "windows_desktop", {"action": "click", "control_name": "Search"}
            )
        )

        ambig_reply = _desktop_reply(
            [
                {
                    "tool": "windows_desktop",
                    "success": False,
                    "result": json.dumps(
                        {
                            "action": "open_app",
                            "status": "ambiguous_app",
                            "candidates": ["Word", "WordPad"],
                            "message": (
                                "Multiple Windows apps match 'word': Word, WordPad. "
                                "Ask which one to open."
                            ),
                        }
                    ),
                }
            ]
        )
        self.assertIn("Multiple Windows apps match", ambig_reply)

    def test_stream_managed_agent_opens_chatgpt_and_handles_multistep_and_missing(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import patch

        from igris.agents.manager import AgentManager
        from igris.core.events import EventBus
        from igris.engine._stubs import StreamChunk

        class _ScriptedEngine:
            def __init__(self, turns):
                self._turns = list(turns)
                self._idx = 0

            async def stream_full(self, messages, **kwargs):
                turn = (
                    self._turns[self._idx]
                    if self._idx < len(self._turns)
                    else StreamChunk(content="Verified complete.", finish_reason="stop")
                )
                self._idx += 1
                yield turn

        with tempfile.TemporaryDirectory() as tmp:
            mgr = AgentManager(db_path=os.path.join(tmp, "agents.db"))
            try:
                agent = mgr.create_agent(
                    name="Windows Operator",
                    agent_type="orchestrator",
                    config={
                        "tools": ["windows_desktop", "think"],
                        "desktop_actions": True,
                        "mcp_tools": False,
                        "max_turns": 10,
                    },
                )
                bus = EventBus(record_history=False)

                async def _collect(resp):
                    chunks = []
                    async for part in resp.body_iterator:
                        chunks.append(
                            part.decode("utf-8") if isinstance(part, bytes) else part
                        )
                    return "".join(chunks)

                # 1) Plain "open ChatGPT" verifies window directly via open_app without
                # extra hints
                from igris.agents.tool_resolver import ensure_registries_populated
                from igris.core.types import ToolResult

                ensure_registries_populated()
                with patch(
                    "igris.tools.windows_desktop.sys", SimpleNamespace(platform="win32")
                ):
                    with patch(
                        "igris.tools.windows_desktop.WindowsDesktopTool._run_ps",
                        return_value=ToolResult(
                            tool_name="windows_desktop",
                            content='{"action":"open_app","status":"verified","application":"chatgpt","window":"ChatGPT"}',
                            success=True,
                        ),
                    ):
                        msg1 = mgr.send_message(
                            agent["id"], "open ChatGPT", mode="immediate"
                        )
                        resp1 = asyncio.run(
                            _stream_managed_agent(
                                manager=mgr,
                                agent_record=agent,
                                user_content="open ChatGPT",
                                message_id=msg1["id"],
                                engine=_ScriptedEngine([]),
                                bus=bus,
                            )
                        )
                        out1 = asyncio.run(_collect(resp1))
                self.assertIn("chatgpt is visible in the window", out1)

                # 2) Missing non-web app fails honestly instead of claiming opened
                with patch(
                    "igris.tools.windows_desktop.sys", SimpleNamespace(platform="win32")
                ):
                    with patch(
                        "igris.tools.windows_desktop.WindowsDesktopTool._run_ps",
                        return_value=ToolResult(
                            tool_name="windows_desktop",
                            content=(
                                '{"action":"open_app","status":"app_not_found",'
                                '"application":"nonexistentapp","message":"No matching '
                                "installed app 'nonexistentapp'.\"}"
                            ),
                            success=False,
                        ),
                    ):
                        msg2 = mgr.send_message(
                            agent["id"], "open NonExistentApp", mode="immediate"
                        )
                        resp2 = asyncio.run(
                            _stream_managed_agent(
                                manager=mgr,
                                agent_record=agent,
                                user_content="open NonExistentApp",
                                message_id=msg2["id"],
                                engine=_ScriptedEngine([]),
                                bus=bus,
                            )
                        )
                        out2 = asyncio.run(_collect(resp2))
                self.assertIn("Windows action failed", out2)
                self.assertIn("No matching installed app", out2)

                # 3) Multi-step: "open ChatGPT and ask hello" executes open_app ->
                # inspect -> set_value -> send_keys -> inspect -> verified
                ps_outputs = [
                    '{"action":"open_app","status":"verified","application":"chatgpt","window":"ChatGPT"}',
                    '{"action":"inspect","status":"observed","window":"ChatGPT",'
                    '"controls":[{"name":"Message '
                    'ChatGPT","id":"prompt-textarea","type":"ControlType.Edit",'
                    '"x":500,"y":600}]}',
                    '{"action":"set_value","status":"verified","window":"ChatGPT",'
                    '"control":"Message ChatGPT"}',
                    '{"action":"send_keys","status":"invoked","window":"ChatGPT","keys":"enter"}',
                    '{"action":"inspect","status":"observed","window":"ChatGPT","controls":[{"name":"Response","id":"resp","type":"ControlType.Text","x":500,"y":400}]}',
                ]
                ps_iter = iter(ps_outputs)

                def _fake_ps(self, params):
                    from igris.core.types import ToolResult

                    return ToolResult(
                        tool_name="windows_desktop", content=next(ps_iter), success=True
                    )

                scripted = _ScriptedEngine(
                    [
                        StreamChunk(
                            tool_calls=[
                                {
                                    "index": 0,
                                    "id": "c1",
                                    "function": {
                                        "name": "windows_desktop",
                                        "arguments": (
                                            '{"action":"inspect","window":"ChatGPT"}'
                                        ),
                                    },
                                }
                            ],
                            finish_reason="tool_calls",
                        ),
                        StreamChunk(
                            tool_calls=[
                                {
                                    "index": 0,
                                    "id": "c2",
                                    "function": {
                                        "name": "windows_desktop",
                                        "arguments": (
                                            '{"action":"set_value","window":"ChatGPT",'
                                            '"control_name":"Message '
                                            'ChatGPT","value":"hello"}'
                                        ),
                                    },
                                }
                            ],
                            finish_reason="tool_calls",
                        ),
                        StreamChunk(
                            tool_calls=[
                                {
                                    "index": 0,
                                    "id": "c3",
                                    "function": {
                                        "name": "windows_desktop",
                                        "arguments": (
                                            '{"action":"send_keys","window":"ChatGPT",'
                                            '"keys":"enter"}'
                                        ),
                                    },
                                }
                            ],
                            finish_reason="tool_calls",
                        ),
                        StreamChunk(
                            tool_calls=[
                                {
                                    "index": 0,
                                    "id": "c4",
                                    "function": {
                                        "name": "windows_desktop",
                                        "arguments": (
                                            '{"action":"inspect","window":"ChatGPT"}'
                                        ),
                                    },
                                }
                            ],
                            finish_reason="tool_calls",
                        ),
                        StreamChunk(
                            content="Opened ChatGPT and sent hello.",
                            finish_reason="stop",
                        ),
                        StreamChunk(
                            content="Opened ChatGPT and sent hello.",
                            finish_reason="stop",
                        ),
                    ]
                )
                with patch(
                    "igris.tools.windows_desktop.sys", SimpleNamespace(platform="win32")
                ):
                    with patch(
                        "igris.tools.windows_desktop.WindowsDesktopTool._run_ps",
                        _fake_ps,
                    ):
                        msg3 = mgr.send_message(
                            agent["id"], "open ChatGPT and ask hello", mode="immediate"
                        )
                        resp3 = asyncio.run(
                            _stream_managed_agent(
                                manager=mgr,
                                agent_record=agent,
                                user_content="open ChatGPT and ask hello",
                                message_id=msg3["id"],
                                engine=scripted,
                                bus=bus,
                            )
                        )
                        out3 = asyncio.run(_collect(resp3))
                self.assertIn("chatgpt is visible in the window", out3)
                self.assertIn("Sent keys (enter)", out3)
                self.assertIn("Opened ChatGPT and sent hello.", out3)
            finally:
                mgr.close()

    def test_calendar_url_date_parsing_control_precedence_and_save_guard(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import patch

        from igris.agents.manager import AgentManager
        from igris.core.events import EventBus
        from igris.core.types import ToolResult
        from igris.engine._stubs import StreamChunk

        prompt = (
            "can you make reminder in google calander at 5 jan 2027 for chatgpt done"
        )
        self.assertEqual(_extract_calendar_date(prompt), (2027, 1, 5))
        self.assertEqual(
            _calendar_action_url(prompt),
            "https://calendar.google.com/calendar/r/day/2027/1/5",
        )
        self.assertEqual(
            _calendar_action_url("add event in google calendar on 31 feb 2027"),
            "https://calendar.google.com",
        )
        self.assertEqual(
            _requested_windows_app("open google calendar and create event"), ("", False)
        )
        self.assertFalse(_is_desktop_followup(prompt))
        guard = _build_desktop_guardrail(prompt)
        self.assertIn("Save", guard)
        self.assertIn("control_name", guard)

        class _ScriptedEngine:
            def __init__(self, turns):
                self._turns = list(turns)
                self._idx = 0

            async def stream_full(self, messages, **kwargs):
                turn = (
                    self._turns[self._idx]
                    if self._idx < len(self._turns)
                    else StreamChunk(
                        content="Created event in calendar.", finish_reason="stop"
                    )
                )
                self._idx += 1
                yield turn

        with tempfile.TemporaryDirectory() as tmp:
            mgr = AgentManager(db_path=os.path.join(tmp, "agents.db"))
            try:
                agent = mgr.create_agent(
                    name="Windows Operator",
                    agent_type="orchestrator",
                    config={
                        "tools": ["windows_desktop", "think"],
                        "desktop_actions": True,
                        "mcp_tools": False,
                        "max_turns": 15,
                    },
                )
                bus = EventBus(record_history=False)

                async def _collect(resp):
                    chunks = []
                    async for part in resp.body_iterator:
                        chunks.append(
                            part.decode("utf-8") if isinstance(part, bytes) else part
                        )
                    return "".join(chunks)

                # Case A: Model stops at Event dialog without clicking Save -> review
                # reminds, then final output refuses to false-claim completion
                unsaved_calls = []

                def _fake_ps_unsaved(self, params):
                    unsaved_calls.append(dict(params))
                    outputs = [
                        '{"action":"open_url","status":"verified","url":"https://'
                        'calendar.google.com/calendar/r/day/2027/1/5",'
                        '"window":"Google Calendar - Tuesday, 5 January 2027 - Google '
                        'Chrome"}',
                        '{"action":"inspect","status":"observed","window":"Google '
                        "Calendar - Tuesday, 5 January 2027 - Google "
                        'Chrome","controls":[{"name":"Create","x":196,"y":248},'
                        '{"name":"January 2027","x":182,"y":338}]}',
                        '{"action":"click","status":"invoked","x":182,"y":338,'
                        '"control":"January 2027","window":"Google Calendar - '
                        'Tuesday, 5 January 2027 - Google Chrome"}',
                        '{"action":"click","status":"invoked","x":196,"y":248,'
                        '"control":"Create","window":"Google Calendar - Tuesday, 5 '
                        'January 2027 - Google Chrome"}',
                        '{"action":"click","status":"invoked","x":200,"y":310,'
                        '"control":"Event","window":"Google Calendar - Tuesday, 5 '
                        'January 2027 - Google Chrome"}',
                    ]
                    idx = min(len(unsaved_calls) - 1, len(outputs) - 1)
                    return ToolResult(
                        tool_name="windows_desktop", content=outputs[idx], success=True
                    )

                scripted_unsaved = _ScriptedEngine(
                    [
                        StreamChunk(
                            tool_calls=[
                                {
                                    "index": 0,
                                    "id": "u1",
                                    "function": {
                                        "name": "windows_desktop",
                                        "arguments": '{"action":"inspect"}',
                                    },
                                }
                            ],
                            finish_reason="tool_calls",
                        ),
                        # Pass conflicting x, y alongside control_name="January 2027":
                        # orchestrator must strip stale x, y
                        StreamChunk(
                            tool_calls=[
                                {
                                    "index": 0,
                                    "id": "u2",
                                    "function": {
                                        "name": "windows_desktop",
                                        "arguments": (
                                            '{"action":"click","control_name":"January '
                                            '2027","x":364,"y":338}'
                                        ),
                                    },
                                }
                            ],
                            finish_reason="tool_calls",
                        ),
                        StreamChunk(
                            tool_calls=[
                                {
                                    "index": 0,
                                    "id": "u3",
                                    "function": {
                                        "name": "windows_desktop",
                                        "arguments": (
                                            '{"action":"click","control_name":"Create"}'
                                        ),
                                    },
                                }
                            ],
                            finish_reason="tool_calls",
                        ),
                        StreamChunk(
                            tool_calls=[
                                {
                                    "index": 0,
                                    "id": "u4",
                                    "function": {
                                        "name": "windows_desktop",
                                        "arguments": (
                                            '{"action":"click","control_name":"Event"}'
                                        ),
                                    },
                                }
                            ],
                            finish_reason="tool_calls",
                        ),
                        StreamChunk(
                            content="Reached Event title.", finish_reason="stop"
                        ),
                    ]
                )
                from igris.agents.tool_resolver import ensure_registries_populated

                ensure_registries_populated()
                with patch(
                    "igris.tools.windows_desktop.sys", SimpleNamespace(platform="win32")
                ):
                    with patch(
                        "igris.tools.windows_desktop.WindowsDesktopTool._run_ps",
                        _fake_ps_unsaved,
                    ):
                        msg_a = mgr.send_message(agent["id"], prompt, mode="immediate")
                        resp_a = asyncio.run(
                            _stream_managed_agent(
                                manager=mgr,
                                agent_record=agent,
                                user_content=prompt,
                                message_id=msg_a["id"],
                                engine=scripted_unsaved,
                                bus=bus,
                            )
                        )
                        out_a = asyncio.run(_collect(resp_a))
                self.assertEqual(unsaved_calls[2]["control_name"], "January 2027")
                self.assertNotIn("x", unsaved_calls[2])
                self.assertNotIn("y", unsaved_calls[2])
                self.assertIn("not saved", out_a.lower())
                self.assertNotIn("Created event in calendar.", out_a)

                # Case B: Complete flow clicks Save and verifies after -> succeeds
                # cleanly
                saved_calls = []

                def _fake_ps_saved(self, params):
                    saved_calls.append(dict(params))
                    outputs = [
                        '{"action":"open_url","status":"verified","url":"https://'
                        'calendar.google.com/calendar/r/day/2027/1/5",'
                        '"window":"Google Calendar - Tuesday, 5 January 2027 - Google '
                        'Chrome"}',
                        (
                            '{"action":"inspect","status":"observed","window":"Google '
                            "Calendar - Tuesday, 5 January 2027 - Google "
                            'Chrome","controls":[{"name":"Create","x":196,"y":248}]}'
                        ),
                        '{"action":"click","status":"invoked","x":196,"y":248,'
                        '"control":"Create","window":"Google Calendar - Tuesday, 5 '
                        'January 2027 - Google Chrome"}',
                        '{"action":"click","status":"invoked","x":200,"y":310,'
                        '"control":"Event","window":"Google Calendar - Tuesday, 5 '
                        'January 2027 - Google Chrome"}',
                        '{"action":"set_value","status":"verified","window":"Google '
                        "Calendar - Tuesday, 5 January 2027 - Google "
                        'Chrome","control":"Add title"}',
                        '{"action":"click","status":"invoked","x":760,"y":610,'
                        '"control":"Save","window":"Google Calendar - Tuesday, 5 '
                        'January 2027 - Google Chrome"}',
                        (
                            '{"action":"inspect","status":"observed","window":"Google '
                            "Calendar - Tuesday, 5 January 2027 - Google "
                            'Chrome","controls":[{"name":"chatgpt '
                            'done","x":400,"y":320}]}'
                        ),
                    ]
                    idx = min(len(saved_calls) - 1, len(outputs) - 1)
                    return ToolResult(
                        tool_name="windows_desktop", content=outputs[idx], success=True
                    )

                scripted_saved = _ScriptedEngine(
                    [
                        StreamChunk(
                            tool_calls=[
                                {
                                    "index": 0,
                                    "id": "s1",
                                    "function": {
                                        "name": "windows_desktop",
                                        "arguments": '{"action":"inspect"}',
                                    },
                                }
                            ],
                            finish_reason="tool_calls",
                        ),
                        StreamChunk(
                            tool_calls=[
                                {
                                    "index": 0,
                                    "id": "s2",
                                    "function": {
                                        "name": "windows_desktop",
                                        "arguments": (
                                            '{"action":"click","control_name":"Create"}'
                                        ),
                                    },
                                }
                            ],
                            finish_reason="tool_calls",
                        ),
                        StreamChunk(
                            tool_calls=[
                                {
                                    "index": 0,
                                    "id": "s3",
                                    "function": {
                                        "name": "windows_desktop",
                                        "arguments": (
                                            '{"action":"click","control_name":"Event"}'
                                        ),
                                    },
                                }
                            ],
                            finish_reason="tool_calls",
                        ),
                        StreamChunk(
                            tool_calls=[
                                {
                                    "index": 0,
                                    "id": "s4",
                                    "function": {
                                        "name": "windows_desktop",
                                        "arguments": (
                                            '{"action":"set_value","control_name":"Add '
                                            'title","value":"chatgpt done"}'
                                        ),
                                    },
                                }
                            ],
                            finish_reason="tool_calls",
                        ),
                        StreamChunk(
                            tool_calls=[
                                {
                                    "index": 0,
                                    "id": "s5",
                                    "function": {
                                        "name": "windows_desktop",
                                        "arguments": (
                                            '{"action":"click","control_name":"Save"}'
                                        ),
                                    },
                                }
                            ],
                            finish_reason="tool_calls",
                        ),
                        StreamChunk(
                            tool_calls=[
                                {
                                    "index": 0,
                                    "id": "s6",
                                    "function": {
                                        "name": "windows_desktop",
                                        "arguments": '{"action":"inspect"}',
                                    },
                                }
                            ],
                            finish_reason="tool_calls",
                        ),
                        StreamChunk(
                            content="Saved reminder chatgpt done on 5 Jan 2027.",
                            finish_reason="stop",
                        ),
                        StreamChunk(
                            content="Saved reminder chatgpt done on 5 Jan 2027.",
                            finish_reason="stop",
                        ),
                    ]
                )
                with patch(
                    "igris.tools.windows_desktop.sys", SimpleNamespace(platform="win32")
                ):
                    with patch(
                        "igris.tools.windows_desktop.WindowsDesktopTool._run_ps",
                        _fake_ps_saved,
                    ):
                        msg_b = mgr.send_message(agent["id"], prompt, mode="immediate")
                        resp_b = asyncio.run(
                            _stream_managed_agent(
                                manager=mgr,
                                agent_record=agent,
                                user_content=prompt,
                                message_id=msg_b["id"],
                                engine=scripted_saved,
                                bus=bus,
                            )
                        )
                        out_b = asyncio.run(_collect(resp_b))
                self.assertIn("Saved reminder chatgpt done on 5 Jan 2027.", out_b)
                self.assertNotIn("not saved", out_b.lower())
                self.assertTrue(
                    _calendar_save_attempted(
                        [
                            {
                                "tool": "windows_desktop",
                                "success": True,
                                "arguments": '{"action":"click","control_name":"Save"}',
                                "result": '{"action":"click","control":"Save"}',
                            },
                        ]
                    )
                )
            finally:
                mgr.close()


if __name__ == "__main__":
    unittest.main()
