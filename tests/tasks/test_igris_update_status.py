"""Regression checks for scope and provenance of Igris build replies."""

import unittest

from igris import __build_version__
from igris.core.app_status import igris_update_status_reply


class TestIgrisUpdateStatus(unittest.TestCase):
    def test_return_running_build_for_status_questions(self) -> None:
        for text in (
            "whats update about igris app?",
            "Hey Igris, what\u2019s the latest update?",
            "Any update?",
            "Updates?",
            "Igris desktop app version",
            "status of Igris",
            "What version are you?",
            "What is new in Igris?",
        ):
            with self.subTest(text=text):
                self.assertIn(
                    f"Igris build {__build_version__}",
                    igris_update_status_reply(text) or "",
                )

    def test_leave_other_subjects_and_actions_to_their_own_routes(self) -> None:
        for text in (
            "What is the latest Android OS update?",
            "What is the update about WhatsApp?",
            "Any update on it?",
            "Update Igris",
            "check for app updates",
            "run WinGet updates",
            "update Linux packages",
            "Track new updates from Igris on YouTube",
        ):
            with self.subTest(text=text):
                self.assertIsNone(igris_update_status_reply(text))
