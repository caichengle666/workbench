import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
# 运行数据一律写临时目录，必须在 import app / wbcore 之前设好，测试不往仓库根目录写 auth.json、chat/ 等（L6）
import atexit as _atexit
import os as _os
import shutil as _shutil
import tempfile as _tempfile
_WB_TEST_STATE = _tempfile.mkdtemp(prefix="wb-test-state-")
_os.environ["WB_STATE_DIR"] = _WB_TEST_STATE
_atexit.register(_shutil.rmtree, _WB_TEST_STATE, True)
import json
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


PROJECT = REPO_ROOT
FIXTURE = b'''<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="stylesheet" href="/static/APlayer.min.css">
<link rel="stylesheet" href="/static/wbp-player.css">
</head><body><div id="wbpAplayer"></div>
<script src="/static/APlayer.min.js"></script>
<script src="/static/wbp-player.js"></script></body></html>'''


class FixtureHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(PROJECT), **kwargs)

    def do_GET(self):
        if urlsplit(self.path).path in ("/", "/index.html"):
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
class PlayerColorControlTest(unittest.TestCase):
    def test_color_picker_is_inside_playlist_header_and_does_not_cover_player(self):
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
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page_errors = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))

            def api_response(route):
                path = urlsplit(route.request.url).path
                if path.endswith("/playlists"):
                    payload = {"ok": True, "playlists": []}
                else:
                    payload = {"ok": True, "tracks": [], "nextOffset": 0, "hasMore": False}
                route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))

            page.route("**/api/player/**", api_response)
            page.goto("http://127.0.0.1:%d/" % server.server_port, wait_until="load")
            page.wait_for_function("window.__wbpPlayer && document.querySelector('#wbpLibraryClose')")
            control = page.locator(".wbp-lyric-color-control")
            self.assertFalse(control.is_visible(), "歌单关闭时不应出现悬浮色彩按钮")

            page.locator(".aplayer-icon-menu").click(force=True)
            page.locator(".wbp-library:not([hidden])").wait_for(state="visible")
            self.assertTrue(control.is_visible())
            self.assertTrue(control.evaluate("e => e.parentElement.classList.contains('wbp-library-header-actions')"))
            self.assertEqual(control.inner_text().strip(), "调色", "入口应明确标注用途")

            control_box = control.bounding_box()
            close_box = page.locator("#wbpLibraryClose").bounding_box()
            self.assertLessEqual(control_box["x"] + control_box["width"], close_box["x"] + 1,
                                 "选色按钮应在标题栏关闭按钮旁，不与其重叠")

            def overlaps(a, b):
                return (a["x"] < b["x"] + b["width"] and a["x"] + a["width"] > b["x"]
                        and a["y"] < b["y"] + b["height"] and a["y"] + a["height"] > b["y"])

            for selector in (".aplayer-pic", ".aplayer-controller"):
                self.assertFalse(overlaps(control_box, page.locator(selector).bounding_box()),
                                 "选色按钮不能遮挡封面或播放控制：" + selector)

            theme_panel = page.locator(".wbp-theme-panel")
            self.assertFalse(theme_panel.is_visible(), "配色面板默认收起")
            control.click()
            theme_panel.wait_for(state="visible")

            def set_input(key, value):
                theme_panel.locator("[data-k=%s]" % key).evaluate(
                    "(e, v) => {e.value=v;e.dispatchEvent(new Event('input',{bubbles:true}));}", value)

            set_input("lyric", "#2a92d6")
            self.assertEqual(page.evaluate("localStorage.getItem('wbp_lyric_color_v1')"), "#2a92d6")
            set_input("accent", "#22b07d")
            self.assertEqual(page.evaluate("getComputedStyle(document.querySelector('.aplayer-played')).backgroundColor"),
                             "rgb(34, 176, 125)", "主题色应作用到播放器本体进度条")
            page.wait_for_function("getComputedStyle(document.querySelector('.aplayer-pic')).backgroundColor === 'rgb(34, 176, 125)'",
                                   timeout=2000)  # 封面底色带过渡动画
            set_input("text", "#ff0000")
            self.assertEqual(page.evaluate("getComputedStyle(document.querySelector('.aplayer-title')).color"), "rgb(255, 0, 0)")
            set_input("alpha", "80")
            saved = json.loads(page.evaluate("localStorage.getItem('wbp_player_theme_v1')"))
            self.assertEqual(saved, {"accent": "#22b07d", "text": "#ff0000", "alpha": 80})
            page.reload(wait_until="load")
            page.wait_for_function("window.__wbpPlayer && document.querySelector('#wbpLibraryClose')")
            self.assertEqual(page.evaluate("getComputedStyle(document.querySelector('.aplayer-played')).backgroundColor"),
                             "rgb(34, 176, 125)", "刷新后配色应保留")
            page.evaluate("localStorage.setItem('wbp_player_theme_v1','{\"accent\":\"red;x\",\"alpha\":\"abc\"}')")
            page.reload(wait_until="load")
            page.wait_for_function("window.__wbpPlayer && document.querySelector('#wbpLibraryClose')")
            self.assertEqual(page.evaluate("getComputedStyle(document.querySelector('.aplayer-played')).backgroundColor"),
                             "rgb(238, 130, 67)", "存了坏值应退回默认")
            page.locator(".aplayer-icon-menu").click(force=True)
            page.locator(".wbp-library:not([hidden])").wait_for(state="visible")
            control.click()
            theme_panel.wait_for(state="visible")
            theme_panel.locator("[data-act=reset]").click()
            self.assertEqual(page.evaluate("localStorage.getItem('wbp_lyric_color_v1')"), "#ffffff")
            page.locator("#wbpLibraryClose").click()
            page.locator(".wbp-library[hidden]").wait_for(state="attached", timeout=3000)
            self.assertFalse(control.is_visible(), "关闭歌单后色彩按钮应随面板一同收起")
            self.assertFalse(theme_panel.is_visible(), "关闭歌单后配色面板应一同收起")

            self.assertEqual(page.locator(".wbp-cover-mode-button").count(), 0, "页面上不再有「只显示封面」按钮")
            self.assertEqual(_visible_icons_on_cover(page), [], "完整播放器封面上没有任何图标")
            desktop_player = page.locator(".aplayer-body").bounding_box()
            self.assertAlmostEqual(desktop_player["width"], 326, delta=1, msg="桌面播放器卡片应更紧凑")
            page.locator(".aplayer-pic").dblclick()
            page.locator("#wbpAplayer .aplayer-info").wait_for(state="hidden")
            self.assertIn("wbp-cover-only", page.locator("#wbpAplayer").get_attribute("class"))
            self.assertEqual(page.locator("#wbpAplayer .aplayer-body button:visible").count(), 0, "封面模式下不显示任何角标")
            page.wait_for_function("Math.abs(document.querySelector('.aplayer-body').getBoundingClientRect().width - 60) < 1")
            cover_box = page.locator(".aplayer-body").bounding_box()
            self.assertAlmostEqual(cover_box["width"], 60, delta=1, msg="封面模式是约 60px 的圆形唱片")
            self.assertAlmostEqual(cover_box["height"], 60, delta=1)
            self.assertEqual(page.locator(".aplayer-miniswitcher").evaluate("e => getComputedStyle(e).display"), "none")
            page.mouse.dblclick(cover_box["x"] + 30, cover_box["y"] + 30)
            page.locator(".aplayer-info").wait_for(state="visible")
            self.assertEqual(_visible_icons_on_cover(page), [], "回到完整播放器后封面上仍没有图标")
            page.wait_for_function("Math.abs(document.querySelector('.aplayer-body').getBoundingClientRect().width - 326) < 1")
            self.assertAlmostEqual(page.locator(".aplayer-body").bounding_box()["width"], 326, delta=1)

            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_function("Math.abs(document.querySelector('.aplayer-body').getBoundingClientRect().width - 320) < 1")
            self.assertAlmostEqual(page.locator(".aplayer-body").bounding_box()["width"], 320, delta=1,
                                   msg="手机播放器卡片宽度应控制在 320px")
            page.wait_for_timeout(300)
            page.locator(".aplayer-pic").dblclick()
            page.wait_for_function("Math.abs(document.querySelector('.aplayer-body').getBoundingClientRect().width - 60) < 1")
            mobile_cover = page.locator(".aplayer-body").bounding_box()
            self.assertAlmostEqual(mobile_cover["width"], 60, delta=1)
            self.assertGreater(mobile_cover["x"], 390 - 100, "手机封面应贴在原播放器的右侧位置")
            page.mouse.dblclick(mobile_cover["x"] + 30, mobile_cover["y"] + 30)
            page.locator(".aplayer-info").wait_for(state="visible")
            page.set_viewport_size({"width": 1440, "height": 900})

            switch = page.locator(".aplayer-miniswitcher button")
            switch.click()
            player = page.locator("#wbpAplayer.aplayer.aplayer-fixed.aplayer-narrow")
            player.wait_for(state="visible")
            box = player.bounding_box()
            self.assertAlmostEqual(box["width"], 16, delta=1, msg="收起把手是 16px 宽的窄条")
            self.assertAlmostEqual(box["height"], 52, delta=1)
            self.assertLessEqual(box["x"], 1, "PC 收起时把手吸到播放器所在一侧（左侧屏幕边缘）")
            self.assertEqual(page.locator(".aplayer-pic").evaluate("e => getComputedStyle(e).display"), "none")
            self.assertEqual(page.locator(".aplayer-info").evaluate("e => getComputedStyle(e).display"), "none")

            handle = page.locator(".aplayer-miniswitcher")
            handle_box = handle.bounding_box()
            page.mouse.move(handle_box["x"] + handle_box["width"] / 2,
                            handle_box["y"] + handle_box["height"] / 2)
            page.mouse.down()
            page.mouse.move(1436, handle_box["y"] + 60, steps=8)
            page.mouse.up()
            player_box = player.bounding_box()
            self.assertGreaterEqual(player_box["x"], 1440 - player_box["width"] - 1, "拖动把手后应能收进右侧屏幕边缘")
            self.assertFalse(page_errors, page_errors)
        finally:
            if browser:
                browser.close()
            playwright.stop()
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


