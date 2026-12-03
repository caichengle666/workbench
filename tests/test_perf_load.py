"""加载速度回归测试（2026-11-29）：
- 第一方包静态文件：带 ?v= 一年 immutable + ETag，304；不带 ?v= 的 no-cache；
- 外部接口超时 / 挂住时，系统状态、?refresh=1 页面都在时限内返回（stale-while-revalidate）；
- gzip：大于 1KB 的 HTML / JSON 压缩且只压一次，小的不压；
- sw.js 不缓存 /api 和 HTML；
- 首页懒加载：外部数据卡片是占位、/api/home/cards 的登录 / X-WB 校验、首页 iframe 外链脚本全部 defer、宿主页播放器延后加载；
- 浏览器（390 宽手机）：卡片进视口才取、失败显示「暂不可用 · 重试」且不影响别的卡片、重试成功、播放器 load 后初始化且只有一个。

用法：python3 tests/test_perf_load.py   （每个用例起真实服务进程，临时目录，复用 test_packs.Server）
"""
import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
import gzip
import http.client
import json
import os
import re
import socket
import threading
import time
import unittest

from tests.test_packs import Server

ROOT = str(REPO_ROOT)


class Hang(object):
    """接受连接但永远不回的「上游」：模拟外部接口超时。"""
    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(64)
        self.port = self.sock.getsockname()[1]
        self.conns = []
        self.stop = False
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while not self.stop:
            try:
                c, _ = self.sock.accept()
                self.conns.append(c)
            except Exception:
                return

    def close(self):
        self.stop = True
        for c in self.conns:
            try:
                c.close()
            except Exception:
                pass
        self.sock.close()


def raw(s, path, headers=None):
    h = {"Cookie": "wb_sess=" + s.cookie}
    h.update(headers or {})
    c = http.client.HTTPConnection("127.0.0.1", s.port, timeout=30)
    try:
        c.request("GET", path, headers=h)
        r = c.getresponse()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
    finally:
        c.close()


def timed(fn):
    t = time.time()
    out = fn()
    return time.time() - t, out


class HeadersAndGzipTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = Server()
        for pid in ("notes", "files"):
            st, out = cls.s.json("/api/plugin-admin/enable", {"id": pid})
            assert st == 200, out

    @classmethod
    def tearDownClass(cls):
        cls.s.close()

    def test_pack_static_versioned_long_cache_and_etag(self):
        page = self.s.page("notes")
        refs = re.findall(r'(?:src|href)="(/static/(?:notes|qrcode|notes-code)[^"]*)"', page)
        self.assertTrue(refs)
        for ref in refs:
            self.assertRegex(ref, r"\?v=\w+", "第一方包资源地址都要带版本号")
        st, hd, body = raw(self.s, refs[0])
        self.assertEqual(st, 200)
        self.assertEqual(hd["cache-control"], "private, max-age=31536000, immutable")
        self.assertTrue(hd.get("etag"))
        self.assertEqual(hd["x-content-type-options"], "nosniff")
        st2, hd2, body2 = raw(self.s, refs[0], {"If-None-Match": hd["etag"]})
        self.assertEqual(st2, 304)
        self.assertEqual(body2, b"")
        self.assertEqual(hd2["etag"], hd["etag"])
        # 不带 ?v= 的：每次协商，不长缓存
        st3, hd3, _ = raw(self.s, "/static/files.js")
        self.assertEqual(st3, 200)
        self.assertEqual(hd3["cache-control"], "no-cache")
        self.assertEqual(raw(self.s, "/static/files.js", {"If-None-Match": hd3["etag"]})[0], 304)
        # 内核静态文件照旧
        st4, hd4, _ = raw(self.s, "/static/wb-common.js?v=x")
        self.assertIn("immutable", hd4["cache-control"])

    def test_pack_static_gzip(self):
        st, hd, body = raw(self.s, "/static/notes.js?v=1", {"Accept-Encoding": "gzip"})
        self.assertEqual(hd.get("content-encoding"), "gzip")
        st, hd2, plain = raw(self.s, "/static/notes.js?v=1")
        self.assertIsNone(hd2.get("content-encoding"))
        self.assertEqual(gzip.decompress(body), plain, "只压一次")

    def test_html_json_gzip_once(self):
        st, hd, body = raw(self.s, "/?mode=home&_wb_player_frame=1", {"Accept-Encoding": "gzip"})
        self.assertEqual(hd.get("content-encoding"), "gzip")
        self.assertTrue(gzip.decompress(body).startswith(b"<!DOCTYPE html>"), "只压一次：解一次就是 HTML")
        st, hd, body = raw(self.s, "/api/plugin-admin/list", {"Accept-Encoding": "gzip"})
        self.assertEqual(hd.get("content-encoding"), "gzip")
        self.assertTrue(json.loads(gzip.decompress(body))["ok"])
        st, hd, body = raw(self.s, "/healthz", {"Accept-Encoding": "gzip"})
        self.assertIsNone(hd.get("content-encoding"), "小于 1KB 不压")

    def test_sw_does_not_cache_api_or_html(self):
        st, hd, body = raw(self.s, "/sw.js")
        self.assertEqual(st, 200)
        self.assertEqual(hd["cache-control"], "no-cache")
        js = body.decode("utf-8")
        self.assertNotRegex(js, r"cache\.put|\.put\(", "sw 不把任何响应写进缓存")
        self.assertEqual(re.findall(r"addAll\((\[[^\]]*\])\)", js), ["['/static/icon-192.png']"], "预缓存只有离线页用的图标")
        self.assertNotIn("/api/", js.split("addEventListener('push'")[0], "fetch 处理里不碰 /api")
        self.assertIn("e.respondWith(fetch(e.request)", js, "导航直接走网络，离线才兜底")
        self.assertIn("navigate", js, "只接管导航")

    def test_home_skeleton_and_deferred_scripts(self):
        home = self.s.page(lazy=False)
        self.assertIn('data-lz="weather"', home)
        self.assertNotRegex(home, r'<script src="[^"]+"></script>', "首页 iframe 不能有同步外链脚本")
        self.assertIn('<script defer src="/static/wb-common.js', home)
        self.assertNotIn('src="/static/wb-handoff.js', home, "wb-handoff 首页空闲时再加载")
        self.assertIn('/static/wb-handoff.js', home)
        # 别的页面不受影响
        self.assertIn('<script src="/static/wb-common.js', self.s.page("plugins"))
        # 宿主页：不带页面样式、播放器不同步加载
        st, _, host = self.s.req("GET", "/?mode=home")
        self.assertEqual(st, 200)
        self.assertIn('id="wbPlayerFrame"', host)
        self.assertNotIn("calendar-todos.css", host)
        self.assertNotIn('<script src="/static/wbp-player.js', host)
        self.assertIn("/static/wbp-player.js", host)
        self.assertEqual(host.count('id="wbpAplayer"'), 1)

    def test_home_cards_api(self):
        st, d = self.s.json("/api/home/cards?ids=weather,nope")
        self.assertEqual(st, 403, "要 X-WB")
        st, hd, body = raw(self.s, "/api/home/cards?ids=weather,nope", {"X-WB": "1"})
        self.assertEqual(st, 200)
        d = json.loads(body)
        self.assertEqual(list(d["cards"]), ["weather"], "不认识的 id 忽略")
        self.assertTrue(d["cards"]["weather"]["ok"])
        self.assertIn("wx-now", d["cards"]["weather"]["html"])
        c = http.client.HTTPConnection("127.0.0.1", self.s.port, timeout=10)
        c.request("GET", "/api/home/cards?ids=weather", headers={"X-WB": "1"})
        self.assertEqual(c.getresponse().status, 401, "要登录")
        c.close()


class ExternalTimeoutTest(unittest.TestCase):
    """上游挂住（接受连接不回）：请求路径不能跟着挂。"""
    @classmethod
    def setUpClass(cls):
        cls.hang = Hang()
        base = "http://127.0.0.1:%d" % cls.hang.port
        cls.s = Server()
        st, out = cls.s.json("/api/settings/system/save", {"section": "monitor", "values": {
            "services": [["挂住的服务 %d" % i, base + "/s%d" % i] for i in range(4)], "disks": []}})
        assert st == 200, out

    @classmethod
    def tearDownClass(cls):
        cls.s.close()
        cls.hang.close()

    def test_system_status_does_not_wait_for_probes(self):
        dt, (st, d) = timed(lambda: self.s.json("/api/system-status"))
        self.assertEqual(st, 200)
        self.assertLess(dt, 3.0, "一份结果都没有时最多等 1.5 秒（原来 4 个挂住的服务要 24 秒）")
        dt, (st, d) = timed(lambda: self.s.json("/api/system-status"))
        self.assertLess(dt, 1.0, "后台还在探：直接给现有结果")

    def test_pages_fast_and_refresh_bounded(self):
        for mode in ("home", "plugins"):
            dt, body = timed(lambda: self.s.page(mode))
            self.assertLess(dt, 3.0, mode)
        dt, (st, _, body) = timed(lambda: self.s.req("GET", "/?mode=home&refresh=1&_wb_player_frame=1"))
        self.assertEqual(st, 200)
        self.assertLess(dt, 6.5, "?refresh=1 最多等 4 秒就先用缓存出页")
        st, hd, body = raw(self.s, "/api/home/cards?ids=kpi,main1,main2,weather", {"X-WB": "1"})
        d = json.loads(body)
        self.assertEqual(sorted(d["cards"]), ["kpi", "main1", "main2", "weather"])
        self.assertTrue(all(c["ok"] for c in d["cards"].values()))


