"""Linux desktop delivery through the local notification and audio services."""

import json
import shutil
import subprocess
import tempfile
from html import escape


def linux_notification_available() -> bool:
    return shutil.which("notify-send") is not None


def send_linux_notification(title: str, body: str) -> dict[str, object]:
    executable = shutil.which("notify-send")
    if not executable:
        return {"enabled": False, "status": "notify_send_unavailable"}
    try:
        result = subprocess.run(
            [
                executable,
                "--app-name=Igris",
                "--hint=boolean:suppress-sound:true",
                "--",
                title[:120],
                escape(body[:240]),
            ],
            check=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=4,
        )
    except (OSError, subprocess.SubprocessError):
        return {"enabled": True, "status": "error"}
    return {
        "enabled": True,
        "status": "delivered_native" if result.returncode == 0 else "error",
    }


def linux_playback_is_idle() -> bool:
    executable = shutil.which("pactl")
    if not executable:
        return False
    try:
        result = subprocess.run(
            [executable, "--format=json", "list", "sink-inputs"],
            check=True,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=2,
        )
        streams = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return False
    return isinstance(streams, list) and all(
        isinstance(stream, dict) and stream.get("corked") is True for stream in streams
    )


def play_linux_notification(wav: bytes) -> bool:
    executable = shutil.which("paplay")
    if not executable:
        return False
    try:
        with tempfile.NamedTemporaryFile(suffix=".wav") as audio:
            audio.write(wav)
            audio.flush()
            if not linux_playback_is_idle():
                return False
            result = subprocess.run(
                [executable, "--client-name=Igris", audio.name],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=120,
            )
            return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False
