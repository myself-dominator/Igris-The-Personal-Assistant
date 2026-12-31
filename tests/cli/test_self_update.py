"""Smoke tests for `igris self-update`.

Focus on the surface that's easy to corrupt (output formatting, exit
codes, --check short-circuit). We don't actually run pip/uv from a
unit test; the subprocess call is mocked.
"""

from __future__ import annotations

from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from igris.cli._install_detect import PROJECT_BRANCH, PROJECT_REPOSITORY, InstallInfo
from igris.cli.self_update_cmd import self_update


def _mock_info(kind: str = "pypi") -> InstallInfo:
    return InstallInfo(
        kind=kind,
        upgrade_command={
            "pypi": "pip install --upgrade igris",
            "uv-tool": "uv tool upgrade igris",
            "editable-git": "igris self-update",
            "unknown": "pip install --upgrade igris",
        }[kind],
        repo_root=Path("/tmp/repo with spaces") if kind == "editable-git" else None,
    )


def test_check_flag_prints_command_and_exits_clean():
    with patch(
        "igris.cli.self_update_cmd.detect_install",
        return_value=_mock_info("pypi"),
    ):
        runner = CliRunner()
        result = runner.invoke(self_update, ["--check"])
    assert result.exit_code == 0
    assert "pip install --upgrade igris" in result.output
    assert "Install method: pypi" in result.output


@pytest.mark.parametrize("kind", ["pypi", "editable-git"])
def test_check_does_not_invoke_subprocess(kind):
    with (
        patch(
            "igris.cli.self_update_cmd.detect_install",
            return_value=_mock_info(kind),
        ),
        patch("igris.cli.self_update_cmd.subprocess.run") as mock_run,
    ):
        CliRunner().invoke(self_update, ["--check"])
    mock_run.assert_not_called()


def test_yes_skips_confirmation_and_runs():
    mock_proc = MagicMock(returncode=0)
    with (
        patch(
            "igris.cli.self_update_cmd.detect_install",
            return_value=_mock_info("pypi"),
        ),
        patch(
            "igris.cli.self_update_cmd.subprocess.run",
            return_value=mock_proc,
        ) as mock_run,
    ):
        result = CliRunner().invoke(self_update, ["-y"])
    assert result.exit_code == 0
    mock_run.assert_called_once()
    # PyPI path uses shlex.split (no shell=True)
    args, kwargs = mock_run.call_args
    assert kwargs.get("shell") is not True
    assert args[0] == ["pip", "install", "--upgrade", "igris"]


def _branch_responses(branch: str, shallow: str) -> list[CompletedProcess]:
    return [
        CompletedProcess([], 0, stdout=f"{branch}\n", stderr=""),
        CompletedProcess([], 0, stdout=f"{shallow}\n", stderr=""),
        CompletedProcess([], 0, stdout="", stderr=""),
        CompletedProcess([], 0, stdout="", stderr=""),
        CompletedProcess([], 0, stdout="", stderr=""),
    ]


@pytest.mark.parametrize("branch", ["Master", "Test"])
@pytest.mark.parametrize("shallow", ["true", "false"])
def test_editable_git_repairs_history_and_rebuilds_active_venv(
    monkeypatch, branch, shallow
):
    """Recover tags and update along the checkout's own supported branch."""
    monkeypatch.setattr("igris.cli.self_update_cmd.sys.prefix", "/managed venv")
    monkeypatch.setattr(
        "igris.cli.self_update_cmd.sys.executable", "/managed venv/bin/python"
    )
    with (
        patch(
            "igris.cli.self_update_cmd.detect_install",
            return_value=_mock_info("editable-git"),
        ),
        patch(
            "igris.cli.self_update_cmd.subprocess.run",
            side_effect=_branch_responses(branch, shallow),
        ) as mock_run,
    ):
        result = CliRunner().invoke(self_update, ["-y"])
    assert result.exit_code == 0, result.output
    commands = [call.args[0] for call in mock_run.call_args_list]
    assert commands[0] == ["git", "symbolic-ref", "--quiet", "--short", "HEAD"]
    assert commands[1] == ["git", "rev-parse", "--is-shallow-repository"]
    assert commands[2] == ["git", "fetch", "--tags"] + (
        ["--unshallow"] if shallow == "true" else []
    ) + [PROJECT_REPOSITORY]
    assert commands[3] == ["git", "pull", "--ff-only", PROJECT_REPOSITORY, branch]
    assert commands[4] == [
        "uv",
        "sync",
        "--python",
        "/managed venv/bin/python",
        "--inexact",
        "--reinstall-package",
        "igris",
    ]
    for call in mock_run.call_args_list:
        assert call.kwargs.get("shell") is not True
        assert call.kwargs["cwd"] == _mock_info("editable-git").repo_root
    assert mock_run.call_args.kwargs["env"]["UV_PROJECT_ENVIRONMENT"] == "/managed venv"


