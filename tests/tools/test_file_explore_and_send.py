"""Tests for FileExploreTool, SendMessageTool, and laptop_files_agent template."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from igris.agents.manager import AgentManager
from igris.tools.file_explore import FileExploreTool
from igris.tools.file_write import FileWriteTool
from igris.tools.send_message_tool import SendMessageTool


class TestFileExploreTool(unittest.TestCase):
    def test_recursive_pages_keep_each_entry_with_its_actual_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "alpha" / "nested").mkdir(parents=True)
            (root / "beta").mkdir()
            for relative in (
                "root.txt",
                "alpha/same.txt",
                "alpha/nested/deep.txt",
                "beta/same.txt",
            ):
                (root / relative).touch()
            tool = FileExploreTool(allowed_dirs=[tmp])
            first = tool.execute(action="list", path=tmp, depth=3, max_entries=3)
            self.assertIn(str(root / "root.txt"), first.content)
            self.assertNotIn(str(root / "alpha" / "same.txt"), first.content)
            self.assertEqual(first.metadata["next_offset"], 3)
            remaining = tool.execute(action="list", path=tmp, depth=3, offset=3)
            self.assertIn(
                f"Folder {root / 'alpha'} (1 direct folders, 1 direct files)",
                remaining.content,
            )
            self.assertIn(
                f"Folder {root / 'beta'} (0 direct folders, 1 direct files)",
                remaining.content,
            )
            self.assertIn(
                str(root / "alpha" / "nested" / "deep.txt"), remaining.content
            )
            self.assertEqual(remaining.metadata["files"], 4)
            self.assertIsNone(remaining.metadata["next_offset"])

    def test_file_write_uses_default_dir_for_bare_filename(self):
        with tempfile.TemporaryDirectory() as tmp:
            docs_dir = Path(tmp) / "Documents"
            docs_dir.mkdir()
            tool = FileWriteTool(default_dir=str(docs_dir))
            res = tool.execute(path="igris_notes.txt", content="Saved in docs")
            self.assertTrue(res.success)
            self.assertTrue((docs_dir / "igris_notes.txt").exists())
            self.assertEqual(
                (docs_dir / "igris_notes.txt").read_text(encoding="utf-8"),
                "Saved in docs",
            )

    def test_list_find_search_read_and_block_sensitive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sub = root / "notes"
            sub.mkdir()
            sample = sub / "project_plan.txt"
            sample.write_text(
                "Launch milestone: build laptop agent\nStep 2: verify\n",
                encoding="utf-8",
            )
            secret = sub / ".env"
            secret.write_text("API_KEY=secret123\n", encoding="utf-8")

            tool = FileExploreTool(allowed_dirs=[str(root)])

            listed = tool.execute(action="list", path=str(root), depth=2)
            self.assertTrue(listed.success)
            self.assertIn("project_plan.txt", listed.content)
            self.assertNotIn("API_KEY", listed.content)

            found = tool.execute(action="find", path=str(root), pattern="*.txt")
            self.assertTrue(found.success)
            self.assertIn("project_plan.txt", found.content)

            hits = tool.execute(
                action="search_content", path=str(root), query="milestone"
            )
            self.assertTrue(hits.success)
            self.assertIn("project_plan.txt:1:", hits.content)

            read_ok = tool.execute(action="read", path=str(sample))
            self.assertTrue(read_ok.success)
            self.assertIn("build laptop agent", read_ok.content)

            read_secret = tool.execute(action="read", path=str(secret))
            self.assertFalse(read_secret.success)
            self.assertIn("sensitive", read_secret.content.lower())

            depth1 = tool.execute(path=str(root))
            self.assertTrue(depth1.success)
            self.assertEqual(depth1.metadata["folders"], 1)
            self.assertEqual(depth1.metadata["files"], 0)
            self.assertNotIn("project_plan.txt", depth1.content)

    def test_locations_respects_allowed_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            tool = FileExploreTool(allowed_dirs=[tmp])
            res = tool.execute(action="locations")
            self.assertTrue(res.success)


class TestSendMessageTool(unittest.TestCase):
    def test_status_reads_gmail_imap_and_blocks_sensitive_attachment(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp) / "cfg"
            (cfg_dir / "connectors").mkdir(parents=True)
            (cfg_dir / "connectors" / "gmail_imap.json").write_text(
                json.dumps(
                    {
                        "email": "me@gmail.com",
                        "password": "app-pw",
                        "imap_host": "imap.gmail.com",
                    }
                ),
                encoding="utf-8",
            )
            secret = Path(tmp) / ".env"
            secret.write_text("SECRET=1\n", encoding="utf-8")

            with patch("igris.tools.send_message_tool.DEFAULT_CONFIG_DIR", cfg_dir):
                tool = SendMessageTool(allowed_dirs=[tmp])
                status = tool.execute(action="status")
                self.assertTrue(status.success)
                self.assertIn("me@gmail.com", status.content)
                self.assertTrue(status.metadata["email_ready"])

                blocked = tool.execute(
                    action="send",
                    recipient="friend@example.com",
                    content="Here is env",
                    attachments=[str(secret)],
                )
                self.assertFalse(blocked.success)
                self.assertIn("sensitive", blocked.content.lower())

    def test_send_email_with_attachment_via_mocked_smtp(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp) / "cfg"
            (cfg_dir / "connectors").mkdir(parents=True)
            (cfg_dir / "connectors" / "gmail_imap.json").write_text(
                json.dumps(
                    {
                        "email": "me@gmail.com",
                        "password": "app-pw",
                        "imap_host": "imap.gmail.com",
                    }
                ),
                encoding="utf-8",
            )
            note = Path(tmp) / "report.txt"
            note.write_text("Quarterly summary content", encoding="utf-8")

            smtp_instance = MagicMock()
            smtp_cm = MagicMock()
            smtp_cm.__enter__.return_value = smtp_instance
            smtp_cm.__exit__.return_value = False

            with patch("igris.tools.send_message_tool.DEFAULT_CONFIG_DIR", cfg_dir):
                with patch(
                    "igris.tools.send_message_tool.smtplib.SMTP", return_value=smtp_cm
                ):
                    tool = SendMessageTool(allowed_dirs=[tmp])
                    res = tool.execute(
                        action="send",
                        recipient="peer@example.com",
                        subject="Report",
                        content="Please review.",
                        attachments=[str(note)],
                    )

            self.assertTrue(res.success)
            self.assertIn("peer@example.com", res.content)
            self.assertIn("report.txt", res.content)
            smtp_instance.starttls.assert_called_once()
            smtp_instance.login.assert_called_once_with("me@gmail.com", "app-pw")
            smtp_instance.send_message.assert_called_once()


class TestLaptopFilesTemplate(unittest.TestCase):
    def test_template_exists_and_creates_agent(self):
        templates = AgentManager.list_templates()
        tpl = next((t for t in templates if t.get("id") == "laptop_files_agent"), None)
        self.assertIsNotNone(tpl)
        self.assertIn("file_explore", tpl["tools"])
        self.assertIn("send_message", tpl["tools"])

        with tempfile.TemporaryDirectory() as tmp:
            mgr = AgentManager(os.path.join(tmp, "agents.db"))
            try:
                agent = mgr.create_from_template(
                    "laptop_files_agent", "Files & Share Agent"
                )
                self.assertEqual(agent["name"], "Files & Share Agent")
                self.assertIn("file_explore", agent["config"]["tools"])
                self.assertIn("send_message", agent["config"]["tools"])
            finally:
                mgr._conn.close()


if __name__ == "__main__":
    unittest.main()
