"""Screen capture for vision input (``igris ask --screen``).

Captures the primary monitor to a temporary PNG so it can be handed to a
vision-capable model. On Windows this uses the built-in .NET
``System.Drawing`` stack (no third-party dependency). On Linux and macOS it
tries ``mss`` first, then supported native OS capture commands when available.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

# PowerShell: capture the PRIMARY monitor (more legible for a vision model
# than a downscaled multi-monitor grab). {path} is filled in with forward
# slashes, which .NET accepts on Windows and which avoids backslash escaping.
_PS_CAPTURE = """
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$b = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
$bmp = New-Object System.Drawing.Bitmap($b.Width, $b.Height)
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.CopyFromScreen($b.X, $b.Y, 0, 0, $bmp.Size)
$bmp.Save("{path}", [System.Drawing.Imaging.ImageFormat]::Png)
$g.Dispose(); $bmp.Dispose()
"""


def _unlink_quietly(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _is_nonempty_file(path: str) -> bool:
    return os.path.exists(path) and os.path.getsize(path) > 0


def _native_capture_commands(path: str) -> list[list[str]]:
    """Return supported native OS screenshot commands for non-Windows hosts."""
    candidates: list[list[str]] = []
    if sys.platform == "darwin":
        if shutil.which("screencapture"):
            candidates.append(["screencapture", "-x", path])
        return candidates

    if sys.platform.startswith("linux"):
        if os.environ.get("WAYLAND_DISPLAY") and shutil.which("grim"):
            candidates.append(["grim", path])
        if os.environ.get("DISPLAY"):
            if shutil.which("scrot"):
                candidates.append(["scrot", "-o", path])
            if shutil.which("gnome-screenshot"):
                candidates.append(["gnome-screenshot", "-f", path])
    return candidates


def capture_screen_to_temp() -> str:
    """Capture the screen to a temp PNG and return its absolute path.

    Raises ``RuntimeError`` with actionable guidance if capture fails or the
    platform has no available backend. Cleans up the temp file on failure.
    """
    fd, path = tempfile.mkstemp(prefix="jarvis_screen_", suffix=".png")
    os.close(fd)

    if sys.platform.startswith("win"):
        script = _PS_CAPTURE.replace("{path}", path.replace("\\", "/"))
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True,
                text=True,
                timeout=30,
            )
        except Exception as exc:  # noqa: BLE001
            _unlink_quietly(path)
            raise RuntimeError(f"screen capture failed: {exc}") from exc
        if proc.returncode != 0 or not _is_nonempty_file(path):
            _unlink_quietly(path)
            raise RuntimeError(
                "screen capture failed: "
                + (proc.stderr.strip() or "empty image written")
            )
        return path

    errors: list[str] = []

    # Non-Windows primary: mss (declared on desktop/server/pdf/memory-pdf).
    try:
        import mss  # type: ignore

        with mss.mss() as sct:
            sct.shot(mon=-1, output=path)
        if _is_nonempty_file(path):
            return path
        errors.append("mss wrote an empty image")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"mss: {exc}")

    # Non-Windows fallback: supported native OS capture utilities.
    for cmd in _native_capture_commands(path):
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=30,
            )
            if proc.returncode == 0 and _is_nonempty_file(path):
                return path
            detail = proc.stderr.strip() or f"exit {proc.returncode}"
            errors.append(f"{cmd[0]}: {detail}")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{cmd[0]}: {exc}")

    _unlink_quietly(path)
    joined = "; ".join(errors) if errors else "no backend available"
    raise RuntimeError(
        "screen capture on this platform needs 'mss' "
        "(try: uv sync --extra desktop, or pip install mss) "
        "or a native tool (macOS screencapture; Linux grim/scrot/gnome-screenshot). "
        f"Details: {joined}"
    )


__all__ = ["capture_screen_to_temp"]