def _visible_icons_on_cover(page):
    """完整播放器封面（.aplayer-pic）里以及压在封面上的可见元素（按钮、svg、图标）。"""
    return page.evaluate("""(() => {
        var pic = document.querySelector('#wbpAplayer .aplayer-pic'), out = [];
        if (!pic) return out;
        var pr = pic.getBoundingClientRect();
        function shown(e){ var cs = getComputedStyle(e), r = e.getBoundingClientRect();
            return r.width > 0 && r.height > 0 && cs.display !== 'none' && cs.visibility !== 'hidden' && cs.opacity !== '0'; }
        Array.prototype.forEach.call(pic.querySelectorAll('*'), function (e) { if (shown(e)) out.push('in-pic:' + (e.getAttribute('class') || e.tagName)); });
        Array.prototype.forEach.call(document.querySelectorAll('#wbpAplayer .aplayer-body button, #wbpAplayer .aplayer-body svg'), function (e) {
            if (pic.contains(e) || !shown(e)) return;
            var r = e.getBoundingClientRect();
            if (r.left < pr.right && r.right > pr.left && r.top < pr.bottom && r.bottom > pr.top) out.push('over-pic:' + (e.getAttribute('class') || e.tagName));
        });
        return out;})()""")


# 记录页面上出现过的每一个轻提示（.wbp-cover-hint）的文字，用来断言两个提示各只出现一次。
HINT_RECORDER = """
window.__hints = [];
new MutationObserver(function (ms) { ms.forEach(function (m) { Array.prototype.forEach.call(m.addedNodes, function (n) {
  if (n.nodeType === 1 && n.classList.contains('wbp-cover-hint')) window.__hints.push(n.textContent);
}); }); }).observe(document, {childList: true, subtree: true});
"""

FULL_LABEL = "单击播放/暂停，双击只显示封面"
DISC_LABEL = "单击播放/暂停，双击展开"


