"""Focused tests for Windows Core Audio peak-meter idle detection."""

from __future__ import annotations

import builtins
import subprocess
import sys
import types
from unittest.mock import patch

import pytest

from igris.tasks import windows_audio


def test_windows_playback_uses_native_probe_when_available(monkeypatch) -> None:
    fake_mod = types.ModuleType("igris_rust")
    fake_mod.windows_playback_is_idle = lambda: True  # type: ignore[attr-defined]
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "igris_rust", fake_mod)
    assert windows_audio.windows_playback_is_idle() is True

    fake_mod.windows_playback_is_idle = lambda: False  # type: ignore[attr-defined]
    assert windows_audio.windows_playback_is_idle() is False


def test_windows_playback_ps_fallback_fails_closed(monkeypatch) -> None:
    real_import = builtins.__import__

    def block_native(name, *args, **kwargs):
        if name == "igris_rust":
            raise ImportError("no native wheel")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(builtins, "__import__", block_native)
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)

    with patch(
        "igris.tasks.windows_audio.subprocess.run",
        return_value=subprocess.CompletedProcess([], 0, stdout="True\n", stderr=""),
    ):
        assert windows_audio.windows_playback_is_idle() is True

    with patch(
        "igris.tasks.windows_audio.subprocess.run",
        return_value=subprocess.CompletedProcess([], 0, stdout="False\n", stderr=""),
    ):
        assert windows_audio.windows_playback_is_idle() is False

    with patch(
        "igris.tasks.windows_audio.subprocess.run",
        return_value=subprocess.CompletedProcess([], 0, stdout="True\n", stderr="warn"),
    ):
        assert windows_audio.windows_playback_is_idle() is False

    with patch(
        "igris.tasks.windows_audio.subprocess.run",
        return_value=subprocess.CompletedProcess([], 1, stdout="True\n", stderr=""),
    ):
        assert windows_audio.windows_playback_is_idle() is False

    with patch(
        "igris.tasks.windows_audio.subprocess.run",
        side_effect=subprocess.TimeoutExpired("powershell.exe", 8),
    ):
        assert windows_audio.windows_playback_is_idle() is False


def test_non_windows_non_linux_fails_closed(monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    assert windows_audio.windows_playback_is_idle() is False


@pytest.mark.skipif(sys.platform != "win32", reason="Requires Windows PowerShell")
def test_powershell_probe_compiles_and_evaluates_silence_window() -> None:
    # Extract the exact C# definition from _PROBE and unit-test its helpers live.
    marker_start = "Add-Type -TypeDefinition @'\n"
    marker_end = "\n'@"
    i = windows_audio._PROBE.index(marker_start) + len(marker_start)
    j = windows_audio._PROBE.index(marker_end, i)
    csharp = windows_audio._PROBE[i:j]
    script = (
        "$ErrorActionPreference = 'Stop'\n"
        "Add-Type -TypeDefinition @'\n"
        f"{csharp}\n"
        "'@\n"
        "$checks = @(\n"
        "  [IgrisWindowsAudio]::PeakIsSilent([float]0.0),\n"
        "  [IgrisWindowsAudio]::PeakIsSilent([float]-0.0),\n"
        "  [IgrisWindowsAudio]::PeakIsSilent([float]2.32830644e-10),\n"
        "  [IgrisWindowsAudio]::PeakIsSilent([float]1e-6),\n"
        "  (-not [IgrisWindowsAudio]::PeakIsSilent([float]1.1e-6)),\n"
        "  (-not [IgrisWindowsAudio]::PeakIsSilent([float]1e-5)),\n"
        "  (-not [IgrisWindowsAudio]::PeakIsSilent([float]0.25)),\n"
        "  (-not [IgrisWindowsAudio]::PeakIsSilent([float]-0.001)),\n"
        "  (-not [IgrisWindowsAudio]::PeakIsSilent([float]::NaN)),\n"
        "  (-not [IgrisWindowsAudio]::PeakIsSilent([float]::PositiveInfinity))\n"
        ")\n"
        "if ($checks -contains $false) { throw 'PeakIsSilent failed' }\n"
        "$n = 0; $slept = 0\n"
        "$allSilent = [IgrisWindowsAudio]::ConfirmSilentWindow(\n"
        "  5, 110, { $script:n++; return $true }, { param($m) $script:slept += $m }\n"
        ")\n"
        "if (-not $allSilent -or $n -ne 5 -or $slept -ne 440) { throw 'window ok' }\n"
        "$n = 0; $slept = 0\n"
        "$busyFirst = [IgrisWindowsAudio]::ConfirmSilentWindow(\n"
        "  5, 110, { $script:n++; return $false }, { param($m) $script:slept += $m }\n"
        ")\n"
        "if ($busyFirst -or $n -ne 1 -or $slept -ne 0) { throw 'busy first' }\n"
        "$n = 0\n"
        "$lateBurst = [IgrisWindowsAudio]::ConfirmSilentWindow(\n"
        "  5, 110, { $script:n++; return ($script:n -lt 5) }, { param($m) }\n"
        ")\n"
        "if ($lateBurst -or $n -ne 5) { throw 'late burst' }\n"
        "$live = [IgrisWindowsAudio]::CanSpeak()\n"
        "Write-Output ('OK;LIVE=' + $live)\n"
    )
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        timeout=15,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr!r} stdout={proc.stdout!r}"
    assert "OK;LIVE=" in proc.stdout
