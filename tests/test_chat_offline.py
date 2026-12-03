#!/usr/bin/env python3
"""Regression checks for the chat Agent offline indicator."""
import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
import os
import unittest


HERE = str(REPO_ROOT)
CHAT_HTML = os.path.join(HERE, "chat.html")


class ChatOfflineDisplayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(CHAT_HTML, encoding="utf-8") as stream:
            cls.page = stream.read()

    def test_offline_marker_uses_existing_single_agent_status(self):
        self.assertIn("const offline=!a.grp&&a.status==='offline';", self.page)
        self.assertIn("offline?'<span class=\"off-tag\" title=\"Agent 当前离线\">离线</span>':''", self.page)
        self.assertIn("offline?' offline':''", self.page)

    def test_offline_row_and_avatar_have_clear_light_and_dark_styles(self):
        self.assertIn(".ag.offline:not(.on){background:#f1f5f9}", self.page)
        self.assertIn(".av.off{filter:grayscale(1) brightness(.72);opacity:1;", self.page)
        self.assertIn(".ag .off-tag{", self.page)
        self.assertIn("[data-theme=dark] .ag .off-tag{", self.page)

    def test_status_still_refreshes_from_sse_and_periodic_api_poll(self):
        self.assertIn("es.addEventListener('agent_status'", self.page)
        self.assertIn("api('/api/chat/agents')", self.page)
        self.assertIn("),30000);", self.page)


if __name__ == "__main__":
    unittest.main(verbosity=2)
