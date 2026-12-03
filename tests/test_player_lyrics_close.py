import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


PROJECT = REPO_ROOT
FIXTURE = b'''<!doctype html>
<html><head><meta charset="utf-8">
<link rel="stylesheet" href="/static/APlayer.min.css">
<link rel="stylesheet" href="/static/wbp-player.css">
</head><body><div id="wbpAplayer"></div>
<script src="/static/APlayer.min.js"></script></body></html>'''


class FixtureHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(PROJECT), **kwargs)

    def do_GET(self):
        if self.path.split("?", 1)[0] in ("/", "/index.html"):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(FIXTURE)))
            self.end_headers()
            self.wfile.write(FIXTURE)
            return
        super().do_GET()

    def log_message(self, *_args):
        pass


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class PlayerLyricsCloseTest(unittest.TestCase):
    def test_mobile_lyric_toggle_survives_mini_mode(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        playwright = sync_playwright().start()
        browser = None
        try:
            browser = playwright.chromium.launch(
                executable_path="/usr/bin/chromium",
                headless=True,
                args=["--no-sandbox"],
            )
            page = browser.new_page(viewport={"width": 390, "height": 844})
            page.goto("http://127.0.0.1:%d/" % server.server_port, wait_until="load")
            page.evaluate("""() => {
                window.ap = new APlayer({
                    container: document.querySelector('#wbpAplayer'),
                    fixed: true, autoplay: false, lrcType: 3,
                    audio: [{name: 'Test', artist: 'Test', url: '', cover: '',
                        lrc: '[00:00.00]Test lyric'}]
                });
                ap.setMode('normal');
            }""")
            page.locator(".aplayer-icon-lrc").wait_for(state="attached")
            lyric = page.locator(".aplayer-lrc")

            def display():
                return lyric.evaluate("el => getComputedStyle(el).display")

            page.evaluate("ap.setMode('mini')")
            self.assertEqual(display(), "block", "歌词打开时应在收起播放器后继续显示")

            page.evaluate("ap.setMode('normal')")
            page.locator(".aplayer-icon-lrc").click(force=True)
            self.assertIn("aplayer-lrc-hide", lyric.get_attribute("class"))
            self.assertEqual(display(), "none", "点关闭歌词后应立即隐藏")

            page.evaluate("ap.setMode('mini')")
            self.assertEqual(display(), "none", "手机收起播放器时不能强制重显已关闭的歌词")
            page.evaluate("ap.setMode('normal')")
            self.assertEqual(display(), "none", "展开播放器后仍应保持关闭状态")

            page.locator(".aplayer-icon-lrc").click(force=True)
            self.assertNotIn("aplayer-lrc-hide", lyric.get_attribute("class"))
            self.assertEqual(display(), "block", "再次点击应能重新显示歌词")
            page.evaluate("ap.setMode('mini')")
            self.assertEqual(display(), "block", "重新打开后收起播放器仍应显示歌词")
        finally:
            if browser:
                browser.close()
            playwright.stop()
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
