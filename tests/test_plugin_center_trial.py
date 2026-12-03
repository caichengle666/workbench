"""Isolated navigation trial is authenticated and never changes workbench data."""
import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
import atexit
import http.client
import os
import shutil
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

_STATE = tempfile.mkdtemp(prefix="wb-trial-test-")
os.environ["WB_STATE_DIR"] = _STATE
atexit.register(shutil.rmtree, _STATE, True)
import app


class PluginCenterTrialTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.AUTH["is_default"] = False
        cls.token = "trial-test-session"
        app._SESSIONS[cls.token] = 4_000_000_000
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        app._SESSIONS.pop(cls.token, None)

    def get(self, path, authenticated=True):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        conn.request("GET", path, headers={"Cookie": "wb_sess=" + self.token} if authenticated else {})
        resp = conn.getresponse()
        status, headers, body = resp.status, dict(resp.getheaders()), resp.read().decode("utf-8")
        conn.close()
        return status, headers, body

    def test_requires_login_and_does_not_expose_preview(self):
        status, _, body = self.get("/plugin-center-trial", authenticated=False)
        self.assertEqual(status, 200)
        self.assertIn('action="/login"', body)
        self.assertNotIn('id="pluginList"', body)

    def test_authenticated_trial_and_existing_routes(self):
        status, headers, body = self.get("/plugin-center-trial")
        self.assertEqual(status, 200)
        self.assertIn("no-store", headers["Cache-Control"])
        for text in ("仅供试用", "不会改变正式导航", "刷新后恢复示例", "手机底栏", "PC 侧栏", "更多插件预览", "微信分享与博客发布"):
            self.assertIn(text, body)
        self.assertEqual(self.get("/healthz", False)[0], 200)
        self.assertEqual(self.get("/?mode=plugins&_wb_player_frame=1")[0], 200)
        self.assertEqual(self.get("/route-not-found-trial-test")[0], 404)

    def test_trial_has_no_persistence_or_outbound_requests(self):
        page = (REPO_ROOT / "static/plugin-center-trial.html").read_text(encoding="utf-8")
        for forbidden in ("localStorage", "sessionStorage", "indexedDB", "fetch(", "XMLHttpRequest", "sendBeacon", "<form"):
            self.assertNotIn(forbidden, page)
        self.assertIn("chosen.slice(0,3)", page)
        self.assertIn("overflow=plugins.filter(p=>!shown.includes(p))", page)
        self.assertIn('id="morePreview"', page)
        self.assertIn('id="closeMore"', page)


if __name__ == "__main__":
    unittest.main()
