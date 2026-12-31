"""Tests for cross-platform screen capture (``igris.cli._screen``)."""

from __future__ import annotations

import os
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from igris.cli import _screen

_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _track_mkstemp(tmp_path: Path, created: list[str], monkeypatch: pytest.MonkeyPatch):
    def fake_mkstemp(prefix: str = "", suffix: str = ""):
        p = tmp_path / f"{prefix}shot{suffix}"
        p.write_bytes(b"")
        created.append(str(p))
        return os.open(p, os.O_RDWR), str(p)

    monkeypatch.setattr(_screen.tempfile, "mkstemp", fake_mkstemp)


def test_windows_capture_success(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    created: list[str] = []
    _track_mkstemp(tmp_path, created, monkeypatch)
    monkeypatch.setattr(_screen.sys, "platform", "win32")

    def fake_run(cmd, **_kwargs):
        assert cmd[0] == "powershell"
        Path(created[0]).write_bytes(_TINY_PNG)
        return types.SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(_screen.subprocess, "run", fake_run)
    out = _screen.capture_screen_to_temp()
    assert out == created[0]
    assert Path(out).read_bytes() == _TINY_PNG


def test_windows_capture_failure_cleans_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    created: list[str] = []
    _track_mkstemp(tmp_path, created, monkeypatch)
    monkeypatch.setattr(_screen.sys, "platform", "win32")
    monkeypatch.setattr(
        _screen.subprocess,
        "run",
        lambda *_a, **_kw: types.SimpleNamespace(returncode=1, stderr="boom"),
    )
    with pytest.raises(RuntimeError, match="boom"):
        _screen.capture_screen_to_temp()
    assert not Path(created[0]).exists()


def test_non_windows_uses_mss_primary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    created: list[str] = []
    _track_mkstemp(tmp_path, created, monkeypatch)
    monkeypatch.setattr(_screen.sys, "platform", "linux")

    class _FakeSct:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def shot(self, *, mon: int, output: str) -> None:
            assert mon == -1
            Path(output).write_bytes(_TINY_PNG)

    fake_mss = types.SimpleNamespace(mss=lambda: _FakeSct())
    monkeypatch.setitem(sys.modules, "mss", fake_mss)

    out = _screen.capture_screen_to_temp()
    assert out == created[0]
    assert Path(out).read_bytes() == _TINY_PNG


def test_macos_falls_back_to_screencapture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    created: list[str] = []
    _track_mkstemp(tmp_path, created, monkeypatch)
    monkeypatch.setattr(_screen.sys, "platform", "darwin")
    monkeypatch.setitem(sys.modules, "mss", None)
    monkeypatch.setattr(
        _screen.shutil,
        "which",
        lambda name: "/usr/sbin/screencapture" if name == "screencapture" else None,
    )
    seen: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        seen.append(cmd)
        Path(cmd[-1]).write_bytes(_TINY_PNG)
        return types.SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(_screen.subprocess, "run", fake_run)
    out = _screen.capture_screen_to_temp()
    assert seen == [["screencapture", "-x", created[0]]]
    assert Path(out).read_bytes() == _TINY_PNG


def test_linux_wayland_falls_back_to_grim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    created: list[str] = []
    _track_mkstemp(tmp_path, created, monkeypatch)
    monkeypatch.setattr(_screen.sys, "platform", "linux")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.setitem(sys.modules, "mss", None)
    monkeypatch.setattr(
        _screen.shutil,
        "which",
        lambda name: "/usr/bin/grim" if name == "grim" else None,
    )

    def fake_run(cmd, **_kwargs):
        assert cmd == ["grim", created[0]]
        Path(cmd[-1]).write_bytes(_TINY_PNG)
        return types.SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(_screen.subprocess, "run", fake_run)
    out = _screen.capture_screen_to_temp()
    assert Path(out).read_bytes() == _TINY_PNG


def test_linux_x11_falls_back_to_scrot_when_mss_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    created: list[str] = []
    _track_mkstemp(tmp_path, created, monkeypatch)
    monkeypatch.setattr(_screen.sys, "platform", "linux")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setenv("DISPLAY", ":99")

    class _BrokenSct:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def shot(self, **_kw):
            raise RuntimeError("display failed")

    monkeypatch.setitem(sys.modules, "mss", types.SimpleNamespace(mss=_BrokenSct))
    monkeypatch.setattr(
        _screen.shutil,
        "which",
        lambda name: "/usr/bin/scrot" if name == "scrot" else None,
    )

    def fake_run(cmd, **_kwargs):
        assert cmd == ["scrot", "-o", created[0]]
        Path(cmd[-1]).write_bytes(_TINY_PNG)
        return types.SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(_screen.subprocess, "run", fake_run)
    out = _screen.capture_screen_to_temp()
    assert Path(out).read_bytes() == _TINY_PNG


def test_no_backend_cleans_temp_and_mentions_mss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    created: list[str] = []
    _track_mkstemp(tmp_path, created, monkeypatch)
    monkeypatch.setattr(_screen.sys, "platform", "linux")
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setitem(sys.modules, "mss", None)
    monkeypatch.setattr(_screen.shutil, "which", lambda _name: None)

    with pytest.raises(RuntimeError, match="mss"):
        _screen.capture_screen_to_temp()
    assert not Path(created[0]).exists()


def test_ask_cleans_temp_screenshot_after_encoding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import importlib

    from click.testing import CliRunner

    ask_mod = importlib.import_module("igris.cli.ask")

    shot = tmp_path / "ask_shot.png"
    shot.write_bytes(_TINY_PNG)
    monkeypatch.setattr(_screen, "capture_screen_to_temp", lambda: str(shot))
    monkeypatch.setattr(ask_mod, "print_banner", lambda **_kw: None)
    monkeypatch.setattr(ask_mod, "load_config", MagicMock(side_effect=SystemExit(0)))

    runner = CliRunner()
    result = runner.invoke(ask_mod.ask, ["--screen", "describe this"])
    assert result.exit_code == 0
    assert not shot.exists()
