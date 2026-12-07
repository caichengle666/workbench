"""图标版本号按内容自动算（2026-12-07）：页面、manifest、sw、聊天页里的图标链接都带同一个 ?v=ICON_V。"""
import json
import os
import re
import unittest

from wbcore import util
from wbcore import views_assets as va
from wbcore import views_shell as vs


class IconVersionTest(unittest.TestCase):
    def test_version_is_content_hash(self):
        self.assertRegex(util.ICON_V, r"^[0-9a-f]{10}$")
        self.assertEqual(util.icon_version(), util.ICON_V)

    def test_all_refs_versioned(self):
        v = "?v=" + util.ICON_V
        head = va.pwa_head()
        for n in ("logo.svg", "favicon.png", "apple-touch-icon.png"):
            self.assertIn("/static/" + n + v, head)
        m = json.loads(va.pwa_manifest())
        self.assertTrue(all(i["src"].endswith(v) for i in m["icons"]))
        self.assertIn("/static/icon-192.png" + v, va.PWA_SW)
        self.assertNotIn("20261207logo", va.PWA_SW)
        self.assertIn("/static/logo.svg" + v, vs.sidebar_html("home", "", 0))
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "chat.html"), encoding="utf-8") as f:
            raw = f.read()
        self.assertIn("?v=20261207logo", raw)   # 聊天页源文件里是占位，服务时替换


if __name__ == "__main__":
    unittest.main()
