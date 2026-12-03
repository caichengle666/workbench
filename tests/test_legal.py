import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
import os, sys, tempfile, threading, unittest, urllib.request
os.environ.setdefault("WB_STATE_DIR", tempfile.mkdtemp())
sys.path.insert(0, str(REPO_ROOT))
from wbcore import legal

class LegalTest(unittest.TestCase):
    def test_pages(self):
        for p in ("/about", "/privacy", "/terms"):
            h = legal.page(p)
            self.assertIn("<h1>", h)
        self.assertIn("Limited Use", legal.page("/privacy"))
        self.assertIsNone(legal.page("/x"))

    def test_deployer_info(self):
        legal.save_info("", "")
        for p in ("/about", "/privacy", "/terms"):
            h = legal.page(p)
            self.assertIn(legal.DEFAULT_NAME, h)
            self.assertNotIn("mailto:", h)
            self.assertNotIn("example.org", h)     # 不带任何部署者的域名
        legal.save_info(app_name="Acme <b>Desk</b>", contact_email="ops@acme.example")
        for p in ("/about", "/privacy", "/terms"):
            h = legal.page(p)
            self.assertIn("Acme bDesk/b", h)        # 尖括号去掉
            self.assertIn('href="mailto:ops@acme.example"', h)
        self.assertRaises(ValueError, legal.save_info, contact_email="bad")
        self.assertRaises(ValueError, legal.save_info, app_name="x" * 41)
        self.assertEqual(legal.info()["contact_email"], "ops@acme.example")
        legal.save_info(contact_email="")
        self.assertNotIn("mailto:", legal.page("/privacy"))
        legal.save_info("", "")

    def test_public_route(self):
        from http.server import ThreadingHTTPServer
        from wbcore.handler import Handler
        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = "http://127.0.0.1:%d" % srv.server_address[1]
            for p in ("/about", "/privacy", "/terms"):
                r = urllib.request.urlopen(base + p)
                self.assertEqual(r.status, 200)
                self.assertIn("text/html", r.headers.get("Content-Type"))
        finally:
            srv.shutdown()

if __name__ == "__main__":
    unittest.main()