def test_editable_git_rejects_detached_head_and_unknown_branch():
    detached = CompletedProcess([], 1, stdout="", stderr="")
    with (
        patch(
            "igris.cli.self_update_cmd.detect_install",
            return_value=_mock_info("editable-git"),
        ),
        patch(
            "igris.cli.self_update_cmd.subprocess.run", return_value=detached
        ) as mock_run,
    ):
        result = CliRunner().invoke(self_update, ["-y"])
    assert result.exit_code != 0
    assert "Detached HEAD" in result.output
    assert mock_run.call_count == 1

    unknown = CompletedProcess([], 0, stdout="feature/custom\n", stderr="")
    with (
        patch(
            "igris.cli.self_update_cmd.detect_install",
            return_value=_mock_info("editable-git"),
        ),
        patch(
            "igris.cli.self_update_cmd.subprocess.run", return_value=unknown
        ) as mock_run,
    ):
        result = CliRunner().invoke(self_update, ["-y"])
    assert result.exit_code != 0
    assert "Unsupported branch 'feature/custom'" in result.output
    assert mock_run.call_count == 1


def test_editable_global_install_rebuilds_running_interpreter(monkeypatch):
    monkeypatch.setattr("igris.cli.self_update_cmd.sys.prefix", "/global python")
    monkeypatch.setattr("igris.cli.self_update_cmd.sys.base_prefix", "/global python")
    monkeypatch.setattr(
        "igris.cli.self_update_cmd.sys.executable", "/global python/python"
    )
    with (
        patch(
            "igris.cli.self_update_cmd.detect_install",
            return_value=_mock_info("editable-git"),
        ),
        patch(
            "igris.cli.self_update_cmd.subprocess.run",
            side_effect=_branch_responses(PROJECT_BRANCH, "false"),
        ) as mock_run,
    ):
        result = CliRunner().invoke(self_update, ["-y"])

    assert result.exit_code == 0
    assert mock_run.call_args.args[0] == [
        "uv",
        "pip",
        "install",
        "--python",
        "/global python/python",
        "--reinstall-package",
        "igris",
        "-e",
        ".",
    ]


@pytest.mark.parametrize("failed_step", [0, 1, 2, 3, 4])
def test_editable_upgrade_stops_on_failure(monkeypatch, failed_step):
    monkeypatch.setattr("igris.cli.self_update_cmd.sys.prefix", "/managed venv")
    ok_steps = [
        CompletedProcess([], 0, stdout="Master\n", stderr=""),
        CompletedProcess([], 0, stdout="true\n", stderr=""),
        CompletedProcess([], 0, stdout="", stderr=""),
        CompletedProcess([], 0, stdout="", stderr=""),
    ]
    responses = ok_steps[:failed_step] + [
        CompletedProcess([], 7, stdout="", stderr="failed")
    ]
    with (
        patch(
            "igris.cli.self_update_cmd.detect_install",
            return_value=_mock_info("editable-git"),
        ),
        patch("igris.cli.self_update_cmd.subprocess.run", side_effect=responses) as run,
    ):
        result = CliRunner().invoke(self_update, ["-y"])
    assert result.exit_code == 7
    assert run.call_count == failed_step + 1
    assert "Upgrade complete" not in result.output


def test_failed_upgrade_propagates_exit_code():
    mock_proc = MagicMock(returncode=3)
    with (
        patch(
            "igris.cli.self_update_cmd.detect_install",
            return_value=_mock_info("pypi"),
        ),
        patch(
            "igris.cli.self_update_cmd.subprocess.run",
            return_value=mock_proc,
        ),
    ):
        result = CliRunner().invoke(self_update, ["-y"])
    assert result.exit_code == 3


def test_unknown_install_kind_warns_but_proceeds():
    mock_proc = MagicMock(returncode=0)
    with (
        patch(
            "igris.cli.self_update_cmd.detect_install",
            return_value=_mock_info("unknown"),
        ),
        patch(
            "igris.cli.self_update_cmd.subprocess.run",
            return_value=mock_proc,
        ),
    ):
        result = CliRunner().invoke(self_update, ["-y"])
    assert result.exit_code == 0
    assert "Could not determine install method" in result.output


def test_decline_confirmation_exits_nonzero():
    with (
        patch(
            "igris.cli.self_update_cmd.detect_install",
            return_value=_mock_info("pypi"),
        ),
        patch("igris.cli.self_update_cmd.subprocess.run") as mock_run,
    ):
        result = CliRunner().invoke(self_update, input="n\n")
    assert result.exit_code == 1
    assert "Aborted" in result.output
    mock_run.assert_not_called()
