"""Tests for live news handling in WebSearchTool."""

from __future__ import annotations

import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from igris.tools.web_search import (
    WebSearchTool,
    _extract_news_topic,
    _is_news_query,
)

_SAMPLE_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Top stories - Google News</title>
    <item>
      <title>Global Summit Concludes With Trade Accord - Reuters</title>
      <link>https://news.google.com/rss/articles/abc</link>
      <pubDate>Wed, 16 Dec 2026 14:30:00 GMT</pubDate>
      <source url="https://www.reuters.com">Reuters</source>
      <description>&lt;a href="https://news.google.com/rss/articles/abc"&gt;\
Global Summit Concludes With Trade Accord&lt;/a&gt;</description>
    </item>
  </channel>
</rss>
"""


class TestWebSearchNews(unittest.TestCase):
    def test_detects_news_queries_and_extracts_topic(self):
        self.assertTrue(_is_news_query("whats latest news"))
        self.assertTrue(_is_news_query("Give me breaking AI news"))
        self.assertFalse(_is_news_query("test query"))
        self.assertFalse(_is_news_query("https://example.com/news"))

        self.assertEqual(_extract_news_topic("whats latest news"), "")
        self.assertEqual(_extract_news_topic("top headlines today"), "")
        self.assertEqual(_extract_news_topic("latest AI news"), "ai")
        self.assertEqual(_extract_news_topic("news about India"), "india")

    def test_general_news_uses_google_news_rss_on_keyless(self):
        resp = MagicMock()
        resp.text = _SAMPLE_RSS
        resp.raise_for_status = MagicMock()

        with patch.dict(os.environ, {}, clear=True):
            with patch("httpx.get", return_value=resp) as mock_get:
                tool = WebSearchTool(api_key=None)
                res = tool.execute(query="whats latest news")

        self.assertTrue(res.success)
        self.assertEqual(res.metadata["engine"], "google_news_rss")
        self.assertIn("Global Summit Concludes With Trade Accord", res.content)
        self.assertIn("Reuters", res.content)
        self.assertIn("https://news.google.com/rss?", mock_get.call_args[0][0])

    def test_topical_news_prefers_ddgs_news_and_falls_back_to_rss(self):
        client = MagicMock()
        client.news.return_value = [
            {
                "title": "New AI Safety Benchmark Released",
                "url": "https://example.com/ai-news",
                "source": "TechWire",
                "date": "2026-12-16T10:00:00+00:00",
                "body": "Researchers published a new safety suite today.",
            }
        ]
        ddgs_mod = SimpleNamespace(DDGS=lambda: client)

        with patch.dict(os.environ, {}, clear=True):
            with patch.dict(sys.modules, {"ddgs": ddgs_mod}):
                tool = WebSearchTool(api_key=None)
                res = tool.execute(query="latest AI news")

        self.assertTrue(res.success)
        self.assertEqual(res.metadata["engine"], "duckduckgo_news")
        self.assertIn("New AI Safety Benchmark Released", res.content)
        self.assertIn("https://example.com/ai-news", res.content)

    def test_non_news_query_still_hits_youcom_keyless(self):
        resp = MagicMock()
        resp.json.return_value = {
            "results": {
                "web": [
                    {
                        "url": "https://example.com",
                        "title": "Example Result",
                        "snippets": ["Plain search snippet."],
                    }
                ]
            }
        }
        resp.raise_for_status = MagicMock()

        with patch.dict(os.environ, {}, clear=True):
            with patch("httpx.get", return_value=resp) as mock_get:
                tool = WebSearchTool(api_key=None)
                res = tool.execute(query="test query")

        self.assertTrue(res.success)
        self.assertEqual(res.metadata["engine"], "youcom")
        self.assertEqual(
            mock_get.call_args[0][0], "https://api.you.com/v1/agents/search"
        )


if __name__ == "__main__":
    unittest.main()
