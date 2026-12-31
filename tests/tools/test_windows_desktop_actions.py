"""Tests for extended WindowsDesktopTool actions (focus_window, send_keys,
open_app file).
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from igris.tools.windows_desktop import WindowsDesktopTool, _format_send_keys


class TestWindowsDesktopExtendedActions(unittest.TestCase):
    def test_format_send_keys_normalizes_shortcuts_and_escapes_text(self):
        self.assertEqual(_format_send_keys("ctrl+s"), "^s")
        self.assertEqual(_format_send_keys("ctrl+shift+s"), "^+s")
        self.assertEqual(_format_send_keys("alt+f4"), "%{F4}")
        self.assertEqual(_format_send_keys("enter"), "{ENTER}")
        self.assertEqual(_format_send_keys("f11"), "{F11}")
        self.assertEqual(_format_send_keys("f"), "f")
        self.assertEqual(_format_send_keys("a+b"), "a{+}b")
        self.assertEqual(_format_send_keys("^s"), "^s")

    def test_send_keys_and_focus_window_validation(self):
        tool = WindowsDesktopTool(enabled=True)
        with patch(
            "igris.tools.windows_desktop.sys", SimpleNamespace(platform="win32")
        ):
            r1 = tool.execute(action="focus_window")
            self.assertFalse(r1.success)
            self.assertIn("exact window title", r1.content)

            r2 = tool.execute(action="send_keys", window="Notepad")
            self.assertFalse(r2.success)
            self.assertIn("Keys or shortcut", r2.content)

    def test_open_app_forwards_file_over_stdin_without_shell_interpolation(self):
        tool = WindowsDesktopTool(enabled=True)
        captured = {}

        class _FakeProc:
            def __init__(self, args, **kwargs):
                captured["args"] = args
                self.returncode = 0

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def communicate(self, input=None, timeout=None):
                captured["stdin"] = input.decode("utf-8")
                return (
                    b'{"action":"open_app","status":"verified","application":'
                    b'"notepad","window":"igris_notes.txt - Notepad"}',
                    b"",
                )

        with patch(
            "igris.tools.windows_desktop.sys", SimpleNamespace(platform="win32")
        ):
            with (
                patch("igris.tools.windows_desktop.subprocess.Popen", _FakeProc),
                patch(
                    "igris.tools.windows_desktop.subprocess.CREATE_NO_WINDOW",
                    0x08000000,
                    create=True,
                ),
            ):
                res = tool.execute(
                    action="open_app",
                    application="notepad",
                    file="C:/Users/example/igris_notes.txt",
                )

        self.assertTrue(res.success)
        # Command line stays tiny and does not use -EncodedCommand.
        self.assertIn("-Command", captured["args"])
        self.assertNotIn("-EncodedCommand", captured["args"])
        first_line = captured["stdin"].splitlines()[0]
        req = json.loads(first_line)
        self.assertEqual(req["action"], "open_app")
        self.assertEqual(req["application"], "notepad")
        self.assertIn("igris_notes.txt", req["file"])

    def test_named_apps_only_fall_back_when_windows_reports_no_match(self):
        from igris.core.types import ToolResult

        tool = WindowsDesktopTool(enabled=True)
        for status in ("verified", "requested", "paused_for_user", "app_not_found"):
            native = ToolResult(
                tool_name="windows_desktop",
                content=json.dumps(
                    {
                        "action": "open_app",
                        "status": status,
                        "message": "No matching app",
                    }
                ),
                success=status != "app_not_found",
            )
            web = ToolResult(
                tool_name="windows_desktop",
                content='{"action":"open_url","status":"verified","url":"https://web.whatsapp.com"}',
                success=True,
            )
            with (
                self.subTest(status=status),
                patch(
                    "igris.tools.windows_desktop.sys", SimpleNamespace(platform="win32")
                ),
            ):
                with patch.object(tool, "_run_ps", side_effect=[native, web]) as run:
                    with patch("igris.security.ssrf.check_ssrf", return_value=None):
                        result = tool.execute(action="open_app", application="whatsapp")
                self.assertEqual(run.call_args_list[0].args[0]["action"], "open_app")
                self.assertTrue(run.call_args_list[0].args[0]["check_installed"])
                if status == "app_not_found":
                    self.assertEqual(run.call_count, 2)
                    self.assertEqual(
                        run.call_args_list[1].args[0]["url"], "https://web.whatsapp.com"
                    )
                    self.assertEqual(
                        json.loads(result.content)["fallback_from"], "whatsapp"
                    )
                else:
                    self.assertEqual(run.call_count, 1)
                    self.assertIs(result, native)

    def test_blocks_automating_igris_self_window(self):
        tool = WindowsDesktopTool(enabled=True)
        with patch(
            "igris.tools.windows_desktop.sys", SimpleNamespace(platform="win32")
        ):
            for action in ("focus_window", "inspect", "send_keys"):
                kwargs = {"action": action, "window": "Igris - Google Chrome"}
                if action == "send_keys":
                    kwargs["keys"] = "youtube.com"
                res = tool.execute(**kwargs)
                self.assertFalse(res.success)
                self.assertIn("Igris interface window", res.content)

    def test_click_coordinate_and_validation(self):
        tool = WindowsDesktopTool(enabled=True)
        captured = {}

        class _FakeProc:
            def __init__(self, args, **kwargs):
                self.returncode = 0

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def communicate(self, input=None, timeout=None):
                captured["stdin"] = input.decode("utf-8")
                return (
                    b'{"action":"click","status":"invoked","x":420,"y":300,"control":"Play"}',
                    b"",
                )

        with patch(
            "igris.tools.windows_desktop.sys", SimpleNamespace(platform="win32")
        ):
            bad = tool.execute(action="click")
            self.assertFalse(bad.success)
            self.assertIn(
                "Screen coordinates (x, y) or a control_name/control_id", bad.content
            )

            bad2 = tool.execute(action="click", x="not_int", y=100)
            self.assertFalse(bad2.success)
            self.assertIn("integers", bad2.content)

            with (
                patch("igris.tools.windows_desktop.subprocess.Popen", _FakeProc),
                patch(
                    "igris.tools.windows_desktop.subprocess.CREATE_NO_WINDOW",
                    0x08000000,
                    create=True,
                ),
            ):
                ok = tool.execute(action="click", x=420, y=300)
                self.assertTrue(ok.success)
                req = json.loads(captured["stdin"].splitlines()[0])
                self.assertEqual(req["action"], "click")
                self.assertEqual(req["x"], 420)
                self.assertEqual(req["y"], 300)

    def test_screenshot_uses_set_of_marks_and_vision_response(self):
        tool = WindowsDesktopTool(enabled=True, model="qwen3.5:4b")
        fake_inspect = json.dumps(
            {
                "action": "inspect",
                "status": "observed",
                "window": "Calculator",
                "window_rect": [100, 100, 500, 600],
                "controls": [
                    {
                        "name": "Seven",
                        "id": "num7Button",
                        "type": "ControlType.Button",
                        "x": 180,
                        "y": 320,
                        "rect": [150, 300, 210, 340],
                    }
                ],
            }
        )
        fake_capture = {
            "screen_w": 640,
            "screen_h": 480,
            "view_rect": [0, 0, 640, 480],
            "cropped": False,
            "b64": "ZmFrZQ==",
        }

        answer = '{"marker": 1, "x": 999, "y": 999}'

        class _FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps({"message": {"content": answer}}).encode("utf-8")

        with patch(
            "igris.tools.windows_desktop.sys", SimpleNamespace(platform="win32")
        ):
            with patch.object(
                tool,
                "_run_ps",
                return_value=SimpleNamespace(success=True, content=fake_inspect),
            ):
                with (
                    patch(
                        "igris.tools.windows_desktop._capture_annotated_screenshot",
                        return_value=fake_capture,
                    ) as mock_cap,
                    patch(
                        "igris.tools.windows_desktop.ctypes.windll",
                        MagicMock(),
                        create=True,
                    ),
                ):
                    with patch(
                        "igris.tools.windows_desktop.urllib.request.urlopen",
                        return_value=_FakeResp(),
                    ):
                        res = tool.execute(
                            action="screenshot", question="where is button 7?"
                        )
                        for invalid in (
                            '{"marker": 99}',
                            '{"marker": true}',
                            "not json",
                        ):
                            answer = invalid
                            rejected = tool.execute(
                                action="screenshot", question="where is button 7?"
                            )
                            self.assertIsNone(
                                json.loads(rejected.content)["visual_target"]
                            )

        self.assertTrue(res.success)
        self.assertEqual(
            mock_cap.call_args.kwargs["boxes"],
            [{"idx": 1, "rect": [150, 300, 210, 340]}],
        )
        data = json.loads(res.content)
        self.assertEqual(data["window"], "Calculator")
        self.assertEqual(data["screen"], [640, 480])
        self.assertEqual(data["uia_matches"][0]["name"], "Seven")
        self.assertEqual(
            (data["visual_target"]["x"], data["visual_target"]["y"]), (180, 320)
        )

    def test_smooth_cursor_human_interrupt_and_reuse_present_in_ps_script(self):
        from igris.tools.windows_desktop import _UI_AUTOMATION

        self.assertIn("MoveCursorSmooth", _UI_AUTOMATION)
        self.assertIn("WaitForHumanIdle", _UI_AUTOMATION)
        self.assertIn("interrupted_by_user", _UI_AUTOMATION)
        self.assertIn("paused_for_user", _UI_AUTOMATION)
        self.assertIn("reused=$true", _UI_AUTOMATION)

        tool = WindowsDesktopTool(enabled=True)

        class _PauseProc:
            def __init__(self, args, **kwargs):
                self.returncode = 0

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def communicate(self, input=None, timeout=None):
                return (
                    b'{"action":"click","status":"interrupted_by_user","message":'
                    b'"Paused until you finished."}',
                    b"",
                )

        with patch(
            "igris.tools.windows_desktop.sys", SimpleNamespace(platform="win32")
        ):
            with (
                patch("igris.tools.windows_desktop.subprocess.Popen", _PauseProc),
                patch(
                    "igris.tools.windows_desktop.subprocess.CREATE_NO_WINDOW",
                    0x08000000,
                    create=True,
                ),
            ):
                paused = tool.execute(action="click", x=200, y=300)
                self.assertTrue(paused.success)
                self.assertEqual(
                    json.loads(paused.content)["status"], "interrupted_by_user"
                )

    def test_open_app_chatgpt_no_web_fallback_and_handles_ambiguity(
        self,
    ):
        from igris.core.types import ToolResult
        from igris.tools.windows_desktop import _UI_AUTOMATION

        self.assertIn("ambiguous_app", _UI_AUTOMATION)
        self.assertIn("Get-StartApps", _UI_AUTOMATION)
        self.assertIn("[int]$timeoutSeconds = 12", _UI_AUTOMATION)

        tool = WindowsDesktopTool(enabled=True)
        # Installed ChatGPT app succeeds directly -> no web fallback
        installed = ToolResult(
            tool_name="windows_desktop",
            content=(
                '{"action":"open_app","status":"verified","application":"chatgpt",'
                '"window":"ChatGPT - New chat"}'
            ),
            success=True,
        )
        with patch(
            "igris.tools.windows_desktop.sys", SimpleNamespace(platform="win32")
        ):
            with patch.object(tool, "_run_ps", return_value=installed) as run:
                res = tool.execute(action="open_app", application="ChatGPT")
        self.assertTrue(res.success)
        self.assertEqual(run.call_count, 1)
        self.assertTrue(run.call_args.args[0]["check_installed"])
        self.assertEqual(json.loads(res.content)["window"], "ChatGPT - New chat")

        # Ambiguous match returns failure honestly and does NOT fall back to web
        ambig = ToolResult(
            tool_name="windows_desktop",
            content=json.dumps(
                {
                    "action": "open_app",
                    "status": "ambiguous_app",
                    "application": "word",
                    "candidates": ["Word", "WordPad"],
                    "message": (
                        "Multiple Windows apps match 'word': Word, WordPad. Ask which "
                        "one to open."
                    ),
                }
            ),
            success=False,
        )
        with patch(
            "igris.tools.windows_desktop.sys", SimpleNamespace(platform="win32")
        ):
            with patch.object(tool, "_run_ps", return_value=ambig) as run_ambig:
                res_ambig = tool.execute(action="open_app", application="word")
        self.assertFalse(res_ambig.success)
        self.assertEqual(run_ambig.call_count, 1)
        self.assertEqual(json.loads(res_ambig.content)["status"], "ambiguous_app")

    def test_ps_script_prefers_control_over_coords_and_handles_calendar_urls(self):
        from igris.tools.windows_desktop import _UI_AUTOMATION

        self.assertIn(
            (
                "if ($request.action -in 'click','double_click','right_click','move' "
                "-and -not $request.control_name -and -not $request.control_id -and "
                "$null -ne $request.x -and $null -ne $request.y)"
            ),
            _UI_AUTOMATION,
        )
        self.assertIn("calendar.google.com", _UI_AUTOMATION)
        self.assertIn(
            "Google Calendar|Google Docs|Google Sheets|Google Drive|Gmail",
            _UI_AUTOMATION,
        )
        self.assertIn("if ($title) { $out['window'] = $title }", _UI_AUTOMATION)

    def test_list_windows_uses_fast_win32_with_ps_fallback(self):
        from igris.core.types import ToolResult

        tool = WindowsDesktopTool(enabled=True)
        with patch(
            "igris.tools.windows_desktop.sys", SimpleNamespace(platform="win32")
        ):
            with patch(
                "igris.tools.windows_desktop._list_windows_win32",
                return_value=["Taskbar", "Calculator"],
            ):
                with patch.object(tool, "_run_ps") as run_ps:
                    res = tool.execute(action="list_windows")
            self.assertTrue(res.success)
            self.assertEqual(
                json.loads(res.content)["windows"], ["Taskbar", "Calculator"]
            )
            run_ps.assert_not_called()

            # Fallback to PowerShell when Win32 returns None
            ps_res = ToolResult(
                tool_name="windows_desktop",
                content='{"action":"list_windows","status":"observed","windows":["Taskbar"]}',
                success=True,
            )
            with patch(
                "igris.tools.windows_desktop._list_windows_win32", return_value=None
            ):
                with patch.object(tool, "_run_ps", return_value=ps_res) as run_ps:
                    res_fb = tool.execute(action="list_windows")
            self.assertTrue(res_fb.success)
            run_ps.assert_called_once()

    def test_ps_script_appsfolder_fallback_calc_alias_and_quoted_file_arg(self):
        from igris.tools.windows_desktop import _UI_AUTOMATION

        self.assertIn("NameSpace('shell:AppsFolder')", _UI_AUTOMATION)
        self.assertIn(
            "$appAliases -contains $window.Current.Name.ToLowerInvariant()",
            _UI_AUTOMATION,
        )
        self.assertIn("if (-not $hasStrongMatch)", _UI_AUTOMATION)
        self.assertIn(
            "$fileArg = '\"' + $fileArg.Replace('\"', '\"\"') + '\"'", _UI_AUTOMATION
        )
        # list_windows branch runs before C# UserActivity compilation on PS fallback
        # path
        self.assertLess(
            _UI_AUTOMATION.index("if ($request.action -eq 'list_windows')"),
            _UI_AUTOMATION.index("Add-Type -TypeDefinition @'"),
        )


if __name__ == "__main__":
    unittest.main()