class SwrUnitTest(unittest.TestCase):
    """remote.swr 本身（在测试进程里导入，状态目录是临时的）。"""
    def setUp(self):
        from wbcore import remote
        self.r = remote
        remote._SWR_LAST_TRY.clear()

    def test_stale_returns_immediately_and_single_flight(self):
        r = self.r
        key = "t_swr_%d" % time.time_ns()
        with r._cache_lock:
            r._CACHE[key] = {"ok": True, "at": time.time() - 999, "data": [1], "err": ""}
        calls = []

        def slow():
            calls.append(1)
            time.sleep(0.6)
            return [2]
        t = time.time()
        for _ in range(5):
            self.assertEqual(r.swr(key, 60, slow, wait=5)["data"], [1])
        self.assertLess(time.time() - t, 0.3, "有旧数据：不等")
        time.sleep(0.9)
        self.assertEqual(len(calls), 1, "同一个 key 只刷一次")
        self.assertEqual(r.swr(key, 60, slow)["data"], [2])

    def test_no_cache_waits_bounded_and_retry_gap(self):
        r = self.r
        key = "t_swr_none_%d" % time.time_ns()

        def boom():
            time.sleep(0.5)
            raise IOError("down")
        t = time.time()
        c = r.swr(key, 60, boom, wait=0.2)
        self.assertLess(time.time() - t, 0.45)
        self.assertFalse(c["ok"])
        self.assertIsNone(c["data"])
        time.sleep(0.6)
        calls = []
        r.swr(key, 60, lambda: calls.append(1) or [1], wait=0.2)
        time.sleep(0.1)
        self.assertEqual(calls, [], "刚失败过：SWR_RETRY_GAP 内不再打上游")


try:
    from playwright.sync_api import sync_playwright
    HAVE_PW = os.path.exists("/usr/bin/chromium")
except Exception:
    HAVE_PW = False


@unittest.skipUnless(HAVE_PW, "需要 Playwright 和 /usr/bin/chromium")
class HomeLazyBrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = Server()
        cls.pw = sync_playwright().start()
        cls.br = cls.pw.chromium.launch(executable_path="/usr/bin/chromium", headless=True, args=["--no-sandbox"])

    @classmethod
    def tearDownClass(cls):
        cls.br.close()
        cls.pw.stop()
        cls.s.close()

    def ctx(self):
        base = "http://127.0.0.1:%d" % self.s.port
        c = self.br.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
        c.add_cookies([{"name": "wb_sess", "value": self.s.cookie, "url": base}])
        return c, base

    def lz(self, f):
        return f.evaluate("Array.from(document.querySelectorAll('[data-lz]')).map(function(e){return e.getAttribute('data-lz')})")

    def test_lazy_in_viewport_failure_retry_and_player(self):
        c, base = self.ctx()
        try:
            p = c.new_page()
            errs = []
            p.on("pageerror", lambda e: errs.append(str(e)))
            fail = {"on": True}
            seen = []

            def route(rt):
                seen.append(rt.request.url)
                if fail["on"] and "weather" in rt.request.url:
                    rt.fulfill(status=500, body="x")
                else:
                    rt.continue_()
            p.route("**/api/home/cards*", route)
            p.goto(base + "/?mode=home", wait_until="load")
            f = p.frames[-1]
            f.wait_for_selector("#calTable", timeout=10000)
            p.wait_for_timeout(800)
            # 开源版不带放 kpi / main1 / main2 卡片的行业包：这里只验天气卡的懒加载、失败重试
            f.evaluate("document.querySelector('[data-card=weather]').scrollIntoView()")
            f.wait_for_selector("[data-lz=weather] .lz-retry", timeout=10000)
            self.assertIn("暂不可用", f.inner_text("[data-card=weather]"))
            self.assertTrue(f.evaluate("!!document.getElementById('calTable')"), "一张失败不影响别的")
            fail["on"] = False
            f.click("[data-lz=weather] .lz-retry")
            f.wait_for_function("document.querySelectorAll('[data-lz=weather]').length===0", timeout=10000)
            self.assertIn("wx-now", f.inner_html("[data-card=weather]"))
            # 播放器 load 之后初始化，只有一个
            p.wait_for_function("window.__wbpPlayer", timeout=15000)
            self.assertEqual(p.evaluate("document.querySelectorAll('#wbpAplayer').length"), 1)
            self.assertEqual(p.evaluate("document.querySelectorAll('script[src*=\"wbp-player.js\"]').length"), 1)
            self.assertEqual(f.evaluate("document.querySelectorAll('audio').length"), 0, "iframe 里没有播放器")
            self.assertEqual(f.evaluate("typeof WBC"), "object")
            f.wait_for_function("typeof WBHandoff==='object'", timeout=10000)
            self.assertEqual(errs, [])
            shots = os.environ.get("PERF_SHOTS_DIR")
            if shots:
                p.screenshot(path=os.path.join(shots, "perf-home-mobile.png"))
        finally:
            c.close()


if __name__ == "__main__":
    unittest.main()
