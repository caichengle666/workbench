import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
# 运行数据一律写临时目录，必须在 import app / wbcore 之前设好（L6）
import atexit as _atexit
import os as _os
import shutil as _shutil
import tempfile as _tempfile
_WB_TEST_STATE = _tempfile.mkdtemp(prefix="wb-test-state-")
_os.environ["WB_STATE_DIR"] = _WB_TEST_STATE
_atexit.register(_shutil.rmtree, _WB_TEST_STATE, True)
import http.client
import io
import json
import os
import struct
import threading
import time
import unittest
import wave
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import app
from wbcore import playerstate

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

PROJECT = REPO_ROOT
SHOT_DIR = "/tmp"
app.AUTH["is_default"] = False
TOKEN = "test-session-player-state"
app._SESSIONS[TOKEN] = 9999999999
SERVER = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
threading.Thread(target=SERVER.serve_forever, daemon=True).start()
PORT = SERVER.server_port
COOKIE = "wb_sess=" + TOKEN
BASE_H = {"Cookie": COOKIE, "X-WB": "1"}


def req(method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    data = None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
    h = dict(headers if headers is not None else BASE_H)
    if data is not None:
        h.setdefault("Content-Type", "application/json")
    conn.request(method, path, body=data, headers=h)
    res = conn.getresponse()
    raw = res.read()
    conn.close()
    try:
        return res.status, json.loads(raw.decode() or "null")
    except Exception:
        return res.status, raw


def track(i, dur=180):
    return {"id": "song-%d" % i, "title": "歌 %d" % i, "artist": "歌手", "album": "专辑", "coverArt": "al-%d" % i, "duration": dur}


def state(dev="devAAAAAAAA", at=None, song=1, pos=31.5, queue=(1, 2, 3), index=0, **kw):
    s = {"device": {"id": dev, "name": "Windows"}, "at": at or int(time.time() * 1000), "song": track(song),
         "position": pos, "loop": "all", "order": "list", "playing": False, "volume": 0.7}
    if queue is not None:
        s["queue"] = [track(i) for i in queue]
        s["index"] = index
    s.update(kw)
    return s


def reset():
    for name in ("player_state.json",):
        try:
            os.remove(playerstate.state_file())
        except FileNotFoundError:
            pass


class PlayerStateApiTest(unittest.TestCase):
    def setUp(self):
        reset()

    def test_save_and_read(self):
        code, d = req("GET", "/api/player/state")
        self.assertEqual(code, 200)
        self.assertIsNone(d["state"])
        self.assertEqual(d["queueMax"], 500)
        code, d = req("POST", "/api/player/state", state(song=2, index=1, pos=151))
        self.assertEqual(code, 200, d)
        upd = d["updated"]
        code, d = req("GET", "/api/player/state")
        st = d["state"]
        self.assertEqual(st["song"]["id"], "song-2")
        self.assertEqual(st["position"], 151)
        self.assertEqual(st["index"], 1)
        self.assertEqual([t["id"] for t in st["queue"]], ["song-1", "song-2", "song-3"])
        self.assertEqual(st["device"], {"id": "devAAAAAAAA", "name": "Windows"})
        self.assertEqual(st["updated"], upd)
        self.assertEqual(st["volume"], 0.7)
        self.assertGreaterEqual(d["now"], upd)
        self.assertEqual(os.stat(playerstate.state_file()).st_mode & 0o777, 0o600)
        # 省略 queue（keepalive 上报）：沿用已存队列，按歌找位置
        code, d = req("POST", "/api/player/state", state(song=3, queue=None, pos=5))
        st = req("GET", "/api/player/state")[1]["state"]
        self.assertEqual((st["index"], len(st["queue"])), (2, 3))
        code, d = req("POST", "/api/player/state", state(song=9, queue=None, pos=5))
        st = req("GET", "/api/player/state")[1]["state"]
        self.assertEqual([t["id"] for t in st["queue"]], ["song-9"])

    def test_corrupt_file_falls_back(self):
        os.makedirs(os.path.dirname(playerstate.state_file()), exist_ok=True)
        for bad in (b"{not json", b"[]", json.dumps({"song": {"id": "x/../y"}}).encode(),
                    json.dumps(dict(state(), updated="soon")).encode()):
            with open(playerstate.state_file(), "wb") as f:
                f.write(bad)
            code, d = req("GET", "/api/player/state")
            self.assertEqual((code, d["state"]), (200, None), bad)
        code, d = req("POST", "/api/player/state", state())   # 坏文件上照样能写
        self.assertEqual(code, 200)
        self.assertEqual(req("GET", "/api/player/state")[1]["state"]["song"]["id"], "song-1")

    def test_invalid_fields(self):
        bads = [
            [], {"device": {"id": "short"}},
            state(dev="has space!"), state(at="x"), state(at=-5),
            dict(state(), song={"id": "a/b"}), dict(state(), song="song-1"),
            state(pos=-1), state(pos=float("1e12")), state(loop="shuffle"), state(order="x"),
            state(volume=2), state(playing="yes"), state(index=5), state(index=1),
            dict(state(), queue=[]), dict(state(), queue="a"),
            dict(state(), queue=[track(1), {"id": "bad id"}]),
            dict(state(), song=dict(track(1), duration="long")), dict(state(), song=dict(track(1), title=5)),
            dict(state(), song=dict(track(1), coverArt="../x")),
        ]
        for b in bads:
            code, d = req("POST", "/api/player/state", json.loads(json.dumps(b, allow_nan=True)))
            self.assertEqual(code, 400, b)
            self.assertFalse(d["ok"])
        self.assertEqual(req("POST", "/api/player/state", b"{oops")[0], 400)
        self.assertIsNone(req("GET", "/api/player/state")[1]["state"])
        # 超长文字截断、未知字段忽略
        s = state(junk=1)
        s["song"]["title"] = "长" * 500
        self.assertEqual(req("POST", "/api/player/state", s)[0], 200)
        st = req("GET", "/api/player/state")[1]["state"]
        self.assertEqual(len(st["song"]["title"]), 200)
        self.assertNotIn("junk", st)

    def test_queue_limit(self):
        code, d = req("POST", "/api/player/state", state(queue=range(1, 502)))
        self.assertEqual(code, 400)
        self.assertIn("500", d["msg"])
        code, d = req("POST", "/api/player/state", state(song=400, queue=range(1, 501), index=399))
        self.assertEqual(code, 200, d)   # 500 首（约 100KB）超过默认 64KB 上限也能收
        self.assertEqual(len(req("GET", "/api/player/state")[1]["state"]["queue"]), 500)

    def test_auth_and_headers(self):
        self.assertEqual(req("GET", "/api/player/state", headers={"X-WB": "1"})[0], 401)
        self.assertEqual(req("POST", "/api/player/state", state(), headers={"X-WB": "1"})[0], 401)
        self.assertEqual(req("GET", "/api/player/state", headers={"Cookie": COOKIE})[0], 403)
        self.assertEqual(req("POST", "/api/player/state", state(), headers={"Cookie": COOKIE})[0], 403)
        self.assertEqual(req("POST", "/api/player/state", state(), headers=dict(BASE_H, Origin="https://evil.example"))[0], 403)
        self.assertEqual(req("POST", "/api/player/state", state(), headers=dict(BASE_H, **{"Sec-Fetch-Site": "cross-site"}))[0], 403)
        self.assertIsNone(req("GET", "/api/player/state")[1]["state"])
        ok = dict(BASE_H, Origin="http://127.0.0.1:%d" % PORT, **{"Sec-Fetch-Site": "same-origin"})
        self.assertEqual(req("POST", "/api/player/state", state(), headers=ok)[0], 200)
        # 不依赖音源配置：没配 Navidrome 时续播接口照常
        self.assertEqual(req("GET", "/api/player/playlists")[0], 503)
        self.assertEqual(req("GET", "/api/player/state")[0], 200)

    def test_concurrent_writes(self):
        results = []

        def worker(n):
            for k in range(5):
                results.append(req("POST", "/api/player/state", state(dev="dev%08d" % n, song=n * 10 + k, queue=None))[0])

        ts = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(results, [200] * 40)
        with open(playerstate.state_file(), encoding="utf-8") as f:
            raw = json.load(f)   # 文件始终完整
        self.assertTrue(raw["device"]["id"].startswith("dev"))
        n = int(raw["device"]["id"][3:])
        self.assertIn(raw["song"]["id"], ["song-%d" % (n * 10 + k) for k in range(5)])   # 设备和歌来自同一次写入
        self.assertEqual([p for p in os.listdir(os.path.dirname(playerstate.state_file())) if p.endswith(".tmp")], [])

    def test_timestamp_order(self):
        t0 = int(time.time() * 1000)
        code, d1 = req("POST", "/api/player/state", state(at=t0 + 100, song=2, index=1))
        # 同一台设备：晚到的旧上报（at 更小或相同）不覆盖
        code, d = req("POST", "/api/player/state", state(at=t0 + 50, song=1))
        self.assertEqual((code, d.get("stale"), d["updated"]), (200, True, d1["updated"]))
        code, d = req("POST", "/api/player/state", state(at=t0 + 100, song=3, index=2))
        self.assertTrue(d.get("stale"))
        self.assertEqual(req("GET", "/api/player/state")[1]["state"]["song"]["id"], "song-2")
        # 另一台设备：后写的赢（哪怕它的时钟慢），服务器 updated 单调递增
        code, d2 = req("POST", "/api/player/state", state(dev="devBBBBBBBB", at=t0 - 99999, song=3, index=2))
        self.assertFalse(d2.get("stale"))
        self.assertGreater(d2["updated"], d1["updated"])
        st = req("GET", "/api/player/state")[1]["state"]
        self.assertEqual((st["song"]["id"], st["device"]["id"]), ("song-3", "devBBBBBBBB"))
        code, d3 = req("POST", "/api/player/state", state(at=t0 + 200, song=1))
        self.assertGreater(d3["updated"], d2["updated"])


# ---------------- 浏览器：两台设备 ----------------
FIXTURE = b'''<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="stylesheet" href="/static/APlayer.min.css">
<link rel="stylesheet" href="/static/wbp-player.css">
<style>body{margin:0;min-height:100vh;background:linear-gradient(135deg,#dbeafe,#fde68a)}</style>
</head><body><div id="wbpAplayer"></div>
<script src="/static/APlayer.min.js"></script>
<script src="/static/wbp-player.js"></script></body></html>'''
UA_WIN = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
UA_IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
UA_MAC = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
TRACKS = [{"id": "s%d" % i, "title": "测试歌曲 %d" % i, "artist": "歌手 %d" % i, "album": "专辑",
           "coverArt": "", "duration": 120} for i in range(1, 4)]


def _wav(seconds=120, rate=4000):
    buf = io.BytesIO()
    w = wave.open(buf, "wb")
    w.setnchannels(1)
    w.setsampwidth(1)
    w.setframerate(rate)
    w.writeframes(b"\x80" * (seconds * rate))
    w.close()
    return buf.getvalue()


WAV = _wav()


def _routes(page):
    def static(route):
        p = urlsplit(route.request.url).path
        f = PROJECT / p.lstrip("/")
        ct = "text/css" if p.endswith(".css") else "text/javascript"
        route.fulfill(status=200, content_type=ct, body=f.read_bytes())

    def api(route):
        path = urlsplit(route.request.url).path
        if path == "/api/player/state":
            return route.continue_()   # 走真实服务器
        if path.endswith("/stream"):
            rng = route.request.headers.get("range")
            if rng and rng.startswith("bytes="):
                a, _, b = rng[6:].partition("-")
                a = int(a or 0)
                b = int(b) if b else len(WAV) - 1
                return route.fulfill(status=206, body=WAV[a:b + 1], headers={
                    "Content-Type": "audio/wav", "Accept-Ranges": "bytes",
                    "Content-Range": "bytes %d-%d/%d" % (a, b, len(WAV))})
            return route.fulfill(status=200, body=WAV, headers={"Content-Type": "audio/wav", "Accept-Ranges": "bytes"})
        if path.endswith("/cover"):
            return route.fulfill(status=404, body=b"")
        if path.endswith("/lyrics"):
            return route.fulfill(status=200, content_type="text/plain", body="[00:00.00]暂无歌词")
        if path.endswith("/playlists"):
            payload = {"ok": True, "playlists": []}
        elif path.endswith("/direct"):
            payload = {"ok": True, "direct": False}
        else:
            payload = {"ok": True, "tracks": TRACKS, "nextOffset": 3, "hasMore": False}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))

    page.route("**/static/**", static)
    page.route("**/api/player/**", api)
    page.route("**/fixture", lambda r: r.fulfill(status=200, content_type="text/html; charset=utf-8", body=FIXTURE))


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class PlayerResumeBrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(executable_path="/usr/bin/chromium", headless=True,
                                             args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"])

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def setUp(self):
        reset()
        self.ctxs = []

    def tearDown(self):
        for c in self.ctxs:
            c.close()
        time.sleep(0.5)   # 关页面时的 keepalive 上报落地后再清，免得串到下一个用例
        reset()

    def device(self, ua, width, height, mobile=False):
        ctx = self.browser.new_context(user_agent=ua, viewport={"width": width, "height": height},
                                       is_mobile=mobile, has_touch=mobile)
        ctx.add_cookies([{"name": "wb_sess", "value": TOKEN, "url": "http://127.0.0.1:%d" % PORT}])
        self.ctxs.append(ctx)
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.errors = errors
        _routes(page)
        # 「只能有一个媒体元素」：APlayer 的 audio 不挂在 DOM 上，所以数创建次数（createElement/new Audio）+ DOM 里的
        page.add_init_script("""(function(){window.__media=0;var ce=document.createElement;document.createElement=function(t){
          if(/^(audio|video)$/i.test(String(t)))window.__media++;return ce.apply(this,arguments);};
          var A=window.Audio;window.Audio=function(){window.__media++;return new A(...arguments);};})();""")
        page.goto("http://127.0.0.1:%d/fixture" % PORT, wait_until="load")
        page.wait_for_function("window.__wbpPlayer && window.__wbpPlayer.list.audios.length > 0")
        return page

    def play_at(self, page, index, pos):
        page.evaluate("([i, p]) => { const ap = window.__wbpPlayer; ap.list.switch(i); ap.play(); "
                      "ap.audio.addEventListener('playing', function f(){ ap.audio.removeEventListener('playing', f); ap.seek(p); }); }",
                      [index, pos])
        page.wait_for_function("p => !window.__wbpPlayer.audio.paused && window.__wbpPlayer.audio.currentTime >= p", arg=pos, timeout=10000)

    def idle(self, sec):
        # 同步版 Playwright 只在调用它的 API 时才处理路由回调（route.continue_），不能用 time.sleep 干等
        self.ctxs[0].pages[0].wait_for_timeout(int(sec * 1000))

    def server_state(self):
        return req("GET", "/api/player/state")[1]["state"]

    def wait_state(self, pred, timeout=8):
        end = time.time() + timeout
        while time.time() < end:
            st = self.server_state()
            if st and pred(st):
                return st
            self.idle(0.2)
        self.fail("服务器记录没有更新到预期：%r" % self.server_state())

    def audio_count(self, page):
        return page.evaluate("window.__media + document.querySelectorAll('audio,video').length - "
                             "Array.prototype.filter.call(document.querySelectorAll('audio,video'), e => e === window.__wbpPlayer.audio).length")

    def test_resume_on_other_device(self):
        a = self.device(UA_WIN, 1440, 900)
        self.play_at(a, 1, 31)
        a.evaluate("window.__wbpPlayer.pause()")
        st = self.wait_state(lambda s: s["song"]["id"] == "s2" and not s["playing"])
        self.assertGreaterEqual(st["position"], 31)
        self.assertEqual(st["device"]["name"], "Windows")
        self.assertEqual(len(st["queue"]), 3)
        pos = st["position"]
        # 设备 B（iPhone 390 宽）：恢复到那首歌和进度，暂停，出现提示
        b = self.device(UA_IPHONE, 390, 844, mobile=True)
        hint = b.locator(".wbp-resume")
        hint.wait_for(state="visible", timeout=8000)
        text = hint.inner_text()
        self.assertIn("从 Windows 接着放：测试歌曲 2 0:%02d" % int(pos), text)
        self.assertTrue(b.evaluate("window.__wbpPlayer.audio.paused"), "恢复后保持暂停")
        self.assertEqual(b.evaluate("window.__wbpPlayer.list.audios[window.__wbpPlayer.list.index].nd.id"), "s2")
        self.assertEqual(b.evaluate("document.getElementById('wbpLibrarySelect').value"), "resume")
        b.wait_for_function("p => Math.abs(window.__wbpPlayer.audio.currentTime - p) < 1.5", arg=pos, timeout=8000)
        box = hint.bounding_box()
        self.assertTrue(0 <= box["x"] and box["x"] + box["width"] <= 390, box)
        b.screenshot(path=SHOT_DIR + "/player-resume-mobile-hint.png")
        b.locator(".wbp-resume-go").click()
        b.wait_for_function("!window.__wbpPlayer.audio.paused", timeout=8000)
        cur = b.evaluate("window.__wbpPlayer.audio.currentTime")
        self.assertLess(abs(cur - pos), 2.5, (cur, pos))
        self.assertEqual(b.locator(".wbp-resume").count(), 0)
        self.wait_state(lambda s: s["device"]["name"] == "iPhone" and s["playing"])
        b.screenshot(path=SHOT_DIR + "/player-resume-mobile-playing.png")
        self.assertEqual((self.audio_count(a), self.audio_count(b)), (1, 1))
        self.assertEqual(a.errors + b.errors, [])

    def test_other_device_playing_and_no_interrupt(self):
        a = self.device(UA_WIN, 1440, 900)
        self.play_at(a, 0, 20)
        a.evaluate("window.__wbpPlayer.pause(); window.__wbpPlayer.play();")   # 立即上报一次 playing
        st = self.wait_state(lambda s: s["playing"] and s["song"]["id"] == "s1" and s["position"] >= 20)
        # 设备 C（桌面）：另一台设备 30 秒内在放 → 「另一台设备正在播放」+「在这里接着放」
        c = self.device(UA_MAC, 1280, 800)
        hint = c.locator(".wbp-resume")
        hint.wait_for(state="visible", timeout=8000)
        self.assertIn("另一台设备正在播放", hint.inner_text())
        self.assertIn("Windows", hint.locator(".wbp-resume-go").get_attribute("title"))
        self.assertIn("在这里接着放", hint.inner_text())
        hb, pb = hint.bounding_box(), c.locator(".aplayer-body").bounding_box()
        self.assertLessEqual(hb["y"] + hb["height"], pb["y"] + 1, "完整播放器时提示贴在播放器上方")
        c.screenshot(path=SHOT_DIR + "/player-resume-desktop-live.png")
        self.idle(1.5)
        c.locator(".wbp-resume-go").click()
        c.wait_for_function("!window.__wbpPlayer.audio.paused", timeout=8000)
        a_now = a.evaluate("window.__wbpPlayer.audio.currentTime")
        c_now = c.evaluate("window.__wbpPlayer.audio.currentTime")
        self.assertLess(abs(a_now - c_now), 4, (a_now, c_now))   # 按经过时间估算，误差在一次上报间隔内
        # C 正在本地播放：A 换歌再上报，C 切回前台也不被打断
        a.evaluate("window.__wbpPlayer.list.switch(2); window.__wbpPlayer.play();")
        self.wait_state(lambda s: s["song"]["id"] == "s3" and s["device"]["name"] == "Windows")
        c.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        self.idle(1.0)
        self.assertEqual(c.locator(".wbp-resume").count(), 0)
        self.assertEqual(c.evaluate("window.__wbpPlayer.list.audios[window.__wbpPlayer.list.index].nd.id"), "s1")
        self.assertFalse(c.evaluate("window.__wbpPlayer.audio.paused"))
        c.screenshot(path=SHOT_DIR + "/player-resume-desktop-playing.png")
        # C 暂停后切回前台：只提示，不换歌；点了才换
        c.evaluate("window.__wbpPlayer.pause()")
        a.evaluate("window.__wbpPlayer.pause(); window.__wbpPlayer.play();")
        self.wait_state(lambda s: s["device"]["name"] == "Windows" and s["song"]["id"] == "s3" and s["playing"])
        c.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        c.locator(".wbp-resume").wait_for(state="visible", timeout=8000)
        self.assertEqual(c.evaluate("window.__wbpPlayer.list.audios[window.__wbpPlayer.list.index].nd.id"), "s1")
        c.locator(".wbp-resume-go").click()
        c.wait_for_function("!window.__wbpPlayer.audio.paused && window.__wbpPlayer.list.audios[window.__wbpPlayer.list.index].nd.id === 's3'", timeout=8000)
        self.assertEqual((self.audio_count(a), self.audio_count(c)), (1, 1))
        self.assertEqual(a.errors + c.errors, [])

    def test_pagehide_keepalive_and_untouched_device_silent(self):
        a = self.device(UA_WIN, 1440, 900)
        self.play_at(a, 2, 12)
        a.evaluate("window.dispatchEvent(new Event('pagehide'))")   # 关页面：keepalive 带 X-WB，记成没在放
        st = self.wait_state(lambda s: s["song"]["id"] == "s3" and not s["playing"] and s["position"] >= 12)
        # 没放过歌的设备不上报（打开、隐藏、关闭都不写）
        b = self.device(UA_IPHONE, 390, 844, mobile=True)
        b.locator(".wbp-resume").wait_for(state="visible", timeout=8000)
        b.locator(".aplayer-miniswitcher").click()   # 手机展开完整播放器：提示跟到播放器上方
        b.wait_for_function("!document.querySelector('.wbp-resume').classList.contains('wbp-resume-float')", timeout=3000)
        hb, pb = b.locator(".wbp-resume").bounding_box(), b.locator(".aplayer-body").bounding_box()
        self.assertTrue(hb["x"] >= 0 and hb["x"] + hb["width"] <= 390 and hb["y"] + hb["height"] <= pb["y"] + 1, (hb, pb))
        b.screenshot(path=SHOT_DIR + "/player-resume-mobile-expanded.png")
        b.evaluate("window.dispatchEvent(new Event('pagehide'))")
        self.idle(1.0)
        self.assertEqual(self.server_state()["updated"], st["updated"])
        # 本机自己的记录：刷新后也接着放（「接着放：」不带设备名）
        a.reload(wait_until="load")
        hint = a.locator(".wbp-resume")
        hint.wait_for(state="visible", timeout=8000)
        self.assertTrue(hint.inner_text().strip("▶ ×\n").startswith("接着放：测试歌曲 3"), hint.inner_text())
        a.screenshot(path=SHOT_DIR + "/player-resume-desktop-own.png")
        self.assertEqual(a.errors + b.errors, [])


if __name__ == "__main__":
    try:
        unittest.main(verbosity=2)
    finally:
        SERVER.shutdown()
        SERVER.server_close()