def _start_fixture():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _empty_api(route):
    path = urlsplit(route.request.url).path
    if path.endswith("/playlists"):
        payload = {"ok": True, "playlists": []}
    else:
        payload = {"ok": True, "tracks": [], "nextOffset": 0, "hasMore": False}
    route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))


class PlayerCoverDiscStaticTest(unittest.TestCase):
    """不依赖浏览器的源码断言：新类名、样式、localStorage 键和 ?v= 同步。"""

    def test_cover_disc_and_slim_tab_sources(self):
        css = (PROJECT / "static" / "wbp-player.css").read_text(encoding="utf-8")
        js = (PROJECT / "static" / "wbp-player.js").read_text(encoding="utf-8")
        shell = (PROJECT / "wbcore" / "views_shell.py").read_text(encoding="utf-8")
        for needle in (".wbp-cover-ring", ".wbp-cover-progress", ".wbp-cover-play", "wbp-cover-dragging",
                       "@keyframes wbp-cover-spin", "@-webkit-keyframes wbp-cover-spin", "prefers-reduced-motion",
                       "wbp-playing", "stroke:var(--wbp-accent", "border-radius:50%", "safe-area-inset-bottom",
                       ".aplayer-miniswitcher:before", "width:16px!important", ".wbp-cover-hint", ".wbp-full-hint",
                       "#wbpAplayer .aplayer-pic .aplayer-button{display:none!important}", "touch-action:none",
                       "touch-action:manipulation"):
            self.assertIn(needle, css, needle)
        for needle in ("wbp_player_cover_pos_v1", "wbp-cover-ring", "wbp_player_tab_position_v1", "TAB_W=16",
                       "'pointermove'", "< 6", "orientationchange", FULL_LABEL, DISC_LABEL, "双击封面可缩小",
                       "wbp_player_cover_hint_v1", "wbp_player_full_hint_v1", "TAP_DELAY = 250", "'pointerup'",
                       "'touchend'", "passive: false", "function tapGesture(", "tapGesture(function"):
            self.assertIn(needle, js, needle)
        self.assertEqual(js.count("tapGesture(function"), 2, "完整播放器封面和唱片共用同一个 tapGesture")
        self.assertNotIn("wbp-cover-mode-button", js, "封面按钮整个从 DOM 去掉")
        self.assertNotIn("wbp-cover-mode-button", css, "封面按钮的样式一并删掉")
        self.assertNotIn("coverToggle", js, "不再有指向封面按钮的引用")
        self.assertFalse("'展开完整播放器'" in js, "封面模式不再有展开角标")
        self.assertFalse("'dblclick', function" in js.split("// 展开的播放器：")[0], "封面双击不能依赖 dblclick 事件")
        self.assertFalse("hover:hover" in css, "封面角标的悬停显示规则已删除")
        self.assertNotIn("new Audio", js, "页面只能有一个 audio")
        self.assertNotIn("createElement('audio')", js, "页面只能有一个 audio")
        self.assertNotIn("=>", js, "wbp-player.js 保持 ES5 写法")
        self.assertNotRegex(js, r"\b(let|const) ", "wbp-player.js 保持 ES5 写法")
        # 曲库和播放器本体共用同一个宽度/左边距变量，不再各写一份数字；横向越界由 placeLib 收回。
        self.assertIn("--wbp-body-w:min(326px,calc(100vw - 50px))", css)
        self.assertIn("width:var(--wbp-body-w)!important", css)
        self.assertIn("width:var(--wbp-body-w,", css)
        self.assertIn("left:var(--wbp-body-left", css)
        self.assertNotIn("min(400px", css, "曲库不再比播放器本体宽")
        self.assertIn("--wbp-lib-shift", css)
        for needle in ("--wbp-lib-shift", "--wbp-lib-cut", "LIB_EDGE=4", "'transitionend'", "'listadd'"):
            self.assertIn(needle, js, needle)
        self.assertRegex(shell, r"wbp-player\.css\?v=20261204ps2")
        css = (REPO_ROOT / "static" / "wbp-player.css").read_text(encoding="utf-8")
        self.assertNotIn("appearance:base-select", css)   # 2026-12-04：播放器下拉改由全站 WBC 下拉列表接管
        self.assertRegex(shell, r"wbp-player\.js\?v=20261203p")


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class PlayerCoverDiscTest(unittest.TestCase):
    def test_cover_disc_floats_anywhere_and_tab_is_slim(self):
        server, thread = _start_fixture()
        playwright = sync_playwright().start()
        browser = None
        try:
            browser = playwright.chromium.launch(executable_path="/usr/bin/chromium", headless=True, args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.add_init_script(HINT_RECORDER)
            page_errors = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.route("**/api/player/**", _empty_api)
            page.goto("http://127.0.0.1:%d/" % server.server_port, wait_until="load")
            page.wait_for_function("window.__wbpPlayer && document.querySelector('#wbpLibraryClose')")
            # APlayer 的 audio 不挂进 DOM；页面上不能再多出第二个 <audio>（iOS 锁屏会跟错元素）。
            self.assertLessEqual(page.locator("audio").count(), 1, "页面只能有一个 audio")
            self.assertTrue(page.evaluate("window.__wbpPlayer.audio instanceof HTMLAudioElement"))
            # 末尾的 0：让 evaluate 返回数字，否则 Playwright 会把返回的函数当成要执行的脚本调用一次。
            page.evaluate("window.__toggles = 0; window.__wbpPlayer.toggle = function(){ window.__toggles++; }; 0")

            pic = page.locator(".aplayer-pic")

            def pic_center():
                b = pic.bounding_box()
                return b["x"] + b["width"] / 2, b["y"] + b["height"] / 2

            def cover_mode():
                return "wbp-cover-only" in (page.locator("#wbpAplayer").get_attribute("class") or "")

            def wait_disc():
                page.wait_for_function("Math.abs(document.querySelector('.aplayer-body').getBoundingClientRect().width - 60) < 1")

            def enter_cover():
                # 完整播放器：双击封面进入封面模式。
                page.mouse.dblclick(*pic_center())
                wait_disc()
                page.wait_for_timeout(300)

            # 完整播放器：页面上没有封面按钮，封面上没有任何图标（悬停也没有）。
            self.assertEqual(page.locator(".wbp-cover-mode-button").count(), 0, "页面上找不到封面按钮")
            page.mouse.move(*pic_center())
            page.wait_for_timeout(200)
            self.assertEqual(_visible_icons_on_cover(page), [], "完整播放器封面上没有任何图标")
            self.assertEqual(page.evaluate("document.querySelectorAll('[aria-controls],[aria-describedby],[aria-labelledby]').length"), 0,
                             "不留指向已删除按钮的 aria 引用")
            self.assertEqual(pic.get_attribute("title"), FULL_LABEL)
            self.assertEqual(pic.get_attribute("aria-label"), FULL_LABEL)
            self.assertEqual(pic.get_attribute("role"), "button")
            self.assertEqual(pic.get_attribute("tabindex"), "0")
            full_pic = page.evaluate("""(() => {var cs = getComputedStyle(document.querySelector('.aplayer-pic'));
                return {touch: cs.touchAction, sel: cs.userSelect || cs.webkitUserSelect};})()""")
            self.assertEqual(full_pic["touch"], "manipulation", "完整播放器封面禁止双击缩放")
            self.assertEqual(full_pic["sel"], "none", "连点封面不选中文字")

            # 第一次显示完整播放器：提示「双击封面可缩小」，在封面上方、不压封面、不挡点击，记到新键。
            full_hint = page.locator(".wbp-cover-hint.wbp-full-hint")
            full_hint.wait_for(state="visible", timeout=1000)
            self.assertEqual(full_hint.inner_text().strip(), "双击封面可缩小")
            self.assertEqual(page.evaluate("localStorage.getItem('wbp_player_full_hint_v1')"), "1")
            self.assertIsNone(page.evaluate("localStorage.getItem('wbp_player_cover_hint_v1')"), "两个提示的键分开")
            fh, pb = full_hint.bounding_box(), pic.bounding_box()
            self.assertLessEqual(fh["y"] + fh["height"], pb["y"], "提示在封面上方，不压在封面上")
            self.assertEqual(full_hint.evaluate("e => getComputedStyle(e).pointerEvents"), "none", "提示不挡点击")
            full_hint.wait_for(state="detached", timeout=3000)

            # 完整播放器单击封面：等约 250ms 才切换，只切一次（APlayer 自带的封面 click 被拦住）；不进封面模式。
            page.mouse.click(*pic_center())
            self.assertEqual(page.evaluate("window.__toggles"), 0, "单击要等一下，确认不是双击再切换")
            page.wait_for_function("window.__toggles === 1", timeout=1000)
            page.wait_for_timeout(400)
            self.assertEqual(page.evaluate("window.__toggles"), 1, "完整播放器单击封面只切换一次")
            self.assertFalse(cover_mode(), "单击不进入封面模式")
            pic.evaluate("e => e.click()")
            self.assertEqual(page.evaluate("window.__toggles"), 2, "读屏激活完整播放器封面切换一次播放")
            self.assertFalse(cover_mode())
            page.evaluate("window.__toggles = 1; 0")
            self.assertEqual(page.evaluate("getSelection().toString()"), "", "连点不选中文字")

            # 完整播放器双击封面：进入封面模式，播放状态不变。
            self.assertIsNone(page.evaluate("localStorage.getItem('wbp_player_cover_hint_v1')"))
            page.mouse.dblclick(*pic_center())
            wait_disc()
            page.wait_for_timeout(450)
            self.assertTrue(cover_mode(), "双击封面进入封面模式")
            self.assertEqual(page.evaluate("window.__toggles"), 1, "双击只进封面模式、不切换播放")
            self.assertEqual(page.evaluate("getSelection().toString()"), "", "双击不选中文字")
            # 读屏软件激活（detail=0 的 click，不经过指针）：当作一次单击，不切模式。
            pic.evaluate("e => e.click()")
            self.assertEqual(page.evaluate("window.__toggles"), 2, "读屏激活唱片切换一次播放")
            self.assertTrue(cover_mode())
            page.evaluate("window.__toggles = 0; 0")

            # 封面模式下没有任何角标（桌面悬停也不出现）。
            disc = page.locator(".aplayer-body").bounding_box()
            page.mouse.move(disc["x"] + 30, disc["y"] + 30)
            page.wait_for_timeout(200)
            self.assertEqual(page.locator("#wbpAplayer .aplayer-body button:visible").count(), 0, "唱片上没有任何按钮/角标")
            self.assertEqual(page.locator(".wbp-full-hint").count(), 0, "进入封面模式时完整播放器的提示已收掉")

            # 第一次进入：唱片旁约 2 秒的「双击展开」提示，记到新键。
            hint = page.locator(".wbp-cover-hint")
            self.assertEqual(hint.inner_text().strip(), "双击展开")
            self.assertEqual(page.evaluate("localStorage.getItem('wbp_player_cover_hint_v1')"), "1")
            hint_box = hint.bounding_box()
            self.assertTrue(hint_box["x"] >= disc["x"] + disc["width"] or hint_box["x"] + hint_box["width"] <= disc["x"],
                            "提示在唱片旁边，不压在唱片上")
            self.assertEqual(hint.evaluate("e => getComputedStyle(e).pointerEvents"), "none", "提示不挡点击")
            hint.wait_for(state="detached", timeout=3000)

            pic_style = page.evaluate("""(() => {var p = document.querySelector('.aplayer-pic'), cs = getComputedStyle(p);
                return {radius: cs.borderTopLeftRadius, anim: cs.animationName, state: cs.animationPlayState, touch: cs.touchAction,
                        sel: cs.userSelect || cs.webkitUserSelect, w: p.getBoundingClientRect().width, role: p.getAttribute('role'),
                        title: p.getAttribute('title'), label: p.getAttribute('aria-label'), tab: p.getAttribute('tabindex')};})()""")
            self.assertEqual(pic_style["radius"], "50%", "封面是圆形唱片")
            self.assertEqual(pic_style["anim"], "wbp-cover-spin")
            self.assertEqual(pic_style["state"], "paused", "暂停时唱片不转")
            self.assertEqual(pic_style["role"], "button")
            self.assertEqual(pic_style["tab"], "0")
            self.assertEqual(pic_style["title"], DISC_LABEL)
            self.assertEqual(pic_style["label"], DISC_LABEL)
            self.assertEqual(pic_style["touch"], "none", "唱片禁止双击缩放")
            self.assertEqual(pic_style["sel"], "none", "连点不选中文字")
            ring = page.locator(".wbp-cover-ring")
            self.assertTrue(ring.is_visible(), "封面模式显示进度环")
            self.assertEqual(page.evaluate("getComputedStyle(document.querySelector('.wbp-cover-progress')).stroke"),
                             "rgb(238, 130, 67)", "进度环用主题色 --wbp-accent")
            self.assertNotEqual(page.evaluate("getComputedStyle(document.querySelector('.wbp-cover-play')).opacity"), "0",
                                "暂停时显示播放三角")
            page.evaluate("document.querySelector('#wbpAplayer').classList.add('wbp-playing')")
            self.assertEqual(page.evaluate("getComputedStyle(document.querySelector('.aplayer-pic')).animationPlayState"), "running",
                             "播放时唱片转动")
            page.wait_for_timeout(400)   # 图标切换有 .2s 渐变
            self.assertEqual(page.evaluate("getComputedStyle(document.querySelector('.wbp-cover-pause')).opacity"), "1",
                             "播放时显示半透明暂停图标")
            self.assertEqual(page.evaluate("getComputedStyle(document.querySelector('.wbp-cover-play')).opacity"), "0",
                             "播放时隐藏播放三角")
            self.assertEqual(page.evaluate("getComputedStyle(document.querySelector('.aplayer-pic'),'::after').content"), "none",
                             "唱片中间不再有黑洞")
            page.evaluate("document.querySelector('#wbpAplayer').classList.remove('wbp-playing')")
            page.emulate_media(reduced_motion="reduce")
            self.assertEqual(page.evaluate("getComputedStyle(document.querySelector('.aplayer-pic')).animationName"), "none",
                             "减少动态效果时不转")
            page.emulate_media(reduced_motion="no-preference")

            # 单击：约 250ms 后切换一次（APlayer 自带的封面 click 被拦住，不会多切一次）；小于 6px 的抖动仍算单击。
            page.mouse.click(disc["x"] + 30, disc["y"] + 30)
            self.assertEqual(page.evaluate("window.__toggles"), 0, "单击要等一下，确认不是双击再切换")
            page.wait_for_function("window.__toggles === 1", timeout=1000)
            page.wait_for_timeout(400)
            self.assertEqual(page.evaluate("window.__toggles"), 1, "单击唱片只切换一次播放/暂停")
            page.mouse.move(disc["x"] + 30, disc["y"] + 30)
            page.mouse.down()
            page.mouse.move(disc["x"] + 33, disc["y"] + 32, steps=2)
            page.mouse.up()
            page.wait_for_timeout(450)
            self.assertEqual(page.evaluate("window.__toggles"), 2, "移动不到 6px 仍算单击")
            self.assertIsNone(page.evaluate("localStorage.getItem('wbp_player_cover_pos_v1')"))
            self.assertEqual(page.evaluate("getSelection().toString()"), "", "连点不选中文字")

            # 键盘（封面模式规则不变）：回车/空格切换，Esc 展开且播放状态不变，焦点落在完整播放器的封面上。
            pic.focus()
            page.keyboard.press("Enter")
            page.keyboard.press(" ")
            self.assertEqual(page.evaluate("window.__toggles"), 4, "回车和空格各切换一次")
            page.keyboard.press("Escape")
            page.locator(".aplayer-info").wait_for(state="visible")
            self.assertFalse(cover_mode())
            self.assertEqual(page.evaluate("window.__toggles"), 4, "Esc 只展开")
            self.assertTrue(page.evaluate("document.activeElement === document.querySelector('.aplayer-pic')"),
                            "展开后焦点落在完整播放器的封面上")
            self.assertEqual(pic.get_attribute("title"), FULL_LABEL, "回到完整播放器换成完整播放器的说明")
            self.assertEqual(pic.get_attribute("aria-label"), FULL_LABEL)
            self.assertEqual(page.locator(".wbp-cover-hint").count(), 0, "完整播放器的提示只出现一次")
            # 完整播放器键盘：回车/空格切换播放，C 进入封面模式（播放状态不变、焦点留在唱片上）。
            page.keyboard.press("Enter")
            page.keyboard.press(" ")
            self.assertEqual(page.evaluate("window.__toggles"), 6, "完整播放器回车和空格各切换一次")
            self.assertFalse(cover_mode())
            page.keyboard.press("c")
            wait_disc()
            self.assertTrue(cover_mode(), "C 键进入封面模式")
            self.assertEqual(page.evaluate("window.__toggles"), 6, "C 键只切模式")
            self.assertTrue(page.evaluate("document.activeElement === document.querySelector('.aplayer-pic')"))
            self.assertEqual(pic.get_attribute("title"), DISC_LABEL)
            self.assertEqual(page.locator(".wbp-cover-hint").count(), 0, "封面模式提示只出现一次")
            page.keyboard.press("e")
            page.locator(".aplayer-info").wait_for(state="visible")
            self.assertEqual(page.evaluate("window.__toggles"), 6, "E 键只展开")
            page.keyboard.press("Shift+C")
            wait_disc()
            self.assertTrue(cover_mode(), "大写 C 也进入封面模式")
            page.evaluate("window.__toggles = 4; 0")

            # 双击：只展开，播放状态不变（APlayer 的封面 click 和展开后落到封面的那次 click 都不能切播放）。
            page.mouse.dblclick(disc["x"] + 30, disc["y"] + 30)
            page.locator(".aplayer-info").wait_for(state="visible")
            page.wait_for_timeout(450)
            self.assertNotIn("wbp-cover-only", page.locator("#wbpAplayer").get_attribute("class"))
            self.assertEqual(page.evaluate("window.__toggles"), 4, "双击只展开、不切换播放")
            # 两次单独的点击间隔超过 250ms：是两次单击，不展开。
            enter_cover()
            self.assertEqual(page.evaluate("window.__toggles"), 4, "双击封面进入封面模式不切换播放")
            page.mouse.click(disc["x"] + 30, disc["y"] + 30)
            page.wait_for_timeout(400)
            page.mouse.click(disc["x"] + 30, disc["y"] + 30)
            page.wait_for_timeout(400)
            self.assertEqual(page.evaluate("window.__toggles"), 6, "间隔较长的两次点击是两次单击")
            self.assertIn("wbp-cover-only", page.locator("#wbpAplayer").get_attribute("class"))
            self.assertEqual(page.locator(".wbp-cover-hint").count(), 0, "提示只出现一次")

            # 拖到页面中间：自由悬浮不吸附，不触发播放切换，位置存新键。
            page.mouse.move(disc["x"] + 30, disc["y"] + 30)
            page.mouse.down()
            page.mouse.move(700, 430, steps=10)
            page.mouse.up()
            page.wait_for_timeout(450)
            moved = page.locator(".aplayer-body").bounding_box()
            self.assertAlmostEqual(moved["x"] + 30, 700, delta=2, msg="拖动后停在松手处，不吸附边缘")
            self.assertAlmostEqual(moved["y"] + 30, 430, delta=2)
            self.assertEqual(page.evaluate("window.__toggles"), 6, "拖动不算单击")
            self.assertIn("wbp-cover-only", page.locator("#wbpAplayer").get_attribute("class"), "拖动不展开")
            saved = json.loads(page.evaluate("localStorage.getItem('wbp_player_cover_pos_v1')"))
            self.assertAlmostEqual(saved["x"], moved["x"], delta=1)
            self.assertAlmostEqual(saved["y"], moved["y"], delta=1)
            self.assertIsNone(page.evaluate("localStorage.getItem('wbp_cover_only_v1')"))

            # 窗口变小时夹回可视区；手机宽度避开底部导航。
            page.set_viewport_size({"width": 500, "height": 400})
            page.wait_for_timeout(200)
            small = page.locator(".aplayer-body").bounding_box()
            self.assertLessEqual(small["x"] + small["width"], 500)
            self.assertLessEqual(small["y"] + small["height"], 400 - 68, "窄屏时避开底部导航")
            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_timeout(200)
            page.mouse.move(*(lambda b: (b["x"] + 30, b["y"] + 30))(page.locator(".aplayer-body").bounding_box()))
            page.mouse.down()
            page.mouse.move(380, 840, steps=8)
            page.mouse.up()
            corner = page.locator(".aplayer-body").bounding_box()
            self.assertLessEqual(corner["x"] + corner["width"], 390)
            self.assertLessEqual(corner["y"] + corner["height"], 844 - 68, "手机上不压底部导航")

            self.assertEqual(page.evaluate("window.__hints"), ["双击封面可缩小", "双击展开"], "两个提示各出现一次")

            # 刷新后封面模式开关不记忆（和以前一样），回到完整播放器；拖过的位置下次进入封面模式时沿用。
            page.reload(wait_until="load")
            page.wait_for_function("window.__wbpPlayer && document.querySelector('#wbpLibraryClose')")
            self.assertNotIn("wbp-cover-only", page.locator("#wbpAplayer").get_attribute("class"))
            self.assertEqual(page.evaluate("window.__hints"), [], "刷新后不再出现任何提示")
            page.evaluate("window.__wbpPlayer.setMode('normal'); 0")
            page.wait_for_timeout(300)
            self.assertEqual(_visible_icons_on_cover(page), [], "手机宽度的完整播放器封面上也没有图标")
            enter_cover()
            again = page.locator(".aplayer-body").bounding_box()
            self.assertAlmostEqual(again["x"], corner["x"], delta=1)
            self.assertAlmostEqual(again["y"], corner["y"], delta=1)
            page.wait_for_timeout(300)
            self.assertEqual(page.locator(".wbp-cover-hint").count(), 0, "刷新后也不再提示")
            page.mouse.dblclick(again["x"] + 30, again["y"] + 30)
            page.locator(".aplayer-info").wait_for(state="visible")
            page.wait_for_timeout(300)
            self.assertEqual(page.evaluate("window.__hints"), [], "刷新后两个提示都不再出现")

            # 收起把手：16px 窄条，点击区由透明伪元素扩到约 32px。
            page.locator(".aplayer-miniswitcher button").click()
            page.locator("#wbpAplayer.aplayer-narrow").wait_for(state="visible")
            page.wait_for_timeout(400)
            tab = page.locator(".aplayer-body").bounding_box()
            self.assertAlmostEqual(tab["width"], 16, delta=1)
            hit = page.evaluate("""(([x, y]) => {var el = document.elementFromPoint(x, y);
                return !!(el && el.closest('.aplayer-miniswitcher'));})""", [tab["x"] - 10 if tab["x"] > 20 else tab["x"] + tab["width"] + 10, tab["y"] + 26])
            self.assertTrue(hit, "把手外侧约 16px 仍能点中")
            self.assertFalse(page_errors, page_errors)
        finally:
            if browser:
                browser.close()
            playwright.stop()
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class PlayerCoverTouchTest(unittest.TestCase):
    """手机触屏：同一套 pointerup 计时。完整播放器封面单击切一次、双击进封面模式；唱片单击切一次、双击只展开；页面不缩放。
    从把手展开时提示「双击封面可缩小」，进入封面模式提示「双击展开」（唱片贴右时在左侧），各一次。"""

    def test_touch_single_and_double_tap(self):
        server, thread = _start_fixture()
        playwright = sync_playwright().start()
        browser = None
        try:
            browser = playwright.chromium.launch(executable_path="/usr/bin/chromium", headless=True, args=["--no-sandbox"])
            context = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2,
                                          is_mobile=True, has_touch=True)
            context.add_init_script(HINT_RECORDER)
            page = context.new_page()
            page_errors = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.route("**/api/player/**", _empty_api)
            page.goto("http://127.0.0.1:%d/" % server.server_port, wait_until="load")
            page.wait_for_function("window.__wbpPlayer && document.querySelector('#wbpLibraryClose')")
            page.evaluate("window.__toggles = 0; window.__wbpPlayer.toggle = function(){ window.__toggles++; }; 0")
            page.wait_for_timeout(300)
            self.assertEqual(page.evaluate("window.__hints"), [], "手机默认收起成把手，还没显示完整播放器，不提示")
            # 点把手展开：第一次显示完整播放器，提示「双击封面可缩小」。
            page.locator(".aplayer-miniswitcher button").tap()
            page.locator(".aplayer-info").wait_for(state="visible")
            full_hint = page.locator(".wbp-full-hint")
            full_hint.wait_for(state="visible", timeout=1000)
            self.assertEqual(full_hint.inner_text().strip(), "双击封面可缩小")
            self.assertEqual(page.locator(".wbp-cover-mode-button").count(), 0, "手机上也没有封面按钮")
            page.wait_for_timeout(300)
            self.assertEqual(_visible_icons_on_cover(page), [], "手机完整播放器封面上没有任何图标")
            pb = page.locator(".aplayer-pic").bounding_box()
            fh = full_hint.bounding_box()
            self.assertLessEqual(fh["y"] + fh["height"], pb["y"], "提示不压在封面上")
            self.assertGreaterEqual(fh["x"], 0, "提示不出屏")
            full_hint.wait_for(state="detached", timeout=3000)
            px, py = pb["x"] + pb["width"] / 2, pb["y"] + pb["height"] / 2

            page.touchscreen.tap(px, py)
            page.wait_for_timeout(500)
            self.assertEqual(page.evaluate("window.__toggles"), 1, "完整播放器触屏单击封面切换一次")
            self.assertNotIn("wbp-cover-only", page.locator("#wbpAplayer").get_attribute("class"))

            page.touchscreen.tap(px, py)
            page.touchscreen.tap(px, py)
            page.wait_for_function("Math.abs(document.querySelector('.aplayer-body').getBoundingClientRect().width - 60) < 1")
            page.wait_for_timeout(500)
            self.assertIn("wbp-cover-only", page.locator("#wbpAplayer").get_attribute("class"), "触屏双击封面进入封面模式")
            self.assertEqual(page.evaluate("window.__toggles"), 1, "触屏双击封面不切换播放")
            self.assertEqual(page.evaluate("window.visualViewport ? visualViewport.scale : 1"), 1, "双击封面不缩放页面")
            self.assertEqual(page.evaluate("getSelection().toString()"), "")
            self.assertFalse(page.locator("#wbpAplayer .aplayer-body button:visible").count(), "手机封面模式也没有角标")
            hint = page.locator(".wbp-cover-hint")
            hint.wait_for(state="visible", timeout=1000)
            self.assertEqual(hint.inner_text().strip(), "双击展开")
            disc = page.locator(".aplayer-body").bounding_box()
            hb = hint.bounding_box()
            self.assertLessEqual(hb["x"] + hb["width"], disc["x"], "唱片贴右时提示在左侧")
            self.assertGreaterEqual(hb["x"], 0, "提示不出屏")
            hint.wait_for(state="detached", timeout=3000)
            cx, cy = disc["x"] + 30, disc["y"] + 30

            page.touchscreen.tap(cx, cy)
            page.wait_for_timeout(500)
            self.assertEqual(page.evaluate("window.__toggles"), 2, "触屏单击唱片切换一次")
            self.assertIn("wbp-cover-only", page.locator("#wbpAplayer").get_attribute("class"))

            page.touchscreen.tap(cx, cy)
            page.touchscreen.tap(cx, cy)
            page.locator(".aplayer-info").wait_for(state="visible", timeout=1000)
            page.wait_for_timeout(500)
            self.assertEqual(page.evaluate("window.__toggles"), 2, "触屏双击唱片只展开、不切换播放")
            self.assertEqual(page.evaluate("window.visualViewport ? visualViewport.scale : 1"), 1, "双击不缩放页面")
            self.assertEqual(page.evaluate("getSelection().toString()"), "")
            self.assertEqual(page.evaluate("window.__hints"), ["双击封面可缩小", "双击展开"], "两个提示各出现一次")
            self.assertFalse(page_errors, page_errors)
        finally:
            if browser:
                browser.close()
            playwright.stop()
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


