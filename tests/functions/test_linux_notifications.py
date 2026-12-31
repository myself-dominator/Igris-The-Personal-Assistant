from unittest import TestCase
from unittest.mock import patch

from igris.functions import linux_notifications


class TestLinuxAudio(TestCase):
    def test_native_pipewire_output_prevents_speech(self) -> None:
        info = {"props": {"media.class": "Stream/Output/Audio"}, "state": "running"}
        graph = [{"type": "PipeWire:Interface:Node", "info": info}]
        with patch.object(
            linux_notifications, "_audio_snapshot", side_effect=[[], graph, None, graph]
        ):
            self.assertFalse(linux_notifications.linux_playback_is_idle())
            info["state"] = "idle"
            self.assertTrue(linux_notifications.linux_playback_is_idle())

    def test_native_pipewire_can_play_without_pulseaudio_tools(self) -> None:
        def locate(program: str) -> str | None:
            return "/usr/bin/pw-play" if program == "pw-play" else None

        with (
            patch.object(linux_notifications, "_pulse_idle", return_value=None),
            patch.object(linux_notifications, "_pipewire_idle", return_value=True),
            patch.object(linux_notifications.shutil, "which", side_effect=locate),
            patch.object(linux_notifications.subprocess, "run") as run,
        ):
            run.return_value.returncode = 0
            self.assertTrue(linux_notifications.play_linux_notification(b"test audio"))
            command = run.call_args.args[0]
            self.assertEqual(command[0], "/usr/bin/pw-play")
            self.assertTrue(command[1].endswith(".wav"))
