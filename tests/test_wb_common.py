"""前端公共库 WBC（static/wb-common.js）：node 单元测试 + 页面加载关系 + 浏览器回归。

python3 -m unittest -v tests.test_wb_common
（node 用例要 node；浏览器用例要 Playwright + /usr/bin/chromium，没有就跳过）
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
import subprocess
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer

_STATE = tempfile.mkdtemp(prefix="wb-common-test-")
os.environ["WB_STATE_DIR"] = _STATE
atexit.register(shutil.rmtree, _STATE, True)
import app  # noqa: E402
from wbcore import views_assets  # noqa: E402
from wbcore.plugins import packs as ext  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

ROOT = str(REPO_ROOT)
LIB = os.path.join(ROOT, "static", "wb-common.js")
NODE = shutil.which("node")
HAS_BROWSER = sync_playwright is not None and os.path.exists("/usr/bin/chromium")

NODE_HARNESS = r"""
const fs = require("fs"), vm = require("vm");
const els = {};
const doc = { getElementById: id => els[id] || null,
  createElement: () => ({ style: {}, setAttribute() {}, className: "" }),
  body: { appendChild: e => { els[e.id] = e; } } };
const calls = [];
let next = null;
function fetchMock(url, o) { calls.push({ url, o }); return next(); }
function resp(status, text) { return Promise.resolve({ ok: status >= 200 && status < 300, status, text: () => Promise.resolve(text) }); }
const ctx = { window: {}, document: doc, fetch: fetchMock, setTimeout: (f, ms) => { ctx.lastMs = ms; return 1; }, clearTimeout() {}, JSON, String, Error, Promise, Date };
ctx.window = ctx; vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
const W = ctx.WBC, out = {};
out.esc = W.esc(`<a href="x" title='y'>&amp;</a>`);
out.escNull = [W.esc(null), W.esc(undefined), W.esc(0), W.esc(false)];
out.same = W.escAttr === W.esc;
out.two = [W.two(3), W.two(12)]; out.ymd = W.ymd(new Date(2026, 0, 5, 7, 8)); out.hm = W.hm(new Date(2026, 0, 5, 7, 8));
const t = W.toast("hi", { id: "xT", cls: "x-toast", ms: 1800, err: true });
out.toast = [t.id, t.className, t.textContent, ctx.lastMs];
(async () => {
  const r = [];
  async function run(name, status, text, fn) {
    next = () => (status === "net" ? Promise.reject(new TypeError("Failed to fetch")) : resp(status, text));
    try { r.push([name, "ok", await fn()]); } catch (e) { r.push([name, "err", e.message, e.status, e.data || null]); }
  }
  await run("get200", 200, '{"ok":true,"a":1}', () => W.api("GET", "/x"));
  out.getOpts = calls[calls.length - 1].o;
  await run("post200", 200, '{"ok":true}', () => W.post("/p", { b: 2 }));
  out.postOpts = calls[calls.length - 1].o;
  await run("e400", 400, '{"ok":false,"msg":"名字不对"}', () => W.api("POST", "/x", { a: 1 }));
  await run("e500txt", 500, "<html>oops", () => W.api("GET", "/x"));
  await run("e200bad", 200, "not json", () => W.api("GET", "/x"));
  await run("net", "net", "", () => W.api("GET", "/x"));
  await run("strictOkFalse", 200, '{"ok":false}', () => W.post("/x", {}, { strict: true, fail: "操作失败" }));
  await run("loose200okFalse", 200, '{"ok":false,"msg":"m"}', () => W.post("/x", {}));
  await run("soft503", 503, '{"ok":false,"msg":"忙"}', () => W.post("/x", {}, { soft: 1 }));
  await run("softTxt", 502, "bad gateway", () => W.post("/x", {}, { soft: 1 }));
  await run("softNet", "net", "", () => W.post("/x", {}, { soft: 1, net: "网络断了，稍后再试" }));
  out.api = r;
  console.log(JSON.stringify(out));
})();
"""


def _start():
    app.AUTH["is_default"] = False
    token = "wbc-test-session"
    app._SESSIONS[token] = 4_000_000_000
    server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, token


@unittest.skipIf(not NODE, "没有 node")
class NodeUnitTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        p = subprocess.run([NODE, "-e", NODE_HARNESS, LIB], capture_output=True, text=True, timeout=30)
        assert p.returncode == 0, p.stderr
        cls.o = json.loads(p.stdout)
        cls.api = {x[0]: x[1:] for x in cls.o["api"]}

    def test_es5_syntax(self):
        src = open(LIB, encoding="utf-8").read()
        self.assertIsNone(re.search(r"=>|\blet\b|\bconst\b|`|\bclass\b", src), "wb-common.js 要写 ES5")
        self.assertEqual(subprocess.run([NODE, "--check", LIB]).returncode, 0)

    def test_esc(self):
        self.assertEqual(self.o["esc"], "&lt;a href=&quot;x&quot; title=&#39;y&#39;&gt;&amp;amp;&lt;/a&gt;")
        self.assertEqual(self.o["escNull"], ["", "", "0", "false"])
        self.assertTrue(self.o["same"])

    def test_dates_and_toast(self):
        self.assertEqual(self.o["two"], ["03", "12"])
        self.assertEqual(self.o["ymd"], "2026-01-05")
        self.assertEqual(self.o["hm"], "07:08")
        self.assertEqual(self.o["toast"], ["xT", "x-toast show err", "hi", 1800])

    def test_api_headers(self):
        g, p = self.o["getOpts"], self.o["postOpts"]
        self.assertEqual(g["credentials"], "same-origin")
        self.assertEqual(g["headers"], {"X-WB": "1"})
        self.assertNotIn("body", g)
        self.assertEqual(p["method"], "POST")
        cid = p["headers"].pop("X-WB-Client", "")   # 2026-12-02 实时更新：写请求带本标签页 id
        self.assertRegex(cid, r"^[a-z0-9]{16}$")
        self.assertEqual(p["headers"], {"X-WB": "1", "Content-Type": "application/json"})
        self.assertEqual(p["body"], '{"b":2}')

    def test_api_errors(self):
        a = self.api
        self.assertEqual(a["get200"], ["ok", {"ok": True, "a": 1}])
        self.assertEqual(a["e400"][:3], ["err", "名字不对", 400])
        self.assertEqual(a["e400"][3], {"ok": False, "msg": "名字不对"})
        self.assertEqual(a["e500txt"][:3], ["err", "服务器返回 500", 500])
        self.assertEqual(a["e200bad"][:3], ["err", "服务器返回 200", 200])
        self.assertEqual(a["net"][:3], ["err", "网络不通", 0])
        self.assertEqual(a["strictOkFalse"][:3], ["err", "操作失败", 200])
        self.assertEqual(a["loose200okFalse"], ["ok", {"ok": False, "msg": "m"}])
        self.assertEqual(a["soft503"], ["ok", {"ok": False, "msg": "忙"}])
        self.assertEqual(a["softTxt"], ["ok", {"ok": False, "msg": "服务器返回 502", "status": 502}])
        self.assertEqual(a["softNet"], ["ok", {"ok": False, "msg": "网络断了，稍后再试", "status": 0}])


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for p in ("notes", "files"):
            ext.set_enabled(p, True)
        cls.server, cls.token = _start()
        cls.base = "http://127.0.0.1:%d" % cls.server.server_port

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def get(self, path, auth=True):
        c = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=15)
        c.request("GET", path, headers={"Cookie": "wb_sess=" + self.token} if auth else {})
        r = c.getresponse()
        return r.status, r.read().decode("utf-8", "replace"), r


class LoadingTest(_Base):
    TAG = views_assets.WB_COMMON_TAG

    def test_static_served(self):
        st, body, r = self.get("/static/wb-common.js?v=" + views_assets.WB_COMMON_VER, auth=False)
        self.assertEqual(st, 200)
        self.assertIn("javascript", r.getheader("Content-Type"))
        self.assertIn("window.WBC", body)
        self.assertEqual(views_assets.WB_COMMON_VER, "20261204sel2")
        self.assertIn('addEventListener("kicked"', body)
        self.assertIn("d.busy", body)
        self.assertIn("retry(5000 + Math.floor(Math.random() * 5000))", body)

    def test_shell_and_pack_pages_load_once_in_head(self):
        st, host, _ = self.get("/")                      # 播放器宿主页（2026-12-02 起）也加载一次：实时更新的唯一连接在顶层
        self.assertIn('id="wbPlayerFrame"', host)
        self.assertEqual(host.count("/static/wb-common.js"), 1)
        self.assertIn(self.TAG, host[:host.index("</head>")])
        for q in ("/?mode=plugins&_wb_player_frame=1", "/?mode=notes&_wb_player_frame=1",
                  "/?mode=files&_wb_player_frame=1", "/?mode=settings&_wb_player_frame=1"):
            st, html, _ = self.get(q)
            self.assertEqual(st, 200, q)
            self.assertEqual(html.count("/static/wb-common.js"), 1, q)
            head = html[:html.index("</head>")]
            self.assertIn(self.TAG, head, q)
            # 同步加载、排在用它的脚本前面
            self.assertLess(head.index(self.TAG), head.index("/static/wb-handoff.js"), q)
        # 首页（2026-11-29 提速）：外链脚本全部 defer，WBC 仍在 head 里且排在所有 defer 脚本最前（defer 按文档顺序执行）
        st, html, _ = self.get("/?_wb_player_frame=1")
        self.assertEqual(html.count("/static/wb-common.js"), 1)
        head = html[:html.index("</head>")]
        dtag = self.TAG.replace("<script src=", "<script defer src=")
        self.assertIn(dtag, head)
        self.assertEqual(html.index("<script defer src="), html.index(dtag))
        self.assertNotRegex(html, r'<script src="[^"]+"></script>')

    def test_no_leftover_copies(self):
        for rel in ("static/nav-pins.js", "static/wb-handoff.js", "packs/files/static/files.js", "packs/notes/static/notes.js",
                    "static/calendar-todos.js", "static/work-records.js", "static/calendar-hub.js"):
            src = open(os.path.join(ROOT, rel), encoding="utf-8").read()
            self.assertIn("WBC.", src, rel)
            self.assertNotIn('"&quot;"', src, rel)          # 没有自己写的 esc
            self.assertNotIn("function post(u,b){return fetch", src, rel)
        for rel in ("packs/files/static/files.js", "packs/notes/static/notes.js"):
            self.assertIn("WBC.xhr(", open(os.path.join(ROOT, rel), encoding="utf-8").read(), rel)   # 分块上传要进度，那段 XHR 保留
        import webui
        from wbcore import views_pages
        allsrc = "".join(getattr(webui, k) for k in ("NEWS_POP", "HOME_JS", "CONNECT_JS", "SETTINGS_JS", "SYSTEM_JS",
                                                     "NAVIDROME_SETTINGS_JS", "PLUGINS_JS", "PLH_JS")) + views_pages.PUSH_JS
        self.assertNotIn("function post(u,b){return fetch", allsrc)
        self.assertNotIn('"&quot;"', allsrc)
        self.assertNotIn("'&quot;'", allsrc)

    def _js(self, path, body):
        c = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=15)
        c.request("POST", path, body=json.dumps(body), headers={"Cookie": "wb_sess=" + self.token, "X-WB": "1",
                                                                "Content-Type": "application/json"})
        r = c.getresponse()
        return r.status, json.loads(r.read() or b"{}")

    def test_public_page_is_independent(self):
        st, r = self._js("/api/jot/save", {"cat": "idea", "title": "公开页", "body": "```js\nvar a = \"<b>\";\n```"})
        self.assertEqual(st, 200, r)
        st, r = self._js("/api/jot/share", {"id": r["item"]["id"], "on": True})
        self.assertEqual(st, 200, r)
        token = r["item"]["share"]["url"].split("/n/")[1]
        st, html, _ = self.get("/n/" + token, auth=False)
        self.assertEqual(st, 200)
        self.assertNotIn("/static/wb-common", html)
        self.assertNotIn("WBC", html)
        self.assertIn("window.NBCode", html)                 # notes-code.js 照旧内联，自带最小 esc
        self.assertIn("&#39;", open(os.path.join(ROOT, "packs/notes/static/notes-code.js"), encoding="utf-8").read())

    def test_sdk_loads_common_before_handoff(self):
        from wbcore.plugins import page as pluginui
        sdk = pluginui.SDK_JS
        self.assertIn('/static/wb-common.js?v="+CV', sdk)
        self.assertIn('CV="%s"' % views_assets.WB_COMMON_VER, sdk)
        self.assertIn('HV="%s"' % views_assets.WB_HANDOFF_VER, sdk)
        self.assertNotIn("WBC", sdk.replace("window.WBC?go()", ""))  # SDK 本身不依赖 WBC（草稿沙箱照旧）


@unittest.skipIf(not HAS_BROWSER, "Playwright/Chromium 不可用")
class BrowserTest(_Base):
    def setUp(self):
        self.pw = sync_playwright().start()
        self.br = self.pw.chromium.launch(executable_path="/usr/bin/chromium", headless=True, args=["--no-sandbox"])
        self.errs, self.bad = [], []

    def tearDown(self):
        # 测试里没配 Navidrome，播放器宿主取曲库 503（改动前就有，和本库无关）：只在 5xx 全是 /api/player/ 时把这几条 console 去掉
        if self.bad and all("/api/player/" in b for b in self.bad):
            self.errs = [e for e in self.errs if "status of 503" not in e]
        try:
            self.br.close()
        finally:
            self.pw.stop()
        self.assertEqual(self.errs, [], "pageerror / console error; 5xx: %s" % self.bad)

    def page(self, q, w=1280, h=860, mobile=False):
        ctx = self.br.new_context(viewport={"width": w, "height": h}, is_mobile=mobile, has_touch=mobile)
        ctx.add_cookies([{"name": "wb_sess", "value": self.token, "domain": "127.0.0.1", "path": "/"}])
        pg = ctx.new_page()
        pg.on("pageerror", lambda e: self.errs.append("pageerror: %s" % e))
        pg.on("console", lambda m: m.type == "error" and self.errs.append("console: %s" % m.text))
        pg.on("dialog", lambda d: d.accept())
        pg.on("response", lambda r: r.status >= 500 and self.bad.append("%d %s" % (r.status, r.url)))
        pg.goto(self.base + q, wait_until="domcontentloaded")
        return pg

    def test_home_todo_add_delete(self):
        pg = self.page("/?mode=home&_wb_player_frame=1")
        self.assertTrue(pg.evaluate("!!window.WBC && typeof WBC.api === 'function'"))
        if not pg.locator("#calTable").is_visible():
            pg.locator("#moreH").click(timeout=5000)
        pg.locator("#calTable td.cal-pick.today").click()
        pg.locator("#calDayTodoAdd").click()
        pg.locator("#calTodoTitle").fill("WBC 回归待办 <b>")
        pg.locator("#calTodoSave").click()
        row = pg.locator("#calTodoList .cal-todo-item").filter(has_text="WBC 回归待办 <b>")
        row.wait_for(timeout=8000)
        self.assertEqual(pg.locator("#calTodoList b").count(), 0)
        row.locator('[data-act="delete"]').click()
        row.wait_for(state="detached", timeout=8000)

    def test_plugins_nav_switch_enable_disable_and_iframe(self):
        pg = self.page("/?mode=plugins")
        pg.wait_for_selector("#wbPlayerFrame")
        fr = pg.frame_locator("#wbPlayerFrame")
        fr.locator('#pl-notes .np-sw[data-dev="pc"]').wait_for(timeout=10000)
        frame = next(f for f in pg.frames if f != pg.main_frame and "mode=plugins" in f.url)
        self.assertTrue(frame.evaluate("!!window.WBC && window.WBC === window.WBC"))   # iframe 里也有
        self.assertTrue(pg.evaluate("!!window.WBC"))                                  # 顶层播放器宿主也加载 WBC（只由它开实时更新连接）
        sw = fr.locator('#pl-notes .np-sw[data-dev="pc"]')
        before = sw.get_attribute("aria-checked")
        sw.click()
        frame.wait_for_function("b => document.querySelector('#pl-notes .np-sw[data-dev=pc]').getAttribute('aria-checked') !== b", arg=before)
        fr.locator(".np-toast.show").wait_for(timeout=5000)   # 原样式的提示
        fr.locator('#pl-notes .np-sw[data-dev="pc"]').click()
        frame.wait_for_function("b => document.querySelector('#pl-notes .np-sw[data-dev=pc]').getAttribute('aria-checked') === b", arg=before)
        fr.locator('#pl-files button[data-pl="disable"]').click()
        frame.wait_for_function("() => { var b=document.querySelector('#pl-files .np-sw[data-dev=pc]'); return b && b.disabled; }")
        fr.locator('#pl-files button[data-pl="enable"]').click()
        frame.wait_for_function("() => { var b=document.querySelector('#pl-files .np-sw[data-dev=pc]'); return b && !b.disabled; }")
        self.assertTrue(ext.enabled("files"))

    def test_notes_save_manage_share_and_handoff(self):
        for w, h, mobile in ((1280, 860, False), (390, 844, True)):
            pg = self.page("/?mode=notes&_wb_player_frame=1", w, h, mobile)
            pg.wait_for_selector(".nb-empty, .nb-item")
            txt = "WBC 随手记 %d" % w
            pg.fill("#nbQuick", txt)
            pg.click("#nbQuickSave")
            pg.wait_for_selector(".nb-item:has-text('%s')" % txt)
            pg.click("#nbManage")
            pg.wait_for_selector("#nbMgMask.open #nbMgBody .nb-mg-row")
            pg.fill("#nbMgNew", "WBC类%d" % w)
            pg.press("#nbMgNew", "Enter")
            pg.locator(".nb-toast.show").filter(has_text="WBC类%d" % w).wait_for(timeout=5000)   # 原样式的提示
            pg.click("#nbMgMask [data-close]")
            pg.wait_for_selector("#nbMgMask.open", state="detached")
            pg.click(".nb-item:has-text('%s') [data-act=open] >> nth=0" % txt)
            pg.wait_for_selector("#nbEdMask.open #nbEdSt.ok")
            pg.click("#nbEdShare")
            pg.wait_for_selector("#nbShMask.open #nbShOn")
            pg.click("#nbShOn")
            pg.wait_for_selector("#nbShUrl")
            url = pg.input_value("#nbShUrl")
            pg.click("#nbShMask [data-close]")
            pg.wait_for_selector("#nbShMask.open", state="detached")
            pg.locator("#nbEdMask .nb-x[data-close]").first.click()
            pg.wait_for_selector("#nbEdMask.open", state="detached")
            # 交给 Agent 弹窗（wb-handoff.js 用 WBC.esc）
            pg.click("#nbAskAll")
            pg.wait_for_selector(".wbh-mask.open .wbh-box", timeout=8000)
            pg.keyboard.press("Escape")
            # 公开页：独立，不加载 wb-common.js，代码块高亮仍在
            pp = self.page("/n/" + url.split("/n/")[1], w, h, mobile)
            pp.wait_for_selector("h1")
            self.assertFalse(pp.evaluate("!!window.WBC"))
            self.assertEqual(pp.locator("script[src*='wb-common']").count(), 0)
            pg.context.close()

    def test_files_upload_entry(self):
        pg = self.page("/?mode=files&_wb_player_frame=1")
        pg.wait_for_selector("#fqInput", state="attached")
        p = os.path.join(_STATE, "wbc-up.txt")
        with open(p, "w") as f:
            f.write("hello")
        pg.set_input_files("#fqInput", p)
        pg.wait_for_selector("#fqList :text('wbc-up.txt')", timeout=10000)
        pg.locator("#fqList .fq-row [data-act=pin]").first.click()
        pg.locator(".fq-toast.show").filter(has_text="永久保存").wait_for(timeout=8000)   # 原样式的提示


if __name__ == "__main__":
    unittest.main()
