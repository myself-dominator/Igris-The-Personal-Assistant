import subprocess
from unittest.mock import Mock

from igris.tools.windows_desktop import WindowsDesktopTool, _powershell_error


def test_clixml_error_extracts_error_and_ignores_progress():
    error = (
        b'#< CLIXML\r\n<Objs xmlns="http://schemas.microsoft.com/powershell/2004/04">'
        b'<S S="progress">Preparing modules</S>'
        b'<S S="Error">Window changed._x000D__x000A_</S></Objs>'
    )
    assert _powershell_error(error) == "Window changed."


def test_malformed_clixml_has_readable_fallback():
    assert (
        _powershell_error(b"#< CLIXML\n<Objs")
        == "Windows helper returned an unreadable error."
    )


def test_waiting_action_is_killed_after_stop():
    tool = WindowsDesktopTool(enabled=True)
    process = Mock()

    def wait_once(*, input, timeout):
        assert input == b"request"
        tool.close()
        raise subprocess.TimeoutExpired("powershell", timeout)

    process.communicate.side_effect = wait_once
    process.kill.side_effect = lambda: setattr(process.communicate, "side_effect", None)

    result = tool._wait(process, b"request")

    assert not result.success
    assert result.content == "Windows action stopped."
    process.kill.assert_called_once()


def test_waiting_action_can_finish_without_resending_its_input():
    tool = WindowsDesktopTool(enabled=True)
    process = Mock(returncode=0)
    process.communicate.side_effect = [
        subprocess.TimeoutExpired("powershell", 0.25),
        (b'{"action":"invoke","status":"invoked"}', b""),
    ]

    result = tool._wait(process, b"request")

    assert result.success
    assert result.content == '{"action":"invoke","status":"invoked"}'
    assert process.communicate.call_args_list[1].kwargs["input"] is None
    process.kill.assert_not_called()


def test_helper_without_action_receipt_does_not_report_success():
    tool = WindowsDesktopTool(enabled=True)
    process = Mock(returncode=0)
    process.communicate.return_value = (b"", b"")

    result = tool._wait(process, b"request")

    assert not result.success
    assert result.content == "Windows returned no action result."