LIB_TRACKS = [{"id": "t%d" % i,
               "title": ["夜空中最亮的星（Live 版本）超长标题测试一下截断效果", "晴天", "Bohemian Rhapsody - Remastered 2011", "稻香"][i % 4],
               "artist": ["逃跑计划", "周杰伦", "Queen & Freddie Mercury & Very Long Artist Name", "周杰伦"][i % 4]} for i in range(12)]


def _library_api(route):
    path = urlsplit(route.request.url).path
    if path.endswith("/playlists"):
        payload = {"ok": True, "playlists": [{"id": "p1", "name": "很长很长的歌单名称", "songCount": 123}]}
    elif path.endswith("/songs"):
        payload = {"ok": True, "tracks": LIB_TRACKS, "nextOffset": 12, "hasMore": True}
    elif path.endswith("/direct"):
        payload = {"ok": True}
    else:
        route.fulfill(status=404, body="")
        return
    route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))


LIB_RECTS = """() => { function f(s){ var r = document.querySelector(s).getBoundingClientRect();
  return {l: r.left, r: r.right, t: r.top, b: r.bottom, w: r.width}; }
  return {lib: f('.wbp-library'), body: f('.aplayer-body'), vw: innerWidth, vh: innerHeight}; }"""


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class PlayerLibraryPlacementTest(unittest.TestCase):
    """曲库面板：桌面和播放器本体同宽、左右对齐；拖到右侧/顶部、缩放窗口、手机都不超出视口。"""

    def assert_inside(self, rects, label):
        lib = rects["lib"]
        self.assertGreaterEqual(lib["l"], 0, label)
        self.assertGreaterEqual(lib["t"], 0, label)
        self.assertLessEqual(lib["r"], rects["vw"], label)
        self.assertLessEqual(lib["b"], rects["vh"], label)

    def assert_aligned(self, rects, label):
        self.assertLessEqual(abs(rects["lib"]["l"] - rects["body"]["l"]), 1, label + "：曲库和本体左边对齐")
        self.assertLessEqual(abs(rects["lib"]["r"] - rects["body"]["r"]), 1, label + "：曲库和本体右边对齐")

    def test_library_matches_player_and_stays_in_viewport(self):
        server, thread = _start_fixture()
        playwright = sync_playwright().start()
        browser = None
        try:
            browser = playwright.chromium.launch(executable_path="/usr/bin/chromium", headless=True, args=["--no-sandbox"])
            page_errors = []

            def open_page(width, height):
                page = browser.new_page(viewport={"width": width, "height": height})
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.route("**/api/player/**", _library_api)
                page.goto("http://127.0.0.1:%d/" % server.server_port, wait_until="load")
                page.wait_for_function("window.__wbpPlayer && document.querySelector('#wbpLibraryClose')")
                page.wait_for_timeout(450)  # 等 fitOff
                return page

            def drag_player(page, x, y):
                b = page.locator(".aplayer-music").bounding_box()
                page.mouse.move(b["x"] + 20, b["y"] + 10)
                page.mouse.down()
                page.mouse.move(x, y, steps=10)
                page.mouse.up()

            def open_library(page):
                page.locator(".aplayer-icon-menu").click(force=True)
                page.locator(".wbp-library:not([hidden])").wait_for(state="visible")
                page.wait_for_function("document.querySelectorAll('.wbp-library .aplayer-list ol li').length >= 12")
                page.wait_for_timeout(100)

            for label, target in (("左下", None), ("右下", (1430, 890)), ("右上", (1430, 10))):
                page = open_page(1440, 900)
                if target:
                    drag_player(page, *target)
                open_library(page)
                rects = page.evaluate(LIB_RECTS)
                self.assertAlmostEqual(rects["lib"]["w"], 326, delta=1, msg=label + "：桌面曲库与本体同宽")
                self.assert_inside(rects, label)
                self.assert_aligned(rects, label)
                if label == "右上":
                    self.assertGreater(rects["lib"]["t"], rects["body"]["b"], "贴顶时曲库翻到播放器下方")
                    page.locator(".wbp-lyric-color-control").click()
                    page.locator(".wbp-theme-panel").wait_for(state="visible")
                    page.wait_for_timeout(100)
                    rects = page.evaluate(LIB_RECTS)
                    self.assert_inside(rects, "右上 + 调色面板")
                    self.assert_aligned(rects, "右上 + 调色面板")
                    page.set_viewport_size({"width": 1024, "height": 700})
                    page.wait_for_timeout(500)  # 本体 transform 过渡 .3s
                    rects = page.evaluate(LIB_RECTS)
                    self.assert_inside(rects, "缩小窗口后")
                    self.assert_aligned(rects, "缩小窗口后")
                if label == "右下":
                    # 列表行：歌名省略号截断，长歌名时歌手仍在同一行可见。
                    rows = page.evaluate("""() => Array.prototype.map.call(document.querySelectorAll('.wbp-library .aplayer-list ol li'), function (li) {
                        var t = li.querySelector('.aplayer-list-title').getBoundingClientRect(), a = li.querySelector('.aplayer-list-author').getBoundingClientRect(), r = li.getBoundingClientRect();
                        return {aw: a.width, at: a.top, tt: t.top, ar: a.right, rr: r.right, tr: t.right, al: a.left, h: r.height}; })""")
                    for row in rows[:4]:
                        self.assertGreater(row["aw"], 0, "歌手列可见")
                        self.assertLessEqual(abs(row["at"] - row["tt"]), 2, "歌手和歌名在同一行")
                        self.assertLessEqual(row["ar"], row["rr"], "歌手不超出行")
                        self.assertLessEqual(row["tr"], row["al"], "歌名不压住歌手")
                        self.assertAlmostEqual(row["h"], 32, delta=2, msg="行高不变、不换行")
                    header = page.evaluate("""() => { var c = document.querySelector('#wbpLibraryClose').getBoundingClientRect(),
                        p = document.querySelector('.wbp-library').getBoundingClientRect(), s = document.querySelector('.wbp-library-header strong').getBoundingClientRect(),
                        k = document.querySelector('.wbp-lyric-color-control').getBoundingClientRect();
                        return {cr: c.right, pr: p.right, sr: s.right, kl: k.left, st: s.top, kt: k.top, sh: s.height}; }""")
                    self.assertLessEqual(header["cr"], header["pr"], "× 在面板内")
                    self.assertLess(header["sr"], header["kl"], "标题不和调色按钮重叠")
                page.close()

            page = open_page(1024, 768)
            drag_player(page, 1020, 760)
            open_library(page)
            rects = page.evaluate(LIB_RECTS)
            self.assert_inside(rects, "1024 右下")
            self.assert_aligned(rects, "1024 右下")
            page.close()

            # 手机：曲库与播放器同宽（min(320px, 100vw-24px)）、同样靠右对齐；从半屏把手展开后打开曲库，翻到下方也不超出屏幕底部。
            page = open_page(390, 844)
            page.locator(".aplayer-miniswitcher button").click()
            page.wait_for_timeout(500)
            open_library(page)
            rects = page.evaluate(LIB_RECTS)
            self.assertAlmostEqual(rects["lib"]["w"], 320, delta=1, msg="手机曲库与播放器同宽")
            self.assert_aligned(rects, "手机")
            self.assert_inside(rects, "手机")
            self.assertLessEqual(page.locator("audio").count(), 1, "页面只能有一个 audio")
            page.close()
            self.assertFalse(page_errors, page_errors)
        finally:
            if browser:
                browser.close()
            playwright.stop()
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
