"""导航固定（wbcore/navpins.py，GET/POST /api/nav/pins）：接口、默认值、外壳渲染，以及桌面/手机浏览器用例。

python3 -m unittest -v tests.test_nav_pins   （浏览器用例需要 Playwright + /usr/bin/chromium，没有就跳过；截图写 /tmp/todo-nav-*.png）
2026-11-28 改版：开关在每个插件自己的卡片上，顶部一行「内核入口」；接口和存储不变。
"""
import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
import atexit
import http.client
import json
import os
import re
import shutil
import stat
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer

_STATE = tempfile.mkdtemp(prefix="wb-navpins-test-")
os.environ["WB_STATE_DIR"] = _STATE
atexit.register(shutil.rmtree, _STATE, True)
import app  # noqa: E402
from wbcore import navpins  # noqa: E402
from wbcore.plugins import packs as ext  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

PACKS = ("alpha", "beta", "gamma", "notes")   # nav order 10, 20, 30, 32；内核 agent 是 40

# 开源版只带邮箱 / 文件 / 随手记 / 思维导图几个包：导航测试在进程内登记几个只有入口和页面的测试包（delta 只在补满固定位时启用）
FAKE_PACKS = (("alpha", "甲", 10), ("beta", "乙", 20), ("gamma", "丙", 30), ("delta", "丁", 34))


def _register_fake_packs():
    for pid, name, order in FAKE_PACKS:
        if pid in ext.PACKS:
            continue
        ext.PACKS[pid] = {"id": pid, "manifest": {"name": "测试包" + name, "desc": "导航测试用", "version": "1"},
                          "module": None, "error": "", "order": order}
        r = ext.Registrar(pid)
        r.nav(pid, "/?mode=" + pid, "测试" + name, name, order=order, icon="plug")
        r.page(pid, lambda q, n=name: '<div class="widget wb-glass"><div class="widget-b">测试页面' + n + '</div></div>', "测试" + name)
    ext._enabled_cache["map"] = None


_register_fake_packs()


def _start():
    app.AUTH["is_default"] = False
    token = "navpins-test-session"
    app._SESSIONS[token] = 4_000_000_000
    server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, token


def _saved():
    with open(navpins.pins_file(), encoding="utf-8") as f:
        return json.load(f)


