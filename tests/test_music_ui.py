"""音乐源浏览器用例（桌面 1280 + 手机 390 各一遍，全程不能有 pageerror / console error）：
设置页添加 Subsonic 源（密码「显示」开关）→ 测试连接 → 添加网易云源（桌面走「内置直连」+ 假官方服务器，手机走「自建兼容服务」；
地址框只在兼容服务模式显示）→ 扫码面板（等待/已扫/成功）→ 设为当前 → 曲库显示源名、我喜欢/每日推荐/最近播放（打开、点歌播放）/歌单 → 曲库里切回 Subsonic
（全部歌曲、排序）。截图存 /tmp/music-*.png。"""
import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
from tests import music_testkit as K  # noqa: I001

import os
import unittest
from unittest.mock import patch

from tests.test_music_netease import cdn_dns, cdn_route, ne_route, official_route, CDN, WKEY
from wbcore.music import netease
from wbcore.music import neteasecrypto as C
from tests.test_music_sources import subsonic_route, PW

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


@unittest.skipIf(sync_playwright is None or not os.path.exists("/usr/bin/chromium"), "需要 playwright 和 chromium")
class MusicUITest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = K.App()

    @classmethod
    def tearDownClass(cls):
        cls.app.close()

    def run_flow(self, tag, vw, vh, mobile, mode):
        K.reset_state()
        seen_sub, seen_ne = {}, {}
        sub = K.Fake(subsonic_route("navidrome", seen_sub))
        cdn = K.Fake(cdn_route(seen_ne))
        CDN["port"] = cdn.srv.server_address[1]
        ne = K.Fake(ne_route(seen_ne, CDN["port"]))
        web, eapi = K.Fake(official_route(seen_ne, "web")), K.Fake(official_route(seen_ne, "eapi"))
        errors, bad = [], []
        try:
            with cdn_dns(), sync_playwright() as pw, patch.dict(netease.HOSTS, {"web": web.url, "eapi": eapi.url}), \
                    patch.object(C, "random_key", return_value=WKEY):
                br = pw.chromium.launch(executable_path="/usr/bin/chromium", args=["--no-sandbox"])
                ctx = br.new_context(viewport={"width": vw, "height": vh}, is_mobile=mobile, has_touch=mobile)
                ctx.add_cookies([{"name": "wb_sess", "value": K.TOKEN, "domain": "127.0.0.1", "path": "/"}])
                pg = ctx.new_page()
                pg.on("pageerror", lambda e: errors.append("pageerror: " + str(e)))
                pg.on("console", lambda m: m.type == "error" and errors.append("console: " + m.text))
                pg.on("response", lambda r: r.status >= 400 and bad.append("%d %s" % (r.status, r.url)))
                base = "http://127.0.0.1:%d" % self.app.srv.server_port
                pg.goto(base + "/?mode=settings&_wb_player_frame=1")
                pg.wait_for_selector("#nd-card .ms-empty")
                # —— 添加 Subsonic 源 ——
                pg.click("[data-ms=add]")
                pg.wait_for_selector("#msModal.open .ms-form")
                self.assertEqual(pg.eval_on_selector("#ms-type", "e => e.value"), "subsonic")
                pg.fill("#ms-name", "家里 Navidrome")
                pg.fill("#ms-f-url", sub.url)
                pg.fill("#ms-f-username", "u")
                pg.fill("#ms-f-password", PW)
                self.assertEqual(pg.get_attribute("#ms-f-password", "type"), "password")
                pg.click("[data-ms=eye][data-for=ms-f-password]")
                self.assertEqual(pg.get_attribute("#ms-f-password", "type"), "text")
                pg.click("[data-ms=eye][data-for=ms-f-password]")
                pg.click("#msModal button[type=submit]")
                pg.wait_for_selector(".ms-row .ak-res.ok")             # 保存后自动测试：连接正常
                # 「测试中…」也是 .ok 样式：等到真结果出来再断言（原来这里偶发竞态）
                pg.wait_for_function("(document.querySelector('.ms-row .ak-res.ok')||{}).textContent.indexOf('测试中') < 0")
                self.assertIn("连接正常", pg.inner_text(".ms-row .ak-res.ok"))
                self.assertIn("当前", pg.inner_text(".ms-row.on"))
                # 编辑时密码不回显
                pg.click(".ms-row [data-ms=edit]")
                pg.wait_for_selector("#msModal.open #ms-f-password")
                self.assertEqual(pg.eval_on_selector("#ms-f-password", "e => e.value"), "")
                self.assertIn("已保存", pg.get_attribute("#ms-f-password", "placeholder"))
                pg.click("#msModal [data-ms=close]")
                pg.wait_for_function("!document.querySelector('#msModal.open')")
                # —— 添加网易云源 + 扫码 ——
                pg.click("[data-ms=add]")
                pg.wait_for_selector("#msModal.open #ms-type")
                pg.select_option("#ms-type", "netease")
                pg.wait_for_selector("#ms-f-realip")
                self.assertIn("非官方", pg.inner_text("#msModal .ms-note"))
                self.assertEqual(pg.eval_on_selector("#ms-f-mode", "e => e.value"), "builtin")   # 默认内置直连
                self.assertFalse(pg.is_visible("#ms-f-url"))                                     # 内置不用填地址
                pg.select_option("#ms-f-mode", "proxy")
                self.assertTrue(pg.is_visible("#ms-f-url"))
                if mode == "proxy":
                    pg.fill("#ms-f-url", ne.url)
                else:
                    pg.select_option("#ms-f-mode", "builtin")
                    self.assertFalse(pg.is_visible("#ms-f-url"))
                pg.screenshot(path="/tmp/music-netease-form-%s.png" % tag)
                pg.click("#msModal button[type=submit]")
                pg.wait_for_selector(".ms-row [data-ms=qr]")
                pg.click(".ms-row [data-ms=qr]")
                pg.wait_for_selector("#msModal.open #ms-qr-img")
                pg.wait_for_timeout(400)
                pg.screenshot(path="/tmp/music-netease-qr-%s.png" % tag)
                seen_ne["qr"] = 802
                pg.wait_for_function("document.getElementById('ms-qr-st').textContent.indexOf('已扫码') >= 0", timeout=8000)
                seen_ne["qr"] = 803
                pg.wait_for_function("!document.querySelector('#msModal.open')", timeout=10000)
                pg.wait_for_selector(".ms-ne .ms-vip")
                self.assertIn("测试用户", pg.inner_text(".ms-ne"))
                self.assertIn("内置直连" if mode == "builtin" else "自建兼容服务", pg.inner_text(".ms-row:not(.on) .ms-sub"))
                # 设为当前
                pg.click(".ms-row:not(.on) [data-ms=use]")
                pg.wait_for_function("(document.querySelector('.ms-row.on .ms-name')||{}).textContent.indexOf('网易云') >= 0")
                pg.wait_for_selector(".ms-row.on .ak-res.ok")
                pg.wait_for_timeout(300)
                pg.screenshot(path="/tmp/music-sources-%s.png" % tag, full_page=True)
                # —— 曲库 ——
                pg.goto(base + "/?mode=settings")
                pg.wait_for_function("window.__wbpPlayer && document.querySelector('#wbpSourceBar:not([hidden])')")
                pg.evaluate("() => { var ap = window.__wbpPlayer; if (ap.mode === 'mini') ap.setMode('normal'); ap.list.show(); }")
                pg.wait_for_selector(".wbp-library:not([hidden])")
                pg.wait_for_function("document.querySelectorAll('.wbp-library .aplayer-list ol li').length === 2")
                opts = pg.eval_on_selector_all("#wbpLibrarySelect option", "os => os.map(o => o.textContent)")
                self.assertEqual(opts, ["搜索结果", "♥ 我喜欢", "☀ 每日推荐", "↺ 最近播放", "跑步（2 首）"]
                                 + (["大歌单（450 首）"] if mode == "builtin" else []))
                self.assertFalse(pg.is_visible("#wbpSortSelect"))         # 网易云没有排序
                self.assertTrue(pg.is_visible("#wbpSourceSelect"))
                self.assertIn("网易云", pg.eval_on_selector("#wbpSourceSelect", "s => s.options[s.selectedIndex].textContent"))
                pg.select_option("#wbpLibrarySelect", label="☀ 每日推荐")
                pg.wait_for_function("document.querySelectorAll('.wbp-library .aplayer-list ol li').length === 1")
                pg.wait_for_timeout(300)
                pg.screenshot(path="/tmp/music-library-netease-%s.png" % tag)
                # 最近播放：和其他列表一样载入播放队列，点一首能放
                pg.select_option("#wbpLibrarySelect", label="↺ 最近播放")
                pg.wait_for_function("document.querySelectorAll('.wbp-library .aplayer-list ol li').length === 3")
                titles = pg.eval_on_selector_all(".wbp-library .aplayer-list ol li .aplayer-list-title", "ls => ls.map(l => l.textContent)")
                self.assertEqual(titles, ["歌900", "歌200", "歌100"])
                self.assertIn("歌单共 3 首", pg.inner_text(".wbp-library"))
                pg.click(".wbp-library .aplayer-list ol li:nth-child(3)")
                pg.wait_for_function("window.__wbpPlayer.list.index === 2 && "
                                     "document.querySelector('#wbpAplayer .aplayer-title').textContent === '歌100'")
                self.assertEqual(pg.evaluate("() => window.__wbpPlayer.list.audios.length"), 3)
                pg.evaluate("() => window.__wbpPlayer.pause()")
                pg.wait_for_timeout(300)
                pg.screenshot(path="/tmp/music-library-recent-%s.png" % tag)
                # 曲库里切回 Subsonic
                pg.select_option("#wbpSourceSelect", label="家里 Navidrome")
                pg.wait_for_function("document.querySelector('#wbpLibrarySelect option').textContent === '全部歌曲'")
                pg.wait_for_function("document.querySelectorAll('.wbp-library .aplayer-list ol li').length === 100")
                self.assertTrue(pg.is_visible("#wbpSortSelect"))
                opts = pg.eval_on_selector_all("#wbpLibrarySelect option", "os => os.map(o => o.textContent)")
                self.assertEqual(opts, ["全部歌曲", "♥ 我喜欢", "↺ 最近播放", "我的歌单（2 首）"])     # Navidrome 也有最近播放
                pg.wait_for_timeout(300)
                pg.screenshot(path="/tmp/music-library-switch-%s.png" % tag)
                st, d = self.app.js("GET", "/api/player/direct")
                self.assertEqual(d["source"]["name"], "家里 Navidrome")
                br.close()
        finally:
            for f in (sub, cdn, ne, web, eapi):
                self.assertEqual(f.srv.errors, [])
                f.close()
        self.assertEqual(errors, [], "%s：pageerror / console error；4xx/5xx：%s" % (tag, bad))

    def test_desktop(self):
        self.run_flow("desktop", 1280, 860, False, "builtin")

    def test_mobile(self):
        self.run_flow("mobile", 390, 844, True, "proxy")


if __name__ == "__main__":
    unittest.main()
