"""Linux desktop delivery via notify-send, PulseAudio, and native PipeWire."""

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


def _audio_snapshot(program: str, *arguments: str) -> list[dict] | None:
    executable = shutil.which(program)
    if not executable:
        return None
    try:
        result = subprocess.run(
            [executable, *arguments],
            check=True,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=2,
        )
        entries = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if not isinstance(entries, list) or any(
        not isinstance(row, dict) for row in entries
    ):
        return None
    return entries


def _pulse_idle() -> bool | None:
    streams = _audio_snapshot("pactl", "--format=json", "list", "sink-inputs")
    return (
        None
        if streams is None
        else all(stream.get("corked") is True for stream in streams)
    )


def _pipewire_idle() -> bool | None:
    objects = _audio_snapshot("pw-dump", "-N")
    if not objects:
        return None
    for obj in objects:
        if obj.get("type") != "PipeWire:Interface:Node":
            continue
        info = obj.get("info")
        if not isinstance(info, dict) or not isinstance(info.get("props"), dict):
            return False
        if info["props"].get("media.class") == "Stream/Output/Audio" and info.get(
            "state"
        ) not in {"suspended", "idle"}:
            return False
    return True


def linux_playback_is_idle() -> bool:
    pulse = _pulse_idle()
    if pulse is False:
        return False
    pipewire = _pipewire_idle()
    return pipewire is not False and (pulse is True or pipewire is True)


def play_linux_notification(wav: bytes) -> bool:
    try:
        with tempfile.NamedTemporaryFile(suffix=".wav") as audio:
            audio.write(wav)
            audio.flush()
            pulse = _pulse_idle()
            pipewire = _pipewire_idle() if pulse is not False else None
            if pulse is False or pipewire is False:
                return False
            paplay = shutil.which("paplay") if pulse is True else None
            pw_play = shutil.which("pw-play") if pipewire is True else None
            if paplay:
                command = [paplay, "--client-name=Igris", audio.name]
            elif pw_play:
                command = [pw_play, audio.name]
            else:
                return False
            result = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=120,
            )
            return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False
