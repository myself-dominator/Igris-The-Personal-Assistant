import re
import shutil
import subprocess
import sys
import unittest

from igris.tools.windows_desktop import _UI_AUTOMATION


class TestWindowsWheelEncoding(unittest.TestCase):
    @unittest.skipUnless(
        sys.platform == "win32" and shutil.which("powershell"),
        "Requires Windows PowerShell",
    )
    def test_signed_wheel_deltas_are_encoded_as_uint32(self):
        match = re.search(
            r"\[uint32\]\(\[int64\]\$delta -band 0x[0-9A-Fa-f]+L?\)", _UI_AUTOMATION
        )
        self.assertIsNotNone(match)
        expression = match.group(0)
        for delta, expected in ((-1200, 4294966096), (-2400, 4294964896), (1200, 1200)):
            with self.subTest(delta=delta):
                result = subprocess.run(
                    [
                        "powershell",
                        "-NoProfile",
                        "-NonInteractive",
                        "-Command",
                        f"$delta = {delta}; {expression}",
                    ],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                self.assertEqual(int(result.stdout.strip()), expected)