def _reset_state():
    try:
        os.remove(navpins.pins_file())
    except FileNotFoundError:
        pass
    for p in PACKS:
        ext.set_enabled(p, True)


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server, cls.token = _start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        _reset_state()

    def req(self, method, path, body=None, auth=True, xwb=True):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=15)
        h = {}
        if auth:
            h["Cookie"] = "wb_sess=" + self.token
        if xwb:
            h["X-WB"] = "1"
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8") if not isinstance(body, bytes) else body
            h["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=h)
        r = conn.getresponse()
        raw = r.read().decode("utf-8")
        conn.close()
        try:
            return r.status, json.loads(raw)
        except ValueError:
            return r.status, raw

    def pin(self, key, device, on):
        return self.req("POST", "/api/nav/pins", {"id": key, "device": device, "on": on})

    def shell(self, q="mode=home"):
        st, html = self.req("GET", "/?" + q + "&_wb_player_frame=1", xwb=False)
        self.assertEqual(st, 200)
        return html

    @staticmethod
    def sidebar(html):
        side = html.split('<aside class="nav">', 1)[1].split("</aside>", 1)[0]
        return [(m.group(2), m.group(1)) for m in re.finditer(r'<a class="([^"]*)" href="[^"]*" data-nav="([^"]+)"', side)]

    @staticmethod
    def bottombar(html):
        bar = re.split(r'<nav class="bottombar[^"]*"[^>]*>', html, 1)[1].split("</nav>", 1)[0]
        return re.findall(r'data-nav="([^"]+)"', bar), 'id="moreTab"' in bar


class NavPinsApiTest(_Base):
    def test_defaults_keep_pc_sidebar_and_trim_mobile_bar(self):
        st, d = self.req("GET", "/api/nav/pins")
        self.assertEqual(st, 200)
        self.assertTrue(d["ok"])
        old_order = [n["key"] for n in app.nav_items()] + ["plugins"]   # 随手记启用：工作记录档案并入随手记
        self.assertEqual(d["pc"], old_order)               # 没有设置：PC 侧栏 = 改动前全部一级入口
        self.assertEqual(d["bar"], ["home", "alpha", "beta", "gamma", "notes"])   # 首页 + 前 4 个（默认固定位 4）
        self.assertEqual(d["bar_max"], 4)
        self.assertEqual((d["mobile_slots"], d["mobile_slots_min"], d["mobile_slots_max"]), (4, 1, 6))
        side = self.sidebar(self.shell())
        self.assertEqual([k for k, _ in side], old_order)
        self.assertFalse([k for k, c in side if "pc-off" in c])
        self.assertEqual({k for k, c in side if "mb-in" in c}, {"home", "alpha", "beta", "gamma", "notes"})
        tabs, more = self.bottombar(self.shell())
        self.assertEqual(tabs, ["home", "alpha", "beta", "gamma", "notes"])
        self.assertTrue(more)
        self.assertFalse(os.path.exists(navpins.pins_file()))   # 读不写

    def test_save_and_read_back(self):
        st, d = self.pin("alpha", "pc", False)
        self.assertEqual(st, 200, d)
        self.assertNotIn("alpha", d["pc"])
        self.assertEqual(stat.S_IMODE(os.stat(navpins.pins_file()).st_mode), 0o600)
        st, d = self.req("GET", "/api/nav/pins")
        self.assertNotIn("alpha", d["pc"])
        self.assertIn("pc-off", dict(self.sidebar(self.shell()))["alpha"])
        # 第一次改手机：当时的默认整份落盘，第 5 个固定的进「更多」
        st, d = self.pin("agent", "mobile", True)
        self.assertEqual(d["bar"], ["home", "alpha", "beta", "gamma", "notes"])
        self.assertTrue(next(e for e in d["entries"] if e["id"] == "agent")["mobile"])
        saved = _saved()
        self.assertEqual(saved["mobile"]["alpha"], True)
        self.assertEqual(saved["pc"], {"alpha": False})
        st, d = self.pin("beta", "mobile", False)
        self.assertEqual(d["bar"], ["home", "alpha", "gamma", "notes", "agent"])
        tabs, _ = self.bottombar(self.shell())
        self.assertEqual(tabs, ["home", "alpha", "gamma", "notes", "agent"])
        # 只是取消固定，插件仍启用、页面仍能打开
        self.assertTrue(ext.enabled("beta"))
        self.assertIn("beta", [k for k, _ in self.sidebar(self.shell())])
        self.assertEqual(self.req("GET", "/?mode=beta&_wb_player_frame=1", xwb=False)[0], 200)
        # 恢复默认
        st, d = self.req("POST", "/api/nav/pins", {"reset": True})
        self.assertEqual(d["bar"], ["home", "alpha", "beta", "gamma", "notes"])
        self.assertFalse(os.path.exists(navpins.pins_file()))

    def test_bad_file_falls_back_to_defaults(self):
        os.makedirs(os.path.dirname(navpins.pins_file()), exist_ok=True)
        for junk in ("{not json", "[1,2]", json.dumps({"pc": [1], "mobile": {"alpha": "yes", "../x": True}}), ""):
            with open(navpins.pins_file(), "w") as f:
                f.write(junk)
            st, d = self.req("GET", "/api/nav/pins")
            self.assertEqual(st, 200, junk)
            self.assertEqual(d["bar"][0], "home")
            self.assertIn("alpha", d["pc"])
            self.shell()
        # 坏文件上还能保存（覆盖成好的）
        self.assertEqual(self.pin("alpha", "pc", False)[0], 200)
        self.assertEqual(_saved()["pc"], {"alpha": False})

    def test_invalid_input(self):
        for body in ({"id": "../etc", "device": "pc", "on": False}, {"id": "nope", "device": "pc", "on": False},
                     {"id": 123, "device": "pc", "on": False}, {"id": "alpha", "device": "tv", "on": False},
                     {"id": "alpha", "device": "pc", "on": "yes"}, {"id": "alpha", "device": "pc"},
                     {"id": "plugin:", "device": "pc", "on": True}, ["alpha"]):
            st, d = self.req("POST", "/api/nav/pins", body)
            self.assertEqual(st, 400, body)
            self.assertFalse(d["ok"])
        self.assertEqual(self.req("POST", "/api/nav/pins", b"{oops")[0], 400)
        self.assertFalse(os.path.exists(navpins.pins_file()))

    def test_disabled_pack_is_filtered_and_greyed(self):
        self.assertEqual(self.pin("gamma", "mobile", True)[0], 200)
        ext.set_enabled("gamma", False)
        st, d = self.req("GET", "/api/nav/pins")
        e = next(x for x in d["entries"] if x["id"] == "gamma")
        self.assertFalse(e["enabled"])
        self.assertNotIn("gamma", d["pc"])
        self.assertNotIn("gamma", d["bar"])
        self.assertEqual(d["bar"], ["home", "alpha", "beta", "notes"])
        html = self.shell()
        self.assertNotIn("gamma", [k for k, _ in self.sidebar(html)])
        self.assertNotIn("gamma", self.bottombar(html)[0])
        st, d = self.pin("gamma", "pc", False)
        self.assertEqual(st, 400)
        self.assertIn("停用", d["msg"])
        ext.set_enabled("gamma", True)   # 再启用：原来的固定还在
        self.assertIn("gamma", self.req("GET", "/api/nav/pins")[1]["bar"])

    def test_core_entries_cannot_be_locked_out(self):
        for key, dev in (("home", "pc"), ("home", "mobile"), ("plugins", "pc")):
            st, d = self.pin(key, dev, False)
            self.assertEqual(st, 400, (key, dev))
        st, d = self.req("GET", "/api/nav/pins")
        for e in d["entries"]:
            if e["enabled"] and not e["locked_pc"]:
                self.assertEqual(self.pin(e["id"], "pc", False)[0], 200, e["id"])
            if e["enabled"] and not e["locked_mobile"] and e["mobile"]:
                self.assertEqual(self.pin(e["id"], "mobile", False)[0], 200, e["id"])
        st, d = self.req("GET", "/api/nav/pins")
        self.assertEqual(d["pc"], ["home", "plugins"])
        self.assertEqual(d["bar"], ["home"])
        html = self.shell()
        side = dict(self.sidebar(html))
        self.assertNotIn("pc-off", side["home"])
        self.assertNotIn("pc-off", side["plugins"])
        self.assertNotIn("mb-in", side["plugins"])      # 手机「更多」里有插件页
        self.assertIn('href="/?mode=settings"', html)     # 设置在侧栏底部，手机「更多」顶部
        tabs, more = self.bottombar(html)
        self.assertEqual(tabs, ["home"])
        self.assertTrue(more)
        # 所有入口在手机「更多」里都能找到（没在底栏的都没有 mb-in）
        self.assertEqual({k for k, c in side.items() if "mb-in" in c}, {"home"})

    # ---- 手机底栏固定位数 mobile_slots（2026-11-28）----
    def slots(self, n):
        return self.req("POST", "/api/nav/pins", {"mobile_slots": n})

    def test_slots_old_file_without_field_is_4(self):
        self._write({"version": 1, "pc": {"beta": False}, "mobile": {"alpha": True, "beta": True, "gamma": True, "notes": True, "agent": True}})
        st, d = self.req("GET", "/api/nav/pins")
        self.assertEqual(st, 200)
        self.assertEqual((d["mobile_slots"], d["bar_max"]), (4, 4))
        self.assertEqual(d["bar"], ["home", "alpha", "beta", "gamma", "notes"])
        for junk in ("6", 4.5, None, True, [5]):   # 字段类型不对也按 4，不报错
            self._write({"version": 1, "mobile_slots": junk})
            st, d = self.req("GET", "/api/nav/pins")
            self.assertEqual((st, d["mobile_slots"]), (200, 4), junk)
            self.shell()
        self._write({"version": 1, "mobile_slots": 99})                 # 手改越界：读时截到边界
        self.assertEqual(self.req("GET", "/api/nav/pins")[1]["mobile_slots"], 6)

    def test_slots_set_read_back_and_render(self):
        self.pin("agent", "mobile", True)
        st, d = self.slots(2)
        self.assertEqual((st, d["mobile_slots"], d["bar_max"]), (200, 2, 2))
        self.assertEqual(d["bar"], ["home", "alpha", "beta"])
        saved = _saved()
        self.assertEqual(saved["mobile_slots"], 2)
        self.assertTrue(saved["mobile"]["agent"])                       # 别的字段不动
        self.assertEqual(self.req("GET", "/api/nav/pins")[1]["mobile_slots"], 2)
        tabs, more = self.bottombar(self.shell())
        self.assertEqual((tabs, more), (["home", "alpha", "beta"], True))
        self.assertEqual(self.slots(5)[1]["bar"], ["home", "alpha", "beta", "gamma", "notes", "agent"])
        self.pin("beta", "mobile", False)                                # 改开关不丢固定位数
        self.assertEqual(_saved()["mobile_slots"], 5)
        html = self.shell()
        self.assertEqual(self.bottombar(html)[0], ["home", "alpha", "gamma", "notes", "agent"])

    def test_slots_default_fill_follows_count(self):
        st, d = self.slots(6)                                            # 没设过手机开关：默认按固定位数填（这里只有 5 个可放）
        self.assertEqual(d["bar"], ["home", "alpha", "beta", "gamma", "notes", "agent"])
        html = self.shell()
        self.assertIn('class="bottombar bb-dense" data-n="7"', html)    # 7 个及以上用紧凑样式
        self.assertEqual(self.slots(4)[0], 200)
        self.assertNotIn("bottombar bb-dense", self.shell())

    def test_slots_clamp_and_invalid(self):
        for n, want in ((0, 1), (-3, 1), (7, 6), (1000, 6), (1, 1), (6, 6)):
            st, d = self.slots(n)
            self.assertEqual((st, d["mobile_slots"]), (200, want), n)
            self.assertEqual(_saved()["mobile_slots"], want)
        _reset_state()
        for bad in ("4", 4.0, 2.5, True, None, [4], {"n": 4}):
            st, d = self.slots(bad)
            self.assertEqual(st, 400, bad)
            self.assertFalse(d["ok"])
        self.assertFalse(os.path.exists(navpins.pins_file()))

    def test_slots_reset_restores_4(self):
        self.slots(6)
        self.pin("alpha", "pc", False)
        st, d = self.req("POST", "/api/nav/pins", {"reset": True})
        self.assertEqual((st, d["mobile_slots"]), (200, 4))
        self.assertEqual(d["bar"], ["home", "alpha", "beta", "gamma", "notes"])
        self.assertFalse(os.path.exists(navpins.pins_file()))

    def test_requires_login(self):
        st, d = self.req("GET", "/api/nav/pins", auth=False)
        self.assertEqual(st, 401)
        st, d = self.req("POST", "/api/nav/pins", {"id": "alpha", "device": "pc", "on": False}, auth=False)
        self.assertEqual(st, 401)
        self.assertFalse(os.path.exists(navpins.pins_file()))

    def test_requires_x_wb(self):
        st, d = self.req("GET", "/api/nav/pins", xwb=False)
        self.assertEqual(st, 403)
        st, d = self.req("POST", "/api/nav/pins", {"id": "alpha", "device": "pc", "on": False}, xwb=False)
        self.assertEqual(st, 403)
        self.assertFalse(os.path.exists(navpins.pins_file()))

    def test_concurrent_writes(self):
        keys = ["alpha", "beta", "gamma", "notes", "agent", "plugins"]
        errs = []

        def work(i):
            try:
                k = keys[i % len(keys)]
                dev = "pc" if i % 2 == 0 else "mobile"
                st, d = self.pin(k, dev, False)
                if st != 200:
                    errs.append((k, dev, st, d))
            except Exception as e:   # pragma: no cover
                errs.append(repr(e))
        ts = [threading.Thread(target=work, args=(i,)) for i in range(24)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(30)
        self.assertEqual(errs, [])
        saved = _saved()
        for i in range(24):
            k, dev = keys[i % len(keys)], ("pc" if i % 2 == 0 else "mobile")
            self.assertIs(saved[dev][k], False, (k, dev))
        leftovers = [f for f in os.listdir(os.path.dirname(navpins.pins_file())) if f.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def _write(self, d):
        os.makedirs(os.path.dirname(navpins.pins_file()), exist_ok=True)
        with open(navpins.pins_file(), "w", encoding="utf-8") as f:
            json.dump(d, f)

    def test_records_gone_when_notes_enabled(self):
        # 2026-11-28：随手记启用时「工作记录档案」彻底不列：导航显示、PC 侧栏、底栏、更多；用户以前显式打开过也一样
        self._write({"version": 1, "pc": {"records": True}, "mobile": {"records": True, "alpha": True}})
        st, d = self.req("GET", "/api/nav/pins")
        self.assertNotIn("records", [e["id"] for e in d["entries"]])
        self.assertNotIn("records", d["pc"] + d["bar"])
        html = self.shell()
        self.assertNotIn('data-nav="records"', html)
        self.assertNotIn("records", self.bottombar(html)[0])
        st, d = self.pin("records", "pc", True)
        self.assertEqual(st, 400)
        self.assertEqual(_saved()["pc"], {"records": True})            # 用户原来的值不改、不删

    def test_records_unchanged_when_notes_disabled(self):
        ext.set_enabled("notes", False)
        st, d = self.req("GET", "/api/nav/pins")
        self.assertIn("records", [e["id"] for e in d["entries"]])
        self.assertIn("records", d["pc"])                               # 默认照旧显示
        self.assertIn('data-nav="records"', self.shell())
        self._write({"version": 1, "pc": {"records": False}})          # 用户显式设过的值照常生效
        st, d = self.req("GET", "/api/nav/pins")
        self.assertNotIn("records", d["pc"])
        self.assertFalse(next(e for e in d["entries"] if e["id"] == "records")["pc"])
        st, d = self.pin("records", "pc", True)
        self.assertEqual(st, 200)
        self.assertIn("records", d["pc"])

    def test_default_and_partial_state_match_real_nav(self):
        """没有 nav_pins.json、只设了 pc、只设了 mobile、含未知键时：接口给开关的 pc/mobile 和真正渲染出来的导航一致。"""
        cases = [None, {"version": 1, "pc": {"beta": False}}, {"version": 1, "mobile": {"gamma": True}},
                 {"version": 1, "pc": {"gone": False, "alpha": True}, "mobile": {}}]
        for doc in cases:
            if doc is None:
                _reset_state()
            else:
                self._write(doc)
            st, d = self.req("GET", "/api/nav/pins")
            html = self.shell()
            side = dict(self.sidebar(html))
            tabs, _ = self.bottombar(html)
            for e in d["entries"]:
                if not e["enabled"]:
                    continue
                self.assertEqual(e["pc"], "pc-off" not in side[e["id"]], (doc, e["id"]))
                self.assertEqual(e["id"] in tabs, e["id"] in d["bar"], (doc, e["id"]))
            if doc is None:   # 默认：三个启用的包 PC 都开，手机前 4 个开
                for k in ("alpha", "beta", "gamma"):
                    e = next(x for x in d["entries"] if x["id"] == k)
                    self.assertTrue(e["pc"] and e["mobile"] and e["enabled"], k)
                    self.assertEqual(e["pack"], k)
        # 只设了 mobile（空表）：手机全关但 PC 仍按默认
        self._write({"version": 1, "mobile": {}})
        st, d = self.req("GET", "/api/nav/pins")
        self.assertEqual(d["bar"], ["home"])
        self.assertTrue(next(x for x in d["entries"] if x["id"] == "alpha")["pc"])

    def test_trial_page_untouched_and_plugin_page_has_switches(self):
        st, body = self.req("GET", "/plugin-center-trial", xwb=False)
        self.assertEqual(st, 200)
        self.assertIn("仅供试用", body)
        html = self.shell("mode=plugins")
        self.assertIn('id="navPins"', html)
        self.assertIn("/static/nav-pins.js?v=20261128d", html)
        self.assertIn("/static/nav-pins.css?v=20261128d", html)
        import webui
        self.assertIn('class="np-slot" data-nav-for=', webui.PLUGINS_JS)   # 卡片里的开关位置（PLUGINS_JS，外链资源按内容哈希换版本）
        self.assertIn("wbNavPinsFill", webui.PLUGINS_JS)
        self.assertEqual(html.count("<audio"), 0)
        for path, ctype in (("/static/nav-pins.js", "javascript"), ("/static/nav-pins.css", "text/css")):
            conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
            conn.request("GET", path + "?v=1")
            r = conn.getresponse()
            r.read()
            conn.close()
            self.assertEqual(r.status, 200, path)
            self.assertIn(ctype, r.getheader("Content-Type"))


@unittest.skipIf(sync_playwright is None or not os.path.exists("/usr/bin/chromium"), "Playwright/Chromium 不可用")
class NavPinsBrowserTest(_Base):
    def _browser(self):
        self.pw = sync_playwright().start()
        self.br = self.pw.chromium.launch(executable_path="/usr/bin/chromium", headless=True, args=["--no-sandbox"])

    def tearDown(self):
        try:
            self.br.close()
        finally:
            self.pw.stop()

    def _page(self, w, h, mobile=False, theme="light"):
        ctx = self.br.new_context(viewport={"width": w, "height": h}, is_mobile=mobile, has_touch=mobile,
                                  device_scale_factor=2 if mobile else 1)
        ctx.add_cookies([{"name": "wb_sess", "value": self.token, "domain": "127.0.0.1", "path": "/"}])
        ctx.add_init_script("try{localStorage.setItem('wbp_theme','%s')}catch(e){}" % theme)
        page = ctx.new_page()
        page.goto("http://127.0.0.1:%d/?mode=plugins" % self.server.server_port, wait_until="load")
        page.wait_for_selector("#wbPlayerFrame")
        fr = page.frame_locator("#wbPlayerFrame")
        fr.locator("#pl-alpha .np-slot .np-sw").first.wait_for()
        frame = next(f for f in page.frames if f != page.main_frame and "mode=plugins" in f.url)
        return page, fr, frame

    def _no_hscroll(self, frame):
        return frame.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1")

    def _switch_state(self, frame):
        return frame.evaluate("""() => { var o={}; document.querySelectorAll('.np-sw').forEach(function(b){
            o[b.dataset.id+'/'+b.dataset.dev]={on:b.getAttribute('aria-checked')==='true', dis:b.disabled,
              bg:getComputedStyle(b).backgroundColor, card:(b.closest('.pl-card')||{}).id||'core'}; }); return o; }""")

    def _shot(self, page, frame, name):
        frame.evaluate("() => { var c=document.getElementById('navPins'); if(c) c.scrollIntoView(); window.scrollBy(0,-120); }")
        page.wait_for_timeout(300)
        page.screenshot(path="/tmp/todo-nav-%s.png" % name)

    def test_switches_on_cards_match_nav_desktop(self):
        self._browser()
        page, fr, frame = self._page(1280, 860)
        # 独立的「导航显示」列表没了：没有搜索框、没有长列表
        self.assertEqual(fr.locator("#npFilter").count(), 0)
        self.assertEqual(fr.locator(".np-list").count(), 0)
        sw = self._switch_state(frame)
        # 插件的开关在各自卡片上，内核入口在顶部一行
        for k in ("alpha", "beta", "gamma", "notes"):
            self.assertEqual(sw[k + "/pc"]["card"], "pl-" + k)
            self.assertEqual(sw[k + "/mobile"]["card"], "pl-" + k)
        for k in ("home", "agent", "plugins"):
            self.assertEqual(sw[k + "/pc"]["card"], "core")
        self.assertTrue(sw["home/pc"]["dis"] and sw["home/mobile"]["dis"] and sw["plugins/pc"]["dis"])
        self.assertTrue(fr.locator("#npReset").is_visible())
        # 默认状态：开关显示 = 真正的侧栏；三个启用的包 PC 开（卡片里的按钮样式不能把开关盖成「全关」）
        brand = frame.evaluate("() => getComputedStyle(document.documentElement).getPropertyValue('--brand').trim()")
        visible = frame.evaluate("""() => Array.prototype.filter.call(document.querySelectorAll('aside.nav a.nav-a[data-nav]'),
            function(a){return a.offsetParent!==null}).map(function(a){return a.getAttribute('data-nav')})""")
        for key, v in sw.items():
            k, dev = key.split("/")
            if dev == "pc" and not v["dis"]:
                self.assertEqual(v["on"], k in visible, key)
        for k in ("alpha", "beta", "gamma"):
            self.assertTrue(sw[k + "/pc"]["on"], k)
            self.assertEqual(sw[k + "/pc"]["bg"], "rgb(15, 118, 110)", (k, brand))
        self.assertNotEqual(sw["mindmap/pc"]["bg"] if "mindmap/pc" in sw else sw["agent/mobile"]["bg"], "rgb(229, 232, 238)")  # 关=专用灰，不是 --line
        self._shot(page, frame, "plugins-desktop-light")
        fr.locator('#pl-beta .np-sw[data-dev="pc"]').click()
        frame.wait_for_function("() => { var a=document.querySelector('aside.nav a[data-nav=beta]'); return a && a.offsetParent===null; }")
        self.assertEqual(fr.locator('#pl-beta .np-sw[data-dev="pc"]').get_attribute("aria-checked"), "false")
        self.assertTrue(ext.enabled("beta"))   # 取消固定不停用
        self.assertTrue(self._no_hscroll(frame))
        # 停用插件：卡片里的开关置灰
        page.on("dialog", lambda d: d.accept())
        fr.locator('#pl-gamma button[data-pl="disable"]').click()
        frame.wait_for_function("() => { var b=document.querySelector('#pl-gamma .np-sw[data-dev=pc]'); return b && b.disabled; }")
        self.assertTrue(fr.locator('#pl-gamma .np-sw[data-dev="mobile"]').is_disabled())
        self.assertEqual(fr.locator('#pl-gamma .np-sw[data-dev="pc"]').get_attribute("aria-checked"), "false")
        # 刷新后仍然生效（存在服务器）
        page.reload(wait_until="load")
        page.wait_for_selector("#wbPlayerFrame")
        frame = next(f for f in page.frames if f != page.main_frame and "mode=plugins" in f.url)
        frame.wait_for_selector("#pl-beta .np-sw")
        self.assertEqual(frame.locator('#pl-beta .np-sw[data-dev="pc"]').get_attribute("aria-checked"), "false")

    def test_dark_theme_contrast_and_screens(self):
        self._browser()
        for w, h, m, tag in ((1280, 860, False, "desktop"), (390, 844, True, "mobile")):
            page, fr, frame = self._page(w, h, mobile=m, theme="dark")
            sw = self._switch_state(frame)
            self.assertEqual(sw["alpha/pc"]["bg"], "rgb(45, 212, 191)")
            self.assertEqual(sw["agent/mobile"]["bg"], "rgb(100, 116, 139)")    # 暗色关闭轨道 #64748b，对卡片底 ≥3:1
            self.assertTrue(self._no_hscroll(frame))
            self._shot(page, frame, "plugins-%s-dark" % tag)
            page.context.close()

    def test_mobile_toggle_updates_bottombar_and_more(self):
        self._browser()
        page, fr, frame = self._page(390, 844, mobile=True)
        tabs = lambda: frame.evaluate("() => Array.prototype.map.call(document.querySelectorAll('nav.bottombar a[data-nav]'), function(a){return a.getAttribute('data-nav')})")
        self.assertEqual(tabs(), ["home", "alpha", "beta", "gamma", "notes"])
        self.assertTrue(self._no_hscroll(frame))
        sw = self._switch_state(frame)
        for k in ("alpha", "beta", "gamma", "notes"):
            self.assertTrue(sw[k + "/mobile"]["on"] and sw[k + "/pc"]["on"], k)
        # 卡片里两个开关都在屏幕内
        for sel in ('#pl-notes .np-sw[data-dev="mobile"]', '#pl-notes .np-sw[data-dev="pc"]',
                    '#navPins .np-sw[data-id="agent"][data-dev="pc"]'):
            box = fr.locator(sel).bounding_box()
            self.assertTrue(box and box["x"] >= 0 and box["x"] + box["width"] <= 390, (sel, box))
        self._shot(page, frame, "plugins-mobile-light")
        fr.locator('#pl-beta .np-sw[data-dev="mobile"]').click()
        frame.wait_for_function("() => !document.querySelector('nav.bottombar a[data-nav=beta]')")
        fr.locator('#navPins .np-sw[data-id="agent"][data-dev="mobile"]').click()
        frame.wait_for_function("() => !!document.querySelector('nav.bottombar a[data-nav=agent]')")
        self.assertEqual(tabs(), ["home", "alpha", "gamma", "notes", "agent"])
        page.wait_for_timeout(400)
        # 底栏不和播放器重叠（播放器在顶层页面、底栏在 iframe，两者坐标系相同）
        bar = frame.evaluate("() => { var r=document.querySelector('nav.bottombar').getBoundingClientRect(); return [r.top, r.bottom]; }")
        self.assertLessEqual(bar[1], 844 + 1)
        players = page.evaluate("""() => Array.prototype.map.call(document.querySelectorAll('.aplayer, .wbp-player'), function(el){
            var r=el.getBoundingClientRect(), s=getComputedStyle(el); return [r.top, r.bottom, r.height, s.display, s.visibility]; })""")
        for top, bottom, hgt, disp, vis in players:
            if hgt > 0 and disp != "none" and vis != "hidden":
                self.assertLessEqual(bottom, bar[0] + 1, "播放器压住了底栏")
        self.assertLessEqual(page.evaluate("() => document.querySelectorAll('audio').length"), 1)
        # 「更多」能打开：列出没在底栏的入口，底栏里的不重复，设置可见
        frame.locator("#moreTab").click()
        frame.wait_for_function("() => document.body.classList.contains('nav-sheet')")
        shown = frame.evaluate("""() => Array.prototype.filter.call(document.querySelectorAll('aside.nav a.nav-a[data-nav]'),
            function(a){return a.offsetParent!==null}).map(function(a){return a.getAttribute('data-nav')})""")
        for k in ("beta", "plugins"):
            self.assertIn(k, shown)
        self.assertNotIn("records", shown)
        for k in ("home", "alpha", "gamma", "notes", "agent"):
            self.assertNotIn(k, shown)
        self.assertTrue(frame.locator('aside.nav a[href="/?mode=settings"]').is_visible())
        self.assertTrue(self._no_hscroll(frame))
        frame.locator("#navMask").click(position={"x": 20, "y": 20})
        frame.wait_for_function("() => !document.body.classList.contains('nav-sheet')")


    # ---- 手机底栏固定位数（「内核入口」一行的 − 输入框 +）----
    def _bar_info(self, frame):
        return frame.evaluate("""() => { var b=document.querySelector('nav.bottombar'), r=b.getBoundingClientRect();
            return {n: b.querySelectorAll('a').length, keys: Array.prototype.map.call(b.querySelectorAll('a[data-nav]'), function(a){return a.getAttribute('data-nav')}),
              top: r.top, bottom: r.bottom, sw: b.scrollWidth, cw: b.clientWidth, dense: b.classList.contains('bb-dense'),
              tabs: Array.prototype.map.call(b.querySelectorAll('a'), function(a){var q=a.getBoundingClientRect(), s=a.querySelector('span');
                return [q.left, q.right, s ? s.scrollWidth <= s.clientWidth + 1 : true];})}; }""")

    def _no_player_overlap(self, page, bar):
        for top, bottom, hgt, disp, vis in page.evaluate("""() => Array.prototype.map.call(document.querySelectorAll('.aplayer, .wbp-player'), function(el){
                var r=el.getBoundingClientRect(), s=getComputedStyle(el); return [r.top, r.bottom, r.height, s.display, s.visibility]; })"""):
            if hgt > 0 and disp != "none" and vis != "hidden":
                self.assertLessEqual(bottom, bar["top"] + 1, "播放器压住了底栏")

    def test_slots_input_mobile_max_and_reset(self):
        for p in ("files", "delta"):   # 多启用两个包，6 个固定位都有东西放
            ext.set_enabled(p, True)
        try:
            self._browser()
            page, fr, frame = self._page(390, 844, mobile=True)
            self.assertEqual(fr.locator("#npSlots").input_value(), "4")
            self.assertTrue(fr.locator("#npSlots").is_visible())
            box = fr.locator(".np-slots").bounding_box()
            self.assertTrue(box["x"] >= 0 and box["x"] + box["width"] <= 390, box)     # 390 宽放得下
            self.assertEqual(self._bar_info(frame)["n"], 6)
            fr.locator('.np-step[data-step="1"]').click()
            frame.wait_for_function("() => document.querySelectorAll('nav.bottombar a').length === 7")
            fr.locator('.np-step[data-step="1"]:not([disabled])').click()
            frame.wait_for_function("() => document.querySelectorAll('nav.bottombar a').length === 8")
            self.assertEqual(fr.locator("#npSlots").input_value(), "6")
            self.assertTrue(fr.locator('.np-step[data-step="1"]').is_disabled())          # 到上限 + 置灰
            self.assertEqual(navpins.load()["mobile_slots"], 6)
            b = self._bar_info(frame)
            self.assertTrue(b["dense"])
            self.assertLessEqual(b["sw"], b["cw"] + 1)                                    # 底栏不横向溢出
            self.assertTrue(self._no_hscroll(frame))
            for l, rr, fits in b["tabs"]:
                self.assertTrue(l >= -0.5 and rr <= 390.5, b["tabs"])
                self.assertTrue(fits, b["tabs"])                                           # 文字没被截
            self.assertLessEqual(b["bottom"], 844 + 1)
            self.assertIn("首页 + 6 个固定位", fr.locator(".np-foot").inner_text())
            page.wait_for_timeout(400)
            self._no_player_overlap(page, b)
            page.screenshot(path="/tmp/nav-slots-mobile-6.png")
            # 直接输入，越界截到边界
            fr.locator("#npSlots").fill("9")
            fr.locator("#npSlots").press("Enter")
            page.wait_for_timeout(500)
            self.assertEqual(fr.locator("#npSlots").input_value(), "6")
            fr.locator("#npSlots").fill("4")
            fr.locator("#npSlots").press("Enter")
            frame.wait_for_function("() => document.querySelectorAll('nav.bottombar a').length === 6")
            b = self._bar_info(frame)
            self.assertFalse(b["dense"])
            self.assertEqual(b["keys"], ["home", "alpha", "beta", "gamma", "notes"])
            self.assertIn("首页 + 4 个固定位", fr.locator(".np-foot").inner_text())
            page.screenshot(path="/tmp/nav-slots-mobile-4.png")
            # 恢复默认 → 4
            fr.locator('.np-step[data-step="-1"]').click()
            frame.wait_for_function("() => document.querySelectorAll('nav.bottombar a').length === 5")
            page.on("dialog", lambda d: d.accept())
            fr.locator("#npReset").click()
            frame.wait_for_function("() => document.querySelectorAll('nav.bottombar a').length === 6")
            self.assertEqual(fr.locator("#npSlots").input_value(), "4")
            self.assertFalse(os.path.exists(navpins.pins_file()))
        finally:
            for p in ("files", "delta"):
                ext.set_enabled(p, False)

    def test_slots_input_desktop(self):
        self._browser()
        page, fr, frame = self._page(1280, 860)
        hint = fr.locator(".np-hint").bounding_box()
        box = fr.locator(".np-slots").bounding_box()
        self.assertTrue(hint and box and abs(hint["y"] + hint["height"] / 2 - (box["y"] + box["height"] / 2)) < 8, (hint, box))   # 和提示文字同一行
        self.assertIn("手机底栏固定位", fr.locator(".np-slots").inner_text())
        fr.locator('.np-step[data-step="-1"]').click()
        frame.wait_for_function("() => document.getElementById('npSlots').value === '3' && !document.getElementById('npSlots').disabled")
        self.assertEqual(navpins.load()["mobile_slots"], 3)
        frame.wait_for_function("() => document.querySelectorAll('nav.bottombar a').length === 5")   # 底栏（宽屏隐藏）不刷新页面就更新
        self.assertIn("首页 + 3 个固定位", fr.locator(".np-foot").inner_text())
        frame.evaluate("() => { document.getElementById('navPins').scrollIntoView(); window.scrollBy(0,-80); }")
        page.wait_for_timeout(300)
        page.screenshot(path="/tmp/nav-slots-desktop.png", clip={"x": 0, "y": 0, "width": 1280, "height": 420})


if __name__ == "__main__":
    unittest.main()
